from pathlib import Path

from flask import (
    Blueprint,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)
from flask_login import login_user, logout_user, login_required, current_user

from app.models import Admin

auth_bp = Blueprint("auth", __name__)


@auth_bp.get("/pwa-icon.png")
def pwa_icon():
    config_directory = Path(current_app.config["LOYALTY_CONFIG_PATH"]).resolve().parent
    return send_from_directory(config_directory, "icon.png", mimetype="image/png")


@auth_bp.route("/")
def index():
    if current_user.is_authenticated:
        return redirect(url_for("customer.scan"))
    return redirect(url_for("auth.login"))


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("customer.scan"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        remember = bool(request.form.get("remember"))

        admin = Admin.query.filter_by(username=username).first()
        if admin and admin.check_password(password):
            login_user(admin, remember=remember)
            next_page = request.args.get("next", "")
            # Guard against open-redirect
            if next_page and next_page.startswith("/") and not next_page.startswith("//"):
                return redirect(next_page)
            return redirect(url_for("customer.scan"))

        flash("Invalid username or password.", "danger")

    return render_template("login.html")


@auth_bp.route("/logout")
@login_required
def logout():
    logout_user()
    flash("You have been logged out.", "info")
    return redirect(url_for("auth.login"))
