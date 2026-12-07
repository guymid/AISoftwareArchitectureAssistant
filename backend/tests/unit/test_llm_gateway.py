import pytest

from app.core.config import Settings
from app.core.llm import RemoteLLMDisabledError, get_chat_model, resolve_model


def _settings(**kw) -> Settings:
    base = {"local_llm_model": "local-model", "openrouter_api_key": "sk-test", "_env_file": None}
    base.update(kw)
    return Settings(**base)


def test_default_is_local():
    spec = resolve_model(None, _settings())
    assert spec.provider == "local" and spec.model == "local-model"


def test_explicit_local_model():
    assert resolve_model("local:other", _settings()).model == "other"


def test_openrouter_disabled_by_default():
    s = _settings()
    assert s.openrouter_enabled is False
    with pytest.raises(RemoteLLMDisabledError):
        get_chat_model("openrouter:some/model", settings=s)


def test_openrouter_requires_key_even_when_enabled():
    s = _settings(openrouter_enabled=True, openrouter_api_key=None)
    with pytest.raises(RemoteLLMDisabledError):
        get_chat_model("openrouter", settings=s)


def test_openrouter_when_enabled():
    s = _settings(openrouter_enabled=True)
    model = get_chat_model("openrouter:vendor/m", settings=s)
    assert model.model_name == "vendor/m"
    assert "openrouter.ai" in str(model.openai_api_base)


def test_local_model_points_at_local_server():
    s = _settings(local_llm_base_url="http://127.0.0.1:8888/v1")
    model = get_chat_model(settings=s)
    assert model.openai_api_base == "http://127.0.0.1:8888/v1"
    assert model.temperature == 0.0


def test_tests_run_local_only(settings):
    assert settings.llm_provider == "local"
    assert settings.openrouter_enabled is False


def test_unknown_ref():
    with pytest.raises(ValueError):
        resolve_model("bogus:x", _settings())
