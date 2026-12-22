"""Corrections log, its use in publication, and the editor's API."""
import csv
import json

import pytest

import app as editor
import roster_corrections as rc
import roster_publication as publication
from test_publication import cache, player, team, write_cache

BASE = "http://127.0.0.1"


def entry(p, column="", new="", old="", action="set", batch="b1", season="2026"):
    return {
        "season": season, "ncaa_id": str(p["ncaa_id"]), "team": p["team"], "name": p["name"],
        "jersey": p["jersey"], "column": column, "old_value": old, "new_value": new,
        "action": action, "batch_id": batch, "note": "why", "edited_at": "2026-12-22T12:00:00",
    }


@pytest.fixture
def players():
    return [player(team(), "Ann Lee", "1"), player(team(), "Bea Cole", "2")]


def test_corrections_leave_scraped_players_untouched(players):
    before = json.loads(json.dumps(players))
    result, keys, report = rc.apply_corrections(players, [
        entry(players[0], "hometown", "Media, Pa."), entry(players[1], action="delete_row"),
    ])
    assert [p["hometown"] for p in result] == ["Media, Pa."]
    assert keys == [("1", "Ann Lee", "1")]
    assert report == {"unmatched": [], "stale": []}
    assert players == before


def test_renamed_player_is_still_found_by_later_corrections(players):
    result, _, report = rc.apply_corrections(players, [
        entry(players[0], "name", "Anne Lee", "Ann Lee"), entry(players[0], "class", "Junior", "Fr."),
    ])
    assert (result[0]["name"], result[0]["class"]) == ("Anne Lee", "Junior")
    assert report["unmatched"] == []


def test_unmatched_and_stale_corrections_are_reported(players):
    gone = {**players[0], "name": "Nobody"}
    result, _, report = rc.apply_corrections(players, [
        entry(gone, "height", "5-4"),
        entry(players[0], "class", "Senior", old="Junior"),
        entry(players[1], "class", "Fr.", old="So."),  # the scrape now agrees
    ])
    assert [e["name"] for e in report["unmatched"]] == ["Nobody"]
    assert [(e["name"], e["current"]) for e in report["stale"]] == [("Ann Lee", "Fr.")]
    assert result[0]["class"] == "Senior"


def test_indistinguishable_players_are_not_corrected(players):
    twins = [players[0], dict(players[0])]
    result, _, report = rc.apply_corrections(twins, [entry(players[0], "height", "5-4")])
    assert result == twins and len(report["unmatched"]) == 1


def test_log_round_trips_and_rejects_bad_rows(tmp_path, players):
    path = tmp_path / "log.csv"
    good = entry(players[0], "hometown", 'Say "hi", Pa.')
    path.write_text(rc.format_log([good]), encoding="utf-8")
    assert rc.read_log(path, "2026") == [good]
    for bad, message in [
        (entry(players[0], "team", "X"), "cannot be corrected"),
        (entry(players[0], action="move"), "unknown action"),
        (entry(players[0], "name", ""), "cannot be blank"),
        (entry(players[0], "class", "Jr.", season="2025"), "season must be"),
    ]:
        path.write_text(rc.format_log([bad]), encoding="utf-8")
        with pytest.raises(rc.CorrectionError, match=message):
            rc.read_log(path, "2026")


def test_publication_applies_the_committed_log(tmp_path, corrections_dir, players):
    config = team()
    write_cache(tmp_path, config, cache(config, players))
    corrections_dir.mkdir()
    rc.log_path("2026").write_text(
        rc.format_log([entry(players[0], "hometown", "Media, Pa.")]), encoding="utf-8")

    snapshot = publication.load_snapshot(tmp_path, "2026", [config])
    coverage = publication.publish_snapshot(tmp_path, snapshot)

    assert publication.validate_publication(tmp_path, snapshot) == []
    published = json.loads((tmp_path / "json/rosters_fhockey_2026.json").read_text())
    assert published[0]["hometown"] == "Media, Pa."
    assert coverage["corrections"] == {"changes": 1, "unmatched": [], "stale": []}
    assert [p["hometown"] for p in snapshot.scraped_players] == ["", ""]


@pytest.fixture
def root(tmp_path, players):
    """A small repository with a 2026 and a 2023 season."""
    config = team()
    (tmp_path / "data/manifests").mkdir(parents=True)
    manifest = f"school,org_id,url,division\n{config['team']},1,{config['url']},D1\n"
    (tmp_path / "teams.csv").write_text(manifest)
    (tmp_path / "data/manifests/teams_2021_2025.csv").write_text(manifest)
    for season in ("2023", "2026"):
        value = cache(config, [{**p, "season": season} for p in players])
        write_cache(tmp_path / "data/raw", config, {**value, "season": season}, season)
        editor.Season(season, tmp_path).save([])
    editor.app.config.update(ROOT=tmp_path, DEFAULT_SEASON=None)
    return tmp_path


@pytest.fixture
def client(root):
    return editor.app.test_client()


def send(client, changes, note="why", season="2026", **extra):
    return client.post(f"/api/corrections?season={season}", base_url=BASE,
                       json={"note": note, "changes": changes, **extra})


def published(root, season="2026"):
    with open(root / f"data/raw/csv/rosters_fhockey_{season}.csv", newline="") as handle:
        return list(csv.DictReader(handle))


ANN, BEA = ["1", "Ann Lee", "1"], ["1", "Bea Cole", "2"]


@pytest.mark.parametrize("season", ["2023", "2026"])
def test_edit_then_undo_restores_the_published_files(client, root, season):
    caches = {p: p.read_bytes() for p in (root / "data/raw/teams").iterdir()}
    outputs = [root / f"data/raw/{kind}/rosters_fhockey_{season}.{kind}" for kind in ("csv", "json")]
    before = [p.read_bytes() for p in outputs]

    saved = send(client, [
        {"key": ANN, "column": "hometown", "new_value": "  Media,  Pa. "},
        {"key": BEA, "action": "delete_row"},
    ], season=season).get_json()
    assert saved["saved"] == 2
    assert [(r["name"], r["hometown"]) for r in published(root, season)] == [("Ann Lee", "Media, Pa.")]
    rows = client.get(f"/api/rows?season={season}", base_url=BASE).get_json()["rows"]
    assert [(r["_key"], r["_corrected"]) for r in rows] == [(ANN, ["hometown"])]
    batch = client.get(f"/api/batches?season={season}", base_url=BASE).get_json()[0]
    assert (batch["note"], batch["count"]) == ("why", 2)

    client.delete(f"/api/batches/{saved['batch_id']}?season={season}", base_url=BASE, json={})
    assert [p.read_bytes() for p in outputs] == before
    assert not (root / f"corrections/corrections_{season}.csv").exists()
    assert {p: p.read_bytes() for p in caches} == caches


def test_second_edit_records_the_corrected_value_as_old(client, root):
    send(client, [{"key": ANN, "column": "name", "new_value": "Anne Lee"}])
    send(client, [{"key": ANN, "column": "name", "new_value": "Anna Lee"}])
    log = rc.read_log(root / "corrections/corrections_2026.csv", "2026")
    assert [(e["name"], e["old_value"], e["new_value"]) for e in log] == [
        ("Ann Lee", "Ann Lee", "Anne Lee"), ("Ann Lee", "Anne Lee", "Anna Lee")]
    assert published(root)[0]["name"] == "Anna Lee"


@pytest.mark.parametrize("changes, extra, status, message", [
    ([{"key": ANN, "column": "class", "new_value": "Jr."}], {"note": " "}, 400, "note is required"),
    ([], {}, 400, "Nothing to save"),
    ([{"key": ANN, "column": "class", "new_value": "Fr."}], {}, 400, "No values changed"),
    ([{"key": ANN, "column": "team", "new_value": "X"}], {}, 400, "cannot be corrected"),
    ([{"key": ANN, "column": "name", "new_value": ""}], {}, 400, "cannot be blank"),
    ([{"key": ["1", "Nobody", "9"], "column": "class", "new_value": "X"}], {}, 400, "not found"),
    ([{"key": ANN, "column": "class", "new_value": "X"}] * 501, {}, 409, "501 rows"),
])
def test_rejected_edits_write_nothing(client, root, changes, extra, status, message):
    response = send(client, changes, **extra)
    assert response.status_code == status and message in response.get_json()["error"]
    assert not (root / "corrections").exists()


def test_failed_rebuild_keeps_the_previous_log(client, root, monkeypatch):
    send(client, [{"key": ANN, "column": "class", "new_value": "Jr."}])
    log = root / "corrections/corrections_2026.csv"
    before = log.read_text()

    def broken(*args, **kwargs):
        raise publication.PublicationError(["disk trouble"])

    monkeypatch.setattr(publication, "publish_snapshot", broken)
    assert send(client, [{"key": BEA, "column": "class", "new_value": "Sr."}]).status_code == 400
    assert log.read_text() == before


def test_other_sites_cannot_use_the_editor(client):
    url = "/api/corrections?season=2026"
    assert client.get("/api/seasons", base_url="http://evil.test").status_code == 403
    assert client.post(url, base_url=BASE, data="{}", content_type="text/plain").status_code == 415
    assert client.get("/api/rows?season=../x", base_url=BASE).status_code == 404
