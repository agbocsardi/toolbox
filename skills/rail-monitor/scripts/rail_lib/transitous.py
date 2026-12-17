"""Pan-European Transitous (MOTIS) GTFS + GTFS-RT adapter."""

from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

from .models import APP_UA, TZ, clean_station_name, delay_minutes, norm_text

BASE_URL = "https://api.transitous.org/api/v1"
RAIL_MODES = {
    "RAIL", "HIGHSPEED_RAIL", "LONG_DISTANCE", "NIGHT_RAIL",
    "REGIONAL_FAST_RAIL", "REGIONAL_RAIL", "SUBURBAN",
}

_GEOCODE_CACHE: dict[str, dict[str, Any]] = {}


def _get(path: str, params: dict[str, Any], timeout: int = 15) -> Any:
    qs = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    url = f"{BASE_URL}/{path}?{qs}"
    req = urllib.request.Request(url, headers={"User-Agent": APP_UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _fmt_utc_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def geocode_stop(query: str) -> dict[str, Any]:
    key = norm_text(query)
    if key in _GEOCODE_CACHE:
        return _GEOCODE_CACHE[key]
    hits = _get("geocode", {"text": query, "type": "STOP"})
    if not hits:
        raise ValueError(f"Transitous: stop not found for '{query}'")
    _GEOCODE_CACHE[key] = hits[0]
    return hits[0]


def _parse_iso(val: str | None) -> datetime | None:
    if not val:
        return None
    return datetime.fromisoformat(val.replace("Z", "+00:00")).astimezone(TZ)


def _has_real_rt(item: dict[str, Any], place: dict[str, Any], is_arrival: bool) -> bool:
    if not item.get("realTime"):
        return False
    reason_key = "arrivalTimestampReason" if is_arrival else "departureTimestampReason"
    reason = place.get(reason_key)
    if reason == "NO_RT_DATA":
        return False
    # Guard against stale PROPAGATED arrivals when the trip origin itself has NO_RT_DATA
    if reason == "PROPAGATED":
        origin_reason = (item.get("tripFrom") or {}).get("departureTimestampReason")
        if origin_reason == "NO_RT_DATA":
            return False
    return True


def plan(
    origin: str,
    destination: str,
    when: datetime,
    arrive_by: bool = False,
    results: int = 4,
    high_speed: bool = False,
) -> dict[str, Any]:
    o = geocode_stop(origin)
    d = geocode_stop(destination)
    params: dict[str, Any] = {
        "fromPlace": f"{o['lat']},{o['lon']}",
        "toPlace": f"{d['lat']},{d['lon']}",
        "time": _fmt_utc_z(when),
        "arriveBy": "true" if arrive_by else "false",
        "numItineraries": results,
        "transitModes": (
            "HIGHSPEED_RAIL,LONG_DISTANCE,NIGHT_RAIL"
            if high_speed
            else "RAIL,HIGHSPEED_RAIL,LONG_DISTANCE,NIGHT_RAIL,REGIONAL_FAST_RAIL,REGIONAL_RAIL"
        ),
    }
    res = _get("plan", params, timeout=20)
    trips = []
    for itin in res.get("itineraries", [])[:results]:
        legs = []
        for lg in itin.get("legs", []):
            if lg.get("mode") in ("WALK", "FOOT", "TRANSFER"):
                continue
            frm = lg.get("from") or {}
            to = lg.get("to") or {}
            ds = _parse_iso(lg.get("scheduledStartTime"))
            dr = _parse_iso(lg.get("startTime")) if _has_real_rt(lg, frm, False) else None
            as_ = _parse_iso(lg.get("scheduledEndTime"))
            ar = _parse_iso(lg.get("endTime")) if _has_real_rt(lg, to, True) else None
            dpl = frm.get("track") or frm.get("scheduledTrack")
            dpl_s = frm.get("scheduledTrack")
            apl = to.get("track") or to.get("scheduledTrack")
            apl_s = to.get("scheduledTrack")
            tname = lg.get("routeShortName") or lg.get("tripShortName") or lg.get("mode", "TRAIN")
            legs.append({
                "train": str(tname).strip(),
                "jid": lg.get("tripId"),
                "from": clean_station_name(frm.get("name", "")),
                "to": clean_station_name(to.get("name", "")),
                "dep_sched": ds.isoformat() if ds else None,
                "dep_rt": dr.isoformat() if dr else None,
                "dep_delay_min": delay_minutes(ds, dr),
                "dep_platform": dpl,
                "dep_platform_sched": dpl_s,
                "dep_platform_changed": bool(dpl and dpl_s and dpl != dpl_s),
                "arr_sched": as_.isoformat() if as_ else None,
                "arr_rt": ar.isoformat() if ar else None,
                "arr_delay_min": delay_minutes(as_, ar),
                "arr_platform": apl,
                "arr_platform_sched": apl_s,
                "arr_platform_changed": bool(apl and apl_s and apl != apl_s),
                "cancelled": bool(lg.get("cancelled")),
                "alerts": [],
                "_dep_eff": dr or ds,
                "_arr_eff": ar or as_,
            })

        transfers = []
        status = "OK"
        for i in range(len(legs) - 1):
            a_l, b_l = legs[i], legs[i + 1]
            ae, de = a_l["_arr_eff"], b_l["_dep_eff"]
            margin = int(round((de - ae).total_seconds() / 60)) if (ae and de) else None
            if a_l["cancelled"] or b_l["cancelled"] or (margin is not None and margin < 0):
                ts, status = "BROKEN", "BROKEN"
            elif margin is not None and margin < 10:
                ts = "TIGHT"
                if status == "OK":
                    status = "TIGHT"
            else:
                ts = "OK"
            transfers.append({"at": a_l["to"], "margin_min": margin, "status": ts})

        for l in legs:
            l.pop("_dep_eff", None)
            l.pop("_arr_eff", None)

        trips.append({
            "date": when.strftime("%Y%m%d"),
            "changes": max(0, len(legs) - 1),
            "status": status,
            "legs": legs,
            "transfers": transfers,
        })

    return {
        "engine": "transitous",
        "origin": clean_station_name(o.get("name", origin)),
        "destination": clean_station_name(d.get("name", destination)),
        "when": when.isoformat(),
        "trips": trips,
    }


def board(
    station: str,
    board_type: str,
    when: datetime,
    limit: int = 12,
    long_distance: bool = False,
) -> dict[str, Any]:
    st = geocode_stop(station)
    is_arr = board_type == "arr"
    res = _get("stoptimes", {
        "stopId": st["id"],
        "time": _fmt_utc_z(when),
        "arriveBy": "true" if is_arr else "false",
        "n": limit * 4,
    })
    rows = []
    for item in res.get("stopTimes", []):
        mode = item.get("mode", "")
        if mode and mode not in RAIL_MODES:
            continue
        if long_distance and mode not in ("HIGHSPEED_RAIL", "LONG_DISTANCE", "NIGHT_RAIL"):
            continue
        place = item.get("place") or {}
        has_rt = _has_real_rt(item, place, is_arr)
        if is_arr:
            ts = _parse_iso(place.get("scheduledArrival") or place.get("arrival"))
            tr = _parse_iso(place.get("arrival")) if has_rt else None
        else:
            ts = _parse_iso(place.get("scheduledDeparture") or place.get("departure"))
            tr = _parse_iso(place.get("departure")) if has_rt else None
        pl = place.get("track") or place.get("scheduledTrack")
        pl_s = place.get("scheduledTrack")
        rows.append({
            "train": str(item.get("routeShortName") or item.get("tripShortName") or mode).strip(),
            "direction": clean_station_name(item.get("headsign", "")),
            "sched": ts.isoformat() if ts else None,
            "rt": tr.isoformat() if tr else None,
            "delay_min": delay_minutes(ts, tr),
            "platform": pl,
            "platform_sched": pl_s,
            "platform_changed": bool(pl and pl_s and pl != pl_s),
            "cancelled": bool(place.get("cancelled") or item.get("cancelled")),
            "alerts": [],
        })
        if len(rows) >= limit:
            break

    return {
        "engine": "transitous",
        "station": clean_station_name(st.get("name", station)),
        "extId": st["id"],
        "type": board_type,
        "note": None,
        "entries": rows,
    }


def lookup_stop_rt(
    station: str,
    sched_dt: datetime,
    train_name: str,
    is_arrival: bool = False,
    dest_hint: str | None = None,
) -> dict[str, Any] | None:
    """Look up live GTFS-RT prognosis for a single stop when HAFAS lacks RT.

    Returns dict(rt, delay_min, platform, platform_sched, platform_changed, cancelled)
    only when Transitous has genuine real-time data for the matched service.
    """
    st = geocode_stop(station)
    query_dt = sched_dt + timedelta(minutes=2) if is_arrival else sched_dt - timedelta(minutes=2)
    res = _get("stoptimes", {
        "stopId": st["id"],
        "time": _fmt_utc_z(query_dt),
        "arriveBy": "true" if is_arrival else "false",
        "n": 25,
    }, timeout=10)

    train_up = re.sub(r"\s+", "", train_name.upper())
    digits_list = re.findall(r"\d+", train_name)
    # NS series prefix (e.g. "IC 2810" -> "IC28", "28")
    series_prefix = f"{digits_list[0][:2]}" if digits_list and len(digits_list[0]) >= 4 else ""
    dest_tok = norm_text(dest_hint).split()[0] if dest_hint else ""

    best: tuple[int, dict[str, Any]] | None = None
    for item in res.get("stopTimes", []):
        mode = item.get("mode", "")
        if mode and mode not in RAIL_MODES:
            continue
        place = item.get("place") or {}
        if not _has_real_rt(item, place, is_arrival):
            continue
        s_raw = place.get("scheduledArrival") if is_arrival else place.get("scheduledDeparture")
        r_raw = place.get("arrival") if is_arrival else place.get("departure")
        ts = _parse_iso(s_raw)
        tr = _parse_iso(r_raw)
        if not ts or not tr:
            continue
        # Must match scheduled stop time within 2 minutes
        if abs((ts - sched_dt).total_seconds()) > 120:
            continue

        rsn = str(item.get("routeShortName") or "")
        tsn = str(item.get("tripShortName") or "")
        hs = norm_text(str(item.get("headsign") or ""))
        cand_id = re.sub(r"\s+", "", f"{rsn} {tsn}".upper())

        score = 0
        if any(len(d) >= 3 and d in cand_id for d in digits_list):
            score += 4
        elif train_up[:4] and train_up[:4] in cand_id:
            score += 3
        elif series_prefix and series_prefix in cand_id:
            score += 2
        if dest_tok and len(dest_tok) >= 3 and dest_tok in hs:
            score += 2
        if score == 0:
            continue

        pl = place.get("track") or place.get("scheduledTrack")
        pl_s = place.get("scheduledTrack")
        reason_key = "arrivalTimestampReason" if is_arrival else "departureTimestampReason"
        cand = {
            "rt": tr,
            "delay_min": delay_minutes(ts, tr),
            "platform": pl,
            "platform_sched": pl_s,
            "platform_changed": bool(pl and pl_s and pl != pl_s),
            "cancelled": bool(place.get("cancelled") or item.get("cancelled")),
            "rt_reason": place.get(reason_key),
            "source": "transitous",
        }
        if best is None or score > best[0]:
            best = (score, cand)

    return best[1] if best else None
