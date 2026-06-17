"""Gateway client: pagination + transparent 401 re-login."""

import httpx

from radiantshield_cli import api, auth
from radiantshield_cli.config import load_config


def _client_with_transport(rs_home, handler):
    cfg = load_config()
    client = api.GatewayClient(cfg)
    client._client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://gw")
    return client


def test_iter_studies_paginates(rs_home):
    # Page 1 full (limit=2), page 2 short → stop.
    pages = {
        1: {"studies": [{"alias_id": "a"}, {"alias_id": "b"}]},
        2: {"studies": [{"alias_id": "c"}]},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        return httpx.Response(200, json=pages.get(page, {"studies": []}))

    client = _client_with_transport(rs_home, handler)
    client._token = "t"
    aliases = [s["alias_id"] for s in client.iter_studies(page_size=2)]
    assert aliases == ["a", "b", "c"]


def test_401_triggers_relogin_and_retry(rs_home, monkeypatch):
    calls = {"n": 0}

    def fake_login(cfg, interactive=False):
        return "fresh-token"

    monkeypatch.setattr(auth, "login", fake_login)

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        token = request.headers.get("Authorization", "")
        if "fresh-token" not in token:
            return httpx.Response(401, json={"error": "expired"})
        return httpx.Response(200, json={"studies": [], "page": 1, "limit": 100})

    client = _client_with_transport(rs_home, handler)
    client._token = "stale"
    data = client.list_studies()
    assert data["studies"] == []
    assert calls["n"] == 2  # first 401, retry after re-login
    assert client._token == "fresh-token"


def test_api_error_raised_on_4xx(rs_home):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="not found")

    client = _client_with_transport(rs_home, handler)
    client._token = "t"
    try:
        client.get_study("missing")
    except api.ApiError as exc:
        assert exc.status == 404
    else:
        raise AssertionError("expected ApiError")
