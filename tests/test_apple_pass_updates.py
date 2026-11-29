import io
import json
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch

import httpx
from flask_wtf.csrf import generate_csrf
from PIL import Image

from app import create_app, migrate_database
from app.extensions import db
from app.models import (
    Admin,
    AppleDevice,
    ApplePass,
    ApplePassRegistration,
    ApplePushJob,
    Customer,
    WalletCard,
)
from app.routes.wallet import _create_apple_pass
from app.wallet.apple_push_worker import ApplePushSender, process_next_job


class ApplePassUpdateTests(unittest.TestCase):
    def setUp(self):
        with patch.dict("os.environ", {"DATABASE_URL": "sqlite://", "SECRET_KEY": "test-key"}):
            self.app = create_app()
        self.app.config.update(
            TESTING=True,
            APP_BASE_URL="https://wallet.example",
            APPLE_PASS_TYPE_ID="pass.example.loyalty",
            APPLE_TEAM_ID="TEAM",
            APPLE_CERT_PEM="certificate",
            APPLE_KEY_PEM="key",
            APPLE_WWDR_PEM="wwdr",
        )
        self.app.add_url_rule("/test-csrf", "test_csrf", generate_csrf)
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        migrate_database()
        db.session.add_all([
            Admin(username="operator", password_hash="unused"),
            Customer(id="customer-1", first_name="Customer", points=8,
                     track_points={"medium": 5, "large": 3}),
        ])
        db.session.commit()
        self.sign_patch = patch("app.wallet.apple_wallet.AppleWalletService._sign", return_value=b"signature")
        self.sign_patch.start()
        self.addCleanup(self.sign_patch.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        config_path = Path(directory.name) / "loyalty.json"
        config_path.write_text(json.dumps({
            "tracks": [
                {"id": "medium", "name": "Petites"},
                {"id": "large", "name": "Grandes", "apple_wallet_priority": 1},
            ],
            "actions": [{"id": "large_pizza", "track_id": "large", "name": "Large", "points": 1}],
            "rewards": [
                {"id": "small", "name": "Small reward", "track_id": "medium", "points_required": 10,
                 "status_template": "Encore {remaining} petite(s) pizza(s) !",
                 "apple_wallet_messages": {
                     "singular": "petite pizza", "plural": "petites pizzas",
                     "complete": "Prochaine petite pizza offerte !",
                 }},
                {"id": "large", "name": "Large reward", "track_id": "large", "points_required": 10,
                 "status_template": "Encore {remaining} grande(s) pizza(s) !",
                 "apple_wallet_messages": {
                     "singular": "grande pizza", "plural": "grandes pizzas",
                     "complete": "Prochaine grande pizza offerte !",
                 }},
            ],
        }), encoding="utf-8")
        self.app.config["LOYALTY_CONFIG_PATH"] = str(config_path)
        icon_path = Path(directory.name) / "icon.png"
        Image.new("RGBA", (100, 100), "red").save(icon_path)
        icon_patch = patch("app.wallet.apple_wallet.ICON_PATH", icon_path)
        icon_patch.start()
        self.addCleanup(icon_patch.stop)
        self.customer = db.session.get(Customer, "customer-1")
        self.initial_pass = _create_apple_pass(self.customer)
        db.session.commit()
        self.apple_pass = db.session.get(ApplePass, self.customer.id)
        self.token = self.apple_pass.auth_token
        self.headers = {"Authorization": f"ApplePass {self.token}"}
        self.visitor = self.app.test_client()
        self.registration_path = (
            "/apple-pass/v1/devices/device-a/registrations/pass.example.loyalty/customer-1"
        )
        self.list_path = "/apple-pass/v1/devices/device-a/registrations/pass.example.loyalty"
        self.pass_path = "/apple-pass/v1/passes/pass.example.loyalty/customer-1"

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.context.pop()

    def register(self):
        return self.visitor.post(
            self.registration_path, headers=self.headers, json={"pushToken": "abcdef123456"}
        )

    def test_registration_authorization_and_update_protocol(self):
        with zipfile.ZipFile(self.initial_pass) as archive:
            data = json.loads(archive.read("pass.json"))
        self.assertEqual(data["authenticationToken"], self.token)
        self.assertEqual(data["webServiceURL"], "https://wallet.example/apple-pass")
        self.assertEqual(self.visitor.post(self.registration_path, json={"pushToken": "abc"}).status_code, 401)
        self.assertEqual(self.visitor.get(self.pass_path).status_code, 401)
        self.assertEqual(self.register().status_code, 201)
        self.assertEqual(self.register().status_code, 200)
        self.assertEqual(ApplePassRegistration.query.count(), 1)
        self.assertEqual(ApplePushJob.query.count(), 1)
        listing = self.visitor.get(self.list_path).get_json()
        self.assertEqual(listing["serialNumbers"], ["customer-1"])
        self.assertEqual(
            self.visitor.get(self.list_path, query_string={"passesUpdatedSince": listing["lastUpdated"]}).status_code,
            204,
        )
        self.assertEqual(
            self.visitor.get(self.list_path, query_string={"passesUpdatedSince": "bad"}).status_code, 400
        )
        updated = self.visitor.get(self.pass_path, headers=self.headers)
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.mimetype, "application/vnd.apple.pkpass")
        with zipfile.ZipFile(io.BytesIO(updated.data)) as archive:
            self.assertEqual(json.loads(archive.read("pass.json"))["authenticationToken"], self.token)
        self.assertEqual(self.visitor.delete(self.registration_path, headers=self.headers).status_code, 200)
        self.assertEqual(self.visitor.get(self.list_path).status_code, 204)
        self.assertEqual(AppleDevice.query.count(), 0)

    def test_pass_credentials_are_stable_across_reissuance_and_conditionals(self):
        second_pass = _create_apple_pass(self.customer)
        db.session.commit()
        with zipfile.ZipFile(second_pass) as archive:
            data = json.loads(archive.read("pass.json"))
        self.assertEqual(data["authenticationToken"], self.token)
        self.assertEqual(data["serialNumber"], self.customer.id)
        self.apple_pass.updated_at = datetime(2026, 1, 1, 12, 0, 0, 500000)
        db.session.commit()
        same_second = format_datetime(datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc), usegmt=True)
        response = self.visitor.get(
            self.pass_path, headers={**self.headers, "If-Modified-Since": same_second}
        )
        self.assertEqual(response.status_code, 200)
        later = format_datetime(datetime(2026, 1, 1, 12, 0, 1, tzinfo=timezone.utc), usegmt=True)
        response = self.visitor.get(
            self.pass_path, headers={**self.headers, "If-Modified-Since": later}
        )
        self.assertEqual(response.status_code, 304)

    def test_updated_pass_includes_configured_business_contacts(self):
        config_path = Path(self.app.config["LOYALTY_CONFIG_PATH"])
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config.update({
            "business_phone": "+33 1 23 45 67 89",
            "business_website": "https://example.com/menu",
        })
        config_path.write_text(json.dumps(config), encoding="utf-8")
        response = self.visitor.get(self.pass_path, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            data = json.loads(archive.read("pass.json"))
        fields = {field["key"]: field["value"] for field in data["storeCard"]["backFields"]}
        self.assertEqual(fields["business_phone"], "+33 1 23 45 67 89")
        self.assertEqual(fields["business_website"], "https://example.com/menu")

    def test_device_lists_only_its_registered_passes(self):
        self.assertEqual(self.register().status_code, 201)
        another = Customer(id="customer-2", points=0, track_points={})
        db.session.add(another)
        db.session.commit()
        _create_apple_pass(another)
        db.session.commit()
        second_token = db.session.get(ApplePass, "customer-2").auth_token
        response = self.visitor.post(
            "/apple-pass/v1/devices/device-b/registrations/pass.example.loyalty/customer-2",
            headers={"Authorization": f"ApplePass {second_token}"},
            json={"pushToken": "123456abcdef"},
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.visitor.get(self.list_path).get_json()["serialNumbers"], ["customer-1"])
        self.assertEqual(
            self.visitor.get("/apple-pass/v1/devices/device-b/registrations/pass.example.loyalty")
            .get_json()["serialNumbers"],
            ["customer-2"],
        )

    def test_points_change_is_visible_and_enqueues_notification(self):
        self.assertEqual(self.register().status_code, 201)
        old_tag = self.visitor.get(self.list_path).get_json()["lastUpdated"]
        staff = self.app.test_client()
        with staff.session_transaction() as session:
            session["_user_id"] = "1"
            session["_fresh"] = True
        csrf = staff.get("/test-csrf").get_data(as_text=True)
        response = staff.post(
            "/customers/customer-1/add-points",
            json={"action_id": "large_pizza", "delta": 1},
            headers={"X-CSRFToken": csrf},
        )
        self.assertEqual(response.status_code, 200)
        listing = self.visitor.get(self.list_path, query_string={"passesUpdatedSince": old_tag})
        self.assertEqual(listing.status_code, 200)
        self.assertGreater(int(listing.get_json()["lastUpdated"]), int(old_tag))
        updated = self.visitor.get(self.pass_path, headers=self.headers)
        with zipfile.ZipFile(io.BytesIO(updated.data)) as archive:
            card = json.loads(archive.read("pass.json"))["storeCard"]
        self.assertEqual(card["primaryFields"][0]["value"], "Plus que 5 petites pizzas !")
        self.assertEqual(card["secondaryFields"][0]["value"], "Encore 6 grandes pizzas !")
        response = staff.post(
            "/customers/customer-1/add-points",
            json={"action_id": "large_pizza", "delta": 1},
            headers={"X-CSRFToken": csrf},
        )
        self.assertEqual(response.status_code, 200)
        updated = self.visitor.get(self.pass_path, headers=self.headers)
        with zipfile.ZipFile(io.BytesIO(updated.data)) as archive:
            card = json.loads(archive.read("pass.json"))["storeCard"]
        self.assertEqual(card["primaryFields"][0]["value"], "Plus que 5 grandes pizzas !")
        self.assertEqual(card["secondaryFields"][0]["value"], "Plus que 5 petites pizzas !")
        self.assertGreaterEqual(ApplePushJob.query.count(), 2)

    def test_batch_and_redemption_enqueue_updates(self):
        self.assertEqual(self.register().status_code, 201)
        staff = self.app.test_client()
        with staff.session_transaction() as session:
            session["_user_id"] = "1"
            session["_fresh"] = True
        csrf = staff.get("/test-csrf").get_data(as_text=True)
        headers = {"X-CSRFToken": csrf}
        response = staff.post(
            "/customers/customer-1/scan-credit",
            json={"actions": {"large_pizza": 2}},
            headers=headers,
        )
        self.assertEqual(response.status_code, 200)
        self.customer.track_points = {"medium": 10, "large": 5}
        self.customer.points = 15
        db.session.commit()
        response = staff.post(
            "/customers/customer-1/cashout", json={"reward_id": "small"}, headers=headers
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ApplePushJob.query.count(), 3)
        self.assertEqual(db.session.get(Customer, "customer-1").track_points, {"medium": 0, "large": 5})

    def test_customer_contact_edits_enqueue_apple_updates(self):
        self.assertEqual(self.register().status_code, 201)
        appearance = Path(self.app.config["LOYALTY_CONFIG_PATH"]).parent / "appearance"
        appearance.mkdir()
        (appearance / "appearance.json").write_text(json.dumps({"fields": {"primary": {
            "label": {"source": "default", "text": ""},
            "value": {"source": "customer_email", "text": ""},
        }}}), encoding="utf-8")
        self.app.config["APPLE_WALLET_CUSTOMIZATION_DIR"] = str(appearance)
        staff = self.app.test_client()
        with staff.session_transaction() as session:
            session["_user_id"] = "1"
            session["_fresh"] = True
        csrf = staff.get("/test-csrf").get_data(as_text=True)
        original_tag = self.apple_pass.update_tag
        response = staff.post(
            "/customers/customer-1/edit",
            data={"first_name": "Customer", "last_name": "", "email": "new@example.com",
                  "phone_number": "", "csrf_token": csrf},
        )
        self.assertEqual(response.status_code, 302)
        self.assertGreater(self.apple_pass.update_tag, original_tag)
        self.assertEqual(db.session.get(Customer, "customer-1").email, "new@example.com")
        self.assertEqual(ApplePushJob.query.count(), 2)
        updated = self.visitor.get(self.pass_path, headers=self.headers)
        with zipfile.ZipFile(io.BytesIO(updated.data)) as archive:
            card = json.loads(archive.read("pass.json"))["storeCard"]
        self.assertEqual(card["primaryFields"][0]["value"], "new@example.com")

    def test_google_only_customer_can_still_add_points(self):
        db.session.delete(self.apple_pass)
        db.session.add(WalletCard(customer_id="customer-1", wallet_type="google"))
        db.session.commit()
        staff = self.app.test_client()
        with staff.session_transaction() as session:
            session["_user_id"] = "1"
            session["_fresh"] = True
        csrf = staff.get("/test-csrf").get_data(as_text=True)
        response = staff.post(
            "/customers/customer-1/add-points",
            json={"action_id": "large_pizza", "delta": 1},
            headers={"X-CSRFToken": csrf},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ApplePushJob.query.count(), 0)
        self.assertEqual(db.session.get(Customer, "customer-1").track_points["large"], 4)

    def test_customer_deletion_preserves_other_device_registrations(self):
        self.assertEqual(self.register().status_code, 201)
        other = Customer(id="customer-2", points=0, track_points={})
        db.session.add(other)
        db.session.commit()
        _create_apple_pass(other)
        db.session.commit()
        token = db.session.get(ApplePass, "customer-2").auth_token
        response = self.visitor.post(
            "/apple-pass/v1/devices/device-a/registrations/pass.example.loyalty/customer-2",
            headers={"Authorization": f"ApplePass {token}"},
            json={"pushToken": "abcdef123456"},
        )
        self.assertEqual(response.status_code, 201)
        staff = self.app.test_client()
        with staff.session_transaction() as session:
            session["_user_id"] = "1"
            session["_fresh"] = True
        csrf = staff.get("/test-csrf").get_data(as_text=True)
        self.assertEqual(
            staff.post("/customers/customer-1/delete", headers={"X-CSRFToken": csrf}).status_code,
            302,
        )
        self.assertIsNotNone(db.session.get(AppleDevice, "device-a"))
        self.assertIsNotNone(db.session.get(ApplePassRegistration, ("device-a", "customer-2")))
        self.assertEqual(
            staff.post("/customers/customer-2/delete", headers={"X-CSRFToken": csrf}).status_code,
            302,
        )
        self.assertIsNone(db.session.get(AppleDevice, "device-a"))

    def test_push_is_sent_over_http2_and_failed_delivery_is_retried(self):
        self.assertEqual(self.register().status_code, 201)
        requests = []

        def responder(request):
            requests.append(request)
            return httpx.Response(503, json={"reason": "ServiceUnavailable"},
                                  extensions={"http_version": b"HTTP/2"})

        transport = httpx.MockTransport(responder)
        client_class = httpx.Client
        sender = ApplePushSender()
        self.addCleanup(sender.close)
        with patch("app.wallet.apple_push_worker._ssl_context"), patch(
            "app.wallet.apple_push_worker.httpx.Client",
            side_effect=lambda **kwargs: client_class(transport=transport),
        ):
            self.assertTrue(process_next_job(sender))
        job = ApplePushJob.query.one()
        self.assertEqual(job.attempts, 1)
        self.assertGreater(job.next_attempt_at, datetime.utcnow())
        self.assertEqual(requests[0].url.host, "api.push.apple.com")
        self.assertEqual(requests[0].headers["apns-topic"], "pass.example.loyalty")
        self.assertEqual(requests[0].content, b"{}")
        job.next_attempt_at = datetime.utcnow() - timedelta(seconds=1)
        db.session.commit()

        def successful(request):
            return httpx.Response(200, extensions={"http_version": b"HTTP/2"})

        transport.handler = successful
        self.assertTrue(process_next_job(sender))
        self.assertEqual(ApplePushJob.query.count(), 0)

    def test_invalid_device_token_is_removed_only_if_not_reregistered_since(self):
        self.assertEqual(self.register().status_code, 201)
        sender = ApplePushSender()
        self.addCleanup(sender.close)
        device = db.session.get(AppleDevice, "device-a")
        invalid_at = device.updated_at - timedelta(seconds=1)

        def responder(request):
            return httpx.Response(
                410, json={"timestamp": int(invalid_at.replace(tzinfo=timezone.utc).timestamp() * 1000)},
                extensions={"http_version": b"HTTP/2"},
            )

        transport = httpx.MockTransport(responder)
        client_class = httpx.Client
        with patch("app.wallet.apple_push_worker._ssl_context"), patch(
            "app.wallet.apple_push_worker.httpx.Client",
            side_effect=lambda **kwargs: client_class(transport=transport),
        ):
            self.assertTrue(process_next_job(sender))
        self.assertIsNotNone(db.session.get(AppleDevice, "device-a"))
        self.assertEqual(ApplePassRegistration.query.count(), 1)

        db.session.add(ApplePushJob(customer_id="customer-1"))
        db.session.commit()
        invalid_at = datetime.utcnow() + timedelta(seconds=1)
        self.assertTrue(process_next_job(sender))
        self.assertIsNone(db.session.get(AppleDevice, "device-a"))
        self.assertEqual(ApplePassRegistration.query.count(), 0)

    def test_one_failed_device_does_not_block_another_device(self):
        self.assertEqual(self.register().status_code, 201)
        response = self.visitor.post(
            "/apple-pass/v1/devices/device-b/registrations/pass.example.loyalty/customer-1",
            headers=self.headers,
            json={"pushToken": "9876543210"},
        )
        self.assertEqual(response.status_code, 201)
        sent = []

        def responder(request):
            sent.append(request.url.path)
            if request.url.path.endswith("abcdef123456"):
                return httpx.Response(400, json={"reason": "BadDeviceToken"},
                                      extensions={"http_version": b"HTTP/2"})
            return httpx.Response(200, extensions={"http_version": b"HTTP/2"})

        transport = httpx.MockTransport(responder)
        client_class = httpx.Client
        sender = ApplePushSender()
        self.addCleanup(sender.close)
        with patch("app.wallet.apple_push_worker._ssl_context"), patch(
            "app.wallet.apple_push_worker.httpx.Client",
            side_effect=lambda **kwargs: client_class(transport=transport),
        ):
            self.assertTrue(process_next_job(sender))
        self.assertEqual(len(sent), 2)
        self.assertEqual(ApplePassRegistration.query.count(), 2)
        self.assertEqual(ApplePushJob.query.filter_by(attempts=1).count(), 1)


if __name__ == "__main__":
    unittest.main()
