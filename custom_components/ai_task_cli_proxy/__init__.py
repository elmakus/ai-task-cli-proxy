"""CLIProxyAPI Image Generation integration."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .coordinator import CLIProxyAPIConfigEntry, CLIProxyAPICoordinator

PLATFORMS = (Platform.AI_TASK,)


async def async_setup_entry(hass: HomeAssistant, entry: CLIProxyAPIConfigEntry) -> bool:
    """Check the route before loading the AI Task entity."""
    coordinator = CLIProxyAPICoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_entry_updated(
    hass: HomeAssistant, entry: CLIProxyAPIConfigEntry
) -> None:
    """Reload after a connection flow; apply ordinary options in place."""
    coordinator = entry.runtime_data
    if coordinator.reload_on_update:
        coordinator.reload_on_update = False
        hass.config_entries.async_schedule_reload(entry.entry_id)
    else:
        await coordinator.async_request_refresh()


async def async_unload_entry(
    hass: HomeAssistant, entry: CLIProxyAPIConfigEntry
) -> bool:
    """Unload the entry's platforms."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
