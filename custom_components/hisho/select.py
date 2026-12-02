"""Selects: "Phone alerts" (which of Hisho's alerts reach the Hisho phone app) and "Hisho voice" (how Hisho sounds
on every speaker, the same list as Settings > Voice on Hisho's dashboard)."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import HishoConfigEntry, HishoCoordinator
from .entity import HishoEntity

PARALLEL_UPDATES = 1
LEVELS = ["all", "problems", "important", "off"]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HishoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the phone-alerts select when Hisho lets this Home Assistant change it."""
    coordinator = entry.runtime_data
    if coordinator.data.can("notify.channels") and "phone_levels" in coordinator.data.raw:
        async_add_entities([HishoPhoneAlerts(coordinator)])
    if coordinator.data.can("voice.choose") and "voice" in coordinator.data.raw:
        async_add_entities([HishoVoice(coordinator)])


class HishoPhoneAlerts(HishoEntity, SelectEntity):
    """Everything, problems, important (critical and decisions), or nothing."""

    _attr_translation_key = "phone_alerts"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = LEVELS

    def __init__(self, coordinator: HishoCoordinator) -> None:
        """Set up the select."""
        super().__init__(coordinator, "phone_alerts")

    @property
    def current_option(self) -> str | None:
        """The app channel's level."""
        level = (self.coordinator.data.raw.get("phone") or {}).get("channel")
        return level if level in LEVELS else None

    async def async_select_option(self, option: str) -> None:
        """Set it in Hisho."""
        await self.coordinator.async_action("notify.channels", "", {"app": option}, context=self._context)


class HishoVoice(HishoEntity, SelectEntity):
    """Hisho's voice on the satellites and speakers (Chatterbox Turbo's voices on Hisho's voice machine)."""

    _attr_translation_key = "voice"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: HishoCoordinator) -> None:
        """Set up the select."""
        super().__init__(coordinator, "voice")

    @property
    def _voice(self) -> dict:
        return self.coordinator.data.raw.get("voice") or {}

    @property
    def available(self) -> bool:
        """Only while Hisho has a natural voice and its machine answers."""
        return super().available and bool(self._voice.get("ready")) and bool(self._voice.get("up"))

    @property
    def options(self) -> list[str]:
        """The voices the voice machine has now."""
        return list(self._voice.get("voices") or [])

    @property
    def current_option(self) -> str | None:
        """The voice in use."""
        name = self._voice.get("voice")
        return name if name in self.options else None

    async def async_select_option(self, option: str) -> None:
        """Pick it in Hisho: every speaker, from the next sentence."""
        await self.coordinator.async_action("voice.choose", option, {}, context=self._context)
