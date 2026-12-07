"""
DUSRE KO DENE WALI ZIP banao - wo bas extract karke RUN_WEBSITE.bat chalaye, data seedha Atlas (cloud) se aayega.

Ek baar:  .env me ye line daalo (Atlas me READ-ONLY user ka link - "Only read any database" role):
    SHARE_MONGO_URI=mongodb+srv://caryanams_read:PASSWORD@cluster0.xxxx.mongodb.net/?retryWrites=true&w=majority&appName=Cluster0
Fir:      python make_share_zip.py
   ->     CarYanams_PriceWebsite.zip   (sirf website + read-only link; aapki API key / admin password NAHI jaata)
"""
import os, sys, zipfile, re

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "CarYanams_PriceWebsite.zip")


def env(key):
    p = os.path.join(HERE, ".env")
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            line = line.strip()
            if line.startswith(key + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def main():
    uri = env("SHARE_MONGO_URI")
    if not uri:
        print("!! .env me SHARE_MONGO_URI nahi hai.")
        print("   Atlas -> Database Users -> Add New Database User -> role 'Only read any database'")
        print("   fir .env me:  SHARE_MONGO_URI=mongodb+srv://USER:PASSWORD@cluster0....mongodb.net/?...")
        sys.exit(1)
    if "<" in uri or "PASSWORD" in uri.upper().split("@")[0].split(":")[-1]:
        print("!! SHARE_MONGO_URI me abhi bhi <db_password> / PASSWORD likha hai - asli password daalo.")
        sys.exit(1)

    # pehle check: link chalta hai aur data hai
    try:
        from pymongo import MongoClient
        c = MongoClient(uri, serverSelectionTimeoutMS=10000)
        n = c[env("MONGO_DB") or "caryanams"]["variantpricegrid"].estimated_document_count()
        print(f"Atlas OK: variantpricegrid {n:,} documents")
    except Exception as e:
        msg = str(e)[:150]
        print("!! SHARE_MONGO_URI se connect nahi hua:", msg)
        if "auth" in msg.lower():
            print("   -> read-only user ka username / password check karo.")
        sys.exit(1)

    readme = """CARYANAMS - USED CAR PRICE (Sell Car quote + saal comparison)
=================================================================
Data cloud (MongoDB Atlas) se aata hai - koi database install nahi karna.

1) Python install hona chahiye (python.org -> Download, install karte waqt "Add Python to PATH" tick karo)
2) Is folder me  RUN_WEBSITE.bat  par double click
3) Browser:  http://localhost:5000
   Make -> Model -> Variant -> Year -> Kilometer -> Get The Quote

Band karna: kaali window me Ctrl + C (ya window band karo)
API (developers):  /api/makes  /api/models?brandId=  /api/variants?modelId=  /api/price?variantId=&year=&km=
"""
    bat = '@echo off\r\ncd /d "%~dp0"\r\npython -m pip install -q flask pymongo\r\npython website\\price_api.py\r\npause\r\n'
    envtxt = f"# Read-only cloud database (sirf padh sakta hai)\nMONGO_URI={uri}\nMONGO_DB={env('MONGO_DB') or 'caryanams'}\n"
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
        base = "CarYanams_PriceWebsite/"
        for f in ("price_api.py", "sellcar_quote.html", "requirements.txt"):
            z.write(os.path.join(HERE, "website", f), base + "website/" + f)
        z.writestr(base + ".env", envtxt)
        z.writestr(base + "RUN_WEBSITE.bat", bat)
        z.writestr(base + "README.txt", readme.replace("\n", "\r\n"))
    print(f"\nZip bani: {OUT}  ({os.path.getsize(OUT) / 1e3:.0f} KB)")
    print("Isme: website code + READ-ONLY Atlas link.  CarWale API key, Excel, admin password - kuch nahi.")
    print("Ye zip kisi ko bhi do: extract -> RUN_WEBSITE.bat -> http://localhost:5000")


if __name__ == "__main__":
    main()