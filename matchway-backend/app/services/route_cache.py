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
# Nothing here calls Ola Maps; this module only caches what a caller gives it.
import copy
import math
import re
import threading
import time

from app.engine.lru_cache import LRUCache

DEFAULT_MAX_ENTRIES = 512
DEFAULT_TTL_SECONDS = 300.0
DEFAULT_PRECISION = 6
MAX_PRECISION = 8
MAX_WAYPOINTS = 25
DEFAULT_MODES = ("driving", "walking", "bike")
OVERVIEW_VALUES = ("full", "simplified", "false")
_KEY_VERSION = "route:v1"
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


def build_route_key(origin, destination, waypoints=(), *, mode="driving", alternatives=False,
                    steps=True, overview="full", language=None,
                    precision=DEFAULT_PRECISION, allowed_modes=DEFAULT_MODES, **unsupported):
    """Deterministic cache key for one route request. Raises ValueError/TypeError."""
    if unsupported:
        names = ", ".join(sorted(map(str, unsupported)))
        if any(w in str(n).casefold() for n in unsupported for w in _SECRET_WORDS):
            raise ValueError(f"credentials must never be part of a cache key: {names}")
        raise ValueError(f"unsupported route option(s): {names}")
    _check_precision(precision)
    if not isinstance(mode, str) or not _MODE.match(mode) or mode not in allowed_modes:
        raise ValueError(f"unsupported travel mode: {mode!r}")
    for name, value in (("alternatives", alternatives), ("steps", steps)):
        if not isinstance(value, bool):
            raise ValueError(f"{name} must be a bool, got {value!r}")
    if overview not in OVERVIEW_VALUES:
        raise ValueError(f"overview must be one of {OVERVIEW_VALUES}, got {overview!r}")
    if language is not None and (not isinstance(language, str) or not _LANGUAGE.match(language)):
        raise ValueError(f"invalid language code: {language!r}")
    if isinstance(waypoints, (str, bytes)) or not isinstance(waypoints, (list, tuple)):
        raise ValueError("waypoints must be a list or tuple of (lat, lon) pairs")
    if len(waypoints) > MAX_WAYPOINTS:
        raise ValueError(f"at most {MAX_WAYPOINTS} waypoints are supported")
    via = ";".join(_coord_text(p, f"waypoint {i}", precision) for i, p in enumerate(waypoints))
    return "|".join((
        _KEY_VERSION,
        f"o={_coord_text(origin, 'origin', precision)}",
        f"d={_coord_text(destination, 'destination', precision)}",
        f"w={via}",
        f"m={mode}",
        f"alt={int(alternatives)}",
        f"steps={int(steps)}",
        f"ov={overview}",
        f"lang={language.casefold() if language else '-'}",
    ))


class RouteCache:
    def __init__(self, max_entries=DEFAULT_MAX_ENTRIES, ttl_seconds=DEFAULT_TTL_SECONDS,
                 precision=DEFAULT_PRECISION, clock=time.monotonic, allowed_modes=DEFAULT_MODES):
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

    def invalidate(self, key):
        """Removes one entry. Returns True if it was present."""
        if not isinstance(key, str):
            return False
        with self._lock:
            return self._lru.remove(key)

    def clear(self):
        with self._lock:
            self._lru.clear()

    def size(self):
        """Entries currently stored, including expired ones not yet accessed."""
        with self._lock:
            return self._lru.size()

    def stats(self):
        with self._lock:
            return {"hits": self._hits, "misses": self._misses,
                    "expirations": self._expirations, "size": self._lru.size()}
