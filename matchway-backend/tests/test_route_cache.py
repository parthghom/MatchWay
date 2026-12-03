import copy
import threading
from concurrent.futures import ThreadPoolExecutor
import pytest
from app.services import route_cache as rc, ola_maps, ola_places

A=(18.4636,73.8682); B=(18.4575,73.8508); C=(18.4459,73.8572)
POLY='_p~iF~ps|U_ulLnnqC_mqNvxq`@'
def response():
    return {'status':'SUCCESS','routes':[{'legs':[{'distance':3390,'duration':728}],'overview_polyline':POLY}]}

def test_keys():
    k=rc.build_route_key
    assert k(A,B)==k(list(A),list(B))==k((A[0]+0.00000001,A[1]),B)
    assert k(A,B)!=k(B,A)
    assert k(A,B,[C,A])!=k(A,B,[A,C])
    assert k(A,B,endpoint='directions/basic')!=k(A,B)
    assert k((-0.0,0),B)==k((0,0),B)
    for opts in ({'alternatives':False},{'alternatives':True},{'steps':True},{'mode':'driving'},{'overview':'full'},{'language':'en'}):
        assert k(A,B,**opts)!=k(A,B)
    assert k(A,B,language='EN')==k(A,B,language='en')

@pytest.mark.parametrize('point', [(91,0),(0,181),(float('nan'),0),(0,float('inf')),(True,0),('1',2),(1,),None])
def test_invalid_coordinates(point):
    with pytest.raises(ValueError): rc.build_route_key(point,B)

@pytest.mark.parametrize('opts',[{'precision':-1},{'precision':9},{'precision':True},{'mode':'plane'},{'alternatives':1},{'steps':'yes'},{'overview':'bad'},{'language':'bad code'},{'endpoint':'other'},{'waypoints':'bad'},{'waypoints':[A]*26},{'api_key':'secret'},{'token':'secret'},{'unknown':1}])
def test_invalid_options(opts):
    with pytest.raises(ValueError): rc.build_route_key(A,B,**opts)

@pytest.mark.parametrize('ttl',[0,-1,True,float('nan'),float('inf'),'5'])
def test_invalid_ttl(ttl):
    with pytest.raises(ValueError): rc.RouteCache(ttl_seconds=ttl)

def test_ttl_copy_stats():
    t=[0]; c=rc.RouteCache(clock=lambda:t[0],ttl_seconds=5); v={'x':[1]}
    assert c.get('k') is None
    c.put('k',v); v['x'].append(2)
    got=c.get('k'); got['x'].append(3)
    t[0]=4; assert c.get('k')=={'x':[1]}
    t[0]=5; assert c.get('k') is None
    assert c.stats()=={'hits':2,'misses':2,'expirations':1,'size':0,'inflight':0}
    c.put('k',1,ttl_seconds=2); t[0]=7; assert c.get('k') is None

def test_capacity_invalidate_clear():
    c=rc.RouteCache(max_entries=2); c.put('a',1); c.put('b',2); c.get('a'); c.put('c',3)
    assert c.get('b') is None and c.size()==2
    assert c.invalidate('a') and not c.invalidate('a'); c.clear(); assert c.size()==0
    with pytest.raises(ValueError): c.put('x',None)
    with pytest.raises(TypeError): c.put('',1)

@pytest.mark.parametrize('round_no',range(10))
def test_single_flight(round_no):
    c=rc.RouteCache(); barrier=threading.Barrier(8,timeout=5); entered=threading.Event(); release=threading.Event(); calls=[]
    def fetch():
        calls.append(1); entered.set(); assert release.wait(5); return {'x':[1]}
    def worker():
        barrier.wait(); return c.get_or_fetch('k',fetch)
    with ThreadPoolExecutor(max_workers=8) as pool:
        fs=[pool.submit(worker) for _ in range(8)]
        try: assert entered.wait(5)
        finally: release.set()
        results=[f.result(timeout=5) for f in fs]
    assert len(calls)==1 and sum(not hit for _,hit in results)==1
    results[0][0]['x'].append(2)
    assert all(v=={'x':[1]} for v,_ in results[1:])
    assert c.stats()=={'hits':7,'misses':1,'expirations':0,'size':1,'inflight':0}

def test_unrelated_keys():
    c=rc.RouteCache(); entered=threading.Event(); release=threading.Event()
    def slow():
        entered.set(); assert release.wait(5); return 1
    with ThreadPoolExecutor(max_workers=2) as pool:
        f=pool.submit(c.get_or_fetch,'slow',slow)
        try:
            assert entered.wait(5)
            assert pool.submit(c.get_or_fetch,'fast',lambda:2).result(timeout=3)==(2,False)
            assert not f.done()
        finally: release.set()
        assert f.result(timeout=5)==(1,False)

def test_failure_recovery():
    c=rc.RouteCache(); entered=threading.Event(); release=threading.Event()
    def fail():
        entered.set(); assert release.wait(5); raise RuntimeError('failed')
    with ThreadPoolExecutor(max_workers=5) as pool:
        leader=pool.submit(c.get_or_fetch,'k',fail)
        try:
            assert entered.wait(5)
            waiters=[pool.submit(c.get_or_fetch,'k',lambda:7) for _ in range(4)]
        finally: release.set()
        with pytest.raises(RuntimeError,match='failed'): leader.result(timeout=5)
        results=[f.result(timeout=5) for f in waiters]
    assert sum(not hit for _,hit in results)==1
    assert c.stats()=={'hits':3,'misses':2,'expirations':0,'size':1,'inflight':0}

def test_uncacheable():
    c=rc.RouteCache()
    for _ in range(2): assert c.get_or_fetch('k',lambda:1,lambda v:False)==(1,False)
    assert c.stats()['misses']==2 and c.size()==0 and c.stats()['inflight']==0

@pytest.mark.parametrize('bad',[None,{}, {'status':'FAILED'}, {'status':'SUCCESS','routes':[]}])
def test_invalid_response(bad): assert not rc.route_response_cacheable(bad)

@pytest.mark.parametrize('field,value',[('distance',-1),('duration',float('nan')),('distance',True),('duration','2'),('distance',None)])
def test_every_leg(field,value):
    r=response(); r['routes'][0]['legs'].append({'distance':1,'duration':1,field:value})
    assert not rc.route_response_cacheable(r)

@pytest.mark.parametrize('poly',[None,'','!!bad','??',123,{'points':'bad'}])
def test_every_route(poly):
    r=response(); other=copy.deepcopy(r['routes'][0]); other['overview_polyline']=poly; r['routes'].append(other)
    assert not rc.route_response_cacheable(r)

def test_valid_response():
    r=response(); assert rc.route_response_cacheable(r)
    r['routes'][0]['overview_polyline']={'points':POLY}; assert rc.route_response_cacheable(r)

@pytest.fixture
def routing(monkeypatch,tmp_path):
    monkeypatch.chdir(tmp_path); monkeypatch.setenv('OLA_MAPS_API_KEY','test-only')
    t=[0]; c=rc.RouteCache(clock=lambda:t[0],ttl_seconds=5); monkeypatch.setattr(rc,'_shared_route_cache',c)
    return c,t

def test_shared_services_and_expiry(routing):
    c,t=routing; calls=[]
    def post(*args): calls.append(1); return response()
    assert ola_maps.route_distance_km(*A,*B,http_post=post)==(3.39,12.13)
    assert ola_places.route_line(*A,*B,http_post=post)['points']==ola_places.decode_polyline(POLY)
    assert len(calls)==1; t[0]=5
    ola_places.route_line(*A,*B,http_post=post); assert len(calls)==2
    assert c.stats()['expirations']==1

def test_warm_cache_missing_credentials(routing,monkeypatch):
    ola_maps.route_distance_km(*A,*B,http_post=lambda *a:response()); monkeypatch.delenv('OLA_MAPS_API_KEY')
    for fn in (ola_maps.route_distance_km,ola_places.route_line):
        with pytest.raises(RuntimeError,match='Ola Maps key missing'): fn(*A,*B,http_post=lambda *a:pytest.fail('HTTP called'))

@pytest.mark.parametrize('kind',['failed','empty','exception','bad_poly','missing_poly','ok'])
def test_errors_and_uncacheable_integration(routing,kind):
    c,_=routing; calls=[]
    def post(*args):
        calls.append(1); r=response()
        if kind=='exception': raise RuntimeError('network')
        if kind=='failed': r['status']='FAILED'
        if kind=='empty': r['routes']=[]
        if kind=='bad_poly': r['routes'][0]['overview_polyline']='!!bad'
        if kind=='missing_poly': del r['routes'][0]['overview_polyline']
        if kind=='ok': r['status']='OK'
        return r
    for _ in range(2):
        if kind in ('failed','empty','exception'):
            with pytest.raises((ValueError,RuntimeError)): ola_maps.route_distance_km(*A,*B,http_post=post)
        elif kind=='ok': assert ola_places.route_line(*A,*B,http_post=post)['km']==3.39
        else: assert ola_maps.route_distance_km(*A,*B,http_post=post)==(3.39,12.13)
    assert len(calls)==2 and c.size()==0 and c.stats()['inflight']==0
