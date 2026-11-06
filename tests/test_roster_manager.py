import json

from fhockey_roster_scraper import Player, RosterManager, TeamResult


class FakeFetcher:
    pass


class FakeScraper:
    def __init__(self):
        self.fetcher = FakeFetcher()
        self.calls = []
        self.name_suffix = "Player"
        self.profiles_mode = "never"
        self.profile_targets = 0

    def scrape_rosters(self, teams, season, division=""):
        self.calls.append([team["ncaa_id"] for team in teams])
        results = []
        for team in teams:
            player = Player(
                team_id=team["ncaa_id"], team=team["team"], season=season,
                division=team["division"], name=f"{team['team']} {self.name_suffix}",
                jersey="1", url=f"{team['url']}/player",
            )
            results.append(TeamResult(
                players=[player], status="ok",
                requested_url=team["url"] + f"/roster/{season}",
                source_url=team["url"] + f"/roster/{season}",
                season_verification="matched", platform="sidearm",
            ))
        return results

    def enrich_profiles(self, players):
        self.profile_targets += len(players)
        for player in players:
            player.hometown = "Profile Added"

    def close(self):
        pass


def write_manifest(tmp_path):
    path = tmp_path / "teams.csv"
    path.write_text(
        "school,org_id,url,division\n"
        "First,1,https://first.test/sports/field-hockey,D1\n"
        "Second,2,https://second.test/sports/field-hockey,D2\n",
        encoding="utf-8",
    )
    return path


def manager_with_fake(tmp_path):
    manager = RosterManager(season="2026", output_dir=str(tmp_path), fetch_mode="requests")
    manager.scraper.close()
    fake = FakeScraper()
    manager.scraper = fake
    return manager, fake


def test_one_team_refresh_republishes_every_cached_team(tmp_path):
    manifest = write_manifest(tmp_path)
    manager, fake = manager_with_fake(tmp_path)
    teams = manager.load_teams(str(manifest))

    manager.scrape_teams(teams, refresh=True)
    manager.publish_season(teams)
    fake.name_suffix = "Updated"
    manager.scrape_teams([teams[0]], refresh=True)
    manager.publish_season(teams)

    aggregate = json.loads((tmp_path / "json/rosters_fhockey_2026.json").read_text())
    assert [player["name"] for player in aggregate] == ["First Updated", "Second Player"]
    assert [player["division"] for player in aggregate] == ["D1", "D2"]
    first_cache = json.loads((tmp_path / "teams/1_2026.json").read_text())
    assert first_cache["schema_version"] == 2
    assert first_cache["fetched_at"].endswith("+00:00")
    assert first_cache["source_url"] == "https://first.test/sports/field-hockey/roster/2026"
    assert first_cache["season_verification"] == "matched"


def test_valid_cache_is_reused_and_wrong_season_cache_is_retried(tmp_path):
    manifest = write_manifest(tmp_path)
    manager, fake = manager_with_fake(tmp_path)
    teams = manager.load_teams(str(manifest))
    manager.scrape_teams(teams, refresh=True)
    assert fake.calls == [[1, 2]]

    cached_manager, cached_fake = manager_with_fake(tmp_path)
    cached_manager.scrape_teams(teams)
    assert cached_fake.calls == []

    cache_path = tmp_path / "teams/1_2026.json"
    value = json.loads(cache_path.read_text())
    value["season"] = "2025"
    cache_path.write_text(json.dumps(value), encoding="utf-8")
    cached_manager.scrape_teams([teams[0]])
    assert cached_fake.calls == [[1]]


def test_cached_team_does_not_bypass_selected_profile_mode(tmp_path):
    manifest = write_manifest(tmp_path)
    manager, fake = manager_with_fake(tmp_path)
    manager.scraper.profiles_mode = "never"
    teams = manager.load_teams(str(manifest))
    manager.scrape_teams(teams, refresh=True)
    manager.publish_season(teams)

    refreshed_manager, refreshed_fake = manager_with_fake(tmp_path)
    refreshed_manager.scraper.profiles_mode = "missing"
    refreshed_manager.scrape_teams(teams)
    assert refreshed_fake.calls == []
    assert refreshed_fake.profile_targets == 2
    aggregate = json.loads((tmp_path / "json/rosters_fhockey_2026.json").read_text())
    assert [player["hometown"] for player in aggregate] == ["Profile Added", "Profile Added"]
    cache = json.loads((tmp_path / "teams/1_2026.json").read_text())
    assert cache["players"][0]["hometown"] == "Profile Added"
    assert cache["fetched_at"]
