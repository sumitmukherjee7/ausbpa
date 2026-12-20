"""A small chat client for OpenAI-compatible endpoints (Groq and Google Gemini).

- One code path for both providers: the ``openai`` SDK with a different ``base_url``.
- Temperature 0 and a disk cache keyed by the full request, so re-running an evaluation
  replays earlier answers without spending free-tier quota (and works offline).
- Rate limits: a minimum gap between calls per provider. On HTTP 429 a *daily* quota
  error moves straight to the next configured key; a per-minute limit waits for the
  delay the provider suggests and retries. 5xx overloads get a few spaced retries. When
  every key is exhausted, ``QuotaExhausted`` is raised.
- Usage counts every request sent, including ones the provider rejected (HTTP 400 on a
  tool call), so quota spend is not undercounted.
- Assistant messages are replayed exactly as the provider sent them (minus fields the
  other side rejects). Gemini 3 needs this: tool calls carry a ``thought_signature`` that
  must come back on the next turn.

API keys are read from the environment or from the repository's ``.env`` file; they are
never logged or written to the cache. Extra keys can be listed, comma-separated, in
``<KEY_ENV>S`` (e.g. ``GEMINI_API_KEYS``): when one key's quota is used up, the client moves
on to the next one and retries the request.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class Provider:
    base_url: str
    key_env: str
    default_model: str
    min_interval_s: float  # simple client-side pacing for free-tier request limits


PROVIDERS = {
    "groq": Provider("https://api.groq.com/openai/v1", "GROQ_API_KEY",
                     "openai/gpt-oss-120b", 2.0),
    "gemini": Provider("https://generativelanguage.googleapis.com/v1beta/openai/",
                       "GEMINI_API_KEY", "gemini-3.5-flash", 6.5),
}

# fields of an assistant message that may be sent back to the provider
_REPLAY_FIELDS = ("role", "content", "tool_calls")


class LLMError(RuntimeError):
    pass


class QuotaExhausted(LLMError):
    """The provider kept refusing requests after retries (e.g. the daily quota is used up)."""


class ToolCallRejected(LLMError):
    """The provider refused the model's own tool call (Groq validates arguments against the
    schema server-side). The agent can show the model the error and let it try again."""


def load_dotenv(path: Path = REPO_ROOT / ".env") -> None:
    """Minimal .env reader: KEY=VALUE lines; existing environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def api_keys(key_env: str) -> list[str]:
    """Keys from ``<key_env>`` then ``<key_env>S``, in order, without duplicates. Either
    variable may hold a comma-separated list."""
    load_dotenv()
    keys = os.environ.get(key_env, "").split(",") + os.environ.get(key_env + "S", "").split(",")
    out: list[str] = []
    for k in (k.strip().strip("\"'") for k in keys):
        if k and k not in out:
            out.append(k)
    return out


def llm_cache_dir() -> Path:
    default = Path.home() / ".cache" / "ausbpa" / "llm"
    path = Path(os.environ.get("AUSBPA_LLM_CACHE_DIR", default))
    path.mkdir(parents=True, exist_ok=True)
    return path


@dataclass
class Reply:
    message: dict[str, Any]  # assistant message, ready to append to the conversation
    usage: dict[str, int]
    latency_s: float
    cached: bool

    @property
    def content(self) -> str:
        return self.message.get("content") or ""

    @property
    def tool_calls(self) -> list[dict[str, Any]]:
        return self.message.get("tool_calls") or []


@dataclass
class Usage:
    calls: int = 0  # every request answered from the cache or sent to the provider
    cached_calls: int = 0
    rejected_calls: int = 0  # sent, but refused by the provider (no reply, no tokens)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_s: float = 0.0
    by_call: list[dict] = field(default_factory=list)

    def add(self, reply: Reply) -> None:
        self.calls += 1
        self.cached_calls += reply.cached
        self.prompt_tokens += reply.usage.get("prompt_tokens", 0)
        self.completion_tokens += reply.usage.get("completion_tokens", 0)
        self.latency_s += reply.latency_s
        self.by_call.append({**reply.usage, "cached": reply.cached,
                             "latency_s": round(reply.latency_s, 2)})

    def add_rejected(self, latency_s: float) -> None:
        self.calls += 1
        self.rejected_calls += 1
        self.latency_s += latency_s
        self.by_call.append({"rejected": True, "latency_s": round(latency_s, 2)})


RATE_LIMIT_RETRIES = 4  # per-minute 429s on one key before moving to the next key
SERVER_ERROR_RETRIES = 3
_DAILY = ("perday", "per day", "requests per day", "(rpd)")


def _is_daily_quota(exc: Exception) -> bool:
    text = (str(exc) + " " + json.dumps(getattr(exc, "body", None), default=str)).lower()
    return any(marker in text for marker in _DAILY)


def _retry_delay(exc: Exception, default: float = 20.0) -> float:
    """The wait the provider suggests (header or body), capped at 65 s."""
    response = getattr(exc, "response", None)
    header = response.headers.get("retry-after") if response is not None else None
    text = str(exc) + " " + json.dumps(getattr(exc, "body", None), default=str)
    m = re.search(r'retryDelay"?:\s*"?(\d+(?:\.\d+)?)s', text) or re.search(
        r"try again in (?:(\d+)m)?(\d+(?:\.\d+)?)s", text)
    if header and header.replace(".", "", 1).isdigit():
        delay = float(header)
    elif m and m.re.pattern.startswith("try"):
        delay = 60 * float(m.group(1) or 0) + float(m.group(2))
    elif m:
        delay = float(m.group(1))
    else:
        delay = default
    return min(max(delay, 1.0), 65.0)


_last_call: dict[str, float] = {}
_pace_lock = threading.Lock()


def _pace(provider: str, min_interval: float) -> None:
    with _pace_lock:
        wait = _last_call.get(provider, 0.0) + min_interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_call[provider] = time.monotonic()


def _clean_message(msg: dict[str, Any]) -> dict[str, Any]:
    out = {k: msg[k] for k in _REPLAY_FIELDS if msg.get(k) is not None}
    out.setdefault("content", None)
    if out.get("tool_calls"):
        out["tool_calls"] = [
            {k: v for k, v in tc.items() if k in ("id", "type", "function", "extra_content")}
            for tc in out["tool_calls"]
        ]
    return out


class LLM:
    def __init__(self, provider: str = "groq", model: str | None = None,
                 temperature: float = 0.0, use_cache: bool = True, max_retries: int = 2):
        # max_retries is the SDK's own quick retry (connection errors, brief 429/5xx);
        # longer waits and key rotation are handled in chat()
        if provider not in PROVIDERS:
            raise ValueError(f"unknown provider {provider!r}; choose from {list(PROVIDERS)}")
        self.provider = provider
        self.spec = PROVIDERS[provider]
        self.model = model or self.spec.default_model
        self.temperature = temperature
        self.use_cache = use_cache
        self.max_retries = max_retries
        self.usage = Usage()
        self._client = None
        self._key_index = 0

    @property
    def name(self) -> str:
        return f"{self.provider}:{self.model}"

    def _get_client(self):
        if self._client is None:
            from openai import OpenAI

            keys = api_keys(self.spec.key_env)
            if not keys:
                raise LLMError(f"{self.spec.key_env} is not set (put it in .env)")
            self._client = OpenAI(api_key=keys[self._key_index % len(keys)],
                                  base_url=self.spec.base_url,
                                  max_retries=self.max_retries, timeout=180)
        return self._client

    def _next_key(self) -> bool:
        """Switch to the next configured key; False if every key has been tried."""
        if self._key_index + 1 >= len(api_keys(self.spec.key_env)):
            return False
        self._key_index += 1
        self._client = None
        return True

    def _key(self, request: dict) -> str:
        blob = json.dumps({"provider": self.provider, **request}, sort_keys=True,
                          separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(blob.encode()).hexdigest()

    def chat(self, messages: list[dict], tools: list[dict] | None = None,
             tool_choice: str | dict | None = None, refresh: bool = False) -> Reply:
        """One chat completion. ``refresh`` skips the cache lookup (the new reply is still
        cached), used to resample a request whose cached reply was unusable."""
        request: dict[str, Any] = {"model": self.model, "temperature": self.temperature,
                                   "messages": messages}
        if tools:
            request["tools"] = tools
            if tool_choice is not None:
                request["tool_choice"] = tool_choice
        key = self._key(request)
        path = llm_cache_dir() / f"{key}.json"
        if self.use_cache and not refresh and path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            reply = Reply(data["message"], data["usage"], data["latency_s"], cached=True)
            self.usage.add(reply)
            return reply

        import openai

        minute_retries = server_retries = 0
        while True:
            client = self._get_client()
            _pace(self.provider, self.spec.min_interval_s)
            start = time.monotonic()
            try:
                resp = client.chat.completions.create(**request)
                break
            except openai.RateLimitError as exc:
                if not _is_daily_quota(exc) and minute_retries < RATE_LIMIT_RETRIES:
                    minute_retries += 1
                    time.sleep(_retry_delay(exc))
                    continue
                if self._next_key():
                    minute_retries = 0
                    continue
                raise QuotaExhausted(f"{self.name}: rate limit or quota exhausted on every "
                                     f"configured key ({exc})") from exc
            except openai.BadRequestError as exc:
                self.usage.add_rejected(time.monotonic() - start)
                text = str(exc)
                low = text.lower()
                if (getattr(exc, "code", None) == "tool_use_failed" or "tool call" in low
                        or "did not call a tool" in low):
                    raise ToolCallRejected(text) from exc
                raise LLMError(f"{self.name}: {exc}") from exc
            except openai.InternalServerError as exc:
                if server_retries < SERVER_ERROR_RETRIES:
                    server_retries += 1
                    time.sleep(10.0 * server_retries)
                    continue
                raise LLMError(f"{self.name}: {exc}") from exc
            except openai.APIError as exc:
                raise LLMError(f"{self.name}: {exc}") from exc
        latency = time.monotonic() - start
        if not resp.choices:
            raise LLMError(f"{self.name}: empty response")
        message = _clean_message(resp.choices[0].message.model_dump(exclude_none=True))
        usage = {"prompt_tokens": getattr(resp.usage, "prompt_tokens", 0) or 0,
                 "completion_tokens": getattr(resp.usage, "completion_tokens", 0) or 0}
        if self.use_cache:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"model": self.name, "message": message, "usage": usage,
                                       "latency_s": latency}, ensure_ascii=False),
                           encoding="utf-8")
            tmp.replace(path)
        reply = Reply(message, usage, latency, cached=False)
        self.usage.add(reply)
        return reply
