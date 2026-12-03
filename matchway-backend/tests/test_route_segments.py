# Offline tests for route_segments: saved Ola responses plus small made-up
# routes (clearly synthetic) for the awkward cases. No network is used.
import dataclasses
import json
import math
import os

import pytest

from app.engine.kd_tree import haversine_m
from app.services import route_segments
from app.services.route_geometry import LegGeometry, RouteGeometry, extract_route_geometry
from app.services.route_segments import (
    RouteSegmentError, bearing_deg, build_route_segments, normalize_route_points,
)

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "ola", "phase12")
WHOLE = 1e9          # a segment limit so large that no edge is cut (the Phase 5.1 original shape)
REL = 1e-9           # tolerance for lengths that are conserved by construction


def geometry(name, legs=None):
    with open(os.path.join(FIXTURES, name + ".json"), encoding="utf-8") as f:
        return extract_route_geometry(json.load(f)["response"], expected_legs=legs)


def at(north, east=0):
    """A synthetic point; one unit is 0.001 degree (about 100 m)."""
    return (round(18.5 + north * 0.001, 5), round(73.8 + east * 0.001, 5))


def code_of(call, *args, **kwargs):
    with pytest.raises(RouteSegmentError) as info:
        call(*args, **kwargs)
    return info.value.code


def length(points):
    return sum(haversine_m(*a, *b) for a, b in zip(points, points[1:]))


def synthetic_geometry(points, spans):
    """A RouteGeometry over made-up points; spans = [(start_index, end_index), ...]."""
    legs = tuple(
        LegGeometry(index=i, start_index=s, end_index=e, points=tuple(points[s:e + 1]),
                    distance_m=length(points[s:e + 1]), duration_s=1.0,
                    geometry_length_m=length(points[s:e + 1]),
                    start_location=points[s], end_location=points[e],
                    start_error_m=0.0, end_error_m=0.0)
        for i, (s, e) in enumerate(spans))
    return RouteGeometry(points=tuple(points), legs=legs,
                         distance_m=sum(l.distance_m for l in legs), duration_s=float(len(legs)))


def edges(result):
    """Groups the segments back into their original edges (they share one source object)."""
    out = []
    for s in result.segments:
        if out and out[-1][0].source is s.source:
            out[-1].append(s)
        else:
            out.append([s])
    return out


def check_invariants(result):
    """Properties that must hold for every result, whatever the settings."""
    segs = result.segments
    assert result.segment_count == len(segs) == len(result.points) - 1
    assert result.inserted_points == len(result.points) - len(result.vertices)
    assert [s.index for s in segs] == list(range(len(segs)))
    assert segs[0].cumulative_start_m == 0
    for a, b in zip(segs, segs[1:]):
        assert a.end == b.start                                  # no gap, no shortcut
        assert a.cumulative_end_m == b.cumulative_start_m        # exactly continuous
    for s in segs:
        assert s.length_m > 0 and 0 <= s.bearing_deg < 360
        assert s.cumulative_end_m - s.cumulative_start_m == pytest.approx(s.length_m, rel=1e-6, abs=1e-9)
        assert s.length_m <= result.max_segment_length_m * (1 + REL) or s.part_count == 1
        assert s.part_count == len([t for t in segs if t.source is s.source])
    assert result.total_length_m == segs[-1].cumulative_end_m
    assert result.total_length_m == pytest.approx(result.original_length_m, rel=REL)
    assert segs[0].start == result.vertices[0] and segs[-1].end == result.vertices[-1]
    assert tuple([segs[0].start] + [s.end for s in segs]) == result.points


# ------------------------------------------------------------------ bearing
@pytest.mark.parametrize("target, expected", [
    ((1, 0), 0), ((0, 1), 90), ((-1, 0), 180), ((0, -1), 270),
])
def test_bearing_on_compass_directions(target, expected):
    a, b = at(0), at(*target)
    assert bearing_deg(*a, *b) == pytest.approx(expected, abs=0.1)


def test_bearing_is_always_in_range_and_reverse_differs_by_180():
    a, b = at(0), at(3, 2)
    forward, back = bearing_deg(*a, *b), bearing_deg(*b, *a)
    assert 0 <= forward < 360 and 0 <= back < 360
    assert abs(((forward - back + 180) % 360) - 180) == pytest.approx(180, abs=0.1)


def test_bearing_across_antimeridian_goes_east():
    assert bearing_deg(0, 179.9995, 0, -179.9995) == pytest.approx(90, abs=0.01)


# ------------------------------------------------- plain lists, no cutting
def test_simple_route_fields_when_no_edge_is_cut():
    line = [at(0), at(1), at(1, 1)]                 # north, then east
    result = build_route_segments(line, max_segment_length_m=WHOLE)
    first, second = result.segments
    assert first.start == at(0) and first.end == at(1)
    assert second.start == at(1) and second.end == at(1, 1)
    assert first.length_m == pytest.approx(haversine_m(*at(0), *at(1)))
    assert first.bearing_deg == pytest.approx(0, abs=0.1)
    assert second.bearing_deg == pytest.approx(90, abs=0.1)
    assert first.cumulative_end_m == pytest.approx(first.length_m)
    assert second.cumulative_start_m == first.cumulative_end_m
    assert result.total_length_m == pytest.approx(first.length_m + second.length_m)
    assert result.removed_points == 0 and result.inserted_points == 0
    assert result.points == result.vertices == tuple(line)
    assert first.source.leg_index is None
    assert (first.source.start_point_index, first.source.end_point_index) == (0, 1)
    assert (first.part_index, first.part_count) == (0, 1)
    check_invariants(result)


def test_two_points_make_one_segment_when_short_enough():
    assert len(build_route_segments([at(0), at(2)], max_segment_length_m=WHOLE).segments) == 1


def test_accepts_lists_tuples_and_generators():
    expected = build_route_segments([at(0), at(1), at(2)])
    assert build_route_segments(tuple(at(i) for i in range(3))) == expected
    assert build_route_segments([list(at(i)) for i in range(3)]) == expected
    assert build_route_segments(at(i) for i in range(3)) == expected
    assert build_route_segments(iter([at(0), at(1), at(2)])) == expected


def test_integer_coordinates_become_floats():
    result = build_route_segments([(18, 73), (19, 73)], max_segment_length_m=WHOLE)
    assert all(isinstance(v, float) for p in result.points for v in p)


def test_input_is_not_changed():
    line = [[18.5, 73.8], [18.5, 73.8], [18.51, 73.8]]
    snapshot = json.loads(json.dumps(line))
    build_route_segments(line)
    assert line == snapshot


def test_results_are_immutable():
    result = build_route_segments([at(0), at(1)])
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.segments[0].length_m = 1
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.total_length_m = 1
    assert isinstance(result.segments, tuple) and isinstance(result.points, tuple)
    assert isinstance(result.vertices, tuple)


def test_to_dict_is_json_serializable():
    data = build_route_segments([at(0), at(1), at(1, 1)]).to_dict()
    parsed = json.loads(json.dumps(data))
    assert parsed["segments"][0]["source"]["leg_index"] is None
    assert parsed["segment_count"] == len(parsed["segments"])


# ------------------------------------------------------------- duplicates
def test_repeated_points_are_removed_and_sources_name_the_moving_edge():
    line = [at(0), at(0), at(1), at(1), at(1), at(2)]
    result = build_route_segments(line, max_segment_length_m=WHOLE)
    assert result.vertices == (at(0), at(1), at(2))
    assert result.removed_points == 3
    # The edges that really move are raw 1->2 and 4->5.
    assert [(s.source.start_point_index, s.source.end_point_index) for s in result.segments] == [(1, 2), (4, 5)]
    check_invariants(result)


def test_repeated_end_point_is_removed():
    result = build_route_segments([at(0), at(1), at(1)], max_segment_length_m=WHOLE)
    assert len(result.segments) == 1 and result.removed_points == 1


def test_returning_to_an_earlier_point_is_kept():
    result = build_route_segments([at(0), at(1), at(0)], max_segment_length_m=WHOLE)
    assert len(result.segments) == 2                  # not consecutive: a real U-turn
    assert result.segments[1].bearing_deg == pytest.approx(180, abs=0.1)
    assert result.removed_points == 0


def test_repeated_coordinates_far_apart_in_the_route_are_all_kept():
    loop = [at(0), at(1), at(1, 1), at(0, 1), at(0), at(1)]    # passes at(0) and at(1) twice
    result = build_route_segments(loop)
    assert result.removed_points == 0 and result.vertices == tuple(loop)
    check_invariants(result)


def test_normalize_returns_points_positions_and_count():
    result = normalize_route_points([at(0), at(0), at(0), at(1)])
    assert result.points == (at(0), at(1))
    assert result.first_index == (0, 3) and result.last_index == (2, 3) and result.removed == 2


# ------------------------------------------------------------- rejections
BAD_INPUTS = [
    pytest.param(None, "invalid_input", id="none"),
    pytest.param(5, "invalid_input", id="number"),
    pytest.param("18.5,73.8", "invalid_input", id="string"),
    pytest.param(b"abc", "invalid_input", id="bytes"),
    pytest.param({"lat": 1}, "invalid_input", id="dict"),
    pytest.param({(18.5, 73.8), (18.6, 73.8)}, "invalid_input", id="set"),
    pytest.param(frozenset({(18.5, 73.8), (18.6, 73.8)}), "invalid_input", id="frozenset"),
    pytest.param({(18.5, 73.8): 1, (18.6, 73.8): 2}.keys(), "invalid_input", id="dict-keys"),
    pytest.param({(18.5, 73.8): 1}, "invalid_input", id="dict-of-points"),
    pytest.param([], "too_few_points", id="empty"),
    pytest.param([(18.5, 73.8)], "too_few_points", id="one-point"),
    pytest.param([(18.5, 73.8), (18.5, 73.8)], "degenerate_route", id="identical-points"),
    pytest.param([(18.5, 73.8)] * 3, "degenerate_route", id="three-identical"),
    pytest.param([(18.5, 73.8), (18.6,)], "invalid_coordinate", id="short-pair"),
    pytest.param([(18.5, 73.8), (18.6, 73.8, 5)], "invalid_coordinate", id="long-triple"),
    pytest.param([(18.5, 73.8), None], "invalid_coordinate", id="none-point"),
    pytest.param([(18.5, 73.8), "ab"], "invalid_coordinate", id="string-point"),
    pytest.param([(18.5, 73.8), {"lat": 18.6, "lng": 73.8}], "invalid_coordinate", id="dict-point"),
    pytest.param([(18.5, 73.8), ("18.6", "73.8")], "invalid_coordinate", id="string-numbers"),
    pytest.param([(18.5, 73.8), (True, False)], "invalid_coordinate", id="booleans"),
    pytest.param([(18.5, 73.8), (None, 73.8)], "invalid_coordinate", id="none-lat"),
    pytest.param([(18.5, 73.8), (float("nan"), 73.8)], "invalid_coordinate", id="nan-lat"),
    pytest.param([(18.5, 73.8), (18.6, float("nan"))], "invalid_coordinate", id="nan-lon"),
    pytest.param([(18.5, 73.8), (float("inf"), 73.8)], "invalid_coordinate", id="inf-lat"),
    pytest.param([(18.5, 73.8), (18.6, float("-inf"))], "invalid_coordinate", id="neg-inf-lon"),
    pytest.param([(18.5, 73.8), (90.0001, 73.8)], "invalid_coordinate", id="lat-too-high"),
    pytest.param([(18.5, 73.8), (-90.0001, 73.8)], "invalid_coordinate", id="lat-too-low"),
    pytest.param([(18.5, 73.8), (18.6, 180.0001)], "invalid_coordinate", id="lon-too-high"),
    pytest.param([(18.5, 73.8), (18.6, -180.0001)], "invalid_coordinate", id="lon-too-low"),
    pytest.param([(73.8, 18.5), (73.9, 200.0)], "invalid_coordinate", id="swapped-lon-out-of-range"),
    pytest.param([(18.5, 73.8), (10 ** 400, 73.8)], "invalid_coordinate", id="huge-int-lat"),
    pytest.param([(18.5, 73.8), (18.6, -10 ** 400)], "invalid_coordinate", id="huge-negative-int-lon"),
    pytest.param([(18.5, 73.8), (1e308, 73.8)], "invalid_coordinate", id="huge-float-lat"),
    pytest.param([(18.5, 73.8), (18.6, -1.7976931348623157e308)], "invalid_coordinate", id="max-float-lon"),
]


@pytest.mark.parametrize("line, code", BAD_INPUTS)
def test_malformed_routes_are_rejected(line, code):
    # Only RouteSegmentError is caught: an OverflowError or TypeError would fail the test.
    assert code_of(build_route_segments, line) == code


def test_error_is_a_value_error_and_names_the_point():
    with pytest.raises(ValueError, match="point 2"):
        build_route_segments([at(0), at(1), (999, 0)])


def test_extreme_but_valid_coordinates_are_accepted():
    result = build_route_segments([(-90, -180), (-89.9, 180), (90, 0)], max_segment_length_m=WHOLE)
    assert len(result.segments) == 2


def test_point_limit():
    line = [at(i) for i in range(5)]
    assert len(build_route_segments(line, max_points=5, max_segment_length_m=WHOLE).segments) == 4
    assert code_of(build_route_segments, line, max_points=4) == "too_many_points"
    assert code_of(build_route_segments, (at(i) for i in range(10 ** 9)), max_points=6) == "too_many_points"


# ----------------------------------------------------------- configuration
@pytest.mark.parametrize("bad", [0, -1, -20.0, float("nan"), float("inf"), float("-inf"),
                                 True, False, None, "20", [20], 10 ** 400])
def test_bad_max_segment_length_is_rejected(bad):
    assert code_of(build_route_segments, [at(0), at(1)], max_segment_length_m=bad) == "invalid_config"


@pytest.mark.parametrize("bad", [0, -1, 1.5, float("nan"), float("inf"), True, None, "5", [5]])
def test_bad_max_segments_is_rejected(bad):
    assert code_of(build_route_segments, [at(0), at(1)], max_segments=bad) == "invalid_config"


@pytest.mark.parametrize("bad", [1, 0, -3, 2.5, True, None, "10"])
def test_bad_max_points_is_rejected(bad):
    assert code_of(build_route_segments, [at(0), at(1)], max_points=bad) == "invalid_config"
    assert code_of(normalize_route_points, [at(0), at(1)], max_points=bad) == "invalid_config"


def test_bad_config_is_reported_before_the_route_is_read():
    consumed = []

    def line():
        for i in range(3):
            consumed.append(i)
            yield at(i)
    assert code_of(build_route_segments, line(), max_segment_length_m=0) == "invalid_config"
    assert consumed == []


def test_defaults():
    assert route_segments.DEFAULT_MAX_SEGMENT_LENGTH_M == 20.0
    assert build_route_segments([at(0), at(1)]).max_segment_length_m == 20.0


# ------------------------------------------------------------- subdivision
def test_default_cuts_into_20_metre_pieces():
    line = [at(0), at(3)]                           # about 333.6 m north
    result = build_route_segments(line)
    total = haversine_m(*line[0], *line[1])
    parts = math.ceil(total / 20)
    assert result.segment_count == parts == 17
    assert result.inserted_points == parts - 1
    assert all(s.length_m == pytest.approx(total / parts, rel=REL) for s in result.segments)
    assert all(s.length_m <= 20 for s in result.segments)
    assert [s.part_index for s in result.segments] == list(range(parts))
    assert all(s.part_count == parts for s in result.segments)
    check_invariants(result)


def test_edge_exactly_on_the_limit_is_not_cut():
    total = haversine_m(*at(0), *at(1))
    assert build_route_segments([at(0), at(1)], max_segment_length_m=total).segment_count == 1
    assert build_route_segments([at(0), at(1)], max_segment_length_m=total * 0.999).segment_count == 2


def test_short_edges_are_kept_not_merged():
    tiny = (18.5, 73.80001)                          # about 1 m
    result = build_route_segments([(18.5, 73.8), tiny, (18.5, 73.80002)])
    assert result.segment_count == 2 and result.inserted_points == 0


@pytest.mark.parametrize("limit", [5, 20, 50, 77.7, 150, 1000])
def test_custom_segment_length(limit):
    line = [at(0), at(4), at(4, 3), at(0, 3)]
    result = build_route_segments(line, max_segment_length_m=limit)
    assert result.max_segment_length_m == limit
    assert result.segment_count == sum(math.ceil(haversine_m(*a, *b) / limit) for a, b in zip(line, line[1:]))
    assert all(s.length_m <= limit * (1 + REL) for s in result.segments)
    check_invariants(result)


def test_original_endpoints_are_preserved_exactly():
    line = [(18.51234, 73.80123), (18.52, 73.81), (18.53111, 73.80222)]
    result = build_route_segments(line, max_segment_length_m=7)
    assert result.points[0] == line[0] and result.points[-1] == line[-1]
    assert result.segments[0].start == line[0] and result.segments[-1].end == line[-1]
    assert result.vertices == tuple(line)


def test_original_turns_are_preserved():
    corner = at(3)
    line = [at(0), corner, at(3, 3)]                 # 300 m north, then 300 m east
    result = build_route_segments(line, max_segment_length_m=20)
    ends = [s.end for s in result.segments]
    assert corner in ends                            # the turn is a segment boundary, never skipped
    k = ends.index(corner)
    assert result.segments[k].source is not result.segments[k + 1].source
    assert all(s.bearing_deg == pytest.approx(0, abs=0.1) for s in result.segments[:k + 1])
    assert all(s.bearing_deg == pytest.approx(90, abs=0.1) for s in result.segments[k + 1:])
    assert result.segments[k].end == result.segments[k + 1].start == corner
    check_invariants(result)


def test_every_original_vertex_stays_a_segment_boundary_and_no_piece_spans_one():
    line = [at(0), at(2, 1), at(1, 4), at(5, 5), at(4, 0)]
    result = build_route_segments(line, max_segment_length_m=13)
    boundaries = {s.start for s in result.segments} | {result.segments[-1].end}
    assert set(line) <= boundaries
    for group in edges(result):                      # each piece group runs between two original vertices
        assert group[0].start in line and group[-1].end in line
        assert all(s.start not in line for s in group[1:])


def test_length_is_conserved_per_edge_and_in_total():
    line = [at(0), at(3, 1), at(2, 5), at(6, 6)]
    result = build_route_segments(line, max_segment_length_m=20)
    for group, (a, b) in zip(edges(result), zip(line, line[1:])):
        assert sum(s.length_m for s in group) == pytest.approx(haversine_m(*a, *b), rel=REL)
        assert length([group[0].start] + [s.end for s in group]) == pytest.approx(haversine_m(*a, *b), rel=1e-6)
    assert result.total_length_m == pytest.approx(length(line), rel=REL)
    assert result.original_length_m == pytest.approx(length(line), rel=REL)
    assert length(result.points) == pytest.approx(length(line), rel=1e-6)


def test_interpolated_points_are_evenly_spaced_along_the_edge():
    a, b = at(0), at(5, 2)
    result = build_route_segments([a, b], max_segment_length_m=30)
    total, parts = haversine_m(*a, *b), result.segment_count
    for j, p in enumerate(result.points):
        assert haversine_m(*a, *p) == pytest.approx(total * j / parts, abs=1e-4)


def test_cumulative_distance_is_continuous_across_edges_and_pieces():
    line = [at(0), at(3), at(3, 4), at(1, 4)]
    result = build_route_segments(line, max_segment_length_m=20)
    check_invariants(result)
    expected = 0.0
    for group, (a, b) in zip(edges(result), zip(line, line[1:])):
        assert group[0].cumulative_start_m == pytest.approx(expected, abs=1e-9)   # original vertex position
        expected += haversine_m(*a, *b)
        assert group[-1].cumulative_end_m == pytest.approx(expected, abs=1e-9)


def test_source_indices_are_kept_on_every_piece():
    line = [at(0), at(0), at(3), at(3), at(3), at(3, 3)]
    result = build_route_segments(line, max_segment_length_m=20)
    first, second = edges(result)
    assert len(first) > 1 and len(second) > 1
    assert {(s.source.start_point_index, s.source.end_point_index) for s in first} == {(1, 2)}
    assert {(s.source.start_point_index, s.source.end_point_index) for s in second} == {(4, 5)}
    assert result.removed_points == 3


def test_reversed_route_mirrors_the_forward_route():
    line = [at(0), at(3, 1), at(2, 5), at(6, 6)]
    forward = build_route_segments(line, max_segment_length_m=20)
    back = build_route_segments(line[::-1], max_segment_length_m=20)
    assert back.segment_count == forward.segment_count
    assert back.total_length_m == pytest.approx(forward.total_length_m, rel=REL)
    for f, b in zip(forward.segments, reversed(back.segments)):
        assert b.start == pytest.approx(f.end, abs=1e-9) and b.end == pytest.approx(f.start, abs=1e-9)
        assert b.length_m == pytest.approx(f.length_m, rel=REL)
        assert abs(((b.bearing_deg - f.bearing_deg) % 360) - 180) < 0.01
        assert b.cumulative_start_m == pytest.approx(forward.total_length_m - f.cumulative_end_m, abs=1e-6)
    check_invariants(back)


def test_antimeridian_east_and_west_stay_on_the_short_way():
    for a, b in [((0, 179.999), (0, -179.999)), ((10, 179.9995), (10.0004, -179.9985))]:
        for line in ([a, b], [b, a]):
            result = build_route_segments(line, max_segment_length_m=20)
            assert result.segment_count == math.ceil(haversine_m(*a, *b) / 20) > 5
            assert all(abs(p[1]) >= 179.99 for p in result.points)          # never via lon 0
            assert length(result.points) == pytest.approx(haversine_m(*a, *b), rel=1e-6)
            assert all(-90 <= p[0] <= 90 and -180 <= p[1] <= 180 for p in result.points)
            check_invariants(result)
    east = build_route_segments([(0, 179.999), (0, -179.999)], max_segment_length_m=20)
    west = build_route_segments([(0, -179.999), (0, 179.999)], max_segment_length_m=20)
    assert all(s.bearing_deg == pytest.approx(90, abs=0.01) for s in east.segments)
    assert all(s.bearing_deg == pytest.approx(270, abs=0.01) for s in west.segments)


def test_route_that_crosses_the_antimeridian_and_turns():
    line = [(5, 179.998), (5, -179.998), (5.002, -179.998)]     # east across, then north
    result = build_route_segments(line, max_segment_length_m=20)
    assert (5.002, -179.998) == result.points[-1]
    assert (5, -179.998) in result.points
    assert length(result.points) == pytest.approx(length(line), rel=1e-6)
    check_invariants(result)


def test_polar_edge_is_subdivided_with_valid_coordinates():
    result = build_route_segments([(89.9995, 10), (89.9995, 100)], max_segment_length_m=5)
    assert all(-90 <= p[0] <= 90 and -180 <= p[1] <= 180 for p in result.points)
    assert length(result.points) == pytest.approx(haversine_m(89.9995, 10, 89.9995, 100), rel=1e-5)


def test_opposite_points_with_cutting_are_refused():
    assert code_of(build_route_segments, [(0, 0), (0, 180)], max_segment_length_m=1e6) == "ambiguous_segment"
    assert build_route_segments([(0, 0), (0, 180)], max_segment_length_m=WHOLE).segment_count == 1


# ---------------------------------------------------- segment count limit
def test_max_segments_is_enforced_exactly():
    line = [at(0), at(30)]
    need = math.ceil(haversine_m(*line[0], *line[1]) / 20)
    assert need > 100
    assert build_route_segments(line, max_segments=need).segment_count == need
    assert code_of(build_route_segments, line, max_segments=need - 1) == "too_many_segments"


def test_max_segments_counts_all_edges_together():
    line = [at(0), at(3), at(3, 3), at(0, 3)]
    need = build_route_segments(line).segment_count
    assert code_of(build_route_segments, line, max_segments=need - 1) == "too_many_segments"
    assert build_route_segments(line, max_segments=need).segment_count == need


def test_limit_is_checked_before_anything_is_generated(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("segments were generated before the limit was checked")
    monkeypatch.setattr(route_segments, "RoadSegment", boom)
    monkeypatch.setattr(route_segments, "_interior_points", boom)
    line = [at(0), at(30)]
    assert code_of(build_route_segments, line, max_segments=5) == "too_many_segments"
    assert code_of(build_route_segments, line, max_segment_length_m=1e-9) == "too_many_segments"
    assert code_of(build_route_segments, line, max_segment_length_m=5e-324) == "too_many_segments"


def test_default_limit_protects_against_tiny_segment_length():
    assert code_of(build_route_segments, [at(0), at(30)], max_segment_length_m=1e-6) == "too_many_segments"


# ------------------------------------------------------- Ola leg mapping
def test_duplicate_points_at_a_leg_boundary_keep_the_right_leg():
    # Points 2 and 3 are the same place and the leg cut sits on the second copy (index 3).
    pts = [at(0), at(1), at(2), at(2), at(3), at(4)]
    result = build_route_segments(synthetic_geometry(pts, [(0, 3), (3, 5)]), max_segment_length_m=20)
    legs = [(s.source.start_point_index, s.source.leg_index) for g in edges(result) for s in g[:1]]
    assert legs == [(0, 0), (1, 0), (3, 1), (4, 1)]        # the edge 2->3 moves, so it belongs to leg 1
    assert result.removed_points == 1
    assert all(s.source.leg_index in (0, 1) for s in result.segments)
    check_invariants(result)


def test_duplicate_points_at_a_leg_boundary_with_the_cut_on_the_first_copy():
    pts = [at(0), at(1), at(2), at(2), at(3), at(4)]
    result = build_route_segments(synthetic_geometry(pts, [(0, 2), (2, 5)]), max_segment_length_m=20)
    assert [(g[0].source.start_point_index, g[0].source.leg_index) for g in edges(result)] == [
        (0, 0), (1, 0), (3, 1), (4, 1)]


def test_zero_length_leg_between_two_stops_at_one_place():
    # Leg 1 starts and ends at the shared stop (one point); it owns no edge.
    pts = [at(0), at(1), at(2), at(3), at(4)]
    result = build_route_segments(synthetic_geometry(pts, [(0, 2), (2, 2), (2, 4)]), max_segment_length_m=20)
    assert {s.source.leg_index for s in result.segments} == {0, 2}
    assert [g[0].source.leg_index for g in edges(result)] == [0, 0, 2, 2]


def test_zero_length_leg_made_of_repeated_points():
    pts = [at(0), at(1), at(2), at(2), at(3), at(4)]
    legs = [(0, 2), (2, 3), (3, 5)]                       # leg 1 is the repeated pair 2 -> 3
    result = build_route_segments(synthetic_geometry(pts, legs), max_segment_length_m=20)
    assert {s.source.leg_index for s in result.segments} == {0, 2}
    assert [(g[0].source.start_point_index, g[0].source.leg_index) for g in edges(result)] == [
        (0, 0), (1, 0), (3, 2), (4, 2)]


def test_legs_that_overlap_or_run_backwards_are_rejected():
    pts = [at(i) for i in range(5)]
    assert code_of(build_route_segments, synthetic_geometry(pts, [(0, 3), (2, 4)])) == "invalid_geometry"
    assert code_of(build_route_segments, synthetic_geometry(pts, [(2, 4), (0, 2)])) == "invalid_geometry"


def test_leg_lookup_does_not_rescan_every_leg(monkeypatch):
    class Counting(tuple):
        reads = 0

        def __getitem__(self, i):
            Counting.reads += 1
            return tuple.__getitem__(self, i)
    pts = [at(i) for i in range(401)]
    route = synthetic_geometry(pts, [(2 * i, 2 * i + 2) for i in range(200)])
    walker = route_segments._LegWalker(route)
    walker._spans = Counting(walker._spans)
    for position in range(400):
        assert walker.at(position) == position // 2
    assert Counting.reads <= 5 * 400                      # a linear walk; scanning 200 legs per edge would read ~40,000


# -------------------------------------------------- saved real Ola routes
@pytest.mark.parametrize("limit", [WHOLE, 20.0, 7.5])
@pytest.mark.parametrize("name, legs", [("baseline", 1), ("waypoints_pipe", 4)])
def test_real_route_segments_are_consistent(name, legs, limit):
    route = geometry(name, legs)
    result = build_route_segments(route, max_segment_length_m=limit)
    segs = result.segments
    check_invariants(result)

    assert len(result.vertices) == len(route.points) - result.removed_points
    assert result.segment_count >= len(result.vertices) - 1
    assert (limit == WHOLE) == (result.segment_count == len(result.vertices) - 1)
    for a, b in zip(segs, segs[1:]):
        if a.source is b.source:
            assert b.part_index == a.part_index + 1
        else:
            assert a.source.end_point_index <= b.source.start_point_index
    assert segs[0].start == route.points[0] and segs[-1].end == route.points[-1]
    assert set(route.points) <= {s.start for s in segs} | {segs[-1].end}     # every road vertex kept
    assert result.total_length_m == pytest.approx(sum(l.geometry_length_m for l in route.legs), rel=REL)
    assert result.original_length_m == pytest.approx(length(route.points), rel=REL)
    assert length(result.points) == pytest.approx(length(route.points), rel=1e-6)


@pytest.mark.parametrize("limit", [WHOLE, 20.0])
@pytest.mark.parametrize("name, legs", [("baseline", 1), ("waypoints_pipe", 4)])
def test_real_route_pieces_carry_their_leg(name, legs, limit):
    route = geometry(name, legs)
    segs = build_route_segments(route, max_segment_length_m=limit).segments
    assert sorted({s.source.leg_index for s in segs}) == list(range(legs))
    assert [s.source.leg_index for s in segs] == sorted(s.source.leg_index for s in segs)
    for leg in route.legs:
        mine = [s for s in segs if s.source.leg_index == leg.index]
        assert sum(s.length_m for s in mine) == pytest.approx(leg.geometry_length_m, rel=REL)
        assert mine[0].start == leg.points[0] and mine[-1].end == leg.points[-1]
        assert mine[0].source.start_point_index == leg.start_index
        assert mine[-1].source.end_point_index == leg.end_index
        for s in mine:
            assert leg.start_index <= s.source.start_point_index < leg.end_index


def test_ola_distance_is_kept_apart_from_geometry_length():
    route = geometry("waypoints_pipe", 4)
    result = build_route_segments(route)
    assert result.ola_distance_m == route.distance_m
    assert result.ola_distance_m != result.total_length_m          # Ola rounds to metres; we measure the line
    assert abs(result.total_length_m - result.ola_distance_m) <= 0.02 * result.ola_distance_m + 10
    assert build_route_segments([at(0), at(1)]).ola_distance_m is None


def test_cumulative_distance_at_a_leg_boundary_equals_earlier_legs():
    route = geometry("waypoints_pipe", 4)
    segs = build_route_segments(route).segments
    first_of_second = next(s for s in segs if s.source.leg_index == 1)
    assert first_of_second.part_index == 0
    assert first_of_second.cumulative_start_m == pytest.approx(route.legs[0].geometry_length_m, rel=REL)


def test_real_route_reversed():
    route = geometry("waypoints_pipe", 4)
    forward = build_route_segments(route)
    back = build_route_segments(list(route.points)[::-1])
    assert back.total_length_m == pytest.approx(forward.total_length_m, rel=REL)
    assert back.segment_count == forward.segment_count
    check_invariants(back)
