from __future__ import annotations

import asyncio
import re
import threading
import time
import warnings
from collections.abc import Mapping
from typing import Any

import httpx2

from discolike._exceptions import APIConnectionError
from discolike._exceptions import DiscolikeError
from discolike._exceptions import parse_retry_after
from discolike._exceptions import raise_for_status
from discolike._version import __version__

IDEMPOTENT_METHODS = frozenset({"GET", "DELETE"})
RETRYABLE_STATUSES = frozenset({429, 502, 503, 504})
NON_IDEMPOTENT_RETRYABLE_STATUSES = frozenset({429})
NON_IDEMPOTENT_RETRYABLE_EXCEPTIONS: tuple[type[Exception], ...] = (httpx2.ConnectError,)
BACKOFF_BASE_SECONDS = 0.5


class DiscolikeDeprecationWarning(DeprecationWarning):
    pass


# Python hides DeprecationWarning outside __main__ and repeats none by default.
warnings.filterwarnings("always", category=DiscolikeDeprecationWarning)

# Shared by all transport instances, including sync/async clients and timeout views.
_deprecation_lock = threading.Lock()
_route_templates: set[tuple[str, str]] = set()


def register_route(method: str, path: str) -> None:
    with _deprecation_lock:
        _route_templates.add((method.upper(), path))


def _path_template(method: str, path: str) -> str:
    path = path.split("?", 1)[0].split("#", 1)[0]
    # Prefer declared SDK routes: these also recognize opaque string IDs.
    matches = []
    for route_method, template in _route_templates:
        if route_method == method:
            pattern = re.sub(r"\\\{[^{}]+\\\}", "[^/]+", re.escape(template))
            if re.fullmatch(pattern, path):
                matches.append(template)
    if matches:
        return min(matches, key=lambda template: (template.count("{"), template))
    # Undeclared/new routes still normalize numeric and UUID identifiers.
    return re.sub(
        r"(?<=/)(?:[0-9]+|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})(?=/|$)",
        "{id}",
        path,
    )


def _warn_deprecated(response: httpx2.Response, method: str, path: str) -> None:
    if "Deprecation" not in response.headers:
        return
    method = method.upper()
    with _deprecation_lock:
        template = _path_template(method, path)
    # Header presence is the signal. Keep values opaque, so malformed dates,
    # structured fields or links cannot break an otherwise valid response.
    details = "; ".join(
        f"{name}: {response.headers[name]}" for name in ("Deprecation", "Sunset", "Link") if name in response.headers
    )
    warnings.warn(f"{method} {template} is deprecated ({details})", DiscolikeDeprecationWarning, stacklevel=3)


def drop_none(params: Mapping[str, Any] | None) -> dict[str, Any]:
    return {key: value for key, value in (params or {}).items() if value is not None}


def _default_headers() -> dict[str, str]:
    return {"User-Agent": f"discolike-python/{__version__}"}


_BASE_ORIGIN = "discolike.base_url"


def _guard_origin(request: httpx2.Request) -> None:
    base = request.extensions.get(_BASE_ORIGIN)
    url = request.url
    if base is not None and (url.scheme, url.host, url.port) != (base.scheme, base.host, base.port):
        raise DiscolikeError("Refusing to send an authenticated request to another origin")


async def _guard_async_origin(request: httpx2.Request) -> None:
    _guard_origin(request)


def _retry_delay(response: httpx2.Response | None, attempt: int) -> float:
    if response is not None:
        seconds = parse_retry_after(response.headers.get("Retry-After"))
        if seconds is not None:
            return seconds
    return BACKOFF_BASE_SECONDS * (2**attempt)


class Transport:
    def __init__(
        self,
        auth: httpx2.Auth,
        *,
        base_url: str,
        timeout: float,
        max_retries: int,
        http_client: httpx2.Client | None = None,
    ) -> None:
        if http_client is not None and not str(http_client.base_url):
            http_client.base_url = base_url
        self._client = http_client or httpx2.Client(base_url=base_url, timeout=timeout)
        if _guard_origin not in self._client.event_hooks["request"]:
            self._client.event_hooks["request"].append(_guard_origin)
        self._client.auth = auth
        self._client.headers.update(_default_headers())
        self._max_retries = max_retries
        self._timeout_override: float | httpx2.Timeout | None = None
        self._is_view = False

    def with_timeout(self, timeout: float | httpx2.Timeout) -> Transport:
        clone = object.__new__(Transport)
        clone._client = self._client
        clone._max_retries = self._max_retries
        clone._timeout_override = timeout
        clone._is_view = True
        return clone

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        idempotent: bool | None = None,
        headers: Mapping[str, str] | None = None,
        json_body: Any = None,  # noqa: ANN401 -- forwarded verbatim to httpx2.Client.request
        files: Any = None,  # noqa: ANN401 -- forwarded verbatim to httpx2.Client.request
        data: Any = None,  # noqa: ANN401 -- forwarded verbatim to httpx2.Client.request
    ) -> httpx2.Response:
        clean_params = drop_none(params)
        timeout = self._timeout_override if self._timeout_override is not None else httpx2.USE_CLIENT_DEFAULT
        if idempotent is None:
            idempotent = method in IDEMPOTENT_METHODS
        retryable_statuses = RETRYABLE_STATUSES if idempotent else NON_IDEMPOTENT_RETRYABLE_STATUSES
        retryable_exceptions = (httpx2.TransportError,) if idempotent else NON_IDEMPOTENT_RETRYABLE_EXCEPTIONS
        for attempt in range(self._max_retries + 1):
            try:
                response = self._client.request(
                    method,
                    path,
                    params=clean_params,
                    json=json_body,
                    files=files,
                    data=data,
                    timeout=timeout,
                    headers=headers,
                    extensions={_BASE_ORIGIN: self._client.base_url},
                )
            except retryable_exceptions as exc:
                if attempt == self._max_retries:
                    raise APIConnectionError(f"Connection to DiscoLike API failed: {exc}") from exc
                time.sleep(_retry_delay(None, attempt))
                continue
            except httpx2.TransportError as exc:
                raise APIConnectionError(f"Connection to DiscoLike API failed: {exc}") from exc
            _warn_deprecated(response, method, path)
            if response.status_code in retryable_statuses and attempt < self._max_retries:
                time.sleep(_retry_delay(response, attempt))
                continue
            raise_for_status(response)
            return response
        raise AssertionError("unreachable")

    def close(self) -> None:
        if not self._is_view:
            self._client.close()


class AsyncTransport:
    def __init__(
        self,
        auth: httpx2.Auth,
        *,
        base_url: str,
        timeout: float,
        max_retries: int,
        http_client: httpx2.AsyncClient | None = None,
    ) -> None:
        if http_client is not None and not str(http_client.base_url):
            http_client.base_url = base_url
        self._client = http_client or httpx2.AsyncClient(base_url=base_url, timeout=timeout)
        if _guard_async_origin not in self._client.event_hooks["request"]:
            self._client.event_hooks["request"].append(_guard_async_origin)
        self._client.auth = auth
        self._client.headers.update(_default_headers())
        self._max_retries = max_retries
        self._timeout_override: float | httpx2.Timeout | None = None
        self._is_view = False

    def with_timeout(self, timeout: float | httpx2.Timeout) -> AsyncTransport:
        clone = object.__new__(AsyncTransport)
        clone._client = self._client
        clone._max_retries = self._max_retries
        clone._timeout_override = timeout
        clone._is_view = True
        return clone

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        idempotent: bool | None = None,
        headers: Mapping[str, str] | None = None,
        json_body: Any = None,  # noqa: ANN401 -- forwarded verbatim to httpx2.Client.request
        files: Any = None,  # noqa: ANN401 -- forwarded verbatim to httpx2.Client.request
        data: Any = None,  # noqa: ANN401 -- forwarded verbatim to httpx2.Client.request
    ) -> httpx2.Response:
        clean_params = drop_none(params)
        timeout = self._timeout_override if self._timeout_override is not None else httpx2.USE_CLIENT_DEFAULT
        if idempotent is None:
            idempotent = method in IDEMPOTENT_METHODS
        retryable_statuses = RETRYABLE_STATUSES if idempotent else NON_IDEMPOTENT_RETRYABLE_STATUSES
        retryable_exceptions = (httpx2.TransportError,) if idempotent else NON_IDEMPOTENT_RETRYABLE_EXCEPTIONS
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._client.request(
                    method,
                    path,
                    params=clean_params,
                    json=json_body,
                    files=files,
                    data=data,
                    timeout=timeout,
                    headers=headers,
                    extensions={_BASE_ORIGIN: self._client.base_url},
                )
            except retryable_exceptions as exc:
                if attempt == self._max_retries:
                    raise APIConnectionError(f"Connection to DiscoLike API failed: {exc}") from exc
                await asyncio.sleep(_retry_delay(None, attempt))
                continue
            except httpx2.TransportError as exc:
                raise APIConnectionError(f"Connection to DiscoLike API failed: {exc}") from exc
            _warn_deprecated(response, method, path)
            if response.status_code in retryable_statuses and attempt < self._max_retries:
                await asyncio.sleep(_retry_delay(response, attempt))
                continue
            raise_for_status(response)
            return response
        raise AssertionError("unreachable")

    async def aclose(self) -> None:
        if not self._is_view:
            await self._client.aclose()
