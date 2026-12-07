"""
build_variant_docs.py  —  pricegrid_rows.jsonl  ->  aapke MongoDB export jaisa format + ID report

Format (aapki brand/model/variant JSON files jaisa - ek array, har object ek document):
[
  {
    "_id": "1753075699818",                         <- variant _id (variant file wali)
    "sectionData": {
      "pricegrid": {
        "brandId": "...", "modelId": "...", "variantId": "1753075699818",
        "brandname": "Maruti Suzuki", "modelname": "Swift", "variantname": "ZXi [2018-2019]",
        "city": "Ahmedabad", "source": "price-grid-excel",
        "prices": [
          { "year": 2019, "km": 10000, "exShowroom": 688016,
            "fair_low": ..., "fair_high": ..., "good_low": ..., "good_high": ...,
            "vgood_low": ..., "vgood_high": ..., "exc_low": ..., "exc_high": ...,
            "gridModel": "Swift", "gridVariant": "ZXI", "variantMatch": "...", "sourceFile": "..." },
          ...  (har saal, har km ek object)
        ]
      }
    }
  },
  ...
]
Jo Excel variant kisi variant _id se match nahi hua, wo bhi isi format me alag file me
(_id = "grid|Brand|Model|Variant", brandId/modelId jitna mila).

Output:
  variantpricegrid.json        -> match hue variants (ek object = ek variant _id)
  pricegrid_unmatched.json     -> match nahi hue Excel variants (data chhoota nahi)
  ID_REPORT.txt                -> brand / model / variant IDs: kitni match, kitni nahi
  brand_ids.csv, model_ids.csv, variant_ids.csv -> har ID: price mila ya nahi
"""
import os, sys, json, csv, collections

PRICE_KEYS = ["fair_low", "fair_high", "good_low", "good_high", "vgood_low", "vgood_high", "exc_low", "exc_high"]


def _load(path, section):
    out = {}
    for d in json.load(open(path, encoding="utf-8")):
        _id = d["_id"]
        if isinstance(_id, dict):
            _id = next(iter(_id.values()))
        out[str(_id)] = (d.get("sectionData") or {}).get(section) or {}
    return out


def main(outdir, brands_path, models_path, variants_path):
    rows_path = os.path.join(outdir, "pricegrid_rows.jsonl")
    B = _load(brands_path, "brand")
    Mo = _load(models_path, "model")
    V = _load(variants_path, "variant")

    docs = {}          # variantId -> doc
    unm = {}           # grid key -> doc
    seen_slot = {}     # (variantId, year, km) -> index in prices
    n_rows = n_extra = 0
    with open(rows_path, encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            n_rows += 1
            price = {"year": r["year"], "km": r["km"], "exShowroom": r.get("exShowroom"),
                     **{k: r[k] for k in PRICE_KEYS},
                     "gridModel": r["gridModel"], "gridVariant": r["gridVariant"],
                     "variantMatch": r.get("variantMatch"), "sourceFile": r.get("sourceFile")}
            vid = r.get("variantId")
            if vid:
                d = docs.get(vid)
                if d is None:
                    v = V.get(vid, {})
                    d = docs[vid] = {"_id": vid, "sectionData": {"pricegrid": {
                        "brandId": r.get("brandId"), "modelId": r.get("modelId"), "variantId": vid,
                        "brandname": v.get("brandname") or r.get("mongoBrand") or r["brandname"],
                        "modelname": (Mo.get(r.get("modelId")) or {}).get("name") or v.get("modelname") or r.get("mongoModel"),
                        "variantname": (v.get("name") or r.get("mongoVariant") or "").strip(),
                        "city": "Ahmedabad", "source": "price-grid-excel",
                        "prices": [], "otherGridPrices": []}}}
                pg = d["sectionData"]["pricegrid"]
                slot = (vid, r["year"], r["km"])
                if slot not in seen_slot:
                    seen_slot[slot] = len(pg["prices"])
                    pg["prices"].append(price)
                else:
                    # same variant + saal + km ke liye dusri Excel row: exact match wali ko "prices" me rakho
                    i = seen_slot[slot]
                    old = pg["prices"][i]
                    if (price["variantMatch"] or "").startswith("exact") and not (old["variantMatch"] or "").startswith("exact"):
                        pg["prices"][i] = price
                        pg["otherGridPrices"].append(old)
                    else:
                        pg["otherGridPrices"].append(price)
                    n_extra += 1
            else:
                gk = f'grid|{r["brandname"]}|{r["gridModel"]}|{r["gridVariant"]}'
                d = unm.get(gk)
                if d is None:
                    d = unm[gk] = {"_id": gk, "sectionData": {"pricegrid": {
                        "brandId": r.get("brandId"), "modelId": r.get("modelId"), "variantId": None,
                        "brandname": r.get("mongoBrand") or r["brandname"],
                        "modelname": r.get("mongoModel") or r["gridModel"], "variantname": r["gridVariant"],
                        "matchStatus": r.get("matchStatus"),
                        "city": "Ahmedabad", "source": "price-grid-excel", "prices": []}}}
                d["sectionData"]["pricegrid"]["prices"].append(price)

    for d in docs.values():
        pg = d["sectionData"]["pricegrid"]
        pg["prices"].sort(key=lambda p: (p["year"], p["km"]))
        if not pg["otherGridPrices"]:
            del pg["otherGridPrices"]
    vdocs = sorted(docs.values(), key=lambda d: (d["sectionData"]["pricegrid"]["brandname"] or "",
                                                 d["sectionData"]["pricegrid"]["modelname"] or "",
                                                 d["sectionData"]["pricegrid"]["variantname"] or ""))
    udocs = sorted(unm.values(), key=lambda d: d["_id"])
    with open(os.path.join(outdir, "variantpricegrid.json"), "w", encoding="utf-8") as f:
        json.dump(vdocs, f, ensure_ascii=False, indent=1)
    with open(os.path.join(outdir, "pricegrid_unmatched.json"), "w", encoding="utf-8") as f:
        json.dump(udocs, f, ensure_ascii=False, indent=1)

    # ---------------- ID report (aapki files ki har ID: price mila ya nahi)
    v_rows = {vid: len(d["sectionData"]["pricegrid"]["prices"]) for vid, d in docs.items()}
    m_rows, b_rows = collections.Counter(), collections.Counter()
    for d in list(docs.values()) + list(unm.values()):
        pg = d["sectionData"]["pricegrid"]
        n = len(pg["prices"])
        if pg.get("modelId"):
            m_rows[pg["modelId"]] += n
        if pg.get("brandId"):
            b_rows[pg["brandId"]] += n

    def write(name, ids, label, rowsmap):
        with open(os.path.join(outdir, name), "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["_id", *label, "Price mila (match)", "Price rows"])
            for i, cols in ids:
                w.writerow([i, *cols, "HAAN" if rowsmap.get(i) else "NAHI", rowsmap.get(i, 0)])

    write("brand_ids.csv", sorted(((i, [b.get("name", "")]) for i, b in B.items()), key=lambda x: x[1]),
          ["Brand"], b_rows)
    write("model_ids.csv", sorted(((i, [m.get("brandname", ""), m.get("name", "")]) for i, m in Mo.items()),
                                  key=lambda x: x[1]), ["Brand", "Model"], m_rows)
    write("variant_ids.csv", sorted(((i, [v.get("brandname", ""), v.get("modelname", ""), (v.get("name") or "").strip(),
                                          v.get("statrtyear", ""), v.get("endyear", "")]) for i, v in V.items()),
                                    key=lambda x: x[1]),
          ["Brand", "Model", "Variant", "Start", "End"], v_rows)

    def cnt(ids, rowsmap):
        yes = sum(1 for i in ids if rowsmap.get(i))
        return len(ids), yes, len(ids) - yes

    # modelIds jo model file me nahi par data me hai (variant file wali purani IDs)
    extra_models = [i for i in m_rows if i not in Mo]
    st = {
        "brand": cnt(list(B), b_rows), "model": cnt(list(Mo), m_rows), "variant": cnt(list(V), v_rows),
        "variant_docs": len(vdocs), "unmatched_docs": len(udocs), "rows_total": n_rows,
        "rows_in_variant_docs": sum(len(d["sectionData"]["pricegrid"]["prices"]) for d in vdocs),
        "rows_extra_same_slot": n_extra,
        "rows_in_unmatched_docs": sum(len(d["sectionData"]["pricegrid"]["prices"]) for d in udocs),
        "model_ids_not_in_model_file": len(extra_models),
    }
    return st


def report_lines(st):
    L = []
    L.append("=" * 70)
    L.append(" ID REPORT  -  aapki brand / model / variant files ki IDs")
    L.append("=" * 70)
    L.append(f" {'':10}{'Total IDs':>12}{'Price mila':>14}{'Price nahi mila':>18}{'%':>9}")
    for name, k in (("Brand", "brand"), ("Model", "model"), ("Variant", "variant")):
        t, y, n = st[k]
        L.append(f" {name:10}{t:>12,}{y:>14,}{n:>18,}{(100 * y / t if t else 0):>8.1f}%")
    L.append("-" * 70)
    L.append(f" MongoDB documents (aapki JSON jaisa format, ek object = ek variant _id):")
    L.append(f"   variantpricegrid    : {st['variant_docs']:,} documents  "
             f"({st['rows_in_variant_docs']:,} price objects + {st['rows_extra_same_slot']:,} extra Excel rows)")
    L.append(f"   pricegrid_unmatched : {st['unmatched_docs']:,} documents  ({st['rows_in_unmatched_docs']:,} price objects)"
             "  <- Excel variants jinki variant ID nahi mili")
    L.append(f"   Excel rows kul      : {st['rows_total']:,}  (sab kahin na kahin store)")
    if st.get("model_ids_not_in_model_file"):
        L.append(f"   (+{st['model_ids_not_in_model_file']} modelIds variant file wali, model file me nahi)")
    L.append("-" * 70)
    L.append(" Har ID ki list:  output\\brand_ids.csv, model_ids.csv, variant_ids.csv  (Price mila: HAAN / NAHI)")
    L.append("=" * 70)
    return L


if __name__ == "__main__":
    st = main(*sys.argv[1:5])
    print("\n".join(report_lines(st)))
