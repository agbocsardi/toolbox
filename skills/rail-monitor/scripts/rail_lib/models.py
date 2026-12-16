"""Shared constants, time/formatting helpers, station aliases, and EVA country mapping."""

from __future__ import annotations

import html
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Vienna")  # CET/CEST — covers most of continental Europe
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
APP_UA = "rail-monitor/0.2"

# UIC / EVA 2-digit station prefix -> ISO 3166-1 alpha-2 country code
EVA_COUNTRY: dict[str, str] = {
    "51": "PL",
    "54": "CZ",
    "55": "HU",
    "56": "SK",
    "70": "GB",
    "71": "ES",
    "74": "SE",
    "76": "NO",
    "78": "HR",
    "79": "SI",
    "80": "DE",
    "81": "AT",
    "82": "LU",
    "83": "IT",
    "84": "NL",
    "85": "CH",
    "86": "DK",
    "87": "FR",
    "88": "BE",
    "94": "PT",
}

# Major European rail hubs (avoids U-Bahn/tram/bus mismatches in HAFAS LocMatch)
KNOWN_STATIONS: dict[str, tuple[str, str]] = {
    # NL
    "amsterdam": ("8400058", "Amsterdam Centraal"),
    "amsterdam centraal": ("8400058", "Amsterdam Centraal"),
    "amsterdam cs": ("8400058", "Amsterdam Centraal"),
    "schiphol": ("8400561", "Schiphol Airport"),
    "schiphol airport": ("8400561", "Schiphol Airport"),
    "utrecht": ("8400621", "Utrecht Centraal"),
    "utrecht centraal": ("8400621", "Utrecht Centraal"),
    "arnhem": ("8400071", "Arnhem Centraal"),
    "arnhem centraal": ("8400071", "Arnhem Centraal"),
    "rotterdam": ("8400530", "Rotterdam Centraal"),
    "rotterdam centraal": ("8400530", "Rotterdam Centraal"),
    "den haag": ("8400282", "Den Haag Centraal"),
    "den haag hs": ("8400280", "Den Haag HS"),
    "haarlem": ("8400285", "Haarlem"),
    "amersfoort": ("8400055", "Amersfoort Centraal"),
    "amersfoort centraal": ("8400055", "Amersfoort Centraal"),
    "deventer": ("8400173", "Deventer"),
    "hengelo": ("8400316", "Hengelo"),
    "roosendaal": ("8400526", "Roosendaal"),
    "eindhoven": ("8400206", "Eindhoven Centraal"),
    "venlo": ("8400644", "Venlo"),
    # DE
    "oberhausen": ("8000286", "Oberhausen Hbf"),
    "oberhausen hbf": ("8000286", "Oberhausen Hbf"),
    "duisburg": ("8000086", "Duisburg Hbf"),
    "duisburg hbf": ("8000086", "Duisburg Hbf"),
    "essen": ("8000098", "Essen Hbf"),
    "essen hbf": ("8000098", "Essen Hbf"),
    "hamm": ("8000149", "Hamm(Westf)Hbf"),
    "dusseldorf": ("8000085", "Düsseldorf Hbf"),
    "düsseldorf": ("8000085", "Düsseldorf Hbf"),
    "düsseldorf hbf": ("8000085", "Düsseldorf Hbf"),
    "koln": ("8000207", "Köln Hbf"),
    "koeln": ("8000207", "Köln Hbf"),
    "köln": ("8000207", "Köln Hbf"),
    "köln hbf": ("8000207", "Köln Hbf"),
    "cologne": ("8000207", "Köln Hbf"),
    "frankfurt": ("8000105", "Frankfurt(Main)Hbf"),
    "frankfurt hbf": ("8000105", "Frankfurt(Main)Hbf"),
    "frankfurt(main)hbf": ("8000105", "Frankfurt(Main)Hbf"),
    "frankfurt flughafen": ("8070003", "Frankfurt(M) Flughafen Fernbf"),
    "wurzburg": ("8000260", "Würzburg Hbf"),
    "würzburg": ("8000260", "Würzburg Hbf"),
    "würzburg hbf": ("8000260", "Würzburg Hbf"),
    "nurnberg": ("8000284", "Nürnberg Hbf"),
    "nürnberg": ("8000284", "Nürnberg Hbf"),
    "nürnberg hbf": ("8000284", "Nürnberg Hbf"),
    "nuremberg": ("8000284", "Nürnberg Hbf"),
    "regensburg": ("8000309", "Regensburg Hbf"),
    "passau": ("8000298", "Passau Hbf"),
    "passau hbf": ("8000298", "Passau Hbf"),
    "munchen": ("8000261", "München Hbf"),
    "münchen": ("8000261", "München Hbf"),
    "münchen hbf": ("8000261", "München Hbf"),
    "munich": ("8000261", "München Hbf"),
    "mannheim": ("8000244", "Mannheim Hbf"),
    "stuttgart": ("8000096", "Stuttgart Hbf"),
    "hannover": ("8000152", "Hannover Hbf"),
    "bad bentheim": ("8000879", "Bad Bentheim"),
    "osnabruck": ("8000294", "Osnabrück Hbf"),
    "osnabrück": ("8000294", "Osnabrück Hbf"),
    "osnabrück hbf": ("8000294", "Osnabrück Hbf"),
    "braunschweig": ("8000049", "Braunschweig Hbf"),
    "braunschweig hbf": ("8000049", "Braunschweig Hbf"),
    "magdeburg": ("8010224", "Magdeburg Hbf"),
    "magdeburg hbf": ("8010224", "Magdeburg Hbf"),
    "berlin": ("8096101", "Berlin Hbf"),
    "berlin hbf": ("8096101", "Berlin Hbf"),
    "berlin-spandau": ("8010404", "Berlin-Spandau"),
    "berlin spandau": ("8010404", "Berlin-Spandau"),
    "hamburg": ("8002549", "Hamburg Hbf"),
    "hamburg hbf": ("8002549", "Hamburg Hbf"),
    # AT
    "salzburg": ("8100002", "Salzburg Hbf"),
    "salzburg hbf": ("8100002", "Salzburg Hbf"),
    "linz": ("8100013", "Linz Hbf"),
    "linz hbf": ("8100013", "Linz Hbf"),
    "st. polten": ("8100008", "St. Pölten Hbf"),
    "st. pölten": ("8100008", "St. Pölten Hbf"),
    "wien": ("8103000", "Wien Hbf"),
    "wien hbf": ("8103000", "Wien Hbf"),
    "vienna": ("8103000", "Wien Hbf"),
    "wien meidling": ("8100514", "Wien Meidling"),
    "wien westbahnhof": ("8100003", "Wien Westbahnhof"),
    "innsbruck": ("8100108", "Innsbruck Hbf"),
    "graz": ("8100173", "Graz Hbf"),
    # BE
    "brussels": ("8800004", "Bruxelles Midi"),
    "bruxelles": ("8800004", "Bruxelles Midi"),
    "bruxelles midi": ("8800004", "Bruxelles Midi"),
    "brussels midi": ("8800004", "Bruxelles Midi"),
    "brussel zuid": ("8800004", "Bruxelles Midi"),
    "antwerp": ("8800007", "Antwerpen Centraal"),
    "antwerpen": ("8800007", "Antwerpen Centraal"),
    "antwerpen centraal": ("8800007", "Antwerpen Centraal"),
    "gent": ("8800031", "Gent St Pieters"),
    "gent-sint-pieters": ("8800031", "Gent St Pieters"),
    "gent st pieters": ("8800031", "Gent St Pieters"),
    # CH
    "zurich": ("8503000", "Zürich HB"),
    "zürich": ("8503000", "Zürich HB"),
    "zürich hb": ("8503000", "Zürich HB"),
    "basel": ("8500010", "Basel SBB"),
    "basel sbb": ("8500010", "Basel SBB"),
    "bern": ("8507000", "Bern"),
    "geneva": ("8501008", "Genève"),
    "geneve": ("8501008", "Genève"),
    # FR
    "paris": ("8700014", "Paris Nord"),
    "paris nord": ("8700014", "Paris Nord"),
    "paris est": ("8700011", "Paris Est"),
    "paris gare de lyon": ("8700012", "Paris Gare de Lyon"),
    "arras": ("8700071", "Arras(F)"),
    "amiens": ("8700001", "Amiens"),
    "strasbourg": ("8700023", "Strasbourg"),
    "lyon": ("8700152", "Lyon Part Dieu"),
    # HU / CZ / SK / IT / ES / NO / GB
    "budapest": ("5500003", "Budapest-Keleti"),
    "budapest-keleti": ("5500003", "Budapest-Keleti"),
    "gyor": ("5500080", "Győr"),
    "győr": ("5500080", "Győr"),
    "prague": ("5400014", "Praha hl.n."),
    "praha": ("5400014", "Praha hl.n."),
    "bratislava": ("5600207", "Bratislava hl.st."),
    "milan": ("8300046", "Milano Centrale"),
    "milano": ("8300046", "Milano Centrale"),
    "milano centrale": ("8300046", "Milano Centrale"),
    "rome": ("8300263", "Roma Termini"),
    "roma": ("8300263", "Roma Termini"),
    "venice": ("8300094", "Venezia Santa Lucia"),
    "london": ("7001424", "London St. Pancras"),
    "madrid": ("7100049", "Madrid Puerta de Atocha"),
    "barcelona": ("7100064", "Barcelona Sants"),
    "oslo": ("7600001", "Oslo S"),
    "copenhagen": ("8601309", "København H"),
    "stockholm": ("7400002", "Stockholm Central"),
}

# Named corridor presets (country set + corridor keywords)
CORRIDOR_PRESETS: dict[str, tuple[list[str], list[str]]] = {
    "nl-at": (
        ["NL", "DE", "AT"],
        [
            "amsterdam", "schiphol", "utrecht", "arnhem", "zevenaar", "emmerich",
            "venlo", "eindhoven", "nijmegen", "bad bentheim",
            "wesel", "oberhausen", "duisburg", "düsseldorf", "duesseldorf", "köln", "koeln",
            "deutz", "siegburg", "frankfurt", "hanau", "aschaffenburg", "mönchengladbach",
            "mannheim", "stuttgart", "würzburg", "wuerzburg", "nürnberg", "nuernberg",
            "regensburg", "passau", "ingolstadt", "augsburg", "münchen", "muenchen",
            "rosenheim", "freilassing", "salzburg", "linz", "wels", "st. pölten",
            "wien", "weststrecke", "westbahn", "nightjet", "railjet", "rjx",
        ],
    ),
    "nl-hu": (
        ["NL", "DE", "AT", "HU"],
        [
            "amsterdam", "utrecht", "arnhem", "emmerich", "venlo", "eindhoven",
            "oberhausen", "duisburg", "düsseldorf", "köln", "frankfurt", "würzburg",
            "nürnberg", "passau", "münchen", "salzburg", "linz", "st. pölten", "wien",
            "hegyeshalom", "győr", "gyor", "tatabánya", "budapest", "keleti", "kelenföld",
        ],
    ),
    "at-hu": (
        ["AT", "HU"],
        [
            "wien", "bruck", "hegyeshalom", "mosonmagyaróvár", "győr", "gyor",
            "komárom", "tatabánya", "kelenföld", "budapest", "keleti", "railjet", "rjx",
        ],
    ),
    "be-nl": (
        ["BE", "NL"],
        [
            "bruxelles", "brussel", "antwerpen", "antwerp", "breda", "rotterdam",
            "schiphol", "amsterdam", "den haag", "roosendaal", "gent", "eurostar", "eurocity", "govolta",
        ],
    ),
    "nl-berlin": (
        ["NL", "DE"],
        [
            "amsterdam", "hilversum", "baarn", "amersfoort", "apeldoorn", "deventer",
            "hengelo", "bad bentheim", "rheine", "osnabrück", "osnabrueck", "hannover",
            "braunschweig", "magdeburg", "wolfsburg", "stendal", "spandau", "berlin", "govolta",
        ],
    ),
    "nl-paris": (
        ["NL", "BE", "FR"],
        [
            "amsterdam", "haarlem", "schiphol", "den haag", "rotterdam", "lage zwaluwe",
            "breda", "roosendaal", "antwerpen", "antwerp", "gent", "bruxelles", "brussel",
            "lille", "arras", "amiens", "creil", "paris", "paris-nord", "paris nord",
            "eurostar", "govolta",
        ],
    ),
    "de-ch": (
        ["DE", "CH"],
        [
            "frankfurt", "mannheim", "karlsruhe", "offenburg", "freiburg", "basel",
            "zürich", "zurich", "bern", "stuttgart", "singen", "schaffhausen", "münchen", "lindau", "bregenz",
        ],
    ),
}


def eva_to_country(ext_id: str | None) -> str | None:
    if not ext_id or len(str(ext_id)) < 2:
        return None
    return EVA_COUNTRY.get(str(ext_id)[:2])


def now_local() -> datetime:
    return datetime.now(TZ)


def parse_user_when(val: str | None) -> datetime:
    now = now_local()
    if not val:
        return now
    val = val.strip()
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(val, fmt).replace(tzinfo=TZ)
        except ValueError:
            pass
    if re.fullmatch(r"\d{1,2}:\d{2}", val):
        h, m = map(int, val.split(":"))
        return now.replace(hour=h, minute=m, second=0, microsecond=0)
    raise ValueError(f"Cannot parse time '{val}'. Use YYYY-MM-DDTHH:MM, YYYY-MM-DD, or HH:MM.")


def parse_hafas_dt(base_date: str | None, tstr: str | None) -> datetime | None:
    if not base_date or not tstr:
        return None
    base = datetime.strptime(base_date, "%Y%m%d").replace(tzinfo=TZ)
    tstr = str(tstr)
    if len(tstr) == 8:
        day_off = int(tstr[:2])
        hh, mm, ss = int(tstr[2:4]), int(tstr[4:6]), int(tstr[6:8])
    elif len(tstr) == 6:
        day_off = 0
        hh, mm, ss = int(tstr[0:2]), int(tstr[2:4]), int(tstr[4:6])
    else:
        return None
    return base + timedelta(days=day_off, hours=hh, minutes=mm, seconds=ss)


def fmt_hm(dt: datetime | None) -> str:
    return dt.strftime("%H:%M") if dt else "--:--"


def fmt_dt_short(dt: datetime | None) -> str:
    return dt.strftime("%Y-%m-%d %H:%M") if dt else "--"


def delay_minutes(sched: datetime | None, rt: datetime | None) -> int | None:
    if not sched or not rt:
        return None
    return int(round((rt - sched).total_seconds() / 60))


def fmt_delay(d: int | None) -> str:
    if d is None:
        return ""
    if d == 0:
        return "+0m"
    return f"+{d}m" if d > 0 else f"{d}m"


def fmt_wait(mins: int | None) -> str:
    if mins is None:
        return "?"
    if mins < 0:
        return f"{mins}m"
    if mins >= 60:
        h, m = divmod(mins, 60)
        return f"{h}h{m:02d}m" if m else f"{h}h"
    return f"{mins}m"


def fmt_pl(pl: str | None, sched: str | None = None, changed: bool = False) -> str:
    if not pl:
        return ""
    if changed:
        if sched and sched != pl:
            return f"Pl {pl} (was {sched}!)"
        return f"Pl {pl} (changed!)"
    return f"Pl {pl}"


def strip_html(s: str) -> str:
    s = re.sub(r"<br\s*/?>", " ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip().lower())


def norm_train_id(s: str) -> str:
    return re.sub(r"\s+", "", s.upper())


def clean_train_name(name: str) -> str:
    s = re.sub(r"\s+", " ", name.strip())
    m = re.match(r"^(.+?)\s*\(Train-No\.\s*(\d+)\)$", s)
    if m:
        base, num = m.group(1).strip(), m.group(2)
        return base if num in base else f"{base} ({num})"
    return s


def clean_station_name(name: str) -> str:
    s = re.sub(r"\s*\(Bahnsteige [^)]+\)", "", name.strip())
    return re.sub(r"\s+", " ", s)


def platform_str(pltf_s: dict | None, pltf_r: dict | None) -> tuple[str | None, str | None, bool]:
    ps = (pltf_s or {}).get("txt") if isinstance(pltf_s, dict) else pltf_s
    pr = (pltf_r or {}).get("txt") if isinstance(pltf_r, dict) else pltf_r
    changed = bool(ps and pr and ps != pr)
    return ps, pr, changed


def match_stop(stops: list[dict], wanted: str) -> dict | None:
    w = norm_text(wanted)
    canon = KNOWN_STATIONS.get(w, (None, None))[1]
    targets = [w] + ([norm_text(canon)] if canon else [])
    for s in stops:
        sn = norm_text(s["station"])
        if any(t == sn for t in targets):
            return s
    for s in stops:
        sn = norm_text(s["station"])
        if any(t in sn or sn in t for t in targets):
            return s
    return None
