"""Claude Messages API를 REST(HTTP) 방식으로 호출한다.

요청 구성 → 전송 → 응답 처리 → 예외 대응 흐름을 한 파일에서 볼 수 있도록
SDK 대신 `requests`로 직접 HTTP 요청을 만든다.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

import requests

DEFAULT_BASE_URL = "https://api.anthropic.com"
DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_MAX_TOKENS = 16000
DEFAULT_EFFORT = "medium"
DEFAULT_TIMEOUT = 120

API_VERSION = "2026-10-21"
# API 버전 2026-10-21부터 temperature/top_p/top_k는 모든 모델에서 400 오류다.
# 사용자가 --temperature를 지정한 경우에만, 그 값을 받는 이전 버전 헤더로 요청한다.
LEGACY_API_VERSION = "2023-06-01"

# 서버 측 거절(refusal) 시 다른 모델로 자동 재시도하는 기능을 지원하는 모델
FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1", "claude-sonnet-5-5"}
FALLBACK_BETA = "server-side-fallback-2026-07-01"

API_KEY_ENV_VARS = ("ANTHROPIC_API_KEY", "AI_API_KEY")


class AIClientError(Exception):
    def __init__(self, message: str, hint: str | None = None):
        super().__init__(message)
        self.hint = hint


@dataclass
class AIRequestOptions:
    model: str = DEFAULT_MODEL
    max_tokens: int = DEFAULT_MAX_TOKENS
    temperature: float | None = None
    effort: str | None = DEFAULT_EFFORT
    timeout: float = DEFAULT_TIMEOUT


@dataclass
class AIResult:
    data: dict
    model: str
    usage: dict = field(default_factory=dict)
    stop_reason: str | None = None


def get_api_key() -> str:
    for name in API_KEY_ENV_VARS:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    raise AIClientError(
        "ANTHROPIC_API_KEY 환경변수가 설정되지 않았습니다.",
        hint=(
            '도구 폴더의 .env 파일에 ANTHROPIC_API_KEY=YOUR_KEY 를 적거나 (cp .env.example .env), '
            '예) export ANTHROPIC_API_KEY="YOUR_KEY" 로 설정하세요. (AI_API_KEY 이름도 인식합니다)'
        ),
    )


def build_request(system: str, user_message: str, schema: dict, opts: AIRequestOptions) -> tuple[dict, dict]:
    """(헤더, 바디)를 만든다. API Key는 헤더에 넣지 않고 send 직전에 붙인다(dry-run 출력 시 노출 방지)."""
    headers = {
        "content-type": "application/json",
        "anthropic-version": API_VERSION if opts.temperature is None else LEGACY_API_VERSION,
    }
    body: dict = {
        "model": opts.model,
        "max_tokens": opts.max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": user_message}],
        "output_config": {"format": {"type": "json_schema", "schema": schema}},
    }
    if opts.effort:
        body["output_config"]["effort"] = opts.effort
    if opts.temperature is not None:
        body["temperature"] = opts.temperature
    if opts.model in FALLBACK_MODELS:
        headers["anthropic-beta"] = FALLBACK_BETA
        body["fallbacks"] = "default"
    return headers, body


def _base_url() -> str:
    return os.environ.get("ANTHROPIC_BASE_URL", DEFAULT_BASE_URL).rstrip("/")


_STATUS_HINTS = {
    400: "요청 형식/파라미터 오류입니다. --model, --temperature, --effort, --max-tokens 값을 확인하세요.",
    401: "API Key가 올바르지 않습니다. ANTHROPIC_API_KEY 값을 확인하세요.",
    402: "결제/크레딧 문제입니다. Console의 Billing 설정을 확인하세요.",
    403: "이 API Key로는 해당 기능/모델을 사용할 권한이 없습니다.",
    404: "모델 이름이 잘못되었거나 접근 권한이 없는 모델입니다. --model 값을 확인하세요.",
    413: "요청이 너무 큽니다. --safe-mode의 --max-lines / --max-files 로 diff 크기를 줄이세요.",
    429: "요청 한도(rate limit)를 초과했습니다. 잠시 후 다시 시도하세요.",
    500: "API 서버 내부 오류입니다. 잠시 후 다시 시도하세요.",
    504: "API 처리 시간이 초과되었습니다. diff 크기를 줄이거나 다시 시도하세요.",
    529: "API가 일시적으로 과부하 상태입니다. 잠시 후 다시 시도하세요.",
}


def _error_from_response(resp: requests.Response, opts: AIRequestOptions) -> AIClientError:
    err_type, err_msg = "unknown_error", resp.text[:300]
    try:
        err = resp.json().get("error", {})
        err_type = err.get("type", err_type)
        err_msg = err.get("message", err_msg)
    except ValueError:
        pass
    hint = _STATUS_HINTS.get(resp.status_code, "")
    if resp.status_code == 400 and opts.temperature is not None and "temperature" in err_msg.lower():
        hint = (
            "이 모델은 temperature를 지원하지 않습니다. 최신 Claude 모델은 temperature 대신 "
            "--effort 로 품질/비용을 조절합니다. temperature 실험은 --model claude-sonnet-4-6 처럼 "
            "이를 지원하는 이전 모델에서 하세요."
        )
    return AIClientError(f"API 호출 실패 (HTTP {resp.status_code}, {err_type}): {err_msg}", hint or None)


def send(headers: dict, body: dict, opts: AIRequestOptions) -> AIResult:
    headers = {**headers, "x-api-key": get_api_key()}
    url = f"{_base_url()}/v1/messages"
    try:
        resp = requests.post(url, headers=headers, json=body, timeout=opts.timeout)
    except requests.exceptions.Timeout as exc:
        raise AIClientError(
            f"API 응답 시간 초과 ({opts.timeout:.0f}초): {exc}",
            hint="--timeout 값을 늘리거나 --effort low 로 다시 시도하세요.",
        ) from exc
    except requests.exceptions.ConnectionError as exc:
        raise AIClientError(
            f"네트워크 오류로 API 서버({url})에 연결하지 못했습니다: {exc.__class__.__name__}",
            hint="인터넷 연결, 프록시, 방화벽 설정을 확인하세요.",
        ) from exc
    except requests.exceptions.RequestException as exc:
        raise AIClientError(f"API 요청 중 오류가 발생했습니다: {exc}") from exc

    if resp.status_code != 200:
        raise _error_from_response(resp, opts)
    return parse_response(resp.json())


def parse_response(payload: dict) -> AIResult:
    stop_reason = payload.get("stop_reason")
    if stop_reason == "refusal":
        details = payload.get("stop_details") or {}
        raise AIClientError(
            f"모델이 요청을 거절했습니다 (category: {details.get('category')}).",
            hint="diff에 정책상 민감한 내용이 있는지 확인하거나 --context 로 변경 목적을 설명해 주세요.",
        )
    if stop_reason == "max_tokens":
        raise AIClientError(
            "응답이 max_tokens 한도에서 잘렸습니다.",
            hint="--max-tokens 값을 늘리거나 --effort low 로 다시 시도하세요.",
        )

    # 사고(thinking) 블록 등은 건너뛰고 text 블록만 모은다.
    text = "".join(b.get("text", "") for b in payload.get("content", []) if b.get("type") == "text")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AIClientError(f"응답을 JSON으로 해석하지 못했습니다: {exc}. 원문 일부: {text[:200]!r}") from exc
    return AIResult(
        data=data,
        model=payload.get("model", ""),
        usage=payload.get("usage") or {},
        stop_reason=stop_reason,
    )
