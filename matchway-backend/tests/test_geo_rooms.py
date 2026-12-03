from conftest import auth_headers
import os
os.environ["MATCHWAY_STORAGE"] = "memory"
import pytest
from fastapi.testclient import TestClient
from app.main import app
from app import state
from app.engine.virtual_rooms import RoomManager
from app.models.rider import Rider
from app.models.ride_request import RideRequest

client = TestClient(app)
LAT, LON = 18.5204, 73.8567
DROP_LAT, DROP_LON = 18.5590, 73.7868


def north(metres):
    return LAT + metres / 111320


def rider(i, gender="male"):
    return Rider(id=f"r{i}", name=f"N{i}", gender=gender, preference="mix")


def req(i, destination="Mall", vehicle="cab"):
    return RideRequest(id=f"q{i}", rider_id=f"r{i}", flow="campus_to_destination", destination=destination,
                       vehicle_type=vehicle, time_window_start=100, time_window_end=200)


def test_nearby_pickups_share_a_room_even_with_different_names():
    rm = RoomManager()
    a = rm.assign(rider(1), req(1, "Phoenix Mall gate 1"), pickup=(LAT, LON), drop=(DROP_LAT, DROP_LON))
    b = rm.assign(rider(2), req(2, "Phoenix Mall gate 2"), pickup=(north(8), LON), drop=(DROP_LAT + 0.0003, DROP_LON))
    assert a is b


def test_pickup_beyond_50m_gets_its_own_room():
    rm = RoomManager()
    a = rm.assign(rider(1), req(1), pickup=(LAT, LON), drop=(DROP_LAT, DROP_LON))
    b = rm.assign(rider(2), req(2), pickup=(north(60), LON), drop=(DROP_LAT, DROP_LON))
    assert a is not b


def test_drop_beyond_100m_gets_its_own_room():
    rm = RoomManager()
    a = rm.assign(rider(1), req(1), pickup=(LAT, LON), drop=(DROP_LAT, DROP_LON))
    b = rm.assign(rider(2), req(2), pickup=(LAT, LON), drop=(DROP_LAT + 0.0015, DROP_LON))   # about 165 m
    c = rm.assign(rider(3), req(3), pickup=(LAT, LON), drop=(DROP_LAT + 0.0007, DROP_LON))   # about 78 m
    assert a is not b
    assert a is c


def test_closest_room_wins():
    rm = RoomManager()
    # two single-rider rooms: r1 is 40 m south, r2 is 5 m north (they are 45 m apart, so separate? no:
    # 45 m <= 50 m, so r2 would join r1; use bikes-free cabs but force two rooms with different times)
    far = req(1); far.time_window_start, far.time_window_end = 0, 50
    room_far = rm.assign(rider(1), far, pickup=(north(-40), LON), drop=None)
    near = req(2); near.time_window_start, near.time_window_end = 300, 400
    room_near = rm.assign(rider(2), near, pickup=(north(5), LON), drop=None)
    assert room_far is not room_near          # their time windows do not overlap
    me = req(3); me.time_window_start, me.time_window_end = 0, 400
    # both rooms accept r3 on time, but r3 stands next to r2 (5 m) and 45 m from r1
    got = rm.assign(rider(3), me, pickup=(north(0), LON), drop=None)
    assert got is room_near


def test_every_member_must_be_within_50m_not_just_the_first():
    rm = RoomManager()
    a = rm.assign(rider(1), req(1), pickup=(north(0), LON), drop=None)
    b = rm.assign(rider(2), req(2), pickup=(north(45), LON), drop=None)
    c = rm.assign(rider(3), req(3), pickup=(north(90), LON), drop=None)   # 45 m from r2 but 90 m from r1
    assert a is b
    assert c is not a


def test_removing_a_rider_forgets_the_place():
    rm = RoomManager()
    r1 = rider(1)
    q1 = req(1)
    rm.assign(r1, q1, pickup=(LAT, LON), drop=None)
    rm.remove("r1", q1)
    assert rm.room_count() == 0
    assert not rm.places.contains("r1")


# ---- through the API ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def fresh_state():
    state.reset()


def book(i, lat, lon, drop_lat=DROP_LAT, drop_lon=DROP_LON, vehicle="cab", dname="Mall"):
    return client.post("/rides/request", json={
        "rider": {"id": f"r{i}", "name": f"N{i}", "gender": "male", "preference": "mix"},
        "request": {"id": f"q{i}", "rider_id": f"r{i}", "flow": "campus_to_destination", "destination": dname,
                    "vehicle_type": vehicle, "time_window_start": 600, "time_window_end": 660},
        "route": [f"from{i}", dname],
        "pickup_lat": lat, "pickup_lon": lon, "km": 5.0,
        "pickup_name": f"from{i}", "drop_lat": drop_lat, "drop_lon": drop_lon, "drop_name": dname,
    }, headers=auth_headers({'rider': {'id': f'r{i}', 'name': f'N{i}', 'gender': 'male', 'preference': 'mix'}, 'request': {'id': f'q{i}', 'rider_id': f'r{i}', 'flow': 'campus_to_destination', 'destination': dname, 'vehicle_type': vehicle, 'time_window_start': 600, 'time_window_end': 660}, 'route': [f'from{i}', dname], 'pickup_lat': lat, 'pickup_lon': lon, 'km': 5.0, 'pickup_name': f'from{i}', 'drop_lat': drop_lat, 'drop_lon': drop_lon, 'drop_name': dname}['rider']['id']))


def test_api_riders_with_different_coordinates_get_matched():
    a = book(1, LAT, LON, dname="Mall A").json()
    b = book(2, north(12), LON, DROP_LAT + 0.0002, DROP_LON, dname="Mall B").json()
    assert a["room_id"] == b["room_id"]
    assert b["matches"] == ["r1"]
    assert len(client.get(f"/rooms/{a['room_id']}", headers=auth_headers('r1')).json()["members"]) == 2


def test_api_people_nearby_counts_by_tier():
    book(1, LAT, LON)
    book(2, north(6), LON)        # 6 m
    book(3, north(15), LON)       # 15 m
    book(4, north(40), LON)       # 40 m
    book(5, north(500), LON)      # far away: not counted
    book(6, north(3), LON, vehicle="auto")   # other vehicle: not counted
    tiers = client.get("/riders/r1/nearby", headers=auth_headers(state.current.rides.identity('/riders/r1/nearby'.split('/')[2]))).json()["tiers"]
    assert tiers == [{"radius_m": 10, "count": 1}, {"radius_m": 20, "count": 2}, {"radius_m": 50, "count": 3}]


def test_api_nearby_forgets_cancelled_riders_and_unknown_rider_is_404():
    book(1, LAT, LON)
    book(2, north(5), LON)
    assert client.get("/riders/r1/nearby", headers=auth_headers(state.current.rides.identity('/riders/r1/nearby'.split('/')[2]))).json()["tiers"][0]["count"] == 1
    client.post("/rides/cancel", json={"rider_id": "r2"}, headers=auth_headers(state.current.rides.identity('r2')))
    assert client.get("/riders/r1/nearby", headers=auth_headers(state.current.rides.identity('/riders/r1/nearby'.split('/')[2]))).json()["tiers"][0]["count"] == 0
    assert client.get("/riders/nobody/nearby", headers=auth_headers(state.current.rides.identity('/riders/nobody/nearby'.split('/')[2]))).status_code == 404
