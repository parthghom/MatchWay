# Turns an Ola Directions response into road geometry, one piece per leg.
# Ola sends one line for the whole route (overview_polyline) and no per-leg
# line, so we cut it at the road-snapped leg end points:
#   1. every line point close to a leg end is a possible cut (one per pass,
#      because a looping route can go by the same place more than once);
#   2. a leg between two cuts is kept only if its drawn length agrees with the
#      distance Ola reported for that leg;
#   3. exactly one combination of cuts must survive, otherwise we raise.
# Neighbouring legs share their cut point. Nothing is guessed or drawn straight.
# distance_m and duration_s are always Ola's numbers; geometry_length_m is only
# a check. No road class or traffic data is produced because Ola sends none.
import math
from dataclasses import asdict, dataclass

from app.engine.kd_tree import haversine_m
from app.services.ola_places import decode_polyline

# Largest observed cut error in the saved Ola responses is about 0.6 m.
BOUNDARY_TOLERANCE_M = 5.0
# A leg's drawn length may differ from Ola's distance by the larger of these
# (largest observed difference is under 0.5 %).
DISTANCE_TOLERANCE_RATIO = 0.02
DISTANCE_TOLERANCE_M = 10.0


class RouteGeometryError(ValueError):
    """The response cannot be turned into trustworthy geometry.

    `code` is one of: invalid_response, missing_field, bad_polyline,
    leg_count_mismatch, discontinuous_legs, boundary_not_found,
    distance_mismatch, ambiguous_boundary.
    """

    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True)
class LegGeometry:
    index: int                 # 0-based, in travel order
    start_index: int           # position in the full route line (inclusive)
    end_index: int             # inclusive; equals the next leg's start_index
    points: tuple              # ((lat, lon), ...)
    distance_m: float          # from Ola
    duration_s: float          # from Ola
    geometry_length_m: float   # measured along points, for checking only
    start_location: tuple      # Ola's snapped (lat, lon)
    end_location: tuple
    start_error_m: float       # gap between points[0] and start_location
    end_error_m: float         # gap between points[-1] and end_location


@dataclass(frozen=True)
class RouteGeometry:
    points: tuple              # the complete route line
    legs: tuple                # LegGeometry, in travel order
    distance_m: float          # sum of Ola leg distances
    duration_s: float          # sum of Ola leg durations

    def to_dict(self):
        return asdict(self)


def _number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RouteGeometryError("missing_field", f"{name} is missing or not a number")
    if not low <= value <= high:       # also rejects NaN
        raise RouteGeometryError("invalid_response", f"{name} is out of range: {value!r}"[:120])
    return value


def _location(leg, field, name):
    loc = leg.get(field)
    if not isinstance(loc, dict):
        raise RouteGeometryError("missing_field", f"{name}.{field} is missing")
    return (_number(loc.get("lat"), f"{name}.{field}.lat", -90, 90),
            _number(loc.get("lng"), f"{name}.{field}.lng", -180, 180))


def _read_response(data):
    """Checks the response and returns (encoded line, list of leg facts)."""
    if not isinstance(data, dict) or data.get("status") != "SUCCESS":
        raise RouteGeometryError("invalid_response", "status is not SUCCESS")
    routes = data.get("routes")
    if not isinstance(routes, list) or not routes or not isinstance(routes[0], dict):
        raise RouteGeometryError("missing_field", "routes[0] is missing")
    encoded = routes[0].get("overview_polyline")
    if not isinstance(encoded, str) or not encoded:
        raise RouteGeometryError("missing_field", "overview_polyline is missing")
    raw_legs = routes[0].get("legs")
    if not isinstance(raw_legs, list) or not raw_legs:
        raise RouteGeometryError("missing_field", "legs is missing or empty")
    legs = []
    for i, leg in enumerate(raw_legs):
        name = f"legs[{i}]"
        if not isinstance(leg, dict):
            raise RouteGeometryError("invalid_response", f"{name} is not an object")
        legs.append({
            "distance": _number(leg.get("distance"), f"{name}.distance", 0, 1e8),
            "duration": _number(leg.get("duration"), f"{name}.duration", 0, 1e8),
            "start": _location(leg, "start_location", name),
            "end": _location(leg, "end_location", name),
        })
    return encoded, legs


def _gap(a, b):
    return haversine_m(a[0], a[1], b[0], b[1])


def _cut_candidates(points, targets, tolerance):
    """Line points within `tolerance` of every target, one per pass of the line.

    A pass is a run of neighbouring points that are all close enough; its
    nearest point (the first one, if tied) stands for the whole run.
    """
    found = []
    best = best_gap = None
    for i, point in enumerate(points):
        gap = max(_gap(point, t) for t in targets)
        if gap <= tolerance:
            if best is None or gap < best_gap:
                best, best_gap = i, gap
        elif best is not None:
            found.append(best)
            best = None
    if best is not None:
        found.append(best)
    return found


def split_route(points, legs, boundary_tolerance_m, distance_tolerance_ratio, distance_tolerance_m):
    """Returns the cut indices [0, ..., len(points) - 1], or raises."""
    last = len(points) - 1
    if _gap(points[0], legs[0]["start"]) > boundary_tolerance_m:
        raise RouteGeometryError("boundary_not_found", "route line does not start at legs[0].start_location")
    if _gap(points[last], legs[-1]["end"]) > boundary_tolerance_m:
        raise RouteGeometryError("boundary_not_found", "route line does not end at the last end_location")

    candidates = [[0]]
    for i in range(len(legs) - 1):
        end, start = legs[i]["end"], legs[i + 1]["start"]
        if _gap(end, start) > boundary_tolerance_m:
            raise RouteGeometryError("discontinuous_legs", f"legs[{i}] end and legs[{i + 1}] start differ")
        found = _cut_candidates(points, (end, start), boundary_tolerance_m)
        if not found:
            raise RouteGeometryError("boundary_not_found", f"no line point near the end of legs[{i}]")
        candidates.append(found)
    candidates.append([last])

    along = [0.0]                       # distance travelled up to each point
    for a, b in zip(points, points[1:]):
        along.append(along[-1] + _gap(a, b))

    # Work leg by leg. reach[cut] = (number of valid ways to get here, one such
    # way). The count stops at 2 because 2 already means "ambiguous".
    reach = [(0, 1, (0,))]
    for i, leg in enumerate(legs):
        allowed = max(distance_tolerance_m, distance_tolerance_ratio * leg["distance"])
        # Two stops at the same place: the leg may start and end on one point.
        may_be_empty = leg["distance"] <= boundary_tolerance_m
        following = []
        for end in candidates[i + 1]:
            total, path = 0, None
            for start, ways, way in reach:
                if start > end or (start == end and not may_be_empty):
                    continue
                if abs(along[end] - along[start] - leg["distance"]) <= allowed:
                    total = min(2, total + ways)
                    path = path or way + (end,)
            if total:
                following.append((end, total, path))
        if not following:
            raise RouteGeometryError("distance_mismatch", f"no cut matches the distance of legs[{i}]")
        reach = following

    _, ways, path = reach[0]
    if ways > 1:
        raise RouteGeometryError("ambiguous_boundary", "more than one way to cut the route fits the leg distances")
    return list(path)


def extract_route_geometry(data, expected_legs=None,
                           boundary_tolerance_m=BOUNDARY_TOLERANCE_M,
                           distance_tolerance_ratio=DISTANCE_TOLERANCE_RATIO,
                           distance_tolerance_m=DISTANCE_TOLERANCE_M):
    """Parses a Directions response body into RouteGeometry (routes[0] only).

    Pass expected_legs = number of waypoints + 1 to make sure no stop was lost.
    """
    for value in (boundary_tolerance_m, distance_tolerance_ratio, distance_tolerance_m):
        if not 0 <= value < math.inf:
            raise ValueError("tolerances must be finite and not negative")

    encoded, legs = _read_response(data)
    if expected_legs is not None and len(legs) != expected_legs:
        raise RouteGeometryError("leg_count_mismatch", f"expected {expected_legs} legs, got {len(legs)}")
    try:
        points = tuple((lat, lon) for lat, lon in decode_polyline(encoded))
    except ValueError as e:
        raise RouteGeometryError("bad_polyline", str(e))
    if len(points) < 2:
        raise RouteGeometryError("bad_polyline", "route line has fewer than 2 points")

    cuts = split_route(points, legs, boundary_tolerance_m, distance_tolerance_ratio, distance_tolerance_m)
    out = []
    for i, leg in enumerate(legs):
        start, end = cuts[i], cuts[i + 1]
        part = points[start:end + 1]
        out.append(LegGeometry(
            index=i, start_index=start, end_index=end, points=part,
            distance_m=leg["distance"], duration_s=leg["duration"],
            geometry_length_m=sum(_gap(a, b) for a, b in zip(part, part[1:])),
            start_location=leg["start"], end_location=leg["end"],
            start_error_m=_gap(part[0], leg["start"]),
            end_error_m=_gap(part[-1], leg["end"]),
        ))
    return RouteGeometry(points=points, legs=tuple(out),
                         distance_m=sum(leg["distance"] for leg in legs),
                         duration_s=sum(leg["duration"] for leg in legs))
