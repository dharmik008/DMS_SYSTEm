"""
run_all.py  —  EK COMMAND me sab:  Excel price grid  ->  brand / model / variant IDs  ->  report  ->  MongoDB

VS Code / PowerShell me is folder me:
    python run_all.py                 (match + report, fir puchhega: MongoDB me daalun? y/n)
    python run_all.py --import-only   (report check kar liya - ab sirf MongoDB me daalo, 1-2 min)
    python run_all.py --no-import     (sirf match + report)
    python run_all.py --reuse         (Excel dobara nahi padhega - pichhli baar ka data use, jaldi)

Ye files apne aap dhoondhta hai (isi folder, "data" folder, Downloads ya Desktop me):
    *brand*.json     (MongoDB brand export   -> brandId)
    *model*.json     (MongoDB model export   -> modelId)
    *variant*.json   (MongoDB variant export -> variantId)
    "1 COMPLETED"    (Excel price grid folder)

IDs kaise lagti hai:
    brandId   = brand file ka _id      (Excel brand naam == brand file naam)
    modelId   = model file ka _id      (usi brand ke andar model naam match)
    variantId = variant file ka _id    (variant naam + saal + fuel/gearbox match)

Output (output\\ folder):
    REPORT.txt                  -> kitna match hua, kitna nahi (brand / model / variant)
    unmatched_brands.csv        -> jo brand match nahi hue
    unmatched_models.csv        -> jo model match nahi hue
    unmatched_variants.csv      -> jo variant match nahi hue (last column me _id likh kar manual_mapping.csv bana sakte ho)
    models_not_in_model_file.csv-> model variant file me hai par model file me nahi
    match_report.csv            -> har Excel variant+saal kis Mongo variant _id par gaya
    pricegrid_rows.jsonl        -> MongoDB me jaane wala poora data

MongoDB: ".env" me MONGO_URI ho to wahan, warna apne computer ka MongoDB (localhost:27017), database "caryanams",
collection "pricegrid_rows".
"""
import os, sys, glob, json, time, argparse
from multiprocessing import freeze_support

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "output")
sys.path.insert(0, HERE)


def find_export(word):
    home = os.path.expanduser("~")
    c = []
    for d in (HERE, os.path.join(HERE, "data"), os.path.join(home, "Downloads"), os.path.join(home, "Desktop")):
        c += [f for f in glob.glob(os.path.join(d, "*.json")) if word in os.path.basename(f).lower()]
    c = [f for f in c if os.path.basename(f).lower() not in
         ("variantpricegrid.json", "mongo_index.json", "grid_full.json", "rows_stats.json", "match_stats.json")]
    c.sort(key=os.path.getmtime, reverse=True)
    return c[0] if c else None


def line(ch="-"):
    print(ch * 66)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("grid", nargs="?", help='"1 COMPLETED" folder (na do to khud dhoondhega)')
    ap.add_argument("--no-import", action="store_true", help="sirf report, MongoDB me nahi daalega")
    ap.add_argument("--yes", action="store_true", help="bina puchhe MongoDB me daal do")
    ap.add_argument("--import-only", action="store_true", help="report pehle check kar liya - ab sirf MongoDB me daalo")
    ap.add_argument("--reuse", action="store_true", help="pichhli baar ka Excel data use karo (Excel dobara nahi padhega)")
    a = ap.parse_args()
    t0 = time.time()
    os.makedirs(OUT, exist_ok=True)
    if a.import_only:
        if not os.path.exists(os.path.join(OUT, "pricegrid_rows.jsonl")):
            print("!! Pehle 'python run_all.py' chalao (output\\pricegrid_rows.jsonl nahi mila).")
            sys.exit(1)
        print("Pichhli baar ki checked report ka data MongoDB me daal raha hu ...")
        rp = os.path.join(OUT, "REPORT.txt")
        if os.path.exists(rp):
            print(open(rp, encoding="utf-8").read())
        import import_to_mongo
        sys.argv = [sys.argv[0]]
        import_to_mongo.main()
        return
    import build_mongo_pricegrid as B

    line("=")
    print(" CARYANAMS PRICE GRID  ->  MONGODB")
    line("=")
    bfile, mfile, vfile = find_export("brand"), find_export("model"), find_export("variant")
    print(f" Brand file  : {bfile or '!! NAHI MILA'}")
    print(f" Model file  : {mfile or '!! NAHI MILA'}")
    print(f" Variant file: {vfile or '!! NAHI MILA'}")
    if not (bfile and mfile and vfile):
        print("\n!! Teeno files (brand, model, variant .json) isi folder me rakho, fir dobara chalao.")
        sys.exit(1)

    gjson = os.path.join(OUT, "grid_full.json")
    if not (a.reuse and os.path.exists(gjson)):
        grid = a.grid.strip().strip('"') if a.grid else ""
        if not grid or not os.path.isdir(grid) or B.count_xlsx(grid) == 0:
            print(" Excel folder ('1 COMPLETED') dhoondh raha hu ...")
            grid = B.find_grid_folder()
            if not grid:
                print('!! Excel folder nahi mila. Aise chalao:  python run_all.py "C:\\...\\1 COMPLETED"')
                sys.exit(1)
        print(f" Excel folder: {grid}  ({B.count_xlsx(grid)} files)")
    line()

    print("\n[1/5] Mongo variant index ...")
    idx = os.path.join(OUT, "mongo_index.json")
    B.build_index(vfile, mfile, idx)

    if a.reuse and os.path.exists(gjson):
        print("\n[2/5] Excel: pichhli baar ka data use kar raha hu (--reuse)")
    else:
        print("\n[2/5] Excel padh raha hu (3-6 minute) ...")
        import extract_full_grid
        extract_full_grid.main(grid, gjson)

    print("\n[3/5] Variant matching ...")
    import match_grid_to_mongo
    match_grid_to_mongo.MANUAL_PATH = os.path.join(HERE, "manual_mapping.csv")
    import io, contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        match_grid_to_mongo.main(gjson, idx, OUT)
    for l in buf.getvalue().splitlines():
        if l.startswith(("grid:", "manual_mapping")):
            print("   " + l)

    print("\n[4/5] Brand / model / variant IDs laga kar poori Excel rows bana raha hu ...")
    import build_full_rows
    st = build_full_rows.main(gjson, idx, OUT, bfile, mfile)
    S = st["summary"]

    rep = []
    rep.append("=" * 66)
    rep.append(" MATCH REPORT   (" + time.strftime("%d-%m-%Y %H:%M") + ")")
    rep.append("=" * 66)
    rep.append(f" {'':16}{'Total':>10}{'Match hua':>14}{'Match nahi':>14}{'%':>8}")
    for name, k in (("Brands", "brands"), ("Models", "models"), ("Variants", "variants"), ("Variant+saal", "variant_years")):
        d = S[k]
        pct = 100 * d["matched"] / d["total"] if d["total"] else 0
        rep.append(f" {name:16}{d['total']:>10,}{d['matched']:>14,}{d['not_matched']:>14,}{pct:>7.1f}%")
    rep.append("-" * 66)
    r = S["rows"]
    rep.append(f" Excel rows (har km)     : {r['total']:,}   <- sab MongoDB me jaati hai")
    rep.append(f"   brandId laga          : {r['with_brandId']:,}")
    rep.append(f"   modelId laga          : {r['with_modelId']:,}")
    rep.append(f"   variantId laga        : {r['with_variantId']:,}   (inme naam se, saal range alag: {r.get('variantId_by_name_only', 0):,})")
    if S["models"].get("matched_via_variant_file_only"):
        rep.append(f" Models jo model file me nahi, variant file se ID li: {S['models']['matched_via_variant_file_only']}"
                   "  (models_not_in_model_file.csv)")
    if S.get("variant_model_link_issues"):
        rep.append(f" Variants jinki modelId model file me nahi (Mongo me theek karna): {S['variant_model_link_issues']:,}"
                   "  (variant_model_link_issues.csv)")
    rep.append("-" * 66)
    rep.append(" Match nahi hue unki list:  output\\unmatched_brands.csv, unmatched_models.csv, unmatched_variants.csv")
    rep.append(" Haath se _id dena ho: unmatched_variants.csv me last column bharo, 'manual_mapping.csv' naam se")
    rep.append(" is folder me save karo, fir:  python run_all.py --reuse")
    rep.append("=" * 66)
    print("\n[4b] Aapki JSON jaisa format (ek object = ek variant _id) + ID report bana raha hu ...")
    import build_variant_docs
    ist = build_variant_docs.main(OUT, bfile, mfile, vfile)
    rep = build_variant_docs.report_lines(ist) + [""] + rep
    txt = "\n".join(rep)
    print("\n" + txt)
    with open(os.path.join(OUT, "REPORT.txt"), "w", encoding="utf-8") as f:
        f.write(txt + "\n")

    do_import = not a.no_import
    if do_import and not a.yes:
        print("\nReport check kar lo (output\\ folder: REPORT.txt, brand_ids.csv, model_ids.csv, variant_ids.csv,")
        print("  variantpricegrid.json = MongoDB me jaane wala data, aapki JSON files jaisa).")
        try:
            ans = input("MongoDB me daalun?  y = haan,  n = abhi nahi  : ").strip().lower()
        except EOFError:
            ans = "n"
        do_import = ans in ("y", "yes", "haan", "ha", "h")
    if not do_import:
        print("\nMongoDB me NAHI daala. Check karne ke baad sirf ye chalao (Excel dobara nahi padhega):")
        print("      python run_all.py --import-only")
    else:
        print("\n[5/5] MongoDB me daal raha hu ...")
        import import_to_mongo
        sys.argv = [sys.argv[0]]
        import_to_mongo.main()
    print(f"\nKul samay: {(time.time() - t0) / 60:.1f} minute")


if __name__ == "__main__":
    freeze_support()
    main()
