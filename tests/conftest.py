"""Fixtures for the Transit (GTFS & GBFS) integration tests."""

from collections.abc import Generator, Mapping
import json
from pathlib import Path
import string
from typing import Any
from unittest.mock import AsyncMock, patch

import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.config_entries import (
    DISCOVERY_SOURCES,
    ConfigEntriesFlowManager,
    ConfigSubentryDataWithId,
    ConfigSubentryFlowManager,
)
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import (
    FlowHandler,
    FlowManager,
    FlowResult,
    FlowResultType,
    section,
)
from homeassistant.helpers.translation import async_get_translations

from custom_components import transit
from custom_components.transit.const import (
    CONF_STATION_ID,
    DOMAIN,
    SUBENTRY_TYPE_STATION,
)

from . import DOCKLESS_URL, STATION_SUBENTRY_ID, V3_URL, mock_feed

TRANSLATIONS_PATH = Path(transit.__file__).parent / "translations" / "en.json"


def _lookup(strings: dict[str, Any], key: str) -> str | None:
    """Return the string at a dotted key of the translations, if any."""
    node: Any = strings
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node if isinstance(node, str) else None


class FlowTranslationChecker:
    """Check that GBFS flow results have translations.

    Mirrors the flow part of core's check_translations fixture, which
    pytest-homeassistant doesn't ship, and extends it to subentry flows.
    """

    def __init__(self) -> None:
        """Load the translations."""
        self.strings: dict[str, Any] = json.loads(
            TRANSLATIONS_PATH.read_text(encoding="utf-8")
        )
        self.errors: list[str] = []
        self._seen_flows: set[str] = set()

    def _check_placeholders(
        self,
        key: str,
        translation: str,
        placeholders: Mapping[str, str] | None,
    ) -> None:
        """Fail on a placeholder the flow didn't fill."""
        for _, name, _, _ in string.Formatter().parse(translation):
            if name is not None and (placeholders is None or name not in placeholders):
                self.errors.append(
                    f"Description not found for placeholder `{name}` in {key}"
                )

    def _check(
        self,
        key: str,
        placeholders: Mapping[str, str] | None,
        *,
        required: bool = True,
    ) -> None:
        """Fail on a missing translation of the integration."""
        if (translation := _lookup(self.strings, key)) is not None:
            self._check_placeholders(key, translation, placeholders)
        elif required:
            self.errors.append(
                f"Translation not found for {DOMAIN}: `{key}`. Please add to "
                f"custom_components/{DOMAIN}/translations/en.json"
            )

    def _check_step_or_section(
        self,
        prefix: str,
        schema: probatio.Schema | None,
        placeholders: Mapping[str, str] | None,
    ) -> None:
        """Check a form step or section: optional headers, required fields."""
        for header in ("title", "description"):
            self._check(f"{prefix}.{header}", placeholders, required=False)
        if schema is None:
            return
        for key, value in schema.schema.items():
            if isinstance(value, section):
                self._check_step_or_section(
                    f"{prefix}.sections.{key}", value.schema, placeholders
                )
                continue
            for header in ("data", "data_description"):
                self._check(f"{prefix}.{header}.{key}", placeholders)

    async def _check_shared_abort(
        self,
        flow: FlowHandler,
        prefix: str,
        reason: str,
        translation_domain: str,
    ) -> None:
        """Check an abort that another domain translates.

        Home Assistant resolves it from that domain's config section (also for
        subentry flows), so it must exist there and not be duplicated here.
        """
        shared_key = f"component.{translation_domain}.config.abort.{reason}"
        shared = await async_get_translations(
            flow.hass, "en", "config", [translation_domain]
        )
        if (shared_translation := shared.get(shared_key)) is None:
            self.errors.append(f"Translation not found: `{shared_key}`")
        elif _lookup(self.strings, f"{prefix}.abort.{reason}") == shared_translation:
            self.errors.append(
                f"Translation `{prefix}.abort.{reason}` duplicates the one of "
                f"{translation_domain}, which translates this abort. Please "
                f"remove it from custom_components/{DOMAIN}/translations/en.json"
            )

    async def async_check(
        self, manager: FlowManager, flow: FlowHandler, result: FlowResult
    ) -> None:
        """Record missing translations for a flow result."""
        if result["type"] is FlowResultType.CREATE_ENTRY:
            return
        if isinstance(manager, ConfigEntriesFlowManager):
            domain = flow.handler
            prefix = "config"
        elif isinstance(manager, ConfigSubentryFlowManager):
            entry_id, subentry_type = flow.handler
            if (entry := flow.hass.config_entries.async_get_entry(entry_id)) is None:
                return
            domain = entry.domain
            prefix = f"config_subentries.{subentry_type}"
        else:
            return
        if domain != DOMAIN:
            return

        seen_before = flow.flow_id in self._seen_flows
        self._seen_flows.add(flow.flow_id)
        placeholders = result.get("description_placeholders")

        if result["type"] is FlowResultType.FORM:
            if step_id := result.get("step_id"):
                self._check_step_or_section(
                    f"{prefix}.step.{step_id}", result["data_schema"], placeholders
                )
            for error in (result.get("errors") or {}).values():
                self._check(f"{prefix}.error.{error}", placeholders)
            return

        if result["type"] is FlowResultType.MENU:
            # A mapping labels its options itself
            if isinstance(menu_options := result["menu_options"], list):
                for option in menu_options:
                    self._check(
                        f"{prefix}.step.{result['step_id']}.menu_options.{option}",
                        placeholders,
                    )
            return

        if result["type"] is FlowResultType.ABORT:
            reason = result["reason"]
            translation_domain = result.get("translation_domain")
            if translation_domain is not None and translation_domain != DOMAIN:
                await self._check_shared_abort(flow, prefix, reason, translation_domain)
                return
            # A discovery flow that aborts right away is never seen by users
            if not seen_before and flow.context.get("source") in DISCOVERY_SOURCES:
                return
            self._check(f"{prefix}.abort.{reason}", placeholders)


@pytest.fixture(autouse=True)
def check_translations() -> Generator[None]:
    """Fail a test whose GBFS flows show an untranslated key."""
    checker = FlowTranslationChecker()
    original = FlowManager._async_handle_step

    async def _async_handle_step(
        self: FlowManager, flow: FlowHandler, *args: Any
    ) -> FlowResult:
        result = await original(self, flow, *args)
        await checker.async_check(self, flow, result)
        return result

    with patch.object(FlowManager, "_async_handle_step", _async_handle_step):
        yield

    if checker.errors:
        pytest.fail("\n".join(dict.fromkeys(checker.errors)), pytrace=False)


@pytest.fixture(autouse=True)
def home_location(hass: HomeAssistant) -> None:
    """Put home at the Main St & 1st Ave station."""
    hass.config.latitude = 40.7
    hass.config.longitude = -74.0


@pytest.fixture
def mock_v3_feed(aioclient_mock: AiohttpClientMocker) -> AiohttpClientMocker:
    """Serve the v3 fixture system."""
    mock_feed(aioclient_mock, "v3")
    return aioclient_mock


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Skip entry setup in flow tests."""
    with patch(
        "custom_components.transit.async_setup_entry",
        new_callable=AsyncMock,
        return_value=None,
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return the v3 system with the Main St & 1st Ave station."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Example Bikes",
        unique_id="example_bikes",
        data={CONF_URL: V3_URL},
        subentries_data=[
            ConfigSubentryDataWithId(
                data={CONF_STATION_ID: "s1"},
                subentry_id=STATION_SUBENTRY_ID,
                subentry_type=SUBENTRY_TYPE_STATION,
                title="Main St & 1st Ave",
                unique_id="s1",
            )
        ],
    )


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_v3_feed: AiohttpClientMocker,
) -> MockConfigEntry:
    """Set up the v3 system."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    return mock_config_entry


@pytest.fixture
def mock_dockless_feed(aioclient_mock: AiohttpClientMocker) -> AiohttpClientMocker:
    """Serve the dockless fixture system."""
    mock_feed(aioclient_mock, "v3_dockless")
    return aioclient_mock


@pytest.fixture
def dockless_entry() -> MockConfigEntry:
    """Return the dockless system without subentries."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Example Scooters",
        unique_id="example_scooters",
        data={CONF_URL: DOCKLESS_URL},
    )


@pytest.fixture
async def init_dockless(
    hass: HomeAssistant,
    dockless_entry: MockConfigEntry,
    mock_dockless_feed: AiohttpClientMocker,
) -> MockConfigEntry:
    """Set up the dockless system."""
    dockless_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(dockless_entry.entry_id)
    await hass.async_block_till_done()
    return dockless_entry
