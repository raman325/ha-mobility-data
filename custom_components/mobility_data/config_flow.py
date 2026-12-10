"""Config flow for the MobilityData (GTFS & GBFS) integration."""

import asyncio
from collections.abc import Callable, Mapping
import logging
import sqlite3
from typing import Any, override

from aiomobilitydatabase import Circle, MobilityDatabaseError
from aiomobilitydatabase.feeds import (
    FeedParseError,
    GbfsSystemInfo,
    SourceAuthenticationError,
    SourceConnectionError,
    StaticBuildPhase,
    StaticBuildProgress,
    TransitFeedHandle,
    feed_url_problem,
)
import probatio
from yarl import URL

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
)
from homeassistant.const import (
    CONF_API_KEY,
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_RADIUS,
    CONF_URL,
)
from homeassistant.core import callback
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

from .catalog import (
    GbfsCandidate,
    GtfsCandidate,
    async_find_gbfs_feeds,
    async_find_gtfs_feeds,
    candidate_labels,
)
from .circles import location_data, radius_is_valid
from .client import async_create_client, url_without_credentials
from .const import CONF_FEED, CONF_FEED_TYPE, DEFAULT_SEARCH_RADIUS, DOMAIN, FeedType
from .gbfs.const import SUBENTRY_TYPE_AREA, SUBENTRY_TYPE_STATION
from .gbfs.subentry_flows import AreaSubentryFlowHandler, StationSubentryFlowHandler
from .gbfs.system import CannotAddSystem, async_read_system, system_title
from .gtfs.const import (
    CONF_FEED_ID,
    CONF_SERVICE_ALERTS_URL,
    CONF_STATIC_FEED_ID,
    CONF_STATIC_URL,
    CONF_TRIP_UPDATES_URL,
    CONF_VEHICLE_POSITIONS_URL,
    SUBENTRY_TYPE_NEARBY,
    SUBENTRY_TYPE_ON_DEMAND,
    SUBENTRY_TYPE_STOP,
    SUBENTRY_TYPE_TRIP,
)
from .gtfs.feed import async_open_feed
from .gtfs.subentry_flows import (
    NearbySubentryFlowHandler,
    OnDemandSubentryFlowHandler,
    StopSubentryFlowHandler,
    TripSubentryFlowHandler,
)

_LOGGER = logging.getLogger(__name__)

# The build's progress action while it checks the API key with the producer.
BUILD_CHECK = "check"

URL_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_URL): TextSelector(
            TextSelectorConfig(type=TextSelectorType.URL)
        )
    }
)

# The realtime feeds a GTFS feed can be added with, by URL.
RT_URL_KEYS = (
    CONF_TRIP_UPDATES_URL,
    CONF_VEHICLE_POSITIONS_URL,
    CONF_SERVICE_ALERTS_URL,
)
_URL_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))
GTFS_URLS_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_STATIC_URL): _URL_SELECTOR,
        **{probatio.Optional(key): _URL_SELECTOR for key in RT_URL_KEYS},
    }
)

API_KEY_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_API_KEY): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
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


def _api_key_valid(api_key: str) -> bool:
    """Return whether an API key can be sent: printable ASCII, not empty."""
    return bool(api_key) and api_key.isascii() and api_key.isprintable()


def _catalog_page(feed_id: str) -> str:
    """Return a GTFS feed's page in the Mobility Database."""
    return f"https://mobilitydatabase.org/feeds/gtfs/{feed_id}"


class MobilityDataConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for a mobility feed."""

    VERSION = 1
    # Minor version 2: zone circles became tracker circles following the zone
    # (see async_migrate_entry).
    MINOR_VERSION = 2

    def __init__(self) -> None:
        """Initialize the flow."""
        # The catalog's GTFS feed being added.
        self._gtfs_candidate: GtfsCandidate | None = None
        # The data of the GTFS entry being added or reauthenticated, and the
        # build of its schedule.
        self._gtfs_data: dict[str, Any] = {}
        self._build_task: asyncio.Task[TransitFeedHandle] | None = None
        # A StaticBuildPhase, or BUILD_CHECK.
        self._build_phase: str = StaticBuildPhase.DOWNLOAD
        self._build_fraction: float | None = None
        # The realtime sources whose refusal of the user's credentials ended
        # the build; None when no realtime fetch was refused.
        self._refused_urls: frozenset[str] | None = None
        self._gbfs_candidates: dict[str, GbfsCandidate] = {}
        self._gtfs_candidates: dict[str, GtfsCandidate] = {}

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
        if config_entry.data.get(CONF_FEED_TYPE) == FeedType.GTFS:
            return {
                SUBENTRY_TYPE_STOP: StopSubentryFlowHandler,
                SUBENTRY_TYPE_TRIP: TripSubentryFlowHandler,
                SUBENTRY_TYPE_ON_DEMAND: OnDemandSubentryFlowHandler,
                SUBENTRY_TYPE_NEARBY: NearbySubentryFlowHandler,
            }
        return {}

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask how to find the feed."""
        return self.async_show_menu(
            step_id="user", menu_options=["search", "gbfs_url", "gtfs_urls"]
        )

    async def async_step_gbfs_url(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a GBFS system by its auto-discovery URL."""
        return await self._async_step_gbfs_url("gbfs_url", user_input, None)

    async def async_step_gtfs_urls(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a GTFS feed by the URLs of its schedule and realtime feeds."""
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        if user_input is not None:
            # Without surrounding whitespace, which a URL can't have but an
            # http check lets through; a cleared field is left out.
            urls: dict[str, str] = {
                CONF_STATIC_URL: user_input[CONF_STATIC_URL].strip(),
                **{
                    key: url
                    for key in RT_URL_KEYS
                    if (url := (user_input.get(key) or "").strip())
                },
            }
            # The first URL no request can be made to, with why: the reason
            # never holds any part of the URL. Only one is named, as the
            # form shows one reason.
            for key, url in urls.items():
                if (problem := feed_url_problem(url)) is not None:
                    errors[key] = "invalid_url"
                    placeholders["problem"] = problem
                    break
            else:
                # Before downloading anything. Credentials in the URL are kept
                # and sent, but stay out of the ID: the same schedule with
                # other credentials is the same feed.
                await self.async_set_unique_id(
                    url_without_credentials(urls[CONF_STATIC_URL])
                )
                self._abort_if_unique_id_configured()
                self._gtfs_data = {CONF_FEED_TYPE: FeedType.GTFS, **urls}
                return await self.async_step_build()
        return self._async_show_gtfs_urls_form(user_input, errors, placeholders)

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
                # A client of its own: closing it releases the parsed export
                # (megabytes), and the copy it keeps in the cache directory
                # makes the next search a revalidation, not a download.
                client = async_create_client(self.hass)
                try:
                    catalog = client.public_catalog
                    gbfs_candidates = await async_find_gbfs_feeds(catalog, circle)
                    gtfs_candidates = await async_find_gtfs_feeds(catalog, circle)
                # A refused export (401/403) isn't the user's to fix: the
                # public export takes no credentials.
                except SourceConnectionError, SourceAuthenticationError:
                    errors["base"] = "cannot_connect"
                except FeedParseError:
                    errors["base"] = "catalog_unreadable"
                except Exception:
                    _LOGGER.exception("Unexpected exception searching the catalog")
                    errors["base"] = "unknown"
                finally:
                    await client.close()
                if not errors:
                    entries = self._async_current_entries(include_ignore=False)
                    # Without credentials: a system added by its URL with
                    # them is the one the catalog lists without.
                    configured_urls = {
                        url_without_credentials(entry.data[CONF_URL])
                        for entry in entries
                        if entry.data.get(CONF_FEED_TYPE) == FeedType.GBFS
                    }
                    configured_ids = {
                        entry.unique_id
                        for entry in entries
                        if entry.data.get(CONF_FEED_TYPE) == FeedType.GTFS
                    }
                    self._gbfs_candidates = {
                        candidate.feed_id: candidate
                        for candidate in gbfs_candidates
                        if url_without_credentials(candidate.url) not in configured_urls
                    }
                    self._gtfs_candidates = {
                        candidate.feed_id: candidate
                        for candidate in gtfs_candidates
                        if candidate.feed_id not in configured_ids
                    }
                    if self._gbfs_candidates or self._gtfs_candidates:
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
        """Pick the feed to add, then add it."""
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        if user_input is not None:
            # The selector only accepts listed options. The catalog's ids are
            # one space across feed types: the library keeps the first record
            # of an id, whatever its type.
            feed_id: str = user_input[CONF_FEED]
            if (gtfs_candidate := self._gtfs_candidates.get(feed_id)) is not None:
                return await self._async_add_catalog_feed(gtfs_candidate)
            candidate = self._gbfs_candidates[feed_id]
            try:
                system = await async_read_system(self.hass, candidate.url)
            except CannotAddSystem as err:
                # The search leaves out systems that say they need
                # credentials; one that asks anyway is added by its URL, with
                # them in it.
                errors["base"] = (
                    "catalog_authentication_required"
                    if err.reason == "authentication_required"
                    else err.reason
                )
                placeholders.update(err.placeholders)
            except Exception:
                _LOGGER.exception("Unexpected exception reading a GBFS system")
                errors["base"] = "unknown"
            else:
                return await self._async_create_system_entry(
                    system, candidate.url, candidate.name
                )
        options = [
            SelectOptionDict(value=feed_id, label=label)
            for feed_id, label in (await self._async_feed_labels()).items()
        ]
        return self.async_show_form(
            step_id="feeds",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Required(CONF_FEED): SelectSelector(
                            SelectSelectorConfig(
                                options=options, mode=SelectSelectorMode.LIST
                            )
                        )
                    }
                ),
                user_input,
            ),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def _async_texts(self) -> Callable[[str], str]:
        """Return a lookup of the flow's abort texts, in the system language.

        A flow can't see the user's profile language; keys missing from the
        system language fall back to English.
        """
        strings = await async_get_translations(
            self.hass, self.hass.config.language, "config", [DOMAIN]
        )

        def text(key: str) -> str:
            return strings.get(f"component.{DOMAIN}.config.abort.{key}", key)

        return text

    async def _async_feed_labels(self) -> dict[str, str]:
        """Label each feed with its kind, saying which GTFS feeds cover a large region.

        Bike and scooter share systems come first, then transit feeds; each
        kind nearest first.
        """
        text = await self._async_texts()
        gbfs_label = text("gbfs_label")
        labels = {
            feed_id: gbfs_label.replace("{label}", label)
            for feed_id, label in candidate_labels(
                self._gbfs_candidates.values()
            ).items()
        }
        gtfs_label = text("gtfs_label")
        for feed_id, label in candidate_labels(self._gtfs_candidates.values()).items():
            if self._gtfs_candidates[feed_id].large_region:
                label = text("large_region").replace("{label}", label)
            labels[feed_id] = gtfs_label.replace("{label}", label)
        return labels

    async def _async_add_catalog_feed(
        self, candidate: GtfsCandidate
    ) -> ConfigFlowResult:
        """Add a catalog GTFS feed: its API key if it takes one, then its build.

        A feed the user ignored is added, as Home Assistant lets a user flow
        add one.
        """
        await self.async_set_unique_id(candidate.feed_id)
        self._abort_if_unique_id_configured()
        self._gtfs_candidate = candidate
        self._gtfs_data = {
            CONF_FEED_TYPE: FeedType.GTFS,
            CONF_FEED_ID: candidate.feed_id,
        }
        if candidate.needs_api_key:
            return await self.async_step_api_key()
        return await self.async_step_build()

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

    async def async_step_api_key(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the API key the GTFS feed's realtime feeds take."""
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key: str = user_input[CONF_API_KEY].strip()
            if _api_key_valid(api_key):
                self._gtfs_data[CONF_API_KEY] = api_key
                return await self.async_step_build()
            errors[CONF_API_KEY] = "invalid_api_key"
        return self._async_show_api_key_form(errors)

    @callback
    def _async_show_api_key_form(self, errors: dict[str, str]) -> ConfigFlowResult:
        """Show the API key form."""
        candidate = self._gtfs_candidate
        assert candidate is not None
        return self.async_show_form(
            step_id="api_key",
            data_schema=API_KEY_SCHEMA,
            errors=errors,
            description_placeholders={
                "name": candidate.name,
                # The catalog's page of the feed lists its realtime feeds.
                "url": candidate.api_key_url or _catalog_page(candidate.feed_id),
            },
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Ask for a new API key for a catalog feed's realtime feeds."""
        # A feed added by its URLs (or a GBFS system) is never given a key.
        if CONF_FEED_ID not in entry_data:
            return self.async_abort(reason="reauth_not_supported")
        return await self.async_step_reauth_api_key()

    async def async_step_reauth_api_key(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Replace the GTFS feed's API key, once the producer takes the new one."""
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key: str = user_input[CONF_API_KEY].strip()
            if _api_key_valid(api_key):
                # The build reopens the entry's index (or downloads the
                # schedule again), then checks the key with the producer.
                self._gtfs_data = {
                    **self._get_reauth_entry().data,
                    CONF_API_KEY: api_key,
                }
                return await self.async_step_build()
            errors[CONF_API_KEY] = "invalid_api_key"
        return self._async_show_reauth_form(errors)

    @callback
    def _async_show_reauth_form(
        self, errors: dict[str, str], why: Mapping[str, str] | None = None
    ) -> ConfigFlowResult:
        """Show the form asking for a new API key, with what the error names."""
        entry = self._get_reauth_entry()
        placeholders = {
            "name": entry.title,
            # The catalog's page of the feed lists its realtime feeds.
            "url": _catalog_page(entry.data[CONF_FEED_ID]),
            **(why or {}),
        }
        return self.async_show_form(
            step_id="reauth_api_key",
            data_schema=API_KEY_SCHEMA,
            errors=errors,
            description_placeholders=placeholders,
        )

    @callback
    def _async_ask_api_key_again(
        self, base: str, *, why: Mapping[str, str] | None = None
    ) -> ConfigFlowResult:
        """Show the API key form again, with why the build failed.

        Only reauth shows a failure other than a refused key, so only its form
        takes what the error names.
        """
        self._build_phase = StaticBuildPhase.DOWNLOAD
        self._build_fraction = None
        if self.source == SOURCE_REAUTH:
            return self._async_show_reauth_form({"base": base}, why)
        assert why is None
        return self._async_show_api_key_form({"base": base})

    @callback
    def _async_show_refused_urls(
        self, err: SourceAuthenticationError
    ) -> ConfigFlowResult:
        """Show the URLs form again, naming the URLs whose credentials were refused.

        A refused realtime fetch names each field given that URL; otherwise the
        schedule's download was refused.
        """
        self._build_phase = StaticBuildPhase.DOWNLOAD
        self._build_fraction = None
        refused = self._refused_urls
        keys = (
            [CONF_STATIC_URL]
            if refused is None
            else [key for key in RT_URL_KEYS if self._gtfs_data.get(key) in refused]
        )
        return self._async_show_gtfs_urls_form(
            {
                key: self._gtfs_data[key]
                for key in (CONF_STATIC_URL, *RT_URL_KEYS)
                if key in self._gtfs_data
            },
            dict.fromkeys(keys, "url_credentials_refused"),
            _refusal(err),
        )

    @callback
    def _async_show_gtfs_urls_form(
        self,
        values: Mapping[str, Any] | None,
        errors: dict[str, str],
        placeholders: dict[str, str],
    ) -> ConfigFlowResult:
        """Show the form for a GTFS feed's URLs, keeping what was entered."""
        return self.async_show_form(
            step_id="gtfs_urls",
            data_schema=self.add_suggested_values_to_schema(GTFS_URLS_SCHEMA, values),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_build(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Download and index the GTFS feed's schedule, showing how far it got."""
        if self._build_task is None:
            # Not started eagerly: a build that failed at once would be done
            # before the flow shows its progress.
            self._build_task = self.hass.async_create_task(
                self._async_build(), eager_start=False
            )
        if not self._build_task.done():
            return self.async_show_progress(
                step_id="build",
                progress_action=self._build_phase,
                progress_task=self._build_task,
            )
        return self.async_show_progress_done(next_step_id="build_done")

    async def _async_build(self) -> TransitFeedHandle:
        """Open the feed, then fetch each of its realtime feeds once.

        Only a refusal of credentials the user gave raises: the API key, or
        those in a URL. Every later realtime query would raise it too, so the
        feed isn't added with them. The handle skips any other failure, as
        its queries do.
        """
        self._refused_urls = None
        handle = await async_open_feed(
            self.hass, self._gtfs_data, self._async_build_progress
        )
        if handle.realtime_layers:
            self._build_phase = BUILD_CHECK
            self.async_notify_flow_changed()
            try:
                # Each realtime feed once, stops or none.
                await handle.refresh_realtime()
            except BaseException as err:
                if isinstance(err, SourceAuthenticationError):
                    # A feed added by its URLs keys its realtime feeds by URL.
                    self._refused_urls = frozenset(
                        source
                        for source, error in handle.realtime_source_errors.items()
                        if isinstance(error, SourceAuthenticationError)
                        and error.credentials_sent
                    )
                handle.close()
                raise
            if CONF_FEED_ID not in self._gtfs_data:
                self._warn_refused_realtime(handle)
        return handle

    def _warn_refused_realtime(self, handle: TransitFeedHandle) -> None:
        """Warn of each realtime URL the user entered that refused the request.

        Without credentials of the user's, a refusal is skipped as any other
        failure is, so the feed is added; until the URL accepts, its kind of
        update doesn't work, which only a warning tells. The library keys a
        URL feed's sources by URL, and names each by it without credentials,
        query or fragment.
        """
        errors = handle.realtime_source_errors
        for key in RT_URL_KEYS:
            if isinstance(
                error := errors.get(self._gtfs_data.get(key, "")),
                SourceAuthenticationError,
            ):
                _LOGGER.warning(
                    "The %s URL %s refused the request (%s); it is skipped until it "
                    "accepts it",
                    key.removesuffix("_url").replace("_", " "),
                    error.url,
                    error.status,
                )

    @callback
    def _async_build_progress(self, progress: StaticBuildProgress) -> None:
        """Show the build's phase, and how far it got when the size is known.

        A fraction is sent when it moved by a hundredth. Removing the flow
        cancels the build, which then reports nothing more.
        """
        if progress.phase is not self._build_phase:
            self._build_phase = progress.phase
            self._build_fraction = None
            # The frontend reads the flow again, which shows the new phase.
            self.async_notify_flow_changed()
        if (fraction := progress.fraction) is not None and (
            fraction := round(fraction, 2)
        ) != self._build_fraction:
            self._build_fraction = fraction
            self.async_update_progress(fraction)

    async def async_step_build_done(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add the GTFS feed, or save its new API key, once its schedule was built."""
        task, self._build_task = self._build_task, None
        assert task is not None
        try:
            handle = task.result()
        # A disk or index error (a full disk, say) is a failed build too.
        except (MobilityDatabaseError, ValueError, OSError, sqlite3.Error) as err:
            # Only a refusal of the credentials the user gave asks for them
            # again: the key (the schedule's download and the catalog export
            # carry none), or those in a URL of a feed added by its URLs.
            if isinstance(err, SourceAuthenticationError) and err.credentials_sent:
                if CONF_API_KEY in self._gtfs_data:
                    return self._async_ask_api_key_again("invalid_auth")
                if CONF_FEED_ID not in self._gtfs_data:
                    return self._async_show_refused_urls(err)
            # A refusal is said in the user's language; any other failure in
            # the library's words.
            if isinstance(err, SourceAuthenticationError):
                reason, why = "download_refused", _refusal(err)
            else:
                reason, why = "build_failed", {"error": str(err)}
            # Aborting a reauth flow would drop its prompt while the entry
            # stays broken.
            if self.source == SOURCE_REAUTH:
                return self._async_ask_api_key_again(reason, why=why)
            return self.async_abort(reason=reason, description_placeholders=why)
        except Exception:
            _LOGGER.exception("Unexpected exception building a GTFS schedule")
            if self.source == SOURCE_REAUTH:
                return self._async_ask_api_key_again("unknown")
            return self.async_abort(reason="unknown")
        # Setup opens the index the build left in the cache directory.
        handle.close()
        if self.source == SOURCE_REAUTH:
            return self._async_update_reauth_entry(self._gtfs_data[CONF_API_KEY])
        if (candidate := self._gtfs_candidate) is not None:
            return self.async_create_entry(title=candidate.name, data=self._gtfs_data)
        static_url: str = self._gtfs_data[CONF_STATIC_URL]
        return self.async_create_entry(
            title=next((agency.name for agency in handle.agencies if agency.name), None)
            or URL(static_url).host
            or url_without_credentials(static_url),
            data={**self._gtfs_data, CONF_STATIC_FEED_ID: handle.static_feed_id},
        )

    @callback
    def _async_update_reauth_entry(self, api_key: str) -> ConfigFlowResult:
        """Save the new API key and reload the entry."""
        entry = self._get_reauth_entry()
        data_updates = {CONF_API_KEY: api_key}
        # The update listener, which reloads, only exists once setup
        # succeeded.
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_update_reload_and_abort(entry, data_updates=data_updates)
        unchanged = entry.data.get(CONF_API_KEY) == api_key
        result = self.async_update_and_abort(entry, data_updates=data_updates)
        # The update listener reloads only when the data changed.
        if unchanged:
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return result

    @callback
    @override
    def async_remove(self) -> None:
        """Close the schedule a build made for this flow, which didn't add it."""
        if (task := self._build_task) is not None:
            self._build_task = None
            task.add_done_callback(_close_built_feed)

    async def _async_create_system_entry(
        self, system: GbfsSystemInfo, url: str, catalog_name: str | None = None
    ) -> ConfigFlowResult:
        """Add a GBFS system that was read, unless it's already added.

        A system the user ignored is added, as Home Assistant lets a user flow
        add one.
        """
        await self.async_set_unique_id(system.system_id)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=system_title(system, url, catalog_name),
            data={CONF_FEED_TYPE: FeedType.GBFS, CONF_URL: url},
        )

    async def _async_step_gbfs_url(
        self, step_id: str, user_input: dict[str, Any] | None, current_url: str | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        if user_input is not None:
            # Without surrounding whitespace, as gtfs_urls reads its URLs.
            url: str = user_input[CONF_URL].strip()
            try:
                system = await async_read_system(self.hass, url)
            except CannotAddSystem as err:
                errors["base"] = err.reason
                placeholders.update(err.placeholders)
            except Exception:
                _LOGGER.exception("Unexpected exception reading a GBFS system")
                errors["base"] = "unknown"
            else:
                if self.source != SOURCE_RECONFIGURE:
                    return await self._async_create_system_entry(system, url)
                await self.async_set_unique_id(
                    system.system_id, raise_on_progress=False
                )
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
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                URL_SCHEMA, user_input or {CONF_URL: current_url}
            ),
            errors=errors,
            description_placeholders=placeholders,
        )


def _close_built_feed(task: asyncio.Task[TransitFeedHandle]) -> None:
    """Close the handle a finished build made; a failure needs nothing closed."""
    if not task.cancelled() and task.exception() is None:
        task.result().close()


def _refusal(err: SourceAuthenticationError) -> dict[str, str]:
    """Name a refused request for its translated text: its URL and status.

    The library gives the URL without credentials, query or fragment; it
    has one for every request it makes.
    """
    return {"refused_url": err.url or "", "status": str(err.status)}
