"""Migration helpers for legacy Wahoo config entries."""

from homeassistant.config_entries import SOURCE_IGNORE
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import AbortFlow

from .const import CONF_HOST, DOMAIN


def _normalize_host(host: str) -> str:
    return host.rstrip(".").lower()


@callback
def async_migrate_legacy_entry(
    hass: HomeAssistant,
    *,
    unique_id: str,
    host: str,
    hostname: str,
) -> None:
    """Adopt one legacy host-based ID; abort if several entries match.

    The config flow updates the endpoint and schedules a reload through
    _abort_if_unique_id_configured after this identity migration.
    """
    entries = hass.config_entries.async_entries(DOMAIN)
    if any(entry.unique_id == unique_id for entry in entries):
        return

    candidates = {_normalize_host(value) for value in (host, hostname) if value}
    matches = []
    for entry in entries:
        if entry.source == SOURCE_IGNORE:
            continue
        old_id = _normalize_host(entry.unique_id or "")
        old_host = _normalize_host(entry.data.get(CONF_HOST, ""))
        if old_id and old_id == old_host and old_id in candidates:
            matches.append(entry)

    if len(matches) > 1:
        raise AbortFlow("already_configured")
    if matches:
        hass.config_entries.async_update_entry(matches[0], unique_id=unique_id)
