from conftest import auth_headers, driver_headers
from fastapi.testclient import TestClient
from app.main import app
from app import state
from app.state import reset
from app.storage import get_repository, MemoryRepository
from app.models.rider import Rider
from app.models.ride_request import RideRequest
from app.models.driver import Driver


def confirm_and_accept(client, room_id):
    """A driver is offered the ride and accepts it; returns the confirm data the riders see."""
    from app import state
    first = client.post("/rides/confirm", json={"room_id": room_id}, headers=auth_headers('r1')).json()
    assert first["confirmed"] is False and first.get("offered") is True      # waiting for the driver
    ride = state.current.rides.ride_for_room(room_id)
    assert client.post("/rides/driver/accept", json={"ride_id": ride.ride_id, "driver_id": ride.driver_id}, headers=driver_headers(ride.driver_id)).status_code == 200
    return client.post("/rides/confirm", json={"room_id": room_id}, headers=auth_headers('r1')).json()

def test_storage_basic_flow():
    reset()
    client = TestClient(app)

    # 1. Driver and Spot
    driver_payload = {"id": "d1", "name": "Driver 1", "vehicle_type": "cab", "latitude": 12.9, "longitude": 77.5}
    client.post("/drivers", json=driver_payload, headers=driver_headers(driver_payload['id']))

    spot_payload = {"spot_id": "s1", "name": "Spot 1", "latitude": 12.9, "longitude": 77.5}
    client.post("/spots", json=spot_payload)

    # Check repo
    assert "d1" in state.current.repo.drivers
    assert "s1" in state.current.repo.spots

    # 2. Full Ride Flow
    rider1_data = {"id": "r1", "name": "Rider 1", "gender": "male", "preference": "mix"}
    rider2_data = {"id": "r2", "name": "Rider 2", "gender": "male", "preference": "mix"}

    req_payload = {
        "rider": rider1_data,
        "request": {"id": "req1", "rider_id": "r1", "flow": "campus_to_destination", "destination": "Mall", "vehicle_type": "cab", "time_window_start": 100, "time_window_end": 200},
        "route": ["Campus", "Mall"],
        "pickup_lat": 12.9,
        "pickup_lon": 77.5,
        "km": 10.0
    }

    res1 = client.post("/rides/request", json=req_payload, headers=auth_headers(req_payload.get('user_id') or req_payload['rider']['id']))
    room_id = res1.json()["room_id"]

    # Rider 2
    req_payload2 = {
        "rider": rider2_data,
        "request": {"id": "req2", "rider_id": "r2", "flow": "campus_to_destination", "destination": "Mall", "vehicle_type": "cab", "time_window_start": 100, "time_window_end": 200},
        "route": ["Campus", "Mall"],
        "pickup_lat": 12.9,
        "pickup_lon": 77.5,
        "km": 10.0
    }
    client.post("/rides/request", json=req_payload2, headers=auth_headers(req_payload2.get('user_id') or req_payload2['rider']['id']))

    # Confirm
    conf = confirm_and_accept(client, room_id)
    ride_id = conf["ride_id"]
    otp = conf["otp"]

    # Start
    client.post("/rides/start", json={"ride_id": ride_id, "otp": otp}, headers=driver_headers(state.current.rides.rides.get(ride_id).driver_id))

    # Complete
    client.post("/rides/complete", json={"ride_id": ride_id}, headers=driver_headers(state.current.rides.rides.get(ride_id).driver_id))

    # Review
    client.post("/rides/review", json={"ride_id": ride_id, "reviewer_id": "r1", "target_id": "r2", "stars": 5}, headers=auth_headers(state.current.rides.identity('r1')))

    # Verify Repo
    ride_obj = state.current.repo.rides.get(ride_id)
    assert ride_obj.status == "completed"
    assert len(state.current.repo.reviews) == 1
    assert state.current.repo.riders.get("r2").compatibility_score == 3.6

def test_state_rebuild_from_repo():
    reset()
    client = TestClient(app)

    driver_payload = {"id": "d_persist", "name": "Driver Persist", "vehicle_type": "cab", "latitude": 12.9, "longitude": 77.5}
    client.post("/drivers", json=driver_payload, headers=driver_headers(driver_payload['id']))

    spot_payload = {"spot_id": "s_persist", "name": "Spot Persist", "latitude": 12.9, "longitude": 77.5}
    client.post("/spots", json=spot_payload)

    repo = state.current.repo

    # Rebuild state on SAME repo
    from app.state import reset as state_reset
    state_reset(repo=repo)

    # Check if driver and spot came back
    resp = client.get("/drivers", headers=auth_headers('r1'))
    assert resp.status_code == 200
    assert any(d["id"] == "d_persist" for d in resp.json())
    assert state.current.spots.size() > 0

def test_get_repository_memory_default():
    import os
    os.environ["MATCHWAY_STORAGE"] = "memory"
    repo = get_repository()
    assert isinstance(repo, MemoryRepository)
