"""Country adapter registry for European live disruptions & national station boards."""

from __future__ import annotations

import asyncio
import concurrent.futures
import gzip
import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable

from .hafas import oebb_call
from .models import APP_UA, TZ, UA, clean_station_name, delay_minutes, now_local, strip_html


@dataclass(frozen=True)
class CountryAdapter:
    code: str
    provider: str
    description: str
    disruptions: Callable[[int, bool], list[dict[str, Any]]] | None = None
    board: Callable[[str, str, datetime, int, bool], dict[str, Any]] | None = None


# ---------------------------------------------------------------------------
# NL — Rijdende Treinen (NS disruptions & engineering works)
# ---------------------------------------------------------------------------

def fetch_nl_disruptions(hours: int = 24, include_works: bool = False) -> list[dict[str, Any]]:
    del hours
    items: list[dict[str, Any]] = []
    paths = [("/en/disruptions", "disruption")]
    if include_works:
        paths.append(("/en/engineering-works", "engineering-work"))

    for path, kind in paths:
        url = "https://www.rijdendetreinen.nl" + path
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        raw = urllib.request.urlopen(req, timeout=12).read().decode("utf-8", "replace")
        m = re.search(r"<main[^>]*>(.*?)</main>", raw, re.S)
        chunk = m.group(1) if m else raw
        pattern = r'<a[^>]+href="(/en/(?:disruptions|engineering-works)/(\d+)[^"]*)"[^>]*>(.*?)</a>'
        for href, item_id, inner in re.findall(pattern, chunk, re.S):
            text = strip_html(inner)
            if not text:
                continue
            items.append({
                "source": "NL:NS",
                "country": "NL",
                "id": f"nl-{kind}-{item_id}",
                "kind": kind,
                "severity": "CRIT" if kind == "disruption" else "INFO",
                "title": text[:120],
                "text": text,
                "url": "https://www.rijdendetreinen.nl" + href,
            })
    return items


# ---------------------------------------------------------------------------
# DE — DB InfraGO (strecken-info.de WS handshake + stoerungen / baustellen)
# ---------------------------------------------------------------------------

async def _strecken_handshake() -> int:
    import websockets
    async with websockets.connect("wss://strecken-info.de/api/websocket", open_timeout=10) as ws:
        await ws.send(json.dumps({"type": "HANDSHAKE", "revision": None}))
        msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=10))
        return int(msg["revision"])


def fetch_de_disruptions(hours: int = 24, include_works: bool = False) -> list[dict[str, Any]]:
    rev = asyncio.run(_strecken_handshake())
    base_filter = {
        "baustellenAktiv": True,
        "baustellenNurTotalsperrung": not include_works,
        "streckenruhenAktiv": False,
        "stoerungenAktiv": True,
        "wirkungsdauer": 0,
        "zeitraum": {"type": "ROLLIEREND", "stunden": hours},
        "regionalbereiche": ["MITTE", "NORD", "OST", "SUED", "SUEDOST", "SUEDWEST", "WEST"],
        "streckennummern": [],
        "betriebsstellen": [],
    }
    items: list[dict[str, Any]] = []

    def post_si(ep: str) -> list[dict]:
        req = urllib.request.Request(
            f"https://strecken-info.de/api/{ep}",
            data=json.dumps({"revision": rev, "filter": base_filter}).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": UA},
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))

    for st in post_si("stoerungen"):
        impacts = st.get("wirkungenMitVerkehrsarten", [])
        affects_spfv = any("SPFV" in w.get("verkehrsarten", []) for w in impacts)
        gleis = st.get("gleisEinschraenkung", "")
        if not affects_spfv and gleis != "SCHWER":
            continue
        segs = []
        for ab in st.get("abschnitte", [])[:3]:
            v = (ab.get("von") or {}).get("langname", "")
            b = (ab.get("bis") or {}).get("langname", "")
            if v or b:
                segs.append(f"{v} - {b}".strip(" -"))
        if not segs:
            for bs in st.get("betriebsstellen", [])[:3]:
                if bs.get("langname"):
                    segs.append(bs["langname"])
        loc_str = "; ".join(dict.fromkeys(segs)) or "DB network"
        impact_str = ", ".join(sorted({w.get("wirkung", "") for w in impacts if w.get("wirkung")}))
        cause = " / ".join(filter(None, [st.get("cause"), st.get("subcause")]))
        zr = st.get("zeitraum") or {}
        sev = "CRIT" if (gleis == "SCHWER" or "TOTALSPERRUNG" in impact_str or "AUSFALL" in impact_str) else "WARN"
        items.append({
            "source": "DE:DB-InfraGO",
            "country": "DE",
            "id": f"de-st-{st.get('key', '')}",
            "kind": "disruption",
            "severity": sev,
            "spfv": affects_spfv,
            "title": f"{loc_str} | {cause} ({impact_str or gleis})",
            "text": f"{loc_str} — {cause}. {strip_html(st.get('text', ''))} [{zr.get('beginn', '')} .. {zr.get('ende', '')}]".strip(),
        })

    if include_works:
        for bau in post_si("baustellen"):
            wirkung = bau.get("wirkung", "")
            von = re.sub(r"\s+", " ", (bau.get("langnameVon") or "").strip())
            bis = re.sub(r"\s+", " ", (bau.get("langnameBis") or "").strip())
            loc_str = f"{von} - {bis}" if (von and bis and von != bis) else (von or bis or "DB line")
            if any(x in loc_str.lower() for x in ("rbf", "abstellbahnhof", "gbf", "bww")):
                continue
            zr = bau.get("zeitraum") or {}
            items.append({
                "source": "DE:DB-InfraGO",
                "country": "DE",
                "id": f"de-bau-{bau.get('baustellenID', '')}",
                "kind": "closure" if wirkung == "TOTALSPERRUNG" else "engineering-work",
                "severity": "WARN" if wirkung == "TOTALSPERRUNG" else "INFO",
                "title": f"{loc_str} | {wirkung}: {bau.get('arbeiten', '')}",
                "text": f"{loc_str} — {wirkung} ({bau.get('arbeiten', '')}) [{zr.get('beginn', '')} .. {zr.get('ende', '')}]",
            })
    return items


# ---------------------------------------------------------------------------
# AT — ÖBB HAFAS HIM
# ---------------------------------------------------------------------------

def fetch_at_disruptions(hours: int = 24, include_works: bool = False) -> list[dict[str, Any]]:
    del hours, include_works
    res = oebb_call("HimSearch", {"maxNum": 80})
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for h in res.get("msgL", []):
        head = strip_html(h.get("head", ""))
        text = strip_html(h.get("text", ""))
        if not head and not text:
            continue
        dedup_key = f"{head}|{text[:140]}"
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        prio = int(h.get("prio", 0) or 0)
        sev = "CRIT" if prio >= 80 or any(w in (head + " " + text).lower() for w in ("cannot run", "suspended", "closed", "cancelled", "sperre", "unterbrechung")) else "WARN"
        short_ctx = text.split(".")[0][:110] if text else ""
        title = f"{head} — {short_ctx}" if (head and short_ctx and short_ctx.lower() not in head.lower()) else (head or text[:110])
        items.append({
            "source": "AT:OEBB",
            "country": "AT",
            "id": f"at-him-{h.get('hid', head[:24])}",
            "kind": "disruption",
            "severity": sev,
            "title": title,
            "text": f"{head}: {text} [{h.get('sDate', '')}..{h.get('eDate', '')}]".strip(),
        })
    return items


# ---------------------------------------------------------------------------
# BE — iRail (NMBS/SNCB disruptions + liveboard)
# ---------------------------------------------------------------------------

def fetch_be_disruptions(hours: int = 24, include_works: bool = False) -> list[dict[str, Any]]:
    del hours
    req = urllib.request.Request("https://api.irail.be/disturbances/?format=json&lang=en", headers={"User-Agent": APP_UA})
    data = json.loads(urllib.request.urlopen(req, timeout=12).read().decode("utf-8"))
    items: list[dict[str, Any]] = []
    for d in data.get("disturbance", []):
        dtype = d.get("type", "disturbance")
        if dtype == "planned" and not include_works:
            continue
        title = strip_html(d.get("title", ""))
        desc = strip_html(d.get("description", ""))
        sev = "INFO" if dtype == "planned" else ("WARN" if "restored" in title.lower() else "CRIT")
        items.append({
            "source": "BE:iRail",
            "country": "BE",
            "id": f"be-irail-{d.get('id', title[:20])}",
            "kind": "engineering-work" if dtype == "planned" else "disruption",
            "severity": sev,
            "title": title[:120],
            "text": f"{title}: {desc}".strip(": "),
            "url": d.get("link", ""),
        })
    return items


def fetch_be_board(station: str, board_type: str, when: datetime, limit: int = 12, long_distance: bool = False) -> dict[str, Any]:
    params = urllib.parse.urlencode({
        "station": station,
        "date": when.strftime("%d%m%y"),
        "time": when.strftime("%H%M"),
        "arrdep": "arrival" if board_type == "arr" else "departure",
        "format": "json",
        "lang": "en",
    })
    req = urllib.request.Request(f"https://api.irail.be/liveboard/?{params}", headers={"User-Agent": APP_UA})
    data = json.loads(urllib.request.urlopen(req, timeout=12).read().decode("utf-8"))
    key = "arrivals" if board_type == "arr" else "departures"
    sub = "arrival" if board_type == "arr" else "departure"
    raw_list = data.get(key, {}).get(sub, [])
    rows = []
    for item in raw_list:
        veh = str(item.get("vehicleinfo", {}).get("shortname") or item.get("vehicle", "")).replace("BE.NMBS.", "")
        if long_distance and not any(veh.upper().startswith(p) for p in ("IC", "EC", "ECD", "EST", "EUR", "TGV", "ICE", "THA", "INT", "GV", "ES", "NJ", "EN", "FLX", "WB", "RGJ")):
            continue
        ts = datetime.fromtimestamp(int(item["time"]), tz=TZ) if item.get("time") else None
        delay_s = int(item.get("delay", 0) or 0)
        delay_m = delay_s // 60
        tr = datetime.fromtimestamp(int(item["time"]) + delay_s, tz=TZ) if ts else None
        pl = item.get("platform")
        pl_chg = not bool(int(item.get("platforminfo", {}).get("normal", 1)))
        rows.append({
            "train": veh,
            "direction": item.get("station", ""),
            "sched": ts.isoformat() if ts else None,
            "rt": tr.isoformat() if tr else None,
            "delay_min": delay_m,
            "platform": pl,
            "platform_sched": pl,
            "platform_changed": pl_chg,
            "cancelled": bool(int(item.get("canceled", 0) or 0)),
            "alerts": [],
        })
        if len(rows) >= limit:
            break
    return {
        "engine": "irail",
        "station": data.get("station", station),
        "extId": data.get("stationinfo", {}).get("id", ""),
        "type": board_type,
        "note": None,
        "entries": rows,
    }


# ---------------------------------------------------------------------------
# CH — Swiss OpenData (transport.opendata.ch liveboard)
# ---------------------------------------------------------------------------

def fetch_ch_board(station: str, board_type: str, when: datetime, limit: int = 12, long_distance: bool = False) -> dict[str, Any]:
    params = urllib.parse.urlencode({
        "station": station,
        "datetime": when.strftime("%Y-%m-%d %H:%M"),
        "type": "arrival" if board_type == "arr" else "departure",
        "limit": limit * 2 if long_distance else limit,
    })
    req = urllib.request.Request(f"https://transport.opendata.ch/v1/stationboard?{params}", headers={"User-Agent": APP_UA})
    data = json.loads(urllib.request.urlopen(req, timeout=12).read().decode("utf-8"))
    rows = []
    for item in data.get("stationboard", []):
        cat = str(item.get("category", "")).strip()
        num = str(item.get("number", "")).strip()
        if long_distance and cat.upper() not in ("IC", "IR", "EC", "ICE", "TGV", "RJX", "NJ", "PE"):
            continue
        stop = item.get("stop") or {}
        prog = stop.get("prognosis") or {}
        t_raw = stop.get("arrival") if board_type == "arr" else stop.get("departure")
        rt_raw = prog.get("arrival") if board_type == "arr" else prog.get("departure")
        ts = datetime.fromisoformat(t_raw) if t_raw else None
        tr = datetime.fromisoformat(rt_raw) if rt_raw else None
        # Only report delay_min when Swiss OpenData actually supplies a live prognosis timestamp
        delay_m = delay_minutes(ts, tr) if (ts and tr) else None
        pl_s = stop.get("platform")
        pl_r = prog.get("platform") or pl_s
        rows.append({
            "train": f"{cat} {num}".strip(),
            "direction": item.get("to", ""),
            "sched": ts.isoformat() if ts else None,
            "rt": tr.isoformat() if tr else None,
            "delay_min": delay_m,
            "platform": pl_r,
            "platform_sched": pl_s,
            "platform_changed": bool(pl_s and pl_r and pl_s != pl_r),
            "cancelled": False,
            "alerts": [],
        })
        if len(rows) >= limit:
            break
    st_obj = data.get("station") or {}
    return {
        "engine": "opendata-ch",
        "station": st_obj.get("name", station),
        "extId": str(st_obj.get("id", "")),
        "type": board_type,
        "note": None,
        "entries": rows,
    }


# ---------------------------------------------------------------------------
# HU — MÁVinform RSS
# ---------------------------------------------------------------------------

def fetch_hu_disruptions(hours: int = 24, include_works: bool = False) -> list[dict[str, Any]]:
    del hours, include_works
    req = urllib.request.Request("https://www.mavcsoport.hu/mavinform/rss.xml", headers={"User-Agent": UA})
    raw = urllib.request.urlopen(req, timeout=12).read()
    root = ET.fromstring(raw)
    items: list[dict[str, Any]] = []
    for idx, elem in enumerate(root.findall(".//item")):
        title = strip_html(elem.findtext("title") or "")
        desc = strip_html(elem.findtext("description") or "")
        link = (elem.findtext("link") or "").strip()
        guid = (elem.findtext("guid") or str(idx)).strip()
        if not title:
            continue
        low = (title + " " + desc).lower()
        sev = "CRIT" if any(w in low for w in ("nem közleked", "pótlóbusz", "baleset", "felsővezeték", "szünetel", "kimarad")) else "WARN"
        items.append({
            "source": "HU:MAVinform",
            "country": "HU",
            "id": f"hu-mav-{guid[-24:]}",
            "kind": "disruption",
            "severity": sev,
            "title": title[:120],
            "text": f"{title}: {desc}".strip(": "),
            "url": link,
        })
    return items


# ---------------------------------------------------------------------------
# NO — Entur SIRI-SX situations (Vy / SJ Norge / Go-Ahead)
# ---------------------------------------------------------------------------

def fetch_no_disruptions(hours: int = 24, include_works: bool = False) -> list[dict[str, Any]]:
    del hours, include_works
    query = '{ situations(codespaces: ["VYG", "SJN", "GJB"]) { id summary { value language } description { value language } severity } }'
    req = urllib.request.Request(
        "https://api.entur.io/journey-planner/v3/graphql",
        data=json.dumps({"query": query}).encode("utf-8"),
        headers={"Content-Type": "application/json", "ET-Client-Name": "rail-monitor-cli", "User-Agent": APP_UA},
    )
    data = json.loads(urllib.request.urlopen(req, timeout=12).read().decode("utf-8"))
    items: list[dict[str, Any]] = []
    for s in data.get("data", {}).get("situations", []):
        def pick_lang(arr: list[dict] | None) -> str:
            if not arr:
                return ""
            for x in arr:
                if x.get("language") == "en":
                    return strip_html(x.get("value", ""))
            return strip_html(arr[0].get("value", ""))

        title = pick_lang(s.get("summary"))
        desc = pick_lang(s.get("description"))
        if not title and not desc:
            continue
        raw_sev = str(s.get("severity", "normal")).lower()
        sev = "CRIT" if raw_sev in ("severe", "verysevere") else "WARN"
        items.append({
            "source": "NO:Entur",
            "country": "NO",
            "id": f"no-entur-{str(s.get('id', ''))[-24:]}",
            "kind": "disruption",
            "severity": sev,
            "title": (title or desc)[:120],
            "text": f"{title}: {desc}".strip(": ") if title != desc else title,
        })
    return items


# ---------------------------------------------------------------------------
# ES — Renfe GTFS-RT Alerts JSON
# ---------------------------------------------------------------------------

def fetch_es_disruptions(hours: int = 24, include_works: bool = False) -> list[dict[str, Any]]:
    del hours
    req = urllib.request.Request("https://gtfsrt.renfe.com/alerts.json", headers={"User-Agent": UA})
    data = json.loads(urllib.request.urlopen(req, timeout=12).read().decode("utf-8"))
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for ent in data.get("entity", []):
        al = ent.get("alert") or {}
        trans = (al.get("descriptionText") or {}).get("translation") or []
        txt = strip_html(trans[0].get("text", "")) if trans else ""
        if not txt or txt in seen:
            continue
        # Skip elevator/escalator/accessibility notices unless --include-works
        low = txt.lower()
        if not include_works and any(w in low for w in ("ascensor", "escalera", "aparcamiento", "taquilla")):
            continue
        seen.add(txt)
        sev = "CRIT" if any(w in low for w in ("interrump", "suprim", "suspend", "corte", "avería", "retraso")) else "WARN"
        items.append({
            "source": "ES:Renfe",
            "country": "ES",
            "id": f"es-renfe-{ent.get('id', '')}",
            "kind": "disruption",
            "severity": sev,
            "title": txt[:120],
            "text": txt,
        })
    return items


# ---------------------------------------------------------------------------
# IT — ViaggiaTreno (Trenitalia Infomobilità news)
# ---------------------------------------------------------------------------

def fetch_it_disruptions(hours: int = 24, include_works: bool = False) -> list[dict[str, Any]]:
    del hours, include_works
    req = urllib.request.Request(
        "http://www.viaggiatreno.it/infomobilita/resteasy/viaggiatreno/news/0/en",
        headers={"User-Agent": UA},
    )
    data = json.loads(urllib.request.urlopen(req, timeout=12).read().decode("utf-8"))
    items: list[dict[str, Any]] = []
    for n in data if isinstance(data, list) else []:
        title = strip_html(str(n.get("titolo", "")))
        text = strip_html(str(n.get("testo", "")))
        if not title and not text:
            continue
        sev = "CRIT" if n.get("primoPiano") else "WARN"
        items.append({
            "source": "IT:Trenitalia",
            "country": "IT",
            "id": f"it-vt-{n.get('id', title[:20])}",
            "kind": "disruption",
            "severity": sev,
            "title": (title or text)[:120],
            "text": f"{title}: {text}".strip(": "),
        })
    return items


# ---------------------------------------------------------------------------
# FR — SNCF Voyageurs SIRI-SX Lite (via transport.data.gouv.fr NAP)
# ---------------------------------------------------------------------------

def fetch_fr_disruptions(hours: int = 24, include_works: bool = False) -> list[dict[str, Any]]:
    req = urllib.request.Request(
        "https://proxy.transport.data.gouv.fr/resource/sncf-siri-lite-situation-exchange",
        headers={"User-Agent": APP_UA, "Accept-Encoding": "gzip"},
    )
    with urllib.request.urlopen(req, timeout=18) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding", "").lower() == "gzip":
            raw = gzip.decompress(raw)

    root = ET.fromstring(raw)
    ns = {"s": "http://www.siri.org.uk/siri"}
    xml_lang = "{http://www.w3.org/XML/1998/namespace}lang"
    now = now_local()
    horizon = now + timedelta(hours=hours)

    def pick_lang(el: ET.Element, tag: str) -> str:
        by_lang: dict[str, str] = {}
        for node in el.findall(f"s:{tag}", ns):
            val = strip_html(node.text or "")
            if val:
                by_lang[node.attrib.get(xml_lang, "").lower()] = val
        return by_lang.get("en") or by_lang.get("fr") or next(iter(by_lang.values()), "")

    def parse_iso(val: str | None) -> datetime | None:
        if not val:
            return None
        try:
            return datetime.fromisoformat(val.replace("Z", "+00:00")).astimezone(TZ)
        except ValueError:
            return None

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for el in root.findall(".//s:PtSituationElement", ns):
        start_dt = parse_iso(el.findtext(".//s:ValidityPeriod/s:StartTime", "", ns))
        end_dt = parse_iso(el.findtext(".//s:ValidityPeriod/s:EndTime", "", ns))
        if end_dt and end_dt < now:
            continue
        if start_dt and start_dt > horizon:
            continue

        summ = pick_lang(el, "Summary").lstrip(": ").strip()
        desc = pick_lang(el, "Description").lstrip(": ").strip()
        detail = pick_lang(el, "Detail").lstrip(": ").strip()
        body = desc or detail
        if not summ and not body:
            continue
        generic_summ = summ.rstrip(":").lower() in ("more information", "plus d'information", "information")
        if generic_summ and body:
            title = body[:120]
            full_text = body
        else:
            short_ctx = body.split(".")[0][:100].strip() if body else ""
            if summ and short_ctx and short_ctx.lower() not in summ.lower():
                title = f"{summ} — {short_ctx}"[:120]
            else:
                title = (summ or body)[:120]
            full_text = f"{summ}: {body}".strip(": ") if (summ and body and body != summ) else (body or summ)
        low = full_text.lower()

        is_work = any(w in low for w in ("travaux", "engineering work", "maintenance work", "works on", "chantier"))
        if is_work and not include_works:
            continue
        if not include_works and any(w in low for w in ("affluence", "attendance", "positionnement rame", "ascenseur", "escalator", "guichet")):
            continue

        trains = sorted({(n.text or "").strip() for n in el.findall(".//s:TrainNumberRef", ns) if (n.text or "").strip()})
        train_suffix = f" [trains: {', '.join(trains[:5])}{'…' if len(trains) > 5 else ''}]" if trains else ""

        dedup_key = f"{title[:80]}|{body[:100]}"
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        if is_work:
            kind, sev = "engineering-work", "INFO"
        elif any(w in low for w in ("interromp", "supprim", "cancel", "suspend", "ne circulera pas", "will not run", "collision", "accident", "disrupted", "bloqué", "blocked")):
            kind, sev = "disruption", "CRIT"
        else:
            kind, sev = "disruption", "WARN"

        sit_id = (el.findtext("s:SituationNumber", "", ns) or title[:20]).strip()
        items.append({
            "source": "FR:SNCF",
            "country": "FR",
            "id": f"fr-sncf-{sit_id[-28:]}",
            "kind": kind,
            "severity": sev,
            "title": title,
            "text": f"{full_text}{train_suffix}",
        })
    return items


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

ADAPTERS: dict[str, CountryAdapter] = {
    "NL": CountryAdapter("NL", "NL:NS (Rijdende Treinen)", "Live NS disruptions & engineering works", disruptions=fetch_nl_disruptions),
    "DE": CountryAdapter("DE", "DE:DB-InfraGO (strecken-info.de)", "Live German track faults & closures", disruptions=fetch_de_disruptions),
    "AT": CountryAdapter("AT", "AT:ÖBB (HAFAS HIM)", "Live Austrian & cross-border HIM alerts", disruptions=fetch_at_disruptions),
    "BE": CountryAdapter("BE", "BE:iRail (NMBS/SNCB)", "Live Belgian disruptions & station boards", disruptions=fetch_be_disruptions, board=fetch_be_board),
    "FR": CountryAdapter("FR", "FR:SNCF (transport.data.gouv.fr)", "Live French TGV/IC/TER SIRI-SX disruptions", disruptions=fetch_fr_disruptions),
    "CH": CountryAdapter("CH", "CH:OpenData (transport.opendata.ch)", "Live Swiss SBB station boards", board=fetch_ch_board),
    "HU": CountryAdapter("HU", "HU:MÁVinform (RSS)", "Live Hungarian MÁV disruption alerts", disruptions=fetch_hu_disruptions),
    "NO": CountryAdapter("NO", "NO:Entur (SIRI-SX)", "Live Norwegian rail situations (Vy/SJ/Go-Ahead)", disruptions=fetch_no_disruptions),
    "ES": CountryAdapter("ES", "ES:Renfe (GTFS-RT)", "Live Spanish rail service alerts", disruptions=fetch_es_disruptions),
    "IT": CountryAdapter("IT", "IT:Trenitalia (ViaggiaTreno)", "Live Italian infomobilità news", disruptions=fetch_it_disruptions),
}


def lookup_stop_rt(
    country: str | None,
    station: str,
    sched_dt: datetime,
    train_name: str,
    is_arrival: bool = False,
) -> dict[str, Any] | None:
    """Query a national liveboard adapter (BE iRail, CH OpenData) for stop-level RT."""
    if not country:
        return None
    cc = country.upper()
    adapter = ADAPTERS.get(cc)
    if adapter is None or adapter.board is None:
        return None

    # iRail emits delay=0 even far ahead; restrict BE stop RT lookup to active ±2h window
    if cc == "BE":
        delta_s = (sched_dt - now_local()).total_seconds()
        if delta_s > 2 * 3600 or delta_s < -3600:
            return None

    btype = "arr" if is_arrival else "dep"
    board_data = adapter.board(station, btype, sched_dt, 20, False)
    want_nums = sorted(re.findall(r"\d+", train_name), key=len, reverse=True)
    want_up = re.sub(r"\s+", "", train_name.upper())

    for entry in board_data.get("entries", []):
        if not entry.get("sched"):
            continue
        ts = datetime.fromisoformat(entry["sched"])
        if abs((ts - sched_dt).total_seconds()) > 120:
            continue
        tr = datetime.fromisoformat(entry["rt"]) if entry.get("rt") else None
        cancelled = bool(entry.get("cancelled"))
        if tr is None and not cancelled:
            continue

        cand_up = re.sub(r"\s+", "", str(entry.get("train", "")).upper())
        if want_nums and any(n in cand_up for n in want_nums if len(n) >= 2):
            matched = True
        else:
            matched = cand_up == want_up
        if not matched:
            continue

        return {
            "rt": tr,
            "delay_min": entry.get("delay_min"),
            "platform": entry.get("platform"),
            "platform_sched": entry.get("platform_sched"),
            "platform_changed": bool(entry.get("platform_changed")),
            "cancelled": cancelled,
            "source": board_data.get("engine", cc.lower()),
            "reasons": [],
        }
    return None


def disruption_countries() -> list[str]:
    return [c for c, a in ADAPTERS.items() if a.disruptions is not None]


def gather_disruptions(
    countries: set[str],
    hours: int = 24,
    include_works: bool = False,
    keywords: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    items: list[dict[str, Any]] = []
    errors: list[str] = []

    target = [c.upper() for c in countries if c.upper() in ADAPTERS and ADAPTERS[c.upper()].disruptions]
    if not target:
        return items, errors

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(target))) as ex:
        futs = {c: ex.submit(ADAPTERS[c].disruptions, hours, include_works) for c in target}  # type: ignore[misc]
        for code, fut in futs.items():
            try:
                items.extend(fut.result())
            except Exception as e:
                errors.append(f"{code}: {e}")

    if keywords:
        kws = [k.lower() for k in keywords if k]
        items = [it for it in items if any(k in (it["title"] + " " + it["text"]).lower() for k in kws)]

    sev_rank = {"CRIT": 0, "WARN": 1, "INFO": 2}
    items.sort(key=lambda x: (sev_rank.get(x.get("severity", "INFO"), 9), x["source"], x["title"]))
    return items, errors
