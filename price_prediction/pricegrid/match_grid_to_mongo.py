"""
match_grid_to_mongo.py
Excel price grid  ->  MongoDB variant _id  matching  +  import-ready documents.

Input : grid_full.json (extract_full_grid.py ka output), mongo_index.json (variant + model export se)
Output: variantpricegrid.json     -> MongoDB collection "variantpricegrid" (ek document = ek Mongo variant _id)
        unmatched_grid.csv        -> grid ki jo rows kisi Mongo variant se match nahi hui
        match_report.csv          -> har grid trim -> kis Mongo variant/_id par gaya, score ke saath
"""
import json, re, sys, csv, os, collections, statistics

CUR = 2026
MANUAL_PATH = None
KM_POINTS = list(range(10000, 260001, 10000))
PRICE_KEYS = ["fair_low", "fair_high", "good_low", "good_high", "vgood_low", "vgood_high", "exc_low", "exc_high"]

# Excel brand naam  ->  Mongo brandname
BRAND_MAP = {
    "MARUTI SUZUKI": "Maruti Suzuki", "MARUTI": "Maruti Suzuki", "HYUNDAI": "Hyundai", "HYUNJDAI": "Hyundai",
    "TATA": "Tata", "AUDI": "Audi", "MERCEDES-BENZ": "Mercedes-Benz", "MERCEDES BENZ": "Mercedes-Benz",
    "HONDA": "Honda", "LAND ROVER": "Land Rover", "TOYOTA": "Toyota", "TOYOTO": "Toyota", "TOYATA": "Toyota",
    "RENAULT": "Renault", "FORD": "Ford", "VOLKSWAGEN": "Volkswagen", "NISSAN": "Nissan", "SKODA": "Skoda",
    "KIA": "Kia", "PORSCHE": "Porsche", "FIAT": "Fiat", "MG": "MG", "M G": "MG",
    "LAMBOURGINI": "Lamborghini", "LAMBORGHINI": "Lamborghini", "ASTON MARTIN": "Aston Martin",
    "BENTLEY": "Bentley", "MITSUBISHI": "Mitsubishi", "MASERATI": "Maserati", "LEXUS": "Lexus",
    "FERRARI": "Ferrari", "ROLLS-ROYCE": "Rolls-Royce", "ROLLS ROYCE": "Rolls-Royce",
    "MAHINDRA RENAULT": "Mahindra-Renault", "HM": "Hindustan Motors", "PREMIER": "Premier",
    "ISUZU": "Isuzu", "FORCE": "Force Motors", "BMW": "BMW", "CITROEN": "Citroen", "MCLAREN": "McLaren",
    "JAGUAR": "Jaguar", "MAHINDRA": "Mahindra", "MAYBACH": "Maybach", "BUGATTI": "Bugatti", "BYD": "BYD",
    "DC": "DC", "MINI": "MINI", "PMV": "PMV", "PRAVAIG": "Pravaig", "CHRYSLER": "Chrysler",
}

# Excel model naam (galat spelling)  ->  Mongo modelname
MODEL_ALIAS = {
    ("Land Rover", "RRVELAR"): "Range Rover Velar", ("Land Rover", "RRSPORT"): "Range Rover Sport",
    ("Land Rover", "RREVOQUE"): "Range Rover Evoque",
    ("Fiat", "GRANDEPUTO"): "Punto", ("Fiat", "GRANDPUTO"): "Punto", ("Fiat", "AVVENTURE"): "Avventura",
    ("Maserati", "GRANDTOURISMO"): "GranTurismo", ("Porsche", "BOXTER"): "Boxster",
    ("Tata", "GRANDEDICOR"): "Indica V2", ("Mercedes-Benz", "GT4DOORCOUPE"): "AMG GT 4-Door Coupe",
    ("Maruti Suzuki", "SWIFTDZIRE"): "Dzire", ("Maruti Suzuki", "ZENESTILO"): "Estilo",
    ("Honda", "CITYEHEV"): "City Hybrid eHEV", ("Audi", "Q8ETRONSPORTBACK"): "Q8 Sportback e-tron",
    ("Mercedes-Benz", "SLCLASS"): "SL", ("Mercedes-Benz", "SLS"): "SLS AMG",
    ("Tata", "SAFARISTROME"): "Safari Storme", ("Mitsubishi", "LANCEREVOLUATION"): "Lancer Evolution",
    ("Mercedes-Benz", "ECLASSALLTERRIAN"): "E-Class All Terrain", ("Mercedes-Benz", "AMGE53CABROILET"): "AMG E53 Cabriolet",
}

STOP = {"BS", "BSIII", "BSIV", "BSVI", "BS3", "BS4", "BS6", "III", "IV", "VI", "II", "NEW", "WITH", "AND", "THE",
        "EDITION", "SPECIAL"}
SYN = {"OPTION": "O", "OPTIONAL": "O", "OPT": "O", "AUTOMATIC": "AT", "MANUAL": "MT", "DSL": "DIESEL",
       "PETROL": "PETROL", "STANDARD": "STD", "BASE": "STD", "AGS": "AMT", "CRDI": "CRDI", "VTVT": "VTVT", "DUALTONE": "DT",
       "SEATER": "STR", "SEATS": "STR", "S": "S"}


def clean(s):
    return re.sub(r"\s+", " ", str(s or "").replace("\xa0", " ").replace("\n", " ")).strip()


def key(s):
    return re.sub(r"[^A-Z0-9]", "", clean(s).upper())


def strip_years(s):
    s = re.sub(r"\[[^\]]*\]", " ", clean(s))                    # "[2023-2025]"
    s = re.sub(r"\b(19|20)\d{2}\s*-\s*(19|20)\d{2}\b", " ", s)   # "2022-2026"
    return s


def bs_tag(s):
    t = clean(s).upper().replace("-", " ")
    m = re.search(r"\bBS\s*(III|IV|VI|3|4|6)\b|\bBS(III|IV|VI|3|4|6)\b", t)
    if not m:
        return ""
    g = (m.group(1) or m.group(2))
    return {"III": "3", "IV": "4", "VI": "6"}.get(g, g)


def compact(s):
    s = strip_years(s).upper()
    s = re.sub(r"\bBS\s*-?\s*(III|IV|VI|3|4|6)\b", " ", s)
    s = s.replace("+", "PLUS").replace("(O)", "O")
    return re.sub(r"[^A-Z0-9]", "", s)


GENERIC = {"PETROL", "DIESEL", "CNG", "HYBRID", "ELECTRIC", "EV", "MT", "AT", "AMT", "CVT", "DCT", "DSG", "DCA",
           "IMT", "TC", "AUTOMATIC", "MANUAL", "SPEED", "TURBO", "EDITION", "DT", "DUALTONE", "STR", "SEATER",
           "IVTEC", "IDTEC", "VTEC", "DTEC", "CRDI", "VTVT", "KAPPA", "TSI", "TDI", "TFSI", "MPI", "REVOTRON",
           "REVOTORQ", "QUADRAJET", "SAFIRE", "DICOR", "DURATORQ", "DURATEC", "MULTIJET", "DDIS", "VVT", "KSERIES",
           "4X2", "4X4", "2WD", "4WD", "AWD", "FWD", "RWD", "QUATTRO", "4MATIC", "XDRIVE", "SDRIVE", "PS", "BHP", "HP",
           "D", "P", "I", "L", "WITH", "AIRBAG", "AIRBAGS", "ABS", "NEW", "LIMITED", "SPECIAL", "ANNIVERSARY",
           "DARK", "BLACK", "RED", "GOLD", "CAMO", "KAZIRANGA", "JET", "OPT", "MILD", "LWB", "SWB", "ENGINE"}
MODIFIERS = {"O", "+", "PLUS"}


def tokens(s):
    s = strip_years(s).upper()
    s = re.sub(r"\bBS\s*-?\s*(III|IV|VI|3|4|6)\b", " ", s)
    s = re.sub(r"\bI\s*-\s*(VTEC|DTEC)\b", r" I\1 ", s)          # "I - VTEC" -> IVTEC
    s = re.sub(r"(\d\.\d)\s*L\b", r"\1", s)                      # 1.2L -> 1.2
    s = s.replace("+", " PLUS ").replace("(O)", " O ").replace("DUAL TONE", "DUALTONE")
    out = set()
    for t in re.findall(r"[A-Z0-9]+(?:\.[0-9]+)?", s):
        t = SYN.get(t, t)
        if t in STOP:
            continue
        out.add(t)
    return out


def core(tok):
    """grade tokens (E, V, VX, SX, ZXI, SHARP, HTK ...) - engine/fuel/gearbox words nahi."""
    return {t for t in tok if t not in GENERIC and t not in MODIFIERS
            and (re.match(r"^[1-9]\d{2}$", t) or not re.match(r"^\d+(\.\d+)?$", t))
            and not re.match(r"^\d+(PS|HP|BHP|STR|KWH)$", t)}


def joined_match(a, b):
    """'S'+'LINE' == 'SLINE' jaisa case."""
    ja = {x + y for x in a for y in a if x != y}
    jb = {x + y for x in b for y in b if x != y}
    return bool(ja & b) or bool(jb & a)


def disp(tok):
    return {t for t in tok if re.match(r"^\d\.\d$", t)}


def fuel_of(text, explicit=False):
    t = " " + clean(text).upper() + " "
    f, ex = "Petrol", False
    if re.search(r"\b(EV|ELECTRIC|E-TRON|KWH|KW)\b", t):
        f, ex = "Electric", True
    elif re.search(r"HYBRID|\bHEV\b|\bPHEV\b", t):
        f, ex = "Hybrid", True
    elif "CNG" in t:
        f, ex = "CNG", True
    elif re.search(r"DIESEL|CRDI|\bTDI\b|\bDCI\b|\bD\b|MULTIJET|\bCDI\b|\bDDIS|QUADRAJET|\bD4D\b|DTEC|\bCRDE|\bTDCI|DICOR|MHAWK|VARICOR|REVOTORQ|\bU2\b|\d\.\dD\b|\bD\d{3}\b|\bSD4\b|\bTD4\b|\bTDV\d|\bSDV\d|\b\d{3}D\b|BLUETEC", t):
        f, ex = "Diesel", True
    elif re.search(r"PETROL|REVOTRON|VTEC|VTVT|\bTSI\b|TFSI|\bMPI\b|\bP\d{3}\b|\bSI4\b|SAFIRE|K-?SERIES|\bVVT\b|\bFIRE\b", t):
        f, ex = "Petrol", True
    return (f, ex) if explicit else f


def trans_of(text):
    t = " " + clean(text).upper() + " "
    if re.search(r"\bAMT\b|\bAGS\b", t):
        return "AMT"
    if re.search(r"\bCVT\b|\bIVT\b|MULTITRONIC", t):
        return "CVT"
    if re.search(r"\bDCT\b|\bDSG\b|\bDCA\b|\bPDK\b", t):
        return "DCT"
    if re.search(r"\bAT\b|AUTOMATIC|TIPTRONIC|STEPTRONIC|\bTC\b|\bA/T\b", t):
        return "AT"
    if re.search(r"\bIMT\b", t):
        return "IMT"
    if re.search(r"\bMT\b|\bMANUAL\b|\bM/T\b", t):
        return "MT"
    return ""


AUTO = {"AT", "DCT", "CVT", "AMT"}


def mongo_trans(t):
    t = (t or "").upper()
    if "AMT" in t:
        return "AMT"
    if "CVT" in t:
        return "CVT"
    if "DCT" in t or "DSG" in t:
        return "DCT"
    if "IMT" in t:
        return "IMT"
    if "AUTO" in t:
        return "AT"
    if "MANUAL" in t:
        return "MT"
    return ""


def mongo_fuel(f):
    f = (f or "").upper()
    for k, v in (("HYBRID", "Hybrid"), ("ELECTRIC", "Electric"), ("CNG", "CNG"), ("DIESEL", "Diesel"), ("PETROL", "Petrol")):
        if k in f:
            return v
    return ""


def yr(x, default=None):
    try:
        x = int(str(x).strip()[:4])
        return x if 1940 <= x <= CUR + 1 else default
    except Exception:
        return default


def main(grid_path, index_path, outdir):
    G = json.load(open(grid_path, encoding="utf-8"))
    IDX = json.load(open(index_path, encoding="utf-8"))

    # ---------- 1. grid: dedupe (latest file wins), group by trim-year
    best = {}
    for row in G["rows"]:
        make, model, trim, year, ex, km = row[:6]
        prices = row[6:14]
        rel, mt = row[14], row[15]
        bu = clean(make).upper()
        if bu in ("", ".", "S", "MAKE"):
            continue
        brand = BRAND_MAP.get(bu, clean(make).title())
        k = (brand, key(model), key(trim) or "STANDARD", year, km)
        if k not in best or mt > best[k][3]:
            best[k] = (clean(model), clean(trim) or "Standard", ex, mt, rel, prices)
    trims = collections.defaultdict(lambda: collections.defaultdict(dict))
    tnames, tsrc = {}, {}
    for (brand, mk, tk, year, km), (mname, tname, ex, mt, rel, prices) in best.items():
        d = trims[(brand, mk, tk)][year]
        d[km] = prices
        if ex and km == 10000:
            d["ex"] = ex
        d.setdefault("ex", ex)
        tnames[(brand, mk, tk)] = (mname, tname)
        tsrc[(brand, mk, tk)] = rel
    print(f"grid: {len(trims)} trims, {sum(len(v) for v in trims.values())} trim-years")

    # ---------- 1b. grid ki galat values (typo / template rows) hatao
    import math

    def theil_sen(xs, ys):
        sl = [(ys[j] - ys[i]) / (xs[j] - xs[i]) for i in range(len(xs)) for j in range(i + 1, len(xs)) if xs[j] != xs[i]]
        s_ = statistics.median(sl) if sl else 0.0
        return s_, statistics.median([y - s_ * x for x, y in zip(xs, ys)])

    anomalies = []
    for tkey, years in trims.items():
        ys = sorted(y for y in years if years[y].get("ex"))
        if len(ys) >= 4:
            lx = [math.log(years[y]["ex"]) for y in ys]
            sl, b0 = theil_sen(ys, lx)
            res = [l - (sl * y + b0) for y, l in zip(ys, lx)]
            mad = statistics.median([abs(r) for r in res]) * 1.4826
            thr = max(0.40, 4 * mad)
            for y, r in zip(ys, res):
                if abs(r) > thr:
                    anomalies.append((tkey, y, years[y]["ex"], math.exp(sl * y + b0), "saal-dar-saal trend se bahut alag"))
    model_year = collections.defaultdict(list)
    bad = {(a[0], a[1]) for a in anomalies}
    for tkey, years in trims.items():
        for y, d in years.items():
            if d.get("ex") and (tkey, y) not in bad:
                model_year[(tkey[0], tkey[1], y)].append(d["ex"])
    for tkey, years in trims.items():
        for y, d in years.items():
            if (tkey, y) in bad or not d.get("ex"):
                continue
            arr = model_year[(tkey[0], tkey[1], y)]
            if len(arr) >= 3:
                med = statistics.median(arr)
                if d["ex"] > 3 * med or d["ex"] < med / 3:
                    anomalies.append((tkey, y, d["ex"], med, "same model ke baaki variants se 3x alag"))
    # template rows: trim ka data purane saal tak hai, fir seedha 2025/2026 -> asli nahi
    for tkey, years in trims.items():
        ys = sorted(years)
        for y in ys:
            if y >= CUR - 1 and (tkey, y) not in bad:
                prev = [p for p in ys if p < CUR - 1]
                if prev and y - max(prev) >= 3:
                    anomalies.append((tkey, y, years[y].get("ex") or 0, 0, "template row (gaadi us saal bikti nahi thi)"))
    for tkey, y, *_ in anomalies:
        trims[tkey].pop(y, None)
    trims = {k: v for k, v in trims.items() if v}
    print(f"grid anomalies (import se bahar): {len(anomalies)}")

    # ---------- 2. Mongo index
    by_brand_model = collections.defaultdict(list)
    models_by_brand = collections.defaultdict(dict)        # brand -> modelkey -> modelname
    for v in IDX["variants"]:
        b = v["brand"]
        v["_s"] = yr(v["start"], 1990)
        v["_e"] = yr(v["end"], CUR) or CUR
        if v["_e"] < v["_s"]:
            v["_e"] = v["_s"]
        v["_tok"] = tokens(v["name"])
        v["_f"] = mongo_fuel(v["fuel"]) or fuel_of(v["name"])
        v["_t"] = mongo_trans(v["trans"]) or trans_of(v["name"])
        mkey = key(strip_years(v["model"])) or key(v["model"])     # "A6[2011-2015]" -> "A6"
        by_brand_model[(b, mkey)].append(v)
        models_by_brand[b][mkey] = v["model"]

    def match_models(brand, mk, grid_model_name):
        ms = models_by_brand.get(brand, {})
        if (brand, mk) in MODEL_ALIAS:
            ak = key(MODEL_ALIAS[(brand, mk)])
            if ak in ms:
                return [ak]
        if mk in ms:
            return [mk]
        # prefix / contains (e.g. "SWIFTDZIRE" vs "DZIRE", "XENONXT" vs "XENON")
        cands = [k for k in ms if min(len(k), len(mk)) >= 2 and (k.startswith(mk) or mk.startswith(k))]
        if cands:
            return sorted(cands, key=lambda k: -min(len(k), len(mk)))[:3]
        gt = tokens(grid_model_name)
        scored = []
        for k, n in ms.items():
            nt = tokens(n)
            if gt and nt:
                j = len(gt & nt) / len(gt | nt)
                if j >= 0.5:
                    scored.append((j, k))
        if scored:
            return [k for _, k in sorted(scored, reverse=True)[:2]]
        import difflib
        close = difflib.get_close_matches(mk, list(ms), n=1, cutoff=0.82)
        return close

    # ---------- 3. har trim-year ke liye top candidates, phir global greedy assignment
    import difflib
    for v in IDX["variants"]:
        v["_c"] = compact(v["name"])
        v["_bs"] = bs_tag(v["name"])
    cand_list = []           # (score, tkey, year, vid)
    trim_report = []
    for tkey, years in trims.items():
        brand, mk, tk = tkey
        mname, tname = tnames[tkey]
        mkeys = match_models(brand, mk, mname)
        cands = [v for k in mkeys for v in by_brand_model[(brand, k)]]
        trim_report.append((tkey, mkeys))
        if not cands:
            continue
        gtok_t, gc, gbs = tokens(tname), compact(tname), bs_tag(tname)
        gf, gfx = fuel_of(tname + " " + mname, explicit=True)
        gt_ = trans_of(tname)
        exact_model = len(mkeys) == 1 and mkeys[0] == mk
        base = []
        for v in cands:
            if exact_model:
                gtok, vt = gtok_t, v["_tok"]
            else:     # model naam me bhi variant info ho sakti hai (AMG GLA35 vs AMG GLC43)
                gtok = tokens(mname + " " + tname) - (tokens(v["model"]) & tokens(mname))
                vt = tokens(v["model"] + " " + v["name"]) - (tokens(v["model"]) & tokens(mname))
            gcore, vcore = core(gtok), core(vt)
            if gcore and vcore and not (gcore & vcore) and not joined_match(gcore, vcore) and gc != v["_c"]:
                continue                                   # grade alag (E vs V, SHARP vs SAVVY) -> kabhi match nahi
            gd, vd = disp(gtok), disp(vt)
            if gd and vd and not (gd & vd):
                continue                                   # engine size alag (1.6 vs 1.5)
            gn = {t for t in gcore if re.match(r"^[1-9]\d{2}$", t)}
            vn = {t for t in vcore if re.match(r"^[1-9]\d{2}$", t)}
            if gn and vn and not (gn & vn):
                continue                                   # model number alag (C200 vs C250)
            g2 = {x for x in gtok if x.isdigit() and len(x) == 2}
            v2 = {x for x in vt if x.isdigit() and len(x) == 2}
            if g2 and v2 and not (g2 & v2):
                continue                                   # Audi 40 TFSI vs 45 TFSI
            same_name = exact_model and gc and gc == v["_c"]   # naam bilkul same -> Mongo ka fuel/gearbox galat ho sakta hai
            if not same_name and gfx and v["_f"] and v["_f"] != gf:
                continue                                   # fuel alag (Diesel vs Petrol)
            if not same_name and gt_ and v["_t"] and ((gt_ in AUTO) != (v["_t"] in AUTO)):
                continue                                   # gearbox alag (CVT vs Manual)
            if (not gcore and vcore) or (gcore and not vcore):
                pass_pen = -0.20                           # grid me grade naam hi nahi -> kam bharosa
            else:
                pass_pen = 0.0
            if gc and gc == v["_c"]:
                sim = 1.0
            elif not gtok and not vt:
                sim = 1.0
            elif not gtok or not vt:
                sim = 0.35
            else:
                sim = len(gtok & vt) / len(gtok | vt)
                if gtok <= vt or vt <= gtok:
                    sim = max(sim, 0.75 * min(len(gtok), len(vt)) / max(len(gtok), len(vt)) + 0.2)
                if gc and v["_c"]:
                    sim = max(sim, 0.92 * difflib.SequenceMatcher(None, gc, v["_c"]).ratio())
            gm_, vm_ = gtok & {"O", "PLUS"}, vt & {"O", "PLUS"}
            if gm_ != vm_:
                pass_pen -= 0.12                           # (O) / Plus alag
            s0 = sim + pass_pen
            if v["_f"] and v["_f"] == gf:
                s0 += 0.10
            elif v["_f"] and gf and v["_f"] != gf:
                s0 -= 0.25
            if v["_t"] and gt_:
                s0 += 0.05 if (v["_t"] == gt_ or (gt_ == "AT" and v["_t"] in ("AT", "DCT", "CVT"))) else -0.10
            if gbs and v["_bs"]:
                s0 += 0.08 if gbs == v["_bs"] else -0.15
            base.append((s0, v))
        for year in years:
            scored = []
            for s0, v in base:
                sc = s0
                if v["_s"] <= year <= v["_e"]:
                    sc += 0.20
                else:
                    gap = min(abs(year - v["_s"]), abs(year - v["_e"]))
                    sc -= 0.12 * gap if gap <= 1 else 1.0
                if sc >= 0.62:
                    scored.append((sc, v["_id"]))
            scored.sort(reverse=True)
            for sc, vid in scored[:4]:
                cand_list.append((round(sc, 3), tkey, year, vid))

    # manual mapping (aapne haath se diye hue _id) -> sabse pehle, score 9
    manual_path = MANUAL_PATH or os.path.join(os.path.dirname(os.path.abspath(grid_path)), "manual_mapping.csv")
    manual_n = 0
    if os.path.exists(manual_path):
        vids = {v["_id"] for v in IDX["variants"]}
        lookup = {}
        for tkey in trims:
            mname, tname = tnames[tkey]
            lookup[(tkey[0].upper(), key(mname), key(tname))] = tkey
        with open(manual_path, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                vid = (r.get("Mongo variant _id") or "").strip()
                if not vid or vid not in vids:
                    continue
                tkey = lookup.get(((r.get("Brand") or "").strip().upper(), key(r.get("Grid Model")), key(r.get("Grid Variant"))))
                if not tkey:
                    continue
                y = (r.get("Year") or "").strip()
                for year in ([int(y)] if y.isdigit() else list(trims[tkey])):
                    if year in trims[tkey]:
                        cand_list.append((9.0, tkey, year, vid))
                        manual_n += 1
        print(f"manual_mapping.csv se {manual_n} rows")

    cand_list.sort(key=lambda c: -c[0])
    won = collections.defaultdict(dict)          # variant_id -> year -> (tkey, score)
    used = set()
    for sc, tkey, year, vid in cand_list:
        if (tkey, year) in used or year in won[vid]:
            continue
        won[vid][year] = (tkey, sc)
        used.add((tkey, year))
    won = {k: v for k, v in won.items() if v}

    vinfo = {v["_id"]: v for v in IDX["variants"]}

    # ---------- 4. build documents
    docs = []
    for vid, ys in won.items():
        v = vinfo[vid]
        ydocs = []
        for year in sorted(ys):
            tkey, score = ys[year]
            d = trims[tkey][year]
            kms = []
            for km in KM_POINTS:
                if km in d:
                    p = d[km]
                    kms.append({"km": km, **{k: int(p[i]) for i, k in enumerate(PRICE_KEYS)}})
            ydocs.append({
                "year": year,
                "exShowroom": int(round(d["ex"])) if d.get("ex") else None,
                "gridModel": tnames[tkey][0], "gridVariant": tnames[tkey][1],
                "matchScore": score, "sourceFile": tsrc[tkey],
                "kmPrices": kms,
            })
        docs.append({
            "_id": vid,
            "variantId": vid, "modelId": v["modelId"], "brandId": v["brandId"],
            "brandname": v["brand"], "modelname": v["model"], "variantname": v["name"],
            "yearrange": v.get("yearrange") or "", "fueltype": v.get("fuel") or "", "transmission": v.get("trans") or "",
            "city": "Ahmedabad", "source": "price-grid-excel",
            "priceKeys": PRICE_KEYS,
            "years": ydocs,
        })
    docs.sort(key=lambda x: (x["brandname"], x["modelname"], x["variantname"]))

    os.makedirs(outdir, exist_ok=True)
    with open(os.path.join(outdir, "variantpricegrid.json"), "w", encoding="utf-8") as f:
        json.dump(docs, f, ensure_ascii=False)

    # ---------- 5. reports
    n_ty = sum(len(v) for v in trims.values())
    unmatched = [(tkey, y) for tkey, ys in trims.items() for y in ys if (tkey, y) not in used]
    with open(os.path.join(outdir, "unmatched_grid.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["Brand", "Grid Model", "Grid Variant", "Year", "Ex-Showroom", "Mongo models tried", "Source file",
                    "Mongo variant _id"])
        for tkey, y in sorted(unmatched, key=lambda a: (a[0], a[1])):
            mk_tried = next((m for t, m in trim_report if t == tkey), [])
            ex = trims[tkey][y].get("ex")
            w.writerow([tkey[0], tnames[tkey][0], tnames[tkey][1], y, int(ex) if ex else "",
                        " | ".join(models_by_brand[tkey[0]].get(k, k) for k in mk_tried), tsrc[tkey], ""])
    def mprice(v):
        try:
            return float(str(v.get("price") or "").replace(",", ""))
        except ValueError:
            return None
    ratios = collections.defaultdict(list)
    for vid, ys in won.items():
        v = vinfo[vid]
        mp = mprice(v)
        for y, (tkey, sc) in ys.items():
            gex = trims[tkey][y].get("ex")
            if gex and mp:
                ratios[(v["model"], y)].append(gex / mp)
    ratio_med = {k: statistics.median(x) for k, x in ratios.items() if len(x) >= 3}
    # Mongo price khud galat? (same model ke baaki variants ke price se 4x alag)
    mod_prices = collections.defaultdict(list)
    for v in IDX["variants"]:
        mp = mprice(v)
        if mp:
            mod_prices[(v["brand"], v["model"])].append(mp)
    mongo_price_bad = {}
    for vid in won:
        v = vinfo[vid]
        mp, arr = mprice(v), mod_prices.get((v["brand"], v["model"]), [])
        if mp and len(arr) >= 3:
            med = statistics.median(arr)
            mongo_price_bad[vid] = mp > 4 * med or mp < med / 4
    with open(os.path.join(outdir, "grid_anomalies.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["Brand", "Grid Model", "Grid Variant", "Year", "Grid value", "Expected approx", "Reason"])
        for tkey, y, val, exp_, why in sorted(anomalies, key=lambda a: (a[0], a[1])):
            w.writerow([tkey[0], tnames[tkey][0], tnames[tkey][1], y, int(val), int(exp_), why])
    with open(os.path.join(outdir, "match_report.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["Brand", "Grid Model", "Grid Variant", "Year", "Mongo variant _id", "Mongo model", "Mongo variant",
                    "Mongo year range", "modelId", "Score", "Grid base value (year)", "Mongo new ex-showroom", "Diff %", "Check",
                    "Price @10k Good", "Price @50k Good", "Price @100k Good"])
        for vid, ys in sorted(won.items(), key=lambda a: (vinfo[a[0]]["brand"], vinfo[a[0]]["model"], vinfo[a[0]]["name"])):
            v = vinfo[vid]
            for y in sorted(ys):
                tkey, score = ys[y]
                d = trims[tkey][y]
                gex = d.get("ex")
                try:
                    mp = float(str(v.get("price") or "").replace(",", ""))
                except ValueError:
                    mp = None
                ratio = (gex / mp) if (gex and mp) else None
                med = ratio_med.get((v["model"], y))
                flag = "OK"
                if ratio and med and (ratio / med > 2.5 or ratio / med < 0.4):
                    flag = "CHECK Mongo price" if mongo_price_bad.get(vid) else "CHECK"
                diff = round(100 * (gex / mp - 1), 1) if (gex and mp) else ""
                g = lambda km: int((d.get(km) or [0, 0, 0])[2]) or ""
                w.writerow([v["brand"], tnames[tkey][0], tnames[tkey][1], y, vid, v["model"], v["name"],
                            f"{v['_s']}-{v['_e']}", v["modelId"], score, int(gex) if gex else "", int(mp) if mp else "",
                            diff, flag, g(10000), g(50000), g(100000)])

    # "CHECK" (grid ratio galat) wale saal import se bahar
    flagged = set()
    with open(os.path.join(outdir, "match_report.csv"), encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r["Check"] == "CHECK":
                flagged.add((r["Mongo variant _id"], int(r["Year"])))
    if flagged:
        for d in docs:
            d["years"] = [y for y in d["years"] if (d["_id"], y["year"]) not in flagged]
        docs = [d for d in docs if d["years"]]
        with open(os.path.join(outdir, "variantpricegrid.json"), "w", encoding="utf-8") as f:
            json.dump(docs, f, ensure_ascii=False)
    matched_ty = n_ty - len(unmatched) - len(flagged)
    stats = {
        "grid_trims": len(trims), "grid_trim_years": n_ty,
        "matched_trim_years": matched_ty, "unmatched_trim_years": len(unmatched),
        "match_pct": round(100 * matched_ty / n_ty, 1),
        "mongo_variants_with_grid": len(docs), "mongo_variants_total": len(IDX["variants"]),
        "grid_anomalies_excluded": len(anomalies), "check_rows_excluded": len(flagged),
        "km_rows_total": sum(len(y["kmPrices"]) for d in docs for y in d["years"]),
    }
    by_brand = collections.Counter()
    by_brand_all = collections.Counter()
    for tkey, ys in trims.items():
        for y in ys:
            by_brand_all[tkey[0]] += 1
            if (tkey, y) in used:
                by_brand[tkey[0]] += 1
    stats["by_brand"] = {b: f"{by_brand[b]}/{n} ({100*by_brand[b]//n}%)" for b, n in by_brand_all.most_common()}
    json.dump(stats, open(os.path.join(outdir, "match_stats.json"), "w"), indent=2)
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3])
