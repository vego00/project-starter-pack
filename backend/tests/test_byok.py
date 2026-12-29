"""BYOK (ADR-027 Phase 1): request-scoped user API keys, multi-provider adapters, and connection check."""

import json
import logging

import httpx
import pytest
from app.config import Settings
from app.journey.deciders.mock import MockDecider
from app.journey.llm import (
    OPENAI_URL,
    OPENROUTER_URL,
    ByokConfig,
    LLMResult,
    OpenAICompatibleLLM,
    build_structured_llm,
)
from app.journey.services import JourneyDeps, verify_byok_connection, with_byok
from app.main import create_app
from app.registry.loader import load_registry
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel

REGISTRY = load_registry()


class _Echo(BaseModel):
    ok: bool


def test_byok_config_repr_never_exposes_api_key():
    secret = "sk-super-secret-do-not-log-12345"
    cfg = ByokConfig(provider="openai", model="gpt-6.2-astra", api_key=secret)

    assert secret not in repr(cfg)
    assert secret not in str(cfg)


@pytest.mark.parametrize(
    ("provider", "expected_url", "expected_token_field", "has_reasoning"),
    [
        ("openai", OPENAI_URL, "max_completion_tokens", False),
        ("openrouter", OPENROUTER_URL, "max_tokens", False),
        ("exaone", "https://api.exaone.ai", "max_tokens", True),
    ],
)
def test_openai_compatible_adapter_uses_provider_endpoint_and_payload(
    provider, expected_url, expected_token_field, has_reasoning
):
    seen: list[tuple[str, dict, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            (
                str(request.url),
                json.loads(request.content),
                request.headers.get("authorization", ""),
            )
        )
        return httpx.Response(
            200,
            json={
                "model": "returned-model",
                "choices": [{"message": {"content": '{"ok": true}'}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 4},
            },
        )

    adapter = build_structured_llm(provider, "sk-test-key", "chosen-model", max_output_tokens=256)
    assert isinstance(adapter, OpenAICompatibleLLM)
    adapter._client = httpx.Client(
        base_url=adapter._base_url, transport=httpx.MockTransport(handler)
    )

    result = adapter.generate(system="sys", user="hi", schema=_Echo)

    assert result == LLMResult(
        output=_Echo(ok=True), model_id="returned-model", input_tokens=11, output_tokens=4
    )
    url, body, auth = seen[0]
    assert url == f"{expected_url}/v1/chat/completions"
    assert auth == "Bearer sk-test-key"
    assert body[expected_token_field] == 256
    assert ("reasoning_effort" in body) is has_reasoning


def test_list_llm_providers_exposes_supported_providers_and_recommendations():
    app = create_app(Settings(_env_file=None), checkpointer=InMemorySaver(), registry=REGISTRY)
    with TestClient(app) as client:
        response = client.get("/api/v1/llm/providers")

    assert response.status_code == 200
    data = response.json()
    assert data["server_default_configured"] is False
    ids = [p["id"] for p in data["providers"]]
    assert ids == ["gemini", "openai", "openrouter", "exaone"]
    by_id = {p["id"]: p for p in data["providers"]}
    assert "gemini-4-hydrogen" in by_id["gemini"]["recommended_models"]
    assert "gpt-6.2-astra" in by_id["openai"]["recommended_models"]
    assert "openrouter/auto" in by_id["openrouter"]["recommended_models"]
    assert "k-exaone_v2.5" in by_id["exaone"]["recommended_models"]


def test_llm_test_endpoint_validates_headers_and_maps_provider_errors_without_leaking_key(
    monkeypatch, caplog
):
    secret = "sk-very-secret-key-999"
    app = create_app(Settings(_env_file=None), checkpointer=InMemorySaver(), registry=REGISTRY)

    with TestClient(app) as client:
        # Missing headers -> 422
        assert client.post("/api/v1/llm/test").status_code == 422
        # Unsupported provider -> 422
        bad = client.post(
            "/api/v1/llm/test",
            headers={
                "X-LLM-Provider": "unknown",
                "X-LLM-Model": "m",
                "X-LLM-Api-Key": secret,
            },
        )
        assert bad.status_code == 422

        # Success path
        monkeypatch.setattr(
            "app.main.verify_byok_connection", lambda byok: f"{byok.model}-verified"
        )
        ok = client.post(
            "/api/v1/llm/test",
            headers={
                "X-LLM-Provider": "openai",
                "X-LLM-Model": "gpt-6.2-astra",
                "X-LLM-Api-Key": secret,
            },
        )
        assert ok.status_code == 200
        assert ok.json() == {"ok": True, "provider": "openai", "model_id": "gpt-6.2-astra-verified"}

        # 401 auth failure -> 400 safe error, secret never in response or logs
        req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
        err_401 = httpx.HTTPStatusError(
            f"bad key {secret}", request=req, response=httpx.Response(401, request=req)
        )

        def fail_auth(_byok):
            raise err_401

        monkeypatch.setattr("app.main.verify_byok_connection", fail_auth)
        with caplog.at_level(logging.WARNING):
            failed = client.post(
                "/api/v1/llm/test",
                headers={
                    "X-LLM-Provider": "openai",
                    "X-LLM-Model": "gpt-6.2-astra",
                    "X-LLM-Api-Key": secret,
                },
            )
        assert failed.status_code == 400
        assert failed.json()["error"]["code"] == "llm_auth_failed"
        assert secret not in failed.text
        assert secret not in caplog.text


def test_byok_headers_apply_per_request_and_preserve_decider_and_server_default(monkeypatch):
    class _FakeLLM:
        def __init__(self, model: str):
            self.model = model

        def generate(self, *, system: str, user: str, schema):
            # Minimal valid outputs for GCB drafting on journey start
            return LLMResult(
                output=schema(goal="목표 상태", context="배경", boundary="기준"),
                model_id=self.model,
                input_tokens=10,
                output_tokens=5,
            )

    seen_keys: list[str] = []

    def fake_build(provider, api_key, model, **_kwargs):
        seen_keys.append(api_key)
        return _FakeLLM(f"{provider}:{model}")

    monkeypatch.setattr("app.journey.services.build_structured_llm", fake_build)
    decider = MockDecider()
    app = create_app(
        Settings(_env_file=None),
        checkpointer=InMemorySaver(),
        deps=JourneyDeps(decider=decider),
        registry=REGISTRY,
    )

    with TestClient(app) as client:
        # Without BYOK headers -> mock mode ("form")
        plain = client.post("/api/v1/journeys", json={"idea": "문서 요약 에이전트를 만들고 싶어요"})
        assert plain.status_code == 201
        assert plain.json()["start"]["mode"] == "form"

        # With BYOK headers -> request-scoped model mode ("model")
        byok_res = client.post(
            "/api/v1/journeys",
            json={"idea": "문서 요약 에이전트를 만들고 싶어요"},
            headers={
                "X-LLM-Provider": "openrouter",
                "X-LLM-Model": "openai/gpt-4o-mini",
                "X-LLM-Api-Key": "sk-or-test-123",
            },
        )
        assert byok_res.status_code == 201
        body = byok_res.json()
        assert body["start"]["mode"] == "model"
        assert "sk-or-test-123" not in byok_res.text

        # Subsequent request without headers still uses server default (no bleed-over!)
        plain_again = client.post(
            "/api/v1/journeys", json={"idea": "일정 정리 에이전트를 만들고 싶어요"}
        )
        assert plain_again.status_code == 201
        assert plain_again.json()["start"]["mode"] == "form"

    # Jev/decider identity is preserved by with_byok (ADR-016)
    base_deps = JourneyDeps(decider=decider)
    overridden = with_byok(
        base_deps, REGISTRY, ByokConfig(provider="openai", model="gpt-6.2-astra", api_key="sk-x")
    )
    assert overridden.decider is decider
    assert seen_keys


def test_verify_byok_connection_returns_model_id():
    class _OkLLM:
        def generate(self, *, system: str, user: str, schema):
            return LLMResult(output=schema(ok=True), model_id="verified-1")

    cfg = ByokConfig(provider="gemini", model="gemini-4-hydrogen", api_key="key")
    assert verify_byok_connection(cfg, llm=_OkLLM()) == "verified-1"
