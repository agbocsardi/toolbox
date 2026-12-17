"""DB IRIS (iris.noncd.db.de) official German & border station real-time adapter.

Provides authoritative live times (ct), platform changes (cp), cancellations (cs="c"),
and delay reason codes for all DB and private regional rail operators (e.g., eurobahn,
National Express, Arverio, DB Regio, DB Fernverkehr) at German and border EVA stations.
"""

from __future__ import annotations

import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from typing import Any

from .models import TZ, UA, clean_station_name, delay_minutes

IRIS_BASE = "https://iris.noncd.db.de/iris-tts/timetable"

# Common official DB IRIS/RIS delay reason codes (t="d", c="...")
IRIS_DELAY_CODES: dict[str, str] = {
    "2": "Police operation",
    "3": "Fire brigade operation",
    "5": "Medical emergency on train",
    "6": "Emergency brake pulled",
    "7": "Persons on track",
    "19": "Signal failure",
    "20": "Point/switch failure",
    "22": "Track defect",
    "24": "Overhead line fault",
    "28": "Staff shortage",
    "31": "Construction work",
    "33": "Short-notice track closure",
    "36": "Technical fault on train",
    "38": "Technical fault on another train",
    "40": "Waiting for connecting passengers",
    "42": "High passenger volume",
    "45": "Overtaking by another train",
    "47": "Delayed turnaround",
    "48": "Delay from previous journey",
    "55": "Technical inspection on train",
    "64": "Switch failure",
    "70": "No further details",
    "73": "Weather-related disruption",
    "80": "Different rolling stock",
    "82": "Additional stop",
    "85": "Border control",
    "88": "Quality defect",
    "89": "Signal box fault",
    "90": "Operational delay",
    "91": "Delay from abroad",
}

_PLAN_CACHE: dict[tuple[str, str, str], ET.Element | None] = {}
_FCHG_CACHE: dict[str, dict[str, ET.Element] | None] = {}


def clear_cache() -> None:
    _PLAN_CACHE.clear()
    _FCHG_CACHE.clear()


def parse_iris_dt(val: str | None) -> datetime | None:
    """Parse DB IRIS YYMMDDHHMM timestamp (Europe/Berlin / CET-CEST)."""
    if not val or len(val) != 10 or not val.isdigit():
        return None
    return datetime.strptime(val, "%y%m%d%H%M").replace(tzinfo=TZ)


def _fetch_xml(url: str, timeout: int = 10) -> ET.Element | None:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
        if not raw:
            return None
        return ET.fromstring(raw)
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, ET.ParseError):
        return None


def _get_plan(eva: str, yymmdd: str, hh: str) -> ET.Element | None:
    key = (eva, yymmdd, hh)
    if key not in _PLAN_CACHE:
        _PLAN_CACHE[key] = _fetch_xml(f"{IRIS_BASE}/plan/{eva}/{yymmdd}/{hh}")
    return _PLAN_CACHE[key]


def _get_fchg(eva: str) -> dict[str, ET.Element] | None:
    if eva not in _FCHG_CACHE:
        root = _fetch_xml(f"{IRIS_BASE}/fchg/{eva}")
        if root is None:
            _FCHG_CACHE[eva] = None
        else:
            _FCHG_CACHE[eva] = {s.attrib["id"]: s for s in root.findall("s") if "id" in s.attrib}
    return _FCHG_CACHE[eva]


def _extract_reasons(elem: ET.Element | None) -> list[str]:
    if elem is None:
        return []
    reasons: list[str] = []
    seen: set[str] = set()
    for m in elem.findall("m"):
        if m.attrib.get("t") not in ("d", "q", "f"):
            continue
        code = m.attrib.get("c", "")
        if not code or code in seen:
            continue
        seen.add(code)
        label = IRIS_DELAY_CODES.get(code)
        if label:
            reasons.append(f"{label} (IRIS #{code})")
    return reasons


def parse_stop_rt_from_xml(
    plan_roots: list[ET.Element],
    fchg_map: dict[str, ET.Element],
    sched_dt: datetime,
    train_name: str,
    is_arrival: bool = False,
) -> dict[str, Any] | None:
    """Match a train stop in parsed IRIS plan/fchg XML.

    Returns live RT data ONLY when fchg contains an explicit live forecast (`ct`),
    cancellation (`cs="c"`), or platform change (`cp`). Never fabricates `+0m`
    when no `ct` exists in `fchg`.
    """
    tag = "ar" if is_arrival else "dp"
    digits = re.findall(r"\d+", train_name)
    # Prefer the longest numeric token (e.g., "RE10 (10001)" -> "10001", "ICE 121" -> "121")
    want_nums = sorted(digits, key=len, reverse=True)
    primary_num = want_nums[0] if want_nums else ""
    want_line = re.sub(r"\s+", "", train_name.upper())

    best: tuple[int, dict[str, Any]] | None = None
    for root in plan_roots:
        for s in root.findall("s"):
            tl = s.find("tl")
            if tl is None:
                continue
            node = s.find(tag)
            if node is None:
                continue
            pt = parse_iris_dt(node.attrib.get("pt"))
            if pt is None:
                continue
            if abs((pt - sched_dt).total_seconds()) > 120:
                continue

            num = tl.attrib.get("n", "").strip()
            cat = tl.attrib.get("c", "").strip()
            line = node.attrib.get("l", "").strip()
            line_norm = re.sub(r"\s+", "", line.upper())
            cat_num_norm = re.sub(r"\s+", "", f"{cat}{num}".upper())

            num_matched = bool(primary_num and num == primary_num)
            line_matched = bool(line_norm and (line_norm == want_line or want_line.startswith(line_norm)))
            if not num_matched and not line_matched and cat_num_norm != want_line:
                continue

            sid = s.attrib.get("id", "")
            fc = fchg_map.get(sid)
            if fc is None:
                # Present in plan, but DB IRIS has no real-time change/forecast record yet
                continue
            fc_node = fc.find(tag)
            if fc_node is None:
                continue

            ct = parse_iris_dt(fc_node.attrib.get("ct"))
            cs = fc_node.attrib.get("cs", "")
            cancelled = cs == "c"
            pp = node.attrib.get("pp")
            cp = fc_node.attrib.get("cp")
            pl = cp or pp
            pl_changed = bool(pp and cp and pp != cp)

            # Never fabricate live time if IRIS has neither ct nor cancellation
            if ct is None and not cancelled:
                continue

            reasons = _extract_reasons(fc_node) or _extract_reasons(fc)
            if "cpth" in fc_node.attrib and not cancelled:
                reasons.append("Route changed / diversion (IRIS cpth)")
            score = 3 if num_matched and ((cat and cat.upper() in train_name.upper()) or line_matched) else (2 if num_matched else 1)
            cand = {
                "rt": ct,
                "delay_min": delay_minutes(pt, ct) if ct is not None else None,
                "platform": pl,
                "platform_sched": pp,
                "platform_changed": pl_changed,
                "cancelled": cancelled,
                "reasons": reasons,
                "source": "db-iris",
            }
            if best is None or score > best[0]:
                best = (score, cand)

    return best[1] if best else None


def lookup_stop_rt(
    eva: str | None,
    sched_dt: datetime,
    train_name: str,
    is_arrival: bool = False,
) -> dict[str, Any] | None:
    """Query DB IRIS for authoritative live RT at a German or border EVA station."""
    if not eva or not str(eva).isdigit():
        return None
    eva_s = str(eva)
    # DB IRIS covers DE (80) and cross-border stations in neighboring countries
    if not eva_s.startswith(("80", "81", "84", "85", "87", "88", "54", "51", "86")):
        return None

    # Fetch plan for sched_dt's hour (plus adjacent hour if near boundary)
    hours_to_check = [sched_dt]
    if sched_dt.minute <= 2:
        hours_to_check.append(sched_dt - timedelta(hours=1))
    elif sched_dt.minute >= 58:
        hours_to_check.append(sched_dt + timedelta(hours=1))

    plan_roots: list[ET.Element] = []
    for dt in hours_to_check:
        root = _get_plan(eva_s, dt.strftime("%y%m%d"), dt.strftime("%H"))
        if root is not None:
            plan_roots.append(root)
    if not plan_roots:
        return None

    fchg_map = _get_fchg(eva_s)
    if not fchg_map:
        return None

    return parse_stop_rt_from_xml(plan_roots, fchg_map, sched_dt, train_name, is_arrival=is_arrival)


def board(
    eva: str,
    station_name: str,
    board_type: str,
    when: datetime,
    limit: int = 12,
    long_distance: bool = False,
) -> dict[str, Any]:
    """Live station board directly from DB IRIS (plan + fchg)."""
    tag = "ar" if board_type == "arr" else "dp"
    # Load current hour and next hour to fill `limit` cleanly
    plan_roots = []
    for offset_h in (0, 1):
        dt = when + timedelta(hours=offset_h)
        r = _get_plan(eva, dt.strftime("%y%m%d"), dt.strftime("%H"))
        if r is not None:
            plan_roots.append(r)
    if not plan_roots:
        raise RuntimeError(f"DB IRIS: no timetable available for EVA {eva}")
    fchg_map = _get_fchg(eva) or {}

    long_cats = {"ICE", "IC", "EC", "ECE", "RJ", "RJX", "NJ", "EN", "TGV", "FLX", "EST"}
    rows: list[tuple[datetime, dict[str, Any]]] = []
    seen_ids: set[str] = set()
    for root in plan_roots:
        for s in root.findall("s"):
            sid = s.attrib.get("id", "")
            if sid in seen_ids:
                continue
            tl = s.find("tl")
            node = s.find(tag)
            if tl is None or node is None:
                continue
            cat = tl.attrib.get("c", "").strip()
            num = tl.attrib.get("n", "").strip()
            if long_distance and cat.upper() not in long_cats:
                continue
            pt = parse_iris_dt(node.attrib.get("pt"))
            if pt is None:
                continue

            fc = fchg_map.get(sid)
            fc_node = fc.find(tag) if fc is not None else None
            ct = parse_iris_dt(fc_node.attrib.get("ct")) if fc_node is not None else None
            eff = ct or pt
            if eff < when - timedelta(minutes=5):
                continue

            seen_ids.add(sid)
            cs = fc_node.attrib.get("cs", "") if fc_node is not None else ""
            pp = node.attrib.get("pp")
            cp = fc_node.attrib.get("cp") if fc_node is not None else None
            line = node.attrib.get("l", "").strip()
            train_lbl = f"{line} ({num})" if (line and line != f"{cat} {num}" and num not in line) else f"{cat} {num}".strip()
            ppth = (node.attrib.get("ppth") or "").split("|")
            direction = ppth[0] if (board_type == "arr" and ppth) else (ppth[-1] if ppth else "")
            reasons = _extract_reasons(fc_node) or _extract_reasons(fc)
            rows.append((eff, {
                "train": train_lbl,
                "direction": clean_station_name(direction),
                "sched": pt.isoformat(),
                "rt": ct.isoformat() if ct else None,
                "delay_min": delay_minutes(pt, ct) if ct else None,
                "platform": cp or pp,
                "platform_sched": pp,
                "platform_changed": bool(pp and cp and pp != cp),
                "cancelled": cs == "c",
                "alerts": [{"kind": "IRIS", "head": "Delay", "text": r} for r in reasons],
            }))

    rows.sort(key=lambda x: x[0])
    return {
        "engine": "db-iris",
        "station": station_name,
        "extId": eva,
        "type": board_type,
        "note": None,
        "entries": [r for _, r in rows[:limit]],
    }
