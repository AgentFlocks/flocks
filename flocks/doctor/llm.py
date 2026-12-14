"""The model ``flocks doctor --ai`` talks to, called with the standard library only.

It is the installation's own default model: ``default_models.llm`` in
flocks.json (else ``model``, else the first provider with a key), that
provider's base URL and the key .secret.json keeps for it.  FLOCKS_DOCTOR_MODEL,
FLOCKS_DOCTOR_BASE_URL, FLOCKS_DOCTOR_API_KEY and FLOCKS_DOCTOR_API name one
outright, for an installation whose configuration is what is broken.  No SDK:
the runtime may be the very thing that does not import.
"""

from __future__ import annotations

import json
import os
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

OPENAI = "openai"  # chat/completions with tools: OpenAI and every compatible service
ANTHROPIC = "anthropic"  # /v1/messages

REQUEST_TIMEOUT_SECONDS = 180
RETRIES = 2
MAX_OUTPUT_TOKENS = 4096
CONFIG_FILE_NAMES = ("flocks.json", "flocks.jsonc", "config.json")
# The SDK a provider is spoken to with, as the catalog names it, and the API that is.
_OPENAI_SDKS = {
    "@ai-sdk/openai", "@ai-sdk/openai-compatible", "@ai-sdk/xai", "@ai-sdk/deepseek",
    "@ai-sdk/groq", "@ai-sdk/mistral", "@ai-sdk/togetherai", "@ai-sdk/deepinfra",
    "@ai-sdk/cerebras", "@ai-sdk/perplexity", "@ai-sdk/fireworks", "@openrouter/ai-sdk-provider",
}


class ModelUnavailable(Exception):
    """No model can be spoken to; the message says what to set, in the person's words."""


class ModelError(Exception):
    """A request to the model failed; the message is shown as it is."""


@dataclass
class ModelEndpoint:
    provider: str
    model: str
    api: str
    base_url: str
    api_key: str = field(repr=False)

    def describe(self) -> str:
        host = urllib.parse.urlsplit(self.base_url).hostname or self.base_url
        return f"{self.provider}/{self.model}（{host}）"


def load_jsonc(text: str) -> Any:
    """JSON with ``//`` and ``/* */`` comments and trailing commas, as flocks.json is written."""
    out = []
    index, length = 0, len(text)
    in_string = False
    while index < length:
        char = text[index]
        if in_string:
            out.append(char)
            if char == "\\" and index + 1 < length:
                out.append(text[index + 1])
                index += 2
                continue
            if char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            out.append(char)
            index += 1
            continue
        if text.startswith("//", index):
            end = text.find("\n", index)
            index = length if end < 0 else end
            continue
        if text.startswith("/*", index):
            end = text.find("*/", index + 2)
            index = length if end < 0 else end + 2
            continue
        out.append(char)
        index += 1
    cleaned = re.sub(r",(\s*[}\]])", r"\1", "".join(out))
    return json.loads(cleaned)


def _read_secrets(path: Path) -> tuple[dict, bool]:
    """.secret.json with its sealed values opened; True when some did not open.

    A sealed value opens through the edition's codec (the enterprise core): the
    runtime is imported for it only when there is one to open.
    """
    secrets = _read_json(path)
    sealed = [value for value in secrets.values() if isinstance(value, str) and value.startswith("enc:v1:")]
    if not sealed:
        return secrets, False
    try:
        from flocks.security.sealed import open_values

        opened = open_values(sealed)
    except Exception:  # noqa: BLE001 - the runtime is what may not import
        opened = {}
    out = {
        key: (opened.get(value) if isinstance(value, str) and value in sealed else value)
        for key, value in secrets.items()
    }
    return {key: value for key, value in out.items() if value is not None}, any(
        opened.get(value) is None for value in sealed
    )


def _read_json(path: Path, *, jsonc: bool = False) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        data = load_jsonc(text) if jsonc else json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _catalog() -> dict:
    return _read_json(Path(__file__).resolve().parents[1] / "provider" / "catalog.json")


def _config(config_dir: Path) -> dict:
    for name in CONFIG_FILE_NAMES:
        path = config_dir / name
        if path.is_file():
            return _read_json(path, jsonc=True)
    return {}


def _unreadable_config(config_dir: Path) -> str:
    """Why the configuration the model is named in cannot be read, or ``""``: a broken
    flocks.json is itself a reason the service does not start."""
    for name in CONFIG_FILE_NAMES:
        path = config_dir / name
        if not path.is_file():
            continue
        try:
            data = load_jsonc(path.read_text(encoding="utf-8"))
        except OSError as exc:
            return f"{name} 读不了（{exc.strerror or exc}）"
        except ValueError as exc:
            return f"{name} 解析不了（{exc}）"
        return "" if isinstance(data, dict) else f"{name} 不是一个 JSON 对象"
    return ""


def _resolve_refs(value: str, secrets: dict, env) -> str:
    """``{secret:ID}`` and ``{env:VAR}`` as the runtime resolves them (Config.replace_*_refs); *env*
    is the environment the endpoint is resolved in (the doctor keeps its own settings out of
    the process's while it runs)."""
    def lookup(name: str) -> str:
        found = env.get(name)
        if found is None and os.name == "nt":  # Windows names are not case-sensitive, a plain dict is
            found = next((value for key, value in env.items() if key.upper() == name.upper()), None)
        return str(found or "")

    value = re.sub(r"\{env:([^}]+)\}", lambda match: lookup(match.group(1)), value)
    return re.sub(r"\{secret:([^}]+)\}", lambda match: str(secrets.get(match.group(1)) or ""), value)


def _api_for(sdk: str) -> Optional[str]:
    if sdk == "@ai-sdk/anthropic":
        return ANTHROPIC
    if sdk in _OPENAI_SDKS or sdk == "@ai-sdk/google":
        return OPENAI  # Gemini answers the OpenAI protocol under /openai
    return None


def resolve_endpoint(config_dir: Path, environ: Optional[dict] = None) -> ModelEndpoint:
    """The model to talk to, or :class:`ModelUnavailable` saying what to set."""
    env = os.environ if environ is None else environ
    explicit_model = (env.get("FLOCKS_DOCTOR_MODEL") or "").strip()
    explicit_url = (env.get("FLOCKS_DOCTOR_BASE_URL") or "").strip()
    explicit_key = (env.get("FLOCKS_DOCTOR_API_KEY") or "").strip()
    if explicit_model and explicit_url:
        if not explicit_key:
            raise ModelUnavailable("设了 FLOCKS_DOCTOR_MODEL 和 FLOCKS_DOCTOR_BASE_URL，还要设 FLOCKS_DOCTOR_API_KEY")
        api = (env.get("FLOCKS_DOCTOR_API") or OPENAI).strip().lower()
        if api not in (OPENAI, ANTHROPIC):
            raise ModelUnavailable("FLOCKS_DOCTOR_API 只能是 openai 或 anthropic")
        provider, _, model = explicit_model.rpartition("/")
        return ModelEndpoint(provider or "custom", model, api, explicit_url.rstrip("/"), explicit_key)

    config = _config(config_dir)
    secrets, unopened = _read_secrets(config_dir / ".secret.json")
    catalog = _catalog()
    providers = config.get("provider") if isinstance(config.get("provider"), dict) else {}

    candidates: list[tuple[str, str]] = []
    if explicit_model:
        provider, _, model = explicit_model.partition("/")
        if model:
            candidates.append((provider, model))
    defaults = config.get("default_models") if isinstance(config.get("default_models"), dict) else {}
    llm = defaults.get("llm") if isinstance(defaults.get("llm"), dict) else {}
    if llm.get("provider_id") and llm.get("model_id"):
        candidates.append((str(llm["provider_id"]), str(llm["model_id"])))
    if isinstance(config.get("model"), str) and "/" in config["model"]:
        provider, _, model = config["model"].partition("/")
        candidates.append((provider, model))
    for provider_id, entry in providers.items():
        models = (entry or {}).get("models") if isinstance(entry, dict) else None
        if isinstance(models, dict) and models:
            candidates.append((provider_id, next(iter(models))))
    if not candidates:
        broken = _unreadable_config(config_dir)
        if broken:
            raise ModelUnavailable(
                f"{broken}，读不到配好的模型：先改正这个文件，或者设置 FLOCKS_DOCTOR_MODEL、"
                "FLOCKS_DOCTOR_BASE_URL、FLOCKS_DOCTOR_API_KEY 指一个 OpenAI 兼容的接口再运行"
            )
        raise ModelUnavailable(
            "这份安装还没有配模型：在页面的「模型」里配一个默认模型；或者设置 FLOCKS_DOCTOR_MODEL、"
            "FLOCKS_DOCTOR_BASE_URL、FLOCKS_DOCTOR_API_KEY 指一个 OpenAI 兼容的接口"
        )

    problems = []
    for provider_id, model in candidates:
        entry = providers.get(provider_id) if isinstance(providers.get(provider_id), dict) else {}
        listed = catalog.get(provider_id) if isinstance(catalog.get(provider_id), dict) else {}
        options = entry.get("options") if isinstance(entry.get("options"), dict) else {}
        sdk = str(entry.get("npm") or listed.get("npm") or "")
        if not sdk and provider_id.startswith("openai-compatible"):
            sdk = "@ai-sdk/openai-compatible"
        api = _api_for(sdk)
        if api is None:
            problems.append(f"{provider_id} 的接口（{sdk or '不明'}）doctor 还不会直接调")
            continue
        base_url = str(options.get("baseURL") or options.get("base_url") or listed.get("default_base_url") or "")
        base_url = _resolve_refs(base_url, secrets, env).rstrip("/")
        if sdk == "@ai-sdk/google" and not base_url.endswith("/openai"):
            base_url += "/openai"
        key = _resolve_refs(str(options.get("apiKey") or options.get("api_key") or ""), secrets, env)
        key = key or str(secrets.get(f"{provider_id}_llm_key") or secrets.get(f"{provider_id}_api_key") or "")
        if not key:
            for name in listed.get("env_vars") or []:
                if isinstance(name, str) and env.get(name) and not name.endswith("_ENDPOINT"):
                    key = env[name]
                    break
        if not base_url or not key:
            missing = "接口地址" if not base_url else "密钥"
            if key == "" and unopened:
                missing += "（密钥加密存放，企业版核心没在跑时解不开）"
            problems.append(f"{provider_id} 缺{missing}")
            continue
        return ModelEndpoint(provider_id, model, api, base_url, key)
    raise ModelUnavailable(
        "配好的模型用不了（" + "；".join(problems) + "）：在页面的「模型」里检查，或者设置 FLOCKS_DOCTOR_MODEL、"
        "FLOCKS_DOCTOR_BASE_URL、FLOCKS_DOCTOR_API_KEY 指一个 OpenAI 兼容的接口"
    )


# ------------------------------------------------------------------ #
# Talking to it
# ------------------------------------------------------------------ #


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class Reply:
    text: str
    tool_calls: list[ToolCall]


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi  # in the venv when it is whole; the system's roots otherwise

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is not followed: urllib would take the key along to wherever it points."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102 - urllib's signature
        target = urllib.parse.urlsplit(urllib.parse.urljoin(req.full_url, newurl))
        if fp is not None:
            fp.close()
        raise ModelError(
            f"模型接口返回 HTTP {code}，要转到 {target.scheme}://{target.hostname or '?'}；doctor 不跟着转"
            "（密钥和诊断内容只发给配好的地址）：检查接口地址是不是写对了，比如少了 /v1 或者 http 写成了 https"
        )


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=_ssl_context()))


def _post(url: str, headers: dict, payload: dict) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last = ""
    opener = _opener()
    for attempt in range(RETRIES + 1):
        request = urllib.request.Request(url, data=data, method="POST",
                                         headers={"Content-Type": "application/json", **headers})
        try:
            with opener.open(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                return json.loads(response.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            body = exc.read(2000).decode("utf-8", "replace") if exc.fp else ""
            last = f"模型接口返回 HTTP {exc.code}：{body.strip()[:300]}"
            if exc.code not in (408, 429, 500, 502, 503, 504):
                raise ModelError(last) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            last = f"连不上模型接口：{getattr(exc, 'reason', exc)}"
        except ValueError as exc:
            raise ModelError(f"模型接口的回答不是 JSON：{exc}") from exc
        if attempt < RETRIES:
            time.sleep(2 * (attempt + 1))
    raise ModelError(last)


# As the runtime's OpenAI provider tells them (flocks/provider/sdk/openai.py): reasoning
# models take max_completion_tokens and refuse max_tokens.
_REASONING_MODEL_PREFIXES = ("o1", "o3", "o4", "gpt-5")


def _is_reasoning_model(model_id: str) -> bool:
    lowered = (model_id or "").lower().rsplit("/", 1)[-1]
    return any(lowered == prefix or lowered.startswith(prefix + "-") or lowered.startswith(prefix + ".")
               for prefix in _REASONING_MODEL_PREFIXES)


class Chat:
    """One conversation with tools, in whichever protocol the endpoint speaks."""

    def __init__(self, endpoint: ModelEndpoint, system: str, tools: list[dict]) -> None:
        self.endpoint = endpoint
        self.system = system
        self.tools = tools
        self.messages: list[dict] = []

    def add_user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})

    def add_tool_results(self, results: list[tuple[ToolCall, str]]) -> None:
        if self.endpoint.api == ANTHROPIC:
            self.messages.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": call.id, "content": text} for call, text in results
            ]})
        else:
            for call, text in results:
                self.messages.append({"role": "tool", "tool_call_id": call.id, "content": text})

    def send(self) -> Reply:
        if self.endpoint.api == ANTHROPIC:
            return self._send_anthropic()
        return self._send_openai()

    def _send_openai(self) -> Reply:
        payload = {
            "model": self.endpoint.model,
            "messages": [{"role": "system", "content": self.system}, *self.messages],
            "tools": [{"type": "function", "function": tool} for tool in self.tools],
            "tool_choice": "auto",
        }
        # No temperature: reasoning models refuse one, and the service's default does for the rest.
        payload["max_completion_tokens" if _is_reasoning_model(self.endpoint.model) else "max_tokens"] = MAX_OUTPUT_TOKENS
        answer = _post(self.endpoint.base_url + "/chat/completions",
                       {"Authorization": f"Bearer {self.endpoint.api_key}"}, payload)
        try:
            message = answer["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelError(f"模型接口的回答缺少 choices：{json.dumps(answer, ensure_ascii=False)[:300]}") from exc
        calls = []
        for raw in message.get("tool_calls") or []:
            function = raw.get("function") or {}
            calls.append(ToolCall(str(raw.get("id") or f"call_{len(calls)}"), str(function.get("name") or ""),
                                  _arguments(function.get("arguments"))))
        kept: dict = {"role": "assistant", "content": message.get("content") or ""}
        if message.get("tool_calls"):
            kept["tool_calls"] = message["tool_calls"]
        if message.get("reasoning_content"):
            kept["reasoning_content"] = message["reasoning_content"]  # some services want it back
        self.messages.append(kept)
        return Reply(str(message.get("content") or ""), calls)

    def _send_anthropic(self) -> Reply:
        base = self.endpoint.base_url
        url = base + ("/messages" if base.endswith("/v1") else "/v1/messages")
        payload = {
            "model": self.endpoint.model,
            "system": self.system,
            "messages": self.messages,
            "tools": [{"name": tool["name"], "description": tool["description"], "input_schema": tool["parameters"]}
                      for tool in self.tools],
            "max_tokens": MAX_OUTPUT_TOKENS,
        }
        headers = {"x-api-key": self.endpoint.api_key, "anthropic-version": "2023-06-01"}  # secret-guard: allow (header name)
        answer = _post(url, headers, payload)
        blocks = answer.get("content") if isinstance(answer.get("content"), list) else None
        if blocks is None:
            raise ModelError(f"模型接口的回答缺少 content：{json.dumps(answer, ensure_ascii=False)[:300]}")
        self.messages.append({"role": "assistant", "content": blocks})
        text = "".join(block.get("text", "") for block in blocks if block.get("type") == "text")
        calls = [ToolCall(str(block.get("id")), str(block.get("name")), block.get("input") or {})
                 for block in blocks if block.get("type") == "tool_use"]
        return Reply(text, calls)


def _arguments(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {"_unparsed": str(raw)[:2000]}
    return value if isinstance(value, dict) else {"_value": value}
