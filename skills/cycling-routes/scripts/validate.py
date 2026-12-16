"""Offline read-back verification of JSON, GPX and PNG (not live road access)."""
import collections
import json
import math
import pathlib
import xml.etree.ElementTree as ET
from graph import metres, surface, eligible
from outputs import GPX, XSI, SCHEMA_LOCATION


def validate(directory):
    from PIL import Image
    root = pathlib.Path(directory)
    d = json.loads((root/'route.json').read_text())
    errors = []
    def check(condition, message):
        if not condition:
            errors.append(message)
    coords, segments = d['coords'], d['segments']
    check(len(coords) == len(segments)+1 == len(d['nodes']), 'Coordinate/segment count mismatch')
    lengths = [metres(a,b) for a,b in zip(coords, coords[1:])]
    total = sum(lengths)
    check(abs(total-d['metrics']['length_m']) < max(1, total*.0001), 'Geometry length differs from metrics')
    surf = collections.defaultdict(float)
    light = collections.defaultdict(float)
    seen = collections.Counter()
    physical_length = {}
    for j, segment in enumerate(segments):
        check(segment['a'] == d['nodes'][j] and segment['b'] == d['nodes'][j+1], 'Disconnected original node sequence')
        check(abs(segment['length_m']-lengths[j]) < .1, 'Segment geometry length mismatch')
        check(segment['surface'] == surface(segment['tags']), 'Surface classification mismatch')
        surf[surface(segment['tags'])] += lengths[j]
        lit = segment['tags'].get('lit')
        light[lit if lit in {'yes','no'} else 'unknown'] += lengths[j]
        key = (min(segment['a'], segment['b']), max(segment['a'], segment['b']), segment['way'])
        seen[key] += 1
        physical_length[key] = lengths[j]
    for key, value in d['metrics']['surface_m'].items():
        check(abs(surf[key]-value) < 1, 'Surface totals mismatch')
    for key, value in d['metrics']['lighting_m'].items():
        check(abs(light[key]-value) < 1, 'Lighting totals mismatch')
    check(abs(sum((n-1)*physical_length[k] for k,n in seen.items())-d['metrics']['repeat_m']) < 1, 'Repeated-distance mismatch')
    # Independently compare selected graph edges to the source snapshot and recompute metrics.
    from graph import Graph
    from metrics import evaluate
    osm = json.loads((root/'network.json').read_text())
    g = Graph(osm)
    lookup = {(e.a,e.b,e.way):i for i,e in enumerate(g.edges)}
    path = []
    for j,s in enumerate(segments):
        key = (s['a'],s['b'],s['way'])
        check(key in lookup, 'Original edge is missing or forbidden in source network')
        if key in lookup:
            path.append(lookup[key])
            check(metres(coords[j], g.pos[s['a']]) < .05 and metres(coords[j+1], g.pos[s['b']]) < .05, 'Export geometry differs from original graph')
    for s in segments:
        check(eligible(s['tags'],d['brief']['profile'],d['brief']['strict_paved']), 'Selected edge violates surface profile')
    baseline_segments=d.get('baseline_segments')
    if baseline_segments:
        baseline=[]
        for s in baseline_segments:
            key=(s['a'],s['b'],s['way'])
            check(key in lookup, 'Baseline edge missing/forbidden')
            if key in lookup:
                baseline.append(lookup[key])
                check(eligible(g.edges[lookup[key]].tags,d['brief']['profile'],d['brief']['strict_paved']), 'Baseline uses different surface requirements')
        if len(baseline)==len(baseline_segments):
            try:
                bm=evaluate(g,baseline)
                check(abs(bm['length_m']-d['baseline_m'])<.1,'Baseline distance mismatch')
                check(g.edges[baseline[0]].a==d['nodes'][0] and g.edges[baseline[-1]].b==d['nodes'][-1], 'Baseline endpoints mismatch')
                for key,lit in (('max_dark_run_m','no'),('max_unknown_lighting_run_m','unknown')):
                    if d['brief']['night'] and d['brief'].get(key) is not None:
                        check(bm['longest_lighting_run_m'][lit]<=d['brief'][key]+.1,'Baseline violates lighting run limit')
            except ValueError as error:
                errors.append(str(error))
    elif d['brief']['scenic'] and d['brief']['mode']=='a_to_b':
        errors.append('Scenic route has no source baseline path')
    if len(path) == len(segments):
        try:
            measured = evaluate(g,path)
            check(measured['counts'] == d['metrics']['counts'], 'Event counts mismatch')
            check(measured['events'] == d['metrics']['events'], 'Event locations mismatch')
            check(measured['longest_lighting_run_m'] == d['metrics']['longest_lighting_run_m'], 'Lighting runs mismatch')
        except ValueError as error:
            errors.append(str(error))
    brief = d['brief']
    if brief['mode'] == 'loop':
        check(metres(coords[0],coords[-1]) < 1, 'Loop is not closed')
        target = brief['distance_km']*1000
        check(abs(total-target) <= target*brief['distance_tolerance']+1, 'Loop distance outside requested range')
    for key,lit in (('max_dark_run_m','no'),('max_unknown_lighting_run_m','unknown')):
        if brief['night'] and brief.get(key) is not None:
            check(d['metrics']['longest_lighting_run_m'][lit]<=brief[key]+.1,'Night lighting run limit exceeded')
    if brief['mode']=='a_to_b' and brief['scenic']:
        check(d['baseline_m'] is not None and total <= d['baseline_m']*(1+brief['max_detour_percent']/100)+1, 'Scenic detour cap exceeded')
    for snap in d['snaps']:
        measured = metres(snap['requested'],snap['snapped'])
        check(abs(measured-snap['distance_m']) < .1 and measured <= brief['max_snap_m']+.1, 'Invalid endpoint/stop snap')
    check(metres(coords[0], d['snaps'][0]['snapped']) < .05, 'Start differs from snap')
    check(metres(coords[-1], d['snaps'][1]['snapped']) < .05, 'End differs from snap')
    for snap in d['snaps'][2:]:
        check(any(metres(p,snap['snapped'])<.05 for p in coords),'Included stop/shaping anchor not visited')
    if d['baseline_m']:
        check(abs(d['detour_percent']-(total/d['baseline_m']-1)*100)<.01,'Detour percentage mismatch')
    tree = ET.parse(root/'route.gpx')
    ns = {'g': GPX}
    check(tree.getroot().get(f'{{{XSI}}}schemaLocation') == SCHEMA_LOCATION, 'Export-compatible GPX schema declarations missing')
    track = tree.find('g:trk',ns)
    check(track is not None, 'Missing track')
    check(tree.findtext('g:trk/g:name',namespaces=ns) == brief['name'], 'Track name mismatch')
    check(tree.findtext('g:trk/g:type',namespaces=ns) == 'cycling', 'Missing cycling type')
    points = tree.findall('.//g:trkpt',ns)
    check(len(points) == len(coords), 'GPX point count mismatch')
    elevations = d.get('elevations') or []
    check(len(elevations) == len(coords), 'Canonical elevation coverage incomplete')
    for j,pt in enumerate(points):
        if j >= len(coords):
            break
        check(metres([float(pt.attrib['lat']),float(pt.attrib['lon'])],coords[j]) < .03, 'GPX/JSON geometry mismatch')
        try:
            ele = float(pt.findtext('g:ele',namespaces=ns))
            check(math.isfinite(ele) and j < len(elevations) and abs(ele-elevations[j]) < .01, 'Invalid/different elevation')
        except (TypeError,ValueError):
            errors.append('GPX point has no finite elevation')
    waypoints = tree.findall('g:wpt',ns)
    check(len(waypoints) == len(d['stops']), 'Checkpoint count mismatch')
    check([s['name'] for s in d['stops']]==[s['name'] for s in brief['stops']], 'Included stops differ from original brief')
    previous_index=-1
    for w,s in zip(waypoints,d['stops']):
        check(w.findtext('g:name',namespaces=ns) == s['name'], 'Checkpoint name mismatch')
        check(metres([float(w.attrib['lat']),float(w.attrib['lon'])],s['checkpoint_coord']) < .03, 'Checkpoint location mismatch')
        check(w.findtext('g:extensions/g:coros_type',namespaces=ns) == '3' and w.findtext('g:extensions/g:coros_flag',namespaces=ns) == '1', 'Checkpoint extensions missing')
        idx = s['track_index']
        check(idx>=previous_index,'Included stop order mismatch')
        previous_index=idx
        check(0 <= idx < len(coords) and metres(coords[idx],s['checkpoint_coord']) < .03, 'Checkpoint is not on track')
    with Image.open(root/'map.png') as im:
        check(im.width >= 800 and im.height >= 800, 'Map resolution too small')
        im.verify()
    return {'ok': not errors, 'errors': sorted(set(errors)), 'checks': 'source graph, geometry, metrics, GPX/checkpoints, PNG',
            'limitations': 'Does not certify current access, map legibility or COROS app turn generation.'}
