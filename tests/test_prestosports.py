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


PRESTO_HEADER_HTML = """
<html><head><title>2026 Example Field Hockey Roster</title></head>
<body><table><thead><tr>
<th scope="col"><a> No. </a></th><th scope="col"><a>Name</a></th>
<th scope="col"><a> Yr. </a></th><th scope="col"><a> Pos. </a></th>
<th scope="col">Ht.</th><th scope="col">Hometown/High School</th>
</tr></thead><tbody>
<tr><td class="jersey-number d-md-none"><span class="badge">1</span></td>
<td class="jersey-number d-none d-md-table-cell"><span class="label">No.:</span>1</td>
<th scope="row"><a href="/sports/fh/2026-27/bios/jane-doe">Jane Doe</a></th>
<td><span class="label">Yr.:</span> Fr</td><td><span class="label">Pos.:</span>M</td>
<td><span class="label">Ht.:</span>5-4</td>
<td><span class="label">Hometown/High School:</span>Boston, Mass. / Boston Latin</td></tr>
</tbody></table></body></html>
"""


def test_prestosports_header_table_extract_without_data_fields():
    scraper = StandardScraper(fetcher=object(), scrape_profiles=False)
    team = {"ncaa_id": 621, "team": "Salem State", "url": "https://salemstate.test",
            "division": "D3"}
    result = scraper._parse_roster_result(
        team, "2026", "D3", 200, PRESTO_HEADER_HTML,
        "https://salemstate.test/sports/fh/2026-27/roster",
        "https://salemstate.test/sports/fh/2026-27/roster",
    )
    assert result.status == "ok"
    assert result.players[0].name == "Jane Doe"
    assert result.players[0].jersey == "1"
    assert result.players[0].position == "M"
    assert result.players[0].height == "5-4"
    assert result.players[0].hometown == "Boston, Mass."
    assert result.players[0].high_school == "Boston Latin"
    assert result.players[0].url == "https://salemstate.test/sports/fh/2026-27/bios/jane-doe"


PRESTO_CARD_HTML = """
<html><head><title>2026 Goucher Field Hockey Roster</title></head><body>
<div class="player-card card">
  <div class="card-front card-data w-100 h-100 bg-white rounded d-flex flex-column align-items-center justify-content-between">
    <div class="player-image position-relative w-100 overflow-hidden"><span class="ratio"></span></div>
    <div class="player-card-footer p-3 position-relative w-100">
      <div class="d-flex justify-content-between align-items-center flex-grow w-100">
        <button type="button"></button>
        <div class="bio-card-name-and-year"><a href="/sports/fh/2026-27/bios/jane-doe-jane_doe_1sha"><span class="name"><span class="firstname">Jane</span><span class="lastname">Doe</span></span></a></div>
        <span aria-label="Jersey Number 00" class="number fw-bold position-relative float-end text-center text-white">00</span>
      </div>
      <div class="bio-attr-short d-flex align-items-center justify-content-start gap-2 mt-1 w-100"><span class="text-muted">Goalkeeper</span><span class="text-muted">Jr.</span><span class="text-muted">5-2</span></div>
    </div>
  </div>
  <div class="player-short-bio card-back card-data w-100 h-100 overflow-hidden p-3 position-absolute">
    <div class="bio-data">
      <ul>
        <li><span class="fw-bold">Position:</span> Goalkeeper</li>
        <li><span class="fw-bold">Class:</span> Jr.</li>
        <li><span class="fw-bold">Height:</span> 5-2</li>
        <li><span class="fw-bold">Hometown:</span> Boston, MA</li>
        <li><span class="fw-bold">Highschool:</span> Boston Latin</li>
      </ul>
    </div>
    <a class="btn btn-primary full-bio fw-bold btn-block text-center overflow-hidden" href="/sports/fh/2026-27/bios/jane-doe-jane_doe_1sha">Full Bio</a>
  </div>
</div>
</body></html>
"""


def test_prestosports_player_cards_extract_structured_fields():
    scraper = StandardScraper(fetcher=object(), scrape_profiles=False)
    team = {"ncaa_id": 1467, "team": "Goucher", "url": "https://goucher.test", "division": "D3"}
    url = "https://goucher.test/sports/fh/2026-27/roster"
    result = scraper._parse_roster_result(team, "2026", "D3", 200, PRESTO_CARD_HTML, url, url)
    assert result.status == "ok"
    player = result.players[0]
    assert player.name == "Jane Doe"
    assert player.jersey == "00"
    assert player.position == "GK"
    assert player.year == "Junior"
    assert player.height == "5-2"
    assert player.hometown == "Boston, MA"
    assert player.high_school == "Boston Latin"
    assert player.url == "https://goucher.test/sports/fh/2026-27/bios/jane-doe-jane_doe_1sha"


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


def test_header_table_reads_hash_and_year_columns():
    from bs4 import BeautifulSoup
    from fhockey_roster_scraper import StandardScraper

    html = """<table><tr><th scope="col">#</th><th scope="col">Name</th><th scope="col">Year</th>
    <th scope="col">Position</th><th scope="col">Hometown/High School</th></tr>
    <tr><td class="number"><span class="label">#:</span> 4</td>
    <th scope="row"><a href="/sports/fh/2021-22/bios/doe_jo_1">Jo Doe</a></th>
    <td><span class="label">Year:</span> Fy.</td><td><span class="label">Position:</span> GK</td>
    <td><span class="label">Hometown/High School:</span> Amherst, Mass. / Amherst Regional</td></tr></table>"""
    players = StandardScraper(fetcher=object(), profiles_mode="never")._extract_players(
        BeautifulSoup(html, "html.parser"), 1, "T", "2021", "D3", "https://a.edu/x")
    assert [(p.name, p.jersey, p.year, p.position, p.hometown) for p in players] == [
        ("Jo Doe", "4", "Freshman", "GK", "Amherst, Mass.")]


def test_header_table_reads_spelled_out_headers():
    from bs4 import BeautifulSoup
    from fhockey_roster_scraper import StandardScraper

    html = """<table><tr><th scope="col">Number</th><th scope="col">Name</th><th scope="col">Class</th>
    <th scope="col">Height</th><th scope="col">Hometown/High School</th><th scope="col">Major/Minor</th></tr>
    <tr><td><span class="label">Number:</span> 2</td>
    <th scope="row"><a href="/sports/fh/2026-27/bios/doe_jo_1">Jo Doe</a></th>
    <td><span class="label">Class:</span> First Year</td><td><span class="label">Height:</span> 5'2</td>
    <td><span class="label">Hometown/High School:</span> Agawam, Mass. / Agawam</td>
    <td><span class="label">Major/Minor:</span> Biology / </td></tr></table>"""
    players = StandardScraper(fetcher=object(), profiles_mode="never")._extract_players(
        BeautifulSoup(html, "html.parser"), 1, "T", "2026", "D3", "https://a.edu/x")
    assert [(p.jersey, p.year, p.height, p.major, p.hometown) for p in players] == [
        ("2", "Freshman", "5'2", "Biology", "Agawam, Mass.")]


def test_header_table_splits_combined_hometown_previous_school():
    from bs4 import BeautifulSoup
    from fhockey_roster_scraper import StandardScraper

    row = """<tr><td><span class="label">No.:</span> {n}</td>
    <th scope="row"><a href="/sports/fh/2026-27/bios/p_{n}">Player {n}</a></th>
    <td><span class="label">Yr.:</span> Jr.</td>
    <td><span class="label">Hometown/Previous School:</span> Canton, Conn. / {school}</td></tr>"""
    schools = ["Canton High School", "Pace University", "University of New Hampshire",
               "UMass Amherst", "Colby-Sawyer College"]
    html = """<table><tr><th scope="col">No.</th><th scope="col">Name</th><th scope="col">Yr.</th>
    <th scope="col">Hometown/Previous School</th></tr>""" + "".join(
        row.format(n=n, school=school) for n, school in enumerate(schools, 1)) + "</table>"
    players = StandardScraper(fetcher=object(), profiles_mode="never")._extract_players(
        BeautifulSoup(html, "html.parser"), 1, "T", "2026", "D3", "https://a.edu/x")
    assert {p.hometown for p in players} == {"Canton, Conn."}
    assert [(p.high_school, p.previous_school) for p in players] == [
        ("Canton High School", "")] + [("", school) for school in schools[1:]]


def test_data_field_rows_read_bare_hometown_and_whole_feet():
    from bs4 import BeautifulSoup
    from fhockey_roster_scraper import StandardScraper

    html = """<table><tr><td data-field="number">2</td>
    <th data-field="first_name: :last_name"><a href="/sports/fh/2025-26/bios/doe_jo_1">Jo Doe</a></th>
    <td data-field="height"><span class="label">Ht.:</span> 5'</td>
    <td data-field="year">Freshman</td>
    <td data-field="hometown"><span class="label">Hometown:</span> Nashua, N.H.</td></tr></table>"""
    players = StandardScraper(fetcher=object(), profiles_mode="never")._extract_players(
        BeautifulSoup(html, "html.parser"), 1, "T", "2025", "D3", "https://a.edu/x")
    assert [(p.height, p.hometown, p.high_school) for p in players] == [("5'", "Nashua, N.H.", "")]


def test_data_field_rows_split_previous_school_and_curly_height():
    from bs4 import BeautifulSoup
    from fhockey_roster_scraper import StandardScraper

    row = """<tr><td data-field="number">{n}</td>
    <th data-field="first_name: :last_name"><a href="/sports/fh/2023-24/bios/p{n}">Player {n}</a></th>
    <td data-field="height">5\u20193</td>
    <td data-field="hometown:/:custom2" data-label="Hometown/Previous School">Town, PA / {school}</td></tr>"""
    schools = ["Wingate University", "Anne Arundel Community College", "Durban Girls' College", "York HS"]
    html = "<table>" + "".join(row.format(n=i, school=s) for i, s in enumerate(schools, 1)) + "</table>"
    players = StandardScraper(fetcher=object(), profiles_mode="never")._extract_players(
        BeautifulSoup(html, "html.parser"), 1, "T", "2023", "D2", "https://a.edu/x")
    assert {p.height for p in players} == {"5\u20193"}
    assert [(p.high_school, p.previous_school) for p in players] == [
        ("", "Wingate University"), ("", "Anne Arundel Community College"),
        ("Durban Girls' College", ""), ("York HS", "")]


def test_data_field_rows_keep_players_with_dual_jersey_numbers():
    from bs4 import BeautifulSoup
    from fhockey_roster_scraper import StandardScraper

    html = """<table><tr><td data-field="number">77 / 12</td>
    <th data-field="first_name: :last_name"><a href="/sports/fh/2021-22/bios/doe_jo_1">Jo Doe</a></th>
    <td data-field="position">GK/MF</td></tr></table>"""
    players = StandardScraper(fetcher=object(), profiles_mode="never")._extract_players(
        BeautifulSoup(html, "html.parser"), 1, "T", "2021", "D3", "https://a.edu/x")
    assert [(p.jersey, p.name, p.position) for p in players] == [("77/12", "Jo Doe", "GK")]
