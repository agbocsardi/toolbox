#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["osmium>=4.1,<5", "matplotlib>=3.8,<4", "pillow>=10,<13"]
# ///
"""Experimental local-PBF cycling planner. No Overpass or elevation requests.

Usage: uv run route_local.py --pbf REGION.osm.pbf --brief brief.json --out DIR
The caller must ensure the PBF covers the whole route corridor. GPX omits elevation.
"""
import argparse
import hashlib
import json
import pathlib
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import osmium
from data import save
from graph import Graph, CLASSES, metres
from metrics import record, evaluate
from planning import plan
from route import normalise

GPX = 'http://www.topografix.com/GPX/1/1'
XSI = 'http://www.w3.org/2001/XMLSchema-instance'
ET.register_namespace('', GPX)
ET.register_namespace('xsi', XSI)


def extract(pbf, brief, padding):
    points = [brief['start'], brief['end'], *brief['via'], *(s['coord'] for s in brief['stops'])]
    south, north = min(p[0] for p in points)-padding, max(p[0] for p in points)+padding
    west, east = min(p[1] for p in points)-padding, max(p[1] for p in points)+padding
    def inside(lat, lon):
        return south <= lat <= north and west <= lon <= east
    class Collector(osmium.SimpleHandler):
        def __init__(self):
            super().__init__()
            self.nodes, self.ways, self.relations = [], [], []
            self.ids = set()
        def node(self, n):
            if n.tags and inside(n.location.lat, n.location.lon):
                self.nodes.append({'type':'node','id':n.id,'lat':n.location.lat,'lon':n.location.lon,'tags':dict(n.tags)})
        def way(self, w):
            t = dict(w.tags)
            relevant = (t.get('highway') in CLASSES | {'motorway','trunk'} or
                        t.get('natural') in {'wood','water','heath','wetland'} or
                        t.get('landuse') in {'forest','meadow','industrial','commercial'} or
                        t.get('leisure') == 'park' or t.get('waterway') in {'river','canal','stream'})
            if not relevant:
                return
            try:
                geometry = [{'lat':n.location.lat,'lon':n.location.lon} for n in w.nodes]
            except osmium.InvalidLocationError:
                raise ValueError(f'Way {w.id} has missing node coordinates; extract is incomplete.')
            if not any(inside(p['lat'],p['lon']) for p in geometry):
                return
            self.ids.add(w.id)
            self.ways.append({'type':'way','id':w.id,'tags':t,'nodes':[n.ref for n in w.nodes], 'geometry':geometry})
        def relation(self, r):
            t = dict(r.tags)
            if t.get('type') != 'restriction':
                return
            members = [{'type':{'n':'node','w':'way','r':'relation'}.get(m.type,m.type), 'ref':m.ref,'role':m.role} for m in r.members]
            if any(m['type']=='way' and m['ref'] in self.ids for m in members):
                self.relations.append({'type':'relation','id':r.id,'tags':t,'members':members})
    collector = Collector()
    collector.apply_file(str(pbf), locations=True, idx='sparse_file_array')
    return {'elements':collector.nodes+collector.ways+collector.relations,
            'osm3s':{'source':'local PBF', 'file':pbf.name,'sha256':sha256(pbf),
                     'bounds':[south,west,north,east], 'coverage':'not independently certified'}}


def sha256(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024), b''):
            h.update(chunk)
    return h.hexdigest()


def write_gpx(d, path):
    tag=lambda n:f'{{{GPX}}}{n}'
    root=ET.Element(tag('gpx'), {'version':'1.1','creator':'Cody cycling-routes local PBF',
        f'{{{XSI}}}schemaLocation':f'{GPX} https://www.topografix.com/GPX/1/1/gpx.xsd'})
    meta=ET.SubElement(root,tag('metadata'))
    ET.SubElement(meta,tag('name')).text=d['brief']['name']
    ET.SubElement(meta,tag('time')).text=datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
    for stop in d['stops']:
        lat,lon=stop['checkpoint_coord']
        w=ET.SubElement(root,tag('wpt'),{'lat':f'{lat:.7f}','lon':f'{lon:.7f}'})
        ET.SubElement(w,tag('name')).text=stop['name']
        ext=ET.SubElement(w,tag('extensions'))
        ET.SubElement(ext,tag('coros_type')).text='3'
        ET.SubElement(ext,tag('coros_flag')).text='1'
    trk=ET.SubElement(root,tag('trk'))
    ET.SubElement(trk,tag('name')).text=d['brief']['name']
    ET.SubElement(trk,tag('type')).text='cycling'
    seg=ET.SubElement(trk,tag('trkseg'))
    for lat,lon in d['coords']:
        ET.SubElement(seg,tag('trkpt'),{'lat':f'{lat:.7f}','lon':f'{lon:.7f}'})
    ET.indent(root)
    ET.ElementTree(root).write(path,encoding='utf-8',xml_declaration=True)
    points=ET.parse(path).getroot().findall('.//'+tag('trkpt'))
    if len(points)!=len(d['coords']) or any(metres((float(p.get('lat')),float(p.get('lon'))),c)>.02 for p,c in zip(points,d['coords'])):
        raise ValueError('GPX geometry read-back failed')
    waypoints=ET.parse(path).getroot().findall(tag('wpt'))
    if [w.findtext(tag('name')) for w in waypoints] != [s['name'] for s in d['stops']]:
        raise ValueError('GPX waypoint identity/order read-back failed')
    for w,s in zip(waypoints,d['stops']):
        if metres((float(w.get('lat')),float(w.get('lon'))),s['checkpoint_coord']) > .02:
            raise ValueError('GPX waypoint coordinate read-back failed')


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--pbf',type=pathlib.Path,required=True)
    ap.add_argument('--brief',type=pathlib.Path,required=True)
    ap.add_argument('--out',type=pathlib.Path,required=True)
    ap.add_argument('--padding-deg',type=float,default=.025)
    args=ap.parse_args()
    if not 0.005 <= args.padding_deg <= .1:
        raise ValueError('padding must be 0.005 to 0.1 degrees')
    brief=normalise(json.loads(args.brief.read_text()))
    if args.out.exists() and any(args.out.iterdir()):
        raise ValueError('Output directory must be empty')
    args.out.mkdir(parents=True,exist_ok=True)
    osm=extract(args.pbf,brief,args.padding_deg)
    save(args.out/'source.json',osm['osm3s'])
    graph=Graph(osm)
    snaps=[]
    def snap(p,label):
        n,dist=graph.snap(p,brief['profile'],brief['strict_paved'],brief['max_snap_m'])
        snaps.append({'label':label,'requested':list(p),'snapped':list(graph.pos[n]),'distance_m':dist})
        return n
    start,end=snap(brief['start'],'start'),snap(brief['end'],'end')
    stops=[]
    for s in brief['stops']:
        n=snap(s['coord'],s['name'])
        stops.append({**s,'node':n,'snap_distance_m':snaps[-1]['distance_m']})
    via=[snap(p,f'via {j+1}') for j,p in enumerate(brief['via'])]
    # Bounded waypoints shape the scenic route; this experiment does not apply
    # the existing heavyweight landscape proximity scoring over a regional extract.
    path,baseline,baseline_path=plan(graph,brief,start,end,stops,None,via)
    evaluate(graph,path)  # checks connectivity and supported turn restrictions
    south,west,north,east=osm['osm3s']['bounds']
    # Nodes outside the crop may lack tagged barrier data; reject routes close to its edge.
    if any(not (south+.002 < graph.pos[graph.edges[i].a][0] < north-.002 and west+.002 < graph.pos[graph.edges[i].a][1] < east-.002) for i in path):
        raise ValueError('Route approaches the local crop edge; increase padding and retry.')
    d=record(graph,path,brief,snaps,stops,baseline,osm['osm3s'])
    save(args.out/'route.json',d)
    write_gpx(d,args.out/'route.gpx')
    save(args.out/'validation.json',{'ok':True,'checks':['connected directed route and supported turn restrictions', 'GPX track geometry read-back', 'waypoint count'], 'limitations':['extract coverage not independently certified','conditional/via-way restrictions not fully supported','no elevation','no landscape scoring']})
    print(json.dumps({'out':str(args.out),'distance_km':round(d['metrics']['length_m']/1000,2), 'detour_percent':round(d['detour_percent'],1) if d.get('detour_percent') is not None else None, 'snaps':snaps,'warnings':graph.warnings},ensure_ascii=False))

if __name__ == '__main__':
    try:
        main()
    except (ValueError,RuntimeError,OSError,TimeoutError) as e:
        print(f'ERROR: {e}',file=sys.stderr)
        sys.exit(2)
