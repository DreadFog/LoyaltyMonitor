"""Configurable content for Apple Wallet fields."""

import re
from typing import TypedDict

from app.loyalty import get_config_tracks


class FieldContent(TypedDict):
    source: str
    text: str


class FieldSetting(TypedDict):
    label: FieldContent
    value: FieldContent


SOURCES = (
    ("default", "Contenu actuel"),
    ("text", "Texte libre"),
    ("customer_first_name", "Prénom"),
    ("customer_last_name", "Nom"),
    ("customer_first_last", "Prénom Nom"),
    ("customer_last_first", "Nom Prénom"),
    ("customer_first_last_initial", "Prénom et initiale du nom"),
    ("customer_last_first_initial", "Nom et initiale du prénom"),
    ("customer_initials", "Initiales du prénom et du nom"),
    ("customer_email", "E-mail du client"),
    ("customer_phone", "Téléphone du client"),
    ("customer_id", "Identifiant du client"),
    ("customer_created_at", "Date de création du compte"),
    ("customer_points", "Points du compte (solde historique)"),
    ("closest_objective", "Objectif le plus proche"),
    ("second_objective", "Deuxième objectif le plus proche"),
    ("closest_track", "Catégorie de l’objectif le plus proche"),
    ("second_track", "Catégorie du deuxième objectif"),
    ("business_phone", "Téléphone du commerce"),
    ("business_website", "Site web du commerce"),
)
NAME_SOURCES = SOURCES[2:9]


def field_slots(config: dict) -> list[tuple[str, str]]:
    slots = [
        ("primary", "Recto — champ principal"),
        ("secondary", "Recto — champ secondaire"),
        ("back_customer_id", "Verso — identifiant"),
        ("back_member", "Verso — membre"),
        ("back_business_phone", "Verso — téléphone du commerce"),
        ("back_business_website", "Verso — site web du commerce"),
    ]
    slots.extend(
        (f"back_track:{track['id']}", f"Verso — catégorie {track.get('name', track['id'])}")
        for track in get_config_tracks(config)
    )
    return slots


def field_sources(config: dict) -> list[tuple[str, str]]:
    sources = list(SOURCES)
    for track in get_config_tracks(config):
        track_id = track["id"]
        name = track.get("name", track_id)
        sources.extend([
            (f"track_points:{track_id}", f"Points — {name}"),
            (f"track_objective:{track_id}", f"Objectif — {name}"),
            (f"track_remaining:{track_id}", f"Points restants — {name}"),
        ])
    return sources


def field_settings(config: dict, settings: object) -> dict[str, FieldSetting]:
    if not isinstance(settings, dict):
        raise ValueError("La configuration des champs Apple doit être un objet.")
    slots = dict(field_slots(config))
    sources = dict(field_sources(config))
    if any(
        not isinstance(slot, str) or (
            slot not in slots and not re.fullmatch(r"custom_[1-9][0-9]*", slot)
        )
        for slot in settings
    ):
        raise ValueError("La configuration contient un emplacement Apple inconnu.")
    slots.update({slot: "Champ personnalisé" for slot in settings if slot not in slots})
    result: dict[str, FieldSetting] = {}
    for slot in slots:
        setting = settings.get(slot)
        if setting is None and slot not in settings:
            result[slot] = {
                "label": {"source": "default", "text": ""},
                "value": {"source": "default", "text": ""},
            }
            continue
        if not isinstance(setting, dict) or set(setting) != {"label", "value"}:
            raise ValueError(f"La configuration du champ Apple {slot} est invalide.")
        parts: dict[str, FieldContent] = {}
        for part in ("label", "value"):
            content = setting[part]
            if not isinstance(content, dict) or set(content) != {"source", "text"}:
                raise ValueError(f"La configuration du champ Apple {slot} est invalide.")
            source, text = content["source"], content["text"]
            if not isinstance(source, str) or source not in sources:
                raise ValueError(f"La source du champ Apple {slot} est invalide.")
            if not isinstance(text, str) or len(text) > 500:
                raise ValueError(f"Le texte du champ Apple {slot} est invalide ou trop long.")
            parts[part] = {"source": source, "text": text}
        result[slot] = {"label": parts["label"], "value": parts["value"]}
    return result


def back_field_order(config: dict, settings: dict[str, FieldSetting], order: object) -> list[str]:
    slots = dict(field_slots(config))
    if order is None:
        result = []
        for slot in slots:
            if not slot.startswith("back_"):
                continue
            if slot in ("back_business_phone", "back_business_website"):
                key = slot.removeprefix("back_")
                if not config.get(key) and all(
                    content["source"] == "default" for content in settings[slot].values()
                ):
                    continue
            result.append(slot)
        return result
    if not isinstance(order, list):
        raise ValueError("La liste des champs au verso est invalide.")
    seen = set()
    for slot in order:
        if not isinstance(slot, str) or slot in seen or (
            not slot.startswith("back_") and not re.fullmatch(r"custom_[1-9][0-9]*", slot)
        ) or slot not in settings:
            raise ValueError("La liste des champs au verso contient un emplacement invalide.")
        seen.add(slot)
    return list(order)
