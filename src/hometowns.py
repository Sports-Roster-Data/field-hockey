"""Work out a US state or a country from a hometown as printed on a roster.

Only the public site uses this. Published rosters keep the original text.
Anything ambiguous (a bare "London", "Limburg") is left unplaced.
"""

from __future__ import annotations

import re
import unicodedata

# postal code: (name, 2020 Census resident population, other spellings)
STATES = {
    "AL": ("Alabama", 5024279, "ALA"), "AK": ("Alaska", 733391, ""),
    "AZ": ("Arizona", 7151502, "ARIZ"), "AR": ("Arkansas", 3011524, "ARK"),
    "CA": ("California", 39538223, "CALIF CAL"), "CO": ("Colorado", 5773714, "COLO COL"),
    "CT": ("Connecticut", 3605944, "CONN"), "DE": ("Delaware", 989948, "DEL"),
    "DC": ("District of Columbia", 689545, ""), "FL": ("Florida", 21538187, "FLA"),
    "GA": ("Georgia", 10711908, ""), "HI": ("Hawaii", 1455271, ""),
    "ID": ("Idaho", 1839106, ""), "IL": ("Illinois", 12812508, "ILL"),
    "IN": ("Indiana", 6785528, "IND"), "IA": ("Iowa", 3190369, ""),
    "KS": ("Kansas", 2937880, "KAN"), "KY": ("Kentucky", 4505836, "KEN"),
    "LA": ("Louisiana", 4657757, ""), "ME": ("Maine", 1362359, ""),
    "MD": ("Maryland", 6177224, ""), "MA": ("Massachusetts", 7029917, "MASS MASSACHUETTS"),
    "MI": ("Michigan", 10077331, "MICH"), "MN": ("Minnesota", 5706494, "MINN"),
    "MS": ("Mississippi", 2961279, "MISS"), "MO": ("Missouri", 6154913, ""),
    "MT": ("Montana", 1084225, "MONT"), "NE": ("Nebraska", 1961504, "NEB"),
    "NV": ("Nevada", 3104614, "NEV"), "NH": ("New Hampshire", 1377529, "NEWHAMPSIRE"),
    "NJ": ("New Jersey", 9288994, ""), "NM": ("New Mexico", 2117522, ""),
    "NY": ("New York", 20201249, ""), "NC": ("North Carolina", 10439388, ""),
    "ND": ("North Dakota", 779094, ""), "OH": ("Ohio", 11799448, ""),
    "OK": ("Oklahoma", 3959353, "OKLA"), "OR": ("Oregon", 4237256, "ORE"),
    "PA": ("Pennsylvania", 13002700, "PENN PENNA"), "RI": ("Rhode Island", 1097379, ""),
    "SC": ("South Carolina", 5118425, ""), "SD": ("South Dakota", 886667, ""),
    "TN": ("Tennessee", 6910840, "TENN"), "TX": ("Texas", 29145505, "TEX"),
    "UT": ("Utah", 3271616, ""), "VT": ("Vermont", 643077, ""),
    "VA": ("Virginia", 8631393, ""), "WA": ("Washington", 7705281, "WASH"),
    "WV": ("West Virginia", 1793716, "WVA"), "WI": ("Wisconsin", 5893718, "WIS WISC"),
    "WY": ("Wyoming", 576851, "WYO"),
}

# country: other spellings, and regions that can only mean that country
COUNTRIES = {
    "Argentina": "ARG BUENOSAIRES BUENOSARIES", "Australia": "AUS TASMANIA SOUTHAUSTRALIA QUEENSLAND NEWSOUTHWALES NSW",
    "Austria": "", "Barbados": "", "Belgium": "BELGUIM", "Bermuda": "", "Brazil": "",
    "Canada": "BRITISHCOLUMBIA BC ONTARIO ONT ALBERTA QUEBEC MANITOBA NOVASCOTIA NEWBRUNSWICK "
              "SASKATCHEWAN NEWFOUNDLANDANDLABRADOR ONTARIOCANADA",
    "Chile": "", "China": "", "Colombia": "", "Czech Republic": "CZECHIA", "Denmark": "",
    "Egypt": "", "England": "SURREY NORTHYORKSHIRE", "Ethiopia": "", "Finland": "", "France": "",
    "Germany": "GER DEUTSCHLAND BAVARIA", "Ghana": "", "Greece": "", "Guatemala": "", "Guyana": "",
    "Hong Kong": "", "India": "", "Ireland": "IRE REPUBLICOFIRELAND", "Isle of Man": "", "Israel": "", "Italy": "",
    "Jamaica": "", "Japan": "", "Kenya": "", "Lithuania": "", "Malaysia": "", "Mexico": "", "Namibia": "",
    "Netherlands": "THENETHERLANDS HOLLAND NETHERLENDS NEDERLAND NL ZUIDHOLLAND NOORDHOLLAND "
                   "NORTHHOLLAND SOUTHHOLLAND NOORDBRABANT GELDERLAND",
    "New Zealand": "NEWZELAND NZ", "Nigeria": "", "Northern Ireland": "", "Norway": "", "Pakistan": "",
    "Paraguay": "ASUNCIONPARAGUAY", "Peru": "", "Philippines": "", "Poland": "", "Portugal": "", "Russia": "",
    "Saudi Arabia": "", "Scotland": "", "Singapore": "", "South Africa": "ZA", "South Korea": "KOREA",
    "Spain": "BARCELONA", "Sweden": "", "Switzerland": "", "Trinidad and Tobago": "TRINIDADTOBAGO TRINIDAD",
    "Turkey": "", "Ukraine": "", "United Arab Emirates": "UAE",
    "United Kingdom": "UK GREATBRITAIN", "Uruguay": "", "Venezuela": "", "Wales": "", "Zambia": "",
    "Zimbabwe": "",
}

USA = {"USA", "US", "UNITEDSTATES", "UNITEDSTATESOFAMERICA"}
# Roster spellings that are both a state and something else are read as the state,
# because US players are the large majority ("CA", "DE", "Georgia").


def _token(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Z]", "", text.upper())


_STATE_OF = {
    token: code
    for code, (name, _, other) in STATES.items()
    for token in [code, _token(name), *other.split()]
}
_COUNTRY_OF = {
    token: name for name, other in COUNTRIES.items() for token in [_token(name), *other.split()]
}


def locate(hometown: str) -> tuple[str, str, str]:
    """Return ``(city, state code, country)``; parts that can't be read are blank."""
    parts = [part.strip() for part in re.split(r"[,/]", hometown or "") if part.strip(" .")]
    while len(parts) > 1 and _token(parts[-1]) in USA:
        parts.pop()
    if not parts:
        return "", "", ""
    city, last = parts[0], _token(parts[-1])
    if len(parts) > 1:
        if last in _STATE_OF:
            return city, _STATE_OF[last], "United States"
        return city, "", _COUNTRY_OF.get(last, "")
    # No comma: "South Africa", "N.J.", "Palmyra Pa." or "Bloomsburg. Pa."
    if last in _COUNTRY_OF:
        return "", "", _COUNTRY_OF[last]
    if re.fullmatch(r"([A-Z]\.? ?){2}", city):
        return "", _STATE_OF.get(last, ""), "United States" if last in _STATE_OF else ""
    match = re.fullmatch(r"(.+?)[. ]\s*((?:[A-Z]\.\s?){2}|[A-Z]{2}|[A-Z][a-z]+\.)", city)
    if match and _token(match[2]) in _STATE_OF:
        return match[1].strip(" ."), _STATE_OF[_token(match[2])], "United States"
    return city, "", ""
