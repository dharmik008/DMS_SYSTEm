CARYANAMS PRICE GRID  ->  MONGODB   (aapki brand / model / variant IDs ke saath)
==============================================================================

*** EK COMMAND ME SAB (Excel + nayi cars API -> MongoDB) ***
      python update_all.py            sab kuch MongoDB me (pehle Excel, fir API formula cars)
      python update_all.py --check    sirf report, MongoDB me kuch nahi
      python update_all.py --fresh    Excel files badli ho to dobara padho
   (ya UPDATE_ALL.bat par double click)
   End me FINAL dikhega:  variantpricegrid = Excel + API formula, pricegrid_unmatched

MongoDB band ho ("actively refused it" error):
   Windows key -> services -> "MongoDB Server" -> right click -> Start
   Properties -> Startup type: Automatic  (taaki restart ke baad khud chale)

------------------------------------------------------------------------------
NICHE ALAG-ALAG STEPS (agar ek-ek karke check karna ho)
------------------------------------------------------------------------------

1) Is folder me aapki 3 files:  caryanams.brand3dec.json, caryanams.model27nov.json, caryanams_variant27nov.json
   "1 COMPLETED" Excel folder script khud dhoondh legi.

2) VS Code -> Terminal:
      python run_all.py            (pehli baar / Excel badla ho)
      python run_all.py --reuse    (Excel dobara nahi padhega, 1-2 min)
   -> 2 report dikhenge, fir puchhega "MongoDB me daalun? y/n"  ->  "n" dabao, pehle check karo.

3) Check karo (output\ folder):
      REPORT.txt          ID REPORT + MATCH REPORT
      brand_ids.csv       aapki brand file ki har ID  -> Price mila: HAAN / NAHI
      model_ids.csv       aapki model file ki har ID  -> HAAN / NAHI
      variant_ids.csv     aapki variant file ki har ID -> HAAN / NAHI
      variantpricegrid.json   MongoDB me jaane wala data (aapki JSON files jaisa format)
      unmatched_variants.csv, variant_model_link_issues.csv ...

4) Theek hai -> MongoDB me daalo:
      python run_all.py --import-only
   -> import ke baad MongoDB se GIN KAR batayega: Brand / Model / Variant IDs - add hona tha, add hua, add nahi hua
      (output\MONGO_ADD_REPORT.txt)

MongoDB format (database "caryanams"):
  collection "variantpricegrid"  - ek document = ek variant _id  (aapki variant file jaisa)
  [
    { "_id": "1753075699818",
      "sectionData": { "pricegrid": {
          "brandId": "1753075693806", "modelId": "1753075693943", "variantId": "1753075699818",
          "brandname": "Maruti Suzuki", "modelname": "Swift", "variantname": "ZXi [2018-2019]",
          "city": "Ahmedabad", "source": "price-grid-excel",
          "prices": [
            { "year": 2019, "km": 10000, "exShowroom": 688016,
              "fair_low": ..., "fair_high": ..., "good_low": ..., "good_high": ...,
              "vgood_low": ..., "vgood_high": ..., "exc_low": ..., "exc_high": ...,
              "gridModel": "Swift", "gridVariant": "ZXI", "variantMatch": "exact (naam + saal)", "sourceFile": "..." },
            ... har saal, har km ek object ...
          ] } } },
    ...
  ]
  collection "pricegrid_unmatched" - Excel variants jinki variant _id nahi mili (same format, _id = "grid|Brand|Model|Variant")

Website par:  db.variantpricegrid.findOne({_id: variantId})  ->  sectionData.pricegrid.prices  me year + km dhoondo.

Haath se variant _id dena ho: output\unmatched_variants.csv me last column bharo, "manual_mapping.csv" naam se
is folder me save karo, fir:  python run_all.py --reuse

ID CHECK:
      python check_id.py 1753075699818            (variant / model / brand - koi bhi _id)
      python check_id.py swift zxi                (naam se dhoondo: HAAN = price mila)
      python check_id.py 1753075699818 2019 50000 (us variant ka 2019, 50,000 km price)

------------------------------------------------------------------
NAYI CARS (CarWale API) - jo Excel me nahi hai
------------------------------------------------------------------
API key ".env" me pehle se hai (CAR_API_KEY). Ye file GitHub par mat daalna.
Pehle "python run_all.py" ek baar chal chuka ho. Fir:
      python newcar_from_api.py                 API se cars laao + formula + report -> "n" dabao, check karo
      python newcar_from_api.py --import-only   check ho gaya -> MongoDB me daalo
Formula (Excel se seekha): 10,000 km Fair low = ex-showroom x 0.80, fir Excel ka km curve aur condition %.
Excel wala variant kabhi overwrite nahi hota (Excel manual data hamesha pehle).
MongoDB me same collection "variantpricegrid", same format, bas source = "formula-auto (carwale api)".
Report: output\NEWCAR_REPORT.txt, output\newcar_report.csv
Jab bhi CarWale data update ho (Mon/Thu), bas ye dobara chalao - purane formula docs hat kar naye aate hai.

------------------------------------------------------------------
WEBSITE: Sell Car quote page + saal comparison (MongoDB se live)
------------------------------------------------------------------
Pehli baar:   python -m pip install flask pymongo
Chalao:       python website\price_api.py        (ya RUN_WEBSITE.bat double click)
Browser:      http://localhost:5000
   Make -> Model -> Variant -> Year -> Kilometer -> Get The Quote
   -> 4 condition price, km-wise price, aur "Compare by year" (2020 vs 2025 ...)

Company website me lagane ke liye (developers):
   website\sellcar_quote.html  = frontend (HTML + JS, koi framework nahi). Upar  const API = "..."  me server ka address.
   website\price_api.py        = API:
      GET /api/makes
      GET /api/models?brandId=...
      GET /api/variants?modelId=...
      GET /api/price?variantId=...&year=2020&km=45000
         -> conditions (Fair/Good/Very Good/Excellent: low, high, mid), byKm (usi saal), byYear (usi km, har saal)
   km koi bhi ho (45,000): 40k aur 50k ke beech seedha hisaab. Saal na ho to sabse paas wala saal.

------------------------------------------------------------------
DATA DUSRE PC / COMPANY SERVER PAR (code dusre ko dena ho)
------------------------------------------------------------------
Data aapke PC ke MongoDB me hai - code ke saath apne aap nahi jaata. 2 raste:

A) Dusre PC ko data file do:
   Aapke PC par:     python share_db.py export      -> caryanams_pricegrid_db.json.gz
   Dusre PC par:     MongoDB install + start, ye folder + wo .gz file, fir
                     python -m pip install flask pymongo
                     python share_db.py import caryanams_pricegrid_db.json.gz
                     python website\price_api.py

B) Ek hi server/database sab use karein (website ke liye yahi sahi):
   .env me:   MONGO_URI=mongodb://user:password@server-address:27017/
              MONGO_DB=caryanams
   Fir:       python share_db.py import caryanams_pricegrid_db.json.gz    (data server par chala jayega)
   Sab PC / website isi MONGO_URI se data lenge (price_api.py, update_all.py sab .env padhte hai).

------------------------------------------------------------------
LIVE 24x7 (laptop band ho tab bhi) - MongoDB Atlas + Render
------------------------------------------------------------------
1) MongoDB Atlas (cloud DB, free):  cloud.mongodb.com -> Free cluster (M0)
   Database Access: user + password banao.  Network Access: 0.0.0.0/0 allow.
   Connect -> Drivers -> link copy:  mongodb+srv://USER:PASS@cluster0.xxxx.mongodb.net/
2) Data cloud par:   .env me  MONGO_URI=<wo link>   fir
      python share_db.py import caryanams_pricegrid_db.json.gz --slim
   (aage se update_all.py bhi seedha Atlas me daalega, kyunki .env me Atlas hai)
3) API cloud par (render.com, free):  ye folder GitHub par (private repo) push karo
   (.env, output, .gz push nahi hote - .gitignore).  Render -> New -> Blueprint -> repo chuno
   (render.yaml khud padhega).  MONGO_URI maange to Atlas wala link daalo.
   -> https://caryanams-price-api.onrender.com   (page + /api/...)
4) Company website me:  sellcar_quote.html me  const API = "https://caryanams-price-api.onrender.com";
Note: Render free plan 15 min khaali rahe to so jaata hai - pehli request 30-50 sec. Hamesha fast chahiye to paid plan
      ya company ka apna server (wahan:  pip install -r website/requirements.txt ; gunicorn price_api:app).
