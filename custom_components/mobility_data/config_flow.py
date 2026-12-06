"""Config flow for the MobilityData (GTFS & GBFS) integration."""

from collections import Counter
from collections.abc import Collection
import logging
import re
from typing import Any, override

from aiomobilitydatabase.feeds import (
    Circle,
    FeedParseError,
    GbfsSystemInfo,
    PublicCatalog,
    SourceConnectionError,
)
import probatio

from homeassistant.config_entries import (
    SOURCE_IGNORE,
    SOURCE_INTEGRATION_DISCOVERY,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
)
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_URL,
)
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.selector import (
    LocationSelector,
    LocationSelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.translation import async_get_translations
from homeassistant.helpers.typing import DiscoveryInfoType
from homeassistant.util.async_ import gather_with_limited_concurrency

from .catalog import GbfsCandidate, async_find_gbfs_feeds
from .client import async_create_client
from .const import (
    CONF_FEED_TYPE,
    CONF_GBFS_FEEDS,
    CONF_TITLE,
    DEFAULT_SEARCH_RADIUS,
    DOMAIN,
    FeedType,
)
from .gbfs.const import CONF_SYSTEM_ID, SUBENTRY_TYPE_AREA, SUBENTRY_TYPE_STATION
from .gbfs.subentry_flows import AreaSubentryFlowHandler, StationSubentryFlowHandler
from .gbfs.system import CannotAddSystem, async_read_system, system_title
from .zones import location_data, radius_is_valid

_LOGGER = logging.getLogger(__name__)

# How many picked systems are read at once.
CHECK_CONCURRENCY = 4

_MARKDOWN_SPECIAL = re.compile(r"([\\*_`~|\[\]<>])")

URL_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_URL): TextSelector(
            TextSelectorConfig(type=TextSelectorType.URL)
        )
    }
)

SEARCH_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_LOCATION): LocationSelector(
            LocationSelectorConfig(radius=True)
        )
    }
)


def _candidate_labels(candidates: Collection[GbfsCandidate]) -> dict[str, str]:
    """Label each candidate by name, adding the feed id where names repeat.

    The catalog names GBFS systems by provider, and a provider can run several
    systems close together.
    """
    counts = Counter(candidate.name for candidate in candidates)
    return {
        candidate.feed_id: (
            candidate.name
            if counts[candidate.name] == 1
            else f"{candidate.name} ({candidate.feed_id})"
        )
        for candidate in candidates
    }


def _escape_markdown(text: str) -> str:
    """Backslash-escape the characters Markdown could read as formatting."""
    return _MARKDOWN_SPECIAL.sub(r"\\\1", text)


class MobilityDataConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for a mobility feed."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        # What the feeds step sent the discovery flow.
        self._discovery_info: DiscoveryInfoType = {}
        self._gbfs_candidates: dict[str, GbfsCandidate] = {}
        # The flow's own: its cache holds the parsed export (megabytes) until
        # the catalog is dropped, so it goes with the flow.
        self._catalog: PublicCatalog | None = None

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return the subentries of the entry's feed type.

        Home Assistant asks for ignored entries too, whose data is empty.
        """
        if config_entry.data.get(CONF_FEED_TYPE) == FeedType.GBFS:
            return {
                SUBENTRY_TYPE_STATION: StationSubentryFlowHandler,
                SUBENTRY_TYPE_AREA: AreaSubentryFlowHandler,
            }
        return {}

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask how to find the feed."""
        return self.async_show_menu(step_id="user", menu_options=["search", "gbfs_url"])

    async def async_step_gbfs_url(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a GBFS system by its auto-discovery URL."""
        return await self._async_step_gbfs_url("gbfs_url", user_input, None)

    async def async_step_search(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Find the catalog's feeds around a circle on the map."""
        errors: dict[str, str] = {}
        location: dict[str, float] | None = None
        if user_input is not None:
            location = location_data(user_input[CONF_LOCATION], DEFAULT_SEARCH_RADIUS)
            if not radius_is_valid(location[CONF_RADIUS]):
                errors[CONF_LOCATION] = "invalid_radius"
            else:
                circle = Circle(
                    latitude=location[CONF_LATITUDE],
                    longitude=location[CONF_LONGITUDE],
                    radius_m=location[CONF_RADIUS],
                )
                if self._catalog is None:
                    self._catalog = async_create_client(self.hass).public_catalog
                try:
                    candidates = await async_find_gbfs_feeds(self._catalog, circle)
                except SourceConnectionError:
                    errors["base"] = "cannot_connect"
                except FeedParseError:
                    errors["base"] = "catalog_unreadable"
                except Exception:
                    _LOGGER.exception("Unexpected exception searching the catalog")
                    errors["base"] = "unknown"
                else:
                    configured = {
                        entry.data[CONF_URL]
                        for entry in self._async_current_entries(include_ignore=False)
                        if entry.data.get(CONF_FEED_TYPE) == FeedType.GBFS
                    }
                    self._gbfs_candidates = {
                        candidate.feed_id: candidate
                        for candidate in candidates
                        if candidate.url not in configured
                    }
                    if self._gbfs_candidates:
                        return await self.async_step_feeds()
                    errors["base"] = "no_feeds"
        return self.async_show_form(
            step_id="search",
            data_schema=self.add_suggested_values_to_schema(
                SEARCH_SCHEMA,
                {
                    # The circle searched, else one at home.
                    CONF_LOCATION: location
                    or {
                        CONF_LATITUDE: self.hass.config.latitude,
                        CONF_LONGITUDE: self.hass.config.longitude,
                        CONF_RADIUS: DEFAULT_SEARCH_RADIUS,
                    }
                },
            ),
            errors=errors,
        )

    async def async_step_feeds(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the feeds to add."""
        errors: dict[str, str] = {}
        if user_input is not None:
            # The selector only accepts listed options.
            picks = [
                self._gbfs_candidates[feed_id]
                for feed_id in user_input.get(CONF_GBFS_FEEDS, [])
            ]
            if picks:
                return await self._async_discover(picks)
            errors["base"] = "nothing_selected"
        return self.async_show_form(
            step_id="feeds",
            data_schema=probatio.Schema(
                {
                    probatio.Optional(CONF_GBFS_FEEDS): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=feed_id, label=label)
                                for feed_id, label in _candidate_labels(
                                    self._gbfs_candidates.values()
                                ).items()
                            ],
                            multiple=True,
                            mode=SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
            errors=errors,
        )

    async def _async_check(self, candidate: GbfsCandidate) -> GbfsSystemInfo | str:
        """Read a picked system; why it can't be added if it can't."""
        try:
            system = await async_read_system(self.hass, candidate.url)
        except CannotAddSystem as err:
            return err.reason
        except Exception:
            _LOGGER.exception("Unexpected exception reading a GBFS system")
            return "unknown"
        return system

    async def _async_discover(self, picks: list[GbfsCandidate]) -> ConfigFlowResult:
        """Check the picks, then offer each system that passed under Discovered.

        Only a system whose discovery flow started is counted; every other pick
        is named with why it isn't offered.
        """
        checked: list[GbfsSystemInfo | str] = await gather_with_limited_concurrency(
            CHECK_CONCURRENCY, *(self._async_check(candidate) for candidate in picks)
        )
        # A flow can't see the user's profile language, so the reasons are in
        # the system language; keys missing from it fall back to English.
        strings = await async_get_translations(
            self.hass, self.hass.config.language, "config", [DOMAIN]
        )

        def reason_text(reason: str) -> str:
            return strings.get(f"component.{DOMAIN}.config.abort.{reason}", reason)

        labels = {
            feed_id: _escape_markdown(label)
            for feed_id, label in _candidate_labels(
                self._gbfs_candidates.values()
            ).items()
        }
        skipped: list[str] = []
        # The label of the pick that offered each system.
        offered: dict[str, str] = {}
        for candidate, checked_system in zip(picks, checked, strict=True):
            label = labels[candidate.feed_id]
            if isinstance(checked_system, str):
                skipped.append(f"- {label}: {reason_text(checked_system)}")
                continue
            if (other := offered.get(checked_system.system_id)) is not None:
                same = reason_text("same_system").replace("{other}", other)
                skipped.append(f"- {label}: {same}")
                continue
            result = await self.hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": SOURCE_INTEGRATION_DISCOVERY},
                data={
                    CONF_FEED_TYPE: FeedType.GBFS,
                    CONF_URL: candidate.url,
                    CONF_SYSTEM_ID: checked_system.system_id,
                    CONF_TITLE: system_title(
                        checked_system, candidate.url, candidate.name
                    ),
                },
            )
            if result["type"] is FlowResultType.FORM:
                offered[checked_system.system_id] = label
            else:
                skipped.append(f"- {label}: {reason_text(result['reason'])}")
        count = str(len(offered))
        lines = "\n".join(skipped)
        if not offered:
            return self.async_abort(
                reason="nothing_added", description_placeholders={"skipped": lines}
            )
        if skipped:
            return self.async_abort(
                reason="discovered_with_skips",
                description_placeholders={"count": count, "skipped": lines},
            )
        return self.async_abort(
            reason="discovered", description_placeholders={"count": count}
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Move a GBFS system to a new auto-discovery URL.

        Only GBFS entries can be reconfigured.
        """
        entry = self._get_reconfigure_entry()
        if entry.data.get(CONF_FEED_TYPE) != FeedType.GBFS:
            return self.async_abort(reason="reconfigure_not_supported")
        current_url: str = entry.data[CONF_URL]
        return await self._async_step_gbfs_url("reconfigure", user_input, current_url)

    async def async_step_integration_discovery(
        self, discovery_info: DiscoveryInfoType
    ) -> ConfigFlowResult:
        """Confirm a system the feeds step picked and checked."""
        entry = await self.async_set_unique_id(discovery_info[CONF_SYSTEM_ID])
        # Every discovery here was picked by the user, so a system they ignored
        # is offered again, as Home Assistant lets the user step add it.
        if entry is not None and entry.source != SOURCE_IGNORE:
            # Aborts, reloading an entry in setup retry: the system answered.
            self._abort_if_unique_id_configured()
        self._discovery_info = discovery_info
        self.context["title_placeholders"] = {"name": discovery_info[CONF_TITLE]}
        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask before adding a discovered system."""
        title: str = self._discovery_info[CONF_TITLE]
        if user_input is not None:
            return self.async_create_entry(
                title=title,
                data={
                    CONF_FEED_TYPE: FeedType.GBFS,
                    CONF_URL: self._discovery_info[CONF_URL],
                },
            )
        return self.async_show_form(
            step_id="discovery_confirm", description_placeholders={"name": title}
        )

    async def _async_step_gbfs_url(
        self, step_id: str, user_input: dict[str, Any] | None, current_url: str | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url: str = user_input[CONF_URL]
            try:
                system = await async_read_system(self.hass, url)
            except CannotAddSystem as err:
                errors["base"] = err.reason
            except Exception:
                _LOGGER.exception("Unexpected exception reading a GBFS system")
                errors["base"] = "unknown"
            else:
                # Never yield to a pending discovery: a manual add replaces it, and
                # reconfigure checks the id itself.
                await self.async_set_unique_id(
                    system.system_id, raise_on_progress=False
                )
                if self.source == SOURCE_RECONFIGURE:
                    self._abort_if_unique_id_mismatch()
                    entry = self._get_reconfigure_entry()
                    # The update listener only exists once setup succeeded.
                    if entry.state is ConfigEntryState.LOADED:
                        return self.async_update_and_abort(
                            entry, data_updates={CONF_URL: url}
                        )
                    return self.async_update_reload_and_abort(
                        entry, data_updates={CONF_URL: url}
                    )
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=system_title(system, url),
                    data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: url},
                )
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                URL_SCHEMA, user_input or {CONF_URL: current_url}
            ),
            errors=errors,
        )
