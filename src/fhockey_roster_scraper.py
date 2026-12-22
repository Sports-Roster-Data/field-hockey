#!/usr/bin/env python3
"""
NCAA Field Hockey Roster Scraper
Adapted from women's soccer scraper for field hockey

Usage:
    uv run src/fhockey_roster_scraper.py --season 2026
    uv run src/fhockey_roster_scraper.py --team 457 --season 2026

Fetching:
    By default the scraper renders team roster pages in a real headless
    Chromium browser (via Playwright) to get past the bot protection used by
    Sidearm Sports sites. Use --fetch requests to fall back to plain HTTP
    (cloudscraper/requests), or --fetch browser to require the browser path.
    One-time browser setup on a new machine: `uv run playwright install chromium`.
"""

import re
import csv
import json
import time
import random
import asyncio
import threading
import argparse
import logging
from typing import List, Dict, Any, Optional, Tuple
from dataclasses import dataclass, asdict, field
from pathlib import Path
from urllib.parse import urlparse, urljoin

import requests
from bs4 import BeautifulSoup
import tldextract

from roster_publication import (
    PublicationError,
    atomic_json_dump,
    load_snapshot,
    load_exceptions,
    load_team_manifest,
    normalize_season,
    publish_snapshot,
    utc_now,
)

try:
    import cloudscraper
    CLOUDSCRAPER_AVAILABLE = True
except ImportError:
    CLOUDSCRAPER_AVAILABLE = False

# Repo root, so default paths work regardless of the current working directory
REPO_ROOT = Path(__file__).resolve().parent.parent

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

DEFAULT_SEASON = "2026"
CACHE_SCHEMA_VERSION = 2

DEFAULT_USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
)


# ============================================================================
# DATA STRUCTURES
# ============================================================================

@dataclass
class Player:
    """Player data structure for NCAA field hockey rosters"""
    team_id: int
    team: str
    season: str
    division: str = ""
    player_id: Optional[str] = None
    name: str = ""
    jersey: str = ""
    position: str = ""
    height: str = ""
    year: str = ""  # Academic year (class)
    major: str = ""
    hometown: str = ""
    high_school: str = ""
    previous_school: str = ""
    url: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for CSV output"""
        d = asdict(self)

        # Clean string fields to remove excessive whitespace/newlines before output
        for k, v in list(d.items()):
            if isinstance(v, str):
                d[k] = FieldExtractors.clean_text(v)

        # Map 'year' field to 'class' for CSV output
        d['class'] = d.pop('year', '')
        # Map team_id to ncaa_id
        d['ncaa_id'] = d.pop('team_id')
        # Remove player_id from CSV output (internal use only)
        d.pop('player_id', None)
        return d


@dataclass
class TeamResult:
    """Outcome of scraping a single team's roster."""
    players: List[Player] = field(default_factory=list)
    status: str = "empty"   # ok | empty | unsupported | http_error | season_* | error
    detail: str = ""
    fetched_at: str = ""
    requested_url: str = ""
    source_url: str = ""
    season_verification: str = "unknown"
    platform: str = ""


# ============================================================================
# FIELD EXTRACTORS
# ============================================================================

class FieldExtractors:
    """Common utilities for extracting player fields from text and HTML"""

    # Canonical bio field name -> the CSV/dict key it maps to (Player attrs match
    # the canonical name except 'year', which is written as 'class' in output).
    _FIELD_TO_DICT_KEY = {'year': 'class'}

    @staticmethod
    def clean_text(text: str) -> str:
        """Clean text by removing extra whitespace and newlines"""
        if not text:
            return ''
        # Replace multiple whitespace/newlines with single space
        text = re.sub(r'\s+', ' ', text)
        return text.strip()

    @staticmethod
    def school_value_key(value: str) -> str:
        """Normalize a school value for duplicate comparison."""
        return re.sub(r'\W+', '', FieldExtractors.clean_text(value).casefold(),
                      flags=re.UNICODE)

    @staticmethod
    def school_values_match(first: str, second: str) -> bool:
        first_key = FieldExtractors.school_value_key(first)
        return bool(first_key) and first_key == FieldExtractors.school_value_key(second)

    @staticmethod
    def dedupe_school_fields(store) -> bool:
        """Clear previous_school when it duplicates high_school."""
        is_dict = isinstance(store, dict)
        high_school = ((store.get('high_school') or '') if is_dict
                       else (getattr(store, 'high_school', '') or ''))
        previous_school = ((store.get('previous_school') or '') if is_dict
                           else (getattr(store, 'previous_school', '') or ''))
        if not FieldExtractors.school_values_match(high_school, previous_school):
            return False
        if is_dict:
            store['previous_school'] = ''
        else:
            setattr(store, 'previous_school', '')
        return True

    @staticmethod
    def reclassify_high_school_from_previous(store) -> bool:
        """Move an explicitly high-school-like previous_school value.

        Ambiguous bare school names and generic colleges are deliberately left
        alone. Combined values retain the transfer institution in
        previous_school, e.g. ``Twin Valley HS / Liberty``.
        """
        is_dict = isinstance(store, dict)

        def get(field_name: str) -> str:
            return ((store.get(field_name) or '') if is_dict
                    else (getattr(store, field_name, '') or ''))

        def put(field_name: str, value: str) -> None:
            if is_dict:
                store[field_name] = value
            else:
                setattr(store, field_name, value)

        if get('high_school') or not get('previous_school'):
            return False
        value = FieldExtractors.clean_text(get('previous_school'))
        marker = (
            r'(?:\bH\.?S\.?\b|High School|Secondary School|Grammar School|'
            r'Preparatory School|Prep School|Academy|Gymnasium|Lyceum|'
            r'\bSchool(?:\s+of\b|\b))'
        )
        if not re.search(marker, value, re.IGNORECASE):
            return False

        slash = re.match(rf'^(.+?{marker})\s*/\s*(.+)$', value, re.IGNORECASE)
        if slash:
            put('high_school', FieldExtractors.clean_text(slash.group(1)))
            put('previous_school', FieldExtractors.clean_text(slash.group(2)))
            return True

        transfer_suffix = re.match(
            rf'^(.+?{marker})\s+\(((?:UC\s+.+)|(?:.*University.*))\)$',
            value, re.IGNORECASE,
        )
        if transfer_suffix:
            put('high_school', FieldExtractors.clean_text(transfer_suffix.group(1)))
            put('previous_school', FieldExtractors.clean_text(transfer_suffix.group(2)))
            return True

        put('high_school', value)
        put('previous_school', '')
        return True

    @staticmethod
    def extract_jersey_number(text: str) -> str:
        """Extract jersey number from various text patterns"""
        if not text:
            return ''

        patterns = [
            r'Jersey Number[:\s]+(\d+)',
            r'#(\d{1,2})\b',
            r'No\.?[:\s]*(\d{1,2})\b',
            r'\b(\d{1,2})\s+(?=[A-Z])',  # Number followed by capitalized name
            r'^\s*(\d{1,2})\s*$',  # Plain number (1-2 digits)
        ]

        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                return match.group(1)
        return ''

    @staticmethod
    def extract_height(text: str) -> str:
        """
        Extract height from various formats (imperial and metric)

        Formats supported:
        - 6'2" or 6-2 (imperial)
        - 6'2" / 1.88m (both)
        - 1.88m (metric only)
        """
        if not text:
            return ''

        patterns = [
            r"(\d+['\′]\s*\d+[\"\″']{1,2}(?:\s*/\s*\d+\.\d+m)?)",  # 6'2" or 6'2" / 1.88m
            r"(\d+['\′]\s*\d+[\"\″']{1,2})",  # 6'2"
            r"\b([4-7]['\′\’]\s*\d{1,2})\b",  # 6'2 (no closing inch mark)
            r"^\s*([4-7]['\′])\s*$",  # 5' (whole feet)
            r"\b([4-7]-\d{1,2})\b",  # 6-2 (feet 4-7, avoids matching e.g. 2024-25)
            r"(\d+\.\d+m)",  # 1.88m
            r"Height:\s*([^\,\n]+)",  # Height: label format
        ]

        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                return match.group(1).strip()
        return ''

    @staticmethod
    def extract_position(text: str) -> str:
        """
        Extract position from text - FIELD HOCKEY VERSION

        Field Hockey positions: GK, D, M, F (Goalkeeper, Defense/Back, Midfield, Forward/Attack)
        """
        if not text:
            return ''

        # Clean the text
        text = text.strip()

        # "ST" is a striker only on its own; elsewhere it is usually "St."
        if text.upper() == 'ST':
            return 'F'

        # Look for abbreviated position patterns
        position_match = re.search(
            r'\b(GK|G|GOALKEEPER|GOALIE|'  # Goalkeeper variations
            r'D|DEF|DEFENSE|DEFENDER|B|BACK|'  # Defense/Back variations
            r'M|MF|MID|MIDFIELDER|MIDFIELD|'  # Midfielder variations
            r'F|FW|FWD|FOR|FORWARD|STRIKER|A|ATT|ATTACK|ATTACKER|O|OFFENSE)\b',
            text,
            re.IGNORECASE
        )
        if position_match:
            pos = position_match.group(1).upper()

            # Normalize variations to standard positions (GK, D, M, F)
            # Goalkeeper
            if pos in ('GK', 'G', 'GOALKEEPER', 'GOALIE'):
                return 'GK'
            # Defense/Back
            elif pos in ('DEF', 'D', 'DEFENSE', 'DEFENDER', 'B', 'BACK'):
                return 'D'
            # Midfielder
            elif pos in ('MID', 'MF', 'MIDFIELDER', 'MIDFIELD'):
                return 'M'
            # Forward/Attack
            elif pos in ('FOR', 'FW', 'FWD', 'F', 'FORWARD', 'STRIKER', 'A', 'ATT', 'ATTACK', 'ATTACKER', 'O', 'OFFENSE'):
                return 'F'
            # Return as-is if it's one of the standard forms
            return pos

        # Look for full position names (fallback)
        text_upper = text.upper()
        if 'GOALKEEPER' in text_upper or 'GOALIE' in text_upper or 'KEEPER' in text_upper:
            return 'GK'
        elif 'DEFENSE' in text_upper or 'DEFENDER' in text_upper or 'BACK' in text_upper:
            return 'D'
        elif 'MIDFIELDER' in text_upper or 'MIDFIELD' in text_upper:
            return 'M'
        elif 'FORWARD' in text_upper or 'ATTACK' in text_upper or 'OFFENSE' in text_upper:
            return 'F'

        return ''

    @staticmethod
    def normalize_academic_year(year_text: str) -> str:
        """Normalize academic year abbreviations to full forms"""
        if not year_text:
            return ''
        # Some templates render the label inside the value ("Cl.: Sr"), and a
        # position can land in the class column ("Pos.: D").
        if re.match(r'\s*pos(?:ition)?\.?\s*:', year_text, re.IGNORECASE):
            return ''
        year_text = re.sub(r'^\s*(?:class|cl|year|yr)\.?\s*:\s*', '', year_text,
                           flags=re.IGNORECASE)

        year_map = {
            'Fr': 'Freshman', 'Fr.': 'Freshman', 'FR': 'Freshman',
            'So': 'Sophomore', 'So.': 'Sophomore', 'SO': 'Sophomore',
            'Jr': 'Junior', 'Jr.': 'Junior', 'JR': 'Junior',
            'Sr': 'Senior', 'Sr.': 'Senior', 'SR': 'Senior',
            'Gr': 'Graduate', 'Gr.': 'Graduate', 'GR': 'Graduate',
            'R-Fr': 'Redshirt Freshman', 'R-Fr.': 'Redshirt Freshman',
            'R-So': 'Redshirt Sophomore', 'R-So.': 'Redshirt Sophomore',
            'R-Jr': 'Redshirt Junior', 'R-Jr.': 'Redshirt Junior',
            'R-Sr': 'Redshirt Senior', 'R-Sr.': 'Redshirt Senior',
            'Soph': 'Sophomore', 'Grad': 'Graduate',
            'RFr': 'Redshirt Freshman', 'RS Fr': 'Redshirt Freshman',
            'R-Fy': 'Redshirt Freshman', 'Redshirt First-Year': 'Redshirt Freshman',
            'RSo': 'Redshirt Sophomore', 'RS So': 'Redshirt Sophomore',
            'RJr': 'Redshirt Junior', 'RS Jr': 'Redshirt Junior',
            'RSr': 'Redshirt Senior', 'RS Sr': 'Redshirt Senior',
            'Fy': 'Freshman', 'Fy.': 'Freshman', 'First-Year': 'Freshman',
            '1st': 'Freshman', 'First': 'Freshman',
            '2nd': 'Sophomore', 'Second': 'Sophomore',
            '3rd': 'Junior', 'Third': 'Junior',
            '4th': 'Senior', 'Fourth': 'Senior',
            '5th': 'Graduate', 'Fifth': 'Graduate',
        }

        # Exact match first (preserves original behavior)
        if year_text in year_map:
            return year_map[year_text]

        # Case-insensitive match on the abbreviation, tolerating a trailing period
        key = year_text.strip().rstrip('.')
        for k, v in year_map.items():
            if k.rstrip('.').lower() == key.lower():
                return v

        # "4th Year" / "First Year" style: strip a trailing "year" and retry.
        stripped = re.sub(r'\s*years?\s*$', '', key, flags=re.IGNORECASE).strip()
        if stripped and stripped.lower() != key.lower():
            for k, v in year_map.items():
                if k.rstrip('.').lower() == stripped.lower():
                    return v

        return year_text

    # Full academic-year forms, used to classify unlabeled roster values.
    _YEAR_FORMS = {
        'freshman', 'sophomore', 'junior', 'senior', 'graduate',
        'redshirt freshman', 'redshirt sophomore', 'redshirt junior',
        'redshirt senior',
    }

    @staticmethod
    def looks_like_year(text: str) -> bool:
        """True if the text is (or abbreviates to) an academic year.

        Used for card layouts that render height and class as unlabeled,
        order-dependent values.
        """
        if not text:
            return False
        cleaned = FieldExtractors.clean_text(text)
        if cleaned.lower() in FieldExtractors._YEAR_FORMS:
            return True
        return FieldExtractors.normalize_academic_year(cleaned) != cleaned

    @staticmethod
    def extract_hometown_parts(hometown_text: str) -> tuple:
        """
        Extract hometown and high school from combined text

        Returns:
            (hometown, high_school) tuple
        """
        if not hometown_text:
            return ('', '')

        # Look for patterns like "City, State / High School"
        # (either side may be blank, e.g. "/" when a school lists neither)
        match = re.match(r'\s*([^/]*?)\s*/\s*(.*)', hometown_text)
        if match:
            return (match.group(1).strip(), match.group(2).strip())

        # Look for patterns like "City, State (High School)"
        match = re.match(r'(.+?)\s*\(([^)]+)\)\s*$', hometown_text)
        if match:
            return (match.group(1).strip(), match.group(2).strip())

        # No high school info, just hometown
        return (hometown_text.strip(), '')

    @staticmethod
    def match_bio_label(label: str) -> Optional[str]:
        """
        Map a roster/bio field label to a canonical Player field name.

        Uses whole-word matching (not substring), so 'Weight' does not match
        height ('ht') and 'High School' does not false-match on stray 'hs'.
        Returns one of: position, height, year, major, hometown, high_school,
        previous_school -- or None if the label is not recognized.
        """
        if not label:
            return None

        norm = re.sub(r'[^a-z0-9 ]', ' ', label.lower())
        words = set(norm.split())

        def has(*tokens: str) -> bool:
            return any(t in words for t in tokens)

        # Order matters: check more specific / combined labels first.
        if has('hometown') or 'home town' in norm:
            # A combined "Hometown / High School" label is handled at apply time.
            return 'hometown'
        if 'previous school' in norm or 'last school' in norm or has('transfer'):
            return 'previous_school'
        if 'high school' in norm or has('hs'):
            return 'high_school'
        if has('position', 'pos'):
            return 'position'
        if has('height', 'ht'):
            return 'height'
        if has('class', 'year', 'yr', 'eligibility', 'cl'):
            return 'year'
        if has('major', 'academic'):
            return 'major'
        return None

    @staticmethod
    def apply_bio_field(store, label: str, value: str) -> bool:
        """
        Apply a single bio label/value pair to a store (a Player or a dict row).

        Only fills fields that are currently empty (never overwrites existing
        data). Returns True if anything was written. This is the single shared
        implementation used by every profile/bio parsing path.
        """
        value = FieldExtractors.clean_text(value)
        if not value or value == '-':
            return False

        field_name = FieldExtractors.match_bio_label(label)
        if not field_name:
            return False

        is_dict = isinstance(store, dict)

        def get(f: str) -> str:
            key = FieldExtractors._FIELD_TO_DICT_KEY.get(f, f) if is_dict else f
            return (store.get(key) or '') if is_dict else (getattr(store, f, '') or '')

        def put(f: str, v: str) -> None:
            key = FieldExtractors._FIELD_TO_DICT_KEY.get(f, f) if is_dict else f
            if is_dict:
                store[key] = v
            else:
                setattr(store, f, v)

        if field_name == 'position':
            if not get('position'):
                put('position', FieldExtractors.extract_position(value))
                return True
        elif field_name == 'height':
            if not get('height'):
                put('height', FieldExtractors.extract_height(value) or value)
                return True
        elif field_name == 'year':
            if not get('year'):
                put('year', FieldExtractors.normalize_academic_year(value))
                return True
        elif field_name == 'major':
            if not get('major'):
                put('major', value)
                return True
        elif field_name == 'hometown':
            changed = False
            hometown, hs = FieldExtractors.extract_hometown_parts(value)
            if hometown and not get('hometown'):
                put('hometown', hometown)
                changed = True
            if hs and not get('high_school'):
                put('high_school', hs)
                if FieldExtractors.school_values_match(hs, get('previous_school')):
                    put('previous_school', '')
                changed = True
            return changed
        elif field_name == 'high_school':
            if not get('high_school'):
                put('high_school', value)
                if FieldExtractors.school_values_match(value, get('previous_school')):
                    put('previous_school', '')
                return True
        elif field_name == 'previous_school':
            if not get('previous_school'):
                if FieldExtractors.school_values_match(value, get('high_school')):
                    return False
                put('previous_school', value)
                return True
        return False


def _extract_bio_high_school_candidate(html) -> Optional[Tuple[str, str]]:
    """Return a conservative high-school candidate from a labeled bio section."""
    for heading in html.find_all(['strong', 'b', 'h3', 'h4', 'h5']):
        label = FieldExtractors.clean_text(heading.get_text())
        if not re.match(r'^high school(?:\s*/\s*club)?\s*:', label, re.IGNORECASE):
            continue
        text = FieldExtractors.clean_text(heading.parent.get_text(' ', strip=True))
        text = re.sub(r'^high school(?:\s*/\s*club)?\s*:\s*', '', text,
                      flags=re.IGNORECASE)
        patterns = (
            r'\b(?:at|attended|graduated from)\s+'
            r'([A-Z][^.…;]{1,80}?(?:High School|Secondary School|Grammar School|'
            r'Prep(?:aratory)? School|Academy|Gymnasium|College))\b',
            r'\bwith\s+([A-Z][A-Za-z0-9&.\'’ -]{2,60}?)(?=\s*(?:…|\.\.\.|;|'
            r',?\s+(?:where|and was|named|was)))',
        )
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                candidate = FieldExtractors.clean_text(match.group(1)).strip(' ,.;:-')
                if candidate and not candidate.lower().startswith(('the team', 'her team')):
                    return candidate, text[:500]
    return None


def parse_player_profile(html, store, audit: Optional[Dict[str, Any]] = None) -> bool:
    """
    Extract bio fields from a parsed player profile page into a store.

    Handles Sidearm bio-item spans, definition lists, detail tables, compact
    fields, and a conservative biography-text fallback. `store` may be a Player
    or a CSV dict row. Returns True if any field was populated.
    """
    is_dict = isinstance(store, dict)
    class_key = 'class' if is_dict else 'year'
    before = (store.get(class_key) if is_dict else getattr(store, class_key, '')) or ''
    changed = _parse_profile_fields(html, store, audit)

    # Old profile links redirect to the player's latest season, so a profile's
    # class is never evidence for a past season: keep whatever the roster said.
    season = str((store.get('season') if is_dict else getattr(store, 'season', '')) or '')
    if season.isdigit() and int(season) < int(DEFAULT_SEASON):
        if is_dict:
            store[class_key] = before
        else:
            setattr(store, class_key, before)
    return changed


def _parse_profile_fields(html, store, audit: Optional[Dict[str, Any]] = None) -> bool:
    changed = False

    # 1. div.sidearm-roster-player-bio with label/value spans
    bio_section = html.find('div', class_='sidearm-roster-player-bio')
    if bio_section:
        for item in bio_section.find_all('div', class_='sidearm-roster-player-bio-item'):
            label_elem = item.find('span', class_='sidearm-roster-player-bio-label')
            value_elem = item.find('span', class_='sidearm-roster-player-bio-value')
            if label_elem and value_elem:
                if FieldExtractors.apply_bio_field(store, label_elem.get_text(), value_elem.get_text()):
                    changed = True

    # 2. dl/dt/dd definition lists. Newer Sidearm pages use many small generic
    # dl elements rather than one sidearm-roster-player-bio wrapper.
    for dl_section in html.find_all('dl'):
        for dt in dl_section.find_all('dt'):
            dd = dt.find_next_sibling('dd')
            if dd and FieldExtractors.apply_bio_field(store, dt.get_text(), dd.get_text()):
                changed = True

    # 3. detail tables (label in first cell, value in second)
    for table in html.find_all('table', class_='sidearm-table'):
        for row in table.find_all('tr'):
            cells = row.find_all(['th', 'td'])
            if len(cells) >= 2:
                if FieldExtractors.apply_bio_field(store, cells[0].get_text(), cells[1].get_text()):
                    changed = True

    # 4. Sidearm's compact profile fields: a label span followed by an
    # unclassed sibling value span (e.g. Towson's current player pages).
    for label_elem in html.find_all('span', class_='sidearm-roster-player-field-label'):
        value_elem = label_elem.find_next_sibling()
        if value_elem and FieldExtractors.apply_bio_field(
                store, label_elem.get_text(), value_elem.get_text()):
            changed = True

    # 5. Explicitly labeled biography prose. These values are lower confidence
    # than structured fields and are recorded in the enrichment audit.
    is_dict = isinstance(store, dict)
    current_high_school = ((store.get('high_school') or '') if is_dict
                           else (getattr(store, 'high_school', '') or ''))
    if not current_high_school:
        candidate = _extract_bio_high_school_candidate(html)
        if candidate:
            value, evidence = candidate
            if FieldExtractors.apply_bio_field(store, 'High School', value):
                changed = True
                if audit is not None:
                    audit.setdefault('low_confidence_fields', {})['high_school'] = {
                        'value': value,
                        'source': 'profile_biography',
                        'evidence': evidence,
                    }

    if FieldExtractors.reclassify_high_school_from_previous(store):
        changed = True
    if FieldExtractors.dedupe_school_fields(store):
        changed = True
    return changed


# ============================================================================
# SEASON VERIFICATION
# ============================================================================

class SeasonVerifier:
    """Classify the season identified by roster-relevant page headings."""

    @staticmethod
    def classify(html, season: str) -> str:
        candidates = []
        if html.title and html.title.get_text():
            candidates.append(('title', html.title.get_text()))
        for tag in html.find_all(['h1', 'h2', 'h3']):
            candidates.append(('heading', tag.get_text()))
        if not any(text.strip() for _kind, text in candidates):
            return 'unknown'
        try:
            expected = int(season)
        except ValueError:
            return 'unknown'

        def year_evidence(raw_text):
            text = re.sub(r'[–—]', '-', FieldExtractors.clean_text(raw_text))
            ranges = list(re.finditer(r'\b(20\d{2})\s*-\s*(20\d{2}|\d{2})\b', text))
            if any(int(match.group(1)) == expected for match in ranges):
                return 'matched'
            # Remove academic-year ranges before looking for a standalone year,
            # so 2025-26 cannot satisfy a fall-2026 request.
            without_ranges = re.sub(r'\b20\d{2}\s*-\s*(?:20\d{2}|\d{2})\b', ' ', text)
            if re.search(rf'(?<!\d){expected}(?!\d)', without_ranges):
                return 'matched'
            if ranges or re.search(r'\b20\d{2}\b', without_ranges):
                return 'mismatch'
            return 'unknown'

        # An explicitly dated page title outweighs unrelated schedule/nav
        # headings carrying another year.
        title_evidence = year_evidence(candidates[0][1]) if candidates[0][0] == 'title' else 'unknown'
        if title_evidence in ('matched', 'mismatch'):
            return title_evidence

        if any(year_evidence(text) == 'matched' for _kind, text in candidates):
            return 'matched'
        if any(year_evidence(text) == 'mismatch' for _kind, text in candidates):
            return 'mismatch'
        return 'unknown'

    @staticmethod
    def verify_season_on_page(html, season: str) -> bool:
        """Backward-compatible boolean wrapper around three-way verification."""
        return SeasonVerifier.classify(html, season) == 'matched'


# ============================================================================
# URL BUILDER
# ============================================================================

class URLBuilder:
    """Build roster URLs for different site patterns"""

    @staticmethod
    def build_roster_url(base_url: str, season: str, url_format: str = 'default') -> str:
        """
        Build roster URL from base URL and season

        Args:
            base_url: Base URL from teams.csv
            season: Season year (e.g., '2025')
            url_format: URL format pattern

        Returns:
            Full roster URL
        """
        # Remove trailing slash for consistency
        base_url = base_url.rstrip('/')

        if url_format == 'default':
            # Standard Sidearm Sports: /sports/field-hockey/roster/YEAR
            return f"{base_url}/roster/{season}"

        elif url_format == 'fhockey':
            # /sports/fhockey/roster/YEAR format (e.g., Iowa, Ohio)
            return f"{base_url}/roster/{season}"

        else:
            # Fallback to default
            logger.warning(f"Unknown url_format '{url_format}', using default")
            return f"{base_url}/roster/{season}"

    @staticmethod
    def past_season_urls(url: str, season: str) -> List[str]:
        """Season-specific roster URLs for a completed season, likeliest first.

        ``url`` is a team's base or current roster URL. The bare current-season
        roster is deliberately excluded: it can never be a past season.
        """
        academic = f'{season}-{(int(season) + 1) % 100:02d}'
        url = url.split('?')[0].rstrip('/')
        if re.search(r'/20\d{2}-\d{2}(?=/|$)', url):  # PrestoSports path
            return [re.sub(r'/20\d{2}-\d{2}(?=/|$)', f'/{academic}', url)]
        base = re.sub(r'/roster(?:/.*)?$', '', url)
        return [f'{base}/roster/{season}', f'{base}/roster/{academic}',
                f'{base}/roster/season/{season}', f'{base}/roster/season/{academic}']

    @staticmethod
    def extract_base_url(full_url: str) -> str:
        """
        Extract base domain URL from full team URL

        Example:
            'https://goheels.com/sports/field-hockey' -> 'https://goheels.com'
        """
        extracted = tldextract.extract(full_url)

        # Build domain with subdomain if present
        if extracted.subdomain:
            domain = f"{extracted.subdomain}.{extracted.domain}.{extracted.suffix}"
        else:
            domain = f"{extracted.domain}.{extracted.suffix}"

        return f"https://{domain}"

    @staticmethod
    def domain_for_url(base_url: str) -> str:
        """Return the host (with subdomain) for building absolute profile URLs."""
        extracted = tldextract.extract(base_url)
        domain = f"{extracted.domain}.{extracted.suffix}"
        if extracted.subdomain:
            domain = f"{extracted.subdomain}.{domain}"
        return domain


# ============================================================================
# TEAM CONFIGURATION
# ============================================================================

class TeamConfig:
    """Team-specific configuration"""

    # Team-specific configurations
    # Format: ncaa_id: {'url_format': 'format_type', 'requires_js': bool, 'notes': '...'}
    TEAM_CONFIGS = {
        # Teams that use /sports/fhockey/ instead of /sports/field-hockey/
        312: {'url_format': 'fhockey', 'requires_js': False, 'notes': 'Iowa - /sports/fhockey/'},
        519: {'url_format': 'fhockey', 'requires_js': False, 'notes': 'Ohio - /sports/fhockey/'},
        # Add more team-specific configs as needed
    }

    @classmethod
    def requires_javascript(cls, team_id: int) -> bool:
        """Check if a team requires JavaScript rendering"""
        if team_id in cls.TEAM_CONFIGS:
            return cls.TEAM_CONFIGS[team_id].get('requires_js', False)
        return False

    @classmethod
    def get_url_format(cls, team_id: int, team_url: str = '') -> str:
        """
        Get URL format for a team

        Args:
            team_id: NCAA team ID
            team_url: Team URL for auto-detection

        Returns:
            URL format string
        """
        # Check if explicitly configured
        if team_id in cls.TEAM_CONFIGS:
            return cls.TEAM_CONFIGS[team_id].get('url_format', 'default')

        # Auto-detect from URL if provided
        if team_url:
            if '/sports/fhockey' in team_url:
                return 'fhockey'
            elif '/sports/field-hockey' in team_url:
                return 'default'

        # Default to standard Sidearm pattern
        return 'default'


# ============================================================================
# FETCHERS
# ============================================================================

class RequestsFetcher:
    """Fetch pages with requests/cloudscraper (no JS rendering)."""

    def __init__(self, session: Optional[requests.Session] = None):
        if session:
            self.session = session
            self._cloud = False
        elif CLOUDSCRAPER_AVAILABLE:
            self.session = cloudscraper.create_scraper()
            self._cloud = True
            logger.info("RequestsFetcher: using cloudscraper to bypass bot protection")
        else:
            self.session = requests.Session()
            self._cloud = False
            logger.warning("RequestsFetcher: cloudscraper not available, using plain requests (403s likely)")

        # Custom headers are only applied for plain requests. cloudscraper manages
        # its own User-Agent/TLS fingerprint, and overriding them can break it.
        self.headers = {
            'User-Agent': DEFAULT_USER_AGENT,
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.9',
            'Accept-Encoding': 'gzip, deflate, br',
            'DNT': '1',
            'Connection': 'keep-alive',
            'Upgrade-Insecure-Requests': '1',
            'Sec-Fetch-Dest': 'document',
            'Sec-Fetch-Mode': 'navigate',
            'Sec-Fetch-Site': 'none',
            'Sec-Fetch-User': '?1',
            'Cache-Control': 'max-age=0',
        }

    def _request_headers(self, referer: Optional[str]) -> Dict[str, str]:
        headers = {} if self._cloud else self.headers.copy()
        if referer:
            headers['Referer'] = referer
            headers['Origin'] = referer
        return headers or None

    def warm(self, domain_base: str) -> None:
        """Visit the base domain to establish cookies/session (best effort)."""
        try:
            self.session.get(domain_base, headers=self._request_headers(None),
                             timeout=10, allow_redirects=True)
            time.sleep(0.5)
        except requests.RequestException as e:
            logger.debug(f"RequestsFetcher warm-up failed for {domain_base}: {e}")

    def fetch(self, url: str, referer: Optional[str] = None,
              wait_selector: Optional[str] = None, wait_ms: Optional[int] = None,
              timeout: int = 30) -> Tuple[int, bytes, str]:
        # wait_selector/wait_ms are accepted for API parity with BrowserFetcher
        response = self.session.get(url, headers=self._request_headers(referer),
                                    timeout=timeout, allow_redirects=True)
        return response.status_code, response.content, str(response.url)

    def fetch_many(self, items, wait_selector=None, wait_ms=None, concurrency=None):
        """Serial fetch (the requests fallback does not parallelize)."""
        results = []
        for item in items:
            url, referer = item if isinstance(item, tuple) else (item, None)
            try:
                results.append(self.fetch(url, referer=referer))
            except requests.RequestException as e:
                logger.warning(f"RequestsFetcher error for {url}: {e}")
                results.append((0, None, url))
        return results

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:
            pass


# Wait for roster-specific content to render. A bare `table` is deliberately
# excluded: it matches stray page tables (nav/footer) in the initial HTML and
# would let the wait return before a Vue/JS roster mounts.
ROSTER_WAIT_SELECTOR = (
    'li.sidearm-roster-player, li.sidearm-list-card-item, '
    'li.roster-list-item, li.player-list-item, '
    '.roster-card-item, .s-person-card, table.sidearm-table'
)
PROFILE_WAIT_SELECTOR = (
    '.sidearm-roster-player-bio, table.sidearm-table, '
    '.sidearm-roster-player-field-label, '
    '[data-test-id="roster-bio-player-fields-component__ranked-field-label-value"]'
)


class BrowserFetcher:
    """Fetch pages by rendering them in a real headless Chromium via Playwright.

    One browser + context is launched on a dedicated asyncio loop (running in a
    background thread) and reused for the whole run. Pages are fetched
    concurrently, bounded by a semaphore, so many profile pages can render at
    once. Images/fonts/media are blocked, a short jittered delay plus limited
    retries keep the scraper polite and resilient. The public API is synchronous
    so the rest of the scraper stays simple.
    """

    def __init__(self, headless: bool = True, block_assets: bool = True,
                 min_delay: float = 0.3, max_delay: float = 0.8, retries: int = 2,
                 nav_timeout_ms: int = 30000, content_wait_ms: int = 2500,
                 max_concurrency: int = 6, max_per_host: int = 3,
                 executable_path: Optional[str] = None):
        self.min_delay = min_delay
        self.max_delay = max_delay
        self.retries = retries
        self.nav_timeout_ms = nav_timeout_ms
        self.content_wait_ms = content_wait_ms
        self.max_concurrency = max(1, max_concurrency)
        self.max_per_host = max(1, max_per_host)
        self.pages_fetched = 0
        self._host_sems: Dict[str, "asyncio.Semaphore"] = {}

        # Dedicated event loop on a background thread
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

        self._run(self._async_init(headless, block_assets, executable_path))
        logger.info(f"BrowserFetcher: launched headless Chromium (max_concurrency={self.max_concurrency})")

    # -- event loop plumbing --------------------------------------------------

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _run(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result()

    async def _async_init(self, headless, block_assets, executable_path) -> None:
        from playwright.async_api import async_playwright, TimeoutError as PWTimeout
        self._PWTimeout = PWTimeout
        self._pw = await async_playwright().start()
        launch_kwargs: Dict[str, Any] = {'headless': headless}
        if executable_path:
            launch_kwargs['executable_path'] = executable_path
        self._browser = await self._pw.chromium.launch(**launch_kwargs)
        self._context = await self._browser.new_context(
            user_agent=DEFAULT_USER_AGENT,
            viewport={'width': 1366, 'height': 900},
        )
        if block_assets:
            await self._context.route('**/*', self._route)

    @staticmethod
    async def _route(route):
        if route.request.resource_type in ('image', 'media', 'font'):
            await route.abort()
        else:
            await route.continue_()

    # -- fetching -------------------------------------------------------------

    def _host_sem(self, url: str) -> "asyncio.Semaphore":
        # Called only from the loop thread, so plain dict access is safe.
        host = urlparse(url).netloc
        sem = self._host_sems.get(host)
        if sem is None:
            sem = asyncio.Semaphore(self.max_per_host)
            self._host_sems[host] = sem
        return sem

    async def _fetch_one(self, sem, url, referer, wait_selector, wait_ms):
        host_sem = self._host_sem(url)
        async with sem, host_sem:
            if self.max_delay > 0:
                await asyncio.sleep(random.uniform(self.min_delay, self.max_delay))

            last_err = None
            for attempt in range(self.retries + 1):
                page = await self._context.new_page()
                try:
                    extra = {'referer': referer} if referer else {}
                    response = await page.goto(url, wait_until='domcontentloaded',
                                               timeout=self.nav_timeout_ms, **extra)
                    status = response.status if response else 200

                    # Best-effort bounded wait for content (never a hard tax)
                    if wait_selector:
                        try:
                            await page.wait_for_selector(wait_selector, timeout=wait_ms)
                        except self._PWTimeout:
                            pass

                    html = await page.content()
                    self.pages_fetched += 1
                    return (status, html, page.url)
                except Exception as e:
                    last_err = e
                    logger.warning(f"BrowserFetcher error ({attempt + 1}/{self.retries + 1}) for {url}: {e}")
                finally:
                    await page.close()

                if attempt < self.retries:
                    await asyncio.sleep(2 ** attempt)  # exponential backoff

            logger.error(f"BrowserFetcher failed for {url}: {last_err}")
            return (0, None, url)

    async def _fetch_many(self, items, wait_selector, wait_ms, concurrency):
        sem = asyncio.Semaphore(concurrency)
        tasks = [self._fetch_one(sem, url, referer, wait_selector, wait_ms)
                 for (url, referer) in items]
        return await asyncio.gather(*tasks)

    def fetch_many(self, items, wait_selector: Optional[str] = None,
                   wait_ms: Optional[int] = None, concurrency: Optional[int] = None):
        """Fetch many URLs concurrently.

        items: list of url strings or (url, referer) tuples.
        Returns a list of ``(status, html|None, final_url)`` aligned to input order.
        Older external callers may ignore the third element.
        """
        norm = [(i if isinstance(i, tuple) else (i, None)) for i in items]
        if not norm:
            return []
        wait_ms = self.content_wait_ms if wait_ms is None else wait_ms
        concurrency = self.max_concurrency if concurrency is None else max(1, concurrency)
        return self._run(self._fetch_many(norm, wait_selector, wait_ms, concurrency))

    def fetch(self, url: str, referer: Optional[str] = None,
              wait_selector: Optional[str] = ROSTER_WAIT_SELECTOR,
              wait_ms: Optional[int] = None) -> Tuple[int, Optional[str]]:
        return self.fetch_many([(url, referer)], wait_selector=wait_selector,
                               wait_ms=wait_ms, concurrency=1)[0]

    def warm(self, domain_base: str) -> None:
        # Navigation establishes cookies naturally; no separate warm-up needed.
        return

    async def _async_close(self) -> None:
        await self._context.close()
        await self._browser.close()
        await self._pw.stop()

    def close(self) -> None:
        try:
            self._run(self._async_close())
        except Exception:
            pass
        try:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=5)
        except Exception:
            pass


def build_fetcher(mode: str = 'auto', **browser_kwargs):
    """
    Construct a fetcher.

    mode:
        'browser'  - require Playwright browser rendering
        'requests' - use requests/cloudscraper only
        'auto'     - use the browser if Playwright is importable, else requests

    browser_kwargs are forwarded to BrowserFetcher (e.g. max_concurrency,
    min_delay, max_delay) and ignored by the requests fetcher.
    """
    if mode == 'requests':
        return RequestsFetcher()

    if mode in ('auto', 'browser'):
        try:
            return BrowserFetcher(**browser_kwargs)
        except Exception as e:
            if mode == 'browser':
                raise
            logger.warning(f"Falling back to requests fetcher (browser unavailable: {e})")
            return RequestsFetcher()

    logger.warning(f"Unknown fetch mode '{mode}', using auto")
    return build_fetcher('auto', **browser_kwargs)


# ============================================================================
# STANDARD SCRAPER
# ============================================================================

class StandardScraper:
    """Scraper for standard Sidearm Sports sites"""

    # Profile fields that roster pages frequently omit.  Previous school is
    # intentionally included: it remains blank when the official profile does
    # not list one, but a profile fetch is the only authoritative way to find
    # it for transfers.
    PROFILE_FIELDS = ('hometown', 'high_school', 'previous_school')

    def __init__(self, fetcher=None, fetch_mode: str = 'auto', profiles_mode: str = 'missing',
                 scrape_profiles: Optional[bool] = None, concurrency: int = 6,
                 per_host: int = 3, delay_min: float = 0.3, delay_max: float = 0.8):
        """Initialize scraper

        Args:
            fetcher: Optional pre-built fetcher (BrowserFetcher/RequestsFetcher)
            fetch_mode: 'auto' | 'browser' | 'requests' (used if fetcher is None)
            profiles_mode: 'missing' (fetch a profile when a target detail is
                missing), 'always', or 'never'
            scrape_profiles: Back-compat shim; True -> 'always', False -> 'never'
            concurrency: max concurrent page loads (global)
            per_host: max concurrent page loads per site
        """
        if scrape_profiles is not None:
            profiles_mode = 'always' if scrape_profiles else 'never'
        self.profiles_mode = profiles_mode

        if fetcher is not None:
            self.fetcher = fetcher
        else:
            self.fetcher = build_fetcher(
                fetch_mode, max_concurrency=concurrency, max_per_host=per_host,
                min_delay=delay_min, max_delay=delay_max,
            )

    def close(self) -> None:
        if self.fetcher:
            self.fetcher.close()

    @classmethod
    def _needs_profile(cls, player: Player) -> bool:
        """A player needs a profile fetch if any target detail is still empty."""
        return any(not getattr(player, f, '') for f in cls.PROFILE_FIELDS)

    @staticmethod
    def _referer_for(url: str) -> Optional[str]:
        return url.split('/sports')[0] if '/sports' in url else None

    def scrape_team(self, team_id: int, team_name: str, base_url: str, season: str,
                    division: str = "") -> TeamResult:
        """Scrape a single team (roster + profile enrichment)."""
        result = self.scrape_rosters(
            [{'ncaa_id': team_id, 'team': team_name, 'url': base_url}], season, division
        )[0]
        if result.status == 'ok':
            self.enrich_profiles(result.players)
        return result

    def scrape_rosters(self, teams: List[Dict], season: str, division: str = "") -> List[TeamResult]:
        """Fetch roster candidates concurrently and return one result per team.

        A 404, empty/unsupported page, or wrong-season page advances to the next
        known URL form. Bare current-roster URLs are accepted only with positive
        page-season evidence.
        """
        entries = []
        for team in teams:
            fmt = TeamConfig.get_url_format(team['ncaa_id'], team['url'])
            season_url = URLBuilder.build_roster_url(team['url'], season, fmt)
            base = team['url'].rstrip('/')
            resolved_url = team.get('roster_url', '')
            sidearm = (
                team.get('platform') in ('', 'sidearm')
                or '/sports/field-hockey' in base
                or '/sports/fhockey' in base
            )
            if int(season) < int(DEFAULT_SEASON):
                candidates = URLBuilder.past_season_urls(resolved_url or base, season)
            elif resolved_url and not sidearm:
                candidates = [resolved_url]
            else:
                candidates = [
                    resolved_url,
                    season_url,
                    base + f'/roster/season/{season}',
                    base + '/roster',
                    base + '/roster.aspx',
                ]
            # Preserve order while avoiding duplicate URLs from custom inputs.
            candidates = list(dict.fromkeys(url for url in candidates if url))
            requested_url = candidates[0]
            entries.append({
                'team': team,
                'requested_url': requested_url,
                'candidates': candidates,
                'candidate_index': 0,
                'result': None,
            })

        pending = list(range(len(entries)))
        while pending:
            items = []
            for index in pending:
                entry = entries[index]
                source_url = entry['candidates'][entry['candidate_index']]
                team = entry['team']
                items.append((source_url, self._referer_for(team['url']) or team['url']))
            logger.info(f"Fetching {len(items)} roster page(s)")
            fetched = self.fetcher.fetch_many(items, wait_selector=ROSTER_WAIT_SELECTOR)
            next_pending = []
            for index, fetched in zip(pending, fetched):
                entry = entries[index]
                team = entry['team']
                requested_url = entry['candidates'][entry['candidate_index']]
                status, html = fetched[0], fetched[1]
                final_url = fetched[2] if len(fetched) > 2 else requested_url
                result = self._parse_roster_result(
                    team, season, team.get('division', division), status, html,
                    entry['requested_url'], final_url,
                )
                # A trailing 404 from a synthetic URL must not hide a more
                # informative earlier outcome, such as an unparsed real page.
                if entry['result'] is None or not (
                    result.status == 'http_error' and result.detail == 'HTTP 404'
                ):
                    entry['result'] = result
                retryable = result.status in {
                    'empty', 'unsupported', 'season_mismatch', 'season_unverified'
                } or (result.status == 'http_error' and result.detail == 'HTTP 404')
                if retryable and entry['candidate_index'] + 1 < len(entry['candidates']):
                    entry['candidate_index'] += 1
                    next_pending.append(index)
            pending = next_pending

        return [entry['result'] for entry in entries]

    @staticmethod
    def _detect_platform(html) -> str:
        if html.select_one('td[data-field="number"], th[data-field="first_name: :last_name"]'):
            return 'prestosports'
        if html.select_one(
            'li.sidearm-roster-player, [class*="sidearm-roster"], '
            '[class*="roster-list"], [class*="roster-card"], .s-person-card'
        ):
            return 'sidearm'
        if html.find('table'):
            return 'table'
        return 'unknown'

    def _parse_roster_result(self, team: Dict, season: str, division: str,
                             status: int, html: Optional[str], requested_url: str = '',
                             source_url: str = '') -> TeamResult:
        team_name = team['team']
        provenance = {
            'fetched_at': utc_now(),
            'requested_url': requested_url,
            'source_url': source_url,
        }
        if status != 200 or not html:
            logger.warning(f"Failed to retrieve {team_name} - Status: {status}")
            return TeamResult(
                players=[], status='http_error', detail=f"HTTP {status}", **provenance
            )

        soup = BeautifulSoup(html, 'html.parser')
        verification = SeasonVerifier.classify(soup, season)
        path = urlparse(source_url).path.rstrip('/')
        next_year = str(int(season) + 1)
        season_qualified = (
            path.endswith(f'/roster/{season}')
            or path.endswith(f'/roster/season/{season}')
            or path.endswith(f'/{season}-{next_year[-2:]}')
            or f'/{season}-{next_year}/' in path
            or f'/{season}-{next_year[-2:]}/' in path
            or bool(re.search(rf'[?&](?:season|year)={season}(?:&|$)', source_url))
        )
        provenance['season_verification'] = verification
        if verification == 'mismatch':
            logger.warning(f"Season mismatch for {team_name}: {source_url}")
            return TeamResult(
                players=[], status='season_mismatch',
                detail=f'page does not identify the {season} season', **provenance
            )
        if verification == 'unknown' and not season_qualified:
            logger.warning(f"Season unverified for {team_name}: {source_url}")
            return TeamResult(
                players=[], status='season_unverified',
                detail=f'current-roster URL has no positive {season} season evidence',
                **provenance,
            )
        if verification == 'unknown':
            provenance['season_verification'] = 'url_only'

        players = self._extract_players(
            soup, team['ncaa_id'], team_name, season, division, source_url or team['url']
        )
        platform = self._detect_platform(soup)
        if platform == 'unknown':
            platform = team.get('platform') or 'unknown'
        provenance['platform'] = platform
        if not players:
            supported_empty = platform in {'sidearm', 'table'}
            result_status = 'empty' if supported_empty else 'unsupported'
            detail = 'no players parsed' if supported_empty else f'no supported roster markup found for {platform}'
            logger.warning(f"{team_name}: {detail}")
            return TeamResult(players=[], status=result_status, detail=detail, **provenance)

        logger.info(f"OK {team_name}: Found {len(players)} players")
        return TeamResult(players=players, status='ok', **provenance)

    def enrich_profiles(self, players: List[Player]) -> None:
        """
        Concurrently fetch profile pages for the given players (in place),
        subject to profiles_mode. Fetches are bounded by the fetcher's global
        and per-host concurrency caps.
        """
        if self.profiles_mode == 'never':
            return

        targets = [p for p in players if p.url and
                   (self.profiles_mode == 'always' or self._needs_profile(p))]
        if not targets:
            return

        logger.info(f"Enriching {len(targets)} player profile(s)")
        items = [(p.url, self._referer_for(p.url)) for p in targets]
        results = self.fetcher.fetch_many(items, wait_selector=PROFILE_WAIT_SELECTOR)

        for player, fetched in zip(targets, results):
            status, html = fetched[0], fetched[1]
            if status == 200 and html:
                try:
                    parse_player_profile(BeautifulSoup(html, 'html.parser'), player)
                except Exception as e:
                    logger.warning(f"Error parsing profile for {player.name}: {e}")
            else:
                logger.warning(f"Failed to fetch profile for {player.name}: {status}")

    def _extract_prestosports(self, html, team_id: int, team_name: str, season: str,
                              division: str, base_url: str) -> List[Player]:
        """Extract PrestoSports roster rows using their semantic data fields."""
        players = []

        def cell_text(cell) -> str:
            if cell is None:
                return ''
            fragment = BeautifulSoup(str(cell), 'html.parser')
            for label in fragment.select('.label'):
                label.decompose()
            return FieldExtractors.clean_text(fragment.get_text(' ', strip=True))

        for row in html.find_all('tr'):
            number_cell = row.find('td', attrs={'data-field': 'number'})
            name_cell = row.find('th', attrs={'data-field': 'first_name: :last_name'})
            if not number_cell or not name_cell:
                continue
            jersey = re.sub(r'\s*/\s*', '/', cell_text(number_cell))
            # Keep dual numbers ("77/12") as listed, as the other layouts do.
            if not re.fullmatch(r'\d{1,2}/\d{1,2}', jersey):
                jersey = FieldExtractors.extract_jersey_number(jersey)
            profile = name_cell.find('a', href=re.compile(r'/bios/'))
            if not jersey or not profile:
                continue
            name = FieldExtractors.clean_text(profile.get_text(' ', strip=True))
            if not name:
                continue
            hometown_cell = row.find(attrs={'data-field': re.compile(r'^hometown\b')})
            hometown, high_school = FieldExtractors.extract_hometown_parts(cell_text(hometown_cell))
            previous_school = cell_text(row.find(attrs={'data-field': 'college'}))
            # A "Hometown/Previous School" column mixes high schools and transfers'
            # colleges. A bare "... College" is often a secondary school abroad.
            if (not previous_school and hometown_cell is not None
                    and 'previous' in hometown_cell.get('data-label', '').lower()
                    and re.search(r'^University of\b|\b(?:University|Community College)$', high_school)):
                high_school, previous_school = '', high_school
            players.append(Player(
                team_id=team_id,
                team=team_name,
                season=season,
                division=division,
                jersey=jersey,
                name=name,
                position=FieldExtractors.extract_position(
                    cell_text(row.find(attrs={'data-field': 'position'}))
                ),
                height=FieldExtractors.extract_height(
                    cell_text(row.find(attrs={'data-field': 'height'}))
                ),
                year=FieldExtractors.normalize_academic_year(
                    cell_text(row.find(attrs={'data-field': 'year'}))
                ),
                major=cell_text(row.find(attrs={'data-field': 'major'})),
                hometown=hometown,
                high_school=high_school,
                previous_school=previous_school,
                url=urljoin(base_url.rstrip('/') + '/', profile.get('href', '')),
            ))
        return players

    def _extract_prestosports_player_cards(self, html, team_id: int, team_name: str,
                                           season: str, division: str, base_url: str) -> List[Player]:
        """Extract PrestoSports headshot-card layouts with structured bio lists."""
        players = []
        for card in html.select('.player-card'):
            profile = card.select_one("a[href*='/bios/']")
            if not profile:
                continue
            number = card.select_one('.number, .jersey-number')
            name_block = card.select_one('.pl-name') or card.select_one('.bio-card-name-and-year .name')
            name = FieldExtractors.clean_text(
                (name_block or profile).get_text(' ', strip=True))
            if not name:
                continue
            player = Player(
                team_id=team_id,
                team=team_name,
                season=season,
                division=division,
                jersey=FieldExtractors.extract_jersey_number(
                    (number.get_text(' ', strip=True) if number else '')),
                name=name,
                url=urljoin(base_url.rstrip('/') + '/', profile.get('href', '')),
            )
            bio = card.select_one('.bio-data')
            if bio:
                for item in bio.find_all('li'):
                    text = FieldExtractors.clean_text(item.get_text(' ', strip=True))
                    match = re.match(r'^([A-Za-z0-9 ./_-]+?)\s*:\s*(.+)$', text)
                    if not match:
                        continue
                    label, value = match.groups()
                    key = re.sub(r'[^\w]', '', label.casefold())
                    if key in {'position', 'pos'}:
                        player.position = FieldExtractors.extract_position(value)
                    elif key in {'class', 'year'}:
                        player.year = FieldExtractors.normalize_academic_year(value)
                    elif key in {'height', 'ht'}:
                        player.height = FieldExtractors.extract_height(value)
                    elif key == 'hometown':
                        player.hometown = value
                    elif key in {'highschool', 'highschool2'}:
                        player.high_school = value
                    elif key.startswith('previous'):
                        player.previous_school = value
                    elif key == 'major':
                        player.major = value
            bio_text = FieldExtractors.clean_text(
                card.select_one('.bio-attr-short').get_text(' ', strip=True)
                if card.select_one('.bio-attr-short') else '')
            if not player.position and bio_text:
                player.position = FieldExtractors.extract_position(bio_text)
            if not player.height and bio_text:
                player.height = FieldExtractors.extract_height(bio_text)
            if not player.year and bio_text:
                player.year = FieldExtractors.normalize_academic_year(bio_text)
            if not player.hometown:
                player.hometown, player.high_school = FieldExtractors.extract_hometown_parts(bio_text)
            players.append(player)
        return players

    def _extract_prestosports_header_table(self, html, team_id: int, team_name: str,
                                           season: str, division: str, base_url: str) -> List[Player]:
        """Extract older PrestoSports table rosters without ``data-field`` attrs."""
        players = []

        def cell_text(cell) -> str:
            if cell is None:
                return ''
            fragment = BeautifulSoup(str(cell), 'html.parser')
            for label in fragment.select('.label'):
                label.decompose()
            return FieldExtractors.clean_text(fragment.get_text(' ', strip=True))

        for table in html.find_all('table'):
            header_cells = table.find_all('th', scope='col')
            labels = [FieldExtractors.clean_text(th.get_text(' ', strip=True)).lower()
                      for th in header_cells]
            if not any('name' in label for label in labels):
                continue
            if not any(('hometown' in label or 'high school' in label) for label in labels):
                continue
            header_index = next(i for i, label in enumerate(labels) if 'name' in label)

            for row in table.find_all('tr'):
                name_cell = row.find('th', scope='row')
                profile = name_cell.find('a', href=re.compile(r'/bios/')) if name_cell else None
                if not name_cell or not profile:
                    continue
                name = FieldExtractors.clean_text(profile.get_text(' ', strip=True))
                if not name:
                    continue
                tail_cells = row.find_all(['td', 'th'])
                tail_cells = tail_cells[tail_cells.index(name_cell) + 1:]
                tail_labels = labels[header_index + 1:]
                if len(tail_cells) < len(tail_labels):
                    continue
                values = dict(zip(tail_labels, tail_cells))
                jersey_cells = [cell for label, cell in zip(labels, row.find_all(['td', 'th']))
                                if ('no.' in label or 'jersey' in label or '#' in label
                                    or label == 'number') and cell is not name_cell
                                and re.fullmatch(r'\d{1,2}', cell_text(cell) or '')]
                jersey = cell_text(jersey_cells[0]) if jersey_cells else ''
                hometown_text = cell_text(next(
                    (cell for label, cell in values.items()
                     if 'hometown' in label or 'high school' in label), None))
                hometown, high_school = FieldExtractors.extract_hometown_parts(hometown_text)
                previous_school = cell_text(next(
                    (cell for label, cell in values.items()
                     if 'previous' in label and 'hometown' not in label), None))
                # A combined "Hometown/Previous School" column lists a college for transfers.
                if (not previous_school
                        and any('hometown' in label and 'previous' in label for label in values)
                        and re.search(r'^(?:University of|UMass)\b|\b(?:University|College)$',
                                      high_school)):
                    high_school, previous_school = '', high_school
                players.append(Player(
                    team_id=team_id,
                    team=team_name,
                    season=season,
                    division=division,
                    jersey=FieldExtractors.extract_jersey_number(jersey),
                    name=name,
                    position=FieldExtractors.extract_position(
                        cell_text(values.get(next((label for label in values if 'pos' in label or 'position' in label), ''), None))
                    ),
                    height=FieldExtractors.extract_height(
                        cell_text(values.get(next((label for label in values if 'ht.' in label or label.startswith('ht') or 'height' in label), ''), None))
                    ),
                    year=FieldExtractors.normalize_academic_year(
                        cell_text(values.get(next((label for label in values if 'yr' in label or 'year' in label or label.startswith('cl')), ''), None))
                    ),
                    major=cell_text(values.get(next((label for label in values if 'major' in label), ''), None)).strip(' /'),
                    hometown=hometown,
                    high_school=high_school,
                    previous_school=previous_school,
                    url=urljoin(base_url.rstrip('/') + '/', profile.get('href', '')),
                ))
        return players

    def _extract_players(self, html, team_id: int, team_name: str, season: str,
                         division: str, base_url: str) -> List[Player]:
        """Extract players from HTML"""
        players = []

        # Find all player list items (classic Sidearm pattern)
        roster_items = html.find_all('li', class_='sidearm-roster-player')

        if not roster_items:
            # Modern Sidearm layouts replaced the classic markup on many sites.
            # Try each newer layout, then fall back to a generic table.
            for extractor in (self._extract_prestosports, self._extract_prestosports_player_cards,
                              self._extract_prestosports_header_table,
                              self._extract_list_card_items,
                              self._extract_list_items, self._extract_player_list_items,
                              self._extract_card_items, self._extract_person_cards):
                players = extractor(html, team_id, team_name, season, division, base_url)
                if players:
                    return players
            logger.warning(f"No roster items found for {team_name} (expected class='sidearm-roster-player')")
            # Try table-based format
            return self._extract_players_from_table(html, team_id, team_name, season, division, base_url)

        for item in roster_items:
            try:
                # Jersey number
                jersey_elem = item.find('span', class_='sidearm-roster-player-jersey-number')
                jersey = FieldExtractors.clean_text(jersey_elem.get_text()) if jersey_elem else ''

                # Name and URL
                name_elem = item.find('h3') or item.find('h2')
                if name_elem:
                    name_link = name_elem.find('a', href=True)
                    if name_link:
                        name = FieldExtractors.clean_text(name_link.get_text())
                        profile_url = self._absolute_url(base_url, name_link['href'])
                    else:
                        name = FieldExtractors.clean_text(name_elem.get_text())
                        profile_url = ''
                else:
                    name = ''
                    profile_url = ''

                # Position, Year, Hometown (from meta fields)
                position = ''
                year = ''
                hometown = ''
                high_school = ''
                height = ''

                meta_fields = item.find_all('div', class_='sidearm-roster-player-custom-fields')
                for meta in meta_fields:
                    label_elem = meta.find('span', class_='sidearm-roster-player-custom-field-label')
                    value_elem = meta.find('span', class_='sidearm-roster-player-custom-field-value')

                    if label_elem and value_elem:
                        label = FieldExtractors.clean_text(label_elem.get_text())
                        value = FieldExtractors.clean_text(value_elem.get_text())
                        field_name = FieldExtractors.match_bio_label(label)

                        if field_name == 'position':
                            position = FieldExtractors.extract_position(value)
                        elif field_name == 'year':
                            year = FieldExtractors.normalize_academic_year(value)
                        elif field_name == 'hometown':
                            hometown, hs = FieldExtractors.extract_hometown_parts(value)
                            if hs:
                                high_school = hs
                        elif field_name == 'high_school':
                            high_school = value
                        elif field_name == 'height':
                            height = FieldExtractors.extract_height(value)

                player = Player(
                    team_id=team_id,
                    team=team_name,
                    season=season,
                    division=division,
                    name=name,
                    jersey=jersey,
                    position=position,
                    height=height,
                    year=year,
                    hometown=hometown,
                    high_school=high_school,
                    url=profile_url,
                )
                self._apply_classic_fields(player, item)

                players.append(player)

            except Exception as e:
                logger.warning(f"Error parsing player in {team_name}: {e}")
                continue

        return players

    # Classic Sidearm templates name each bio field in its CSS class. Values are
    # often repeated for mobile/desktop, so only the first nonblank one is used.
    _CLASSIC_FIELDS = (
        ('sidearm-roster-player-academic-year', 'Class'),
        ('sidearm-roster-player-height', 'Height'),
        ('sidearm-roster-player-hometown', 'Hometown'),
        ('sidearm-roster-player-highschool', 'High School'),
        ('sidearm-roster-player-previous-school', 'Previous School'),
        ('sidearm-roster-player-major', 'Major'),
        ('sidearm-roster-player-player-major', 'Major'),
    )

    @classmethod
    def _apply_classic_fields(cls, player: Player, item) -> None:
        """Fill still-empty fields from class-named classic Sidearm elements."""
        for css_class, label in cls._CLASSIC_FIELDS:
            for element in item.find_all(class_=css_class):
                value = FieldExtractors.clean_text(element.get_text())
                if value:
                    FieldExtractors.apply_bio_field(player, label, value)
                    break
        if not player.position:
            wrapper = item.find(class_='sidearm-roster-player-position')
            element = item.find(class_='sidearm-roster-player-position-short') or wrapper and (
                wrapper.find(class_='sidearm-roster-player-position-long-short')
                or wrapper.find(class_='text-bold')
            )
            if element:
                parts = [FieldExtractors.extract_position(part)
                         for part in FieldExtractors.clean_text(element.get_text()).split('/')]
                player.position = '/'.join(dict.fromkeys(part for part in parts if part))

    @staticmethod
    def _absolute_url(base_url: str, href: str) -> str:
        """Resolve a possibly-relative href against the roster page URL.

        Uses urljoin so the scheme/host/port are preserved correctly (more
        robust than reconstructing the host by hand).
        """
        if not href:
            return ''
        return urljoin(base_url if base_url.endswith('/') else base_url + '/', href)

    def _extract_list_items(self, html, team_id, team_name, season, division, base_url):
        """Extract players from the modern Sidearm list layout.

        Player is ``li.roster-list-item``; the name/profile link is
        ``a.roster-list-item__title`` and each bio field is a
        ``roster-player-list-profile-field`` element whose ``--modifier`` class
        (e.g. ``--class-level``, ``--position``, ``--hometown``) names the field.
        """
        players = []
        for item in html.find_all('li', class_='roster-list-item'):
            try:
                jersey_elem = item.find(class_='roster-list-item__jersey-number')
                jersey = FieldExtractors.extract_jersey_number(
                    FieldExtractors.clean_text(jersey_elem.get_text())) if jersey_elem else ''
                # Coaches/staff share this markup but carry no jersey number.
                if not jersey:
                    continue

                name_link = item.find('a', class_='roster-list-item__title', href=True)
                if not name_link:
                    continue
                name = FieldExtractors.clean_text(name_link.get_text())
                profile_url = self._absolute_url(base_url, name_link['href'])

                player = Player(team_id=team_id, team=team_name, season=season,
                                division=division, name=name, jersey=jersey, url=profile_url)

                for fld in item.find_all(class_='roster-player-list-profile-field'):
                    modifier = next((c.split('--', 1)[1] for c in (fld.get('class') or [])
                                     if '--' in c), '')
                    if modifier:
                        FieldExtractors.apply_bio_field(player, modifier.replace('-', ' '),
                                                        fld.get_text())
                players.append(player)
            except Exception as e:
                logger.warning(f"Error parsing list item in {team_name}: {e}")
        return players

    def _extract_list_card_items(self, html, team_id, team_name, season, division, base_url):
        """Extract players from Sidearm's ``li.sidearm-list-card-item`` template."""
        players = []
        for item in html.find_all('li', class_='sidearm-list-card-item'):
            link = item.find('a', class_='sidearm-roster-player-name', href=True)
            jersey_elem = item.find(class_='sidearm-roster-player-jersey')
            jersey = FieldExtractors.extract_jersey_number(
                FieldExtractors.clean_text(jersey_elem.get_text())) if jersey_elem else ''
            # Coaches/staff share this markup but carry no jersey number.
            if not link or not jersey:
                continue
            player = Player(
                team_id=team_id, team=team_name, season=season, division=division,
                name=FieldExtractors.clean_text(link.get_text(' ')), jersey=jersey,
                url=self._absolute_url(base_url, link['href']),
            )
            self._apply_classic_fields(player, item)
            players.append(player)
        return players

    def _extract_player_list_items(self, html, team_id, team_name, season, division, base_url):
        """Extract players from the newest Sidearm list layout.

        Player is ``li.player-list-item``; name/profile link is
        ``a.player-list-item__title-link``, jersey is
        ``.player-list-item__jersey-number``, position is
        ``.player-list-item__position``, and each remaining bio field is a
        ``span.profile-field-content`` (title/value) pair. Seen on gopsusports
        and other sites' season rosters (``/roster/season/<year>``).
        """
        players = []
        for item in html.find_all('li', class_='player-list-item'):
            try:
                jersey_elem = item.find(class_='player-list-item__jersey-number')
                jersey = FieldExtractors.extract_jersey_number(
                    FieldExtractors.clean_text(jersey_elem.get_text())) if jersey_elem else ''
                # Coaches/staff share this markup but carry no jersey number.
                if not jersey:
                    continue

                name_link = (item.find('a', class_='player-list-item__title-link', href=True)
                             or item.find('a', class_='player-list-item__title', href=True))
                if not name_link:
                    continue
                name = FieldExtractors.clean_text(name_link.get_text())
                profile_url = self._absolute_url(base_url, name_link['href'])

                player = Player(team_id=team_id, team=team_name, season=season,
                                division=division, name=name, jersey=jersey, url=profile_url)

                pos_elem = item.find(class_='player-list-item__position')
                if pos_elem:
                    raw_pos = FieldExtractors.clean_text(pos_elem.get_text())
                    player.position = raw_pos if '/' in raw_pos else \
                        (FieldExtractors.extract_position(raw_pos) or raw_pos)

                for field_el in item.find_all(class_='profile-field-content'):
                    label_el = field_el.find(class_='profile-field-content__title')
                    value_el = field_el.find(class_='profile-field-content__value')
                    if label_el and value_el:
                        FieldExtractors.apply_bio_field(player, label_el.get_text(),
                                                        value_el.get_text())
                players.append(player)
            except Exception as e:
                logger.warning(f"Error parsing player list item in {team_name}: {e}")
        return players

    def _extract_card_items(self, html, team_id, team_name, season, division, base_url):
        """Extract players from the modern Sidearm card layout.

        Player is ``.roster-card-item``; name is ``a.roster-card-item__title-link``,
        position (which may be multi-position, e.g. ``M/F``) is
        ``.roster-card-item__position``, and remaining bio fields are
        ``span.profile-field-content`` (title/value) pairs.
        """
        players = []
        for item in html.find_all(class_='roster-card-item'):
            try:
                # Name/profile link: sites use either __title-link or the
                # __title--link modifier on the title anchor.
                name_link = (item.find('a', class_='roster-card-item__title-link', href=True)
                             or item.find('a', class_='roster-card-item__title--link', href=True)
                             or item.find('a', class_='roster-card-item__title', href=True))
                if not name_link:
                    continue
                name = FieldExtractors.clean_text(name_link.get_text())
                profile_url = self._absolute_url(base_url, name_link['href'])

                # Jersey lives under one of several class names across variants.
                jersey_elem = item.find(class_=['roster-card-item__jersey-number',
                                                'roster-card-jersey-number',
                                                'roster-card-item__number'])
                jersey = FieldExtractors.extract_jersey_number(
                    FieldExtractors.clean_text(jersey_elem.get_text())) if jersey_elem else ''
                # Coaches/staff share this markup but carry no jersey number.
                if not jersey:
                    continue

                player = Player(team_id=team_id, team=team_name, season=season,
                                division=division, name=name, jersey=jersey, url=profile_url)

                pos_elem = item.find(class_='roster-card-item__position')
                if pos_elem:
                    raw_pos = FieldExtractors.clean_text(pos_elem.get_text())
                    # Preserve multi-position codes (e.g. "D/M"); normalize a
                    # single full-word/abbrev position (e.g. "Back" -> "D").
                    player.position = raw_pos if '/' in raw_pos else \
                        (FieldExtractors.extract_position(raw_pos) or raw_pos)

                # Field markup A: span.profile-field-content (title/value pairs).
                for field_el in item.find_all(class_='profile-field-content'):
                    label_el = field_el.find(class_='profile-field-content__title')
                    value_el = field_el.find(class_='profile-field-content__value')
                    if label_el and value_el:
                        FieldExtractors.apply_bio_field(player, label_el.get_text(),
                                                        value_el.get_text())

                # Field markup B: div.roster-player-card-profile-field, where a
                # field is either labeled (__label + __value) or a run of
                # unlabeled, order-independent __value spans (height, class).
                for field_el in item.find_all(class_='roster-player-card-profile-field'):
                    label_el = field_el.find(class_='roster-player-card-profile-field__label')
                    values = field_el.find_all(class_='roster-player-card-profile-field__value')
                    if label_el:
                        for v in values:
                            FieldExtractors.apply_bio_field(player, label_el.get_text(), v.get_text())
                    else:
                        for v in values:
                            self._apply_unlabeled_value(player, v.get_text())

                # Field markup C: div.roster-card-component__profile-box holding
                # bare, unlabeled <strong>/<span> values (position, class, then
                # hometown, high school) in document order.
                for box in item.find_all(class_='roster-card-component__profile-box'):
                    for v in box.find_all(['strong', 'span']):
                        self._apply_unlabeled_value(player, v.get_text())
                players.append(player)
            except Exception as e:
                logger.warning(f"Error parsing card item in {team_name}: {e}")
        return players

    @staticmethod
    def _apply_unlabeled_value(player: Player, value: str) -> None:
        """Classify an unlabeled, order-dependent roster value by its content.

        Card layouts that omit field labels render values (height, class,
        position, hometown, high school) as bare spans. Each is classified by
        shape and written only to a still-empty field.
        """
        value = FieldExtractors.clean_text(value)
        if not value:
            return
        # Height, e.g. 5'5" / 1.72m
        if not player.height and FieldExtractors.extract_height(value):
            player.height = FieldExtractors.extract_height(value)
            return
        # Academic year, e.g. "Junior", "4th Year"
        if not player.year and FieldExtractors.looks_like_year(value):
            player.year = FieldExtractors.normalize_academic_year(value)
            return
        # Position: a short, comma-free code/word (e.g. "Defender", "D/M")
        if not player.position and ',' not in value and len(value) <= 20:
            pos = FieldExtractors.extract_position(value)
            if pos:
                player.position = value if '/' in value else pos
                return
        # Hometown: "City, State" style (contains a comma)
        if not player.hometown and ',' in value:
            hometown, hs = FieldExtractors.extract_hometown_parts(value)
            if hometown:
                player.hometown = hometown
            if hs and not player.high_school:
                player.high_school = hs
            return
        # High school: a leftover value that follows a hometown in the same group
        if not player.high_school and player.hometown:
            player.high_school = value

    def _extract_person_cards(self, html, team_id, team_name, season, division, base_url):
        """Extract players from the Sidearm ``s-person-card`` design-system layout.

        Only cards inside ``.c-rosterpage__players`` are players (coaches and
        support staff use the same card elsewhere on the page). Each bio field is
        an element with an inner ``.sr-only`` label followed by the value text.
        """
        container = html.find(class_='c-rosterpage__players') or html
        players = []
        seen = set()
        for item in container.find_all(class_='s-person-card'):
            try:
                name_link = item.find('a', href=True)
                heading = item.find('h3')
                if not (name_link and heading):
                    continue
                name = FieldExtractors.clean_text(heading.get_text())
                profile_url = self._absolute_url(base_url, name_link['href'])
                if profile_url in seen:
                    continue
                seen.add(profile_url)

                # This card design is shared by players and staff (coaches,
                # support). Players carry a jersey-number stamp; staff do not, so
                # a missing jersey number is the signal to skip a non-player card.
                stamp = item.find(class_='s-stamp__text')
                jersey = FieldExtractors.extract_jersey_number(
                    FieldExtractors.clean_text(self._text_without_sr_only(stamp))) if stamp else ''
                if not jersey:
                    continue

                player = Player(team_id=team_id, team=team_name, season=season,
                                division=division, name=name, jersey=jersey, url=profile_url)

                # Each bio field is a leaf element carrying its own .sr-only
                # label; several such leaves may share a container (hometown,
                # last school, major), so read the label from each leaf. Labels
                # apply_bio_field does not recognize (jersey, social links) are
                # ignored, so a blanket sweep of sr-only labels is safe.
                for label_el in item.find_all(class_='sr-only'):
                    leaf = label_el.parent
                    if leaf is None:
                        continue
                    value = self._text_without_sr_only(leaf)
                    FieldExtractors.apply_bio_field(player, label_el.get_text(), value)
                players.append(player)
            except Exception as e:
                logger.warning(f"Error parsing person card in {team_name}: {e}")
        return players

    @staticmethod
    def _text_without_sr_only(element) -> str:
        """Return an element's text with any nested ``.sr-only`` labels removed."""
        clone = BeautifulSoup(str(element), 'html.parser')
        for sr in clone.find_all(class_='sr-only'):
            sr.decompose()
        return FieldExtractors.clean_text(clone.get_text())

    @staticmethod
    def _row_is_header(row) -> bool:
        """A row is a header if it has <th> cells and no <td> cells."""
        return bool(row.find('th')) and not row.find('td')

    def _extract_players_from_table(self, html, team_id: int, team_name: str, season: str,
                                    division: str, base_url: str) -> List[Player]:
        """Extract players from table-based roster"""
        players = []

        # Find roster table (prefer the Sidearm table class)
        table = html.find('table', class_='sidearm-table')
        if not table:
            table = html.find('table')

        if not table:
            logger.warning(f"No table found for {team_name}")
            return players

        # Find header row to map columns
        header_row = table.find('thead')
        if header_row:
            header_row = header_row.find('tr') or header_row
        else:
            header_row = table.find('tr')

        if not header_row:
            logger.warning(f"No header row found in table for {team_name}")
            return players

        # Map column indices
        headers = [FieldExtractors.clean_text(th.get_text()) for th in header_row.find_all(['th', 'td'])]
        headers_lower = [h.lower() for h in headers]
        # Use the shared bio-label matcher so table headers (e.g. "Cl.", "Ht.")
        # resolve the same way as profile labels.
        bio_fields = [FieldExtractors.match_bio_label(h) for h in headers]

        def field_idx(field_name):
            return next((i for i, f in enumerate(bio_fields) if f == field_name), None)

        name_idx = next((i for i, h in enumerate(headers_lower) if 'name' in h), None)
        jersey_idx = next((i for i, h in enumerate(headers_lower)
                           if '#' in h or 'number' in h or 'jersey' in h), None)
        pos_idx = field_idx('position')
        year_idx = field_idx('year')
        height_idx = field_idx('height')
        hometown_idx = field_idx('hometown')
        hs_idx = field_idx('high_school')

        # Extract rows. Only skip the first row if it is actually a header
        # (fixes the previous bug that unconditionally dropped the first player).
        tbody = table.find('tbody') or table
        rows = tbody.find_all('tr')
        if rows and self._row_is_header(rows[0]):
            rows = rows[1:]

        for row in rows:
            cols = row.find_all(['td', 'th'])
            if len(cols) < 2:
                continue

            try:
                # Name and URL
                name = ''
                profile_url = ''
                if name_idx is not None and name_idx < len(cols):
                    name_cell = cols[name_idx]
                    name_link = name_cell.find('a', href=True)
                    if name_link:
                        name = FieldExtractors.clean_text(name_link.get_text())
                        profile_url = self._absolute_url(base_url, name_link['href'])
                    else:
                        name = FieldExtractors.clean_text(name_cell.get_text())

                # Jersey
                jersey = ''
                if jersey_idx is not None and jersey_idx < len(cols):
                    jersey = FieldExtractors.clean_text(cols[jersey_idx].get_text())
                    jersey = FieldExtractors.extract_jersey_number(jersey) or jersey

                # Position
                position = ''
                if pos_idx is not None and pos_idx < len(cols):
                    position = FieldExtractors.extract_position(FieldExtractors.clean_text(cols[pos_idx].get_text()))

                # Year
                year = ''
                if year_idx is not None and year_idx < len(cols):
                    year = FieldExtractors.normalize_academic_year(FieldExtractors.clean_text(cols[year_idx].get_text()))

                # Height
                height = ''
                if height_idx is not None and height_idx < len(cols):
                    height_text = FieldExtractors.clean_text(cols[height_idx].get_text())
                    height = FieldExtractors.extract_height(height_text) or height_text

                # Hometown
                hometown = ''
                high_school = ''
                if hometown_idx is not None and hometown_idx < len(cols):
                    hometown_text = FieldExtractors.clean_text(cols[hometown_idx].get_text())
                    hometown, hs = FieldExtractors.extract_hometown_parts(hometown_text)
                    if hs:
                        high_school = hs

                # High School
                if hs_idx is not None and hs_idx < len(cols):
                    high_school = FieldExtractors.clean_text(cols[hs_idx].get_text())

                # Skip empty rows (e.g. layout/spacer rows, or a wrong-sport
                # fallback table with no roster data). A real player row always
                # has at least a name or a jersey number.
                if not name and not jersey:
                    continue

                player = Player(
                    team_id=team_id,
                    team=team_name,
                    season=season,
                    division=division,
                    name=name,
                    jersey=jersey,
                    position=position,
                    height=height,
                    year=year,
                    hometown=hometown,
                    high_school=high_school,
                    url=profile_url,
                )

                players.append(player)

            except Exception as e:
                logger.warning(f"Error parsing row in {team_name}: {e}")
                continue

        return players


# ============================================================================
# ROSTER MANAGER
# ============================================================================

class RosterManager:
    """Manages batch scraping of rosters with error tracking and caching."""

    def __init__(self, season: str = DEFAULT_SEASON, output_dir: str = None,
                 profiles_mode: str = 'missing', fetch_mode: str = 'auto',
                 concurrency: int = 6, per_host: int = 3,
                 delay_min: float = 0.3, delay_max: float = 0.8):
        self.season = normalize_season(season)
        self.output_dir = Path(output_dir) if output_dir else (REPO_ROOT / 'data' / 'raw')
        self.concurrency = max(1, concurrency)
        self.scraper = StandardScraper(
            fetch_mode=fetch_mode, profiles_mode=profiles_mode,
            concurrency=concurrency, per_host=per_host,
            delay_min=delay_min, delay_max=delay_max,
        )

        # Error tracking
        self.zero_player_teams = []
        self.failed_teams = []
        self.successful_teams = []

    def load_teams(self, csv_path: str) -> List[Dict]:
        """Load and validate teams, including their per-row division."""
        teams = load_team_manifest(
            csv_path, require_division=self.season >= '2026', season=self.season
        )
        logger.info(f"Loaded {len(teams)} teams")
        return teams

    def _cache_file(self, team_id: int) -> Path:
        return self.output_dir / 'teams' / f'{team_id}_{self.season}.json'

    def _load_cache(self, team: Dict) -> Optional[Dict]:
        """Return only a settled cache whose identity and schema still match."""
        cache_file = self._cache_file(team['ncaa_id'])
        if not cache_file.exists():
            return None
        try:
            with open(cache_file, encoding='utf-8') as handle:
                cached = json.load(handle)
        except Exception as error:
            logger.warning(f"  Cache read failed for {team['team']}, re-scraping: {error}")
            return None
        players = cached.get('players')
        identity_matches = (
            cached.get('ncaa_id') == team['ncaa_id']
            and cached.get('team') == team['team']
            and (cached.get('url') or '').rstrip('/') == team['url'].rstrip('/')
            and (cached.get('roster_url') or '') == team.get('roster_url', '')
            and str(cached.get('season')) == self.season
            and cached.get('division', '') == team.get('division', '')
            and cached.get('schema_version') == CACHE_SCHEMA_VERSION
            and isinstance(players, list)
            and cached.get('player_count') == len(players)
        )
        if identity_matches and cached.get('status') in ('ok', 'empty'):
            return cached
        logger.info(f"  Retrying stale, invalid, or failed cache for {team['team']}")
        return None

    def _write_cache(self, team: Dict, result: "TeamResult", player_dicts: List[Dict]) -> None:
        try:
            atomic_json_dump(self._cache_file(team['ncaa_id']), {
                'schema_version': CACHE_SCHEMA_VERSION,
                'season': self.season,
                'division': team.get('division', ''),
                'fetched_at': result.fetched_at or utc_now(),
                'requested_url': result.requested_url,
                'source_url': result.source_url,
                'roster_url': team.get('roster_url', ''),
                'fetcher': self.scraper.fetcher.__class__.__name__,
                'season_verification': result.season_verification,
                'platform': result.platform,
                'team': team['team'],
                'ncaa_id': team['ncaa_id'],
                'url': team['url'],
                'status': result.status,
                'detail': result.detail,
                'player_count': len(player_dicts),
                'players': player_dicts,
            })
        except Exception as error:
            logger.warning(f"  Failed to write cache for {team['team']}: {error}")

    def _player_from_dict(self, player_dict: Dict) -> Player:
        return Player(
            team_id=player_dict.get('ncaa_id'),
            team=player_dict.get('team', ''),
            season=player_dict.get('season', ''),
            division=player_dict.get('division', ''),
            name=player_dict.get('name', ''),
            jersey=player_dict.get('jersey', ''),
            position=player_dict.get('position', ''),
            height=player_dict.get('height', ''),
            year=player_dict.get('class', ''),
            major=player_dict.get('major', ''),
            hometown=player_dict.get('hometown', ''),
            high_school=player_dict.get('high_school', ''),
            previous_school=player_dict.get('previous_school', ''),
            url=player_dict.get('url', ''),
        )

    def _reconcile_cached_players(self, team: Dict, cached: Dict) -> List[Dict]:
        """Apply the requested profile policy to cached players as well.

        A previously scraped cache may predate a profile-heavy run or a sparse
        refresh, so cache reuse must not bypass the selected profile mode.
        """
        original = cached.get('players', [])
        if not original or self.scraper.profiles_mode == 'never':
            return original
        players = [self._player_from_dict(player) for player in original]
        before = {id(player): player.to_dict() for player in players}
        self.scraper.enrich_profiles(players)
        updated = [player.to_dict() for player in players]
        if updated == original:
            return original
        logger.info("  Updated %s player detail(s) from profile mode %s",
                    sum(a != b for a, b in zip(updated, original)),
                    self.scraper.profiles_mode)
        cached['players'] = updated
        cached['player_count'] = len(updated)
        atomic_json_dump(self._cache_file(team['ncaa_id']), cached)
        return updated

    def scrape_teams(self, teams: List[Dict], max_teams: Optional[int] = None,
                     refresh: bool = False) -> List[Dict]:
        """
        Scrape rosters for multiple teams, caching each team's result to disk so
        an interrupted run can resume without re-scraping completed teams.

        Returns a list of player dicts (CSV/JSON-ready).
        """
        all_player_dicts: List[Dict] = []
        teams_to_scrape = teams[:max_teams] if max_teams else teams

        (self.output_dir / 'teams').mkdir(parents=True, exist_ok=True)

        logger.info(f"Starting scrape of {len(teams_to_scrape)} teams "
                    f"(concurrency={self.concurrency})")
        logger.info("=" * 80)

        # Process teams in batches; roster pages and profiles within a batch are
        # fetched concurrently (bounded by the fetcher's global/per-host caps).
        for start in range(0, len(teams_to_scrape), self.concurrency):
            batch = teams_to_scrape[start:start + self.concurrency]

            # Serve settled teams straight from cache; scrape the rest.
            pending: List[Dict] = []
            for offset, team in enumerate(batch, start=start + 1):
                logger.info(f"[{offset}/{len(teams_to_scrape)}] {team['team']}")
                cached = self._load_cache(team) if not refresh else None
                if cached is not None:
                    status = cached.get('status', 'empty')
                    logger.info(f"  (cached) status={status} players={cached.get('player_count', 0)}")
                    player_dicts = self._reconcile_cached_players(team, cached)
                    self._record(team, status, player_dicts, cached.get('detail', ''))
                    all_player_dicts.extend(player_dicts)
                else:
                    pending.append(team)

            if not pending:
                continue

            results = self.scraper.scrape_rosters(pending, self.season)

            # Enrich profiles for the whole batch in one concurrent pass
            batch_players = [p for r in results for p in r.players]
            self.scraper.enrich_profiles(batch_players)

            for team, result in zip(pending, results):
                player_dicts = [p.to_dict() for p in result.players]
                self._write_cache(team, result, player_dicts)
                self._record(team, result.status, player_dicts, result.detail)
                all_player_dicts.extend(player_dicts)

        logger.info("=" * 80)
        logger.info("Scraping complete:")
        logger.info(f"  Successful: {len(self.successful_teams)} teams, {len(all_player_dicts)} players")
        logger.info(f"  Zero players: {len(self.zero_player_teams)} teams")
        logger.info(f"  Failed: {len(self.failed_teams)} teams")

        return all_player_dicts

    def _record(self, team: Dict, status: str, player_dicts: List[Dict], detail: str) -> None:
        """Categorize a team's outcome into the correct report bucket."""
        team_name = team['team']
        team_id = team['ncaa_id']
        team_url = team['url']

        if status == 'ok' and player_dicts:
            self.successful_teams.append({
                'team': team_name, 'ncaa_id': team_id, 'player_count': len(player_dicts),
            })
        elif status != 'empty':
            logger.warning(f"  FAILED: {detail}")
            self.failed_teams.append({
                'team': team_name, 'ncaa_id': team_id, 'url': team_url,
                'status': status, 'error': detail,
            })
        else:
            logger.warning("  Zero players found")
            self.zero_player_teams.append({
                'team': team_name, 'ncaa_id': team_id, 'url': team_url,
            })

    def publish_season(self, teams: List[Dict], exceptions: Optional[Dict[int, Dict[str, str]]] = None,
                       allow_partial: bool = False):
        """Publish derived outputs from the complete manifest's caches."""
        snapshot = load_snapshot(self.output_dir, self.season, teams)
        coverage = publish_snapshot(
            self.output_dir, snapshot,
            exceptions=exceptions, allow_partial=allow_partial,
        )
        logger.info(
            "Published %s players from %s/%s teams (%s)",
            len(snapshot.players), coverage['successful_teams'],
            len(teams), coverage['publication_status'],
        )
        return coverage

    def close(self):
        self.scraper.close()


# ============================================================================
# MAIN
# ============================================================================

def main():
    """Main CLI entry point"""
    parser = argparse.ArgumentParser(
        description='NCAA Field Hockey Roster Scraper',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Scrape all teams (browser rendering by default)
  uv run src/fhockey_roster_scraper.py --season 2026

  # Scrape first 10 teams (testing)
  uv run src/fhockey_roster_scraper.py --limit 10 --season 2026

  # Scrape specific team
  uv run src/fhockey_roster_scraper.py --team 457 --season 2026

  # Faster: skip profile pages entirely (roster list only)
  uv run src/fhockey_roster_scraper.py --profiles never --season 2026

  # Force plain HTTP instead of a browser
  uv run src/fhockey_roster_scraper.py --fetch requests --season 2026
        """
    )

    parser.add_argument('--season', default=DEFAULT_SEASON,
                        help=f'Season year (default: {DEFAULT_SEASON})')
    parser.add_argument('--team', type=int, help='Scrape specific team by NCAA ID')
    parser.add_argument('--limit', type=int, help='Limit number of teams to scrape (for testing)')
    parser.add_argument('--teams-csv', default=str(REPO_ROOT / 'teams.csv'),
                        help='Path to teams.csv (default: <repo>/teams.csv)')
    parser.add_argument('--output-dir', default=str(REPO_ROOT / 'data' / 'raw'),
                        help='Output directory (default: <repo>/data/raw)')
    parser.add_argument('--fetch', choices=['auto', 'browser', 'requests'], default='auto',
                        help='Fetch strategy: auto (browser if available), browser, or requests')
    parser.add_argument('--refresh', action='store_true',
                        help='Ignore cached per-team results and re-scrape')
    parser.add_argument('--profiles', choices=['missing', 'always', 'never'], default='missing',
                        help="When to fetch player profile pages: 'missing' (only when the "
                             "roster omits a target detail; default), 'always', or 'never' (fastest)")
    # Back-compat alias: --no-scrape-profiles == --profiles never
    parser.add_argument('--no-scrape-profiles', dest='profiles', action='store_const',
                        const='never', help=argparse.SUPPRESS)
    parser.add_argument('--concurrency', type=int, default=6,
                        help='Max concurrent page loads, global (default: 6)')
    parser.add_argument('--per-host', type=int, default=3,
                        help='Max concurrent page loads per site, e.g. profiles (default: 3)')
    parser.add_argument('--coverage-exceptions',
                        help='Committed CSV of reviewed coverage exceptions for partial publication')
    parser.add_argument('--allow-partial', action='store_true',
                        help='Publish a reviewed partial season instead of refusing incomplete coverage')
    parser.add_argument('--delay-min', type=float, default=0.3,
                        help='Minimum jittered delay before each fetch, seconds (default: 0.3)')
    parser.add_argument('--delay-max', type=float, default=0.8,
                        help='Maximum jittered delay before each fetch, seconds (default: 0.8)')

    args = parser.parse_args()

    start_time = time.time()
    manager = RosterManager(season=args.season, output_dir=args.output_dir,
                            profiles_mode=args.profiles, fetch_mode=args.fetch,
                            concurrency=args.concurrency, per_host=args.per_host,
                            delay_min=args.delay_min, delay_max=args.delay_max)

    try:
        all_teams = manager.load_teams(args.teams_csv)
        teams = all_teams

        if args.team:
            teams = [t for t in teams if t['ncaa_id'] == args.team]
            if not teams:
                logger.error(f"Team {args.team} not found in {args.teams_csv}")
                return
            logger.info(f"Scraping specific team: {teams[0]['team']}")

        if not teams:
            logger.error("No teams to scrape")
            return

        player_dicts = manager.scrape_teams(teams, max_teams=args.limit, refresh=args.refresh)

        try:
            manager.publish_season(
                all_teams,
                exceptions=load_exceptions(args.coverage_exceptions, season=args.season),
                allow_partial=args.allow_partial,
            )
        except PublicationError as error:
            logger.warning("Season outputs not published: %s", error)
    finally:
        manager.close()

    # Summary
    print("\n" + "=" * 80)
    print("SCRAPING SUMMARY")
    print("=" * 80)
    print(f"Season: {args.season}")
    print(f"Teams attempted: {len(teams) if not args.limit else min(len(teams), args.limit)}")
    print(f"Successful: {len(manager.successful_teams)} teams")
    print(f"Total players: {len(player_dicts)}")
    print(f"Zero players: {len(manager.zero_player_teams)} teams")
    print(f"Failed: {len(manager.failed_teams)} teams")
    print(f"Pages fetched: {getattr(manager.scraper.fetcher, 'pages_fetched', 'n/a')}")
    print(f"Elapsed: {time.time() - start_time:.1f}s")
    print("=" * 80)


if __name__ == '__main__':
    main()
