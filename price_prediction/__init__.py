"""
Price Predictions — used-car price ranges from the Caryanams price grid.

    grid.py      connects the DMS to pricegrid/website/price_api.py (MongoDB variantpricegrid)
    routes.py    dealer page /dealer/price-predictions/ and its JSON endpoints
    pricegrid/   the original pipeline that builds that collection from the Excel
                 price grids and the CarWale API, plus the price API and quote page
                 (website/) that the DMS uses as they are
"""
