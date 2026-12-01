"""Persisted record of the dynamic hardware one station has ever reported.

Ports and expansion packs come and go in the telemetry stream: a port row only
shows up while something is plugged into it, and the expansion-pack list is
empty when no pack is attached. Entity ids must not follow that ebb and flow,
so everything the station has ever reported is stored here and used to
re-create the very same entities on the next start.
"""

from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
STORAGE_KEY = f"{DOMAIN}.dynamic_entities"
SAVE_DELAY = 10


class EntityInventory:
    """Known dynamic hardware for one config entry."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[dict[str, list[str]]] = Store(
            hass, STORAGE_VERSION, f"{STORAGE_KEY}.{entry_id}"
        )
        self._known: dict[str, set[str]] = {}

    async def async_load(self) -> None:
        """Read the inventory written by an earlier run."""
        stored = await self._store.async_load()
        if not isinstance(stored, dict):
            return
        for kind, values in stored.items():
            if isinstance(values, list):
                self._known[str(kind)] = {str(value) for value in values}
        _LOGGER.debug("loaded dynamic entity inventory: %s", self._snapshot())

    def known(self, kind: str) -> set[str]:
        """Identities of this kind recorded earlier."""
        return set(self._known.get(kind, ()))

    def remember(self, kind: str, identity: str) -> bool:
        """Record one identity; returns True when it was not known before."""
        values = self._known.setdefault(kind, set())
        if identity in values:
            return False
        values.add(identity)
        self._store.async_delay_save(self._snapshot, SAVE_DELAY)
        return True

    @callback
    def _snapshot(self) -> dict[str, list[str]]:
        return {kind: sorted(values) for kind, values in self._known.items()}

    async def async_flush(self) -> None:
        """Write the inventory to disk now (used on unload)."""
        await self._store.async_save(self._snapshot())
