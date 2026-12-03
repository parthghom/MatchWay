# Route-specific caching layer on top of the generic LRUCache (engine/lru_cache.py).
#   * build_route_key() turns the route-affecting parameters (origin, destination,
#     ordered waypoints, travel mode, alternatives, steps, overview, language) into
#     one deterministic string, which is what our custom HashMap needs as a key.
#     Coordinates are rounded to a configurable number of decimals (default 6) and
#     written in a fixed format; direction and waypoint order are kept, so A->B and
#     B->A differ. Only a fixed set of options is accepted, so API keys, tokens or
#     auth headers can never reach a key.
#   * RouteCache stores (expiry time, deep copy of the value) in an LRUCache. Expiry
#     uses an injectable monotonic clock; an expired entry counts as a miss and is
#     removed. Values are deep-copied on the way in and out, so callers cannot
#     change cached data through a shared reference. One RLock covers every
#     check-then-act sequence, so expiry and cache updates are atomic together.
#   * Options left as None mean "parameter omitted from the request" and get their own
#     key marker ('-'), so omitted differs from an explicit value (e.g. alternatives
#     omitted vs alternatives=false). The endpoint name is part of the key, so
#     /directions and /directions/basic can never share an entry.
#   * get_or_fetch() is single-flight: the first caller for a key fetches while
#     later callers for the SAME key wait on a per-key event; other keys are never
#     blocked (the global lock is only held for bookkeeping, never during a fetch).
#     Only values the caller's `is_cacheable` accepts are stored; errors are not.
# Nothing here calls Ola Maps; this module only caches what a caller gives it.
import copy
import math
import re
import threading
import time

from app.engine.hash_map import HashMap
from app.engine.lru_cache import LRUCache

DEFAULT_MAX_ENTRIES = 512
DEFAULT_TTL_SECONDS = 300.0
DEFAULT_PRECISION = 6
MAX_PRECISION = 8
MAX_WAYPOINTS = 25
DEFAULT_MODES = ("driving", "walking", "bike")
OVERVIEW_VALUES = ("full", "simplified", "false")
_KEY_VERSION = "route:v2"
DEFAULT_ENDPOINT = "directions"
ENDPOINTS = ("directions", "directions/basic")
_LANGUAGE = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?$")
_MODE = re.compile(r"^[a-z][a-z_]{0,19}$")
_SECRET_WORDS = ("key", "token", "auth", "secret", "password", "credential", "bearer", "cookie")


def _check_precision(precision):
    if isinstance(precision, bool) or not isinstance(precision, int) \
            or not 0 <= precision <= MAX_PRECISION:
        raise ValueError(f"precision must be an integer in [0, {MAX_PRECISION}], got {precision!r}")


def _coord_text(point, name, precision):
    """'lat,lon' with fixed decimals. Rejects non-pairs, bools, strings, NaN, out of range."""
    if not isinstance(point, (tuple, list)) or len(point) != 2:
        raise ValueError(f"{name} must be a (lat, lon) pair")
    parts = []
    for value, label, limit in ((point[0], "latitude", 90.0), (point[1], "longitude", 180.0)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(value) or abs(value) > limit:
            raise ValueError(f"{name} {label} is invalid: {value!r}")
        rounded = round(float(value), precision) + 0.0      # + 0.0 turns -0.0 into 0.0
        text = f"{rounded:.{precision}f}"
        if float(text) == 0.0:
            text = text.lstrip("-")          # never "-0.000000"
        parts.append(text)
    return f"{parts[0]},{parts[1]}"


def build_route_key(origin, destination, waypoints=(), *, endpoint=DEFAULT_ENDPOINT, mode=None,
                    alternatives=None, steps=None, overview=None, language=None,
                    precision=DEFAULT_PRECISION, allowed_modes=DEFAULT_MODES, **unsupported):
    """Deterministic cache key for one route request. Raises ValueError/TypeError."""
    if unsupported:
        names = ", ".join(sorted(map(str, unsupported)))
        if any(w in str(n).casefold() for n in unsupported for w in _SECRET_WORDS):
            raise ValueError(f"credentials must never be part of a cache key: {names}")
        raise ValueError(f"unsupported route option(s): {names}")
    _check_precision(precision)
    if endpoint not in ENDPOINTS:
        raise ValueError(f"unsupported endpoint: {endpoint!r}")
    # None = parameter not sent at all; it is NOT the same as any explicit value.
    if mode is not None and (not isinstance(mode, str) or not _MODE.match(mode)
                             or mode not in allowed_modes):
        raise ValueError(f"unsupported travel mode: {mode!r}")
    for name, value in (("alternatives", alternatives), ("steps", steps)):
        if value is not None and not isinstance(value, bool):
            raise ValueError(f"{name} must be a bool or None, got {value!r}")
    if overview is not None and overview not in OVERVIEW_VALUES:
        raise ValueError(f"overview must be None or one of {OVERVIEW_VALUES}, got {overview!r}")
    if language is not None and (not isinstance(language, str) or not _LANGUAGE.match(language)):
        raise ValueError(f"invalid language code: {language!r}")
    if isinstance(waypoints, (str, bytes)) or not isinstance(waypoints, (list, tuple)):
        raise ValueError("waypoints must be a list or tuple of (lat, lon) pairs")
    if len(waypoints) > MAX_WAYPOINTS:
        raise ValueError(f"at most {MAX_WAYPOINTS} waypoints are supported")
    via = ";".join(_coord_text(p, f"waypoint {i}", precision) for i, p in enumerate(waypoints))
    return "|".join((
        _KEY_VERSION,
        f"ep={endpoint}",
        f"o={_coord_text(origin, 'origin', precision)}",
        f"d={_coord_text(destination, 'destination', precision)}",
        f"w={via}",
        f"m={mode if mode is not None else '-'}",
        f"alt={'-' if alternatives is None else int(alternatives)}",
        f"steps={'-' if steps is None else int(steps)}",
        f"ov={overview if overview is not None else '-'}",
        f"lang={language.casefold() if language else '-'}",
    ))


class _Flight:
    """One in-progress fetch; waiters block on `event`, `value` is set on success."""

    def __init__(self):
        self.event = threading.Event()
        self.value = None
        self.invalidated = False


class RouteCache:
    def __init__(self, max_entries=DEFAULT_MAX_ENTRIES, ttl_seconds=DEFAULT_TTL_SECONDS,
                 precision=DEFAULT_PRECISION, clock=time.monotonic, allowed_modes=DEFAULT_MODES, wait_timeout=30.0):
        self._check_ttl(wait_timeout)
        self._wait_timeout = float(wait_timeout)
        self._check_ttl(ttl_seconds)
        _check_precision(precision)
        if not callable(clock):
            raise TypeError("clock must be a callable returning seconds")
        modes = tuple(allowed_modes)
        if not modes or any(not isinstance(m, str) or not _MODE.match(m) for m in modes):
            raise ValueError("allowed_modes must be a non-empty collection of mode names")
        self._lru = LRUCache(max_entries)      # raises ValueError for a bad capacity
        self._ttl = float(ttl_seconds)
        self._precision = precision
        self._clock = clock
        self._modes = modes
        self._lock = threading.RLock()
        self._hits = self._misses = self._expirations = 0
        self._inflight = HashMap()             # key -> _Flight (our HashMap, guarded by _lock)

    @staticmethod
    def _check_ttl(ttl):
        if isinstance(ttl, bool) or not isinstance(ttl, (int, float)) \
                or not math.isfinite(ttl) or ttl <= 0:
            raise ValueError(f"ttl_seconds must be a finite number > 0, got {ttl!r}")

    @property
    def max_entries(self):
        return self._lru.capacity

    @property
    def ttl_seconds(self):
        return self._ttl

    def make_key(self, origin, destination, waypoints=(), **options):
        """Key using this cache's precision and allowed modes (see build_route_key)."""
        return build_route_key(origin, destination, waypoints, precision=self._precision,
                               allowed_modes=self._modes, **options)

    def get(self, key):
        """Returns a private copy of the cached value, or None on a miss or expiry."""
        if not isinstance(key, str):
            return None
        with self._lock:
            entry = self._lru.get(key)
            if entry is None:
                self._misses += 1
                return None
            expires_at, value = entry
            if self._clock() >= expires_at:
                self._lru.remove(key)
                self._expirations += 1
                self._misses += 1
                return None
            self._hits += 1
            return copy.deepcopy(value)

    def put(self, key, value, ttl_seconds=None):
        """Stores a private copy of `value`; ttl_seconds overrides the default TTL."""
        if not isinstance(key, str) or not key:
            raise TypeError("cache key must be a non-empty string")
        if value is None:
            raise ValueError("None cannot be cached (it is the miss marker)")
        ttl = self._ttl if ttl_seconds is None else ttl_seconds
        self._check_ttl(ttl)
        try:
            stored = copy.deepcopy(value)
        except Exception as exc:
            raise TypeError(f"value cannot be copied for caching: {exc}") from exc
        with self._lock:
            self._lru.put(key, (self._clock() + float(ttl), stored))

    def _peek(self, key):
        """Fresh stored value (no copy) or None. Removes an expired entry and counts the
        expiration, but does not count a hit or a miss. Caller must hold self._lock."""
        entry = self._lru.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if self._clock() >= expires_at:
            self._lru.remove(key)
            self._expirations += 1
            return None
        return value

    def get_or_fetch(self, key, fetch, is_cacheable=None):
        """Single-flight read-through. Returns (value, from_cache).

        The cache check and the in-flight registration happen under ONE lock hold, so
        a value stored by a finishing fetch can never be missed (no duplicate request).
        fetch() always runs with NO lock held, so other keys are never blocked. Callers
        asking for the same key meanwhile wait for the leader. The value is stored only
        if fetch() returned normally and is_cacheable(value) is true; a fetch exception
        is re-raised to the leader only and never cached. Waiters are always released
        (the leader's `finally` runs even for BaseException); if the leader failed or
        produced an uncacheable value they fetch for themselves, one at a time.
        Stats: each call counts exactly one hit (served from cache or from a leader's
        result) or one miss (this call ran fetch()). Returns a private copy.
        """
        if not isinstance(key, str) or not key:
            raise TypeError("cache key must be a non-empty string")
        while True:
            with self._lock:
                value = self._peek(key)
                if value is not None:
                    self._hits += 1
                    return copy.deepcopy(value), True
                try:
                    flight = self._inflight.get(key)
                    leader = False
                except KeyError:
                    flight = _Flight()
                    self._inflight.put(key, flight)
                    leader = True
                    self._misses += 1
            if not leader:
                if not flight.event.wait(self._wait_timeout):
                    raise TimeoutError("Route cache fetch wait timed out")
                with self._lock:
                    if flight.value is not None and not flight.invalidated:
                        self._hits += 1
                        return copy.deepcopy(flight.value), True
                continue                       # leader failed: loop (cache check again)
            try:
                value = fetch()                # no lock held
                if value is not None and (is_cacheable is None or is_cacheable(value)):
                    try:
                        stored = copy.deepcopy(value)
                        with self._lock:
                            if not flight.invalidated:
                                self._lru.put(key, (self._clock() + self._ttl, stored))
                                flight.value = copy.deepcopy(stored)
                    except Exception:
                        pass                   # could not be copied/stored: return it uncached
                return value, False
            finally:
                with self._lock:
                    try:
                        self._inflight.remove(key)
                    except KeyError:
                        pass
                flight.event.set()

    def invalidate(self, key):
        """Removes one entry. Returns True if it was present."""
        if not isinstance(key, str):
            return False
        with self._lock:
            if self._inflight.contains(key):
                self._inflight.get(key).invalidated = True
            return self._lru.remove(key)

    def clear(self):
        with self._lock:
            for key in self._inflight.keys():
                self._inflight.get(key).invalidated = True
            self._lru.clear()

    def size(self):
        """Entries currently stored, including expired ones not yet accessed."""
        with self._lock:
            return self._lru.size()

    def stats(self):
        with self._lock:
            return {"hits": self._hits, "misses": self._misses,
                    "expirations": self._expirations, "size": self._lru.size(),
                    "inflight": self._inflight.size()}


# One bounded cache shared by every Ola directions caller (ola_maps and ola_places),
# so the same request made through either path is served by one entry.
_shared_route_cache = RouteCache()


def get_shared_route_cache():
    return _shared_route_cache


def _number_ok(v):
    return not isinstance(v, bool) and isinstance(v, (int, float)) \
        and math.isfinite(v) and v >= 0


def route_response_cacheable(data):
    """True only for a successful, structurally valid Ola directions response.

    Requires status SUCCESS and a non-empty `routes` list in which EVERY route is a
    dict with a non-empty `legs` list, EVERY leg is a dict with finite non-negative
    numeric `distance` and `duration`, and EVERY route has a non-empty
    `overview_polyline` (a string or {points: string}) that decodes to at least two
    points. Anything else is simply not cached (the caller still gets its response
    and its parser's normal behaviour). So a distance-only caller can never store a
    response whose polyline would later break the map service.
    """
    # Imported here, not at module level: ola_places imports this module.
    from app.services.ola_places import decode_polyline
    try:
        if not isinstance(data, dict) or data.get("status") != "SUCCESS":
            return False
        routes = data.get("routes")
        if not isinstance(routes, list) or not routes:
            return False
        for route in routes:
            if not isinstance(route, dict):
                return False
            legs = route.get("legs")
            if not isinstance(legs, list) or not legs:
                return False
            for leg in legs:
                if not isinstance(leg, dict) or not _number_ok(leg.get("distance")) \
                        or not _number_ok(leg.get("duration")):
                    return False
            poly = route.get("overview_polyline")
            if isinstance(poly, dict):
                poly = poly.get("points")
            if not isinstance(poly, str) or not poly or len(decode_polyline(poly)) < 2:
                return False
        return True
    except Exception:
        return False


def cached_directions(o_lat, o_lon, d_lat, d_lon, fetch, validate, cache=None):
    """Read-through for one plain origin->destination directions request.

    The caller must already have checked credentials. `fetch()` does the HTTP call;
    `validate(response)` is the caller's own parser (it raises on a bad response, so
    nothing invalid is stored). Returns the response. If the key cannot be built
    (e.g. odd coordinate types) the cache is bypassed and behaviour is unchanged.
    """
    cache = cache if cache is not None else _shared_route_cache
    try:
        key = cache.make_key((o_lat, o_lon), (d_lat, d_lon), endpoint="directions")
    except (ValueError, TypeError):
        return fetch()

    def checked():
        response = fetch()
        validate(response)                  # raises -> not cached, error propagates
        return response

    response, _ = cache.get_or_fetch(key, checked, route_response_cacheable)
    return response
