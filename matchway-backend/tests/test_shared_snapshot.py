from types import SimpleNamespace
from app.storage.shared_snapshot import shared_snapshot


def test_snapshot_json_and_no_otp():
    ride = SimpleNamespace(shared_plan=SimpleNamespace(to_dict=lambda: {"geometry": {"points": ((1,2),(3,4))}}), drop_stops=[{"name":"A"}], drop_cursor=1, dropped_riders=["r"], quoted_payments=[("r", 10)], fare_breakdown={}, payments=None, otp="1234")
    data = shared_snapshot(ride)
    assert data["plan"]["geometry"]["points"] == [[1,2],[3,4]]
    assert data["drop_cursor"] == 1
    assert "otp" not in data
    ride.shared_plan = None
    assert shared_snapshot(ride) is None
