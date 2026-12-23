"""
social/models.py — tables of the Social Media Share feature.

Two new tables; no existing table is changed:

    social_accounts  one row per dealer and platform (facebook, instagram, whatsapp):
                     which Page / Instagram account / WhatsApp number is connected,
                     and its access token, encrypted (social/tokens.py). Passwords
                     are never seen or stored: Meta's own login page handles them.
    social_posts     the publishing history: car, platform, date, status, and the
                     post's id/link on the platform.

social_posts.vehicle_id is a plain number, not a foreign key, so deleting a car
from the inventory works exactly as before and its sharing history is kept.
"""
from __future__ import annotations

from extensions import db
from models import _now_ist

PLATFORMS = ('facebook', 'instagram', 'whatsapp')

# social_accounts.status
CONNECTED = 'connected'
PENDING = 'pending'          # signed in with Facebook, Page not chosen yet
RECONNECT = 'reconnect'      # token expired / revoked / permission removed

# social_posts.status
PUBLISHING = 'publishing'
PUBLISHED = 'published'
FAILED = 'failed'
SHARED = 'shared'            # opened for the dealer to post (WhatsApp, or their own Facebook / Instagram page)


class SocialAccount(db.Model):
    __tablename__ = 'social_accounts'
    __table_args__ = (db.UniqueConstraint('dealer_id', 'platform', name='uq_social_accounts_dealer_platform'),)

    id = db.Column(db.Integer, primary_key=True)
    dealer_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    platform = db.Column(db.String(20), nullable=False)
    status = db.Column(db.String(20), nullable=False, default=CONNECTED)

    # Facebook: Page id/name. Instagram: IG user id, name, @username. WhatsApp: number.
    account_id = db.Column(db.String(64))
    account_name = db.Column(db.String(150))
    account_username = db.Column(db.String(150))
    # The Facebook person who connected it (shown on the page, never used to sign in).
    fb_user_id = db.Column(db.String(64))
    fb_user_name = db.Column(db.String(150))

    # Encrypted. Page token (facebook / instagram), or the person's token while
    # status is 'pending'. Empty for WhatsApp.
    access_token_enc = db.Column(db.Text)
    token_expires_at = db.Column(db.DateTime)   # None = does not expire (Page tokens)
    last_error = db.Column(db.String(500))

    connected_at = db.Column(db.DateTime, default=_now_ist)
    updated_at = db.Column(db.DateTime, default=_now_ist, onupdate=_now_ist)


class SocialPost(db.Model):
    __tablename__ = 'social_posts'

    id = db.Column(db.Integer, primary_key=True)
    dealer_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    vehicle_id = db.Column(db.Integer, nullable=False, index=True)
    vehicle_title = db.Column(db.String(200))       # "2021 Hyundai Creta SX" at the time of posting
    platform = db.Column(db.String(20), nullable=False)
    status = db.Column(db.String(20), nullable=False, default=PUBLISHING)
    caption = db.Column(db.Text)
    content_hash = db.Column(db.String(64))
    # Set while publishing and after success: the same car + platform + caption +
    # picture can be published only once. Cleared on failure so it can be retried.
    dedupe_key = db.Column(db.String(160), unique=True)
    account_name = db.Column(db.String(150))        # Page / @account it went to
    external_id = db.Column(db.String(100))         # post / media id on the platform
    permalink = db.Column(db.String(500))
    error = db.Column(db.String(500))
    created_at = db.Column(db.DateTime, default=_now_ist, index=True)
    published_at = db.Column(db.DateTime)


class SocialProfileLink(db.Model):
    """The dealer's own Facebook Page / Instagram profile address, typed in by the dealer.

    Works without the Meta app: on the Share page the DMS downloads the post picture,
    copies the caption and opens this page, where the dealer posts it. Kept apart from
    social_accounts so connecting or disconnecting the API leaves it alone.
    """
    __tablename__ = 'social_profile_links'
    __table_args__ = (db.UniqueConstraint('dealer_id', 'platform', name='uq_social_profile_links_dealer_platform'),)

    id = db.Column(db.Integer, primary_key=True)
    dealer_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    platform = db.Column(db.String(20), nullable=False)     # facebook | instagram
    handle = db.Column(db.String(150), nullable=False)      # page name / @username shown to the dealer
    url = db.Column(db.String(300), nullable=False)         # https://www.facebook.com/... | https://www.instagram.com/.../
    updated_at = db.Column(db.DateTime, default=_now_ist, onupdate=_now_ist)
