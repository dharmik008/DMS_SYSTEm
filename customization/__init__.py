"""
Website customization ("Standard Customized" plan, feature key `customization`).

    schema.py   every setting, its default (= the Basic design) and its validation
    service.py  load / save / publish per dealer, image uploads, preview links
    routes.py   admin and dealer editors

Templates call site_settings(dealer) (mini-website) and panel_settings()
(dealer sidebar). Both return the Basic design unless the dealer's plan
includes `customization` and settings have been published.
"""
from .routes import customization_bp
from .service import panel_settings, site_settings


@customization_bp.app_template_global('site_settings')
def _site_settings_global(dealer):
    return site_settings(dealer)


@customization_bp.app_template_global('panel_settings')
def _panel_settings_global():
    return panel_settings()


__all__ = ['customization_bp']
