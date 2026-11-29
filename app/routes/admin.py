from pathlib import Path

from flask import (
    Blueprint, abort, render_template, redirect, url_for, request, flash, jsonify,
    current_app, send_file,
)
from flask_login import login_required, current_user

from app.extensions import db
from app.loyalty import load_config
from app.models import Admin
from app.permissions import admin_required
from app.wallet.apple_customization import (
    IMAGE_KINDS, color_values, effective_apple_config, load_customization,
    revision, save_customization,
)
from app.wallet.apple_fields import NAME_SOURCES, field_slots, field_sources
from app.wallet.apple_wallet import validate_show_logo_text

admin_bp = Blueprint("admin", __name__)


@admin_bp.route("/apple-appearance", methods=["GET", "POST"])
@login_required
@admin_required
def apple_appearance():
    if request.method == "POST":
        try:
            config = load_config(current_app.config["LOYALTY_CONFIG_PATH"])
            save_customization(config, request.form, request.files)
        except ValueError as exc:
            flash(str(exc), "danger")
        except OSError:
            current_app.logger.exception("Could not save Apple Wallet appearance")
            flash("Impossible d’enregistrer la personnalisation Apple.", "danger")
        else:
            flash("Personnalisation Apple enregistrée.", "success")
        return redirect(url_for("admin.apple_appearance"))

    config = load_config(current_app.config["LOYALTY_CONFIG_PATH"])
    customization = load_customization()
    effective, _ = effective_apple_config(config, customization)
    colors = color_values(effective)
    return render_template(
        "admin_apple_appearance.html",
        config=effective,
        colors=colors,
        show_logo_text=validate_show_logo_text(effective.get("apple_wallet_show_logo_text", True)),
        revision=revision(config, customization),
        customized_images=customization.get("images", {}),
        removed_images=[
            kind for kind, value in customization.get("images", {}).items() if value is None
        ],
        field_slots=field_slots(effective),
        field_sources=field_sources(effective),
        field_slot_titles=dict(field_slots(effective)),
        name_sources=NAME_SOURCES,
        name_source_ids={source for source, _ in NAME_SOURCES},
    )


@admin_bp.get("/apple-appearance/image/<kind>")
@login_required
@admin_required
def apple_appearance_image(kind: str):
    if kind not in IMAGE_KINDS:
        abort(404)
    config = load_config(current_app.config["LOYALTY_CONFIG_PATH"])
    effective, uploads = effective_apple_config(config, load_customization())
    source = request.args.get("source")
    if source == "builtin":
        if kind != "icon":
            abort(404)
        from app.wallet.apple_wallet import ICON_PATH
        image = ICON_PATH
    elif kind in uploads and source != "config":
        image = uploads[kind]
    else:
        image_config = config if source == "config" else effective
        configured_path = image_config.get("apple_wallet_images", {}).get(kind)
        if configured_path:
            image = Path(current_app.config["LOYALTY_CONFIG_PATH"]).resolve().parent / configured_path
        elif kind == "icon":
            from app.wallet.apple_wallet import ICON_PATH
            image = ICON_PATH
        else:
            abort(404)
    response = send_file(image, mimetype="image/png", conditional=False)
    response.cache_control.no_store = True
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@admin_bp.route("/settings")
@login_required
@admin_required
def settings():
    config = None
    try:
        config = load_config(current_app.config["LOYALTY_CONFIG_PATH"])
    except Exception as exc:
        flash(f"Could not load loyalty configuration: {exc}", "warning")
    staff_members = Admin.query.order_by(Admin.role, Admin.username).all()
    return render_template(
        "admin_settings.html", config=config, staff_members=staff_members
    )


@admin_bp.route("/operators", methods=["POST"])
@login_required
@admin_required
def create_operator():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    role = request.form.get("role", "operator")

    if not username:
        flash("Username is required.", "danger")
    elif len(password) < 8:
        flash("Password must be at least 8 characters.", "danger")
    elif role not in {"admin", "operator"}:
        flash("Invalid role.", "danger")
    elif Admin.query.filter_by(username=username).first():
        flash("That username is already in use.", "danger")
    else:
        operator = Admin(username=username, role=role)
        operator.set_password(password)
        db.session.add(operator)
        db.session.commit()
        flash(f"{role.capitalize()} '{username}' created.", "success")

    return redirect(url_for("admin.settings"))


@admin_bp.route("/toggle-display", methods=["POST"])
@login_required
def toggle_display():
    current_user.display_mode = (
        "mobile" if current_user.display_mode == "desktop" else "desktop"
    )
    db.session.commit()
    return jsonify({"display_mode": current_user.display_mode, "success": True})


@admin_bp.route("/change-password", methods=["POST"])
@login_required
def change_password():
    current_password = request.form.get("current_password", "")
    new_password = request.form.get("new_password", "")
    confirm_password = request.form.get("confirm_password", "")

    if not current_user.check_password(current_password):
        flash("Current password is incorrect.", "danger")
        return redirect(url_for("admin.settings"))

    if len(new_password) < 8:
        flash("New password must be at least 8 characters.", "danger")
        return redirect(url_for("admin.settings"))

    if new_password != confirm_password:
        flash("Passwords do not match.", "danger")
        return redirect(url_for("admin.settings"))

    current_user.set_password(new_password)
    db.session.commit()
    flash("Password changed successfully.", "success")
    return redirect(url_for("admin.settings"))
