import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from flask import Flask
from PIL import Image

from app.models import Customer
from app.routes.wallet import _create_apple_pass
from app.wallet.apple_wallet import AppleWalletService


def sample_config():
    return {
        "program_name": "Loyalty",
        "tracks": [
            {"id": "medium", "name": "Pizzas Petites"},
            {"id": "large", "name": "Pizzas Grandes", "apple_wallet_priority": 1},
        ],
        "rewards": [
            {"track_id": "medium", "points_required": 10,
             "status_template": "Encore {remaining} petite(s) pizza(s) !",
             "apple_wallet_messages": {
                 "singular": "petite pizza", "plural": "petites pizzas",
                 "complete": "Prochaine petite pizza offerte !",
             }},
            {"track_id": "large", "points_required": 10,
             "status_template": "Encore {remaining} grande(s) pizza(s) !",
             "apple_wallet_messages": {
                 "singular": "grande pizza", "plural": "grandes pizzas",
                 "complete": "Prochaine grande pizza offerte !",
             }},
        ],
    }


class AppleWalletPassIconTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.app = Flask(__name__)
        self.app.config["APPLE_WALLET_CUSTOMIZATION_DIR"] = self.directory.name
        self.app.config["LOYALTY_CONFIG_PATH"] = str(Path(self.directory.name) / "loyalty.json")
        self.context = self.app.app_context()
        self.context.push()
        self.addCleanup(self.context.pop)
        self.icon_path = Path(self.directory.name) / "icon.png"
        self.service = AppleWalletService("pass.example", "TEAM", "", "", "")

    def create_pass(self):
        return self.service.create_pass(
            "customer", "Customer", [{
                "name": "Points", "points": 1, "status": "Status", "objective": "Status",
                "remaining": 1, "priority": 0,
            }],
            "Program", "Organization",
        )

    def test_pass_contains_signed_icon_variants(self):
        Image.new("RGBA", (400, 400), "red").save(self.icon_path)
        with patch("app.wallet.apple_wallet.ICON_PATH", self.icon_path):
            with patch.object(self.service, "_sign", return_value=b"signature") as sign:
                pass_file = self.create_pass()

        with zipfile.ZipFile(pass_file) as archive:
            manifest_bytes = archive.read("manifest.json")
            sign.assert_called_once_with(manifest_bytes)
            manifest = json.loads(manifest_bytes)
            for name, size in [
                ("icon.png", 29),
                ("icon@2x.png", 58),
                ("icon@3x.png", 87),
            ]:
                image_bytes = archive.read(name)
                self.assertEqual(manifest[name], hashlib.sha1(image_bytes).hexdigest())
                with Image.open(io.BytesIO(image_bytes)) as image:
                    self.assertEqual(image.format, "PNG")
                    self.assertEqual(image.size, (size, size))
            self.assertEqual(
                manifest["pass.json"], hashlib.sha1(archive.read("pass.json")).hexdigest()
            )

    def test_missing_icon_raises(self):
        with patch("app.wallet.apple_wallet.ICON_PATH", self.icon_path):
            with self.assertRaises(FileNotFoundError):
                self.create_pass()

    def test_non_png_icon_raises(self):
        Image.new("RGB", (10, 10), "red").save(self.icon_path, format="JPEG")
        with patch("app.wallet.apple_wallet.ICON_PATH", self.icon_path):
            with self.assertRaisesRegex(ValueError, "PNG"):
                self.create_pass()

    def test_non_square_icon_raises(self):
        Image.new("RGB", (10, 20), "red").save(self.icon_path)
        with patch("app.wallet.apple_wallet.ICON_PATH", self.icon_path):
            with self.assertRaisesRegex(ValueError, "square"):
                self.create_pass()

    def create_pass_with_images(self, images):
        config = sample_config()
        config["apple_wallet_images"] = images
        app = Flask(__name__)
        app.config["LOYALTY_CONFIG_PATH"] = str(Path(self.directory.name) / "loyalty.json")
        app.config["APPLE_WALLET_CUSTOMIZATION_DIR"] = self.directory.name
        with (
            app.app_context(),
            patch("app.routes.wallet._get_config", return_value=config),
            patch("app.wallet.get_apple_wallet_service", return_value=self.service),
            patch(
                "app.wallet.apple_updates.pass_update_parameters",
                return_value=("https://wallet.example/apple-pass", "test-token"),
            ),
            patch.object(self.service, "_sign", return_value=b"signature") as sign,
        ):
            pass_file = _create_apple_pass(Customer(id="customer", points=0, track_points={}))
        return pass_file, sign

    def test_configured_images_are_resized_and_signed(self):
        Image.new("RGBA", (400, 400), "red").save(self.icon_path)
        Image.new("RGB", (1000, 400), "blue").save(Path(self.directory.name) / "banner.png")
        pass_file, sign = self.create_pass_with_images({
            "icon": "icon.png", "logo": "icon.png", "strip": "banner.png",
        })
        with zipfile.ZipFile(pass_file) as archive:
            manifest_bytes = archive.read("manifest.json")
            sign.assert_called_once_with(manifest_bytes)
            manifest = json.loads(manifest_bytes)
            for kind, size in (("icon", (29, 29)), ("logo", (50, 50)), ("strip", (375, 123))):
                for scale, suffix in ((1, ""), (2, "@2x"), (3, "@3x")):
                    name = f"{kind}{suffix}.png"
                    content = archive.read(name)
                    self.assertEqual(manifest[name], hashlib.sha1(content).hexdigest())
                    with Image.open(io.BytesIO(content)) as image:
                        self.assertEqual(image.format, "PNG")
                        self.assertEqual(image.size, (size[0] * scale, size[1] * scale))
                        self.assertEqual(
                            image.getpixel((0, 0)),
                            (0, 0, 255, 255) if kind == "strip" else (255, 0, 0, 255),
                        )

    def test_invalid_configured_images_are_reported(self):
        Image.new("RGBA", (100, 100), "red").save(self.icon_path)
        Image.new("RGB", (10, 10), "red").save(
            Path(self.directory.name) / "not-png.png", format="JPEG"
        )
        for images, exception in (
            ({"icon": "missing.png"}, FileNotFoundError),
            ({"icon": "icon.png", "strip": "not-png.png"}, ValueError),
            ({"icon": ""}, ValueError),
            ({"unknown": "icon.png"}, ValueError),
            (None, ValueError),
        ):
            with self.subTest(images=images), self.assertRaises(exception):
                self.create_pass_with_images(images)

    def generate_pass_json(self, config, customer):
        Image.new("RGBA", (100, 100), "red").save(self.icon_path)
        with (
            patch("app.routes.wallet._get_config", return_value=config),
            patch("app.wallet.get_apple_wallet_service", return_value=self.service),
            patch(
                "app.wallet.apple_updates.pass_update_parameters",
                return_value=("https://wallet.example/apple-pass", "test-token"),
            ),
            patch("app.wallet.apple_wallet.ICON_PATH", self.icon_path),
            patch.object(self.service, "_sign", return_value=b"signature"),
        ):
            pass_file = _create_apple_pass(customer)
        with zipfile.ZipFile(pass_file) as archive:
            return json.loads(archive.read("pass.json"))

    def generate_pass_fields(self, config, customer):
        return self.generate_pass_json(config, customer)["storeCard"]

    def test_logo_text_uses_configured_organization_name(self):
        config = sample_config()
        customer = Customer(id="customer", points=0, track_points={})
        config["organization_name"] = "Pizza Way"
        pass_json = self.generate_pass_json(config, customer)
        self.assertEqual(pass_json["logoText"], "Pizza Way")
        self.assertEqual(pass_json["organizationName"], "Pizza Way")

        config["organization_name"] = "Autre pizzeria"
        self.assertEqual(self.generate_pass_json(config, customer)["logoText"], "Autre pizzeria")

    def test_logo_text_setting_defaults_to_visible_and_requires_boolean(self):
        config = sample_config()
        customer = Customer(id="customer", points=0, track_points={})
        self.assertEqual(self.generate_pass_json(config, customer)["logoText"], "LoyaltyMonitor")
        config["apple_wallet_show_logo_text"] = False
        pass_json = self.generate_pass_json(config, customer)
        self.assertNotIn("logoText", pass_json)
        self.assertEqual(pass_json["organizationName"], "LoyaltyMonitor")
        config["apple_wallet_show_logo_text"] = "false"
        with self.assertRaisesRegex(ValueError, "apple_wallet_show_logo_text"):
            self.generate_pass_json(config, customer)

    def test_secondary_field_can_be_added_for_a_single_track(self):
        settings = {"fields": {"secondary": {
            "label": {"source": "text", "text": "Client"},
            "value": {"source": "customer_first_name", "text": ""},
        }}}
        (Path(self.directory.name) / "appearance.json").write_text(json.dumps(settings), encoding="utf-8")
        customer = Customer(id="customer", first_name="Alice", points=0, track_points={})
        card = self.generate_pass_fields({"program_name": "Loyalty"}, customer)
        self.assertEqual(card["secondaryFields"][0]["label"], "Client")
        self.assertEqual(card["secondaryFields"][0]["value"], "Alice")

    def test_customer_and_loyalty_sources_render_on_the_pass(self):
        config = sample_config()
        config.update({"business_phone": "+33123456789", "business_website": "https://example.com"})
        customer = Customer(
            id="customer", first_name="Alice", last_name="Émile", email="alice@example.com",
            phone_number="0600000000", points=9, track_points={"medium": 3, "large": 8},
            created_at=datetime(2024, 2, 1),
        )
        expected = {
            "customer_first_name": "Alice",
            "customer_last_name": "Émile",
            "customer_first_last": "Alice Émile",
            "customer_last_first": "Émile Alice",
            "customer_first_last_initial": "Alice É.",
            "customer_last_first_initial": "Émile A.",
            "customer_initials": "A. É.",
            "customer_email": "alice@example.com",
            "customer_phone": "0600000000",
            "customer_id": "customer",
            "customer_created_at": "01/02/2024",
            "customer_points": "9",
            "closest_objective": "Plus que 2 grandes pizzas !",
            "second_objective": "Encore 7 petites pizzas !",
            "closest_track": "Pizzas Grandes",
            "second_track": "Pizzas Petites",
            "track_points:medium": "3",
            "track_objective:medium": "Encore 7 petites pizzas !",
            "track_remaining:large": "2",
            "business_phone": "+33123456789",
            "business_website": "https://example.com",
        }
        for source, value in expected.items():
            with self.subTest(source=source):
                settings = {"fields": {"primary": {
                    "label": {"source": source, "text": ""},
                    "value": {"source": "default", "text": ""},
                }}}
                (Path(self.directory.name) / "appearance.json").write_text(json.dumps(settings), encoding="utf-8")
                card = self.generate_pass_fields(config, customer)
                self.assertEqual(card["primaryFields"][0]["label"], value)

    def test_configured_colors_and_default_colors_are_in_the_pass(self):
        config = sample_config()
        customer = Customer(id="customer", points=0, track_points={})
        pass_json = self.generate_pass_json(config, customer)
        self.assertEqual(pass_json["backgroundColor"], "rgb(22, 40, 130)")
        self.assertEqual(pass_json["foregroundColor"], "rgb(255, 255, 255)")
        self.assertEqual(pass_json["labelColor"], "rgb(200, 210, 255)")

        config["apple_wallet_colors"] = {
            "background_color": "rgb(24, 24, 24)",
            "label_color": "rgb(255, 125, 0)",
        }
        pass_json = self.generate_pass_json(config, customer)
        self.assertEqual(pass_json["backgroundColor"], "rgb(24, 24, 24)")
        self.assertEqual(pass_json["foregroundColor"], "rgb(255, 255, 255)")
        self.assertEqual(pass_json["labelColor"], "rgb(255, 125, 0)")
        config["apple_wallet_colors"]["foreground_color"] = "rgb(250, 250, 250)"
        pass_json = self.generate_pass_json(config, customer)
        self.assertEqual(pass_json["foregroundColor"], "rgb(250, 250, 250)")

    def test_invalid_color_configuration_is_rejected(self):
        customer = Customer(id="customer", points=0, track_points={})
        for colors in (
            None,
            {"background_color": "rgb(256, 0, 0)"},
            {"background_color": "#000000"},
            {"foreground_color": 123},
            {"background_colour": "rgb(0, 0, 0)"},
        ):
            with self.subTest(colors=colors):
                config = sample_config()
                config["apple_wallet_colors"] = colors
                with self.assertRaisesRegex(ValueError, "apple_wallet_colors"):
                    self.generate_pass_json(config, customer)

    def test_member_label_is_configurable_for_single_and_multiple_tracks(self):
        customer = Customer(id="customer", first_name="Customer", points=5, track_points={})
        for config in (sample_config(), {"program_name": "Loyalty"}):
            with self.subTest(config=config):
                fields = self.generate_pass_fields(config, customer)["backFields"]
                member = next(field for field in fields if field["key"] == "member")
                self.assertEqual(member["label"], "Member")
                config["apple_wallet_member_label"] = "BON APPÉTIT!"
                card = self.generate_pass_fields(config, customer)
                member = next(field for field in card["backFields"] if field["key"] == "member")
                self.assertEqual(member["label"], "BON APPÉTIT!")
                self.assertEqual(member["value"], "Customer")
                self.assertEqual(card["primaryFields"][0]["label"], "BON APPÉTIT!")

    def test_invalid_member_label_is_rejected(self):
        customer = Customer(id="customer", points=0, track_points={})
        for value in (None, "", "  ", 42):
            with self.subTest(value=value):
                config = sample_config()
                config["apple_wallet_member_label"] = value
                with self.assertRaisesRegex(ValueError, "apple_wallet_member_label"):
                    self.generate_pass_json(config, customer)

    def test_business_contacts_appear_on_back_for_single_and_multiple_tracks(self):
        customer = Customer(id="customer", points=5, track_points={})
        for config in (sample_config(), {"program_name": "Loyalty"}):
            with self.subTest(config=config):
                config.update({
                    "business_phone": " +33 1 23 45 67 89 ",
                    "business_website": " https://example.com/menu ",
                })
                fields = self.generate_pass_fields(config, customer)["backFields"]
                contacts = {field["key"]: field["value"] for field in fields}
                self.assertEqual(contacts["business_phone"], "+33 1 23 45 67 89")
                self.assertEqual(contacts["business_website"], "https://example.com/menu")
                self.assertEqual(contacts["customer_id"], "customer")

    def test_unset_contacts_are_omitted_and_partial_contacts_are_supported(self):
        config = sample_config()
        customer = Customer(id="customer", points=0, track_points={})
        fields = self.generate_pass_fields(config, customer)["backFields"]
        self.assertFalse(any(field["key"].startswith("business_") for field in fields))
        config.update({"business_phone": "", "business_website": "https://example.com/menu"})
        fields = self.generate_pass_fields(config, customer)["backFields"]
        self.assertIn("business_website", [field["key"] for field in fields])
        self.assertNotIn("business_phone", [field["key"] for field in fields])

    def test_invalid_contacts_are_rejected(self):
        customer = Customer(id="customer", points=0, track_points={})
        for key, value in (
            ("business_phone", 12345),
            ("business_phone", "call me"),
            ("business_website", None),
            ("business_website", "example.com/menu"),
            ("business_website", "https://example.com:invalid/menu"),
        ):
            with self.subTest(key=key, value=value):
                config = sample_config()
                config[key] = value
                with self.assertRaisesRegex(ValueError, key):
                    self.generate_pass_json(config, customer)

    def test_pass_shows_closest_objective_and_other_remaining_amount(self):
        config = sample_config()
        customer = Customer(
            id="customer", first_name="Customer", points=8,
            track_points={"medium": 5, "large": 3},
        )
        fields = self.generate_pass_fields(config, customer)
        self.assertEqual(fields["primaryFields"][0]["value"], "Plus que 5 petites pizzas !")
        self.assertEqual(
            [(field["label"], field["value"]) for field in fields["secondaryFields"]],
            [("Pizzas Grandes", "Encore 7 grandes pizzas !")],
        )
        self.assertNotIn("auxiliaryFields", fields)

    def test_legacy_single_track_uses_the_existing_points_balance(self):
        config = {
            "program_name": "Loyalty",
            "rewards": [{"points_required": 10, "status_template": "{remaining} left"}],
        }
        customer = Customer(id="customer", points=5, track_points={})
        fields = self.generate_pass_fields(config, customer)
        self.assertEqual(fields["primaryFields"][0]["value"], "5 left")
        self.assertNotIn("secondaryFields", fields)

    def test_reward_availability_is_independent_for_each_track(self):
        config = sample_config()
        customer = Customer(
            id="customer", points=13, track_points={"medium": 10, "large": 3}
        )
        fields = self.generate_pass_fields(config, customer)
        self.assertEqual(fields["primaryFields"][0]["value"], "Prochaine petite pizza offerte !")
        self.assertEqual(fields["secondaryFields"][0]["value"], "Encore 7 grandes pizzas !")

    def test_objective_wording_threshold_singular_completion_and_tie(self):
        config = sample_config()
        for medium, large, first, second in (
            (0, 0, "Encore 10 grandes pizzas !", "Encore 10 petites pizzas !"),
            (5, 5, "Plus que 5 grandes pizzas !", "Plus que 5 petites pizzas !"),
            (9, 7, "Plus que 1 petite pizza !", "Plus que 3 grandes pizzas !"),
            (9, 10, "Prochaine grande pizza offerte !", "Plus que 1 petite pizza !"),
            (12, 10, "Prochaine grande pizza offerte !", "Prochaine petite pizza offerte !"),
        ):
            with self.subTest(medium=medium, large=large):
                customer = Customer(
                    id="customer", points=medium + large,
                    track_points={"medium": medium, "large": large},
                )
                fields = self.generate_pass_fields(config, customer)
                self.assertEqual(fields["primaryFields"][0]["value"], first)
                self.assertEqual(fields["secondaryFields"][0]["value"], second)

    def test_invalid_apple_messages_and_priority_are_reported(self):
        customer = Customer(id="customer", points=0, track_points={})
        config = sample_config()
        config["rewards"][0]["apple_wallet_messages"] = {"singular": "pizza"}
        with self.assertRaisesRegex(ValueError, "apple_wallet_messages"):
            self.generate_pass_fields(config, customer)
        config["rewards"][0]["apple_wallet_messages"] = None
        with self.assertRaisesRegex(ValueError, "apple_wallet_messages"):
            self.generate_pass_fields(config, customer)
        config = sample_config()
        config["tracks"][1]["apple_wallet_priority"] = "1"
        with self.assertRaisesRegex(ValueError, "priority"):
            self.generate_pass_fields(config, customer)

    def test_additional_tracks_are_available_on_the_back(self):
        config = sample_config()
        config["tracks"].append({"id": "other", "name": "Other pizzas"})
        config["rewards"].append({
            "track_id": "other", "points_required": 10, "status_template": "{remaining} left"
        })
        customer = Customer(
            id="customer", points=10, track_points={"medium": 5, "large": 3, "other": 2}
        )
        fields = self.generate_pass_fields(config, customer)
        self.assertTrue(any(
            field["label"] == "Other pizzas" and field["value"] == "2 — 8 left"
            for field in fields["backFields"]
        ))
        customer.track_points = {"medium": 5, "large": 3, "other": 9}
        fields = self.generate_pass_fields(config, customer)
        self.assertEqual(fields["primaryFields"][0]["value"], "1 left")
        self.assertEqual(fields["secondaryFields"][0]["value"], "Plus que 5 petites pizzas !")

    def test_tracks_without_rewards_follow_tracks_with_objectives(self):
        config = sample_config()
        config["tracks"].insert(0, {"id": "other", "name": "Other"})
        customer = Customer(id="customer", points=0, track_points={})
        fields = self.generate_pass_fields(config, customer)
        self.assertEqual(fields["primaryFields"][0]["value"], "Encore 10 grandes pizzas !")
        self.assertEqual(fields["secondaryFields"][0]["value"], "Encore 10 petites pizzas !")


if __name__ == "__main__":
    unittest.main()
