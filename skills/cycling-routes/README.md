# Cycling routes

An experimental cycling route planner and agent skill. It builds A-to-B rides and loops using OpenStreetMap data, with paved/easy-gravel preferences, optional scenic and lighting constraints, a GPX track, a map preview and validation output.

## Run

Install [uv](https://docs.astral.sh/uv/) and use Python 3.11 or newer. From this directory:

```sh
uv run scripts/route.py --help
uv run scripts/route.py test
uv run scripts/route.py plan --brief /path/to/brief.json --out /path/to/new-run
```

See [the brief contract](references/route-contract.md) for a sample JSON brief and all fields. Use a new output directory; `finish`, `render` and `validate` can resume or inspect a saved run. `uv` installs the script's declared Python dependencies. Planning may take several minutes.

The main pipeline queries Overpass for OpenStreetMap data and OpenTopoData for elevation. **Both receive geographic coordinates**; output files and caches also contain route locations. Keep home and trip data private. Planning can instead use a suitable existing OSM JSON extract with `--network` and a covering GPX elevation source with `--elevation-gpx`.

An experimental fully local alternative reads a regional `.osm.pbf` extract:

```sh
uv run scripts/route_local.py --pbf /path/to/region.osm.pbf --brief /path/to/brief.json --out /path/to/new-run
```

The PBF must cover the entire route corridor. This alternative does not query Overpass or elevation services; its GPX has no elevation and its outputs differ from the main pipeline.

## Limits

OSM may have missing or stale access, surface, lighting and restriction data. The planner does not verify current closures, safety or conditions. Scenic scores are mapped proximity proxies, not guarantees of a pleasant ride. Bounded search may miss a feasible route. Check the output and inspect the map; validate GPX compatibility in your own navigation app. GPX validation does not prove that an app will create turn-by-turn directions.

Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), ODbL. The software is licensed under the repository's MIT licence.

## Agent use

Copy or install this directory in your agent's skill location. `SKILL.md` describes the workflow; adapt execution and file-delivery instructions to your agent. Review the code and data sources before use.
