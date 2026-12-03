# Turns a road route line into an ordered list of small road segments (Phase 5.1).
# The line is a (lat, lon) list already snapped to the road by Ola, or a Phase 2
# RouteGeometry. Steps:
#   1. normalize: check every coordinate, drop points that repeat the previous
#      point exactly (no length, no direction);
#   2. count: work out how many pieces each original edge needs
#      (ceil(length / max_segment_length_m)) and refuse before building anything
#      if the total would pass max_segments;
#   3. subdivide: cut each original edge on its own great circle into equal
#      pieces. Pieces never cross an original vertex, so turns, order and
#      direction of travel are kept and no shortcut is drawn. Great-circle
#      interpolation works across the antimeridian without special cases.
# Every piece records the raw input positions of its original edge and the Ola
# leg it belongs to. Lengths are measured on the drawn line (haversine), never
# copied from Ola; Ola's own distance is kept apart in `ola_distance_m`.
# No spatial index and no overlap logic here; those are later subphases.
import math
from collections.abc import Mapping, Set
from dataclasses import asdict, dataclass
from typing import NamedTuple

from app.engine.kd_tree import haversine_m
from app.services.route_geometry import RouteGeometry

MAX_ROUTE_POINTS = 100_000
DEFAULT_MAX_SEGMENT_LENGTH_M = 20.0
MAX_GENERATED_SEGMENTS = 100_000
EARTH_RADIUS_M = 6371000.0          # same radius as haversine_m
_ANTIPODAL_MARGIN_RAD = 1e-6        # closer than this to opposite points: path is not unique


class RouteSegmentError(ValueError):
    """The route or the settings cannot be turned into segments.

    `code` is one of: invalid_input, invalid_coordinate, too_few_points,
    too_many_points, degenerate_route, invalid_geometry, invalid_config,
    too_many_segments, ambiguous_segment.
    """

    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True, slots=True)
class SegmentSource:
    """The original (non-zero) input edge a segment was cut from.

    Positions are indexes into the raw input line, before duplicates were
    removed; end_point_index is always start_point_index + 1.
    """
    start_point_index: int
    end_point_index: int
    leg_index: object          # Ola leg number, or None for plain point lists


@dataclass(frozen=True, slots=True)
class RoadSegment:
    index: int                 # 0-based, in travel order
    start: tuple               # (lat, lon)
    end: tuple                 # (lat, lon)
    length_m: float            # always > 0
    bearing_deg: float         # initial bearing start -> end, in [0, 360)
    cumulative_start_m: float  # distance from the route origin to `start`
    cumulative_end_m: float    # distance from the route origin to `end`
    source: SegmentSource      # shared by all pieces of one original edge
    part_index: int = 0        # position among the pieces of its original edge
    part_count: int = 1        # how many pieces that edge was cut into


@dataclass(frozen=True, slots=True)
class RouteSegments:
    segments: tuple            # RoadSegment, in travel order, never empty
    points: tuple              # normalized line incl. subdivision points
    total_length_m: float      # normalized geometry length = segments[-1].cumulative_end_m
    removed_points: int        # repeated points dropped during normalization
    vertices: tuple = ()       # normalized line without subdivision points
    original_length_m: float = 0.0   # length of the input line (geometry, not Ola)
    segment_count: int = 0
    inserted_points: int = 0   # subdivision points added (len(points) - len(vertices))
    ola_distance_m: object = None    # Ola-reported total for a RouteGeometry, else None
    max_segment_length_m: float = DEFAULT_MAX_SEGMENT_LENGTH_M

    def to_dict(self):
        return asdict(self)


class NormalizedRoute(NamedTuple):
    points: tuple              # kept (lat, lon) points
    first_index: tuple         # raw position of each kept point
    last_index: tuple          # raw position of the last repeat of each kept point
    removed: int               # repeated points dropped


def bearing_deg(lat1, lon1, lat2, lon2):
    """Initial bearing from point 1 to point 2, in degrees clockwise from north."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    result = math.degrees(math.atan2(y, x)) % 360
    return 0.0 if result >= 360 else result    # a tiny negative can round up to 360.0


# --------------------------------------------------------------- validation
def _coordinate(value, name, limit, position):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RouteSegmentError("invalid_coordinate", f"point {position}: {name} is not a number")
    # Range check first, on the original value: a huge int must not reach float().
    if not -limit <= value <= limit:           # also false for NaN
        raise RouteSegmentError("invalid_coordinate", f"point {position}: {name} is out of range")
    return float(value)


def _read_point(point, position):
    if isinstance(point, (str, bytes, dict)) or not isinstance(point, (list, tuple)) or len(point) != 2:
        raise RouteSegmentError("invalid_coordinate", f"point {position} is not a (lat, lon) pair")
    return (_coordinate(point[0], "latitude", 90, position),
            _coordinate(point[1], "longitude", 180, position))


def _positive_number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RouteSegmentError("invalid_config", f"{name} must be a finite number above 0")
    try:
        number = float(value)              # a huge int cannot be converted
    except OverflowError:
        number = math.inf
    if not math.isfinite(number) or number <= 0:
        raise RouteSegmentError("invalid_config", f"{name} must be a finite number above 0")


def _count_limit(value, name, minimum):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise RouteSegmentError("invalid_config", f"{name} must be an integer of at least {minimum}")


def normalize_route_points(points, max_points=MAX_ROUTE_POINTS):
    """Validates a route line and drops points that repeat the previous point.

    Needs an ordered collection (list, tuple, generator); sets, dicts and
    strings are refused. The input is not changed. Raises RouteSegmentError.
    """
    _count_limit(max_points, "max_points", 2)
    if isinstance(points, (str, bytes, bytearray, memoryview, Mapping, Set)) \
            or not hasattr(points, "__iter__"):
        raise RouteSegmentError("invalid_input", "route points must be an ordered list of (lat, lon) pairs")

    kept, first, last, raw_count = [], [], [], 0
    for position, raw in enumerate(points):
        if position >= max_points:
            raise RouteSegmentError("too_many_points", f"route has more than {max_points} points")
        point = _read_point(raw, position)
        raw_count = position + 1
        if kept and haversine_m(*kept[-1], *point) == 0:
            last[-1] = position            # same place again: the run of repeats grows
            continue
        kept.append(point)
        first.append(position)
        last.append(position)
    if not kept:
        raise RouteSegmentError("too_few_points", "route has no points")
    if len(kept) < 2:
        if raw_count < 2:
            raise RouteSegmentError("too_few_points", "route needs at least 2 points")
        raise RouteSegmentError("degenerate_route", "all route points are the same place")
    return NormalizedRoute(tuple(kept), tuple(first), tuple(last), raw_count - len(kept))


# ---------------------------------------------------------------- Ola legs
class _LegWalker:
    """Finds the leg of a raw edge by walking the legs once, in order.

    Edges are asked for in increasing order, so one pointer moves forward over
    the legs: O(legs + edges) in total. A leg covers raw edges start..end-1;
    a leg with start == end (two stops at one place) covers none. Neighbouring
    legs share their cut point, which belongs to the later leg.
    """

    def __init__(self, route):
        count = len(route.points)
        spans, previous_end = [], 0
        for leg in route.legs:
            if not 0 <= leg.start_index <= leg.end_index < count or leg.start_index < previous_end:
                raise RouteSegmentError("invalid_geometry",
                                        f"leg {leg.index} is outside the route line or out of order")
            spans.append((leg.start_index, leg.end_index, leg.index))
            previous_end = leg.end_index
        self._spans, self._next = spans, 0

    def at(self, position):
        spans = self._spans
        while self._next < len(spans) and spans[self._next][1] <= position:
            self._next += 1
        if self._next < len(spans) and spans[self._next][0] <= position:
            return spans[self._next][2]
        return None


# ------------------------------------------------------------ subdivision
def _unit(point):
    lat, lon = math.radians(point[0]), math.radians(point[1])
    return (math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat))


def _interior_points(a, b, length_m, parts):
    """The parts - 1 points that cut the great circle a -> b into equal pieces."""
    omega = length_m / EARTH_RADIUS_M
    if omega > math.pi - _ANTIPODAL_MARGIN_RAD:
        raise RouteSegmentError("ambiguous_segment", "an edge between opposite points has no single path")
    va, vb, sin_omega = _unit(a), _unit(b), math.sin(omega)
    out = []
    for j in range(1, parts):
        f = j / parts
        wa, wb = math.sin((1 - f) * omega) / sin_omega, math.sin(f * omega) / sin_omega
        x, y, z = (wa * va[k] + wb * vb[k] for k in range(3))
        norm = math.sqrt(x * x + y * y + z * z)
        out.append((math.degrees(math.asin(max(-1.0, min(1.0, z / norm)))),
                    math.degrees(math.atan2(y, x))))
    return out


def build_route_segments(route, max_points=MAX_ROUTE_POINTS,
                         max_segment_length_m=DEFAULT_MAX_SEGMENT_LENGTH_M,
                         max_segments=MAX_GENERATED_SEGMENTS):
    """Builds RouteSegments from a RouteGeometry or an ordered list of (lat, lon).

    Every original edge longer than max_segment_length_m is cut into
    ceil(length / max_segment_length_m) equal pieces. Raises RouteSegmentError
    (a ValueError) for bad settings, bad input, or more than max_segments pieces.
    Time O(points + legs + segments); memory O(points + segments).
    """
    _positive_number(max_segment_length_m, "max_segment_length_m")
    _count_limit(max_segments, "max_segments", 1)

    if isinstance(route, RouteGeometry):
        raw_points, ola_distance = route.points, route.distance_m
    else:
        raw_points, ola_distance = route, None
    normalized = normalize_route_points(raw_points, max_points)
    vertices = normalized.points
    legs = _LegWalker(route) if isinstance(route, RouteGeometry) else None

    # Count first: nothing is generated until the total is known to be allowed.
    lengths = [haversine_m(*a, *b) for a, b in zip(vertices, vertices[1:])]
    parts_per_edge, total = [], 0
    for length in lengths:
        ratio = length / max_segment_length_m
        if not math.isfinite(ratio) or ratio > max_segments:
            raise RouteSegmentError("too_many_segments", f"route needs more than {max_segments} segments")
        parts = max(1, math.ceil(ratio))
        total += parts
        if total > max_segments:
            raise RouteSegmentError("too_many_segments", f"route needs more than {max_segments} segments")
        parts_per_edge.append(parts)

    segments, points, base = [], [vertices[0]], 0.0
    for i, (a, b) in enumerate(zip(vertices, vertices[1:])):
        length, parts = lengths[i], parts_per_edge[i]
        start_raw = normalized.last_index[i]     # the raw edge that really moves is start_raw -> start_raw + 1
        source = SegmentSource(start_raw, start_raw + 1, legs.at(start_raw) if legs else None)
        cut = [a] + (_interior_points(a, b, length, parts) if parts > 1 else []) + [b]
        for j in range(parts):
            start = base if j == 0 else base + length * j / parts
            end = base + length if j == parts - 1 else base + length * (j + 1) / parts
            segments.append(RoadSegment(
                index=len(segments), start=cut[j], end=cut[j + 1], length_m=length / parts,
                bearing_deg=bearing_deg(*cut[j], *cut[j + 1]),
                cumulative_start_m=start, cumulative_end_m=end,
                source=source, part_index=j, part_count=parts))
        points.extend(cut[1:])
        base += length
    return RouteSegments(
        segments=tuple(segments), points=tuple(points), total_length_m=base,
        removed_points=normalized.removed, vertices=vertices,
        original_length_m=math.fsum(lengths), segment_count=len(segments),
        inserted_points=len(points) - len(vertices), ola_distance_m=ola_distance,
        max_segment_length_m=float(max_segment_length_m))
