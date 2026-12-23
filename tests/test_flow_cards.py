"""The declared Flow cards match the app's code and Homey's own cards."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.lib.common.capabilities import (
    DIGITAL_INPUTS,
    POOL_CAPABILITIES,
    PROBLEM_CAPABILITIES,
    TARGET_SETTERS,
    alarm_card_id,
)
from app.lib.PoolstationControllerDevice import DIGITAL_INPUT_TRIGGERS

COMPOSE = Path(__file__).resolve().parents[1] / ".homeycompose"
LANGUAGES = {
    "en",
    "ar",
    "da",
    "de",
    "es",
    "fr",
    "it",
    "ko",
    "nl",
    "no",
    "pl",
    "ru",
    "sv",
}


def load_cards(kind: str) -> dict[str, dict]:
    cards = {}
    for path in sorted((COMPOSE / "flow" / kind).glob("*.json")):
        card = json.loads(path.read_text())
        assert card["id"] == path.stem, f"{path.name}: id differs from the file name"
        cards[card["id"]] = card
    return cards


TRIGGERS = load_cards("triggers")
CONDITIONS = load_cards("conditions")
ACTIONS = load_cards("actions")
ALL_CARDS = [*TRIGGERS.values(), *CONDITIONS.values(), *ACTIONS.values()]


def custom_capabilities() -> dict[str, dict]:
    return {
        path.stem: json.loads(path.read_text())
        for path in (COMPOSE / "capabilities").glob("*.json")
    }


def texts(card: dict):
    """Every translated string of a card, with where it is."""
    for key in ("title", "titleFormatted"):
        if key in card:
            yield f"{card['id']}.{key}", card[key]
    for token in card.get("tokens", []):
        yield f"{card['id']}.token.{token['name']}", token["title"]
    for arg in card.get("args", []):
        if "title" in arg:
            yield f"{card['id']}.arg.{arg['name']}", arg["title"]


@pytest.mark.parametrize("card", ALL_CARDS, ids=lambda c: c["id"])
def test_card_is_translated_into_every_language(card):
    for where, title in texts(card):
        assert set(title) == LANGUAGES, where


@pytest.mark.parametrize("card", ALL_CARDS, ids=lambda c: c["id"])
def test_card_titles_are_sentence_case(card):
    # Homey's own cards read "Set the temperature", not "Set Temperature".
    words = card["title"]["en"].split()
    assert not any(w[0].isupper() for w in words[1:] if w.isalpha() and len(w) > 3), (
        card["title"]["en"]
    )


@pytest.mark.parametrize("card", ALL_CARDS, ids=lambda c: c["id"])
def test_card_titles_have_no_parentheses(card):
    # App Store guideline 1.9.1. Token titles repeat the capability's, which may.
    for key in ("title", "titleFormatted"):
        for lang, title in card.get(key, {}).items():
            assert "(" not in title and ")" not in title, f"{card['id']} {lang}"


@pytest.mark.parametrize("card", ALL_CARDS, ids=lambda c: c["id"])
def test_card_with_arguments_has_a_formatted_title(card):
    # The Homey CLI warns that titleFormatted will be required.
    if any(arg["type"] != "device" for arg in card["args"]):
        assert set(card["titleFormatted"]) == LANGUAGES


@pytest.mark.parametrize("card", ALL_CARDS, ids=lambda c: c["id"])
def test_card_targets_a_controller_device(card):
    device_arg = card["args"][0]
    assert device_arg["type"] == "device" and device_arg["name"] == "device"
    assert "driver_id=controller" in device_arg["filter"].split("&")


def test_conditions_can_be_inverted():
    for card in CONDITIONS.values():
        for lang, title in card["title"].items():
            assert "!{{" in title, f"{card['id']} {lang}"


def test_every_custom_capability_has_the_cards_homey_would_have_made():
    # Homey makes no cards for a custom capability, and fires <id>_changed
    # (<id>_true / <id>_false for a boolean) only if the app declares the card.
    for capability_id, spec in custom_capabilities().items():
        if spec["type"] == "boolean":
            assert {f"{capability_id}_true", f"{capability_id}_false"} <= set(TRIGGERS)
        elif spec["type"] == "number" and spec["getable"]:
            card = TRIGGERS[f"{capability_id}_changed"]
            assert [t["name"] for t in card["tokens"]] == [capability_id]
            assert card["tokens"][0]["type"] == "number"
            assert card["tokens"][0]["title"] == spec["title"]
        if spec["type"] == "number" and spec["setable"]:
            assert f"set_{capability_id}" in ACTIONS


def test_every_sub_capability_has_cards_of_its_own():
    # Homey makes none for sub-capabilities: the app declares and fires them.
    for capability_id in PROBLEM_CAPABILITIES:
        card_id = alarm_card_id(capability_id)
        assert {
            alarm_card_id(capability_id, True),
            alarm_card_id(capability_id, False),
        } <= set(TRIGGERS)
        assert card_id in CONDITIONS
    assert set(DIGITAL_INPUT_TRIGGERS.values()) <= set(TRIGGERS)
    assert "digital_input_is" in CONDITIONS
    assert {f"digital_input.{n}" for n in DIGITAL_INPUTS} <= {
        c.capability_id for c in POOL_CAPABILITIES
    }


def test_sub_capability_cards_do_not_filter_on_a_capability_id_they_cannot_match():
    # A device has digital_input.1, never digital_input, and Homey matches ids exactly.
    for card in ALL_CARDS:
        flt = card["args"][0]["filter"]
        assert "capabilities=digital_input" not in flt
        assert "capabilities=alarm_problem" not in flt


def test_every_setpoint_action_is_a_range_that_matches_its_capability():
    assert {f"set_{c}" for c in TARGET_SETTERS} == set(ACTIONS)
    for capability_id in TARGET_SETTERS:
        spec = custom_capabilities()[capability_id]
        card = ACTIONS[f"set_{capability_id}"]
        arg = card["args"][1]
        assert arg["name"] == capability_id and arg["type"] == "range"
        assert (arg["min"], arg["max"], arg["step"]) == (
            spec["min"],
            spec["max"],
            spec["step"],
        )
        assert arg["min"] <= arg["value"] <= arg["max"]
        assert f"capabilities={capability_id}" in card["args"][0]["filter"]
