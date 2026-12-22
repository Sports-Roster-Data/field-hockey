#!/usr/bin/env python3
"""Build the public site's data files from the published season CSVs.

    uv run src/build_site.py

Reads ``data/raw/csv`` (which already includes manual corrections) and writes
``site/data/*.json``. The output is not committed: the Pages workflow rebuilds
it on every deploy. Only the standard library is needed.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from hometowns import STATES, locate

REPO_ROOT = Path(__file__).resolve().parent.parent
DIVISIONS = ["D1", "D2", "D3"]
CLASSES = ["Freshman", "Sophomore", "Junior", "Senior", "Graduate", "Other or not listed"]
POSITIONS = ["Forward", "Midfield", "Defense", "Goalkeeper", "More than one", "Not listed"]
ROW_COLUMNS = [
    "id", "name", "team", "ncaa_id", "division", "conference", "jersey", "position", "class",
    "height", "inches", "hometown", "state", "country", "high_school", "previous_school",
    "major", "url",
]
# Caveats shown on the About page: (bold lead, text).
SEASON_NOTES = [
    ("Some schools list high schools as previous schools.",
     "For 2021-2025, about 5,500 of those entries were moved to the high school column. Names that "
     "could be either a college or a high school were left as listed."),
]
# The NCAA directory gives these two programs a water polo league.
NOT_FIELD_HOCKEY = re.compile("water polo", re.I)
# States for programs that are no longer in the directory.
FORMER_PROGRAM_STATES = {"30136": "MO"}  # Lindenwood


def slug(name: str) -> str:
    text = unicodedata.normalize("NFKD", name.replace("’", "'"))
    text = text.encode("ascii", "ignore").decode().lower().replace("'", "").replace(".", "")
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-") or "unnamed"


def class_group(label: str) -> str:
    """Broad class year for charts; tables show the label the school used."""
    text = re.sub(r"^redshirt\s+", "", label.strip().lower()).rstrip(".")
    if text in {"freshman", "first-year", "fy", "rf"}:
        return "Freshman"
    if text in {"sophomore", "junior", "senior"}:
        return text.capitalize()
    if text in {"graduate", "graduate student", "post-graduate"}:
        return "Graduate"
    return CLASSES[-1]


def position_group(label: str) -> str:
    names = {"F": "Forward", "M": "Midfield", "MF": "Midfield", "D": "Defense", "B": "Defense",
             "GK": "Goalkeeper", "FORWARD": "Forward", "MIDFIELD": "Midfield",
             "MIDFIELDER": "Midfield", "DEFENDER": "Defense", "DEFENSE": "Defense"}
    found = {names.get(part.strip().upper()) for part in label.split("/")} - {None}
    if not found:
        return "Not listed"
    return found.pop() if len(found) == 1 else "More than one"


def height_inches(text: str) -> int | None:
    match = re.match(r"\s*(\d)\s*['’′-]\s*(\d{1,2})?", text)
    if not match:
        return None
    feet, inches = int(match[1]), int(match[2] or 0)
    total = feet * 12 + inches
    return total if inches < 12 and 54 <= total <= 80 else None


def read_csv(path: Path) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def load_directory(root: Path) -> tuple[str, dict[str, dict[str, str]]]:
    """Each program's state and conference from the newest saved NCAA directory."""
    sources = sorted((root / "data" / "sources").glob("[0-9]*"))
    if not sources:
        return "", {}
    programs = {}
    for path in sorted(sources[-1].glob("ncaa_directory_d*.json")):
        for program in json.loads(path.read_text(encoding="utf-8"))["programs"]:
            raw = program.get("source_raw") or {}
            conference = raw.get("conferenceName") or ""
            programs[str(program["org_id"])] = {
                "name": program["school"],
                "state": (raw.get("memberOrgAddress") or {}).get("state") or "",
                "conference": "" if NOT_FIELD_HOCKEY.search(conference) else conference,
            }
    return sources[-1].name, programs


def load_seasons(root: Path) -> dict[str, list[dict]]:
    seasons = {}
    for path in sorted((root / "data" / "raw" / "csv").glob("rosters_fhockey_*.csv")):
        season = path.stem.rsplit("_", 1)[1]
        if not re.fullmatch(r"\d{4}", season):
            continue
        rows = read_csv(path)
        if not rows:
            raise SystemExit(f"{path} has no players")
        seasons[season] = rows
    if not seasons:
        raise SystemExit("No season CSVs found")
    return seasons


def build(root: Path = REPO_ROOT) -> dict[str, object]:
    """Return every data file's contents, keyed by its path under ``site/data``."""
    seasons = load_seasons(root)
    names = list(seasons)
    directory_season, directory = load_directory(root)
    for team_id, state in FORMER_PROGRAM_STATES.items():
        directory.setdefault(team_id, {"state": state})

    # One display name per school; the directory's newest name wins.
    team_name: dict[str, str] = {}
    team_seasons: dict[str, dict[str, dict]] = defaultdict(dict)
    players: dict[str, dict] = {}
    by_team: dict[str, list[dict]] = defaultdict(list)
    files: dict[str, object] = {}

    tally = {key: {d: {c: [0] * len(names) for c in labels} for d in DIVISIONS}
             for key, labels in (("class", CLASSES), ("position", POSITIONS))}
    size = {d: {"players": [0] * len(names), "teams": [0] * len(names)} for d in DIVISIONS}
    heights = {d: {p: [[0, 0] for _ in names] for p in POSITIONS} for d in DIVISIONS}
    states: dict[str, dict[str, list[int]]] = defaultdict(
        lambda: {d: [0] * len(names) for d in DIVISIONS})
    countries: dict[str, dict[str, list[int]]] = defaultdict(
        lambda: {d: [0] * len(names) for d in DIVISIONS})
    cities: Counter = Counter()

    for index, (season, rows) in enumerate(seasons.items()):
        output = []
        for row in rows:
            team_id, division = str(row["ncaa_id"]), row["division"]
            if division not in DIVISIONS:
                raise SystemExit(f"{season}: {row['team']} has unknown division {division!r}")
            city, state, country = locate(row["hometown"])
            inches = height_inches(row["height"])
            player_id = f"{team_id}-{slug(row['name'])}"
            conference = directory.get(team_id, {}).get("conference", "")
            record = {
                **{column: row.get(column) or "" for column in ROW_COLUMNS},
                "id": player_id, "ncaa_id": team_id, "inches": inches, "state": state,
                "country": country,
                "conference": conference if season == directory_season else "",
            }
            output.append([record[column] for column in ROW_COLUMNS])
            by_team[team_id].append({"season": season, **record})
            team_name[team_id] = directory.get(team_id, {}).get("name") or row["team"]

            entry = team_seasons[team_id].setdefault(
                season, {"division": division, "players": 0, "located": 0, "in_state": 0,
                         "international": 0})
            entry["players"] += 1
            home = directory.get(team_id, {}).get("state")
            if country:
                entry["located"] += 1
                entry["in_state"] += bool(home and state == home)
                entry["international"] += country != "United States"
                countries[country][division][index] += 1
            if state:
                states[state][division][index] += 1
                if city:
                    cities[(city.title() if city.isupper() else city, state)] += 1

            group = position_group(row["position"])
            tally["class"][division][class_group(row["class"])][index] += 1
            tally["position"][division][group][index] += 1
            size[division]["players"][index] += 1
            if inches:
                heights[division][group][index][0] += inches
                heights[division][group][index][1] += 1

            player = players.setdefault(player_id, {
                "name": row["name"], "ncaa_id": team_id, "seasons": []})
            player["name"] = row["name"]
            if season not in player["seasons"]:
                player["seasons"].append(season)
        files[f"seasons/{season}.json"] = {"cols": ROW_COLUMNS, "rows": output}

    for by_season in team_seasons.values():
        for season, entry in by_season.items():
            size[entry["division"]]["teams"][names.index(season)] += 1

    gaps = []
    for path in sorted((root / "data" / "manifests").glob("coverage_exceptions_*.csv")):
        for row in read_csv(path):
            season = row.get("season") or path.stem.rsplit("_", 1)[1]
            gaps.append({"season": season, "team": row["team"], "ncaa_id": row["org_id"],
                         "reason": row["reason"]})
    updated = ""
    for path in (root / "data" / "raw" / "reports").glob("coverage_fhockey_*.json"):
        updated = max(updated, json.loads(path.read_text(encoding="utf-8"))["generated_at"][:10])

    files["meta.json"] = {
        "seasons": names, "divisions": DIVISIONS, "classes": CLASSES, "positions": POSITIONS,
        "players": len(players), "rows": sum(map(len, seasons.values())), "updated": updated,
        "directory_season": directory_season,
        "season_notes": SEASON_NOTES,
        "states": {code: [name, population] for code, (name, population, _) in STATES.items()},
        "gaps": sorted(gaps, key=lambda gap: (gap["season"], gap["team"])),
    }
    files["players.json"] = {
        "cols": ["id", "name", "ncaa_id", "first", "last"],
        "rows": [[key, p["name"], p["ncaa_id"], p["seasons"][0], p["seasons"][-1]]
                 for key, p in players.items()],
    }
    files["teams.json"] = [
        {"id": key, "name": team_name[key], "state": directory.get(key, {}).get("state", ""),
         "conference": directory.get(key, {}).get("conference", ""),
         "seasons": team_seasons[key]}
        for key in sorted(team_name, key=lambda key: team_name[key].lower())
    ]
    files["geography.json"] = {
        "states": states, "countries": countries,
        "cities": [[city, state, count] for (city, state), count in cities.most_common(50)],
    }
    files["trends.json"] = {**tally, "size": size, "heights": heights}
    for key, rows in by_team.items():
        files[f"teams/{key}.json"] = rows
    return files


def write(files: dict[str, object], output: Path) -> None:
    for folder in ("seasons", "teams"):
        for old in (output / folder).glob("*.json"):
            old.unlink()
    for name, value in files.items():
        path = output / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")),
                        encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, default=REPO_ROOT / "site" / "data")
    args = parser.parse_args()
    files = build()
    write(files, args.output)
    meta = files["meta.json"]
    print(f"{len(files)} files: {meta['rows']:,} roster rows, {meta['players']:,} players, "
          f"{len(files['teams.json'])} teams, {meta['seasons'][0]}-{meta['seasons'][-1]}")


if __name__ == "__main__":
    main()
