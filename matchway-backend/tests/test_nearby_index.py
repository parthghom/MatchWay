from app.engine.nearby_index import NearbyIndex
from app.engine.kd_tree import haversine_m

# 1 degree of latitude is about 111 320 m, so 0.0001 degrees is about 11 m
LAT, LON = 18.5204, 73.8567


def north(metres):
    return LAT + metres / 111320


def test_finds_people_inside_radius_closest_first():
    idx = NearbyIndex()
    idx.add("far", north(60), LON)
    idx.add("b", north(15), LON)
    idx.add("a", north(5), LON)
    found = idx.within(LAT, LON, 50)
    assert [pid for _, pid in found] == ["a", "b"]          # "far" is 60 m away
    assert abs(found[0][0] - 5) < 0.5


def test_works_across_grid_square_borders():
    idx = NearbyIndex()
    # two people a few metres apart whatever square line falls between them
    for step in range(0, 40):
        lat = 18.5 + step * 0.0001
        i = NearbyIndex()
        i.add("x", lat, LON)
        i.add("y", lat + 8 / 111320, LON)
        assert len(i.within(lat, LON, 10)) == 2


def test_east_west_and_diagonal():
    idx = NearbyIndex()
    idx.add("east", LAT, LON + 30 / (111320 * 0.948))   # about 30 m east at this latitude
    idx.add("diag", north(20), LON + 20 / (111320 * 0.948))
    assert len(idx.within(LAT, LON, 50)) == 2
    assert [p for _, p in idx.within(LAT, LON, 29)] == ["diag"]   # 28 m diagonal, east is 30 m
    assert haversine_m(LAT, LON, LAT, LON + 30 / (111320 * 0.948)) < 31


def test_remove_and_move():
    idx = NearbyIndex()
    idx.add("a", LAT, LON)
    assert idx.size() == 1
    idx.add("a", north(500), LON)             # moving: still one person
    assert idx.size() == 1
    assert idx.within(LAT, LON, 50) == []
    idx.remove("a")
    idx.remove("a")                           # removing twice is harmless
    assert idx.size() == 0 and idx.position("a") is None


def test_negative_coordinates():
    idx = NearbyIndex()
    idx.add("a", -33.8688, -70.6693)
    idx.add("b", -33.8688 + 5 / 111320, -70.6693)
    assert len(idx.within(-33.8688, -70.6693, 10)) == 2
