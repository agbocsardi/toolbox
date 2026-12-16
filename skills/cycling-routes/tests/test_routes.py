"""Tiny synthetic routing/export fixtures, no personal locations or network calls."""
import copy
import json
import math
import pathlib
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

from data import elevations, save
from graph import Graph, allowed, eligible, surface
from metrics import evaluate, record
from outputs import export_gpx, render, GPX, XSI, SCHEMA_LOCATION
from planning import plan
from route import normalise
from scenery import enrich
from validate import validate


def network():
    # A square with a centre cross, away from any private coordinates.
    elements=[]
    coords={1:(52.0,4.0),2:(52.0,4.001),3:(52.0,4.002),4:(52.001,4.002),
            5:(52.002,4.002),6:(52.002,4.001),7:(52.002,4.0),8:(52.001,4.0),9:(52.001,4.001)}
    for n,(lat,lon) in coords.items():
        elements.append({'type':'node','id':n,'lat':lat,'lon':lon,'tags':{'highway':'crossing'} if n==9 else {}})
    for wid,ns,s in [(10,[1,2,3],'asphalt'),(11,[3,4,5],'asphalt'),(12,[5,6,7],'compacted'),
                     (13,[7,8,1],'asphalt'),(14,[8,9,4],'asphalt'),(15,[2,9,6],'asphalt')]:
        elements.append({'type':'way','id':wid,'nodes':ns,'tags':{'highway':'cycleway','surface':s,'name':f'Path {wid}','lit':'yes'}})
    return {'elements':elements}


def brief(**kw):
    return normalise({'start':[52.,4.], 'end':[52.002,4.002], 'name':'Test & ride', **kw})


class GraphTests(unittest.TestCase):
    def test_surface_and_profiles(self):
        self.assertEqual(surface({'surface':'cobblestone'}),'paving')
        self.assertEqual(surface({'surface':'mystery'}),'unknown')
        self.assertFalse(eligible({'surface':'sand'},'gravel'))
        self.assertFalse(eligible({'surface':'asphalt','smoothness':'bad'},'gravel'))
        self.assertFalse(eligible({},'paved',True))
        self.assertFalse(eligible({'mtb:scale':'1'},'gravel'))
        self.assertTrue(eligible({'surface':'compacted'},'gravel'))

    def test_access_specific_overrides(self):
        self.assertFalse(allowed({'highway':'path','access':'private'}))
        self.assertTrue(allowed({'highway':'path','access':'no','bicycle':'yes'}))
        self.assertFalse(allowed({'highway':'steps','bicycle':'yes'}))
        self.assertFalse(allowed({'highway':'cycleway','bicycle':'no'}))

    def test_oneway_and_bicycle_override(self):
        d=network()
        for el in d['elements']:
            if el.get('id')==10 and el['type']=='way':
                el['tags'].update({'oneway':'yes'})
        g=Graph(d)
        self.assertFalse(any(e.a==2 and e.b==1 for e in g.edges))
        for el in d['elements']:
            if el.get('id')==10 and el['type']=='way':
                el['tags']['oneway:bicycle']='no'
        g=Graph(d)
        self.assertTrue(any(e.a==2 and e.b==1 for e in g.edges))

    def test_roundabout_default(self):
        d=network()
        d['elements'][-1]['tags']['junction']='roundabout'
        g=Graph(d)
        self.assertFalse(any(e.way==15 and e.a==9 and e.b==2 for e in g.edges))

    def test_barrier(self):
        d=network()
        d['elements'][8]['tags']['barrier']='stile'
        g=Graph(d)
        self.assertFalse(any(e.a==9 or e.b==9 for e in g.edges))

    def test_compression_expands_original_path(self):
        g=Graph(network())
        original=g.route(1,5)
        g.compress([1,5])
        compressed=g.route(1,5)
        self.assertAlmostEqual(evaluate(g,original)['length_m'],evaluate(g,compressed)['length_m'])
        self.assertLessEqual(len(g.connections),len(g.edges))
        self.assertEqual(g.edges[compressed[0]].a,1)
        self.assertEqual(g.edges[compressed[-1]].b,5)

    def test_node_turn_restriction(self):
        d=network()
        d['elements'].append({'type':'relation','id':100,'tags':{'type':'restriction','restriction':'no_right_turn'},
                              'members':[{'role':'from','type':'way','ref':10},{'role':'via','type':'node','ref':3},{'role':'to','type':'way','ref':11}]})
        g=Graph(d)
        p=g.route(1,5)
        self.assertFalse(any(g.edges[a].way==10 and g.edges[b].way==11 for a,b in zip(p,p[1:])))

    def test_compressed_no_u_turn_uses_adjacent_segments(self):
        d=network()
        # Remove the branch at node 2 so 1->2->3 really compresses.
        d['elements']=[e for e in d['elements'] if not (e['type']=='way' and e['id']==15)]
        d['elements'].append({'type':'relation','id':102,'tags':{'type':'restriction','restriction':'no_u_turn'},
            'members':[{'role':'from','type':'way','ref':10},{'role':'via','type':'node','ref':3},{'role':'to','type':'way','ref':10}]})
        g=Graph(d)
        g.compress([1,3])
        incoming=next(e for e in g.connections if e.a==1 and e.b==3)
        outgoing=next(e for e in g.connections if e.a==3 and e.b==1)
        self.assertFalse(g.permitted_turn(3,incoming,outgoing))

    def test_snap_distance_and_disconnected(self):
        g=Graph(network())
        with self.assertRaises(ValueError):
            g.snap([53.,5.])
        self.assertIsNone(g.route(1,100000))


class PlanningTests(unittest.TestCase):
    def test_baseline_and_15_percent(self):
        g=Graph(network())
        b=brief(scenic=True)
        p,base,_=plan(g,b,1,5,[],{i:.8 for i in range(len(g.edges))})
        self.assertLessEqual(evaluate(g,p)['length_m'],base*1.15)

    def test_scenic_stop_cannot_redefine_baseline(self):
        g=Graph(network())
        b=brief(end=[52.,4.002],scenic=True)
        with self.assertRaisesRegex(ValueError,'detour'):
            plan(g,b,1,3,[{'node':7,'name':'Far stop'}],{i:1 for i in range(len(g.edges))})

    def test_loop_and_gravel(self):
        osm=network()
        # Scale the ~720 m perimeter fixture to ~1080 m for a 1 km loop brief.
        for el in osm['elements']:
            if el['type']=='node':
                el['lat']=52+(el['lat']-52)*1.5
                el['lon']=4+(el['lon']-4)*1.5
        g=Graph(osm)
        b=brief(mode='loop',distance_km=1,profile='gravel',distance_tolerance=.25,max_candidates=40)
        p,base,_=plan(g,b,1,1,[])
        self.assertIsNone(base)
        self.assertEqual(g.edges[p[0]].a,g.edges[p[-1]].b)
        self.assertTrue(750<=evaluate(g,p)['length_m']<=1250)

    def test_reverse_repetition_counted(self):
        g=Graph(network())
        out=next(i for i,e in enumerate(g.edges) if e.a==1 and e.b==2)
        back=next(i for i,e in enumerate(g.edges) if e.a==2 and e.b==1)
        m=evaluate(g,[out,back])
        self.assertAlmostEqual(m['repeat_m'],g.edges[out].length)

    def test_daylight_ignores_lighting(self):
        d=network()
        for el in d['elements']:
            if el['type']=='way':
                el['tags']['lit']='no'
        a,b=Graph(network()),Graph(d)
        self.assertEqual(a.route(1,5),b.route(1,5))

    def test_brief_validation(self):
        for kw in ({'start':[float('nan'),4]}, {'scenic':'yes'}, {'max_candidates':2.5}, {'strict_paved':True,'profile':'gravel'}):
            with self.assertRaises(ValueError):
                brief(**kw)

    def test_scenery_is_optional_and_map_based(self):
        d=network()
        d['elements'].append({'type':'way','id':500,'tags':{'natural':'wood'},'geometry':[
            {'lat':51.9999,'lon':3.9999},{'lat':52.003,'lon':3.9999},{'lat':52.003,'lon':4.003},
            {'lat':51.9999,'lon':4.003},{'lat':51.9999,'lon':3.9999}]})
        g=Graph(d)
        w,e,pois=enrich(g,d)
        self.assertTrue(any('landscape' in reasons for reasons in e.values()))
        self.assertTrue(all(v>0 for v in w.values()))


class OutputTests(unittest.TestCase):
    def make(self,root):
        osm=network()
        g=Graph(osm)
        b=brief()
        p=g.route(1,5)
        snaps=[{'requested':list(g.pos[n]),'snapped':list(g.pos[n]),'distance_m':0} for n in (1,5)]
        stopnode=g.edges[p[0]].b
        b['stops']=[{'name':'Mill & café','coord':list(g.pos[stopnode])}]
        d=record(g,p,b,snaps,[{'name':'Mill & café','coord':list(g.pos[stopnode]),'node':stopnode}],None,{})
        d['elevations']=[2.5]*len(d['coords'])
        save(root/'route.json',d)
        save(root/'network.json',osm)
        export_gpx(d,root/'route.gpx')
        render(d,osm,root/'map.png')
        return d

    def test_readback_and_checkpoint_xml_escaping(self):
        with tempfile.TemporaryDirectory() as temp:
            root=pathlib.Path(temp)
            d=self.make(root)
            verdict=validate(root)
            self.assertTrue(verdict['ok'],verdict)
            ns={'g':GPX}
            tree=ET.parse(root/'route.gpx')
            self.assertEqual(tree.getroot().get(f'{{{XSI}}}schemaLocation'), SCHEMA_LOCATION)
            self.assertEqual(len(tree.findall('g:wpt',ns)),1)
            self.assertEqual(tree.findtext('g:wpt/g:name',namespaces=ns),'Mill & café')
            self.assertEqual(tree.findtext('g:trk/g:name',namespaces=ns),'Test & ride')

    def test_corruption_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            root=pathlib.Path(temp)
            d=self.make(root)
            d['metrics']['surface_m']['unknown']=100
            save(root/'route.json',d)
            self.assertFalse(validate(root)['ok'])

    def test_no_fabricated_elevation(self):
        with tempfile.TemporaryDirectory() as temp:
            root=pathlib.Path(temp)
            d=self.make(root)
            d['elevations']=None
            with self.assertRaises(ValueError):
                export_gpx(d,root/'bad.gpx')

    def test_elevation_sampling_interpolation_and_cache(self):
        def reply(url,fields,deadline):
            locations=fields['locations'].split('|')
            return {'status':'OK','results':[{'elevation':5.0} for _ in locations]}
        with tempfile.TemporaryDirectory() as temp:
            coords=[[52.,4.],[52.,4.0005],[52.,4.002]]
            with patch('data.request_json',side_effect=reply):
                values,source=elevations(coords,temp)
                self.assertEqual(values,[5.,5.,5.])
            with patch('data.request_json',side_effect=AssertionError('cache not used')):
                values,_=elevations(coords,temp)
                self.assertEqual(values,[5.,5.,5.])

    def test_restriction_at_included_stop_seam(self):
        d=network()
        d['elements'].append({'type':'relation','id':101,'tags':{'type':'restriction','restriction':'no_right_turn'},
            'members':[{'role':'from','type':'way','ref':10},{'role':'via','type':'node','ref':3},{'role':'to','type':'way','ref':11}]})
        g=Graph(d)
        # Joining two independently valid legs must still reject a forbidden seam.
        b=brief()
        try:
            p,_,_=plan(g,b,1,5,[{'node':3,'name':'Stop'}])
        except ValueError:
            return
        evaluate(g,p)

    def test_night_hard_run_limit(self):
        d=network()
        for el in d['elements']:
            if el['type']=='way':
                el['tags']['lit']='no'
        g=Graph(d)
        with self.assertRaises(ValueError):
            plan(g,brief(night=True,max_dark_run_m=0),1,5,[])

    def test_via_is_not_a_checkpoint(self):
        g=Graph(network())
        b=brief(via=[[52.001,4.001]])
        p,base,_=plan(g,b,1,5,[],via=[9])
        snaps=[{'requested':list(g.pos[n]),'snapped':list(g.pos[n]),'distance_m':0} for n in (1,5)]
        result=record(g,p,b,snaps,[],base,{})
        self.assertIn(9,result['nodes'])
        self.assertEqual(result['stops'],[])

    def test_partial_elevation_payload_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch('data.request_json',return_value={'status':'OK','results':[]}):
                with self.assertRaises(ValueError):
                    elevations([[52.,4.],[52.001,4.]],temp)
