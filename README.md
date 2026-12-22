# Field Hockey Roster Scraper

NCAA Field Hockey roster scraper based on the women's soccer scraper architecture.

## Features

- Scrapes field hockey rosters from NCAA Division I, II, and III teams
- Supports multiple roster formats:
  - Classic Sidearm Sports list rosters (`li.sidearm-roster-player`)
  - Modern Sidearm layouts: list (`roster-list-item`), card
    (`roster-card-item`, several field-markup variants), and the `s-person-card`
    design system
  - Table-based rosters, including PrestoSports semantic `data-field` rows,
    older PrestoSports header-labeled tables, and PrestoSports headshot-card
    layouts with structured bio lists
- Filters out coaches and support staff (who share the same markup as players on
  modern layouts) by requiring a jersey number
- Extracts player data:
  - Name
  - Jersey number
  - Position (GK, D, M, F)
  - Height
  - Academic year/class
  - Hometown
  - High school
  - Major
  - Profile URL

## Installation

This project uses [uv](https://docs.astral.sh/uv/) for dependency management.

```bash
uv sync                          # install dependencies into .venv
uv run playwright install chromium   # one-time: download the browser used for fetching
```

`uv run` executes commands inside the managed environment, so no manual
activation is needed.

## Team directory and divisions

`teams.csv` is the expected-team manifest for the 2026 season. It contains every
reconciled NCAA field-hockey program with `school`, `org_id`, `url`, `division`
(`D1`, `D2`, or `D3`), `roster_url`, and `platform`. The optional resolved
`roster_url` records the official 2026 roster page; `url` remains the sport or
athletics base used for provenance and Sidearm fallbacks. Division values flow
through each per-team cache into the player JSON and CSV.

The manifest is reproducible offline from hash-checked source snapshots in
`data/sources/2026/` and reviewed mappings in
`data/manifests/team_overrides_2026.csv`:

```bash
# Rebuild offline from committed snapshots and overrides
uv run src/discover_teams.py build --output teams.csv

# Refresh the source population and resolve official roster links when needed
uv run src/discover_teams.py import
uv run src/discover_teams.py resolve --workers 6
```

The source population is the NCAA Membership Directory's `WFH` listing for
academic year 2027 (fall 2026), not the older 82-row CSV. The imported snapshot
contains 281 active sponsors: 82 in D1, 34 in D2, and 165 in D3. These counts
are source metadata, not hardcoded validity rules. The importer preserves the
raw response and its hash because the endpoint exposes the current academic
year.

The build writes `teams.csv` and `data/manifests/team_directory_2026.json` with
source provenance and per-division counts. Conflicting school names/URLs,
unresolved NCAA IDs, and unofficial roster URLs stop the build rather than
being silently guessed. The team list for earlier seasons is
`data/manifests/teams_2021_2025.csv`.

### Comparing seasons

All seasons cover Divisions I, II and III. Ten rosters are known to be missing,
each listed with its reason in `data/manifests/coverage_exceptions_2021_2025.csv`
or `coverage_exceptions_2026.csv`:

| School | Division | Missing | Reason |
|---|---|---|---|
| Dominican (NY) | D2 | 2021-2025 | Site blocks automated access; no saved pages available |
| William Paterson | D3 | 2023 | Season page redirects to the current roster |
| Frostburg State | D2 | 2025 | Season page redirects to the current roster |
| Lancaster Bible | D3 | 2025 | Season page redirects to the current roster |
| Keystone | D3 | 2025, 2026 | 2025 redirects to the current roster; 2026 page has no players |

Other PrestoSports schools that block automated access were imported from roster
pages saved by hand in a browser. The 2021-2025 list is the 2026 sponsor list
plus Lindenwood, so other programs dropped before 2026 are absent.

Thirteen programs began during this period and are not expected before the
`first_season` in the historical manifest: Lander, Lycoming, Marian (WI),
Maryville (MO) and Wingate (2022); Roberts Wesleyan (2023); D'Youville and Penn
State Harrisburg (2024); Alfred, Barton and Hartford (2025); John Carroll and
UMass Boston (2026). Penn State Harrisburg's 2023 club season is excluded.

Division is recorded per season. In the historical manifest a `division_YYYY`
column overrides `division` for that year (Lindenwood, Queens and Stonehill were
D2 in 2021; Mercyhurst through 2023; New Haven through 2024). `first_season`
marks programs that started after 2021, and `last_season`
marks discontinued programs (Lindenwood, after 2023). Saint Francis (PA) is D1
through 2025 and D3 in 2026. Any other D2/D3 reclassification is not tracked and
shows the 2026 division.

`ncaa_id` identifies the same school in every season. Versions of the historical
data before December 2026 had shifted IDs for La Salle, Lafayette, Lehigh,
Liberty, Lindenwood and LIU.

## Fetching strategy

By default the scraper renders each roster page in a **real headless Chromium
browser** (via Playwright). This is what gets past the bot protection used by
Sidearm Sports team sites, which returns 403 to plain HTTP requests.

- `--fetch auto` (default): use the browser if Playwright is available, otherwise
  fall back to `requests`/`cloudscraper`.
- `--fetch browser`: require the browser (error if unavailable).
- `--fetch requests`: plain HTTP only (fast, but blocked by most team sites).

The browser fetcher blocks images/fonts/media, adds a short jittered delay
between requests, and retries transient failures with backoff.

> Note: headless Chromium gets past most, but not necessarily all, bot
> protection. Measure the real success rate by running against the live team
> sites from your machine.

## Roster URL patterns

The scraper builds the season roster URL as `{base}/roster/{season}` and, if
that 404s, retries in waves against the URL forms modern Sidearm sites use:

1. `{base}/roster/season/{season}` — the current Sidearm season-specific form
2. `{base}/roster` — the bare (current-season) roster
3. `{base}/roster.aspx` — legacy

When the manifest supplies a non-Sidearm `roster_url` (for example,
`/sports/fh/2026-27/roster` on PrestoSports), the scraper uses that verified
URL directly instead of forcing a Sidearm path. Academic-year paths such as
`2026-27` count as season-qualified URLs.

This is why a team whose classic `/roster/{season}` URL 404s (e.g. Northwestern)
is still scraped correctly. Sites that label seasons by academic year (e.g.
Virginia's `2026-27`) fall through to the bare `/roster`, which serves the
current season.

## Speed

Roster and profile pages are fetched **concurrently** (one shared browser,
many pages at once), and profile pages are only fetched **when needed**, so a
full run takes minutes rather than hours. Controls:

- `--profiles {missing,always,never}` (default `missing`): fetch a player's
  individual profile page when the roster list is missing hometown, high school,
  or previous school. `never` is fastest (roster list only); `always` fetches
  every profile for maximum completeness.
- `--concurrency N` (default 6): max page loads in flight at once, across all
  sites.
- `--per-host N` (default 3): max concurrent page loads to any single site —
  keeps profile fetching (which all hits one team's site) polite.
- `--delay-min` / `--delay-max` (default 0.3 / 0.8s): jittered delay before
  each fetch.

Rules of thumb: raise `--concurrency` to go faster across many teams; keep
`--per-host` modest (2–4) to avoid rate-limiting on a single site; use
`--profiles never` when you only need what's on the roster list. Concurrency
applies to the browser path; the `requests` fallback stays serial.

## Usage

Paths default to the repository root, so these work from any directory.

### Scrape all teams

```bash
uv run src/fhockey_roster_scraper.py --season 2026
```

### Scrape first 10 teams (testing)

```bash
uv run src/fhockey_roster_scraper.py --limit 10 --season 2026
```

### Scrape specific team

```bash
uv run src/fhockey_roster_scraper.py --team 457 --season 2026
```

### Fastest run (skip profile pages)

```bash
uv run src/fhockey_roster_scraper.py --profiles never --season 2026
```

### Backfill stored profile URLs without re-scraping rosters

Use this for an existing season cache when roster membership must remain fixed.
It visits the stored player profile URLs, updates only blank hometown, high
school, and previous-school fields, rebuilds the aggregate JSON/CSV, and writes
a resumable enrichment report.

```bash
uv run src/backfill_profile_details.py --season 2026 --fetch browser \
  --concurrency 6 --per-host 3
```

Failed profile pages are retried on the next run; pass `--retry-all` to revisit
pages already recorded as successfully checked. Resume identities use the NCAA
team ID plus normalized profile URL, with a deterministic digest for URL-less
players. Roster reordering therefore does not transfer one player's status to
another. Legacy roster-index statuses are not reused, and reports prune players
who no longer appear in the expected caches. Profile updates preserve the
original roster-fetch provenance.

To revisit only players still missing a particular detail after parser changes:

```bash
uv run src/backfill_profile_details.py --season 2026 --fetch browser \
  --retry-field high_school
```

Biography-derived high-school values are stored with their evidence under
`low_confidence_fields` in the season's profile-enrichment report.

### Tune concurrency

```bash
uv run src/fhockey_roster_scraper.py --concurrency 10 --per-host 3 --season 2026
```

### Plain HTTP instead of a browser

```bash
uv run src/fhockey_roster_scraper.py --fetch requests --season 2026
```

### Custom teams CSV / output directory

```bash
uv run src/fhockey_roster_scraper.py --teams-csv path/to/teams.csv --output-dir data/output --season 2026
```

## Caching and resume

Each team's result is cached to `data/raw/teams/{ncaa_id}_{season}.json` as it
completes. Re-running skips teams that already succeeded (status `ok`) or
returned an empty roster, and automatically **retries** teams that previously
failed — so an interrupted run resumes without re-scraping everything. Use
`--refresh` to ignore the cache and re-scrape all teams.

Caches also record a schema version, season, division, UTC roster-fetch
timestamp, requested and final roster URLs, fetcher, platform, and
season-verification outcome. Cache reuse validates team identity, base URL,
resolved roster URL, season, division, and schema. New caches use schema version
2; older caches are re-scraped rather than silently trusted as current data.
Cached teams still honor the selected `--profiles` mode; running a spare roster
cache with `--profiles missing` or `--profiles always` fetches stored profiles and
rewrites only player fields, preserving roster provenance.

A season is identified as fall 2026 / academic `2026-27`. Explicit wrong-season
pages trigger the remaining fallbacks and are never published as 2026. Bare
`/roster` and `/roster.aspx` fallbacks require positive page-season evidence;
an explicitly season-qualified URL with no page label is recorded as
`url_only`.

## Publication, validation, and staging

Per-team caches are canonical. Aggregate JSON/CSV and reports are derived from
**every team in the manifest**, in manifest order. A `--team` or `--limit` run
updates only the selected caches and then rebuilds from the complete cache set;
it no longer replaces a full-season aggregate with a one-team subset. Missing
or invalid caches prevent replacement of an existing aggregate. Zero/failed
reports are always written, including `[]` when no problems remain.

Use a clean staging directory for a full refresh:

```bash
STAGE=data/staging/2026-all-divisions
uv run src/fhockey_roster_scraper.py --season 2026 --teams-csv teams.csv \
  --output-dir "$STAGE" --fetch browser --profiles never --refresh
uv run src/roster_publication.py validate --season 2026 --teams-csv teams.csv \
  --raw-dir "$STAGE" --strict
uv run src/backfill_profile_details.py --season 2026 --teams-csv teams.csv \
  --output-dir "$STAGE" --fetch browser
uv run src/roster_publication.py validate --season 2026 --teams-csv teams.csv \
  --raw-dir "$STAGE" --strict
uv run src/roster_publication.py promote --season 2026 --teams-csv teams.csv \
  --source "$STAGE" --dest data/raw --strict
```

Promotion validates the complete candidate before its first destination write,
then atomically replaces only expected target-season files. Aggregates and
coverage are written last. Staging data is ignored by Git.

By default, every discovered program must have a successful, nonempty roster.
If an official site remains unavailable, document the team in
`data/manifests/coverage_exceptions_2026.csv` with its NCAA ID, reason, attempted
URL, review date, and latest error. Then add `--allow-partial
--coverage-exceptions data/manifests/coverage_exceptions_2026.csv` to the
scraper, backfiller, validation, and promotion commands. This produces
`publication_status: "partial"` and lists every uncovered team in the coverage
report; exceptions are never silent. The 2021-2025 exceptions share one file,
`data/manifests/coverage_exceptions_2021_2025.csv`, whose `season` column says
which season each row applies to.

Rebuild derived outputs without fetching:

```bash
uv run src/roster_publication.py rebuild --season 2026 --teams-csv teams.csv \
  --raw-dir data/raw
```

Rebuild the 2021-2025 aggregates from their existing caches without
rewriting any historical roster cache:

```bash
for YEAR in 2021 2022 2023 2024 2025; do
  uv run src/roster_publication.py rebuild-historical --season "$YEAR" \
    --teams-csv data/manifests/teams_2021_2025.csv --raw-dir data/raw \
    --coverage-exceptions data/manifests/coverage_exceptions_2021_2025.csv \
    --allow-partial
done
```

Past seasons are scraped from season-specific URLs only, never the current
roster page. Player profiles are not used for `class` in past seasons: old
profile links redirect to a player's latest season. Blank `hometown`,
`high_school` and `previous_school` values may be filled from the same player's
other seasons at the same school.

Some sites list high schools under a "previous school" heading. In the 2021-2025
caches those values were moved to `high_school` when another season, the school's
own wording, or a whole roster listed that way showed they were high schools.
Colleges, clubs and names that could be either stayed in `previous_school`.
Re-scraping a past season with `--refresh` would bring the original placement
back, so compare before replacing those caches.

## Correcting rosters

Fix individual errors in a small browser editor, not in the season CSV or JSON:
those files are regenerated, so changes made to them directly are lost.

```bash
uv run editor/app.py
```

Then open http://127.0.0.1:5051 and pick a season.

- **Edit cells:** click a cell, change it, then use **Save edits**. All pending
  edits are saved together as one batch.
- **Bulk set filtered:** set one column to the same value for every player
  matching the current filters.
- **Delete selected:** remove rows that aren't players. The editor can't add
  players; those have to come from a roster page.
- **Undo:** reverse any batch from the side panel.

Column filters match text; `=` finds blank cells, `!` finds filled ones, and
`=text` matches the whole value. The arrow beside a player opens their page on
the school's site. Corrected cells are green and unsaved ones yellow. School,
division and NCAA ID come from the team manifests and can't be edited here.

Every batch needs a note and is recorded in `corrections/corrections_<season>.csv`,
one row per change with its old and new values. Saving also rebuilds that
season's CSV, JSON and reports, so commit the log and the rebuilt files
together. The caches in `data/raw/teams` stay as scraped. Scraping, backfilling,
rebuilding, validating and promoting all apply the log, so corrections survive a
re-scrape. A staging directory needs a `rebuild` to pick up corrections made
since it was last published.

Players are matched by their scraped NCAA ID, name and jersey. If a later scrape
changes those, the correction is not applied and is listed under
`corrections.unmatched` in the season's coverage report and at the top of the
editor. If the scraped value itself has changed since the edit, the correction
still applies but is listed under `stale` for review.

## Public site

`site/` is a GitHub Pages site for browsing the published rosters: a filterable
roster explorer with CSV downloads, team and player pages, name search, and
geography and trend charts. It is plain HTML, CSS and JavaScript with no build
tools.

To preview it, build the data files and serve the folder:

```bash
uv run src/build_site.py
```

```bash
python3 -m http.server 8000 --bind 127.0.0.1 --directory site
```

Then open http://127.0.0.1:8000.

`src/build_site.py` reads the season CSVs, so manual corrections are included.
It writes `site/data/`, which is not committed (except the map shapes in
`us-states.json`). The CSVs stay as published; the state and country (from
`src/hometowns.py`), height in inches and broad class and position groups are
worked out for the site only. States and conferences for schools come from the
saved NCAA directory in `data/sources/`.

`.github/workflows/pages.yml` rebuilds and deploys the site when the site, its
builder or the published data changes on `main`. It needs a one-time setting in
the repository: Settings → Pages → Source: **GitHub Actions**. New seasons
appear without code changes.

There is no player ID that follows a player between schools, so a player page
covers one school and lists the same name elsewhere as a possible match.
`SEASON_NOTES` in the builder holds the data caveats shown on the About page.

## Testing

```bash
uv run pytest
```

Unit tests cover the field extractors and label matching; parser tests cover the
classic card-list and table roster formats against fixture HTML; `test_new_layouts.py`
covers each modern layout (list, card variants, `s-person-card`) and staff
filtering; `test_prestosports.py` covers semantic PrestoSports rows;
`test_season_url.py` covers direct URLs, academic-year labels, wrong-season
fallbacks, and mixed divisions; `test_publication.py` covers cache/aggregate
parity, promotion safety, and coverage exceptions; `test_editor.py` covers
manual corrections and the editor's API; `test_build_site.py` covers the public
site's data; and `test_discover_teams.py`
covers offline source snapshots and roster-link resolution. A browser test
renders a local fixture page through Playwright (skipped automatically if
Chromium is unavailable).

## Output

The scraper generates the following output files:

- `data/raw/json/rosters_fhockey_2026.json` - All player data in JSON format
- `data/raw/csv/rosters_fhockey_2026.csv` - All player data in CSV format
- `data/raw/reports/zero_players_fhockey_2026.json` - Teams with zero players found
- `data/raw/reports/failed_teams_fhockey_2026.json` - Failed, unsupported, or wrong-season teams
- `data/raw/reports/profile_enrichment_fhockey_2026.json` - Resumable profile results and missing-field counts
- `data/raw/reports/coverage_fhockey_2026.json` - Per-division coverage, validation problems, and reviewed exceptions

## Known Limitations

### Bot Protection (403 Errors)

Many NCAA athletic websites (particularly those using Sidearm Sports) have bot
protection (Cloudflare, PerimeterX, etc.) that blocks plain automated requests
with 403 Forbidden errors. The default **browser fetching** path (Playwright +
headless Chromium) is designed to get past this by loading pages the way a real
browser does, and it also handles JavaScript-rendered rosters for free.

If some teams still fail after a browser run, options include:

1. **Residential/rotating proxies** for the hardest sites.
2. **Slower pacing** — increase the delay in `BrowserFetcher` (the `min_delay` /
   `max_delay` constructor arguments).
3. **Manual collection** for the small number of remaining holdouts.

## Field Hockey Positions

The scraper normalizes positions to these standard abbreviations:

- **GK**: Goalkeeper/Goalie
- **D**: Defense/Back/Defender
- **M**: Midfielder/Midfield
- **F**: Forward/Attack/Offense

## Team Configuration

Team-specific configurations can be added to the `TEAM_CONFIGS` dictionary in the scraper:

```python
TEAM_CONFIGS = {
    312: {'url_format': 'fhockey', 'requires_js': False, 'notes': 'Iowa - /sports/fhockey/'},
    519: {'url_format': 'fhockey', 'requires_js': False, 'notes': 'Ohio - /sports/fhockey/'},
}
```

## Architecture

The scraper follows a modular architecture:

- **Player dataclass**: Structured player data
- **FieldExtractors**: Utilities for extracting and cleaning player fields, plus
  the shared `match_bio_label` / `apply_bio_field` label mapping used by every
  parsing path
- **BrowserFetcher / RequestsFetcher**: Pluggable fetch layer (`build_fetcher`
  selects one); `BrowserFetcher` renders pages in headless Chromium
- **URLBuilder**: Constructs roster URLs from base URLs
- **TeamConfig**: Team-specific configuration and categorization
- **StandardScraper**: Roster parsing over a fetcher — classic list, modern
  list/card/`s-person-card` layouts, and table formats, plus the season-URL
  fallback and jersey-based staff filtering
- **RosterManager**: Batch processing, per-team caching/resume, and error tracking

This architecture is based on the [women's soccer scraper](https://github.com/Sports-Roster-Data/soccer).

## Contributing

To add support for new roster formats:

1. Add a new extraction method to `StandardScraper`
2. Update `_extract_players()` to detect the new format
3. Add team-specific configuration if needed

## License

See LICENSE file for details.
