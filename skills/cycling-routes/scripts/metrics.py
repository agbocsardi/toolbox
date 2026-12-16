"""Common expanded-path evaluator, independent of candidate generation."""
import collections
from graph import angle, bearing, surface


def evaluate(graph, path):
    if not path:
        raise ValueError('Empty route.')
    edges = [graph.edges[i] for i in path]
    for a, b in zip(edges, edges[1:]):
        if a.b != b.a:
            raise ValueError('Disconnected path.')
        if not graph.permitted_turn(a.b, a, b):
            raise ValueError('Restricted turn in path.')
    nodes = [edges[0].a]+[e.b for e in edges]
    coords = [graph.pos[n] for n in nodes]
    cumulative = [0]
    for e in edges:
        cumulative.append(cumulative[-1]+e.length)
    turns = []
    for j in range(1, len(nodes)-1):
        left, right = j-1, j+1
        # Avoid smoothing through a neighbouring junction: close distinct turns stay distinct.
        while left > 0 and cumulative[j]-cumulative[left] < 12 and graph.degree.get(nodes[left], 0) < 3:
            left -= 1
        while right < len(nodes)-1 and cumulative[right]-cumulative[j] < 12 and graph.degree.get(nodes[right], 0) < 3:
            right += 1
        deg = angle(bearing(coords[left], coords[j]), bearing(coords[j], coords[right]))
        change = edges[j-1].tags.get('name') != edges[j].tags.get('name')
        if deg >= 35 and (graph.degree.get(nodes[j], 0) >= 3 or change or deg >= 55):
            event = {'node': nodes[j], 'at_m': cumulative[j], 'angle': round(deg, 1)}
            if turns and cumulative[j]-turns[-1]['at_m'] < 25 and graph.degree.get(nodes[j], 0) < 3 and graph.degree.get(turns[-1]['node'], 0) < 3 and not change:
                if deg > turns[-1]['angle']:
                    turns[-1] = event
            else:
                turns.append(event)
    surfaces = {k: 0.0 for k in ('smooth_paved', 'paving', 'gravel', 'other_unpaved', 'unknown')}
    lights = {k: 0.0 for k in ('yes', 'no', 'unknown')}
    runs, physical = [], collections.Counter()
    for e in edges:
        surfaces[surface(e.tags)] += e.length
        lit = e.tags.get('lit') if e.tags.get('lit') in {'yes', 'no'} else 'unknown'
        lights[lit] += e.length
        if runs and runs[-1]['lit'] == lit:
            runs[-1]['m'] += e.length
        else:
            runs.append({'lit': lit, 'm': e.length})
        physical[(min(e.a, e.b), max(e.a, e.b), e.way)] += 1
    lengths = {(min(e.a, e.b), max(e.a, e.b), e.way): e.length for e in edges}
    repeats = sum(lengths[k]*(n-1) for k, n in physical.items())
    events = {'turns': turns, 'crossings': [], 'signals': [], 'rail_crossings': [], 'potential_road_conflicts': []}
    for j, (n, at) in enumerate(zip(nodes, cumulative)):
        if 0 < j < len(nodes)-1:
            other = graph.motor_junctions.get(n, set())-{edges[j-1].way, edges[j].way}
            if other:
                events['potential_road_conflicts'].append({'node':n,'at_m':at})
        t = graph.node_tags.get(n, {})
        if t.get('highway') == 'crossing':
            events['crossings'].append({'node': n, 'at_m': at})
        if t.get('highway') == 'traffic_signals' or t.get('crossing') == 'traffic_signals':
            events['signals'].append({'node': n, 'at_m': at})
        if t.get('railway') in {'level_crossing', 'crossing'}:
            events['rail_crossings'].append({'node': n, 'at_m': at})
    longest = {lit: max((r['m'] for r in runs if r['lit'] == lit), default=0) for lit in lights}
    # For closed loops the first and last runs are one continuous run across the seam.
    if nodes[0] == nodes[-1] and len(runs) > 1 and runs[0]['lit'] == runs[-1]['lit']:
        lit = runs[0]['lit']
        longest[lit] = max(longest[lit], runs[0]['m']+runs[-1]['m'])
    return {'length_m': cumulative[-1], 'surface_m': surfaces, 'lighting_m': lights,
            'longest_lighting_run_m': longest, 'repeat_m': repeats,
            'counts': {k: len(v) for k, v in events.items()}, 'events': events}


def path_key(graph, i):
    e = graph.edges[i]
    return min(e.a, e.b), max(e.a, e.b), e.way


def record(graph, path, brief, snaps, stops, baseline_m, source):
    stats = evaluate(graph, path)
    edges = [graph.edges[i] for i in path]
    nodes = [edges[0].a]+[e.b for e in edges]
    cumulative = [0]
    for e in edges:
        cumulative.append(cumulative[-1]+e.length)
    included = []
    cursor = 0
    for s in stops:
        candidates = [j for j, n in enumerate(nodes) if n == s['node'] and j >= cursor]
        if not candidates:
            raise ValueError('Included stop is not on selected path in requested order.')
        cursor = candidates[0]
        included.append({**s, 'at_m': cumulative[cursor], 'track_index': cursor, 'checkpoint_coord': list(graph.pos[s['node']])})
    warnings = list(graph.warnings)
    if stats['surface_m']['unknown']:
        warnings.append('Untagged surface is unknown, not confirmed paved/gravel.')
    if stats['surface_m']['other_unpaved']:
        warnings.append('Route includes other unpaved surfaces; review before recommending as a paved ride.')
    if any(s['distance_m'] > 1 for s in snaps):
        warnings.append('Endpoints/stops snapped to network nodes; final approaches are not verified or drawn as rideable connectors.')
    warnings.append('OSM access/direction filtering only; no live closure check or current access guarantee.')
    return {'schema_version': 1, 'brief': brief, 'source': source, 'snaps': snaps,
            'nodes': nodes, 'coords': [list(graph.pos[n]) for n in nodes],
            'segments': [{'a': e.a, 'b': e.b, 'way': e.way, 'length_m': e.length,
                          'tags': e.tags, 'surface': surface(e.tags),
                          'node_tags_b': graph.node_tags.get(e.b, {})} for e in edges],
            'start_node_tags': graph.node_tags.get(nodes[0], {}),
            'metrics': stats, 'stops': included, 'baseline_m': baseline_m,
            'detour_percent': (stats['length_m']/baseline_m-1)*100 if baseline_m else None,
            'warnings': warnings, 'elevations': None, 'elevation_source': None}
