import csv
import json

import pytest

import discover_teams
from roster_publication import PublicationError


def snapshot(path, division, programs):
    value = {
        "source_url": "https://source.test/teams",
        "retrieved_at": "2026-11-05T12:00:00+00:00",
        "division": division,
        "programs": programs,
        "content_sha256": discover_teams.payload_hash(programs),
    }
    path.write_text(json.dumps(value), encoding="utf-8")


def program(org_id, school, division=None, url=None):
    value = {
        "org_id": org_id,
        "school": school,
        "url": url or f"https://{school.lower().replace(' ', '')}.test/sports/field-hockey",
    }
    if division:
        value["division"] = division
    return value


def ncaa_row(org_id, school, division, academic_year=2027, deactive="N"):
    return {
        "orgId": org_id,
        "nameOfficial": school,
        "division": division,
        "divisionRoman": {1: "I", 2: "II", 3: "III"}[division],
        "academicYear": academic_year,
        "deactive": deactive,
        "conferenceId": 99,
        "conferenceName": "Test Conference",
        "athleticWebUrl": f"www.{school.lower().replace(' ', '')}.test",
        "extraSourceField": {"retained": True},
    }


def test_offline_build_reconciles_snapshots_and_sorts_teams(tmp_path):
    sources = tmp_path / "sources"
    sources.mkdir()
    snapshot(sources / "d3.json", "D3", [program(3, "Zeta")])
    snapshot(sources / "d1.json", "D1", [program(2, "Beta"), program(1, "Alpha")])
    snapshot(sources / "d1-copy.json", "D1", [program(1, "Alpha")])

    teams, report = discover_teams.build_team_directory(sources)

    assert [(row["division"], row["school"]) for row in teams] == [
        ("D1", "Alpha"), ("D1", "Beta"), ("D3", "Zeta")
    ]
    assert report["division_counts"] == {"D1": 2, "D2": 0, "D3": 1}
    assert report["unresolved_team_count"] == 3
    alpha = next(row for row in report["programs"] if row["org_id"] == 1)
    assert len(alpha["source_records"]) == 2


def test_reviewed_override_resolves_conflicts_and_output_is_repeatable(tmp_path):
    sources = tmp_path / "sources"
    sources.mkdir()
    snapshot(sources / "a.json", "D2", [program(1, "Old Name", url="https://old.test")])
    snapshot(sources / "b.json", "D2", [program(1, "New Name", url="https://new.test")])
    overrides = tmp_path / "overrides.csv"
    overrides.write_text(
        "org_id,school,url,division,roster_url,platform,reason,evidence_url\n"
        "1,Reviewed Name,https://official.test,D2,https://official.test/roster,sidearm,source conflict,https://school.test/roster\n",
        encoding="utf-8",
    )

    with pytest.raises(PublicationError, match="require a reviewed override"):
        discover_teams.build_team_directory(sources)

    teams, report = discover_teams.build_team_directory(sources, overrides)
    output = tmp_path / "teams.csv"
    discover_teams.write_team_directory(teams, report, output, tmp_path / "report.json")
    first = output.read_bytes()
    discover_teams.write_team_directory(teams, report, output, tmp_path / "report.json")
    assert output.read_bytes() == first
    with open(output, newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows == [{
        "school": "Reviewed Name", "org_id": "1",
        "url": "https://official.test", "division": "D2",
        "roster_url": "https://official.test/roster", "platform": "sidearm",
    }]
    assert report["resolved_team_count"] == 1
    assert report["platform_counts"]["sidearm"] == 1


def test_snapshot_hash_and_resolved_ncaa_id_are_required(tmp_path):
    sources = tmp_path / "sources"
    sources.mkdir()
    path = sources / "d1.json"
    snapshot(path, "D1", [program(1, "Alpha")])
    value = json.loads(path.read_text())
    value["programs"][0]["school"] = "Tampered"
    path.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(PublicationError, match="content_sha256"):
        discover_teams.build_team_directory(sources)

    snapshot(path, "D1", [{"org_id": None, "school": "Unmatched", "url": "https://school.test"}])
    with pytest.raises(PublicationError, match="resolved NCAA org_id"):
        discover_teams.build_team_directory(sources)


def test_unknown_override_is_rejected(tmp_path):
    sources = tmp_path / "sources"
    sources.mkdir()
    snapshot(sources / "d1.json", "D1", [program(1, "Alpha")])
    overrides = tmp_path / "overrides.csv"
    overrides.write_text(
        "org_id,school,url,division,reason,evidence_url\n"
        "999,Unknown,https://unknown.test,D1,manual,https://unknown.test/evidence\n",
        encoding="utf-8",
    )
    with pytest.raises(PublicationError, match="unknown org_id 999"):
        discover_teams.build_team_directory(sources, overrides)


def test_ncaa_import_normalizes_ids_counts_and_raw_rows(tmp_path):
    payload = [
        ncaa_row(340, "La Salle University", 1),
        ncaa_row(3, "Adelphi University", 2),
        ncaa_row(16, "Albright College", 3),
    ]
    raw_content = json.dumps(payload).encode()
    result = discover_teams.write_ncaa_snapshots(tmp_path, payload, raw_content)

    assert result["team_count"] == 3
    assert result["division_counts"] == {"D1": 1, "D2": 1, "D3": 1}
    rows, _ = discover_teams.load_snapshots(tmp_path)
    la_salle = next(row for row in rows if row["org_id"] == 340)
    assert la_salle["school"] == "La Salle University"
    assert la_salle["url"] == "https://www.lasalleuniversity.test"
    assert la_salle["source_raw"]["extraSourceField"] == {"retained": True}
    raw = json.loads((tmp_path / "raw/ncaa_directory.json").read_text())
    assert raw["response_sha256"] == discover_teams.response_hash(raw_content)
    assert raw["programs"] == payload


def test_ncaa_import_rejects_duplicate_stale_and_inactive_rows():
    with pytest.raises(PublicationError) as error:
        discover_teams.normalize_ncaa_directory([
            ncaa_row(1, "Duplicate", 1),
            ncaa_row(1, "Duplicate", 1),
            ncaa_row(2, "Stale", 2, academic_year=2026),
            ncaa_row(3, "Inactive", 3, deactive="Y"),
        ])
    message = str(error.value)
    assert "duplicate orgId 1" in message
    assert "expected 2027" in message
    assert "not active" in message


class FakeRouter:
    def __init__(self, responses):
        self.responses = responses

    def fetch(self, url, browser=False):
        status, html = self.responses.get(url, (404, "not found"))
        return status, html, "browser" if browser else "requests"


def base_program(url):
    return {
        "school": "Example", "org_id": 1, "division": "D2",
        "url": url, "athletics_url": url, "sport_url": "",
        "roster_url": "https://stale.test/roster", "platform": "unknown",
        "resolution_status": "pending", "resolution_detail": "",
    }


def test_sidearm_link_resolution_uses_actual_anchors_and_verifies_2026():
    home = "https://athletics.test"
    sport = home + "/sports/field-hockey"
    roster = sport + "/roster"
    router = FakeRouter({
        home: (200, f'''<a href="{sport}">Field Hockey</a>
            <a href="{roster}">Field Hockey: Roster</a>'''),
        roster: (200, "<html><head><title>2026 Field Hockey Roster</title></head>"
                       "<body>SIDEARM Sports</body></html>"),
    })
    result = discover_teams.resolve_program(base_program(home), router)
    assert result["resolution_status"] == "resolved"
    assert result["url"] == sport
    assert result["roster_url"] == roster
    assert result["platform"] == "sidearm"


def test_prestosports_resolution_follows_sport_page_and_academic_year_roster():
    home = "https://presto.test"
    sport = home + "/sports/fh/index"
    roster = home + "/sports/fh/2026-27/roster"
    router = FakeRouter({
        home: (200, '<a href="/sports/fh/index">Field Hockey (26-27)</a>'),
        sport: (200, '<a href="/sports/fh/2026-27/roster">Roster</a>'),
        roster: (200, "<title>2026 Example Field Hockey Roster</title>"
                      "<div>prestosports</div>"),
    })
    result = discover_teams.resolve_program(base_program(home), router)
    assert result["resolution_status"] == "resolved"
    assert result["url"] == sport
    assert result["roster_url"] == roster
    assert result["platform"] == "prestosports"


def test_stale_roster_is_unresolved_and_not_written_as_2026():
    home = "https://stale.test"
    roster = home + "/sports/fh/2025-26/roster"
    router = FakeRouter({
        home: (200, '<a href="/sports/fh/index">Field Hockey</a>'
                    '<a href="/sports/fh/2025-26/roster">Roster</a>'),
        roster: (200, "<title>2025 Example Field Hockey Roster</title>prestosports"),
    })
    result = discover_teams.resolve_program(base_program(home), router)
    assert result["resolution_status"] == "unresolved"
    assert result["roster_url"] == ""
    assert "does not verify season 2026" in result["resolution_detail"]
    assert result["resolution"]["candidate_roster_url"] == roster


def test_player_profile_is_not_accepted_as_roster_index():
    home = "https://athletics.test"
    profile = home + "/sports/field-hockey/roster/jane-doe/123"
    sport = home + "/sports/field-hockey"
    roster = sport + "/roster"
    router = FakeRouter({
        home: (200, f'<a href="{profile}">Jane Doe</a><a href="{sport}">Field Hockey</a>'),
        sport: (200, f'<a href="{roster}">Roster</a>'),
        roster: (200, "<title>2026 Field Hockey Roster</title>sidearm"),
    })
    result = discover_teams.resolve_program(base_program(home), router)
    assert result["roster_url"] == roster
    assert result["roster_url"] != profile


def test_same_host_legacy_sport_hint_still_requires_verified_roster():
    home = "https://legacy.test"
    sport = home + "/sports/field-hockey"
    roster = sport + "/roster"
    router = FakeRouter({
        home: (200, "<html>no sport navigation</html>"),
        sport: (200, f'<a href="{roster}">Field Hockey: Roster</a>'),
        roster: (200, "<title>2026 Field Hockey Roster</title>sidearm"),
    })
    value = base_program(home)
    value["sport_url_hint"] = sport
    result = discover_teams.resolve_program(value, router)
    assert result["resolution_status"] == "resolved"
    assert result["url"] == sport
    assert result["roster_url"] == roster


def test_unrelated_external_field_hockey_link_is_not_sport_base():
    home = "https://chargerathletics.test"
    sport = home + "/sports/fh/index"
    roster = home + "/sports/fh/2026-27/roster"
    router = FakeRouter({
        home: (200, '<a href="https://app.spry.test/paperwork">Field Hockey</a>'
                    '<a href="#component-tabs-fieldhockey">Field Hockey</a>'
                    '<a href="/sports/fh/index">Field Hockey (26-27)</a>'
                    '<a href="/sports/fh/2026-27/roster">Roster</a>'),
        roster: (200, "<title>2026 Field Hockey Roster</title>prestosports"),
    })
    result = discover_teams.resolve_program(base_program(home), router)
    assert result["url"] == sport
    assert result["roster_url"] == roster
