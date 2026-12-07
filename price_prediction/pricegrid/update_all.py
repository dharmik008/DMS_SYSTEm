"""
EK COMMAND ME SAB:  Excel price grid  +  nayi cars (CarWale API)  ->  MongoDB

    python update_all.py            Excel pichhli baar wala (jaldi) + API se nayi cars  -> sab MongoDB me
    python update_all.py --fresh    Excel files dobara padho (Excel badla ho tab)
    python update_all.py --check    sirf report banao, MongoDB me kuch mat daalo

Order hamesha: pehle Excel (manual data), fir API formula cars - Excel data kabhi overwrite nahi hota.
"""
import os, sys, subprocess, argparse

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "output")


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


def mongo_ok(uri):
    try:
        from pymongo import MongoClient
    except ImportError:
        subprocess.call([sys.executable, "-m", "pip", "install", "-q", "pymongo", "openpyxl"])
        from pymongo import MongoClient
    try:
        MongoClient(uri, serverSelectionTimeoutMS=4000).admin.command("ping")
        return True
    except Exception:
        return False


def run(args, answer):
    print("\n" + "#" * 70 + "\n#  python " + " ".join(args) + "\n" + "#" * 70, flush=True)
    p = subprocess.run([sys.executable] + args, cwd=HERE, input=answer + "\n", text=True)
    return p.returncode == 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fresh", action="store_true", help="Excel files dobara padho")
    ap.add_argument("--check", action="store_true", help="sirf report, MongoDB me mat daalo")
    a = ap.parse_args()
    ans = "n" if a.check else "y"
    uri = env("MONGO_URI", "mongodb://localhost:27017")

    if not a.check and not mongo_ok(uri):
        print("!! MongoDB chalu nahi hai (" + uri + ").")
        print("   Start karo:  Windows key -> 'services' -> 'MongoDB Server' -> right click -> Start")
        print("   (ya Admin PowerShell me:  net start MongoDB)  - fir ye command dobara chalao.")
        sys.exit(1)

    have_grid = os.path.exists(os.path.join(OUT, "grid_full.json"))
    step1 = ["run_all.py"] + ([] if (a.fresh or not have_grid) else ["--reuse"])
    if not run(step1, ans):
        print("!! Excel wala step fail hua - upar ka error dekho.")
        sys.exit(1)
    if not run(["newcar_from_api.py"], ans):
        print("!! Nayi cars (API) wala step fail hua - upar ka error dekho. Excel data MongoDB me aa chuka hai.")
        sys.exit(1)

    if a.check:
        print("\nSirf report bani (MongoDB me kuch nahi daala). Theek ho to:  python update_all.py")
        return
    from pymongo import MongoClient
    db = MongoClient(uri)[env("MONGO_DB", "caryanams")]
    vc, uc = db["variantpricegrid"], db["pricegrid_unmatched"]
    ex = vc.count_documents({"sectionData.pricegrid.source": "price-grid-excel"})
    fo = vc.count_documents({"sectionData.pricegrid.source": "formula-auto (carwale api)"})
    print("\n" + "=" * 70)
    print(" FINAL  -  MongoDB (caryanams)")
    print("=" * 70)
    print(f"   variantpricegrid    : {vc.count_documents({}):,} variant IDs  (Excel: {ex:,}  +  API formula: {fo:,})")
    print(f"   pricegrid_unmatched : {uc.count_documents({}):,}  (variant ID nahi mili)")
    print("=" * 70)
    print("Sab DONE.  Compass: caryanams -> variantpricegrid")


if __name__ == "__main__":
    main()
