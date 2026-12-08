"""``GET /api/model/v2/settings?provider=`` returns one provider's saved model settings at once.

The model page used to ask ``/v2/settings/{provider}/{model}`` once per model
just to read ``enabled``: 200 requests for a provider with 200 models.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from flocks.auth.context import AuthUser
from flocks.provider import model_manager as model_manager_module
from flocks.server.routes import model as model_routes

SAVED = {
    "fake-prov/m-off": {"enabled": False},
    "fake-prov/org/m-slash": {"enabled": True, "default_parameters": {"temperature": 0.2}},
    "fake-prov/m-credential": {"credential_id": "cred-1"},
    "fake-prov/m-empty": {},
    "fake-prov/m-junk": "not a setting",
    "fake-prov/": {"enabled": False},
    "fake-prov-2/m-off": {"enabled": False},
    "other/m-off": {"enabled": False},
}


@pytest.fixture
def saved_settings(monkeypatch: pytest.MonkeyPatch):
    reads = []

    def get_all_model_settings(cls):
        reads.append(1)
        return SAVED

    monkeypatch.setattr(
        model_manager_module.ConfigWriter,
        "get_all_model_settings",
        classmethod(get_all_model_settings),
    )
    monkeypatch.setattr(
        model_manager_module.ConfigWriter,
        "get_model_setting",
        classmethod(lambda cls, provider_id, model_id: SAVED.get(f"{provider_id}/{model_id}")),
    )
    monkeypatch.setattr(model_routes, "get_model_manager", model_manager_module.ModelManager)
    return reads


def _client(role: str = "member") -> TestClient:
    app = FastAPI()

    @app.middleware("http")
    async def user_auth(request, call_next):
        request.state.auth_user = AuthUser(
            id=f"{role}-1", username=role, role=role, status="active", must_reset_password=False,
        )
        return await call_next(request)

    app.include_router(model_routes.router, prefix="/api/model")
    return TestClient(app, raise_server_exceptions=True)


def test_lists_one_providers_saved_settings_in_one_read(saved_settings):
    resp = _client().get("/api/model/v2/settings", params={"provider": "fake-prov"})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    by_model = {setting["model_id"]: setting for setting in body["settings"]}
    assert set(by_model) == {"m-off", "org/m-slash", "m-credential"}
    assert body["total"] == 3
    assert by_model["m-off"]["enabled"] is False
    assert by_model["org/m-slash"] == {
        "provider_id": "fake-prov",
        "model_id": "org/m-slash",
        "enabled": True,
        "credential_id": None,
        "default_parameters": {"temperature": 0.2},
    }
    assert by_model["m-credential"]["enabled"] is True
    assert saved_settings == [1]


def test_matches_the_single_model_route(saved_settings):
    client = _client()
    listed = client.get("/api/model/v2/settings", params={"provider": "fake-prov"}).json()["settings"]
    single = {
        setting["model_id"]: client.get(f"/api/model/v2/settings/fake-prov/{setting['model_id']}").json()
        for setting in listed
    }
    assert listed == [single[setting["model_id"]] for setting in listed]


def test_needs_a_provider(saved_settings):
    client = _client()
    assert client.get("/api/model/v2/settings").status_code == 422
    assert client.get("/api/model/v2/settings", params={"provider": ""}).status_code == 422
    assert client.get("/api/model/v2/settings", params={"provider": "nobody"}).json() == {"settings": [], "total": 0}
