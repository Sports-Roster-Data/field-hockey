// College Field Hockey Rosters: routes, tables and charts.
// Data files are built by src/build_site.py. All paths are relative so the
// site works under the GitHub Pages subpath.
"use strict";

const REPO = "https://github.com/Sports-Roster-Data/field-hockey";
const DIVISION_NAMES = { D1: "Division I", D2: "Division II", D3: "Division III" };
const DIVISION_COLORS = { D1: "#1d4ed8", D2: "#eb6834", D3: "#1baf7a" };
const CLASS_COLORS = ["#7db4fb", "#4f8ff7", "#2563eb", "#1e40af", "#172554", "#d6d3d1"];
const POSITION_COLORS = ["#1d4ed8", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#d6d3d1"];
const MAP_RAMP = ["#dbeafe", "#93c5fd", "#60a5fa", "#2563eb", "#1e3a8a"];
const INK = "#1c1917", MUTED = "#78716c", LINE = "#e7e5e4";

const app = document.getElementById("app");
let meta, latest, table, view = 0;
const charts = new Set();

/* ---------- Helpers ---------- */

// Text always goes through text nodes, never HTML.
function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else el.setAttribute(key, value === true ? "" : value);
  }
  el.append(...children.flat().filter((child) => child !== null && child !== undefined));
  return el;
}
const page = (...parts) => app.replaceChildren(...parts.filter(Boolean));
const num = (n) => Number(n).toLocaleString("en-US");
const plural = (n, word) => `${num(n)} ${word}${n === 1 ? "" : "s"}`;
const pct = (part, whole) => (whole ? `${(100 * part / whole).toFixed(1)}%` : "—");
const sum = (list) => list.reduce((a, b) => a + b, 0);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const link = (href, text) => h("a", { href }, text);
const plain = (s) => s.normalize("NFKD").replace(/[\u0300-\u036f]/g, "").replace(/[’']/g, "").toLowerCase();
const external = (url, text) => /^https?:\/\//.test(url)
  ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, text) : "";
const query = (params) => {
  const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
  return q ? `?${q}` : "";
};

const files = new Map();
function load(path) {
  if (!files.has(path)) {
    const request = fetch(`data/${path}`).then((r) => {
      if (!r.ok) throw new Error(`Could not load ${path} (${r.status})`);
      return r.json();
    }).then((data) => (data.cols
      ? data.rows.map((row) => Object.fromEntries(data.cols.map((c, i) => [c, row[i]]))) : data));
    request.catch(() => files.delete(path));   // let a later visit retry
    files.set(path, request);
  }
  // If the reader has moved to another page meanwhile, stop: the old page must not draw over it.
  const started = view;
  return files.get(path).then((data) => (started === view ? data : new Promise(() => {})));
}
const loadTeams = async () => new Map((await load("teams.json")).map((team) => [team.id, team]));

const head = (title, text) => h("div", { class: "page-head" }, h("h1", {}, title), text && h("p", { class: "lede" }, text));

function select(label, options, value, onchange) {
  const el = h("select", { onchange: (e) => onchange(e.target.value) },
    options.map(([v, text]) => h("option", { value: v, selected: v === value }, text)));
  return h("label", { class: "control" }, h("span", { class: "control-label" }, label), el);
}
const divisionSelect = (value, onchange) =>
  select("Division", [["", "All divisions"], ...meta.divisions.map((d) => [d, DIVISION_NAMES[d]])], value, onchange);

// columns: [heading, row => text or node, numeric?]
function simpleTable(columns, rows, attrs = {}) {
  return h("div", { class: "table-wrap", tabindex: "0", ...attrs }, h("table", {},
    h("thead", {}, h("tr", {}, columns.map(([title, , n]) => h("th", { class: n && "num", scope: "col" }, title)))),
    h("tbody", {}, rows.map((row) => h("tr", {}, columns.map(([, get, n]) => h("td", { class: n && "num" }, get(row) ?? "")))))));
}
const chartTable = (columns, rows) =>
  h("details", { class: "data-table" }, h("summary", {}, "Show the numbers"), simpleTable(columns, rows));

function chartCard(title, subtitle, height, label, ...after) {
  const plot = h("div", { class: "chart", style: `height:${height}px`, role: "img", "aria-label": label });
  return [h("section", { class: "card chart-card" }, h("h2", {}, title), h("p", { class: "chart-sub" }, subtitle), plot, ...after), plot];
}
function draw(el, option) {
  const chart = echarts.init(el, null, { renderer: "svg" });
  charts.add(chart);
  chart.setOption({
    animation: false, textStyle: { fontFamily: "system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif", color: INK },
    ...option,
    tooltip: option.tooltip && { backgroundColor: "#fff", borderColor: LINE, textStyle: { color: INK, fontSize: 12 }, confine: true, ...option.tooltip },
  });
  return chart;
}
addEventListener("resize", () => charts.forEach((chart) => chart.resize()));

const categoryAxis = (data) => ({ type: "category", data, axisTick: { show: false }, axisLine: { lineStyle: { color: "#d6d3d1" } }, axisLabel: { color: MUTED } });
const valueAxis = (extra) => ({ type: "value", splitLine: { lineStyle: { color: LINE } }, axisLabel: { color: MUTED }, ...extra });
const legend = { top: 0, left: 0, itemWidth: 12, itemHeight: 8, icon: "roundRect", textStyle: { color: MUTED } };
const tip = (title, items, format) => `<b>${esc(title)}</b>` + items.map((p) =>
  `<div><span style="display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:6px;background:${p.color}"></span><b>${format(p)}</b> ${esc(p.seriesName)}</div>`).join("");

function lineChart(el, series, { format, min, max }) {
  draw(el, {
    legend, grid: { left: 8, right: 16, top: 36, bottom: 4, containLabel: true },
    xAxis: { ...categoryAxis(meta.seasons), boundaryGap: false },
    yAxis: valueAxis({ min, max, axisLabel: { color: MUTED, formatter: format } }),
    tooltip: { trigger: "axis", formatter: (items) => tip(items[0].name, items.filter((p) => p.value != null), (p) => format(p.value)) },
    series: series.map(({ name, color, data }) => ({ name, data, type: "line", symbol: "circle", symbolSize: 8,
      lineStyle: { width: 2 }, itemStyle: { color, borderColor: "#fff", borderWidth: 1 } })),
  });
}
// Each season's bar adds to 100%.
function shareChart(el, labels, colors, counts) {
  const totals = meta.seasons.map((_, i) => sum(labels.map((label) => counts[label][i])));
  draw(el, {
    legend, grid: { left: 8, right: 8, top: 58, bottom: 4, containLabel: true },
    xAxis: categoryAxis(meta.seasons), yAxis: valueAxis({ max: 100, axisLabel: { color: MUTED, formatter: "{value}%" } }),
    tooltip: { trigger: "axis", axisPointer: { type: "shadow" },
      formatter: (items) => tip(items[0].name, items.slice().reverse(), (p) => `${p.value.toFixed(1)}%`) },
    series: labels.map((name, k) => ({ name, type: "bar", stack: "all", barMaxWidth: 56,
      itemStyle: { color: colors[k], borderColor: "#fff", borderWidth: 1 },
      data: meta.seasons.map((_, i) => (!totals[i] ? null : 100 * counts[name][i] / totals[i])) })),
  });
}
// Add up {division: value} for one division or all of them.
const pick = (byDivision, division) => (division ? [byDivision[division]] : Object.values(byDivision));
const addUp = (lists) => meta.seasons.map((_, i) => sum(lists.map((list) => list[i])));

/* ---------- Map ---------- */

// Lower 48 with Alaska and Hawaii tucked beneath (d3.geoAlbersUsa).
let albers;
const projection = { project: (p) => albers(p) || [NaN, NaN], unproject: (p) => albers.invert(p) || [NaN, NaN] };
async function drawMap(el, values, { small, onclick, unit } = {}) {
  if (!albers) {
    const shapes = await load("us-states.json");
    // geoAlbersUsa has no place for Puerto Rico
    echarts.registerMap("USA", { ...shapes, features: shapes.features.filter((f) => f.properties.name !== "Puerto Rico") });
    albers = d3.geoAlbersUsa();
  }
  if (!el.isConnected) return;
  const data = Object.entries(values).map(([code, value]) => ({ name: meta.states[code][0], value, code }));
  const chart = draw(el, {
    tooltip: small ? undefined : { formatter: (p) => `<b>${esc(p.name)}</b><br>${p.data ? `${num(p.value)} ${unit}` : "No players listed"}` },
    visualMap: { show: !small, min: 0, max: Math.max(1, ...data.map((d) => d.value)), inRange: { color: MAP_RAMP },
      left: 0, bottom: 0, itemHeight: 90, itemWidth: 12, text: ["More", "0"], textStyle: { color: MUTED } },
    series: [{ type: "map", map: "USA", projection, data, silent: !!small, roam: false, selectedMode: false, preserveAspect: true, top: 4, bottom: 4, left: 4, right: 4,
      itemStyle: { areaColor: "#f0efed", borderColor: "#fff", borderWidth: 0.8 }, label: { show: false },
      emphasis: { label: { show: false }, itemStyle: { areaColor: null, borderColor: INK, borderWidth: 1.5 } } }],
  });
  if (onclick) chart.on("click", (p) => p.data && onclick(p.data.code));
}
const stateTotals = (geo, division, index) => Object.fromEntries(Object.entries(geo.states)
  .map(([code, by]) => [code, sum(pick(by, division).map((list) => list[index]))]).filter(([, n]) => n));

/* ---------- Home ---------- */

async function home() {
  const [geo, trends, rows] = await Promise.all([load("geography.json"), load("trends.json"), load(`seasons/${latest}.json`)]);
  const last = meta.seasons.length - 1;
  const map = h("div", { class: "thumb" }), bars = h("div", { class: "thumb" });
  const card = (href, title, text, thumb) => h("a", { class: "card entry-card", href }, thumb,
    h("div", { class: "body" }, h("h2", {}, title), h("p", {}, text)));
  const peek = (list) => h("div", { class: "thumb", "aria-hidden": "true" }, h("table", {}, list.map((cells) => h("tr", {}, cells.map((c) => h("td", {}, c))))));
  const stat = (label, value) => h("div", {}, h("dt", {}, label), h("dd", {}, value));
  const teams = sum(meta.divisions.map((d) => trends.size[d].teams[last]));
  const sample = rows.filter((r) => r.position && r.class && r.hometown).filter((_, i) => i % 97 === 0);
  const sizes = new Map();
  for (const r of rows) sizes.set(r.team, (sizes.get(r.team) || 0) + 1);
  const some = [...sizes].filter((_, i) => i % 40 === 0);
  page(
    h("div", { class: "hero" }, h("h1", {}, "College Field Hockey Roster Database"),
      h("p", { class: "lede" }, `Rosters for NCAA Divisions I, II and III from ${meta.seasons[0]} through ${latest}, collected from each school's athletics site.`)),
    h("dl", { class: "stats" }, stat("Seasons", meta.seasons.length), stat(`Teams in ${latest}`, num(teams)),
      stat(`Players in ${latest}`, num(rows.length)), stat("Roster entries, all seasons", num(meta.rows))),
    h("div", { class: "entry-cards" },
      card("#/roster", "Roster explorer", "Filter a season by team, conference, position, class, state or country, then download what you filtered.",
        peek(sample.slice(0, 5).map((r) => [r.name, r.team, r.position, r.class]))),
      card("#/teams", "Teams", "Every program, with its rosters season by season. Open a player to see each year at that school.",
        peek(some.slice(0, 5).map(([name, n]) => [name, plural(n, "player")]))),
      card("#/geography", "Geography", "Hometowns by state and country, the most common hometowns, and in-state recruiting.", map),
      card("#/trends", "Trends over time", "Class years, positions, heights and roster sizes by division.", bars)));
  shareChart(bars, meta.classes, CLASS_COLORS, Object.fromEntries(meta.classes.map((c) => [c, addUp(meta.divisions.map((d) => trends.class[d][c]))])));
  charts.forEach((chart) => chart.setOption({ legend: { show: false }, tooltip: { show: false }, silent: true, grid: { top: 12, bottom: 6, left: 12, right: 12 }, yAxis: { show: false } }));
  await drawMap(map, stateTotals(geo, "", last), { small: true });
}

/* ---------- Roster explorer ---------- */

const BLANK = "(blank)";
const byText = (a, b) => String(a).localeCompare(String(b), "en", { numeric: true });

function choiceFilter(choices, label) {
  return (cell, onRendered, success) => {
    const el = h("select", { "aria-label": `Filter ${label}` }, h("option", { value: "" }, "All"), choices.map((c) => h("option", {}, c)));
    el.value = cell.getValue() || "";
    el.style.width = "100%";
    el.addEventListener("change", () => success(el.value));
    return el;
  };
}
function explorerColumns(rows) {
  const text = (field, title, width, extra) => ({ field, title, width, headerFilter: "input", headerFilterPlaceholder: "filter",
    headerFilterFunc: (term, value) => plain(String(value ?? "")).includes(plain(term)), ...extra });
  const choice = (field, title, width) => {
    const values = [...new Set(rows.map((r) => r[field]))];
    const choices = values.filter(Boolean).sort(byText);
    if (values.some((v) => !v)) choices.push(BLANK);
    return { field, title, width, headerFilter: choiceFilter(choices, title),
      headerFilterFunc: (term, value) => (term === BLANK ? !value : value === term) };
  };
  const conference = rows.some((r) => r.conference);
  return [
    text("name", "Name", 170, { frozen: innerWidth > 700, formatter: (c) => link(`#/player/${c.getData().id}`, c.getValue()) }),
    text("team", "Team", 190, { formatter: (c) => link(`#/team/${c.getData().ncaa_id}`, c.getValue()) }),
    choice("division", "Division", 95), ...(conference ? [choice("conference", "Conference", 180)] : []),
    text("jersey", "No.", 65, { sorter: "number" }), choice("position", "Position", 100), choice("class", "Class", 125),
    text("height", "Height", 80, { sorter: (a, b, x, y) => (x.getData().inches || 0) - (y.getData().inches || 0) }),
    text("hometown", "Hometown", 190), choice("state", "State", 85), choice("country", "Country", 130),
    text("high_school", "High school", 180), text("previous_school", "Previous school", 160), text("major", "Major", 160),
    { field: "url", title: "Source", width: 85, headerSort: false, formatter: (c) => external(c.getValue(), "Page ↗") },
  ];
}

async function roster(_, params) {
  const season = meta.seasons.includes(params.get("season")) ? params.get("season") : latest;
  const rows = await load(`seasons/${season}.json`);
  const current = view;
  const grid = h("div", {}), count = h("p", { class: "count-line", role: "status" });
  const search = h("input", { type: "search", value: params.get("q") || "", placeholder: "name, team or hometown" });
  const filters = () => Object.fromEntries(table.getHeaderFilters().map((f) => [f.field, f.value]));
  const save = () => history.replaceState(null, "", `#/roster${query({ season: season === latest ? "" : season, q: search.value.trim(), ...filters() })}`);
  page(
    head("Roster explorer", `Every listed player in ${season}. Filter any column, then download what you filtered.`),
    h("div", { class: "controls" },
      select("Season", meta.seasons.slice().reverse().map((s) => [s, s]), season, (s) => { location.hash = `#/roster${query({ season: s, q: search.value.trim(), ...filters() })}`; }),
      h("label", { class: "control" }, h("span", { class: "control-label" }, "Quick search"), search),
      h("button", { class: "btn btn-primary", type: "button", onclick: () => downloadRows(table.getData("active"), `field_hockey_rosters_${season}.csv`) }, "Download CSV"),
      h("button", { class: "btn", type: "button", onclick: () => { location.hash = `#/roster${query({ season: season === latest ? "" : season })}`; } }, "Clear filters")),
    count, grid);
  const columns = explorerColumns(rows);
  const quick = () => {
    const term = plain(search.value.trim());
    if (term) table.setFilter((r) => plain(`${r.name}|${r.team}|${r.hometown}`).includes(term));
    else table.clearFilter();
  };
  table = new Tabulator(grid, { data: rows, columns, height: "65vh", layout: "fitData", placeholder: "No players match these filters",
    initialHeaderFilter: columns.filter((c) => params.get(c.field)).map((c) => ({ field: c.field, value: params.get(c.field) })) });
  table.on("dataFiltered", (_, active) => { count.textContent = `${num(active.length)} of ${plural(rows.length, "player")}`; });
  table.on("tableBuilt", () => {
    if (current !== view) return;
    quick();
    table.on("dataFiltered", save);
    let timer;
    search.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => current === view && quick(), 200); });
  });
}

function downloadRows(rows, name) {
  const columns = Object.keys(rows[0] || {}).filter((c) => c !== "id");
  const cell = (v) => (/[",\n]/.test(v ?? "") ? `"${String(v).replaceAll('"', '""')}"` : v ?? "");
  const text = [columns, ...rows.map((r) => columns.map((c) => r[c]))].map((r) => r.map(cell).join(",")).join("\n");
  const url = URL.createObjectURL(new Blob([`${text}\n`], { type: "text/csv" }));
  h("a", { href: url, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/* ---------- Teams and players ---------- */

async function teams(_, params) {
  const all = [...(await loadTeams()).values()];
  const search = h("input", { type: "search", placeholder: "school or conference", oninput: () => show() });
  const list = h("div", {}), count = h("p", { class: "count-line", role: "status" });
  let division = params.get("division") || "";
  const newest = (t) => t.seasons[Object.keys(t.seasons).sort().at(-1)];
  const show = () => {
    const term = plain(search.value.trim());
    const rows = all.filter((t) => (!division || newest(t).division === division) && plain(`${t.name}|${t.conference}`).includes(term));
    count.textContent = plural(rows.length, "team");
    list.replaceChildren(simpleTable([
      ["School", (t) => link(`#/team/${t.id}`, t.name)], ["Division", (t) => newest(t).division], ["State", (t) => t.state],
      [`Conference (${meta.directory_season})`, (t) => t.conference],
      ...meta.seasons.map((s) => [s, (t) => (t.seasons[s] ? t.seasons[s].players : "—"), true]),
    ], rows));
  };
  page(head("Teams", "Players listed on each school's roster, by season. A dash means there is no roster for that season."),
    h("div", { class: "controls" }, divisionSelect(division, (d) => { division = d; show(); }),
      h("label", { class: "control" }, h("span", { class: "control-label" }, "Find a school"), search)), count, list);
  show();
}

async function team([id], params) {
  const info = (await loadTeams()).get(id);
  if (!info) return notFound("That team isn't in the data.");
  const rows = await load(`teams/${id}.json`);
  const seasons = Object.keys(info.seasons).sort().reverse();
  const season = seasons.includes(params.get("season")) ? params.get("season") : seasons[0];
  const players = rows.filter((r) => r.season === season).sort((a, b) => byText(a.jersey || "999", b.jersey || "999") || byText(a.name, b.name));
  const gaps = meta.gaps.filter((g) => g.ncaa_id === id);
  document.title = `${info.name} field hockey — Sports Roster Data`;
  const now = info.seasons[season], state = meta.states[info.state]?.[0];
  // A few schools leave the state off most hometowns; a share of the rest would mislead.
  const enough = (s) => s.located >= 0.7 * s.players;
  const share = (label, n) => h("div", {}, h("dt", {}, label), h("dd", {}, enough(now) ? pct(n, now.located) : "Not enough data"),
    h("dd", { class: "stat-note" }, enough(now) ? `${n} of ${now.located} players whose hometown could be placed`
      : `Only ${now.located} of ${now.players} hometowns could be placed`));
  page(
    h("div", { class: "page-head" }, h("h1", {}, info.name),
      h("p", { class: "lede" }, [DIVISION_NAMES[info.seasons[season].division], info.conference && `${info.conference} (${meta.directory_season})`, info.state && meta.states[info.state]?.[0]].filter(Boolean).join(" · "))),
    gaps.length ? h("p", { class: "notice" }, `Rosters that could not be retrieved: ${gaps.map((g) => g.season).join(", ")}.`) : null,
    h("dl", { class: "stats stats-team" }, state && share(`From ${state}, ${season}`, now.in_state), share(`International, ${season}`, now.international)),
    h("section", { class: "card" }, h("nav", { class: "season-links", "aria-label": "Season" },
      seasons.map((s) => h("a", { href: `#/team/${id}?season=${s}`, "aria-current": s === season && "page" }, s))),
      simpleTable([["No.", (p) => p.jersey], ["Name", (p) => link(`#/player/${p.id}`, p.name)], ["Position", (p) => p.position], ["Class", (p) => p.class],
        ["Height", (p) => p.height], ["Hometown", (p) => p.hometown], ["High school", (p) => p.high_school], ["Previous school", (p) => p.previous_school]], players),
      h("div", { class: "card-foot" }, h("button", { class: "btn btn-sm", type: "button", onclick: () => downloadRows(rows, `field_hockey_${id}_all_seasons.csv`) }, "Download all seasons"))),
    h("section", { class: "card" }, h("h2", { class: "section-title" }, "By season"),
      simpleTable([["Season", (s) => s], ["Players", (s) => info.seasons[s].players, true],
        ["In state", (s) => (info.state && enough(info.seasons[s]) ? pct(info.seasons[s].in_state, info.seasons[s].located) : "—"), true],
        ["International", (s) => (enough(info.seasons[s]) ? pct(info.seasons[s].international, info.seasons[s].located) : "—"), true]], seasons),
      h("p", { class: "takeaway" }, "Percentages are of players whose hometown could be placed. A dash means too few could be.")));
}

async function player([id]) {
  const teamId = id.split("-")[0];
  const teams = await loadTeams();
  const rows = teams.has(teamId) ? (await load(`teams/${teamId}.json`)).filter((r) => r.id === id) : [];
  if (!rows.length) return notFound("That player isn't in the data. The name may have been corrected; try searching for it.");
  rows.sort((a, b) => b.season.localeCompare(a.season));
  const name = rows[0].name, school = teams.get(teamId).name;
  const recent = (field) => rows.find((r) => r[field])?.[field];
  const same = (await load("players.json")).filter((p) => p.id !== id && p.id.slice(p.id.indexOf("-")) === id.slice(id.indexOf("-")));
  document.title = `${name}, ${school} — Sports Roster Data`;
  const facts = [["Position", "position"], ["Height", "height"], ["Hometown", "hometown"], ["High school", "high_school"], ["Previous school", "previous_school"], ["Major", "major"]]
    .filter(([, field]) => recent(field));
  page(
    h("div", { class: "page-head" }, h("h1", {}, name), h("p", { class: "lede" }, link(`#/team/${teamId}`, school))),
    facts.length ? h("section", { class: "card" }, h("dl", { class: "facts" }, facts.map(([label, field]) => h("div", {}, h("dt", {}, label), h("dd", {}, recent(field))))),
      h("p", { class: "takeaway" }, "Most recent value listed for each.")) : null,
    h("section", { class: "card" }, h("h2", { class: "section-title" }, "Season by season"),
      simpleTable([["Season", (r) => link(`#/team/${teamId}?season=${r.season}`, r.season)], ["Team", (r) => r.team], ["No.", (r) => r.jersey], ["Position", (r) => r.position],
        ["Class", (r) => r.class], ["Height", (r) => r.height], ["Hometown", (r) => r.hometown], ["Source", (r) => external(r.url, "Page ↗")]], rows)),
    same.length ? h("section", { class: "card" }, h("h2", { class: "section-title" }, "Same name at other schools"),
      h("p", { class: "takeaway" }, "These may be the same person, after a transfer, or different people."),
      h("ul", {}, same.map((p) => h("li", {}, link(`#/player/${p.id}`, p.name), `, ${teams.get(p.ncaa_id).name}, ${span(p)}`)))) : null);
}
const span = (p) => (p.first === p.last ? p.first : `${p.first}–${p.last}`);

/* ---------- Geography ---------- */

async function geography(_, params) {
  const [geo, teamMap] = await Promise.all([load("geography.json"), loadTeams()]);
  let division = params.get("division") || "", season = params.get("season") || latest, perCapita = params.get("measure") === "rate";
  if (!meta.seasons.includes(season)) season = latest;
  const body = h("div", {});
  const redraw = () => { history.replaceState(null, "", `#/geography${query({ division, season: season === latest ? "" : season, measure: perCapita && "rate" })}`); show(); };
  page(head("Geography", "Where players come from, read from the hometown on each roster."),
    h("div", { class: "controls" }, divisionSelect(division, (d) => { division = d; redraw(); }),
      select("Season", meta.seasons.slice().reverse().map((s) => [s, s]), season, (s) => { season = s; redraw(); }),
      select("Map shows", [["count", "Players"], ["rate", "Players per 1 million residents"]], perCapita ? "rate" : "count", (m) => { perCapita = m === "rate"; redraw(); })), body);

  async function show() {
    clearCharts();
    const index = meta.seasons.indexOf(season), scope = division ? DIVISION_NAMES[division] : "all divisions";
    const totals = stateTotals(geo, division, index);
    const rate = (code) => totals[code] / meta.states[code][1] * 1e6;
    const codes = Object.keys(totals).sort((a, b) => (perCapita ? rate(b) - rate(a) : totals[b] - totals[a]));
    const [mapCard, map] = chartCard("US players by home state", `${season}, ${scope}. Select a state to see its players.`, 400, "Map of players by home state; the table beside it has the same numbers");
    const stateTable = simpleTable([["State", (c) => link(`#/roster${query({ season, division, state: c })}`, meta.states[c][0])], ["Players", (c) => num(totals[c]), true], ["Per 1M", (c) => rate(c).toFixed(1), true]], codes, { style: "max-height:400px;overflow:auto" });
    const grid = h("div", { class: "geo-grid" });
    map.replaceWith(grid);
    grid.append(map, stateTable);

    const countries = Object.entries(geo.countries).filter(([c]) => c !== "United States")
      .map(([name, by]) => ({ name, seasons: addUp(pick(by, division)) })).filter((c) => sum(c.seasons)).sort((a, b) => b.seasons[index] - a.seasons[index] || sum(b.seasons) - sum(a.seasons));
    const share = (d) => meta.seasons.map((_, i) => {
      const all = sum(Object.values(geo.countries).map((by) => by[d][i]));
      return 100 * (all - geo.countries["United States"][d][i]) / all;
    });
    const lines = meta.divisions.map((d) => ({ name: DIVISION_NAMES[d], color: DIVISION_COLORS[d], data: share(d) }));
    const [intlCard, intl] = chartCard("International players over time", "Share of players whose hometown is outside the United States, by division.", 280, "Line chart of the international share by division",
      chartTable([["Season", (i) => meta.seasons[i]], ...lines.map((l) => [l.name, (i) => `${l.data[i].toFixed(1)}%`, true])], meta.seasons.map((_, i) => i)));

    const home = [...teamMap.values()].filter((t) => t.state && t.seasons[season]?.located >= 10 && (!division || t.seasons[season].division === division))
      .map((t) => ({ ...t, now: t.seasons[season], share: t.seasons[season].in_state / t.seasons[season].located })).sort((a, b) => b.share - a.share || byText(a.name, b.name));
    const homeColumns = [["School", (t) => link(`#/team/${t.id}?season=${season}`, t.name)], ["State", (t) => t.state], ["In state", (t) => `${t.now.in_state} of ${t.now.located}`, true], ["Share", (t) => pct(t.now.in_state, t.now.located), true]];

    body.replaceChildren(mapCard, intlCard,
      h("div", { class: "two-col" },
        h("section", { class: "card chart-card" }, h("h2", {}, "Countries outside the US"), h("p", { class: "chart-sub" }, `Players by season, ${scope}. England, Scotland and Wales are listed as rosters give them.`),
          simpleTable([["Country", (c) => link(`#/roster${query({ season, division, country: c.name })}`, c.name)], ...meta.seasons.map((s, i) => [s, (c) => c.seasons[i], true])], countries, { style: "max-height:420px;overflow:auto" })),
        h("section", { class: "card chart-card" }, h("h2", {}, "Most common US hometowns"), h("p", { class: "chart-sub" }, "All seasons and divisions. A player counts once for each season listed."),
          simpleTable([["Hometown", ([city, state]) => `${city}, ${state}`], ["Roster entries", ([, , n]) => num(n), true]], geo.cities, { style: "max-height:420px;overflow:auto" }))),
      h("div", { class: "two-col" },
        h("section", { class: "card chart-card" }, h("h2", {}, "Most in-state players"), h("p", { class: "chart-sub" }, `Share of the ${season} roster from the school's own state, ${scope}.`), simpleTable(homeColumns, home.slice(0, 15))),
        h("section", { class: "card chart-card" }, h("h2", {}, "Fewest in-state players"), h("p", { class: "chart-sub" }, "Teams with at least 10 players whose hometown could be placed."), simpleTable(homeColumns, home.slice(-15).reverse()))));
    lineChart(intl, lines, { format: (v) => `${Number(v).toFixed(v % 1 ? 1 : 0)}%`, min: 0 });
    const shown = perCapita ? Object.fromEntries(codes.map((c) => [c, +rate(c).toFixed(1)])) : totals;
    await drawMap(map, shown, { unit: perCapita ? "players per 1 million residents" : "players", onclick: (state) => { location.hash = `#/roster${query({ season, division, state })}`; } });
  }
  await show();
}

/* ---------- Trends ---------- */

const feet = (inches) => {
  const tenths = Math.round(inches * 10);
  return `${Math.floor(tenths / 120)}'${((tenths % 120) / 10).toFixed(1)}"`;
};

async function trends(_, params) {
  const data = await load("trends.json");
  let division = params.get("division") || "";
  const body = h("div", {}), indexes = meta.seasons.map((_, i) => i);
  page(head("Trends over time", "How rosters have changed since " + meta.seasons[0] + "."),
    h("div", { class: "controls" }, divisionSelect(division, (d) => { division = d; history.replaceState(null, "", `#/trends${query({ division })}`); show(); })), body);
  const total = (kind, label) => addUp(pick(data[kind], division).map((by) => by[label]));

  function show() {
    clearCharts();
    const scope = division ? DIVISION_NAMES[division] : "All divisions";
    const shares = (kind, labels) => {
      const counts = Object.fromEntries(labels.map((l) => [l, total(kind, l)]));
      return [counts, chartTable([["Season", (i) => meta.seasons[i]], ...labels.map((l) => [l, (i) => num(counts[l][i]), true])], indexes)];
    };
    const [classes, classTable] = shares("class", meta.classes);
    const [classCard, classPlot] = chartCard("Class years", `${scope}. Share of players in each class; redshirts are counted with their class.`, 320, "Stacked bars of class years by season", classTable);

    const [positions, positionTable] = shares("position", meta.positions);
    const [positionCard, positionPlot] = chartCard("Positions", `${scope}. Share of players listed at each position.`, 320, "Stacked bars of positions by season", positionTable);

    const mean = (d) => indexes.map((i) => {
      const cells = Object.values(data.heights[d]).map((list) => list[i]);
      return sum(cells.map((c) => c[0])) / sum(cells.map((c) => c[1]));
    });
    const lines = meta.divisions.map((d) => ({ name: DIVISION_NAMES[d], color: DIVISION_COLORS[d], data: mean(d) }));
    const [heightCard, heightPlot] = chartCard("Average height", "By division, for players with a listed height. The axis covers only a few inches, so small changes look large.", 280, "Line chart of average height by division",
      chartTable([["Season", (i) => meta.seasons[i]], ...lines.map((l) => [l.name, (i) => feet(l.data[i]), true])], indexes));

    const size = meta.divisions.map((d) => ({ name: DIVISION_NAMES[d], color: DIVISION_COLORS[d], ...data.size[d], data: data.size[d].players.map((p, i) => p / data.size[d].teams[i]) }));
    const [sizeCard, sizePlot] = chartCard("Roster size", "Average number of players per team, by division.", 280, "Line chart of average roster size by division",
      chartTable([["Season", (i) => meta.seasons[i]], ...size.flatMap((s) => [[`${s.name} teams`, (i) => s.teams[i], true], ["Players", (i) => num(s.players[i]), true], ["Average", (i) => s.data[i].toFixed(1), true]])], indexes));

    body.replaceChildren(classCard, positionCard, h("div", { class: "two-col" }, heightCard, sizeCard));
    shareChart(classPlot, meta.classes, CLASS_COLORS, classes);
    shareChart(positionPlot, meta.positions, POSITION_COLORS, positions);
    lineChart(heightPlot, lines, { format: feet, min: 63, max: 67 });
    lineChart(sizePlot, size, { format: (v) => Number(v).toFixed(v % 1 ? 1 : 0), min: 0 });
  }
  show();
}

/* ---------- About ---------- */

function about() {
  const content = document.getElementById("about").content.cloneNode(true);
  const fill = (name) => content.querySelector(`[data-fill="${name}"]`);
  fill("downloads").append(...meta.seasons.slice().reverse().map((s) => {
    const path = (kind) => `${REPO.replace("github.com", "raw.githubusercontent.com")}/main/data/raw/${kind}/rosters_fhockey_${s}.${kind}`;
    return h("li", {}, h("span", { class: "dl-file" }, s), link(path("csv"), "CSV"), link(path("json"), "JSON"));
  }));
  fill("directory-season").append(meta.directory_season);
  if (meta.season_notes.length) fill("notes").append(...meta.season_notes.flatMap(([title, text]) => [h("strong", {}, `${title} `), text]));
  else fill("notes").remove();
  const gaps = new Map();
  for (const g of meta.gaps) gaps.set(g.team, [...(gaps.get(g.team) || []), g.season]);
  fill("gaps").append(...[...gaps].map(([name, seasons]) => h("li", {}, `${name}: ${seasons.join(", ")}`)));
  page(content);
}

const notFound = (text) => page(head("Not found", text), link("#/", "Go to the home page"));

/* ---------- Search ---------- */

function initSearch() {
  const input = document.getElementById("global-search"), box = document.getElementById("search-results");
  let results = [], active = -1, names;
  const close = () => { box.hidden = true; active = -1; input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-activedescendant"); };
  const go = (p) => { close(); input.value = ""; location.hash = `#/player/${p.id}`; };
  const mark = (i) => {
    active = (i + results.length) % results.length;
    [...box.children].forEach((li, k) => li.setAttribute("aria-selected", k === active));
    box.children[active].scrollIntoView({ block: "nearest" });
    input.setAttribute("aria-activedescendant", `result-${active}`);
  };
  input.addEventListener("input", async () => {
    const text = input.value;
    const words = plain(text.trim()).split(/\s+/);
    if (text.trim().length < 2) return close();
    try {
      const [players, teams] = await Promise.all([load("players.json"), loadTeams()]);
      names ||= players.map((p) => ` ${plain(p.name)}`);
      if (input.value !== text) return;   // typed on while loading
      // every word must start a part of the name
      results = players.filter((_, i) => words.every((w) => names[i].includes(` ${w}`) || names[i].includes(`-${w}`)))
        .sort((a, b) => b.last.localeCompare(a.last) || byText(a.name, b.name)).slice(0, 20);
      active = -1;
      input.removeAttribute("aria-activedescendant");
      box.replaceChildren(...(results.length ? results.map((p, i) => h("li", { id: `result-${i}`, role: "option", "aria-selected": "false", onmousedown: (e) => { e.preventDefault(); go(p); } },
        h("span", { class: "sr-name" }, p.name), h("span", { class: "sr-meta" }, `${teams.get(p.ncaa_id).name} · ${span(p)}`)))
        : [h("li", { class: "sr-meta" }, "No players found")]));
      box.hidden = false;
      input.setAttribute("aria-expanded", "true");
    } catch (error) { box.replaceChildren(h("li", {}, error.message)); box.hidden = false; }
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Escape") return close();
    if (box.hidden || !results.length) return;
    if (e.key === "ArrowDown") { e.preventDefault(); mark(active + 1); }
    if (e.key === "ArrowUp") { e.preventDefault(); mark(active < 0 ? -1 : active - 1); }
    if (e.key === "Enter") go(results[Math.max(active, 0)]);
  });
  input.addEventListener("blur", close);
}

/* ---------- Router ---------- */

const ROUTES = { "": [home, "College Field Hockey Rosters"], roster: [roster, "Roster explorer", "roster"], teams: [teams, "Teams", "teams"], team: [team, "Team", "teams"],
  player: [player, "Player", ""], geography: [geography, "Geography", "geography"], trends: [trends, "Trends", "trends"], about: [about, "About", "about"] };

function clearCharts() { charts.forEach((chart) => chart.dispose()); charts.clear(); }

async function route() {
  const [path, search] = location.hash.replace(/^#\/?/, "").split("?");
  const [name, ...args] = path.split("/");
  const [render, title, nav] = ROUTES[name] || [() => notFound("There is no page at this address."), "Not found"];
  const current = ++view;
  clearCharts();
  if (table) { table.destroy(); table = null; }
  document.title = `${title} — Sports Roster Data`;
  document.querySelectorAll(".site-nav a").forEach((a) => {
    a.classList.toggle("active", a.dataset.nav === nav);
    if (a.dataset.nav === nav) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  });
  try {
    await render(args.map(decodeURIComponent), new URLSearchParams(search));
  } catch (error) {
    if (current !== view) return;
    console.error(error);
    page(h("div", { class: "error-box", role: "alert" }, `This page could not be loaded. ${error.message}`));
  }
  if (current === view) scrollTo(0, 0);
}

document.querySelector(".skip").addEventListener("click", (e) => { e.preventDefault(); app.focus(); });

load("meta.json").then((data) => {
  meta = data;
  latest = meta.seasons.at(-1);
  if (meta.updated) document.getElementById("updated").textContent = `· Data updated ${new Date(`${meta.updated}T12:00`).toLocaleDateString("en-US", { dateStyle: "long" })}`;
  initSearch();
  addEventListener("hashchange", route);
  route();
}).catch((error) => page(h("div", { class: "error-box", role: "alert" }, `The roster data could not be loaded. ${error.message}`)));
