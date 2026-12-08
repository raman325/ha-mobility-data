"""Tests for the entity icons."""

import json
from pathlib import Path

INTEGRATION = Path(__file__).parent.parent / "custom_components" / "mobility_data"


def test_every_entity_has_an_icon() -> None:
    """Test icons.json names an icon for exactly the entities translated."""
    icons = json.loads((INTEGRATION / "icons.json").read_text(encoding="utf-8"))
    strings = json.loads(
        (INTEGRATION / "translations" / "en.json").read_text(encoding="utf-8")
    )

    def keys(entities: dict[str, dict[str, object]]) -> set[tuple[str, str]]:
        return {
            (platform, key) for platform, by_key in entities.items() for key in by_key
        }

    assert keys(icons["entity"]) == keys(strings["entity"])
