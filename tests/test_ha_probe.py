"""Unit tests for fail-closed, read-only Home Assistant API probe."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from typing import Any

import pytest

from sub0.ha_probe import (
    DEFAULT_HA_URL,
    HA_TOKEN_CRED_TARGET,
    load_ha_config,
    probe_ha_api,
    validate_ha_url,
)


class _FakeResponse:
    def __init__(self, status: int, body: dict[str, Any] | None = None) -> None:
        self.status = status
        raw = json.dumps(body or {}).encode("utf-8")
        self._buf = io.BytesIO(raw)

    def getcode(self) -> int:
        return self.status

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *args: object) -> None:
        return None


class _FakeOpener:
    def __init__(self, response: _FakeResponse | None = None, exc: Exception | None = None) -> None:
        self.response = response
        self.exc = exc
        self.requests: list[urllib.request.Request] = []

    def open(self, req: urllib.request.Request, timeout: float = 2.0) -> _FakeResponse:
        self.requests.append(req)
        if self.exc is not None:
            raise self.exc
        assert self.response is not None
        return self.response


def test_probe_200_uses_credman_first_and_redacts_token() -> None:
    secret_token = "tok_fake_unit_test_value_123456"
    opener = _FakeOpener(response=_FakeResponse(200, {"message": f"API running."}))
    res = probe_ha_api(
        env={"HA_TOKEN": "env_should_not_win"},
        cred_reader=lambda target: secret_token if target == HA_TOKEN_CRED_TARGET else None,
        opener=opener,
    )
    assert res["ok"] is True
    assert res["status"] == "online"
    assert res["http_status"] == 200
    assert res["url"] == f"{DEFAULT_HA_URL}/api/"
    assert res["token_source"] == "credman"
    assert res["read_only"] is True
    assert res["message"] == "API running."
    assert secret_token not in json.dumps(res)
    assert len(opener.requests) == 1
    assert opener.requests[0].get_method() == "GET"
    assert opener.requests[0].get_header("Authorization") == f"Bearer {secret_token}"


def test_probe_401_unauthorized_does_not_leak_token() -> None:
    secret_token = "tok_fake_401_unit_test_999"
    err = urllib.error.HTTPError(
        url="http://192.168.1.192/api/",
        code=401,
        msg="Unauthorized",
        hdrs=None,  # type: ignore[arg-type]
        fp=None,
    )
    opener = _FakeOpener(exc=err)
    res = probe_ha_api(
        env={"HA_URL": "http://192.168.1.192", "HA_TOKEN": secret_token},
        cred_reader=lambda _target: None,
        opener=opener,
    )
    assert res["ok"] is False
    assert res["status"] == "unauthorized"
    assert res["http_status"] == 401
    assert res["token_source"] == "env"
    assert res["read_only"] is True
    assert secret_token not in json.dumps(res)


def test_probe_missing_token_fails_closed_without_network_call() -> None:
    opener = _FakeOpener(response=_FakeResponse(200, {"message": "should never be called"}))
    res = probe_ha_api(env={}, cred_reader=lambda _target: None, opener=opener)
    assert res["ok"] is False
    assert res["status"] == "missing_token"
    assert res["token_source"] == "missing"
    assert res["cred_target"] == HA_TOKEN_CRED_TARGET
    assert res["read_only"] is True
    assert opener.requests == []


def test_probe_connection_error_returns_unreachable() -> None:
    opener = _FakeOpener(exc=urllib.error.URLError("connection refused"))
    res = probe_ha_api(
        env={"HA_TOKEN": "tok_fake_conn_err"},
        cred_reader=lambda _target: None,
        opener=opener,
    )
    assert res["ok"] is False
    assert res["status"] == "unreachable"
    assert res["error"] == "URLError"
    assert res["read_only"] is True
    assert "tok_fake_conn_err" not in json.dumps(res)


@pytest.mark.parametrize("bad_method", ["POST", "PUT", "PATCH", "DELETE"])
def test_probe_rejects_non_get_methods(bad_method: str) -> None:
    with pytest.raises(ValueError, match="strictly read-only"):
        probe_ha_api(method=bad_method, env={}, cred_reader=lambda _t: None)


@pytest.mark.parametrize(
    "bad_url",
    [
        "ftp://192.168.1.192",
        "https://example.com",
        "http://user:pass@192.168.1.192",
        "http://192.168.1.192?foo=bar",
    ],
)
def test_validate_ha_url_blocks_unsafe_targets(bad_url: str) -> None:
    with pytest.raises(ValueError):
        validate_ha_url(bad_url)


def test_load_ha_config_accepts_mdns_and_lan_port_80() -> None:
    url, tok, src = load_ha_config(env={"HA_URL": "http://homeassistant.local/"}, cred_reader=lambda _t: None)
    assert url == "http://homeassistant.local"
    assert tok is None
    assert src == "missing"
