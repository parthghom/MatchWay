# Standalone Ola Maps Directions diagnostic (Phase 1.2). Standard library only.
# Run from the matchway-backend folder, e.g.:
#   python scripts\ola_routing_diagnostic.py --confirmed ^
#       --origin "LAT,LNG" --dest "LAT,LNG" --via "LAT,LNG" --via "LAT,LNG" --via "LAT,LNG"
# Coordinates MUST be ones you checked yourself (e.g. the pin on a map). The script never
# geocodes or picks a search result on its own. Optional helper: --lookup "text" prints
# candidate places only (1 request each, nothing chosen) so you can pick coordinates yourself.
# Needs OLA_MAPS_API_KEY in the environment or matchway-backend\.env. The key is never printed
# or saved. Sanitized responses go to tests\fixtures\ola\phase12\. Directions budget: 6 requests.
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.dirname(HERE)
sys.path.insert(0, BACKEND)

from app.engine.fare import distance_km            # existing haversine helper

BASE = "https://api.olamaps.io"
DIRECTIONS = BASE + "/routing/v1/directions"
OUT = os.path.join(BACKEND, "tests", "fixtures", "ola", "phase12")
MAX_REQUESTS = 6

_count = 0
_key = None


def load_key():
    global _key
    key = os.environ.get("OLA_MAPS_API_KEY")
    env_path = os.path.join(BACKEND, ".env")
    if not key and os.path.exists(env_path):
        with open(env_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("OLA_MAPS_API_KEY="):
                    key = line.split("=", 1)[1].strip().strip('"').strip("'")
    if not key:
        sys.exit("OLA_MAPS_API_KEY not found in environment or matchway-backend\\.env")
    _key = key


def scrub(obj):
    if isinstance(obj, dict):
        return {k: scrub(v) for k, v in obj.items() if k.lower() not in ("api_key", "authorization")}
    if isinstance(obj, list):
        return [scrub(v) for v in obj]
    if isinstance(obj, str):
        s = obj.replace(_key, "REDACTED") if _key else obj
        if _key:
            s = s.replace(urllib.parse.quote(_key, safe=""), "REDACTED").replace(urllib.parse.quote_plus(_key), "REDACTED")
        if "api_key=" in s:
            s = "&".join(p for p in urllib.parse.unquote(s).replace("?", "&").split("&") if not p.startswith("api_key="))
        return s
    return obj


def http_post(label, params):
    """One POST to Directions (list values are sent as repeated parameters)."""
    global _count
    if _count >= MAX_REQUESTS:
        sys.exit("Request cap reached; stopping to protect quota.")
    _count += 1
    url = DIRECTIONS + "?" + urllib.parse.urlencode({**params, "api_key": _key}, doseq=True)
    req = urllib.request.Request(url, method="POST", headers={"X-Request-Id": "matchway-diagnostic"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            status, body = r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        status, body = e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        status, body = None, f"transport error: {type(e).__name__}"
    try:
        parsed = json.loads(body)
    except Exception:
        parsed = {"_non_json_body": (body or "")[:300]}
    rec = scrub({"label": label, "request": {"method": "POST", "path": "/routing/v1/directions", "params": params},
                 "http_status": status, "response": parsed})
    print(f"[{_count}/{MAX_REQUESTS}] {label}: HTTP {status}")
    return rec


def save(name, rec):
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, name + ".json"), "w", encoding="utf-8") as f:
        json.dump(scrub(rec), f, indent=2, ensure_ascii=False)


# ---------- analysis ----------

def decode(encoded, factor):
    pts, i, lat, lon, n = [], 0, 0, 0, len(encoded)
    try:
        while i < n:
            for w in (0, 1):
                shift = res = 0
                while True:
                    b = ord(encoded[i]) - 63
                    i += 1
                    res |= (b & 0x1F) << shift
                    shift += 5
                    if b < 0x20:
                        break
                d = ~(res >> 1) if res & 1 else res >> 1
                if w == 0:
                    lat += d
                else:
                    lon += d
            pts.append((lat / factor, lon / factor))
    except IndexError:
        return None
    return pts


def poly_string(v):
    return v.get("points") if isinstance(v, dict) else v if isinstance(v, str) else None


def decode_near(enc, ref):
    """Decodes at 1e5 and 1e6; keeps the one that lands within 1 degree of ref."""
    for name, f in (("polyline5", 1e5), ("polyline6", 1e6)):
        pts = decode(enc, f)
        if pts and all(abs(p[0] - ref[0]) < 1 and abs(p[1] - ref[1]) < 1 for p in pts):
            return name, pts
    return None, None


def parse_readable(text):
    """'1 hr 5 mins' -> seconds; '11.7 km' / '850 m' -> metres. None if not understood."""
    if not isinstance(text, str):
        return None
    t = text.lower()
    m = re.fullmatch(r"\s*([\d.,]+)\s*(km|m|kilometers?|meters?|metres?)\s*", t)
    if m:
        v = float(m.group(1).replace(",", ""))
        return ("m", v * 1000 if m.group(2).startswith("k") else v)
    secs, found = 0, False
    for num, unit in re.findall(r"(\d+)\s*(day|d|hour|hr|h|minute|min|m|second|sec|s)", t):
        mult = {"d": 86400, "day": 86400, "h": 3600, "hr": 3600, "hour": 3600,
                "m": 60, "min": 60, "minute": 60, "s": 1, "sec": 1, "second": 1}[unit]
        secs += int(num) * mult
        found = True
    return ("s", secs) if found else None


def leg_report(route):
    rows = []
    for i, leg in enumerate(route.get("legs") or []):
        row = {"leg": i, "keys": list(leg), "step_count": len(leg.get("steps") or [])}
        for f in ("distance", "duration"):
            v = leg.get(f)
            row[f] = v
            row[f + "_type"] = type(v).__name__
        for k, v in leg.items():
            if k.startswith("readable"):
                row[k] = v
        d, t = parse_readable(leg.get("readable_distance")), parse_readable(leg.get("readable_duration"))
        if d and isinstance(leg.get("distance"), (int, float)):
            row["distance_check"] = f"readable={d[1]:.0f} m vs distance={leg['distance']} -> ratio {leg['distance'] / d[1]:.3f}" if d[1] else "n/a"
        if t and isinstance(leg.get("duration"), (int, float)):
            row["duration_check"] = f"readable={t[1]} s vs duration={leg['duration']} -> ratio {leg['duration'] / t[1]:.3f}" if t[1] else "n/a"
        rows.append(row)
    return rows


def step_report(route, ref):
    steps = [s for leg in (route.get("legs") or []) for s in (leg.get("steps") or [])]
    if not steps:
        return {"steps": 0}
    s0 = steps[0]
    out = {"steps": len(steps), "step_keys": {k: type(v).__name__ for k, v in s0.items()}}
    geo = [k for k in s0 if any(x in k.lower() for x in ("poly", "geom"))]
    out["geometry_fields"] = geo
    for k in geo:
        enc = poly_string(s0[k])
        if enc:
            enc_name, pts = decode_near(enc, ref)
            out["geometry_" + k] = {"encoding": enc_name, "points_in_first_step": len(pts or [])}
    words = ("name", "road", "instruction", "street", "ref", "class", "highway", "type", "maneuver")
    out["name_or_road_like_fields"] = sorted(k for k in s0 if any(w in k.lower() for w in words))
    out["first_step_sample"] = {k: v for k, v in s0.items() if not (isinstance(v, (dict, list)) and len(json.dumps(v)) > 200)}
    out["all_step_keys"] = sorted({k for step in steps for k in step})
    out["all_road_like_fields"] = sorted({k for step in steps for k in step if any(w in k.lower() for w in words)})
    out["leg_geometry_coverage"] = []
    for i, leg in enumerate(route.get("legs") or []):
        ls = leg.get("steps") or []
        decoded = []
        for step in ls:
            pts = None
            for k, v in step.items():
                if "poly" in k.lower() or "geom" in k.lower():
                    enc = poly_string(v)
                    if isinstance(enc, str) and enc:
                        _, pts = decode_near(enc, ref)
                        if pts:
                            break
            decoded.append(pts)
        gaps = [round(distance_km(*a[-1], *b[0])*1000) for a,b in zip(decoded, decoded[1:]) if a and b]
        out["leg_geometry_coverage"].append({"leg": i, "leg_geometry_fields": [k for k in leg if "poly" in k.lower() or "geom" in k.lower()], "steps": len(ls), "decoded_steps": sum(bool(p) for p in decoded), "step_join_gaps_m": gaps, "all_steps_decoded": bool(ls) and all(decoded)})
    return out


def waypoint_check(route, origin, dest, vias):
    """Legs vs waypoints, and whether the line passes each waypoint in order."""
    legs = route.get("legs") or []
    out = {"expected_legs": len(vias) + 1, "actual_legs": len(legs)}
    enc = poly_string(route.get("overview_polyline"))
    if enc:
        name, pts = decode_near(enc, origin)
        out["overview_encoding"] = name
        if pts:
            idxs = []
            for v in vias:
                dists = [(distance_km(*p, *v) * 1000, i) for i, p in enumerate(pts)]
                m, i = min(dists)
                out.setdefault("closest_to_waypoint_m", []).append(round(m))
                idxs.append(i)
            out["waypoints_visited_in_order"] = all(a < b for a, b in zip(idxs, idxs[1:]))
    targets = [origin, *vias, dest]
    endpoint_errors = []
    for i, leg in enumerate(legs):
        if i + 1 >= len(targets):
            break
        for field, target in (("start_location", targets[i]), ("end_location", targets[i+1])):
            loc = leg.get(field) or {}
            try:
                endpoint_errors.append(round(distance_km(float(loc["lat"]), float(loc["lng"]), *target) * 1000))
            except (KeyError, TypeError, ValueError):
                endpoint_errors.append(None)
    out["leg_endpoint_errors_m"] = endpoint_errors
    out["leg_endpoints_match"] = len(legs) == len(targets)-1 and len(endpoint_errors) == 2*len(legs) and all(x is not None and x < 300 for x in endpoint_errors)
    out["legs_sum_distance"] = sum(l.get("distance", 0) for l in legs if isinstance(l.get("distance"), (int, float)))
    return out


def traffic_like(o, path=""):
    hits = []
    if isinstance(o, dict):
        for k, v in o.items():
            p = f"{path}.{k}" if path else k
            if "traffic" in k.lower():
                hits.append(p)
            hits += traffic_like(v, p)
    elif isinstance(o, list) and o:
        hits += traffic_like(o[0], path + "[0]")
    return hits


def first_route(rec):
    r = rec["response"]
    routes = r.get("routes") if rec.get("http_status") == 200 and isinstance(r, dict) and r.get("status") in ("SUCCESS", "OK") else None
    return routes[0] if routes else None


def parse_ll(s):
    try:
        a, b = [float(x) for x in s.split(",")]
    except ValueError:
        sys.exit(f"Bad coordinate {s!r}; use LAT,LNG, e.g. 18.5204,73.8567")
    if not (6 < a < 38 and 68 < b < 98):
        sys.exit(f"{s!r} is outside India; check lat/lng order")
    return a, b


def lookup(texts):
    """Prints candidates only. Never chooses. 1 request per text."""
    from app.services import ola_places
    os.environ["OLA_MAPS_API_KEY"] = _key
    for t in texts:
        print(f"\nCandidates for {t!r} (YOU choose; verify on a map):")
        for c in ola_places.search_places(t)[:5]:
            print(f"  - {c['name']} | {c['address'][:80]} | {c['lat']},{c['lon']}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--origin"); ap.add_argument("--dest")
    ap.add_argument("--via", action="append", default=[], help="repeat for each waypoint (use 3 for a 4-passenger test)")
    ap.add_argument("--confirmed", action="store_true", help="you confirm all coordinates were checked by you")
    ap.add_argument("--lookup", action="append", help="print candidate places for this text; no directions run")
    args = ap.parse_args()
    load_key()
    if args.lookup:
        return lookup(args.lookup)
    if not (args.origin and args.dest and args.via):
        sys.exit("Need --origin, --dest and at least one --via (use 3 for the four-passenger test).")
    if not args.confirmed:
        sys.exit("Add --confirmed once you have checked every coordinate yourself. Nothing was sent.")
    o, d = parse_ll(args.origin), parse_ll(args.dest)
    vias = [parse_ll(v) for v in args.via]
    fmt = lambda p: f"{p[0]},{p[1]}"
    print("Using confirmed coordinates:")
    print("  origin", o); [print("  via   ", v) for v in vias]; print("  dest  ", d)
    report = {"requests_used": 0, "waypoint_syntax_attempts": []}

    # R1: baseline (also shows steps, readable_*, per-step fields)
    base = http_post("baseline origin->dest", {"origin": fmt(o), "destination": fmt(d)})
    save("baseline", base)
    r0 = first_route(base)
    if not r0:
        report["error"] = "baseline returned no routes"; return finish(report)
    report["baseline_route_keys"] = {k: type(v).__name__ for k, v in r0.items()}
    report["baseline_legs"] = leg_report(r0)
    report["baseline_steps"] = step_report(r0, o)
    report["traffic_like_fields"] = traffic_like(base["response"])

    # R2-R4: multi-waypoint syntaxes, stop at the first that yields len(vias)+1 legs
    values = [("pipe", "|".join(fmt(v) for v in vias)),
              ("repeated_param", [fmt(v) for v in vias]),
              ("semicolon", ";".join(fmt(v) for v in vias))]
    if len(vias) == 1:
        values = [("single", fmt(vias[0]))]          # only the documented single-waypoint form
    winner, wrec = None, None
    for name, val in values:
        rec = http_post(f"waypoints syntax={name} ({len(vias)} via)", {"origin": fmt(o), "destination": fmt(d), "waypoints": val})
        save("waypoints_" + name, rec)
        rt = first_route(rec)
        check = waypoint_check(rt, o, d, vias) if rt else {"error": "no routes", "http": rec["http_status"]}
        report["waypoint_syntax_attempts"].append({"syntax": name, "param_value_shape": "|".join(["lat,lng"] * len(vias)) if name == "pipe" else name,
                                                   "http": rec["http_status"], **check})
        if rt and check["actual_legs"] == check["expected_legs"] and check.get("waypoints_visited_in_order") is True and len(check.get("closest_to_waypoint_m", [])) == len(vias) and all(m < 300 for m in check["closest_to_waypoint_m"]) and check.get("leg_endpoints_match") is True:
            winner, wrec = name, rec
            break
    report["verified_waypoint_syntax"] = winner or "NONE of the tried syntaxes produced the expected legs"
    if wrec:
        wr = first_route(wrec)
        report["waypoint_legs"] = leg_report(wr)
        report["waypoint_steps"] = step_report(wr, o)

    # R5 (only if the baseline had no steps): ask for steps explicitly
    if report["baseline_steps"].get("steps") == 0 and _count < MAX_REQUESTS:
        st = http_post("steps=true", {"origin": fmt(o), "destination": fmt(d), "steps": "true"})
        save("steps_true", st)
        rt = first_route(st)
        report["steps_true"] = step_report(rt, o) if rt else {"error": "no routes"}
        report["steps_true_changed_vs_baseline"] = st["response"] != base["response"]
    report["main_road_preference"] = "not tested: no official parameter documented"
    finish(report)


def finish(report):
    report["requests_used"] = _count
    save("report", report)
    print("\n===== REPORT (no credentials) =====")
    print(json.dumps(scrub(report), indent=2, ensure_ascii=False, default=str))
    print(f"\nSaved in {OUT}. Send back the whole folder (tests\\fixtures\\ola\\phase12).")


if __name__ == "__main__":
    main()
