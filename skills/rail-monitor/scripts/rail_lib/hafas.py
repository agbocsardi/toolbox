"""Pan-European ÖBB HAFAS core client (routing, train tracking, station boards, HIM)."""

from __future__ import annotations

import json
import re
import time
import urllib.request
from datetime import datetime
from typing import Any

from .models import (
    EVA_COUNTRY,
    KNOWN_STATIONS,
    UA,
    clean_station_name,
    clean_train_name,
    delay_minutes,
    fmt_hm,
    match_stop,
    norm_text,
    norm_train_id,
    parse_hafas_dt,
    platform_str,
    strip_html,
)

OEBB_URL = "https://fahrplan.oebb.at/bin/mgate.exe"
OEBB_AUTH = {"type": "AID", "aid": "OWDL4fE4ixNiPBBm"}
OEBB_CLIENT = {"id": "OEBB", "type": "IPH", "name": "oebbPROD-iOS", "v": 6050600}
# ÖBB HAFAS product class bitmask for long-distance trains:
# 1 (ICE/RJX/TGV/EUR) | 2 (EC/RJ) | 4 (IC/NJ/EN) | 8 (D/open-access: GV/FLX/RGJ/ES) | 4096 (Westbahn WB)
LONG_DISTANCE_PROD_MASK = 1 | 2 | 4 | 8 | 4096

DISRUPTION_WORDS = (
    "delay", "cancel", "divert", "disrupt", "work", "replac", "bus",
    "closed", "suspend", "border", "late", "skip", "omit",
    "verspät", "ausfall", "bauarbeit", "störung", "sperr", "umleit", "ersatz",
)
SKIP_REM_CODES = {"ZN", "UA", "VE", "FB", "FK", "RO", "OC", "EP", "CK", "BR", "EH", "SM", "WL", "LS", "BI"}


def oebb_call(meth: str, req: dict[str, Any], timeout: int = 18) -> dict[str, Any]:
    payload = json.dumps({
        "ver": "1.67",
        "lang": "eng",
        "auth": OEBB_AUTH,
        "client": OEBB_CLIENT,
        "svcReqL": [{"meth": meth, "req": req}],
    }).encode("utf-8")
    for attempt in range(2):
        r = urllib.request.Request(
            OEBB_URL,
            data=payload,
            headers={"Content-Type": "application/json", "User-Agent": UA},
        )
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if data.get("err") != "OK":
            raise RuntimeError(f"OEBB HAFAS error: {data.get('err')} {data.get('errTxt', '')}")
        svc = data["svcResL"][0]
        if svc.get("err") == "CGI_NO_SERVER" and attempt == 0:
            time.sleep(0.5)
            continue
        if svc.get("err") != "OK":
            raise RuntimeError(f"OEBB HAFAS {meth} error: {svc.get('err')} {svc.get('errTxt', '')}")
        return svc["res"]
    raise RuntimeError(f"OEBB HAFAS {meth} error: transient retry exhausted")


def resolve_station(query: str) -> tuple[str, str]:
    """Return (extId, name) preferring main rail stations across Europe."""
    q = query.strip()
    if q.isdigit() and len(q) >= 6:
        return q, q
    key = norm_text(q)
    if key in KNOWN_STATIONS:
        return KNOWN_STATIONS[key]

    res = oebb_call("LocMatch", {"input": {"field": "S", "loc": {"name": q, "type": "S"}, "maxLoc": 10}})
    locs = res.get("match", {}).get("locL", [])
    if not locs:
        raise ValueError(f"Station not found: '{query}'")

    def score(loc: dict[str, Any]) -> tuple[int, int, int]:
        ext = str(loc.get("extId", ""))
        name = loc.get("name", "")
        pcls = int(loc.get("pCls", 0) or 0)
        is_rail_eva = 1 if len(ext) == 7 and ext[:2] in EVA_COUNTRY else 0
        has_long_dist = 1 if (pcls & LONG_DISTANCE_PROD_MASK) else 0
        no_ubahn = 0 if ("(U)" in name or "(Bus)" in name or "(Tram)" in name) else 1
        return (is_rail_eva, has_long_dist, no_ubahn)

    best = max(locs, key=score)
    return str(best["extId"]), clean_station_name(best["name"])


def extract_messages(msg_list: list[dict], common: dict) -> list[dict[str, str]]:
    hims = common.get("himL", [])
    rems = common.get("remL", [])
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for m in msg_list or []:
        mtype = m.get("type")
        if mtype == "HIM" and "himX" in m:
            h = hims[m["himX"]]
            head = strip_html(h.get("head", ""))
            txt = strip_html(h.get("text", ""))
            key = f"HIM:{head}:{txt[:60]}"
            if key not in seen and (head or txt):
                seen.add(key)
                out.append({"kind": "HIM", "head": head, "text": txt, "prio": str(h.get("prio", ""))})
        elif mtype == "REM" and "remX" in m:
            r = rems[m["remX"]]
            code = r.get("code", "")
            rtype = r.get("type", "")
            txt = strip_html(r.get("txtN", ""))
            if not txt or code in SKIP_REM_CODES:
                continue
            is_dis = any(w in txt.lower() for w in DISRUPTION_WORDS)
            if rtype in ("A", "I") and not is_dis:
                continue
            if rtype in ("D", "H", "M", "P", "R") or is_dis:
                key = f"REM:{txt[:80]}"
                if key not in seen:
                    seen.add(key)
                    out.append({"kind": "REM", "head": code or rtype, "text": txt, "prio": str(r.get("prio", ""))})
    return out


def trip_search(
    origin: str,
    destination: str,
    when: datetime,
    arrive_by: bool = False,
    via: str | None = None,
    min_transfer: int | None = None,
    direct: bool = False,
    high_speed: bool = False,
    results: int = 4,
) -> dict[str, Any]:
    orig_id, orig_name = resolve_station(origin)
    dest_id, dest_name = resolve_station(destination)

    req: dict[str, Any] = {
        "depLocL": [{"extId": orig_id}],
        "arrLocL": [{"extId": dest_id}],
        "outDate": when.strftime("%Y%m%d"),
        "outTime": when.strftime("%H%M%S"),
        "outFrwd": not arrive_by,
        "getPasslist": True,
        "getPolyline": False,
        "numF": results,
    }
    if via:
        via_id, _ = resolve_station(via)
        req["viaLocL"] = [{"loc": {"extId": via_id}}]
    if min_transfer is not None:
        req["minChgTime"] = min_transfer
    if direct:
        req["maxChg"] = 0
    if high_speed:
        req["jnyFltrL"] = [{"type": "PROD", "mode": "INC", "value": str(LONG_DISTANCE_PROD_MASK)}]

    res = oebb_call("TripSearch", req)
    common = res.get("common", {})
    locs = common.get("locL", [])
    prods = common.get("prodL", [])

    trips: list[dict[str, Any]] = []
    for con in res.get("outConL", [])[:results]:
        base_date = con.get("date")
        legs = []
        for sec in con.get("secL", []):
            if sec.get("type") != "JNY":
                continue
            jny = sec["jny"]
            prod = prods[jny["prodX"]]
            dep, arr = sec["dep"], sec["arr"]
            dep_s = parse_hafas_dt(base_date, dep.get("dTimeS"))
            dep_r = parse_hafas_dt(base_date, dep.get("dTimeR"))
            arr_s = parse_hafas_dt(base_date, arr.get("aTimeS"))
            arr_r = parse_hafas_dt(base_date, arr.get("aTimeR"))
            d_ps, d_pr, d_p_chg = platform_str(dep.get("dPltfS"), dep.get("dPltfR"))
            a_ps, a_pr, a_p_chg = platform_str(arr.get("aPltfS"), arr.get("aPltfR"))
            cancelled = bool(jny.get("isCncl") or dep.get("dCncl") or arr.get("aCncl"))
            legs.append({
                "train": clean_train_name(prod.get("name", "")),
                "jid": jny.get("jid"),
                "from": clean_station_name(locs[dep["locX"]]["name"]),
                "from_ext_id": str(locs[dep["locX"]].get("extId", "")),
                "to": clean_station_name(locs[arr["locX"]]["name"]),
                "to_ext_id": str(locs[arr["locX"]].get("extId", "")),
                "dep_sched": dep_s.isoformat() if dep_s else None,
                "dep_rt": dep_r.isoformat() if dep_r else None,
                "dep_delay_min": delay_minutes(dep_s, dep_r),
                "dep_platform": d_pr or d_ps,
                "dep_platform_sched": d_ps,
                "dep_platform_changed": d_p_chg,
                "arr_sched": arr_s.isoformat() if arr_s else None,
                "arr_rt": arr_r.isoformat() if arr_r else None,
                "arr_delay_min": delay_minutes(arr_s, arr_r),
                "arr_platform": a_pr or a_ps,
                "arr_platform_sched": a_ps,
                "arr_platform_changed": a_p_chg,
                "cancelled": cancelled,
                "alerts": extract_messages(jny.get("msgL", []), common),
                "_dep_eff": dep_r or dep_s,
                "_arr_eff": arr_r or arr_s,
            })

        transfers = []
        trip_status = "OK"
        for i in range(len(legs) - 1):
            a_leg, b_leg = legs[i], legs[i + 1]
            arr_eff, dep_eff = a_leg["_arr_eff"], b_leg["_dep_eff"]
            margin = int(round((dep_eff - arr_eff).total_seconds() / 60)) if (arr_eff and dep_eff) else None
            if a_leg["cancelled"] or b_leg["cancelled"] or (margin is not None and margin < 0):
                t_state, trip_status = "BROKEN", "BROKEN"
            elif margin is not None and margin < 10:
                t_state = "TIGHT"
                if trip_status == "OK":
                    trip_status = "TIGHT"
            else:
                t_state = "OK"
            transfers.append({"at": a_leg["to"], "margin_min": margin, "status": t_state})

        if any(l["cancelled"] for l in legs):
            trip_status = "BROKEN"
        for l in legs:
            l.pop("_dep_eff", None)
            l.pop("_arr_eff", None)

        trips.append({
            "date": base_date,
            "changes": con.get("chg", max(0, len(legs) - 1)),
            "status": trip_status,
            "legs": legs,
            "transfers": transfers,
        })

    return {
        "engine": "hafas",
        "origin": orig_name,
        "destination": dest_name,
        "when": when.isoformat(),
        "trips": trips,
    }


def station_board(
    station: str,
    board_type: str,
    when: datetime,
    limit: int = 12,
    long_distance: bool = False,
) -> dict[str, Any]:
    ext_id, st_name = resolve_station(station)
    req: dict[str, Any] = {
        "type": "ARR" if board_type == "arr" else "DEP",
        "stbLoc": {"extId": ext_id},
        "date": when.strftime("%Y%m%d"),
        "time": when.strftime("%H%M%S"),
        "maxJny": limit,
    }
    if long_distance:
        req["jnyFltrL"] = [{"type": "PROD", "mode": "INC", "value": str(LONG_DISTANCE_PROD_MASK)}]

    res = oebb_call("StationBoard", req)
    common = res.get("common", {})
    prods = common.get("prodL", [])
    rows = []
    for j in res.get("jnyL", []):
        st = j["stbStop"]
        base_date = j.get("date", when.strftime("%Y%m%d"))
        prod = clean_train_name(prods[j["prodX"]].get("name", ""))
        if board_type == "arr":
            ts = parse_hafas_dt(base_date, st.get("aTimeS"))
            tr = parse_hafas_dt(base_date, st.get("aTimeR"))
            ps, pr, pchg = platform_str(st.get("aPltfS"), st.get("aPltfR"))
            cncl = bool(st.get("aCncl") or j.get("isCncl"))
        else:
            ts = parse_hafas_dt(base_date, st.get("dTimeS"))
            tr = parse_hafas_dt(base_date, st.get("dTimeR"))
            ps, pr, pchg = platform_str(st.get("dPltfS"), st.get("dPltfR"))
            cncl = bool(st.get("dCncl") or j.get("isCncl"))
        rows.append({
            "train": prod,
            "direction": clean_station_name(j.get("dirTxt", "")),
            "sched": ts.isoformat() if ts else None,
            "rt": tr.isoformat() if tr else None,
            "delay_min": delay_minutes(ts, tr),
            "platform": pr or ps,
            "platform_sched": ps,
            "platform_changed": pchg,
            "cancelled": cncl,
            "alerts": extract_messages(j.get("msgL", []), common),
        })

    note = None
    if not ext_id.startswith(("80", "81")):
        note = "OEBB HAFAS may lack live RT for domestic non-DE/AT trains; try --engine transitous (or irail/opendata-ch)."
    return {
        "engine": "hafas",
        "station": st_name,
        "extId": ext_id,
        "type": board_type,
        "note": note,
        "entries": rows,
    }


def _jid_eva_prefixes(jid: str) -> set[str]:
    return {m[:2] for m in re.findall(r"#(?:1S|LS|FR|TO)#(\d{6,8})", jid)}


def _parse_journey_details(jid: str, date_str: str) -> dict[str, Any]:
    jd = oebb_call("JourneyDetails", {"jid": jid})
    common = jd.get("common", {})
    jny = jd["journey"]
    locs = common.get("locL", [])
    prod = clean_train_name(common["prodL"][jny["prodX"]]["name"])
    base_date = jny.get("date", date_str)

    stops = []
    for st in jny.get("stopL", []):
        loc = locs[st["locX"]]
        a_s = parse_hafas_dt(base_date, st.get("aTimeS"))
        a_r = parse_hafas_dt(base_date, st.get("aTimeR"))
        d_s = parse_hafas_dt(base_date, st.get("dTimeS"))
        d_r = parse_hafas_dt(base_date, st.get("dTimeR"))
        a_ps, a_pr, a_chg = platform_str(st.get("aPltfS"), st.get("aPltfR"))
        d_ps, d_pr, d_chg = platform_str(st.get("dPltfS"), st.get("dPltfR"))
        pl = d_pr or d_ps or a_pr or a_ps
        pl_sched = d_ps or a_ps
        stops.append({
            "station": clean_station_name(loc["name"]),
            "extId": str(loc.get("extId", "")),
            "arr_sched": a_s.isoformat() if a_s else None,
            "arr_rt": a_r.isoformat() if a_r else None,
            "arr_delay_min": delay_minutes(a_s, a_r),
            "dep_sched": d_s.isoformat() if d_s else None,
            "dep_rt": d_r.isoformat() if d_r else None,
            "dep_delay_min": delay_minutes(d_s, d_r),
            "platform": pl,
            "platform_sched": pl_sched,
            "platform_changed": d_chg or a_chg,
            "arr_cancelled": bool(st.get("aCncl")),
            "dep_cancelled": bool(st.get("dCncl")),
            "alerts": extract_messages(st.get("msgL", []), common),
        })

    return {
        "train": prod,
        "date": base_date,
        "jid": jid,
        "live": any(s["dep_rt"] is not None or s["arr_rt"] is not None for s in stops),
        "cancelled": bool(jny.get("isCncl")) or (bool(stops) and all((s["arr_cancelled"] or s["dep_cancelled"]) for s in stops)),
        "alerts": extract_messages(jny.get("msgL", []), common),
        "stops": stops,
    }


def query_journey_candidates(query: str, date_str: str, include_numeric_fallback: bool = True) -> list[dict[str, Any]]:
    queries = [query.strip()]
    digits_m = re.search(r"\d{3,}", query)  # only fall back to bare numbers for >=3 digits (avoids TOO_MANY on '63')
    if include_numeric_fallback and digits_m and digits_m.group(0) != query.strip():
        queries.append(digits_m.group(0))

    seen_jids: set[str] = set()
    cands: list[dict[str, Any]] = []
    for qi, q in enumerate(queries):
        try:
            res = oebb_call("JourneyMatch", {"input": q, "date": date_str})
        except RuntimeError as e:
            if any(code in str(e) for code in ("NO_MATCH", "TOO_MANY")):
                continue
            raise
        common = res.get("common", {})
        prods = common.get("prodL", [])
        locs = common.get("locL", [])
        for j in res.get("jnyL", []):
            jid = j["jid"]
            if jid in seen_jids:
                continue
            seen_jids.add(jid)
            pname = clean_train_name(prods[j["prodX"]].get("name", ""))
            st_list = j.get("stopL", [])
            orig = clean_station_name(locs[st_list[0]["locX"]]["name"]) if st_list else ""
            dest = clean_station_name(locs[st_list[-1]["locX"]]["name"]) if st_list else ""
            cands.append({
                "jid": jid,
                "name": pname,
                "origin": orig,
                "destination": dest,
                "from_direct_query": qi == 0,
                "eva_prefixes": _jid_eva_prefixes(jid),
            })
    return cands


def fetch_train(
    query: str,
    date_str: str,
    from_station: str | None = None,
    to_station: str | None = None,
) -> dict[str, Any]:
    need_disambig = bool(from_station or to_station)
    cands = query_journey_candidates(query, date_str, include_numeric_fallback=True)
    if not cands:
        raise ValueError(f"Train '{query}' not found on {date_str}")

    want = norm_train_id(query)
    digits_m = re.search(r"\d{2,}", query)
    want_num = digits_m.group(0) if digits_m else ""

    wanted_prefixes: set[str] = set()
    for st in (from_station, to_station):
        if st:
            try:
                ext, _ = resolve_station(st)
                if len(ext) >= 2:
                    wanted_prefixes.add(ext[:2])
            except Exception:
                pass

    def cand_score(c: dict[str, Any]) -> tuple[int, int, int, int, int]:
        n = norm_train_id(c["name"])
        exact = 1 if n == want else 0
        num_match = 1 if (want_num and re.search(rf"(?<!\d){re.escape(want_num)}(?!\d)", c["name"])) else 0
        ep_text = norm_text(c["origin"] + " " + c["destination"])
        endpoint_hit = 0
        for st in (from_station, to_station):
            if st:
                st_n = norm_text(st)
                canon = norm_text(KNOWN_STATIONS.get(st_n, (None, st))[1])
                if st_n in ep_text or canon in ep_text or st_n.split()[0] in ep_text:
                    endpoint_hit += 1
        prefix_hit = len(c["eva_prefixes"] & wanted_prefixes) if wanted_prefixes else (1 if (c["eva_prefixes"] & set(EVA_COUNTRY)) else 0)
        return (endpoint_hit, exact, prefix_hit, num_match, 1 if c["from_direct_query"] else 0)

    ranked = sorted(cands, key=cand_score, reverse=True)

    if need_disambig:
        for c in ranked[:6]:
            if want_num and not re.search(rf"(?<!\d){re.escape(want_num)}(?!\d)", c["name"]):
                continue
            details = _parse_journey_details(c["jid"], date_str)
            sf = match_stop(details["stops"], from_station) if from_station else True
            st = match_stop(details["stops"], to_station) if to_station else True
            if sf and st:
                if from_station and to_station:
                    if details["stops"].index(sf) < details["stops"].index(st):
                        details["other_candidates"] = [f"{x['name']} ({x['origin']} -> {x['destination']})" for x in ranked if x["jid"] != c["jid"]][:4]
                        return details
                else:
                    details["other_candidates"] = [f"{x['name']} ({x['origin']} -> {x['destination']})" for x in ranked if x["jid"] != c["jid"]][:4]
                    return details

    chosen = ranked[0]
    details = _parse_journey_details(chosen["jid"], date_str)
    details["other_candidates"] = [
        f"{x['name']} ({x['origin']} -> {x['destination']})"
        for x in ranked[1:]
        if not want_num or re.search(rf"(?<!\d){re.escape(want_num)}(?!\d)", x["name"])
    ][:4]
    return details


def rescue_routes(from_station: str, to_station: str, after: datetime) -> list[dict[str, Any]]:
    data = trip_search(from_station, to_station, after, results=2)
    out = []
    for t in data["trips"]:
        summary_legs = []
        for l in t["legs"]:
            ds = datetime.fromisoformat(l["dep_rt"] or l["dep_sched"]) if (l["dep_rt"] or l["dep_sched"]) else None
            as_ = datetime.fromisoformat(l["arr_rt"] or l["arr_sched"]) if (l["arr_rt"] or l["arr_sched"]) else None
            summary_legs.append(f"{l['train']} {l['from']} {fmt_hm(ds)}->{l['to']} {fmt_hm(as_)}")
        if summary_legs:
            out.append({"changes": t["changes"], "legs": summary_legs})
    return out
