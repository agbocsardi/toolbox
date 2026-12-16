"""Directed OSM cycling graph; all locations are caller supplied."""
from __future__ import annotations
import collections
import heapq
import math
import time
from dataclasses import dataclass

R = 6371008.8
CLASSES = {'cycleway', 'residential', 'living_street', 'service', 'unclassified',
           'tertiary', 'tertiary_link', 'secondary', 'secondary_link', 'primary',
           'primary_link', 'track', 'path', 'footway', 'pedestrian'}
SURFACES = {
    'smooth_paved': {'asphalt', 'concrete', 'concrete:plates', 'concrete:lanes', 'paved', 'chipseal'},
    'paving': {'paving_stones', 'sett', 'cobblestone', 'unhewn_cobblestone', 'bricks'},
    'gravel': {'gravel', 'fine_gravel', 'compacted', 'pebblestone'},
    'other_unpaved': {'unpaved', 'ground', 'dirt', 'earth', 'sand', 'mud', 'grass', 'woodchips', 'clay', 'rock', 'stones', 'stone', 'grass_paver', 'wood', 'metal', 'snow', 'ice', 'salt'},
    'unknown': set(),
}


def metres(a, b):
    p, q = math.radians(a[0]), math.radians(b[0])
    h = math.sin((q-p)/2)**2 + math.cos(p)*math.cos(q)*math.sin(math.radians(b[1]-a[1])/2)**2
    return R*2*math.asin(min(1, math.sqrt(h)))


def bearing(a, b):
    return math.degrees(math.atan2((b[1]-a[1])*math.cos(math.radians((a[0]+b[0])/2)), b[0]-a[0]))


def angle(a, b):
    return abs((b-a+180) % 360-180)


def surface(tags):
    value = tags.get('surface', '')
    return next((k for k, values in SURFACES.items() if value in values), 'unknown')


def allowed(t):
    h, bicycle = t.get('highway'), t.get('bicycle', '')
    if h not in CLASSES or t.get('area') == 'yes' or t.get('motorroad') == 'yes':
        return False
    if t.get('construction') or t.get('highway') == 'construction':
        return False
    if bicycle in {'no', 'private', 'dismount', 'use_sidepath'}:
        return False
    override = bicycle in {'yes', 'designated', 'permissive', 'official'}
    if t.get('access') in {'no', 'private'} and not override:
        return False
    if h in {'footway', 'pedestrian'} and not override:
        return False
    if t.get('service') in {'driveway', 'parking_aisle'}:
        return False
    return True


def node_allowed(t):
    b = t.get('bicycle', '')
    if b in {'no', 'private', 'dismount'}:
        return False
    override = b in {'yes', 'designated', 'permissive', 'official'}
    if t.get('access') in {'no', 'private'} and not override:
        return False
    if t.get('barrier') in {'stile', 'turnstile', 'kissing_gate', 'block'} and not override:
        return False
    return True


def eligible(t, profile, strict=False):
    s = surface(t)
    if t.get('smoothness') in {'bad', 'very_bad', 'horrible', 'very_horrible', 'impassable'}:
        return False
    if profile == 'gravel' and (s == 'other_unpaved' or t.get('tracktype') in {'grade3', 'grade4', 'grade5'}):
        return False
    try:
        if float(t.get('mtb:scale', '0').split(';')[0]) > 0:
            return False
    except ValueError:
        return False
    return not (strict and s not in {'smooth_paved', 'paving'})


@dataclass
class Edge:
    a: int
    b: int
    way: int
    length: float
    tags: dict
    first: float
    last: float
    originals: tuple = ()


class Graph:
    def __init__(self, osm):
        self.pos, self.node_tags = {}, {}
        self.edges, self.out = [], collections.defaultdict(list)
        self.warnings = []
        self.restrictions = {}
        self.source = osm.get('osm3s', {})
        elements = osm['elements']
        for el in elements:
            if el['type'] == 'node' and 'lat' in el:
                self.pos[el['id']] = (el['lat'], el['lon'])
                self.node_tags[el['id']] = el.get('tags', {})
        for el in elements:
            if el['type'] != 'way':
                continue
            for nid, p in zip(el.get('nodes', []), el.get('geometry', [])):
                self.pos[nid] = (p['lat'], p['lon'])
        for el in elements:
            if el['type'] != 'relation' or el.get('tags', {}).get('type') != 'restriction':
                continue
            t = el['tags']
            if 'bicycle' in t.get('except', '').split(';'):
                continue
            kind = t.get('restriction:bicycle', t.get('restriction', ''))
            members = {m['role']: m for m in el.get('members', [])}
            if ':conditional' in ' '.join(t) or any(k not in members for k in ('from', 'via', 'to')) or members['via']['type'] != 'node':
                self.warnings.append('Unsupported conditional/via-way restriction in network; access model is incomplete.')
                continue
            key = (members['via']['ref'], members['from']['ref'])
            self.restrictions.setdefault(key, []).append((kind, members['to']['ref']))
        for el in elements:
            if el['type'] != 'way' or not allowed(el.get('tags', {})):
                continue
            t, ns = el['tags'], el.get('nodes', [])
            if any(':conditional' in k for k in t):
                self.warnings.append('Conditional OSM rules present; not evaluated for a ride date/time.')
            ow = t.get('oneway:bicycle', t.get('oneway', 'yes' if t.get('junction') == 'roundabout' else 'no'))
            if 'oneway:bicycle' not in t and any(t.get(k, '').startswith('opposite') for k in ('cycleway', 'cycleway:left', 'cycleway:right')):
                ow = 'no'
            for a, b in zip(ns, ns[1:]):
                if a == b or a not in self.pos or b not in self.pos:
                    continue
                if not all(node_allowed(self.node_tags.get(n, {})) for n in (a, b)):
                    continue
                if ow != '-1':
                    self.add(a, b, el['id'], t)
                if ow not in {'yes', '1', 'true'}:
                    self.add(b, a, el['id'], t)
        if not self.edges:
            raise ValueError('No cycling edges in this extract.')
        neighbours = collections.defaultdict(set)
        for e in self.edges:
            neighbours[e.a].add(e.b)
            neighbours[e.b].add(e.a)
        self.degree = {n: len(v) for n, v in neighbours.items()}
        self.motor_junctions = collections.defaultdict(set)
        for el in elements:
            t = el.get('tags', {})
            if el['type'] == 'way' and t.get('highway') in {'primary','secondary','tertiary','residential','unclassified'}:
                for n in el.get('nodes', []):
                    self.motor_junctions[n].add(el['id'])
        self.warnings = sorted(set(self.warnings))
        self.connections = self.edges
        self.adj = self.out

    def add(self, a, b, way, tags):
        brg = bearing(self.pos[a], self.pos[b])
        eid = len(self.edges)
        self.edges.append(Edge(a, b, way, metres(self.pos[a], self.pos[b]), tags, brg, brg, (eid,)))
        self.out[a].append(eid)

    def snap(self, ll, profile='paved', strict=False, max_m=250):
        nodes = {n for e in self.edges if eligible(e.tags, profile, strict) for n in (e.a, e.b)}
        if not nodes:
            raise ValueError('No edges satisfy the surface profile.')
        n = min(nodes, key=lambda n: metres(ll, self.pos[n]))
        d = metres(ll, self.pos[n])
        if d > max_m:
            raise ValueError(f'Nearest suitable network node is {d:.0f} m away (limit {max_m} m).')
        return n, d

    def compress(self, protected=()):
        keep = set(protected) | {n for n, d in self.degree.items() if d != 2}
        keep |= {n for n, t in self.node_tags.items() if t}
        keep |= {n for n, _ in self.restrictions}
        keep |= {n for n, ways in self.motor_junctions.items() if len(ways)>1 or self.degree.get(n,0)>=3}
        for n in self.degree:
            tags = {(self.edges[i].way, tuple(sorted(self.edges[i].tags.items()))) for i in self.out.get(n, [])}
            if len(tags) > 1:
                keep.add(n)
        connections, adj = [], collections.defaultdict(list)
        for start in sorted(keep):
            for first_id in self.out.get(start, []):
                e = self.edges[first_id]
                original, seen = [first_id], {start, e.b}
                previous, current = start, e.b
                while current not in keep:
                    opts = [i for i in self.out.get(current, []) if self.edges[i].b != previous]
                    if len(opts) != 1:
                        break
                    i = opts[0]
                    nxt = self.edges[i].b
                    if nxt in seen:
                        break
                    original.append(i)
                    seen.add(nxt)
                    previous, current = current, nxt
                if current == start:
                    continue
                last = self.edges[original[-1]]
                c = Edge(start, current, e.way, sum(self.edges[i].length for i in original), e.tags, e.first, last.last, tuple(original))
                adj[start].append(len(connections))
                connections.append(c)
        self.connections, self.adj = connections, adj

    def permitted_turn(self, node, incoming, outgoing):
        for kind, to in self.restrictions.get((node, incoming.way), []):
            if kind.startswith('only_') and outgoing.way != to:
                return False
            if kind.startswith('no_') and outgoing.way == to:
                if kind == 'no_u_turn' and incoming.way == outgoing.way:
                    # Compressed connection endpoints may be many nodes away.
                    # Compare the actual adjacent original segments at the via node.
                    if self.edges[outgoing.originals[0]].b == self.edges[incoming.originals[-1]].a:
                        return False
                else:
                    return False
        return True

    def route(self, src, dst, profile='paved', strict=False, night=False,
              scenic=None, used=frozenset(), deadline=None, max_states=500000, banned=frozenset()):
        if src == dst:
            return []
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError('Route search deadline exceeded.')
        costs = {}
        for i, e in enumerate(self.connections):
            if not eligible(e.tags, profile, strict) or any(x in banned for x in e.originals):
                continue
            sf = {'smooth_paved': 1, 'paving': 1.25, 'gravel': 2.5, 'other_unpaved': 8, 'unknown': 1.4}[surface(e.tags)]
            if profile == 'gravel':
                sf = {'smooth_paved': 1.35, 'paving': 1.5, 'gravel': 1, 'other_unpaved': 8, 'unknown': 1.6}[surface(e.tags)]
            h = e.tags.get('highway')
            sf *= {'primary': 4, 'primary_link': 4, 'secondary': 2.2, 'secondary_link': 2.2,
                   'tertiary': 1.25, 'footway': 2, 'pedestrian': 2}.get(h, 1)
            try:
                if float(e.tags.get('maxspeed', '0').split()[0]) >= 50 and h != 'cycleway':
                    sf *= 1.6
            except ValueError:
                pass
            if night:
                sf *= {'yes': 1, 'no': 25}.get(e.tags.get('lit'), 5)
            if scenic:
                sf *= sum(scenic.get(x, 1)*self.edges[x].length for x in e.originals)/max(e.length, 1e-9)
            if any((min(self.edges[x].a, self.edges[x].b), max(self.edges[x].a, self.edges[x].b), self.edges[x].way) in used for x in e.originals):
                sf *= 12
            costs[i] = e.length*sf
        queue = [(0, src, -1)]
        best, parent = {(src, -1): 0}, {}
        end = None
        visits = 0
        while queue:
            cost, node, prev = heapq.heappop(queue)
            st = (node, prev)
            if cost != best.get(st):
                continue
            visits += 1
            if visits % 1024 == 0 and (visits > max_states or (deadline and time.monotonic() > deadline)):
                raise TimeoutError('Bounded route search exhausted; narrow area or adjust brief.')
            if node == dst:
                end = st
                break
            for i in self.adj.get(node, []):
                if i not in costs:
                    continue
                e = self.connections[i]
                turn = 0
                if prev >= 0:
                    before = self.connections[prev]
                    if not self.permitted_turn(node, before, e):
                        continue
                    deg = angle(before.last, e.first)
                    turn = (0 if deg < 25 else 30 if deg < 60 else 70 if deg < 110 else 200)
                    if self.degree.get(node, 0) < 3:
                        turn *= .25
                nt = self.node_tags.get(node, {})
                cross = 70 if nt.get('highway') == 'crossing' else 100 if nt.get('highway') == 'traffic_signals' else 0
                other_motor = self.motor_junctions.get(node, set())-{e.way}
                if prev >= 0:
                    other_motor -= {self.connections[prev].way}
                if other_motor:
                    cross += 35
                nc, ns = cost+costs[i]+turn+cross, (e.b, i)
                if nc < best.get(ns, math.inf):
                    best[ns], parent[ns] = nc, st
                    heapq.heappush(queue, (nc, *ns))
        if end is None:
            return None
        selected = []
        while end != (src, -1):
            selected.append(end[1])
            end = parent[end]
        return [x for i in reversed(selected) for x in self.connections[i].originals]
