import httpx
import pytest

from miamor import store
from miamor.client import Client


@pytest.mark.parametrize("prefix", ["", "__Host-"])
def test_apps_list_recovers_with_rotated_cookies(monkeypatch, prefix):
    tokens = {name: "old-" + name for name in ("access_token", "csrf_token", "refresh_token")}
    fresh = {name: "new-" + name for name in tokens}
    monkeypatch.setattr(store, "get_secret", lambda profile, key: tokens.get(key))
    monkeypatch.setattr(store, "set_secret", lambda profile, key, value: tokens.update({key: value}))
    requests = []

    def handle(request):
        requests.append(request.url.path)
        if request.url.path.endswith("/refresh-token"):
            assert prefix + "refresh_token=old-refresh_token" in request.headers["cookie"]
            return httpx.Response(200, headers=[
                ("set-cookie", f"{prefix}{name}={value}; Path=/; Secure")
                for name, value in fresh.items()
            ])
        if request.headers["authorization"] != "Bearer new-access_token":
            return httpx.Response(401, json={"code": "unauthorized"})
        assert request.headers["x-csrf-token"] == fresh["csrf_token"]
        assert "old-" not in request.headers["cookie"]
        return httpx.Response(200, json={"data": []})

    client = Client({"name": "test", "base_url": "https://dify.test", "cookie_prefix": prefix}, min_gap=0)
    client.http.close()
    with httpx.Client(base_url=client.base, transport=httpx.MockTransport(handle)) as client.http:
        assert client.get_json("/console/api/apps") == {"data": []}
    assert requests == ["/console/api/apps", "/console/api/refresh-token", "/console/api/apps"]
    assert tokens == fresh
