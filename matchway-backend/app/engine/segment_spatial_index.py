"""Hand-built 3D spatial grid using the project's chained HashMap.

Earth-centred Cartesian metres avoid longitude seams and polar projections.
Arc bounding boxes conservatively include the chord plus its sagitta.
"""
import math
from app.engine.hash_map import HashMap

R = 6371000.0


def positive(value, name, zero=False):
    try:
        valid = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and (value >= 0 if zero else value > 0)
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError(f'invalid {name}')
    return float(value)


def limit(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f'invalid {name}')
    return value


def xyz(point):
    if not isinstance(point, (tuple, list)) or len(point) != 2:
        raise ValueError('invalid coordinate')
    lat, lon = point
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not -b <= v <= b for v,b in zip(point,(90,180))):
        raise ValueError('invalid coordinate')
    p,l = math.radians(lat), math.radians(lon)
    return (R*math.cos(p)*math.cos(l), R*math.cos(p)*math.sin(l), R*math.sin(p))


def dot(a,b): return sum(x*y for x,y in zip(a,b))
def sub(a,b): return tuple(x-y for x,y in zip(a,b))
def norm(a): return math.sqrt(dot(a,a))


def bounds(segment):
    a,b = xyz(segment.start), xyz(segment.end)
    chord = norm(sub(b,a))
    if chord >= 2*R*(1-1e-12):
        raise ValueError('ambiguous antipodal segment')
    # Stable sagitta formula, with numerical padding.
    h = chord*chord/(4*(R+math.sqrt(max(0,R*R-chord*chord/4)))) + 1e-6
    return tuple((min(x,y)-h,max(x,y)+h) for x,y in zip(a,b))


class SegmentSpatialIndex:
    def __init__(self, segments=(), *, cell_size_m=50, max_cell_entries=1000000,
                 max_query_cells=100000, max_segments=100000):
        self.cell_size_m = positive(cell_size_m,'cell size')
        self.max_query_cells = limit(max_query_cells,'query cells')
        limit(max_cell_entries,'cell entries'); limit(max_segments,'segments')
        self._cells = HashMap(); self._segments = []
        entries = 0
        for s in getattr(segments,'segments',segments):
            if len(self._segments) >= max_segments:
                raise ValueError('segment limit exceeded')
            ranges,count = self._ranges(bounds(s),0,max_cell_entries-entries)
            i = len(self._segments); self._segments.append(s); entries += count
            for key in self._keys(ranges):
                try: bucket = self._cells.get(key)
                except KeyError:
                    bucket = []; self._cells.put(key,bucket)
                bucket.append(i)
        self.cell_entries = entries

    def _ranges(self, box, radius, cap):
        ranges=[]; count=1
        for lo,hi in box:
            a,b=(lo-radius)/self.cell_size_m,(hi+radius)/self.cell_size_m
            if not math.isfinite(a) or not math.isfinite(b):
                raise ValueError('cell range limit exceeded')
            a,b=math.floor(a),math.floor(b)
            count *= b-a+1
            if count > cap: raise ValueError('cell range limit exceeded')
            ranges.append(range(a,b+1))
        return ranges,count

    @staticmethod
    def _keys(ranges):
        for x in ranges[0]:
            for y in ranges[1]:
                for z in ranges[2]:
                    yield f'{x}:{y}:{z}'

    def query(self, segment, radius_m=25):
        radius=positive(radius_m,'radius',zero=True)
        ranges,_=self._ranges(bounds(segment),radius,self.max_query_cells)
        seen=HashMap(); ids=[]
        for key in self._keys(ranges):
            try: bucket=self._cells.get(key)
            except KeyError: continue
            for i in bucket:
                if not seen.contains(i):
                    seen.put(i,True); ids.append(i)
        return tuple(self._segments[i] for i in sorted(ids))

    def __len__(self): return len(self._segments)
