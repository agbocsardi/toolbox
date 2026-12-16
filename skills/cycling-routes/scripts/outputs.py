"""Both exports consume the same canonical expanded route record."""
import math
import pathlib
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from graph import metres

GPX = 'http://www.topografix.com/GPX/1/1'
CLUE = 'http://www.cluetrust.com/XML/GPXDATA/1/0'
XSI = 'http://www.w3.org/2001/XMLSchema-instance'
SCHEMA_LOCATION = f'{GPX} https://www.topografix.com/GPX/1/1/gpx.xsd {CLUE} https://www.cluetrust.com/Schemas/gpxdata10.xsd'
ET.register_namespace('', GPX)
ET.register_namespace('gpxdata', CLUE)
ET.register_namespace('xsi', XSI)


def export_gpx(record, path):
    elevations = record.get('elevations')
    if not elevations or len(elevations) != len(record['coords']) or not all(math.isfinite(v) for v in elevations):
        raise ValueError('GPX export requires a real finite elevation for every point.')
    tag = lambda name: f'{{{GPX}}}{name}'
    root = ET.Element(tag('gpx'), {'version': '1.1', 'creator': 'Cody cycling-routes',
                                  'xmlns:gpxdata': CLUE, f'{{{XSI}}}schemaLocation': SCHEMA_LOCATION})
    meta = ET.SubElement(root, tag('metadata'))
    title = record['brief'].get('name', 'Cycling route')
    ET.SubElement(meta, tag('name')).text = title
    link = ET.SubElement(meta, tag('link'), {'href': 'https://www.coros.com'})
    ET.SubElement(link, tag('text')).text = 'COROS'
    ET.SubElement(meta, tag('time')).text = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
    for stop in record['stops']:
        lat, lon = stop['checkpoint_coord']
        w = ET.SubElement(root, tag('wpt'), {'lat': f'{lat:.7f}', 'lon': f'{lon:.7f}'})
        ET.SubElement(w, tag('ele')).text = str(elevations[stop['track_index']])
        ET.SubElement(w, tag('name')).text = stop['name']
        ext = ET.SubElement(w, tag('extensions'))
        # Working COROS export uses these children in the GPX default namespace.
        ET.SubElement(ext, tag('coros_type')).text = '3'
        ET.SubElement(ext, tag('coros_flag')).text = '1'
    trk = ET.SubElement(root, tag('trk'))
    ET.SubElement(trk, tag('name')).text = title
    ET.SubElement(trk, tag('type')).text = 'cycling'
    seg = ET.SubElement(trk, tag('trkseg'))
    for (lat, lon), ele in zip(record['coords'], elevations):
        pt = ET.SubElement(seg, tag('trkpt'), {'lat': f'{lat:.7f}', 'lon': f'{lon:.7f}'})
        ET.SubElement(pt, tag('ele')).text = str(ele)
    ET.indent(root)
    ET.ElementTree(root).write(path, encoding='utf-8', xml_declaration=True)


def render(record, osm, path):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import matplotlib.patheffects as pe
    from matplotlib.collections import LineCollection, PolyCollection
    from matplotlib.lines import Line2D
    coords = record['coords']
    lat = sum(c[0] for c in coords)/len(coords)
    lon = sum(c[1] for c in coords)/len(coords)
    sx, sy = 111195*math.cos(math.radians(lat)), 111195
    def xy(p):
        return ((p[1]-lon)*sx, (p[0]-lat)*sy)
    points = [xy(p) for p in coords]
    xs, ys = zip(*points)
    width, height = max(1600, max(xs)-min(xs)), max(1600, max(ys)-min(ys))
    ratio = height/width
    fig, ax = plt.subplots(figsize=(8, min(18, max(7, 7*ratio))), dpi=150)
    fig.patch.set_facecolor('#f7f6f2')
    ax.set_facecolor('#f7f6f2')
    margin = max(width, height)*.06
    ax.set_xlim(min(xs)-margin, max(xs)+margin)
    ax.set_ylim(min(ys)-margin, max(ys)+margin)
    ax.set_aspect('equal')
    roads, major, areas, area_colors, waters, labels = [], [], [], [], [], []
    for el in osm.get('elements', []):
        t = el.get('tags', {})
        geom = el.get('geometry', [])
        if len(geom) < 2:
            continue
        line = [xy((p['lat'], p['lon'])) for p in geom if 'lat' in p]
        if len(line) < 2:
            continue
        if not any(ax.get_xlim()[0] <= p[0] <= ax.get_xlim()[1] and ax.get_ylim()[0] <= p[1] <= ax.get_ylim()[1] for p in line):
            continue
        if t.get('highway'):
            (major if t['highway'] in {'motorway', 'trunk', 'primary', 'secondary'} else roads).append(line)
        if t.get('waterway'):
            waters.append(line)
        if line[0] == line[-1]:
            color = '#cbdfe7' if t.get('natural') == 'water' else '#dae4d1' if t.get('natural') in {'wood','heath','wetland'} or t.get('landuse') in {'forest','meadow'} or t.get('leisure') == 'park' else None
            if color:
                areas.append(line)
                area_colors.append(color)
    if areas:
        ax.add_collection(PolyCollection(areas, facecolors=area_colors, edgecolors='none', zorder=0))
    for lines, color, lw in [(roads, '#d5d3ca', .65), (major, '#b9b5ad', 1.1), (waters, '#b5d3e1', 1.2)]:
        ax.add_collection(LineCollection(lines, colors=color, linewidths=lw, zorder=1))
    palette = {'smooth_paved':'#3174a5', 'paving':'#9c6d44', 'gravel':'#609359', 'other_unpaved':'#ba5a46', 'unknown':'#9a839e'}
    night = record['brief'].get('night')
    if night:
        palette = {'yes':'#c49a21', 'no':'#46464b', 'unknown':'#9a839e'}
    grouped = {k: [] for k in palette}
    label_cells, labelled = set(), set()
    for j, segment in enumerate(record['segments']):
        key = segment['tags'].get('lit') if night else segment['surface']
        key = key if key in palette else 'unknown'
        grouped[key].append([points[j], points[j+1]])
        name = segment['tags'].get('name')
        if name and name not in labelled and segment['length_m'] >= 25:
            a, b = points[j], points[j+1]
            mid = ((a[0]+b[0])/2, (a[1]+b[1])/2)
            cell = (int(mid[0]/max(width/5, 200)), int(mid[1]/max(height/10, 200)))
            if cell not in label_cells and len(labels) < 22:
                labels.append((name, mid))
                label_cells.add(cell)
                labelled.add(name)
    ax.add_collection(LineCollection([[a,b] for a,b in zip(points,points[1:])], colors='white', linewidths=5.5, zorder=3))
    for key, lines in grouped.items():
        ax.add_collection(LineCollection(lines, colors=palette[key], linewidths=3, zorder=4))
    cumulative, last_arrow = 0, -math.inf
    spacing = max(500, record['metrics']['length_m']/14)
    for a, b, segment in zip(points, points[1:], record['segments']):
        cumulative += segment['length_m']
        if cumulative-last_arrow >= spacing and segment['length_m'] > 15:
            ax.annotate('', xy=b, xytext=a, arrowprops={'arrowstyle':'-|>', 'color':'#24333e', 'lw':1.3, 'mutation_scale':12}, zorder=5)
            last_arrow = cumulative
    for name, mid in labels:
        ax.text(*mid, name, fontsize=7, ha='center', va='center', zorder=7,
                path_effects=[pe.withStroke(linewidth=3, foreground='#f7f6f2')])
    ax.scatter(*points[0], color='#226648', edgecolor='white', s=65, zorder=8)
    if record['brief']['mode'] != 'loop':
        ax.scatter(*points[-1], color='#a74745', edgecolor='white', s=65, zorder=8)
    for j, stop in enumerate(record['stops'], 1):
        p = xy(stop['checkpoint_coord'])
        ax.scatter(*p, color='#253847', s=90, edgecolor='white', zorder=9)
        ax.text(*p, str(j), color='white', fontsize=8, ha='center', va='center', zorder=10)
        ax.annotate(stop['name'], p, xytext=(7,9), textcoords='offset points', fontsize=8, zorder=10,
                    path_effects=[pe.withStroke(linewidth=3, foreground='#f7f6f2')])
    left, right = ax.get_xlim()
    bottom, top = ax.get_ylim()
    ax.annotate('N', xy=(right-.06*(right-left), top-.06*(top-bottom)),
                xytext=(right-.06*(right-left), top-.13*(top-bottom)), ha='center', fontsize=11,
                arrowprops={'arrowstyle':'-|>', 'color':'#263744'}, zorder=11)
    bx, by = left+.06*(right-left), bottom+.04*(top-bottom)
    ax.plot([bx,bx+1000], [by,by], color='#263744', lw=2.5, zorder=11)
    ax.text(bx+500, by+.012*(top-bottom), '1 km', fontsize=8, ha='center', zorder=11)
    ax.set_xticks([])
    ax.set_yticks([])
    for spine in ax.spines.values():
        spine.set_visible(False)
    m = record['metrics']
    fig.suptitle(record['brief']['name'], fontsize=15, color='#263744', y=.985)
    ax.set_title(f"{m['length_m']/1000:.1f} km · {m['counts']['turns']} estimated turns · {record['brief']['profile']}", fontsize=9, pad=12)
    legend = [Line2D([0],[0], color=c, lw=3, label=k.replace('_',' ')) for k,c in palette.items() if grouped[k]]
    fig.legend(handles=legend, loc='lower center', ncol=min(3,len(legend)), fontsize=8, frameon=False, bbox_to_anchor=(.5,.025))
    fig.text(.5,.008,'© OpenStreetMap contributors · ODbL | Surface/lighting tags may be incomplete', ha='center', fontsize=7, color='#5e6264')
    fig.subplots_adjust(top=.92, bottom=.1, left=.04, right=.96)
    fig.savefig(path, facecolor=fig.get_facecolor())
    plt.close(fig)
