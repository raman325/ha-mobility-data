"""Config flow for the MobilityData (GTFS & GBFS) integration."""

import logging
from typing import Any, override

import probatio

from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
)
from homeassistant.const import CONF_NAME, CONF_URL
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.typing import DiscoveryInfoType

from .const import (
    CONF_FEED_TYPE,
    DOMAIN,
    SUBENTRY_TYPE_AREA,
    SUBENTRY_TYPE_STATION,
    FeedType,
)
from .gbfs.subentry_flows import AreaSubentryFlowHandler, StationSubentryFlowHandler
from .gbfs.system import CannotAddSystem, async_read_system, system_title

_LOGGER = logging.getLogger(__name__)

URL_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_URL): TextSelector(
            TextSelectorConfig(type=TextSelectorType.URL)
        )
    }
)


class MobilityDataConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for a transit feed."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._discovered_url = ""
        self._discovered_title = ""

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return subentries supported by this integration."""
        return {
            SUBENTRY_TYPE_STATION: StationSubentryFlowHandler,
            SUBENTRY_TYPE_AREA: AreaSubentryFlowHandler,
        }

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a system by its auto-discovery URL."""
        return await self._async_step_url("user", user_input, None)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Move the system to a new auto-discovery URL."""
        current_url: str = self._get_reconfigure_entry().data[CONF_URL]
        return await self._async_step_url("reconfigure", user_input, current_url)

    async def async_step_integration_discovery(
        self, discovery_info: DiscoveryInfoType
    ) -> ConfigFlowResult:
        """Confirm a system another integration found, such as Mobility Database."""
        url: str = discovery_info[CONF_URL]
        try:
            system = await async_read_system(self.hass, url)
        except CannotAddSystem as err:
            return self.async_abort(reason=err.reason)
        except Exception:
            _LOGGER.exception("Unexpected exception reading a GBFS system")
            return self.async_abort(reason="unknown")
        await self.async_set_unique_id(system.system_id)
        self._abort_if_unique_id_configured()
        self._discovered_url = url
        self._discovered_title = system_title(
            system, url, discovery_info.get(CONF_NAME)
        )
        self.context["title_placeholders"] = {"name": self._discovered_title}
        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask before adding a discovered system."""
        if user_input is not None:
            return self.async_create_entry(
                title=self._discovered_title,
                data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: self._discovered_url},
            )
        return self.async_show_form(
            step_id="discovery_confirm",
            description_placeholders={"name": self._discovered_title},
        )

    async def _async_step_url(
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
