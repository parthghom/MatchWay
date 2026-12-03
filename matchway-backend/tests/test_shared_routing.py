"""Synthetic road-provider tests; no network or straight-line production fallback."""
import pytest
from app.services.shared_routing import SharedPlanner, RoadOption, PlanningConfig, OlaRoadProvider
from app.services.route_geometry import RouteGeometry, LegGeometry
from app.services.road_quality import assess_route
from app.engine.kd_tree import haversine_m
from app.engine.fare import segment_payments
from app.engine.ride_service import RideService
from app.engine.driver_dispatch import DriverDispatcher
from app.models.rider import Rider
from app.models.ride_request import RideRequest
from app.models.driver import Driver

A=(18.5,73.8); B=(18.51,73.8); C=(18.52,73.8); D=(18.5,73.82)

def provider(origin, stops):
    pts=(origin,)+tuple(stops)
    legs=[]; raw=[]
    for i,(a,b) in enumerate(zip(pts,pts[1:])):
        d=haversine_m(*a,*b); t=d/10
        legs.append(LegGeometry(i,i,i+1,(a,b),d,t,d,a,b,0,0))
        raw.append({'distance':d,'duration':t,'steps':[]})
    g=RouteGeometry(pts,tuple(legs),sum(l.distance_m for l in legs),sum(l.duration_s for l in legs))
    return [RoadOption(g,assess_route({'legs':raw},geometry_points=pts))]

def test_overlap_and_order():
    p=SharedPlanner(provider)
    a=p.passenger('a',A,C); b=p.passenger('b',A,B)
    plan=p.plan([a,b]); assert plan.order==(('b',),('a',)); assert plan.overlap_percent>99
    assert p.plan([a,p.passenger('c',A,D)]) is None

def test_same_drop():
    p=SharedPlanner(provider); plan=p.plan([p.passenger('a',A,B),p.passenger('b',A,B)])
    assert plan.order==(('a','b'),)

def test_pickup_limit():
    p=SharedPlanner(provider); assert p.plan([p.passenger('a',A,C),p.passenger('b',(18.501,73.8),C)]) is None

def test_detour_rejected():
    def bad(origin,stops):
        if len(stops)>1: return []
        return provider(origin,stops)
    p=SharedPlanner(bad); assert p.plan([p.passenger('a',A,C),p.passenger('b',A,B)]) is None

@pytest.mark.parametrize('vehicle', ['cab','auto','bike'])
def test_solo_fare(vehicle):
    from app.engine.fare import vehicle_fare
    payments,breakdown=segment_payments(vehicle,[1234],[['a']]); assert payments==[('a',vehicle_fare(vehicle,1.234))]

def test_shared_fare():
    payments,breakdown=segment_payments('cab',[1000,2000],[['a'],['b']]); assert dict(payments)=={'a':30,'b':70}
    assert sum(x['amount'] for x in breakdown)==100

@pytest.mark.parametrize('dist,groups', [([-1],[['a']]),([float('nan')],[['a']]),([1,2],[['a']]),([1,2],[['a'],['a']]),([1],[[]])])
def test_invalid_fare(dist,groups):
    with pytest.raises(ValueError): segment_payments('cab',dist,groups)

def test_rounding():
    payments,breakdown=segment_payments('cab',[.3,.3,.3],[['a'],['b'],['c']]); assert round(sum(a for _,a in payments),2)==40.02

def book(s,id,drop,**kw):
    rider=Rider(id=id,name=id,gender=kw.get('gender','male'),preference=kw.get('preference','mix'))
    req=RideRequest(id='q'+id,rider_id=id,flow='campus_to_destination',destination=id,vehicle_type=kw.get('vehicle','cab'),time_window_start=kw.get('start',100),time_window_end=kw.get('end',200))
    return s.request_ride(rider,req,['Gate',id],*A,999,drop_lat=drop[0],drop_lon=drop[1])

def test_service_lifecycle():
    dispatch=DriverDispatcher(); s=RideService(dispatch,SharedPlanner(provider))
    a=book(s,'a',C); b=book(s,'b',B); assert a.room_id==b.room_id
    assert b.matches==['a']; assert s.riders.get('a').km<3
    assert s.room_status(a.room_id)['individual_fares']
    dispatch.set_location('d','Driver','cab',*A)
    assert s.confirm_ride(a.room_id) is None
    s.vote_continue('a'); s.vote_continue('b')
    ride=s.confirm_ride(a.room_id); assert ride.shared_plan.order==(('b',),('a',))
    assert s.start_ride(ride.ride_id,ride.otp)
    with pytest.raises(ValueError): s.complete_ride(ride.ride_id)
    with pytest.raises(ValueError): s.drop_riders(ride.ride_id,'wrong',0)
    with pytest.raises(ValueError): s.drop_riders(ride.ride_id,'d',1)
    s.drop_riders(ride.ride_id,'d',0); s.drop_riders(ride.ride_id,'d',0)
    assert ride.dropped_riders==['b'] and dispatch.drivers.get('d').is_busy
    s.drop_riders(ride.ride_id,'d',1); assert s.complete_ride(ride.ride_id)==ride.quoted_payments
    assert s.complete_ride(ride.ride_id)==ride.quoted_payments
    assert not dispatch.drivers.get('d').is_busy

@pytest.mark.parametrize('kwargs',[{'vehicle':'auto'},{'start':300,'end':400},{'gender':'female','preference':'female_only'}])
def test_constraints(kwargs):
    s=RideService(DriverDispatcher(),SharedPlanner(provider)); a=book(s,'a',C); b=book(s,'b',B,**kwargs); assert a.room_id!=b.room_id

def test_cancel_replans():
    s=RideService(DriverDispatcher(),SharedPlanner(provider)); a=book(s,'a',C); book(s,'b',B); s.cancel_request('b'); assert s.room_status(a.room_id)['shared_plan']['drop_order']==[['a']]

def test_failure_no_registration():
    def fail(*args): raise RuntimeError('offline')
    s=RideService(DriverDispatcher(),SharedPlanner(fail))
    with pytest.raises(ValueError): book(s,'a',B)
    assert not s.riders.contains('a')

@pytest.mark.parametrize('fixture', ['baseline','waypoints_pipe'])
def test_real_fixture_provider(fixture, monkeypatch):
    import json
    from pathlib import Path
    from urllib.parse import urlparse,parse_qs
    from app.services.route_geometry import extract_route_geometry
    from app.services.route_cache import RouteCache
    data=json.loads((Path(__file__).parent/'fixtures'/'ola'/'phase12'/(fixture+'.json')).read_text())['response']
    g=extract_route_geometry(data); calls=[]
    def post(url,headers):
        calls.append(parse_qs(urlparse(url).query)); return data
    monkeypatch.setenv('OLA_MAPS_API_KEY','fake-key')
    p=OlaRoadProvider(post,RouteCache()); stops=tuple(l.end_location for l in g.legs)
    result=p(g.legs[0].start_location,stops)
    assert result[0].geometry.distance_m==g.distance_m
    assert p(g.legs[0].start_location,stops)[0].geometry==result[0].geometry
    assert len(calls)==1 and calls[0]['alternatives']==['true']
    if len(stops)>1: assert len(calls[0]['waypoints'][0].split('|'))==len(stops)-1
    with pytest.raises(ValueError): p(A,stops)

def test_capacity_and_group_approval():
    s=RideService(DriverDispatcher(),SharedPlanner(provider))
    a=book(s,'a',B,vehicle='auto')
    for r in ['b','c']: assert book(s,r,B,vehicle='auto').room_id==a.room_id
    assert book(s,'d',B,vehicle='auto').room_id!=a.room_id
    s.vote_continue('a'); s.vote_continue('b'); assert not s.room_status(a.room_id)['ready']
    s.vote_continue('c'); assert s.room_status(a.room_id)['ready']

def test_cancel_invalidates_votes():
    s=RideService(DriverDispatcher(),SharedPlanner(provider)); a=book(s,'a',C); book(s,'b',B)
    s.vote_continue('a'); s.vote_continue('b'); s.cancel_request('b')
    assert not s.room_status(a.room_id)['ready'] and not s.room_status(a.room_id)['accepted']

def test_excessive_detour_even_with_overlap():
    from dataclasses import replace
    def slow(origin,stops):
        opts=provider(origin,stops)
        if len(stops)>1:
            o=opts[0]; legs=tuple(replace(l,duration_s=l.duration_s*2) for l in o.geometry.legs)
            return [replace(o,geometry=replace(o.geometry,legs=legs,duration_s=sum(l.duration_s for l in legs)))]
        return opts
    p=SharedPlanner(slow); assert p.plan([p.passenger('a',A,C),p.passenger('b',A,B)]) is None

@pytest.mark.parametrize('kwargs',[{'detour_ratio':-1},{'extra_seconds':float('nan')},{'max_orders':25},{'snap_m':True}])
def test_config(kwargs):
    with pytest.raises(ValueError): PlanningConfig(**kwargs)

def test_provider_missing_key(monkeypatch):
    monkeypatch.delenv('OLA_MAPS_API_KEY',raising=False)
    with pytest.raises(RuntimeError): OlaRoadProvider(lambda *args: pytest.fail('network'))(A,(B,))

def test_provider_bad_response(monkeypatch):
    monkeypatch.setenv('OLA_MAPS_API_KEY','fake')
    with pytest.raises(ValueError): OlaRoadProvider(lambda *args:{'status':'FAIL'})(A,(B,))
