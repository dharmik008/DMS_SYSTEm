"""
Automatic lead distribution (vehicle-based first, then round-robin), managed from
the existing admin Leads page. See engine.py for the rules.
"""
from .engine import distribute_pending_leads, prepare_database, record_manual_assignment
from .routes import current_actor, lead_distribution_bp
from . import views


def init_app(app) -> None:
    app.register_blueprint(lead_distribution_bp, url_prefix='/admin/leads/distribution')
    # Used by templates/admin/leads.html; the page's route only adds the filters.
    app.add_template_global(views.overview, 'lead_distribution_overview')
    app.add_template_global(views.latest_assignments, 'lead_latest_assignments')
    app.add_template_global(views.assignment_label, 'lead_assignment_label')
    app.add_template_global(views.ASSIGNMENT_FILTERS, 'LEAD_ASSIGNMENT_FILTERS')
    app.add_template_global(views.filter_args, 'lead_filter_args')
