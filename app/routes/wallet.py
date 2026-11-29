import hashlib
import io
import secrets
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from flask import Blueprint, jsonify, make_response, render_template, send_file, current_app, url_for
from flask_login import login_required

from app.extensions import db
from app.models import ApplePassLink, Customer, WalletCard
from app.loyalty import (
    load_config,
    get_config_tracks,
    get_track_points_value,
    get_all_track_status,
    get_combined_status_message,
    get_status_message,
)

if TYPE_CHECKING:
    from app.wallet.apple_wallet import AppleWalletTrack

wallet_bp = Blueprint("wallet", __name__)

APPLE_PASS_LINK_LIFETIME = timedelta(hours=24)


def _get_config():
    return load_config(current_app.config["LOYALTY_CONFIG_PATH"])


def _register_card(customer_id: str, wallet_type: str, *, commit: bool = True) -> None:
    if not WalletCard.query.filter_by(
        customer_id=customer_id, wallet_type=wallet_type
    ).first():
        db.session.add(WalletCard(customer_id=customer_id, wallet_type=wallet_type))
        if commit:
            db.session.commit()


@wallet_bp.route("/google/<customer_id>")
@login_required
def google_wallet(customer_id: str):
    customer = db.get_or_404(Customer, customer_id)
    config = _get_config()

    from app.wallet import get_google_wallet_service

    gw = get_google_wallet_service()
    if not gw:
        return jsonify(
            {
                "error": (
                    "Google Wallet is not configured. "
                    "Set GOOGLE_WALLET_ISSUER_ID and GOOGLE_SERVICE_ACCOUNT_FILE, "
                    "and ensure GOOGLE_WALLET_CLASS_SUFFIX is not empty "
                    "(default: loyalty_card)."
                )
            }
        ), 503

    try:
        tracks = get_config_tracks(config)
        primary_track = tracks[0]
        primary_pts = get_track_points_value(customer, primary_track["id"])
        primary_label = primary_track.get("action_unit", "point").capitalize()

        secondary_pts = None
        secondary_label = None
        if len(tracks) > 1:
            sec_track = tracks[1]
            secondary_pts = get_track_points_value(customer, sec_track["id"])
            secondary_label = sec_track.get("action_unit", "point").capitalize()

        status_message = get_combined_status_message(config, customer)
        gw.ensure_loyalty_class(
            program_name=config.get("program_name", "Loyalty Program"),
            issuer_name=config.get("organization_name", "LoyaltyMonitor"),
        )
        gw.create_or_update_loyalty_object(
            customer_id=customer.id,
            customer_name=customer.display_name,
            points=primary_pts,
            points_label=primary_label,
            secondary_points=secondary_pts,
            secondary_label=secondary_label,
            status_message=status_message,
        )
        save_link = gw.generate_save_link(customer_id=customer.id)
        _register_card(customer_id, "google")
        return jsonify({"save_link": save_link})
    except Exception as exc:
        current_app.logger.error("Google Wallet error for %s: %s", customer_id, exc)
        return jsonify({"error": str(exc)}), 500


def _create_apple_pass(customer):
    from app.wallet.apple_customization import effective_apple_config, load_customization

    config, uploaded_images = effective_apple_config(_get_config(), load_customization())
    colors = config.get("apple_wallet_colors", {})
    if not isinstance(colors, dict):
        raise ValueError("apple_wallet_colors must be an object.")
    image_config = config.get("apple_wallet_images", {})
    if not isinstance(image_config, dict) or image_config.keys() - {"icon", "logo", "strip"}:
        raise ValueError("apple_wallet_images must contain only icon, logo, or strip paths.")
    images: dict[str, Path | io.BytesIO] = {}
    for name, path in image_config.items():
        if not isinstance(path, str) or not path.strip():
            raise ValueError(f"apple_wallet_images.{name} must be a non-empty path.")
        images[name] = Path(current_app.config["LOYALTY_CONFIG_PATH"]).parent / path
    images.update(uploaded_images)

    from app.wallet import get_apple_wallet_service

    aw = get_apple_wallet_service()
    if not aw:
        return None

    from app.wallet.apple_updates import pass_update_parameters

    web_service_url, authentication_token = pass_update_parameters(customer)
    tracks: list[AppleWalletTrack] = []
    for track_id, status in get_all_track_status(config, customer).items():
        reward = status["reward"]
        remaining = max(0, status["points_required"] - status["points"]) if reward else None
        priority = status["track"].get("apple_wallet_priority", 0)
        if not isinstance(priority, int) or isinstance(priority, bool):
            raise ValueError(f"Apple Wallet priority for track {track_id} must be an integer.")
        message = status["message"]
        if reward is not None and remaining is not None and "apple_wallet_messages" in reward:
            messages = reward["apple_wallet_messages"]
            if (
                not isinstance(messages, dict)
                or set(messages) != {"singular", "plural", "complete"}
                or any(not isinstance(value, str) or not value.strip() for value in messages.values())
            ):
                raise ValueError(
                    f"apple_wallet_messages for track {track_id} must contain non-empty "
                    "singular, plural, and complete strings."
                )
            if remaining == 0:
                message = messages["complete"]
            else:
                unit = messages["singular"] if remaining == 1 else messages["plural"]
                prefix = "Encore" if remaining * 2 > status["points_required"] else "Plus que"
                message = f"{prefix} {remaining} {unit} !"
        tracks.append({
            "id": track_id,
            "name": status["track"].get("name", track_id),
            "points": status["points"],
            "status": status["message"],
            "objective": message,
            "remaining": remaining,
            "priority": priority,
        })

    first = (customer.first_name or "").strip()
    last = (customer.last_name or "").strip()
    def joined(*parts):
        return " ".join(part for part in parts if part)

    field_values = {
        "customer_first_name": first,
        "customer_last_name": last,
        "customer_first_last": joined(first, last),
        "customer_last_first": joined(last, first),
        "customer_first_last_initial": joined(first, f"{last[0]}." if last else ""),
        "customer_last_first_initial": joined(last, f"{first[0]}." if first else ""),
        "customer_initials": joined(f"{first[0]}." if first else "", f"{last[0]}." if last else ""),
        "customer_email": customer.email or "",
        "customer_phone": customer.phone_number or "",
        "customer_created_at": customer.created_at.strftime("%d/%m/%Y") if customer.created_at else "",
        "customer_points": str(customer.points) if customer.points is not None else "",
    }
    for track in tracks:
        track_id = track["id"]
        field_values[f"track_points:{track_id}"] = str(track["points"])
        field_values[f"track_objective:{track_id}"] = track["objective"]
        field_values[f"track_remaining:{track_id}"] = (
            str(track["remaining"]) if track["remaining"] is not None else ""
        )

    return aw.create_pass(
        customer_id=customer.id,
        customer_name=customer.display_name,
        tracks=tracks,
        program_name=config.get("program_name", "Loyalty Program"),
        organization_name=config.get("organization_name", "LoyaltyMonitor"),
        web_service_url=web_service_url,
        authentication_token=authentication_token,
        colors=colors,
        images=images,
        business_phone=config.get("business_phone", ""),
        business_website=config.get("business_website", ""),
        member_label=config.get("apple_wallet_member_label", "Member"),
        show_logo_text=config.get("apple_wallet_show_logo_text", True),
        fields=config["apple_wallet_fields"],
        field_values=field_values,
        back_order=config["apple_wallet_back_order"],
    )


def _apple_not_configured():
    return jsonify(
        {
            "error": (
                "Apple Wallet is not configured. "
                "Set APPLE_PASS_TYPE_ID, APPLE_TEAM_ID, certificate paths, and APP_BASE_URL."
            )
        }
    ), 503


@wallet_bp.route("/apple/<customer_id>")
@login_required
def apple_wallet(customer_id: str):
    customer = db.get_or_404(Customer, customer_id)
    try:
        pass_buf = _create_apple_pass(customer)
        if pass_buf is None:
            return _apple_not_configured()
        _register_card(customer.id, "apple")
        db.session.commit()
        return send_file(
            pass_buf,
            mimetype="application/vnd.apple.pkpass",
            as_attachment=True,
            download_name=f"loyalty_{customer_id[:8]}.pkpass",
        )
    except Exception as exc:
        db.session.rollback()
        current_app.logger.error("Apple Wallet error for %s: %s", customer_id, exc)
        return jsonify({"error": str(exc)}), 500


@wallet_bp.route("/apple/<customer_id>/link", methods=["POST"])
@login_required
def apple_wallet_link(customer_id: str):
    customer = db.get_or_404(Customer, customer_id)
    base_url = current_app.config["APP_BASE_URL"].strip().rstrip("/")
    try:
        parsed_url = urlsplit(base_url)
        valid_base_url = (
            parsed_url.scheme in ("http", "https")
            and bool(parsed_url.hostname)
            and parsed_url.username is None
            and parsed_url.password is None
            and not parsed_url.query
            and not parsed_url.fragment
            and (parsed_url.port is None or parsed_url.port > 0)
        )
    except ValueError:
        valid_base_url = False
    if not valid_base_url:
        current_app.logger.error("Invalid APP_BASE_URL for Apple Wallet links")
        return jsonify({"error": "APP_BASE_URL must be a valid public HTTP(S) URL."}), 503

    try:
        pass_buf = _create_apple_pass(customer)
        if pass_buf is None:
            return _apple_not_configured()

        token = secrets.token_urlsafe(32)
        now = datetime.utcnow()
        ApplePassLink.query.filter(ApplePassLink.expires_at <= now).delete(
            synchronize_session=False
        )
        db.session.add(
            ApplePassLink(
                token_hash=hashlib.sha256(token.encode("ascii")).hexdigest(),
                customer_id=customer.id,
                pass_data=pass_buf.getvalue(),
                expires_at=now + APPLE_PASS_LINK_LIFETIME,
            )
        )
        _register_card(customer.id, "apple", commit=False)
        db.session.commit()
        link = base_url + url_for("wallet.apple_pass_landing", token=token)
        response = jsonify({"save_link": link})
        response.cache_control.no_store = True
        return response
    except Exception as exc:
        db.session.rollback()
        current_app.logger.error("Apple Wallet link error for %s: %s", customer_id, exc)
        return jsonify({"error": str(exc)}), 500


def _find_apple_pass_link(token: str) -> ApplePassLink | None:
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    link = db.session.get(ApplePassLink, token_hash)
    if link is None or link.expires_at <= datetime.utcnow():
        return None
    return link


def _protect_apple_link_response(response):
    response.cache_control.no_store = True
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@wallet_bp.route("/apple/add/<token>")
def apple_pass_landing(token: str):
    link = _find_apple_pass_link(token)
    if link is None:
        response = make_response(render_template("apple_pass_landing.html", expired=True), 404)
    else:
        from app.wallet.apple_customization import effective_apple_config, load_customization

        config, _ = effective_apple_config(_get_config(), load_customization())
        response = make_response(render_template(
            "apple_pass_landing.html",
            expired=False,
            organization_name=config.get("organization_name") or "Votre commerçant",
            program_description=config.get("program_description")
            or "Retrouvez facilement votre carte de fidélité dans Apple Wallet.",
            download_url=current_app.config["APP_BASE_URL"].strip().rstrip("/")
            + url_for("wallet.download_apple_pass", token=token),
        ))
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'"
    )
    return _protect_apple_link_response(response)


@wallet_bp.route("/apple/pass/<token>")
def download_apple_pass(token: str):
    link = _find_apple_pass_link(token)
    if link is None:
        response = jsonify({"error": "This Apple Wallet link is invalid or has expired."})
        response.status_code = 404
    else:
        response = send_file(
            io.BytesIO(link.pass_data),
            mimetype="application/vnd.apple.pkpass",
            as_attachment=True,
            download_name=f"loyalty_{link.customer_id[:8]}.pkpass",
        )
    return _protect_apple_link_response(response)


@wallet_bp.route("/samsung/<customer_id>")
@login_required
def samsung_wallet(customer_id: str):
    customer = db.get_or_404(Customer, customer_id)
    config = _get_config()

    from app.wallet import get_samsung_wallet_service

    sw = get_samsung_wallet_service()
    if not sw:
        return jsonify(
            {
                "error": (
                    "Samsung Wallet is not configured. "
                    "Set SAMSUNG_SERVICE_ID, SAMSUNG_API_KEY, and SAMSUNG_CARD_TYPE_ID."
                )
            }
        ), 503

    try:
        result = sw.create_or_update_card(
            customer_id=customer.id,
            customer_name=customer.display_name,
            points=customer.points,
            status_message=get_status_message(config, customer.points),
            program_name=config.get("program_name", "Loyalty Program"),
        )
        _register_card(customer_id, "samsung")
        return jsonify(result)
    except Exception as exc:
        current_app.logger.error("Samsung Wallet error for %s: %s", customer_id, exc)
        return jsonify({"error": str(exc)}), 500
