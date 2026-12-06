"""Configuration and options flows for CLIProxyAPI Image Generation."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit
from yarl import URL

import probatio as vol

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntry, ConfigFlowResult
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_BASE_URL,
    CONF_MODEL,
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    DOMAIN,
)
from .coordinator import CLIProxyAPIConfigEntry
from .providers import (
    CONF_PROVIDER,
    CONF_SAVED_MODELS,
    CONF_BACKGROUND,
    BACKGROUND_CHOICES,
    active_background,
    CHATGPT,
    PROVIDER_LABELS,
    active_provider,
    active_model,
    async_list_models,
    async_fetch_catalog,
    filter_models,
)


def _normalize_base_url(value: str) -> str | None:
    """Accept a server URL, not a URL containing credentials or query data."""
    url = value.strip().rstrip("/")
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            return None
        _ = parsed.port
        return str(URL(url)).rstrip("/")
    except (ValueError, UnicodeError):
        return None


async def _async_connection_models(
    hass: HomeAssistant, base_url: str, api_key: str, provider: str
) -> tuple[list[str], str | None]:
    """Return selectable models or the form error for this connection."""
    try:
        rows = await async_fetch_catalog(hass, base_url, api_key)
    except ConfigEntryAuthFailed:
        return [], "invalid_auth"
    except HomeAssistantError:
        return [], "cannot_connect"
    models = filter_models(rows, provider)
    return models, None if models else "model_unavailable"


async def _async_check_connection(
    hass: HomeAssistant,
    base_url: str,
    api_key: str,
    provider: str = CHATGPT,
    model: str = DEFAULT_MODEL,
) -> str | None:
    """Check authentication and the selected image route without generation."""
    models, error = await _async_connection_models(hass, base_url, api_key, provider)
    if error:
        return error
    return None if model in models else "model_unavailable"


def _model_options(entry: ConfigEntry, provider: str, model: str) -> dict[str, Any]:
    """Apply a model selection while preserving other settings and saved routes."""
    options = dict(entry.options)
    options.pop("google_api_key", None)
    saved = dict(options.get(CONF_SAVED_MODELS, {}))
    saved[active_provider(entry)] = active_model(entry)
    saved[provider] = model
    options.update(
        {CONF_PROVIDER: provider, CONF_MODEL: model, CONF_SAVED_MODELS: saved}
    )
    return options


def _reauth_settings(entry: ConfigEntry) -> dict[str, str]:
    """Return the saved connection and route that reauth would update."""
    return {
        CONF_BASE_URL: entry.data[CONF_BASE_URL],
        CONF_API_KEY: entry.data[CONF_API_KEY],
        CONF_PROVIDER: active_provider(entry),
        CONF_MODEL: active_model(entry),
    }


class CLIProxyAPIConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Configure a CLIProxyAPI image provider."""

    VERSION = 1

    _reauth_api_key: str
    _validated_settings: dict[str, str]
    _reauth_models: list[str]

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> CLIProxyAPIOptionsFlow:
        """Expose model selection without rebuilding the config entry."""
        return CLIProxyAPIOptionsFlow()

    def _finish_connection_update(
        self,
        entry: CLIProxyAPIConfigEntry,
        api_key: str,
        *,
        base_url: str | None = None,
        options: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Apply the validated settings and schedule one reload."""
        data = {**entry.data, CONF_API_KEY: api_key}
        if base_url is not None:
            data[CONF_BASE_URL] = base_url
        # The update listener is registered before entry setup completes.
        runtime = entry.runtime_data if entry.update_listeners else None
        if runtime is not None:
            # Even a same-key reauth that changes only the model needs a reload.
            runtime.reload_on_update = True
        changed = False
        try:
            changed = self.hass.config_entries.async_update_entry(
                entry,
                data=data,
                options=entry.options if options is None else options,
                unique_id=base_url or entry.unique_id,
            )
        finally:
            if runtime is not None and not changed:
                runtime.reload_on_update = False
        if runtime is None or not changed:
            # Failed setup has no listener; unchanged settings do not notify one.
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_abort(
            reason="reauth_successful" if base_url is None else "reconfigure_successful",
            translation_domain="homeassistant",
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure a new provider."""
        errors: dict[str, str] = {}
        if user_input is not None:
            base_url = _normalize_base_url(user_input[CONF_BASE_URL])
            api_key = user_input[CONF_API_KEY]

            if not base_url:
                errors["base"] = "invalid_url"
            else:
                self._async_abort_entries_match({CONF_BASE_URL: base_url})
                error = await _async_check_connection(self.hass, base_url, api_key)
                if error:
                    errors["base"] = error
                else:
                    # Preserve the ID strategy of existing installations.
                    await self.async_set_unique_id(base_url)
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title="CLIProxyAPI Images",
                        data={
                            CONF_BASE_URL: base_url,
                            CONF_API_KEY: api_key,
                        },
                        options={CONF_PROVIDER: CHATGPT, CONF_MODEL: DEFAULT_MODEL},
                    )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_BASE_URL,
                    default=(user_input or {}).get(CONF_BASE_URL, DEFAULT_BASE_URL),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.URL)),
                vol.Required(CONF_API_KEY): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the server URL or key without creating a second entry."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            base_url = _normalize_base_url(user_input[CONF_BASE_URL])
            new_key = user_input.get(CONF_API_KEY)
            if not base_url:
                errors["base"] = "invalid_url"
            elif (
                base_url != _normalize_base_url(entry.data[CONF_BASE_URL])
                and not new_key
            ):
                errors["base"] = "key_required_for_new_url"
            else:
                self._async_abort_entries_match({CONF_BASE_URL: base_url})
                api_key = new_key or entry.data[CONF_API_KEY]
                error = await _async_check_connection(
                    self.hass,
                    base_url,
                    api_key,
                    active_provider(entry),
                    active_model(entry),
                )
                if error:
                    errors["base"] = error
                else:
                    await self.async_set_unique_id(base_url)
                    return self._finish_connection_update(
                        entry, api_key, base_url=base_url
                    )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_BASE_URL,
                    default=(user_input or {}).get(
                        CONF_BASE_URL, entry.data[CONF_BASE_URL]
                    ),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.URL)),
                vol.Optional(CONF_API_KEY): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
            }
        )
        return self.async_show_form(
            step_id="reconfigure", data_schema=schema, errors=errors
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        """Start the native reauthentication flow."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Validate the replacement key against the existing provider's catalog."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            api_key = user_input[CONF_API_KEY]
            settings = _reauth_settings(entry)
            unique_id = entry.unique_id
            models, error = await _async_connection_models(
                self.hass, settings[CONF_BASE_URL], api_key, settings[CONF_PROVIDER]
            )
            if error:
                errors["base"] = error
            else:
                await self.async_set_unique_id(unique_id)
                self._validated_settings = settings
                self._reauth_api_key = api_key
                self._reauth_models = models
                return await self.async_step_reauth_model()
        return self._reauth_confirm_form(errors)

    def _reauth_confirm_form(self, errors: dict[str, str]) -> ConfigFlowResult:
        """Request an API key for the current connection."""
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_API_KEY): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    )
                }
            ),
            errors=errors,
        )

    async def async_step_reauth_model(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Finish reauth with the validated route or ask for its replacement."""
        entry = self._get_reauth_entry()
        if self._validated_settings != _reauth_settings(entry):
            del self._validated_settings, self._reauth_api_key, self._reauth_models
            return self._reauth_confirm_form({"base": "reauth_settings_changed"})
        self._abort_if_unique_id_mismatch()
        if self._validated_settings[CONF_MODEL] in self._reauth_models:
            return self._finish_connection_update(entry, self._reauth_api_key)
        provider = self._validated_settings[CONF_PROVIDER]
        if user_input is not None:
            return self._finish_connection_update(
                entry,
                self._reauth_api_key,
                options=_model_options(entry, provider, user_input[CONF_MODEL]),
            )
        return self.async_show_form(
            step_id="reauth_model",
            description_placeholders={"provider": PROVIDER_LABELS[provider]},
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_MODEL): SelectSelector(
                        SelectSelectorConfig(options=self._reauth_models)
                    )
                }
            ),
        )


class CLIProxyAPIOptionsFlow(config_entries.OptionsFlow):
    """Select and remember image routes without reloading the AI Task entity."""

    _provider: str
    _models: list[str]

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "select_provider",
                "refresh_models",
                "test_connection",
                "background",
            ],
        )

    async def async_step_select_provider(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._provider = user_input[CONF_PROVIDER]
            return await self.async_step_model()
        return self.async_show_form(
            step_id="select_provider",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_PROVIDER, default=active_provider(self.config_entry)
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=key, label=label)
                                for key, label in PROVIDER_LABELS.items()
                            ]
                        )
                    )
                }
            ),
        )

    async def async_step_refresh_models(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        self._provider = active_provider(self.config_entry)
        return await self.async_step_model()

    async def async_step_model(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        provider = self._provider
        entry = self.config_entry
        if user_input is not None:
            model = user_input[CONF_MODEL]
            if model not in self._models:
                return self.async_abort(reason="invalid_model")
            return self.async_create_entry(
                title="", data=_model_options(entry, provider, model)
            )

        try:
            self._models = await async_list_models(self.hass, entry, provider)
        except ConfigEntryAuthFailed:
            self.config_entry.async_start_reauth(self.hass)
            return self.async_abort(reason="invalid_auth")
        except HomeAssistantError:
            return self.async_abort(reason="cannot_connect")
        if not self._models:
            return self.async_abort(reason="no_image_models")
        saved = entry.options.get(CONF_SAVED_MODELS, {})
        current = (
            active_model(entry)
            if provider == active_provider(entry)
            else saved.get(provider, DEFAULT_MODEL if provider == CHATGPT else None)
        )
        field = (
            vol.Required(CONF_MODEL, default=current)
            if current in self._models
            else vol.Required(CONF_MODEL)
        )
        return self.async_show_form(
            step_id="model",
            description_placeholders={
                "provider": PROVIDER_LABELS[provider],
                "count": str(len(self._models)),
            },
            data_schema=vol.Schema(
                {field: SelectSelector(SelectSelectorConfig(options=self._models))}
            ),
        )

    async def async_step_test_connection(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        try:
            models = await async_list_models(
                self.hass, self.config_entry, active_provider(self.config_entry)
            )
        except ConfigEntryAuthFailed:
            self.config_entry.async_start_reauth(self.hass)
            return self.async_abort(reason="invalid_auth")
        except HomeAssistantError:
            return self.async_abort(reason="cannot_connect")
        return self.async_abort(
            reason="connection_test_complete",
            description_placeholders={
                "provider": PROVIDER_LABELS[active_provider(self.config_entry)],
                "count": str(len(models)),
                "selected": "Available"
                if active_model(self.config_entry) in models
                else "Not listed",
            },
        )

    async def async_step_background(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            value = user_input[CONF_BACKGROUND]
            if value not in BACKGROUND_CHOICES:
                return self.async_abort(reason="invalid_background")
            options = dict(self.config_entry.options)
            options.pop("google_api_key", None)
            options[CONF_BACKGROUND] = value
            return self.async_create_entry(title="", data=options)
        return self.async_show_form(
            step_id="background",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_BACKGROUND, default=active_background(self.config_entry)
                    ): SelectSelector(
                        SelectSelectorConfig(options=list(BACKGROUND_CHOICES))
                    )
                }
            ),
        )
