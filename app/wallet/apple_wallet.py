"""Apple Wallet (.pkpass) integration.

Required environment variables
--------------------------------
APPLE_PASS_TYPE_ID   — e.g. pass.com.yourcompany.loyalty
APPLE_TEAM_ID        — 10-character Apple Developer Team ID
APPLE_CERT_PEM       — Path to (or PEM content of) your Pass Type certificate
APPLE_KEY_PEM        — Path to (or PEM content of) the corresponding private key
APPLE_WWDR_PEM       — Path to (or PEM content of) the Apple WWDR intermediate cert
                       Download from https://www.apple.com/certificateauthority/

Setup steps
-----------
1. Enrol in the Apple Developer Program.
2. In the Certificates section, create a Pass Type ID and generate a certificate.
3. Export the .p12 file and convert:
       openssl pkcs12 -in cert.p12 -nokeys -clcerts -out apple-cert.pem
       openssl pkcs12 -in cert.p12 -nocerts -nodes  -out apple-key.pem
4. Download the WWDR G4 certificate from Apple and convert if needed:
       openssl x509 -inform DER -in AppleWWDRCAG4.cer -out apple-wwdr.pem
5. Set the env vars to the file paths.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from pathlib import Path
from typing import NotRequired, TypedDict
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.serialization.pkcs7 import (
    PKCS7Options,
    PKCS7SignatureBuilder,
)
from PIL import Image, ImageOps

from app.wallet.apple_fields import FieldSetting


ICON_PATH = Path(__file__).resolve().parent.parent / "wallet_data" / "icon.png"

COLOR_DEFAULTS = {
    "foreground_color": ("foregroundColor", "rgb(255, 255, 255)"),
    "background_color": ("backgroundColor", "rgb(22, 40, 130)"),
    "label_color": ("labelColor", "rgb(200, 210, 255)"),
}


def pass_colors(colors: dict[str, str]) -> dict[str, str]:
    if not isinstance(colors, dict) or colors.keys() - COLOR_DEFAULTS.keys():
        raise ValueError("apple_wallet_colors must contain only supported color keys.")
    result = {}
    for key, (pass_key, default) in COLOR_DEFAULTS.items():
        color = colors.get(key, default)
        match = (
            re.fullmatch(
                r"rgb\(\s*([0-9]{1,3})\s*,\s*([0-9]{1,3})\s*,\s*([0-9]{1,3})\s*\)",
                color,
            )
            if isinstance(color, str) else None
        )
        if match is None or any(int(channel) > 255 for channel in match.groups()):
            raise ValueError(
                f"apple_wallet_colors.{key} must be rgb(r, g, b) with values from 0 to 255."
            )
        result[pass_key] = color
    return result


def contact_fields(business_phone: str, business_website: str) -> list[dict[str, str]]:
    fields = []
    if not isinstance(business_phone, str):
        raise ValueError("business_phone must be a string.")
    phone = business_phone.strip()
    if phone:
        if not re.fullmatch(r"\+?[0-9 ()\-.]+", phone) or not re.search(r"[0-9]", phone):
            raise ValueError("business_phone must be a phone number.")
        fields.append({"key": "business_phone", "label": "Phone", "value": phone})

    if not isinstance(business_website, str):
        raise ValueError("business_website must be a string.")
    website = business_website.strip()
    if website:
        try:
            parsed = urlsplit(website)
            valid_website = (
                parsed.scheme in ("http", "https")
                and bool(parsed.hostname)
                and parsed.username is None
                and parsed.password is None
                and (parsed.port is None or parsed.port > 0)
                and not any(char.isspace() or ord(char) < 32 for char in website)
            )
        except ValueError:
            valid_website = False
        if not valid_website:
            raise ValueError("business_website must be a valid HTTP(S) URL.")
        fields.append({"key": "business_website", "label": "Website", "value": website})
    return fields


def validate_show_logo_text(value: bool) -> bool:
    if not isinstance(value, bool):
        raise ValueError("apple_wallet_show_logo_text must be a boolean.")
    return value


class AppleWalletTrack(TypedDict):
    id: NotRequired[str]
    name: str
    points: int
    status: str
    objective: str
    remaining: int | None
    priority: int


class AppleWalletService:
    def __init__(
        self,
        pass_type_id: str,
        team_id: str,
        cert_pem: str,
        key_pem: str,
        wwdr_pem: str,
    ) -> None:
        self.pass_type_id = pass_type_id
        self.team_id = team_id
        self._cert_pem = cert_pem
        self._key_pem = key_pem
        self._wwdr_pem = wwdr_pem

    # ── public API ────────────────────────────────────────────────────────────

    def create_pass(
        self,
        customer_id: str,
        customer_name: str,
        tracks: list[AppleWalletTrack],
        program_name: str,
        organization_name: str,
        *,
        web_service_url: str | None = None,
        authentication_token: str | None = None,
        colors: dict[str, str] | None = None,
        images: dict[str, Path | io.BytesIO] | None = None,
        business_phone: str = "",
        business_website: str = "",
        member_label: str = "Member",
        show_logo_text: bool = True,
        fields: dict[str, FieldSetting] | None = None,
        field_values: dict[str, str] | None = None,
        back_order: list[str] | None = None,
    ) -> io.BytesIO:
        """Build and return an in-memory .pkpass ZIP buffer."""
        if not tracks:
            raise ValueError("An Apple Wallet pass requires at least one loyalty track.")
        if not isinstance(member_label, str) or not member_label.strip():
            raise ValueError("apple_wallet_member_label must be a non-empty string.")
        member_label = member_label.strip()
        validate_show_logo_text(show_logo_text)

        if colors is None:
            colors = {}
        colors_for_pass = pass_colors(colors)

        back_fields = [
            {"key": "customer_id", "label": "Customer ID", "value": customer_id},
            {"key": "member", "label": member_label, "value": customer_name},
        ]
        back_fields.extend(contact_fields(business_phone, business_website))

        for index, track in enumerate(tracks):
            back_fields.append({
                "key": f"track_details_{index}",
                "label": track["name"],
                "value": f'{track["points"]} — {track["status"]}',
            })
        ordered_tracks = sorted(
            tracks,
            key=lambda track: (
                track["remaining"] is None,
                track["remaining"] if track["remaining"] is not None else 0,
                -track["priority"],
            ),
        )
        values = dict(field_values or {})
        values.update({
            "customer_id": customer_id,
            "closest_objective": ordered_tracks[0]["objective"],
            "closest_track": ordered_tracks[0]["name"],
            "second_objective": ordered_tracks[1]["objective"] if len(ordered_tracks) > 1 else "",
            "second_track": ordered_tracks[1]["name"] if len(ordered_tracks) > 1 else "",
            "business_phone": business_phone.strip(),
            "business_website": business_website.strip(),
        })

        def customize(slot: str, original: dict[str, str] | None, key: str) -> dict[str, str] | None:
            setting = (fields or {}).get(slot)
            if setting is None or all(setting[part]["source"] == "default" for part in ("label", "value")):
                return original
            result = dict(original) if original is not None else {"key": key, "label": "", "value": ""}
            for part in ("label", "value"):
                content = setting[part]
                source = content["source"]
                if source == "text":
                    result[part] = content["text"]
                elif source != "default":
                    if source not in values:
                        raise ValueError(f"Unknown Apple Wallet field source: {source}")
                    result[part] = values[source]
            return result

        back_by_key = {field["key"]: field for field in back_fields}
        back_slots = [
            ("back_customer_id", "customer_id"),
            ("back_member", "member"),
            ("back_business_phone", "business_phone"),
            ("back_business_website", "business_website"),
        ]
        back_slots.extend(
            (f"back_track:{track.get('id', index)}", f"track_details_{index}")
            for index, track in enumerate(tracks)
        )
        back_keys = dict(back_slots)
        if back_order is not None:
            back_slots = [
                (slot, back_keys[slot] if slot in back_keys else slot)
                for slot in back_order
            ]
        customized_back = [
            field for slot, key in back_slots
            if (field := customize(slot, back_by_key.get(key), key)) is not None
        ]
        primary = customize(
            "primary",
            {"key": "objective", "label": member_label, "value": ordered_tracks[0]["objective"]},
            "objective",
        )
        secondary = customize(
            "secondary",
            {
                "key": "next_objective",
                "label": ordered_tracks[1]["name"],
                "value": ordered_tracks[1]["objective"],
            } if len(ordered_tracks) > 1 else None,
            "next_objective",
        )
        store_card = {
            "primaryFields": [primary],
            "backFields": customized_back,
        }
        if secondary is not None:
            store_card["secondaryFields"] = [secondary]

        pass_dict = {
            "formatVersion": 1,
            "passTypeIdentifier": self.pass_type_id,
            "serialNumber": customer_id,
            "teamIdentifier": self.team_id,
            "organizationName": organization_name,
            "description": program_name,
            "storeCard": store_card,
            "barcode": {
                "message": customer_id,
                "format": "PKBarcodeFormatQR",
                "messageEncoding": "iso-8859-1",
                "altText": customer_id[:8],
            },
            **colors_for_pass,
        }
        if show_logo_text:
            pass_dict["logoText"] = organization_name
        if (web_service_url is None) != (authentication_token is None):
            raise ValueError("Apple Wallet updates require both a URL and an authentication token.")
        if web_service_url is not None:
            pass_dict["webServiceURL"] = web_service_url
            pass_dict["authenticationToken"] = authentication_token

        pass_files = {
            "pass.json": json.dumps(pass_dict, ensure_ascii=False).encode("utf-8")
        }
        image_paths = {"icon": ICON_PATH, **(images or {})}
        for kind, size in (("icon", (29, 29)), ("logo", (160, 50)), ("strip", (375, 123))):
            if kind not in image_paths:
                continue
            path = image_paths[kind]
            with Image.open(path) as source:
                if source.format != "PNG":
                    raise ValueError(f"Apple Wallet {kind} must be a PNG: {path}")
                if kind == "icon" and source.width != source.height:
                    raise ValueError(f"Apple Wallet icon must be square: {path}")
                image = source.convert("RGBA")
                for scale, suffix in ((1, ""), (2, "@2x"), (3, "@3x")):
                    dimensions = (size[0] * scale, size[1] * scale)
                    if kind == "strip":
                        resized = ImageOps.fit(image, dimensions, Image.Resampling.LANCZOS)
                    else:
                        resized = ImageOps.contain(image, dimensions, Image.Resampling.LANCZOS)
                    output = io.BytesIO()
                    resized.save(output, "PNG")
                    pass_files[f"{kind}{suffix}.png"] = output.getvalue()

        manifest = {
            name: hashlib.sha1(content).hexdigest()
            for name, content in pass_files.items()
        }
        manifest_json: bytes = json.dumps(manifest).encode("utf-8")

        signature: bytes = self._sign(manifest_json)

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, content in pass_files.items():
                zf.writestr(name, content)
            zf.writestr("manifest.json", manifest_json)
            zf.writestr("signature", signature)
        buf.seek(0)
        return buf

    # ── internal ──────────────────────────────────────────────────────────────

    def _sign(self, data: bytes) -> bytes:
        """Return a DER-encoded detached PKCS#7 / CMS signature."""
        _enc = lambda s: s.encode("utf-8") if isinstance(s, str) else s

        cert = x509.load_pem_x509_certificate(_enc(self._cert_pem))
        key = serialization.load_pem_private_key(_enc(self._key_pem), password=None)
        wwdr = x509.load_pem_x509_certificate(_enc(self._wwdr_pem))

        return (
            PKCS7SignatureBuilder()
            .set_data(data)
            .add_signer(cert, key, hashes.SHA256())
            .add_certificate(wwdr)
            .sign(serialization.Encoding.DER, [PKCS7Options.DetachedSignature])
        )
