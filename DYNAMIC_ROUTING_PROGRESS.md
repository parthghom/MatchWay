# Dynamic Routing Progress

(This file did not exist in the zip; created at Phase 1 next to CLAUDE.md.)

## Phase 1: Verify existing Ola Maps routing integration (docs only, no routing code changed)

Status: **PARTIAL / BLOCKED on the official API reference.** Do not start Phase 2 design on
the "unverified" items until they are confirmed (see "How to unblock").

Date checked: 2026-12-03

### 1. What our code does today

| File | Function | Behaviour |
|---|---|---|
| `app/services/ola_maps.py` | `route_distance_km` | `POST https://api.olamaps.io/routing/v1/directions?origin=lat,lng&destination=lat,lng&api_key=KEY`, header `X-Request-Id`. Returns `(km, minutes)` from `routes[0].legs[0]`. Used by `state.py` (`state.current.routing`) for `/fare/estimate`. Reads key from env or a `.env` in the current dir. |
| `app/services/ola_places.py` | `route_line` / `parse_route_line` | Same endpoint and params (via `urlencode`). Returns `{km, minutes, points}` from `routes[0].legs[0]` plus `routes[0].overview_polyline` (accepts a string or `{points: ...}`), decoded by our own `decode_polyline` (Google-style, precision 5). Key from env only. |
| `app/api/map_routes.py` | `GET /maps/route` | Takes `origin_lat, origin_lon, dest_lat, dest_lon` only; calls `ola_places.route_line`. Errors: missing key 503, ValueError 400, else 502. The `/maps/ola/{path}` proxy only allows tiles/fonts/glyphs/sprites/styles (routing blocked on purpose). |
| App callers | `useDriverRide.js`, `BookRide.js`, `RideTripScreen.js` | All call `/maps/route`. |

Our current request uses ONLY: `origin`, `destination`, `api_key`, `X-Request-Id`.
It sends no `waypoints`, `alternatives`, `steps`, `overview`, `mode`, `traffic_metadata`
or any road preference. Only leg 0 and route 0 are ever read.

Code observations (facts, not fixes yet):
- Two near-duplicate implementations (`ola_maps.route_distance_km`, `ola_places.route_line`); both parse leg 0 only.
- Success status accepted: `SUCCESS` (ola_maps) and `SUCCESS/OK/ok` (ola_places). The real value has NOT been verified against a live response.
- `leg["distance"]` / `leg["duration"]` are treated as plain numbers (metres / seconds). Test fixtures use that shape, but fixtures were written by us, not captured from Ola. A third-party SDK page shows `{text, value}` objects instead. **Unresolved; must be checked against a real response before Phase 2.**
- Polyline precision is assumed to be 5 (Google-style). Unverified against Ola docs.
- Existing tests only use hand-written fixtures; none prove the live response shape.

### 2. Official documentation reached

Official Ola Maps (Krutrim) pages that loaded:
- Directions API guide: https://maps.olakrutrim.com/docs/routing-apis/directions-api
- Directions Basic guide: https://maps.olakrutrim.com/docs/routing-apis/directions-basic-api
- Route Optimizer guide: https://maps.olakrutrim.com/docs/routing-apis/route-optimizer-api
- Docs home / API reference home: https://maps.olakrutrim.com/docs , https://maps.olakrutrim.com/apidocs

**BLOCKER:** the guide pages contain only an overview and sample curl requests. They link to
the API reference (`https://maps.olakrutrim.com/apidocs#tag/routing-apis`), but that page is
script-rendered; fetching it returned only navigation/footer, with no parameter tables, enums
or response schema. No machine-readable spec was found. No Ola API key is available in this
session, so live probing was not possible either.

### 3. Verified (from official pages)

- Endpoint: `https://api.olamaps.io/routing/v1/directions`, method **POST** (official sample uses `--request POST`).
- Query parameters appearing in the official samples: `origin` (`lat,lng`), `destination` (`lat,lng`), `waypoints` (sample `18.75171540179755, 73.4067693460594`, URL-encoded), `api_key`; request header `X-Request-Id`.
- Official overview text says the Directions API works with "2 or more points" (so waypoints are supported) and "can return alternative routes", and gives "turn-by-turn directions". It also mentions an `overview` parameter that controls "quality of services" (values not listed).
- A separate endpoint `POST https://api.olamaps.io/routing/v1/directions/basic` exists (same sample params; response not documented in the guide).
- Route Optimizer page claims visiting-order and routing across multiple stops using "distance, time, and traffic-aware logic". No endpoint or params were visible, so this is a marketing statement only.

### 4. Feature matrix

| Feature | Status | Basis |
|---|---|---|
| Driving directions (origin to destination) | **Supported, verified** | Official sample; our code already uses it. Live response shape still unchecked. |
| Encoded polyline / road geometry | **Likely, not verified** | We read `overview_polyline` today and the third-party SDK page shows `overview_polyline.points`. Official docs do not describe it. Precision unverified. |
| Alternative routes | **Mentioned officially, parameter unverified** | Official text says alternatives can be returned. Parameter name (`alternatives`) and response shape appear only in third-party SDKs. |
| Multi-stop waypoints | **Supported, separator/limit unverified** | Official sample shows `waypoints`. Separator for several points, maximum count, and `optimize` behaviour not documented in what we could read. |
| Distance and duration per leg | **Unverified** | We read `legs[0].distance/duration` as numbers; third-party SDK shows `{text, value}`. Needs a real response. |
| Traffic-aware routing | **Unverified** | Third-party SDK lists `traffic_metadata` and `duration_in_traffic`. Official guide does not document either. Route Optimizer claims "traffic-aware logic" only. |
| Road classifications | **Not found** | No official mention of road class or road type fields. |
| Road preference options (avoid small roads, avoid highways/tolls) | **Not found, do not assume** | No official mention. `avoid_small_roads` is NOT documented anywhere we could read and must not be used. A third-party SDK lists `route_preference: fastest | shortest`, unconfirmed officially. |

### 5. Third-party (unofficial, NOT authoritative) hints to test, not rely on

From https://ola-map-sdk.vercel.app/docs/routing-api and https://github.com/iSanjayAchar/ola-maps-node-sdk/blob/main/documentation/routing.md:
`mode` (driving/walking/bicycling/transit), `steps`, `overview` (full/simplified/false), `alternatives`, `waypoints`, `traffic_metadata`, `language`, `route_preference` (fastest/shortest); response with `routes[].summary`, `legs[].distance/duration {text,value}`, `legs[].duration_in_traffic`, `legs[].steps[]`, `overview_polyline.points`, `bounds`. The two SDK pages disagree with each other on details (e.g. `overview` spelling), so treat all of this as candidates only.

### 6. How to unblock

Any ONE of these settles the unverified rows:
1. Paste the Directions section from https://maps.olakrutrim.com/apidocs (request parameters + response schema), or export its OpenAPI/Postman file.
2. Provide an `OLA_MAPS_API_KEY` in the session (or send one real saved JSON response from `/routing/v1/directions` with `alternatives=true`, a waypoint, and `traffic_metadata=true`), and the features supported by our key can be tested one parameter at a time.

Also needed: confirm whether our key's plan includes traffic and alternatives (plan limits are not in the docs we reached).

### 7. Next (not started)

Phase 2 (design/implement) waits on section 6. No routing code was changed in Phase 1; no tests were run because no code changed.

---

## Phase 1.1: Live verification (status: WAITING FOR LOCAL RUN)

Date: 2026-12-03. Key check (value never printed): `OLA_MAPS_API_KEY` is **not** in this session's environment and there is **no `.env`** anywhere in the project zip. Live calls were therefore NOT made, and nothing below in "Actual results" is verified yet.

### Diagnostic script (new, standalone; no existing file modified)
`matchway-backend/scripts/ola_routing_diagnostic.py` (stdlib only; reuses `ola_places.search_places` for geocoding and `fare.distance_km` for sanity checks).
- Geocodes "VIT Pune Bibwewadi campus", "Katraj, Pune", "PICT Pune" (3 requests, prints top 3 candidates each so wrong picks are visible; `--origin/--via/--dest "lat,lng"` overrides).
- Directions requests in order (all `POST /routing/v1/directions`, params in query string like the official sample):
  1. basic VIT -> Katraj; 2. waypoint VIT -> PICT with `waypoints=<katraj lat,lng>` (the only waypoint syntax in the official sample); 3. direct VIT -> PICT control; 4. canary request with an invented parameter (shows whether unknown params are ignored, so "HTTP 200" is not mistaken for "accepted"); 5. `alternatives=true`; 6. `traffic_metadata=true`; 7. `overview=full`.
- Every optional-parameter response is compared with the baseline; the report says whether the response actually changed.
- Reports: JSON structure skeleton, geometry field and encoding (decodes at 1e5 and 1e6 and checks which lands inside Pune and near origin/destination), distance/duration types and values against straight-line distance (units), per-leg data, traffic- and road-class-like field names.
- Main-road preference: nothing official to test. `--probe-unofficial` optionally sends `route_preference=fastest|shortest` (third-party SDK only). `avoid_small_roads` is deliberately never sent.
- Budget: 10 requests default (12 with `--probe-unofficial`), hard cap 14. Saved fixtures strip the key and any `api_key=` text; no headers are saved.
- Output: `matchway-backend/tests/fixtures/ola/*.json` (`geocode`, `directions_basic`, `directions_waypoint`, `directions_direct_control`, `directions_canary`, `directions_alternatives`, `directions_traffic`, `directions_overview_full`, `report`).
- Offline self-test with mocked network: runs end to end, no key leaked into fixtures. Real API behaviour untested.

### Duplicated parsing logic (inspected, NOT modified)
| | `ola_maps.parse_route` | `ola_places.parse_route_line` |
|---|---|---|
| Success check | `status == "SUCCESS"` only | `status in SUCCESS/OK/ok` |
| Route/leg | `routes[0].legs[0]` | `routes[0].legs[0]` |
| distance/duration | numeric, metres/seconds, converted to km/min, rounded to 2 dp | same |
| Geometry | none | `overview_polyline` (string or `{points}`), decoded precision 5 |
| Returns | `(km, minutes)` tuple | `{km, minutes, points}` dict |
| Errors | ValueError / RuntimeError | ValueError / RuntimeError |
| Key loading | env, else `.env` in current directory | env only |
| Own HTTP helper | inline `urllib` | `_http_post`; both drop the HTTP error body, so failures show no Ola message |
Consequences: the same assumptions (numeric units, leg 0 only, status string) are coded twice and can drift; the `ola_maps` success check would reject an `OK` status that `ola_places` accepts. Not touched until response shape is verified.

### Actual results (fill after the local run)
- Verified request parameters: _pending_
- Actual response structure: _pending_
- Geometry encoding: _pending_ (current code assumes precision-5 polyline in `overview_polyline`)
- Distance/duration units and types: _pending_ (current code assumes plain numbers: metres, seconds)
- Waypoint behaviour (legs returned, geometry, order): _pending_
- Supported: _pending_ / Unsupported: _pending_
- Remaining uncertainties: whether the key's plan limits alternatives/traffic; waypoint separator and maximum count (only a single waypoint is tested); behaviour of `/directions/basic`; any road-class or main-road-preference option (none documented).

### Run locally (PowerShell, from the project folder)
```powershell
cd path\to\MatchWay-EMA-and-Rating\matchway-backend
$env:OLA_MAPS_API_KEY = Read-Host "Ola key"   # or keep it in matchway-backend\.env
python scripts\ola_routing_diagnostic.py
# optional, +2 requests, third-party parameter only:
# python scripts\ola_routing_diagnostic.py --probe-unofficial
```
Then send back the folder `matchway-backend\tests\fixtures\ola` (contains no key).

---

## Phase 1.2: Live verification results (recorded during Phase 2)

Run locally by the project owner (2 requests); fixtures in `matchway-backend/tests/fixtures/ola/phase12/`.
This replaces the _pending_ items under Phase 1.1.
- `POST /routing/v1/directions` works; status `SUCCESS`. Waypoints `lat,lng|lat,lng|lat,lng`; 3 waypoints gave 4 ordered legs.
- `overview_polyline` is a string, Polyline5. No leg or step polylines.
- `distance` metres and `duration` seconds as integers. `readable_duration` differs from `duration`, so use the numbers.
- No road classification or traffic fields seen. Main-road preference not tested. Alternatives not verified in these fixtures.

## Phase 2: Road geometry extraction (COMPLETE)

Date: 2026-12-03. No live API requests. No new project libraries. No frontend, database, matching or fare changes.

### Changed files (under matchway-backend/)
- `app/services/route_geometry.py` (new): `extract_route_geometry(response, expected_legs=None, boundary_tolerance_m=5.0, distance_tolerance_ratio=0.02, distance_tolerance_m=10.0)` returns `RouteGeometry(points, legs, distance_m, duration_s)`; each `LegGeometry` has index, start/end index, points, Ola distance_m/duration_s, geometry_length_m (check only), snapped start/end, cut errors. `to_dict()` for JSON. Raises `RouteGeometryError` (a ValueError) with a `code`.
- `app/services/ola_places.py`: only `decode_polyline` changed. It is the one shared Polyline5 decoder and now also rejects non-strings, invalid characters, over-long numbers and out-of-range coordinates (ValueError). Valid input decodes as before.
- `tests/test_route_geometry.py` (new): 61 offline tests (counting parametrized cases).
- `DYNAMIC_ROUTING_PROGRESS.md`.

### Decisions
- Cut at line vertices only, no interpolation. One candidate per pass near a leg end; a leg is kept only if drawn length matches Ola's distance within max(10 m, 2 %). Zero or several valid combinations raise an error.
- Neighbouring legs share the cut point. Equal points in a row: the first nearest is the cut.
- Same place for two stops: allowed as a one-point leg when Ola's distance is within the boundary tolerance.
- Only `routes[0]`; only status `SUCCESS`; `steps` and `readable_*` are not read.
- No new data structure: plain lists and a leg-by-leg pass.

### Verified results
- Multi-stop fixture: 282 points; segments 0-95, 95-194, 194-251, 251-281. Cut errors <= 0.6 m; length vs Ola +0.11 % to +0.45 %. Totals 7179 m, 1772 s.
- Baseline fixture: 133 points, one leg 0-132, 3390 m, 728 s.
- Full suite: 292 passed, 4 failed. The same 4 fail on the untouched project (235 tests, 231 passed):
  `test_driver_offer::test_riders_see_the_drivers_live_position`, `test_profile_documents::test_driver_vehicle_flow`,
  `test_profile_documents::test_vehicle_plate_collision`, `test_trip_history::test_finished_ride_shows_in_driver_and_rider_history_via_api`.
  Cause not investigated. Environment: Python 3.13, latest package versions (requirements.txt is unpinned), memory storage.

### Limitations
- Not wired in: no endpoint or caller uses the module yet. `ola_places.route_line` and `ola_maps` still read leg 0 only.
- Verified against one 4-leg and one 1-leg real route (Pune). Loops, repeated points and failures are tested with synthetic data.
- A stop snapped to the middle of a long straight piece, with no vertex within tolerance, is rejected.
- Loops shorter than the distance tolerance are rejected as ambiguous, or merged into one pass if they stay within the boundary tolerance.
- Tolerances are based on two responses; revisit with more real data. Very loose values weaken the checks.
- Coordinates have 5-decimal precision (about 1 m). Road-overlap code should not assume two separate Ola requests return identical vertices.
- No road class or traffic data.

### Pending
Phase 3 (not started).

### Phase 2 - Local Regression Verification

- Baseline commit: dcd715c
- Baseline tests: 228 passed, 7 failed.
- Phase 2 tests: 289 passed, 7 failed.
- All 61 new route geometry tests passed.
- All seven failures were reproduced in the baseline.
- No new test regressions observed.
- Existing failures remain pending for separate investigation.
- Phase 2 implementation and verification: COMPLETE.

## Phase 3 - Road Quality Assessment

Status: Implementation and testing complete.

### Implementation
- Added app/services/road_quality.py.
- Implemented heuristic road classification.
- Added six road categories: highway, main,
  secondary, local, alley and unknown.
- Implemented confidence and evidence coverage.
- Added distance-weighted road-quality scoring.
- Implemented turn-density penalties.
- Added alternative route comparison.
- Enforced configurable distance and duration limits.
- Added handling for malformed and incomplete data.
- Preserved compatibility with Phase 2 geometry.

### Files Added
- matchway-backend/app/services/road_quality.py
- matchway-backend/tests/test_road_quality.py

### Local Verification
- Import verification: PASSED.
- Road-quality unit tests: 57 passed, 0 failed.
- Full regression suite: 346 passed, 7 failed.
- Previous baseline: 289 passed, 7 failed.
- All seven failures match the previous baseline.
- New regressions observed: 0.
- Warnings: 4, unchanged.

### Limitations
- Road classification is heuristic.
- Ola Maps fixtures do not provide explicit road
  classification or road-width metadata.
- Main-road preference is not guaranteed.
- Road-quality selection is not yet integrated
  into the live ride-matching workflow.
- Seven pre-existing test failures remain unresolved.

Phase 3 implementation and testing are complete.
Git commit and push are pending.


## Phase 4 - Route Caching (In Progress)

### Phase 4.1 - Core LRU Cache
Status: Implemented and smoke-tested.
- Reused existing custom HashMap.
- Implemented manual doubly linked list.
- Added bounded LRU eviction.
- Added thread synchronization.
- Local insertion, retrieval, ordering and eviction
  verification passed.

### Phase 4.2 - Route Keys and Expiration
Status: Implemented and smoke-tested.
- Added deterministic route cache keys.
- Preserved route direction and waypoint order.
- Added coordinate normalization.
- Added configurable TTL expiration.
- Default capacity: 512 entries.
- Default TTL: 300 seconds.
- Default coordinate precision: 6 decimal places.
- Added deep copying and cache statistics.
- Local retrieval, expiration and statistics
  verification passed.

### Files Added
- matchway-backend/app/engine/lru_cache.py
- matchway-backend/app/services/route_cache.py

### Pending
- Phase 4.3: Ola Maps integration.
- Phase 4.4: Comprehensive offline unit testing.
- Phase 4.5: Full regression testing.
- Phase 4.6: Final progress documentation.
- Phase 4.7: Final commit and push.

### Limitations
- Expired entries are removed on access.
- Concurrent operation testing is pending.
- Duplicate simultaneous API requests must be
  addressed during integration.
- Full regression testing has not yet been performed.
- Seven pre-existing failures remain unresolved.


### Phase 4.3 - Ola Maps Cache Integration
Status: Implemented, reviewed and locally smoke-tested.

- Integrated shared RouteCache into ola_maps.py
  and ola_places.py.
- Added endpoint-specific cache keys.
- Distinguished omitted and explicit routing options.
- Implemented single-flight request handling using
  the existing custom HashMap.
- Corrected cache lookup and in-flight registration
  race condition.
- Added validation of every returned route and leg.
- Added encoded polyline validation before caching.
- Preserved credential validation and public signatures.
- Preserved existing parser behaviour.

### Local Verification
- All three module imports passed.
- Shared cache initialization passed.
- Three simulated routing requests generated
  exactly one HTTP call.
- Cache hits: 2.
- Cache misses: 1.
- Cached entries: 1.
- Remaining in-flight entries: 0.
- No live Ola Maps API requests were made.

### Modified Files
- matchway-backend/app/services/route_cache.py
- matchway-backend/app/services/ola_maps.py
- matchway-backend/app/services/ola_places.py

### Remaining Limitations
- Comprehensive concurrency testing is pending.
- Shared cache isolation between tests is required.
- Responses without valid polylines are not cached.
- Concurrent invalidation during an active fetch
  is not explicitly handled.
- Full regression testing is pending.
- Seven pre-existing regression failures remain unresolved.

### Next Phase
Phase 4.4 - Comprehensive offline cache testing.

Phase 4 remains in progress.


### Phase 4.4 - Comprehensive Offline Testing
Status: COMPLETE.

- Added test_lru_cache.py.
- Added test_route_cache.py.
- Updated conftest.py for shared cache isolation.
- Verified LRU insertion, retrieval and eviction.
- Verified 3000 randomized LRU operations.
- Verified concurrent cache operations.
- Verified route key generation and normalization.
- Verified TTL expiration and deep-copy protection.
- Verified single-flight concurrency.
- Verified failed request recovery.
- Verified shared Ola Maps cache integration.
- Verified malformed response rejection.
- Verified credential validation with a warm cache.
- All 83 new tests passed locally in 0.26 seconds.
- No production code changes during this subphase.

### Phase 4.5 - Full Regression Testing
Status: COMPLETE.

Previous baseline:
- 346 passed.
- 7 failed.
- 4 warnings.

Current results:
- 429 passed.
- 7 failed.
- 4 warnings.
- Execution time: 3.39 seconds.

All seven failures match the previous baseline
in test identity and error behaviour.

New tests passed: 83.
New regression failures: 0.

### Phase 4.6 - Final Documentation
Status: COMPLETE.

Phase 4 deliverables:
- Custom LRU cache using existing HashMap.
- Manually implemented doubly linked list.
- Deterministic route-specific cache keys.
- Configurable capacity and TTL.
- Shared Ola Maps routing response cache.
- Single-flight concurrent request handling.
- Complete route and leg cache validation.
- Encoded polyline validation.
- Comprehensive offline test coverage.
- Regression verification.

Default configuration:
- Maximum cached entries: 512.
- TTL: 300 seconds.
- Coordinate precision: 6 decimal places.

Remaining limitations:
- Expired entries are removed lazily.
- Cache is process-local and non-persistent.
- Concurrent invalidation during an active fetch
  is not explicitly handled.
- Responses without valid polylines are not cached.
- Seven pre-existing regression failures remain.
- Live API cache integration has not been tested.

Phase 4 implementation and testing are complete.
Final Git commit and push are pending.



## Phase 5.1 - Route Segment Representation and Normalization

Status: COMPLETE. Baseline checkpoint: 90ce905.

### Implementation
- Added matchway-backend/app/services/route_segments.py.
- `RoadSegment` (frozen): index, start, end, length_m, bearing_deg,
  cumulative_start_m, cumulative_end_m, source.
- `SegmentSource` (frozen): start_point_index, end_point_index
  (positions in the original input line), leg_index (Ola leg, or None
  for plain point lists). This is the reference back to the Phase 2 geometry.
- `RouteSegments` (frozen): segments, normalized points, total_length_m,
  removed_points; `to_dict()` is JSON-safe.
- `build_route_segments(route)` accepts a Phase 2 `RouteGeometry` or a list
  of (lat, lon) pairs. `normalize_route_points()` is the validation step.
- `bearing_deg()`: initial bearing, degrees clockwise from north, [0, 360).
- Reused `haversine_m` (app/engine/kd_tree.py) and `RouteGeometry` /
  leg indices (route_geometry.py). No new data structure, no new library.

### Normalization rules
- Rejects: non-iterable / string / dict input, fewer than 2 points, points that
  are not (lat, lon) pairs, non-numbers, booleans, NaN, infinity, latitude
  outside [-90, 90], longitude outside [-180, 180], more than 100,000 points,
  all points identical, RouteGeometry legs that lie outside the line.
- Drops a point only when it is exactly the same place as the previous kept
  point (zero length has no bearing). Nothing else is merged, smoothed or
  interpolated. A return to an earlier place later in the route is kept.
- Errors are `RouteSegmentError` (a ValueError) with a `code`.

### Decisions
- Lengths are measured along the drawn line (haversine), not copied from Ola,
  so cumulative distance is consistent with the segments. Total agrees with
  Ola's distance within Phase 2's tolerance (checked in tests).
- Segment leg = the leg containing the segment's start point; a shared cut
  point belongs to the next leg.
- Tiny segments are kept (no minimum length). Their bearing is noisy at 1 m
  polyline precision; Phase 5.3 direction matching must use an angle tolerance.
- road_quality.py has its own private bearing helper inside
  `geometry_bends_per_km`; left untouched to avoid regressions.

### Tests
- Added matchway-backend/tests/test_route_segments.py (60 tests): bearings on
  all compass directions and across the antimeridian, field values, duplicate
  removal and source indices, immutability, 26 malformed-input cases, point
  limit, and the two saved real Ola routes (1 leg and 4 legs: continuity,
  cumulative distance, leg mapping, length vs Ola).
- No network, no live API calls.

### Verification
- New tests: 60 passed.
- Sandbox full suite (Python 3.12, latest packages): 492 passed, 4 failed.
  The 4 failures are in the known pre-existing list (test_driver_offer,
  test_profile_documents x2, test_trip_history).
- Local baseline is 429 passed / 7 failed; the expected local result is
  489 passed / 7 failed. Please run `python -m pytest` locally to confirm.

### Limitations
- Not wired into any endpoint or matching code.
- No spatial index and no overlap or direction matching yet (5.2 / 5.3).
- Very long routes are limited to 100,000 points.

### Next
Phase 5.2 (not started).

## Phase 5 - Dynamic Road Overlap Calculation
Status: IN PROGRESS.

### Phase 5.1 - Route Segment Representation and Normalization
Status: COMPLETE.

Implementation:
- Added app/services/route_segments.py.
- Added tests/test_route_segments.py.
- Reused existing geographic distance utilities.
- Implemented immutable road segment representation.
- Implemented coordinate validation and normalization.
- Implemented consecutive duplicate removal.
- Preserved route order, direction, turns and loops.
- Implemented configurable great-circle subdivision.
- Implemented bearing and cumulative distance calculation.
- Preserved original geometry and Ola leg references.
- Corrected duplicate handling at leg boundaries.
- Implemented efficient ordered leg traversal.
- Added segment allocation limits.
- Preserved separate Ola-reported and geometry distances.

Default configuration:
- Maximum segment length: 20 metres.
- Maximum input points: 100000.
- Maximum generated segments: 100000.

Complexity:
- Time: O(P + L + S).
- Space: O(P + L + S).
- P = input points.
- L = route legs.
- S = generated segments.

Local unit testing:
- 129 passed.
- 0 failed.
- Execution time: 0.40 seconds.

Full regression testing:
- 558 passed.
- 7 failed.
- 4 warnings.
- Execution time: 4.33 seconds.
- All seven failures match the previous baseline.
- New regression failures: 0.

Remaining limitations:
- Very short segments may have unreliable bearings.
- Subdivision cannot recover missing road curvature.
- Malformed leg gaps may leave missing leg references.
- Geometry alone cannot reliably distinguish every
  pair of closely spaced parallel roads.
- Seven pre-existing test failures remain unresolved.
- Spatial indexing and overlap matching are not yet implemented.
- No live matching engine integration.

Phase 5.1 implementation and local testing are complete.
Next: Phase 5.2 - Spatial Indexing.


### Phase 5.2–5.6 — Spatial index and geometric road overlap
Implementation complete; local regression and Git checkpoint pending.
- app/engine/segment_spatial_index.py: custom HashMap-backed 3D grid in
  Earth-centred Cartesian metres, 50 m cells, conservative arc bounding boxes,
  deterministic candidate order, no duplicate cell hits. Repeated input entries
  remain distinct traversal occurrences. Handles longitude seams and poles.
  Query default 25 m; overlap uses its own stricter 8 m tolerance.
- app/services/road_overlap.py: calculate_overlap(route_a, route_b, config=None)
  accepts ordered points, RouteGeometry or RouteSegments. Rebuilds canonical
  20 m segments. Clips chord projections to distance and direction tolerances,
  allocates unused fractional intervals on both routes, and takes the smaller
  of two directional greedy allocations for symmetry. Shared distance divided
  by shorter geometry length, multiplied by 100; threshold defaults to 70%.
  Configurable distance (8 m), angle (25 degrees), threshold, grid size,
  candidate-pair and interval-operation limits. Invalid input raises ValueError
  or RouteSegmentError; no silent truncation.
- tests/test_road_overlap.py: 56 offline cases including partial overlap,
  threshold, reversed direction, perpendicular crossings, repeated traversal,
  different sampling, parallel offsets, resource limits, antimeridian, poles,
  randomized sampled candidate checks and both saved Ola fixtures.

Complexity and limitations:
- Grid build expected O(N + E) hash operations, E cell entries; memory O(N+E).
  Query expected O(C+H+K log K), C visited cells, H bucket hits, K unique
  candidates; hash collisions and dense cells can degrade performance.
- Overlap performs two indexed passes. Candidate and interval fragmentation
  costs depend on geometry; interval subtraction scans free interval lists.
  Worst case is not subquadratic. Resource limits reject excessive workloads.
- ECEF arc bounding boxes are conservative for non-antipodal minor arcs;
  very large extents can exceed grid resource limits. Chord matching is an
  approximation for short segments, not a road-ID or lane-level test.
- Nearby parallel roads within tolerance and shallow-angle crossings can
  match. Greedy allocation can undercount ambiguous loops and does not enforce
  global route order. No optimal sequence alignment or road identity guarantee.
- Repeated traversal occurrences can match distinct occurrences on the other
  route, but each interval on either route is allocated at most once per pass.
- No live API calls, new dependencies, fare changes or matching integration.

### Phase 5.7–5.9 — Verification and checkpoint
- Sandbox targeted tests: 185 passed (129 existing + 56 new).
- Sandbox full suite blocked by missing existing supabase dependency; no install.
- Comparable partial baseline: 463 passed, 1 failed, 14 collection errors.
- Comparable partial after changes: 519 passed, 1 failed, 14 collection errors.
  Failure and collection error identities unchanged; missing supabase.
- Local expected full suite: 614 passed, 7 pre-existing failures, 4 warnings.
  This is an expectation, not a verified local result.
- Local full regression, commit and push pending. Do not begin Phase 6 yet.

### Phase 5 - Final Local Regression Verification

Status: IMPLEMENTATION AND TESTING COMPLETE.

Targeted Phase 5 tests:
- Phase 5.1 tests: 129.
- New spatial indexing and overlap tests: 56.
- Total: 185 passed.
- Failed: 0.
- Execution time: 2.51 seconds.

Full local regression:
- Previous baseline: 558 passed, 7 failed.
- Current result: 614 passed, 7 failed.
- Warnings: 4.
- Total tests: 621.
- Execution time: 5.22 seconds.
- All seven failures match the previous baseline.
- New regression failures: 0.

Phase 5 implementation is locally verified.

Remaining limitations:
- Seven pre-existing test failures remain unresolved.
- Geometric overlap cannot guarantee road identity.
- Distance and direction tolerances require practical calibration.
- Greedy interval allocation may underestimate complex overlaps.
- Live rider matching integration is pending Phase 6.

Next: Phase 6 - Dynamic Matching Engine Integration.


## Phases 6–10 — Backend implementation checkpoint (local verification pending)
Baseline: ab79baa; Windows 614 passed, 7 failed, 4 warnings.
- Phase 6: opt-in server-side solo road routes, pairwise overlap and group detour eligibility in the actual RideService/RoomManager path. Legacy Trie remains available. Pickup tier then overlap then EMA gap rank eligible rooms. Existing time, flow, vehicle, gender, blocking and capacity constraints retained.
- Phase 7: dynamic room plans support distinct drops, common pickup at first rider's requested pickup (all riders within 50 m), and membership change invalidates plan; pre-dispatch cancellation replans and clears votes. All members must agree before dispatch in dynamic mode.
- Phase 8: bounded enumeration of up to 24 distinct drop orders, up to three Ola alternatives per order; ordered pipe-separated waypoints, cached raw responses, leg count and stop proximity validation, Phase 3 road-quality comparison after per-passenger detour checks. Defaults 70% overlap, 20% distance/time increase and 600 seconds extra time, 50 m snap tolerance. No straight-line fallback. Identical drop coordinates grouped.
- Phase 9: immutable planned geometry and ordered drop manifest on ride, authenticated POST /rides/drop-stop (ride_id, zero-based stop_index), retry-safe drop recording, completion only after all stops, authenticated dynamic completion. Existing OTP/dispatch retained. Driver remains busy until completion. No new database schema.
- Phase 10: base fare split among all passengers, each leg's distance charge split among passengers still aboard; deterministic integer-paise allocation, quoted fares frozen at dispatch, individual_fares and fare_breakdown exposed. Legacy exact_share is an average for compatibility, not an individual quote. Dynamic total uses half-up rounding, which can differ by a paise from legacy rounding.
- Enable only for backend testing with MATCHWAY_DYNAMIC_ROUTING=1 in process environment before starting server. Default off to avoid breaking current frontend (which cannot yet record drop stops or display individual fares). No frontend or database changes. Driver ID must match authenticated user ID for drop/complete. Do not enable in production until frontend and persistence phases are complete.
- Tests: 31 new offline tests passed in 0.23s; sandbox baseline 519 passed, 1 failed, 14 collection errors; after 550 passed, same 1 failure and 14 collection errors (missing existing supabase dependency). Expected local 645 passed, 7 failed, 4 warnings, subject to verification. No live requests. Python compilation passed.
- Limitations: synchronous routing can block API worker; up to 24 requests per candidate room, no global planning budget or cross-worker coordination; common pickup requires walking, not multiple pickup stops; solo route overlap and detour heuristics do not prove physical road identity; no live validation of multi-waypoint alternatives; main-road preference heuristic only; route/stop/fare state is process-local and not persisted; no actual payment processing; drop confirmation is driver-reported, not GPS verified; legacy API authentication limitations remain; no full API integration tests executed due to missing dependency. Phase 11 onward not started. Local verification and commit pending.

## Phase 10.1 — Partial stabilization patch (local verification pending)
- Removed empty and completed rooms; completion retries are idempotent.
- Added process-local shared reentrant locking for ride and dispatcher operations; synchronous API handlers run in worker threads. Network planning still holds the coarse lock.
- Added authentication and ownership checks for ride/room/driver endpoints, OTP clearing and secure random generation, driver coordinates, plan-version approval, fare-mode indicator. Existing anonymous API tests require migration to authenticated callers.
- Added cache active-flight invalidation and bounded waiter timeout.
- 424 targeted tests passed (417 existing plus 7 new). Full suite blocked by missing Supabase dependency (14 collection errors).
- Remaining: authenticated API integration tests and migration, driver role enforcement, OTP attempt limits, profile and history baseline investigation, live routing, multi-process concurrency, frontend fare display. Not production ready. Do not enable dynamic routing yet.


## Consolidated stabilization through Phase 10
- Migrated legacy API tests to authenticated identities, with approved driver profiles provisioned only in tests. No production authentication bypass.
- Fixed missing-key and demo approval test isolation; corrected invalid PAN test data without weakening validation. Restored authenticated in-memory trip history, driver location verification and completion idempotency.
- Enforced approved driver role and ride ownership, five failed OTP attempts invalidate the code, added security regression tests, included fare allocation in plan version and exposed personal fares to existing rider screens.
- Offline full suite: 661 passed, 2 deprecation warnings. Supabase SDK unavailable in sandbox; a temporary fail-closed import shim outside the project enabled offline collection. No live Supabase/Ola requests or mobile runtime tests performed.
- Remaining limitations: dynamic routing disabled by default; coarse process-local lock still spans routing calls, multi-worker coordination and persistence deferred, OTP lockout recovery not implemented, full multi-stop driver UI and live road calibration pending. Local verification required before commit.
