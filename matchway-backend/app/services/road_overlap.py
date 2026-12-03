"""Direction-aware geometric overlap, not road-ID or live matching.

Clip paired chord intervals to distance and direction tolerances, then allocate
unused intervals on both routes. Each travelled metre is credited at most once.
Greedy allocation is conservative, not a globally optimal alignment for loops.
"""
from dataclasses import dataclass
import math
from app.engine.segment_spatial_index import SegmentSpatialIndex, xyz, sub, dot, norm, positive, limit
from app.services.route_segments import build_route_segments, RouteSegments

@dataclass(frozen=True)
class OverlapConfig:
    distance_m: float = 8.0
    angle_deg: float = 25.0
    threshold_percent: float = 70.0
    cell_size_m: float = 50.0
    max_candidate_pairs: int = 1000000
    max_interval_operations: int = 2000000
    def __post_init__(self):
        positive(self.distance_m,'distance'); positive(self.cell_size_m,'cell size')
        if positive(self.angle_deg,'angle',True) >= 90: raise ValueError('angle must be below 90')
        if positive(self.threshold_percent,'threshold',True)>100: raise ValueError('threshold above 100')
        limit(self.max_candidate_pairs,'candidate pairs'); limit(self.max_interval_operations,'interval operations')

@dataclass(frozen=True)
class OverlapResult:
    route_a_length_m: float
    route_b_length_m: float
    shared_distance_m: float
    overlap_percent: float
    meets_threshold: bool
    candidate_pairs: int
    threshold_percent: float


def _clip(lo,hi,offset,slope,lower,upper):
    if abs(slope)<1e-15:
        return (lo,hi) if lower<=offset<=upper else None
    a,b=(lower-offset)/slope,(upper-offset)/slope
    lo,hi=max(lo,min(a,b)),min(hi,max(a,b))
    return (lo,hi) if hi>lo else None


def _pair(a,b,cfg):
    p,q=xyz(a.start),xyz(b.start)
    u,v=sub(xyz(a.end),p),sub(xyz(b.end),q)
    la,lb=norm(u),norm(v)
    if min(la,lb)<1e-8: return None
    cosine=dot(u,v)/(la*lb)
    if cosine<=0 or cosine+1e-12<math.cos(math.radians(cfg.angle_deg)): return None
    w=sub(p,q); offset=dot(w,v)/(lb*lb); slope=dot(u,v)/(lb*lb)
    interval=_clip(0,1,offset,slope,0,1)
    if interval is None: return None
    # Squared perpendicular distance to B's infinite chord is quadratic in t.
    r=tuple(x-offset*y for x,y in zip(w,v)); d=tuple(x-slope*y for x,y in zip(u,v))
    aa=dot(d,d); bb=2*dot(r,d); cc=dot(r,r)-cfg.distance_m**2
    lo,hi=interval
    if aa<1e-20:
        if cc>0: return None
    else:
        disc=bb*bb-4*aa*cc
        if disc<=0: return None
        root=math.sqrt(disc); lo=max(lo,(-bb-root)/(2*aa)); hi=min(hi,(-bb+root)/(2*aa))
    if hi<=lo: return None
    return lo,hi,offset,slope


def _subtract(intervals,lo,hi):
    out=[]
    for a,b in intervals:
        if b<=lo or a>=hi: out.append((a,b))
        else:
            if a<lo: out.append((a,lo))
            if b>hi: out.append((hi,b))
    return out


def _allocate(a,b,cfg):
    index=SegmentSpatialIndex(b,cell_size_m=cfg.cell_size_m)
    free=[[(0.,1.)] for _ in b.segments]; shared=0.; pairs=0; operations=0
    for s in a.segments:
        available=[(0.,1.)]
        for t in index.query(s,cfg.distance_m):
            pairs+=1
            if pairs>cfg.max_candidate_pairs: raise ValueError('candidate pair limit exceeded')
            if not available or not free[t.index]: continue
            match=_pair(s,t,cfg)
            if match is None: continue
            lo,hi,offset,slope=match
            # Both sides must be unused; map B's available fractions back onto A.
            for x,y in tuple(available):
                for z,w in tuple(free[t.index]):
                    operations+=1
                    if operations>cfg.max_interval_operations: raise ValueError('interval operation limit exceeded')
                    l=max(lo,x,(z-offset)/slope); h=min(hi,y,(w-offset)/slope)
                    if h<=l: continue
                    bl=max(0.,offset+slope*l); bh=min(1.,offset+slope*h)
                    shared+=min((h-l)*s.length_m,(bh-bl)*t.length_m)
                    available=_subtract(available,l,h); free[t.index]=_subtract(free[t.index],bl,bh)
    return shared,pairs


def calculate_overlap(route_a,route_b,config=None):
    cfg=config if config is not None else OverlapConfig()
    # Rebuild even supplied RouteSegments from their vertices: bounded chords,
    # canonical indices and no reliance on externally supplied segment metadata.
    a=build_route_segments(route_a.vertices if isinstance(route_a,RouteSegments) else route_a)
    b=build_route_segments(route_b.vertices if isinstance(route_b,RouteSegments) else route_b)
    ab,n=_allocate(a,b,cfg); ba,m=_allocate(b,a,cfg)
    denominator=min(a.total_length_m,b.total_length_m)
    shared=max(0.,min(ab,ba,denominator)); percent=100*shared/denominator
    if abs(percent-100)<1e-8: percent=100.; shared=denominator
    return OverlapResult(a.total_length_m,b.total_length_m,shared,percent,percent+1e-9>=cfg.threshold_percent,n+m,cfg.threshold_percent)
