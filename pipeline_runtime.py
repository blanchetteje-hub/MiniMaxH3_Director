"""Run-level provider and GPU coordination; stage contracts stay unchanged."""
from contextlib import contextmanager
import os
import json as jsonlib
from pathlib import Path
from urllib.parse import urlsplit
import requests

 
def load_auth(path=None):
    """Read repository-local credentials without exposing values in errors."""
    path = Path(path) if path is not None else Path(__file__).resolve().with_name("auth.json")
    try:
        with path.open(encoding="utf-8") as source:
            data = jsonlib.load(source)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise ValueError("Unable to read auth.json; expected a JSON object") from None
    if not isinstance(data, dict):
        raise ValueError("auth.json must contain a JSON object")
    keys = {}
    for name in ("remote_key", "local_key"):
        if name in data:
            value = data[name]
            if not isinstance(value, str) or any(c in value for c in ("\r", "\n")):
                raise ValueError(f"auth.json: {name} must be a single-line string")
            keys[name] = value.strip()
    return keys


def auth_headers(key):
    return {"Authorization": "Bearer " + key} if key else {}


class PipelineRuntime:
    def __init__(self, engine, config, *, auth_path=None):
        """Select the provider and initialize its runtime when needed."""
        self.engine = engine
        self.provider = config.get("provider", "remote")
        config = {**config, **load_auth(auth_path)}
        self.remote_key = config.get("remote_key", "")
        self.local_key = config.get("local_key", "")
        self.manager = None
        if self.provider == "local" or config.get("enabled"):
            from ai_runtime import AIRuntime
            options = dict(config)
            options.pop("enabled", None)
            if "STRATA_TIMEOUT" in options:
                options["strata_timeout"] = options.pop("STRATA_TIMEOUT")
            options.setdefault("remote_url", engine.LLM_HOST_URL + "/v1/chat/completions")
            options.setdefault("comfy_url", engine.COMFY_URL)
            for key in ("local_model", "strata_preset", "strata_start", "comfy_start", "comfy_stop"):
                value = os.environ.get("MINIMAX_" + key.upper())
                if value:
                    options[key] = value
            self.manager = AIRuntime(**options)
        if self.provider not in ("remote", "local"):
            raise ValueError("Pipeline provider must be remote or local")

    @property
    def parallel(self):
        return self.provider == "remote" and urlsplit(self.engine.LLM_HOST_URL).hostname not in ("localhost", "127.0.0.1", "::1")

    @contextmanager
    def _gpu_session(self, mode):
        if self.manager is None:
            yield
            return
        session = self.manager.comfy_session if mode == "comfy" else self.manager.local_session
        with session():
            self.engine.console_log(f"GPU lease acquired: {mode}", flush=True)
            try:
                yield
            finally:
                self.engine.console_log(f"GPU lease releasing: {mode}", flush=True)

    def comfy_session(self):
        return self._gpu_session("comfy")

    def post(self, url, *, json, timeout):
        """Fail over transport errors only. Preserve the complete HTTP response."""
        if self.manager is None:
            response = requests.post(url, json=json, timeout=timeout, headers=auth_headers(self.remote_key))
            self.engine.raise_for_llm_host_status(response)
            self.engine.console_log("LLM provider response: remote", flush=True)
            return response
        manager = self.manager
        if self.provider == "remote":
            try:
                payload = dict(json)
                if manager.remote_model:
                    payload["model"] = manager.remote_model
                headers = auth_headers(manager.remote_key)
                response = requests.post(manager.remote_url, json=payload, timeout=timeout, headers=headers)
                self.engine.raise_for_llm_host_status(response)
                self.engine.console_log("LLM provider response: remote", flush=True)
                return response
            except (requests.ConnectionError, requests.Timeout, requests.HTTPError) as error:
                if isinstance(error, requests.HTTPError) and error.response is not None and error.response.status_code < 500 and error.response.status_code not in (408, 429):
                    raise
                self.engine.console_log(f"Remote inference unavailable; waiting for local GPU: {error}", flush=True)
        with self._gpu_session("local"):
            payload = {**json, "model": manager.local_model}
            headers = auth_headers(manager.local_key)
            response = requests.post(manager.local_url, json=payload, timeout=timeout, headers=headers)
            self.engine.raise_for_llm_host_status(response)
            self.engine.console_log("LLM provider response: local", flush=True)
            return response
