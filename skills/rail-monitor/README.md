# Rail Monitor

Plan routes, inspect individual trains and live station boards, sweep national disruption feeds, and run multi-leg journey health checks across Europe. The bundled Python CLI runs standalone without an AI agent; [`SKILL.md`](SKILL.md) describes how an agent can use it.

## Architecture

`scripts/rail.py` uses a **core + country-adapter** design (`scripts/rail_lib/`), all without API keys or accounts:

- **Core engines**
  - **ÖBB HAFAS** (`hafas`, default): pan-European routing, train lookup/stop tracking, station boards, and live real-time data for DE/AT long-distance and cross-border trains.
  - **DB IRIS** (`db-iris`): official German & cross-border station real-time XML (`iris.noncd.db.de`) covering all German operators (including regional/private operators) with live times, platform changes, cancellations, and delay reason codes.
  - **Transitous / MOTIS** (`transitous`): pan-European GTFS + GTFS-RT routing and live stop times across 30+ European countries (automatic live fallback where HAFAS/IRIS lack RT; filters out `NO_RT_DATA` and untrusted `PROPAGATED` arrival estimates when origin RT is missing).
- **Country adapters** (auto-selected in `watch` by traversed stop countries and in `board --engine auto`)
  - `NL` — Rijdende Treinen (NS disruptions & engineering works)
  - `DE` — DB InfraGO `strecken-info.de` (live German track faults & optional closures)
  - `AT` — ÖBB HAFAS HIM (Austrian & cross-border alerts)
  - `BE` — iRail (NMBS/SNCB disruptions & live station boards)
  - `FR` — SNCF Voyageurs SIRI-SX via `transport.data.gouv.fr` (live French TGV/IC/TER disruptions)
  - `CH` — Swiss OpenData `transport.opendata.ch` (SBB live station boards)
  - `HU` — MÁVinform RSS (Hungarian MÁV disruption alerts)
  - `NO` — Entur SIRI-SX (Norwegian rail situations)
  - `ES` — Renfe GTFS-RT (Spanish rail service alerts)
  - `IT` — Trenitalia ViaggiaTreno (Italian infomobilità news)

Run `uv run scripts/rail.py providers` to list all active engines, country adapters, and corridor presets.

## Requirements

Only [uv](https://docs.astral.sh/uv/) and an internet connection — `uv` automatically manages Python 3.11+ and the script's declared dependencies (`websockets`).

## Quickstart

From this directory:

```sh
uv run scripts/rail.py --help
uv run scripts/rail.py providers
uv run scripts/rail.py plan "Amsterdam Centraal" "Wien Hbf" --at "2030-01-15T08:00"
uv run scripts/rail.py plan "Paris Nord" "Bruxelles Midi" --engine transitous
uv run scripts/rail.py train "ICE 121" --date 2030-01-15 --from "Amsterdam Centraal"
uv run scripts/rail.py board "Frankfurt(Main)Hbf" --long-distance
uv run scripts/rail.py board "Bruxelles Midi"
uv run scripts/rail.py board "Zürich HB"
uv run scripts/rail.py disruptions --corridor nl-at
uv run scripts/rail.py disruptions --countries NL,DE,AT,HU --json
```

### Multi-leg journey health check (`watch`)

Copy `examples/watch-config.example.json` outside the repository, edit the date, legs, and thresholds for your own trip, then run:

```sh
uv run scripts/rail.py watch --config /path/to/your-trip.json
uv run scripts/rail.py watch --config /path/to/your-trip.json --state /tmp/rail-watch.json --only-changes --json
```

`watch` inspects each configured leg, computes effective transfer margins (comparing live vs. scheduled buffers so tight-by-design transfers do not false-alarm while on time), auto-selects disruption adapters for the countries your stops pass through, and suggests recovery routes if a leg is cancelled or a connection breaks.

`watch` performs **one check**, not continuous monitoring. Exit codes:

- `0`: OK (or unchanged when `--only-changes` is used)
- `2`: Warning findings (moderate delay, tightened transfer, platform change, corridor notice)
- `3`: Critical findings (cancellation, broken/missed connection, major delay, severe disruption)
- `1`: Runtime or configuration error

A cron job or scheduler must treat exit codes `2` and `3` as findings, not process failures.

## Data and limitations

- Public upstream feeds have varying real-time coverage and may change or fail without notice. Always inspect response errors: a failed feed or missing live prognosis is **unknown**, not confirmation that a train is on time.
- Confirm critical platform changes, cancellations, and ticket rules directly with the operating railway.
- The bundled `examples/watch-config.example.json` is an illustrative template, not a verified timetable.
- `watch` rechecks every configured leg, including past legs. `--state --only-changes` updates observation state before any external notification is sent (it is not a delivery guarantee), and a corrupt state file resets cleanly.
- See [`SKILL.md`](SKILL.md) for agent-specific guidance and optional browser-fallback tips.

## Agent use

Copy or symlink the `rail-monitor` directory into your agent's skills directory (following the Agent Skills layout). Review the instructions and scripts before running them. No account or API key is required for the CLI's public feeds.
