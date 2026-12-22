"""The season-specific roster URL fallback.

Modern Sidearm sites serve season rosters at ``/roster/season/<year>`` instead
of ``/roster/<year>``. When the classic URL 404s, the scraper must retry the
``/roster/season/<year>`` form before falling back to the bare ``/roster``.
"""

from bs4 import BeautifulSoup

from fhockey_roster_scraper import SeasonVerifier, StandardScraper


CARD_HTML = """
<html><head><title>Field Hockey 2026</title></head><body>
<div class="roster-card-item">
  <strong class="roster-card-item__jersey-number">#1</strong>
  <h3 class="roster-card-item__title">
    <a class="roster-card-item__title-link" href="/sports/field-hockey/roster/player/jane-doe">Jane Doe</a>
  </h3>
  <div class="roster-card-item__position">M</div>
</div>
</body></html>
"""


class SeasonUrlFetcher:
    """404s the classic /roster/<year> URL, serves a roster at /roster/season/<year>."""

    def __init__(self):
        self.requested = []

    def fetch_many(self, items, wait_selector=None, wait_ms=None, concurrency=None):
        norm = [(i if isinstance(i, tuple) else (i, None)) for i in items]
        out = []
        for url, _ref in norm:
            self.requested.append(url)
            if url.endswith("/roster/season/2026"):
                out.append((200, CARD_HTML))
            else:
                out.append((404, None))
        return out

    def warm(self, *a, **k):
        pass

    def close(self):
        pass


def test_season_url_fallback_recovers_players():
    fetcher = SeasonUrlFetcher()
    scraper = StandardScraper(fetcher=fetcher, scrape_profiles=False)
    teams = [{"ncaa_id": 509, "team": "Northwestern",
              "url": "https://nusports.com/sports/field-hockey"}]

    results = scraper.scrape_rosters(teams, "2026")

    assert results[0].status == "ok"
    assert [p.name for p in results[0].players] == ["Jane Doe"]
    # The classic URL was tried first, then the season-specific URL.
    assert "https://nusports.com/sports/field-hockey/roster/2026" in fetcher.requested
    assert "https://nusports.com/sports/field-hockey/roster/season/2026" in fetcher.requested


def verify(title):
    return SeasonVerifier.classify(BeautifulSoup(f"<html><title>{title}</title></html>", "html.parser"), "2026")


def test_season_classifier_distinguishes_current_prior_and_unknown():
    assert verify("2026 Field Hockey Roster") == "matched"
    assert verify("2026-27 Field Hockey Roster") == "matched"
    assert verify("2026-2027 Field Hockey Roster") == "matched"
    assert verify("2025-26 Field Hockey Roster") == "mismatch"
    assert verify("2025 Field Hockey Roster") == "mismatch"
    assert verify("Field Hockey Roster") == "unknown"


def test_unrelated_matching_heading_does_not_override_roster_title():
    soup = BeautifulSoup(
        "<html><title>2025 Field Hockey Roster</title><h2>2026 Schedule</h2></html>",
        "html.parser",
    )
    assert SeasonVerifier.classify(soup, "2026") == "mismatch"


def test_redirect_final_url_is_used_for_season_qualification():
    scraper = StandardScraper(fetcher=SeasonUrlFetcher(), scrape_profiles=False)
    team = {"ncaa_id": 509, "team": "Northwestern", "division": "D1",
            "url": "https://nusports.com/sports/field-hockey"}
    no_label = CARD_HTML.replace("Field Hockey 2026", "Field Hockey Roster")
    result = scraper._parse_roster_result(
        team, "2026", "D1", 200, no_label,
        "https://nusports.com/sports/field-hockey/roster/2025",
        "https://nusports.com/sports/field-hockey/roster",
    )
    assert result.status == "season_unverified"


def test_footer_year_does_not_establish_season():
    soup = BeautifulSoup(
        "<html><head></head><body><footer>Copyright 2026</footer></body></html>", "html.parser"
    )
    assert SeasonVerifier.classify(soup, "2026") == "unknown"


def test_bare_roster_requires_positive_page_match():
    scraper = StandardScraper(fetcher=SeasonUrlFetcher(), scrape_profiles=False)
    team = {"ncaa_id": 509, "team": "Northwestern", "url": "https://nusports.com/sports/field-hockey", "division": "D1"}
    result = scraper._parse_roster_result(
        team, "2026", "D1", 200, CARD_HTML.replace("Field Hockey 2026", "Field Hockey 2025"),
        "https://nusports.com/sports/field-hockey/roster/2026",
        "https://nusports.com/sports/field-hockey/roster",
    )
    assert result.status == "season_mismatch"


def test_season_qualified_url_can_be_accepted_with_url_only_evidence():
    scraper = StandardScraper(fetcher=SeasonUrlFetcher(), scrape_profiles=False)
    team = {"ncaa_id": 509, "team": "Northwestern", "url": "https://nusports.com/sports/field-hockey", "division": "D1"}
    result = scraper._parse_roster_result(
        team, "2026", "D1", 200, CARD_HTML.replace("Field Hockey 2026", "Field Hockey Roster"),
        "https://nusports.com/sports/field-hockey/roster/2026",
        "https://nusports.com/sports/field-hockey/roster/2026",
    )
    assert result.status == "ok"
    assert result.season_verification == "url_only"


def test_wrong_season_200_response_triggers_season_url_fallback():
    class WrongSeasonFetcher(SeasonUrlFetcher):
        def fetch_many(self, items, wait_selector=None, wait_ms=None, concurrency=None):
            norm = [(i if isinstance(i, tuple) else (i, None)) for i in items]
            output = []
            for url, _referer in norm:
                self.requested.append(url)
                if url.endswith("/roster/2026"):
                    output.append((200, CARD_HTML.replace("Field Hockey 2026", "Field Hockey 2025")))
                elif url.endswith("/roster/season/2026"):
                    output.append((200, CARD_HTML))
                else:
                    output.append((404, None))
            return output

    fetcher = WrongSeasonFetcher()
    scraper = StandardScraper(fetcher=fetcher, scrape_profiles=False)
    teams = [{"ncaa_id": 509, "team": "Northwestern", "division": "D1",
              "url": "https://nusports.com/sports/field-hockey"}]
    result = scraper.scrape_rosters(teams, "2026")[0]
    assert result.status == "ok"
    assert result.source_url.endswith("/roster/season/2026")
    assert [p.name for p in result.players] == ["Jane Doe"]


def test_verified_sidearm_roster_url_is_tried_before_synthetic_fallbacks():
    class ResolvedFetcher(SeasonUrlFetcher):
        def fetch_many(self, items, wait_selector=None, wait_ms=None, concurrency=None):
            for item in items:
                url = item if isinstance(item, str) else item[0]
                self.requested.append(url)
            return [(200, CARD_HTML) for _ in items]

    fetcher = ResolvedFetcher()
    scraper = StandardScraper(fetcher=fetcher, scrape_profiles=False)
    team = {
        "ncaa_id": 509, "team": "Northwestern", "division": "D1",
        "url": "https://nusports.com/sports/field-hockey",
        "roster_url": "https://nusports.com/sports/field-hockey/roster",
        "platform": "sidearm",
    }
    result = scraper.scrape_rosters([team], "2026")[0]
    assert result.status == "ok"
    assert fetcher.requested == [team["roster_url"]]


def test_mixed_division_batch_preserves_each_team_division():
    fetcher = SeasonUrlFetcher()
    scraper = StandardScraper(fetcher=fetcher, scrape_profiles=False)
    teams = [
        {"ncaa_id": 1, "team": "One", "division": "D1", "url": "https://one.test/sports/field-hockey"},
        {"ncaa_id": 2, "team": "Two", "division": "D3", "url": "https://two.test/sports/field-hockey"},
    ]
    results = scraper.scrape_rosters(teams, "2026")
    assert [result.players[0].division for result in results] == ["D1", "D3"]


def test_past_season_urls_are_season_specific():
    from fhockey_roster_scraper import URLBuilder

    assert URLBuilder.past_season_urls("https://a.edu/sports/fh/2026-27/roster", "2021") == [
        "https://a.edu/sports/fh/2021-22/roster"]
    urls = URLBuilder.past_season_urls("https://b.edu/sports/field-hockey/roster", "2021")
    base = "https://b.edu/sports/field-hockey/roster"
    assert urls == [f"{base}/2021", f"{base}/2021-22",
                    f"{base}/season/2021", f"{base}/season/2021-22"]
