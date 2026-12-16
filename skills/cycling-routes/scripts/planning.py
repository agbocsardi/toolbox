"""Bounded candidates plus local repair, sharing one evaluator and solver."""
import math
import random
import time
from graph import metres
from metrics import evaluate, path_key


def length(g, p):
    return sum(g.edges[i].length for i in p)


def score(g, p, scenic=None, target=None):
    m = evaluate(g, p)
    value = m['length_m']+m['counts']['turns']*50+m['counts']['crossings']*70+m['counts']['signals']*100+m['counts']['potential_road_conflicts']*35+m['repeat_m']*8
    if scenic:
        value += sum(g.edges[i].length*(scenic.get(i, 1)-1) for i in p)
    if target:
        value += abs(m['length_m']-target)*5
    return value


def plan(g, brief, start, end, stops, scenic=None, via=()):
    deadline = time.monotonic()+brief['search_seconds']
    opts = dict(profile=brief['profile'], strict=brief['strict_paved'], night=brief['night'], deadline=deadline)
    g.compress([start, end]+[s['node'] for s in stops]+list(via))
    def feasible(p):
        m=evaluate(g,p)
        for key,lit in (('max_dark_run_m','no'),('max_unknown_lighting_run_m','unknown')):
            limit=brief.get(key)
            if brief['night'] and limit is not None and m['longest_lighting_run_m'][lit]>limit:
                return False
        return True
    def join(points, scenic_weights=None):
        out, used = [], set()
        for a, b in zip(points, points[1:]):
            p = g.route(a, b, scenic=scenic_weights, used=used if brief['mode'] == 'loop' else frozenset(), **opts)
            if p is None:
                return None
            out.extend(p)
            used.update(path_key(g, i) for i in p)
        if out:
            try:
                evaluate(g, out)
            except ValueError:
                return None
        return out
    baseline = None
    if brief['mode'] == 'a_to_b':
        baseline = g.route(start, end, **opts)
        if not baseline or not feasible(baseline):
            raise ValueError('No suitable direct baseline found under the same surface/lighting constraints; bounded search does not prove none exists.')
        base_m = length(g, baseline)
        cap = base_m*(1+brief['max_detour_percent']/100)
        paths = []
        for weights in ([None, scenic] if scenic else [None]):
            p = join([start]+[s['node'] for s in stops]+list(via)+[end], weights)
            if p and feasible(p) and (not brief['scenic'] or length(g, p) <= cap+1e-6):
                paths.append(p)
        if not paths:
            raise ValueError('No route through included stops fits the scenic detour budget; drop a stop or explicitly change the brief.')
        selected = min(paths, key=lambda p: score(g, p, scenic))
        target, lower, upper = None, 0, cap if brief['scenic'] else math.inf
    else:
        target = brief['distance_km']*1000
        lower, upper = target*(1-brief['distance_tolerance']), target*(1+brief['distance_tolerance'])
        rng = random.Random(brief['seed'])
        origin = g.pos[start]
        anchors = list(g.adj)
        paths = []
        radius_scale = .7
        # Three-anchor templates create loops, not single-anchor out-and-backs.
        for trial in range(brief['max_candidates']):
            if time.monotonic() > deadline:
                break
            count = 3 if trial % 2 == 0 else 4
            radius = target/(2*count*math.sin(math.pi/count)) * radius_scale * rng.uniform(.8, 1.2)
            rotation = rng.uniform(0, 2*math.pi)
            # Put the start ON the template circumference, not at its centre.
            # A ring centred on home adds two radial stems and tends to overshoot.
            centre = (origin[0]+math.cos(rotation)*radius/111195,
                      origin[1]+math.sin(rotation)*radius/(111195*math.cos(math.radians(origin[0]))))
            points = []
            for j in range(1, count):
                theta = rotation+math.pi+2*math.pi*j/count
                ll = (centre[0]+math.cos(theta)*radius/111195,
                      centre[1]+math.sin(theta)*radius/(111195*math.cos(math.radians(origin[0]))))
                points.append(min(anchors, key=lambda n: metres(ll, g.pos[n])))
            try:
                p = join([start]+[s['node'] for s in stops]+list(via)+points+[start], scenic)
            except TimeoutError:
                break
            if p:
                routed_m=length(g,p)
                if routed_m>0:
                    radius_scale=max(.2,min(1.3,radius_scale*(target/routed_m)**.5))
                if lower <= routed_m <= upper and feasible(p):
                    paths.append(p)
        if not paths:
            raise ValueError('No loop found within requested distance tolerance/search budget. Do not silently relax the brief.')
        selected = min(paths, key=lambda p: score(g, p, scenic, target))
        base_m = None
    # Local bypasses around clusters of manoeuvres / unattractive sections.
    protected = {s['node'] for s in stops} | set(via)
    m = evaluate(g, selected)
    indices = []
    cumulative = 0
    events = [e['at_m'] for e in m['events']['turns']]
    for j, i in enumerate(selected):
        if any(abs(cumulative-at) < 50 for at in events) or (scenic and scenic.get(i, 1) > 1.1):
            indices.append(j)
        cumulative += g.edges[i].length
    for j in indices[:brief['repair_attempts']]:
        if time.monotonic() >= deadline:
            break
        a, b = max(0, j-5), min(len(selected), j+6)
        segment_nodes = {g.edges[i].b for i in selected[a:b-1]}
        if protected & segment_nodes:
            continue
        src, dst = g.edges[selected[a]].a, g.edges[selected[b-1]].b
        # Compression must expose these repair endpoints too.
        g.compress([start, end, src, dst]+list(protected))
        try:
            replacement = g.route(src, dst, scenic=scenic, banned=frozenset(selected[max(a,j):min(b,j+1)]), **opts)
            if replacement is None:
                continue
            candidate = selected[:a]+replacement+selected[b:]
            if candidate and lower <= length(g, candidate) <= upper and feasible(candidate) and score(g, candidate, scenic, target) < score(g, selected, scenic, target):
                evaluate(g, candidate)  # catches seam restrictions as well as connectivity
                selected = candidate
                break  # indices refer to original path; don't reuse after a splice
        except (TimeoutError, ValueError):
            continue
    return selected, base_m, baseline
