# Wiki Nearby

Find English Wikipedia articles geotagged near a location, with short summaries, distances and links. Useful for exploring the history of a neighbourhood or getting context on a trip.

## Run

Install [uv](https://docs.astral.sh/uv/). From this directory:

```sh
uv run scripts/wiki_nearby.py '52.5251,13.3694' --radius 1000 --limit 5
```

The first argument is latitude,longitude. Radius is 10–10,000 metres (default 10,000); limit is 1–50 (default 10). Python 3.11+ and the script dependency are handled by uv. Internet access is required; no API key is needed.

**Privacy:** the coordinates you supply are sent to Wikipedia. Avoid sending a precise home location if you don't want to disclose it to the service. Results cover English-language geotagged articles only; they are not a complete inventory or a guarantee of current visitor information.

To use it as an agent skill, install or copy this directory into your agent's skill location and read `SKILL.md`. Wikipedia content is subject to its own licensing and attribution terms; follow the linked articles for details.
