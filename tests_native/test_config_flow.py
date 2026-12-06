"""Exercise native configuration, setup failures, and reauthentication."""

from copy import deepcopy
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import InvalidData
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry
from custom_components.ai_task_cli_proxy import config_flow, providers

DOMAIN = "ai_task_cli_proxy"
URL = "http://proxy.invalid"
CATALOG = [{"id": "gpt-image-2.6-flare", "owned_by": "openai"}]


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    fetch = AsyncMock(return_value=CATALOG)

    monkeypatch.setattr(config_flow, "async_fetch_catalog", fetch)
    monkeypatch.setattr(providers, "async_fetch_catalog", fetch)
    return fetch


def entry(hass, url=URL):
    item = MockConfigEntry(
        domain=DOMAIN,
        title="CLIProxyAPI Images",
        unique_id=url,
        data={"base_url": url, "api_key": "synthetic", "model": "legacy"},
    )
    item.add_to_hass(hass)
    return item


async def test_user_create_and_duplicate(hass, enable_custom_integrations):
    assert await async_setup_component(hass, "homeassistant", {})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"base_url": URL + "/", "api_key": "synthetic"}
    )
    assert result["type"] == "create_entry"
    item = result["result"]
    assert item.data == {"base_url": URL, "api_key": "synthetic"}
    assert item.options == {"provider": "chatgpt", "model": "gpt-image-2.6-flare"}
    await hass.async_block_till_done()
    assert item.state is ConfigEntryState.LOADED
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"base_url": URL + "/", "api_key": "synthetic"}
    )
    assert result["reason"] == "already_configured"
    assert await hass.config_entries.async_unload(item.entry_id)


@pytest.mark.parametrize(
    ("url", "failure", "expected"),
    [
        ("file:///bad", None, "invalid_url"),
        (URL, ConfigEntryAuthFailed("synthetic"), "invalid_auth"),
        (URL, HomeAssistantError("synthetic"), "cannot_connect"),
        (URL, [], "model_unavailable"),
    ],
)
async def test_user_errors(hass, enable_custom_integrations, url, failure, expected):
    assert await async_setup_component(hass, "homeassistant", {})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    fetch = AsyncMock(
        side_effect=failure if isinstance(failure, Exception) else None,
        return_value=failure,
    )
    with patch.object(config_flow, "async_fetch_catalog", fetch):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"base_url": url, "api_key": "synthetic"}
        )
    assert result["errors"]["base"] == expected
    assert not hass.config_entries.async_entries(DOMAIN)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"base_url": URL, "api_key": "synthetic"}
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert result["result"].state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(result["result"].entry_id)


async def test_reconfigure_duplicate_and_new_url(
    hass, enable_custom_integrations, no_network, caplog
):
    caplog.set_level("WARNING")
    assert await async_setup_component(hass, "homeassistant", {})
    a = entry(hass)
    b = entry(hass, "http://other.invalid")
    assert await hass.config_entries.async_setup(a.entry_id)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": a.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"base_url": b.data["base_url"], "api_key": "synthetic"}
    )
    assert result["reason"] == "already_configured"
    assert a.data["base_url"] == URL
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": a.entry_id}
    )
    fid = result["flow_id"]
    result = await hass.config_entries.flow.async_configure(
        fid, {"base_url": "http://new.invalid"}
    )
    assert result["errors"]["base"] == "key_required_for_new_url"
    with patch.object(
        config_flow,
        "async_fetch_catalog",
        AsyncMock(side_effect=HomeAssistantError("synthetic")),
    ):
        result = await hass.config_entries.flow.async_configure(
            fid, {"base_url": "http://new.invalid", "api_key": "new-synthetic"}
        )
    assert result["errors"]["base"] == "cannot_connect"
    assert a.data["base_url"] == URL
    old_runtime = a.runtime_data
    no_network.reset_mock()
    with patch.object(
        providers, "async_fetch_catalog", return_value=CATALOG
    ) as runtime_fetch:
        result = await hass.config_entries.flow.async_configure(
            fid, {"base_url": "http://new.invalid", "api_key": "new-synthetic"}
        )
        await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert result["translation_domain"] == "homeassistant"
    assert a.unique_id == a.data["base_url"] == "http://new.invalid"
    assert a.data["api_key"] == "new-synthetic"
    assert a.state is ConfigEntryState.LOADED
    assert a.runtime_data is not old_runtime
    no_network.assert_awaited_once_with(hass, "http://new.invalid", "new-synthetic")
    runtime_fetch.assert_awaited_once_with(hass, "http://new.invalid", "new-synthetic")
    assert "update listener" not in caplog.text.lower()
    assert await hass.config_entries.async_unload(a.entry_id)


async def test_registered_update_listener_owns_reload_during_setup(
    hass, enable_custom_integrations
):
    """A registered listener owns reload even before setup is marked loaded."""
    from custom_components.ai_task_cli_proxy import _async_entry_updated
    from custom_components.ai_task_cli_proxy.coordinator import CLIProxyAPICoordinator

    assert await async_setup_component(hass, "homeassistant", {})
    item = MockConfigEntry(
        domain=DOMAIN,
        unique_id=URL,
        data={"base_url": URL, "api_key": "synthetic"},
        state=ConfigEntryState.SETUP_IN_PROGRESS,
    )
    item.add_to_hass(hass)
    runtime = CLIProxyAPICoordinator(hass, item)
    item.runtime_data = runtime
    unlisten = item.add_update_listener(_async_entry_updated)
    try:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "reconfigure", "entry_id": item.entry_id}
        )
        with (
            patch.object(
                runtime, "async_request_refresh", new_callable=AsyncMock
            ) as refresh,
            patch.object(hass.config_entries, "async_schedule_reload") as reload,
        ):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {"base_url": URL, "api_key": "new-synthetic"}
            )
            await hass.async_block_till_done()
        assert result["reason"] == "reconfigure_successful"
        assert result["translation_domain"] == "homeassistant"
        reload.assert_called_once_with(item.entry_id)
        refresh.assert_not_awaited()
    finally:
        unlisten()


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (ConfigEntryAuthFailed("synthetic"), ConfigEntryState.SETUP_ERROR),
        (HomeAssistantError("synthetic"), ConfigEntryState.SETUP_RETRY),
        ([], ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_setup_failure(hass, enable_custom_integrations, failure, expected):
    assert await async_setup_component(hass, "homeassistant", {})
    a = entry(hass)
    with patch.object(
        providers,
        "async_fetch_catalog",
        AsyncMock(
            side_effect=failure if isinstance(failure, Exception) else None,
            return_value=failure,
        ),
    ):
        assert not await hass.config_entries.async_setup(a.entry_id)
        await hass.async_block_till_done()
    assert a.state is expected
    if expected is ConfigEntryState.SETUP_ERROR:
        assert any(
            flow["context"]["source"] == "reauth"
            for flow in hass.config_entries.flow.async_progress()
        )
    else:
        assert await hass.config_entries.async_reload(a.entry_id)
        await hass.async_block_till_done()
        assert a.state is ConfigEntryState.LOADED
        assert await hass.config_entries.async_unload(a.entry_id)


@pytest.mark.parametrize(
    ("key", "replacement"),
    [("new-synthetic", None), ("synthetic", None), ("synthetic", "gpt-image-2")],
    ids=["changed-key", "unchanged", "same-key-new-model"],
)
async def test_reauth_keeps_identity(
    hass, enable_custom_integrations, no_network, caplog, key, replacement
):
    caplog.set_level("WARNING")
    assert await async_setup_component(hass, "homeassistant", {})
    a = entry(hass)
    assert await hass.config_entries.async_setup(a.entry_id)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reauth", "entry_id": a.entry_id}, data=a.data
    )
    assert result["step_id"] == "reauth_confirm"
    fid = result["flow_id"]
    with patch.object(
        config_flow,
        "async_fetch_catalog",
        AsyncMock(side_effect=ConfigEntryAuthFailed("synthetic")),
    ):
        result = await hass.config_entries.flow.async_configure(
            fid, {"api_key": "bad-synthetic"}
        )
    assert result["errors"]["base"] == "invalid_auth"
    old_runtime = a.runtime_data
    no_network.reset_mock()
    if replacement:
        no_network.return_value = [{"id": replacement, "owned_by": "openai"}]
    with patch.object(
        providers, "async_fetch_catalog", return_value=no_network.return_value
    ) as runtime_fetch:
        result = await hass.config_entries.flow.async_configure(fid, {"api_key": key})
        if replacement:
            assert result["step_id"] == "reauth_model"
            result = await hass.config_entries.flow.async_configure(
                fid, {"model": replacement}
            )
        await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert result["translation_domain"] == "homeassistant"
    assert a.data["api_key"] == key
    assert a.unique_id == URL
    if replacement:
        assert a.options == {
            "provider": "chatgpt",
            "model": replacement,
            "saved_models": {"chatgpt": replacement},
        }
    else:
        assert a.options == {}
    assert a.state is ConfigEntryState.LOADED
    assert a.runtime_data is not old_runtime
    no_network.assert_awaited_once_with(hass, URL, key)
    runtime_fetch.assert_awaited_once_with(hass, URL, key)
    assert "update listener" not in caplog.text.lower()
    assert await hass.config_entries.async_unload(a.entry_id)


async def test_reauth_with_missing_model(hass, enable_custom_integrations, no_network):
    assert await async_setup_component(hass, "homeassistant", {})
    a = entry(hass)
    data = dict(a.data)
    options = {
        "provider": "antigravity",
        "model": "antigravity/gemini-3.1-flash-image",
        "background": "opaque",
        "saved_models": {"chatgpt": "gpt-image-2"},
    }
    hass.config_entries.async_update_entry(a, options=deepcopy(options))
    no_network.side_effect = ConfigEntryAuthFailed("synthetic")
    assert not await hass.config_entries.async_setup(a.entry_id)
    await hass.async_block_till_done()
    flows = hass.config_entries.flow
    (pending,) = flows.async_progress_by_handler(DOMAIN)
    fid = pending["flow_id"]
    key = {"api_key": "new-synthetic"}
    no_network.side_effect = None
    result = await flows.async_configure(fid, key)
    assert result["errors"] == {"base": "model_unavailable"}

    choices = [
        "antigravity/gemini-2.5-flash-image",
        "antigravity/gemini-3-pro-image-preview",
    ]
    no_network.reset_mock()
    no_network.return_value = CATALOG + [
        {"id": model, "owned_by": "antigravity"} for model in choices
    ]
    result = await flows.async_configure(fid, key)
    assert result["step_id"] == "reauth_model"
    assert result["data_schema"].schema["model"].config["options"] == choices
    assert (a.data, a.options) == (data, options)
    for invalid in ({}, {"model": CATALOG[0]["id"]}):
        with pytest.raises(InvalidData):
            await flows.async_configure(fid, invalid)
    flows.async_abort(fid)
    assert (a.data, a.options) == (data, options)
    no_network.assert_awaited_once_with(hass, URL, "new-synthetic")

    restarted = await a.start_reauth_flow(hass)
    fid = restarted["flow_id"]
    await flows.async_configure(fid, key)
    options["background"] = "auto"
    hass.config_entries.async_update_entry(a, options=deepcopy(options))
    result = await flows.async_configure(fid, {"model": choices[1]})
    assert result["reason"] == "reauth_successful"
    assert result["translation_domain"] == "homeassistant"
    await hass.async_block_till_done()
    assert hass.config_entries.async_entries(DOMAIN) == [a]
    assert a.unique_id == URL
    assert a.data == data | key
    assert a.options == options | {
        "model": choices[1],
        "saved_models": {"chatgpt": "gpt-image-2", "antigravity": choices[1]},
    }
    assert a.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(a.entry_id)


@pytest.mark.parametrize(
    ("route", "connection"),
    [
        (("chatgpt", "gpt-image-1"), {}),
        (("antigravity", "antigravity/gemini-3.1-flash-image"), {}),
        (None, {"api_key": "later-synthetic"}),
        (None, {"base_url": "http://moved.invalid"}),
    ],
    ids=["same-provider-model", "provider", "stored-key", "server-url"],
)
async def test_pending_reauth_rechecks_settings(
    hass, enable_custom_integrations, no_network, route, connection
):
    assert await async_setup_component(hass, "homeassistant", {})
    item = entry(hass)
    flows = hass.config_entries.flow
    start = await item.start_reauth_flow(hass)
    fid = start["flow_id"]
    no_network.return_value = [
        {"id": "gpt-image-1", "owned_by": "openai"},
        {"id": "gpt-image-2", "owned_by": "openai"},
        {"id": "antigravity/gemini-3.1-flash-image", "owned_by": "antigravity"},
    ]
    form = await flows.async_configure(fid, {"api_key": "pending-synthetic"})
    assert form["step_id"] == "reauth_model"

    if route is not None:
        provider, model = route
        picker = hass.config_entries.options
        edit = await picker.async_init(item.entry_id)
        oid = edit["flow_id"]
        await picker.async_configure(oid, {"next_step_id": "select_provider"})
        await picker.async_configure(oid, {"provider": provider})
        saved = await picker.async_configure(oid, {"model": model})
        assert saved["type"] == "create_entry"
    else:
        # A completed HA reload already closes reauth; exercise the data update itself.
        data = item.data | connection
        hass.config_entries.async_update_entry(
            item, data=data, unique_id=data["base_url"]
        )

    data = dict(item.data)
    options = deepcopy(dict(item.options))
    url = data["base_url"]
    no_network.reset_mock()
    form = await flows.async_configure(fid, {"model": "gpt-image-2"})
    assert form["step_id"] == "reauth_confirm"
    assert form["errors"] == {"base": "reauth_settings_changed"}
    assert (item.data, item.options, item.unique_id) == (data, options, url)
    no_network.assert_not_awaited()

    no_network.return_value += CATALOG
    fresh = {"api_key": "fresh-synthetic"}
    result = await flows.async_configure(fid, fresh)
    assert result["reason"] == "reauth_successful"
    assert result["translation_domain"] == "homeassistant"
    assert no_network.await_args_list[0].args == (hass, url, fresh["api_key"])
    await hass.async_block_till_done()
    assert hass.config_entries.async_entries(DOMAIN) == [item]
    assert item.data == data | fresh
    assert item.options == options
    assert item.unique_id == url
    assert item.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(item.entry_id)
