from fastapi import APIRouter, Depends, Header, HTTPException
from app import state
from app.auth import get_current_user
from app.api.schemas import (
    DropStopRequest,
    SpotRequest, SpotResponse, RideRequestPayload, RideRequestResponse,
    ConfirmRequest, CancelRequest, ContinueRequest, ConfirmResponse, StartRideRequest, StartRideResponse,
    CompleteRideRequest, CompleteRideResponse, ReviewRequest, ReviewResponse,
    DriverLocationRequest, DriverOfflineRequest, DriverAnswerRequest,
    VerifyEmailRequest, VerifyImageRequest, VerifySelfieRequest, VerifyResponse, UserVerifyStatus, FareEstimateResponse
)
from app.models.driver import Driver
from app.engine.fare import distance_km, approximate_fare_range, vehicle_fare
from app.models.constants import VEHICLE_CAPACITY

from functools import wraps
import base64
import time
from app.engine.ride_service import OFFER_SECONDS
import datetime
import binascii

router = APIRouter()

def locked_endpoint(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        with state.current.rides._lock:
            store = state.current.transactional
            if store is None:
                return fn(*args, **kwargs)
            try:
                store.claim()
            except Exception:
                raise HTTPException(503, "Ride writer unavailable")
            inbox = state.current.notifications
            from app.storage.transactional import event_state, publish_changes
            before = event_state(state.current.rides)
            try:
                result = fn(*args, **kwargs)
            except Exception:
                # Some handlers mutate state before raising (e.g. OTP attempts).
                try:
                    store.commit(state.current.rides, inbox.pending)
                    inbox.pending.clear()
                except Exception:
                    raise HTTPException(503, "Ride storage unavailable")
                raise
            try:
                publish_changes(state.current.rides, inbox, before)
                store.commit(state.current.rides, inbox.pending)
                inbox.pending.clear()
            except Exception:
                raise HTTPException(503, "Ride storage unavailable")
            return result
    return wrapped

def require_identity(user, expected):
    if user.id != expected:
        raise HTTPException(status_code=403, detail="Not authorized")

def require_driver(user):
    profile = state.current.profiles.get_profile(user.id)
    if not profile or profile.get("role") != "driver" or profile.get("status") != "approved":
        raise HTTPException(status_code=403, detail="Approved driver profile required")

def require_rider(user, rider_id):
    svc = state.current.rides
    if not svc.user_of_rider.contains(rider_id):
        raise HTTPException(status_code=404, detail="Not authorized")
    require_identity(user, svc.user_of_rider.get(rider_id))

def require_room(user, room_id):
    svc = state.current.rides
    if not svc.rooms_by_id.contains(room_id):
        raise HTTPException(status_code=404, detail="Room not found")
    if not any(svc.user_of_rider.contains(r) and svc.user_of_rider.get(r) == user.id
               for r in svc.rooms_by_id.get(room_id).rider_ids()):
        raise HTTPException(status_code=403, detail="Not authorized")

def require_ride(user, ride_id, driver=False):
    svc = state.current.rides
    if not svc.rides.contains(ride_id):
        raise HTTPException(status_code=404, detail="Ride not found")
    ride = svc.rides.get(ride_id)
    if driver:
        require_identity(user, ride.driver_id)
    elif not any(svc.user_of_rider.contains(r) and svc.user_of_rider.get(r) == user.id for r in ride.rider_ids):
        raise HTTPException(status_code=403, detail="Not authorized")
    return ride


@router.post("/drivers")
@locked_endpoint
def create_driver(driver: Driver, user=Depends(get_current_user)):
    require_driver(user)
    require_identity(user, driver.id)
    if state.current.dispatcher.drivers.contains(driver.id):
        raise HTTPException(status_code=409, detail="Driver already exists; use location update")
    driver.is_busy = False
    try:
        state.current.dispatcher.update_driver(driver)
        try:
            state.current.repo.save_driver(driver)
        except Exception as e:
            print(f"Warning: Storage error: {e}")
        return driver
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.get("/drivers")
@locked_endpoint
def list_drivers(user=Depends(get_current_user)):
    drivers = []
    for d_id in state.current.dispatcher.drivers.keys():
        d = state.current.dispatcher.drivers.get(d_id)
        drivers.append(d)
    return drivers

@router.get("/drivers/nearby")
@locked_endpoint
def drivers_nearby(lat: float, lon: float, vehicle_type: str, user=Depends(get_current_user)):
    """How many free drivers are around a point: 2 km first, then +1 km up to 10 km."""
    if vehicle_type not in ("cab", "auto", "bike"):
        raise HTTPException(status_code=400, detail="vehicle_type must be cab, auto or bike")
    count, radius_m = state.current.dispatcher.count_nearby(lat, lon, vehicle_type)
    return {"count": count, "radius_km": radius_m // 1000}

@router.get("/spots")
async def list_spots():
    return [
        {"spot_id": s.spot_id, "name": s.name, "latitude": s.latitude, "longitude": s.longitude}
        for s in state.current.spots.all_spots()
    ]

@router.post("/spots")
async def create_spot(spot: SpotRequest):
    try:
        state.current.spots.add_spot(spot.spot_id, spot.name, spot.latitude, spot.longitude)
        try:
            state.current.repo.save_spot(spot.spot_id, spot.name, spot.latitude, spot.longitude)
        except Exception as e:
            print(f"Warning: Storage error: {e}")
        return spot
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.get("/spots/nearest")
async def get_nearest_spot(lat: float, lon: float):
    try:
        suggestion = state.current.spots.nearest_spot(lat, lon)
        return {
            "spot_id": suggestion.spot.spot_id,
            "name": suggestion.spot.name,
            "distance_m": suggestion.distance_m,
            "walk_minutes": suggestion.walk_minutes,
            "walk_to_save": suggestion.walk_to_save
        }
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.post("/rides/request")
@locked_endpoint
def request_ride(payload: RideRequestPayload, user=Depends(get_current_user)):
    if payload.user_id is not None: require_identity(user, payload.user_id)
    if state.current.rides.user_of_rider.contains(payload.rider.id):
        require_rider(user, payload.rider.id)
    try:
        result = state.current.rides.request_ride(
            payload.rider, payload.request, payload.route,
            payload.pickup_lat, payload.pickup_lon, payload.km,
            payload.pickup_name, payload.drop_lat, payload.drop_lon, payload.drop_name,
            user_id=user.id
        )
        try:
            state.current.repo.save_rider(payload.rider)
        except Exception as e:
            print(f"Warning: Storage error: {e}")
        return {
            "room_id": result.room_id,
            "matches": result.matches,
            "fare_low": result.fare_range[0],
            "fare_high": result.fare_range[1]
        }
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.get("/me/active-booking")
@locked_endpoint
def active_booking(user=Depends(get_current_user)):
    svc = state.current.rides
    for rid in svc.riders.keys():
        if svc.identity(rid) != user.id:
            continue
        room = svc.room_of(rid)
        if room is None:
            continue
        record = svc.riders.get(rid)
        ride = svc.ride_for_room(room.room_id)
        if ride and ride.status in ("completed", "cancelled"):
            continue
        return {"rider_id": rid, "vehicle": room.vehicle_type,
                "trip": {"pickup": {"name": record.pickup_name or "Pickup", "lat": record.pickup_lat, "lon": record.pickup_lon},
                         "drop": {"name": record.drop_name or record.request.destination, "lat": record.drop_lat, "lon": record.drop_lon}, "km": record.km},
                "room": svc.room_status(room.room_id),
                "ride": _ride_for_rider(ride, user.id) if ride and ride.status in ("confirmed", "in_progress") else None}
    return None

@router.get("/rooms/{room_id}")
@locked_endpoint
def room_status(room_id: str, user=Depends(get_current_user)):
    require_room(user, room_id)
    try:
        return state.current.rides.room_status(room_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))

@router.get("/riders/{rider_id}/nearby")
@locked_endpoint
def riders_nearby(rider_id: str, user=Depends(get_current_user)):
    require_rider(user, rider_id)
    """\"5 people in 10 m range\": waiting riders around this rider's pickup, for 10 / 20 / 50 m."""
    try:
        return {"tiers": state.current.rides.people_nearby(rider_id)}
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))

@router.post("/rooms/continue")
@locked_endpoint
def room_continue(payload: ContinueRequest, user=Depends(get_current_user)):
    require_rider(user, payload.rider_id)
    if state.current.rides.planner is not None and not payload.plan_version:
        raise HTTPException(status_code=409, detail="Refresh and approve the current route plan")
    try:
        return state.current.rides.vote_continue(payload.rider_id, plan_version=payload.plan_version, decision=payload.decision)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))

@router.get("/notifications")
def notifications(user=Depends(get_current_user)):
    return state.current.notifications.list(user.id)

@router.post("/notifications/{event_id}/ack")
def acknowledge_notification(event_id: int, user=Depends(get_current_user)):
    if not state.current.notifications.acknowledge(user.id, event_id):
        raise HTTPException(status_code=404, detail="Notification not found")
    return {"acknowledged": True}

@router.post("/rides/cancel")
@locked_endpoint
def cancel_ride(payload: CancelRequest, user=Depends(get_current_user)):
    require_rider(user, payload.rider_id)
    try:
        svc = state.current.rides
        room = svc.room_of(payload.rider_id)
        old = svc.ride_for_room(room.room_id) if room else None
        recipients = [svc.identity(r) for r in room.rider_ids() if r != payload.rider_id] if room else []
        driver = old.driver_id if old and old.status in ("offered", "confirmed") else None
        svc.cancel_request(payload.rider_id)
        state.current.notifications.publish(recipients, "passenger_cancelled", "A passenger cancelled. Check your room for the updated plan and fare.")
        if driver:
            state.current.notifications.publish([driver], "ride_released", "A passenger cancelled. Your previous ride assignment has been released.")
        if old and old.status == "cancelled":
            state.current.repo.save_ride(old)
        return {"cancelled": True}
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.post("/rides/confirm")
@locked_endpoint
def confirm_ride(payload: ConfirmRequest, user=Depends(get_current_user)):
    require_room(user, payload.room_id)
    """Called every few seconds by the waiting riders. A driver is offered the ride; the answer
    is confirmed=True only after he accepts (then the OTP is shown to the riders)."""
    try:
        svc = state.current.rides
        result = svc.request_driver(payload.room_id)
        if result is None:
            ride = svc.ride_for_room(payload.room_id)
            if ride is not None and ride.status == "offered":
                return {"confirmed": False, "offered": True, "message": "Waiting for the driver to accept"}
            return {"confirmed": False, "offered": False, "message": "No driver available"}

        try:
            state.current.repo.save_ride(result)
        except Exception as e:
            print(f"Warning: Storage error: {e}")

        return _ride_for_rider(result, user.id) | {"confirmed": True}
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

def _shared_details(ride):
    plan = ride.shared_plan
    return {"shared_plan": plan.to_dict() if plan else None,
            "drop_cursor": ride.drop_cursor,
            "drop_stops": ride.drop_stops,
            "dropped_riders": ride.dropped_riders,
            "individual_fares": [{"rider_id":r,"amount":a} for r,a in ride.quoted_payments] if plan else None,
            "fare_breakdown": ride.fare_breakdown}


def _ride_for_rider(ride, user_id):
    svc = state.current.rides
    personal = next((amount for rid, amount in (ride.quoted_payments or []) if svc.identity(rid) == user_id), None)
    return {
        "your_fare": personal if ride.shared_plan else ride.exact_share,
        "ride_id": ride.ride_id,
        "driver_id": ride.driver_id,
        "driver_name": ride.driver_name,
        "driver_rating": svc.rating_summary(svc.identity(ride.driver_id)),
        "vehicle_type": ride.vehicle_type,
        "riders": ride.riders,
        "rider_ids": ride.rider_ids,
        "exact_share": ride.exact_share,
        "fare_mode": "individual" if ride.shared_plan else "equal_share",
        **_shared_details(ride),
        "otp": ride.otp if ride.status == "confirmed" else None,
        "driver_lat": state.current.dispatcher.drivers.get(ride.driver_id).latitude if state.current.dispatcher.drivers.contains(ride.driver_id) else None,
        "driver_lon": state.current.dispatcher.drivers.get(ride.driver_id).longitude if state.current.dispatcher.drivers.contains(ride.driver_id) else None,
        "status": ride.status,
        "replacement_room_id": ride.replacement_room_id if ride.status == "cancelled" and svc.rooms_by_id.contains(ride.replacement_room_id or "") and any(svc.identity(r) == user_id for r in svc.rooms_by_id.get(ride.replacement_room_id).rider_ids()) else None,
        "payments": [{"rider_id": r, "amount": a} for r, a in (ride.payments or [])] if ride.payments else None,
    }

@router.get("/rides/{ride_id}")
@locked_endpoint
def ride_status(ride_id: str, user=Depends(get_current_user)):
    require_ride(user, ride_id)
    """What the riders poll after the driver accepted: confirmed -> in_progress -> completed."""
    svc = state.current.rides
    if not svc.rides.contains(ride_id):
        raise HTTPException(status_code=404, detail=f"Ride {ride_id} unknown")
    return _ride_for_rider(svc.rides.get(ride_id), user.id)

# ---- driver side -----------------------------------------------------------
@router.post("/drivers/location")
@locked_endpoint
def driver_location(payload: DriverLocationRequest, user=Depends(get_current_user)):
    require_driver(user)
    require_identity(user, payload.driver_id)
    """The driver app calls this every few seconds: it keeps him on the map and available for offers."""
    if payload.vehicle_type not in VEHICLE_CAPACITY:
        raise HTTPException(status_code=400, detail="vehicle_type must be cab, auto or bike")
    d = state.current.dispatcher.set_location(
        payload.driver_id, payload.name, payload.vehicle_type, payload.latitude, payload.longitude)
    return {"driver_id": d.id, "is_busy": d.is_busy}

@router.post("/drivers/offline")
@locked_endpoint
def driver_offline(payload: DriverOfflineRequest, user=Depends(get_current_user)):
    require_driver(user)
    require_identity(user, payload.driver_id)
    if state.current.rides.ride_of_driver(payload.driver_id) is not None:
        raise HTTPException(status_code=400, detail="Finish your current ride first")
    state.current.dispatcher.go_offline(payload.driver_id)
    return {"offline": True}

@router.get("/drivers/{driver_id}/ride")
@locked_endpoint
def driver_current_ride(driver_id: str, user=Depends(get_current_user)):
    require_driver(user)
    require_identity(user, driver_id)
    """The ride this driver should be looking at (offer, trip to pickup, or trip to drop), or null."""
    svc = state.current.rides
    ride = svc.ride_of_driver(driver_id)
    if ride is None:
        return None
    room = svc.rooms_by_id.get(ride.room_id)
    names = [m[0].name for m in room.members]
    left = None
    if ride.status == "offered":
        left = max(0, int(OFFER_SECONDS - (time.time() - ride.offered_at)))
    return {
        "ride_id": ride.ride_id,
        "status": ride.status,
        "vehicle_type": ride.vehicle_type,
        "pickup": ride.pickup,
        "drop": ride.drop,
        "km": ride.km,
        "riders": len(ride.rider_ids),
        "rider_names": names,
        "total_fare": vehicle_fare(ride.vehicle_type, ride.km),
        "fare_each": ride.exact_share,
        **_shared_details(ride),
        "seconds_left": left,
    }

@router.post("/rides/driver/accept")
@locked_endpoint
def driver_accept(payload: DriverAnswerRequest, user=Depends(get_current_user)):
    require_driver(user)
    require_identity(user, payload.driver_id)
    require_ride(user, payload.ride_id, driver=True)
    try:
        ride = state.current.rides.driver_accept(payload.ride_id, payload.driver_id)
        try:
            state.current.repo.save_ride(ride)
        except Exception as e:
            print(f"Warning: Storage error: {e}")
        return {"ride_id": ride.ride_id, "status": ride.status}
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.post("/rides/driver/reject")
@locked_endpoint
def driver_reject(payload: DriverAnswerRequest, user=Depends(get_current_user)):
    require_driver(user)
    require_identity(user, payload.driver_id)
    require_ride(user, payload.ride_id, driver=True)
    try:
        state.current.rides.driver_reject(payload.ride_id, payload.driver_id)
        return {"rejected": True}
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.post("/rides/start")
@locked_endpoint
def start_ride(payload: StartRideRequest, user=Depends(get_current_user)):
    require_driver(user)
    require_ride(user, payload.ride_id, driver=True)
    try:
        success = state.current.rides.start_ride(payload.ride_id, payload.otp)
        if not success:
            raise HTTPException(status_code=400, detail="Wrong OTP")

        try:
            ride = state.current.rides.rides.get(payload.ride_id)
            state.current.repo.save_ride(ride)
        except Exception as e:
            print(f"Warning: Storage error: {e}")

        return {"ride_id": payload.ride_id, "status": "in_progress"}
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.post("/rides/drop-stop")
@locked_endpoint
def drop_stop(payload: DropStopRequest, user=Depends(get_current_user)):
    require_driver(user)
    require_ride(user, payload.ride_id, driver=True)
    try:
        ride = state.current.rides.drop_riders(payload.ride_id, user.id, payload.stop_index)
        state.current.repo.save_ride(ride)
        return _shared_details(ride)
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/rides/complete")
@locked_endpoint
def complete_ride(payload: CompleteRideRequest, user=Depends(get_current_user)):
    require_driver(user)
    require_ride(user, payload.ride_id, driver=True)
    try:
        ride = state.current.rides.rides.get(payload.ride_id)
        payments_list = state.current.rides.complete_ride(payload.ride_id)

        try:
            ride = state.current.rides.rides.get(payload.ride_id)
            state.current.repo.save_ride(ride)
        except Exception as e:
            print(f"Warning: Storage error: {e}")

        payments = [{"rider_id": r_id, "amount": amt} for r_id, amt in payments_list]
        return {
            "ride_id": payload.ride_id,
            "status": "completed",
            "payments": payments
        }
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.post("/rides/review")
@locked_endpoint
def submit_review(payload: ReviewRequest, user=Depends(get_current_user)):
    if not state.current.rides.rides.contains(payload.ride_id):
        raise HTTPException(status_code=404, detail="Ride not found")
    require_rider(user, payload.reviewer_id)
    """A rider rates the driver or a co-passenger (1-5 stars) once the ride is completed.
    The star goes into the target's EMA rating, which is saved and shown on his profile."""
    svc = state.current.rides
    try:
        result = svc.submit_review(payload.ride_id, payload.reviewer_id, payload.target_id, payload.stars)

        try:
            # saved against the PEOPLE (user ids), so the rating survives restarts and later rides
            state.current.repo.save_review(
                payload.ride_id, result["reviewer_identity"], result["target_identity"],
                payload.stars, result["role"])
            target_record = svc.riders.get(payload.target_id)
            if target_record:
                state.current.repo.save_rider(target_record.rider)
        except Exception as e:
            print(f"Warning: Storage error: {e}")

        return {"ok": True, "target_score": result["score"], "target_count": result["count"], "role": result["role"]}
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.get("/ratings/me")
async def my_rating(user=Depends(get_current_user)):
    """The signed-in rider's or driver's EMA rating, for the profile page."""
    return state.current.rides.rating_summary(user.id)

@router.post("/verify/email")
async def verify_email(payload: VerifyEmailRequest):
    try:
        result = state.current.verification.verify_email(payload.user_id, payload.email)
        return {"passed": result["passed"], "steps": result["steps"]}
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.post("/verify/id-card")
async def verify_id_card(payload: VerifyImageRequest):
    try:
        image_bytes = base64.b64decode(payload.image_base64)
        text = state.current.ocr(image_bytes)
        result = state.current.verification.verify_id_card(payload.user_id, text, datetime.date.today().year)
        return {"passed": result["passed"], "steps": result["steps"]}
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        if isinstance(e, binascii.Error) or "Incorrect padding" in str(e):
            raise HTTPException(status_code=400, detail="Invalid base64")
        raise HTTPException(status_code=400, detail=str(e))

@router.post("/verify/licence")
async def verify_licence(payload: VerifyImageRequest):
    try:
        image_bytes = base64.b64decode(payload.image_base64)
        text = state.current.ocr(image_bytes)
        result = state.current.verification.verify_licence(payload.user_id, text)
        return {"passed": result["passed"], "steps": result["steps"]}
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        if isinstance(e, binascii.Error) or "Incorrect padding" in str(e):
            raise HTTPException(status_code=400, detail="Invalid base64")
        raise HTTPException(status_code=400, detail=str(e))

@router.post("/verify/vehicle")
async def verify_vehicle(payload: VerifyImageRequest):
    try:
        image_bytes = base64.b64decode(payload.image_base64)
        text = state.current.ocr(image_bytes)
        result = state.current.verification.verify_vehicle(payload.user_id, text)
        return {"passed": result["passed"], "steps": result["steps"]}
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        if isinstance(e, binascii.Error) or "Incorrect padding" in str(e):
            raise HTTPException(status_code=400, detail="Invalid base64")
        raise HTTPException(status_code=400, detail=str(e))

@router.post("/verify/selfie")
async def verify_selfie(payload: VerifySelfieRequest):
    try:
        id_bytes = base64.b64decode(payload.id_image_base64)
        selfie_bytes = base64.b64decode(payload.selfie_base64)
        match = state.current.face(id_bytes, selfie_bytes)
        result = state.current.verification.verify_selfie(payload.user_id, match)
        return {"passed": result["passed"], "steps": result["steps"]}
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        if isinstance(e, binascii.Error) or "Incorrect padding" in str(e):
            raise HTTPException(status_code=400, detail="Invalid base64")
        raise HTTPException(status_code=400, detail=str(e))

@router.get("/verify/{user_id}")
async def get_verification_status(user_id: str):
    try:
        status = state.current.verification.get_status(user_id)
        return {
            "user_id": status["user_id"],
            "steps": status["steps"],
            "student_verified": status["student_verified"],
            "driver_verified": status["driver_verified"]
        }
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.get("/fare/estimate")
async def estimate_fare(
    vehicle_type: str,
    origin_lat: float,
    origin_lon: float,
    dest_lat: float,
    dest_lon: float,
    riders: int = 1
):
    try:
        try:
            km, minutes = state.current.routing(origin_lat, origin_lon, dest_lat, dest_lon)
            source = "ola_maps"
        except Exception:
            km = distance_km(origin_lat, origin_lon, dest_lat, dest_lon)
            minutes = None
            source = "straight_line"

        fare_low, fare_high = approximate_fare_range(vehicle_type, km, riders)

        return FareEstimateResponse(
            km=km,
            minutes=minutes,
            source=source,
            fare_low=fare_low,
            fare_high=fare_high
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/fare/options")
async def fare_options(km: float):
    """Fare for every vehicle over `km`: solo price and the shared range."""
    if km < 0:
        raise HTTPException(status_code=400, detail="Distance cannot be negative")
    out = []
    for vehicle in ("bike", "auto", "cab"):
        low, high = approximate_fare_range(vehicle, km, 1)
        out.append({
            "vehicle_type": vehicle,
            "capacity": VEHICLE_CAPACITY[vehicle],
            "full_fare": vehicle_fare(vehicle, km),
            "fare_low": low,
            "fare_high": high,
        })
    return out


@router.get("/history/{role}/{user_id}")
@locked_endpoint
def trip_history(role: str, user_id: str, user=Depends(get_current_user)):
    if role not in ("rider", "driver"):
        raise HTTPException(status_code=404, detail="Unknown history role")
    require_identity(user, user_id)
    return {"trips": state.current.rides.history.get(role, user_id)}
