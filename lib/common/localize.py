"""Text for the user: the translation for the user's Homey language."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homey.homey import Homey


def translate(homey: Homey, key: str) -> str:
    """The text for ``key`` in the user's language, or the key when there is none."""
    return homey.translate(key) or key
