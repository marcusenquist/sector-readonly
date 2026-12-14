import logging
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest
from homeassistant.components.diagnostics.util import async_redact_data
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from custom_components.sector.client import (
    APIResponse,
    ApiError,
    AsyncTokenProvider,
    LoginError,
    SectorAlarmAPI,
)
from custom_components.sector.const import RUNTIME_DATA
from custom_components.sector.coordinator import DeviceRegistry
from custom_components.sector.diagnostics import (
    TO_REDACT,
    async_get_config_entry_diagnostics,
)
from custom_components.sector.entity import SectorAlarmBaseEntity
from custom_components.sector.endpoints import API_URL


class _FailingRequest:
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def __aenter__(self):
        raise self.error

    async def __aexit__(self, *_args):
        return False


async def test_authentication_errors_do_not_log_or_return_credentials(
    caplog: pytest.LogCaptureFixture,
) -> None:
    password = "unit-test-password-sentinel"
    token = "unit-test-bearer-token-sentinel"
    response_error = aiohttp.ClientResponseError(
        request_info=Mock(),
        history=(),
        status=500,
        message=f"server echoed {password} {token}",
    )
    session = Mock()
    session.post = Mock(return_value=_FailingRequest(response_error))
    provider = AsyncTokenProvider(session, "fixture@example.test", password)

    with caplog.at_level(logging.DEBUG), pytest.raises(ApiError) as caught:
        await provider.get_token()

    assert password not in str(caught.value)
    assert token not in str(caught.value)
    assert password not in caplog.text
    assert token not in caplog.text


async def test_invalid_credentials_do_not_appear_in_auth_errors_or_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    password = "unit-test-invalid-password-sentinel"
    token = "unit-test-invalid-bearer-token-sentinel"
    response_error = aiohttp.ClientResponseError(
        request_info=Mock(),
        history=(),
        status=401,
        message=f"server echoed {password} {token}",
    )
    session = Mock()
    session.post = Mock(return_value=_FailingRequest(response_error))
    provider = AsyncTokenProvider(session, "fixture@example.test", password)

    with caplog.at_level(logging.DEBUG), pytest.raises(LoginError) as caught:
        await provider.get_token()

    assert password not in str(caught.value)
    assert token not in str(caught.value)
    assert password not in caplog.text
    assert token not in caplog.text


async def test_api_network_errors_do_not_log_tokens_or_response_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    password = "unit-test-password-sentinel"
    token = "unit-test-bearer-token-sentinel"
    session = Mock()
    session.get = Mock(
        return_value=_FailingRequest(
            aiohttp.ClientError(f"transport echoed {password} {token}")
        )
    )
    provider = Mock()
    provider.get_token = AsyncMock(return_value=token)
    provider.invalidate_token = Mock()
    api = SectorAlarmAPI(session, "PANEL_ID_SENTINEL", provider)

    with caplog.at_level(logging.DEBUG), pytest.raises(ApiError) as caught:
        await api._get(f"{API_URL}/api/account/GetPanelList")

    assert password not in str(caught.value)
    assert token not in str(caught.value)
    assert "PANEL_ID_SENTINEL" not in str(caught.value)
    assert password not in caplog.text
    assert token not in caplog.text
    assert "PANEL_ID_SENTINEL" not in caplog.text


def test_api_response_repr_never_includes_response_body() -> None:
    password = "unit-test-password-sentinel"
    token = "unit-test-bearer-token-sentinel"
    response = APIResponse(
        500,
        {"Password": password, "AuthorizationToken": token},
        True,
    )

    assert password not in str(response)
    assert token not in str(response)
    assert password not in repr(response)
    assert token not in repr(response)


async def test_diagnostics_redact_credentials_tokens_and_identifiers(
    hass, caplog: pytest.LogCaptureFixture
) -> None:
    sensitive_values = {
        "Email": "fixture@example.test",
        "email": "fixture-lower@example.test",
        "Password": "unit-test-password-sentinel",
        "password": "unit-test-password-lower-sentinel",
        "Authorization": "Bearer unit-test-bearer-token-sentinel",
        "AuthorizationToken": "unit-test-token-sentinel",
        "Cookie": "unit-test-cookie-sentinel",
        "PanelId": "unit-test-panel-id-sentinel",
        "panel_id": "unit-test-panel-id-lower-sentinel",
        "serial_no": "unit-test-device-id-sentinel",
        "UserId": "fixture-user-id-sentinel",
        "changed_by": "Fixture User",
        "changed_by_channel": "Fixture Channel",
    }
    registry = DeviceRegistry()
    registry.register_device(
        {
            "serial_no": "unit-test-panel-id-sentinel",
            "name": "Fixture Device",
            "model": "Fixture Model",
            "entities": {
                "Alarm panel": {
                    "name": "Fixture Device",
                    "model": "Fixture Model",
                    "coordinator_name": "fixture-coordinator",
                    "sensors": {"alarm_status": 1},
                    **sensitive_values,
                }
            },
        }
    )
    coordinator = Mock()
    coordinator.data = {"device_registry": registry}
    sector_api = Mock()
    sector_api.get_user_agent.return_value = "fixture-agent"
    sector_api.get_request_metrics.return_value = {}
    entry = Mock()
    entry.runtime_data = {
        RUNTIME_DATA.SECTOR_ALARM_API: sector_api,
        RUNTIME_DATA.DEVICE_COORDINATORS: [coordinator],
    }

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    rendered = repr(diagnostics)

    assert all(value not in rendered for value in sensitive_values.values())
    assert "fixture@example.test" not in caplog.text


def test_redaction_set_covers_common_secret_key_spellings() -> None:
    sensitive_data = {
        key: f"secret-value-for-{key}"
        for key in (
            "Password",
            "password",
            "AuthorizationToken",
            "access_token",
            "Cookie",
            "cookie",
            "PanelId",
            "panel_id",
            "SerialNo",
            "serial_no",
        )
    }

    redacted = async_redact_data(sensitive_data, TO_REDACT)

    assert all(value not in repr(redacted) for value in sensitive_data.values())


def test_base_entity_does_not_expose_device_identifier_as_a_state_attribute() -> None:
    entity = SectorAlarmBaseEntity(
        Mock(spec=DataUpdateCoordinator),
        "unit-test-panel-id-sentinel",
        "Fixture device",
        "Fixture model",
        "Fixture model",
    )

    assert entity.extra_state_attributes == {}
    assert "serial_number" not in entity.device_info
