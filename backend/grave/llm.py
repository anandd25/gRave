"""Minimal LLM client over httpx: Groq, Anthropic, or any OpenAI-compatible server.

Configuration comes from the environment or backend/.env. Keys are never logged
or returned to the frontend.
"""
import functools
import os
import re
from pathlib import Path

import httpx

# A healthy answer arrives well within this. When a free model is overloaded it can hang
# for minutes instead of saying "busy", so give up early and let the next provider answer.
TIMEOUT = httpx.Timeout(50.0, connect=10.0)
COOLDOWN_SEC = 180  # after a provider times out or is overloaded, try the others first for 3 minutes
_cooldown: dict[str, float] = {}
GROQ_BASE = "https://api.groq.com/openai/v1"
# Groq retired its free Llama models in Aug 2026. If this 404s, the error lists live models.
GROQ_DEFAULT_MODEL = "openai/gpt-oss-120b"
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/openai"
# Google's rolling alias for the current Flash model. If it is ever rejected, the client
# asks the API which models this key can use and switches to a Flash model by itself.
GEMINI_DEFAULT_MODEL = "gemini-flash-latest"
GEMINI_MAX_ANSWER = 8000
_gemini_model: str | None = None  # model picked automatically after a 404
MIN_ANSWER_TOKENS = 2200  # a full plan JSON plus short reasoning
MAX_ANSWER_TOKENS = 6000


class LLMError(RuntimeError):
    """The model could not be reached or returned an error.

    `transient` is True for overloads, rate limits and network trouble: worth trying
    another provider. False for problems a fallback would not fix (bad key, bad request).
    """

    def __init__(self, message: str, transient: bool = False):
        super().__init__(message)
        self.transient = transient


@functools.lru_cache(maxsize=1)
def tls():
    """TLS verification setting for httpx.

    Prefer the operating system's certificate store (via `truststore`). Antivirus
    HTTPS scanning (Kaspersky, ESET, ...) and corporate proxies install their root
    certificate there, but Python's bundled list does not know it. Verification
    stays ON either way.
    """
    try:
        import ssl

        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:
        return True


def load_dotenv() -> None:
    """Read backend/.env. Names are upper-cased so `groq_api=` and `GROQ_API=` both work."""
    env_file = Path(__file__).resolve().parent.parent / ".env"
    if not env_file.is_file():
        return
    for line in env_file.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line.lower().startswith("export "):
            line = line[7:].strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip().strip('"').strip("'")
        if value:
            os.environ.setdefault(key.strip().upper(), value)


def get_configs() -> list[dict]:
    """Every configured provider, in order of preference. The first is the main one;
    the rest are fallbacks used when the main one is overloaded or rate-limited.
    GRAVE_LLM_MODEL only applies to the main provider."""
    load_dotenv()
    env = os.environ.get
    model = env("GRAVE_LLM_MODEL")
    base = env("GRAVE_LLM_BASE_URL")
    if base:  # an explicit OpenAI-compatible server (e.g. local Ollama) is used on its own
        if not model:
            return []  # a local server needs an explicit model name
        return [{"provider": "openai", "key": env("GRAVE_LLM_API_KEY") or "", "model": model, "base": base.rstrip("/")}]

    configs = []
    gemini_key = env("GEMINI_API_KEY") or env("GEMINI_API") or env("GOOGLE_API_KEY")
    if gemini_key:
        configs.append({"provider": "gemini", "key": gemini_key, "model": GEMINI_DEFAULT_MODEL, "base": GEMINI_BASE})
    groq_key = env("GROQ_API_KEY") or env("GROQ_API")
    if groq_key:
        configs.append({"provider": "groq", "key": groq_key, "model": GROQ_DEFAULT_MODEL, "base": GROQ_BASE})
    if env("ANTHROPIC_API_KEY"):
        configs.append({"provider": "anthropic", "key": env("ANTHROPIC_API_KEY"), "model": "claude-sonnet-4-5",
                        "base": "https://api.anthropic.com"})
    if env("OPENAI_API_KEY"):
        configs.append({"provider": "openai", "key": env("OPENAI_API_KEY"), "model": "gpt-4o-mini",
                        "base": "https://api.openai.com/v1"})
    if configs and model:
        configs[0]["model"] = model
    for c in configs:
        if c["provider"] == "gemini" and _gemini_model:
            c["model"] = _gemini_model  # picked automatically after the configured one was rejected
    return configs


def get_config() -> dict | None:
    """The main provider config, or None when no model is configured."""
    configs = get_configs()
    return configs[0] if configs else None


def _tpm_limit() -> int:
    """Tokens-per-minute budget per request. Groq free tier is 8000 for gpt-oss-120b."""
    try:
        return max(2000, int(os.environ.get("GRAVE_LLM_TPM", "8000")))
    except ValueError:
        return 8000


def estimate_tokens(text: str) -> int:
    """Rough, deliberately high token estimate (JSON-heavy text runs ~3 chars/token)."""
    return len(text) // 3 + 20


def _answer_budget(system: str, user: str, cap: int | None = None) -> int:
    room = _tpm_limit() - estimate_tokens(system) - estimate_tokens(user) - 300
    if cap:  # small answers (production cards) skip the plan-sized minimum
        return max(400, min(cap, room))
    return max(MIN_ANSWER_TOKENS, min(MAX_ANSWER_TOKENS, room))


MAX_RATE_WAIT = 45.0  # seconds we are willing to wait for Groq's per-minute window to free up


def _retry_after(r: httpx.Response) -> float | None:
    """Seconds to wait from a 429: the retry-after header, or 'try again in 1m2.5s' in the body."""
    header = r.headers.get("retry-after")
    try:
        if header:
            return float(header)
    except ValueError:
        pass
    m = re.search(r"try again in (?:(\d+)m)?([\d.]+)s", r.text or "")
    if m:
        return int(m.group(1) or 0) * 60 + float(m.group(2))
    m = re.search(r'"retryDelay"\s*:\s*"([\d.]+)s"', r.text or "")  # Gemini
    return float(m.group(1)) if m else None


OVERLOAD_CODES = (500, 502, 503, 504)  # provider busy or briefly down
OVERLOAD_WAITS = (2.0, 5.0)  # seconds between retries when overloaded


def _post(url: str, headers: dict, payload: dict) -> httpx.Response:
    """POST, waiting out short rate limits (429) and brief overloads (5xx) instead of failing."""
    import time

    r = httpx.post(url, headers=headers, json=payload, timeout=TIMEOUT, verify=tls())
    for attempt in range(2):
        if r.status_code == 429:
            wait = _retry_after(r)
            if wait is None or wait > MAX_RATE_WAIT:
                break
        elif r.status_code in OVERLOAD_CODES:
            wait = OVERLOAD_WAITS[attempt]
        else:
            break
        time.sleep(wait + 0.5)
        r = httpx.post(url, headers=headers, json=payload, timeout=TIMEOUT, verify=tls())
    return r


def _tpm_numbers(body: str) -> tuple[int | None, int | None]:
    m = re.search(r"Limit (\d+), Requested (\d+)", body or "")
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def describe() -> dict:
    cfg = get_config()
    if not cfg:
        return {"configured": False, "provider": None, "model": None}
    return {"configured": True, "provider": cfg["provider"], "model": cfg["model"]}


def _available_models(cfg: dict) -> list[str]:
    """Best-effort list of chat models this key can use (OpenAI-compatible /models)."""
    try:
        headers = {"Authorization": f"Bearer {cfg['key']}"} if cfg["key"] else {}
        r = httpx.get(f"{cfg['base']}/models", headers=headers, timeout=10.0, verify=tls())
        r.raise_for_status()
        ids = [str(m.get("id", "")).removeprefix("models/") for m in r.json().get("data", [])]
    except (httpx.HTTPError, ValueError):
        return []
    skip = ("whisper", "orpheus", "guard", "safeguard", "tts", "embed", "image", "audio", "live", "veo", "imagen", "aqa")
    return [i for i in ids if i and not any(s in i.lower() for s in skip)][:12]


def _pick_gemini_model(cfg: dict) -> str | None:
    """A live Flash text model for this key, preferring stable over preview/experimental."""
    live = [m for m in _available_models(cfg) if m.startswith("gemini")]
    def score(m):
        return ("flash" in m, "lite" not in m, "preview" not in m and "exp" not in m)
    live.sort(key=score, reverse=True)
    return next((m for m in live if m != cfg["model"]), None)


def _explain(cfg: dict, e: httpx.HTTPStatusError) -> str:
    code = e.response.status_code
    body = e.response.text[:300]
    if cfg["key"]:
        body = body.replace(cfg["key"], "***")
    if code == 401:
        return f"{cfg['provider']} rejected the API key (401). Check the key in backend/.env."
    if code == 413:
        return (f"{cfg['provider']} said the request is too large for your plan's tokens-per-minute limit. "
                "Try a shorter brief, or set GRAVE_LLM_MODEL=openai/gpt-oss-20b in backend/.env.")
    if code == 429:
        wait = e.response.headers.get("retry-after")
        hint = f" Try again in about {wait}s." if wait else " Wait a minute and try again."
        extra = {
            "groq": " You can also set GRAVE_LLM_MODEL=openai/gpt-oss-20b, which is faster and lighter.",
            "gemini": " The Gemini free tier also has a daily request limit; if it persists, try again tomorrow "
                      "or set GRAVE_LLM_MODEL to a Flash-Lite model.",
        }.get(cfg["provider"], "")
        return f"{cfg['provider']} rate limit reached.{hint}{extra}"
    if code == 404 or (code == 400 and "model" in body.lower()):
        live = _available_models(cfg)
        options = f" Models available to your key: {', '.join(live)}." if live else ""
        return (
            f"{cfg['provider']} cannot use model '{cfg['model']}' ({code}). "
            f"Set GRAVE_LLM_MODEL in backend/.env.{options}"
        )
    if code in OVERLOAD_CODES:
        return f"{cfg['provider']} is overloaded right now ({code}). Spikes are usually short; try again in a minute."
    return f"{cfg['provider']} returned {code}: {body}"


last_used: dict = {}  # provider/model that answered the most recent request


def complete(system: str, user: str, max_answer: int | None = None) -> str:
    """Send one chat request and return the text. `max_answer` caps the reply size (tokens).

    Tries the main provider first; when it is overloaded, rate-limited or unreachable,
    tries the next configured provider (e.g. Gemini, then Groq).
    """
    import time

    configs = get_configs()
    if not configs:
        raise LLMError("No AI model configured. Add a key to backend/.env (see backend/.env.example).")
    # A provider that just timed out or was overloaded goes to the back of the line for a while,
    # so the next beat doesn't wait on it again.
    now = time.time()
    configs.sort(key=lambda c: _cooldown.get(c["provider"], 0) > now)
    failures = []
    for i, cfg in enumerate(configs):
        try:
            text = _complete_with(cfg, system, user, max_answer)
            _cooldown.pop(cfg["provider"], None)
            last_used.clear()
            last_used.update(provider=cfg["provider"], model=cfg["model"], fallback=i > 0,
                             skipped=[f[0] for f in failures])
            return text
        except LLMError as e:
            if not e.transient:
                raise
            _cooldown[cfg["provider"]] = time.time() + COOLDOWN_SEC
            failures.append((cfg["provider"], str(e)))
            if i + 1 < len(configs):
                from . import progress

                progress.report(f"{cfg['provider'].capitalize()} is busy, asking {configs[i + 1]['provider'].capitalize()}")
    if len(failures) == 1:
        raise LLMError(failures[0][1], transient=True)
    raise LLMError("All AI providers are busy right now: " + " | ".join(m for _, m in failures), transient=True)


def _gemini_alternatives(cfg: dict) -> list[str]:
    """Other live Gemini text models to try when the current one is overloaded."""
    live = [m for m in _available_models(cfg) if m.startswith("gemini") and m != cfg["model"]]
    live.sort(key=lambda m: ("flash" in m, "preview" not in m and "exp" not in m), reverse=True)
    return live[:1]  # each try waits ~8 s when overloaded; after one alternative, move on to the next provider


def _complete_with(cfg: dict, system: str, user: str, max_answer: int | None) -> str:
    try:
        if cfg["provider"] == "anthropic":
            r = httpx.post(
                f"{cfg['base']}/v1/messages",
                headers={"x-api-key": cfg["key"], "anthropic-version": "2023-06-01"},
                json={
                    "model": cfg["model"], "max_tokens": 6000, "temperature": 0.8,
                    "system": system, "messages": [{"role": "user", "content": user}],
                },
                timeout=TIMEOUT,
                verify=tls(),
            )
            r.raise_for_status()
            return "".join(b.get("text", "") for b in r.json().get("content", []))

        headers = {"Authorization": f"Bearer {cfg['key']}"} if cfg["key"] else {}
        payload = {
            "model": cfg["model"], "temperature": 0.8,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if cfg["provider"] == "groq":
            # Groq counts the reserved answer tokens toward the per-minute limit, so reserve
            # only what is left after the prompt. JSON mode keeps the plan parseable;
            # gpt-oss models "think" first, so keep that short.
            payload["max_completion_tokens"] = _answer_budget(system, user, max_answer)
            payload["response_format"] = {"type": "json_object"}
            if "gpt-oss" in cfg["model"]:
                payload["reasoning_effort"] = "low"
        elif cfg["provider"] == "gemini":
            # Gemini's OpenAI-compatible endpoint: JSON mode, short "thinking" for speed,
            # and a roomy answer limit (thinking tokens count toward it).
            payload["max_tokens"] = max(max_answer, 3000) if max_answer else GEMINI_MAX_ANSWER
            payload["response_format"] = {"type": "json_object"}
            payload["reasoning_effort"] = "low"
        elif max_answer:
            payload["max_tokens"] = max_answer
        url = f"{cfg['base']}/chat/completions"
        r = _post(url, headers, payload)
        if r.status_code == 404 and cfg["provider"] == "gemini":
            # The model name is retired or unknown: switch to a live Flash model and remember it.
            global _gemini_model
            replacement = _pick_gemini_model(cfg)
            if replacement:
                _gemini_model = cfg["model"] = payload["model"] = replacement
                r = _post(url, headers, payload)
        if r.status_code in OVERLOAD_CODES and cfg["provider"] == "gemini":
            # Still overloaded after retries: another Gemini model often has capacity.
            # Only for this request; the configured model is kept for next time.
            for alt in _gemini_alternatives(cfg):
                payload["model"] = alt
                r = _post(url, headers, payload)
                if r.status_code not in OVERLOAD_CODES:
                    cfg["model"] = alt
                    break
        if r.status_code == 413 and "max_completion_tokens" in payload:
            # Our estimate was off: use Groq's own numbers and retry once.
            limit, requested = _tpm_numbers(r.text)
            if limit and requested:
                smaller = payload["max_completion_tokens"] - (requested - limit) - 200
                if smaller >= min(MIN_ANSWER_TOKENS, max_answer or MIN_ANSWER_TOKENS):
                    payload["max_completion_tokens"] = smaller
                    r = _post(url, headers, payload)
        if r.status_code == 400 and "response_format" in payload:
            # This model may not support JSON mode or reasoning_effort: retry plain.
            for optional in ("response_format", "reasoning_effort"):
                payload.pop(optional, None)
            r = _post(url, headers, payload)
        r.raise_for_status()
        data = r.json()
        if isinstance(data, list):  # some Gemini errors arrive as a one-item list
            data = data[0] if data else {}
        return data["choices"][0]["message"]["content"] or ""
    except httpx.HTTPStatusError as e:
        code = e.response.status_code
        raise LLMError(_explain(cfg, e), transient=code == 429 or code in OVERLOAD_CODES) from None
    except httpx.TimeoutException:
        raise LLMError(f"{cfg['provider']} is very slow right now (no answer in 50s).", transient=True) from None
    except httpx.HTTPError as e:
        if "CERTIFICATE_VERIFY_FAILED" in str(e):
            raise LLMError(
                "Your antivirus or network is inspecting HTTPS and Python does not trust its certificate. "
                "Fix: in backend/, run  .\\.venv\\Scripts\\python.exe -m pip install truststore  then restart the backend."
            ) from None
        raise LLMError(f"Could not reach {cfg['provider']} ({type(e).__name__}).", transient=True) from None
    except (KeyError, IndexError, ValueError):
        raise LLMError("The AI model sent a response I could not read.") from None
