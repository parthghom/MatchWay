"""JSON-compatible shared ride snapshot; never includes OTP or credentials."""
import json


def shared_snapshot(ride):
    if ride.shared_plan is None:
        return None
    return json.loads(json.dumps({
        "version": 1, "plan": ride.shared_plan.to_dict(),
        "drop_stops": ride.drop_stops, "drop_cursor": ride.drop_cursor,
        "dropped_riders": ride.dropped_riders, "quoted_payments": ride.quoted_payments,
        "fare_breakdown": ride.fare_breakdown, "payments": ride.payments,
    }, allow_nan=False))
