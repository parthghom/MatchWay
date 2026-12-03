from concurrent.futures import ThreadPoolExecutor
from threading import Event
import pytest
from app.engine.ride_service import RideService
from app.engine.driver_dispatch import DriverDispatcher
from app.services.shared_routing import SharedPlanner
from app.services.route_cache import RouteCache
from test_shared_routing import provider, book, A, B, C


def service():
    return RideService(DriverDispatcher(), SharedPlanner(provider))


def test_empty_room_removed():
    s = service(); a = book(s, 'a', B)
    s.cancel_request('a')
    with pytest.raises(KeyError): s.room_status(a.room_id)


def test_completed_room_removed_and_otp_cleared():
    s = service(); a = book(s, 'a', B)
    s.dispatcher.set_location('d','Driver','cab',*A)
    s.vote_continue('a'); ride = s.confirm_ride(a.room_id)
    assert s.start_ride(ride.ride_id, ride.otp)
    assert ride.otp is None
    s.drop_riders(ride.ride_id,'d',0); s.complete_ride(ride.ride_id)
    with pytest.raises(KeyError): s.room_status(a.room_id)
    assert s.complete_ride(ride.ride_id) == ride.payments


def test_stale_vote_rejected():
    s = service(); a = book(s,'a',C)
    version = s.room_status(a.room_id)['plan_version']
    book(s,'b',B)
    with pytest.raises(ValueError): s.vote_continue('a',plan_version=version)
    assert not s.room_status(a.room_id)['accepted']


def test_concurrent_booking_capacity():
    s = service()
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda i: book(s,str(i),B),range(8)))
    for rid in {r.room_id for r in results}:
        room = s.rooms_by_id.get(rid)
        assert len(room.members) <= room.capacity
    assert sum(len(s.rooms_by_id.get(r).members) for r in s.rooms_by_id.keys()) == 8


@pytest.mark.parametrize('clear',[False,True])
def test_inflight_invalidation(clear):
    c=RouteCache(); entered=Event(); release=Event()
    def fetch():
        entered.set(); assert release.wait(2); return {'old':1}
    with ThreadPoolExecutor(max_workers=1) as pool:
        f=pool.submit(c.get_or_fetch,'k',fetch)
        assert entered.wait(2)
        if clear: c.clear()
        else: c.invalidate('k')
        release.set(); assert f.result(timeout=2)[0]=={'old':1}
    assert c.get('k') is None
    assert c.get_or_fetch('k',lambda:{'new':1})[0]=={'new':1}


def test_wait_timeout():
    c=RouteCache(wait_timeout=.01); entered=Event(); release=Event()
    def fetch():
        entered.set(); assert release.wait(2); return 1
    with ThreadPoolExecutor(max_workers=1) as pool:
        f=pool.submit(c.get_or_fetch,'k',fetch)
        assert entered.wait(2)
        try:
            with pytest.raises(TimeoutError): c.get_or_fetch('k',lambda:2)
        finally: release.set()
        assert f.result(timeout=2)==(1,False)
