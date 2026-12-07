"""
build_full_rows.py  —  Excel ki POORI price grid (har variant, har saal, har km) -> MongoDB rows

Har Excel row = ek document  (collection: pricegrid_rows)
    brandname, gridModel, gridVariant, year, km, exShowroom,
    fair_low, fair_high, good_low, good_high, vgood_low, vgood_high, exc_low, exc_high,
    variantId / modelId / brandId   (Mongo IDs - jitna match hua)
    matchStatus : "variant"  -> variant _id mila
                  "model"    -> sirf model mila (modelId + brandId)
                  "brand"    -> sirf brand mila (brandId)
                  "none"     -> brand bhi Mongo me nahi
    flag        : null  (sahi row)  ya  reason (template row / trend se alag / 3x alag / price ratio check)
    sourceFile  : kaun si Excel file

Duplicate Excel files (jaise Toyota.xlsx do jagah) me same row do baar nahi aati - latest file wali rakhi jaati hai.

Input : grid_full.json, mongo_index.json, output\\match_report.csv, output\\grid_anomalies.csv
Output: output\\pricegrid_rows.jsonl
"""
import os, sys, csv, json, collections

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import match_grid_to_mongo as M

PRICE_KEYS = M.PRICE_KEYS


def make_name_matcher(IDX):
    """Naam se variant dhoondho (saal range ignore) - hard rules: grade / engine / model no. / fuel / gearbox."""
    import difflib
    by = collections.defaultdict(list)
    models = collections.defaultdict(dict)
    for v in IDX["variants"]:
        v.setdefault("_tok", M.tokens(v["name"]))
        v.setdefault("_c", M.compact(v["name"]))
        v.setdefault("_f", M.mongo_fuel(v["fuel"]) or M.fuel_of(v["name"]))
        v.setdefault("_t", M.mongo_trans(v["trans"]) or M.trans_of(v["name"]))
        v.setdefault("_s", M.yr(v["start"], 1990))
        v.setdefault("_e", M.yr(v["end"], M.CUR) or M.CUR)
        mkey = M.key(M.strip_years(v["model"])) or M.key(v["model"])   # "A6[2011-2015]" -> "A6"
        by[(v["brand"], mkey)].append(v)
        models[v["brand"]][mkey] = v["model"]

    def model_keys(brand, mk, mname):
        """[(model_key, penalty)] - exact model pehle, fir milte-julte (A3 CABRIOLET -> A3)."""
        ms = models.get(brand, {})
        if (brand, mk) in M.MODEL_ALIAS and M.key(M.MODEL_ALIAS[(brand, mk)]) in ms:
            return [(M.key(M.MODEL_ALIAS[(brand, mk)]), 0.0)]
        out = [(mk, 0.0)] if mk in ms else []
        c = [k for k in ms if k != mk and min(len(k), len(mk)) >= 2 and (k.startswith(mk) or mk.startswith(k))]
        out += [(k, 0.05) for k in sorted(c, key=lambda k: -min(len(k), len(mk)))[:3]]
        if not out:
            out = [(k, 0.05) for k in difflib.get_close_matches(mk, list(ms), n=1, cutoff=0.82)]
        return out

    cache = {}

    def match(brand, mk, mname, tname, year):
        ck = (brand, mk, tname)
        if ck not in cache:
            mkeys = model_keys(brand, mk, mname)
            gtok_t, gc = M.tokens(tname), M.compact(tname)
            gf, gfx = M.fuel_of(tname + " " + mname, explicit=True)
            gt_ = M.trans_of(tname)
            scored = []
            for k, mpen in mkeys:
                exact_model = (k == mk)
                for v in by[(brand, k)]:
                    if exact_model:
                        gtok, vt = gtok_t, v["_tok"]
                    else:
                        gtok = M.tokens(mname + " " + tname) - (M.tokens(v["model"]) & M.tokens(mname))
                        vt = M.tokens(v["model"] + " " + v["name"]) - (M.tokens(v["model"]) & M.tokens(mname))
                    gcore, vcore = M.core(gtok), M.core(vt)
                    if gcore and vcore and not (gcore & vcore) and not M.joined_match(gcore, vcore) and gc != v["_c"]:
                        continue
                    gd, vd = M.disp(gtok), M.disp(vt)
                    if gd and vd and not (gd & vd):
                        continue
                    gn = {x for x in gcore if x.isdigit() and len(x) == 3}
                    vn = {x for x in vcore if x.isdigit() and len(x) == 3}
                    if gn and vn and not (gn & vn):
                        continue
                    g2 = {x for x in gtok if x.isdigit() and len(x) == 2}
                    v2 = {x for x in vt if x.isdigit() and len(x) == 2}
                    if g2 and v2 and not (g2 & v2):
                        continue                         # Audi 40 TFSI vs 45 TFSI
                    same_name = gc and gc == v["_c"] and (exact_model or (len(mk) >= 4 and k.startswith(mk)))
                    if not same_name and gfx and v["_f"] and v["_f"] != gf:
                        continue
                    if not same_name and gt_ and v["_t"] and ((gt_ in M.AUTO) != (v["_t"] in M.AUTO)):
                        continue
                    if gc and gc == v["_c"]:
                        sim = 1.0
                    elif gtok and gtok == vt:
                        sim = 0.98
                    elif not gtok or not vt:
                        sim = 0.3
                    else:
                        sim = len(gtok & vt) / len(gtok | vt)
                        if gtok <= vt or vt <= gtok:
                            sim = max(sim, 0.75 * min(len(gtok), len(vt)) / max(len(gtok), len(vt)) + 0.2)
                        if gc and v["_c"]:
                            sim = max(sim, 0.92 * difflib.SequenceMatcher(None, gc, v["_c"]).ratio())
                    gm_, vm_ = gtok & {"O", "PLUS"}, vt & {"O", "PLUS"}
                    if gcore and vcore and gm_ == vm_:
                        if gcore == vcore or M.joined_match(gcore, vcore):
                            sim = max(sim, 0.9)          # grade bilkul same (V == V, ZDI PLUS == ZDi Plus)
                        elif gcore <= vcore or vcore <= gcore:
                            sim = max(sim, 0.68)
                    if (gcore and not vcore) or (not gcore and vcore):
                        sim -= 0.15
                    if gm_ != vm_:
                        sim -= 0.10
                    sim -= mpen
                    if not gt_ and v["_t"] in M.AUTO:
                        sim -= 0.05                      # Excel me AT nahi likha -> manual pehle
                    if not gfx and v["_f"] and v["_f"] != "Petrol":
                        sim -= 0.05                      # Excel me fuel nahi likha -> petrol pehle
                    if sim >= 0.6:
                        scored.append((round(sim, 3), v))
            if scored:
                top = max(sc for sc, _ in scored)
                scored = [(sc, v) for sc, v in scored if sc >= top - 0.02]   # sabse achhe naam wale
            cache[ck] = scored
        best, bkey = None, None
        for sc, v in cache[ck]:
            gap = 0 if v["_s"] <= year <= v["_e"] else min(abs(year - v["_s"]), abs(year - v["_e"]))
            kk = (gap, -sc)
            if bkey is None or kk < bkey:
                best, bkey = v, kk
        return best

    return match


def main(grid_path, index_path, outdir, brands_path=None, models_path=None):
    G = json.load(open(grid_path, encoding="utf-8"))
    IDX = json.load(open(index_path, encoding="utf-8"))

    # ---- 1. dedupe (same as matching: latest file wins)
    best = {}
    for row in G["rows"]:
        make, model, trim, year, ex, km = row[:6]
        prices, rel, mt = row[6:14], row[14], row[15]
        bu = M.clean(make).upper()
        if bu in ("", ".", "S", "MAKE"):
            continue
        brand = M.BRAND_MAP.get(bu, M.clean(make).title())
        k = (brand, M.key(model), M.key(trim) or "STANDARD", year, km)
        if k not in best or mt > best[k][3]:
            best[k] = (M.clean(model), M.clean(trim) or "Standard", ex, mt, rel, prices)
    # ex-showroom per trim-year (10k row par hota hai)
    ex_ty = {}
    for (b, mk, tk, y, km), (mn, tn, ex, mt, rel, pr) in best.items():
        if ex and (km == 10000 or (b, mk, tk, y) not in ex_ty):
            ex_ty[(b, mk, tk, y)] = ex

    # ---- 2. Mongo lookups
    vinfo = {v["_id"]: v for v in IDX["variants"]}
    brand_id = collections.Counter()
    brand_ids = collections.defaultdict(collections.Counter)
    model_ids = collections.defaultdict(collections.Counter)     # (brand, modelkey) -> modelId
    for v in IDX["variants"]:
        if v.get("brandId"):
            brand_ids[v["brand"]][v["brandId"]] += 1
        if v.get("modelId"):
            model_ids[(v["brand"], M.key(v["model"]))][v["modelId"]] += 1
    bid = {b: c.most_common(1)[0][0] for b, c in brand_ids.items()}
    mid = {k: c.most_common(1)[0][0] for k, c in model_ids.items()}
    mname_of = {}
    for v in IDX["variants"]:
        mname_of[(v["brand"], M.key(v["model"]))] = v["model"]

    # ---- 2b. REAL brand / model files se IDs (naam milakar)
    import difflib
    brand_by_key, brand_name_of = {}, {}
    if brands_path:
        for d in json.load(open(brands_path, encoding="utf-8")):
            nm = ((d.get("sectionData") or {}).get("brand") or {}).get("name")
            if nm:
                brand_by_key[M.key(nm)] = str(d["_id"])
                brand_name_of[str(d["_id"])] = nm.strip()
    var_count = collections.Counter(v.get("modelId") for v in IDX["variants"])
    models_by_brand = collections.defaultdict(lambda: collections.defaultdict(list))   # brandId -> key -> [ids]
    model_name_of, model_ids_all = {}, set()
    if models_path:
        for d in json.load(open(models_path, encoding="utf-8")):
            m = (d.get("sectionData") or {}).get("model") or {}
            if m.get("name"):
                mid_ = str(d["_id"])
                models_by_brand[str(m.get("brandId"))][M.key(m["name"])].append(mid_)
                model_name_of[mid_] = m["name"].strip()
                model_ids_all.add(mid_)

    def brand_id_for(brand):
        if brand_by_key:
            return brand_by_key.get(M.key(brand))
        return bid.get(brand)

    def pick(ids):
        return max(ids, key=lambda i: var_count.get(i, 0))

    model_cache = {}

    def model_id_by_name(brand_id, brand, grid_model):
        ck = (brand_id, grid_model)
        if ck in model_cache:
            return model_cache[ck]
        ms = models_by_brand.get(brand_id) or {}
        mk = M.key(grid_model)
        res = None
        if ms:
            ak = M.key(M.MODEL_ALIAS.get((brand, mk), "")) if (brand, mk) in M.MODEL_ALIAS else None
            if ak and ak in ms:
                res = pick(ms[ak])
            elif mk in ms:
                res = pick(ms[mk])
            else:
                c = [k for k in ms if min(len(k), len(mk)) >= 2 and (k.startswith(mk) or mk.startswith(k))]
                if c:
                    res = pick(ms[sorted(c, key=lambda k: -min(len(k), len(mk)))[0]])
                else:
                    gt = M.tokens(grid_model)
                    sc = []
                    for k, ids in ms.items():
                        nt = M.tokens(model_name_of[ids[0]])
                        if gt and nt and len(gt & nt) / len(gt | nt) >= 0.5:
                            sc.append((len(gt & nt) / len(gt | nt), k))
                    if sc:
                        res = pick(ms[max(sc)[1]])
                    else:
                        cl = difflib.get_close_matches(mk, list(ms), n=1, cutoff=0.82)
                        if cl:
                            res = pick(ms[cl[0]])
        model_cache[ck] = res
        return res

    # ---- 3. matching result (trim-year -> variant) + flags
    rep = os.path.join(outdir, "match_report.csv")
    ty_vid, ty_check, trim_model = {}, {}, {}
    with open(rep, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            t = (r["Brand"], M.key(r["Grid Model"]), M.key(r["Grid Variant"]) or "STANDARD")
            y = int(r["Year"])
            ty_vid[(t, y)] = r["Mongo variant _id"]
            if r.get("Check", "OK") == "CHECK":
                ty_check[(t, y)] = "price ratio check (grid value same model ke baaki variants se alag)"
            trim_model[t] = r["modelId"]
    flags = {}
    with open(os.path.join(outdir, "grid_anomalies.csv"), encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            t = (r["Brand"], M.key(r["Grid Model"]), M.key(r["Grid Variant"]) or "STANDARD")
            flags[(t, int(r["Year"]))] = r["Reason"]
    flags.update(ty_check)

    # trim ke dusre saal jis variant par gaye -> flagged saal ke liye bhi wahi variant (agar year range me ho)
    trim_vids = collections.defaultdict(set)
    for (t, y), vid in ty_vid.items():
        trim_vids[t].add(vid)

    def variant_for(t, y):
        if (t, y) in ty_vid:
            return ty_vid[(t, y)]
        for vid in trim_vids.get(t, ()):
            v = vinfo.get(vid)
            if v and M.yr(v["start"], 1990) - 1 <= y <= (M.yr(v["end"], M.CUR) or M.CUR) + 1:
                return vid
        return None

    # model match for trims with no variant match
    def model_for(brand, mk, t):
        if t in trim_model and trim_model[t]:
            return trim_model[t]
        if (brand, mk) in M.MODEL_ALIAS:
            ak = M.key(M.MODEL_ALIAS[(brand, mk)])
            if (brand, ak) in mid:
                return mid[(brand, ak)]
        return mid.get((brand, mk))

    # ---- 4. write rows
    name_match = make_name_matcher(IDX)
    out_path = os.path.join(outdir, "pricegrid_rows.jsonl")
    cnt = collections.Counter()
    ent_b, ent_m = collections.defaultdict(bool), collections.defaultdict(bool)
    ent_v, ent_ty = collections.defaultdict(bool), collections.defaultdict(bool)
    unm_v = {}
    orphan_models = {}
    link_issues = {}
    with open(out_path, "w", encoding="utf-8") as f:
        for (brand, mk, tk, y, km), (mn, tn, ex, mt, rel, pr) in sorted(best.items()):
            t = (brand, mk, tk)
            vid = variant_for(t, y)
            v = vinfo.get(vid) if vid else None
            vmatch = "exact (naam + saal)" if v else None
            if not v:
                nv = name_match(brand, mk, mn, tn, y)
                if nv:
                    vid, v, vmatch = nv["_id"], nv, "naam (saal range alag)"
                    cnt["name_only_rows"] += 1
            brand_id = brand_id_for(brand)
            if v and v.get("brandId") and (not brand_by_key or v["brandId"] in brand_name_of):
                brand_id = v["brandId"]
            model_src = None
            if models_path:
                if v and v.get("modelId") in model_ids_all:
                    model_id, model_src = v["modelId"], "model-file"
                else:
                    model_id = model_id_by_name(brand_id, brand, mn) if brand_id else None
                    model_src = "model-file" if model_id else None
                    if v and model_id and v.get("modelId") and v["modelId"] != model_id:
                        link_issues[vid] = (brand, v["model"], v["name"].strip(), v["modelId"], model_id,
                                            model_name_of.get(model_id, ""))
                    if not model_id:          # model file me nahi -> variant file wali modelId
                        model_id = v["modelId"] if v else model_for(brand, mk, t)
                        if model_id:
                            model_src = "variant-file (model file me nahi)"
                            orphan_models[(brand, mn.upper())] = model_id
            else:
                model_id = v["modelId"] if v else model_for(brand, mk, t)
            status = "variant" if v else ("model" if model_id else ("brand" if brand_id else "none"))
            flag = None          # sab rows normal - koi alag/flag nahi (2025, 2026 bhi)
            cnt[status] += 1
            ent_b[brand] |= bool(brand_id)
            ent_m[(brand, mn.upper())] |= bool(model_id)
            ent_v[(brand, mn.upper(), tn.upper())] |= bool(v)
            ent_ty[(brand, mn.upper(), tn.upper(), y)] |= bool(v)
            if not v and len(unm_v) < 200000:
                unm_v.setdefault((brand, mn, tn), set()).add(y)
            if flag:
                cnt["flagged"] += 1
            exs = ex_ty.get((brand, mk, tk, y))
            doc = {
                "_id": f"{brand}|{mk}|{tk}|{y}|{km}",
                "brandname": brand, "gridModel": mn, "gridVariant": tn, "year": y, "km": km,
                "exShowroom": int(round(exs)) if exs else None,
                **{k: int(pr[i]) for i, k in enumerate(PRICE_KEYS)},
                "variantId": vid if v else None, "modelId": model_id, "brandId": brand_id,
                "mongoBrand": brand_name_of.get(brand_id) if brand_by_key else brand,
                "mongoModel": model_name_of.get(model_id) or (v["model"] if v else mname_of.get((brand, mk))),
                "mongoVariant": v["name"].strip() if v else None,
                "matchStatus": status, "variantMatch": vmatch, "modelIdSource": model_src, "city": "Ahmedabad",
                "sourceFile": rel, "source": "price-grid-excel",
            }
            f.write(json.dumps(doc, ensure_ascii=False) + "\n")
    total = sum(cnt[s] for s in ("variant", "model", "brand", "none"))
    stats = {"rows_total": total, "with_variantId": cnt["variant"], "with_modelId_only": cnt["model"],
             "with_brandId_only": cnt["brand"], "no_id": cnt["none"], "flagged_rows": cnt["flagged"],
             "trim_years": len({k[:4] for k in best})}
    def part(d):
        ok = sum(1 for x in d.values() if x)
        return ok, len(d) - ok, len(d)
    b_ok, b_no, b_t = part(ent_b)
    m_ok, m_no, m_t = part(ent_m)
    v_ok, v_no, v_t = part(ent_v)
    ty_ok, ty_no, ty_t = part(ent_ty)
    stats["summary"] = {
        "brands": {"total": b_t, "matched": b_ok, "not_matched": b_no},
        "models": {"total": m_t, "matched": m_ok, "not_matched": m_no},
        "variants": {"total": v_t, "matched": v_ok, "not_matched": v_no},
        "variant_years": {"total": ty_t, "matched": ty_ok, "not_matched": ty_no},
        "rows": {"total": total, "with_variantId": cnt["variant"], "variantId_by_name_only": cnt["name_only_rows"], "with_modelId": cnt["variant"] + cnt["model"],
                 "with_brandId": total - cnt["none"]},
    }
    with open(os.path.join(outdir, "unmatched_brands.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f); w.writerow(["Excel Brand"])
        for b, ok in sorted(ent_b.items()):
            if not ok: w.writerow([b])
    with open(os.path.join(outdir, "unmatched_models.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f); w.writerow(["Excel Brand", "Excel Model", "Mongo modelId (khud likho)"])
        for (b, m), ok in sorted(ent_m.items()):
            if not ok: w.writerow([b, m, ""])
    with open(os.path.join(outdir, "models_not_in_model_file.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f); w.writerow(["Excel Brand", "Excel Model", "modelId (variant file se, model file me nahi hai)"])
        for (b, m), i in sorted(orphan_models.items()):
            w.writerow([b, m, i])
    stats["summary"]["models"]["matched_via_variant_file_only"] = len(orphan_models)
    with open(os.path.join(outdir, "variant_model_link_issues.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["variant _id", "Brand", "Variant ka model naam", "Variant naam",
                    "Variant me modelId (model file me NAHI hai)", "Sahi modelId (model file)", "Model file naam"])
        for vid_, r_ in sorted(link_issues.items(), key=lambda a: (a[1][0], a[1][1], a[1][2])):
            w.writerow([vid_, *r_])
    stats["summary"]["variant_model_link_issues"] = len(link_issues)
    with open(os.path.join(outdir, "unmatched_variants.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f); w.writerow(["Brand", "Grid Model", "Grid Variant", "Years (match nahi hue)", "Year", "Mongo variant _id"])
        for (b, m, t), ys in sorted(unm_v.items()):
            w.writerow([b, m, t, " ".join(str(x) for x in sorted(ys)), "", ""])
    json.dump(stats, open(os.path.join(outdir, "rows_stats.json"), "w"), indent=2)
    return stats


if __name__ == "__main__":
    print(json.dumps(main(*sys.argv[1:6]), indent=2))
