# NearbyIndex finds the people close to a point without comparing against everybody.
# The map is cut into a grid of small squares (about 100 m wide). A HashMap maps each square's
# name ("row,col") to the list of people standing in it. To look around a point we only open
# the few squares that the search circle can touch, then measure the real distance (haversine)
# to the people inside them. Adding and removing a person is O(1), which is why a grid of
# hash buckets is used here instead of a KD-tree (a KD-tree cannot delete points cleanly).

import math
from app.engine.hash_map import HashMap
from app.engine.kd_tree import haversine_m

CELL_DEG = 0.0009           # one grid square is 0.0009 degrees, about 100 m
METRES_PER_DEG = 111320     # metres in one degree of latitude


class NearbyIndex:
    def __init__(self):
        self._cells = HashMap()    # "row,col" -> list of person ids in that square
        self._where = HashMap()    # person id -> (lat, lon, "row,col")

    def _cell(self, lat, lon):
        return math.floor(lat / CELL_DEG), math.floor(lon / CELL_DEG)

    def add(self, person_id, lat, lon):
        """Puts a person on the map (moves them if they were already there)."""
        if self._where.contains(person_id):
            self.remove(person_id)
        row, col = self._cell(lat, lon)
        name = f"{row},{col}"
        people = self._cells.get(name) if self._cells.contains(name) else []
        people.append(person_id)
        self._cells.put(name, people)
        self._where.put(person_id, (lat, lon, name))

    def remove(self, person_id):
        if not self._where.contains(person_id):
            return
        _, _, name = self._where.get(person_id)
        people = self._cells.get(name)
        people.remove(person_id)
        if len(people) == 0:
            self._cells.remove(name)
        else:
            self._cells.put(name, people)
        self._where.remove(person_id)

    def position(self, person_id):
        """(lat, lon) of a person, or None."""
        if not self._where.contains(person_id):
            return None
        lat, lon, _ = self._where.get(person_id)
        return lat, lon

    def within(self, lat, lon, radius_m):
        """[(distance_m, person_id)] of everybody within radius_m, closest first."""
        row, col = self._cell(lat, lon)
        # how many squares the circle can reach on each side (longitude squares get
        # narrower as you go away from the equator, so they need more of them)
        rows = math.ceil(radius_m / (METRES_PER_DEG * CELL_DEG))
        cos_lat = max(math.cos(math.radians(lat)), 0.01)
        cols = math.ceil(radius_m / (METRES_PER_DEG * cos_lat * CELL_DEG))

        found = []
        for r in range(row - rows, row + rows + 1):
            for c in range(col - cols, col + cols + 1):
                name = f"{r},{c}"
                if not self._cells.contains(name):
                    continue
                for pid in self._cells.get(name):
                    plat, plon, _ = self._where.get(pid)
                    d = haversine_m(lat, lon, plat, plon)
                    if d <= radius_m:
                        found.append((d, pid))

        # hand-written insertion sort, closest first
        for i in range(1, len(found)):
            key = found[i]
            j = i - 1
            while j >= 0 and found[j][0] > key[0]:
                found[j + 1] = found[j]
                j -= 1
            found[j + 1] = key
        return found

    def size(self):
        return self._where.size()
