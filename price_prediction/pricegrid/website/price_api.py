"""
CarYanams - Sell Car PRICE API  (MongoDB 'variantpricegrid' se)

Chalao:   python website/price_api.py
Kholo :   http://localhost:5000           (Sell Car quote page + year comparison)

API (website ke developers ke liye - JSON):
  GET /api/makes                                    -> [{brandId, name}]
  GET /api/models?brandId=...                       -> [{modelId, name}]
  GET /api/variants?modelId=...                     -> [{variantId, name, yearFrom, yearTo, source}]
  GET /api/price?variantId=...&year=2020&km=45000   -> 4 condition price + km-wise + saal-wise (comparison)

km koi bhi number ho sakta hai (jaise 45,000): grid ke 10k-10k points ke beech seedha (linear) hisaab hota hai.
MongoDB: .env me MONGO_URI / MONGO_DB (na ho to mongodb://localhost:27017, caryanams)
"""
import os, sys, json
from flask import Flask, jsonify, request, send_from_directory

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CONDS = [("fair", "Fair"), ("good", "Good"), ("vgood", "Very Good"), ("exc", "Excellent")]


def env(key, default=None):
    for p in (os.path.join(ROOT, ".env"), os.path.join(HERE, ".env")):
        if os.path.exists(p):
            for line in open(p, encoding="utf-8"):
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    if k.strip() == key:
                        return v.strip().strip('"').strip("'")
    return os.environ.get(key, default)


def get_collection():
    from pymongo import MongoClient
    uri = env("MONGO_URI", "mongodb://localhost:27017")
    client = MongoClient(uri, serverSelectionTimeoutMS=5000)
    try:
        client.admin.command("ping")
    except Exception:
        print(f"!! MongoDB se connect nahi hua ({uri.split('@')[-1]}). Local: Services -> 'MongoDB Server' -> Start. "
              "Cloud: MONGO_URI / Atlas Network Access check karo.")
        raise SystemExit(1)
    return client[env("MONGO_DB", "caryanams")]["variantpricegrid"]


app = Flask(__name__)
COL = None


@app.before_request
def ensure_ready():
    """Server (Render / gunicorn) par pehli request pe MongoDB + catalog load."""
    global COL
    if COL is None:
        COL = get_collection()
        load_catalog()
CATALOG = {}          # dropdowns ke liye ek baar memory me (6k variants - chhota)


def load_catalog():
    """Make / model / variant list - prices ke bina (jaldi)."""
    brands, models, variants = {}, {}, {}
    proj = {"sectionData.pricegrid.prices": 0, "sectionData.pricegrid.otherGridPrices": 0}
    for d in COL.find({}, proj):
        pg = (d.get("sectionData") or {}).get("pricegrid") or {}
        bid, mid = str(pg.get("brandId") or ""), str(pg.get("modelId") or "")
        if not bid or not mid:
            continue
        brands[bid] = pg.get("brandname") or bid
        models.setdefault(bid, {})[mid] = pg.get("modelname") or mid
        variants.setdefault(mid, []).append({"variantId": str(d["_id"]), "name": pg.get("variantname") or str(d["_id"]),
                                              "source": pg.get("source")})
    # saal range: sirf years nikalo (aggregation, prices ka poora data nahi)
    yr = {str(r["_id"]): (r["a"], r["b"]) for r in COL.aggregate([
        {"$project": {"y": "$sectionData.pricegrid.prices.year"}},
        {"$project": {"a": {"$min": "$y"}, "b": {"$max": "$y"}}}])}
    for lst in variants.values():
        for v in lst:
            v["yearFrom"], v["yearTo"] = yr.get(v["variantId"], (None, None))
        lst.sort(key=lambda v: v["name"].lower())
    CATALOG.update(brands=brands, models=models, variants=variants)
    print(f"   {len(brands)} brands, {sum(len(m) for m in models.values())} models, "
          f"{sum(len(v) for v in variants.values())} variants (price ke saath)")


@app.after_request
def cors(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    return resp


@app.get("/")
def home():
    return send_from_directory(HERE, "sellcar_quote.html")


@app.get("/api/makes")
def makes():
    b = CATALOG["brands"]
    return jsonify(sorted(({"brandId": k, "name": v} for k, v in b.items()), key=lambda x: x["name"].lower()))


@app.get("/api/models")
def models():
    m = CATALOG["models"].get(request.args.get("brandId", ""), {})
    return jsonify(sorted(({"modelId": k, "name": v} for k, v in m.items()), key=lambda x: x["name"].lower()))


@app.get("/api/variants")
def variants():
    return jsonify(CATALOG["variants"].get(request.args.get("modelId", ""), []))


def at_km(rows, km):
    """rows: ek saal ke price objects (km sorted). km ke hisaab se 8 price (beech me linear)."""
    keys = [f"{c}_{s}" for c, _ in CONDS for s in ("low", "high")]
    if km <= rows[0]["km"]:
        return {k: rows[0][k] for k in keys}
    if km >= rows[-1]["km"]:
        return {k: rows[-1][k] for k in keys}
    for a, b in zip(rows, rows[1:]):
        if a["km"] <= km <= b["km"]:
            t = (km - a["km"]) / (b["km"] - a["km"])
            return {k: round(a[k] + (b[k] - a[k]) * t) for k in keys}


def km_note(rows, km):
    """Grid point na ho to batao kis do km ke beech ka andaaz hai."""
    pts = [r["km"] for r in rows]
    if km in pts:
        return None
    if km < pts[0]:
        return f"{pts[0]:,} km se kam - {pts[0]:,} km wali price"
    if km > pts[-1]:
        return f"{pts[-1]:,} km se zyada - {pts[-1]:,} km wali price"
    lo = max(p for p in pts if p < km)
    hi = min(p for p in pts if p > km)
    return f"{lo:,} aur {hi:,} km ke beech ka andaaz"


def conds(p):
    return [{"key": c, "name": n, "low": p[f"{c}_low"], "high": p[f"{c}_high"],
             "mid": round((p[f"{c}_low"] + p[f"{c}_high"]) / 2)} for c, n in CONDS]


@app.get("/api/price")
def price():
    vid = request.args.get("variantId", "")
    try:
        year = int(request.args.get("year", 0))
        km = int(float(str(request.args.get("km", "0")).replace(",", "")))
    except ValueError:
        return jsonify({"error": "year / km number hona chahiye"}), 400
    d = COL.find_one({"_id": vid}) or (COL.find_one({"_id": int(vid)}) if vid.isdigit() else None)
    if not d:
        return jsonify({"error": "is variant ki price grid nahi hai"}), 404
    pg = d["sectionData"]["pricegrid"]
    by_year, seen = {}, set()
    for p in pg.get("prices", []):
        if (p["year"], p["km"]) in seen:
            continue                      # ek saal + km ki ek hi row
        seen.add((p["year"], p["km"]))
        by_year.setdefault(p["year"], []).append(p)
    for rows in by_year.values():
        rows.sort(key=lambda p: p["km"])
    years = sorted(by_year)
    if not years:
        return jsonify({"error": "price data khaali hai"}), 404
    used_year = year if year in by_year else min(years, key=lambda y: abs(y - year))
    km = max(0, km)
    rows = by_year[used_year]
    return jsonify({
        "variantId": str(d["_id"]), "brand": pg.get("brandname"), "model": pg.get("modelname"),
        "variant": pg.get("variantname"), "city": pg.get("city"), "source": pg.get("source"),
        "year": used_year, "yearAsked": year, "km": km,
        "exShowroom": rows[0].get("exShowroom"),
        "conditions": conds(at_km(rows, km)),
        "kmNote": km_note(rows, km),
        # usi saal, alag-alag km (10k ... 150k)
        "byKm": [{"km": r["km"], "conditions": conds(r)} for r in rows if r["km"] <= 150000],
        # usi km pe har saal -> year comparison (2020 vs 2025 ...)
        "byYear": [{"year": y, "exShowroom": by_year[y][0].get("exShowroom"), "conditions": conds(at_km(by_year[y], km))}
                   for y in years],
    })


if __name__ == "__main__":
    print("MongoDB se data padh raha hu ...")
    COL = get_collection()
    load_catalog()
    port = int(env("PORT", "5000"))
    print(f"\n   Kholo:  http://localhost:{port}\n   (band karna ho to Ctrl + C)\n")
    app.run(host="0.0.0.0", port=port, debug=False)
