"""
Social Media Share — share inventory cars on Facebook, Instagram and WhatsApp.

Dealer panel → Social Media (/dealer/social) to connect accounts, and the Share
button on every car in the Inventory. Setup and limits: SOCIAL_SHARE.md.
"""


def init_app(app):
    from . import models  # noqa: F401  (registers social_accounts / social_posts for create_all)
    from .routes import enabled, social_bp
    app.register_blueprint(social_bp, url_prefix='/dealer/social')

    @app.context_processor
    def _social_share_flag():
        # Share buttons and the sidebar link show only while the feature is on.
        return {'social_share_on': enabled()}
