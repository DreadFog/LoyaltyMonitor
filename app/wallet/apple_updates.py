import secrets
from datetime import datetime
from urllib.parse import urlsplit

from flask import current_app
from sqlalchemy import update

from app.extensions import db
from app.models import ApplePass, ApplePushJob, AppleUpdateClock, Customer


def pass_update_parameters(customer: Customer) -> tuple[str, str]:
    base_url = current_app.config["APP_BASE_URL"].strip().rstrip("/")
    try:
        parsed = urlsplit(base_url)
        valid_url = (
            parsed.scheme == "https"
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and not parsed.query
            and not parsed.fragment
            and (parsed.port is None or parsed.port > 0)
        )
    except ValueError:
        valid_url = False
    if not valid_url:
        raise ValueError("APP_BASE_URL must be a public HTTPS URL for Apple Wallet updates.")

    pass_type_id = current_app.config["APPLE_PASS_TYPE_ID"]
    apple_pass = db.session.get(ApplePass, customer.id)
    if apple_pass is None:
        apple_pass = ApplePass(
            customer_id=customer.id,
            pass_type_id=pass_type_id,
            auth_token=secrets.token_urlsafe(32),
            update_tag=0,
            updated_at=datetime.utcnow(),
        )
        db.session.add(apple_pass)
        db.session.flush()
    elif apple_pass.pass_type_id != pass_type_id:
        raise ValueError("The configured Apple pass type does not match the existing pass.")
    return f"{base_url}/apple-pass", apple_pass.auth_token


def mark_pass_updated(apple_pass: ApplePass) -> None:
    tag = db.session.execute(
        update(AppleUpdateClock)
        .where(AppleUpdateClock.id == 1)
        .values(value=AppleUpdateClock.value + 1)
        .returning(AppleUpdateClock.value)
    ).scalar_one()
    apple_pass.update_tag = tag
    apple_pass.updated_at = datetime.utcnow()
    if apple_pass.registrations:
        db.session.add(ApplePushJob(customer_id=apple_pass.customer_id))


def mark_customer_pass_updated(customer_id: str) -> None:
    apple_pass = db.session.get(ApplePass, customer_id)
    if apple_pass is not None:
        mark_pass_updated(apple_pass)
