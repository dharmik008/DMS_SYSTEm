"""
newcar_from_api.py  —  CarWale API (nayi cars, ex-showroom)  ->  Excel jaisa formula  ->  same ID format  ->  MongoDB

Kya karta hai:
  1. API (https://carapi.caryanams.in/current_car) se saari current cars + ex-showroom price laata hai
  2. Har car ko aapki brand / model / variant files se naam milakar IDs lagata hai
  3. Jis variant ka Excel price grid PEHLE SE hai -> chhod deta hai (Excel manual data hamesha pehle)
  4. Baaki (nayi 2025/2026 cars, ya jo Excel me nahi) -> Excel ka formula lagakar:
        har saal, 10,000 se 2,60,000 km, Fair / Good / Very Good / Excellent (low-high)
  5. Same format me (ek object = ek variant _id, sectionData.pricegrid.prices[...]) report + MongoDB

Excel ka formula (aapki Excel files se nikala hua - script har baar Excel data se dobara seekhti hai):
    Fair low (10,000 km)  = base x 0.80
    har 10,000 km par     = Excel ka km curve (92%, 86%, 81%, 76% ...)
    Fair high = x1.06186 | Good = Fair low x1.02564 | Very Good = Good x1.025 | Excellent = VG x1.02439 | high = low x1.06185
    base (saal)           = ex-showroom x (us umar ka Excel ratio)  - nayi saal ki car = ex-showroom

VS Code terminal:
    python newcar_from_api.py                  (API laao + report + puchhega MongoDB me daalun? y/n)
    python newcar_from_api.py --import-only    (check kar liya - ab MongoDB me daalo)
    python newcar_from_api.py --file api.json  (API ki jagah save ki hui JSON file se)

Pehle "python run_all.py" ek baar chal chuka ho (output\\mongo_index.json, grid_full.json, variantpricegrid.json chahiye).
API key ".env" file me:  CAR_API_KEY=...   CAR_API_URL=https://carapi.caryanams.in/current_car
"""
import os, sys, re, json, csv, glob, time, argparse, statistics, collections

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "output")
sys.path.insert(0, HERE)
import match_grid_to_mongo as M

CUR = M.CUR
KM_POINTS = list(range(10000, 260001, 10000))
COND = [1.0, 1.06186, 1.02564, 1.02564 * 1.06185, 1.02564 * 1.025, 1.02564 * 1.025 * 1.06185,
        1.02564 * 1.025 * 1.02439, 1.02564 * 1.025 * 1.02439 * 1.06185]
PRICE_KEYS = M.PRICE_KEYS
SOURCE = "formula-auto (carwale api)"
DEFAULT_CURVE = [1.0, .918, .862, .809, .758, .712, .669, .628, .588, .536, .489, .436, .403, .327, .306, .286,
                 .267, .25, .234, .219, .204, .191, .179, .167, .156, .145]
DEFAULT_AGE = {0: 1.0, 1: .98, 2: .97, 3: .95, 4: .86, 5: .75, 6: .64, 7: .6, 8: .56, 9: .52, 10: .48}


# ---------------------------------------------------------------- config
def env(key, default=None):
    p = os.path.join(HERE, ".env")
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                if k.strip() == key:
                    return v.strip().strip('"').strip("'")
    return os.environ.get(key, default)


# ---------------------------------------------------------------- 1. API
def endpoint_paths(data):
    """API index ({"endpoints": [...]}) se GET paths nikalo."""
    eps = data.get("endpoints") if isinstance(data, dict) else None
    out = []
    for e in (eps or []):
        if isinstance(e, str):
            s_ = e
        elif isinstance(e, dict):
            s_ = " ".join(str(e.get(k, "")) for k in ("method", "path", "url", "endpoint", "route", "href") if e.get(k))
            if not s_.strip():
                s_ = " ".join(str(v) for v in e.values() if isinstance(v, str))
        else:
            continue
        m = re.search(r"((?:https?://[^\s]+)|(?:/[^\s]*))", s_)
        if m and not re.search(r"\b(POST|PUT|DELETE|PATCH)\b", s_, re.I):
            out.append(m.group(1).rstrip(".,;"))
    return out


AUTH = {}          # jo header/param pehli baar chala, wahi aage use hoga


def try_get(url, key):
    """(data, error) - kabhi exit nahi karta."""
    import urllib.request, urllib.error
    sep = "&" if "?" in url else "?"
    tries = [({"x-api-key": key}, url), ({"X-API-Key": key}, url), ({"Authorization": f"Bearer {key}"}, url),
             ({"api-key": key}, url), ({}, url + sep + "api_key=" + key), ({}, url + sep + "key=" + key)]
    if AUTH:
        h, mode = AUTH["h"], AUTH["mode"]
        tries = [(h, url if mode == "header" else url + sep + h["_q"] + "=" + key)] + tries
    last = ""
    for headers, u in tries:
        hh = {k: v for k, v in headers.items() if k != "_q"}
        req = urllib.request.Request(u, headers={"User-Agent": "caryanams-pricegrid", "Accept": "application/json", **hh})
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                body = r.read().decode("utf-8", "ignore")
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code in (404, 405, 400):
                return None, last          # path hi galat hai - auth badalne se kuch nahi hoga
            continue
        except Exception as e:
            last = str(e)[:100]
            continue
        try:
            data = json.loads(body)
        except Exception:
            return None, f"JSON nahi aaya ({body[:60].strip()!r})"
        if not AUTH:
            if hh:
                AUTH.update(h=hh, mode="header")
            else:
                AUTH.update(h={"_q": "api_key" if "api_key=" in u else "key"}, mode="query")
        return data, f"{len(body) / 1e6:.2f} MB"
    return None, last


def follow_endpoints(index, base_url, key):
    """Index ke endpoints khud kholo - jisme sabse zyada variants, wahi data."""
    from urllib.parse import urlsplit, quote
    paths = endpoint_paths(index)
    print("   API endpoints:")
    for e in (index.get("endpoints") or []):
        print("     -", json.dumps(e, ensure_ascii=False)[:160])
    sp = urlsplit(base_url)
    origin = f"{sp.scheme}://{sp.netloc}"
    bases = [origin, base_url.rstrip("/")]
    base_ok = []

    def get(path, show=True):
        if path.startswith("http"):
            cands = [path]
        else:
            cands = [b_ + path for b_ in (base_ok or bases)]
        err = ""
        for u in cands:
            d, info = try_get(u, key)
            if d is not None:
                if not base_ok and not path.startswith("http"):
                    base_ok.append(u[: len(u) - len(path)])
                if show:
                    print(f"     {u}  OK {info}  -> {len(extract(d)):,} variants")
                return d
            err = f"{u}  -> {info}"
        if show:
            print(f"     {err}")
        return None

    def save(name, d):
        try:
            json.dump(d, open(os.path.join(OUT, f"api_{name}.json"), "w", encoding="utf-8"), ensure_ascii=False)
        except Exception:
            pass

    PH = re.compile(r"(<[^>]+>|\{[^}]+\}|:[a-zA-Z_]+|=[A-Z]\b)")
    fixed = [p_ for p_ in paths if not PH.search(p_)]
    templ = [p_ for p_ in paths if PH.search(p_)]
    # "full" / "all" pehle - usme sab kuch hota hai
    fixed.sort(key=lambda p_: 0 if re.search(r"full|all|dump|export", p_, re.I) else 1)
    best, best_n, brands = None, 0, []
    for p_ in fixed:
        if re.search(r"search", p_, re.I):
            continue
        d = get(p_)
        if d is None:
            continue
        save(re.sub(r"\W+", "_", p_).strip("_"), d)
        n = len(extract(d))
        if n > best_n:
            best, best_n = d, n
        if re.search(r"brand", p_, re.I) and not brands:
            brands = names_from(d, ("brand", "brand_name", "name", "slug", "make"))
        if n >= 200 and re.search(r"full|all", p_, re.I):
            return best
    if best_n >= 200:
        return best
    if not brands:
        print("     (brand list nahi mili - per-brand endpoints skip)")
        return best
    print(f"     {len(brands)} brands mile - har brand ka data le raha hu ...")
    # 1) variants?brand=X  (ek brand ke saare variants)
    vt = next((t for t in templ if re.search(r"variant", t, re.I) and len(PH.findall(t)) == 1), None)
    one = next((t for t in templ if len(PH.findall(t)) == 1), None)
    for t in [x for x in ([vt] if vt else [one]) if x]:
        merged = []
        for i, nm in enumerate(brands, 1):
            d = get(PH.sub(lambda m: m.group(0)[0] + quote(nm) if m.group(0).startswith("=") else quote(nm), t, count=1), show=False)
            if d is not None:
                merged.append({"brand": nm, "data": d})
            if i % 10 == 0:
                print(f"       {i}/{len(brands)} brands ...")
        n = len(extract(merged))
        print(f"     {t} (har brand)  -> {n:,} variants")
        save("per_brand", merged)
        if n > best_n:
            best, best_n = merged, n
        if n >= 200:
            return best
    # 2) models?brand=X  ->  model?brand=X&model=Y
    mt = next((t for t in templ if re.search(r"models", t, re.I)), None)
    m1 = next((t for t in templ if len(PH.findall(t)) == 2), None)
    if mt and m1:
        merged = []
        for i, nm in enumerate(brands, 1):
            ml = get(PH.sub(lambda m: m.group(0)[0] + quote(nm) if m.group(0).startswith("=") else quote(nm), mt, count=1), show=False)
            for mn in names_from(ml, ("model", "model_name", "name", "slug")) if ml is not None else []:
                vals = iter([nm, mn])
                u = PH.sub(lambda m: (m.group(0)[0] if m.group(0).startswith("=") else "") + quote(next(vals)), m1)
                d = get(u, show=False)
                if d is not None:
                    merged.append({"brand": nm, "model": mn, "data": d})
            if i % 5 == 0:
                print(f"       {i}/{len(brands)} brands ...")
        n = len(extract(merged))
        print(f"     {m1} (har model)  -> {n:,} variants")
        save("per_model", merged)
        if n > best_n:
            best, best_n = merged, n
    return best


def names_from(d, keys):
    """List response (strings / dicts) se naam nikalo."""
    if isinstance(d, dict):
        lst = next((v for v in d.values() if isinstance(v, list)), None)
        if lst is None:                         # {"Tata": {...}, "Kia": {...}}
            return [k for k in d if isinstance(k, str) and k.lower() not in ("status", "count", "note", "total")]
        d = lst
    out = []
    for x in (d or []):
        if isinstance(x, str):
            out.append(x)
        elif isinstance(x, dict):
            nm = pick(x, keys)
            if nm:
                out.append(nm)
    return list(dict.fromkeys(out))


def fetch_api(url, key, quiet=False):
    data, info = try_get(url, key)
    if data is not None:
        if not quiet:
            how = AUTH.get("mode", "")
            print(f"   API OK ({list(AUTH['h'])[0] if how == 'header' else 'query param'}), {info}")
        return data
    if quiet:
        return None
    print(f"!! API se data nahi aaya ({info}). Key / URL check karo (.env me CAR_API_KEY, CAR_API_URL).")
    sys.exit(1)


# ---------------------------------------------------------------- 2. API JSON -> variant list (koi bhi format)
K_BRAND = ("brand", "brand_name", "brandname", "make", "company", "manufacturer")
K_MODEL = ("model", "model_name", "modelname", "car", "car_name")
K_VAR = ("variant", "variant_name", "variantname", "version", "trim", "name")
K_FUEL = ("fuel", "fuel_type", "fueltype")
K_TRANS = ("transmission", "transmission_type", "gearbox")
K_BODY = ("body_type", "bodytype", "body", "segment")
K_YEAR = ("launch_year", "launchyear", "year", "launched", "model_year", "start_year", "statrtyear")
CHILD_MODELS = ("models", "model_list", "cars")
CHILD_VARIANTS = ("variants", "variant_list", "versions", "trims")


def low_keys(d):
    return {str(k).lower(): k for k in d}


def pick(d, keys):
    lk = low_keys(d)
    for k in keys:
        if k in lk:
            v = d[lk[k]]
            if isinstance(v, (str, int, float)) and str(v).strip():
                return str(v).strip()
    return None


def parse_price(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if v > 10000 else (float(v) * 1e5 if 0 < v < 1000 else None)
    s = str(v).lower().replace(",", "").replace("₹", " ").replace("rs.", " ").replace("rs", " ")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(crore|cr|lakh|lac|l\b|k\b)?", s)
    if not m:
        return None
    n = float(m.group(1))
    u = m.group(2) or ""
    if u in ("crore", "cr"):
        n *= 1e7
    elif u in ("lakh", "lac", "l"):
        n *= 1e5
    elif u == "k":
        n *= 1e3
    return n if n > 10000 else None


def price_of(d):
    lk = low_keys(d)
    order = sorted(lk, key=lambda k: (0 if ("ex" in k and "show" in k) else 1 if k in ("price", "exshowroom") else 2))
    for k in order:
        if ("price" in k or ("ex" in k and "show" in k)) and not any(b in k for b in ("road", "emi", "insur", "rto", "tax", "old")):
            p = parse_price(d[lk[k]])
            if p:
                return p
    return None


def extract(data):
    out = []

    def walk(node, brand=None, model=None, depth=0):
        if depth > 12:
            return
        if isinstance(node, list):
            for x in node:
                walk(x, brand, model, depth + 1)
            return
        if not isinstance(node, dict):
            return
        lk = low_keys(node)
        b = pick(node, K_BRAND) or brand
        has_models = any(k in lk for k in CHILD_MODELS)
        has_vars = any(k in lk for k in CHILD_VARIANTS)
        nm = pick(node, ("name", "title"))
        if has_models and nm and not pick(node, K_BRAND):
            b = nm
        mdl = pick(node, K_MODEL) or model
        if has_vars and nm and not pick(node, K_MODEL):
            mdl = nm
        p = price_of(node)
        if p and not has_vars and not has_models:
            var = pick(node, ("variant", "variant_name", "variantname", "version", "trim")) or nm
            if var and mdl:
                out.append({"brand": b, "model": mdl, "variant": var, "price": p,
                            "fuel": pick(node, K_FUEL), "trans": pick(node, K_TRANS),
                            "body": pick(node, K_BODY), "year": pick(node, K_YEAR)})
                return
        for k, v in node.items():
            if isinstance(v, (dict, list)):
                kl = str(k).lower()
                if kl in CHILD_MODELS + CHILD_VARIANTS or kl in ("data", "result", "results", "items", "cars", "brands"):
                    walk(v, b, mdl, depth + 1)
                elif isinstance(v, (dict, list)) and not any(kk in lk for kk in K_VAR[:-1]):
                    # {"Maruti Suzuki": {"Swift": [...]}} jaisa - key hi naam hai
                    if b is None:
                        walk(v, k, mdl, depth + 1)
                    elif mdl is None or mdl == model:
                        walk(v, b, k if (mdl is None) else mdl, depth + 1)
                    else:
                        walk(v, b, mdl, depth + 1)

    walk(data)
    # duplicate hatao
    seen, res = set(), []
    for r in out:
        k = (str(r["brand"]).lower(), str(r["model"]).lower(), str(r["variant"]).lower())
        if k not in seen:
            seen.add(k)
            res.append(r)
    return res


def describe(data, depth=0, maxd=4):
    pad = "   " * depth
    if depth > maxd:
        return
    if isinstance(data, list):
        print(f"{pad}list[{len(data)}]")
        if data:
            describe(data[0], depth + 1, maxd)
    elif isinstance(data, dict):
        keys = list(data)[:12]
        print(f"{pad}dict keys: {keys}{' ...' if len(data) > 12 else ''}")
        for k in keys[:3]:
            if isinstance(data[k], (dict, list)):
                print(f"{pad} [{k}] ->")
                describe(data[k], depth + 1, maxd)


# ---------------------------------------------------------------- 3. Excel se formula seekho
def learn_from_excel():
    gj = os.path.join(OUT, "grid_full.json")
    if not os.path.exists(gj):
        print("   (grid_full.json nahi mila - Excel ke default numbers use kar raha hu)")
        return DEFAULT_CURVE, DEFAULT_AGE
    rows = json.load(open(gj, encoding="utf-8"))["rows"]
    base, km = collections.defaultdict(dict), collections.defaultdict(dict)
    for make, model, trim, year, ex, k, *p in rows:
        t = (M.key(make), M.key(model), M.key(trim))
        if k == 10000 and p[0]:
            base[t][year] = p[0] / 0.8
        km[(t, year)][k] = p[0]
    rat = collections.defaultdict(list)
    for d in km.values():
        if d.get(10000):
            for k, v in d.items():
                rat[k].append(v / d[10000])
    curve = [statistics.median(rat[k]) if rat.get(k) else DEFAULT_CURVE[i] for i, k in enumerate(KM_POINTS)]
    ret = collections.defaultdict(list)
    for ys in base.values():
        if CUR in ys and CUR - 2 in ys:
            for y, v in ys.items():
                if 0 <= CUR - y <= 15:
                    ret[CUR - y].append(v / ys[CUR])
    age, prev = {}, 1.0
    for a in range(0, 16):
        v = statistics.median(ret[a]) if len(ret[a]) >= 20 else DEFAULT_AGE.get(a, prev * 0.93)
        prev = min(prev, v) if a else 1.0        # purani car kabhi nayi se mehngi nahi
        age[a] = round(prev, 4)
    return curve, age


def make_prices(ex, years, curve, age, extra):
    prices = []
    for y in years:
        b = ex * age.get(CUR - y, age[max(age)])
        for i, k in enumerate(KM_POINTS):
            fl = b * 0.8 * curve[i]
            prices.append({"year": y, "km": k, "exShowroom": int(round(b)),
                           **{pk: int(round(fl * COND[j])) for j, pk in enumerate(PRICE_KEYS)}, **extra})
    return prices


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", help="API ki jagah ye JSON file")
    ap.add_argument("--import-only", action="store_true")
    ap.add_argument("--yes", action="store_true")
    a = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    out_v = os.path.join(OUT, "newcar_pricegrid.json")
    out_u = os.path.join(OUT, "newcar_unmatched.json")
    if a.import_only:
        return do_import(out_v, out_u)

    print("=" * 66)
    print(" NAYI CARS (CarWale API)  ->  FORMULA PRICE GRID  ->  MONGODB")
    print("=" * 66)
    idx_p = os.path.join(OUT, "mongo_index.json")
    if not os.path.exists(idx_p):
        print("!! Pehle 'python run_all.py' ek baar chalao (output\\mongo_index.json chahiye).")
        sys.exit(1)
    import run_all
    bfile, mfile = run_all.find_export("brand"), run_all.find_export("model")

    print("\n[1/5] API se data ...")
    if a.file:
        data = json.load(open(a.file, encoding="utf-8"))
    else:
        url = env("CAR_API_URL", "https://carapi.caryanams.in/current_car")
        key = env("CAR_API_KEY")
        if not key:
            print("!! .env me CAR_API_KEY nahi hai.")
            sys.exit(1)
        data = fetch_api(url, key)
        if isinstance(data, dict) and data.get("endpoints") and len(extract(data)) < 5:
            print("   Ye API ka index hai - endpoints se data dhoondh raha hu ...")
            got = follow_endpoints(data, url, key)
            if got is not None:
                data = got
    json.dump(data, open(os.path.join(OUT, "api_current_car.json"), "w", encoding="utf-8"), ensure_ascii=False)
    cars = extract(data)
    print(f"   {len(cars):,} variants mile (price ke saath)")
    if not cars:
        print("!! API ke data me variants pehchaan nahi paya. Iska structure ye hai (ye output bhejo):")
        describe(data)
        sys.exit(1)

    print("\n[2/5] IDs (brand / model / variant files) ...")
    IDX = json.load(open(idx_p, encoding="utf-8"))
    import build_full_rows as BFR
    name_match = BFR.make_name_matcher(IDX)
    B = {str(d["_id"]): (d.get("sectionData") or {}).get("brand") or {} for d in json.load(open(bfile, encoding="utf-8"))}
    MO = {str(d["_id"]): (d.get("sectionData") or {}).get("model") or {} for d in json.load(open(mfile, encoding="utf-8"))}
    brand_by_key = {M.key(b.get("name", "")): i for i, b in B.items()}
    models_by_brand = collections.defaultdict(lambda: collections.defaultdict(list))
    for i, m in MO.items():
        models_by_brand[str(m.get("brandId"))][M.key(M.strip_years(m.get("name", "")))].append(i)
    vinfo = {v["_id"]: v for v in IDX["variants"]}
    excel_ids = set()
    vp = os.path.join(OUT, "variantpricegrid.json")
    if os.path.exists(vp):
        excel_ids = {d["_id"] for d in json.load(open(vp, encoding="utf-8"))}

    def brand_id(name):
        k = M.key(name)
        if k in brand_by_key:
            return brand_by_key[k]
        mapped = M.BRAND_MAP.get(str(name).strip().upper())
        return brand_by_key.get(M.key(mapped)) if mapped else None

    def model_id(bid, name):
        ms = models_by_brand.get(bid) or {}
        mk = M.key(M.strip_years(name))
        if mk in ms:
            return ms[mk][0]
        c = [k for k in ms if min(len(k), len(mk)) >= 3 and (k.startswith(mk) or mk.startswith(k))]
        return ms[sorted(c, key=lambda k: -min(len(k), len(mk)))[0]][0] if c else None

    curve, age = learn_from_excel()
    print(f"   Excel se seekha: km curve 50k={curve[4]:.0%} 100k={curve[9]:.0%}, umar 1yr={age[1]:.0%} 3yr={age[3]:.0%} 5yr={age[5]:.0%}")

    print("\n[3/5] Formula se prices bana raha hu ...")
    docs, unm = {}, {}
    st = collections.Counter()
    rep_rows = []
    for c in cars:
        bname = c["brand"] or ""
        bid = brand_id(bname)
        mid = model_id(bid, c["model"]) if bid else None
        bmongo = B.get(bid, {}).get("name") if bid else None
        var = str(c["variant"])
        if M.key(var).startswith(M.key(c["model"])) and len(M.key(var)) > len(M.key(c["model"])):
            var = var[len(c["model"]):].strip(" -")
        y0 = None
        if c.get("year"):
            mm = re.search(r"(19|20)\d{2}", str(c["year"]))
            y0 = int(mm.group(0)) if mm else None
        v = name_match(bmongo, M.key(c["model"]), c["model"], var, CUR) if bmongo else None   # API = aaj ki car -> current generation
        if v and v.get("modelId") and v["modelId"] in MO:
            mid = v["modelId"]
        st["api_variants"] += 1
        st["brand_ok"] += bool(bid)
        st["model_ok"] += bool(mid)
        st["variant_ok"] += bool(v)
        status = "naya formula price"
        if v and v["_id"] in excel_ids:
            st["excel_pehle_se"] += 1
            status = "Excel me pehle se (chhoda)"
        elif v and v["_id"] in docs:
            st["duplicate"] += 1
            status = "same variant pehle aa chuka"
        else:
            start = v["_s"] if v else (y0 or CUR)
            start = max(min(start, CUR), CUR - 15)
            if y0:
                start = max(start, min(y0, CUR))
            years = list(range(start, CUR + 1))
            extra = {"gridModel": c["model"], "gridVariant": c["variant"], "variantMatch": SOURCE, "sourceFile": "carwale api"}
            pg = {"brandId": bid, "modelId": mid, "variantId": v["_id"] if v else None,
                  "brandname": bmongo or bname, "modelname": (MO.get(mid) or {}).get("name") or c["model"],
                  "variantname": (v["name"].strip() if v else var), "city": "Ahmedabad", "source": SOURCE,
                  "apiExShowroom": int(c["price"]), "fueltype": c.get("fuel"), "transmission": c.get("trans"),
                  "bodytype": c.get("body"), "prices": make_prices(c["price"], years, curve, age, extra)}
            if v:
                docs[v["_id"]] = {"_id": v["_id"], "sectionData": {"pricegrid": pg}}
                st["naya_price"] += 1
            else:
                gk = f"api|{bmongo or bname}|{c['model']}|{c['variant']}"
                unm[gk] = {"_id": gk, "sectionData": {"pricegrid": pg}}
                st["unmatched_saved"] += 1
                status = "variant ID nahi mili (unmatched me save)"
        rep_rows.append([bname, c["model"], c["variant"], int(c["price"]), bid or "", mid or "",
                         v["_id"] if v else "", (v["name"].strip() if v else ""), status])

    json.dump(list(docs.values()), open(out_v, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    json.dump(list(unm.values()), open(out_u, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    with open(os.path.join(OUT, "newcar_report.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["API Brand", "API Model", "API Variant", "Ex-showroom", "brandId", "modelId", "variantId",
                    "Mongo variant", "Status"])
        w.writerows(rep_rows)

    n = st["api_variants"]
    L = ["", "=" * 66, " NAYI CARS REPORT  (" + time.strftime("%d-%m-%Y %H:%M") + ")", "=" * 66,
         f" API variants (price ke saath)      : {n:,}",
         f"   brandId mila                     : {st['brand_ok']:,}",
         f"   modelId mila                     : {st['model_ok']:,}",
         f"   variantId mila                   : {st['variant_ok']:,}",
         "-" * 66,
         f"   Excel me pehle se (chhode)       : {st['excel_pehle_se']:,}   <- Excel ka manual data hi rahega",
         f"   NAYA formula price bana          : {st['naya_price']:,} variant IDs  (har saal x 26 km x 8 price)",
         f"   variant ID nahi mili (save kiya) : {st['unmatched_saved']:,}  (newcar_unmatched.json)",
         f"   same variant dobara              : {st['duplicate']:,}",
         "-" * 66,
         " Detail: output\\newcar_report.csv   Data: output\\newcar_pricegrid.json", "=" * 66]
    txt = "\n".join(L)
    print(txt)
    open(os.path.join(OUT, "NEWCAR_REPORT.txt"), "w", encoding="utf-8").write(txt + "\n")

    ok = a.yes
    if not ok:
        try:
            ok = input("\nMongoDB me daalun?  y = haan,  n = abhi nahi  : ").strip().lower() in ("y", "yes", "haan", "ha", "h")
        except EOFError:
            ok = False
    if ok:
        do_import(out_v, out_u)
    else:
        print("\nMongoDB me NAHI daala. Check ke baad:   python newcar_from_api.py --import-only")


def do_import(out_v, out_u):
    from pymongo import MongoClient
    import import_to_mongo as IM
    if not os.path.exists(out_v):
        print("!! Pehle chalao:  python newcar_from_api.py")
        sys.exit(1)
    vdocs = json.load(open(out_v, encoding="utf-8"))
    udocs = json.load(open(out_u, encoding="utf-8")) if os.path.exists(out_u) else []
    uri = IM.read_env() or "mongodb://localhost:27017"
    client = MongoClient(uri, serverSelectionTimeoutMS=20000)
    client.admin.command("ping")
    dbn, _ = IM.find_variant_db(client, [d["_id"] for d in vdocs[:20]])
    db = client[dbn or "caryanams"]
    print(f"\nMongoDB: {uri.split('@')[-1]}  database: {dbn or 'caryanams'}")
    vc, uc = db["variantpricegrid"], db["pricegrid_unmatched"]
    # Excel wale variant ko kabhi overwrite nahi karna
    excel = set(str(x) for x in vc.distinct("_id", {"sectionData.pricegrid.source": "price-grid-excel"}))
    vdocs = [d for d in vdocs if d["_id"] not in excel]
    r1 = vc.delete_many({"sectionData.pricegrid.source": SOURCE}).deleted_count
    r2 = uc.delete_many({"sectionData.pricegrid.source": SOURCE}).deleted_count
    if r1 or r2:
        print(f"   purane auto-formula documents hataye: {r1 + r2:,}")
    for i in range(0, len(vdocs), 300):
        vc.insert_many(vdocs[i:i + 300], ordered=False)
    for i in range(0, len(udocs), 300):
        uc.insert_many(udocs[i:i + 300], ordered=False)
    got = set(str(x) for x in vc.distinct("_id", {"sectionData.pricegrid.source": SOURCE}))
    exp = {d["_id"] for d in vdocs}
    print("=" * 66)
    print(" MONGODB ME ADD HUA (nayi cars, MongoDB se gin kar)")
    print(f"   Variant IDs  add hona tha: {len(exp):,}   add hua: {len(exp & got):,}   nahi hua: {len(exp - got):,}")
    print(f"   Unmatched (variant ID bina): {uc.count_documents({'sectionData.pricegrid.source': SOURCE}):,}")
    print(f"   variantpricegrid kul documents: {vc.count_documents({}):,}  "
          f"(Excel: {vc.count_documents({'sectionData.pricegrid.source': 'price-grid-excel'}):,}, "
          f"formula: {vc.count_documents({'sectionData.pricegrid.source': SOURCE}):,})")
    print("=" * 66)


if __name__ == "__main__":
    main()
