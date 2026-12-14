"""Client module for interacting with Sector Alarm API."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from builtins import ExceptionGroup
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any, ClassVar, TypeVar
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import aiohttp
from aiohttp import ClientResponseError, ClientSession
from homeassistant.exceptions import HomeAssistantError

from .endpoints import (
    API_URL,
    AuthEndpointType,
    DataEndpoint,
    DataEndpointType,
    fetch_auth_endpoint,
    fetch_data_endpoints,
    is_read_only_get_url,
    is_read_only_post_url,
)

_LOGGER = logging.getLogger(__name__)


class AuthenticationError(HomeAssistantError):
    """Exception raised for authentication errors."""


class LoginError(HomeAssistantError):
    """Raised when login fails."""


class ApiError(HomeAssistantError):
    """Raised when the API returns an unexpected result."""


class RequestMetrics:
    """Track requests made during the last hour."""

    def __init__(self) -> None:
        self._request_times: deque[float] = deque()
        self._request_times_by_endpoint: defaultdict[str, deque[float]] = defaultdict(
            deque
        )

    def record(self, endpoint: str | None = None) -> None:
        """Record one HTTP request."""
        now = time.monotonic()
        self._request_times.append(now)
        if endpoint is not None:
            self._request_times_by_endpoint[endpoint].append(now)

    def get(self) -> dict[str, Any]:
        """Return requests per minute and per hour for each endpoint."""
        now = time.monotonic()
        self._remove_expired(now)
        minute_cutoff = now - 60
        requests_per_minute_by_endpoint = {
            endpoint: sum(timestamp > minute_cutoff for timestamp in request_times)
            for endpoint, request_times in self._request_times_by_endpoint.items()
        }
        return {
            "requests_per_minute_total": sum(
                timestamp > minute_cutoff for timestamp in self._request_times
            ),
            "requests_per_minute_by_endpoint": {
                endpoint: count
                for endpoint, count in requests_per_minute_by_endpoint.items()
                if count
            },
            "requests_per_hour_total": len(self._request_times),
            "requests_per_hour_by_endpoint": {
                endpoint: len(request_times)
                for endpoint, request_times in self._request_times_by_endpoint.items()
                if request_times
            },
        }

    def _remove_expired(self, now: float) -> None:
        cutoff = now - 3600
        while self._request_times and self._request_times[0] <= cutoff:
            self._request_times.popleft()

        for request_times in self._request_times_by_endpoint.values():
            while request_times and request_times[0] <= cutoff:
                request_times.popleft()


class APIResponse:
    def __init__(self, response_code: int, response_data: Any, response_is_json: bool):
        self.response_code = response_code
        self.response_data = response_data
        self.response_json: bool = response_is_json

    def __str__(self) -> str:
        return (
            f"APIResponse("
            f"response_code={self.response_code}, "
            f"response_json={self.response_json}"
            f")"
        )

    def __repr__(self) -> str:
        return (
            f"APIResponse("
            f"response_code={self.response_code!r}, "
            f"response_json={self.response_json!r}"
            f")"
        )

    def is_ok(self) -> bool:
        return self.response_code == 200

    def is_json(self) -> bool:
        return self.response_json


class AsyncTokenProvider:
    def __init__(
        self, client_session: ClientSession, email: str, password: str
    ) -> None:
        self._token = None
        self._expires_at = 0
        self._lock = asyncio.Lock()
        self._session = client_session
        self._email = email
        self._password = password
        self._user_agent_rotor = UserAgentRotor()

    async def _renew_token(self):
        uri = fetch_auth_endpoint(AuthEndpointType.LOGIN).uri()
        message_headers = {
            "Content-Type": "application/json",
            "User-Agent": self._user_agent_rotor.get_user_agent(),
        }
        json_data = {"UserId": self._email, "Password": self._password}

        try:
            async with asyncio.timeout(15):
                async with self._session.post(
                    uri, json=json_data, headers=message_headers, raise_for_status=True
                ) as response:
                    response_json = await response.json()
                    access_token = response_json["AuthorizationToken"]
                    jwt = self._parse_jwt_raw(token=access_token)
                    self._expires_at = jwt["exp"] - 5
                    self._token = access_token
                    _LOGGER.info("Sector authentication token renewed")
                    return access_token
        except (aiohttp.ClientError, TimeoutError) as error:
            self._handle_exception(error)

    async def get_token(self):
        if self._token and time.time() < self._expires_at:
            return self._token

        # Slow path: acquire lock and refresh if needed
        async with self._lock:
            # Another coroutine may have refreshed while we waited
            if self._token and time.time() < self._expires_at:
                return self._token

            return await self._renew_token()

    def _handle_exception(self, error: Exception) -> None:
        if isinstance(error, ClientResponseError):
            if error.status == 401:
                self.invalidate_token()
                raise LoginError("Unable to authenticate with Sector (HTTP 401)") from None
            if error.status == 400:
                self.invalidate_token()
                raise ApiError(
                    "Sector authentication request failed (HTTP 400)"
                ) from None
            if error.status == 429:
                self._user_agent_rotor.rotate()

            raise ApiError(
                f"Sector authentication request failed (HTTP {error.status})"
            ) from None

        if isinstance(error, TimeoutError):
            raise ApiError("Sector authentication request timed out") from None
        raise ApiError("Unable to reach the Sector authentication service") from None

    def _parse_jwt_raw(self, token: str) -> dict:
        _, payload_b64, _ = token.split(".")

        # Fix padding
        payload_b64 += "=" * (-len(payload_b64) % 4)

        payload_bytes = base64.urlsafe_b64decode(payload_b64)
        return json.loads(payload_bytes)

    def invalidate_token(self):
        self._token = None
        self._expires_at = 0
        _LOGGER.info("Invalidating token, new token needs to be requested")


class SectorAlarmAPI:
    """Class to interact with the Sector Alarm API."""

    def __init__(
        self,
        client_session: ClientSession,
        panel_id,
        token_provider: AsyncTokenProvider,
    ):
        """Initialize the API client."""
        self._panel_id = panel_id
        self._session = client_session
        self._token_provider = token_provider
        self._user_agent_rotor = UserAgentRotor()
        self._request_metrics = RequestMetrics()
        self._latest_log_time: datetime | None = None

    def get_user_agent(self) -> str:
        """Return current user agent used in requests."""
        return self._user_agent_rotor.get_user_agent()

    def get_request_metrics(self) -> dict[str, Any]:
        """Return current request-per-minute and request-per-hour metrics."""
        return self._request_metrics.get()

    def _build_headers(self, token):
        return {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": self._user_agent_rotor.get_user_agent(),
        }

    def _handle_exception(self, err: Exception, method: str, _url: str) -> Exception:
        if isinstance(err, TimeoutError):
            return ApiError(f"Sector {method} request timed out")
        if isinstance(err, aiohttp.ClientError):
            _LOGGER.warning("Network error during Sector %s request", method)
            return ApiError(f"Network error during Sector {method} request")
        if isinstance(err, AuthenticationError):
            return AuthenticationError("Sector API authentication failed")
        return ApiError(f"Sector {method} request failed")

    async def get_panel_list(self) -> APIResponse:
        """Retrieve available panels from the API."""
        data = {}
        panellist_url = f"{API_URL}/api/account/GetPanelList"
        response: APIResponse = await self._get(panellist_url, "Panel List")
        if response.is_ok() and response.is_json():
            data = {
                item["PanelId"]: item["DisplayName"]
                for item in response.response_data
                if "PanelId" in item
            }
            return APIResponse(
                response_code=response.response_code,
                response_is_json=response.response_json,
                response_data=data,
            )
        else:
            return response

    async def get_panel_info(self) -> APIResponse:
        """Retrieve available panels from the API."""
        uri = f"{API_URL}/api/Panel/GetPanel?panelId={self._panel_id}"
        response: APIResponse = await self._get(uri, "Panel data")
        return response

    async def retrieve_all_data(
        self, data_endpoint_types: set[DataEndpointType]
    ) -> dict[DataEndpointType, APIResponse]:
        """Retrieve all relevant data from the API."""
        data = {}
        data_endpoints = fetch_data_endpoints(data_endpoint_types)
        try:
            async with asyncio.TaskGroup() as tg:
                for endpoint in data_endpoints:
                    tg.create_task(self._retrieve_data(endpoint, data))
            return data
        except ExceptionGroup as eg:
            relevant_errors = [
                e
                for e in self._flatten_exception_group(eg)
                if not isinstance(e, asyncio.CancelledError)
            ]
            if relevant_errors:
                raise relevant_errors[0] from None
            raise

    def _flatten_exception_group(self, eg: ExceptionGroup):
        for exc in eg.exceptions:
            if isinstance(exc, ExceptionGroup):
                yield from self._flatten_exception_group(exc)
            else:
                yield exc

    async def _retrieve_data(
        self, endpoint: DataEndpoint, data: dict[DataEndpointType, APIResponse]
    ):
        """Retrieve data from the target endpoint."""
        url = endpoint.uri(self._panel_id)
        if endpoint.method() == "GET":
            if endpoint.type() == DataEndpointType.LOGS:
                response = await self._retrieve_log_history(url)
            else:
                response = await self._get_with_retry(url, str(endpoint.type()))
        elif endpoint.method() == "POST":
            # For POST requests, we need to provide the panel ID in the payload
            payload = {"PanelId": self._panel_id}
            response: APIResponse = await self._post_with_retry(
                url, payload, str(endpoint.type())
            )
        else:
            _LOGGER.error(
                "Unsupported HTTP method %s for data endpoint", endpoint.method()
            )
            raise NotImplementedError(f"Unsupported HTTP method {endpoint.method()}")

        if response:
            data[endpoint.type()] = response

    async def _retrieve_log_history(self, url: str) -> APIResponse:
        """Fetch log pages through the previous time cursor or the end of history."""
        parsed_url = urlsplit(url)
        query = parse_qsl(parsed_url.query, keep_blank_values=True)
        page_size_value = next(
            (value for key, value in query if key.lower() == "pagesize"), None
        )
        page_number_key = next(
            (key for key, _ in query if key.lower() == "pagenumber"), None
        )
        try:
            page_size = int(page_size_value) if page_size_value is not None else 0
        except ValueError:
            page_size = 0
        if page_size < 1 or page_number_key is None:
            raise ApiError("Logs endpoint is missing its configured pagination query")

        cursor = self._latest_log_time
        page_number = 1
        records: list[dict[str, Any]] = []
        previous_page: list[dict[str, Any]] | None = None
        first_response: APIResponse | None = None

        while True:
            page_query = [
                (key, str(page_number) if key == page_number_key else value)
                for key, value in query
            ]
            page_url = urlunsplit(
                parsed_url._replace(query=urlencode(page_query))
            )
            page_response = await self._get_with_retry(page_url, "Logs")
            if first_response is None:
                first_response = page_response
            if not page_response.is_ok() or not page_response.is_json():
                return page_response

            if not isinstance(page_response.response_data, dict):
                return APIResponse(
                    response_code=page_response.response_code,
                    response_data="Logs response is not an object",
                    response_is_json=False,
                )
            page_records = page_response.response_data.get("Records", [])
            if not isinstance(page_records, list):
                return APIResponse(
                    response_code=page_response.response_code,
                    response_data="Logs response Records field is not a list",
                    response_is_json=False,
                )
            if not page_records:
                break

            if previous_page == page_records:
                _LOGGER.warning("Sector logs pagination repeated a page; stopping scan")
                break
            previous_page = page_records
            records.extend(page_records)

            # The existing endpoint and faker use newest-first page ordering. On
            # subsequent polls, stop once the prior high-water mark is reached.
            page_times = [
                record_time
                for record in page_records
                if isinstance(record, dict)
                and (record_time := self._parse_log_time(record.get("Time")))
                is not None
            ]
            if cursor is not None and page_times and max(page_times) <= cursor:
                break
            if len(page_records) < page_size:
                break
            page_number += 1

        if first_response is None:
            raise ApiError("Sector logs endpoint returned no response")

        newest_time = max(
            (
                record_time
                for record in records
                if isinstance(record, dict)
                and (record_time := self._parse_log_time(record.get("Time")))
                is not None
            ),
            default=None,
        )
        if newest_time is not None and (
            self._latest_log_time is None or newest_time > self._latest_log_time
        ):
            self._latest_log_time = newest_time

        return APIResponse(
            response_code=first_response.response_code,
            response_data={"Records": records},
            response_is_json=True,
        )

    @staticmethod
    def _parse_log_time(value: Any) -> datetime | None:
        if not isinstance(value, str) or not value:
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    async def _get_with_retry(self, url, endpoint: str | None = None) -> APIResponse:
        retry = Retryable(
            attempts=2,
            retry_exceptions=(ApiError, AuthenticationError),
        )
        return await retry.run(lambda: self._get(url, endpoint))

    async def _get(self, url, endpoint: str | None = None) -> APIResponse:
        """Helper method to perform GET requests with timeout."""
        if not is_read_only_get_url(url):
            raise ApiError(
                "GET request rejected: endpoint is not allowlisted for data reads"
            )
        try:
            headers = self._build_headers(await self._token_provider.get_token())
            async with asyncio.timeout(15):
                self._request_metrics.record(endpoint)
                async with self._session.get(url, headers=headers) as response:
                    if response.status == 200:
                        content_type = response.headers.get("Content-Type", "")
                        if "application/json" in content_type:
                            json = await response.json()
                            return APIResponse(
                                response_code=response.status,
                                response_data=json,
                                response_is_json=True,
                            )
                        else:
                            text = await response.text()
                            return APIResponse(
                                response_code=response.status,
                                response_data=text,
                                response_is_json=False,
                            )
                    elif response.status == 401 or response.status == 403:
                        self._token_provider.invalidate_token()
                        raise AuthenticationError(
                            f"Authentication failure during GET request to '{url}' - (HTTP {response.status})"
                        )
                    elif response.status == 400:
                        self._token_provider.invalidate_token()
                        raise ApiError(
                            f"Bad request failure during GET request to '{url}', this may indicate broken Sector API support - (HTTP {response.status})"
                        )
                    elif response.status == 429:
                        self._user_agent_rotor.rotate()
                        raise ApiError(
                            f"Too many requests failure during GET request to '{url}' - (HTTP {response.status})"
                        )
                    else:
                        return APIResponse(
                            response_code=response.status,
                            response_data=await response.text(),
                            response_is_json=False,
                        )
        except (
            TimeoutError,
            aiohttp.ClientError,
            ApiError,
            AuthenticationError,
        ) as err:
            raise self._handle_exception(err=err, method="GET", _url=url) from None

    async def _post_with_retry(
        self, url, payload, endpoint: str | None = None
    ) -> APIResponse:
        retry = Retryable(
            attempts=2,
            retry_exceptions=(ApiError, AuthenticationError),
        )
        return await retry.run(lambda: self._post(url, payload, endpoint))

    async def _post(self, url, payload, endpoint: str | None = None) -> APIResponse:
        """Helper method to perform POST requests with timeout."""
        if not is_read_only_post_url(url):
            raise ApiError("POST request rejected: endpoint is not allowlisted for data reads")
        try:
            headers = self._build_headers(await self._token_provider.get_token())
            async with asyncio.timeout(15):
                self._request_metrics.record(endpoint)
                async with self._session.post(
                    url, json=payload, headers=headers
                ) as response:
                    if response.status == 200:
                        content_type = response.headers.get("Content-Type", "")
                        if "application/json" in content_type:
                            json = await response.json()
                            return APIResponse(
                                response_code=response.status,
                                response_data=json,
                                response_is_json=True,
                            )
                        else:
                            text = await response.text()
                            return APIResponse(
                                response_code=response.status,
                                response_data=text,
                                response_is_json=False,
                            )
                    elif response.status == 401 or response.status == 403:
                        self._token_provider.invalidate_token()
                        raise AuthenticationError(
                            f"Authentication failure during POST request to '{url}' - (HTTP {response.status})"
                        )
                    elif response.status == 400:
                        self._token_provider.invalidate_token()
                        raise ApiError(
                            f"Bad request failure during POST request to '{url}', this may indicate broken Sector API support - (HTTP {response.status})"
                        )
                    elif response.status == 429:
                        self._user_agent_rotor.rotate()
                        raise ApiError(
                            f"Too many requests failure during GET request to '{url}' - (HTTP {response.status})"
                        )
                    else:
                        return APIResponse(
                            response_code=response.status,
                            response_data=await response.text(),
                            response_is_json=False,
                        )
        except (
            TimeoutError,
            aiohttp.ClientError,
            ApiError,
            AuthenticationError,
        ) as err:
            raise self._handle_exception(err=err, method="POST", _url=url) from None

    async def get_camera_image(self, serial_no):
        """Retrieve the latest image from a camera."""
        url = f"{API_URL}/api/camera/GetCameraImage"
        payload = {
            "PanelId": self._panel_id,
            "SerialNo": serial_no,
        }
        response: APIResponse = await self._post(url, payload)
        if response.is_json() and response.response_data.get("ImageData"):
            image_data = base64.b64decode(response.response_data.get("ImageData"))
            return image_data
        _LOGGER.warning("Failed to retrieve image from Sector camera endpoint")
        return None


T = TypeVar("T")


class UserAgentRotor:
    USER_AGENTS: ClassVar[list[str]] = [
        "okhttp/5.1.0",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15",
        "Mozilla/5.0 (iPhone17,5; CPU iPhone OS 18_3_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 FireKeepers/1.7.0",
        "Mozilla/5.0 (Linux; Android 14; Pixel 9 Pro Build/AD1A.240418.003; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/124.0.6367.54 Mobile Safari/537.36",
        "Mozilla/5.0 (Linux; Android 15; SM-S931B Build/AP3A.240905.015.A2; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/127.0.6533.103 Mobile Safari/537.36",
        "Mozilla/5.0 (X11; Linux x86_64; rv:154.0) Gecko/20100101 Firefox/154.0",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/52.0.2743.116 Safari/537.36 Edge/15.15063",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0",
    ]

    def __init__(self) -> None:
        self._agent_list: list = []
        self._current_agent: str = ""

    def get_user_agent(self) -> str:
        if len(self._current_agent) == 0:
            self.rotate()
        return self._current_agent

    def rotate(self):
        if len(self._agent_list) == 0:
            self._agent_list: list = self.USER_AGENTS.copy()

        newAgent = self._agent_list.pop()
        _LOGGER.debug("Rotating Sector API user agent")
        self._current_agent = newAgent


class Retryable:
    """Simple async retry class with exponential backoff."""

    def __init__(
        self,
        *,
        attempts: int = 3,
        retry_exceptions: tuple[type[BaseException], ...] = (Exception,),
        initial_delay: float = 1.0,
        max_delay: float = 10.0,
        backoff: float = 2.0,
    ) -> None:
        self._attempts = attempts
        self._retry_exceptions = retry_exceptions
        self._initial_delay = initial_delay
        self._max_delay = max_delay
        self._backoff = backoff

    async def run(self, func: Callable[[], Awaitable[T]]) -> T:
        delay = self._initial_delay
        last_exception: Exception | None = None
        for attempt in range(1, self._attempts + 1):
            try:
                return await func()
            except Exception as ex:
                if not isinstance(ex, self._retry_exceptions):
                    raise
                if attempt >= self._attempts:
                    raise

                last_exception = ex
                await asyncio.sleep(delay)
                delay = min(delay * self._backoff, self._max_delay)

        if last_exception:
            raise last_exception
        else:
            raise RuntimeError("Retryable.run failed without an exception")
