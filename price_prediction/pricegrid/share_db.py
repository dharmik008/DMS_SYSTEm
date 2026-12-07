"""
MongoDB ka price data DUSRE PC / SERVER par le jaana  (mongodump ki zaroorat nahi)

  Aapke PC par (data nikaalo):
      python share_db.py export
      -> caryanams_pricegrid_db.json.gz   (ye ek file dusre ko do / server par copy karo)

  Dusre PC / server par (data daalo):
      python share_db.py import caryanams_pricegrid_db.json.gz
      python share_db.py import caryanams_pricegrid_db.json.gz --slim   (cloud free plan: chhota data,
                         price ke saath ki extra Excel jaankari - gridModel, sourceFile... - hata ke)
      -> us PC ke MongoDB me (ya .env ke MONGO_URI wale server me) same data, same IDs

  Collections: variantpricegrid, pricegrid_unmatched   (database: .env MONGO_DB, warna "caryanams")
"""
import os, re, sys, gzip, json, time

HERE = os.path.dirname(os.path.abspath(__file__))
COLS = ["variantpricegrid", "pricegrid_unmatched"]
DEFAULT_FILE = os.path.join(HERE, "caryanams_pricegrid_db.json.gz")


def env(key, default=None):
    p = os.path.join(HERE, ".env")
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if k.strip() == key:
                    return v.strip().strip('"').strip("'")
    return os.environ.get(key, default)


def connect():
    from pymongo import MongoClient
    uri = env("MONGO_URI", "mongodb://localhost:27017")
    c = MongoClient(uri, serverSelectionTimeoutMS=8000)
    try:
        c.admin.command("ping")
    except Exception as e:
        safe = re.sub(r"//([^:/@]+):[^@]*@", r"//\1:****@", uri)
        msg = str(e)[:120]
        if "auth" in msg.lower():
            msg += "\n   -> Username / password galat hai. .env ke MONGO_URI me apna ASLI password likho (Atlas -> Database Users)."
        print(f"!! MongoDB se connect nahi hua ({safe}): {msg}")
        print("   Local ho to: Services -> 'MongoDB Server' -> Start.  Server ho to .env me MONGO_URI check karo.")
        sys.exit(1)
    db = env("MONGO_DB", "caryanams")
    print(f"MongoDB: {uri.split('@')[-1]}   database: {db}")
    return c[db]


def export(path):
    from bson import json_util
    db = connect()
    t = time.time()
    with gzip.open(path, "wt", encoding="utf-8") as f:
        for name in COLS:
            n = 0
            for d in db[name].find({}):
                f.write(json.dumps({"c": name, "d": d}, default=json_util.default, ensure_ascii=False) + "\n")
                n += 1
            print(f"   {name}: {n:,} documents")
    print(f"\nFile bani: {path}  ({os.path.getsize(path) / 1e6:.1f} MB, {time.time() - t:.0f}s)")
    print("Ye file dusre PC / server par copy karo, wahan:  python share_db.py import <file>")


SLIM_KEYS = ("gridModel", "gridVariant", "variantMatch", "sourceFile")


def slim(d):
    pg = (d.get("sectionData") or {}).get("pricegrid")
    if pg:
        pg.pop("otherGridPrices", None)
        for p in pg.get("prices") or []:
            for k in SLIM_KEYS:
                p.pop(k, None)
    return d


def do_import(path, small=False):
    from bson import json_util
    if not os.path.exists(path):
        print(f"!! File nahi mili: {path}")
        sys.exit(1)
    db = connect()
    buf = {c: [] for c in COLS}
    got = {c: 0 for c in COLS}
    for c in COLS:
        db[c].delete_many({})                       # purana price data hata ke fresh (sirf in 2 collections ka)

    def flush(c):
        if buf[c]:
            db[c].insert_many(buf[c], ordered=False)
            got[c] += len(buf[c])
            buf[c] = []
            print(f"   {c}: {got[c]:,} ...", end="\r")

    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            r = json.loads(line, object_hook=json_util.object_hook)
            c = r["c"]
            if c not in buf:
                continue
            buf[c].append(slim(r["d"]) if small else r["d"])
            if len(buf[c]) >= 300:
                flush(c)
    for c in COLS:
        flush(c)
    print(" " * 60)
    for c in COLS:
        print(f"   {c}: {db[c].count_documents({}):,} documents (MongoDB se gin kar)")
    print("\nDONE. Ab us PC par:  python website\\price_api.py   ->  http://localhost:5000")


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("export", "import"):
        print(__doc__)
        sys.exit(0)
    args = [a for a in sys.argv[2:] if not a.startswith("--")]
    p = args[0] if args else DEFAULT_FILE
    export(p) if sys.argv[1] == "export" else do_import(p, "--slim" in sys.argv)