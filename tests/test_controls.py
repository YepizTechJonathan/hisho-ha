"""Hisho's controls in Home Assistant: buttons, switches, needs-you list, alert event, phone, services."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import io
import json
from typing import Any
from unittest.mock import AsyncMock, patch
import wave

from freezegun.api import FrozenDateTimeFactory
import pytest

from homeassistant.components.todo import TodoItemStatus
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.hisho import services
from custom_components.hisho.const import DOMAIN

from .conftest import SNAPSHOT_URL, URL, setup_entry

INSTANCE = "0123456789abcdef0123456789abcdef"
ACTION_URL = URL + "/api/ha/action"


@pytest.fixture
def hisho(aioclient_mock: AiohttpClientMocker, snapshot_data: dict[str, Any]) -> AiohttpClientMocker:
    """Hisho Core answering the snapshot and accepting actions."""
    aioclient_mock.get(SNAPSHOT_URL, json=snapshot_data)
    aioclient_mock.post(ACTION_URL, json={"ok": True})
    return aioclient_mock


def _eid(hass: HomeAssistant, platform: str, unique_suffix: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{INSTANCE}_{unique_suffix}")
    assert entity_id, f"no {platform} {unique_suffix}"
    return entity_id


def _actions(mock: AiohttpClientMocker) -> list[dict[str, Any]]:
    return [call[2] for call in mock.mock_calls if str(call[1]) == ACTION_URL]


async def _enable(hass: HomeAssistant, entity_id: str, entry: MockConfigEntry) -> None:
    er.async_get(hass).async_update_entity(entity_id, disabled_by=None)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()


async def test_wake_sends_the_action(hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry) -> None:
    """Wake is enabled and plain."""
    await setup_entry(hass, config_entry)
    await hass.services.async_call("button", "press", {"entity_id": _eid(hass, "button", "hashira-ren_wake")}, blocking=True)
    assert _actions(hisho)[-1] == {"action": "machine.wake", "target": "hashira-ren", "args": {}}


async def test_danger_buttons_start_disabled_and_press_confirmed(
    hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """Park and a VM shutdown are opt-in; once enabled, the press is sent confirmed."""
    await setup_entry(hass, config_entry)
    registry = er.async_get(hass)
    park = _eid(hass, "button", "hashira-ren_park")
    shutdown = _eid(hass, "button", "device_truenas_proxmox_PVE_521_shutdown")
    assert registry.async_get(park).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert registry.async_get(shutdown).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    await _enable(hass, shutdown, config_entry)
    await hass.services.async_call("button", "press", {"entity_id": shutdown}, blocking=True)
    assert _actions(hisho)[-1] == {
        "action": "device.press", "target": "proxmox",
        "args": {"entry": "PVE", "item": "521", "action": "shutdown"}, "confirm": True,
    }


async def test_power_board_reset_and_force_off_are_opt_in_and_confirmed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry, snapshot_data: dict[str, Any]
) -> None:
    """A machine with a power board gets Reset and Force power off, created disabled and pressed confirmed; a
    protected machine (Core leaves them out of its power list) gets neither."""
    data = json.loads(json.dumps(snapshot_data))
    data["controls"]["hashira-ren"]["power"] = ["park", "wake", "reset", "force_off"]
    data["allowed"] = [*data.get("allowed", []), "machine.reset", "machine.force_off"]   # what a newer Core allows
    aioclient_mock.get(SNAPSHOT_URL, json=data)
    aioclient_mock.post(ACTION_URL, json={"ok": True})
    await setup_entry(hass, config_entry)
    registry = er.async_get(hass)
    reset, force_off = _eid(hass, "button", "hashira-ren_reset"), _eid(hass, "button", "hashira-ren_force_off")
    assert registry.async_get(reset).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert registry.async_get(force_off).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert not [e for e in er.async_entries_for_config_entry(registry, config_entry.entry_id)
                if e.unique_id.endswith("souko_reset") or e.unique_id.endswith("souko_force_off")]
    await _enable(hass, reset, config_entry)
    await hass.services.async_call("button", "press", {"entity_id": reset}, blocking=True)
    assert _actions(aioclient_mock)[-1] == {"action": "machine.reset", "target": "hashira-ren", "args": {}, "confirm": True}


async def test_a_shut_down_button_is_opt_in_and_confirmed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry, snapshot_data: dict[str, Any]
) -> None:
    """A machine Hisho can shut down properly (its own shutdown over ssh) gets Shut down, created disabled and pressed
    confirmed."""
    data = json.loads(json.dumps(snapshot_data))
    data["controls"]["hashira-ren"]["power"] = ["shutdown", "wake"]
    data["allowed"] = [*data.get("allowed", []), "machine.shutdown"]
    aioclient_mock.get(SNAPSHOT_URL, json=data)
    aioclient_mock.post(ACTION_URL, json={"ok": True})
    await setup_entry(hass, config_entry)
    registry = er.async_get(hass)
    shutdown = _eid(hass, "button", "hashira-ren_shutdown")
    assert registry.async_get(shutdown).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    await _enable(hass, shutdown, config_entry)
    await hass.services.async_call("button", "press", {"entity_id": shutdown}, blocking=True)
    assert _actions(aioclient_mock)[-1] == {"action": "machine.shutdown", "target": "hashira-ren", "args": {},
                                            "confirm": True}



async def test_admin_rights_show_per_machine_and_turning_them_off_is_opt_in_and_confirmed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry, snapshot_data: dict[str, Any]
) -> None:
    """Hisho's admin rights on a machine (Core 2026-12-13+): a sensor, and Turn off admin rights, created disabled and
    pressed confirmed. A machine that doesn't report them gets neither."""
    data = json.loads(json.dumps(snapshot_data))
    ren = next(m for m in data["machines"] if m["id"] == "hashira-ren")
    ren["admin"] = True
    data["allowed"] = [*data.get("allowed", []), "machine.admin_off"]
    aioclient_mock.get(SNAPSHOT_URL, json=data)
    aioclient_mock.post(ACTION_URL, json={"ok": True})
    await setup_entry(hass, config_entry)
    assert hass.states.get(_eid(hass, "binary_sensor", "hashira-ren_admin_rights")).state == STATE_ON
    registry = er.async_get(hass)
    assert not [e for e in er.async_entries_for_config_entry(registry, config_entry.entry_id)
                if e.unique_id.endswith("admin_off") and "hashira-ren" not in e.unique_id]
    off = _eid(hass, "button", "hashira-ren_admin_off")
    assert registry.async_get(off).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    await _enable(hass, off, config_entry)
    await hass.services.async_call("button", "press", {"entity_id": off}, blocking=True)
    assert _actions(aioclient_mock)[-1] == {"action": "machine.admin_off", "target": "hashira-ren", "args": {},
                                            "confirm": True}

async def test_local_shows_whether_a_machine_is_on_the_home_network(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry, snapshot_data: dict[str, Any]
) -> None:
    """Core 2026-12-17 (machine_local.py): a home-only computer is a Hashira worker; "Local" says whether it is home.
    A machine that can't tell gets no sensor."""
    data = json.loads(json.dumps(snapshot_data))
    ren = next(m for m in data["machines"] if m["id"] == "hashira-ren")
    ren["local"] = False
    aioclient_mock.get(SNAPSHOT_URL, json=data)
    await setup_entry(hass, config_entry)
    assert hass.states.get(_eid(hass, "binary_sensor", "hashira-ren_on_home_network")).state == STATE_OFF
    registry = er.async_get(hass)
    assert not [e for e in er.async_entries_for_config_entry(registry, config_entry.entry_id)
                if e.unique_id.endswith("on_home_network") and "hashira-ren" not in e.unique_id]

PARENTAL = [{"machine": "hashira-ren", "state": "on", "child": "kid", "reachable": True, "signed_in": True,
             "minutes_left_today": 29, "minutes_played_today": 65, "hours_today": "8:00-21:00", "note": None,
             "at": 1, "days": [{"day": "Mon", "minutes": 60, "hours": "all day"}],
             "setup": "95bfef4", "setup_error": None}]


async def test_a_kids_pc_gets_time_left_signed_in_and_its_controls(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry, snapshot_data: dict[str, Any]
) -> None:
    """Parental controls: minutes left and played, signed in, Lock and 30 more minutes at once; Time's up and Shut
    down created disabled and pressed confirmed; the service sends limits and hours as Hisho takes them."""
    data = json.loads(json.dumps(snapshot_data))
    data["parental"] = PARENTAL
    data["allowed"] = [*data.get("allowed", []), *(f"parental.{x}" for x in ("lock", "stop", "more", "limits",
                                                                             "hours", "off"))]
    aioclient_mock.get(SNAPSHOT_URL, json=data)
    aioclient_mock.post(ACTION_URL, json={"ok": True})
    await setup_entry(hass, config_entry)
    left = hass.states.get(_eid(hass, "sensor", "hashira-ren_parental_time_left"))
    assert left.state == "29" and left.attributes["child"] == "kid" and left.attributes["unlimited"] is False
    assert left.attributes["setup"] == "95bfef4" and left.attributes["setup_error"] is None
    assert hass.states.get(_eid(hass, "sensor", "hashira-ren_parental_played_today")).state == "65"
    assert hass.states.get(_eid(hass, "binary_sensor", "hashira-ren_parental_signed_in")).state == "on"
    await hass.services.async_call("button", "press", {"entity_id": _eid(hass, "button", "hashira-ren_parental_more")},
                                   blocking=True)
    assert _actions(aioclient_mock)[-1] == {"action": "parental.more", "target": "hashira-ren", "args": {"value": 30}}
    registry = er.async_get(hass)
    stop = _eid(hass, "button", "hashira-ren_parental_stop")
    assert registry.async_get(stop).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    await _enable(hass, stop, config_entry)
    await hass.services.async_call("button", "press", {"entity_id": stop}, blocking=True)
    assert _actions(aioclient_mock)[-1] == {"action": "parental.stop", "target": "hashira-ren", "args": {},
                                            "confirm": True}
    await hass.services.async_call("hisho", "parental", {"machine": "hashira-ren", "control": "limits",
                                                         "limits": [60, 60, 60, 60, 90, 120, "none"]}, blocking=True)
    assert _actions(aioclient_mock)[-1]["args"] == {"value": [60, 60, 60, 60, 90, 120, None]}
    await hass.services.async_call("hisho", "parental", {"machine": "hashira-ren", "control": "hours", "start": 8,
                                                         "end": 21}, blocking=True)
    assert _actions(aioclient_mock)[-1]["args"] == {"value": 8, "end": 21}


async def test_a_kids_pc_that_is_off_is_unavailable_not_zero(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry, snapshot_data: dict[str, Any]
) -> None:
    """A switched-off PC: its readings are unavailable (unknown), never "0 minutes" or "nobody signed in"."""
    data = json.loads(json.dumps(snapshot_data))
    data["parental"] = [{"machine": "hashira-ren", "state": "off", "reachable": False, "note": "switched off"}]
    data["allowed"] = [*data.get("allowed", []), "parental.lock"]
    aioclient_mock.get(SNAPSHOT_URL, json=data)
    await setup_entry(hass, config_entry)
    assert hass.states.get(_eid(hass, "sensor", "hashira-ren_parental_time_left")).state == "unavailable"
    assert hass.states.get(_eid(hass, "binary_sensor", "hashira-ren_parental_signed_in")).state == "unavailable"
    assert hass.states.get(_eid(hass, "button", "hashira-ren_parental_lock")).state == "unavailable"


async def test_buttons_follow_what_hisho_allows(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry, snapshot_data: dict[str, Any]
) -> None:
    """A read-only Home Assistant gets status and no controls."""
    aioclient_mock.get(SNAPSHOT_URL, json={**snapshot_data, "allowed": []})
    await setup_entry(hass, config_entry)
    platforms = {e.domain for e in er.async_entries_for_config_entry(er.async_get(hass), config_entry.entry_id)}
    assert "button" not in platforms and "switch" not in platforms and "notify" not in platforms
    assert "sensor" in platforms and "todo" in platforms


async def test_machine_item_and_addon_buttons(
    hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """An add-on's button about a machine sits on the machine; declared actions on the add-on."""
    await setup_entry(hass, config_entry)
    check = _eid(hass, "button", "souko_prometheus_souko_exporter_check")
    assert hass.states.get(check).attributes["friendly_name"] == "Souko node_exporter: Check"
    deploy = _eid(hass, "button", "addon_web-factory_action_deploy-dev")
    await hass.services.async_call("button", "press", {"entity_id": deploy}, blocking=True)
    assert _actions(hisho)[-1] == {"action": "addon.run", "target": "web-factory", "args": {"action": "deploy-dev"}}
    restart = _eid(hass, "button", "kihon_restart_hisho-agent.service")
    assert hass.states.get(restart).attributes["friendly_name"] == "Kihon Restart Hisho agent"


async def test_hisho_refusing_an_action_is_an_error_in_ha(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry, snapshot_data: dict[str, Any]
) -> None:
    """403 from Hisho reads as "not allowed", with Hisho's reason."""
    aioclient_mock.get(SNAPSHOT_URL, json=snapshot_data)
    aioclient_mock.post(ACTION_URL, status=403, json={"detail": "needs the operate scope"})
    await setup_entry(hass, config_entry)
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            "button", "press", {"entity_id": _eid(hass, "button", "hashira-ren_wake")}, blocking=True
        )
    assert err.value.translation_key == "action_not_allowed"


async def test_maintenance_switches(hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry) -> None:
    """Fleet, machine, box and add-on maintenance; on is sent confirmed."""
    await setup_entry(hass, config_entry)
    ionos = _eid(hass, "switch", "device_ionos_maintenance")
    assert hass.states.get(ionos).state == STATE_ON
    assert hass.states.get(ionos).attributes["reason"] == "updates"
    assert hass.states.get(_eid(hass, "switch", "fleet_maintenance")).state == STATE_OFF
    await hass.services.async_call("switch", "turn_on", {"entity_id": _eid(hass, "switch", "souko_maintenance")}, blocking=True)
    assert _actions(hisho)[-1] == {
        "action": "maintenance.on", "target": "souko", "args": {"reason": "from Home Assistant"}, "confirm": True,
    }
    await hass.services.async_call("switch", "turn_off", {"entity_id": ionos}, blocking=True)
    assert _actions(hisho)[-1] == {"action": "maintenance.off", "target": "ionos", "args": {}}
    _eid(hass, "switch", "addon_web-factory_maintenance")


async def test_service_switch_and_addon_enabled(
    hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """Start/stop a service; turning an add-on off asks Hisho confirmed."""
    await setup_entry(hass, config_entry)
    ollama = _eid(hass, "switch", "souko_unit_ollama.service")
    assert hass.states.get(ollama).state == STATE_OFF
    await hass.services.async_call("switch", "turn_on", {"entity_id": ollama}, blocking=True)
    assert _actions(hisho)[-1] == {"action": "unit.start", "target": "souko", "args": {"unit": "ollama.service"}}
    await hass.services.async_call("switch", "turn_off", {"entity_id": ollama}, blocking=True)
    assert _actions(hisho)[-1]["confirm"] is True
    email = _eid(hass, "switch", "addon_email_enabled")
    await hass.services.async_call("switch", "turn_off", {"entity_id": email}, blocking=True)
    assert _actions(hisho)[-1] == {"action": "addon.disable", "target": "email", "args": {}, "confirm": True}


async def test_needs_you_list(hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry) -> None:
    """Open items first, Claude's finding in the description, pairing requests left to Hisho; tick = ack."""
    await setup_entry(hass, config_entry)
    entity_id = _eid(hass, "todo", "needs_you")
    assert hass.states.get(entity_id).state == "1"  # one not acknowledged
    items = (await hass.services.async_call(
        "todo", "get_items", {"entity_id": entity_id}, blocking=True, return_response=True
    ))[entity_id]["items"]
    assert [i["uid"] for i in items] == ["d2eb836753a0", "7cfe27652174"]
    assert "Hisho found: Disk sdh" in items[0]["description"]
    assert "✓ Reply written: waiting in Approvals" in items[0]["description"]   # "Hisho, reply for me" (2026-12-01)
    count = hass.states.get(_eid(hass, "sensor", "needs_you"))
    assert count.attributes["alerts"][0]["handle"] == "Hisho, handle it"
    await hass.services.async_call("hisho", "alert", {"alert_id": "d2eb836753a0", "verb": "handle"}, blocking=True)
    assert _actions(hisho)[-1] == {"action": "alert.handle", "target": "d2eb836753a0", "args": {}}
    assert items[1]["status"] == TodoItemStatus.COMPLETED
    await hass.services.async_call(
        "todo", "update_item", {"entity_id": entity_id, "item": "d2eb836753a0", "status": "completed"}, blocking=True
    )
    assert _actions(hisho)[-1] == {"action": "alert.ack", "target": "d2eb836753a0", "args": {}}
    await hass.services.async_call(
        "todo", "update_item", {"entity_id": entity_id, "item": "7cfe27652174", "status": "needs_action"}, blocking=True
    )
    assert _actions(hisho)[-1]["action"] == "alert.unack"


async def test_alert_event_fires_on_new_and_resolved(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry,
    snapshot_data: dict[str, Any], freezer: FrozenDateTimeFactory,
) -> None:
    """What is open at start-up is not news; a new item and a resolved one are."""
    aioclient_mock.get(SNAPSHOT_URL, json=snapshot_data)
    await setup_entry(hass, config_entry)
    event_id = _eid(hass, "event", "alert_event")
    assert hass.states.get(event_id).state == "unknown"

    new = {"id": "n3w", "severity": "critical", "title": "kihon is down", "detail": "", "source": "fleet",
           "machine": "kihon", "muted": None, "off": False, "pair": None, "investigation": None}
    changed = json.loads(json.dumps(snapshot_data))
    changed["alerts"] = [a for a in changed["alerts"] if a["id"] != "7cfe27652174"] + [new]
    aioclient_mock.clear_requests()
    aioclient_mock.get(SNAPSHOT_URL, json=changed)
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get(event_id)
    assert state.attributes["event_type"] in ("opened", "resolved")
    assert state.attributes["id"] in ("n3w", "7cfe27652174")


async def test_phone_app_target(hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry) -> None:
    """notify.send_message goes to Hisho's phone app."""
    await setup_entry(hass, config_entry)
    await hass.services.async_call(
        "notify", "send_message",
        {"entity_id": _eid(hass, "notify", "phone"), "message": "Dinner", "title": "Home"}, blocking=True,
    )
    assert _actions(hisho)[-1] == {"action": "notify.send", "target": "", "args": {"message": "Dinner", "title": "Home"}}


async def test_add_on_boxes_and_add_ons_are_devices(
    hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """TrueNAS and IONOS under the hub; a box that is a fleet machine is not doubled; add-ons too."""
    await setup_entry(hass, config_entry)
    devices = dr.async_get(hass)
    hub = devices.async_get_device_by_identifier((DOMAIN, INSTANCE), config_entry.entry_id)
    truenas = devices.async_get_device_by_identifier((DOMAIN, f"{INSTANCE}_device_truenas"), config_entry.entry_id)
    assert truenas.via_device_id == hub.id and truenas.model == "Storage"
    assert devices.async_get_device_by_identifier((DOMAIN, f"{INSTANCE}_device_hashira-ren"), config_entry.entry_id) is None
    assert hass.states.get(_eid(hass, "sensor", "device_truenas_health")).state == "problem"
    pool = hass.states.get(_eid(hass, "sensor", "device_truenas_item_truenas_truenas_pool-Potter"))
    assert pool.state == "warn" and pool.attributes["friendly_name"] == "truenas Pool Potter"
    email = devices.async_get_device_by_identifier((DOMAIN, f"{INSTANCE}_addon_email"), config_entry.entry_id)
    assert email.entry_type is dr.DeviceEntryType.SERVICE and email.sw_version == "0.1.4"
    assert hass.states.get(_eid(hass, "sensor", "addon_email_status")).state == "needs_setup"


async def test_hub_counts_and_core_reachable(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry,
    snapshot_data: dict[str, Any], freezer: FrozenDateTimeFactory,
) -> None:
    """Counts on the hub; Core reachable stays available when Core is not."""
    aioclient_mock.get(SNAPSHOT_URL, json=snapshot_data)
    await setup_entry(hass, config_entry)
    assert hass.states.get(_eid(hass, "sensor", "needs_you")).state == "2"  # the pairing request counts too
    assert hass.states.get(_eid(hass, "sensor", "jobs_active")).state == "1"
    assert hass.states.get(_eid(hass, "sensor", "jobs_failed")).state == "1"
    assert hass.states.get(_eid(hass, "sensor", "projects_waiting")).state == "1"
    done = hass.states.get(_eid(hass, "sensor", "done_for_you"))
    assert done.state == "2" and done.attributes["items"][1]["text"] == "Transcribed on Hashira Ren"
    assert hass.states.get(_eid(hass, "binary_sensor", "critical_alert")).state == STATE_ON
    assert hass.states.get(_eid(hass, "sensor", "hashira-ren_awake")).state == "parks in 16m"
    reachable = _eid(hass, "binary_sensor", "core_reachable")
    assert hass.states.get(reachable).state == STATE_ON

    aioclient_mock.clear_requests()
    aioclient_mock.get(SNAPSHOT_URL, status=502)
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get(reachable).state == STATE_OFF
    assert hass.states.get(_eid(hass, "sensor", "needs_you")).state == STATE_UNAVAILABLE


async def test_services(hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry) -> None:
    """run_action reaches everything; the friendly ones fill in the details."""
    await setup_entry(hass, config_entry)
    response = await hass.services.async_call(
        DOMAIN, "run_action", {"action": "jobs.reap"}, blocking=True, return_response=True
    )
    assert response == {"ok": True}
    await hass.services.async_call(DOMAIN, "alert", {"alert_id": "abc", "verb": "snooze", "hours": 2}, blocking=True)
    assert _actions(hisho)[-1] == {"action": "alert.snooze", "target": "abc", "args": {"hours": 2.0}}
    await hass.services.async_call(
        DOMAIN, "maintenance", {"target": "ionos", "mode": "on", "reason": "patching", "duration": "1h"}, blocking=True
    )
    assert _actions(hisho)[-1] == {
        "action": "maintenance.on", "target": "ionos",
        "args": {"reason": "patching", "duration": "1h", "keep_vms": False, "park": False}, "confirm": True,
    }
    await hass.services.async_call(DOMAIN, "job", {"job_id": "job-1", "verb": "cancel"}, blocking=True)
    assert _actions(hisho)[-1] == {"action": "job.cancel", "target": "job-1", "args": {}, "confirm": True}
    await hass.services.async_call(DOMAIN, "create_job", {"kind": "transcribe", "worker": "souko"}, blocking=True)
    assert _actions(hisho)[-1]["args"] == {"kind": "transcribe", "worker": "souko", "meta": {}}


async def test_services_need_a_loaded_hisho(hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry) -> None:
    """Called with no Hisho set up: a clear error."""
    await setup_entry(hass, config_entry)
    await hass.config_entries.async_unload(config_entry.entry_id)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "run_action", {"action": "jobs.reap"}, blocking=True)


async def test_network_gear_only_on_request(
    hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """Switches and cameras stay out unless the option is on (HA's UniFi integration shows them)."""
    await setup_entry(hass, config_entry)
    devices = dr.async_get(hass)
    switch_id = (DOMAIN, f"{INSTANCE}_device_kidsroom-switch")
    assert devices.async_get_device_by_identifier(switch_id, config_entry.entry_id) is None

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"show_network": True})
    await hass.async_block_till_done()
    assert config_entry.options["show_network"] is True and config_entry.options["read_aloud"] is False
    assert devices.async_get_device_by_identifier(switch_id, config_entry.entry_id).name == "KidsRoom Switch"


async def test_attributes_cards_read(hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry) -> None:
    """The hisho-ha-cards dashboard reads lists and item actions from attributes, never from Hisho."""
    await setup_entry(hass, config_entry)
    jobs = hass.states.get(_eid(hass, "sensor", "jobs_active")).attributes["jobs"]
    assert [j["id"] for j in jobs] == ["job-1", "job-2"]
    projects = hass.states.get(_eid(hass, "sensor", "projects_active")).attributes["projects"]
    assert projects[0]["asks"] == ["Rotate the password"]
    vm = hass.states.get(_eid(hass, "sensor", "device_truenas_item_proxmox_PVE_521")).attributes
    assert (vm["addon"], vm["entry"], vm["item_id"]) == ("proxmox", "PVE", "521")
    assert vm["actions"] == [{"id": "shutdown", "label": "shut down", "danger": True}]
    souko = hass.states.get(_eid(hass, "sensor", "souko_state")).attributes
    assert souko["machine"] == "souko" and souko["items"][0]["id"] == "exporter"
    assert hass.states.get(_eid(hass, "sensor", "hashira-ren_state")).attributes["power"] == ["park", "wake"]
    addon = hass.states.get(_eid(hass, "sensor", "addon_web-factory_status")).attributes
    assert addon["addon"] == "web-factory" and addon["actions"][1]["danger"] is True
    assert addon["card"]["title"] == "Previews" and addon["card"]["rows"][0]["value"] == "0"
    assert hass.states.get(_eid(hass, "sensor", "addon_email_status")).attributes["card"] is None


async def test_only_admins_press_hisho_controls(
    hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry, hass_read_only_user, hass_admin_user
) -> None:
    """Jonathan, 2026-10-26: Hisho's controls are for admins. A family member's tap is refused; an admin's and an
    automation's (no user) go through."""
    from homeassistant.core import Context
    from homeassistant.exceptions import Unauthorized

    await setup_entry(hass, config_entry)
    wake = _eid(hass, "button", "hashira-ren_wake")
    user = Context(user_id=hass_read_only_user.id)
    for call in (
        ("button", "press", {"entity_id": wake}),
        ("switch", "turn_on", {"entity_id": _eid(hass, "switch", "souko_maintenance")}),
        ("todo", "update_item", {"entity_id": _eid(hass, "todo", "needs_you"), "item": "d2eb836753a0", "status": "completed"}),
        (DOMAIN, "run_action", {"action": "jobs.reap"}),
    ):
        with pytest.raises(Unauthorized):
            await hass.services.async_call(*call, blocking=True, context=user)
    assert _actions(hisho) == []

    await hass.services.async_call("button", "press", {"entity_id": wake}, blocking=True,
                                   context=Context(user_id=hass_admin_user.id))
    await hass.services.async_call(DOMAIN, "run_action", {"action": "jobs.reap"}, blocking=True)  # an automation
    assert [a["action"] for a in _actions(hisho)] == ["machine.wake", "jobs.reap"]


async def test_today_list_adds_and_ticks(hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry) -> None:
    """Today.md's tasks: add one, tick one; renaming stays in the note."""
    await setup_entry(hass, config_entry)
    entity_id = _eid(hass, "todo", "today")
    assert hass.states.get(entity_id).state == "1"
    items = (await hass.services.async_call(
        "todo", "get_items", {"entity_id": entity_id}, blocking=True, return_response=True))[entity_id]["items"]
    assert [i["summary"] for i in items] == ["Call the bank", "Renew the domain"]
    await hass.services.async_call("todo", "add_item", {"entity_id": entity_id, "item": "Pay rent"}, blocking=True)
    assert _actions(hisho)[-1] == {"action": "task.add", "target": "", "args": {"text": "Pay rent"}}
    await hass.services.async_call(
        "todo", "update_item", {"entity_id": entity_id, "item": "Call the bank", "status": "completed"}, blocking=True)
    assert _actions(hisho)[-1] == {"action": "task.done", "target": "", "args": {"text": "Call the bank"}}
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "todo", "update_item", {"entity_id": entity_id, "item": "Call the bank", "rename": "x"}, blocking=True)


async def test_today_tick_shows_before_the_refresh(hass: HomeAssistant, hisho: AiohttpClientMocker,
                                                   config_entry: MockConfigEntry) -> None:
    """A tick shows at once: Core's snapshot can take ~20 s to rebuild, and the card waits on the list's state."""
    await setup_entry(hass, config_entry)
    entity_id = _eid(hass, "todo", "today")
    seen: list[str] = []

    async def slow_refresh() -> None:  # what HA shows while Core is still rebuilding its snapshot
        seen.append(hass.states.get(entity_id).state)

    with patch.object(config_entry.runtime_data, "async_request_refresh", slow_refresh):
        await hass.services.async_call(
            "todo", "update_item", {"entity_id": entity_id, "item": "Call the bank", "status": "completed"},
            blocking=True)
        await hass.services.async_call("todo", "add_item", {"entity_id": entity_id, "item": "Pay rent"}, blocking=True)
    assert seen == ["0", "1"]
    items = (await hass.services.async_call(
        "todo", "get_items", {"entity_id": entity_id, "status": "needs_action"}, blocking=True,
        return_response=True))[entity_id]["items"]
    assert [i["summary"] for i in items] == ["Pay rent"]


async def test_needs_you_ack_shows_before_the_refresh(hass: HomeAssistant, hisho: AiohttpClientMocker,
                                                      config_entry: MockConfigEntry) -> None:
    """Acknowledging a needs-you item ticks it at once too."""
    await setup_entry(hass, config_entry)
    entity_id = _eid(hass, "todo", "needs_you")
    before = int(hass.states.get(entity_id).state)
    with patch.object(config_entry.runtime_data, "async_request_refresh", AsyncMock()):
        await hass.services.async_call(
            "todo", "update_item", {"entity_id": entity_id, "item": "d2eb836753a0", "status": "completed"},
            blocking=True)
    assert int(hass.states.get(entity_id).state) == before - 1


async def test_due_dates_calendar(hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry,
                                  freezer: FrozenDateTimeFactory) -> None:
    """Business due dates as all-day events; the next one is the calendar's state."""
    freezer.move_to("2026-10-25 12:00:00")
    await setup_entry(hass, config_entry)
    entity_id = _eid(hass, "calendar", "due_dates")
    state = hass.states.get(entity_id)
    assert state.attributes["message"] == "YepizTech: Annual report"
    assert state.attributes["start_time"].startswith("2026-11-15")
    events = (await hass.services.async_call(
        "calendar", "get_events",
        {"entity_id": entity_id, "start_date_time": "2026-10-01 00:00:00", "end_date_time": "2027-02-01 00:00:00"},
        blocking=True, return_response=True))[entity_id]["events"]
    assert [e["summary"] for e in events] == ["YepizTech: Annual report", "PatriotPoint: Quarterly taxes"]
    assert "Aim to start by 2026-11-01" in events[0]["description"]


async def test_my_calendar(hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry,
                           freezer: FrozenDateTimeFactory) -> None:
    """ONE calendar, the owner's: every company's events and Hisho's due dates, each led by its company's square."""
    freezer.move_to("2026-10-25 12:00:00")
    await setup_entry(hass, config_entry)
    entity_id = _eid(hass, "calendar", "my_calendar")
    state = hass.states.get(entity_id)
    assert state.attributes["friendly_name"].endswith("My calendar")
    assert state.attributes["message"] == "🟥 YepizTech: Client call" and state.attributes["location"] == "Zoom"
    assert state.attributes["companies"] == {"PatriotPoint": "#2f80ed", "YepizTech": "#e5484d", "Personal": "#8e4ec6"}
    assert state.attributes["problems"] == ["PatriotPoint: refused the login"]
    events = (await hass.services.async_call(
        "calendar", "get_events",
        {"entity_id": entity_id, "start_date_time": "2026-10-25 00:00:00", "end_date_time": "2026-11-05 00:00:00"},
        blocking=True, return_response=True))[entity_id]["events"]
    assert [(e["summary"], e["start"]) for e in events] == [
        ("🟥 YepizTech: Client call", "2026-10-26T10:00:00-07:00"), ("🟪 Personal: Dentist", "2026-10-27T15:00:00-07:00"),
        ("🟥 YepizTech: Conference", "2026-10-28"),
        ("🟦 PatriotPoint: SAM.gov check", "2026-10-29T09:00:00-07:00")]
    assert events[3]["description"] == "Company: PatriotPoint\nHisho due date"
    # each outside event names its real source: a Google event is never "From Zoho"
    assert events[0]["description"] == "Company: YepizTech\nFrom Zoho: jonathan (read only)"
    assert events[2]["description"] == "Company: YepizTech\nFrom Google Calendar (read only)"
    assert not [s for s in hass.states.async_all("calendar") if "yepiztech" in s.entity_id]   # no calendar per company


def test_outside_event_source_wording() -> None:
    """The source and calendar Core names, the source left out when the name says it; an older Core names neither."""
    from custom_components.hisho.calendar import _from

    assert _from({"source": "Google", "calendar": "Me (Google)"}) == "From Me (Google) (read only)"
    assert _from({"source": "Zoho", "calendar": "jonathan"}) == "From Zoho: jonathan (read only)"
    assert _from({"source": "iCloud"}) == "From iCloud (read only)"
    assert _from({"calendar": "Work"}) == "From Work (read only)"
    assert _from({}) == "From another calendar (read only)"   # never guesses Zoho


async def test_my_calendar_adds_changes_and_deletes_his_own_events_only(
        hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry, freezer: FrozenDateTimeFactory) -> None:
    """His own events go to Hisho's calendar action; an outside event or a due date is refused as read only."""
    freezer.move_to("2026-10-25 12:00:00")
    await setup_entry(hass, config_entry)
    entity_id = _eid(hass, "calendar", "my_calendar")
    await hass.services.async_call("calendar", "create_event", {
        "entity_id": entity_id, "summary": "patriotpoint: SAM.gov check", "start_date_time": "2026-11-09 09:00:00",
        "end_date_time": "2026-11-09 09:30:00", "location": "Home"}, blocking=True)
    add = _actions(hisho)[-1]
    assert add["action"] == "calendar.add" and add["args"]["company"] == "PatriotPoint"
    assert add["args"]["title"] == "SAM.gov check" and add["args"]["place"] == "Home" and not add["args"]["all_day"]
    await hass.services.async_call("calendar", "create_event", {
        "entity_id": entity_id, "summary": "Trip", "start_date": "2026-11-20", "end_date": "2026-11-22"}, blocking=True)
    trip = _actions(hisho)[-1]["args"]
    assert (trip["company"], trip["all_day"], trip["start"], trip["end"]) == ("Personal", True, "2026-11-20", "2026-11-22")
    ent = hass.data["calendar"].get_entity(entity_id)   # delete and update as HA's calendar dialog calls them
    await ent.async_delete_event("own:abc.ics")
    assert _actions(hisho)[-1] == {"action": "calendar.delete", "target": "abc.ics", "args": {"etag": '"7"'}}
    await ent.async_update_event("own:abc.ics", {"summary": "Dentist (moved)", "dtstart": datetime(2026, 10, 28, 15, tzinfo=UTC),
                                                 "dtend": datetime(2026, 10, 28, 16, tzinfo=UTC)})
    edit = _actions(hisho)[-1]
    assert edit["action"] == "calendar.edit" and edit["target"] == "abc.ics" and edit["args"]["etag"] == '"7"'
    with pytest.raises(ServiceValidationError):
        await ent.async_delete_event("call-1|2026-10-26T10:00:00-07:00")   # an outside (Zoho) event: read only


async def test_addon_updates_and_phone_alerts(hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry) -> None:
    """A store add-on with a newer version shows in HA's Updates; installing goes through Hisho's store."""
    await setup_entry(hass, config_entry)
    update = _eid(hass, "update", "addon_web-factory_update")
    state = hass.states.get(update)
    assert state.state == "on"
    assert (state.attributes["installed_version"], state.attributes["latest_version"]) == ("0.6.0", "0.7.0")
    await hass.services.async_call("update", "install", {"entity_id": update}, blocking=True)
    assert _actions(hisho)[-1] == {"action": "store.update", "target": "web-factory", "args": {"host": "kihon"}}
    assert hass.states.get(_eid(hass, "sensor", "addon_updates")).state == "1"

    phone = _eid(hass, "select", "phone_alerts")
    assert hass.states.get(phone).state == "all"
    await hass.services.async_call("select", "select_option", {"entity_id": phone, "option": "important"}, blocking=True)
    assert _actions(hisho)[-1] == {"action": "notify.channels", "target": "", "args": {"app": "important"}}
    settings = hass.states.get(_eid(hass, "sensor", "addon_web-factory_status")).attributes["settings"]
    assert settings["schema"]["builder"] == "list(claude|codex)"

    voice = _eid(hass, "select", "voice")
    state = hass.states.get(voice)
    assert state.state == "dia-warm" and state.attributes["options"] == ["default", "dia-warm", "emma"]
    await hass.services.async_call("select", "select_option", {"entity_id": voice, "option": "emma"}, blocking=True)
    assert _actions(hisho)[-1] == {"action": "voice.choose", "target": "emma", "args": {}}


async def test_hisho_answers_in_assist(
    hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry, hass_read_only_user
) -> None:
    """Assist's Hisho agent sends the words and who said them; Hisho's answer is spoken back."""
    from homeassistant.components import conversation
    from homeassistant.core import Context

    hisho.post(URL + "/api/ha/converse", json={"ok": True, "reply": "The kitchen lights are on.", "model": "haiku"})
    await setup_entry(hass, config_entry)
    agent = _eid(hass, "conversation", "assistant")
    result = await conversation.async_converse(
        hass, "turn on the kitchen lights", None, Context(user_id=hass_read_only_user.id), agent_id=agent
    )
    assert result.response.speech["plain"]["speech"] == "The kitchen lights are on."
    sent = next(c[2] for c in hisho.mock_calls if str(c[1]).endswith("/api/ha/converse"))
    assert sent["text"] == "turn on the kitchen lights"
    assert sent["user"]["is_admin"] is False and sent["conversation_id"] == result.conversation_id


async def test_assist_says_so_when_hisho_is_out_of_reach(
    hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    from homeassistant.components import conversation
    from homeassistant.core import Context

    hisho.post(URL + "/api/ha/converse", status=403, json={"detail": "needs the operate scope"})
    await setup_entry(hass, config_entry)
    result = await conversation.async_converse(hass, "what needs me?", None, Context(),
                                               agent_id=_eid(hass, "conversation", "assistant"))
    assert "needs the operate scope" in result.response.speech["plain"]["speech"]


async def test_scripts_can_ask_hisho(hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry) -> None:
    hisho.post(URL + "/api/ha/converse", json={"ok": True, "reply": "Nothing urgent.", "model": "haiku"})
    await setup_entry(hass, config_entry)
    response = await hass.services.async_call(DOMAIN, "ask", {"text": "what needs me?"}, blocking=True, return_response=True)
    assert response["reply"] == "Nothing urgent."
    sent = next(c[2] for c in hisho.mock_calls if str(c[1]).endswith("/api/ha/converse"))
    assert sent["via"] == "service"  # Hisho's conversation history marks it as an automation's


async def test_setup_parity_with_the_dashboard(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry,
    snapshot_data: dict[str, Any], hass_admin_user,
) -> None:
    """Check my Souko, the backup, Approvals, the vault and the trust window, as on Hisho's dashboard (Core
    surfaces.py); Move to Kihon on the add-on, disabled like the dashboard's confirm."""
    from homeassistant.core import Context

    snapshot_data["allowed"] += ["check.run", "trust.start", "trust.end", "companion.move", "after_check.run",
                                 "fleet_watch.run"]
    snapshot_data["fleet_watch"] = {"at": 1795468800.0, "summary": "25 machines; 2 attacked", "running": False,
                                    "act_on": ["openssh 10.0p1 on proxmox1: attacked in the wild, no fix yet"],
                                    "counts": {"total": 2509}, "newer": [], "updates": []}
    snapshot_data["after_check"] = {"at": 1795468800.0, "ok": False, "summary": "1 thing to look at, 1 for you",
                                    "running": False, "for_you": 1, "reasons": ["Kihon started"],
                                    "problems": [{"section": "Home Assistant", "text": "speaker1 went unavailable",
                                                  "who": "you"}]}
    snapshot_data["souko_check"] = {"at": "2026-11-01T03:00:00+00:00", "ok": False, "passed": 9, "failed": 1,
                                    "checks": [{"name": "Logins in your password vault", "ok": False,
                                                "detail": "1 login not in Vaultwarden yet", "fix": "Save to Vaultwarden"}]}
    snapshot_data["backup"] = {"at": "2026-11-01T02:00:00+00:00", "ok": True, "last_good": "2026-11-01T02:00:00+00:00"}
    snapshot_data["approvals"] = [{"id": "a1", "title": "Reply to Randy", "company": "YepizTech", "status": "waiting"}]
    snapshot_data["vault"] = [{"title": "Forgejo", "where": "infisical", "saved_in": [], "waiting": ["vaultwarden"]},
                              {"title": "Semaphore", "where": "infisical", "saved_in": ["Vaultwarden"], "waiting": []}]
    snapshot_data["trust"] = {"open": True, "until": "2026-11-01T03:30:00+00:00", "machines": ["souko"], "here": "souko",
                              "open_on": {"souko": {"until": "2026-11-01T03:30:00+00:00", "always": False,
                                                    "by": "Home Assistant user Jonathan",
                                                    "started": "2026-11-01T03:00:00+00:00"}},
                              "recent": [{"machine": "Souko", "by": "Home Assistant user Jonathan",
                                          "started": "2026-11-01T03:00:00+00:00", "ended": None, "ended_by": None,
                                          "open": True, "commands_total": 4}]}
    snapshot_data["companions"] = [{"addon": "email", "title": "Email", "on": "souko", "move_to": "kihon"}]
    snapshot_data["image_gate"] = {"image": "hisho-souko-omarchy-20261103f", "ok": False, "passed": 305, "failed": 4,
                                   "failed_checks": ["With a Kihon: Forgejo works"], "at": 1793721153.9}
    aioclient_mock.get(SNAPSHOT_URL, json=snapshot_data)
    aioclient_mock.post(ACTION_URL, json={"ok": True})
    await setup_entry(hass, config_entry)

    watch = hass.states.get(_eid(hass, "sensor", "fleet_watch"))
    assert watch.state == "act_on" and watch.attributes["act_on"][0].startswith("openssh")
    after = hass.states.get(_eid(hass, "sensor", "after_check"))
    assert after.state == "needs_a_look" and after.attributes["problems"][0]["text"] == "speaker1 went unavailable"
    check = hass.states.get(_eid(hass, "sensor", "souko_check"))
    assert check.state == "problems" and check.attributes["checks"][0]["fix"] == "Save to Vaultwarden"
    image = hass.states.get(_eid(hass, "sensor", "image_test"))
    assert image.state == "failed" and image.attributes["failed_checks"] == ["With a Kihon: Forgejo works"]
    assert hass.states.get(_eid(hass, "sensor", "backup_last_good")).state == "2026-11-01T02:00:00+00:00"
    assert hass.states.get(_eid(hass, "sensor", "approvals_waiting")).state == "1"
    assert hass.states.get(_eid(hass, "sensor", "logins_not_in_vault")).state == "1"
    trust = hass.states.get(_eid(hass, "binary_sensor", "trust_window"))
    assert trust.state == STATE_ON and trust.attributes["until"] == "2026-11-01T03:30:00+00:00"
    assert trust.attributes["opened_by"] == "souko: Home Assistant user Jonathan"     # who turned it on
    assert trust.attributes["recent"][0]["commands_total"] == 4 and "commands" not in trust.attributes["recent"][0]

    for key in ("check_souko", "trust_end", "run_after_check", "run_fleet_watch"):
        await hass.services.async_call("button", "press", {"entity_id": _eid(hass, "button", key)}, blocking=True)
    move = _eid(hass, "button", "addon_email_move_to_core")
    assert er.async_get(hass).async_get(move).disabled_by is not None
    await hass.services.async_call(DOMAIN, "trust_start", {"minutes": 15}, blocking=True,
                                   context=Context(user_id=hass_admin_user.id))
    with pytest.raises(Exception):
        await hass.services.async_call(DOMAIN, "trust_start", {"minutes": 120}, blocking=True)
    await _enable(hass, move, config_entry)
    assert hass.states.get(move).attributes["friendly_name"] == "Email Move to Kihon"
    await hass.services.async_call("button", "press", {"entity_id": move}, blocking=True)
    sent = [a for a in _actions(aioclient_mock) if a["action"] in ("check.run", "trust.end", "trust.start", "companion.move")]
    assert sent[0]["action"] == "check.run" and sent[1]["action"] == "trust.end"
    assert sent[2] == {"action": "trust.start", "target": "", "confirm": True,
                       "args": {"minutes": 15, "machines": [], "user": hass_admin_user.name}}
    assert sent[3] == {"action": "companion.move", "target": "email", "args": {}, "confirm": True}


async def test_the_game_cache_sensors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry, snapshot_data: dict[str, Any]
) -> None:
    """The LAN game cache: GB used and the share served from the cache in the last 24 h, the newest download as an
    attribute; both unavailable while Hisho can't read the cache."""
    data = json.loads(json.dumps(snapshot_data))
    data["game_cache"] = {"ok": True, "error": None, "address": "192.0.2.32", "used_gb": 3.65, "quota_gb": 2199.02,
                          "percent_from_cache_24h": 50, "gb_from_cache_24h": 1.48, "gb_from_internet_24h": 1.48,
                          "hits": 900, "misses": 900, "percent_from_cache": 50, "at": 1,
                          "last_download": {"pc": "gaming-pc-2", "start": 1, "end": 2, "gb_from_cache": 1.48,
                                            "gb_from_internet": 0.0, "percent_from_cache": 100, "depots": ["4704691"]}}
    aioclient_mock.get(SNAPSHOT_URL, json=data)
    await setup_entry(hass, config_entry)
    used = hass.states.get(_eid(hass, "sensor", "game_cache_used"))
    assert float(used.state) == 3.65 and used.attributes["last_download"]["pc"] == "gaming-pc-2"
    assert hass.states.get(_eid(hass, "sensor", "game_cache_share_24h")).state == "50"


async def test_the_game_cache_sensors_unavailable_when_unread(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry, snapshot_data: dict[str, Any]
) -> None:
    data = json.loads(json.dumps(snapshot_data))
    data["game_cache"] = {"ok": False, "error": "can't reach TrueNAS"}
    aioclient_mock.get(SNAPSHOT_URL, json=data)
    await setup_entry(hass, config_entry)
    assert hass.states.get(_eid(hass, "sensor", "game_cache_used")).state == STATE_UNAVAILABLE


async def test_read_aloud_speaks_on_the_chosen_speaker_only_when_turned_on(
    hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """hisho.read_aloud speaks on the options' speaker, one reply after another; off (the default) it refuses."""
    await setup_entry(hass, config_entry)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call("hisho", "read_aloud", {"message": "Hello."}, blocking=True)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"show_network": False, "read_aloud": True})
    assert result["errors"] == {"read_aloud_speaker": "speaker_needed"}  # on without a speaker: asked again
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"show_network": False, "read_aloud": True, "read_aloud_speaker": ["media_player.office"]})
    await hass.async_block_till_done()

    spoken: list[dict[str, Any]] = []

    async def speak_and_play(call: Any) -> None:
        spoken.append(dict(call.data))
        hass.states.async_set(call.data["media_player_entity_id"], "playing")

    hass.services.async_register("tts", "speak", speak_and_play)
    monkeypatch.setattr(services, "READ_ALOUD_POLL", 0.01)
    answer = await hass.services.async_call("hisho", "read_aloud", {"message": "The build passed."},
                                            blocking=True, return_response=True)
    assert answer["speaker"] == "media_player.office" and answer["voice"] == "tts.hisho_voice"
    await asyncio.sleep(0.05)
    assert spoken == [{"entity_id": "tts.hisho_voice", "media_player_entity_id": "media_player.office",
                       "message": "The build passed.", "cache": False}]
    await hass.services.async_call("hisho", "read_aloud", {"message": "Next reply."}, blocking=True)
    await hass.services.async_call("hisho", "read_aloud", {"message": "Hi.", "speaker": "media_player.kitchen"},
                                   blocking=True)
    await asyncio.sleep(0.05)
    # the kitchen plays at once; the office's next reply waits while the first is still playing
    assert [s["message"] for s in spoken] == ["The build passed.", "Hi."]
    hass.states.async_set("media_player.office", "idle")
    await asyncio.sleep(0.05)
    assert [s["message"] for s in spoken] == ["The build passed.", "Hi.", "Next reply."]
    hass.states.async_set("media_player.office", "idle")
    await hass.services.async_call("hisho", "read_aloud", {"repeat": True}, blocking=True)
    await asyncio.sleep(0.05)
    assert spoken[-1]["message"] == "Next reply."   # repeat plays the office's last reply again
    await hass.services.async_call("hisho", "read_aloud", {"repeat": True, "speaker": "media_player.den"},
                                   blocking=True)
    await asyncio.sleep(0.05)
    assert spoken[-1] == {**spoken[-1], "media_player_entity_id": "media_player.den", "message": "Hi."}  # the last reply anywhere
    hass.states.async_set("media_player.den", "idle")

    # await_start answers once that message starts playing
    hass.states.async_set("media_player.office", "idle")
    await hass.services.async_call("hisho", "read_aloud", {"message": "Before."}, blocking=True)
    await hass.services.async_call("hisho", "read_aloud", {"message": "Hello.", "id": "s1"}, blocking=True)
    started = hass.async_create_task(hass.services.async_call(
        "hisho", "read_aloud", {"await_start": "s1"}, blocking=True, return_response=True))
    for _ in range(20):                                               # until "Before." is the one playing
        if spoken[-1]["message"] == "Before.":
            break
        hass.states.async_set("media_player.office", "idle")
        await asyncio.sleep(0.03)
    assert spoken[-1]["message"] == "Before." and not started.done()  # Hello. hasn't started yet
    hass.states.async_set("media_player.office", "idle")
    await asyncio.sleep(0.1)
    assert started.done() and spoken[-1]["message"] == "Hello."
    hass.states.async_set("media_player.office", "idle")
    count = len(spoken)
    again = await hass.services.async_call("hisho", "read_aloud", {"message": "Hello.", "id": "s1"},
                                           blocking=True, return_response=True)
    await asyncio.sleep(0.05)
    assert again["duplicate"] and len(spoken) == count               # a retried id is never said twice
    hass.states.async_set("media_player.office", "idle")
    await asyncio.sleep(0.05)
    # wait answers once spoken; stop drops what waits and silences the speaker
    stopped: list[str] = []

    async def media_stop(call: Any) -> None:
        for each in call.data["entity_id"]:
            stopped.append(each)
            hass.states.async_set(each, "idle")

    hass.services.async_register("media_player", "media_stop", media_stop)
    hass.states.async_set("media_player.office", "idle")
    waited = hass.async_create_task(hass.services.async_call(
        "hisho", "read_aloud", {"message": "One.", "wait": True}, blocking=True, return_response=True))
    await asyncio.sleep(0.05)
    assert spoken[-1]["message"] == "One." and not waited.done()   # still playing
    await hass.services.async_call("hisho", "read_aloud", {"message": "Two."}, blocking=True)
    await hass.services.async_call("hisho", "read_aloud", {"stop": True}, blocking=True)
    await asyncio.sleep(0.05)
    assert waited.done() and "media_player.office" in stopped    # every speaker read aloud used is silenced
    assert spoken[-1]["message"] == "One."                          # "Two." was dropped


async def test_read_aloud_follows_the_owner_from_room_to_room(
    hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Follow me: each message plays on the room speakers where the follow sensor says the owner is."""
    from homeassistant.helpers import area_registry as ar
    await setup_entry(hass, config_entry)
    monkeypatch.setattr(services, "READ_ALOUD_POLL", 0.01)
    monkeypatch.setattr(services, "READ_ALOUD_START", 0.02)   # a speaker that never says playing: next one soon
    kitchen = ar.async_get(hass).async_create("Kitchen")
    entities = er.async_get(hass)
    entities.async_get_or_create("media_player", "test", "kitchen-mini", suggested_object_id="kitchen_mini")
    entities.async_update_entity("media_player.kitchen_mini", area_id=kitchen.id)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    await hass.config_entries.options.async_configure(result["flow_id"], {
        "show_network": False, "read_aloud": True, "read_aloud_speaker": ["media_player.office"],
        "read_aloud_follow": "sensor.phone_area", "read_aloud_room_speakers": ["media_player.kitchen_mini"]})
    await hass.async_block_till_done()
    spoken: list[str] = []

    async def speak(call: Any) -> None:
        target = call.data["media_player_entity_id"]
        spoken.append(target if isinstance(target, str) else ",".join(target))

    hass.services.async_register("tts", "speak", speak)
    hass.states.async_set("sensor.phone_area", "Kitchen")
    await hass.services.async_call("hisho", "read_aloud", {"message": "In the kitchen."}, blocking=True)
    hass.states.async_set("sensor.phone_area", "Garage")   # no room speaker there: stays in the last room
    await hass.services.async_call("hisho", "read_aloud", {"message": "Out in the garage."}, blocking=True)
    await asyncio.sleep(0.05)
    assert spoken == ["media_player.kitchen_mini", "media_player.kitchen_mini"]

    # a new room counts once the sensor has said it for a while (Bluetooth rooms flicker)
    den = ar.async_get(hass).async_create("Den")
    entities.async_get_or_create("media_player", "test", "den-mini", suggested_object_id="den_mini")
    entities.async_update_entity("media_player.den_mini", area_id=den.id)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    await hass.config_entries.options.async_configure(result["flow_id"], {
        "show_network": False, "read_aloud": True, "read_aloud_speaker": ["media_player.office"],
        "read_aloud_follow": "sensor.phone_area",
        "read_aloud_room_speakers": ["media_player.kitchen_mini", "media_player.den_mini"]})
    await hass.async_block_till_done()
    hass.states.async_set("media_player.kitchen_mini", "idle")
    hass.states.async_set("sensor.phone_area", "Den")
    await hass.services.async_call("hisho", "read_aloud", {"message": "Just walked past."}, blocking=True)
    await asyncio.sleep(0.05)
    assert spoken[-1] == "media_player.kitchen_mini"
    monkeypatch.setattr(services, "READ_ALOUD_SETTLE", 0.0)    # ... and now it has held long enough
    await hass.services.async_call("hisho", "read_aloud", {"message": "In the den.", "more": True}, blocking=True)
    await asyncio.sleep(0.05)
    assert spoken[-1] == "media_player.den_mini"
    hass.states.async_set("sensor.phone_area", "Kitchen")      # mid-reply: the reply stays where it started
    await hass.services.async_call("hisho", "read_aloud", {"message": "Still the same reply."}, blocking=True)
    hass.states.async_set("media_player.den_mini", "idle")
    await asyncio.sleep(0.1)
    assert spoken[-1] == "media_player.den_mini"

    # two room speakers in the same room: both play it, together
    entities.async_get_or_create("media_player", "test", "kitchen-dante", suggested_object_id="kitchen_dante")
    entities.async_update_entity("media_player.kitchen_dante", area_id=kitchen.id)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    await hass.config_entries.options.async_configure(result["flow_id"], {
        "show_network": False, "read_aloud": True, "read_aloud_speaker": ["media_player.office"],
        "read_aloud_follow": "sensor.phone_area",
        "read_aloud_room_speakers": ["media_player.kitchen_mini", "media_player.kitchen_dante"]})
    await hass.async_block_till_done()
    hass.states.async_set("sensor.phone_area", "Kitchen")
    hass.states.async_set("media_player.den_mini", "idle")
    heard: list[str] = []
    hass.bus.async_listen(services.READ_ALOUD_EVENT, lambda event: heard.append(event.data["speaker"]))
    hass.states.async_set("media_player.kitchen_dante", "playing")
    await hass.services.async_call("hisho", "read_aloud", {"message": "Both of you."}, blocking=True)
    await asyncio.sleep(0.05)
    assert spoken[-1] == "media_player.kitchen_mini,media_player.kitchen_dante"
    assert heard == ["media_player.kitchen_mini", "media_player.kitchen_dante"]   # each speaker's screen


async def test_read_aloud_plays_on_several_chosen_speakers_together(
    hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Several read aloud speakers (no follow me): each reply plays on all of them at once."""
    await setup_entry(hass, config_entry)
    monkeypatch.setattr(services, "READ_ALOUD_POLL", 0.01)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    await hass.config_entries.options.async_configure(result["flow_id"], {
        "show_network": False, "read_aloud": True,
        "read_aloud_speaker": ["media_player.office_satellite", "media_player.office_dante"]})
    await hass.async_block_till_done()
    spoken: list[Any] = []

    async def speak(call: Any) -> None:
        spoken.append(call.data["media_player_entity_id"])
        hass.states.async_set("media_player.office_dante", "playing")

    hass.services.async_register("tts", "speak", speak)
    answer = await hass.services.async_call("hisho", "read_aloud", {"message": "Both."}, blocking=True,
                                            return_response=True)
    await asyncio.sleep(0.05)
    assert spoken == [["media_player.office_satellite", "media_player.office_dante"]]
    assert answer["speaker"] == "media_player.office_satellite,media_player.office_dante"
    hass.states.async_set("media_player.office_dante", "idle")


async def test_read_aloud_follow_me_can_be_turned_off_again(
    hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry
) -> None:
    """Clearing the follow sensor in the options turns follow me off (it isn't put back as a default)."""
    await setup_entry(hass, config_entry)
    base = {"show_network": False, "read_aloud": True, "read_aloud_speaker": ["media_player.office"]}
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    await hass.config_entries.options.async_configure(result["flow_id"], {**base, "read_aloud_follow": "sensor.phone_area"})
    await hass.async_block_till_done()
    assert config_entry.options["read_aloud_follow"] == "sensor.phone_area"
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    await hass.config_entries.options.async_configure(result["flow_id"], base)
    await hass.async_block_till_done()
    assert "read_aloud_follow" not in config_entry.options


async def test_read_aloud_times_each_message_by_its_measured_speech(
    hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Speech made ahead is played with play_media and lasts its measured length, whatever the speaker reports;
    speech already made behind the playing message is joined on to the next clip, so it plays without a gap."""
    await setup_entry(hass, config_entry)
    monkeypatch.setattr(services, "READ_ALOUD_TAIL", 0.0)
    monkeypatch.setattr(services, "READ_ALOUD_LEAD", 0.0)
    monkeypatch.setattr(services, "READ_ALOUD_HOLD", 0.0)
    made: list[str] = []
    gates: dict[str, asyncio.Event] = {}

    async def prepare(hass_: HomeAssistant, voice: str, message: str) -> services._Speech:
        made.append(message)
        if message in gates:
            await gates[message].wait()
        return services._Speech(b"\0\0" * int(24000 * 0.15), 24000, 2, 1)   # 0.15 s

    monkeypatch.setattr(services, "_prepare", prepare)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"show_network": False, "read_aloud": True, "read_aloud_speaker": ["media_player.office"]})
    await hass.async_block_till_done()
    played: list[float] = []   # seconds of speech in each clip

    async def play_media(call: Any) -> None:
        token = call.data["media_content_id"].rsplit("/", 1)[1].removesuffix(".wav")
        with wave.open(io.BytesIO(hass.data[services.READ_ALOUD_CLIPS][token])) as wav:
            played.append(round(wav.getnframes() / wav.getframerate(), 2))
        hass.states.async_set("media_player.office", "idle")   # what the Satellite1 says mid-sentence

    hass.services.async_register("media_player", "play_media", play_media)
    gates["One."], gates["Two."] = asyncio.Event(), asyncio.Event()
    for text in ("One.", "Two.", "Three."):
        await hass.services.async_call("hisho", "read_aloud", {"message": text, "id": text}, blocking=True)
    await asyncio.sleep(0.05)
    assert made == ["One."] and played == []   # made one at a time, in order: Two. waits for One.
    gates["One."].set()
    await asyncio.sleep(0.02)
    assert played == [0.15]        # One. plays alone: Two.'s speech isn't made yet
    gates["Two."].set()
    await asyncio.sleep(0.03)
    assert made == ["One.", "Two.", "Three."]   # the others made while One. plays
    await asyncio.sleep(0.15)
    assert played == [0.15, 0.3]   # Two. and Three. joined into one clip
    started = hass.async_create_task(hass.services.async_call(
        "hisho", "read_aloud", {"await_start": "Three."}, blocking=True, return_response=True))
    await asyncio.sleep(0.05)
    assert not started.done()      # Three. starts when Two.'s speech is over, inside the clip
    await asyncio.sleep(0.15)
    assert started.done()

    # a short start waits a little for the speech being made behind it, and plays it in the same clip
    monkeypatch.setattr(services, "READ_ALOUD_HOLD", 1.0)
    await asyncio.sleep(0.1)
    gates["Four."], gates["Five."] = asyncio.Event(), asyncio.Event()
    for text in ("Four.", "Five."):
        await hass.services.async_call("hisho", "read_aloud", {"message": text}, blocking=True)
    gates["Four."].set()
    await asyncio.sleep(0.05)
    assert played == [0.15, 0.3]   # Four. holds for Five.
    gates["Five."].set()
    await asyncio.sleep(0.05)
    assert played == [0.15, 0.3, 0.3]

    # more: the rest of the reply is still on its way, so its start waits for it instead of playing alone
    monkeypatch.setattr(services, "READ_ALOUD_POLL", 0.01)
    await asyncio.sleep(0.4)
    await hass.services.async_call("hisho", "read_aloud", {"message": "Six.", "more": True}, blocking=True)
    await asyncio.sleep(0.05)
    assert played == [0.15, 0.3, 0.3]   # Six. waits: more is coming
    await hass.services.async_call("hisho", "read_aloud", {"message": "Seven."}, blocking=True)
    await asyncio.sleep(0.05)
    assert played == [0.15, 0.3, 0.3, 0.3]


async def test_read_aloud_waits_for_a_slow_speaker_to_finish_the_clip(
    hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A speaker that starts late is still playing when the clip's length is over: the next clip waits until it
    says it has finished (it cut off the last words), and a speaker that never stops saying playing is waited for
    READ_ALOUD_DRAIN at most."""
    await setup_entry(hass, config_entry)
    for name in ("READ_ALOUD_TAIL", "READ_ALOUD_LEAD", "READ_ALOUD_HOLD"):
        monkeypatch.setattr(services, name, 0.0)
    monkeypatch.setattr(services, "READ_ALOUD_POLL", 0.01)
    monkeypatch.setattr(services, "READ_ALOUD_DRAIN", 0.5)

    async def prepare(hass_: HomeAssistant, voice: str, message: str) -> services._Speech:
        return services._Speech(b"\0\0" * int(24000 * 0.1), 24000, 2, 1)   # 0.1 s

    monkeypatch.setattr(services, "_prepare", prepare)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"show_network": False, "read_aloud": True,
                            "read_aloud_speaker": ["media_player.office", "media_player.pi"]})
    await hass.async_block_till_done()
    played: list[float] = []

    async def play_media(call: Any) -> None:
        played.append(asyncio.get_running_loop().time())
        for each in call.data["entity_id"]:
            hass.states.async_set(each, "playing")

    hass.services.async_register("media_player", "play_media", play_media)
    await hass.services.async_call("hisho", "read_aloud", {"message": "One."}, blocking=True)
    await asyncio.sleep(0.05)
    await hass.services.async_call("hisho", "read_aloud", {"message": "Two."}, blocking=True)
    await asyncio.sleep(0.15)
    hass.states.async_set("media_player.office", "idle")   # the satellite is done; the Pi is still talking
    await asyncio.sleep(0.1)
    assert len(played) == 1
    hass.states.async_set("media_player.pi", "idle")
    await asyncio.sleep(0.05)
    assert len(played) == 2           # Two. starts once both are done
    await hass.services.async_call("hisho", "read_aloud", {"message": "Three."}, blocking=True)
    await asyncio.sleep(0.3)
    assert len(played) == 2           # both say playing, past the clip's length
    await asyncio.sleep(0.5)
    assert len(played) == 3           # a stuck "playing" holds the next clip half a second at most


async def test_read_aloud_tells_speaker_screens_what_is_sounding(
    hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each message fires hisho_read_aloud as it starts sounding (inside a joined clip too), with its length, what
    follows and the thread it came from, so a speaker's screen can show it."""
    await setup_entry(hass, config_entry)
    for name in ("READ_ALOUD_TAIL", "READ_ALOUD_LEAD", "READ_ALOUD_HOLD"):
        monkeypatch.setattr(services, name, 0.0)

    async def prepare(hass_: HomeAssistant, voice: str, message: str) -> services._Speech:
        return services._Speech(b"\0\0" * int(24000 * 0.1), 24000, 2, 1)   # 0.1 s

    monkeypatch.setattr(services, "_prepare", prepare)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"show_network": False, "read_aloud": True, "read_aloud_speaker": ["media_player.office"]})
    await hass.async_block_till_done()
    hass.services.async_register("media_player", "play_media", lambda call: None)
    seen: list[dict[str, Any]] = []
    hass.bus.async_listen(services.READ_ALOUD_EVENT, lambda event: seen.append(dict(event.data)))
    for text in ("One.", "Two."):
        await hass.services.async_call("hisho", "read_aloud",
                                       {"message": text, "thread": "Build speakers", "color": "#a78bfa"}, blocking=True)
    await asyncio.sleep(0.4)
    await hass.async_block_till_done()
    assert [e["text"] for e in seen] == ["One.", "Two."]
    assert seen[0] == {**seen[0], "speaker": "media_player.office", "seconds": 0.1, "thread": "Build speakers",
                       "color": "#a78bfa"}


async def test_read_aloud_clips_are_served_to_the_speaker(hass: HomeAssistant, hass_client_no_auth: Any) -> None:
    """The speaker fetches a joined clip from Home Assistant without logging in; an unknown name is not found."""
    assert await async_setup_component(hass, "http", {})
    hass.http.register_view(services.ReadAloudClipView)
    url = services._clip(hass, [services._Speech(b"\1\0" * 2400, 24000, 2, 1)] * 2)
    client = await hass_client_no_auth()
    answer = await client.get(url)
    assert answer.status == 200 and answer.content_type == "audio/wav"
    with wave.open(io.BytesIO(await answer.read())) as wav:
        assert wav.getnframes() == 4800 and wav.getframerate() == 24000
    assert (await client.get(f"{services.READ_ALOUD_CLIP_URL}/nothing.wav")).status == 404


async def test_read_aloud_goes_to_the_phone_while_the_owner_is_away(
    hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The free way: the Home Assistant app speaks replies on the owner's phone while it is away, the speakers
    while it is home; a reply sent sentence by sentence is one notification."""
    await setup_entry(hass, config_entry)
    monkeypatch.setattr(services, "READ_ALOUD_POLL", 0.01)
    monkeypatch.setattr(services, "READ_ALOUD_START", 0.02)
    app = MockConfigEntry(domain="mobile_app", data={"device_name": "Jonas Phone"})
    app.add_to_hass(hass)
    phone = dr.async_get(hass).async_get_or_create(config_entry_id=app.entry_id, identifiers={("mobile_app", "p1")},
                                                   name="Jonas Phone")
    er.async_get(hass).async_get_or_create("device_tracker", "mobile_app", "p1-tracker", device_id=phone.id,
                                           suggested_object_id="jonas_phone", config_entry=app)
    notes: list[dict] = []

    async def notify(call: Any) -> None:
        notes.append(dict(call.data))

    hass.services.async_register("notify", "mobile_app_jonas_phone", notify)
    played: list[str] = []
    hass.services.async_register("tts", "speak", lambda call: played.append(call.data["message"]))
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    await hass.config_entries.options.async_configure(result["flow_id"], {
        "show_network": False, "read_aloud": True, "read_aloud_speaker": ["media_player.office"],
        "read_aloud_phone": phone.id, "read_aloud_phone_when": "away"})
    await hass.async_block_till_done()

    hass.states.async_set("device_tracker.jonas_phone", "home")
    await hass.services.async_call("hisho", "read_aloud", {"message": "At home."}, blocking=True)
    await asyncio.sleep(0.05)
    assert notes == []

    hass.states.async_set("device_tracker.jonas_phone", "not_home")
    await hass.services.async_call("hisho", "read_aloud", {"message": "Out.", "more": True}, blocking=True)
    assert notes == []   # waits for the rest of the reply
    answer = await hass.services.async_call("hisho", "read_aloud", {"message": "Still out.", "id": "x"},
                                            blocking=True, return_response=True)
    assert answer == {"phone": "mobile_app_jonas_phone", "spoken": True}
    assert notes == [{"message": "TTS", "data": {"tts_text": "Out. Still out.", "media_stream": "music_stream"}}]
    assert await hass.services.async_call("hisho", "read_aloud", {"await_start": "x"}, blocking=True,
                                          return_response=True) == {"phone": "mobile_app_jonas_phone", "started": True}
    await hass.services.async_call("hisho", "read_aloud", {"repeat": True}, blocking=True)
    await hass.services.async_call("hisho", "read_aloud", {"stop": True}, blocking=True)
    assert [n["message"] for n in notes] == ["TTS", "TTS", "command_stop_tts"]
    assert notes[1]["data"]["tts_text"] == "Out. Still out."

    # the reader sends each sentence twice under one id (queued ahead, then a wait), in either order
    notes.clear()
    for data in ({"message": "One.", "id": "a", "more": True}, {"message": "One.", "id": "a", "wait": True},
                 {"message": "Two.", "id": "b", "more": True}, {"message": "Three.", "id": "c", "wait": True},
                 {"message": "Three.", "id": "c"}, {"message": "Two.", "id": "b", "wait": True}):
        await hass.services.async_call("hisho", "read_aloud", data, blocking=True)
    assert notes == [{"message": "TTS", "data": {"tts_text": "One. Two. Three.", "media_stream": "music_stream"}}]


async def test_an_add_on_whose_boxes_are_off_on_purpose_is_asleep_not_a_problem(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry,
    snapshot_data: dict[str, Any],
) -> None:
    """Hisho put Proxmox1 to sleep: the add-on says asleep, with what and since when; alerts carry their box."""
    email = next(a for a in snapshot_data["addons"] if a["name"] == "email")
    email.update(problems=[], state="asleep",
                 resting=[{"entry": "Proxmox1", "kind": "asleep", "since": "2026-12-11T21:50:01+00:00", "text": "asleep"}])
    snapshot_data["alerts"].append({"id": "x1", "severity": "warn", "title": "Proxmox: Proxmox server Pve does not answer",
                                    "source": "addons", "machine": "addon:proxmox", "entry": "Pve"})
    aioclient_mock.get(SNAPSHOT_URL, json=snapshot_data)
    await setup_entry(hass, config_entry)
    st = hass.states.get(_eid(hass, "sensor", "addon_email_status"))
    assert st.state == "asleep" and st.attributes["resting"][0]["entry"] == "Proxmox1"
    [alert] = [a for s in hass.states.async_all("sensor") for a in s.attributes.get("alerts") or []
               if isinstance(a, dict) and a.get("id") == "x1"]
    assert alert["entry"] == "Pve" and alert["machine"] == "addon:proxmox"


async def test_auto_fix_switch(hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry) -> None:
    """Hisho auto-fix: off while paused; on resumes, off pauses (the dashboard's Needs you line, same setting)."""
    await setup_entry(hass, config_entry)
    auto = _eid(hass, "switch", "auto_fix")
    assert hass.states.get(auto).state == STATE_OFF
    assert hass.states.get(auto).attributes["by"] == "dashboard"
    await hass.services.async_call("switch", "turn_on", {"entity_id": auto}, blocking=True)
    assert _actions(hisho)[-1] == {"action": "auto_fix.resume", "target": "", "args": {}}
    await hass.services.async_call("switch", "turn_off", {"entity_id": auto}, blocking=True)
    assert _actions(hisho)[-1] == {"action": "auto_fix.pause", "target": "", "args": {}}


async def test_feature_switches(hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry) -> None:
    """A built-in feature on and off; one that waits for another shows off with the reason; auto-fix keeps its own switch."""
    await setup_entry(hass, config_entry)
    cal, phone = _eid(hass, "switch", "feature_calendar"), _eid(hass, "switch", "feature_phone-assistant")
    assert hass.states.get(cal).state == STATE_ON and hass.states.get(cal).name.endswith("Feature: Calendar")
    assert hass.states.get(phone).state == STATE_OFF and hass.states.get(phone).attributes["waits_for"] == "Ask Hisho"
    assert not er.async_get(hass).async_get_entity_id("switch", DOMAIN, f"{INSTANCE}_feature_auto-fix")
    assert not er.async_get(hass).async_get_entity_id("switch", DOMAIN, f"{INSTANCE}_feature_pangolin")
    await hass.services.async_call("switch", "turn_off", {"entity_id": cal}, blocking=True)
    assert _actions(hisho)[-1] == {"action": "switch.off", "target": "calendar", "args": {}, "confirm": True}
    await hass.services.async_call("switch", "turn_on", {"entity_id": cal}, blocking=True)
    assert _actions(hisho)[-1] == {"action": "switch.on", "target": "calendar", "args": {}}
    await hass.services.async_call("button", "press", {"entity_id": _eid(hass, "button", "switches_restore")}, blocking=True)
    assert _actions(hisho)[-1]["action"] == "switches.restore"


async def test_thread_limit_select(hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry) -> None:
    """Hisho threads: shows the setting and changes it in Hisho (the dashboard's Machines page, same setting)."""
    await setup_entry(hass, config_entry)
    eid = _eid(hass, "select", "thread_limit")
    assert hass.states.get(eid).state == "strict"
    await hass.services.async_call("select", "select_option", {"entity_id": eid, "option": "admin"}, blocking=True)
    assert _actions(hisho)[-1] == {"action": "threads.limit", "target": "admin", "args": {}}


async def test_start_on_windows_is_a_plain_button(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry, snapshot_data: dict[str, Any]
) -> None:
    """A machine whose Windows boot entry Hisho knows gets Start on Windows: enabled, pressed without a confirm (it
    only ever starts or restarts into Windows)."""
    data = json.loads(json.dumps(snapshot_data))
    data["controls"]["hashira-ren"]["power"] = ["wake", "windows"]
    data["allowed"] = [*data.get("allowed", []), "machine.windows"]
    aioclient_mock.get(SNAPSHOT_URL, json=data)
    aioclient_mock.post(ACTION_URL, json={"ok": True})
    await setup_entry(hass, config_entry)
    windows = _eid(hass, "button", "hashira-ren_windows")
    assert er.async_get(hass).async_get(windows).disabled_by is None
    await hass.services.async_call("button", "press", {"entity_id": windows}, blocking=True)
    assert _actions(aioclient_mock)[-1] == {"action": "machine.windows", "target": "hashira-ren", "args": {}}


@pytest.mark.parametrize(("running", "state"), [("Windows", "unknown"), ("Linux", "unavailable"), (None, "unavailable")])
async def test_restart_to_linux_only_while_windows_runs(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, config_entry: MockConfigEntry,
    snapshot_data: dict[str, Any], running: str | None, state: str
) -> None:
    """A PC with two systems: the button is enabled, usable only while Windows runs, and sends the confirm Hisho
    wants (the card asks first); State says what runs."""
    data = json.loads(json.dumps(snapshot_data))
    data["controls"]["hashira-ren"]["power"] = ["wake", "windows", "linux"]
    data["allowed"] = [*data.get("allowed", []), "machine.windows", "machine.linux"]
    next(m for m in data["machines"] if m["id"] == "hashira-ren").update(running=running, online=True, state="up")
    aioclient_mock.get(SNAPSHOT_URL, json=data)
    aioclient_mock.post(ACTION_URL, json={"ok": True})
    await setup_entry(hass, config_entry)
    linux = _eid(hass, "button", "hashira-ren_linux")
    assert er.async_get(hass).async_get(linux).disabled_by is None
    assert hass.states.get(linux).state == state
    assert hass.states.get(_eid(hass, "sensor", "hashira-ren_state")).attributes["running"] == running
    if running == "Windows":
        await hass.services.async_call("button", "press", {"entity_id": linux}, blocking=True)
        assert _actions(aioclient_mock)[-1] == {"action": "machine.linux", "target": "hashira-ren", "args": {},
                                                "confirm": True}
