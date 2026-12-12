"""
KYC automation: OCR-based checks of the dealer's Aadhaar front/back and PAN card
images, layered on top of the existing manual KYC review (DealerKYC / kyc_reviews).

Settings (environment variables, all optional):
    KYC_AI_ENABLED=True             run automatic verification on submission
    KYC_AI_AUTO_APPROVE=False       approve automatically when every check passes
    KYC_AI_AUTO_REJECT=False        reject automatically on a confirmed critical failure
    KYC_AI_MIN_OCR_CONFIDENCE=55    below this a mismatch goes to manual review
    KYC_AI_REQUIRE_INDIVIDUAL_PAN=True
    KYC_AI_MAX_ATTEMPTS=3           retries for a verification job that errors
    KYC_AI_WORKERS=1                background threads per web process

OCR needs the Tesseract program plus the `pytesseract` package. Without them every
submission is sent to manual review, exactly as before this feature.
"""
import click

from .routes import admin_kyc_ai_bp, auto_verify, dealer_kyc_ai_bp
from .service import EXTENSION_KEY, VerificationQueue, configure, overview, requeue_stalled_runs


def init_app(app) -> None:
    configure(app)
    app.extensions[EXTENSION_KEY] = VerificationQueue(app)
    app.register_blueprint(dealer_kyc_ai_bp, url_prefix='/dealer/kyc')
    app.register_blueprint(admin_kyc_ai_bp, url_prefix='/admin/kyc/automation')
    from admin.routes import require_permission
    app.add_url_rule('/admin/kyc/auto-verify', 'kyc_auto_verify', require_permission('kyc')(auto_verify))
    # Lets the existing dealer KYC page show the automation status without changing its route.
    app.add_template_global(overview, 'kyc_ai_overview')

    @app.cli.command('kyc-ai-requeue')
    def requeue_command():
        """Re-run KYC verification jobs left unfinished by a stopped server."""
        app.config['KYC_AI_RUN_INLINE'] = True
        click.echo(f'Re-queued {requeue_stalled_runs()} verification job(s).')
