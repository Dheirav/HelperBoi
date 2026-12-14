"""Ollama's /api/chat with native tool calling, in the shape the evaluation runner expects (docs/M2.md).

`OllamaChat.reply(history, tools)` is the same call `ScriptedModel.reply` answers, so the runner does not
change. What it adds over `llm_client.call_ollama` (which only knows /api/generate):

* temperature 0.2 and context length 8192 on every request, because a silent default truncates long prompts
  and the server picks 4096 for an 8 GB card when `num_ctx` is not set. They never vary inside one client,
  because changing `num_ctx` between calls makes Ollama reload the model (18 to 22 s, seen on 2026-12-10).
* tool-result messages sent as `tool_name`, which is the field Ollama documents. The runner's own history
  uses `name`.
* token counts and timings taken from the fields Ollama returns, never estimated.
* a flag on any step whose prompt looks truncated, because Ollama truncates silently (HTTP 200, no log line)
  and the only trace is a `prompt_eval_count` far below what was sent.
* the facts a result needs in order to be reproduced: server version, model digest, quantization, the
  capabilities list, the GPU memory in use before the model was loaded, and the context length the server
  actually loaded.

Failures raise the exceptions in `llm_client`, which the runner records as infrastructure failures and not as
failed tasks.
"""
import json
import subprocess
import time
from dataclasses import dataclass, field

import requests

from modules.llm_client import LLMAPIError, LLMConnectionError, LLMError, LLMTimeoutError
from modules.platform_compat import ollama_endpoint

NUM_CTX = 8192
TEMPERATURE = 0.2

# Normal prompts measured 3.35 and 4.04 characters per token and a truncated one 37.2, so 8 sits well clear of
# both. It rests on three observations (docs/M2.md section 8), so it is a heuristic to revisit on real transcripts.
CHARS_PER_TOKEN_LIMIT = 8.0


@dataclass
class ChatReply:
    """What the runner reads from a model reply. `extra` is kept in the step record for the report."""
    tool: str = None
    args: object = None
    text: str = None
    prompt_tokens: int = None
    completion_tokens: int = None
    seconds: float = None
    extra: dict = field(default_factory=dict)


def to_ollama_messages(history):
    """The runner's history in the shape /api/chat documents: `tool_name` on a tool result, and a `content`
    on every assistant message. A copy, so the caller's history is never changed."""
    out = []
    for m in history:
        m = dict(m)
        if m.get("role") == "tool" and "tool_name" not in m and "name" in m:
            m["tool_name"] = m.pop("name")
        if m.get("role") == "assistant":
            m.setdefault("content", "")
        out.append(m)
    return out


def nvidia_smi_memory():
    """(total, used, free) in MiB, or None when there is no nvidia-smi. Not having a GPU is a fact, not an error."""
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.total,memory.used,memory.free",
                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=20)
        total, used, free = (int(x.strip()) for x in r.stdout.strip().splitlines()[0].split(","))
        return total, used, free
    except Exception:
        return None


def ollama_request(endpoint, method, path, body, timeout):
    """One request to an Ollama server, with its failures turned into the exceptions in `llm_client`. A module
    function so the embedding client (modules/router.py) fails in exactly the same ways as the chat client."""
    try:
        r = requests.request(method, endpoint + path, json=body, timeout=(5, timeout))
    except requests.exceptions.ConnectTimeout as e:
        raise LLMConnectionError(f"Could not connect to Ollama at {endpoint}: {e}") from e
    except requests.exceptions.Timeout as e:
        raise LLMTimeoutError(f"Ollama did not answer {path} within {timeout}s") from e
    except requests.exceptions.RequestException as e:
        raise LLMConnectionError(f"Could not reach Ollama at {endpoint}: {e}") from e
    try:
        data = r.json()
    except ValueError:
        data = None
    if r.status_code >= 400:
        message = data.get("error") if isinstance(data, dict) and data.get("error") else r.text[:300]
        raise LLMAPIError(r.status_code, message)
    if not isinstance(data, dict):
        raise LLMError(f"Ollama's answer to {path} was not a JSON object")
    return data


class OllamaChat:
    def __init__(self, model, endpoint=None, num_ctx=NUM_CTX, temperature=TEMPERATURE, seed=None,
                 request_timeout=150.0, keep_alive="30m", gpu_probe=nvidia_smi_memory):
        self.model = model
        self.endpoint = (endpoint or ollama_endpoint()).rstrip("/")
        self.num_ctx, self.temperature, self.seed = num_ctx, temperature, seed
        # The runner checks its 120 s limit between replies and cannot cut one off, so this is what stops a
        # stuck request. A little above the limit, so a slow but finishing reply is still scored as late.
        self.request_timeout = request_timeout
        self.keep_alive = keep_alive
        self.gpu_probe = gpu_probe

    # ------------------------------------------------------------------ transport

    def options(self):
        opts = {"temperature": self.temperature, "num_ctx": self.num_ctx}
        if self.seed is not None:
            opts["seed"] = self.seed
        return opts

    def _request(self, method, path, body=None, timeout=None):
        return ollama_request(self.endpoint, method, path, body, timeout or self.request_timeout)

    # ------------------------------------------------------------------ the call the runner makes

    def reply(self, history, tools):
        messages = to_ollama_messages(history)
        body = {"model": self.model, "messages": messages, "stream": False,
                "options": self.options(), "keep_alive": self.keep_alive}
        if tools:
            body["tools"] = tools
        started = time.monotonic()
        data = self._request("POST", "/api/chat", body)
        wall = time.monotonic() - started

        message = data.get("message")
        if not isinstance(message, dict):
            raise LLMError("Ollama's reply had no message")
        calls = message.get("tool_calls") or []
        if not isinstance(calls, list):
            raise LLMError("Ollama's tool_calls was not a list")

        total = data.get("total_duration")
        prompt_tokens, completion_tokens = data.get("prompt_eval_count"), data.get("eval_count")
        extra = {"done_reason": data.get("done_reason"),
                 "load_seconds": (data["load_duration"] / 1e9) if isinstance(data.get("load_duration"), int) else None}
        extra.update(self._truncation(messages, tools, prompt_tokens))
        common = dict(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                      seconds=(total / 1e9) if isinstance(total, int) else wall, extra=extra)

        if not calls:
            text = message.get("content") or ""
            # The model generated tokens and the server returned neither text nor a call. Ollama 0.40.21 does
            # this when the model writes a call to a tool that is not in the list (docs/M3.md section 9.1), and it
            # says nothing. Flagged so the record can tell it from a model that has nothing to say.
            if not text.strip() and isinstance(completion_tokens, int) and completion_tokens > 0:
                extra["lost_call"] = True
            return ChatReply(text=text, **common)
        # The runner takes one call per reply. Keep the first and say how many were left unrun, so a reply that
        # asked for two things is visible in the record and not silently half done.
        extra["dropped_calls"] = len(calls) - 1
        first = calls[0] if isinstance(calls[0], dict) else {}
        fn = first.get("function") if isinstance(first.get("function"), dict) else {}
        name = fn.get("name")
        # No `arguments` at all is a normal call to a tool with no arguments. Anything else, including a string,
        # goes on unchanged for the broker's schema check to refuse.
        args = fn["arguments"] if fn.get("arguments") is not None else {}
        return ChatReply(tool=str(name) if name is not None else "", args=args, **common)

    @staticmethod
    def _truncation(messages, tools, prompt_tokens):
        chars = len(json.dumps(messages, ensure_ascii=False)) + len(json.dumps(tools or [], ensure_ascii=False))
        if not isinstance(prompt_tokens, int) or prompt_tokens <= 0:
            return {"prompt_chars": chars, "chars_per_token": None, "suspected_truncation": None}
        ratio = chars / prompt_tokens
        return {"prompt_chars": chars, "chars_per_token": round(ratio, 2), "suspected_truncation": ratio > CHARS_PER_TOKEN_LIMIT}

    # ------------------------------------------------------------------ before a run

    def ensure_ready(self):
        """Refuse early when the run could not be reproduced or could not work: the server is down, the model is
        not pulled, or it does not list tool support. Returns the facts a result record carries."""
        version = self._request("GET", "/api/version", timeout=15).get("version")
        tags = self._request("GET", "/api/tags", timeout=30).get("models") or []
        wanted = self.model if ":" in self.model else self.model + ":latest"
        entry = next((m for m in tags if wanted in (m.get("name"), m.get("model"))), None)
        if entry is None:
            raise LLMAPIError(404, f"model '{self.model}' is not pulled on this server")
        show = self._request("POST", "/api/show", {"model": self.model}, timeout=30)
        caps = show.get("capabilities") or []
        if "tools" not in caps:
            raise LLMError(f"{self.model} does not list tool support (capabilities: {caps})")
        return {"ollama_version": version, "model_digest": entry.get("digest"),
                "quantization": (entry.get("details") or {}).get("quantization_level"), "capabilities": caps}

    def is_loaded(self):
        """Whether the server has this model in memory, with the context length the calls will ask for. A different
        length means another load, so it counts as not loaded."""
        for m in self._request("GET", "/api/ps", timeout=15).get("models") or []:
            if self.model in (m.get("name"), m.get("model")):
                return m.get("context_length") in (None, self.num_ctx)
        return False

    def warm_up(self):
        """An unscored call that loads the model, with the same options as every scored call. Returns how long it
        took, kept apart from the task timings as the protocol says, and what the server actually loaded."""
        started = time.monotonic()
        data = self._request("POST", "/api/chat", {
            "model": self.model, "stream": False, "options": self.options(), "keep_alive": self.keep_alive,
            "messages": [{"role": "user", "content": "Reply with the single word: ready"}]})
        wall = time.monotonic() - started
        loaded = next((m for m in self._request("GET", "/api/ps", timeout=15).get("models") or []
                       if self.model in (m.get("name"), m.get("model"))), {})
        # If the server loaded a different context length from the one asked for, every number after this
        # describes a different experiment, so stop here.
        if loaded.get("context_length") not in (None, self.num_ctx):
            raise LLMError(f"asked for num_ctx {self.num_ctx} but the server loaded {loaded.get('context_length')}")
        return {"seconds": wall, "load_seconds": (data["load_duration"] / 1e9) if isinstance(data.get("load_duration"), int) else None,
                "size_bytes": loaded.get("size"), "size_vram_bytes": loaded.get("size_vram"),
                "context_length": loaded.get("context_length")}

    def start_meta(self, hardware_profile=None, extra=None):
        """Everything to put in each run's `meta` block. The GPU figure is taken before the model is loaded, which
        is what the protocol means by "already in use at the start"."""
        gpu = self.gpu_probe() if self.gpu_probe else None
        facts = self.ensure_ready()
        warm = self.warm_up()
        meta = {"model": self.model, "model_digest": facts["model_digest"], "ollama_version": facts["ollama_version"],
                "hardware_profile": hardware_profile, "quantization": facts["quantization"],
                "capabilities": facts["capabilities"], "num_ctx": self.num_ctx, "temperature": self.temperature,
                "model_seed": self.seed, "keep_alive": self.keep_alive,
                "gpu_memory_used_at_start_mb": gpu[1] if gpu else None, "gpu_memory_total_mb": gpu[0] if gpu else None,
                "warmup": warm}
        meta.update(extra or {})
        return meta
