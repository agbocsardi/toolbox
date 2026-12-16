"""Bounded geometric scenery proxies; never claim a view from proximity alone."""
import math
from collections import defaultdict
from graph import metres


def enrich(graph, osm):
    lat = sum(p[0] for p in graph.pos.values())/len(graph.pos)
    lon = sum(p[1] for p in graph.pos.values())/len(graph.pos)
    sx, sy = 111195*math.cos(math.radians(lat)), 111195
    def xy(p):
        return (p[1]-lon)*sx, (p[0]-lat)*sy
    cells = defaultdict(list)
    polygons = []
    pois = []
    def index_line(coords, kind):
        for a, b in zip(coords, coords[1:]):
            aa, bb = xy(a), xy(b)
            count = min(2000, max(1, math.ceil(math.dist(aa, bb)/60)))
            for j in range(count+1):
                f = j/count
                p = (aa[0]+(bb[0]-aa[0])*f, aa[1]+(bb[1]-aa[1])*f)
                cells[(int(p[0]//200), int(p[1]//200))].append((p, kind))
    for el in osm['elements']:
        t = el.get('tags', {})
        if el['type'] == 'node' and 'lat' in el:
            if t.get('amenity') in {'cafe', 'restaurant', 'drinking_water'} or t.get('tourism') in {'viewpoint', 'attraction', 'picnic_site'} or t.get('historic'):
                pois.append({'name': t.get('name', t.get('historic', t.get('tourism', t.get('amenity')))),
                             'coord': [el['lat'], el['lon']], 'osm_type': 'node', 'osm_id': el['id'], 'tags': t})
        g = el.get('geometry', [])
        if len(g) < 2:
            continue
        coords = [(p['lat'], p['lon']) for p in g if 'lat' in p]
        kind = None
        if t.get('highway') in {'motorway', 'trunk', 'primary'}:
            kind = 'major_road'
        elif t.get('landuse') in {'industrial', 'commercial'}:
            kind = 'industrial'
        elif t.get('natural') in {'wood', 'water', 'heath', 'wetland'} or t.get('landuse') in {'forest', 'meadow'} or t.get('leisure') == 'park' or t.get('waterway') in {'river', 'canal', 'stream'}:
            kind = 'landscape'
        if kind:
            index_line(coords, kind)
            if coords[0] == coords[-1] and kind != 'major_road':
                polygons.append(([xy(p) for p in coords], kind))
    def inside(p, poly):
        value = False
        for a, b in zip(poly, poly[1:]):
            if (a[1] > p[1]) != (b[1] > p[1]) and p[0] < (b[0]-a[0])*(p[1]-a[1])/(b[1]-a[1])+a[0]:
                value = not value
        return value
    weights, evidence = {}, {}
    polygon_budget = 2000000
    for i, edge in enumerate(graph.edges):
        a, b = graph.pos[edge.a], graph.pos[edge.b]
        p = xy(((a[0]+b[0])/2, (a[1]+b[1])/2))
        cx, cy = int(p[0]//200), int(p[1]//200)
        found = set()
        for xx in range(cx-1, cx+2):
            for yy in range(cy-1, cy+2):
                for q, kind in cells.get((xx, yy), []):
                    if math.dist(p, q) < (130 if kind == 'landscape' else 100):
                        found.add(kind)
        # Bound polygon containment work for large regional extracts.
        for poly, kind in polygons:
            if polygon_budget <= 0:
                break
            polygon_budget -= len(poly)
            if inside(p, poly):
                found.add(kind)
        factor = 0.78 if 'landscape' in found else 1.0
        if 'major_road' in found:
            factor *= 1.5
        if 'industrial' in found:
            factor *= 1.25
        weights[i], evidence[i] = factor, sorted(found)
    return weights, evidence, pois


def describe(graph, path, evidence):
    totals = defaultdict(float)
    for i in path:
        for reason in evidence.get(i, []):
            totals[reason] += graph.edges[i].length
    names = {'landscape': 'near mapped woodland, water, heath, meadow or park',
             'major_road': 'near mapped major roads', 'industrial': 'near mapped industrial/commercial land'}
    return [f'{m/1000:.1f} km {names[k]} (map-based proximity, not a verified view/noise assessment).'
            for k, m in sorted(totals.items())]
