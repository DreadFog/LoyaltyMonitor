import hmac
import re
from datetime import datetime, timezone

from flask import Blueprint, current_app, jsonify, request, send_file
from sqlalchemy import select

from app.extensions import db
from app.models import AppleDevice, ApplePass, ApplePassRegistration, AppleUpdateClock
from app.wallet.apple_updates import mark_pass_updated


apple_pass_bp = Blueprint("apple_pass_service", __name__)


def _authorized_pass(pass_type_id: str, serial_number: str) -> ApplePass | None:
    apple_pass = db.session.get(ApplePass, serial_number)
    authorization = request.headers.get("Authorization", "")
    prefix = "ApplePass "
    if (
        apple_pass is None
        or apple_pass.pass_type_id != pass_type_id
        or not authorization.startswith(prefix)
        or not hmac.compare_digest(
            authorization[len(prefix):].encode("utf-8"), apple_pass.auth_token.encode("utf-8")
        )
    ):
        return None
    return apple_pass


@apple_pass_bp.route(
    "/v1/devices/<device_id>/registrations/<pass_type_id>/<serial_number>",
    methods=["POST", "DELETE"],
)
def registration(device_id: str, pass_type_id: str, serial_number: str):
    apple_pass = _authorized_pass(pass_type_id, serial_number)
    if apple_pass is None:
        return "", 401
    if len(device_id) > 255:
        return "", 400

    db.session.execute(
        select(AppleUpdateClock).where(AppleUpdateClock.id == 1).with_for_update()
    ).scalar_one()
    registration = db.session.get(ApplePassRegistration, (device_id, serial_number))
    if request.method == "DELETE":
        if registration is not None:
            device = registration.device
            db.session.delete(registration)
            db.session.flush()
            if not ApplePassRegistration.query.filter_by(device_id=device_id).first():
                db.session.delete(device)
            db.session.commit()
        return "", 200

    payload = request.get_json(silent=True)
    push_token = payload.get("pushToken") if isinstance(payload, dict) else None
    if not isinstance(push_token, str) or not re.fullmatch(r"[0-9a-fA-F]{1,512}", push_token):
        return "", 400

    device = db.session.get(AppleDevice, device_id)
    token_changed = device is None or device.push_token != push_token
    if device is None:
        device = AppleDevice(library_id=device_id, push_token=push_token)
        db.session.add(device)
    else:
        device.push_token = push_token
    is_new = registration is None
    if is_new:
        db.session.add(ApplePassRegistration(device_id=device_id, customer_id=serial_number))
    if is_new or token_changed:
        device.updated_at = datetime.utcnow()
        db.session.flush()
        mark_pass_updated(apple_pass)
        db.session.commit()
    return "", 201 if is_new else 200


@apple_pass_bp.get("/v1/devices/<device_id>/registrations/<pass_type_id>")
def updated_passes(device_id: str, pass_type_id: str):
    since = request.args.get("passesUpdatedSince")
    if since is not None and (not since.isascii() or not since.isdigit() or len(since) > 18):
        return "", 400
    passes = (
        ApplePass.query.join(ApplePassRegistration)
        .filter(
            ApplePassRegistration.device_id == device_id,
            ApplePass.pass_type_id == pass_type_id,
        )
    )
    if since is not None:
        passes = passes.filter(ApplePass.update_tag > int(since))
    matching = passes.all()
    if not matching:
        return "", 204
    return jsonify({
        "serialNumbers": [apple_pass.customer_id for apple_pass in matching],
        "lastUpdated": str(max(apple_pass.update_tag for apple_pass in matching)),
    })


@apple_pass_bp.get("/v1/passes/<pass_type_id>/<serial_number>")
def updated_pass(pass_type_id: str, serial_number: str):
    apple_pass = _authorized_pass(pass_type_id, serial_number)
    if apple_pass is None:
        return "", 401
    if request.if_modified_since is not None:
        modified_since = request.if_modified_since.astimezone(timezone.utc).replace(tzinfo=None)
        if apple_pass.updated_at <= modified_since:
            return "", 304

    from app.routes.wallet import _create_apple_pass

    pass_buf = _create_apple_pass(apple_pass.customer)
    if pass_buf is None:
        current_app.logger.error("Apple Wallet update requested but signing is not configured")
        return "", 503
    response = send_file(
        pass_buf,
        mimetype="application/vnd.apple.pkpass",
        last_modified=apple_pass.updated_at.replace(tzinfo=timezone.utc),
        conditional=False,
    )
    response.cache_control.no_cache = True
    return response


@apple_pass_bp.post("/v1/log")
def log_message():
    payload = request.get_json(silent=True)
    logs = payload.get("logs") if isinstance(payload, dict) else None
    if not isinstance(logs, list) or len(logs) > 100 or not all(
        isinstance(entry, str) and len(entry) <= 1000 for entry in logs
    ):
        return "", 400
    current_app.logger.warning("Received %d Apple Wallet diagnostic messages", len(logs))
    return "", 200
