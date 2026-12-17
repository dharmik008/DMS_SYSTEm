"""
Credits: one balance per account, charged by Inspection, Engine, Studio and 360°,
and bought as credit packages in the Credit Wallet (payments/).

    service.py        rates (source of truth), reserve / finalize / refund / adjust, history
    hooks.py          connects charges to routes without changing their processing
    studio.py         Studio and 360° charges (decorators used in background/routes.py)
    routes.py         dealer history page, Engine page, Engine server credit API
    admin_routes.py   admin: balances, add / remove credits, credit report

Inspection (detection_model/routes.py) and the Add Vehicle 360° video
(dealer/routes.py) call service / hooks directly.
"""
