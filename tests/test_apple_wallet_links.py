import hashlib
import io
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from urllib.parse import urlsplit

from flask_wtf.csrf import generate_csrf

from app import create_app
from app.extensions import db
from app.models import Admin, ApplePassLink, Customer, WalletCard


class AppleWalletLinkTests(unittest.TestCase):
    def setUp(self):
        with patch.dict("os.environ", {"DATABASE_URL": "sqlite://", "SECRET_KEY": "test-key"}):
            self.app = create_app()
        self.app.config.update(
            TESTING=True,
            WTF_CSRF_ENABLED=False,
            APP_BASE_URL="https://wallet.example",
        )
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        db.session.add_all(
            [Admin(username="operator", password_hash="unused"), Customer(id="customer-1")]
        )
        db.session.commit()
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session["_user_id"] = "1"
            session["_fresh"] = True
        self.pass_patch = patch(
            "app.routes.wallet._create_apple_pass",
            side_effect=lambda customer: io.BytesIO(b"signed-pass"),
        )
        self.pass_patch.start()
        self.addCleanup(self.pass_patch.stop)
        config_patch = patch(
            "app.routes.wallet._get_config",
            return_value={
                "organization_name": "Example Commerce",
                "program_description": "Une récompense après dix achats.",
            },
        )
        config_patch.start()
        self.addCleanup(config_patch.stop)

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.context.pop()

    def create_link(self):
        return self.client.post("/wallet/apple/customer-1/link")

    def test_link_is_random_and_downloadable_without_login_until_expiration(self):
        now = datetime(2026, 1, 1, 12, 0)
        with patch("app.routes.wallet.datetime") as clock:
            clock.utcnow.return_value = now
            first = self.create_link()
            second = self.create_link()
            self.assertEqual(first.status_code, 200)
            self.assertIn("no-store", first.headers["Cache-Control"])
            link = first.get_json()["save_link"]
            self.assertTrue(link.startswith("https://wallet.example/wallet/apple/add/"))
            self.assertNotEqual(link, second.get_json()["save_link"])
            path = urlsplit(link).path
            token = path.rsplit("/", 1)[-1]
            row = db.session.get(ApplePassLink, hashlib.sha256(token.encode()).hexdigest())
            self.assertIsNotNone(row)
            self.assertEqual(row.expires_at, now + timedelta(hours=24))
            self.assertNotIn(token, row.token_hash)

            visitor = self.app.test_client()
            clock.utcnow.return_value = now + timedelta(hours=24, microseconds=-1)
            response = visitor.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, "text/html")
            self.assertIn('lang="fr"', response.get_data(as_text=True))
            self.assertIn("Example Commerce", response.get_data(as_text=True))
            self.assertIn("Une récompense après dix achats.", response.get_data(as_text=True))
            self.assertIn("Ajouter à Apple Wallet", response.get_data(as_text=True))
            download_path = f"/wallet/apple/pass/{token}"
            self.assertIn(
                f'href="https://wallet.example{download_path}"', response.get_data(as_text=True)
            )
            self.assertIn("no-store", response.headers["Cache-Control"])
            self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
            self.assertIn("default-src 'none'", response.headers["Content-Security-Policy"])
            download = visitor.get(download_path)
            self.assertEqual(download.status_code, 200)
            self.assertEqual(download.data, b"signed-pass")
            self.assertEqual(download.mimetype, "application/vnd.apple.pkpass")
            self.assertIn("no-store", download.headers["Cache-Control"])

            clock.utcnow.return_value = now + timedelta(hours=24)
            expired = visitor.get(path)
            self.assertEqual(expired.status_code, 404)
            self.assertIn("no-store", expired.headers["Cache-Control"])
            self.assertIn("a expiré", expired.get_data(as_text=True))
            self.assertEqual(visitor.get(download_path).status_code, 404)

    def test_landing_escapes_configuration_and_has_generic_fallbacks(self):
        path = urlsplit(self.create_link().get_json()["save_link"]).path
        visitor = self.app.test_client()
        with patch("app.routes.wallet._get_config", return_value={
            "organization_name": "<script>alert(1)</script>",
            "program_description": "<b>Description</b>",
        }):
            page = visitor.get(path).get_data(as_text=True)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
            self.assertIn("&lt;b&gt;Description&lt;/b&gt;", page)
            self.assertNotIn("<script>", page)
        with patch("app.routes.wallet._get_config", return_value={}):
            page = visitor.get(path).get_data(as_text=True)
            self.assertIn("Votre commerçant", page)
            self.assertIn("carte de fidélité", page)

    def test_landing_download_preserves_public_base_path(self):
        self.app.config["APP_BASE_URL"] = "https://wallet.example/shop"
        link = self.create_link().get_json()["save_link"]
        self.assertTrue(link.startswith("https://wallet.example/shop/wallet/apple/add/"))
        token = urlsplit(link).path.rsplit("/", 1)[-1]
        page = self.app.test_client().get(f"/wallet/apple/add/{token}").get_data(as_text=True)
        self.assertIn(f'href="https://wallet.example/shop/wallet/apple/pass/{token}"', page)

    def test_invalid_link_and_unauthenticated_creation(self):
        visitor = self.app.test_client()
        self.assertEqual(visitor.get("/wallet/apple/pass/invalid").status_code, 404)
        self.assertEqual(visitor.get("/wallet/apple/add/invalid").status_code, 404)
        self.assertEqual(visitor.post("/wallet/apple/customer-1/link").status_code, 302)

    def test_creation_requires_csrf_token(self):
        self.app.config["WTF_CSRF_ENABLED"] = True
        self.app.add_url_rule("/test-csrf", "test_csrf", generate_csrf)
        token = self.client.get("/test-csrf").get_data(as_text=True)
        self.assertEqual(self.create_link().status_code, 400)
        response = self.client.post(
            "/wallet/apple/customer-1/link", headers={"X-CSRFToken": token}
        )
        self.assertEqual(response.status_code, 200)

    def test_deleted_customer_revokes_link(self):
        path = urlsplit(self.create_link().get_json()["save_link"]).path
        db.session.delete(db.session.get(Customer, "customer-1"))
        db.session.commit()
        self.assertEqual(self.app.test_client().get(path).status_code, 404)

    def test_invalid_base_url_and_unconfigured_wallet_are_reported(self):
        for value in ("not-a-url", "https://[invalid", "https://wallet.example:invalid"):
            self.app.config["APP_BASE_URL"] = value
            self.assertEqual(self.create_link().status_code, 503)
        self.app.config["APP_BASE_URL"] = "https://wallet.example"
        with patch("app.routes.wallet._create_apple_pass", return_value=None):
            response = self.create_link()
            self.assertEqual(response.status_code, 503)
            self.assertIn("not configured", response.get_json()["error"])
        self.assertEqual(ApplePassLink.query.count(), 0)

    def test_expired_links_are_cleaned_when_a_link_is_created(self):
        with patch("app.routes.wallet.datetime") as clock:
            clock.utcnow.return_value = datetime(2026, 1, 1)
            old_path = urlsplit(self.create_link().get_json()["save_link"]).path
            clock.utcnow.return_value += timedelta(hours=24)
            self.assertEqual(self.create_link().status_code, 200)
            self.assertEqual(ApplePassLink.query.count(), 1)
            self.assertEqual(self.app.test_client().get(old_path).status_code, 404)

    def test_customer_wallet_buttons_follow_independent_configuration(self):
        provider_settings = {
            "google": {
                "GOOGLE_WALLET_ISSUER_ID": "issuer",
                "GOOGLE_WALLET_CLASS_SUFFIX": "loyalty_card",
                "GOOGLE_SERVICE_ACCOUNT_FILE": "/nonexistent/credentials.json",
            },
            "apple": {
                "APPLE_PASS_TYPE_ID": "pass.example.loyalty",
                "APPLE_TEAM_ID": "team",
                "APPLE_CERT_PEM": "certificate",
                "APPLE_KEY_PEM": "key",
                "APPLE_WWDR_PEM": "wwdr",
                "APP_BASE_URL": "https://wallet.example",
            },
            "samsung": {
                "SAMSUNG_SERVICE_ID": "service",
                "SAMSUNG_API_KEY": "key",
                "SAMSUNG_CARD_TYPE_ID": "card",
            },
        }
        all_settings = {
            key: value for settings in provider_settings.values() for key, value in settings.items()
        }
        db.session.add(WalletCard(customer_id="customer-1", wallet_type="apple"))
        db.session.commit()

        def page():
            response = self.client.get("/customers/customer-1")
            self.assertEqual(response.status_code, 200)
            return response.get_data(as_text=True)

        with patch("app.routes.customer._get_config", return_value={}):
            self.app.config.update({key: "" for key in all_settings})
            html = page()
            self.assertIn("No wallet providers are configured.", html)
            for provider in provider_settings:
                self.assertNotIn(f"btn-{provider}", html)

            for provider, settings in provider_settings.items():
                with self.subTest(only_provider=provider):
                    self.app.config.update({key: "" for key in all_settings})
                    self.app.config.update(settings)
                    html = page()
                    for candidate in provider_settings:
                        if candidate == provider:
                            self.assertIn(f"btn-{candidate}", html)
                        else:
                            self.assertNotIn(f"btn-{candidate}", html)

            self.app.config.update(all_settings)
            html = page()
            for provider in provider_settings:
                self.assertIn(f"btn-{provider}", html)
            apple_button = html.split('class="btn btn-wallet btn-apple"', 1)[1].split("</button>", 1)[0]
            self.assertIn("✓", apple_button)
            self.assertNotIn("No wallet providers are configured.", html)
            self.app.config["APP_BASE_URL"] = "not-a-url"
            self.assertIn("btn-apple", page())

            for provider, settings in provider_settings.items():
                for missing_key in settings:
                    with self.subTest(provider=provider, missing_key=missing_key):
                        self.app.config.update(all_settings)
                        self.app.config[missing_key] = "   "
                        html = page()
                        for candidate in provider_settings:
                            if candidate == provider:
                                self.assertNotIn(f"btn-{candidate}", html)
                            else:
                                self.assertIn(f"btn-{candidate}", html)

            self.assertEqual(WalletCard.query.filter_by(customer_id="customer-1").count(), 1)

    def test_missing_samsung_card_type_and_empty_google_suffix_report_configuration_error(self):
        self.app.config.update(
            SAMSUNG_SERVICE_ID="service",
            SAMSUNG_API_KEY="key",
            SAMSUNG_CARD_TYPE_ID="",
            GOOGLE_WALLET_ISSUER_ID="issuer",
            GOOGLE_SERVICE_ACCOUNT_FILE="/nonexistent/credentials.json",
            GOOGLE_WALLET_CLASS_SUFFIX="",
        )
        for provider in ("google", "samsung"):
            with self.subTest(provider=provider):
                response = self.client.get(f"/wallet/{provider}/customer-1")
                self.assertEqual(response.status_code, 503)
                self.assertIn("not configured", response.get_json()["error"])
        self.assertEqual(WalletCard.query.count(), 0)


if __name__ == "__main__":
    unittest.main()
