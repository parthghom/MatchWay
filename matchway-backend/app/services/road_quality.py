# Estimates how "main-road-like" an Ola Directions route is and compares routes.
# Ola sends NO road class, road width or traffic field (Phase 1.2 fixtures), so
# every category here is a HEURISTIC ESTIMATE read from the turn-by-turn text:
#   1. a road name is taken only from anchored phrases ("onto X", "to stay on X",
#      "continue on X", "head north on X"); a step's name applies to that step's
#      own distance (checked against the saved fixtures);
#   2. the name is split into whole words (never substrings) and matched against
#      small word lists: NH/SH/MDR numbers, highway or main-road words, lane or
#      alley words, housing-society words. Weights are below 1 and never proof;
#   3. several cues are merged (noisy-or); cues that disagree across classes
#      make the step "unknown" instead of guessing;
#   4. unknown steps score a neutral value, so missing data never lowers a route;
#      distance with no usable steps (a leg without steps, or in step-count mode a
#      malformed step) counts as unknown too, so it lowers evidence coverage;
#   5. the route score is the distance-weighted mean of the step scores, minus a
#      small capped penalty for many turns per km (turns come from Ola's
#      `maneuver` values; U-turns are ignored: they follow divided roads). A route
#      with no classified step at all keeps the neutral score and gets no penalty.
# compare_routes() then prefers a better-quality route only while it stays inside
# hard detour limits (distance and duration, against the best alternative), and
# only if the preferred route itself has enough classification evidence.
# Nothing here calls Ola, and no road class or traffic data is invented.
import math
import re
from dataclasses import asdict, dataclass, field, replace

from app.engine.kd_tree import haversine_m

HIGHWAY = "highway"
MAIN_ROAD = "main_road"
SECONDARY = "secondary_road"
LOCAL_ROAD = "local_road"
ALLEY = "alley"
UNKNOWN = "unknown"
CATEGORIES = (HIGHWAY, MAIN_ROAD, SECONDARY, LOCAL_ROAD, ALLEY, UNKNOWN)

SRC_REF = "road_ref_in_text"       # NH60, SH 10, MDR 5, "National Highway 48"
SRC_NAME = "road_name_keyword"     # lane, society, main road, flyover, ...
SRC_SPEED = "step_speed"           # weak: fast steps only; slow steps say nothing

# What a reader may rely on. Everything under "heuristic_estimate" is a guess.
PROVENANCE = {
    "ola_supplied": ["distance_m", "duration_s", "maneuver", "instruction_text"],
    "derived_from_ola_values": ["turns_per_km", "step_speed", "category_share"],
    "heuristic_estimate": ["category", "confidence", "evidence_coverage", "score",
                           "road_ref (read from text)"],
    "not_available_from_ola": ["road_class", "road_width", "traffic", "speed_limit"],
    "structured_road_metadata": False,
}


class RoadQualityError(ValueError):
    """The response cannot be assessed at all. `code`: invalid_response,
    bad_status, missing_routes."""

    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code


# --------------------------------------------------------------- configuration
def _check_number(name, value, low=0.0, high=math.inf, allow_none=False):
    if value is None and allow_none:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not low <= value <= high:      # also rejects NaN
        raise ValueError(f"{name} must be a number in [{low}, {high}], got {value!r}")


@dataclass(frozen=True)
class RoadQualityConfig:
    # Score (0-100) of each known category. Unknown uses neutral_score.
    category_scores: dict = field(default_factory=lambda: {
        HIGHWAY: 95.0, MAIN_ROAD: 80.0, SECONDARY: 62.0, LOCAL_ROAD: 40.0, ALLEY: 15.0})
    neutral_score: float = 50.0
    min_classify_confidence: float = 0.30   # weaker evidence stays "unknown"
    ambiguity_margin: float = 0.15          # classes closer than this: "unknown"
    max_evidence_weight: float = 0.95       # heuristics are never certain
    # Step distances are trusted only if they add up to Ola's leg distance.
    step_distance_tolerance_ratio: float = 0.05
    step_distance_tolerance_m: float = 25.0
    # Turn density: no penalty up to turn_free_per_km, full penalty at turn_full_per_km.
    turn_free_per_km: float = 3.0
    turn_full_per_km: float = 8.0
    max_turn_penalty: float = 10.0
    min_turn_distance_m: float = 1000.0
    min_maneuver_coverage: float = 0.8
    # Weak speed cue: only FAST steps count (slow can be traffic or lights).
    fast_speed_kmh: float = 50.0
    speed_min_step_m: float = 400.0
    speed_evidence_weight: float = 0.2

    def __post_init__(self):
        scores = self.category_scores
        if not isinstance(scores, dict) or set(scores) != {HIGHWAY, MAIN_ROAD, SECONDARY,
                                                           LOCAL_ROAD, ALLEY}:
            raise ValueError("category_scores must hold exactly the five known categories")
        for name, value in scores.items():
            _check_number(f"category_scores[{name}]", value, 0, 100)
        _check_number("neutral_score", self.neutral_score, 0, 100)
        for name in ("min_classify_confidence", "ambiguity_margin", "max_evidence_weight",
                     "min_maneuver_coverage", "speed_evidence_weight"):
            _check_number(name, getattr(self, name), 0, 1)
        for name in ("step_distance_tolerance_ratio", "step_distance_tolerance_m",
                     "turn_free_per_km", "max_turn_penalty", "min_turn_distance_m",
                     "fast_speed_kmh", "speed_min_step_m"):
            _check_number(name, getattr(self, name))
        _check_number("turn_full_per_km", self.turn_full_per_km, 0)
        if self.turn_full_per_km <= self.turn_free_per_km:
            raise ValueError("turn_full_per_km must be above turn_free_per_km")
        _check_number("max_turn_penalty", self.max_turn_penalty, 0, 100)


@dataclass(frozen=True)
class ComparisonConfig:
    """Hard detour limits plus how much better a route must be to be preferred.

    Limits are measured against the best alternative (shortest distance, quickest
    time). A limit set to None is off. When both a ratio and an absolute limit are
    set, the stricter one applies.
    """
    max_extra_distance_ratio: float = 0.15
    max_extra_distance_m: float = 1500.0
    max_extra_duration_ratio: float = 0.15
    max_extra_duration_s: float = 300.0
    min_quality_gain: float = 5.0             # score points over the baseline route
    quality_gain_per_extra_minute: float = 1.0  # extra gain needed per minute slower
    min_evidence_strength: float = 0.2        # coverage x confidence of the preferred route

    def __post_init__(self):
        for name in ("max_extra_distance_ratio", "max_extra_distance_m",
                     "max_extra_duration_ratio", "max_extra_duration_s"):
            _check_number(name, getattr(self, name), allow_none=True)
        _check_number("min_quality_gain", self.min_quality_gain, 0, 100)
        _check_number("quality_gain_per_extra_minute", self.quality_gain_per_extra_minute, 0, 100)
        _check_number("min_evidence_strength", self.min_evidence_strength, 0, 1)


# ----------------------------------------------------------------- result types
@dataclass(frozen=True)
class Evidence:
    category: str
    weight: float      # 0-1 strength of this one cue; a guess, not a probability
    source: str        # SRC_*
    detail: str        # the matched words, for transparency


@dataclass(frozen=True)
class StepAssessment:
    leg_index: int
    step_index: int
    road_name: object          # text found in the instruction, or None
    road_ref: object           # e.g. "NH60", "NH48A", read from the text, or None
    category: str
    confidence: float          # 0 for unknown
    evidence: tuple
    ambiguous: bool            # cues from different classes disagreed
    notes: tuple               # e.g. name_ambiguous, instruction_missing
    weight_m: object           # weight used in the route score (metres or 1.0)
    verified: bool = False     # always False: Ola sends no road class

    def to_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class RouteQuality:
    route_index: int
    score: float                  # 0-100, higher is more main-road-like
    base_score: float             # before the turn adjustment
    turn_adjustment: float        # 0 or negative
    confidence: float             # distance-weighted, over classified steps
    evidence_coverage: float      # share of weighted distance that is classified
    category_share: dict          # category -> share of weighted distance
    weighting: str                # "distance", "step_count" or "none"
    distance_m: object            # Ola's leg totals only; None when unavailable or incomplete
    duration_s: object
    turns_per_km: object          # None when not computable
    bends_per_km: object          # from geometry if given; reported, not scored
    steps: tuple
    warnings: tuple
    structured_road_metadata: bool = False
    step_distance_m: object = None   # sum of step distances; heuristic only, never a total
    provenance: dict = field(default_factory=lambda: PROVENANCE)

    @property
    def evidence_strength(self):
        return self.evidence_coverage * self.confidence

    def to_dict(self):
        out = asdict(self)
        out["evidence_strength"] = self.evidence_strength
        return out


@dataclass(frozen=True)
class RouteCandidate:
    position: int                 # position in the list given to compare_routes
    route_index: int
    eligible: bool
    violations: tuple             # distance_ratio, distance_abs, duration_ratio, ...
    extra_distance_m: object
    extra_duration_s: object
    quality_score: float
    evidence_strength: float
    gain_vs_baseline: object      # None for the baseline itself or ineligible routes
    required_gain: object


@dataclass(frozen=True)
class RouteComparison:
    selected_position: object     # None when no route has usable totals or none is within limits
    baseline_position: object     # quickest route within the limits
    reason: str                   # see compare_routes
    within_limits: bool           # True only when a route was selected inside the limits
    candidates: tuple

    def to_dict(self):
        return asdict(self)


# ------------------------------------------------------------- reading numbers
def _num(value, high=1e7):
    """A finite non-negative number, else None (bool and strings are rejected)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not 0 <= value <= high:        # also rejects NaN
        return None
    return float(value)


def _clamp(value, low=0.0, high=1.0):
    return max(low, min(high, value))


def _noisy_or(weights, cap):
    left = 1.0
    for w in weights:
        left *= 1.0 - w
    return min(cap, 1.0 - left)


# -------------------------------------------------------------- name extraction
_MAX_INSTRUCTION_CHARS = 300
_MAX_NAME_CHARS = 120
_TAGS = re.compile(r"<[^>]*>")
_SPACES = re.compile(r"\s+")
_NAME_PATTERNS = (
    re.compile(r"\bonto\s+(?P<n>.+)$", re.I),
    re.compile(r"\bstay\s+on\s+(?P<n>.+)$", re.I),
    re.compile(r"\bcontinue\s+(?:straight\s+)?on\s+(?P<n>.+)$", re.I),
    re.compile(r"\b(?:head|go|drive|proceed)\s+(?:[\w-]+\s+)?on\s+(?P<n>.+)$", re.I),
)
_TOWARD = re.compile(r"\s+(?:toward|towards)\s+.*$", re.I)
_SIDE_TAIL = re.compile(r"\s*,?\s*on\s+the\s+(?:left|right)\s*$", re.I)
# Words that are not a road name ("on the right", "your destination").
_NOT_A_NAME = {"the", "left", "right", "your", "destination", "roundabout", "side",
               "road", "street", "ahead", "straight", "a", "an"}


def _tokens(text):
    return re.findall(r"[^\W_]+", text.casefold())


def _clean_instruction(instruction):
    if not isinstance(instruction, str):
        return None
    text = _SPACES.sub(" ", _TAGS.sub(" ", instruction)).strip()
    if not text or len(text) > _MAX_INSTRUCTION_CHARS:
        return None
    return text


def extract_road_name(instruction):
    """Return (name, notes). name is None when no road is named reliably."""
    text = _clean_instruction(instruction)
    if text is None:
        return None, ("instruction_missing",)
    found = {}
    for pattern in _NAME_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        name = _SIDE_TAIL.sub("", _TOWARD.sub("", match.group("n"))).strip(" .,;:")
        tokens = _tokens(name)
        if not tokens or len(name) > _MAX_NAME_CHARS or set(tokens) <= _NOT_A_NAME \
                or not any(ch.isalpha() for ch in name):
            continue
        found.setdefault(name.casefold(), name)
    if not found:
        return None, ()
    if len(found) > 1:
        return None, ("name_ambiguous",)   # two different roads in one step
    return next(iter(found.values())), ()


# --------------------------------------------------------------- name analysis
# A road number may carry one letter suffix: NH48A, SH10B (kept in the ref text).
_REF_TOKEN = re.compile(r"^(nh|sh|msh|mdr)(\d{1,3}[a-z]?)$")
_REF_NUMBER = re.compile(r"^\d{1,3}[a-z]?$")
_REF_PREFIXES = ("nh", "sh", "msh", "mdr")
_NUMBER_WORDS = ("no", "number", "num", "nr")
_GENERIC_HEAD = {"road", "rd", "highway", "hwy", "expressway", "marg", "path", "bypass",
                 "flyover", "street", "st"}
_THOROUGHFARE = {"road", "rd", "street", "st", "marg", "path", "rasta", "avenue", "ave"}
_ALLEY_WORDS = {"lane", "ln", "gali", "galli", "gully", "alley", "bylane", "byelane"}
_HIGHWAY_HEADS = {"expressway", "freeway", "mahamarg", "hwy", "highway"}
_MAIN_HEADS = {"bypass", "flyover", "overpass"}
_LOCAL_STRONG = {"society", "socity", "soc", "chs", "housing", "colony", "apartment",
                 "apartments", "enclave", "township", "residency"}
_LOCAL_WEAK = {"complex", "campus", "layout", "internal", "inner", "compound"}


def _with_separate_suffix(tokens, k):
    """(end, number) for the number at tokens[k], joining a separated one-letter
    suffix: ["48", "a"] -> NH 48 A. Only a purely numeric token takes one."""
    if tokens[k].isdigit() and k + 1 < len(tokens) \
            and len(tokens[k + 1]) == 1 and tokens[k + 1].isalpha():
        return k + 2, tokens[k] + tokens[k + 1]
    return k + 1, tokens[k]


def _find_ref(tokens):
    """First road number: (start, end, 'nh'|'sh'|'msh'|'mdr', number+suffix) or None."""
    n = len(tokens)
    for i, tok in enumerate(tokens):
        m = _REF_TOKEN.match(tok)
        if m:
            return i, i + 1, m.group(1), m.group(2)
        if tok in _REF_PREFIXES and i + 1 < n and _REF_NUMBER.match(tokens[i + 1]):
            end, number = _with_separate_suffix(tokens, i + 1)
            return i, end, tok, number
        if tok in ("national", "state") and i + 1 < n and tokens[i + 1] == "highway":
            j = i + 2
            if j < n and tokens[j] in _NUMBER_WORDS:
                j += 1
            if j < n and _REF_NUMBER.match(tokens[j]):
                end, number = _with_separate_suffix(tokens, j)
                return i, end, "nh" if tok == "national" else "sh", number
    return None


def _analyze_segment(tokens):
    """(evidence list, ref text or None) for one name segment (whole words only)."""
    evidence, ref_text = [], None
    rest = tokens
    ref = _find_ref(tokens)
    if ref:
        start, end, prefix, number = ref
        rest = tokens[:start] + tokens[end:]
        ref_text = f"{prefix.upper()}{number.upper()}"
        category = SECONDARY if prefix == "mdr" else HIGHWAY
        full = 0.75 if prefix == "mdr" else 0.9
        terminal = end == len(tokens)
        leading = start == 0 and all(t in _GENERIC_HEAD for t in tokens[end:])
        # A number in the middle of a name ("NH 4 Colony Lane") is weak evidence.
        weight = full if (terminal or leading) else 0.35
        evidence.append(Evidence(category, weight, SRC_REF, ref_text))
    if not rest:
        return evidence, ref_text
    head = rest[-1]
    head2 = tuple(rest[-2:])
    if head in _HIGHWAY_HEADS:
        evidence.append(Evidence(HIGHWAY, 0.7, SRC_NAME, head))
    if head in _MAIN_HEADS:
        evidence.append(Evidence(MAIN_ROAD, 0.6, SRC_NAME, head))
    elif head2 == ("by", "pass"):
        evidence.append(Evidence(MAIN_ROAD, 0.6, SRC_NAME, "by pass"))
    elif head2 in (("ring", "road"), ("ring", "rd")):
        evidence.append(Evidence(MAIN_ROAD, 0.65, SRC_NAME, "ring road"))
    elif len(rest) >= 2 and rest[-2] == "main" and head in _THOROUGHFARE:
        evidence.append(Evidence(MAIN_ROAD, 0.65, SRC_NAME, f"main {head}"))
    elif len(rest) >= 2 and rest[-2] in ("service", "link", "feeder") and head in ("road", "rd"):
        evidence.append(Evidence(SECONDARY, 0.5, SRC_NAME, f"{rest[-2]} {head}"))
    # Lane words count only as the last word ("5th Lane") or as a numbered lane
    # at the end ("Lane Number 6"). "Lane Cove Road" is a road, not a lane.
    for i in range(len(rest) - 1, -1, -1):
        if rest[i] in _ALLEY_WORDS:
            tail = rest[i + 1:]
            if not tail:
                evidence.append(Evidence(ALLEY, 0.75, SRC_NAME, rest[i]))
            elif (len(tail) == 1 and _REF_NUMBER.match(tail[0])) or \
                    (len(tail) == 2 and tail[0] in _NUMBER_WORDS and _REF_NUMBER.match(tail[1])):
                evidence.append(Evidence(ALLEY, 0.7, SRC_NAME, f"{rest[i]} {' '.join(tail)}"))
            break
    strong = [t for t in rest if t in _LOCAL_STRONG]
    weak = [t for t in rest if t in _LOCAL_WEAK]
    if strong:
        evidence.append(Evidence(LOCAL_ROAD, 0.6, SRC_NAME, strong[0]))
    elif weak:
        evidence.append(Evidence(LOCAL_ROAD, 0.5, SRC_NAME, weak[0]))
    return evidence, ref_text


def analyze_road_name(name):
    """Return (evidence tuple, road_ref or None) for a road name. Never raises."""
    if not isinstance(name, str) or not name.strip() or len(name) > _MAX_NAME_CHARS:
        return (), None
    evidence, ref_text = [], None
    for segment in re.split(r"[|/;]", name):       # "Khashaba Jadhav Path | Lane Number 6"
        tokens = _tokens(segment)
        if not tokens:
            continue
        found, ref = _analyze_segment(tokens)
        evidence.extend(found)
        ref_text = ref_text or ref
    return tuple(evidence), ref_text


# --------------------------------------------------------------- classification
_GROUP = {HIGHWAY: "major", MAIN_ROAD: "major", SECONDARY: "mid",
          LOCAL_ROAD: "minor", ALLEY: "minor"}
# On an exact tie inside a group, take the less extreme class.
_TIE_ORDER = (MAIN_ROAD, HIGHWAY, SECONDARY, LOCAL_ROAD, ALLEY)


def decide_category(evidence, config=None):
    """Merge cues into (category, confidence, ambiguous).

    Cues are merged inside a group (highway+main road, local+alley); a cue group
    that disagrees with the strongest one lowers confidence, and a near tie makes
    the step "unknown" (ambiguous) rather than a guess.
    """
    cfg = config or RoadQualityConfig()
    cat_weights, group_weights = {}, {}
    for e in evidence:
        cat_weights.setdefault(e.category, []).append(e.weight)
        group_weights.setdefault(_GROUP[e.category], []).append(e.weight)
    if not group_weights:
        return UNKNOWN, 0.0, False
    cap = cfg.max_evidence_weight
    groups = sorted(((_noisy_or(w, cap), g) for g, w in group_weights.items()),
                    key=lambda x: (-x[0], x[1]))
    best_w, best_group = groups[0]
    other_w = groups[1][0] if len(groups) > 1 else 0.0
    if best_w < cfg.min_classify_confidence:
        return UNKNOWN, 0.0, False
    if other_w > 0 and best_w - other_w < cfg.ambiguity_margin:
        return UNKNOWN, 0.0, True
    in_group = [c for c in _TIE_ORDER if _GROUP[c] == best_group and c in cat_weights]
    category = max(in_group, key=lambda c: (_noisy_or(cat_weights[c], cap), -_TIE_ORDER.index(c)))
    return category, _clamp(best_w - 0.5 * other_w), False


def classify_step(instruction, maneuver=None, distance_m=None, duration_s=None,
                  config=None, leg_index=0, step_index=0):
    """Classify one navigation step. Never raises on bad input."""
    cfg = config or RoadQualityConfig()
    name, notes = extract_road_name(instruction)
    evidence, ref = analyze_road_name(name) if name else ((), None)
    evidence = list(evidence)
    dist, dur = _num(distance_m), _num(duration_s)
    if dist is not None and dur and dur > 0 and dist >= cfg.speed_min_step_m \
            and dist / dur * 3.6 >= cfg.fast_speed_kmh:
        evidence.append(Evidence(MAIN_ROAD, cfg.speed_evidence_weight, SRC_SPEED,
                                 f"{dist / dur * 3.6:.0f} km/h"))
    category, confidence, ambiguous = decide_category(evidence, cfg)
    return StepAssessment(leg_index, step_index, name, ref, category, confidence,
                          tuple(evidence), ambiguous, tuple(notes), None)


# ------------------------------------------------------------------- geometry
def geometry_bends_per_km(points, min_angle_deg=45.0, min_segment_m=20.0):
    """Sharp bends per km along a polyline, or None if it is too short/invalid.

    Points are (lat, lon) pairs, as route_geometry.extract_route_geometry returns.
    Reported next to the score but not used in it: it is another view of how
    winding the route is, not evidence about road class.
    """
    try:
        pts = [(float(p[0]), float(p[1])) for p in points]
    except (TypeError, ValueError, IndexError):
        return None
    if len(pts) < 3 or any(not (-90 <= a <= 90 and -180 <= b <= 180) for a, b in pts):
        return None
    kept = [pts[0]]
    for p in pts[1:]:                  # drop tiny segments so noise is not a bend
        if haversine_m(*kept[-1], *p) >= min_segment_m:
            kept.append(p)
    length = sum(haversine_m(*a, *b) for a, b in zip(pts, pts[1:]))
    if len(kept) < 3 or length < 500:
        return None

    def bearing(a, b):
        p1, p2, dl = math.radians(a[0]), math.radians(b[0]), math.radians(b[1] - a[1])
        y = math.sin(dl) * math.cos(p2)
        x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
        return math.degrees(math.atan2(y, x)) % 360

    bends, prev = 0, bearing(kept[0], kept[1])
    for a, b in zip(kept[1:], kept[2:]):
        now = bearing(a, b)
        if min(abs(now - prev), 360 - abs(now - prev)) >= min_angle_deg:
            bends += 1
        prev = now
    return bends / (length / 1000.0)


# ----------------------------------------------------------------- route score
_TURN_WEIGHTS = {"turn-left": 1.0, "turn-right": 1.0, "turn-sharp-left": 1.0,
                 "turn-sharp-right": 1.0, "turn-slight-left": 0.5, "turn-slight-right": 0.5}
# Maneuver values seen in the verified Ola fixtures. Only these count toward
# maneuver evidence coverage; anything else (or a missing value) does not.
_RECOGNIZED_MANEUVERS = frozenset(_TURN_WEIGHTS) | {
    "depart", "arrive", "continue", "straight", "str", "u-turn"}


def _read_leg(leg, cfg):
    """Parse one leg into (steps, leg_distance, leg_duration, distances_reliable, notes)."""
    steps_raw = leg.get("steps")
    if not isinstance(steps_raw, list):
        return [], _num(leg.get("distance")), _num(leg.get("duration")), False, ["missing_steps"]
    parsed = []
    for raw in steps_raw:
        if not isinstance(raw, dict):
            parsed.append(None)
            continue
        maneuver = raw.get("maneuver")
        parsed.append({"instruction": raw.get("instructions"),
                       "maneuver": maneuver.casefold() if isinstance(maneuver, str) else None,
                       "distance": _num(raw.get("distance")),
                       "duration": _num(raw.get("duration"))})
    leg_d, leg_t = _num(leg.get("distance")), _num(leg.get("duration"))
    valid = [p for p in parsed if p is not None]
    reliable = bool(valid) and len(valid) == len(parsed) \
        and all(p["distance"] is not None for p in valid) \
        and sum(p["distance"] for p in valid) > 0
    notes = []
    if reliable and leg_d is not None:
        gap = abs(sum(p["distance"] for p in valid) - leg_d)
        if gap > max(cfg.step_distance_tolerance_m, cfg.step_distance_tolerance_ratio * leg_d):
            reliable = False
            notes.append("step_distance_mismatch")
    return parsed, leg_d, leg_t, reliable, notes


def assess_route(route, config=None, geometry_points=None, route_index=0):
    """Score one Ola route dict. Malformed parts become warnings, never errors."""
    cfg = config or RoadQualityConfig()
    warnings = []
    raw_legs = route.get("legs") if isinstance(route, dict) else None
    if not isinstance(route, dict):
        warnings.append("malformed_route")
    elif not isinstance(raw_legs, list) or not raw_legs:
        warnings.append("no_legs")
    raw_legs = raw_legs if isinstance(raw_legs, list) else []
    legs = [leg for leg in raw_legs if isinstance(leg, dict)]
    dropped = len(raw_legs) - len(legs)
    if dropped:
        warnings.append(f"malformed_legs_dropped:{dropped}")

    read, all_reliable, any_steps = [], dropped == 0, False
    for li, leg in enumerate(legs):
        parsed, leg_d, leg_t, reliable, notes = _read_leg(leg, cfg)
        warnings.extend(f"leg{li}_{n}" for n in notes)
        stepless = not parsed
        if parsed:
            any_steps = True
            all_reliable = all_reliable and reliable
        elif not (leg_d is not None and leg_d > 0):
            all_reliable = False        # a leg with no steps and no length cannot be weighted
        read.append((parsed, leg_d, leg_t, stepless))
    mode = "none" if not any_steps else ("distance" if all_reliable else "step_count")
    if mode == "step_count":
        warnings.append("step_distances_unreliable_using_step_count")

    steps_out, totals_d, totals_t = [], [], []
    turn_weight = known_weight = total_weight = unknown_weight = 0.0
    for li, (parsed, leg_d, leg_t, stepless) in enumerate(read):
        totals_d.append(leg_d)
        totals_t.append(leg_t)
        if stepless and mode != "none":
            # Distance (or one unit) with no usable steps counts as unclassified.
            extra = leg_d if mode == "distance" else 1.0
            unknown_weight += extra
            total_weight += extra
            warnings.append(f"leg{li}_no_steps_counted_unknown")
        for si, p in enumerate(parsed):
            if p is None:
                warnings.append(f"leg{li}_step{si}_malformed")
                if mode == "step_count":
                    unknown_weight += 1.0
                    total_weight += 1.0
                continue
            step = classify_step(p["instruction"], p["maneuver"], p["distance"], p["duration"],
                                 cfg, li, si)
            if mode == "distance":
                weight = p["distance"]
            else:
                weight = 0.0 if p["maneuver"] == "arrive" else 1.0
            steps_out.append(replace(step, weight_m=weight))
            if weight > 0:
                total_weight += weight
                if p["maneuver"] in _RECOGNIZED_MANEUVERS:
                    known_weight += weight
                    turn_weight += _TURN_WEIGHTS.get(p["maneuver"], 0.0)  # u-turn: 0

    if mode == "step_count" and dropped:
        unknown_weight += dropped      # each malformed leg is one unknown unit
        total_weight += dropped

    # Totals are Ola's leg numbers, and only when every leg was readable and has one.
    complete = bool(legs) and dropped == 0
    distance_m = sum(totals_d) if complete and all(v is not None for v in totals_d) else None
    duration_s = sum(totals_t) if complete and all(v is not None for v in totals_t) else None
    # Summed step distances are kept apart: they feed heuristic scoring only and
    # never stand in for Ola's leg totals in distance_m (used for detour limits).
    step_distance_m = total_weight if mode == "distance" else None
    if distance_m is None and mode == "distance":
        warnings.append("authoritative_distance_unavailable")
    if dropped:
        warnings.append("totals_unavailable_malformed_legs")

    scored = [s for s in steps_out if s.weight_m]
    share = {c: 0.0 for c in CATEGORIES}
    base = cfg.neutral_score
    confidence = coverage = 0.0
    if total_weight > 0:
        acc = conf_acc = known = 0.0
        for s in scored:
            share[s.category] += s.weight_m / total_weight
            acc += s.weight_m * cfg.category_scores.get(s.category, cfg.neutral_score)
            if s.category != UNKNOWN:
                known += s.weight_m
                conf_acc += s.weight_m * s.confidence
        if unknown_weight:
            share[UNKNOWN] += unknown_weight / total_weight
            acc += unknown_weight * cfg.neutral_score
        base = acc / total_weight
        coverage = known / total_weight
        confidence = conf_acc / known if known else 0.0
    else:
        warnings.append("no_scorable_steps")

    turns_per_km = None
    basis_m = distance_m if distance_m is not None else step_distance_m
    if mode == "distance" and basis_m and basis_m >= cfg.min_turn_distance_m \
            and total_weight > 0 and known_weight / total_weight >= cfg.min_maneuver_coverage:
        turns_per_km = turn_weight / (basis_m / 1000.0)
    elif any_steps:
        warnings.append("turn_density_unavailable")
    adjustment = 0.0
    if turns_per_km is not None:
        if coverage > 0:
            frac = _clamp((turns_per_km - cfg.turn_free_per_km) /
                          (cfg.turn_full_per_km - cfg.turn_free_per_km))
            adjustment = -cfg.max_turn_penalty * frac
        else:
            warnings.append("turn_penalty_skipped_no_classified_steps")

    bends = geometry_bends_per_km(geometry_points) if geometry_points else None
    return RouteQuality(route_index, _clamp(base + adjustment, 0.0, 100.0), base, adjustment,
                        confidence, coverage, share, mode, distance_m, duration_s,
                        turns_per_km, bends, tuple(steps_out), tuple(warnings),
                        step_distance_m=step_distance_m)


def assess_ola_response(data, config=None, use_geometry=True):
    """Assess every route in an Ola Directions response, each on its own.

    Raises RoadQualityError only when there is nothing to assess (not a dict, a
    failed status or no routes list). Geometry (Phase 2) is optional: if it cannot
    be extracted for a route, that route gets a warning and no bends figure.
    """
    cfg = config or RoadQualityConfig()
    if not isinstance(data, dict):
        raise RoadQualityError("invalid_response", "response is not an object")
    if "status" in data and data["status"] != "SUCCESS":
        raise RoadQualityError("bad_status", f"status is {str(data['status'])[:40]!r}")
    routes = data.get("routes")
    if not isinstance(routes, list) or not routes:
        raise RoadQualityError("missing_routes", "routes is missing or empty")
    out = []
    for index, route in enumerate(routes):
        points, extra = None, ()
        if use_geometry and isinstance(route, dict):
            try:
                from app.services.route_geometry import RouteGeometryError, extract_route_geometry
                points = extract_route_geometry({**data, "routes": [route]}).points
            except Exception as exc:     # geometry is optional; never fail the score
                code = exc.code if hasattr(exc, "code") else type(exc).__name__
                extra = (f"geometry_unavailable:{code}",)
        quality = assess_route(route, cfg, points, index)
        out.append(replace(quality, warnings=quality.warnings + extra) if extra else quality)
    return out


# ------------------------------------------------------------------ comparison
def compare_routes(routes, config=None):
    """Choose between independently assessed routes.

    reason is one of: no_routes, no_valid_totals, fastest_default,
    quality_preferred, no_route_within_limits.
    Hard limits come first: only routes inside the detour limits can be chosen.
    When no route satisfies them, nothing is selected (selected_position=None,
    baseline_position=None, within_limits=False); the caller decides what to do.
    A better score never admits a route that breaks a limit, and a route is
    preferred for quality only if its own evidence strength is high enough.
    """
    cfg = config or ComparisonConfig()
    routes = list(routes)
    if not routes:
        return RouteComparison(None, None, "no_routes", False, ())
    if any(not isinstance(r, RouteQuality) for r in routes):
        raise TypeError("compare_routes expects RouteQuality items from assess_*")
    valid = [i for i, r in enumerate(routes) if r.distance_m is not None and r.duration_s is not None]
    rows = {}
    if not valid:
        cands = tuple(RouteCandidate(i, r.route_index, False, ("missing_totals",), None, None,
                                     r.score, r.evidence_strength, None, None)
                      for i, r in enumerate(routes))
        return RouteComparison(None, None, "no_valid_totals", False, cands)

    min_d = min(routes[i].distance_m for i in valid)
    min_t = min(routes[i].duration_s for i in valid)
    eps = 1e-9
    for i in valid:
        r, bad = routes[i], []
        extra_d, extra_t = r.distance_m - min_d, r.duration_s - min_t
        if cfg.max_extra_distance_ratio is not None and \
                r.distance_m > min_d * (1 + cfg.max_extra_distance_ratio) + eps:
            bad.append("distance_ratio")
        if cfg.max_extra_distance_m is not None and extra_d > cfg.max_extra_distance_m + eps:
            bad.append("distance_abs")
        if cfg.max_extra_duration_ratio is not None and \
                r.duration_s > min_t * (1 + cfg.max_extra_duration_ratio) + eps:
            bad.append("duration_ratio")
        if cfg.max_extra_duration_s is not None and extra_t > cfg.max_extra_duration_s + eps:
            bad.append("duration_abs")
        rows[i] = (tuple(bad), extra_d, extra_t)

    def quickest(ids):
        return min(ids, key=lambda i: (routes[i].duration_s, routes[i].distance_m, i))

    eligible = [i for i in valid if not rows[i][0]]
    if not eligible:
        selected, baseline, reason, within = None, None, "no_route_within_limits", False
    else:
        baseline = quickest(eligible)
        selected, reason, within = baseline, "fastest_default", True
    gains = {}
    for i in eligible:
        if i == baseline:
            continue
        slower_min = max(0.0, (routes[i].duration_s - routes[baseline].duration_s) / 60.0)
        required = cfg.min_quality_gain + cfg.quality_gain_per_extra_minute * slower_min
        gains[i] = (routes[i].score - routes[baseline].score, required)
    if baseline is not None:
        # The preferred route must itself carry enough classification evidence;
        # a high score built on neutral filler is not a reason to leave the quickest route.
        passing = [i for i, (gain, req) in gains.items()
                   if gain >= req - eps
                   and routes[i].evidence_strength >= cfg.min_evidence_strength]
        if passing:
            selected = min(passing, key=lambda i: (-routes[i].score, routes[i].duration_s,
                                                   routes[i].distance_m, i))
            reason = "quality_preferred"

    cands = []
    for i, r in enumerate(routes):
        if i not in rows:
            cands.append(RouteCandidate(i, r.route_index, False, ("missing_totals",), None, None,
                                        r.score, r.evidence_strength, None, None))
            continue
        bad, extra_d, extra_t = rows[i]
        gain, req = gains.get(i, (None, None))
        cands.append(RouteCandidate(i, r.route_index, not bad, bad, extra_d, extra_t,
                                    r.score, r.evidence_strength, gain, req))
    return RouteComparison(selected, baseline, reason, within, tuple(cands))


def select_best_route(data, road_config=None, comparison_config=None, use_geometry=True):
    """Convenience: assess every route in an Ola response, then compare them."""
    quality = assess_ola_response(data, road_config, use_geometry)
    return quality, compare_routes(quality, comparison_config)
