"""Credential loading and authorization across the shared runtime."""
import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
import requests

from pipeline_runtime import PipelineRuntime, load_auth


@pytest.fixture
def engine():
    return SimpleNamespace(LLM_HOST_URL="http://remote:1234",
                           COMFY_URL="http://localhost:8188",
                           raise_for_llm_host_status=lambda response: response.raise_for_status(),
                           console_log=Mock())


@pytest.fixture
def auth(tmp_path):
    path = tmp_path / "auth.json"
    path.write_text(json.dumps({"remote_key": "test-remote", "local_key": "test-local"}))
    return path


def test_direct_transport_uses_remote_key(engine, auth):
    runtime = PipelineRuntime(engine, {}, auth_path=auth)
    with patch("pipeline_runtime.requests.post") as post:
        runtime.post(engine.LLM_HOST_URL + "/v1/chat/completions", json={}, timeout=5)
    assert post.call_args.kwargs["headers"] == {"Authorization": "Bearer test-remote"}


@pytest.mark.parametrize("provider", ["remote", "local"])
def test_managed_transport_uses_provider_key(engine, auth, provider):
    manager = Mock(remote_url="http://remote:1234/v1/chat/completions",
                   local_url="http://localhost:1234/v1/chat/completions",
                   remote_model="remote-model", local_model="local-model",
                   remote_key="test-remote", local_key="test-local")
    manager.local_session.return_value = nullcontext()
    with patch("ai_runtime.AIRuntime", return_value=manager) as factory:
        runtime = PipelineRuntime(engine, {"enabled": True, "provider": provider}, auth_path=auth)
    assert factory.call_args.kwargs["remote_key"] == "test-remote"
    assert factory.call_args.kwargs["local_key"] == "test-local"
    with patch("pipeline_runtime.requests.post") as post:
        runtime.post(engine.LLM_HOST_URL + "/v1/chat/completions", json={}, timeout=5)
    assert post.call_args.kwargs["headers"] == {"Authorization": "Bearer test-" + provider}


def test_failover_uses_local_key(engine, auth):
    manager = Mock(remote_url="http://remote:1234/v1/chat/completions",
                   local_url="http://localhost:1234/v1/chat/completions",
                   remote_model="remote-model", local_model="local-model",
                   remote_key="test-remote", local_key="test-local")
    manager.local_session.return_value = nullcontext()
    with patch("ai_runtime.AIRuntime", return_value=manager):
        runtime = PipelineRuntime(engine, {"enabled": True}, auth_path=auth)
    with patch("pipeline_runtime.requests.post", side_effect=[requests.ConnectionError("offline"), Mock()]) as post:
        runtime.post(engine.LLM_HOST_URL + "/v1/chat/completions", json={}, timeout=5)
    assert [call.kwargs["headers"] for call in post.call_args_list] == [
        {"Authorization": "Bearer test-remote"}, {"Authorization": "Bearer test-local"}]


def test_missing_auth_preserves_unauthenticated_transport(engine, tmp_path):
    runtime = PipelineRuntime(engine, {}, auth_path=tmp_path / "missing.json")
    with patch("pipeline_runtime.requests.post") as post:
        runtime.post(engine.LLM_HOST_URL + "/v1/chat/completions", json={}, timeout=5)
    assert post.call_args.kwargs["headers"] == {}


@pytest.mark.parametrize("content", ["not json", "[]", '{"remote_key": 42}', '{"local_key": "a\\nb"}'])
def test_invalid_auth_rejected(tmp_path, content):
    path = tmp_path / "auth.json"
    path.write_text(content)
    with pytest.raises(ValueError, match="auth.json"):
        load_auth(path)
