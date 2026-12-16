---
name: cycling-routes
description: "Use when planning or improving a cycling route, loop, scenic ride or easy-gravel ride, or creating a cycling GPX and map. Not for analysing recorded rides or scheduling workouts."
---

# Cycling routes

Use the bundled Python pipeline; use judgement for the rider's brief and route choices. See `README.md` for commands and `references/route-contract.md` for the JSON brief and limitations. Resolve paths relative to this skill directory according to the host agent's conventions.

1. Establish loop or A-to-B, endpoints, distance, paved/easy gravel, daylight, scenery and explicitly included stops. Clarify uncertain locations. Coordinate data and resulting GPX files are sensitive: ask before sharing and do not publish them.
2. Write a private brief, run `scripts/route.py plan`, and inspect the outputs. A fresh online plan queries Overpass and OpenTopoData with coordinates; tell the user before sending sensitive locations to external services. For offline OSM data and elevation inputs see the README. If Overpass is unavailable, the local PBF planner is an experimental alternative; it does not fetch or fabricate elevation.
3. Honour constraints without silently relaxing them. A bounded search failing does not prove no route exists. Surface and lighting data can be unknown; proximity is not proof of scenery, safety or a view. Do not claim access or closures have been checked.
4. Check `validation.json` before claiming the main pipeline's export consistency and visually inspect `map.png`. The experimental local PBF planner produces a different, elevation-free GPX and summary; consult its own output. GPX validation does not guarantee a navigation device will create turn instructions.
5. Report distance, surface/lighting uncertainty, chosen stops and material caveats. Only selected stops become GPX waypoints; shaping points do not. Never claim access, safety or app compatibility was verified when it was not.
