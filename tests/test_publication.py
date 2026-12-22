import csv
import json
import sys

import pytest

import roster_publication as publication


def team(ncaa_id=1, name="Example", division="D1"):
    return {
        "team": name,
        "ncaa_id": ncaa_id,
        "url": f"https://example{ncaa_id}.test/sports/field-hockey",
        "division": division,
    }


def player(team_config, name="Jane Doe", jersey="1"):
    return {
        "team": team_config["team"],
        "season": "2026",
        "division": team_config["division"],
        "name": name,
        "jersey": jersey,
        "position": "M",
        "height": "",
        "major": "",
        "hometown": "",
        "high_school": "",
        "previous_school": "",
        "url": f"https://example{team_config['ncaa_id']}.test/{name.replace(' ', '-').lower()}",
        "class": "Fr.",
        "ncaa_id": team_config["ncaa_id"],
    }


def cache(team_config, players=None, status="ok", historical=False):
    if players is None:
        players = [player(team_config)]
    value = {
        "team": team_config["team"],
        "ncaa_id": team_config["ncaa_id"],
        "url": team_config["url"],
        "status": status,
        "detail": "" if status == "ok" else status,
        "player_count": len(players),
        "players": players,
    }
    if not historical:
        value.update({
            "schema_version": 2,
            "season": "2026",
            "division": team_config["division"],
            "fetched_at": "2026-11-05T12:00:00+00:00",
            "requested_url": team_config["url"] + "/roster/2026",
            "source_url": team_config["url"] + "/roster/2026",
            "fetcher": "BrowserFetcher",
            "season_verification": "matched",
        })
    return value


def write_cache(raw_dir, team_config, value, season="2026"):
    path = publication.cache_path(raw_dir, team_config, season)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def test_publication_uses_all_manifest_caches_not_selected_team(tmp_path):
    teams = [team(1, "First"), team(2, "Second", "D2")]
    write_cache(tmp_path, teams[0], cache(teams[0]))
    write_cache(tmp_path, teams[1], cache(teams[1]))

    snapshot = publication.load_snapshot(tmp_path, "2026", teams)
    coverage = publication.publish_snapshot(tmp_path, snapshot)

    assert coverage["publication_status"] == "complete"
    assert [p["team"] for p in snapshot.players] == ["First", "Second"]
    aggregate = json.loads((tmp_path / "json/rosters_fhockey_2026.json").read_text())
    assert aggregate == snapshot.players
    with open(tmp_path / "csv/rosters_fhockey_2026.csv", newline="") as handle:
        assert [row["team"] for row in csv.DictReader(handle)] == ["First", "Second"]
    assert json.loads((tmp_path / "reports/zero_players_fhockey_2026.json").read_text()) == []
    assert json.loads((tmp_path / "reports/failed_teams_fhockey_2026.json").read_text()) == []


def test_missing_cache_leaves_existing_aggregate_untouched(tmp_path):
    teams = [team(1), team(2, "Missing")]
    write_cache(tmp_path, teams[0], cache(teams[0]))
    aggregate = tmp_path / "json/rosters_fhockey_2026.json"
    aggregate.parent.mkdir(parents=True)
    aggregate.write_text("sentinel", encoding="utf-8")

    with pytest.raises(publication.PublicationError, match="missing cache"):
        publication.load_snapshot(tmp_path, "2026", teams)

    assert aggregate.read_text(encoding="utf-8") == "sentinel"


def test_failed_then_fixed_team_rewrites_report_as_empty_array(tmp_path):
    teams = [team(1)]
    failed = cache(teams[0], players=[], status="http_error")
    write_cache(tmp_path, teams[0], failed)
    snapshot = publication.load_snapshot(tmp_path, "2026", teams)
    publication.publish_snapshot(tmp_path, snapshot)
    report_path = tmp_path / "reports/failed_teams_fhockey_2026.json"
    assert json.loads(report_path.read_text())[0]["status"] == "http_error"

    write_cache(tmp_path, teams[0], cache(teams[0]))
    snapshot = publication.load_snapshot(tmp_path, "2026", teams)
    publication.publish_snapshot(tmp_path, snapshot)
    assert json.loads(report_path.read_text()) == []


def test_orphan_cache_is_excluded(tmp_path):
    teams = [team(1)]
    orphan = team(999, "Orphan")
    write_cache(tmp_path, teams[0], cache(teams[0]))
    write_cache(tmp_path, orphan, cache(orphan))

    snapshot = publication.load_snapshot(tmp_path, "2026", teams)
    publication.publish_snapshot(tmp_path, snapshot)

    aggregate = json.loads((tmp_path / "json/rosters_fhockey_2026.json").read_text())
    assert [p["ncaa_id"] for p in aggregate] == [1]


def test_reviewed_exception_requires_partial_mode(tmp_path):
    teams = [team(1)]
    write_cache(tmp_path, teams[0], cache(teams[0], players=[], status="empty"))
    snapshot = publication.load_snapshot(tmp_path, "2026", teams)
    exceptions = {1: {"org_id": "1", "reason": "site unavailable", "review_date": "2026-11-05"}}

    _, problems = publication.assess_snapshot(snapshot, exceptions=exceptions)
    assert any("--allow-partial" in problem for problem in problems)
    coverage, problems = publication.assess_snapshot(
        snapshot, exceptions=exceptions, allow_partial=True
    )
    assert problems == []
    assert coverage["publication_status"] == "partial"
    assert coverage["divisions"]["D1"]["waived"] == 1


def test_historical_rebuild_accepts_legacy_cache_and_preserves_blank_division(tmp_path):
    legacy_team = team(1)
    legacy_team["division"] = ""
    legacy_player = player(legacy_team)
    legacy_player["division"] = ""
    write_cache(tmp_path, legacy_team, cache(legacy_team, [legacy_player], historical=True))

    snapshot = publication.load_snapshot(tmp_path, "2026", [legacy_team], historical=True)
    coverage = publication.publish_snapshot(tmp_path, snapshot, historical=True)

    assert coverage["player_count"] == 1
    aggregate = json.loads((tmp_path / "json/rosters_fhockey_2026.json").read_text())
    assert aggregate[0]["division"] == ""


def test_validate_detects_csv_cache_disagreement(tmp_path):
    teams = [team(1)]
    write_cache(tmp_path, teams[0], cache(teams[0]))
    snapshot = publication.load_snapshot(tmp_path, "2026", teams)
    publication.publish_snapshot(tmp_path, snapshot)
    csv_path = tmp_path / "csv/rosters_fhockey_2026.csv"
    csv_path.write_text("team,name\nWrong,Player\n", encoding="utf-8")

    assert publication.validate_publication(tmp_path, snapshot)


def test_season_must_be_four_digit_year(tmp_path):
    with pytest.raises(publication.PublicationError, match="four-digit"):
        publication.load_snapshot(tmp_path, "26", [team(1)])


def test_manifest_rejects_duplicate_ids_and_missing_division(tmp_path):
    path = tmp_path / "teams.csv"
    path.write_text(
        "school,org_id,url,division\n"
        "One,1,https://one.test,D1\n"
        "Duplicate,1,https://two.test,D2\n",
        encoding="utf-8",
    )
    with pytest.raises(publication.PublicationError, match="duplicate org_id"):
        publication.load_team_manifest(path, require_division=True)

    path.write_text("school,org_id,url,division\nOne,1,https://one.test,\n", encoding="utf-8")
    with pytest.raises(publication.PublicationError, match="division must"):
        publication.load_team_manifest(path, require_division=True)


def test_invalid_staging_input_leaves_promotion_destination_untouched(tmp_path, monkeypatch):
    source, destination = tmp_path / "source", tmp_path / "destination"
    manifest = tmp_path / "teams.csv"
    manifest.write_text(
        "school,org_id,url,division\nExample,1,https://example1.test/sports/field-hockey,D1\n",
        encoding="utf-8",
    )
    teams = [team(1)]
    write_cache(source, teams[0], cache(teams[0], players=[], status="empty"))
    sentinel = destination / "json/rosters_fhockey_2026.json"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_text("sentinel", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "roster_publication.py", "promote", "--season", "2026",
        "--teams-csv", str(manifest), "--source", str(source), "--dest", str(destination),
    ])

    with pytest.raises(publication.PublicationError, match="unwaived"):
        publication.main()
    assert sentinel.read_text(encoding="utf-8") == "sentinel"


def test_profile_report_validation_catches_stale_counts_and_pending_profiles(tmp_path):
    teams = [team(1)]
    write_cache(tmp_path, teams[0], cache(teams[0]))
    snapshot = publication.load_snapshot(tmp_path, "2026", teams)
    publication.atomic_json_dump(tmp_path / "reports/profile_enrichment_fhockey_2026.json", {
        "season": "2026", "player_count": 29, "generated_at": "",
        "after_missing": {"hometown": 0, "high_school": 0, "previous_school": 0},
        "summary": {"pending": 1, "failed": 2},
        "player_results": {"1:0": {}, "1:1": {}},
    })
    problems = publication.validate_profile_report(tmp_path, snapshot, required=True)
    assert any("player_count" in problem for problem in problems)
    assert any("generated_at" in problem for problem in problems)
    assert any("player_results" in problem for problem in problems)
    assert any("unstable identity" in problem for problem in problems)
    assert any("pending" in problem for problem in problems)
    assert any("failed" in problem for problem in problems)
    assert any("after_missing" in problem for problem in problems)


def test_profile_report_rejects_same_sized_but_different_roster(tmp_path):
    teams = [team(1)]
    write_cache(tmp_path, teams[0], cache(teams[0]))
    snapshot = publication.load_snapshot(tmp_path, "2026", teams)
    other = player(teams[0], name="Different Player")
    wrong_key = publication.player_report_key(1, other)
    publication.atomic_json_dump(tmp_path / "reports/profile_enrichment_fhockey_2026.json", {
        "season": "2026", "generated_at": "2026-11-05T12:00:00+00:00", "player_count": 1,
        "after_missing": {"hometown": 1, "high_school": 1, "previous_school": 1},
        "summary": {"pending": 0, "failed": 0}, "player_results": {wrong_key: {}},
    })
    problems = publication.validate_profile_report(tmp_path, snapshot, required=True)
    assert any("identities do not match" in problem for problem in problems)


def test_promotion_failure_restores_every_written_file(tmp_path, monkeypatch):
    source, destination = tmp_path / "source", tmp_path / "destination"
    teams = [team(1, "First"), team(2, "Second")]
    for team_config in teams:
        write_cache(source, team_config, cache(team_config))
    destination_json = destination / "json/rosters_fhockey_2026.json"
    destination_json.parent.mkdir(parents=True)
    destination_json.write_text("sentinel", encoding="utf-8")
    destination_cache = publication.cache_path(destination, teams[0], "2026")
    destination_cache.parent.mkdir(parents=True)
    destination_cache.write_text(json.dumps(cache(teams[0])), encoding="utf-8")
    snapshot = publication.load_snapshot(source, "2026", teams)

    original_dump = publication.atomic_json_dump
    calls = {"count": 0}

    def failing_dump(path, value):
        calls["count"] += 1
        if calls["count"] == 2:
            raise OSError("simulated mid-promotion failure")
        return original_dump(path, value)

    monkeypatch.setattr(publication, "atomic_json_dump", failing_dump)
    with pytest.raises(OSError, match="simulated mid-promotion failure"):
        publication.promote_snapshot(source, destination, snapshot)
    monkeypatch.setattr(publication, "atomic_json_dump", original_dump)

    assert destination_json.read_text(encoding="utf-8") == "sentinel"
    assert json.loads(destination_cache.read_text()) == cache(teams[0])
    assert not publication.cache_path(destination, teams[1], "2026").exists()


def test_validate_catches_corrupt_coverage_report(tmp_path):
    teams = [team(1)]
    write_cache(tmp_path, teams[0], cache(teams[0]))
    snapshot = publication.load_snapshot(tmp_path, "2026", teams)
    coverage = publication.publish_snapshot(tmp_path, snapshot)
    report_path = tmp_path / "reports/coverage_fhockey_2026.json"
    stale = dict(coverage)
    stale["player_count"] = 999
    publication.atomic_json_dump(report_path, stale)

    assert publication.validate_coverage_report(tmp_path, coverage)


def test_successful_promotion_changes_only_target_season(tmp_path, monkeypatch):
    source, destination = tmp_path / "source", tmp_path / "destination"
    manifest = tmp_path / "teams.csv"
    manifest.write_text(
        "school,org_id,url,division\nExample,1,https://example1.test/sports/field-hockey,D1\n",
        encoding="utf-8",
    )
    teams = [team(1)]
    write_cache(source, teams[0], cache(teams[0]))
    snapshot = publication.load_snapshot(source, "2026", teams)
    publication.publish_snapshot(source, snapshot)
    publication.atomic_json_dump(
        source / "reports/profile_enrichment_fhockey_2026.json", {
            "season": "2026",
            "generated_at": "2026-11-05T12:00:00+00:00",
            "player_count": 1,
            "after_missing": {"hometown": 1, "high_school": 1, "previous_school": 1},
            "summary": {"pending": 0, "failed": 0},
            "player_results": {"1:url:https://example1.test/jane-doe": {"status": "no_values"}},
        }
    )
    other_season = destination / "json/rosters_fhockey_2025.json"
    other_season.parent.mkdir(parents=True)
    other_season.write_text("sentinel", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "roster_publication.py", "promote", "--season", "2026",
        "--teams-csv", str(manifest), "--source", str(source), "--dest", str(destination),
    ])

    publication.main()
    assert other_season.read_text(encoding="utf-8") == "sentinel"
    promoted = json.loads((destination / "json/rosters_fhockey_2026.json").read_text())
    assert [p["name"] for p in promoted] == ["Jane Doe"]
    assert (destination / "reports/profile_enrichment_fhockey_2026.json").exists()


def test_manifest_resolves_division_and_membership_by_season(tmp_path):
    path = tmp_path / "teams.csv"
    path.write_text(
        "school,org_id,url,division,division_2021,last_season\n"
        "Always,1,https://a.example.edu,D1,,\n"
        "Moved,2,https://b.example.edu,D1,D2,2023\n",
        encoding="utf-8",
    )

    def divisions(season):
        teams = publication.load_team_manifest(path, require_division=True, season=season)
        return {t["team"]: t["division"] for t in teams}

    assert divisions("2021") == {"Always": "D1", "Moved": "D2"}
    assert divisions("2023") == {"Always": "D1", "Moved": "D1"}
    assert divisions("2024") == {"Always": "D1"}


def test_manifest_omits_programs_before_their_first_season(tmp_path):
    path = tmp_path / "teams.csv"
    header = "school,org_id,url,division,first_season,last_season\n"
    path.write_text(
        header
        + "Always,1,https://a.example.edu,D1,,\n"
        + "New,2,https://b.example.edu,D3,2023,\n"
        + "Brief,3,https://c.example.edu,D2,2022,2023\n",
        encoding="utf-8",
    )

    def names(season):
        return [t["team"] for t in publication.load_team_manifest(path, season=season)]

    assert names("2021") == ["Always"]
    assert names("2022") == ["Always", "Brief"]
    assert names("2023") == ["Always", "New", "Brief"]
    assert names("2024") == ["Always", "New"]
    assert names(None) == ["Always", "New", "Brief"]

    path.write_text(header + "Bad,1,https://a.example.edu,D1,23,\n", encoding="utf-8")
    with pytest.raises(publication.PublicationError, match="first_season must be"):
        publication.load_team_manifest(path, season="2023")


def test_exceptions_with_a_season_column_apply_only_to_that_season(tmp_path):
    path = tmp_path / "exceptions.csv"
    path.write_text(
        "season,org_id,reason,review_date\n"
        "2021,1,blocked,2026-12-22\n"
        "2022,1,blocked,2026-12-22\n"
        "2022,2,redirect,2026-12-22\n",
        encoding="utf-8",
    )
    assert set(publication.load_exceptions(path, season="2021")) == {1}
    assert set(publication.load_exceptions(path, season="2022")) == {1, 2}
    assert publication.load_exceptions(path, season="2023") == {}
    with pytest.raises(publication.PublicationError, match="season is required"):
        publication.load_exceptions(path)


def test_historical_snapshot_checks_division_when_manifest_has_one(tmp_path):
    config = team(1)
    legacy_player = player(config)
    legacy_player["division"] = ""
    write_cache(tmp_path, config, cache(config, [legacy_player]))

    with pytest.raises(publication.PublicationError, match="wrong division"):
        publication.load_snapshot(tmp_path, "2026", [config], historical=True)
