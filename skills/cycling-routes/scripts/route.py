#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["matplotlib>=3.8,<4", "pillow>=10,<13"]
# ///
"""Cycling route entry point. Run --help; briefs contain coordinates, never secrets."""
import argparse
import hashlib
import json
import math
import pathlib
import sys
import xml.etree.ElementTree as ET
from data import save, fetch, elevations
from graph import Graph, metres
from metrics import record
from outputs import export_gpx, render
from planning import plan
from scenery import enrich, describe
from validate import validate


def normalise(raw):
    b = {'name':'Cycling route', 'mode':'a_to_b', 'profile':'paved', 'strict_paved':False,
         'scenic':False, 'night':False, 'stops':[], 'via':[], 'max_detour_percent':15,
         'distance_tolerance':.1, 'search_seconds':90, 'max_candidates':24,
         'repair_attempts':12, 'seed':42, 'max_snap_m':250, **raw}
    if b['mode'] not in {'a_to_b','loop'} or b['profile'] not in {'paved','gravel'}:
        raise ValueError('mode must be a_to_b/loop and profile paved/gravel.')
    def coord(p):
        if not isinstance(p,(list,tuple)) or len(p)!=2 or any(isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) for v in p):
            raise ValueError('Coordinates must be finite numeric [latitude,longitude].')
        if not -85 <= p[0] <= 85 or not -180 <= p[1] <= 180:
            raise ValueError('Coordinate outside supported bounds.')
    coord(b.get('start'))
    if b['mode'] == 'a_to_b':
        coord(b.get('end'))
        if metres(b['start'],b['end']) < 1:
            raise ValueError('Use loop mode for identical endpoints.')
    else:
        b['end'] = b['start']
        if not isinstance(b.get('distance_km'),(int,float)) or not 1 <= b['distance_km'] <= 200:
            raise ValueError('Loops require distance_km between 1 and 200.')
    if not isinstance(b['stops'], list) or len(b['stops']) > 10:
        raise ValueError('stops must be an ordered list of at most 10 included stops.')
    for s in b['stops']:
        if not isinstance(s.get('name'),str) or not s['name'].strip():
            raise ValueError('Every included stop needs a name.')
        coord(s.get('coord'))
    if not isinstance(b['via'],list) or len(b['via'])>8:
        raise ValueError('via must contain at most 8 shaping coordinates (not checkpoints).')
    for p in b['via']:
        coord(p)
    for key in ('max_dark_run_m','max_unknown_lighting_run_m'):
        if b.get(key) is not None and (not isinstance(b[key],(int,float)) or not math.isfinite(b[key]) or b[key]<0):
            raise ValueError(f'{key} must be a nonnegative distance in metres.')
    for field in ('strict_paved','scenic','night'):
        if not isinstance(b[field],bool):
            raise ValueError(f'{field} must be a JSON boolean.')
    limits = {'search_seconds':(1,180), 'max_candidates':(1,60), 'repair_attempts':(0,30),
              'max_snap_m':(1,500), 'distance_tolerance':(.01,.25), 'max_detour_percent':(0,100)}
    for key,(lo,hi) in limits.items():
        value=b[key]
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not lo<=value<=hi:
            raise ValueError(f'{key} outside supported range {lo}..{hi}.')
    for key in ('max_candidates','repair_attempts','seed'):
        if not isinstance(b[key],int) or isinstance(b[key],bool):
            raise ValueError(f'{key} must be an integer.')
    if b['strict_paved'] and b['profile']!='paved':
        raise ValueError('strict_paved requires the paved profile.')
    if not isinstance(b['name'],str) or not b['name'].strip():
        raise ValueError('name must be nonempty.')
    return b


def seed_elevation(record, gpx_path):
    # Offline fixture/regression source: transfer only genuinely nearby elevations.
    from collections import defaultdict
    pts = []
    for pt in ET.parse(gpx_path).getroot().iter():
        if pt.tag.rsplit('}',1)[-1] != 'trkpt':
            continue
        ele = next((x.text for x in pt if x.tag.rsplit('}',1)[-1]=='ele'),None)
        if ele is not None and math.isfinite(float(ele)):
            pts.append(((float(pt.attrib['lat']),float(pt.attrib['lon'])),float(ele)))
    if not pts:
        raise ValueError('Elevation GPX has no finite track elevations.')
    cells=defaultdict(list)
    for p,e in pts:
        cells[(round(p[0]*1000),round(p[1]*1000))].append((p,e))
    out=[]
    for p in record['coords']:
        x,y=round(p[0]*1000),round(p[1]*1000)
        candidates=[v for xx in range(x-1,x+2) for yy in range(y-1,y+2) for v in cells.get((xx,yy),[])]
        if not candidates:
            raise ValueError('Selected path outside supplied elevation GPX; fetch real elevations instead.')
        q,e=min(candidates,key=lambda v:metres(p,v[0]))
        if metres(p,q)>30:
            raise ValueError('Supplied elevation GPX has no elevation within 30 m of selected path.')
        out.append(e)
    return out, {'provider':'supplied GPX', 'method':'nearest source track point within 30 m', 'file_sha256':hashlib.sha256(pathlib.Path(gpx_path).read_bytes()).hexdigest()}


def run_plan(args):
    brief=normalise(json.loads(pathlib.Path(args.brief).read_text()))
    out=pathlib.Path(args.out)
    out.mkdir(parents=True,exist_ok=True)
    # Refuse stale mixed outputs: use a fresh directory, render/finish for saved stages.
    if (out/'route.json').exists():
        raise ValueError('Output already has a selected route; use render/finish or a new output directory.')
    save(out/'brief.json',brief)
    osm=json.loads(pathlib.Path(args.network).read_text()) if args.network else fetch(brief,args.cache)
    save(out/'network.json',osm)
    source={'sha256':hashlib.sha256(json.dumps(osm,sort_keys=True).encode()).hexdigest(), 'osm3s':osm.get('osm3s',{}),
            'mode':'provided extract (coverage not independently certified)' if args.network else 'complete fetched tile set'}
    save(out/'source.json',source)
    graph=Graph(osm)
    snaps=[]
    def snap(p,label):
        n,dist=graph.snap(p,brief['profile'],brief['strict_paved'],brief['max_snap_m'])
        snaps.append({'label':label,'requested':list(p),'snapped':list(graph.pos[n]),'distance_m':dist})
        return n
    start=snap(brief['start'],'start')
    end=snap(brief['end'],'end')
    stops=[]
    for s in brief['stops']:
        n=snap(s['coord'],s['name'])
        stops.append({**s,'node':n,'snap_distance_m':snaps[-1]['distance_m']})
    weights,evidence,pois = enrich(graph,osm) if brief['scenic'] else (None,{},[])
    via_nodes=[snap(p,f'via {j+1}') for j,p in enumerate(brief['via'])]
    path,baseline,baseline_path=plan(graph,brief,start,end,stops,weights,via_nodes)
    selected=record(graph,path,brief,snaps,stops,baseline,source)
    selected['baseline_segments']=[{'a':graph.edges[i].a,'b':graph.edges[i].b,'way':graph.edges[i].way} for i in baseline_path] if baseline_path else None
    selected['scenery_reasons']=describe(graph,path,evidence)
    # Suggestions are not checkpoints. Keep only a bounded nearby shortlist.
    route_nodes=[graph.pos[n] for n in selected['nodes'][::max(1,len(selected['nodes'])//200)]]
    nearby=[]
    for poi in pois:
        distance=min(metres(poi['coord'],p) for p in route_nodes)
        if distance<=500:
            nearby.append({**poi,'approx_distance_from_sampled_route_m':round(distance)})
    selected['suggested_stops']=sorted(nearby,key=lambda p:p['approx_distance_from_sampled_route_m'])[:12]
    save(out/'route.json',selected)
    render(selected,osm,out/'map.png')
    return finish(args)


def finish(args):
    root=pathlib.Path(args.out)
    d=json.loads((root/'route.json').read_text())
    try:
        if not d.get('elevations'):
            d['elevations'],d['elevation_source'] = seed_elevation(d,args.elevation_gpx) if args.elevation_gpx else elevations(d['coords'],args.cache)
            save(root/'route.json',d)
        export_gpx(d,root/'route.gpx')
        if not (root/'map.png').exists():
            render(d,json.loads((root/'network.json').read_text()),root/'map.png')
        verdict=validate(root)
        save(root/'validation.json',verdict)
        print(json.dumps({'ok':verdict['ok'],'out':str(root),'metrics':d['metrics'],'warnings':d['warnings']},ensure_ascii=False))
        return 0 if verdict['ok'] else 2
    except Exception as error:
        save(root/'validation.json',{'ok':False,'stage':'export/validation','error':str(error)})
        raise


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest='command',required=True)
    cache_default=str(pathlib.Path.home()/'.cache/cody-cycling-routes')
    p=commands.add_parser('plan',help='Plan and export a route from a JSON brief.')
    p.add_argument('--brief',required=True)
    p.add_argument('--out',required=True)
    p.add_argument('--network',help='Optional existing OSM JSON extract (offline planning).')
    p.add_argument('--cache',default=cache_default)
    p.add_argument('--elevation-gpx',help='Optional genuine existing elevation source covering selected path.')
    p=commands.add_parser('finish',help='Resume elevation/export/validation without repeating route planning.')
    p.add_argument('--out',required=True)
    p.add_argument('--cache',default=cache_default)
    p.add_argument('--elevation-gpx')
    p=commands.add_parser('render',help='Rebuild the PNG from saved route/network records.')
    p.add_argument('--out',required=True)
    p=commands.add_parser('validate',help='Offline read-back verification.')
    p.add_argument('--out',required=True)
    p=commands.add_parser('test',help='Run the bundled offline unittest suite.')
    args=parser.parse_args()
    try:
        if args.command=='plan':
            return run_plan(args)
        if args.command=='finish':
            return finish(args)
        if args.command=='render':
            p=pathlib.Path(args.out)
            render(json.loads((p/'route.json').read_text()),json.loads((p/'network.json').read_text()),p/'map.png')
            return 0
        if args.command=='validate':
            verdict=validate(args.out)
            save(pathlib.Path(args.out)/'validation.json',verdict)
            print(json.dumps(verdict))
            return 0 if verdict['ok'] else 2
        if args.command=='test':
            import unittest
            suite=unittest.defaultTestLoader.discover(str(pathlib.Path(__file__).resolve().parents[1]/'tests'))
            return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 2
    except Exception as error:
        print(f'ERROR: {error}',file=sys.stderr)
        return 2


if __name__=='__main__':
    sys.exit(main())
