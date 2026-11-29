import io
import json
import re
import tempfile
import unittest
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import MagicMock, patch

from flask import g
from PIL import Image

from app import create_app
from app.extensions import db
from app.models import Admin, Customer, WalletCard
from app.routes.wallet import _create_apple_pass
from app.wallet.apple_customization import load_customization
from app.wallet.apple_wallet import AppleWalletService


class AppleCustomizationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.config_path = root / "loyalty.json"
        self.custom_dir = root / "config" / "apple_wallet"
        self.config = {
            "organization_name": "Shared brand",
            "program_name": "Programme",
            "program_description": "Description",
            "business_phone": "",
            "business_website": "",
            "apple_wallet_member_label": "Member",
            "apple_wallet_colors": {
                "background_color": "rgb(24, 24, 24)",
                "foreground_color": "rgb(255, 255, 255)",
                "label_color": "rgb(255, 125, 0)",
            },
            "apple_wallet_images": {"icon": "icon.png"},
            "tracks": [
                {"id": "small", "name": "Petites", "apple_wallet_priority": 0},
                {"id": "large", "name": "Grandes", "apple_wallet_priority": 1},
            ],
            "rewards": [
                {"id": "small-reward", "track_id": "small", "name": "Petite",
                 "points_required": 10, "status_template": "{remaining} left"},
                {"id": "large-reward", "track_id": "large", "name": "Grande",
                 "points_required": 10, "status_template": "{remaining} left"},
            ],
        }
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")
        Image.new("RGBA", (30, 30), "red").save(root / "icon.png")
        env = {
            "DATABASE_URL": "sqlite://", "SECRET_KEY": "test-key",
            "LOYALTY_CONFIG_PATH": str(self.config_path),
            "APPLE_WALLET_CUSTOMIZATION_DIR": str(self.custom_dir),
        }
        with patch.dict("os.environ", env, clear=True):
            self.app = create_app()
        self.app.config["TESTING"] = True
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        db.session.add_all([
            Admin(id=1, username="admin", password_hash="unused", role="admin"),
            Admin(id=2, username="operator", password_hash="unused", role="operator"),
            Customer(id="customer-1", first_name="Alice", points=5,
                     track_points={"small": 2, "large": 3}),
            WalletCard(customer_id="customer-1", wallet_type="apple"),
        ])
        db.session.commit()
        self.client = self.app.test_client()
        self.login(1)

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.context.pop()

    def login(self, user_id):
        g.pop("_login_user", None)
        with self.client.session_transaction() as session:
            session["_user_id"] = str(user_id)
            session["_fresh"] = True

    def form(self):
        response = self.client.get("/admin/apple-appearance")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        version = re.search(r'name="revision" value="([^"]+)"', html).group(1)
        data = {
            "csrf_token": csrf, "revision": version,
            "organization_name": "Apple brand", "program_name": "Apple programme",
            "program_description": "Apple description", "apple_wallet_member_label": "BON APPÉTIT !",
            "show_logo_text": "1",
            "business_phone": "+33123456789", "business_website": "https://example.com/menu",
            "background_color": "#383838", "foreground_color": "#ffffff", "label_color": "#ff7d00",
            "track_0_name": "Petites Apple", "track_1_name": "Grandes Apple",
            "track_0_priority": "0", "track_1_priority": "2",
            "reward_0_enabled": "1", "reward_0_singular": "petite pizza",
            "reward_0_plural": "petites pizzas", "reward_0_complete": "Pizza offerte !",
            "reward_1_enabled": "1", "reward_1_singular": "grande pizza",
            "reward_1_plural": "grandes pizzas", "reward_1_complete": "Grande pizza offerte !",
        }
        class Inputs(HTMLParser):
            def __init__(self):
                super().__init__()
                self.inside_template = False
                self.values = {"back_order": []}

            def handle_starttag(self, tag, attrs):
                if tag == "template":
                    self.inside_template = True
                if tag != "input" or self.inside_template:
                    return
                attrs = dict(attrs)
                name = attrs.get("name", "")
                if name == "back_order":
                    self.values["back_order"].append(attrs.get("value", ""))
                elif name.startswith(("field_", "back_", "remove_")):
                    self.values[name] = attrs.get("value", "")

            def handle_endtag(self, tag):
                if tag == "template":
                    self.inside_template = False

        inputs = Inputs()
        inputs.feed(html)
        data.update(inputs.values)
        return data

    def test_only_admins_can_open_save_and_access_images(self):
        self.login(2)
        self.assertEqual(self.client.get("/admin/apple-appearance").status_code, 403)
        self.assertEqual(self.client.post("/admin/apple-appearance", data={"x": "1"}).status_code, 400)
        self.assertEqual(self.client.get("/admin/apple-appearance/image/icon").status_code, 403)
        self.login(1)
        data = self.form()
        self.login(2)
        self.assertEqual(self.client.post("/admin/apple-appearance", data=data).status_code, 403)
        self.assertFalse(self.custom_dir.exists())

    def test_notification_icon_is_outside_card_preview(self):
        class PreviewParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.divs = []
                self.icon_divs = None

            def handle_starttag(self, tag, attrs):
                attributes = dict(attrs)
                if tag == "div":
                    self.divs.append(attributes.get("id"))
                elif tag == "img" and attributes.get("id") == "preview-icon":
                    self.icon_divs = list(self.divs)

            def handle_endtag(self, tag):
                if tag == "div":
                    self.divs.pop()

        page = self.client.get("/admin/apple-appearance").get_data(as_text=True)
        parser = PreviewParser()
        parser.feed(page)
        self.assertIsNotNone(parser.icon_divs)
        self.assertNotIn("apple-preview", parser.icon_divs)

    def test_existing_settings_default_to_showing_brand_label(self):
        self.custom_dir.mkdir(parents=True)
        (self.custom_dir / "appearance.json").write_text(
            '{"text":{"organization_name":"Ancienne marque"}}', encoding="utf-8"
        )
        page = self.client.get("/admin/apple-appearance").get_data(as_text=True)
        checkbox = re.search(r'<input[^>]+id="show_logo_text"[^>]*>', page).group()
        self.assertIn("checked", checkbox)

        service = AppleWalletService("pass.example", "TEAM", "", "", "")
        with (
            patch("app.wallet.get_apple_wallet_service", return_value=service),
            patch("app.wallet.apple_updates.pass_update_parameters",
                  return_value=("https://example.com/apple-pass", "test-token")),
            patch.object(service, "_sign", return_value=b"signature"),
        ):
            result = _create_apple_pass(db.session.get(Customer, "customer-1"))
        with zipfile.ZipFile(result) as archive:
            self.assertEqual(json.loads(archive.read("pass.json"))["logoText"], "Ancienne marque")

    def test_invalid_brand_label_checkbox_is_rejected(self):
        data = self.form()
        data["show_logo_text"] = "invalid"
        response = self.client.post("/admin/apple-appearance", data=data, follow_redirects=True)
        self.assertIn("option d’affichage du nom de la marque est invalide", response.get_data(as_text=True))
        self.assertFalse((self.custom_dir / "appearance.json").exists())

    def test_brand_label_can_be_disabled_and_reenabled_without_changing_organization(self):
        data = self.form()
        data.pop("show_logo_text")
        response = self.client.post("/admin/apple-appearance", data=data, follow_redirects=True)
        self.assertIn("Personnalisation Apple enregistrée", response.get_data(as_text=True))
        self.assertIs(load_customization()["show_logo_text"], False)
        page = response.get_data(as_text=True)
        checkbox = re.search(r'<input[^>]+id="show_logo_text"[^>]*>', page).group()
        self.assertNotIn("checked", checkbox)

        service = AppleWalletService("pass.example", "TEAM", "", "", "")
        with (
            patch("app.wallet.get_apple_wallet_service", return_value=service),
            patch("app.wallet.apple_updates.pass_update_parameters",
                  return_value=("https://example.com/apple-pass", "test-token")),
            patch.object(service, "_sign", return_value=b"signature"),
        ):
            customer = db.session.get(Customer, "customer-1")
            with zipfile.ZipFile(_create_apple_pass(customer)) as archive:
                content = json.loads(archive.read("pass.json"))
            self.assertNotIn("logoText", content)
            self.assertEqual(content["organizationName"], "Apple brand")

            self.client.post("/admin/apple-appearance", data=self.form())
            self.assertIs(load_customization()["show_logo_text"], True)
            with zipfile.ZipFile(_create_apple_pass(customer)) as archive:
                content = json.loads(archive.read("pass.json"))
            self.assertEqual(content["logoText"], "Apple brand")
            self.assertEqual(content["organizationName"], "Apple brand")

    def test_field_sources_persist_and_render_customer_and_loyalty_data(self):
        data = self.form()
        data["field_0_label_source"] = "customer_first_last_initial"
        data["field_1_label_source"] = "text"
        data["field_1_label_text"] = "Contact"
        data["field_1_value_source"] = "customer_email"
        data["back_order"].insert(2, "back_business_phone")
        data["back_back_member_value_source"] = "customer_last_first"
        data["back_back_business_phone_label_source"] = "text"
        data["back_back_business_phone_label_text"] = "Portable"
        data["back_back_business_phone_value_source"] = "customer_phone"
        data["back_back_business_phone_value_text"] = ""
        data["back_back_track:small_label_source"] = "customer_initials"
        data["back_back_track:small_value_source"] = "track_remaining:small"
        response = self.client.post("/admin/apple-appearance", data=data, follow_redirects=True)
        html = response.get_data(as_text=True)
        self.assertIn("Personnalisation Apple enregistrée", html)
        self.assertLess(html.index('id="preview-primary"'), html.index('id="preview-label"'))
        self.assertRegex(html, r'<option value="customer_email" selected>')
        self.assertRegex(html, r'<option value="customer_name" selected>Nom du client</option>')
        self.assertRegex(html, r'<option value="customer_first_last_initial" selected>')
        self.assertIn('data-front-slot="primary"', html)
        self.assertIn('data-front-slot="secondary"', html)
        self.assertEqual(load_customization()["fields"]["primary"]["label"]["source"],
                         "customer_first_last_initial")

        service = AppleWalletService("pass.example", "TEAM", "", "", "")
        customer = db.session.get(Customer, "customer-1")
        with (
            patch("app.wallet.get_apple_wallet_service", return_value=service),
            patch("app.wallet.apple_updates.pass_update_parameters",
                  return_value=("https://example.com/apple-pass", "test-token")),
            patch.object(service, "_sign", return_value=b"signature"),
        ):
            with zipfile.ZipFile(_create_apple_pass(customer)) as archive:
                card = json.loads(archive.read("pass.json"))["storeCard"]
            self.assertEqual(card["primaryFields"][0]["label"], "Alice")
            self.assertEqual(card["secondaryFields"][0]["value"], "")
            self.assertEqual(next(f for f in card["backFields"] if f["key"] == "business_phone")["value"], "")

            customer.last_name = "Émile"
            customer.email = "alice@example.com"
            customer.phone_number = "0600000000"
            with zipfile.ZipFile(_create_apple_pass(customer)) as archive:
                card = json.loads(archive.read("pass.json"))["storeCard"]
            self.assertEqual(card["primaryFields"][0]["label"], "Alice É.")
            self.assertEqual(card["primaryFields"][0]["value"], "Encore 7 grandes pizzas !")
            self.assertEqual(card["secondaryFields"][0]["label"], "Contact")
            self.assertEqual(card["secondaryFields"][0]["value"], "alice@example.com")
            back = {f["key"]: f for f in card["backFields"]}
            self.assertEqual(back["member"]["value"], "Émile Alice")
            self.assertEqual(back["business_phone"]["value"], "0600000000")
            self.assertEqual(back["track_details_0"]["label"], "A. É.")
            self.assertEqual(back["track_details_0"]["value"], "8")

    def test_back_fields_can_be_reordered_added_removed_and_reloaded(self):
        data = self.form()
        data["back_order"] = ["back_track:large", "custom_1", "back_member"]
        data.update({
            "back_custom_1_label_source": "text", "back_custom_1_label_text": "Adresse e-mail",
            "back_custom_1_value_source": "customer_email", "back_custom_1_value_text": "",
        })
        response = self.client.post("/admin/apple-appearance", data=data, follow_redirects=True)
        self.assertIn("Personnalisation Apple enregistrée", response.get_data(as_text=True))
        self.assertEqual(load_customization()["back_order"], data["back_order"])
        self.assertEqual(self.form()["back_order"], data["back_order"])

        service = AppleWalletService("pass.example", "TEAM", "", "", "")
        customer = db.session.get(Customer, "customer-1")
        customer.email = "alice@example.com"
        with (
            patch("app.wallet.get_apple_wallet_service", return_value=service),
            patch("app.wallet.apple_updates.pass_update_parameters",
                  return_value=("https://example.com/apple-pass", "test-token")),
            patch.object(service, "_sign", return_value=b"signature"),
        ):
            with zipfile.ZipFile(_create_apple_pass(customer)) as archive:
                back = json.loads(archive.read("pass.json"))["storeCard"]["backFields"]
            self.assertEqual([field["key"] for field in back], ["track_details_1", "custom_1", "member"])
            self.assertEqual(back[1]["label"], "Adresse e-mail")
            self.assertEqual(back[1]["value"], "alice@example.com")
            data = self.form()
            data["back_order"] = []
            self.client.post("/admin/apple-appearance", data=data)
            self.assertEqual(load_customization()["back_order"], [])
            with zipfile.ZipFile(_create_apple_pass(customer)) as archive:
                self.assertEqual(json.loads(archive.read("pass.json"))["storeCard"]["backFields"], [])

    def test_back_fields_have_accessible_drag_handles(self):
        response = self.client.get("/admin/apple-appearance")
        html = response.get_data(as_text=True)
        order = self.form()["back_order"]
        self.assertEqual(html.count("data-back-drag"), len(order) + 1)
        self.assertIn('aria-describedby="back-drag-instructions"', html)
        self.assertIn('aria-live="polite"', html)
        self.assertNotIn('data-back-action="up"', html)
        self.assertNotIn('data-back-action="down"', html)

    def test_existing_back_fields_are_preserved_without_explicit_order(self):
        self.custom_dir.mkdir(parents=True)
        (self.custom_dir / "appearance.json").write_text(json.dumps({"fields": {
            "back_member": {
                "label": {"source": "text", "text": "Client"},
                "value": {"source": "customer_first_name", "text": ""},
            }
        }}), encoding="utf-8")
        data = self.form()
        self.assertEqual(data["back_order"], [
            "back_customer_id", "back_member", "back_track:small", "back_track:large",
        ])
        self.assertEqual(data["back_back_member_label_text"], "Client")
        self.assertEqual(data["back_back_member_value_source"], "customer_first_name")
        self.client.post("/admin/apple-appearance", data=data)
        self.assertEqual(load_customization()["back_order"], data["back_order"])
        self.assertEqual(load_customization()["fields"]["back_member"]["label"]["text"], "Client")

    def test_invalid_back_order_and_color_are_rejected(self):
        for key, value, message in (
            ("back_order", ["back_member", "back_member"], "liste des champs au verso"),
            ("background_color", "#12xyz4", "couleur background_color"),
        ):
            with self.subTest(key=key):
                data = self.form()
                data[key] = value
                response = self.client.post("/admin/apple-appearance", data=data, follow_redirects=True)
                self.assertIn(message, response.get_data(as_text=True))
                self.assertFalse((self.custom_dir / "appearance.json").exists())

        data = self.form()
        data["background_color"] = "#12aBcD"
        self.client.post("/admin/apple-appearance", data=data)
        self.assertEqual(load_customization()["colors"]["background_color"], "rgb(18, 171, 205)")

    def test_invalid_field_source_is_not_saved(self):
        data = self.form()
        data["field_0_value_source"] = "customer_password"
        response = self.client.post("/admin/apple-appearance", data=data, follow_redirects=True)
        self.assertIn("source du champ Apple primary est invalide", response.get_data(as_text=True))
        self.assertFalse((self.custom_dir / "appearance.json").exists())

    def test_saving_customizes_pass_without_changing_shared_config_or_customers(self):
        data = self.form()
        image = io.BytesIO()
        Image.new("RGBA", (30, 30), (255, 125, 0, 0)).save(image, format="PNG")
        image.seek(0)
        data["strip"] = (image, "strip.png")
        response = self.client.post("/admin/apple-appearance", data=data, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Personnalisation Apple enregistrée", response.get_data(as_text=True))
        self.assertEqual(json.loads(self.config_path.read_text(encoding="utf-8")), self.config)
        self.assertEqual(self.client.get("/admin/apple-appearance/image/strip").status_code, 200)
        self.assertEqual(self.client.get("/admin/apple-appearance/image/unknown").status_code, 404)

        service = AppleWalletService("pass.example", "TEAM", "", "", "")
        customer = db.session.get(Customer, "customer-1")
        with (
            patch("app.wallet.get_apple_wallet_service", return_value=service),
            patch("app.wallet.apple_updates.pass_update_parameters",
                  return_value=("https://example.com/apple-pass", "test-token")),
            patch.object(service, "_sign", return_value=b"signature"),
        ):
            result = _create_apple_pass(customer)
        with zipfile.ZipFile(result) as archive:
            content = json.loads(archive.read("pass.json"))
            self.assertEqual(content["logoText"], "Apple brand")
            self.assertEqual(content["backgroundColor"], "rgb(56, 56, 56)")
            self.assertEqual(content["storeCard"]["primaryFields"][0]["value"],
                             "Encore 7 grandes pizzas !")
            self.assertEqual(content["storeCard"]["secondaryFields"][0]["label"], "Petites Apple")
            self.assertEqual(Image.open(io.BytesIO(archive.read("strip.png"))).getpixel((0, 0))[3], 0)
        self.assertEqual(customer.track_points, {"small": 2, "large": 3})
        self.assertEqual(customer.points, 5)
        self.assertEqual(WalletCard.query.count(), 1)
        google = MagicMock()
        google.generate_save_link.return_value = "https://example.com/google"
        with patch("app.wallet.get_google_wallet_service", return_value=google):
            self.assertEqual(self.client.get("/wallet/google/customer-1").status_code, 200)
        google.ensure_loyalty_class.assert_called_once_with(
            program_name="Programme", issuer_name="Shared brand"
        )

    def test_invalid_images_and_stale_edits_do_not_overwrite_settings(self):
        data = self.form()
        data["icon"] = (io.BytesIO(b"not an image"), "icon.png")
        response = self.client.post("/admin/apple-appearance", data=data, follow_redirects=True)
        self.assertIn("invalide", response.get_data(as_text=True))
        self.assertFalse((self.custom_dir / "appearance.json").exists())

        stale = self.form()
        first = self.form()
        self.client.post("/admin/apple-appearance", data=first)
        saved = (self.custom_dir / "appearance.json").read_bytes()
        stale["organization_name"] = "Outdated"
        response = self.client.post("/admin/apple-appearance", data=stale, follow_redirects=True)
        self.assertIn("configuration a changé", response.get_data(as_text=True))
        self.assertEqual((self.custom_dir / "appearance.json").read_bytes(), saved)

    def test_reset_image_and_reject_oversized_upload(self):
        data = self.form()
        data["strip"] = (io.BytesIO(b"x" * (1024 * 1024 + 1)), "strip.png")
        response = self.client.post("/admin/apple-appearance", data=data, follow_redirects=True)
        self.assertIn("1 Mo", response.get_data(as_text=True))
        self.assertFalse((self.custom_dir / "appearance.json").exists())

        data = self.form()
        image = io.BytesIO()
        Image.new("RGBA", (30, 30), "red").save(image, format="PNG")
        image.seek(0)
        data["strip"] = (image, "strip.png")
        self.client.post("/admin/apple-appearance", data=data)
        self.assertEqual(self.client.get("/admin/apple-appearance/image/strip").status_code, 200)
        data = self.form()
        data["reset_strip"] = "1"
        self.client.post("/admin/apple-appearance", data=data)
        self.assertEqual(self.client.get("/admin/apple-appearance/image/strip").status_code, 404)

        response = self.client.post(
            "/admin/apple-appearance", data=b"x" * (4 * 1024 * 1024 + 1),
            content_type="application/octet-stream",
        )
        self.assertEqual(response.status_code, 413)

    def test_removing_and_restoring_images_preserves_original_files(self):
        root = self.config_path.parent
        self.config["apple_wallet_images"].update({"logo": "logo.png", "strip": "strip.png"})
        Image.new("RGBA", (30, 30), "blue").save(root / "logo.png")
        Image.new("RGBA", (60, 30), "blue").save(root / "strip.png")
        original_files = {name: (root / name).read_bytes() for name in ("icon.png", "logo.png", "strip.png")}
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")
        fallback_icon = root / "fallback.png"
        Image.new("RGBA", (30, 30), "green").save(fallback_icon)

        data = self.form()
        uploaded = io.BytesIO()
        Image.new("RGBA", (30, 30), "yellow").save(uploaded, format="PNG")
        uploaded.seek(0)
        data["strip"] = (uploaded, "uploaded.png")
        self.client.post("/admin/apple-appearance", data=data)
        self.assertIsInstance(load_customization()["images"]["strip"], str)

        data = self.form()
        for kind in ("icon", "logo", "strip"):
            data[f"remove_{kind}"] = "1"
        response = self.client.post("/admin/apple-appearance", data=data, follow_redirects=True)
        self.assertIn("Personnalisation Apple enregistrée", response.get_data(as_text=True))
        self.assertEqual(load_customization()["images"], {"icon": None, "logo": None, "strip": None})
        self.assertEqual(self.form()["remove_strip"], "1")
        self.assertEqual(self.client.get("/admin/apple-appearance/image/logo").status_code, 404)
        self.assertEqual(self.client.get("/admin/apple-appearance/image/strip").status_code, 404)
        configured_strip = self.client.get("/admin/apple-appearance/image/strip?source=config")
        self.assertEqual(configured_strip.status_code, 200)
        configured_strip.close()
        self.assertEqual(json.loads(self.config_path.read_text(encoding="utf-8")), self.config)
        self.assertEqual({name: (root / name).read_bytes() for name in original_files}, original_files)

        service = AppleWalletService("pass.example", "TEAM", "", "", "")
        with (
            patch("app.wallet.apple_wallet.ICON_PATH", fallback_icon),
            patch("app.wallet.get_apple_wallet_service", return_value=service),
            patch("app.wallet.apple_updates.pass_update_parameters",
                  return_value=("https://example.com/apple-pass", "test-token")),
            patch.object(service, "_sign", return_value=b"signature"),
        ):
            icon = self.client.get("/admin/apple-appearance/image/icon")
            self.assertEqual(Image.open(io.BytesIO(icon.data)).getpixel((0, 0)), (0, 128, 0, 255))
            icon.close()
            with zipfile.ZipFile(_create_apple_pass(db.session.get(Customer, "customer-1"))) as archive:
                self.assertEqual(Image.open(io.BytesIO(archive.read("icon.png"))).getpixel((0, 0)), (0, 128, 0, 255))
                for kind in ("logo", "strip"):
                    for suffix in ("", "@2x", "@3x"):
                        self.assertNotIn(f"{kind}{suffix}.png", archive.namelist())

            data = self.form()
            data["remove_icon"] = ""
            data["remove_strip"] = ""
            replacement = io.BytesIO()
            Image.new("RGBA", (30, 30), "purple").save(replacement, format="PNG")
            replacement.seek(0)
            data["strip"] = (replacement, "replacement.png")
            self.client.post("/admin/apple-appearance", data=data)
            self.assertNotIn("icon", load_customization()["images"])
            self.assertIsNone(load_customization()["images"]["logo"])
            with zipfile.ZipFile(_create_apple_pass(db.session.get(Customer, "customer-1"))) as archive:
                self.assertEqual(Image.open(io.BytesIO(archive.read("icon.png"))).getpixel((0, 0)), (255, 0, 0, 255))
                self.assertEqual(Image.open(io.BytesIO(archive.read("strip.png"))).getpixel((0, 0)), (128, 0, 128, 255))
                self.assertNotIn("logo.png", archive.namelist())

    def test_conflicting_image_actions_are_rejected(self):
        data = self.form()
        data["remove_strip"] = "1"
        uploaded = io.BytesIO()
        Image.new("RGBA", (30, 30), "yellow").save(uploaded, format="PNG")
        uploaded.seek(0)
        data["strip"] = (uploaded, "strip.png")
        response = self.client.post("/admin/apple-appearance", data=data, follow_redirects=True)
        self.assertIn("Choisissez une seule action", response.get_data(as_text=True))
        self.assertFalse((self.custom_dir / "appearance.json").exists())

    def test_external_configuration_change_rejects_stale_form(self):
        data = self.form()
        self.config["program_name"] = "Changed elsewhere"
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")
        response = self.client.post("/admin/apple-appearance", data=data, follow_redirects=True)
        self.assertIn("configuration a changé", response.get_data(as_text=True))
        self.assertFalse((self.custom_dir / "appearance.json").exists())

    def test_external_apple_json_edits_are_read_on_next_request(self):
        self.client.post("/admin/apple-appearance", data=self.form())
        settings_path = self.custom_dir / "appearance.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["text"]["organization_name"] = "Modifié sur l’hôte"
        settings_path.write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")
        response = self.client.get("/admin/apple-appearance")
        self.assertIn("Modifié sur l’hôte", response.get_data(as_text=True))
        service = AppleWalletService("pass.example", "TEAM", "", "", "")
        with (
            patch("app.wallet.get_apple_wallet_service", return_value=service),
            patch("app.wallet.apple_updates.pass_update_parameters",
                  return_value=("https://example.com/apple-pass", "test-token")),
            patch.object(service, "_sign", return_value=b"signature"),
        ):
            result = _create_apple_pass(db.session.get(Customer, "customer-1"))
        with zipfile.ZipFile(result) as archive:
            self.assertEqual(json.loads(archive.read("pass.json"))["logoText"], "Modifié sur l’hôte")

    def test_legacy_settings_migrate_once_without_overwriting_new_settings(self):
        legacy = Path(self.directory.name) / "legacy"
        legacy.mkdir()
        original = {"text": {"organization_name": "Ancienne marque"}, "images": {}}
        legacy_file = legacy / "appearance.json"
        legacy_file.write_text(json.dumps(original), encoding="utf-8")
        self.app.config["APPLE_WALLET_LEGACY_CUSTOMIZATION_DIR"] = str(legacy)
        self.assertEqual(load_customization(), original)
        path = self.custom_dir / "appearance.json"
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), original)
        self.assertEqual(json.loads(legacy_file.read_text(encoding="utf-8")), original)
        new = {"text": {"organization_name": "Nouvelle marque"}}
        path.write_text(json.dumps(new), encoding="utf-8")
        self.assertEqual(load_customization(), new)
        path.unlink()
        self.assertEqual(load_customization(), {})

    def test_new_settings_take_precedence_over_legacy_settings(self):
        legacy = Path(self.directory.name) / "legacy"
        legacy.mkdir()
        (legacy / "appearance.json").write_text('{"text":{"organization_name":"Old"}}', encoding="utf-8")
        self.custom_dir.mkdir(parents=True)
        settings_path = self.custom_dir / "appearance.json"
        settings_path.write_text('{"text":{"organization_name":"New"}}', encoding="utf-8")
        self.app.config["APPLE_WALLET_LEGACY_CUSTOMIZATION_DIR"] = str(legacy)
        self.assertEqual(load_customization()["text"]["organization_name"], "New")
        settings_path.unlink()
        self.assertEqual(load_customization(), {})

    def test_invalid_contact_and_csrf_are_rejected(self):
        data = self.form()
        data["business_website"] = "not-a-url"
        response = self.client.post("/admin/apple-appearance", data=data, follow_redirects=True)
        self.assertIn("business_website", response.get_data(as_text=True))
        self.assertFalse((self.custom_dir / "appearance.json").exists())
        data.pop("csrf_token")
        self.assertEqual(self.client.post("/admin/apple-appearance", data=data).status_code, 400)


if __name__ == "__main__":
    unittest.main()
