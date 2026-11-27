import hashlib
import io
import json
import tempfile
import unittest
import zipfile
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
            {"id": "large", "name": "Pizzas Grandes"},
        ],
        "rewards": [
            {"track_id": "medium", "points_required": 10,
             "status_template": "Encore {remaining} petite(s) pizza(s) !"},
            {"track_id": "large", "points_required": 10,
             "status_template": "Encore {remaining} grande(s) pizza(s) !"},
        ],
    }


class AppleWalletPassIconTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.icon_path = Path(self.directory.name) / "icon.png"
        self.service = AppleWalletService("pass.example", "TEAM", "", "", "")

    def create_pass(self):
        return self.service.create_pass(
            "customer", "Customer", [{"name": "Points", "points": 1, "status": "Status"}],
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
        for config, field_type in (
            (sample_config(), "primaryFields"),
            ({"program_name": "Loyalty"}, "auxiliaryFields"),
        ):
            with self.subTest(field_type=field_type):
                fields = self.generate_pass_fields(config, customer)[field_type]
                member = next(field for field in fields if field["key"] == "member")
                self.assertEqual(member["label"], "Member")
                config["apple_wallet_member_label"] = "BON APPÉTIT!"
                fields = self.generate_pass_fields(config, customer)[field_type]
                member = next(field for field in fields if field["key"] == "member")
                self.assertEqual(member["label"], "BON APPÉTIT!")
                self.assertEqual(member["value"], "Customer")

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

    def test_pass_shows_each_track_balance_and_its_own_status(self):
        config = sample_config()
        customer = Customer(
            id="customer", first_name="Customer", points=8,
            track_points={"medium": 5, "large": 3},
        )
        fields = self.generate_pass_fields(config, customer)
        self.assertEqual(
            [(field["label"], field["value"]) for field in fields["secondaryFields"]],
            [("Pizzas Petites", "5 — Encore 5 petite(s) pizza(s) !")],
        )
        self.assertEqual(
            [(field["label"], field["value"]) for field in fields["auxiliaryFields"]],
            [("Pizzas Grandes", "3 — Encore 7 grande(s) pizza(s) !")],
        )

    def test_legacy_single_track_uses_the_existing_points_balance(self):
        config = {
            "program_name": "Loyalty",
            "rewards": [{"points_required": 10, "status_template": "{remaining} left"}],
        }
        customer = Customer(id="customer", points=5, track_points={})
        fields = self.generate_pass_fields(config, customer)
        self.assertEqual(fields["primaryFields"][0]["value"], 5)
        self.assertEqual(fields["secondaryFields"][0]["value"], "5 left")

    def test_reward_availability_is_independent_for_each_track(self):
        config = sample_config()
        customer = Customer(
            id="customer", points=13, track_points={"medium": 10, "large": 3}
        )
        fields = self.generate_pass_fields(config, customer)
        self.assertEqual(fields["secondaryFields"][0]["value"], "10 — Récompense disponible !")
        self.assertEqual(fields["auxiliaryFields"][0]["value"], "3 — Encore 7 grande(s) pizza(s) !")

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


if __name__ == "__main__":
    unittest.main()
