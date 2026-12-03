import pytest
from test_stabilization import service
from test_shared_routing import book, B, C


def test_cancellation_reopens_group_and_requires_new_approval():
    s = service()
    a = book(s, 'a', C)
    b = book(s, 'b', B)
    assert a.room_id == b.room_id
    old = s.room_status(a.room_id)['plan_version']
    s.vote_continue('a', plan_version=old)
    s.cancel_request('b')
    status = s.room_status(a.room_id)
    assert status['cancellation']['revision'] == 1
    assert status['accepted'] == [] and not status['ready']
    assert status['route_available']
    assert s.request_driver(a.room_id) is None
    with pytest.raises(ValueError):
        s.vote_continue('a', plan_version=old)
    assert s.vote_continue('a', plan_version=status['plan_version'])['ready']


def test_replacement_can_join_reopened_room():
    s = service()
    a = book(s, 'a', C)
    book(s, 'b', B)
    s.cancel_request('b')
    replacement = book(s, 'c', B)
    assert replacement.room_id == a.room_id
    status = s.room_status(a.room_id)
    assert {m['rider_id'] for m in status['members']} == {'a', 'c'}
    assert not status['accepted'] and not status['ready']


def test_confirmed_cancellation_releases_driver_and_revokes_otp():
    from test_shared_routing import A
    s = service(); a = book(s,'a',C); book(s,'b',B)
    s.dispatcher.set_location('d','Driver','cab',*A)
    s.vote_continue('a'); s.vote_continue('b')
    ride = s.confirm_ride(a.room_id); otp = ride.otp
    s.cancel_request('b')
    assert ride.status == 'cancelled' and ride.otp is None
    assert s.ride_of_driver('d') is None
    assert not s.otp_service.verify(ride.ride_id,otp)
    assert not s.room_status(a.room_id)['ready']
    with pytest.raises(ValueError): s.start_ride(ride.ride_id,otp)


def test_replacement_timeout_requires_fresh_approval():
    s = service(); a = book(s,'a',C); book(s,'b',B); s.cancel_request('b')
    status = s.room_status(a.room_id,now=0)
    waiting = s.vote_continue('a',now=0,plan_version=status['plan_version'],decision='replace')
    assert waiting['replacement_seconds_left'] == 120
    expired = s.room_status(a.room_id,now=120)
    assert expired['replacement_expired'] and not expired['ready']
    with pytest.raises(ValueError): s.vote_continue('a',now=120,plan_version=waiting['plan_version'])
    assert s.vote_continue('a',now=120,plan_version=expired['plan_version'])['ready']


def test_active_ride_cancellation_rejected_without_mutation():
    from test_shared_routing import A
    s = service(); a = book(s,'a',C); book(s,'b',B)
    s.dispatcher.set_location('d','Driver','cab',*A)
    s.vote_continue('a'); s.vote_continue('b'); ride = s.confirm_ride(a.room_id)
    assert s.start_ride(ride.ride_id,ride.otp)
    with pytest.raises(ValueError): s.cancel_request('b')
    assert ride.status == 'in_progress' and set(ride.rider_ids)=={'a','b'}
    assert s.ride_of_driver('d') is ride


def test_replacement_search_ends_on_join_and_old_quote_rejected():
    s=service(); a=book(s,'a',C); book(s,'b',B); s.cancel_request('b')
    v=s.room_status(a.room_id)['plan_version']
    search=s.vote_continue('a',plan_version=v,decision='replace')
    assert book(s,'c',B).room_id==a.room_id
    status=s.room_status(a.room_id)
    assert status['replacement_seconds_left'] is None and not status['ready']
    with pytest.raises(ValueError): s.vote_continue('a',plan_version=search['plan_version'])
    assert not s.vote_continue('a',plan_version=status['plan_version'])['ready']
    assert s.vote_continue('c',plan_version=status['plan_version'])['ready']
