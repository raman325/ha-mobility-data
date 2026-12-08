"""Repair issues of GTFS feeds."""

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from custom_components.mobility_data.const import DOMAIN


def realtime_auth_issue_id(entry: ConfigEntry) -> str:
    """Return the ID of a feed's issue that its realtime wants a key."""
    return f"realtime_auth_required_{entry.entry_id}"


@callback
def async_set_realtime_auth_issue(
    hass: HomeAssistant, entry: ConfigEntry, needed: bool
) -> None:
    """Raise, or delete, the issue that realtime refuses what a key can't fix.

    A feed added by its URLs carries no key; a catalog feed's key only goes
    to realtime feeds that say where it belongs, and a redirect to another
    origin can shed it on the way. The issue is the entry's: removing the
    entry deletes it.
    """
    if not needed:
        ir.async_delete_issue(hass, DOMAIN, realtime_auth_issue_id(entry))
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        realtime_auth_issue_id(entry),
        config_entry_id=entry.entry_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="realtime_auth_required",
        translation_placeholders={"name": entry.title},
    )


@callback
def async_set_stop_missing_issue(
    hass: HomeAssistant, entry: ConfigEntry, subentry: ConfigSubentry, missing: bool
) -> None:
    """Raise, or delete, the issue that a board's or trip's stops are gone.

    The issue is the subentry's: removing the subentry deletes it.
    """
    issue_id = f"stop_missing_{entry.entry_id}_{subentry.subentry_id}"
    if not missing:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry.entry_id,
        config_subentry_id=subentry.subentry_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="stop_missing",
        translation_placeholders={"name": subentry.title, "feed": entry.title},
    )


@callback
def async_set_feed_unavailable_issue(
    hass: HomeAssistant, entry: ConfigEntry, reason: str | None
) -> None:
    """Raise the issue that a feed's schedule fails lastingly, or delete it.

    The reason says why; None deletes the issue. The issue is the entry's:
    removing the entry deletes it.
    """
    issue_id = f"feed_unavailable_{entry.entry_id}"
    if reason is None:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry.entry_id,
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key="feed_unavailable",
        translation_placeholders={"name": entry.title, "reason": reason},
    )
