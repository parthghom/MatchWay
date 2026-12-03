# fare.py handles the calculation of ride costs based on vehicle type,
# travel distance, and the number of riders sharing the vehicle.

import math
from app.engine.kd_tree import haversine_m
from app.models.constants import VEHICLE_CAPACITY

# Configuration for fares
BASE_FARE = {"cab": 40.0, "auto": 25.0, "bike": 15.0}
PER_KM = {"cab": 20.0, "auto": 15.0, "bike": 10.0}

def distance_km(lat1, lon1, lat2, lon2):
    """Returns the distance between two points in kilometers."""
    return haversine_m(lat1, lon1, lat2, lon2) / 1000.0

def vehicle_fare(vehicle_type, km):
    """Calculates the total cost for a vehicle over a given distance."""
    if vehicle_type not in BASE_FARE:
        raise ValueError(f"Unknown vehicle type: {vehicle_type}")
    if km < 0:
        raise ValueError("Distance cannot be negative")

    total = BASE_FARE[vehicle_type] + (PER_KM[vehicle_type] * km)
    return round(total, 2)

def approximate_fare_range(vehicle_type, km, riders=1):
    """Returns a (low, high) tuple for the estimated share per rider."""
    if vehicle_type not in VEHICLE_CAPACITY:
        raise ValueError(f"Unknown vehicle type: {vehicle_type}")
    full_cap = VEHICLE_CAPACITY[vehicle_type]

    # Low: exact share if vehicle is full
    low = exact_fare(vehicle_type, km, full_cap)
    # High: exact share with current number of riders
    high = exact_fare(vehicle_type, km, riders)

    return (low, high)

def exact_fare(vehicle_type, km, riders):
    """Returns the fare share for a single rider."""
    if riders < 1:
        raise ValueError("Riders must be at least 1")
    if vehicle_type not in VEHICLE_CAPACITY or riders > VEHICLE_CAPACITY[vehicle_type]:
        raise ValueError(f"Riders exceed capacity for {vehicle_type}")

    total = vehicle_fare(vehicle_type, km)
    return round(total / riders, 2)

def split_payment(vehicle_type, km, rider_ids):
    """Divides the total fare among riders, handling rounding remainders."""
    num_riders = len(rider_ids)
    total_fare = vehicle_fare(vehicle_type, km)
    share = exact_fare(vehicle_type, km, num_riders)

    # Calculate total allocated so far
    allocated = round(share * num_riders, 2)
    remainder = round(total_fare - allocated, 2)

    results = []
    for i, r_id in enumerate(rider_ids):
        amount = share
        if i == 0:
            amount = round(amount + remainder, 2)
        results.append((r_id, amount))

    return results


def segment_payments(vehicle_type, leg_distances_m, drop_order):
    """Split base fare among all riders, each road leg among those still aboard.
    Allocate integer paise by deterministic equal-share remainder, conserving the vehicle total.
    Returns (payments, per-leg breakdown). No pickup approach charge.
    """
    from decimal import Decimal, ROUND_HALF_UP
    distances = tuple(leg_distances_m)
    groups = tuple(tuple(g) for g in drop_order)
    ids = [r for g in groups for r in g]
    if (vehicle_type not in VEHICLE_CAPACITY or not 1 <= len(ids) <= VEHICLE_CAPACITY[vehicle_type]
            or len(ids) != len(set(ids)) or len(groups) != len(distances) or any(not g for g in groups)):
        raise ValueError('invalid fare manifest')
    if any(isinstance(d,bool) or not isinstance(d,(int,float)) or not math.isfinite(d) or d<0 for d in distances):
        raise ValueError('invalid leg distance')
    # Round cumulative vehicle charges, so rounding across legs cannot inflate total.
    def cents(v):
        return int(v.quantize(Decimal('1'), rounding=ROUND_HALF_UP))
    running = Decimal(str(BASE_FARE[vehicle_type]))*100
    total = cents(running)
    amounts = {r:0 for r in ids}
    breakdown=[]
    def allocate(cost, aboard, kind):
        q, rem = divmod(cost,len(aboard))
        shares=[]
        for i,r in enumerate(sorted(aboard)):
            n=q+(i<rem); amounts[r]+=n; shares.append({'rider_id':r,'amount':n/100})
        breakdown.append({'kind':kind,'amount':cost/100,'shares':shares})
    aboard=list(ids)
    allocate(total,aboard,'base')
    for i,(d,g) in enumerate(zip(distances,groups)):
        running += Decimal(str(PER_KM[vehicle_type]))*Decimal(str(d))/10
        next_total=cents(running)
        allocate(next_total-total,aboard,i)
        total=next_total
        aboard=[r for r in aboard if r not in g]
    return [(r,amounts[r]/100) for r in ids], breakdown
