from bs4 import BeautifulSoup

from fhockey_roster_scraper import StandardScraper


PRESTO_HTML = """
<html><head><title>2026 Dominican University New York Field Hockey Roster</title></head>
<body><table class="table table-bordered">
<tr><th>No.</th><th>Name</th></tr>
<tr>
  <td class="jersey-number" data-field="number">1</td>
  <th data-field="first_name: :last_name">
    <div><a aria-label="Da'Shyra Jones bio" href="/sports/fh/2026-27/bios/jones_de-shyra_0pjz">
      Da'Shyra\n Jones
    </a></div>
  </th>
  <td data-field="year"><span class="label">Yr.:</span> Fr</td>
  <td data-field="position"><span class="label">Pos.:</span> D</td>
  <td data-field="height"><span class="label">Ht.:</span> 5-2</td>
  <td data-field="hometown:/:highschool"><span class="label">Hometown/High School:</span>
    Vineland, N.J. / Vineland</td>
  <td data-field="college"><span class="label">Previous College:</span></td>
  <td data-field="major"><span class="label">Major:</span> Criminal Justice</td>
</tr>
<tr>
  <td data-field="number">3</td>
  <th data-field="first_name: :last_name">
    <a href="/sports/fh/2026-27/bios/sweeney_madison_hikz">Madison Sweeney</a>
  </th>
  <td data-field="year">So</td><td data-field="position">M</td><td data-field="height">5-4</td>
  <td data-field="hometown:/:highschool">Stony Point, N.Y. / North Rockland</td>
  <td data-field="college">Example College</td><td data-field="major">Occupational Therapy</td>
</tr>
</table></body></html>
"""


def test_prestosports_data_fields_extract_complete_players():
    scraper = StandardScraper(fetcher=object(), scrape_profiles=False)
    team = {
        "ncaa_id": 8956,
        "team": "Dominican University New York",
        "url": "https://www.chargerathletics.com",
        "division": "D2",
        "platform": "prestosports",
        "roster_url": "https://www.chargerathletics.com/sports/fh/2026-27/roster",
    }
    result = scraper._parse_roster_result(
        team, "2026", "D2", 200, PRESTO_HTML,
        team["roster_url"], team["roster_url"],
    )

    assert result.status == "ok"
    assert result.platform == "prestosports"
    assert [player.name for player in result.players] == ["Da'Shyra Jones", "Madison Sweeney"]
    first = result.players[0]
    assert first.jersey == "1"
    assert first.year == "Freshman"
    assert first.position == "D"
    assert first.height == "5-2"
    assert first.hometown == "Vineland, N.J."
    assert first.high_school == "Vineland"
    assert first.major == "Criminal Justice"
    assert first.url == "https://www.chargerathletics.com/sports/fh/2026-27/bios/jones_de-shyra_0pjz"
    assert result.players[1].previous_school == "Example College"
    assert all(player.division == "D2" for player in result.players)


def test_prestosports_academic_year_url_is_season_qualified():
    scraper = StandardScraper(fetcher=object(), scrape_profiles=False)
    html = PRESTO_HTML.replace(
        "2026 Dominican University New York Field Hockey Roster", "Field Hockey Roster"
    )
    team = {"ncaa_id": 8956, "team": "Dominican", "url": "https://chargerathletics.com", "division": "D2"}
    url = "https://www.chargerathletics.com/sports/fh/2026-27/roster"
    result = scraper._parse_roster_result(team, "2026", "D2", 200, html, url, url)
    assert result.status == "ok"
    assert result.season_verification == "url_only"
