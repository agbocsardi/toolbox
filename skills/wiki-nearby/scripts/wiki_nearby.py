#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "httpx",
# ]
# ///
"""wiki_nearby.py — Find interesting Wikipedia articles near a location."""

import sys
import json
import httpx
import argparse
from urllib.parse import quote

WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKI_REST = "https://en.wikipedia.org/api/rest_v1/page/summary"

HEADERS = {"User-Agent": "agbocsardi-toolbox-wiki-nearby/1.0 (https://github.com/agbocsardi/toolbox)"}


def parse_location(loc: str) -> tuple[float, float] | None:
    """Parse 'lat,lon' string from Telegram pins or user input."""
    parts = loc.strip().split(",")
    if len(parts) == 2:
        try:
            lat, lon = float(parts[0].strip()), float(parts[1].strip())
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                return (lat, lon)
        except ValueError:
            pass
    return None


def geosearch(lat: float, lon: float, radius: int = 10000, limit: int = 10) -> list[dict]:
    """Search for Wikipedia articles near coordinates."""
    resp = httpx.get(WIKI_API, params={
        "action": "query",
        "list": "geosearch",
        "gscoord": f"{lat}|{lon}",
        "gsradius": min(max(radius, 10), 10000),  # API max is 10000m
        "gslimit": min(max(limit, 1), 50),
        "format": "json",
    }, headers=HEADERS, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    if "error" in data:
        raise RuntimeError(f"Wikipedia geosearch failed: {data['error'].get('code', 'unknown')}")
    if "query" not in data or "geosearch" not in data["query"]:
        raise RuntimeError("Wikipedia geosearch returned an unexpected response")
    return data["query"]["geosearch"]


def get_summary(title: str) -> dict | None:
    """Get page summary via REST API."""
    safe_title = quote(title.replace(" ", "_"), safe="")
    resp = httpx.get(f"{WIKI_REST}/{safe_title}", headers=HEADERS, timeout=10)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return resp.json()


def wiki_nearby(
    location: str,
    radius: int = 10000,
    limit: int = 10,
) -> str:
    """Find Wikipedia articles near a location and return formatted results."""
    coords = parse_location(location)
    if not coords:
        return f"Invalid location: '{location}'. Use 'lat,lon' format (e.g. '52.5200,13.4050')."

    lat, lon = coords
    articles = geosearch(lat, lon, radius=radius, limit=limit)

    if not articles:
        return f"No Wikipedia articles found within {radius}m of {lat}, {lon}."

    lines = []
    for i, art in enumerate(articles, 1):
        title = art.get("title", "?")
        # Get summary for context
        summary = get_summary(title)
        snippet = ""
        if summary:
            desc = summary.get("description", "")
            extract = summary.get("extract", "")
            # Use description as subtitle, extract as brief summary
            if desc:
                lines.append(f"{i}. **{title}** — _{desc}_")
            else:
                lines.append(f"{i}. **{title}**")
            if extract:
                # Truncate to ~200 chars
                snippet = extract[:200].rsplit(". ", 1)[0] + "." if len(extract) > 200 else extract
                lines.append(f"   {snippet}")
            # Link
            page_url = summary.get("content_urls", {}).get("desktop", {}).get("page", "")
            if page_url:
                lines.append(f"   🔗 {page_url}")
        else:
            lines.append(f"{i}. **{title}**")

        # Distance
        dist = art.get("dist", None)
        if dist is not None:
            if dist < 1000:
                lines.append(f"   📍 {dist:.0f}m away")
            else:
                lines.append(f"   📍 {dist/1000:.1f}km away")

        lines.append("")

    return "\n".join(lines)


# ── CLI usage ──

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Find interesting Wikipedia articles near a location.")
    parser.add_argument("location", help="Location as 'lat,lon' (e.g. '52.5200,13.4050')")
    parser.add_argument("--radius", "-r", type=int, default=10000, help="Search radius in meters (max 10000, default 10000)")
    parser.add_argument("--limit", "-n", type=int, default=10, help="Max results (1–50, default 10)")

    args = parser.parse_args()
    if parse_location(args.location) is None:
        parser.error("location must be latitude,longitude within valid coordinate ranges")
    if not 10 <= args.radius <= 10000:
        parser.error("radius must be between 10 and 10000 metres")
    if not 1 <= args.limit <= 50:
        parser.error("limit must be between 1 and 50")
    print(wiki_nearby(args.location, radius=args.radius, limit=args.limit))
