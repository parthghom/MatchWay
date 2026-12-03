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
