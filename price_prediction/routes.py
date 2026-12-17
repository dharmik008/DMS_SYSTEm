"""
price_prediction/routes.py — Price Predictions page of the dealer panel.

    GET /dealer/price-predictions/                              page
    GET /dealer/price-predictions/api/makes                     [{brandId, name}]
    GET /dealer/price-predictions/api/models?brandId=           [{modelId, name}]
    GET /dealer/price-predictions/api/variants?modelId=         [{variantId, name, yearFrom, yearTo, source}]
    GET /dealer/price-predictions/api/price?variantId=&year=&km=

The api/ endpoints are the ones from pricegrid/website/price_api.py, answered by
its own view functions (see grid.py). The /dealer/ address means the existing
dealer sign-in applies; dealers need an active Caryanams plan, like the rest of
the panel.
"""
from __future__ import annotations

from flask import Blueprint, current_app, flash, g, jsonify, redirect, render_template, request, url_for

from . import grid

price_prediction_bp = Blueprint('price_prediction', __name__)


def _is_api() -> bool:
    return '/api/' in request.path


@price_prediction_bp.before_request
def require_dealer_with_plan():
    user = getattr(g, 'user', None)
    if not user or user.get('role') != 'dealer':
        if _is_api():
            return jsonify(ok=False, message='Please sign in as a dealer.'), 401
        flash('Please log in as a dealer to use Price Predictions.', 'error')
        return redirect(url_for('auth.login'))
    if current_app.config.get('SUBSCRIPTION_GATE_ENABLED', True) is False:
        return None
    from subscription_gate import subscription_required
    return subscription_required(lambda: None)()


def _price_api_view(name: str):
    """Answer with price_api's view function of that name."""
    if grid.remote_settings():
        # PRICE_API_URL is set: the live price API answers, no MongoDB here.
        try:
            data, status = grid.remote_call(name, request.args)
        except grid.PriceGridUnavailable as exc:
            return jsonify(error=str(exc)), 503
        return jsonify(data), status

    from pymongo.errors import PyMongoError
    try:
        return getattr(grid.ensure_ready(), name)()
    except grid.PriceGridUnavailable as exc:
        message = str(exc)
    except PyMongoError as exc:
        current_app.logger.warning('Price grid MongoDB error: %s', exc.__class__.__name__)
        message = f'The price database is not reachable. {grid.explain(exc)}'
    # price_api's page shows the "error" field of a failed response.
    return jsonify(error=message), 503


@price_prediction_bp.route('/')
def page():
    return render_template('price_prediction/index.html')


@price_prediction_bp.get('/api/makes')
def api_makes():
    return _price_api_view('makes')


@price_prediction_bp.get('/api/models')
def api_models():
    return _price_api_view('models')


@price_prediction_bp.get('/api/variants')
def api_variants():
    return _price_api_view('variants')


@price_prediction_bp.get('/api/price')
def api_price():
    return _price_api_view('price')
