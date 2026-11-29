"""Apple-only appearance overrides, kept separate from loyalty configuration."""

import base64
import copy
from contextlib import contextmanager
import fcntl
import hashlib
import io
import json
import os
import re
import stat
import tempfile
import warnings
from pathlib import Path

from flask import current_app
from PIL import Image, UnidentifiedImageError

from app.wallet.apple_fields import back_field_order, field_settings, field_slots
from app.wallet.apple_wallet import COLOR_DEFAULTS, contact_fields, pass_colors

IMAGE_LIMIT = 1024 * 1024
IMAGE_KINDS = ("icon", "logo", "strip")
TEXT_FIELDS = (
    "organization_name", "program_name", "program_description",
    "business_phone", "business_website", "apple_wallet_member_label",
)


def customization_dir() -> Path:
    return Path(current_app.config["APPLE_WALLET_CUSTOMIZATION_DIR"])


def _read_customization(path: Path) -> dict | None:
    try:
        with path.open("r", encoding="utf-8") as source:
            data = json.load(source)
    except FileNotFoundError:
        return None
    if not isinstance(data, dict):
        raise ValueError("La personnalisation Apple enregistrée est invalide.")
    return data


def _match_directory_owner(directory: Path, fd: int) -> None:
    directory_owner = directory.stat()
    file_owner = os.fstat(fd)
    if os.geteuid() == 0 and (
        file_owner.st_uid != directory_owner.st_uid
        or file_owner.st_gid != directory_owner.st_gid
    ):
        os.fchown(fd, directory_owner.st_uid, directory_owner.st_gid)


@contextmanager
def _exclusive_lock(directory: Path):
    fd = os.open(directory / ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
            raise ValueError("Le fichier de verrouillage Apple est invalide.")
        _match_directory_owner(directory, lock.fileno())
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _write_customization(directory: Path, data: dict, *, only_if_missing: bool = False) -> None:
    fd, temporary = tempfile.mkstemp(prefix=".appearance-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            _match_directory_owner(directory, target.fileno())
            json.dump(data, target, ensure_ascii=False, indent=2)
            target.flush()
            os.fsync(target.fileno())
        destination = directory / "appearance.json"
        if only_if_missing:
            try:
                os.link(temporary, destination)
            except FileExistsError:
                pass
        else:
            os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load_customization() -> dict:
    directory = customization_dir()
    path = directory / "appearance.json"
    data = _read_customization(path)
    legacy = current_app.config.get("APPLE_WALLET_LEGACY_CUSTOMIZATION_DIR")
    if not legacy:
        return data if data is not None else {}
    legacy_path = Path(legacy) / "appearance.json"
    marker = directory / ".legacy-migrated"
    if marker.exists() or not legacy_path.exists():
        return data if data is not None else {}
    directory.mkdir(parents=True, exist_ok=True)
    with _exclusive_lock(directory):
        data = _read_customization(path)
        if not marker.exists() and data is None:
            legacy_data = _read_customization(legacy_path)
            if legacy_data is not None:
                _write_customization(directory, legacy_data, only_if_missing=True)
                data = _read_customization(path)
        if data is not None:
            marker.touch(exist_ok=True)
    return data if data is not None else {}


def reward_key(reward: dict) -> str:
    return str(reward.get("id") or f"track:{reward.get('track_id', 'default')}")


def effective_apple_config(config: dict, customization: dict) -> tuple[dict, dict[str, io.BytesIO]]:
    result = copy.deepcopy(config)
    result.update(customization.get("text", {}))
    if "show_logo_text" in customization:
        result["apple_wallet_show_logo_text"] = customization["show_logo_text"]
    result["apple_wallet_fields"] = field_settings(result, customization.get("fields", {}))
    order = customization.get("back_order")
    if "back_order" in customization and order is None:
        raise ValueError("La liste des champs au verso est invalide.")
    result["apple_wallet_back_order"] = back_field_order(result, result["apple_wallet_fields"], order)
    if not isinstance(result.get("apple_wallet_colors", {}), dict):
        raise ValueError("apple_wallet_colors must be an object.")
    result["apple_wallet_colors"] = {
        **result.get("apple_wallet_colors", {}),
        **customization.get("colors", {}),
    }
    for track in result.get("tracks", []):
        track_name = customization.get("track_names", {}).get(track["id"])
        if track_name is not None:
            track["name"] = track_name
        priority = customization.get("priorities", {}).get(track["id"])
        if priority is not None:
            track["apple_wallet_priority"] = priority
    for reward in result.get("rewards", []):
        overrides = customization.get("messages", {})
        key = reward_key(reward)
        if key in overrides:
            if overrides[key] is None:
                reward.pop("apple_wallet_messages", None)
            else:
                reward["apple_wallet_messages"] = overrides[key]
    image_settings = customization.get("images", {})
    if not isinstance(image_settings, dict) or image_settings.keys() - set(IMAGE_KINDS):
        raise ValueError("La configuration des images Apple est invalide.")
    image_config = result.get("apple_wallet_images", {})
    if not isinstance(image_config, dict):
        raise ValueError("apple_wallet_images must contain only icon, logo, or strip paths.")
    images = {}
    for kind, value in image_settings.items():
        if value is None:
            image_config.pop(kind, None)
        else:
            images[kind] = io.BytesIO(base64.b64decode(value, validate=True))
    result["apple_wallet_images"] = image_config
    return result, images


def revision(config: dict, customization: dict) -> str:
    data = json.dumps([config, customization], sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def rgb_to_hex(value: str) -> str:
    match = re.fullmatch(r"rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)", value)
    if not match or any(int(part) > 255 for part in match.groups()):
        raise ValueError("La couleur enregistrée est invalide.")
    return "#" + "".join(f"{int(part):02x}" for part in match.groups())


def color_values(config: dict) -> dict[str, str]:
    colors = config.get("apple_wallet_colors", {})
    pass_colors(colors)
    return {
        key: rgb_to_hex(colors.get(key, default))
        for key, (_, default) in COLOR_DEFAULTS.items()
    }


def validate_image(data: bytes, kind: str) -> None:
    if len(data) > IMAGE_LIMIT:
        raise ValueError(f"L’image {kind} dépasse 1 Mo.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                if image.format != "PNG":
                    raise ValueError(f"L’image {kind} doit être un PNG.")
                if image.width * image.height > 10_000_000:
                    raise ValueError(f"L’image {kind} est trop grande (10 millions de pixels maximum).")
                if kind == "icon" and image.width != image.height:
                    raise ValueError("L’icône doit être carrée.")
                image.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as exc:
        raise ValueError(f"L’image {kind} est invalide.") from exc


def save_customization(config: dict, form, files) -> None:
    directory = customization_dir()
    load_customization()
    directory.mkdir(parents=True, exist_ok=True)
    with _exclusive_lock(directory):
        old = _read_customization(directory / "appearance.json")
        if old is None:
            old = {}
        if form.get("revision") != revision(config, old):
            raise ValueError("La configuration a changé. Rechargez la page avant d’enregistrer.")
        values = {}
        for key in TEXT_FIELDS:
            value = form.get(key, "").strip()
            if len(value) > 500 or (key in {
                "organization_name", "program_name", "apple_wallet_member_label"
            } and not value):
                raise ValueError(f"Le champ {key} est vide ou trop long.")
            values[key] = value
        contact_fields(values["business_phone"], values["business_website"])
        colors = {}
        for key in COLOR_DEFAULTS:
            value = form.get(key, "")
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
                raise ValueError(f"La couleur {key} est invalide.")
            rgb = tuple(int(value[index:index + 2], 16) for index in (1, 3, 5))
            colors[key] = f"rgb({rgb[0]}, {rgb[1]}, {rgb[2]})"
        pass_colors(colors)

        priorities = {}
        track_names = {}
        for index, track in enumerate(config.get("tracks", [])):
            name = form.get(f"track_{index}_name", "").strip()
            if not name or len(name) > 100:
                raise ValueError("Le nom de catégorie doit contenir entre 1 et 100 caractères.")
            track_names[track["id"]] = name
            try:
                priority = int(form.get(f"track_{index}_priority", ""))
            except ValueError as exc:
                raise ValueError(
                    f"La priorité de {track.get('name', track['id'])} doit être un entier."
                ) from exc
            if not -1000 <= priority <= 1000:
                raise ValueError("La priorité doit être comprise entre -1000 et 1000.")
            priorities[track["id"]] = priority

        messages = {}
        keys = set()
        for index, reward in enumerate(config.get("rewards", [])):
            key = reward_key(reward)
            if key in keys:
                raise ValueError("Chaque récompense doit avoir un identifiant unique.")
            keys.add(key)
            if form.get(f"reward_{index}_enabled"):
                message = {
                    field: form.get(f"reward_{index}_{field}", "").strip()
                    for field in ("singular", "plural", "complete")
                }
                if any(not value or len(value) > 200 for value in message.values()):
                    raise ValueError("Chaque message Apple doit contenir entre 1 et 200 caractères.")
                messages[key] = message
            else:
                messages[key] = None

        images = dict(old.get("images", {}))
        for kind in IMAGE_KINDS:
            remove_values = form.getlist(f"remove_{kind}")
            if remove_values not in ([], [""], ["1"]):
                raise ValueError(f"L’option de suppression de l’image {kind} est invalide.")
            removed = remove_values == ["1"] or (
                not remove_values and kind in images and images[kind] is None
            )
            reset = bool(form.get(f"reset_{kind}"))
            upload = files.get(kind)
            if removed and (reset or (upload and upload.filename)):
                raise ValueError(f"Choisissez une seule action pour l’image {kind}.")
            if removed:
                images[kind] = None
                continue
            if reset or (remove_values == [""] and kind in images and images[kind] is None):
                images.pop(kind, None)
            if upload and upload.filename:
                data = upload.stream.read(IMAGE_LIMIT + 1)
                validate_image(data, kind)
                images[kind] = base64.b64encode(data).decode("ascii")
        logo_text_values = form.getlist("show_logo_text")
        if logo_text_values not in ([], ["1"]):
            raise ValueError("L’option d’affichage du nom de la marque est invalide.")
        fields = {}
        for index, (slot, _) in enumerate(field_slots(config)[:2]):
            fields[slot] = {
                part: {
                    "source": form.get(f"field_{index}_{part}_source"),
                    "text": form.get(f"field_{index}_{part}_text"),
                }
                for part in ("label", "value")
            }
        order = form.getlist("back_order")
        for slot in order:
            fields[slot] = {
                part: {
                    "source": form.get(f"back_{slot}_{part}_source"),
                    "text": form.get(f"back_{slot}_{part}_text"),
                }
                for part in ("label", "value")
            }
        fields = field_settings(config, fields)
        back_field_order(config, fields, order)
        fields = {
            slot: setting for slot, setting in fields.items()
            if slot.startswith("custom_") or any(
                content["source"] != "default" or content["text"] for content in setting.values()
            )
        }
        new = {"text": values, "show_logo_text": bool(logo_text_values),
               "colors": colors, "track_names": track_names, "priorities": priorities,
               "messages": messages, "images": images, "fields": fields, "back_order": order}
        _write_customization(directory, new)
