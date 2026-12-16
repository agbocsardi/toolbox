# Toolbox

A collection of small tools and agent skills. Each lives in its own folder and has its own instructions.

Everything here is built around [uv](https://docs.astral.sh/uv/) — the only thing you need installed on your machine is `uv` (it handles Python versions and script dependencies automatically).

| Tool | What it does | Requirements |
| --- | --- | --- |
| [rail-monitor](skills/rail-monitor/) | Plan routes, check live trains/boards, sweep national disruptions, and run multi-leg journey checks across Europe. | [uv](https://docs.astral.sh/uv/), internet |
| [cycling-routes](skills/cycling-routes/) | Plan cycling routes and export a GPX track and map preview. | [uv](https://docs.astral.sh/uv/); internet or local map data |
| [wiki-nearby](skills/wiki-nearby/) | Discover geotagged Wikipedia articles near a location. | [uv](https://docs.astral.sh/uv/), internet |

Skills live in `skills/`; standalone tools live in `tools/`. Read a tool's instructions and scripts before running or installing them.

Licensed under the [MIT License](LICENSE).
