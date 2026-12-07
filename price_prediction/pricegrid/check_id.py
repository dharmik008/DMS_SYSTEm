"""
check_id.py  —  koi bhi ID check karo (brand / model / variant):
                kis gaadi ki hai, Excel ka price mila ya nahi, MongoDB me add hui ya nahi.

VS Code terminal me:
    python check_id.py 1753075699818            (variant / model / brand - koi bhi _id)
    python check_id.py swift zxi                (naam se dhoondo)
    python check_id.py 1753075699818 2019 50000 (us variant ka 2019, 50,000 km ka price)
"""
import os, sys, json, glob

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "output")


def find(word):
    c = [f for f in glob.glob(os.path.join(HERE, "*.json")) if word in os.path.basename(f).lower()]
    c.sort(key=os.path.getmtime, reverse=True)
    return c[0] if c else None


def load(word, sec):
    p = find(word)
    if not p:
        return {}
    return {str(d["_id"]): (d.get("sectionData") or {}).get(sec) or {} for d in json.load(open(p, encoding="utf-8"))}


def inr(n):
    return "Rs " + format(int(n), ",") if n is not None else "-"


def mongo_doc(vid):
    try:
        from pymongo import MongoClient
        uri = "mongodb://localhost:27017"
        envp = os.path.join(HERE, ".env")
        if os.path.exists(envp):
            for line in open(envp, encoding="utf-8"):
                if line.strip().startswith("MONGO_URI="):
                    uri = line.split("=", 1)[1].strip().strip('"')
        c = MongoClient(uri, serverSelectionTimeoutMS=3000)
        c.admin.command("ping")
        return c["caryanams"]["variantpricegrid"].find_one({"_id": vid}), True
    except Exception:
        return None, False


def main():
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return
    print("Files padh raha hu ...")
    B, M, V = load("brand", "brand"), load("model", "model"), load("variant", "variant")
    vp = os.path.join(OUT, "variantpricegrid.json")
    G = {d["_id"]: d["sectionData"]["pricegrid"] for d in json.load(open(vp, encoding="utf-8"))} if os.path.exists(vp) else {}
    q = args[0]
    year = int(args[1]) if len(args) > 1 and args[1].isdigit() else None
    km = int(args[2]) if len(args) > 2 and args[2].isdigit() else None
    print("=" * 66)

    if q in V:
        v = V[q]
        print(f" VARIANT ID {q}")
        print(f"   Variant file : {v.get('brandname')} | {v.get('modelname')} | {(v.get('name') or '').strip()}"
              f"  [{v.get('statrtyear')}-{v.get('endyear') or 'abhi'}]  {v.get('fueltype')}  {v.get('transmission')}")
        print(f"   brandId {v.get('brandId')} {'(brand file me HAI)' if v.get('brandId') in B else '(brand file me NAHI)'}")
        print(f"   modelId {v.get('modelId')} {'(model file me HAI)' if v.get('modelId') in M else '(model file me NAHI)'}")
        g = G.get(q)
        if not g:
            print("   Excel price  : NAHI MILA (is variant ka Excel me data nahi)")
        else:
            ys = sorted({p["year"] for p in g["prices"]})
            print(f"   Excel price  : MILA - {len(g['prices'])} price objects, saal {ys[0]}-{ys[-1]} ({len(ys)} saal)")
            print(f"   Excel naam   : {sorted({(p['gridModel'], p['gridVariant']) for p in g['prices']})}")
            print(f"   modelId (data me): {g['modelId']}  {'(model file me HAI)' if g['modelId'] in M else ''}")
            sel = [p for p in g["prices"] if (year is None or p["year"] == year) and (km is None or p["km"] == km)]
            if year or km:
                for p in sel[:30]:
                    print(f"     {p['year']}  {p['km']:>7,} km   Fair {inr(p['fair_low'])}-{inr(p['fair_high'])}   "
                          f"Good {inr(p['good_low'])}-{inr(p['good_high'])}   Excellent {inr(p['exc_low'])}-{inr(p['exc_high'])}")
                if not sel:
                    print("     (is saal / km ka price nahi hai)")
        doc, ok = mongo_doc(q)
        print("   MongoDB      : " + ("connect nahi hua (MongoDB chal raha hai?)" if not ok else
                                     ("ADD HAI  (caryanams -> variantpricegrid)" if doc else "ADD NAHI HAI")))
    elif q in M:
        m = M[q]
        vs = [i for i, v in V.items() if v.get("modelId") == q]
        withp = [i for i in vs if i in G]
        extra = [i for i, g in G.items() if g.get("modelId") == q and i not in vs]
        print(f" MODEL ID {q}:  {m.get('brandname')} | {m.get('name')}")
        print(f"   Is model ke variants (variant file): {len(vs)}   ->  Excel price mila: {len(withp)},  nahi: {len(vs) - len(withp)}")
        if extra:
            print(f"   + {len(extra)} variants jo purani modelId use karte hai par is model ke hai (variant_model_link_issues.csv)")
        for i in sorted(vs, key=lambda i: (V[i].get('statrtyear') or '', V[i].get('name') or ''))[:60]:
            print(f"     {i}  {'HAAN' if i in G else 'nahi'}  {(V[i].get('name') or '').strip()}  [{V[i].get('statrtyear')}-{V[i].get('endyear') or 'abhi'}]")
    elif q in B:
        b = B[q]
        ms = [i for i, m in M.items() if m.get("brandId") == q]
        vs = [i for i, v in V.items() if v.get("brandId") == q]
        print(f" BRAND ID {q}:  {b.get('name')}")
        print(f"   Models: {len(ms)}  (Excel price mila: {sum(1 for i in ms if any(g.get('modelId') == i for g in G.values()))})")
        print(f"   Variants: {len(vs)}  (Excel price mila: {sum(1 for i in vs if i in G)})")
    else:
        words = [w.lower() for w in args if not w.isdigit()]
        hits = [(i, v) for i, v in V.items()
                if all(w in f"{v.get('brandname')} {v.get('modelname')} {v.get('name')}".lower() for w in words)]
        print(f" '{' '.join(words)}' se {len(hits)} variants mile:")
        for i, v in sorted(hits, key=lambda x: (x[1].get('modelname') or '', x[1].get('statrtyear') or ''))[:50]:
            print(f"   {i}  {'HAAN' if i in G else 'nahi'}  {v.get('brandname')} | {v.get('modelname')} | "
                  f"{(v.get('name') or '').strip()}  [{v.get('statrtyear')}-{v.get('endyear') or 'abhi'}]")
        print("   (HAAN = Excel price mila)   Detail ke liye:  python check_id.py <id>")
    print("=" * 66)


if __name__ == "__main__":
    main()
