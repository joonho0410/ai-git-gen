"""AI API를 REST(HTTP) 방식으로 호출한다.

요청 구성 → 전송 → 응답 처리 → 예외 대응 흐름을 한 파일에서 볼 수 있도록
SDK 대신 `requests`로 직접 HTTP 요청을 만든다.

지원하는 요청 형식(provider)
- neito        : 코디세이 네이토 게이트웨이, Anthropic Messages 호환 키
                 POST https://copa.codyssey.kr/v1/messages, x-api-key: <key>
- neito-openai : 코디세이 네이토 게이트웨이, OpenAI 호환 키
                 POST https://copa.codyssey.kr/v1/chat/completions, Authorization: Bearer <key>
- anthropic    : Anthropic 공식 Claude API
                 POST https://api.anthropic.com/v1/messages, x-api-key: <key>
- openai       : 그 밖의 OpenAI 호환 API (AI_BASE_URL로 주소 지정)
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

import requests

DEFAULT_TIMEOUT = 120
API_KEY_ENV_VARS = ("AI_API_KEY", "ANTHROPIC_API_KEY")


@dataclass(frozen=True)
class Provider:
    name: str
    kind: str  # "openai" (Chat Completions) | "anthropic" (Messages)
    base_url: str
    model: str
    max_tokens: int
    effort: str | None  # 기본 effort (None = 보내지 않음)


# 네이토 모델 목록(GET /v1/models): claude-haiku-4, claude-sonnet-4, claude-opus-4-7, claude-opus-4-8,
# gpt-5-mini, gpt-5.4, gpt-5.4-mini, gpt-5.5, gemini-3-flash, gemini-3.1-flash-lite, gemini-3.1-pro
PROVIDERS = {
    "neito": Provider("neito", "anthropic", "https://copa.codyssey.kr", "claude-opus-4-8", 16000, "medium"),
    "neito-openai": Provider("neito-openai", "openai", "https://copa.codyssey.kr/v1", "gpt-5-mini", 4000, None),
    "anthropic": Provider("anthropic", "anthropic", "https://api.anthropic.com", "claude-opus-5-5", 16000, "medium"),
    "openai": Provider("openai", "openai", "https://api.openai.com/v1", "gpt-5-mini", 4000, None),
}

# Anthropic: API 버전 2026-10-21부터 temperature/top_p/top_k는 모든 모델에서 400 오류다.
# 사용자가 --temperature를 지정한 경우에만, 그 값을 받는 이전 버전 헤더로 요청한다.
ANTHROPIC_API_VERSION = "2026-10-21"
ANTHROPIC_LEGACY_API_VERSION = "2023-06-01"
# 서버 측 거절(refusal) 시 다른 모델로 자동 재시도하는 기능을 지원하는 Claude 모델
FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1", "claude-sonnet-5-5"}
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AIClientError(Exception):
    def __init__(self, message: str, hint: str | None = None):
        super().__init__(message)
        self.hint = hint


@dataclass
class AIRequestOptions:
    provider: Provider
    model: str
    max_tokens: int
    base_url: str
    temperature: float | None = None
    effort: str | None = None
    timeout: float = DEFAULT_TIMEOUT


@dataclass
class AIRequest:
    url: str
    headers: dict
    body: dict


@dataclass
class AIResult:
    data: dict
    model: str
    usage: dict = field(default_factory=dict)  # {"input": n, "output": n}


def _first_env(names) -> str:
    return next((os.environ[n].strip() for n in names if os.environ.get(n, "").strip()), "")


def get_api_key() -> str:
    key = _first_env(API_KEY_ENV_VARS)
    if key:
        return key
    raise AIClientError(
        "AI_API_KEY 환경변수가 설정되지 않았습니다.",
        hint=(
            "도구 폴더의 .env 파일에 AI_API_KEY=YOUR_KEY 를 적거나 (cp .env.example .env), "
            '예) export AI_API_KEY="YOUR_KEY" 로 설정하세요. (ANTHROPIC_API_KEY 이름도 인식합니다)'
        ),
    )


def resolve_provider(name: str | None = None) -> Provider:
    """--provider > AI_PROVIDER > 키 모양(sk-ant- 로 시작하면 anthropic) > neito"""
    name = (name or os.environ.get("AI_PROVIDER", "")).strip().lower()
    if not name:
        name = "anthropic" if _first_env(API_KEY_ENV_VARS).startswith("sk-ant-") else "neito"
    if name not in PROVIDERS:
        raise AIClientError(f"알 수 없는 provider: {name}", hint=f"사용 가능: {', '.join(PROVIDERS)}")
    return PROVIDERS[name]


def resolve_base_url(provider: Provider) -> str:
    names = ["AI_BASE_URL"] + (["ANTHROPIC_BASE_URL"] if provider.kind == "anthropic" else [])
    base = (_first_env(names) or provider.base_url).rstrip("/")
    # 전체 경로를 적어도 동작하도록 끝의 엔드포인트 경로는 떼어 낸다.
    for suffix in ("/chat/completions", "/v1/messages"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
    # Messages 형식은 경로에 /v1 을 직접 붙이므로 주소 끝의 /v1 은 뗀다. (…/v1/v1/messages 방지)
    if provider.kind == "anthropic" and base.endswith("/v1"):
        base = base[:-3]
    return base


def endpoint_url(opts: AIRequestOptions) -> str:
    if opts.provider.kind == "anthropic":
        return f"{opts.base_url}/v1/messages"
    return f"{opts.base_url}/chat/completions"


def _json_instruction(schema: dict) -> str:
    return (
        "\n\n[출력 형식]\n"
        "아래 JSON 스키마에 맞는 JSON 객체 하나만 출력하세요. 코드 블록(```), 설명 문장, 주석을 붙이지 마세요.\n"
        + json.dumps(schema, ensure_ascii=False)
    )


def build_request(system: str, user_message: str, schema: dict, opts: AIRequestOptions) -> AIRequest:
    """요청 URL/헤더/바디를 만든다. API Key는 send 직전에 붙인다(dry-run 출력 시 노출 방지)."""
    url = endpoint_url(opts)
    headers = {"content-type": "application/json"}

    if opts.provider.kind == "anthropic":
        headers["anthropic-version"] = (
            ANTHROPIC_API_VERSION if opts.temperature is None else ANTHROPIC_LEGACY_API_VERSION
        )
        body: dict = {
            "model": opts.model,
            "max_tokens": opts.max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user_message}],
            # 구조화된 출력: 응답을 JSON 스키마로 강제
            "output_config": {"format": {"type": "json_schema", "schema": schema}},
        }
        if opts.effort:
            body["output_config"]["effort"] = opts.effort
        if opts.temperature is not None:
            body["temperature"] = opts.temperature
        if opts.model in FALLBACK_MODELS:
            headers["anthropic-beta"] = FALLBACK_BETA
            body["fallbacks"] = "default"
        return AIRequest(url, headers, body)

    # OpenAI Chat Completions 호환 (네이토 등)
    # 게이트웨이마다 response_format(JSON 모드) 지원 여부가 달라, 스키마는 프롬프트로 지시하고
    # 응답 JSON을 프로그램에서 파싱/검증한다.
    body = {
        "model": opts.model,
        "messages": [
            {"role": "system", "content": system + _json_instruction(schema)},
            {"role": "user", "content": user_message},
        ],
        "max_tokens": opts.max_tokens,
    }
    if opts.temperature is not None:
        body["temperature"] = opts.temperature
    if opts.effort:
        body["reasoning_effort"] = opts.effort
    return AIRequest(url, headers, body)


_STATUS_HINTS = {
    400: "요청 형식/파라미터 오류입니다. --model, --temperature, --effort, --max-tokens 값을 확인하세요.",
    401: "API Key가 올바르지 않거나, 키를 발급한 곳과 다른 서버로 요청했습니다. AI_API_KEY와 --provider(AI_PROVIDER)를 확인하세요.",
    402: "결제/크레딧 문제입니다. 키를 발급한 콘솔의 사용량·결제 설정을 확인하세요.",
    403: "이 API Key로는 해당 API/모델을 쓸 수 없습니다. 키 종류(Anthropic 호환 / OpenAI 호환)에 맞는 --provider를 쓰세요. (예: neito ↔ neito-openai)",
    404: "요청 경로나 모델 이름이 잘못되었습니다. AI_BASE_URL, --provider, --model 값을 확인하세요. (네이토 모델 예: claude-opus-4-8, claude-sonnet-4)",
    405: "요청 경로가 이 서버의 API 형식과 맞지 않습니다. --provider 와 AI_BASE_URL 을 확인하세요.",
    413: "요청이 너무 큽니다. --safe-mode의 --max-lines / --max-files 로 diff 크기를 줄이세요.",
    429: "요청 한도(rate limit)를 초과했습니다. 잠시 후 다시 시도하세요.",
    500: "API 서버 내부 오류입니다. 잠시 후 다시 시도하세요.",
    502: "게이트웨이 오류입니다. 모델이 지원하지 않는 파라미터(temperature 등)를 보냈는지 확인하거나 잠시 후 다시 시도하세요.",
    503: "API 서버를 일시적으로 사용할 수 없습니다. 잠시 후 다시 시도하세요.",
    504: "API 처리 시간이 초과되었습니다. diff 크기를 줄이거나 다시 시도하세요.",
    529: "API가 일시적으로 과부하 상태입니다. 잠시 후 다시 시도하세요.",
}


def _error_from_response(resp: requests.Response, opts: AIRequestOptions) -> AIClientError:
    err_type, err_msg = "unknown_error", resp.text[:300].strip() or resp.reason
    try:
        err = resp.json().get("error", {})
        if isinstance(err, dict):
            err_type = err.get("type") or err.get("code") or err_type
            err_msg = err.get("message", err_msg)
        elif isinstance(err, str) and err:
            err_msg = err
    except (ValueError, AttributeError):
        pass
    hint = _STATUS_HINTS.get(resp.status_code, "")
    if opts.temperature is not None and "temperature" in str(err_msg).lower():
        hint = "이 모델은 temperature를 지원하지 않습니다. --temperature 없이 실행하거나 지원하는 모델을 쓰세요."
    return AIClientError(f"API 호출 실패 (HTTP {resp.status_code}, {err_type}): {err_msg}", hint or None)


def send(req: AIRequest, opts: AIRequestOptions) -> AIResult:
    key = get_api_key()
    headers = dict(req.headers)
    if opts.provider.kind == "anthropic":
        headers["x-api-key"] = key
    else:
        headers["authorization"] = f"Bearer {key}"
    try:
        resp = requests.post(req.url, headers=headers, json=req.body, timeout=opts.timeout)
    except requests.exceptions.Timeout as exc:
        raise AIClientError(
            f"API 응답 시간 초과 ({opts.timeout:.0f}초): {exc}",
            hint="--timeout 값을 늘리거나 --max-lines 로 diff를 줄여 다시 시도하세요.",
        ) from exc
    except requests.exceptions.ConnectionError as exc:
        raise AIClientError(
            f"네트워크 오류로 API 서버({req.url})에 연결하지 못했습니다: {exc.__class__.__name__}",
            hint="인터넷 연결, 프록시, 방화벽, AI_BASE_URL 설정을 확인하세요.",
        ) from exc
    except requests.exceptions.RequestException as exc:
        raise AIClientError(f"API 요청 중 오류가 발생했습니다: {exc}") from exc

    if resp.status_code != 200:
        raise _error_from_response(resp, opts)
    try:
        payload = resp.json()
    except ValueError as exc:
        raise AIClientError(
            f"응답이 JSON이 아닙니다 (HTTP 200): {resp.text[:200]!r}",
            hint="AI_BASE_URL이 API 주소가 아닌 웹 페이지를 가리키고 있지 않은지 확인하세요.",
        ) from exc
    if opts.provider.kind == "anthropic":
        return parse_anthropic_response(payload)
    return parse_openai_response(payload)


def extract_json(text: str) -> dict:
    """모델 출력에서 JSON 객체를 꺼낸다. ```json 코드 블록이나 앞뒤 설명이 붙어도 처리한다."""
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise AIClientError(f"응답에서 JSON을 찾지 못했습니다. 원문 일부: {text[:200]!r}")
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise AIClientError(f"응답을 JSON으로 해석하지 못했습니다: {exc}. 원문 일부: {text[:200]!r}") from exc
    if not isinstance(data, dict):
        raise AIClientError("응답 JSON이 객체 형태가 아닙니다.")
    return data


def parse_anthropic_response(payload: dict) -> AIResult:
    stop_reason = payload.get("stop_reason")
    if stop_reason == "refusal":
        details = payload.get("stop_details") or {}
        raise AIClientError(
            f"모델이 요청을 거절했습니다 (category: {details.get('category')}).",
            hint="diff에 정책상 민감한 내용이 있는지 확인하거나 --context 로 변경 목적을 설명해 주세요.",
        )
    if stop_reason == "max_tokens":
        raise AIClientError("응답이 max_tokens 한도에서 잘렸습니다.", hint="--max-tokens 값을 늘려 다시 시도하세요.")
    # 사고(thinking) 블록 등은 건너뛰고 text 블록만 모은다.
    text = "".join(b.get("text", "") for b in payload.get("content", []) if b.get("type") == "text")
    usage = payload.get("usage") or {}
    return AIResult(
        data=extract_json(text),
        model=payload.get("model", ""),
        usage={"input": usage.get("input_tokens"), "output": usage.get("output_tokens")},
    )


def parse_openai_response(payload: dict) -> AIResult:
    choices = payload.get("choices") or []
    if not choices:
        raise AIClientError(f"응답에 choices가 없습니다: {json.dumps(payload, ensure_ascii=False)[:200]}")
    choice = choices[0]
    message = choice.get("message") or {}
    content = message.get("content") or ""
    if isinstance(content, list):  # [{"type": "text", "text": "..."}] 형태도 허용
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    finish = choice.get("finish_reason")
    if finish == "length":
        raise AIClientError(
            "응답이 max_tokens 한도에서 잘렸습니다.",
            hint="추론형 모델은 답하기 전에 토큰을 많이 씁니다. --max-tokens 값을 늘려 다시 시도하세요.",
        )
    if finish == "content_filter" or message.get("refusal"):
        raise AIClientError("모델(또는 게이트웨이 필터)이 요청을 거절했습니다.", hint="diff 내용을 확인하세요.")
    if not content.strip():
        raise AIClientError(f"응답 본문이 비어 있습니다 (finish_reason={finish}).", hint="--max-tokens 값을 늘려 보세요.")
    usage = payload.get("usage") or {}
    return AIResult(
        data=extract_json(content),
        model=payload.get("model", ""),
        usage={"input": usage.get("prompt_tokens"), "output": usage.get("completion_tokens")},
    )
