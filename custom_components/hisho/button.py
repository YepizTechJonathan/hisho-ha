"""Buttons: Hisho's one-press controls (wake, park, restart, add-on buttons, housekeeping).

A button exists only when Hisho lets this Home Assistant do that action. Buttons
that power something off or remove something are created disabled, like the
dashboard keeps them behind a confirm: enabling one is the owner saying yes, so
its press is sent confirmed. Cards ask before they press.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import HishoConfigEntry, HishoCoordinator
from .entity import HishoAddonEntity, HishoBoxEntity, HishoEntity, HishoMachineEntity, Known, machine_items

PARALLEL_UPDATES = 1  # one press at a time: each is a real action on the fleet


@dataclass(frozen=True, kw_only=True)
class HishoButtonDescription(ButtonEntityDescription):
    """A press = one Hisho action."""

    action: str
    danger: bool = False
    sure: bool = False   # Hisho wants a confirm for it, but it is no danger one: the card asks first


HUB_BUTTONS = (
    HishoButtonDescription(key="hide_acked", translation_key="hide_acked", action="alerts.hide_acked"),
    HishoButtonDescription(
        key="clear_phone", translation_key="clear_phone", action="push.clear",
        entity_category=EntityCategory.CONFIG,
    ),
    HishoButtonDescription(
        key="reap_jobs", translation_key="reap_jobs", action="jobs.reap", entity_category=EntityCategory.CONFIG
    ),
    HishoButtonDescription(key="check_souko", translation_key="check_souko", action="check.run"),
    HishoButtonDescription(key="run_after_check", translation_key="run_after_check", action="after_check.run"),
    HishoButtonDescription(key="run_fleet_watch", translation_key="run_fleet_watch", action="fleet_watch.run"),
    # ends a test of add-ons and features: what it turned off is on again, what was off for good stays off
    HishoButtonDescription(key="switches_restore", translation_key="switches_restore", action="switches.restore"),
    HishoButtonDescription(key="trust_end", translation_key="trust_end", action="trust.end"),
)
MOVE = HishoButtonDescription(key="move_to_core", translation_key="move_to_core", action="companion.move", danger=True)
WAKE = HishoButtonDescription(key="wake", translation_key="wake", action="machine.wake")
PARK = HishoButtonDescription(key="park", translation_key="park", action="machine.park", danger=True)
# A power board's reset / force off (Core lists them only for a machine with a board that is not protected)
RESET = HishoButtonDescription(key="reset", translation_key="reset", action="machine.reset", danger=True)
FORCE_OFF = HishoButtonDescription(key="force_off", translation_key="force_off", action="machine.force_off",
                                   danger=True)
# Start on Windows (a power-board machine with Windows' boot entry in Fleet.yaml): powers it on straight into Windows,
# or restarts a running Linux into it. Enabled and unconfirmed, like Wake: it never cuts anything off without saving
WINDOWS = HishoButtonDescription(key="windows", translation_key="windows", action="machine.windows")
# A PC with two systems while its Windows runs: restart it into Linux (Windows warns a minute ahead)
LINUX = HishoButtonDescription(key="linux", translation_key="linux", action="machine.linux", sure=True)
# The system's own shut down over ssh (Windows' shutdown, a poweroff), for a power-board machine Hisho can reach
SHUTDOWN = HishoButtonDescription(key="shutdown", translation_key="shutdown", action="machine.shutdown", danger=True)
# Take Hisho's admin rights away on a machine (back on needs that machine's password: `hisho admin on` there)
ADMIN_OFF = HishoButtonDescription(key="admin_off", translation_key="admin_off", action="machine.admin_off",
                                   danger=True)

# A kid's PC (parental controls): lock now and 30 more minutes press at once; time's up and shut down are danger ones
PARENTAL = (
    HishoButtonDescription(key="parental_lock", translation_key="parental_lock", action="parental.lock"),
    HishoButtonDescription(key="parental_more", translation_key="parental_more", action="parental.more"),
    HishoButtonDescription(key="parental_stop", translation_key="parental_stop", action="parental.stop", danger=True),
    HishoButtonDescription(key="parental_off", translation_key="parental_off", action="parental.off", danger=True),
)
MORE_MINUTES = 30


class _Press:
    """Shared press: run the action, confirmed when the button is a danger one (it had to be enabled)."""

    coordinator: HishoCoordinator
    entity_description: HishoButtonDescription
    _target: str
    _args: dict[str, Any]

    async def async_press(self) -> None:
        """Press it."""
        await self.coordinator.async_action(
            self.entity_description.action, self._target, self._args,
            confirm=self.entity_description.danger or self.entity_description.sure, context=self._context,
        )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HishoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add buttons as Hisho reports what can be pressed."""
    coordinator = entry.runtime_data
    known = Known()

    @callback
    def _add_new() -> None:
        data = coordinator.data
        new: list[ButtonEntity] = []

        def add(key: str, entity: ButtonEntity) -> None:
            if key not in known:
                new.append(known.add(key, entity))

        for desc in HUB_BUTTONS:
            if data.can(desc.action):
                add(f"hub:{desc.key}", HishoHubButton(coordinator, desc))
        for machine_id in data.machines:
            controls = data.controls.get(machine_id) or {}
            for desc in (WAKE, WINDOWS, LINUX, PARK, SHUTDOWN, RESET, FORCE_OFF):
                if desc.key in (controls.get("power") or []) and data.can(desc.action):
                    add(f"machine:{machine_id}:{desc.key}", HishoMachineButton(coordinator, machine_id, desc))
            if (data.machines.get(machine_id) or {}).get("admin") is not None and data.can(ADMIN_OFF.action):
                add(f"machine:{machine_id}:{ADMIN_OFF.key}", HishoMachineButton(coordinator, machine_id, ADMIN_OFF))
            if data.can("unit.restart"):
                for unit in controls.get("units") or []:
                    if "restart" in (unit.get("actions") or []):
                        add(f"unit:{machine_id}:{unit['unit']}",
                            HishoUnitRestartButton(coordinator, machine_id, unit))
            if data.can("device.press"):
                for item in machine_items(data, machine_id):
                    for act in item.get("actions") or []:
                        add(f"item:{machine_id}:{item['addon']}:{item['entry']}:{item['id']}:{act['id']}",
                            HishoMachineItemButton(coordinator, machine_id, item, act))
        for machine_id in data.parental:
            if machine_id in data.machines:
                for desc in PARENTAL:
                    if data.can(desc.action):
                        add(f"parental:{machine_id}:{desc.key}", HishoParentalButton(coordinator, machine_id, desc))
        if data.can("device.press"):
            for device_id, box in data.devices.items():
                for item in box.get("items") or []:
                    for act in item.get("actions") or []:
                        add(f"item:{device_id}:{item['addon']}:{item['entry']}:{item['id']}:{act['id']}",
                            HishoBoxItemButton(coordinator, device_id, item, act))
        if data.can("addon.run"):
            for name, addon in data.addons.items():
                for act in addon.get("actions") or []:
                    add(f"addon:{name}:{act['id']}", HishoAddonActionButton(coordinator, name, act))
        if data.can(MOVE.action):
            for co in data.raw.get("companions") or []:
                if co.get("move_to") and co.get("addon") in data.addons:
                    add(f"addon:{co['addon']}:{MOVE.key}", HishoMoveButton(coordinator, co["addon"], co["move_to"]))
        if new:
            async_add_entities(new)

    _add_new()
    entry.async_on_unload(coordinator.async_add_listener(_add_new))


class HishoHubButton(_Press, HishoEntity, ButtonEntity):
    """Housekeeping for the whole fleet."""

    def __init__(self, coordinator: HishoCoordinator, description: HishoButtonDescription) -> None:
        """Set up the button."""
        super().__init__(coordinator, description.key)
        self.entity_description = description
        self._target, self._args = "", {}


class HishoMachineButton(_Press, HishoMachineEntity, ButtonEntity):
    """Wake or park a reserve machine."""

    def __init__(self, coordinator: HishoCoordinator, machine_id: str, description: HishoButtonDescription) -> None:
        """Set up the button."""
        super().__init__(coordinator, machine_id, description.key)
        self.entity_description = description
        self._attr_entity_registry_enabled_default = not description.danger
        self._target, self._args = machine_id, {}

    @property
    def available(self) -> bool:
        """Restart to Linux only while the PC runs Windows."""
        return super().available and (self.entity_description.key != "linux"
                                      or (self.machine or {}).get("running") == "Windows")


class HishoUnitRestartButton(_Press, HishoMachineEntity, ButtonEntity):
    """Restart one of the services Hisho lets the dashboard control."""

    def __init__(self, coordinator: HishoCoordinator, machine_id: str, unit: dict[str, Any]) -> None:
        """Set up the button."""
        super().__init__(coordinator, machine_id, f"restart_{unit['unit']}")
        self.entity_description = HishoButtonDescription(
            key=f"restart_{unit['unit']}", translation_key="restart_unit", action="unit.restart"
        )
        self._attr_translation_placeholders = {"unit": unit.get("label") or unit["unit"]}
        self._target, self._args = machine_id, {"unit": unit["unit"]}


def _item_description(item: dict[str, Any], act: dict[str, Any]) -> HishoButtonDescription:
    return HishoButtonDescription(
        key=f"{item['addon']}_{item['entry']}_{item['id']}_{act['id']}",
        translation_key="item_action",
        action="device.press",
        danger=bool(act.get("danger")),
    )


def _item_args(item: dict[str, Any], act: dict[str, Any]) -> dict[str, Any]:
    return {"entry": item["entry"], "item": item["id"], "action": act["id"]}


class HishoMachineItemButton(_Press, HishoMachineEntity, ButtonEntity):
    """An add-on's button about a fleet machine (e.g. reinstall node_exporter)."""

    def __init__(
        self, coordinator: HishoCoordinator, machine_id: str, item: dict[str, Any], act: dict[str, Any]
    ) -> None:
        """Set up the button."""
        desc = _item_description(item, act)
        super().__init__(coordinator, machine_id, desc.key)
        self.entity_description = desc
        self._attr_translation_placeholders = {"item": item.get("name") or item["id"],
                                               "action": act.get("label") or act["id"]}
        self._attr_entity_registry_enabled_default = not desc.danger
        self._target, self._args = item["addon"], _item_args(item, act)


class HishoBoxItemButton(_Press, HishoBoxEntity, ButtonEntity):
    """An add-on's button on a box it knows (e.g. Proxmox: shut down TruenasCE)."""

    def __init__(self, coordinator: HishoCoordinator, device_id: str, item: dict[str, Any], act: dict[str, Any]) -> None:
        """Set up the button."""
        desc = _item_description(item, act)
        super().__init__(coordinator, device_id, desc.key)
        self.entity_description = desc
        self._attr_translation_placeholders = {"item": item.get("name") or item["id"],
                                               "action": act.get("label") or act["id"]}
        self._attr_entity_registry_enabled_default = not desc.danger
        self._target, self._args = item["addon"], _item_args(item, act)


class HishoAddonActionButton(_Press, HishoAddonEntity, ButtonEntity):
    """One of an add-on's declared actions (e.g. Web Factory: deploy dev now)."""

    def __init__(self, coordinator: HishoCoordinator, name: str, act: dict[str, Any]) -> None:
        """Set up the button."""
        desc = HishoButtonDescription(
            key=f"action_{act['id']}", translation_key="addon_action", action="addon.run",
            danger=bool(act.get("danger")),
        )
        super().__init__(coordinator, name, desc.key)
        self.entity_description = desc
        self._attr_translation_placeholders = {"action": act.get("label") or act["id"]}
        self._attr_entity_registry_enabled_default = not desc.danger
        self._target, self._args = name, {"action": act["id"]}


class HishoMoveButton(_Press, HishoAddonEntity, ButtonEntity):
    """Move to Kihon: a service Hisho installed before the Core machine existed goes there, data and logins with
    it; the old copy is only stopped. Created disabled, like the dashboard's confirm."""

    entity_description = MOVE

    def __init__(self, coordinator: HishoCoordinator, name: str, to: str) -> None:
        """Set up the button."""
        super().__init__(coordinator, name, MOVE.key)
        self._attr_translation_placeholders = {"to": to.title()}
        self._attr_entity_registry_enabled_default = False
        self._target, self._args = name, {}

    @property
    def available(self) -> bool:
        """Only while there is something to move."""
        return super().available and any(
            c.get("addon") == self.addon_name and c.get("move_to") for c in self.coordinator.data.raw.get("companions") or []
        )


class HishoParentalButton(_Press, HishoMachineEntity, ButtonEntity):
    """A kid's PC: lock the screen, 30 more minutes, time's up for today, shut down."""

    def __init__(self, coordinator: HishoCoordinator, machine_id: str, description: HishoButtonDescription) -> None:
        """Set up the button."""
        super().__init__(coordinator, machine_id, description.key)
        self.entity_description = description
        self._target = machine_id
        self._args = {"value": MORE_MINUTES} if description.key == "parental_more" else {}
        self._attr_entity_registry_enabled_default = not description.danger

    @property
    def available(self) -> bool:
        """Only while Hisho can read the PC."""
        return super().available and bool((self.coordinator.data.parental.get(self.machine_id) or {}).get("reachable"))
