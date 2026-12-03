# Offline tests for route_geometry: saved Ola responses plus small made-up
# routes (clearly synthetic) for the awkward cases. No network is used.
import copy
import json
import os

import pytest

from app.engine.kd_tree import haversine_m
from app.services.ola_places import decode_polyline
from app.services.route_geometry import RouteGeometryError, extract_route_geometry

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "ola", "phase12")


def load(name):
    with open(os.path.join(FIXTURES, name + ".json"), encoding="utf-8") as f:
        return json.load(f)["response"]


def encode(points):
    out, prev = [], (0, 0)
    for lat, lon in points:
        now = (round(lat * 1e5), round(lon * 1e5))
        for delta in (now[0] - prev[0], now[1] - prev[1]):
            v = ~(delta << 1) if delta < 0 else delta << 1
            while v >= 0x20:
                out.append(chr((0x20 | (v & 0x1F)) + 63))
                v >>= 5
            out.append(chr(v + 63))
        prev = now
    return "".join(out)


def at(north, east=0):
    """A synthetic point; one unit is 0.001 degree (about 100 m)."""
    return (round(18.5 + north * 0.001, 5), round(73.8 + east * 0.001, 5))


def length(points):
    return sum(haversine_m(*a, *b) for a, b in zip(points, points[1:]))


def response(points, cuts, distances=None):
    """A synthetic response whose legs run between the given point indices."""
    legs = []
    for i, (a, b) in enumerate(zip(cuts, cuts[1:])):
        legs.append({
            "distance": round(length(points[a:b + 1])) if distances is None else distances[i],
            "duration": 60,
            "start_location": {"lat": points[a][0], "lng": points[a][1]},
            "end_location": {"lat": points[b][0], "lng": points[b][1]},
        })
    return {"status": "SUCCESS", "routes": [{"overview_polyline": encode(points), "legs": legs}]}


def fails(code, data, **kwargs):
    with pytest.raises(RouteGeometryError) as e:
        extract_route_geometry(data, **kwargs)
    assert e.value.code == code, str(e.value)


def spans(route):
    return [(leg.start_index, leg.end_index) for leg in route.legs]


# ---------- saved Ola responses ----------

def test_four_verified_segments():
    data = load("waypoints_pipe")
    route = extract_route_geometry(data, expected_legs=4)
    assert len(route.points) == 282
    assert spans(route) == [(0, 95), (95, 194), (194, 251), (251, 281)]
    for leg, raw in zip(route.legs, data["routes"][0]["legs"]):
        assert (leg.distance_m, leg.duration_s) == (raw["distance"], raw["duration"])
        assert leg.points == route.points[leg.start_index:leg.end_index + 1]
        assert leg.start_error_m <= 0.6 and leg.end_error_m <= 0.6
        assert abs(leg.geometry_length_m - leg.distance_m) / leg.distance_m < 0.005
    assert (route.distance_m, route.duration_s) == (7179, 1772)


def test_shared_boundary_points_and_nothing_lost():
    route = extract_route_geometry(load("waypoints_pipe"))
    joined = list(route.legs[0].points)
    for before, after in zip(route.legs, route.legs[1:]):
        assert before.points[-1] == after.points[0]
        joined += after.points[1:]
    assert tuple(joined) == route.points


def test_baseline_single_leg():
    route = extract_route_geometry(load("baseline"), expected_legs=1)
    assert spans(route) == [(0, 132)]
    assert (route.distance_m, route.duration_s) == (3390, 728)


def test_readable_values_and_steps_are_not_used():
    data = load("waypoints_pipe")
    for leg in data["routes"][0]["legs"]:
        leg["readable_distance"] = leg["readable_duration"] = "wrong"
        del leg["steps"]
    assert extract_route_geometry(data).distance_m == 7179


def test_to_dict_is_json_ready_and_has_no_invented_metadata():
    out = json.loads(json.dumps(extract_route_geometry(load("waypoints_pipe")).to_dict()))
    assert len(out["legs"]) == 4
    assert not [k for k in out["legs"][0] if "traffic" in k or "road" in k or "class" in k]


def test_input_is_not_modified():
    data = load("waypoints_pipe")
    before = copy.deepcopy(data)
    extract_route_geometry(data)
    assert data == before


# ---------- repeated points and loops (synthetic) ----------

def test_out_and_back_uses_the_pass_that_matches_the_distance():
    # North to the end of a road and back, passing the stop at at(2) twice.
    points = [at(0), at(1), at(2), at(3), at(4), at(3), at(2), at(1)]
    assert spans(extract_route_geometry(response(points, [0, 2, 7]))) == [(0, 2), (2, 7)]
    assert spans(extract_route_geometry(response(points, [0, 6, 7]))) == [(0, 6), (6, 7)]


def test_same_stop_visited_twice():
    points = [at(0), at(2), at(4), at(4, 1), at(2), at(0)]
    assert spans(extract_route_geometry(response(points, [0, 1, 4, 5]))) == [(0, 1), (1, 4), (4, 5)]


def test_loop_that_the_distance_cannot_separate_is_ambiguous():
    # Both passes of at(2) fit when the distance tolerance is made very loose.
    points = [at(0), at(2), at(3), at(2), at(5)]
    data = response(points, [0, 1, 4])
    assert spans(extract_route_geometry(data)) == [(0, 1), (1, 4)]
    fails("ambiguous_boundary", data, distance_tolerance_m=500)


def test_repeated_consecutive_points():
    points = [at(0), at(1), at(1), at(1), at(2)]
    route = extract_route_geometry(response(points, [0, 1, 4]))
    assert spans(route) == [(0, 1), (1, 4)]
    assert route.legs[1].points[:3] == (at(1), at(1), at(1))


def test_two_stops_at_the_same_place():
    points = [at(0), at(1), at(2)]
    route = extract_route_geometry(response(points, [0, 1, 1, 2]))
    assert spans(route) == [(0, 1), (1, 1), (1, 2)]
    assert route.legs[1].points == (at(1),) and route.legs[1].geometry_length_m == 0


def test_short_real_leg_is_not_collapsed_to_one_point():
    points = [at(0), at(1), at(1.08), at(2)]          # middle leg is about 9 m
    assert spans(extract_route_geometry(response(points, [0, 1, 2, 3]))) == [(0, 1), (1, 2), (2, 3)]


# ---------- tolerances ----------

def shifted(data, metres):
    """Moves the shared stop between legs 0 and 1 sideways."""
    legs = data["routes"][0]["legs"]
    for loc in (legs[0]["end_location"], legs[1]["start_location"]):
        loc["lng"] += metres / 105500
    return data


def test_boundary_tolerance_is_configurable():
    data = shifted(response([at(0), at(1), at(2)], [0, 1, 2]), 8)
    fails("boundary_not_found", data)
    assert spans(extract_route_geometry(data, boundary_tolerance_m=10)) == [(0, 1), (1, 2)]
    fails("boundary_not_found", load("waypoints_pipe"), boundary_tolerance_m=0.1)


def test_stop_in_the_middle_of_a_straight_stretch_is_rejected_not_interpolated():
    data = response([at(0), at(1), at(2)], [0, 1, 2])
    legs = data["routes"][0]["legs"]
    legs[0]["end_location"] = legs[1]["start_location"] = {"lat": at(1.5)[0], "lng": at(1.5)[1]}
    fails("boundary_not_found", data)


@pytest.mark.parametrize("bad", [-1, float("nan"), float("inf")])
def test_bad_tolerance_values(bad):
    for name in ("boundary_tolerance_m", "distance_tolerance_ratio", "distance_tolerance_m"):
        with pytest.raises(ValueError):
            extract_route_geometry(load("baseline"), **{name: bad})


# ---------- invalid responses ----------

def broken(change):
    data = load("waypoints_pipe")
    change(data["routes"][0])
    return data


@pytest.mark.parametrize("data", [None, [], {}, {"status": "FAILED"}])
def test_not_a_successful_response(data):
    fails("invalid_response", data)


@pytest.mark.parametrize("routes", [None, [], ["x"], {}])
def test_missing_routes(routes):
    fails("missing_field", {"status": "SUCCESS", "routes": routes})


@pytest.mark.parametrize("change", [
    lambda r: r.pop("overview_polyline"),
    lambda r: r.update(overview_polyline=""),
    lambda r: r.update(overview_polyline=5),
    lambda r: r.pop("legs"),
    lambda r: r.update(legs=[]),
    lambda r: r["legs"][1].pop("distance"),
    lambda r: r["legs"][1].pop("duration"),
    lambda r: r["legs"][1].pop("start_location"),
    lambda r: r["legs"][1].pop("end_location"),
    lambda r: r["legs"][1]["end_location"].pop("lng"),
    lambda r: r["legs"][1].update(distance="2713"),
    lambda r: r["legs"][1].update(duration=True),
])
def test_missing_or_wrongly_typed_fields(change):
    fails("missing_field", broken(change))


@pytest.mark.parametrize("change", [
    lambda r: r["legs"].__setitem__(1, None),
    lambda r: r["legs"][1].update(distance=-1),
    lambda r: r["legs"][1].update(distance=float("nan")),
    lambda r: r["legs"][1].update(duration=float("inf")),
    lambda r: r["legs"][1]["end_location"].update(lat=91),
])
def test_impossible_values(change):
    fails("invalid_response", broken(change))


@pytest.mark.parametrize("encoded", ["_", "mduoB", "abc def", "éé", "~~~~~~~~~~??", "_gjaR_gjaR", "??"])
def test_bad_polylines(encoded):
    fails("bad_polyline", broken(lambda r: r.update(overview_polyline=encoded)))


@pytest.mark.parametrize("encoded", [5, "!!", "~" * 40, "_gjaR_gjaR"])
def test_decoder_raises_value_error(encoded):
    with pytest.raises(ValueError):
        decode_polyline(encoded)


def test_decoder_round_trip_with_negative_and_repeated_points():
    points = [(-33.86, 151.2), (-33.86, 151.2), (0.0, 0.0), (89.99999, -179.99999)]
    assert decode_polyline(encode(points)) == [list(p) for p in points]


def test_truncated_fixture_line_is_rejected():
    full = load("waypoints_pipe")["routes"][0]["overview_polyline"]
    for cut in (len(full) // 2, len(full) - 1):
        with pytest.raises(RouteGeometryError) as e:
            extract_route_geometry(broken(lambda r: r.update(overview_polyline=full[:cut])))
        assert e.value.code in ("bad_polyline", "boundary_not_found")


def test_wrong_leg_count():
    fails("leg_count_mismatch", load("waypoints_pipe"), expected_legs=5)


def test_wrong_distance():
    fails("distance_mismatch", broken(lambda r: r["legs"][2].update(distance=3000)))


def test_legs_out_of_order():
    def swap(r):
        r["legs"][1], r["legs"][2] = r["legs"][2], r["legs"][1]
    fails("discontinuous_legs", broken(swap))


@pytest.mark.parametrize("leg,field", [(0, "start_location"), (3, "end_location")])
def test_line_must_reach_both_route_ends(leg, field):
    fails("boundary_not_found", broken(lambda r: r["legs"][leg][field].update(lat=18.6)))


def test_short_leg_whose_stops_share_one_point_is_rejected():
    # Two stops about 9 m apart with a single line point between them.
    data = response([at(0), at(1.04), at(2)], [0, 1, 1, 2], distances=[116, 9, 107])
    legs = data["routes"][0]["legs"]
    first, second = at(1), at(1.08)
    legs[0]["end_location"] = legs[1]["start_location"] = {"lat": first[0], "lng": first[1]}
    legs[1]["end_location"] = legs[2]["start_location"] = {"lat": second[0], "lng": second[1]}
    fails("distance_mismatch", data)
