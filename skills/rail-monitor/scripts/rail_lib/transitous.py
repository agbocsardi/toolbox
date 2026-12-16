"""Pan-European Transitous (MOTIS) GTFS + GTFS-RT adapter."""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any

from .models import APP_UA, TZ, clean_station_name, delay_minutes, strip_html

BASE_URL = "https://api.transitous.org/api/v1"
RAIL_MODES = {"RAIL", "HIGHSPEED_RAIL", "LONG_DISTANCE", "NIGHT_RAIL", "REGIONAL_FAST_RAIL", "REGIONAL_RAIL", "SUBURBAN"}
LONG_DISTANCE_MODES_PARAM = "HIGHSPEED_RAIL,LONG_DISTANCE,NIGHT_RAIL"
ALL_RAIL_MODES_PARAM = "HIGHSPEED_RAIL,LONG_DISTANCE,NIGHT_RAIL,REGIONAL_FAST_RAIL,REGIONAL_RAIL,SUBURBAN"


def _get(path: str, params: dict[str, Any], timeout: int = 15) -> Any:
    qs = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    url = f"{BASE_URL}/{path}?{qs}"
    req = urllib.request.Request(url, headers={"User-Agent": APP_UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def geocode_stop(query: str) -> dict[str, Any]:
    hits = _get("geocode", {"text": query, "type": "STOP"})
    if not hits:
        raise ValueError(f"Transitous: stop not found for '{query}'")
    for h in hits[:5]:
        modes = set(h.get("modes") or [])
        if modes & RAIL_MODES:
            return h
    return hits[0]


def _parse_iso(val: str | None) -> datetime | None:
    if not val:
        return None
    return datetime.fromisoformat(val.replace("Z", "+00:00")).astimezone(TZ)


def _extract_alerts(raw_alerts: list[dict[str, Any]] | None, ref_dt: datetime | None) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for al in raw_alerts or []:
        periods = al.get("impactPeriod") or []
        if ref_dt and periods:
            active = False
            for p in periods:
                start = _parse_iso(p.get("start"))
                end = _parse_iso(p.get("end"))
                if (start is None or ref_dt >= start) and (end is None or ref_dt <= end):
                    active = True
                    break
            if not active:
                continue
        head = strip_html(al.get("headerText") or "")
        text = strip_html(al.get("descriptionText") or "")
        if not head and not text:
            continue
        key = f"{head}|{text[:80]}"
        if key in seen:
            continue
        seen.add(key)
        out.append({"kind": "GTFS-RT", "head": head or al.get("effect", "ALERT"), "text": text or head, "prio": ""})
    return out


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
        "time": when.astimezone(TZ).isoformat(),
        "arriveBy": "true" if arrive_by else "false",
        "numItineraries": results,
        "transitModes": "HIGHSPEED_RAIL,LONG_DISTANCE,NIGHT_RAIL" if high_speed else "RAIL,HIGHSPEED_RAIL,LONG_DISTANCE,NIGHT_RAIL,REGIONAL_FAST_RAIL,REGIONAL_RAIL",
    }
    res = _get("plan", params, timeout=20)
    trips = []
    for itin in res.get("itineraries", [])[:results]:
        legs = []
        for lg in itin.get("legs", []):
            if lg.get("mode") in ("WALK", "FOOT", "TRANSFER"):
                continue
            ds = _parse_iso(lg.get("scheduledStartTime"))
            dr = _parse_iso(lg.get("startTime")) if lg.get("realTime") else None
            as_ = _parse_iso(lg.get("scheduledEndTime"))
            ar = _parse_iso(lg.get("endTime")) if lg.get("realTime") else None
            frm = lg.get("from") or {}
            to = lg.get("to") or {}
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
                "alerts": _extract_alerts(lg.get("alerts"), ds or when),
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
    mode_param = LONG_DISTANCE_MODES_PARAM if long_distance else ALL_RAIL_MODES_PARAM
    res = _get("stoptimes", {
        "stopId": st["id"],
        "time": when.astimezone(TZ).isoformat(),
        "arriveBy": "true" if board_type == "arr" else "false",
        "n": max(limit, 15),
        "mode": mode_param,
    })
    rows = []
    for item in res.get("stopTimes", []):
        mode = item.get("mode", "")
        if mode and mode not in RAIL_MODES:
            continue
        if long_distance and mode not in ("HIGHSPEED_RAIL", "LONG_DISTANCE", "NIGHT_RAIL"):
            continue
        place = item.get("place") or {}
        if board_type == "arr":
            ts = _parse_iso(place.get("scheduledArrival") or place.get("arrival"))
            tr = _parse_iso(place.get("arrival")) if item.get("realTime") else None
        else:
            ts = _parse_iso(place.get("scheduledDeparture") or place.get("departure"))
            tr = _parse_iso(place.get("departure")) if item.get("realTime") else None
        pl = place.get("track") or place.get("scheduledTrack")
        pl_s = place.get("scheduledTrack")
        raw_alerts = (item.get("alerts") or []) + (place.get("alerts") or [])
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
            "alerts": _extract_alerts(raw_alerts, ts or when),
        })
        if len(rows) >= limit:
            break

    # Drop station/network-wide notices repeated on many rows of the same board
    if len(rows) >= 3:
        counts: dict[str, int] = {}
        for r in rows:
            for al in r["alerts"]:
                k = f"{al['head']}|{al['text'][:80]}"
                counts[k] = counts.get(k, 0) + 1
        threshold = max(3, len(rows) // 2 + 1)
        for r in rows:
            r["alerts"] = [
                al for al in r["alerts"]
                if counts.get(f"{al['head']}|{al['text'][:80]}", 0) < threshold
            ]

    return {
        "engine": "transitous",
        "station": clean_station_name(st.get("name", station)),
        "extId": st["id"],
        "type": board_type,
        "note": None,
        "entries": rows,
    }
