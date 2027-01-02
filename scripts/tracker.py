#!/usr/bin/env python3
"""
Milo's Car Hunter — Permanent Archive Tracker, Hard-Skip Validator, NHTSA Auditor & Site Data Builder.

Usage:
    python3 scripts/tracker.py batch runs/YYYY-MM-DD.json "Short run summary"
    python3 scripts/tracker.py rebuild
"""

import csv
import datetime
import json
import math
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from io import BytesIO

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "config.json")
DATA_DIR = os.path.join(ROOT, "data")
PHOTOS_DIR = os.path.join(ROOT, "photos")
INVENTORY_PATH = os.path.join(DATA_DIR, "inventory.json")
RUNS_PATH = os.path.join(DATA_DIR, "runs.json")
DASHBOARD_DATA_PATH = os.path.join(DATA_DIR, "dashboard_data.js")
WATCHLIST_CSV = os.path.join(ROOT, "watchlist.csv")
REPORT_MD = os.path.join(ROOT, "REPORT.md")

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)
        f.write("\n")


def estimate_road_miles(lat1, lng1, lat2, lng2):
    """Estimate driving distance in miles using Haversine * 1.18 road factor."""
    if None in (lat1, lng1, lat2, lng2):
        return None
    r = 3958.8
    p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
    dp = math.radians(float(lat2) - float(lat1))
    dl = math.radians(float(lng2) - float(lng1))
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    straight = 2 * r * math.asin(min(1.0, math.sqrt(a)))
    if straight < 2.0:
        return max(1, int(round(straight)))
    return int(round(straight * 1.18))


def resolve_city_coords(car, cfg):
    """Return (lat, lng) for a vehicle from explicit coords or config.json city_coords."""
    if car.get("lat") is not None and car.get("lng") is not None:
        return float(car["lat"]), float(car["lng"])
    city = (car.get("city") or "").strip()
    state = (car.get("state") or "MO").strip().upper()
    coords_map = (cfg or {}).get("city_coords") or {}
    key = f"{city}, {state}"
    if key in coords_map:
        return float(coords_map[key][0]), float(coords_map[key][1])
    key_lower = key.lower()
    for k, v in coords_map.items():
        if k.lower() == key_lower:
            return float(v[0]), float(v[1])
    return None, None


def is_iihs_target_model(car, cfg=None):
    """Check whether (make, model, year) matches Milo's qualifying IIHS Teen target models (min year or newer)."""
    make = (car.get("make") or "").strip().lower()
    model = (car.get("model") or "").strip().lower()
    year = int(car.get("year") or 0)
    targets = (cfg or {}).get("target_models") or []
    for t in targets:
        t_make = (t.get("make") or "").strip().lower()
        t_model = (t.get("model") or "").strip().lower()
        t_years = t.get("years") or []
        if make == t_make and (model == t_model or t_model in model) and t_years and year >= min(t_years):
            return True
    return False


def evaluate_milo_rules(car, vpic=None, cfg=None):
    """Evaluate Milo's strict rules and return (meets_all: bool, reasons: list[str], iihs_match: bool)."""
    make = (car.get("make") or "").strip().lower()
    model = (car.get("model") or "").strip().lower()
    trim = (car.get("trim") or "").strip().lower()
    body = (car.get("body") or "").strip().lower()
    engine = (car.get("engine") or "").strip().lower()
    year = int(car.get("year") or 0)
    mileage = int(car.get("mileage") or 0)

    reasons = []
    if mileage >= 100000:
        reasons.append(f"Mileage {mileage:,} >= 100,000")
    if make == "kia":
        reasons.append("Hard skip: No Kia")
    if make == "nissan":
        if year < 2020:
            reasons.append(f"Hard skip: Pre-2020 Nissan ({year})")
        if any(bad in model for bad in ["versa", "kicks", "rogue", "juke"]):
            reasons.append(f"Hard skip: Nissan {car.get('model')} excluded")
        vpic_turbo = ((vpic or {}).get("turbo") or "").lower()
        vpic_disp = str((vpic or {}).get("engine_l") or "")
        if "vc-turbo" in trim or "vc-turbo" in engine or "2.0t" in trim or "2.0t" in engine or "1.5t" in engine:
            reasons.append("Hard skip: Nissan VC-Turbo engine (recalls 25V-437 & 26V-081)")
        if model == "altima" and ("yes" in vpic_turbo or vpic_disp.startswith("2.0") or vpic_disp == "2"):
            reasons.append("Hard skip: Nissan Altima 2.0T VC-Turbo detected via NHTSA VIN decode")
    if make == "honda" and "civic" in model and 2019 <= year <= 2021:
        reasons.append(f"Hard skip: {year} Honda Civic (LaneWatch only, no dual-side BSM)")
    if make == "honda" and "cr-v" in model and (trim == "lx" or trim.startswith("lx ")):
        reasons.append("Hard skip: Honda CR-V LX (no dual-side BSM)")
    if make == "toyota" and "corolla" in model and "hatch" not in model and "hatch" not in body and year == 2020:
        reasons.append("Hard skip: 2020 Toyota Corolla Sedan (no Android Auto)")
    if make == "toyota" and "camry" in model and year == 2019:
        reasons.append("Hard skip: 2019 Toyota Camry (no Android Auto)")
    if make == "toyota" and "rav4" in model and year == 2019:
        reasons.append("Hard skip: 2019 Toyota RAV4 (no Android Auto)")
    if not car.get("bsm_verified", False):
        reasons.append("Dual-side BSM not verified")
    if not car.get("android_auto_verified", False):
        reasons.append("Android Auto not verified")

    iihs_match = is_iihs_target_model(car, cfg) if cfg else bool(
        str(car.get("iihs_tier") or "").lower() in ("best choice", "good choice", "top safety pick")
    )
    if not iihs_match:
        reasons.append("Not on approved IIHS Teen / Top Safety Pick list")

    return len(reasons) == 0, reasons, iihs_match


def validate_hard_skips(car, vpic=None):
    """Return (ok: bool, reason: str) enforcing all user hard-skip rules for strict Milo sweeps."""
    # Default bsm/android_auto to True for legacy Milo batch items where omitted
    tmp = dict(car)
    tmp.setdefault("bsm_verified", True)
    tmp.setdefault("android_auto_verified", True)
    ok, reasons, _ = evaluate_milo_rules(tmp, vpic=vpic, cfg=None)
    # Ignore the iihs_match check when cfg is None if iihs_tier wasn't explicitly set to non-IIHS
    filtered = [r for r in reasons if r != "Not on approved IIHS Teen / Top Safety Pick list"]
    if filtered:
        return False, filtered[0]
    return True, "OK"


def nhtsa_decode_vin(vin):
    """Decode a single VIN via public NHTSA vPIC API (with retry on transient errors)."""
    url = f"https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValues/{urllib.parse.quote(vin)}?format=json"
    last_err = None
    for attempt in range(3):
        req = urllib.request.Request(url, headers={"User-Agent": "KC-Car-Hunter/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.loads(r.read().decode("utf-8"))
            row = (data.get("Results") or [{}])[0]
            return {
                "year": row.get("ModelYear", ""),
                "make": row.get("Make", ""),
                "model": row.get("Model", ""),
                "trim": row.get("Trim", ""),
                "body": row.get("BodyClass", ""),
                "drive": row.get("DriveType", ""),
                "engine_l": row.get("DisplacementL", ""),
                "cylinders": row.get("EngineCylinders", ""),
                "turbo": row.get("Turbo", "") or "No",
                "fuel": row.get("FuelTypePrimary", ""),
                "plant": ", ".join(p for p in [row.get("PlantCity", ""), row.get("PlantCountry", "")] if p),
                "bsm_vpic": row.get("BlindSpotMon", ""),
                "fcw_vpic": row.get("ForwardCollisionWarning", ""),
                "aeb_vpic": row.get("CIB", ""),
                "checked_at": datetime.date.today().isoformat(),
            }
        except Exception as e:
            last_err = e
            time.sleep(1.0 * (attempt + 1))
    return {"error": str(last_err), "checked_at": datetime.date.today().isoformat()}


def nhtsa_recalls(year, make, model):
    """Query public NHTSA Recalls API for (year, make, model)."""
    # NHTSA uses "Corolla" for Corolla Hatchback and "Camry" or "Camry Hybrid"
    q_model = model
    if model.lower() == "corolla hatchback":
        q_model = "Corolla Hatchback"
    elif model.lower() == "camry hybrid":
        q_model = "Camry Hybrid"
    url = (
        f"https://api.nhtsa.gov/recalls/recallsByVehicle"
        f"?make={urllib.parse.quote(make)}&model={urllib.parse.quote(q_model)}&modelYear={int(year)}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "KC-Car-Hunter/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8"))
        return _parse_recalls(data)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        if e.code == 400 and '"Count":0' in body:
            return []
        return [{"campaign": "CHECK-NHTSA", "component": "Lookup Note", "summary": f"HTTP {e.code}", "remedy": "Check nhtsa.gov/recalls by VIN", "date": ""}]
    except Exception as e:
        return [{"campaign": "CHECK-NHTSA", "component": "Lookup Note", "summary": str(e), "remedy": "Check nhtsa.gov/recalls by VIN", "date": ""}]


def _parse_recalls(data):
    out = []
    for item in data.get("results", []):
        out.append({
            "campaign": item.get("NHTSACampaignNumber", ""),
            "component": item.get("Component", ""),
            "summary": (item.get("Summary", "") or "").strip(),
            "remedy": (item.get("Remedy", "") or "").strip(),
            "date": item.get("ReportReceivedDate", ""),
        })
    return out


def fetch_and_compress_photo(vin, photo_url):
    """Download and compress a vehicle photo to photos/<VIN>.jpg (640x426 JPEG)."""
    os.makedirs(PHOTOS_DIR, exist_ok=True)
    rel_path = f"photos/{vin}.jpg"
    abs_path = os.path.join(ROOT, rel_path)
    if os.path.exists(abs_path) and os.path.getsize(abs_path) > 4000:
        return rel_path
    if not photo_url:
        return None
    try:
        from PIL import Image
        req = urllib.request.Request(photo_url, headers={"User-Agent": UA, "Accept": "image/jpeg,image/webp,image/*,*/*"})
        with urllib.request.urlopen(req, timeout=12) as r:
            raw = r.read()
        im = Image.open(BytesIO(raw)).convert("RGB")
        tw, th = 640, 426
        scale = max(tw / im.width, th / im.height)
        im = im.resize((int(round(im.width * scale)), int(round(im.height * scale))), Image.Resampling.LANCZOS)
        left, top = (im.width - tw) // 2, (im.height - th) // 2
        im = im.crop((left, top, left + tw, top + th))
        im.save(abs_path, "JPEG", quality=78, optimize=True, progressive=True)
        return rel_path
    except Exception as e:
        print(f"  [photo-warn] {vin}: {e}")
        return None


def calc_otd(car, cfg):
    """Calculate default Lee's Summit MO 64086 Out-The-Door price."""
    otd_cfg = cfg["otd_defaults"]
    base_price = float(car.get("base_price") or car.get("list_price") or 0)
    doc_fee = car.get("dealer_admin_fee")
    if doc_fee is None:
        doc_fee = otd_cfg["default_doc_fee"]
    else:
        doc_fee = float(doc_fee)
    # MO DMV sales tax (8.6% in Lee's Summit 64086) is paid on purchase price
    tax = round(base_price * otd_cfg["mo_sales_tax_rate"])
    # $85 title/plates; $97 if MO safety or KS-to-MO ID/OD inspection needed
    state = (car.get("state") or "MO").upper()
    needs_insp = (state != "MO") or ((datetime.date.today().year - int(car.get("year") or 2022)) >= 10)
    title_reg = otd_cfg["title_plates_with_inspection"] if needs_insp else otd_cfg["title_plates_base"]
    est_otd = round(base_price + doc_fee + tax + title_reg)
    return {
        "base_price": round(base_price),
        "doc_fee": round(doc_fee),
        "mo_tax_86": tax,
        "title_reg": title_reg,
        "needs_inspection": needs_insp,
        "est_otd": est_otd,
    }


def compute_value_score(car):
    """Heuristic 0-100 Teen Car Value Score balancing OTD price, mileage, model year, safety tier, MPG & recalls."""
    otd = car.get("est_otd", 25000)
    miles = car.get("mileage", 60000)
    year = car.get("year", 2021)
    hwy = car.get("mpg_hwy", 34)
    recalls = len(car.get("nhtsa_recalls") or [])
    iihs = (car.get("iihs_tier") or "Good Choice").lower()

    score = 72.0
    # Budget friendliness (lower OTD = higher score)
    score += max(-18, min(18, (24500 - otd) / 550.0))
    # Lower mileage bonus
    score += max(-10, min(12, (55000 - miles) / 4500.0))
    # Newer year bonus
    score += (year - 2021) * 1.6
    # IIHS Best Choice bonus
    if "best" in iihs:
        score += 4.5
    # Fuel efficiency bonus
    score += max(-3, min(6, (hwy - 33) * 0.45))
    # Zero recalls bonus / multi-recall gentle penalty
    if recalls == 0:
        score += 3.0
    elif recalls >= 4:
        score -= 2.5
    if car.get("one_owner"):
        score += 2.0
    if car.get("cpo"):
        score += 2.0
    if car.get("price_drop_amount", 0) > 0:
        score += 2.0
    return int(round(max(45, min(99, score))))


def rebuild_outputs(inventory, runs, cfg):
    """Regenerate watchlist.csv, REPORT.md, and data/dashboard_data.js."""
    homes = {h["id"]: h for h in (cfg.get("home_locations") or [])}
    ls_home = homes.get("lees_summit", {"lat": 38.9108, "lng": -94.3822})
    nv_home = homes.get("nevada_mo", {"lat": 37.8392, "lng": -94.3547})

    # Recompute OTD, coordinates, multi-home distances, Milo rule flags, and value score for every archived car
    for car in inventory:
        otd_info = calc_otd(car, cfg)
        car["est_otd"] = otd_info["est_otd"]
        car["otd_breakdown"] = otd_info
        car["value_score"] = compute_value_score(car)

        lat, lng = resolve_city_coords(car, cfg)
        if lat is not None and lng is not None:
            car["lat"] = round(lat, 4)
            car["lng"] = round(lng, 4)
            if not car.get("distance_mi"):
                car["distance_mi"] = estimate_road_miles(ls_home["lat"], ls_home["lng"], lat, lng) or 0
            car["distance_nevada_mi"] = estimate_road_miles(nv_home["lat"], nv_home["lng"], lat, lng)
        else:
            car.setdefault("distance_nevada_mi", None)

        meets_milo, rule_notes, iihs_match = evaluate_milo_rules(car, vpic=car.get("nhtsa_decode"), cfg=cfg)
        car["meets_milo_rules"] = meets_milo
        car["milo_rule_notes"] = rule_notes
        car["is_iihs_target"] = iihs_match
        if meets_milo:
            car["search_profile"] = "milo"
        elif not car.get("search_profile"):
            car["search_profile"] = "budget"

    # Sort archive by est_otd ascending
    inventory.sort(key=lambda c: (c.get("status") == "sold", c.get("est_otd", 999999)))
    save_json(INVENTORY_PATH, inventory)
    save_json(RUNS_PATH, runs)

    # 1. Generate data/dashboard_data.js
    payload = {
        "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "config": cfg,
        "runs": runs,
        "vehicles": inventory,
    }
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(DASHBOARD_DATA_PATH, "w", encoding="utf-8") as f:
        f.write("window.CAR_HUNTER_DATA = ")
        json.dump(payload, f, separators=(",", ":"), ensure_ascii=False)
        f.write(";\n")

    # 2. Generate watchlist.csv
    fields = [
        "vin", "year", "make", "model", "trim", "body", "drivetrain", "mileage",
        "base_price", "dealer_admin_fee", "selling_price", "est_otd", "price_drop_amount",
        "mpg_city", "mpg_hwy", "exterior_color", "dealer", "city", "state", "distance_mi",
        "distance_nevada_mi", "iihs_tier", "meets_milo_rules", "search_profile",
        "nhtsa_recall_count", "one_owner", "cpo", "value_score",
        "first_seen", "last_seen", "status", "listing_url"
    ]
    with open(WATCHLIST_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for c in inventory:
            row = {k: c.get(k, "") for k in fields}
            row["nhtsa_recall_count"] = len(c.get("nhtsa_recalls") or [])
            w.writerow(row)

    # 3. Generate REPORT.md
    active = [c for c in inventory if c.get("status") != "sold"]
    milo_active = [c for c in active if c.get("meets_milo_rules", True)]
    budget_active = [c for c in active if not c.get("meets_milo_rules", True)]
    drops = [c for c in inventory if (c.get("price_drop_amount") or 0) > 0]
    top_value = sorted(milo_active, key=lambda c: (-c.get("value_score", 0), c.get("est_otd", 999999)))[:5]
    lowest_otd = sorted(milo_active, key=lambda c: c.get("est_otd", 999999))[:5]
    latest_run = runs[-1] if runs else {}

    lines = [
        "# Milo's Car Hunter — Market Archive Report",
        "",
        f"- **Last Updated:** {payload['generated_at']}",
        f"- **Live Dashboard:** {cfg['pages_url']}",
        f"- **Nevada, MO Under-$10K Preset:** {cfg['pages_url']}?profile=nevada",
        f"- **Total Unique Cars Archived (Never Deleted):** {len(inventory)} ({len(milo_active)} Milo Teen Rules · {len(budget_active)} Open/Budget)",
        f"- **Price Drops Tracked:** {len(drops)}",
        f"- **Latest Sweep:** {latest_run.get('date', 'N/A')} — {latest_run.get('summary', '')}",
        "",
        "## Top 5 Milo Teen Value Picks (Est. Lee's Summit 64086 OTD)",
        "",
        "| Score | Vehicle | Miles | Base Price | Dealer Fee | Est. 64086 OTD | Recalls | Dealer & City |",
        "|---:|---|---:|---:|---:|---:|---:|---|",
    ]
    for c in top_value:
        rec_n = len(c.get("nhtsa_recalls") or [])
        lines.append(
            f"| **{c['value_score']}** | [{c['year']} {c['make']} {c['model']} {c['trim']}]({c['listing_url']}) "
            f"| {c['mileage']:,} | ${c['base_price']:,} | ${c.get('dealer_admin_fee', 550):,} "
            f"| **${c['est_otd']:,}** | {rec_n} | {c['dealer']} ({c['city']}, {c['state']}) |"
        )

    lines += [
        "",
        "## Lowest Out-The-Door Prices — Milo Teen Rules (Lee's Summit 64086)",
        "",
        "| Vehicle | Miles | Est. 64086 OTD | MPG (City/Hwy) | IIHS Tier | VIN |",
        "|---|---:|---:|---|---|---|",
    ]
    for c in lowest_otd:
        lines.append(
            f"| {c['year']} {c['make']} {c['model']} {c['trim']} | {c['mileage']:,} "
            f"| **${c['est_otd']:,}** | {c.get('mpg_city','-')}/{c.get('mpg_hwy','-')} | {c.get('iihs_tier','')} | `{c['vin']}` |"
        )

    if budget_active:
        lines += [
            "",
            f"## Open / Budget Archive — Nevada, MO & Surrounding ({len(budget_active)} Vehicles)",
            "",
            "| Vehicle | Miles | Base Price | Dealer & City | Dist. from Nevada | VIN |",
            "|---|---:|---:|---|---:|---|",
        ]
        for c in sorted(budget_active, key=lambda x: (x.get("base_price", 999999), x.get("distance_nevada_mi") or 999)):
            d_nv = f"{c['distance_nevada_mi']} mi" if c.get("distance_nevada_mi") is not None else "—"
            lines.append(
                f"| [{c['year']} {c['make']} {c['model']} {c['trim']}]({c['listing_url']}) | {c['mileage']:,} "
                f"| **${c['base_price']:,}** | {c['dealer']} ({c['city']}, {c['state']}) | {d_nv} | `{c['vin']}` |"
            )

    if drops:
        lines += [
            "",
            "## Tracked Price Drops & Dealer Discounts",
            "",
        ]
        for c in drops:
            lines.append(
                f"- **{c['year']} {c['make']} {c['model']} {c['trim']}** (`{c['vin']}`) — "
                f"**-${c['price_drop_amount']:,}** drop -> Est. OTD **${c['est_otd']:,}** ({c['dealer']}, {c['city']}, {c['state']})"
            )

    lines += [
        "",
        "## Full Archive (" + str(len(inventory)) + " Vehicles)",
        "",
        "| Year | Make / Model / Trim | Miles | Base Price | Est. OTD | Profile | City | VIN |",
        "|---:|---|---:|---:|---:|---|---|---|",
    ]
    for c in inventory:
        prof = "Milo Teen" if c.get("meets_milo_rules", True) else "Open/Budget"
        lines.append(
            f"| {c['year']} | {c['make']} {c['model']} {c['trim']} | {c['mileage']:,} "
            f"| ${c['base_price']:,} | ${c['est_otd']:,} | {prof} | {c['city']}, {c['state']} | `{c['vin']}` |"
        )

    with open(REPORT_MD, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def cmd_batch(batch_path, summary, allow_open=False):
    cfg = load_json(CONFIG_PATH, {})
    inventory = load_json(INVENTORY_PATH, [])
    runs = load_json(RUNS_PATH, [])
    batch = load_json(batch_path, [])

    today = datetime.date.today().isoformat()
    by_vin = {c["vin"].upper(): c for c in inventory}
    recall_cache = {}
    added = 0
    updated = 0
    price_drops = 0
    skipped = []

    for item in batch:
        vin = (item.get("vin") or "").strip().upper()
        if len(vin) != 17:
            skipped.append((vin, "Invalid VIN length"))
            continue

        item_profile = (item.get("search_profile") or "").strip().lower()
        is_open_item = allow_open or item_profile in ("budget", "open", "nevada", "nevada_budget")

        existing = by_vin.get(vin)
        vpic = (existing or {}).get("nhtsa_decode") or item.get("nhtsa_decode")
        if not vpic or "error" in vpic:
            print(f"Decoding VIN {vin} via NHTSA vPIC...")
            vpic = nhtsa_decode_vin(vin)
            time.sleep(0.1)

        if not is_open_item:
            ok, reason = validate_hard_skips(item, vpic)
            if not ok:
                skipped.append((vin, reason))
                continue

        yr = int(item["year"])
        mk = item["make"]
        md = item["model"]
        rkey = (yr, mk, md)
        if rkey not in recall_cache:
            if item.get("nhtsa_recalls") is not None:
                recall_cache[rkey] = item.get("nhtsa_recalls")
            elif existing and existing.get("nhtsa_recalls") is not None:
                recall_cache[rkey] = existing.get("nhtsa_recalls")
            else:
                print(f"Checking NHTSA recalls for {yr} {mk} {md}...")
                recall_cache[rkey] = nhtsa_recalls(yr, mk, md)
                time.sleep(0.12)
        recalls = recall_cache[rkey]

        # Photo download / compression (reuse local photo if already present)
        photo_rel = fetch_and_compress_photo(vin, item.get("photo_url"))
        if not photo_rel and os.path.exists(os.path.join(PHOTOS_DIR, f"{vin}.jpg")):
            photo_rel = f"photos/{vin}.jpg"

        base_price = int(round(float(item.get("base_price") or item.get("list_price") or 0)))
        if base_price <= 0:
            skipped.append((vin, "Missing base_price"))
            continue
        admin_fee = int(round(float(item.get("dealer_admin_fee") if item.get("dealer_admin_fee") is not None else cfg["otd_defaults"]["default_doc_fee"])))
        selling_price = int(round(float(item.get("selling_price") or (base_price + admin_fee))))

        default_verified = not is_open_item

        if existing:
            prev_price = existing.get("selling_price") or (existing.get("base_price", 0) + existing.get("dealer_admin_fee", 0))
            if selling_price < prev_price:
                drop = prev_price - selling_price
                existing["price_drop_amount"] = (existing.get("price_drop_amount") or 0) + drop
                existing["status"] = "price_drop"
                price_drops += 1
            elif existing.get("status") == "sold":
                existing["status"] = "active"
            hist = existing.setdefault("price_history", [])
            if not hist or hist[-1].get("selling_price") != selling_price:
                hist.append({"date": today, "base_price": base_price, "admin_fee": admin_fee, "selling_price": selling_price})
            existing.update({
                "base_price": base_price,
                "dealer_admin_fee": admin_fee,
                "selling_price": selling_price,
                "mileage": int(item.get("mileage", existing.get("mileage", 0))),
                "last_seen": today,
                "nhtsa_decode": vpic,
                "nhtsa_recalls": recalls,
                "listing_url": item.get("listing_url") or existing.get("listing_url"),
                "notes": item.get("notes") or existing.get("notes", ""),
            })
            if photo_rel:
                existing["photo"] = photo_rel
            updated += 1
        else:
            initial_drop = int(item.get("dealer_discount_noted") or 0)
            record = {
                "vin": vin,
                "year": yr,
                "make": mk,
                "model": md,
                "trim": item.get("trim", ""),
                "body": item.get("body", "Sedan"),
                "drivetrain": item.get("drivetrain", "FWD"),
                "mileage": int(item.get("mileage", 0)),
                "base_price": base_price,
                "dealer_admin_fee": admin_fee,
                "selling_price": selling_price,
                "price_drop_amount": initial_drop,
                "mpg_city": int(item.get("mpg_city") or 0),
                "mpg_hwy": int(item.get("mpg_hwy") or 0),
                "exterior_color": item.get("exterior_color", ""),
                "interior_color": item.get("interior_color", ""),
                "engine": item.get("engine", ""),
                "transmission": item.get("transmission", ""),
                "dealer": item.get("dealer", ""),
                "city": item.get("city", ""),
                "state": item.get("state", "MO"),
                "distance_mi": int(item.get("distance_mi") or 0),
                "corridor": item.get("corridor", "South / I-49 Corridor" if is_open_item else "KC Metro"),
                "iihs_tier": item.get("iihs_tier", "Budget Pick" if is_open_item else "Good Choice"),
                "bsm_verified": bool(item.get("bsm_verified", default_verified)),
                "android_auto_verified": bool(item.get("android_auto_verified", default_verified)),
                "bluetooth_verified": bool(item.get("bluetooth_verified", True)),
                "search_profile": item_profile or ("budget" if is_open_item else "milo"),
                "one_owner": bool(item.get("one_owner", False)),
                "cpo": bool(item.get("cpo", False)),
                "photo": photo_rel or "",
                "photo_type": item.get("photo_type", "exact_vin"),
                "listing_url": item.get("listing_url", ""),
                "notes": item.get("notes", ""),
                "nhtsa_decode": vpic,
                "nhtsa_recalls": recalls,
                "first_seen": today,
                "last_seen": today,
                "status": "price_drop" if initial_drop > 0 else "active",
                "price_history": [
                    {"date": today, "base_price": base_price, "admin_fee": admin_fee, "selling_price": selling_price}
                ],
            }
            inventory.append(record)
            by_vin[vin] = record
            added += 1
            if initial_drop > 0:
                price_drops += 1

    runs.append({
        "date": today,
        "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "summary": summary,
        "added": added,
        "updated": updated,
        "price_drops": price_drops,
        "skipped": len(skipped),
        "total_archived": len(inventory),
    })

    rebuild_outputs(inventory, runs, cfg)
    ensure_git_push_settings()
    print(f"\nBatch complete: +{added} added, {updated} updated, {price_drops} price drops, {len(skipped)} skipped. Total archived: {len(inventory)}")
    for vin, why in skipped:
        print(f"  SKIPPED {vin}: {why}")


def ensure_git_push_settings():
    """Set repo-local HTTP/1.1, postBuffer, and env-var credential helper for reliable automated pushes."""
    if not os.path.isdir(os.path.join(ROOT, ".git")):
        return
    for key, val in [("http.version", "HTTP/1.1"), ("http.postBuffer", "524288000")]:
        try:
            subprocess.run(
                ["git", "-C", ROOT, "config", "--local", key, val],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass
    if os.environ.get("KC_CAR_HUNTER_GH_TOKEN"):
        helper_key = "credential.https://github.com.helper"
        helper = (
            '!f() { [ "$1" = get ] && [ -n "${KC_CAR_HUNTER_GH_TOKEN:-}" ] && '
            'printf "username=x-access-token\\npassword=%s\\n" "$KC_CAR_HUNTER_GH_TOKEN"; }; f'
        )
        try:
            subprocess.run(
                ["git", "-C", ROOT, "config", "--local", "--replace-all", helper_key, ""],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            subprocess.run(
                ["git", "-C", ROOT, "config", "--local", "--add", helper_key, helper],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass


def cmd_rebuild():
    cfg = load_json(CONFIG_PATH, {})
    inventory = load_json(INVENTORY_PATH, [])
    runs = load_json(RUNS_PATH, [])
    rebuild_outputs(inventory, runs, cfg)
    ensure_git_push_settings()
    print(f"Rebuilt outputs for {len(inventory)} archived vehicles across {len(runs)} runs.")


def cmd_push(remote="origin", branch="main"):
    """Push commits to GitHub using $KC_CAR_HUNTER_GH_TOKEN if set, else default git auth."""
    ensure_git_push_settings()
    cmd = [
        "git",
        "-C",
        ROOT,
        "-c",
        "http.version=HTTP/1.1",
        "-c",
        "http.postBuffer=524288000",
    ]
    if os.environ.get("KC_CAR_HUNTER_GH_TOKEN"):
        helper = (
            '!f() { [ "$1" = get ] && '
            'printf "username=x-access-token\\npassword=%s\\n" "$KC_CAR_HUNTER_GH_TOKEN"; }; f'
        )
        cmd += [
            "-c",
            "credential.https://github.com.helper=",
            "-c",
            f"credential.https://github.com.helper={helper}",
        ]
        print("Pushing to GitHub using saved KC_CAR_HUNTER_GH_TOKEN credential...")
    else:
        print("Pushing to GitHub using default git credentials...")
    cmd += ["push", remote, branch]
    res = subprocess.run(cmd, check=False)
    sys.exit(res.returncode)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: tracker.py batch <run.json> <summary> [--open] | rebuild | push [remote] [branch]")
        sys.exit(1)
    cmd = sys.argv[1]
    if cmd == "batch":
        args = [a for a in sys.argv[2:] if a != "--open"]
        allow_open = "--open" in sys.argv[2:]
        if len(args) < 2:
            print("Usage: tracker.py batch <run.json> <summary> [--open]")
            sys.exit(1)
        cmd_batch(args[0], args[1], allow_open=allow_open)
    elif cmd == "rebuild":
        cmd_rebuild()
    elif cmd == "push":
        remote = sys.argv[2] if len(sys.argv) > 2 else "origin"
        branch = sys.argv[3] if len(sys.argv) > 3 else "main"
        cmd_push(remote, branch)
    else:
        print(f"Unknown command: {cmd}")
        sys.exit(1)
