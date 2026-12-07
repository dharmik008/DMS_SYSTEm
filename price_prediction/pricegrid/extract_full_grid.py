"""
extract_full_grid.py  —  "1 COMPLETED" ki saari Excel files se poora price grid nikalta hai.

Har row:  make, model, trim, year, ex_showroom, km,
          fair_low, fair_high, good_low, good_high, vgood_low, vgood_high, exc_low, exc_high
Excel ke formulas (=F3*0.8, =(H3)-H3*8.176/100, =(H3)+H3*6.186/100 ...) khud evaluate hote hai,
isliye Excel me open/save karne ki zarurat nahi.
"""
import os, re, sys, glob, json, time
from multiprocessing import Pool, freeze_support

PRICE_KEYS = ["fair_low", "fair_high", "good_low", "good_high",
              "vgood_low", "vgood_high", "exc_low", "exc_high"]
REF = re.compile(r"\$?([A-Z]{1,3})\$?(\d+)")
SAFE = re.compile(r"^[0-9eE.+\-*/() ]+$")


def col_idx(letters):
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def clean(s):
    if s is None:
        return ""
    s = str(s).replace("\xa0", " ").replace("\n", " ")
    return re.sub(r"\s+", " ", s).strip()


def num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str) and not v.startswith("="):          # "₹1,34,153" jaisa text
        t = re.sub(r"[₹,\s\xa0]|Rs\.?|INR", "", v, flags=re.I)
        if re.fullmatch(r"\d+(\.\d+)?", t):
            return float(t)
    return None


RE_BASE = re.compile(r"^=\(?\$?([A-Z]+)\$?(\d+)\)?\*([\d.]+)$")
RE_DROP = re.compile(r"^=\(?([A-Z]+)(\d+)\)?-\(?([A-Z]+)(\d+)\)?\*([\d.]+)/100$")
STD = [1.0, 1.06186, 1.02564, 1.02564 * 1.06185, 1.02564 * 1.025, 1.02564 * 1.025 * 1.06185,
       1.02564 * 1.025 * 1.02439, 1.02564 * 1.025 * 1.02439 * 1.06185]


def is_year(v):
    try:
        v = int(v)
    except Exception:
        return False
    return 1985 <= v <= 2030


class Sheet:
    """Lazy formula evaluator for one worksheet (only + - * / and cell refs)."""

    def __init__(self, rows):
        self.rows = rows
        self.cache = {}

    def raw(self, r, c):
        if r < 1 or r > len(self.rows):
            return None
        row = self.rows[r - 1]
        return row[c] if c < len(row) else None

    def val(self, r, c, depth=0):
        key = (r, c)
        if key in self.cache:
            return self.cache[key]
        v = self.raw(r, c)
        out = None
        if num(v) is not None:
            out = num(v)
        elif isinstance(v, str) and v.startswith("=") and depth < 400:
            expr = v[1:].replace(" ", "")
            if expr.startswith("+"):
                expr = expr[1:]

            def sub(m):
                x = self.val(int(m.group(2)), col_idx(m.group(1)), depth + 1)
                if x is None:
                    raise ValueError
                return repr(x)
            try:
                e2 = REF.sub(sub, expr)
                if SAFE.match(e2):
                    out = float(eval(e2, {"__builtins__": {}}, {}))
            except Exception:
                out = None
        self.cache[key] = out
        return out


def read_workbook(path):
    import openpyxl
    out, notes = [], {}
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=False)
    except Exception as e:
        return path, out, {"ERROR": str(e)[:80]}
    for ws in wb.worksheets:
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        if len(rows) < 3:
            continue
        hdr = None
        for hi in range(min(3, len(rows))):
            for ci, v in enumerate(rows[hi]):
                if isinstance(v, str) and v.strip().upper() == "AHMEDABAD":
                    hdr = (hi, ci)
                    break
            if hdr:
                break
        if not hdr:
            continue
        hi, c0 = hdr
        ex_col, km_col = c0 - 2, c0 - 1
        hx = str(rows[hi][ex_col]).lower() if ex_col >= 0 and rows[hi][ex_col] is not None else ""
        if "ex" not in hx or ex_col < 4:
            continue
        sh = Sheet(rows)
        sheet_start = len(out)
        last_ex, prev_h, prev_km = {}, {}, {}
        for ri in range(hi + 1, len(rows)):
            r = rows[ri] + [None] * 20
            excel_row = ri + 1
            km = num(r[km_col])
            if km is None or km <= 0:
                continue
            yc = next((c for c in (ex_col - 1, ex_col - 2) if is_year(r[c])), None)
            if yc is None:
                continue
            tc = ex_col - 1 if yc == ex_col - 2 else ex_col - 2
            make, model, trim, year = clean(r[ex_col - 4]), clean(r[ex_col - 3]), clean(r[tc]), int(r[yc])
            if not make or not model:
                continue
            k3 = (make, model, trim, year)
            ex = num(r[ex_col]) or sh.val(excel_row, ex_col)
            if ex:
                last_ex[k3] = ex
            h = sh.val(excel_row, c0)
            if h is None or h <= 0:
                # Excel ki tooti chain theek karo (usi variant-saal ki pichhli sahi value se)
                f = r[c0].replace(" ", "") if isinstance(r[c0], str) else ""
                m, m2 = RE_BASE.match(f), RE_DROP.match(f)
                if m and last_ex.get(k3):
                    h = last_ex[k3] * float(m.group(3))
                elif m2 and prev_h.get(k3):
                    h = prev_h[k3] * (1 - float(m2.group(5)) / 100)
                elif prev_h.get(k3) and prev_km.get(k3) == km:
                    h = prev_h[k3]                           # duplicate km row
                if h and h > 0:
                    sh.cache[(excel_row, c0)] = h
                    for k in range(1, 8):                    # is row ke baaki formula dobara
                        sh.cache.pop((excel_row, c0 + k), None)
            prices = [h] + [sh.val(excel_row, c0 + k) for k in range(1, 8)]
            if prices[0] is None or prices[0] <= 0:
                # pehla column 0/khaali, baaki me value -> unse nikalo
                ok = [(k, p) for k, p in enumerate(prices) if p is not None and p > 0]
                if not ok:
                    continue
                prices[0] = ok[0][1] / STD[ok[0][0]]
                sh.cache[(excel_row, c0)] = prices[0]
            prices = [p if (p is not None and p > 0) else prices[0] * STD[k] for k, p in enumerate(prices)]
            prev_h[k3], prev_km[k3] = prices[0], km
            out.append([make, model, trim, year, last_ex.get(k3), int(km)] + [round(p) for p in prices])
        # "Make" column me galti se "." / "S" likha ho -> us sheet ka asli brand
        from collections import Counter
        mk = Counter(r[0] for r in out[sheet_start:] if len(r[0].strip(" .")) > 1)
        if mk:
            real = mk.most_common(1)[0][0]
            for r in out[sheet_start:]:
                if len(r[0].strip(" .")) <= 1:
                    r[0] = real
    return path, out, notes


def main(grid_dir, out_path):
    files = [f for f in glob.glob(os.path.join(grid_dir, "**", "*.xlsx"), recursive=True)
             if not os.path.basename(f).startswith("~$")]
    files.sort(key=os.path.getsize, reverse=True)
    t0 = time.time()
    allrows, report = [], {}
    with Pool(max(1, min(4, os.cpu_count() or 2))) as pool:
        for path, rows, notes in pool.imap_unordered(read_workbook, files):
            rel = os.path.relpath(path, grid_dir)
            mt = os.path.getmtime(path)
            report[rel] = {"rows": len(rows), **notes}
            print(f"{len(rows):7d}  {rel}" + (f"   !! {notes['ERROR']}" if "ERROR" in notes else ""), flush=True)
            for r in rows:
                allrows.append(r + [rel, mt])
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"rows": allrows, "report": report}, f)
    print(f"TOTAL {len(allrows)} rows in {time.time() - t0:.0f}s -> {out_path}")


if __name__ == "__main__":
    freeze_support()
    main(sys.argv[1], sys.argv[2])
