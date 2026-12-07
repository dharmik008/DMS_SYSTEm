"""
Detection Model reports inside the DMS: one saved report per vehicle, paid access
for dealers and users, admin dashboard, history and pricing.

    service.py        rules: one report per vehicle, snapshots, access, views, history, pricing, Razorpay
    routes.py         dealer (/dealer/vehicle-reports) and marketplace (/vehicle-reports) pages
    admin_routes.py   admin panel (/admin/detection-reports)

Tables are in models.py (DetectionReport*). Reports are created from the
Detection Model inspection page (detection_model/routes.py).
"""
