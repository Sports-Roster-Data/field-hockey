#!/usr/bin/env python3
"""Import, resolve, and build a deterministic all-division team manifest.

``import`` captures the current NCAA Membership Directory response. ``resolve``
discovers official roster links without parsing players. ``build`` is entirely
offline and consumes only hash-checked per-division snapshots.
"""

from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import io
import json
import random
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any
from urllib.parse import urldefrag, urljoin, urlparse

from bs4 import BeautifulSoup

from fhockey_roster_scraper import BrowserFetcher, RequestsFetcher
from roster_publication import (
    REPO_ROOT,
    VALID_DIVISIONS,
    PublicationError,
    atomic_json_dump,
    atomic_text_dump,
    load_team_manifest,
    utc_now,
)

NCAA_DIRECTORY_URL = (
    "https://web3.ncaa.org/directory/api/directory/memberList?type=12&sportCode=WFH"
)
SEASON = "2026"
ACADEMIC_YEAR = 2027
TEAM_FIELDS = ["school", "org_id", "url", "division", "roster_url", "platform"]
PLATFORMS = {"sidearm", "prestosports", "table", "unknown"}
DIVISIONS = {1: "D1", 2: "D2", 3: "D3"}


def payload_hash(programs: list[dict[str, Any]]) -> str:
    payload = json.dumps(programs, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def response_hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def normalize_http_url(value: Any) -> str:
    url = str(value or "").strip()
    if not url:
        return ""
    if not url.startswith(("https://", "http://")):
        url = "https://" + url.lstrip("/")
    parsed = urlparse(url)
    if not parsed.netloc:
        return ""
    return urldefrag(url.rstrip("/"))[0]


def normalize_ncaa_directory(
    payload: Any, academic_year: int = ACADEMIC_YEAR
) -> list[dict[str, Any]]:
    """Validate and normalize NCAA rows while retaining each complete raw row."""
    problems: list[str] = []
    if not isinstance(payload, list) or not payload:
        raise PublicationError(["NCAA directory response must be a nonempty JSON list"])
    programs: list[dict[str, Any]] = []
    seen: set[int] = set()
    for index, row in enumerate(payload):
        if not isinstance(row, dict):
            problems.append(f"NCAA row {index}: expected an object")
            continue
        try:
            org_id = int(row.get("orgId") or "")
            if org_id <= 0:
                raise ValueError
        except ValueError:
            problems.append(f"NCAA row {index}: invalid orgId")
            continue
        if org_id in seen:
            problems.append(f"NCAA row {index}: duplicate orgId {org_id}")
            continue
        seen.add(org_id)
        if row.get("academicYear") != academic_year:
            problems.append(
                f"org_id {org_id}: academicYear {row.get('academicYear')!r}, expected {academic_year}"
            )
        if row.get("deactive") != "N":
            problems.append(f"org_id {org_id}: row is not active")
        division = DIVISIONS.get(row.get("division"))
        if not division:
            problems.append(f"org_id {org_id}: unsupported division {row.get('division')!r}")
        school = str(row.get("nameOfficial") or "").strip()
        athletics_url = normalize_http_url(row.get("athleticWebUrl"))
        if not school:
            problems.append(f"org_id {org_id}: missing official school name")
        if not athletics_url:
            problems.append(f"org_id {org_id} ({school or 'unknown'}): invalid athletics URL")
        programs.append({
            "school": school,
            "org_id": org_id,
            "url": athletics_url,
            "division": division or "",
            "athletics_url": athletics_url,
            "sport_url": "",
            "roster_url": "",
            "platform": "unknown",
            "resolution_status": "pending",
            "resolution_detail": "",
            "resolution": {},
            "source_raw": copy.deepcopy(row),
        })
    if problems:
        raise PublicationError(problems)
    programs.sort(key=lambda row: (row["division"], row["school"].casefold(), row["org_id"]))
    return programs


def division_snapshot(
    division: str,
    programs: list[dict[str, Any]],
    source_url: str,
    retrieved_at: str,
    source_content_sha256: str,
    observed_division_counts: dict[str, int],
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "source": "NCAA Membership Directory",
        "source_url": source_url,
        "retrieved_at": retrieved_at,
        "academic_year": ACADEMIC_YEAR,
        "season": SEASON,
        "division": division,
        "observed_program_count": len(programs),
        "observed_division_counts": observed_division_counts,
        "source_content_sha256": source_content_sha256,
        "content_sha256": payload_hash(programs),
        "programs": programs,
    }


def write_ncaa_snapshots(
    source_dir: str | Path,
    raw_payload: list[dict[str, Any]],
    raw_content: bytes,
    retrieved_at: str | None = None,
) -> dict[str, Any]:
    source_dir = Path(source_dir)
    retrieved_at = retrieved_at or utc_now()
    programs = normalize_ncaa_directory(raw_payload)
    counts = Counter(row["division"] for row in programs)
    observed = {division: counts.get(division, 0) for division in sorted(VALID_DIVISIONS)}
    raw_hash = response_hash(raw_content)
    raw_snapshot = {
        "schema_version": 1,
        "source": "NCAA Membership Directory",
        "source_url": NCAA_DIRECTORY_URL,
        "retrieved_at": retrieved_at,
        "academic_year": ACADEMIC_YEAR,
        "response_sha256": raw_hash,
        "record_count": len(raw_payload),
        "programs": raw_payload,
    }
    atomic_json_dump(source_dir / "raw" / "ncaa_directory.json", raw_snapshot)
    for division in sorted(VALID_DIVISIONS):
        rows = [row for row in programs if row["division"] == division]
        snapshot = division_snapshot(
            division, rows, NCAA_DIRECTORY_URL, retrieved_at, raw_hash, observed
        )
        atomic_json_dump(source_dir / f"ncaa_directory_{division.lower()}.json", snapshot)
    return {
        "team_count": len(programs),
        "division_counts": observed,
        "source_content_sha256": raw_hash,
        "retrieved_at": retrieved_at,
    }


def import_ncaa_directory(source_dir: str | Path, timeout: int = 45) -> dict[str, Any]:
    fetcher = RequestsFetcher()
    try:
        status, content = fetcher.fetch(NCAA_DIRECTORY_URL, timeout=timeout)
    finally:
        fetcher.close()
    if status != 200:
        raise PublicationError([f"NCAA directory returned HTTP {status}"])
    try:
        payload = json.loads(content)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PublicationError([f"NCAA directory returned invalid JSON: {error}"]) from error
    return write_ncaa_snapshots(source_dir, payload, content)


def load_snapshots(source_dir: str | Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    source_dir = Path(source_dir)
    programs: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    problems: list[str] = []
    paths = sorted(source_dir.glob("*.json"))
    if not paths:
        raise PublicationError([f"no source snapshots found in {source_dir}"])

    for path in paths:
        try:
            snapshot = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            problems.append(f"{path}: unreadable snapshot: {error}")
            continue
        division = snapshot.get("division")
        rows = snapshot.get("programs")
        display_path = str(path.relative_to(REPO_ROOT)) if path.is_relative_to(REPO_ROOT) else str(path)
        if division not in VALID_DIVISIONS:
            problems.append(f"{path}: invalid division")
            continue
        if not isinstance(rows, list) or not rows:
            problems.append(f"{path}: programs must be a nonempty list")
            continue
        if not snapshot.get("source_url") or not snapshot.get("retrieved_at"):
            problems.append(f"{path}: source_url and retrieved_at are required")
        if snapshot.get("content_sha256") != payload_hash(rows):
            problems.append(f"{path}: content_sha256 does not match programs")
        sources.append({
            "path": display_path,
            "source_url": snapshot.get("source_url", ""),
            "retrieved_at": snapshot.get("retrieved_at", ""),
            "division": division,
            "program_count": len(rows),
            "observed_program_count": snapshot.get("observed_program_count", len(rows)),
            "content_sha256": snapshot.get("content_sha256", ""),
            "source_content_sha256": snapshot.get("source_content_sha256", ""),
        })
        for index, row in enumerate(rows):
            program = dict(row)
            program.setdefault("division", division)
            program["source_snapshot"] = display_path
            program["source_index"] = index
            programs.append(program)
    if problems:
        raise PublicationError(problems)
    return programs, sources


def load_overrides(path: str | Path | None) -> dict[int, dict[str, str]]:
    if not path:
        return {}
    path = Path(path)
    if not path.exists():
        return {}
    overrides: dict[int, dict[str, str]] = {}
    with open(path, newline="", encoding="utf-8-sig") as handle:
        for line, row in enumerate(csv.DictReader(handle), start=2):
            try:
                org_id = int(row.get("org_id") or "")
                if org_id <= 0:
                    raise ValueError
            except ValueError as error:
                raise PublicationError([f"{path}:{line}: invalid org_id"]) from error
            if org_id in overrides:
                raise PublicationError([f"{path}:{line}: duplicate override for {org_id}"])
            if not (row.get("reason") or "").strip() or not (row.get("evidence_url") or "").strip():
                raise PublicationError([f"{path}:{line}: reason and evidence_url are required"])
            platform = (row.get("platform") or "").strip().lower()
            if platform and platform not in PLATFORMS:
                raise PublicationError([f"{path}:{line}: invalid platform {platform}"])
            overrides[org_id] = dict(row)
    return overrides


def _resolution_summary(programs: list[dict[str, Any]]) -> dict[str, Any]:
    statuses = Counter((row.get("resolution_status") or "unknown") for row in programs)
    platforms = Counter((row.get("platform") or "unknown") for row in programs)
    unresolved = []
    for row in programs:
        if row.get("roster_url"):
            continue
        unresolved.append({
            "school": row.get("school", ""),
            "org_id": row.get("org_id"),
            "division": row.get("division", ""),
            "url": row.get("url", ""),
            "status": row.get("resolution_status", "unknown"),
            "detail": row.get("resolution_detail", ""),
            "candidate_roster_url": (row.get("resolution") or {}).get("candidate_roster_url", ""),
        })
    return {
        "resolved_team_count": sum(bool(row.get("roster_url")) for row in programs),
        "unresolved_team_count": len(unresolved),
        "resolution_counts": dict(sorted(statuses.items())),
        "platform_counts": {key: platforms.get(key, 0) for key in sorted(PLATFORMS)},
        "unresolved": unresolved,
    }


def build_team_directory(
    source_dir: str | Path,
    overrides_path: str | Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows, sources = load_snapshots(source_dir)
    overrides = load_overrides(overrides_path)
    problems: list[str] = []
    reconciled: dict[int, dict[str, Any]] = {}
    provenance: dict[int, list[dict[str, Any]]] = {}

    for row in rows:
        try:
            org_id = int(row.get("org_id") or "")
            if org_id <= 0:
                raise ValueError
        except ValueError:
            problems.append(
                f"{row['source_snapshot']}: program {row['source_index']} lacks a resolved NCAA org_id"
            )
            continue
        override = overrides.get(org_id, {})
        school = (override.get("school") or row.get("school") or "").strip()
        url = (
            override.get("url") or row.get("url") or row.get("sport_url")
            or row.get("athletics_url") or row.get("roster_url") or ""
        ).strip().rstrip("/")
        division = (override.get("division") or row.get("division") or "").strip().upper()
        roster_url = (override.get("roster_url") or row.get("roster_url") or "").strip()
        platform = (override.get("platform") or row.get("platform") or "unknown").strip().lower()
        if not school:
            problems.append(f"org_id {org_id}: school name is unresolved")
        if not url.startswith(("https://", "http://")):
            problems.append(f"org_id {org_id} ({school or 'unknown'}): official roster base URL is unresolved")
        if division not in VALID_DIVISIONS:
            problems.append(f"org_id {org_id} ({school or 'unknown'}): invalid division")
        if platform not in PLATFORMS:
            problems.append(f"org_id {org_id} ({school or 'unknown'}): invalid platform {platform}")
        if roster_url and not roster_url.startswith(("https://", "http://")):
            problems.append(f"org_id {org_id} ({school or 'unknown'}): invalid roster_url")

        candidate = {
            "school": school,
            "org_id": org_id,
            "url": url,
            "division": division,
            "roster_url": roster_url,
            "platform": platform,
            "athletics_url": row.get("athletics_url", ""),
            "sport_url": row.get("sport_url", ""),
            "resolution_status": "override" if override and roster_url else row.get("resolution_status", "unknown"),
            "resolution_detail": row.get("resolution_detail", ""),
            "resolution": row.get("resolution", {}),
        }
        if org_id in reconciled:
            existing = reconciled[org_id]
            if existing["division"] != division:
                problems.append(f"org_id {org_id}: conflicting divisions across sources")
            if org_id not in overrides and any(
                existing[field] != candidate[field] for field in TEAM_FIELDS
            ):
                problems.append(
                    f"org_id {org_id}: conflicting school/URL values require a reviewed override"
                )
        else:
            reconciled[org_id] = candidate
        provenance.setdefault(org_id, []).append({
            "source_snapshot": row["source_snapshot"],
            "source_index": row["source_index"],
            "source_school": row.get("school", ""),
            "source_id": row.get("source_id", row.get("org_id")),
        })

    for org_id in overrides.keys() - reconciled.keys():
        problems.append(f"override references unknown org_id {org_id}")
    if problems:
        raise PublicationError(problems)

    teams = [reconciled[org_id] for org_id in reconciled]
    teams.sort(key=lambda row: (row["division"], row["school"].casefold(), row["org_id"]))
    counts = Counter(row["division"] for row in teams)
    report = {
        "schema_version": 1,
        "season": SEASON,
        "academic_year": ACADEMIC_YEAR,
        "generated_at": utc_now(),
        "team_count": len(teams),
        "division_counts": {division: counts.get(division, 0) for division in sorted(VALID_DIVISIONS)},
        "sources": sources,
        "overrides": [overrides[org_id] for org_id in sorted(overrides)],
        **_resolution_summary(teams),
        "programs": [
            {**row, "source_records": provenance[row["org_id"]]} for row in teams
        ],
    }
    return teams, report


def write_team_directory(
    teams: list[dict[str, Any]],
    report: dict[str, Any],
    output: str | Path,
    report_path: str | Path,
) -> None:
    output_text = io.StringIO()
    writer = csv.DictWriter(
        output_text, fieldnames=TEAM_FIELDS, extrasaction="ignore", lineterminator="\n"
    )
    writer.writeheader()
    writer.writerows(teams)
    atomic_text_dump(Path(output), output_text.getvalue())
    atomic_json_dump(Path(report_path), report)
    load_team_manifest(output, require_division=True)


def _hockey_href(url: str) -> bool:
    value = url.lower()
    return any(token in value for token in (
        "field-hockey", "field_hockey", "fieldhockey", "/fhockey", "/sports/fh",
        "/sports/wfh", "path=fhockey", "/fh?", "/fh/index",
    ))


def is_roster_href(url: str) -> bool:
    """Recognize roster indexes, not SIDEARM player profiles or roster news."""
    path = urlparse(url).path.casefold().rstrip("/")
    if path.endswith(("/roster", "/roster.aspx")):
        return True
    return bool(re.search(r"/roster/(?:season/)?(?:\d{4}|\d{4}-\d{2})$", path))


def discover_roster_links(page_url: str, html: str) -> tuple[str, str]:
    """Return the best actual sport and roster anchors; never synthesize URLs."""
    soup = BeautifulSoup(html or "", "html.parser")
    sports: list[tuple[int, str]] = []
    rosters: list[tuple[int, str]] = []
    for anchor in soup.find_all("a", href=True):
        text = anchor.get_text(" ", strip=True).casefold()
        href = urldefrag(urljoin(page_url, anchor["href"]))[0]
        if not href.startswith(("https://", "http://")):
            continue
        href_l = href.casefold()
        hockey = _hockey_href(href) or "field hockey" in text
        if not hockey:
            continue
        non_sport = any(part in href_l for part in (
            "/schedule", "/stats", "/releases", "/news", "/archives", "/roster",
        ))
        if is_roster_href(href):
            score = (20 if "roster" in text else 0) + (10 if _hockey_href(href) else 0)
            if "field hockey" in text:
                score += 5
            rosters.append((score, href))
        elif not non_sport and (_hockey_href(href) or text.strip() == "field hockey"):
            # Homepage fragment tabs are navigation controls, not sport bases.
            if urlparse(urljoin(page_url, anchor["href"])).fragment:
                continue
            score = (20 if text.strip() == "field hockey" else 0) + (10 if _hockey_href(href) else 0)
            if "/sports/" in href_l:
                score += 3
            sports.append((score, href))
    roster_url = sorted(rosters, key=lambda item: (-item[0], len(item[1]), item[1]))[0][1] if rosters else ""
    if roster_url:
        same_roster_host = [item for item in sports if _host_key(item[1]) == _host_key(roster_url)]
        if same_roster_host:
            sports = same_roster_host
    sport_url = sorted(sports, key=lambda item: (-item[0], len(item[1]), item[1]))[0][1] if sports else ""
    return sport_url, roster_url


def detect_platform(html: str) -> str:
    value = (html or "").casefold()
    if "sidearm" in value or "sidearm-roster" in value:
        return "sidearm"
    if "prestosports" in value:
        return "prestosports"
    if BeautifulSoup(html or "", "html.parser").find("table"):
        return "table"
    return "unknown"


def roster_season_text(html: str) -> str:
    soup = BeautifulSoup(html or "", "html.parser")
    values = [soup.title.get_text(" ", strip=True) if soup.title else ""]
    values.extend(node.get_text(" ", strip=True) for node in soup.select("h1, h2")[:12])
    return " ".join(values)


class FetchRouter:
    """Thread-local requests sessions with a lazily shared browser fallback."""

    def __init__(self, workers: int, delay_min: float, delay_max: float, browser: bool = True):
        self.workers = workers
        self.delay_min = delay_min
        self.delay_max = delay_max
        self.browser_enabled = browser
        self.local = threading.local()
        self.lock = threading.Lock()
        self.request_fetchers: list[RequestsFetcher] = []
        self.browser_fetcher: BrowserFetcher | None = None

    def _requests(self) -> RequestsFetcher:
        if not hasattr(self.local, "fetcher"):
            self.local.fetcher = RequestsFetcher()
            with self.lock:
                self.request_fetchers.append(self.local.fetcher)
        return self.local.fetcher

    def _browser(self) -> BrowserFetcher:
        if self.browser_fetcher is None:
            with self.lock:
                if self.browser_fetcher is None:
                    self.browser_fetcher = BrowserFetcher(
                        min_delay=0, max_delay=0, retries=0,
                        max_concurrency=self.workers, max_per_host=2,
                    )
        return self.browser_fetcher

    def fetch(self, url: str, browser: bool = False) -> tuple[int, str, str]:
        if self.delay_max > 0:
            time.sleep(random.uniform(self.delay_min, self.delay_max))
        if browser:
            if not self.browser_enabled:
                return 0, "", "browser_disabled"
            fetched = self._browser().fetch_many([(url, None)], wait_ms=2000, concurrency=1)[0]
            status, html = fetched[0], fetched[1]
            return status, html or "", "browser"
        status, content = self._requests().fetch(url, timeout=25)
        return status, content.decode("utf-8", "replace"), "requests"

    def close(self) -> None:
        for fetcher in self.request_fetchers:
            fetcher.close()
        if self.browser_fetcher is not None:
            self.browser_fetcher.close()


def _fetch_page(router: Any, url: str, evidence: list[dict[str, Any]]) -> tuple[int, str]:
    try:
        status, html, method = router.fetch(url)
        evidence.append({"url": url, "status": status, "fetcher": method})
        if status != 200 or len(html) < 100:
            try:
                browser_status, browser_html, method = router.fetch(url, browser=True)
                evidence.append({"url": url, "status": browser_status, "fetcher": method})
                if browser_status == 200 and len(browser_html) >= 100:
                    return browser_status, browser_html
            except Exception as error:
                evidence.append({"url": url, "status": 0, "fetcher": "browser", "error": str(error)})
        return status, html
    except Exception as error:
        evidence.append({"url": url, "status": 0, "fetcher": "requests", "error": str(error)})
        try:
            status, html, method = router.fetch(url, browser=True)
            evidence.append({"url": url, "status": status, "fetcher": method})
            return status, html
        except Exception as browser_error:
            evidence.append({"url": url, "status": 0, "fetcher": "browser", "error": str(browser_error)})
            return 0, ""


def _retry_browser(router: Any, url: str, evidence: list[dict[str, Any]]) -> tuple[int, str]:
    try:
        status, html, method = router.fetch(url, browser=True)
        evidence.append({"url": url, "status": status, "fetcher": method})
        return status, html
    except Exception as error:
        evidence.append({"url": url, "status": 0, "fetcher": "browser", "error": str(error)})
        return 0, ""


def _host_key(url: str) -> str:
    host = urlparse(url).netloc.casefold().split(":")[0]
    return host[4:] if host.startswith("www.") else host


def legacy_sport_hints(path: str | Path | None = None) -> dict[str, str]:
    """Read verified D1 sport bases by athletics host; never trust legacy IDs."""
    path = Path(path) if path else REPO_ROOT / "teams.csv"
    if not path.exists():
        return {}
    hints: dict[str, str] = {}
    with open(path, newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            url = normalize_http_url(row.get("url"))
            if url and _hockey_href(url):
                hints[_host_key(url)] = url
    return hints


def resolve_program(program: dict[str, Any], router: Any, season: str = SEASON) -> dict[str, Any]:
    """Resolve and verify one current roster page, without extracting players."""
    result = copy.deepcopy(program)
    result["resolution_status"] = "unresolved"
    result["roster_url"] = ""
    result["platform"] = "unknown"
    evidence: list[dict[str, Any]] = []
    home_url = result.get("athletics_url") or result.get("url")
    status, home_html = _fetch_page(router, home_url, evidence)
    sport_url, roster_candidate = discover_roster_links(home_url, home_html)
    if status == 200 and not sport_url and not roster_candidate and evidence[-1]["fetcher"] == "requests":
        status, home_html = _retry_browser(router, home_url, evidence)
        sport_url, roster_candidate = discover_roster_links(home_url, home_html)

    sport_html = ""
    if not roster_candidate and sport_url:
        sport_status, sport_html = _fetch_page(router, sport_url, evidence)
        _, roster_candidate = discover_roster_links(sport_url, sport_html)
        if sport_status == 200 and not roster_candidate and evidence[-1]["fetcher"] == "requests":
            sport_status, sport_html = _retry_browser(router, sport_url, evidence)
            _, roster_candidate = discover_roster_links(sport_url, sport_html)

    # Existing D1 sport mappings are hints, not presumed answers. They are used
    # only on the same athletics host and still require a verified 2026 roster.
    sport_hint = result.pop("sport_url_hint", "")
    if not roster_candidate and sport_hint and sport_hint != sport_url:
        sport_url = sport_hint
        sport_status, sport_html = _fetch_page(router, sport_url, evidence)
        _, roster_candidate = discover_roster_links(sport_url, sport_html)
        if sport_status == 200 and not roster_candidate and evidence[-1]["fetcher"] == "requests":
            sport_status, sport_html = _retry_browser(router, sport_url, evidence)
            _, roster_candidate = discover_roster_links(sport_url, sport_html)

    result["sport_url"] = sport_url
    if sport_url:
        result["url"] = sport_url
    result["resolution"] = {
        "candidate_roster_url": roster_candidate,
        "evidence": evidence,
        "resolved_at": utc_now(),
    }
    if not roster_candidate:
        result["resolution_detail"] = "no official field-hockey roster link discovered"
        return result

    roster_status, roster_html = _fetch_page(router, roster_candidate, evidence)
    season_text = roster_season_text(roster_html)
    if roster_status == 200 and season not in season_text and evidence[-1]["fetcher"] == "requests":
        roster_status, roster_html = _retry_browser(router, roster_candidate, evidence)
        season_text = roster_season_text(roster_html)
    result["platform"] = detect_platform(roster_html or sport_html or home_html)
    if roster_status != 200:
        result["resolution_detail"] = f"roster page returned HTTP {roster_status}"
        return result
    if season not in season_text:
        result["resolution_detail"] = f"roster page does not verify season {season}"
        return result

    soup = BeautifulSoup(roster_html, "html.parser")
    canonical = soup.find("link", rel="canonical")
    canonical_url = normalize_http_url(canonical.get("href")) if canonical else ""
    result["roster_url"] = canonical_url or roster_candidate
    result["resolution_status"] = "resolved"
    result["resolution_detail"] = season_text[:500]
    return result


def _write_resolution_report(source_dir: Path, snapshots: dict[Path, dict[str, Any]]) -> dict[str, Any]:
    programs = [row for snapshot in snapshots.values() for row in snapshot["programs"]]
    programs.sort(key=lambda row: (row["division"], row["school"].casefold(), row["org_id"]))
    counts = Counter(row["division"] for row in programs)
    report = {
        "schema_version": 1,
        "season": SEASON,
        "generated_at": utc_now(),
        "team_count": len(programs),
        "division_counts": {division: counts.get(division, 0) for division in sorted(VALID_DIVISIONS)},
        **_resolution_summary(programs),
    }
    atomic_json_dump(source_dir / "reports" / "resolution_status.json", report)
    return report


def resolve_source_snapshots(
    source_dir: str | Path,
    workers: int = 6,
    delay_min: float = 0.1,
    delay_max: float = 0.3,
    refresh: bool = False,
    browser: bool = True,
    org_ids: set[int] | None = None,
) -> dict[str, Any]:
    source_dir = Path(source_dir)
    load_snapshots(source_dir)  # Validate hashes before modifying any source.
    snapshots: dict[Path, dict[str, Any]] = {}
    for path in sorted(source_dir.glob("*.json")):
        snapshots[path] = json.loads(path.read_text(encoding="utf-8"))
    router = FetchRouter(workers, delay_min, delay_max, browser=browser)
    hints = legacy_sport_hints()
    try:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            pending: dict[Any, tuple[Path, int]] = {}
            for path, snapshot in snapshots.items():
                for index, program in enumerate(snapshot["programs"]):
                    if org_ids and program["org_id"] not in org_ids:
                        continue
                    if (
                        not refresh and program.get("roster_url")
                        and is_roster_href(program["roster_url"])
                        and program.get("resolution_status") == "resolved"
                    ):
                        continue
                    candidate = copy.deepcopy(program)
                    hint = hints.get(_host_key(program.get("athletics_url") or program.get("url") or ""))
                    if hint:
                        candidate["sport_url_hint"] = hint
                    future = executor.submit(resolve_program, candidate, router)
                    pending[future] = (path, index)
            for future in as_completed(pending):
                path, index = pending[future]
                try:
                    result = future.result()
                except Exception as error:  # Keep the remaining run resumable.
                    result = copy.deepcopy(snapshots[path]["programs"][index])
                    result.update({
                        "roster_url": "", "resolution_status": "unresolved",
                        "resolution_detail": f"resolver error: {error}",
                    })
                snapshots[path]["programs"][index] = result
                snapshots[path]["resolution_updated_at"] = utc_now()
                snapshots[path]["content_sha256"] = payload_hash(snapshots[path]["programs"])
                atomic_json_dump(path, snapshots[path])
                _write_resolution_report(source_dir, snapshots)
        return _write_resolution_report(source_dir, snapshots)
    finally:
        router.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    importer = subparsers.add_parser("import", help="Fetch and validate NCAA source snapshots")
    importer.add_argument("--source-dir", default=str(REPO_ROOT / "data/sources/2026"))

    resolver = subparsers.add_parser("resolve", help="Resolve official 2026 roster links resumably")
    resolver.add_argument("--source-dir", default=str(REPO_ROOT / "data/sources/2026"))
    resolver.add_argument("--workers", type=int, default=6)
    resolver.add_argument("--delay-min", type=float, default=0.1)
    resolver.add_argument("--delay-max", type=float, default=0.3)
    resolver.add_argument("--refresh", action="store_true")
    resolver.add_argument("--no-browser", action="store_true")
    resolver.add_argument("--org-id", type=int, action="append", dest="org_ids")

    build = subparsers.add_parser("build", help="Build the team manifest offline from snapshots")
    build.add_argument("--source-dir", default=str(REPO_ROOT / "data/sources/2026"))
    build.add_argument("--overrides", default=str(REPO_ROOT / "data/manifests/team_overrides_2026.csv"))
    build.add_argument("--output", default=str(REPO_ROOT / "data/sources/2026/teams.generated.csv"))
    build.add_argument("--report", default=str(REPO_ROOT / "data/manifests/team_directory_2026.json"))
    args = parser.parse_args()

    if args.command == "import":
        print(json.dumps(import_ncaa_directory(args.source_dir), indent=2))
    elif args.command == "resolve":
        if args.workers < 1:
            raise PublicationError(["workers must be at least 1"])
        report = resolve_source_snapshots(
            args.source_dir, workers=args.workers, delay_min=args.delay_min,
            delay_max=args.delay_max, refresh=args.refresh, browser=not args.no_browser,
            org_ids=set(args.org_ids) if args.org_ids else None,
        )
        print(json.dumps({key: report[key] for key in (
            "team_count", "division_counts", "resolved_team_count",
            "unresolved_team_count", "resolution_counts", "platform_counts",
        )}, indent=2))
    elif args.command == "build":
        teams, report = build_team_directory(args.source_dir, args.overrides)
        write_team_directory(teams, report, args.output, args.report)
        print(json.dumps({
            "team_count": len(teams), "division_counts": report["division_counts"],
            "resolved_team_count": report["resolved_team_count"],
            "unresolved_team_count": report["unresolved_team_count"],
            "platform_counts": report["platform_counts"],
        }, indent=2))


if __name__ == "__main__":
    main()
