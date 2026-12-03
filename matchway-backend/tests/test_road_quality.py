"""Offline road-quality tests: synthetic cases and saved Ola responses."""
import json
from pathlib import Path

import pytest

from app.services import road_quality as rq


def step(name=None, distance=1000, duration=120, maneuver='continue'):
    return dict(instructions=f'Continue on {name}' if name else 'Continue straight',
                distance=distance, duration=duration, maneuver=maneuver)


def leg(*steps, distance=None, duration=None):
    return dict(steps=list(steps),
                distance=sum(s['distance'] for s in steps) if distance is None else distance,
                duration=sum(s['duration'] for s in steps) if duration is None else duration)


def assess(*legs):
    return rq.assess_route({'legs': list(legs)})


def candidate(name, distance=1000, duration=120):
    return assess(leg(step(name, distance, duration)))


@pytest.mark.parametrize('instruction,expected', [
    ('Turn left onto Satara Road', 'Satara Road'),
    ('Continue straight on Main Road', 'Main Road'),
    ('Head north on NH48', 'NH48'),
    ('Turn right to stay on Ring Road', 'Ring Road'),
    ('Turn left onto <b>NH48</b> toward Pune', 'NH48'),
    ('Your destination is on the right', None), (None, None), (42, None),
    ('Turn left toward NH48', None),
])
def test_name_extraction(instruction, expected):
    assert rq.extract_road_name(instruction)[0] == expected


@pytest.mark.parametrize('name,category', [
    ('NH48', rq.HIGHWAY), ('Mumbai Expressway', rq.HIGHWAY),
    ('Market Main Road', rq.MAIN_ROAD), ('Ring Road', rq.MAIN_ROAD),
    ('Service Road', rq.SECONDARY), ('MDR 5', rq.SECONDARY),
    ('Green Housing Society', rq.LOCAL_ROAD), ('Campus Road', rq.LOCAL_ROAD),
    ('Lane Number 6', rq.ALLEY), ('Shiv Galli', rq.ALLEY),
    ('Satara Road', rq.UNKNOWN), ('Lane Cove Road', rq.UNKNOWN),
    ('Highway View Road', rq.UNKNOWN), ('Mainland Road', rq.UNKNOWN),
])
def test_categories(name, category):
    result = rq.classify_step('Continue on ' + name)
    assert result.category == category
    assert 0 <= result.confidence < 1
    assert result.verified is False
    if category == rq.UNKNOWN:
        assert result.confidence == 0


@pytest.mark.parametrize('name,ref', [('NH48A','NH48A'), ('NH 48 A','NH48A'),
    ('National Highway 48A','NH48A'), ('National Highway 48 A','NH48A'),
    ('SH10B','SH10B'), ('SH 10 B','SH10B'), ('State Highway 10 B','SH10B'),
    ('NH48','NH48'), ('MDR 5','MDR5')])
def test_highway_suffix(name, ref):
    assert rq.analyze_road_name(name)[1] == ref


def test_conflicting_cues():
    result = rq.classify_step('Continue on Expressway / Lane 6')
    assert result.category == rq.UNKNOWN
    assert result.ambiguous


def test_speed_alone_is_not_classification():
    assert rq.classify_step(None, distance_m=1000, duration_s=30).category == rq.UNKNOWN


def test_distance_weighted_score():
    q = assess(leg(step('NH48', 750), step('Lane 6', 250)))
    assert q.weighting == 'distance'
    assert q.base_score == pytest.approx(75)
    assert q.category_share[rq.HIGHWAY] == pytest.approx(.75)
    assert q.evidence_coverage == pytest.approx(1)
    assert q.confidence == pytest.approx(.75*.9 + .25*.7)
    assert sum(q.category_share.values()) == pytest.approx(1)


def test_unknown_distance_reduces_coverage():
    q = assess(leg(step('NH48', 500), step(None, 500)))
    assert q.base_score == pytest.approx(72.5)
    assert q.evidence_coverage == pytest.approx(.5)
    assert q.evidence_strength == pytest.approx(.45)


def test_stepless_leg_counts_as_unknown():
    q = assess(leg(step('NH48')), leg(distance=1000, duration=120))
    assert q.evidence_coverage == pytest.approx(.5)
    assert q.base_score == pytest.approx(72.5)
    assert q.distance_m == 2000


def test_malformed_leg():
    q = assess(leg(step('NH48')), None)
    assert q.distance_m is None and q.duration_s is None
    assert q.weighting == 'step_count'
    assert q.evidence_coverage == pytest.approx(.5)
    assert q.base_score == pytest.approx(72.5)
    assert q.warnings


def test_malformed_step():
    q = assess({'distance': 2000, 'duration': 240, 'steps': [step('NH48'), None]})
    assert q.weighting == 'step_count'
    assert q.evidence_coverage == pytest.approx(.5)


def test_missing_authoritative_distance():
    l = leg(step('NH48'))
    del l['distance']
    q = assess(l)
    assert q.distance_m is None
    assert q.step_distance_m == 1000
    assert not rq.compare_routes([q]).within_limits


def test_unknown_route_neutral_even_with_turns():
    q = assess(leg(*(step(None, 100, maneuver='turn-left') for _ in range(10))))
    assert q.score == 50 and q.turn_adjustment == 0
    assert q.evidence_coverage == 0


def test_turn_penalty():
    q = assess(leg(*(step('NH48', 100, maneuver='turn-left') for _ in range(10))))
    assert q.turns_per_km == pytest.approx(10)
    assert q.turn_adjustment == -10
    assert q.score == 85


def test_unrecognized_maneuvers_do_not_count():
    q = assess(leg(*(step('NH48', 100, maneuver='bogus') for _ in range(10))))
    assert q.turns_per_km is None
    assert q.turn_adjustment == 0


def test_quality_preferred_within_limits():
    result = rq.compare_routes([candidate('Lane 6'), candidate('NH48', 1100, 130)])
    assert result.selected_position == 1 and result.within_limits
    assert result.reason == 'quality_preferred'


@pytest.mark.parametrize('distance,duration', [(1200,120),(1000,150)])
def test_hard_detour_limits(distance,duration):
    result = rq.compare_routes([candidate('Lane 6'), candidate('NH48',distance,duration)])
    assert result.selected_position == 0
    assert not result.candidates[1].eligible


def test_no_route_meets_both_limits():
    result = rq.compare_routes([candidate('NH48',1000,200), candidate('NH48',2000,100)])
    assert result.selected_position is None and result.baseline_position is None
    assert not result.within_limits


def test_candidate_needs_own_evidence():
    result = rq.compare_routes([candidate('Lane 6'), candidate(None,1050,125)])
    assert result.selected_position == 0


@pytest.mark.parametrize('routes', [[], [rq.assess_route(None)]])
def test_no_valid_selection(routes):
    result = rq.compare_routes(routes)
    assert result.selected_position is None and not result.within_limits


@pytest.mark.parametrize('data,code', [(None,'invalid_response'),([], 'invalid_response'),
    ({'status':'ERROR'},'bad_status'), ({},'missing_routes'), ({'routes':[]},'missing_routes')])
def test_bad_response(data,code):
    with pytest.raises(rq.RoadQualityError) as exc:
        rq.assess_ola_response(data)
    assert exc.value.code == code


@pytest.mark.parametrize('filename,distance,duration', [('baseline.json',3390,728),
    ('waypoints_pipe.json',7179,1772)])
def test_saved_ola_fixture(filename,distance,duration):
    path = Path(__file__).parent / 'fixtures' / 'ola' / 'phase12' / filename
    data = json.loads(path.read_text(encoding='utf-8'))['response']
    qualities, selection = rq.select_best_route(data)
    q = qualities[0]
    assert q.distance_m == distance and q.duration_s == duration
    assert q.bends_per_km is not None
    assert not any(w.startswith('geometry_unavailable') for w in q.warnings)
    assert 0 <= q.score <= 100 and 0 <= q.evidence_coverage <= 1
    assert sum(q.category_share.values()) == pytest.approx(1)
    assert q.structured_road_metadata is False
    assert selection.selected_position == 0 and selection.within_limits
