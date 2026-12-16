#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["osmium>=4.1,<5", "matplotlib>=3.8,<4", "pillow>=10,<13"]
# ///
"""Offline regression checks for the local PBF adapter and elevation-free GPX."""
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from route_local import extract, write_gpx, GPX
from route import normalise
from graph import Graph

OSM = '''<osm version="0.6" generator="test">
<node id="1" lat="51.000" lon="5.000"/>
<node id="2" lat="51.001" lon="5.000"><tag k="barrier" v="bollard"/></node>
<node id="3" lat="51.002" lon="5.000"/>
<way id="10"><nd ref="1"/><nd ref="2"/><tag k="highway" v="cycleway"/></way>
<way id="11"><nd ref="2"/><nd ref="3"/><tag k="highway" v="cycleway"/></way>
<relation id="20"><member type="way" ref="10" role="from"/><member type="node" ref="2" role="via"/><member type="way" ref="11" role="to"/><tag k="type" v="restriction"/><tag k="restriction" v="no_straight_on"/></relation>
</osm>'''

class LocalTests(unittest.TestCase):
    def test_extract_preserves_geometry_and_restriction(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'tiny.osm'; p.write_text(OSM)
            brief=normalise({'start':[51,5], 'end':[51.002,5]})
            osm=extract(p,brief,.01)
            g=Graph(osm)
            self.assertEqual(g.pos[1],(51,5))
            self.assertEqual(g.node_tags[2]['barrier'],'bollard')
            self.assertEqual(g.restrictions[(2,10)],[('no_straight_on',11)])
            self.assertTrue(g.edges)
    def test_gpx_has_no_invented_heights_and_has_named_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'route.gpx'
            d={'brief':{'name':'Test'},'coords':[[51,5],[51.001,5]],'stops':[{'name':'Cafe','checkpoint_coord':[51.001,5]}]}
            write_gpx(d,path)
            root=ET.parse(path).getroot()
            self.assertEqual(len(root.findall('.//{%s}trkpt'%GPX)),2)
            self.assertEqual(root.findall('.//{%s}ele'%GPX),[])
            self.assertEqual(root.find('{%s}wpt/{%s}name'%(GPX,GPX)).text,'Cafe')

if __name__ == '__main__':
    unittest.main()
