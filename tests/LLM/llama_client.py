from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request
from types import MappingProxyType


SCRIPT_DIR = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
PROMPT_HISTORY_FILE = os.path.join(SCRIPT_DIR, "logs", "prompt_history.txt")
PROMPT_HISTORY_LOCK = threading.Lock()
_PROMPT_HISTORY_RESET = False

DEFAULT_URL = "http://127.0.0.1:1234/v1/chat/completions"
BENCHMARK_SEED = 42
DEFAULT_MODEL = "mistral-3-14b-instruct-2512-absolute-heresy"


# Settings that were previously hard-coded in call_llama(). Values set to None
# use the llama.cpp/server default and are omitted from the request payload.
MISTRAL_24B_SETTINGS = MappingProxyType({
  "temperature": 0,
  "seed": BENCHMARK_SEED,
  "repeat_penalty": 1.15,
  "top_p": None,
  "top_k": None,
  "min_p": None,
  "thinking": "off",
  "chat_template": "built-in",
  "jinja": True,
  "context": 8192,
  "user_prompt_only": False,
  "stream": False
})


QWEN38_27B_SETTINGS = MappingProxyType({
    "temperature": 0,
    "seed": BENCHMARK_SEED,
    "repeat_penalty": 1.15,
    "top_p": None,
    "top_k": None,
    "min_p": None,
    "thinking": "off",
    "chat_template": "built-in",
    "jinja": True,
    "context": 8192,
    "user_prompt_only": True,
    "stream": False,
})


class LLMError(RuntimeError):
    pass


def get_model_settings(model: str | None = None) -> dict[str, object]:
    """Return a copy of the benchmark settings for the selected model."""
    model = model or os.environ.get("H3_LLM_MODEL", DEFAULT_MODEL)
    profile = (
        QWEN38_27B_SETTINGS
        if "qwen" in model.casefold()
        else MISTRAL_24B_SETTINGS
    )
    settings = dict(profile)
    settings["model"] = model
    settings["timeout"] = float(os.environ.get("H3_LLM_TIMEOUT", "300"))
    return settings


def _strip_trailing_commas(text: str) -> str:
    """Match minimax.parse_llm_json_content's trailing-comma recovery."""
    cleaned = []
    index = 0
    in_string = False
    escaped = False
    while index < len(text):
        char = text[index]
        if in_string:
            cleaned.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            cleaned.append(char)
            index += 1
            continue
        if char == ",":
            next_index = index + 1
            while next_index < len(text) and text[next_index].isspace():
                next_index += 1
            if next_index < len(text) and text[next_index] in "}]":
                index += 1
                continue
        cleaned.append(char)
        index += 1
    return "".join(cleaned)


def _find_json_segment(text: str) -> str | None:
    """Find the first balanced JSON object or array."""
    for start_index, start_char in enumerate(text):
        if start_char not in "[{":
            continue
        stack = []
        in_string = False
        escaped = False
        for index in range(start_index, len(text)):
            char = text[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
                continue
            if char in "[{":
                stack.append(char)
            elif char in "]}":
                if not stack:
                    break
                expected = "]" if stack[-1] == "[" else "}"
                if char != expected:
                    break
                stack.pop()
                if not stack:
                    return text[start_index:index + 1]
    return None


def _parse_json_with_local_fixer(content: str) -> dict:
    """Local equivalent of minimax.parse_llm_json_content for this harness.

    The benchmark environment does not include minimax.py's application
    dependencies, so retain the parser's deterministic JSON recovery here.
    """
    if not isinstance(content, str):
        raise TypeError("LLM response content must be text.")
    candidate = content.strip()
    if candidate.startswith("```") and candidate.endswith("```"):
        first_newline = candidate.find("\n")
        if first_newline != -1:
            candidate = candidate[first_newline + 1:-3].strip()

    candidates = [candidate, _strip_trailing_commas(candidate)]
    segment = _find_json_segment(candidate)
    if segment is not None:
        candidates.extend([segment, _strip_trailing_commas(segment)])
    last_error = None
    for candidate_text in candidates:
        try:
            value = json.loads(candidate_text)
        except json.JSONDecodeError as exc:
            last_error = exc
            continue
        if isinstance(value, dict):
            return value
        last_error = TypeError(
            f"Expected JSON object, got: {type(value).__name__}"
        )
    if last_error is not None:
        raise last_error
    raise json.JSONDecodeError("Invalid JSON", candidate, 0)


def _parse_json_with_fixer(content: str) -> dict:
    """Use minimax's JSON fixer when importable, otherwise use its local twin."""
    try:
        from minimax import parse_llm_json_content
    except (ImportError, ModuleNotFoundError):
        return _parse_json_with_local_fixer(content)

    value = parse_llm_json_content(content, repair_on_failure=True)
    if not isinstance(value, dict):
        raise TypeError(f"Expected JSON object, got: {type(value).__name__}")
    return value


def _extract_json(text: str) -> dict:
    text = text.strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        # Only malformed JSON is sent through the minimax-compatible fixer.
        try:
            return _parse_json_with_fixer(text)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise LLMError(f"Invalid JSON from model: {text!r}") from exc

    if not isinstance(value, dict):
        raise LLMError(f"Expected JSON object, got: {type(value).__name__}")
    return value


def _write_prompt_history_record(history_file, messages, metadata):
    """Write one prompt-history record in minimax.py's readable format."""
    separator = "=" * 72
    content_blocks = []
    record_messages = []
    for message in messages or []:
        if not isinstance(message, dict):
            record_messages.append(message)
            continue
        record_message = dict(message)
        for field in ("content", "reasoning_content", "reasoning", "reasoning_text", "thinking"):
            content = record_message.get(field)
            if isinstance(content, str):
                content_index = len(content_blocks)
                content_blocks.append(content)
                record_message[field] = {
                    "__prompt_history_content__": content_index,
                    "length": len(content),
                }
        record_messages.append(record_message)

    history_file.write(separator + "\n")
    json.dump(
        {"metadata": metadata, "messages": record_messages},
        history_file,
        ensure_ascii=False,
        indent=2,
    )
    history_file.write("\n")
    for content_index, content in enumerate(content_blocks):
        history_file.write(
            f"<<<PROMPT_HISTORY_CONTENT {content_index} "
            f"LENGTH {len(content)}>>>\n"
        )
        history_file.write(content)
        if not content.endswith("\n"):
            history_file.write("\n")
        history_file.write(
            f"<<<END_PROMPT_HISTORY_CONTENT {content_index}>>>\n"
        )


def _reset_prompt_history(path=PROMPT_HISTORY_FILE):
    """Clear prompt history once before a benchmark run starts."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as history_file:
        history_file.write("[]\n")
    with open(os.path.splitext(path)[0] + ".jsonl", "w", encoding="utf-8"):
        pass


def _append_prompt_history(messages, path=PROMPT_HISTORY_FILE, metadata=None):
    """Append one outgoing prompt using minimax.py's history format."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    with PROMPT_HISTORY_LOCK:
        record_metadata = {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            **(metadata or {}),
        }
        descriptor, temporary_path = tempfile.mkstemp(
            prefix=".prompt_history_",
            suffix=".tmp",
            dir=directory,
            text=True,
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as history_file:
                if os.path.exists(path) and os.path.getsize(path):
                    with open(path, "r", encoding="utf-8", newline="") as existing_history:
                        existing_content = existing_history.read()
                    if existing_content.strip() != "[]":
                        history_file.write(existing_content)
                _write_prompt_history_record(
                    history_file,
                    messages,
                    record_metadata,
                )
                history_file.flush()
                os.fsync(history_file.fileno())
            os.replace(temporary_path, path)
            with open(os.path.splitext(path)[0] + ".jsonl", "a", encoding="utf-8") as jsonl:
                jsonl.write(json.dumps({
                    "metadata": record_metadata, "messages": messages,
                }, ensure_ascii=False) + "\n")
        finally:
            if os.path.exists(temporary_path):
                os.remove(temporary_path)


def _log_prompt(messages, *, model, url):
    """Reset history for the first call, then append each outgoing prompt."""
    global _PROMPT_HISTORY_RESET
    with PROMPT_HISTORY_LOCK:
        if not _PROMPT_HISTORY_RESET:
            _reset_prompt_history(PROMPT_HISTORY_FILE)
            _PROMPT_HISTORY_RESET = True
    _append_prompt_history(
        messages,
        path=PROMPT_HISTORY_FILE,
        metadata={"model": model, "url": url, "entry_type": "request"},
    )


def call_llama(messages: list[dict[str, str]], url: str | None = None) -> dict:
    url = url or os.environ.get("H3_LLM_URL", DEFAULT_URL)
    settings = get_model_settings()

    payload = {
        "model": settings["model"],
        "messages": messages,
        "temperature": settings["temperature"],
        "seed": settings["seed"],
        "stream": settings["stream"],
        "max_tokens": 512,
    }
    for parameter in ("repeat_penalty", "top_p", "top_k", "min_p"):
        value = settings[parameter]
        if value is not None:
            payload[parameter] = value

    # Qwen's built-in Jinja template reads this standard llama.cpp option.
    # The --jinja flag and context size are server launch settings, so they
    # remain in the profile rather than being sent as chat-completion fields.
    if settings["thinking"] in (False, "off"):
        payload["chat_template_kwargs"] = {"enable_thinking": False}

    _log_prompt(messages, model=str(settings["model"]), url=url)

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=settings["timeout"]) as response:
            body = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise LLMError(f"llama.cpp request failed: {exc}") from exc

    try:
        choice = body["choices"][0]
        message = choice["message"]
        _append_prompt_history(
            [{"role": "assistant", **message}],
            path=PROMPT_HISTORY_FILE,
            metadata={
                "model": str(settings["model"]), "url": url,
                "entry_type": "response", "finish_reason": choice.get("finish_reason"),
                "reasoning_returned": any(bool(message.get(field)) for field in (
                    "reasoning_content", "reasoning", "reasoning_text", "thinking"
                )),
                **{key: body[key] for key in ("id", "usage", "timings") if key in body},
            },
        )
        text = message["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError(f"Unexpected endpoint response: {body!r}") from exc

    return _extract_json(text)


def normalize_result(raw: dict) -> tuple[bool, str]:
    if "valid" not in raw or "issue" not in raw:
        raise LLMError(f"Missing valid/issue fields: {raw!r}")

    valid = raw["valid"]
    issue = raw["issue"]

    if not isinstance(valid, bool):
        raise LLMError(f"'valid' must be boolean: {raw!r}")
    if not isinstance(issue, str):
        raise LLMError(f"'issue' must be a string: {raw!r}")

    return valid, issue.strip()
