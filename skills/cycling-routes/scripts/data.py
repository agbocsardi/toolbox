"""Bounded public-data clients and content-keyed caches. No credentials."""
import hashlib
import json
import math
import pathlib
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from graph import CLASSES, metres

OVERPASS = 'https://overpass-api.de/api/interpreter'
ELEVATION = 'https://api.opentopodata.org/v1/srtm90m'


def save(path, value):
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix+'.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+'\n')
    tmp.replace(p)


def request_json(url, fields, deadline):
    last = None
    for attempt in range(3):
        remaining = deadline-time.monotonic()
        if remaining <= 0:
            break
        req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(),
                                     headers={'User-Agent': 'CodyCyclingRoutes/1.0 (personal use)'})
        try:
            with urllib.request.urlopen(req, timeout=min(40, remaining)) as response:
                result = json.load(response)
            if result.get('remark') or result.get('status') not in (None, 'OK'):
                raise ValueError(result.get('remark', result.get('error', 'Data service rejected request')))
            return result
        except Exception as error:
            last = error
            if attempt < 2:
                time.sleep(max(0, min(1+attempt, deadline-time.monotonic())))
    raise RuntimeError(f'Public-data request failed within overall budget: {last}')


def bounds(brief):
    points = [brief['start']]+([brief['end']] if brief['mode'] == 'a_to_b' else [])+[s['coord'] for s in brief['stops']]+brief.get('via',[])
    latitude = sum(p[0] for p in points)/len(points)
    pad = max(1500, brief['distance_km']*1000/2) if brief['mode'] == 'loop' else max(2500, metres(points[0], points[1])*.18)
    dy, dx = pad/111195, pad/(111195*math.cos(math.radians(latitude)))
    return [min(p[0] for p in points)-dy, min(p[1] for p in points)-dx,
            max(p[0] for p in points)+dy, max(p[1] for p in points)+dx]


def fetch(brief, cache, seconds=150):
    root = pathlib.Path(cache)/'osm'
    root.mkdir(parents=True, exist_ok=True)
    south, west, north, east = bounds(brief)
    rows, cols = max(1, math.ceil((north-south)/.15)), max(1, math.ceil((east-west)/.2))
    if rows*cols > 36:
        raise ValueError('Requested network area exceeds 36 tiles; narrow the ride or provide an offline extract.')
    deadline = time.monotonic()+seconds
    merged, manifests = {}, []
    hw = '|'.join(sorted(CLASSES | {'motorway', 'trunk'}))
    for r in range(rows):
        for c in range(cols):
            box = (south+(north-south)*r/rows, west+(east-west)*c/cols,
                   south+(north-south)*(r+1)/rows, west+(east-west)*(c+1)/cols)
            bbox = ','.join(f'{v:.6f}' for v in box)
            extra = ''
            if brief['scenic']:
                extra = f'way["natural"~"^(wood|water|heath|wetland)$"]({bbox});way["landuse"~"^(forest|meadow|industrial|commercial)$"]({bbox});way["leisure"="park"]({bbox});way["waterway"~"^(river|canal|stream)$"]({bbox});node["amenity"~"^(cafe|restaurant|drinking_water)$"]({bbox});node["tourism"~"^(viewpoint|attraction|picnic_site)$"]({bbox});node["historic"]({bbox});'
            query = f'[out:json][timeout:35];(way["highway"~"^({hw})$"]({bbox});{extra});out body geom;>;out body qt;relation["type"="restriction"]({bbox});out body;'
            key = hashlib.sha256(('cycling-v1:'+query).encode()).hexdigest()
            p = root/(key+'.json')
            # Retain source timestamp; refresh cache after a week, not silently forever.
            if p.exists() and time.time()-p.stat().st_mtime < 7*86400:
                data = json.loads(p.read_text())
            else:
                data = request_json(OVERPASS, {'data': query}, deadline)
                if not isinstance(data.get('elements'), list):
                    raise ValueError('Incomplete OSM payload.')
                save(p, data)
            for el in data['elements']:
                k = (el['type'], el['id'])
                # Don't replace a geometry/tag-rich element with a later skeleton node.
                if k not in merged or len(el) > len(merged[k]):
                    merged[k] = el
            manifests.append({'query_sha256': key, 'osm3s': data.get('osm3s', {})})
    data = {'elements': list(merged.values()), 'osm3s': {'tiles': manifests, 'bounds': [south, west, north, east], 'complete': True}}
    return data


def elevations(coords, cache, seconds=120):
    root = pathlib.Path(cache)/'elevation'
    root.mkdir(parents=True, exist_ok=True)
    # Sample along the path at about 100 m; interpolate by travelled distance.
    cumulative = [0]
    for a, b in zip(coords, coords[1:]):
        cumulative.append(cumulative[-1]+metres(a, b))
    indices = [0]
    for j, d in enumerate(cumulative[1:-1], 1):
        if d-cumulative[indices[-1]] >= 100:
            indices.append(j)
    if len(coords)-1 != indices[-1]:
        indices.append(len(coords)-1)
    values, missing = {}, []
    for j in indices:
        key = f'{coords[j][0]:.5f},{coords[j][1]:.5f}'
        p = root/(hashlib.sha256(key.encode()).hexdigest()+'.json')
        if p.exists():
            values[j] = float(json.loads(p.read_text())['elevation'])
        else:
            missing.append((j, key, p))
    deadline = time.monotonic()+seconds
    for offset in range(0, len(missing), 100):
        batch = missing[offset:offset+100]
        result = request_json(ELEVATION, {'locations': '|'.join(key for _, key, _ in batch)}, deadline)
        rows = result.get('results', [])
        if len(rows) != len(batch):
            raise ValueError('Incomplete elevation response.')
        for (j, key, p), row in zip(batch, rows):
            value = row.get('elevation')
            if value is None or not math.isfinite(float(value)):
                raise ValueError('Missing elevation; no zero-height fallback.')
            values[j] = float(value)
            save(p, {'elevation': float(value), 'source': 'OpenTopoData SRTM90m', 'coordinate': key})
        if offset+100 < len(missing):
            remaining = deadline-time.monotonic()
            if remaining < 1.1:
                raise TimeoutError('Elevation budget exhausted.')
            time.sleep(1.1)
    result, k = [], 0
    for j, d in enumerate(cumulative):
        while k+1 < len(indices)-1 and indices[k+1] < j:
            k += 1
        a, b = indices[k], indices[min(k+1, len(indices)-1)]
        f = (d-cumulative[a])/max(cumulative[b]-cumulative[a], 1e-9)
        result.append(round(values[a]+f*(values[b]-values[a]), 2))
    return result, {'provider': 'OpenTopoData SRTM90m', 'method': '100m path sampling, distance-linear interpolation',
                    'sample_count': len(indices), 'fetched_at': datetime.now(timezone.utc).isoformat(),
                    'warning': 'Terrain model, not measured road/bridge deck elevation.'}
