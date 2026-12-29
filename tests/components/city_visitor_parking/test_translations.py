"""Tests for translation files."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

BASE = Path("custom_components/city_visitor_parking")


def test_translation_files_parse() -> None:
    """Ensure translations exist and parse as JSON."""
    files = [
        BASE / "translations" / "en.json",
        BASE / "translations" / "nl.json",
    ]

    for path in files:
        assert path.exists()
        json.loads(path.read_text(encoding="utf-8"))


def test_every_form_field_is_explained() -> None:
    """A field without an explanation leaves the user guessing what to enter."""
    for language in ("en", "nl"):
        path = BASE / "translations" / f"{language}.json"
        texts = json.loads(path.read_text(encoding="utf-8"))
        steps = [*texts["config"]["step"].values(), *texts["options"]["step"].values()]
        sections = [
            section for step in steps for section in step.get("sections", {}).values()
        ]
        for form in [*steps, *sections]:
            explained = form.get("data_description", {}).keys()
            assert form.get("data", {}).keys() == explained


def test_icons_belong_to_existing_sensors_and_services() -> None:
    """A renamed sensor or service must not silently lose its icon."""
    icons = json.loads((BASE / "icons.json").read_text(encoding="utf-8"))
    names = json.loads((BASE / "translations/en.json").read_text(encoding="utf-8"))
    services = yaml.safe_load((BASE / "services.yaml").read_text(encoding="utf-8"))

    assert icons["entity"]["sensor"].keys() <= names["entity"]["sensor"].keys()
    assert icons["services"].keys() == services.keys()
