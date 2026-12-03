import math
import random
import json
from pathlib import Path
import pytest
from app.engine.segment_spatial_index import SegmentSpatialIndex, xyz, norm, sub
from app.services.route_segments import build_route_segments
from app.services.route_geometry import extract_route_geometry
from app.services.road_overlap import calculate_overlap, OverlapConfig


def line(a,b,y=0):
    return [(18.5+y/111195,73.8+a/105450),(18.5+y/111195,73.8+b/105450)]

@pytest.mark.parametrize('start,end,expected',[(0,100,100),(50,150,50),(30,130,70),(80,180,20),(100,200,0),(200,300,0),(-50,150,100)])
def test_partial(start,end,expected):
    r=calculate_overlap(line(0,100),line(start,end))
    assert r.overlap_percent==pytest.approx(expected,abs=.001)

@pytest.mark.parametrize('offset,expected',[(0,100),(3,100),(7,100),(9,0),(20,0)])
def test_parallel(offset,expected):
    assert calculate_overlap(line(0,100),line(0,100,offset)).overlap_percent==pytest.approx(expected,abs=.01)

def test_reverse():
    assert calculate_overlap(line(0,100),line(100,0)).shared_distance_m==0

def test_crossing():
    a=line(0,100); p=line(50,50)[0]
    b=[(p[0]-.001,p[1]),(p[0]+.001,p[1])]
    assert calculate_overlap(a,b).shared_distance_m==0

def test_repeat_capacity():
    a=line(0,100); b=a+[a[0],a[1]]
    r=calculate_overlap(b,a)
    assert r.shared_distance_m==pytest.approx(r.route_b_length_m,abs=.001)
    assert calculate_overlap(b,b).overlap_percent==pytest.approx(100,abs=.001)

def test_different_sampling():
    a=line(0,100); b=[line(i,i)[0] for i in range(0,101,7)]+[a[-1]]
    assert calculate_overlap(a,b).overlap_percent==pytest.approx(100,abs=.001)

@pytest.mark.parametrize('threshold,expected',[(69,True),(71,False),(0,True),(100,False)])
def test_threshold(threshold,expected):
    assert calculate_overlap(line(0,100),line(30,130),OverlapConfig(threshold_percent=threshold)).meets_threshold==expected

@pytest.mark.parametrize('kw',[{'distance_m':0},{'angle_deg':90},{'angle_deg':-1},{'threshold_percent':101},{'threshold_percent':-1},{'cell_size_m':float('nan')},{'max_candidate_pairs':0},{'max_interval_operations':False}])
def test_bad_config(kw):
    with pytest.raises(ValueError): OverlapConfig(**kw)

def test_limits():
    with pytest.raises(ValueError): calculate_overlap(line(0,100),line(0,100),OverlapConfig(max_candidate_pairs=1))
    with pytest.raises(ValueError): calculate_overlap(line(0,100),line(0,100),OverlapConfig(max_interval_operations=1))

def test_symmetry():
    a=line(0,100); b=line(30,150,3)
    assert calculate_overlap(a,b).shared_distance_m==calculate_overlap(b,a).shared_distance_m

def test_empty_index():
    assert SegmentSpatialIndex().query(build_route_segments(line(0,100)).segments[0])==()

def test_long_interior_and_duplicates():
    s=build_route_segments(line(0,1000),max_segment_length_m=2000).segments[0]
    q=build_route_segments(line(490,510)).segments[0]
    idx=SegmentSpatialIndex([s],cell_size_m=10)
    assert idx.query(q)==(s,)
    assert idx.query(build_route_segments(line(2000,2020)).segments[0])==()

def test_antimeridian():
    a=[(0,179.9999),(0,-179.9999)]
    assert calculate_overlap(a,a).overlap_percent==100

@pytest.mark.parametrize('kw',[{'cell_size_m':0},{'cell_size_m':-1},{'max_cell_entries':1},{'max_segments':1}])
def test_index_limits(kw):
    with pytest.raises(ValueError): SegmentSpatialIndex(build_route_segments(line(0,100)),**kw)

def test_query_limits():
    s=build_route_segments(line(0,100)).segments[0]
    idx=SegmentSpatialIndex([s],max_query_cells=1)
    with pytest.raises(ValueError): idx.query(s,100)
    with pytest.raises(ValueError): idx.query(s,-1)

@pytest.mark.parametrize('seed',range(10))
def test_random_candidate_completeness(seed):
    rng=random.Random(seed)
    segs=[build_route_segments(line(x,x+rng.uniform(1,19),rng.uniform(-40,40))).segments[0] for x in [rng.uniform(-100,100) for _ in range(50)]]
    idx=SegmentSpatialIndex(segs,cell_size_m=13)
    for q in segs:
        found=idx.query(q,25)
        # Independent sampled chord reference: any sample pair within radius must be retrieved.
        def samples(s):
            a,b=xyz(s.start),xyz(s.end)
            return [tuple(x+(y-x)*i/4 for x,y in zip(a,b)) for i in range(5)]
        for s in segs:
            if any(norm(sub(a,b))<=25 for a in samples(q) for b in samples(s)):
                assert s in found
        assert found==tuple(s for s in segs if s in found)

@pytest.mark.parametrize('name,legs',[('baseline',1),('waypoints_pipe',4)])
def test_real_fixture(name,legs):
    p=Path(__file__).parent/'fixtures'/'ola'/'phase12'/f'{name}.json'
    route=extract_route_geometry(json.loads(p.read_text())['response'],expected_legs=legs)
    r=calculate_overlap(route,route)
    assert r.overlap_percent==pytest.approx(100,abs=.01)
    assert r.shared_distance_m<=min(r.route_a_length_m,r.route_b_length_m)


def test_exact_threshold():
    a=[(0,0),(0,.001)]; b=[(0,.0003),(0,.0013)]
    r=calculate_overlap(a,b)
    assert r.overlap_percent==pytest.approx(70,abs=1e-8)
    assert r.meets_threshold


def test_repeated_traversal_not_double_credited():
    a=line(0,100)+[line(0,0)[0],line(100,100)[0],line(200,200)[0]]
    b=line(0,200)
    r=calculate_overlap(a,b)
    assert r.shared_distance_m==pytest.approx(r.route_b_length_m,abs=.001)


def test_real_distinct_routes():
    root=Path(__file__).parent/'fixtures'/'ola'/'phase12'
    a,b=[extract_route_geometry(json.loads((root/f'{name}.json').read_text())['response']) for name in ('baseline','waypoints_pipe')]
    r=calculate_overlap(a,b)
    assert 0<r.overlap_percent<100
    assert r==calculate_overlap(a,b)
    assert r.shared_distance_m==calculate_overlap(b,a).shared_distance_m


def test_polar_index():
    a=build_route_segments([(89.9999,0),(89.9999,90)]).segments[0]
    assert SegmentSpatialIndex([a]).query(a,0)==(a,)


def test_invalid_coordinate():
    from dataclasses import replace
    a=build_route_segments(line(0,100)).segments[0]
    with pytest.raises(ValueError): SegmentSpatialIndex([replace(a,start=(91,0))])


def test_zero_radius_and_distinct_repeated_entries():
    a=build_route_segments(line(0,100)).segments[0]
    assert SegmentSpatialIndex([a,a]).query(a,0)==(a,a)
