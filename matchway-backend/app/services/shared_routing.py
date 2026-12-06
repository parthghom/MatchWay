"""Road-backed group planning. All passengers board at the first rider's pickup.
Only verified Ola geometry is used; no straight-line routing fallback.
"""
from dataclasses import dataclass
from itertools import permutations
import math
import logging

log = logging.getLogger("uvicorn.error")
import urllib.parse
from app.engine.kd_tree import haversine_m
from app.services.ola_places import BASE, _api_key, _http_post
from app.services.route_cache import get_shared_route_cache, route_response_cacheable
from app.services.route_geometry import extract_route_geometry
from app.services.road_quality import assess_route, compare_routes
from app.services.road_overlap import calculate_overlap, OverlapConfig
from app.services.route_segments import build_route_segments


@dataclass(frozen=True)
class PlanningConfig:
    overlap: OverlapConfig = OverlapConfig()
    detour_ratio: float = .20
    extra_seconds: float = 600
    snap_m: float = 50
    max_orders: int = 24
    pickup_radius_m: float = 50

    def __post_init__(self):
        for v in (self.detour_ratio, self.extra_seconds, self.snap_m, self.pickup_radius_m):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
                raise ValueError('invalid planning tolerance')
        if type(self.max_orders) is not int or not 1 <= self.max_orders <= 24:
            raise ValueError('invalid order limit')


@dataclass(frozen=True)
class RoadOption:
    geometry: object
    quality: object


@dataclass(frozen=True)
class PassengerRoute:
    rider_id: str
    pickup: tuple
    drop: tuple
    solo: object
    name: str = 'Drop'


@dataclass(frozen=True)
class SharedPlan:
    order: tuple
    geometry: object
    quality: object
    overlap_percent: float
    detours: tuple

    def to_dict(self):
        return {'drop_order': [list(g) for g in self.order], 'geometry': self.geometry.to_dict(),
                'quality_score': self.quality.score, 'overlap_percent': self.overlap_percent,
                'detours': [dict(rider_id=r, distance_m=d, duration_s=t) for r,d,t in self.detours]}


class OlaRoadProvider:
    def __init__(self, http_post=None, cache=None, snap_m=50):
        self.http_post = http_post or _http_post
        self.cache = cache if cache is not None else get_shared_route_cache()
        self.snap_m = snap_m

    def __call__(self, origin, stops):
        if not 1 <= len(stops) <= 4:
            raise ValueError('invalid stop count')
        key = _api_key()
        cache_key = self.cache.make_key(origin, stops[-1], waypoints=tuple(stops[:-1]), alternatives=True)
        coord = lambda p: f'{p[0]},{p[1]}'
        params = {'origin': coord(origin), 'destination': coord(stops[-1]), 'alternatives': 'true', 'api_key': key}
        if len(stops)>1:
            params['waypoints'] = '|'.join(map(coord, stops[:-1]))
        url = BASE + '/routing/v1/directions?' + urllib.parse.urlencode(params)
        def fetch():
            try:
                return self.http_post(url, {'X-Request-Id': 'matchway-shared'})
            except Exception:
                raise RuntimeError('Road routing unavailable') from None
        data, _ = self.cache.get_or_fetch(cache_key, fetch, route_response_cacheable)
        if not route_response_cacheable(data):
            raise ValueError('invalid directions response')
        options = []
        for i, raw in enumerate(data['routes'][:3]):
            try:
                g = extract_route_geometry({'status':'SUCCESS','routes':[raw]}, expected_legs=len(stops))
                targets = (origin,) + tuple(stops)
                if any(haversine_m(*leg.points[0], *targets[j]) > self.snap_m or
                       haversine_m(*leg.points[-1], *targets[j+1]) > self.snap_m for j,leg in enumerate(g.legs)):
                    log.info("matching route rejected: endpoint snap exceeds %.1fm", self.snap_m)
                    continue
                options.append(RoadOption(g, assess_route(raw, geometry_points=g.points, route_index=i)))
            except (ValueError, TypeError, KeyError) as exc:
                log.info("matching geometry rejected: %s", type(exc).__name__)
                continue
        if not options:
            raise ValueError('no verified road route')
        return options


class SharedPlanner:
    def __init__(self, provider, config=None):
        self.provider = provider
        self.config = config or PlanningConfig()
        if isinstance(provider, OlaRoadProvider):
            provider.snap_m = self.config.snap_m

    def passenger(self, rider_id, pickup, drop, name='Drop'):
        options = self.provider(pickup, (drop,))
        # Detour baseline is the fastest verified solo option, not a deliberately longer scenic route.
        solo = min(options, key=lambda o:(o.geometry.duration_s,o.geometry.distance_m)).geometry
        build_route_segments(solo)
        return PassengerRoute(rider_id, pickup, drop, solo, name)

    def plan(self, passengers):
        passengers = tuple(passengers)
        if not 1 <= len(passengers) <= 4 or len({p.rider_id for p in passengers}) != len(passengers):
            raise ValueError('invalid passenger group')
        cfg = self.config
        overlap = 100.
        for i,p in enumerate(passengers):
            for q in passengers[:i]:
                gap = haversine_m(*p.pickup,*q.pickup)
                if gap>cfg.pickup_radius_m:
                    log.info("matching pickup rejected: %.1fm", gap)
                    return None
                result = calculate_overlap(p.solo,q.solo,cfg.overlap)
                log.info("matching overlap: %.2f%% threshold=%.2f%%", result.overlap_percent, cfg.overlap.threshold_percent)
                if not result.meets_threshold:
                    return None
                overlap = min(overlap,result.overlap_percent)
        candidates = []
        # Identical drop coordinates share one stop; all IDs at that stop are retained.
        groups = []
        for p in passengers:
            for group in groups:
                if group[0].drop == p.drop:
                    group.append(p); break
            else:
                groups.append([p])
        if math.factorial(len(groups)) > cfg.max_orders:
            return None
        for order in permutations(groups):
            stops = tuple(g[0].drop for g in order)
            try:
                options = self.provider(passengers[0].pickup, stops)
            except (ValueError, RuntimeError, OSError) as exc:
                log.info("matching stop order unavailable: %s", type(exc).__name__)
                continue
            for option in options:
                g = option.geometry
                if len(g.legs)!=len(order):
                    log.info("matching stop order rejected: leg count mismatch")
                    continue
                d=t=0.; detours=[]; valid=True
                for leg, group in zip(g.legs,order):
                    d+=leg.distance_m; t+=leg.duration_s
                    for p in group:
                        if d > p.solo.distance_m*(1+cfg.detour_ratio)+1e-6 or t > p.solo.duration_s*(1+cfg.detour_ratio)+1e-6 or t-p.solo.duration_s>cfg.extra_seconds:
                            log.info("matching detour rejected: distance=%.1fm baseline=%.1fm duration=%.1fs baseline=%.1fs", d,p.solo.distance_m,t,p.solo.duration_s)
                            valid=False
                        detours.append((p.rider_id,d,t))
                if valid:
                    candidates.append(SharedPlan(tuple(tuple(p.rider_id for p in group) for group in order),g,option.quality,overlap,tuple(detours)))
        if not candidates:
            log.info("matching rejected: no feasible stop order")
            return None
        comparison=compare_routes([p.quality for p in candidates])
        if comparison.selected_position is not None:
            return candidates[comparison.selected_position]
        # All candidates already passed individual detour limits. If the quality
        # comparison's stricter relative limits have no common solution, use fastest.
        return min(candidates,key=lambda p:(p.geometry.duration_s,p.geometry.distance_m,p.order))
