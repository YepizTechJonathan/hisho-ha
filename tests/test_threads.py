"""The Hisho chat and its threads on Home Assistant's Hisho dashboard: admins only, passed through to Hisho."""

from __future__ import annotations

from typing import Any

import pytest

from homeassistant.core import HomeAssistant

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from .conftest import SNAPSHOT_URL, URL, setup_entry

THREADS = URL + "/api/ha/threads"
CHAT = "abcde12345"


@pytest.fixture
def hisho(aioclient_mock: AiohttpClientMocker, snapshot_data: dict[str, Any]) -> AiohttpClientMocker:
    aioclient_mock.get(SNAPSHOT_URL, json=snapshot_data)
    aioclient_mock.get(THREADS, json={"threads": [{"id": CHAT, "kind": "main", "status": "waiting"}]})
    aioclient_mock.get(f"{THREADS}/{CHAT}", json={"id": CHAT, "status": "waiting", "events": [{"n": 1, "type": "you"}]})
    aioclient_mock.post(f"{THREADS}/{CHAT}/messages", json={"id": CHAT, "status": "working"})
    aioclient_mock.post(f"{THREADS}/{CHAT}/done", json={"id": CHAT, "done": True})
    aioclient_mock.post(THREADS, json={"id": "fffff00000", "kind": "main", "status": "working"})
    return aioclient_mock


async def test_admins_talk_to_the_hisho_chat(
    hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry, hass_ws_client
) -> None:
    await setup_entry(hass, config_entry)
    ws = await hass_ws_client(hass)
    await ws.send_json_auto_id({"type": "hisho/threads/list", "kind": "main"})
    reply = await ws.receive_json()
    assert reply["success"] and reply["result"]["threads"][0]["id"] == CHAT
    listed = next(c for c in hisho.mock_calls if c[0] == "GET" and str(c[1]).startswith(THREADS))
    assert listed[1].query["kind"] == "main"

    await ws.send_json_auto_id({"type": "hisho/threads/get", "thread_id": CHAT, "after": 0})
    assert (await ws.receive_json())["result"]["events"][0]["type"] == "you"

    await ws.send_json_auto_id({"type": "hisho/threads/send", "thread_id": CHAT, "text": "what's on my list?"})
    assert (await ws.receive_json())["result"]["status"] == "working"
    sent = next(c for c in hisho.mock_calls if c[0] == "POST" and str(c[1]).endswith("/messages"))
    assert sent[2] == {"text": "what's on my list?"}

    await ws.send_json_auto_id({"type": "hisho/threads/send", "text": "a new chat"})   # no thread: a new chat
    assert (await ws.receive_json())["result"]["id"] == "fffff00000"

    await ws.send_json_auto_id({"type": "hisho/threads/done", "thread_id": CHAT})
    assert (await ws.receive_json())["result"]["done"] is True


async def test_everyone_else_is_refused(
    hass: HomeAssistant, hisho: AiohttpClientMocker, config_entry: MockConfigEntry, hass_ws_client,
    hass_read_only_access_token: str,
) -> None:
    await setup_entry(hass, config_entry)
    ws = await hass_ws_client(hass, hass_read_only_access_token)
    for msg in ({"type": "hisho/threads/list"}, {"type": "hisho/threads/get", "thread_id": CHAT},
                {"type": "hisho/threads/send", "thread_id": CHAT, "text": "x"},
                {"type": "hisho/threads/done", "thread_id": CHAT}):
        await ws.send_json_auto_id(msg)
        reply = await ws.receive_json()
        assert not reply["success"] and reply["error"]["code"] == "unauthorized"
    assert not any(str(c[1]).startswith(THREADS) for c in hisho.mock_calls)
