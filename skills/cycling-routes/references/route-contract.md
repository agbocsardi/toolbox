# Brief and output contract

All coordinates are `[latitude, longitude]`. Supply exact locations privately, never add home constants to code/fixtures.

Example (public, illustrative coordinates; not a preselected ride):

```json
{
  "name": "Riverside ride",
  "mode": "a_to_b",
  "start": [52.0, 4.0],
  "end": [52.02, 4.02],
  "profile": "gravel",
  "scenic": true,
  "night": false,
  "stops": [],
  "via": []
}
```

- `mode`: `a_to_b` or `loop`. A loop needs `distance_km` (1–200); `end` then equals `start`.
- `profile`: `paved` (default) or `gravel`. Gravel means easy, non-technical gravel/compacted with paved connections, not an obligatory gravel percentage.
- `strict_paved`: false by default. True excludes unknown and unpaved materials; paving stones/cobbles still count as paved, with a comfort penalty.
- `scenic`, `night`: booleans, false by default.
- `stops`: ordered objects with `name` and `coord`. These are explicitly included stops, not suggestions. Checkpoint is on the snapped route location; recorded requested coordinate/snap distance describes the unresolved final approach.
- `via`: at most 8 ordered shaping coordinates, visited after included stops in the current v1 interface. For interleaved stop/shaping order, plan/review separate legs rather than pretending the interface supports it. These never become checkpoints. Scenic detours through them still count against the direct baseline.
- `max_detour_percent`: 15 by default. Above 15 only for an explicitly changed user brief. Actual path distance, not cost. Baseline excludes extra scenic stops/vias and uses the same surface/night preferences/endpoints.
- `distance_tolerance`: .10 default (loop ±10%); use a tighter range when requested, never silently widen after search failure.
- `max_dark_run_m`, `max_unknown_lighting_run_m`: optional hard run limits for night rides. Without them lighting is a preference, not a hard guarantee.
- `search_seconds`: 90 default, 180 maximum. `max_candidates`: 24 default, 60 maximum. `repair_attempts`: 12 default, 30 maximum. `seed`: 42. Bounded heuristic search is not global optimality.
- `max_snap_m`: 250 default, 500 maximum. Distances reported; no invented rideable connector. Review a substantial snap rather than treating 250 m as an acceptable hidden walk.

Per-run files: brief.json, network.json, source.json, route.json, map.png, route.gpx, validation.json. Planning saves the selected route before external elevation calls. `finish` resumes exports; `render` rerenders; `validate` is offline.

The route record stores original directed graph segments, coordinates, per-segment tags/classification, exact metric definitions/results, selected baseline segments, snaps, included stop positions, terrain-source elevations/provenance, scene reasons, candidate OSM stop suggestions and warnings. Suggestions never appear as GPX waypoints.

Metrics:
- Turn estimate: ~12 m heading windows, >=35° with junction/street-change or >=55° bend, close same-road nonjunction bends merged within 25 m. Nearby actual junctions remain distinct. Not COROS's turn count.
- Crossings/signals/rail crossings: explicit OSM node tags; separate potential-road-conflict estimate for shared junctions with other motor roads. Counts are not a complete traffic-safety inventory. No line-intersection railway crossing guesses.
- Repetition: repeated length of each physical `(unordered node pair, OSM way)` across the whole ride, including reverse direction.
- Surface distance: smooth_paved / paving / gravel / other_unpaved / unknown. Paving includes cobbles; unknown never promoted from highway class or tracktype.
- Lighting: yes/no/unknown distance, plus longest continuous run; closed-loop seam handled.
- Scene reasons: lengths near mapped landscape/major roads/industry, explicitly labelled proximity proxies. No claim of objective scenic quality or verified views. Area containment and boundary proximity are bounded; multipolygon relation interiors are not resolved in v1.

Routing uses arrival-state search, degree-two compression, smoothed-turn estimates and local repair. OSM © contributors, ODbL: https://www.openstreetmap.org/copyright

Limitations: common node-via OSM turn restrictions supported; conditional and via-way restrictions flagged but not fully interpreted. Date-specific rules, current closures, exhaustive country-specific access defaults, routing ferries and automatic cute-town scoring are outside v1. Graph compression retains original geometry/control nodes. Scoped public Overpass fetch is at most 36 tiles; large/partial areas fail visibly. No automatic second fetch expansion; if network boundary prevents a route, explicitly expand/reprovide coverage, rather than reinterpret failure as no real route.
