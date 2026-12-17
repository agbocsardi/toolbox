#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["websockets>=13.0"]
# ///
"""
rail.py — Pan-European rail planner, live tracker, disruption sweeper, and
cron-friendly trip health monitor (core + country-adapter architecture).

Core engines (zero auth):
  - ÖBB HAFAS (fahrplan.oebb.at): pan-European routing, train tracking, boards,
    live DB/ÖBB/cross-border RT.
  - Transitous (api.transitous.org, MOTIS): pan-European GTFS + GTFS-RT routing
    & live stop times across 30+ European countries.

Country adapters (zero auth, auto-selected by station country):
  - NL (Rijdende Treinen), DE (DB InfraGO), AT (ÖBB HIM), BE (iRail),
    FR (SNCF SIRI-SX), CH (transport.opendata.ch), HU (MÁVinform),
    NO (Entur), ES (Renfe), IT (ViaggiaTreno).

Exit codes for `watch`:
  0 = OK (or no new/worsened issues with --only-changes)
  2 = WARN (moderate delay, tightened transfer, platform change, corridor warning)
  3 = CRIT (cancellation, broken/missed transfer, major delay, severe disruption)
  1 = Runtime / config error
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

# Allow running via `uv run path/to/rail.py` from any working directory
sys.path.insert(0, str(Path(__file__).resolve().parent))

from rail_lib import hafas, transitous
from rail_lib.adapters import ADAPTERS, disruption_countries, gather_disruptions
from rail_lib.models import (
    CORRIDOR_PRESETS,
    eva_to_country,
    fmt_delay,
    fmt_dt_short,
    fmt_hm,
    fmt_pl,
    fmt_wait,
    match_stop,
    norm_text,
    now_local,
    parse_user_when,
)


# ---------------------------------------------------------------------------
# Command: plan
# ---------------------------------------------------------------------------

def cmd_plan(args: argparse.Namespace) -> int:
    when = parse_user_when(args.at)
    if args.engine == "transitous":
        data = transitous.plan(
            args.origin, args.destination, when,
            arrive_by=args.arrive_by, results=args.results, high_speed=args.high_speed,
        )
    else:
        data = hafas.trip_search(
            args.origin, args.destination, when,
            arrive_by=args.arrive_by, via=args.via, min_transfer=args.min_transfer,
            direct=args.direct, high_speed=args.high_speed, results=args.results,
        )

    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0

    mode = "arrive by" if args.arrive_by else "depart"
    print(f"{data['origin']} -> {data['destination']}  ({mode} {fmt_dt_short(when)}, via {data['engine']})")
    trips = data["trips"]
    if not trips:
        print("No connections found.")
        return 0

    for idx, t in enumerate(trips, 1):
        first_dep = t["legs"][0]["dep_rt"] or t["legs"][0]["dep_sched"] if t["legs"] else None
        last_arr = t["legs"][-1]["arr_rt"] or t["legs"][-1]["arr_sched"] if t["legs"] else None
        span = ""
        if first_dep and last_arr:
            d0, d1 = datetime.fromisoformat(first_dep), datetime.fromisoformat(last_arr)
            mins = int((d1 - d0).total_seconds() // 60)
            span = f"{d0.strftime('%H:%M')} -> {d1.strftime('%H:%M')} ({fmt_wait(mins)})"
        chg_lbl = "direct" if t["changes"] == 0 else f"{t['changes']} change{'s' if t['changes'] != 1 else ''}"
        print(f"\nOption {idx} [{t['status']}]  {span}  |  {chg_lbl}")
        for li, leg in enumerate(t["legs"]):
            ds = fmt_hm(datetime.fromisoformat(leg["dep_sched"])) if leg["dep_sched"] else "--:--"
            as_ = fmt_hm(datetime.fromisoformat(leg["arr_sched"])) if leg["arr_sched"] else "--:--"
            dd = f" {fmt_delay(leg['dep_delay_min'])}" if leg["dep_delay_min"] is not None else ""
            ad = f" {fmt_delay(leg['arr_delay_min'])}" if leg["arr_delay_min"] is not None else ""
            dpl = fmt_pl(leg["dep_platform"], leg["dep_platform_sched"], leg["dep_platform_changed"])
            apl = fmt_pl(leg["arr_platform"], leg["arr_platform_sched"], leg["arr_platform_changed"])
            dpl_s = f" ({dpl})" if dpl else ""
            apl_s = f" ({apl})" if apl else ""
            cncl = "  [CANCELLED]" if leg["cancelled"] else ""
            print(f"  {li+1}. {ds}{dd} {leg['from']}{dpl_s} -> {as_}{ad} {leg['to']}{apl_s}  [{leg['train']}]{cncl}")
            for al in leg["alerts"][:3]:
                print(f"     ! [{al['kind']}] {al['head']}: {al['text'][:160]}")
            if li < len(t["transfers"]):
                tr = t["transfers"][li]
                nxt = t["legs"][li + 1]
                pl_hint = ""
                if leg["arr_platform"] and nxt["dep_platform"]:
                    pl_hint = (
                        f", same Pl {leg['arr_platform']}"
                        if leg["arr_platform"] == nxt["dep_platform"]
                        else f", Pl {leg['arr_platform']} -> {nxt['dep_platform']}"
                    )
                tag = f"  [{tr['status']}]" if tr["status"] != "OK" else ""
                print(f"     ↳ {fmt_wait(tr['margin_min'])} wait at {tr['at']}{pl_hint}{tag}")
    return 0


# ---------------------------------------------------------------------------
# Command: train
# ---------------------------------------------------------------------------

def cmd_train(args: argparse.Namespace) -> int:
    date_str = parse_user_when(args.date).strftime("%Y%m%d") if args.date else now_local().strftime("%Y%m%d")
    if args.list:
        cands = hafas.query_journey_candidates(args.query, date_str, include_numeric_fallback=True)
        if args.json:
            print(json.dumps([{k: (sorted(v) if isinstance(v, set) else v) for k, v in c.items()} for c in cands], indent=2, ensure_ascii=False))
            return 0
        print(f"Matches for '{args.query}' ({date_str}): {len(cands)}")
        for c in cands:
            print(f"  {c['name']:24} | {c['origin']} -> {c['destination']}")
        return 0

    data = hafas.fetch_train(args.query, date_str, from_station=args.from_station, to_station=args.to_station)
    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0

    cncl = " [CANCELLED]" if data["cancelled"] else ""
    rt_lbl = "" if data.get("live", True) else " [scheduled only — no live RT]"
    print(f"{data['train']} ({data['date']}){cncl}{rt_lbl}")
    if data.get("other_candidates") and not (args.from_station or args.to_station):
        print(f"  (Other matches: {'; '.join(data['other_candidates'][:3])} — pass --from/--to to disambiguate)")
    for al in data["alerts"]:
        print(f"  ! [{al['kind']}] {al['head']}: {al['text'][:200]}")
    stop_filter = norm_text(args.stop) if args.stop else None
    for s in data["stops"]:
        if stop_filter and stop_filter not in norm_text(s["station"]):
            continue
        arr_s = fmt_hm(datetime.fromisoformat(s["arr_sched"])) if s["arr_sched"] else "     "
        dep_s = fmt_hm(datetime.fromisoformat(s["dep_sched"])) if s["dep_sched"] else "     "
        ad = fmt_delay(s["arr_delay_min"])
        dd = fmt_delay(s["dep_delay_min"])
        pl = fmt_pl(s["platform"], s["platform_sched"], s["platform_changed"])
        fl = " [CANCELLED]" if (s["arr_cancelled"] or s["dep_cancelled"]) else ""
        print(f"  {s['station']:30} | arr {arr_s} {ad:5} | dep {dep_s} {dd:5} | {pl}{fl}")
        for al in s["alerts"]:
            print(f"      ! [{al['kind']}] {al['head']}: {al['text'][:160]}")
    return 0


# ---------------------------------------------------------------------------
# Command: board
# ---------------------------------------------------------------------------

def cmd_board(args: argparse.Namespace) -> int:
    when = parse_user_when(args.at)
    engine = args.engine

    if engine == "auto":
        # Auto-select dedicated national liveboard adapter if available (BE, CH), else HAFAS
        try:
            ext_id, st_name = hafas.resolve_station(args.station)
            cc = eva_to_country(ext_id)
            if cc and cc in ADAPTERS and ADAPTERS[cc].board is not None:
                data = ADAPTERS[cc].board(st_name, args.type, when, args.limit, args.long_distance)  # type: ignore[misc]
            else:
                data = hafas.station_board(args.station, args.type, when, args.limit, args.long_distance)
        except Exception:
            data = transitous.board(args.station, args.type, when, args.limit, args.long_distance)
    elif engine == "hafas":
        data = hafas.station_board(args.station, args.type, when, args.limit, args.long_distance)
    elif engine == "transitous":
        data = transitous.board(args.station, args.type, when, args.limit, args.long_distance)
    elif engine == "irail":
        data = ADAPTERS["BE"].board(args.station, args.type, when, args.limit, args.long_distance)  # type: ignore[misc]
    elif engine == "opendata-ch":
        data = ADAPTERS["CH"].board(args.station, args.type, when, args.limit, args.long_distance)  # type: ignore[misc]
    else:
        raise ValueError(f"Unknown board engine: {engine}")

    if args.json:
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return 0

    label = "Arrivals" if args.type == "arr" else "Departures"
    print(f"{data['station']} ({label}, {fmt_dt_short(when)}, via {data['engine']})")
    if data.get("note"):
        print(f"  ({data['note']})")
    for r in data["entries"]:
        t_s = fmt_hm(datetime.fromisoformat(r["sched"])) if r["sched"] else "--:--"
        d = fmt_delay(r["delay_min"])
        pl = fmt_pl(r["platform"], r["platform_sched"], r["platform_changed"])
        cncl = " [CANCELLED]" if r["cancelled"] else ""
        print(f"  {t_s} {d:5} | {r['train']:14} | {r['direction']:28} | {pl}{cncl}")
        for al in r.get("alerts", [])[:2]:
            print(f"      ! [{al['kind']}] {al['head']}: {al['text'][:140]}")
    return 0


# ---------------------------------------------------------------------------
# Command: disruptions
# ---------------------------------------------------------------------------

def cmd_disruptions(args: argparse.Namespace) -> int:
    kws: list[str] = []
    if args.corridor:
        preset_name = args.corridor.lower()
        if preset_name not in CORRIDOR_PRESETS:
            raise ValueError(f"Unknown corridor '{preset_name}'. Available: {', '.join(sorted(CORRIDOR_PRESETS))}")
        preset_countries, preset_kws = CORRIDOR_PRESETS[preset_name]
        countries = set(preset_countries)
        kws.extend(preset_kws)
    elif args.countries:
        raw = [c.strip().upper() for c in args.countries.split(",") if c.strip()]
        countries = set(disruption_countries()) if "ALL" in raw else set(raw)
    elif args.source and args.source != "all":
        countries = {args.source.upper()}
    else:
        countries = {"NL", "DE", "AT"} if not args.all_europe else set(disruption_countries())

    if args.query:
        kws.extend([q.strip() for q in args.query.split(",") if q.strip()])

    items, errors = gather_disruptions(
        countries=countries,
        hours=args.hours,
        include_works=args.include_works,
        keywords=kws or None,
    )

    if args.json:
        print(json.dumps({"countries": sorted(countries), "count": len(items), "errors": errors, "disruptions": items}, indent=2, ensure_ascii=False))
        return 0

    scope = f"corridor:{args.corridor}" if args.corridor else ",".join(sorted(countries))
    print(f"Disruptions ({scope}, window={args.hours}h) — {len(items)} items")
    for err in errors:
        print(f"  [SOURCE ERROR] {err}")
    if not items:
        print("  No matching disruptions found.")
        return 0
    for it in items[: args.limit]:
        print(f"  [{it['severity']:4}] [{it['source']:13}] {it['title'][:110]}")
        body = it["text"]
        if body and body != it["title"]:
            print(f"         {body[:200]}")
    if len(items) > args.limit:
        print(f"  ... ({len(items) - args.limit} more; pass --limit or --query to narrow)")
    return 0


# ---------------------------------------------------------------------------
# Command: watch (auto-country European cron trip monitor)
# ---------------------------------------------------------------------------

def _parse_inline_leg(spec: str) -> dict[str, str]:
    if ":" not in spec or "->" not in spec:
        raise ValueError(f"Invalid --leg '{spec}'. Expected 'TRAIN:From->To'")
    train, route = spec.split(":", 1)
    frm, to = route.split("->", 1)
    return {"train": train.strip(), "from": frm.strip(), "to": to.strip()}


def cmd_watch(args: argparse.Namespace) -> int:
    cfg: dict[str, Any] = json.loads(Path(args.config).read_text(encoding="utf-8")) if args.config else {}

    name = cfg.get("name") or args.name or "rail-watch"
    date_str = parse_user_when(args.date or cfg.get("date")).strftime("%Y%m%d") if (args.date or cfg.get("date")) else now_local().strftime("%Y%m%d")

    th = cfg.get("thresholds") or {}
    warn_delay = int(th.get("warn_delay_min", 10))
    crit_delay = int(th.get("crit_delay_min", 25))
    min_transfer = int(th.get("min_transfer_min", 10))
    tight_transfer = int(th.get("tight_transfer_min", 15))

    legs_cfg = list(cfg.get("legs") or [])
    for spec in args.leg or []:
        legs_cfg.append(_parse_inline_leg(spec))

    rescue_to = cfg.get("rescue_to") or (legs_cfg[-1]["to"] if legs_cfg else None)

    findings: list[dict[str, Any]] = []
    leg_results: list[dict[str, Any]] = []
    rescues: list[dict[str, Any]] = []
    detected_countries: set[str] = set()

    def add_finding(sev: str, code: str, msg: str, fp: str) -> None:
        findings.append({"severity": sev, "code": code, "message": msg, "fingerprint": fp})

    # 1. Inspect booked legs & auto-detect countries traversed
    for idx, lcfg in enumerate(legs_cfg):
        tname = lcfg["train"]
        try:
            tdata = hafas.fetch_train(tname, date_str, from_station=lcfg.get("from"), to_station=lcfg.get("to"))
        except Exception as e:
            add_finding("CRIT", "TRAIN_LOOKUP_FAILED", f"Leg {idx+1} ({tname}): {e}", f"err:{tname}")
            leg_results.append({"train": tname, "error": str(e)})
            continue

        s_from = match_stop(tdata["stops"], lcfg["from"])
        s_to = match_stop(tdata["stops"], lcfg["to"])

        # Collect countries for all stops between s_from and s_to
        if s_from and s_to:
            i0, i1 = tdata["stops"].index(s_from), tdata["stops"].index(s_to)
            segment = tdata["stops"][min(i0, i1) : max(i0, i1) + 1]
        else:
            segment = tdata["stops"]
        for st in segment:
            cc = eva_to_country(st.get("extId"))
            if cc:
                detected_countries.add(cc)

        dep_sched = datetime.fromisoformat(s_from["dep_sched"]) if (s_from and s_from["dep_sched"]) else None
        dep_rt = datetime.fromisoformat(s_from["dep_rt"]) if (s_from and s_from["dep_rt"]) else None
        arr_sched = datetime.fromisoformat(s_to["arr_sched"]) if (s_to and s_to["arr_sched"]) else None
        arr_rt = datetime.fromisoformat(s_to["arr_rt"]) if (s_to and s_to["arr_rt"]) else None
        dep_d = s_from["dep_delay_min"] if s_from else None
        arr_d = s_to["arr_delay_min"] if s_to else None
        dep_pl = s_from["platform"] if s_from else None
        dep_pl_sched = s_from["platform_sched"] if s_from else None
        dep_pl_chg = s_from["platform_changed"] if s_from else False
        arr_pl = s_to["platform"] if s_to else None
        arr_pl_sched = s_to["platform_sched"] if s_to else None
        arr_pl_chg = s_to["platform_changed"] if s_to else False

        cancelled = (
            tdata["cancelled"]
            or (s_from is not None and s_from["dep_cancelled"])
            or (s_to is not None and s_to["arr_cancelled"])
        )

        rt_sources: set[str] = set()
        if dep_rt is not None or arr_rt is not None:
            rt_sources.add("hafas")

        # Fallback to Transitous GTFS-RT when HAFAS lacks live RT (e.g. domestic NS / regional operators)
        if not cancelled and s_from and s_to:
            dest_hint = tdata["stops"][-1]["station"] if tdata["stops"] else lcfg["to"]
            if dep_rt is None and dep_sched is not None:
                try:
                    trt = transitous.lookup_stop_rt(s_from["station"], dep_sched, tdata["train"], is_arrival=False, dest_hint=dest_hint)
                    if trt:
                        dep_rt = trt["rt"]
                        dep_d = trt["delay_min"]
                        if trt["platform"]:
                            dep_pl = trt["platform"]
                            dep_pl_sched = trt["platform_sched"] or dep_pl_sched
                            dep_pl_chg = dep_pl_chg or trt["platform_changed"]
                        cancelled = cancelled or trt["cancelled"]
                        rt_sources.add("transitous")
                except Exception:
                    pass
            if arr_rt is None and arr_sched is not None:
                try:
                    trt = transitous.lookup_stop_rt(s_to["station"], arr_sched, tdata["train"], is_arrival=True, dest_hint=dest_hint)
                    if trt:
                        arr_rt = trt["rt"]
                        arr_d = trt["delay_min"]
                        if trt["platform"]:
                            arr_pl = trt["platform"]
                            arr_pl_sched = trt["platform_sched"] or arr_pl_sched
                            arr_pl_chg = arr_pl_chg or trt["platform_changed"]
                        cancelled = cancelled or trt["cancelled"]
                        rt_sources.add("transitous")
                except Exception:
                    pass

        has_rt = dep_rt is not None or arr_rt is not None
        lr = {
            "train": tdata["train"],
            "from": s_from["station"] if s_from else lcfg["from"],
            "to": s_to["station"] if s_to else lcfg["to"],
            "live": has_rt,
            "rt_source": "+".join(sorted(rt_sources)) if rt_sources else None,
            "dep_sched": dep_sched.isoformat() if dep_sched else None,
            "dep_rt": dep_rt.isoformat() if dep_rt else None,
            "dep_delay_min": dep_d,
            "dep_platform": dep_pl,
            "dep_platform_sched": dep_pl_sched,
            "dep_platform_changed": dep_pl_chg,
            "arr_sched": arr_sched.isoformat() if arr_sched else None,
            "arr_rt": arr_rt.isoformat() if arr_rt else None,
            "arr_delay_min": arr_d,
            "arr_platform": arr_pl,
            "arr_platform_sched": arr_pl_sched,
            "arr_platform_changed": arr_pl_chg,
            "cancelled": cancelled,
            "alerts": tdata["alerts"],
            "_dep_sched_dt": dep_sched,
            "_arr_sched_dt": arr_sched,
            "_dep_eff": dep_rt or dep_sched,
            "_arr_eff": arr_rt or arr_sched,
        }
        leg_results.append(lr)

        if not s_from or not s_to:
            missing = [x for x, s in ((lcfg["from"], s_from), (lcfg["to"], s_to)) if not s]
            add_finding("CRIT", "STOP_NOT_FOUND", f"{tdata['train']} does not match stop(s): {', '.join(missing)}", f"nostop:{tdata['train']}:{'-'.join(missing)}")
        elif cancelled:
            add_finding("CRIT", "CANCELLED", f"{tdata['train']} ({lr['from']} -> {lr['to']}) CANCELLED", f"cncl:{tdata['train']}")
        else:
            max_d = max([d for d in (dep_d, arr_d) if d is not None], default=0)
            bucket = (max_d // 10) * 10
            if max_d >= crit_delay:
                add_finding("CRIT", "MAJOR_DELAY", f"{tdata['train']} delayed +{max_d}m (dep {fmt_delay(dep_d)}, arr {fmt_delay(arr_d)})", f"delay:{tdata['train']}:{bucket}")
            elif max_d >= warn_delay:
                add_finding("WARN", "DELAY", f"{tdata['train']} delayed +{max_d}m (dep {fmt_delay(dep_d)}, arr {fmt_delay(arr_d)})", f"delay:{tdata['train']}:{bucket}")
            if dep_pl_chg:
                add_finding("WARN", "PLATFORM_CHANGE", f"{tdata['train']} at {lr['from']}: Pl {dep_pl_sched} -> {dep_pl}", f"pl:{tdata['train']}:{dep_pl}")
            if not has_rt and dep_sched:
                now = now_local()
                win_start = dep_sched - timedelta(hours=2)
                win_end = (arr_sched or dep_sched) + timedelta(minutes=30)
                if win_start <= now <= win_end:
                    add_finding("WARN", "NO_LIVE_DATA", f"{tdata['train']} ({lr['from']} -> {lr['to']}): no live RT prognosis (status unknown, scheduled only)", f"nort:{tdata['train']}")

        for al in tdata["alerts"]:
            if al["kind"] == "HIM":
                add_finding("WARN", "TRAIN_HIM", f"{tdata['train']} alert: {al['head']} — {al['text'][:140]}", f"him:{tdata['train']}:{al['head'][:40]}")

    # 2. Check interchanges & auto-rescue on broken transfers
    for i in range(len(leg_results) - 1):
        a, b = leg_results[i], leg_results[i + 1]
        if "error" in a or "error" in b:
            continue
        arr_eff, dep_eff = a.get("_arr_eff"), b.get("_dep_eff")
        arr_sched, dep_sched = a.get("_arr_sched_dt"), b.get("_dep_sched_dt")
        if arr_eff and dep_eff:
            margin = int(round((dep_eff - arr_eff).total_seconds() / 60))
            sched_margin = int(round((dep_sched - arr_sched).total_seconds() / 60)) if (arr_sched and dep_sched) else margin
            shrank = margin < sched_margin
            crit_floor = min(min_transfer, max(4, sched_margin - 2))
            if a["cancelled"] or b["cancelled"] or margin < 0 or (shrank and margin < crit_floor) or margin <= 3:
                status = "MISSED" if margin < 0 else "BROKEN"
                add_finding("CRIT", "TRANSFER_BROKEN", f"Transfer at {a['to']} ({a['train']} -> {b['train']}): {margin}m left (sched {sched_margin}m, {status})", f"xfer:{a['to']}:{status}")
                if rescue_to and not args.no_rescue:
                    try:
                        opts = hafas.rescue_routes(a["to"], rescue_to, arr_eff + timedelta(minutes=5))
                        if opts:
                            rescues.append({"from": a["to"], "to": rescue_to, "after": fmt_hm(arr_eff), "options": opts})
                    except Exception:
                        pass
            elif shrank and margin < tight_transfer:
                add_finding("WARN", "TRANSFER_TIGHT", f"Tight transfer at {a['to']} ({a['train']} -> {b['train']}): {margin}m left (sched {sched_margin}m)", f"xfer:{a['to']}:tight")

    if legs_cfg and leg_results and leg_results[0].get("cancelled") and rescue_to and not rescues and not args.no_rescue:
        dep_t = leg_results[0].get("_dep_eff") or now_local()
        try:
            opts = hafas.rescue_routes(leg_results[0]["from"], rescue_to, dep_t)
            if opts:
                rescues.append({"from": leg_results[0]["from"], "to": rescue_to, "after": fmt_hm(dep_t), "options": opts})
        except Exception:
            pass

    # 3. Country-aware corridor disruption sweep
    if args.countries:
        countries = {c.strip().upper() for c in args.countries.split(",") if c.strip()}
    elif cfg.get("countries") or cfg.get("sources"):
        countries = {c.upper() for c in (cfg.get("countries") or cfg.get("sources"))}
    elif detected_countries:
        countries = detected_countries
    else:
        countries = {"NL", "DE", "AT"}

    corridor_kws = cfg.get("corridor_keywords")
    if corridor_kws is None and legs_cfg:
        derived = []
        for l in legs_cfg:
            for st in (l["from"], l["to"]):
                tok = re.split(r"[\s(\-/]+", st.strip())[0]
                if len(tok) >= 3:
                    derived.append(tok)
        corridor_kws = list(dict.fromkeys(derived))

    if not args.no_disruptions:
        disruptions, src_errors = gather_disruptions(
            countries=countries,
            hours=int(cfg.get("disruption_hours", 24)),
            include_works=bool(cfg.get("include_works", False)),
            keywords=corridor_kws,
        )
        for d in disruptions:
            sev = "CRIT" if d["severity"] == "CRIT" else "WARN"
            add_finding(sev, "CORRIDOR_DISRUPTION", f"[{d['source']}] {d['title']}", f"dis:{d['id']}")
        for e in src_errors:
            add_finding("WARN", "SOURCE_ERROR", f"Feed error: {e}", f"srcerr:{e[:30]}")

    for lr in leg_results:
        for k in ("_dep_eff", "_arr_eff", "_dep_sched_dt", "_arr_sched_dt"):
            lr.pop(k, None)

    severities = {f["severity"] for f in findings}
    if "CRIT" in severities:
        overall, exit_code = "CRIT", 3
    elif "WARN" in severities:
        overall, exit_code = "WARN", 2
    else:
        overall, exit_code = "OK", 0

    current_fps = sorted({f["fingerprint"] for f in findings})
    changed, new_fps, recovered = True, set(current_fps), False
    if args.state:
        sp = Path(args.state)
        prev_fps, prev_overall = [], "OK"
        if sp.exists():
            try:
                prev = json.loads(sp.read_text(encoding="utf-8"))
                prev_fps = prev.get("fingerprints", [])
                prev_overall = prev.get("overall", "OK")
            except Exception:
                pass
        new_fps = set(current_fps) - set(prev_fps)
        recovered = prev_overall != "OK" and overall == "OK"
        changed = bool(new_fps) or recovered or (overall != prev_overall and overall != "OK")
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(json.dumps({"updated_at": now_local().isoformat(), "overall": overall, "fingerprints": current_fps}, indent=2), encoding="utf-8")

    if args.only_changes and not changed:
        return 0

    payload = {
        "name": name,
        "checked_at": now_local().isoformat(),
        "date": date_str,
        "countries": sorted(countries),
        "overall": overall,
        "changed": changed,
        "recovered": recovered,
        "findings": findings,
        "legs": leg_results,
        "rescues": rescues,
    }
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return exit_code

    tag = f"{overall} (RECOVERED)" if recovered else overall
    cc_lbl = ",".join(sorted(countries))
    print(f"[{tag}] {name}  ({date_str}, checked {now_local().strftime('%H:%M')}, feeds: {cc_lbl})")
    if leg_results:
        for idx_l, lr in enumerate(leg_results):
            if "error" in lr:
                print(f"  {idx_l+1}. [ERR] {lr['train']}: {lr['error']}")
                continue
            ds = fmt_hm(datetime.fromisoformat(lr["dep_sched"])) if lr["dep_sched"] else "--:--"
            as_ = fmt_hm(datetime.fromisoformat(lr["arr_sched"])) if lr["arr_sched"] else "--:--"
            dd = f" {fmt_delay(lr['dep_delay_min'])}" if lr["dep_delay_min"] is not None else ""
            ad = f" {fmt_delay(lr['arr_delay_min'])}" if lr["arr_delay_min"] is not None else ""
            dpl = fmt_pl(lr.get("dep_platform"), lr.get("dep_platform_sched"), lr.get("dep_platform_changed", False))
            apl = fmt_pl(lr.get("arr_platform"), lr.get("arr_platform_sched"), lr.get("arr_platform_changed", False))
            dpl_s = f" ({dpl})" if dpl else ""
            apl_s = f" ({apl})" if apl else ""
            cncl = "  [CANCELLED]" if lr["cancelled"] else ("" if lr.get("live", True) else "  [no live RT]")
            print(f"  {idx_l+1}. {ds}{dd} {lr['from']}{dpl_s} -> {as_}{ad} {lr['to']}{apl_s}  [{lr['train']}]{cncl}")
            if idx_l < len(leg_results) - 1 and "error" not in leg_results[idx_l + 1]:
                nxt = leg_results[idx_l + 1]
                a_t = datetime.fromisoformat(lr["arr_rt"] or lr["arr_sched"]) if (lr.get("arr_rt") or lr.get("arr_sched")) else None
                b_t = datetime.fromisoformat(nxt["dep_rt"] or nxt["dep_sched"]) if (nxt.get("dep_rt") or nxt.get("dep_sched")) else None
                if a_t and b_t:
                    m = int(round((b_t - a_t).total_seconds() / 60))
                    pl_hint = ""
                    if lr.get("arr_platform") and nxt.get("dep_platform"):
                        pl_hint = (
                            f", same Pl {lr['arr_platform']}"
                            if lr["arr_platform"] == nxt["dep_platform"]
                            else f", Pl {lr['arr_platform']} -> {nxt['dep_platform']}"
                        )
                    print(f"     ↳ {fmt_wait(m)} wait at {lr['to']}{pl_hint}")

    if findings:
        print("\nAlerts:")
        for f in findings:
            mark = " *NEW*" if (args.state and f["fingerprint"] in new_fps) else ""
            print(f"  [{f['severity']:4}] {f['message']}{mark}")
    else:
        print("\nAll checked trains & corridor feeds look clean.")

    if rescues:
        print("\nRescue options:")
        for r in rescues:
            print(f"  From {r['from']} -> {r['to']} (after {r['after']}):")
            for oi, opt in enumerate(r["options"], 1):
                print(f"    {oi}. ({opt['changes']} chg) " + "  |  ".join(opt["legs"]))
    return exit_code


# ---------------------------------------------------------------------------
# Command: providers
# ---------------------------------------------------------------------------

def cmd_providers(args: argparse.Namespace) -> int:
    core = [
        {"name": "hafas", "scope": "Pan-EU", "capabilities": ["plan", "train", "board"], "auth": "none", "notes": "ÖBB HAFAS; live RT for DE/AT + cross-border"},
        {"name": "transitous", "scope": "Pan-EU (30+ countries)", "capabilities": ["plan", "board"], "auth": "none", "notes": "MOTIS GTFS + GTFS-RT; domestic RT across Europe"},
    ]
    adapters = [
        {
            "country": a.code,
            "provider": a.provider,
            "capabilities": [c for c, fn in (("disruptions", a.disruptions), ("board", a.board)) if fn is not None],
            "auth": "none",
            "description": a.description,
        }
        for a in ADAPTERS.values()
    ]
    if args.json:
        print(json.dumps({"core": core, "adapters": adapters, "corridors": sorted(CORRIDOR_PRESETS)}, indent=2, ensure_ascii=False))
        return 0

    print("Core engines:")
    for c in core:
        print(f"  {c['name']:12} | {c['scope']:22} | {', '.join(c['capabilities']):20} | {c['notes']}")
    print("\nCountry adapters (auto-selected in `watch` and `board --engine auto`):")
    for a in adapters:
        print(f"  {a['country']:4} | {a['provider']:36} | {', '.join(a['capabilities']):18} | {a['description']}")
    print(f"\nNamed corridors (`disruptions --corridor <name>`): {', '.join(sorted(CORRIDOR_PRESETS))}")
    return 0


# ---------------------------------------------------------------------------
# CLI parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rail.py", description="Pan-European rail planner, live tracker & disruption monitor")
    sub = p.add_subparsers(dest="cmd", required=True)

    # plan
    sp = sub.add_parser("plan", help="Plan a journey with live delays & transfer risk")
    sp.add_argument("origin", help="Origin station")
    sp.add_argument("destination", help="Destination station")
    sp.add_argument("--at", help="Time (YYYY-MM-DDTHH:MM, YYYY-MM-DD, or HH:MM; default now)")
    sp.add_argument("--arrive-by", action="store_true", help="Treat --at as desired arrival time")
    sp.add_argument("--via", help="Force routing via station (HAFAS)")
    sp.add_argument("--min-transfer", type=int, help="Minimum transfer time in minutes (HAFAS)")
    sp.add_argument("--direct", action="store_true", help="Direct trains only (HAFAS)")
    sp.add_argument("--high-speed", action="store_true", help="High-speed / long-distance only")
    sp.add_argument("--engine", choices=["hafas", "transitous"], default="hafas", help="Routing engine (default hafas)")
    sp.add_argument("--results", type=int, default=4, help="Number of itineraries (default 4)")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_plan)

    # train
    st = sub.add_parser("train", help="Track a specific train stop-by-stop")
    st.add_argument("query", help="Train name/number (e.g. 'ICE 121', 'RJX 65', 'NJ 40421')")
    st.add_argument("--date", help="Date YYYY-MM-DD (default today)")
    st.add_argument("--from", dest="from_station", help="Disambiguate by boarding/origin station")
    st.add_argument("--to", dest="to_station", help="Disambiguate by alighting/destination station")
    st.add_argument("--stop", help="Filter stops by substring")
    st.add_argument("--list", action="store_true", help="List all matching trains across Europe")
    st.add_argument("--json", action="store_true")
    st.set_defaults(func=cmd_train)

    # board
    sb = sub.add_parser("board", help="Live station departure/arrival board")
    sb.add_argument("station", help="Station name or EVA ID")
    sb.add_argument("--type", choices=["dep", "arr"], default="dep")
    sb.add_argument("--at", help="Time (default now)")
    sb.add_argument("--limit", type=int, default=12)
    sb.add_argument("--long-distance", action="store_true", help="Long-distance trains only")
    sb.add_argument("--engine", choices=["auto", "hafas", "transitous", "irail", "opendata-ch"], default="auto")
    sb.add_argument("--json", action="store_true")
    sb.set_defaults(func=cmd_board)

    # disruptions
    sd = sub.add_parser("disruptions", help="Unified disruption sweep across European country adapters")
    sd.add_argument("--countries", help="Comma-separated ISO codes (e.g. 'NL,DE,AT,FR,HU,BE,NO,ES,IT' or 'all')")
    sd.add_argument("--all-europe", action="store_true", help="Query every registered European disruption adapter")
    sd.add_argument("--source", help="Single country code alias (backwards-compatible with nl/de/at/all)")
    sd.add_argument("--corridor", nargs="?", const="nl-at", help=f"Named corridor preset ({', '.join(sorted(CORRIDOR_PRESETS))}; default nl-at)")
    sd.add_argument("--query", help="Comma-separated station/line/keyword filter")
    sd.add_argument("--hours", type=int, default=24, help="DB rolling window in hours (default 24)")
    sd.add_argument("--include-works", action="store_true", help="Include planned engineering works")
    sd.add_argument("--limit", type=int, default=25)
    sd.add_argument("--json", action="store_true")
    sd.set_defaults(func=cmd_disruptions)

    # watch
    sw = sub.add_parser("watch", help="Cron-friendly trip & corridor monitor (exit 0=OK, 2=WARN, 3=CRIT)")
    sw.add_argument("--config", help="Path to watch JSON config")
    sw.add_argument("--name", help="Label for this check")
    sw.add_argument("--date", help="Travel date YYYY-MM-DD (default today)")
    sw.add_argument("--leg", action="append", help="Inline leg 'TRAIN:From->To' (repeatable)")
    sw.add_argument("--countries", help="Override auto-detected disruption countries (e.g. 'NL,DE,AT')")
    sw.add_argument("--state", help="State file path for cron diffing")
    sw.add_argument("--only-changes", action="store_true", help="Stay silent & exit 0 if nothing new/worsened")
    sw.add_argument("--no-disruptions", action="store_true", help="Skip corridor disruption sweep")
    sw.add_argument("--no-rescue", action="store_true", help="Skip auto-rescue routing on broken legs")
    sw.add_argument("--json", action="store_true")
    sw.set_defaults(func=cmd_watch)

    # providers
    spr = sub.add_parser("providers", help="List core engines, country adapters, and corridor presets")
    spr.add_argument("--json", action="store_true")
    spr.set_defaults(func=cmd_providers)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        return args.func(args)
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
