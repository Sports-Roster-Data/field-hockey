import csv
import json

import pytest

import backfill_profile_details as backfill
import roster_corrections
import roster_publication as publication


PROFILE_HTML = """
<div class="sidearm-roster-player-bio">
  <div class="sidearm-roster-player-bio-item">
    <span class="sidearm-roster-player-bio-label">Hometown</span>
    <span class="sidearm-roster-player-bio-value">Media, Pa.</span>
  </div>
  <div class="sidearm-roster-player-bio-item">
    <span class="sidearm-roster-player-bio-label">High School</span>
    <span class="sidearm-roster-player-bio-value">Penncrest</span>
  </div>
  <div class="sidearm-roster-player-bio-item">
    <span class="sidearm-roster-player-bio-label">Previous School</span>
    <span class="sidearm-roster-player-bio-value">Example Prep</span>
  </div>
</div>
"""


class RecordingFetcher:
    def __init__(self, responses=None):
        self.items = []
        self.responses = responses

    def fetch_many(self, items, **_kwargs):
        self.items.extend(items)
        if self.responses is not None:
            return self.responses
        return [(200, PROFILE_HTML) for _ in items]

    def close(self):
        pass


def team(ncaa_id=1, name="Example", division="D1"):
    return {
        "team": name,
        "ncaa_id": ncaa_id,
        "url": f"https://example{ncaa_id}.test/sports/field-hockey",
        "division": division,
    }


def player(team_config, name="Missing", jersey="1", complete=False, url=None, season="2026"):
    return {
        "team": team_config["team"],
        "season": season,
        "division": team_config["division"],
        "name": name,
        "jersey": jersey,
        "position": "M",
        "height": "",
        "major": "",
        "hometown": "Boston, Mass." if complete else "",
        "high_school": "Boston Latin" if complete else "",
        "previous_school": "Another College" if complete else "",
        "url": (
            f"https://example{team_config['ncaa_id']}.test/sports/fh/roster/{name.lower()}"
            if url is None else url
        ),
        "class": "Fr.",
        "ncaa_id": team_config["ncaa_id"],
    }


def cache(team_config, players, season="2026", historical=False):
    value = {
        "team": team_config["team"],
        "ncaa_id": team_config["ncaa_id"],
        "url": team_config["url"],
        "status": "ok",
        "detail": "",
        "player_count": len(players),
        "players": players,
        "platform": "sidearm",
    }
    if not historical:
        value.update({
            "schema_version": 2,
            "season": season,
            "division": team_config["division"],
            "fetched_at": "2026-11-05T12:00:00+00:00",
            "requested_url": team_config["url"] + f"/roster/{season}",
            "source_url": team_config["url"] + f"/roster/{season}?view=1",
            "fetcher": "BrowserFetcher",
            "season_verification": "matched",
        })
    return value


def write_manifest(raw_dir, teams):
    path = raw_dir / "teams.csv"
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["school", "org_id", "url", "division"])
        writer.writeheader()
        for config in teams:
            writer.writerow({
                "school": config["team"],
                "org_id": config["ncaa_id"],
                "url": config["url"],
                "division": config["division"],
            })
    return path


def write_cache(raw_dir, team_config, players, season="2026", historical=False):
    path = raw_dir / "teams" / f"{team_config['ncaa_id']}_{season}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(cache(team_config, players, season=season, historical=historical)),
        encoding="utf-8",
    )
    return path


def setup_season(raw_dir, players=None, season="2026"):
    config = team()
    if players is None:
        players = [
            player(config, "Missing"),
            player(config, "Complete", jersey="2", complete=True),
        ]
    manifest = write_manifest(raw_dir, [config])
    path = write_cache(raw_dir, config, players, season=season, historical=season < "2026")
    return config, players, manifest, path


def make_runner(monkeypatch, raw_dir, manifest, fetcher, season="2026", **kwargs):
    monkeypatch.setattr(backfill, "build_fetcher", lambda *_args, **_kwargs: fetcher)
    return backfill.ProfileBackfiller(
        raw_dir, season, teams_csv=manifest, **kwargs
    )


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_backfill_updates_cache_rebuilds_aggregates_and_resumes(tmp_path, monkeypatch):
    _config, _players, manifest, cache_path = setup_season(tmp_path)
    fetcher = RecordingFetcher()
    runner = make_runner(monkeypatch, tmp_path, manifest, fetcher)
    report = runner.run(batch_size=1)
    runner.close()

    assert len(fetcher.items) == 1
    updated = read_json(cache_path)["players"][0]
    assert updated["hometown"] == "Media, Pa."
    assert updated["high_school"] == "Penncrest"
    assert updated["previous_school"] == "Example Prep"
    assert report["generated_at"]
    assert report["player_count"] == 2
    assert report["before_missing"] == {"hometown": 1, "high_school": 1, "previous_school": 1}
    assert report["after_missing"] == {"hometown": 0, "high_school": 0, "previous_school": 0}
    assert report["summary"]["updated"] == 1
    assert report["summary"]["not_needed"] == 1
    assert list(report["player_results"]) == [
        "1:url:https://example1.test/sports/fh/roster/missing",
        "1:url:https://example1.test/sports/fh/roster/complete",
    ]

    with open(tmp_path / "csv" / "rosters_fhockey_2026.csv", newline="", encoding="utf-8") as handle:
        assert list(csv.DictReader(handle))[0]["high_school"] == "Penncrest"
    aggregate = read_json(tmp_path / "json" / "rosters_fhockey_2026.json")
    assert aggregate == read_json(cache_path)["players"]

    second_fetcher = RecordingFetcher()
    runner = make_runner(monkeypatch, tmp_path, manifest, second_fetcher)
    resumed = runner.run()
    runner.close()
    assert second_fetcher.items == []
    assert resumed["before_missing"] == report["before_missing"]
    assert resumed["player_count"] == 2
    assert resumed["after_missing"] == report["after_missing"]


def test_backfill_normalizes_duplicate_school_fields_without_fetching(tmp_path, monkeypatch):
    config, players, manifest, cache_path = setup_season(tmp_path)
    players[1]["previous_school"] = "boston latin"
    write_cache(tmp_path, config, players)
    fetcher = RecordingFetcher()
    runner = make_runner(monkeypatch, tmp_path, manifest, fetcher)
    report = runner.run(normalize_only=True)
    runner.close()

    normalized = read_json(cache_path)["players"][1]
    assert normalized["high_school"] == "Boston Latin"
    assert normalized["previous_school"] == ""
    assert report["deduplicated_school_fields"] == 1
    assert fetcher.items == []


def test_reordered_roster_resumes_by_profile_url_not_legacy_index(tmp_path, monkeypatch):
    config = team()
    players = [player(config, "First"), player(config, "Second", jersey="2")]
    manifest = write_manifest(tmp_path, [config])
    cache_path = write_cache(tmp_path, config, players)
    first_fetcher = RecordingFetcher(responses=[(200, PROFILE_HTML), (500, "")])
    runner = make_runner(monkeypatch, tmp_path, manifest, first_fetcher)
    first_report = runner.run(batch_size=2)
    runner.close()
    assert [result["status"] for result in first_report["player_results"].values()] == [
        "updated", "failed"
    ]

    reordered = [players[1], dict(players[0])]
    reordered[1].update({
        "hometown": "Media, Pa.", "high_school": "Penncrest",
        "previous_school": "Example Prep",
    })
    write_cache(tmp_path, config, reordered)
    second_fetcher = RecordingFetcher()
    runner = make_runner(monkeypatch, tmp_path, manifest, second_fetcher)
    resumed = runner.run()
    runner.close()

    assert second_fetcher.items == [
        ("https://example1.test/sports/fh/roster/second", "https://example1.test")
    ]
    assert resumed["player_results"][
        "1:url:https://example1.test/sports/fh/roster/first"
    ]["status"] == "not_needed"
    assert resumed["player_results"][
        "1:url:https://example1.test/sports/fh/roster/second"
    ]["status"] == "updated"
    assert set(resumed["player_results"]).isdisjoint({"1:0", "1:1"})
    assert [row["name"] for row in read_json(cache_path)["players"]] == ["Second", "First"]


def test_url_less_keys_are_deterministic_and_ignore_enriched_fields(tmp_path, monkeypatch):
    config = team()
    players = [
        player(config, "No URL", url=""),
        player(config, "Also No URL", jersey="2", url=""),
    ]
    manifest = write_manifest(tmp_path, [config])
    write_cache(tmp_path, config, players)
    fetcher = RecordingFetcher()
    runner = make_runner(monkeypatch, tmp_path, manifest, fetcher)
    first = runner.run()
    runner.close()

    keys = list(first["player_results"])
    assert len(set(keys)) == 2
    assert all(key.startswith("1:digest:") for key in keys)
    assert fetcher.items == []
    players[0]["hometown"] = "Changed, Pa."
    players.reverse()
    write_cache(tmp_path, config, players)

    runner = make_runner(monkeypatch, tmp_path, manifest, RecordingFetcher())
    second = runner.run()
    runner.close()
    assert set(second["player_results"]) == set(keys)
    assert second["before_missing"] == first["before_missing"]


def test_url_less_identity_collision_is_rejected(tmp_path, monkeypatch):
    config = team()
    duplicate = player(config, "Same Person", url="")
    players = [duplicate, dict(duplicate)]
    manifest = write_manifest(tmp_path, [config])
    write_cache(tmp_path, config, players)
    runner = make_runner(monkeypatch, tmp_path, manifest, RecordingFetcher())

    with pytest.raises(ValueError, match="identity collision"):
        runner.run()
    runner.close()


def test_orphan_cache_is_excluded_from_results_and_publication(tmp_path, monkeypatch):
    config, _players, manifest, _path = setup_season(tmp_path)
    orphan = team(999, "Orphan", "D3")
    write_cache(tmp_path, orphan, [player(orphan, "Orphan Player")])
    runner = make_runner(monkeypatch, tmp_path, manifest, RecordingFetcher())
    report = runner.run()
    runner.close()

    assert {result["ncaa_id"] for result in report["player_results"].values()} == {1}
    aggregate = read_json(tmp_path / "json" / "rosters_fhockey_2026.json")
    assert {row["ncaa_id"] for row in aggregate} == {1}
    assert read_json(tmp_path / "teams" / "999_2026.json")["players"][0]["name"] == "Orphan Player"


def test_changed_identities_recompute_baseline_and_prune_removed_results(tmp_path, monkeypatch):
    config, players, manifest, _path = setup_season(tmp_path)
    runner = make_runner(monkeypatch, tmp_path, manifest, RecordingFetcher())
    first = runner.run()
    runner.close()
    removed_key = next(
        key for key, result in first["player_results"].items() if result["name"] == "Missing"
    )
    retained_key = next(
        key for key, result in first["player_results"].items() if result["name"] == "Complete"
    )

    replacement = player(config, "Replacement", jersey="3")
    replacement["previous_school"] = "Existing College"
    write_cache(tmp_path, config, [players[1], replacement])
    runner = make_runner(monkeypatch, tmp_path, manifest, RecordingFetcher())
    changed = runner.run()
    runner.close()

    assert removed_key not in changed["player_results"]
    assert retained_key in changed["player_results"]
    assert changed["before_missing"] == {
        "hometown": 1,
        "high_school": 1,
        "previous_school": 0,
    }
    assert changed["player_count"] == 2
    assert changed["after_missing"] == {
        "hometown": 0,
        "high_school": 0,
        "previous_school": 0,
    }


def test_cache_rewrites_preserve_roster_fetched_at_and_provenance(tmp_path, monkeypatch):
    config, players, manifest, cache_path = setup_season(tmp_path)
    players[1]["previous_school"] = "boston latin"
    write_cache(tmp_path, config, players)
    original = read_json(cache_path)
    expected_metadata = {key: value for key, value in original.items() if key != "players"}
    runner = make_runner(monkeypatch, tmp_path, manifest, RecordingFetcher())

    runner.run(normalize_only=True)
    runner.close()

    rewritten = read_json(cache_path)
    assert {key: value for key, value in rewritten.items() if key != "players"} == expected_metadata
    assert rewritten["fetched_at"] == "2026-11-05T12:00:00+00:00"
    assert rewritten["source_url"].endswith("?view=1")
    assert rewritten["season_verification"] == "matched"


def test_missing_expected_cache_leaves_known_good_aggregate_untouched(tmp_path, monkeypatch):
    first = team(1, "First")
    second = team(2, "Second", "D2")
    manifest = write_manifest(tmp_path, [first, second])
    write_cache(tmp_path, first, [player(first)])
    aggregate = tmp_path / "json" / "rosters_fhockey_2026.json"
    aggregate.parent.mkdir(parents=True)
    aggregate.write_text("known good", encoding="utf-8")
    runner = make_runner(monkeypatch, tmp_path, manifest, RecordingFetcher())

    with pytest.raises(publication.PublicationError, match="missing cache"):
        runner.run(normalize_only=True)
    runner.close()
    assert aggregate.read_text(encoding="utf-8") == "known good"


def test_refreshed_sparse_cache_is_retried_not_marked_already_enriched(tmp_path, monkeypatch):
    config, _players, manifest, cache_path = setup_season(tmp_path)
    first_fetcher = RecordingFetcher()
    runner = make_runner(monkeypatch, tmp_path, manifest, first_fetcher)
    first = runner.run()
    runner.close()
    filled_key = next(
        key for key, result in first["player_results"].items() if result["name"] == "Missing"
    )
    players = read_json(cache_path)["players"]
    sparse = [dict(players[0]), dict(players[1])]
    sparse[0]["hometown"] = ""
    sparse[0]["high_school"] = ""
    sparse[0]["previous_school"] = ""
    write_cache(tmp_path, config, sparse)

    second_fetcher = RecordingFetcher()
    runner = make_runner(monkeypatch, tmp_path, manifest, second_fetcher)
    second = runner.run()
    runner.close()

    assert len(second_fetcher.items) == 1
    assert second["player_results"][filled_key]["status"] == "updated"
    assert second["after_missing"] == {"hometown": 0, "high_school": 0, "previous_school": 0}


def test_current_season_requires_division_but_legacy_manifest_allows_blank(tmp_path, monkeypatch):
    config = team(division="")
    players = [player(config, season="2025")]
    manifest = write_manifest(tmp_path, [config])
    write_cache(tmp_path, config, players, season="2025", historical=True)
    runner = make_runner(monkeypatch, tmp_path, manifest, RecordingFetcher(), season="2025")
    report = runner.run(normalize_only=True)
    runner.close()
    assert report["player_count"] == 1

    current_players = [player(config)]
    write_cache(tmp_path, config, current_players)
    runner = make_runner(monkeypatch, tmp_path, manifest, RecordingFetcher())
    with pytest.raises(publication.PublicationError, match="division must"):
        runner.run(normalize_only=True)
    runner.close()


def test_backfilled_values_are_published_for_a_corrected_player(
        tmp_path, corrections_dir, monkeypatch):
    config, players, manifest, cache_path = setup_season(tmp_path)
    entry = dict.fromkeys(roster_corrections.LOG_COLUMNS, "")
    entry.update(season="2026", ncaa_id="1", name="Missing", jersey="1",
                 column="name", old_value="Missing", new_value="Found", action="set")
    corrections_dir.mkdir()
    roster_corrections.log_path("2026").write_text(roster_corrections.format_log([entry]))

    runner = make_runner(monkeypatch, tmp_path, manifest, RecordingFetcher())
    runner.run()
    runner.close()

    published = read_json(tmp_path / "json" / "rosters_fhockey_2026.json")[0]
    assert (published["name"], published["high_school"]) == ("Found", "Penncrest")
    assert read_json(cache_path)["players"][0]["name"] == "Missing"
    snapshot = publication.load_snapshot(tmp_path, "2026", [config])
    assert publication.validate_profile_report(tmp_path, snapshot, required=True) == []
