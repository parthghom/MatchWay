# VirtualRooms facilitate the grouping of riders who are traveling to the same
# destination, using the same vehicle type, and whose travel-time windows overlap.
# It ensures that gender preferences and vehicle capacities are strictly respected,
# creating small "virtual" groups that can be matched with a single driver.

import logging
log = logging.getLogger("uvicorn.error")

from app.engine.hash_map import HashMap
from app.engine.kd_tree import haversine_m
from app.models.rider import Rider
from app.models.ride_request import RideRequest
from app.models.constants import VEHICLE_CAPACITY

# How close riders must be to share a room. The closest group always wins: a room whose riders
# are all within 10 m of each other is chosen before one that needs 20 m, then 50 m.
PICKUP_TIERS_M = (10, 20, 50)    # pickup points: the widest tier is the hard limit
DROP_RADIUS_M = 100              # drop points must be within this many metres of each other


class VirtualRoom:
    def __init__(self, room_id, vehicle_type):
        self.room_id = room_id
        self.vehicle_type = vehicle_type
        self.capacity = VEHICLE_CAPACITY[vehicle_type]
        self.members = [] # List of (rider, request) pairs
        self.closed = False
        self.shared_plan = None
        self.cancellation_revision = 0
        self.last_cancellation = None
        self.replacement_until = None
        self.replacement_expired = False

    def is_full(self):
        return len(self.members) >= self.capacity

    def can_join(self, rider, request):
        if self.closed or request.vehicle_type != self.vehicle_type or any(r.id == rider.id or q.flow != request.flow for r,q in self.members):
            return False
        # a) Capacity check
        if self.is_full():
            return False

        # b) Time window check
        # New combined window: [max(starts), min(ends)]
        current_max_start = request.time_window_start
        current_min_end = request.time_window_end

        for m_rider, m_req in self.members:
            if m_req.time_window_start > current_max_start:
                current_max_start = m_req.time_window_start
            if m_req.time_window_end < current_min_end:
                current_min_end = m_req.time_window_end

        if current_max_start > current_min_end:
            return False

        # c) Gender preferences
        # Gather all riders including the candidate
        all_riders = [m[0] for m in self.members] + [rider]

        # Determine if there are any males or females in the proposed group
        has_male = False
        has_female = False
        for r in all_riders:
            if r.gender == "male": has_male = True
            if r.gender == "female": has_female = True

        # Every rider's preference must be satisfied
        for r in all_riders:
            if r.preference == "male_only" and has_female:
                return False
            if r.preference == "female_only" and has_male:
                return False

        return True

    def add(self, rider, request):
        if not self.can_join(rider, request):
            raise ValueError("Rider cannot join this room due to constraints")
        self.members.append((rider, request))

    def remove(self, rider_id):
        for i in range(len(self.members)):
            if self.members[i][0].id == rider_id:
                self.members.pop(i)
                return True
        return False

    def rider_ids(self):
        return [m[0].id for m in self.members]

class RoomManager:
    def __init__(self):
        # Key: flow|dest|vehicle -> Value: list of VirtualRoom
        # (riders sent WITH coordinates use the key flow|vehicle|geo instead, see assign)
        self.rooms_map = HashMap()
        self.places = HashMap()     # rider_id -> (pickup, drop) coordinates, for riders placed by location
        self.room_counter = 0

    def _closeness(self, room, pickup, drop, dynamic=False):
        """How close this rider's pickup is to the room, as the widest gap to any member (metres),
        or None when somebody is too far away (pickup beyond the widest tier, drop beyond the drop
        radius) or has no coordinates to compare with."""
        worst = 0.0
        for member_rider, _ in room.members:
            if not self.places.contains(member_rider.id):
                return None
            their_pickup, their_drop = self.places.get(member_rider.id)
            d = haversine_m(pickup[0], pickup[1], their_pickup[0], their_pickup[1])
            if d > PICKUP_TIERS_M[-1]:
                return None
            if d > worst:
                worst = d
            if not dynamic and drop is not None and their_drop is not None:
                if haversine_m(drop[0], drop[1], their_drop[0], their_drop[1]) > DROP_RADIUS_M:
                    return None
        return worst

    def _tier(self, metres):
        for tier in PICKUP_TIERS_M:
            if metres <= tier:
                return tier
        return PICKUP_TIERS_M[-1]

    def assign(self, rider, request, is_blocked=None, score_of=None, max_gap=None, pickup=None, drop=None, plan_for=None):
        """Puts the rider in the best room.
        - is_blocked(a, b): rooms that hold somebody blocked with this rider are skipped.
        - score_of(rider_id): the rider's EMA rating. When given, the room whose riders are
          rated closest to this rider wins (good riders end up with good riders), and a room is
          refused if any member is further away than max_gap rating points.
        - pickup / drop: (lat, lon) of the rider. When pickup is given, rooms are not matched by the
          destination NAME any more but by distance: every member's pickup must be within the widest
          tier (50 m) and every drop within DROP_RADIUS_M. The closest room wins, then the best rating."""
        geo = pickup is not None
        key = self._key(request, geo)

        # Get rooms for this key or empty list
        rooms = []
        if self.rooms_map.contains(key):
            rooms = self.rooms_map.get(key)

        log.info("matching candidates=%d dynamic=%s", len(rooms), plan_for is not None)
        # Try to find an existing room that fits
        best_room = None
        best_gap = None
        best_tier = None
        best_plan = None
        best_overlap = -1
        for room in rooms:
            if not room.can_join(rider, request):
                log.info("matching room=%s rejected: capacity/closed/flow/time/gender constraint", room.room_id)
                continue
            tier = None
            if geo:
                metres = self._closeness(room, pickup, drop, dynamic=plan_for is not None)
                if metres is None:
                    log.info("matching room=%s rejected: coordinates/pickup/drop constraint", room.room_id)
                    continue
                tier = self._tier(metres)
            if is_blocked is not None:
                # Skip room if rider is blocked by ANY member
                blocked = False
                for member_rider, _ in room.members:
                    if is_blocked(rider.id, member_rider.id):
                        blocked = True
                        break
                if blocked:
                    log.info("matching room=%s rejected: blocked", room.room_id)
                    continue

            gap = 0.0
            if score_of is not None:
                mine = score_of(rider.id)
                total = 0.0
                too_far = False
                for member_rider, _ in room.members:
                    theirs = score_of(member_rider.id)
                    total += theirs
                    if max_gap is not None and abs(theirs - mine) > max_gap:
                        too_far = True
                if too_far:
                    log.info("matching room=%s rejected: rating gap", room.room_id)
                    continue
                gap = abs(total / len(room.members) - mine)

            plan = None
            if plan_for is not None:
                plan = plan_for(room.rider_ids() + [rider.id])
                if plan is None:
                    log.info("matching room=%s rejected: no shared plan", room.room_id)
                    continue
            overlap = plan.overlap_percent if plan is not None else 0
            # nearer tier first, then the closer rating; on a full tie the older room keeps winning
            better = best_room is None
            if not better and geo and tier < best_tier:
                better = True
            elif not better and (not geo or tier == best_tier) and (overlap > best_overlap or (overlap == best_overlap and gap < best_gap)):
                better = True
            if better:
                best_room = room
                best_gap = gap
                best_tier = tier
                best_plan = plan
                best_overlap = overlap

        if geo:
            self.places.put(rider.id, (pickup, drop))

        if best_room is not None:
            best_room.add(rider, request)
            best_room.shared_plan = best_plan
            return best_room

        # No room fits, create a new one
        self.room_counter += 1
        new_room = VirtualRoom(f"room_{self.room_counter}", request.vehicle_type)
        new_room.add(rider, request)
        if plan_for is not None:
            new_room.shared_plan = plan_for([rider.id])
            if new_room.shared_plan is None:
                if geo: self.places.remove(rider.id)
                raise ValueError("No verified road plan")

        # Update the rooms list in the HashMap
        rooms.append(new_room)
        self.rooms_map.put(key, rooms)
        return new_room

    def _key(self, request, geo):
        if geo:
            return f"{request.flow}|{request.vehicle_type}|geo"
        return f"{request.flow}|{request.destination}|{request.vehicle_type}"

    def remove(self, rider_id, request):
        geo = self.places.contains(rider_id)
        if geo:
            self.places.remove(rider_id)
        key = self._key(request, geo)
        if not self.rooms_map.contains(key):
            return

        rooms = self.rooms_map.get(key)
        for i in range(len(rooms)):
            room = rooms[i]
            if room.remove(rider_id):
                room.shared_plan = None
                if len(room.members) == 0:
                    rooms.pop(i)
                    if len(rooms) == 0:
                        # Optional: we could remove the key from the map,
                        # but keeping the empty list is also fine.
                        # Let's keep it consistent.
                        self.rooms_map.put(key, rooms)
                else:
                    self.rooms_map.put(key, rooms)
                return

    def room_count(self):
        total = 0
        # Sum lengths of all lists in the HashMap
        # Since we don't have an easy way to iterate the HashMap values except keys(),
        # we'll have to be careful.
        keys = self.rooms_map.keys()
        for k in keys:
            total += len(self.rooms_map.get(k))
        return total
