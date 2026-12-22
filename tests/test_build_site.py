"""The public site's data: grouping, hometown reading and totals."""
import csv
import json

import pytest

import build_site
from hometowns import locate


@pytest.mark.parametrize("text, expected", [
    ("Media, Pa.", ("Media", "PA", "United States")),
    ("Louisville, K.Y.", ("Louisville", "KY", "United States")),
    ("Newark, Del., USA", ("Newark", "DE", "United States")),
    ("Bloomsburg. Pa.", ("Bloomsburg", "PA", "United States")),
    ("N.J.", ("", "NJ", "United States")),
    ("The Hague, the Netherlands", ("The Hague", "", "Netherlands")),
    ("Toronto, Ontario, Canada", ("Toronto", "", "Canada")),
    ("South Africa", ("", "", "South Africa")),
    ("Sevenoaks, Kent", ("Sevenoaks", "", "")),  # England or Kentucky
    ("London", ("London", "", "")),
    ("", ("", "", "")),
])
def test_locate(text, expected):
    assert locate(text) == expected


def test_groups_and_heights():
    assert [build_site.class_group(c) for c in ("Fy.", "Redshirt Junior", "Graduate Student", "'27", "")] == [
        "Freshman", "Junior", "Graduate", "Other or not listed", "Other or not listed"]
    assert [build_site.position_group(p) for p in ("F/M", "GK", "Midfield/Defender", "M/MF", "")] == [
        "More than one", "Goalkeeper", "More than one", "Midfield", "Not listed"]
    assert [build_site.height_inches(t) for t in ("5'4\"", "5-11", "5′10″", "5'", "-", "5'14\"", "9-1")] == [
        64, 71, 70, 60, None, None, None]
    assert build_site.slug("Zoë O’Brien-Smith Jr.") == build_site.slug("Zoe O'Brien-Smith Jr") == "zoe-obrien-smith-jr"


@pytest.fixture
def root(tmp_path):
    fields = ["team", "season", "division", "name", "jersey", "position", "height", "major", "hometown",
              "high_school", "previous_school", "url", "class", "ncaa_id"]
    (tmp_path / "data/raw/csv").mkdir(parents=True)
    rows = {
        "2025": [("Example", "Ann Lee", "Media, Pa."), ("Example", "Bea Cole", "Leeds, England")],
        "2026": [("Example University", "Ann Lee", "Media, PA"), ("Example University", "Cat Roe", "Dover, DE")],
    }
    for season, players in rows.items():
        with open(tmp_path / f"data/raw/csv/rosters_fhockey_{season}.csv", "w", newline="") as handle:
            writer = csv.DictWriter(handle, fields, restval="")
            writer.writeheader()
            for team, name, hometown in players:
                writer.writerow({"team": team, "season": season, "division": "D1", "name": name,
                                 "hometown": hometown, "ncaa_id": 7, "class": "Junior", "position": "M"})
    source = tmp_path / "data/sources/2026"
    source.mkdir(parents=True)
    (source / "ncaa_directory_d1.json").write_text(json.dumps({"programs": [{
        "school": "Example University", "org_id": 7,
        "source_raw": {"conferenceName": "Big Test", "memberOrgAddress": {"state": "PA"}}}]}))
    return tmp_path


def test_build_joins_seasons_and_counts(root):
    files = build_site.build(root)
    assert files["players.json"]["rows"][0] == ["7-ann-lee", "Ann Lee", "7", "2025", "2026"]
    team = files["teams.json"][0]
    assert (team["name"], team["state"], team["conference"]) == ("Example University", "PA", "Big Test")
    assert team["seasons"]["2025"] == {
        "division": "D1", "players": 2, "located": 2, "in_state": 1, "international": 1}
    assert files["geography.json"]["states"]["PA"]["D1"] == [1, 1]
    assert files["geography.json"]["countries"]["England"]["D1"] == [1, 0]
    assert files["trends.json"]["size"]["D1"] == {"players": [2, 2], "teams": [1, 1]}
    # The conference is only known for the directory's own season
    column = build_site.ROW_COLUMNS.index("conference")
    assert [files[f"seasons/{s}.json"]["rows"][0][column] for s in ("2025", "2026")] == ["", "Big Test"]


def test_write_removes_files_for_teams_that_are_gone(root, tmp_path):
    output = tmp_path / "out"
    (output / "teams").mkdir(parents=True)
    (output / "teams/99.json").write_text("[]")
    build_site.write(build_site.build(root), output)
    assert [p.name for p in (output / "teams").iterdir()] == ["7.json"]


def test_published_rosters_all_reach_the_site():
    files = build_site.build()
    meta = files["meta.json"]
    assert meta["rows"] == sum(len(files[f"seasons/{s}.json"]["rows"]) for s in meta["seasons"])
    assert meta["rows"] == sum(len(rows) for name, rows in files.items() if name.startswith("teams/"))
    placed = sum(sum(n) for by in files["geography.json"]["countries"].values() for n in by.values())
    assert placed > 0.97 * meta["rows"]
