"""
build_mongo_pricegrid.py  —  STEP 1: Excel price grid  ->  MongoDB variant _id  matching

Ye script apne aap:
  1. "1 COMPLETED" (Excel price grid) folder dhoondhti hai
  2. MongoDB export files dhoondhti hai (isi folder me ya Downloads me):
        *variant*.json   (jaise caryanams_variant27nov.json)
        *model*.json     (jaise caryanams.model27nov.json)
  3. Excel ki saari rows (har saal, har 10,000 km, Fair/Good/Very Good/Excellent low-high) nikalti hai
  4. Har row ko Mongo variant _id se match karti hai (brand + model + variant naam + saal range)
  5. output\\ folder me likhti hai:
        variantpricegrid.json   -> ek document = ek Mongo variant (saare saal + km)
        pricegrid_rows.jsonl    -> POORI Excel: har variant, har saal, har km ek row
        match_report.csv        -> kaun sa grid variant kis Mongo _id par gaya
        unmatched_grid.csv      -> jo match nahi hua (last column me _id likh kar manual_mapping.csv bana sakte ho)
        grid_anomalies.csv      -> Excel ki galat / template values (import nahi hui)
        match_stats.json        -> summary

Run:
    python build_mongo_pricegrid.py
    python build_mongo_pricegrid.py "C:\\...\\1 COMPLETED"        (folder khud dena ho to)
"""
import os, sys, glob, json, time
from multiprocessing import freeze_support

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "output")
sys.path.insert(0, HERE)


def count_xlsx(folder):
    return len([f for f in glob.glob(os.path.join(folder, "**", "*.xlsx"), recursive=True)
                if not os.path.basename(f).startswith("~$")])


def find_grid_folder():
    home = os.path.expanduser("~")
    roots = [HERE, os.path.dirname(HERE), os.path.dirname(os.path.dirname(HERE)),
             os.path.join(home, "Downloads"), os.path.join(home, "Desktop"), os.path.join(home, "Documents"),
             os.path.join(home, "OneDrive", "Desktop"), os.path.join(home, "OneDrive", "Documents")]
    roots += [f"{d}:\\" for d in "CDEFG" if os.path.exists(f"{d}:\\")]
    seen, found = set(), []
    for root in roots:
        if not os.path.isdir(root) or root in seen:
            continue
        seen.add(root)
        base_depth = root.rstrip("\\/").count(os.sep)
        for dirpath, dirnames, _ in os.walk(root):
            depth = dirpath.rstrip("\\/").count(os.sep) - base_depth
            dirnames[:] = [d for d in dirnames if not d.startswith((".", "$")) and d.lower() not in
                           ("windows", "program files", "program files (x86)", "appdata", "node_modules", "programdata")]
            if depth >= 4:
                dirnames[:] = []
            if os.path.basename(dirpath).strip().lower() == "1 completed":
                n = count_xlsx(dirpath)
                if n:
                    found.append((n, dirpath))
                dirnames[:] = []
    found.sort(reverse=True)
    return found[0][1] if found else None


def find_export(word):
    home = os.path.expanduser("~")
    c = []
    for d in (HERE, os.path.join(home, "Downloads"), os.path.join(home, "Desktop")):
        c += [f for f in glob.glob(os.path.join(d, "*.json")) if word in os.path.basename(f).lower()]
    c = [f for f in c if os.path.basename(f).lower() not in ("variantpricegrid.json", "mongo_index.json")]
    c.sort(key=os.path.getmtime, reverse=True)
    return c[0] if c else None


def build_index(variant_path, model_path, out_path):
    print("   Mongo export padh raha hu (variant file badi hai, 30-60 sec) ...")
    V = json.load(open(variant_path, encoding="utf-8"))
    out = []
    for d in V:
        v = (d.get("sectionData") or {}).get("variant") or {}
        if not v:
            continue
        et = v.get("engineandtransmission") or {}
        _id = d["_id"]
        if isinstance(_id, dict):                         # {"$oid": ...} ya {"$numberLong": ...}
            _id = next(iter(_id.values()))
        out.append({"_id": str(_id), "brandId": v.get("brandId"), "modelId": v.get("modelId"),
                    "brand": v.get("brandname"), "model": v.get("modelname"), "name": v.get("name"),
                    "start": v.get("statrtyear"), "end": v.get("endyear"), "yearrange": v.get("yearrange"),
                    "fuel": v.get("fueltype") or et.get("fueltype"), "trans": v.get("transmission") or et.get("transmission"),
                    "price": v.get("price"), "status": v.get("status"), "bodytype": v.get("bodytype")})
    models = []
    if model_path:
        for d in json.load(open(model_path, encoding="utf-8")):
            m = (d.get("sectionData") or {}).get("model") or {}
            models.append({"_id": str(d["_id"]), "name": m.get("name"), "brand": m.get("brandname"), "brandId": m.get("brandId")})
    json.dump({"variants": out, "models": models}, open(out_path, "w", encoding="utf-8"), ensure_ascii=False)
    print(f"   {len(out)} variants, {len(models)} models")


def main():
    t0 = time.time()
    os.makedirs(OUT, exist_ok=True)

    grid = sys.argv[1].strip().strip('"') if len(sys.argv) > 1 else ""
    if not grid or not os.path.isdir(grid) or count_xlsx(grid) == 0:
        print("'1 COMPLETED' (Excel price grid) folder dhoondh raha hu ...")
        grid = find_grid_folder()
        if not grid:
            print('!! Folder nahi mila. Path do:  python build_mongo_pricegrid.py "C:\\...\\1 COMPLETED"')
            sys.exit(1)
    print(f"   Excel grid: {grid}  ({count_xlsx(grid)} files)")

    vfile, mfile = find_export("variant"), find_export("model")
    if not vfile:
        print("!! MongoDB variant export (*variant*.json) nahi mila. Use isi folder me rakho.")
        sys.exit(1)
    print(f"   Mongo variant export: {vfile}")
    print(f"   Mongo model export  : {mfile or '(nahi mila - chalega)'}")

    print("\n[1/4] Mongo index")
    idx = os.path.join(OUT, "mongo_index.json")
    build_index(vfile, mfile, idx)

    print("\n[2/4] Excel grid padh raha hu (3-6 minute) ...")
    import extract_full_grid
    gjson = os.path.join(OUT, "grid_full.json")
    extract_full_grid.main(grid, gjson)

    print("\n[3/4] Grid -> Mongo _id matching ...")
    import match_grid_to_mongo
    match_grid_to_mongo.MANUAL_PATH = os.path.join(HERE, "manual_mapping.csv")
    match_grid_to_mongo.main(gjson, idx, OUT)

    print("\n[4/4] Poori Excel (har variant, har saal, har km) rows bana raha hu ...")
    import build_full_rows
    build_full_rows.main(gjson, idx, OUT)
    for f in (gjson,):
        try:
            os.remove(f)                                  # 160 MB temp file
        except OSError:
            pass
    print(f"\nDONE in {time.time() - t0:.0f}s.  Files: {OUT}")
    print("Ab STEP 2:   python import_to_mongo.py --check     (fir)   python import_to_mongo.py")


if __name__ == "__main__":
    freeze_support()
    main()
