import os
from pathlib import Path

from flask import Flask, abort, request
from sqlalchemy import inspect, text

from app.extensions import db, login_manager, csrf


def migrate_database() -> None:
    """Apply small, backward-compatible schema updates not handled by create_all."""
    inspector = inspect(db.engine)
    table_names = inspector.get_table_names()
    if "customers" in table_names:
        customer_columns = {column["name"] for column in inspector.get_columns("customers")}
        if "phone_number" not in customer_columns:
            db.session.execute(text("ALTER TABLE customers ADD COLUMN phone_number VARCHAR(12)"))

    if "admins" in table_names:
        admin_columns = {column["name"] for column in inspector.get_columns("admins")}
        if "role" not in admin_columns:
            db.session.execute(
                text("ALTER TABLE admins ADD COLUMN role VARCHAR(20) NOT NULL DEFAULT 'admin'")
            )

    from app.models import AppleUpdateClock

    if "apple_update_clock" in table_names and db.session.get(AppleUpdateClock, 1) is None:
        db.session.add(AppleUpdateClock(id=1, value=0))
    db.session.commit()


def create_app() -> Flask:
    app = Flask(__name__)

    # ── Core settings ──────────────────────────────────────────────────────────
    app.config["SECRET_KEY"] = os.environ.get(
        "SECRET_KEY", "dev-secret-key-CHANGE-IN-PRODUCTION"
    )
    app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get(
        "DATABASE_URL", "sqlite:///loyalty.db"
    )
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["WTF_CSRF_TIME_LIMIT"] = None  # sessions don't expire mid-shift

    # ── Loyalty config ─────────────────────────────────────────────────────────
    app.config["LOYALTY_CONFIG_PATH"] = os.environ.get(
        "LOYALTY_CONFIG_PATH", "config/pizzeria.json"
    )
    app.config["APP_BASE_URL"] = os.environ.get("APP_BASE_URL", "http://localhost:5000")

    # ── Google Wallet ──────────────────────────────────────────────────────────
    app.config["GOOGLE_WALLET_ISSUER_ID"] = os.environ.get(
        "GOOGLE_WALLET_ISSUER_ID", ""
    )
    app.config["GOOGLE_WALLET_CLASS_SUFFIX"] = os.environ.get(
        "GOOGLE_WALLET_CLASS_SUFFIX", "loyalty_card"
    )
    app.config["GOOGLE_SERVICE_ACCOUNT_FILE"] = os.environ.get(
        "GOOGLE_SERVICE_ACCOUNT_FILE", ""
    )

    # ── Apple Wallet ───────────────────────────────────────────────────────────
    app.config["APPLE_PASS_TYPE_ID"] = os.environ.get("APPLE_PASS_TYPE_ID", "")
    app.config["APPLE_TEAM_ID"] = os.environ.get("APPLE_TEAM_ID", "")
    app.config["APPLE_CERT_PEM"] = os.environ.get("APPLE_CERT_PEM", "")
    app.config["APPLE_KEY_PEM"] = os.environ.get("APPLE_KEY_PEM", "")
    app.config["APPLE_WWDR_PEM"] = os.environ.get("APPLE_WWDR_PEM", "")
    project_dir = Path(__file__).resolve().parent.parent
    customization_dir = os.environ.get("APPLE_WALLET_CUSTOMIZATION_DIR")
    app.config["APPLE_WALLET_CUSTOMIZATION_DIR"] = (
        customization_dir or str(project_dir / "config" / "apple_wallet")
    )
    app.config["APPLE_WALLET_LEGACY_CUSTOMIZATION_DIR"] = (
        None if customization_dir else str(project_dir / "wallet_data" / "apple_customization")
    )

    # ── Samsung Wallet ─────────────────────────────────────────────────────────
    app.config["SAMSUNG_SERVICE_ID"] = os.environ.get("SAMSUNG_SERVICE_ID", "")
    app.config["SAMSUNG_API_KEY"] = os.environ.get("SAMSUNG_API_KEY", "")
    app.config["SAMSUNG_CARD_TYPE_ID"] = os.environ.get("SAMSUNG_CARD_TYPE_ID", "")

    # ── Extensions ─────────────────────────────────────────────────────────────
    db.init_app(app)
    login_manager.init_app(app)

    @app.before_request
    def limit_apple_appearance_upload():
        if request.endpoint == "admin.apple_appearance" and request.method == "POST":
            if request.content_length is None:
                abort(411)
            if request.content_length > 4 * 1024 * 1024:
                abort(413)

    csrf.init_app(app)

    login_manager.login_view = "auth.login"
    login_manager.login_message = "Please log in to access this page."
    login_manager.login_message_category = "warning"

    # ── Blueprints ─────────────────────────────────────────────────────────────
    from app.routes.auth import auth_bp
    from app.routes.admin import admin_bp
    from app.routes.customer import customer_bp
    from app.routes.wallet import wallet_bp
    from app.routes.apple_pass_service import apple_pass_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(admin_bp, url_prefix="/admin")
    app.register_blueprint(customer_bp, url_prefix="/customers")
    app.register_blueprint(wallet_bp, url_prefix="/wallet")
    csrf.exempt(apple_pass_bp)
    app.register_blueprint(apple_pass_bp, url_prefix="/apple-pass")

    return app
