import os
import ssl
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import httpx
from flask import current_app
from sqlalchemy.exc import SQLAlchemyError

from app import create_app
from app.extensions import db
from app.models import AppleDevice, ApplePassRegistration, ApplePushJob


class ApplePushError(Exception):
    pass


@contextmanager
def _pem_file(value: str):
    if os.path.isfile(value):
        yield value
    elif value.startswith("-----BEGIN "):
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8") as file:
            file.write(value)
            file.flush()
            yield file.name
    else:
        raise ValueError("Apple Wallet certificate or private key is not available.")


def _ssl_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    with (
        _pem_file(current_app.config["APPLE_CERT_PEM"]) as cert,
        _pem_file(current_app.config["APPLE_KEY_PEM"]) as key,
        _pem_file(current_app.config["APPLE_WWDR_PEM"]) as wwdr,
        tempfile.NamedTemporaryFile(mode="w", encoding="utf-8") as chain,
    ):
        with open(cert, encoding="utf-8") as cert_file:
            chain.write(cert_file.read().rstrip() + "\n")
        with open(wwdr, encoding="utf-8") as intermediate_file:
            chain.write(intermediate_file.read().rstrip() + "\n")
        chain.flush()
        context.load_cert_chain(chain.name, key)
    return context


class ApplePushSender:
    def __init__(self) -> None:
        self.client: httpx.Client | None = None

    def close(self) -> None:
        if self.client is not None:
            self.client.close()
            self.client = None

    def send(self, job: ApplePushJob) -> None:
        registrations = ApplePassRegistration.query.filter_by(customer_id=job.customer_id).all()
        if not registrations:
            return
        if self.client is None:
            self.client = httpx.Client(http2=True, verify=_ssl_context(), timeout=10, trust_env=False)
        failures = []
        for registration in registrations:
            device = registration.device
            token = device.push_token
            response = self.client.post(
                f"https://api.push.apple.com/3/device/{token}",
                content=b"{}",
                headers={
                    "apns-topic": job.apple_pass.pass_type_id,
                    "content-type": "application/json",
                },
            )
            if response.http_version != "HTTP/2":
                raise ApplePushError("APNs did not negotiate HTTP/2")
            if response.status_code == 200:
                continue
            if response.status_code == 410:
                try:
                    payload = response.json()
                except ValueError:
                    payload = {}
                timestamp = payload.get("timestamp") if isinstance(payload, dict) else None
                if (
                    not isinstance(timestamp, (int, float))
                    or isinstance(timestamp, bool)
                    or not 0 <= timestamp <= 253402300799999
                ):
                    failures.append("APNs returned an invalid token timestamp")
                    continue
                invalid_since = datetime.fromtimestamp(timestamp / 1000, tz=timezone.utc).replace(
                    tzinfo=None
                )
                db.session.refresh(device, with_for_update=True)
                if device.push_token == token and device.updated_at <= invalid_since:
                    db.session.delete(device)
                continue
            if response.status_code == 403:
                self.close()
                raise ApplePushError("APNs rejected the pass certificate")
            try:
                payload = response.json()
            except ValueError:
                payload = {}
            reason = payload.get("reason", "unknown") if isinstance(payload, dict) else "unknown"
            if not isinstance(reason, str) or not reason.isalnum():
                reason = "unknown"
            failures.append(f"APNs returned HTTP {response.status_code}: {reason}")
        if failures:
            raise ApplePushError(failures[0])


def process_next_job(sender: ApplePushSender) -> bool:
    job = (
        ApplePushJob.query.filter(ApplePushJob.next_attempt_at <= datetime.utcnow())
        .order_by(ApplePushJob.id)
        .with_for_update(skip_locked=True)
        .first()
    )
    if job is None:
        db.session.rollback()
        return False
    try:
        sender.send(job)
    except (ApplePushError, httpx.HTTPError, OSError, ValueError) as exc:
        if isinstance(exc, (httpx.HTTPError, OSError)):
            sender.close()
        job.attempts += 1
        job.next_attempt_at = datetime.utcnow() + timedelta(
            seconds=min(30 * (2 ** min(job.attempts - 1, 7)), 3600)
        )
        current_app.logger.error("Apple Wallet push failed; retry scheduled: %s", exc)
    else:
        db.session.delete(job)
    db.session.commit()
    return True


def main() -> None:
    app = create_app()
    sender = ApplePushSender()
    try:
        while True:
            with app.app_context():
                try:
                    processed = process_next_job(sender)
                except SQLAlchemyError:
                    db.session.rollback()
                    app.logger.exception("Apple Wallet push worker database error")
                    processed = False
            if not processed:
                time.sleep(5)
    finally:
        sender.close()


if __name__ == "__main__":
    main()
