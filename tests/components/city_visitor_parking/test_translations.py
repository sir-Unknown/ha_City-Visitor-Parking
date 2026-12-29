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


def test_icons_belong_to_existing_sensors_and_services() -> None:
    """A renamed sensor or service must not silently lose its icon."""
    icons = json.loads((BASE / "icons.json").read_text(encoding="utf-8"))
    names = json.loads((BASE / "translations/en.json").read_text(encoding="utf-8"))
    services = yaml.safe_load((BASE / "services.yaml").read_text(encoding="utf-8"))

    assert icons["entity"]["sensor"].keys() <= names["entity"]["sensor"].keys()
    assert icons["services"].keys() == services.keys()
