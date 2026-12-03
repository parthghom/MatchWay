# Ola Maps helpers for the map screen: place search (autocomplete), place
# details (name -> coordinates) and the drawn route line.
# The API key stays on the server; the app only talks to our own endpoints.
# decode_polyline turns Ola's compressed route string into [lat, lon] points:
# each number is stored as a 5-bit chunk difference from the previous point.
# fetch_map_file lets the app's map view load Ola tiles/styles through our
# server, so the Ola key never has to be put inside the phone app.
import json
import os
import urllib.parse
from app.engine.fare import distance_km
import urllib.request
from app.services.route_cache import cached_directions

BASE = "https://api.olamaps.io"


def _api_key():
    key = os.environ.get("OLA_MAPS_API_KEY")
    if not key:
        raise RuntimeError("Ola Maps key missing")
    return key


def _http_get(url, headers=None):
    req = urllib.request.Request(url, method="GET", headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception as e:
        raise RuntimeError(f"HTTP request failed: {e}")


def _http_post(url, headers=None):
    req = urllib.request.Request(url, method="POST", headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception as e:
        raise RuntimeError(f"HTTP request failed: {e}")


# Only the map-drawing files may be fetched through the proxy (not search/routing).
MAP_PATHS = ("tiles/", "fonts/", "glyphs/", "sprites/", "styles/")


def fetch_map_file(path, query="", http_get_bytes=None):
    """Fetches one map file (style, tile, font, sprite) from Ola, adding our key.
    Returns (bytes, content_type, content_encoding or None)."""
    key = _api_key()
    if ".." in path or not path.startswith(MAP_PATHS):
        raise ValueError("That map file is not allowed")
    http_get_bytes = http_get_bytes or _http_get_bytes
    # drop any api_key the caller sent, then add ours
    pairs = [(k, v) for k, v in urllib.parse.parse_qsl(query) if k != "api_key"]
    pairs.append(("api_key", key))
    # font names contain spaces ("Gentona Medium"), so the path must be encoded
    url = f"{BASE}/{urllib.parse.quote(path)}?" + urllib.parse.urlencode(pairs)
    return http_get_bytes(url)


def _http_get_bytes(url):
    req = urllib.request.Request(url, method="GET", headers={"X-Request-Id": "matchway-map"})
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return (
                response.read(),
                response.headers.get("Content-Type", "application/octet-stream"),
                response.headers.get("Content-Encoding"),  # tiles often come gzipped
            )
    except Exception as e:
        raise RuntimeError(f"HTTP request failed: {e}")


def parse_predictions(data):
    """Turns an Ola autocomplete response into a short list for the app."""
    out = []
    for p in (data or {}).get("predictions", []) or []:
        sf = p.get("structured_formatting") or {}
        loc = ((p.get("geometry") or {}).get("location")) or {}
        out.append({
            "place_id": p.get("place_id"),
            "name": sf.get("main_text") or (p.get("description") or "").split(",")[0],
            "address": p.get("description") or "",
            "lat": loc.get("lat"),
            "lon": loc.get("lng"),
            # Ola sends the distance from the "location" we gave when it knows it
            "distance_m": p.get("distance_meters"),
        })
    return out


def search_places(text, lat=None, lon=None, http_get=None, radius_m=50000):
    key = _api_key()
    http_get = http_get or _http_get
    params = {"input": text, "api_key": key}
    if lat is not None and lon is not None:
        # only places within radius_m (50 km) of the rider
        params["location"] = f"{lat},{lon}"
        params["radius"] = radius_m
        params["strictbounds"] = "true"
    url = f"{BASE}/places/v1/autocomplete?" + urllib.parse.urlencode(params)
    return parse_predictions(http_get(url, {"X-Request-Id": "matchway-search"}))


def parse_place_details(data):
    result = (data or {}).get("result") or {}
    loc = ((result.get("geometry") or {}).get("location")) or {}
    if loc.get("lat") is None or loc.get("lng") is None:
        raise ValueError("Place has no coordinates")
    return {
        "name": result.get("name") or "",
        "address": result.get("formatted_address") or "",
        "lat": loc["lat"],
        "lon": loc["lng"],
    }


def place_details(place_id, http_get=None):
    key = _api_key()
    http_get = http_get or _http_get
    params = {"place_id": place_id, "api_key": key}
    url = f"{BASE}/places/v1/details?" + urllib.parse.urlencode(params)
    return parse_place_details(http_get(url, {"X-Request-Id": "matchway-details"}))


NEAR_M = 25  # a place further than this from the pin is shown as "Near <place>"


def _result_distance_m(result, lat, lon):
    """How far a reverse-geocode result is from the pin, in metres (None if unknown)."""
    loc = ((result.get("geometry") or {}).get("location")) or {}
    if loc.get("lat") is not None and loc.get("lng") is not None:
        return distance_km(lat, lon, loc["lat"], loc["lng"]) * 1000
    d = result.get("distance_meters")
    return float(d) if d is not None else None


def best_reverse_result(data, lat, lon):
    """Picks the Ola result closest to the pin (not just the first one), so moving the
    pin a little changes the place name. Returns {name, address, label, distance_m}."""
    results = (data or {}).get("results") or []
    if not results:
        return {"name": "", "address": "", "label": "", "distance_m": None}

    scored = [(_result_distance_m(r, lat, lon), i, r) for i, r in enumerate(results)]
    known = [t for t in scored if t[0] is not None]
    d, _, best = min(known, key=lambda t: (t[0], t[1])) if known else (None, 0, results[0])

    address = best.get("formatted_address", "") or ""
    name = (best.get("name") or address.split(",")[0]).strip()
    label = name
    if d is not None and d > NEAR_M and name:
        label = f"Near {name}"       # the pin is not on that building
    return {"name": name, "address": address, "label": label,
            "distance_m": None if d is None else round(d)}


def reverse_place(lat, lon, http_get=None):
    """Coordinates -> the closest named place and address."""
    key = _api_key()
    http_get = http_get or _http_get
    params = {"latlng": f"{lat},{lon}", "api_key": key}
    url = f"{BASE}/places/v1/reverse-geocode?" + urllib.parse.urlencode(params)
    data = http_get(url, {"X-Request-Id": "matchway-reverse"})
    return best_reverse_result(data, lat, lon)


def reverse_geocode(lat, lon, http_get=None):
    """Coordinates -> a readable address (used for 'Current location')."""
    return reverse_place(lat, lon, http_get)["address"]


def decode_polyline(encoded):
    """Decodes a Google-style encoded polyline (5 decimal places) by hand.

    Returns [[lat, lon], ...]. Empty input gives []. Raises ValueError for
    anything malformed, so a damaged string never turns into wrong points.
    """
    if encoded is None:
        return []
    if not isinstance(encoded, str):
        raise ValueError("Bad polyline: not a string")
    points = []
    index = lat = lon = 0
    n = len(encoded)
    while index < n:
        for which in (0, 1):
            shift = result = 0
            while True:
                if index >= n:
                    raise ValueError("Bad polyline: cut off")
                b = ord(encoded[index]) - 63
                index += 1
                if not 0 <= b <= 63:
                    raise ValueError("Bad polyline: invalid character")
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
                if shift >= 30:      # a real coordinate never needs more than 6 chunks
                    raise ValueError("Bad polyline: number too long")
            delta = ~(result >> 1) if (result & 1) else (result >> 1)
            if which == 0:
                lat += delta
            else:
                lon += delta
        if abs(lat) > 90 * 100000 or abs(lon) > 180 * 100000:
            raise ValueError("Bad polyline: coordinate out of range")
        points.append([lat / 1e5, lon / 1e5])
    return points


def parse_route_line(data):
    if not data or data.get("status") not in ("SUCCESS", "OK", "ok"):
        raise ValueError("Routing failed or invalid response")
    try:
        route = data["routes"][0]
        leg = route["legs"][0]
        km = round(leg["distance"] / 1000.0, 2)
        minutes = round(leg["duration"] / 60.0, 2)
    except (KeyError, IndexError, TypeError) as e:
        raise ValueError(f"Missing expected route data: {e}")
    encoded = route.get("overview_polyline")
    if isinstance(encoded, dict):
        encoded = encoded.get("points")
    points = decode_polyline(encoded) if encoded else []
    return {"km": km, "minutes": minutes, "points": points}


def route_line(o_lat, o_lon, d_lat, d_lon, http_post=None):
    key = _api_key()
    http_post = http_post or _http_post
    params = {"origin": f"{o_lat},{o_lon}", "destination": f"{d_lat},{d_lon}", "api_key": key}
    url = f"{BASE}/routing/v1/directions?" + urllib.parse.urlencode(params)
    # Key already checked above, so a cache hit never skips the credential check.
    data = cached_directions(
        o_lat, o_lon, d_lat, d_lon,
        fetch=lambda: http_post(url, {"X-Request-Id": "matchway-route"}),
        validate=parse_route_line)
    return parse_route_line(data)
