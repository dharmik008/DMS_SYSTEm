"""
import_to_mongo.py  —  output\\ ka data MongoDB me daalta hai (aapki JSON files jaisa format) aur
                       import ke baad MongoDB se GIN KAR batata hai kitni IDs add hui.

Collections (database "caryanams" - ya .env / --db):
    variantpricegrid      ek document = ek variant _id   { _id, sectionData: { pricegrid: { ..., prices: [ {...}, ... ] } } }
    pricegrid_unmatched   Excel variants jinki variant _id nahi mili (data chhoota nahi)
    (--flat do to "pricegrid_rows" bhi: har km ek document - purana tarika)

Existing variants / models / brands collections ko CHHOOTA BHI NAHI.
Dobara chalao to purana price-grid data hat kar naya aata hai (duplicate nahi).

Connection: ".env" me MONGO_URI ho to wahan, warna apne computer ka MongoDB (mongodb://localhost:27017).
Run:   python import_to_mongo.py            (ya: python run_all.py --import-only)
       python import_to_mongo.py --check    (sirf connection + DB check, kuch likhta nahi)
"""
import os, sys, json, argparse, time

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "output")
VDOCS = os.path.join(OUT, "variantpricegrid.json")
UDOCS = os.path.join(OUT, "pricegrid_unmatched.json")
ROWS = os.path.join(OUT, "pricegrid_rows.jsonl")


def read_env():
    p = os.path.join(HERE, ".env")
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                if k.strip() in ("MONGO_URI", "MONGODB_URI", "DATABASE_URL", "MONGO_URL"):
                    return v.strip().strip('"').strip("'")
    for k in ("MONGO_URI", "MONGODB_URI", "MONGO_URL"):
        if os.environ.get(k):
            return os.environ[k]
    return None


def find_variant_db(client, sample_ids):
    """Agar is MongoDB me aapka variants collection hai (company DB) to wahi database use karo."""
    for dbn in [d for d in client.list_database_names() if d not in ("admin", "local", "config")]:
        db = client[dbn]
        for cn in db.list_collection_names():
            for sid in sample_ids:
                doc = db[cn].find_one({"_id": sid}, {"sectionData.variant.name": 1})
                if doc and (doc.get("sectionData") or {}).get("variant") is not None:
                    return dbn, cn
    return None, None


def insert_docs(coll, docs, label):
    old = coll.delete_many({"sectionData.pricegrid.source": "price-grid-excel"}).deleted_count
    if old:
        print(f"   {label}: purane {old:,} documents hata diye (fresh data)")
    done = 0
    for i in range(0, len(docs), 300):
        # Excel hamesha pehle: same _id ka formula-auto document ho to hata do
        coll.delete_many({"_id": {"$in": [d["_id"] for d in docs[i:i + 300]]}})
        coll.insert_many(docs[i:i + 300], ordered=False)
        done += len(docs[i:i + 300])
        print(f"   {label}: {done:,}/{len(docs):,}", end="\r", flush=True)
    print(f"   {label}: {done:,} documents likh diye            ")
    for k in ("brandId", "modelId", "variantId"):
        coll.create_index(f"sectionData.pricegrid.{k}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--uri")
    ap.add_argument("--db")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--flat", action="store_true", help="pricegrid_rows (har km ek document) bhi daalo")
    a = ap.parse_args()
    try:
        from pymongo import MongoClient
    except ImportError:
        print("pymongo install nahi hai:   pip install pymongo")
        sys.exit(1)
    if not os.path.exists(VDOCS):
        print("!! output\\variantpricegrid.json nahi mila. Pehle chalao:  python run_all.py")
        sys.exit(1)

    uri = a.uri or read_env() or "mongodb://localhost:27017"
    print(f"MongoDB: {uri.split('@')[-1]}")
    print("Data padh raha hu ...")
    vdocs = json.load(open(VDOCS, encoding="utf-8"))
    udocs = json.load(open(UDOCS, encoding="utf-8")) if os.path.exists(UDOCS) else []
    exp_v = {d["_id"] for d in vdocs}
    exp_m = {d["sectionData"]["pricegrid"]["modelId"] for d in vdocs + udocs if d["sectionData"]["pricegrid"].get("modelId")}
    exp_b = {d["sectionData"]["pricegrid"]["brandId"] for d in vdocs + udocs if d["sectionData"]["pricegrid"].get("brandId")}
    print(f"   {len(vdocs):,} variant documents + {len(udocs):,} unmatched documents")

    client = MongoClient(uri, serverSelectionTimeoutMS=20000)
    client.admin.command("ping")
    print("MongoDB connected.")
    dbn, vcoll = find_variant_db(client, [d["_id"] for d in vdocs[:: max(1, len(vdocs) // 20)]][:20])
    dbn = a.db or dbn or "caryanams"
    print(f"Database: {dbn}" + (f"   (variants collection '{vcoll}' isi DB me mila)" if vcoll else "   (apna database)"))
    db = client[dbn]
    if a.check:
        print("\n--check: kuch likha nahi.")
        return

    insert_docs(db["variantpricegrid"], vdocs, "variantpricegrid")
    insert_docs(db["pricegrid_unmatched"], udocs, "pricegrid_unmatched")
    if a.flat and os.path.exists(ROWS):
        c = db["pricegrid_rows"]
        c.delete_many({"source": "price-grid-excel"})
        batch, n = [], 0
        for line in open(ROWS, encoding="utf-8"):
            batch.append(json.loads(line))
            if len(batch) >= 2000:
                c.insert_many(batch, ordered=False); n += len(batch); batch = []
        if batch:
            c.insert_many(batch, ordered=False); n += len(batch)
        print(f"   pricegrid_rows: {n:,} rows")

    # ---------- MongoDB se gin kar verify
    print("\nMongoDB se gin kar check kar raha hu ...")
    vc, uc = db["variantpricegrid"], db["pricegrid_unmatched"]
    got_v = set(str(x) for x in vc.distinct("_id"))
    got_m = set(str(x) for x in vc.distinct("sectionData.pricegrid.modelId")) | \
        set(str(x) for x in uc.distinct("sectionData.pricegrid.modelId"))
    got_b = set(str(x) for x in vc.distinct("sectionData.pricegrid.brandId")) | \
        set(str(x) for x in uc.distinct("sectionData.pricegrid.brandId"))
    got_m.discard("None"); got_b.discard("None")
    n_prices = sum(len(d["sectionData"]["pricegrid"]["prices"]) for d in
                   vc.find({}, {"sectionData.pricegrid.prices.km": 1}))
    L = ["", "=" * 70, " MONGODB ME ADD HUA  (MongoDB se gin kar)", "=" * 70,
         f" {'':12}{'Add hona tha':>13}{'Add hua':>12}{'Add nahi hua':>16}"]
    for name, exp, got in (("Brand IDs", exp_b, got_b), ("Model IDs", exp_m, got_m), ("Variant IDs", exp_v, got_v)):
        L.append(f" {name:12}{len(exp):>13,}{len(exp & got):>12,}{len(exp - got):>16,}")
    L.append("-" * 70)
    L.append(f" variantpricegrid    : {vc.count_documents({}):,} documents, {n_prices:,} price objects")
    L.append(f" pricegrid_unmatched : {uc.count_documents({}):,} documents")
    L.append("=" * 70)
    txt = "\n".join(L)
    print(txt)
    with open(os.path.join(OUT, "MONGO_ADD_REPORT.txt"), "w", encoding="utf-8") as f:
        f.write(time.strftime("%d-%m-%Y %H:%M") + "\n" + txt + "\n")
    missing = sorted(exp_v - got_v)
    if missing:
        with open(os.path.join(OUT, "variant_ids_not_added.txt"), "w") as f:
            f.write("\n".join(missing))
        print(" Jo variant IDs add nahi hui: output\\variant_ids_not_added.txt")
    print("\nSab DONE.  Compass: caryanams -> variantpricegrid")


if __name__ == "__main__":
    main()
