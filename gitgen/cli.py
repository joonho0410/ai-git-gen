"""명령행 진입점: 수집 → (안전 모드) → 프롬프트 구성 → AI API 1회 호출 → 후처리/검증 → 출력"""

from __future__ import annotations

import argparse
import json
import os
import sys

from . import __version__
from .ai_client import (
    DEFAULT_TIMEOUT,
    PROVIDERS,
    AIClientError,
    AIRequestOptions,
    build_request,
    get_api_key,
    resolve_base_url,
    resolve_provider,
    send,
)
from .dotenv import load_dotenv
from .formatter import (
    render_commit,
    render_pr,
    validate_commit_message,
    validate_pr_body,
    validate_pr_title,
)
from .git_collector import GitError, collect_changes, ensure_repo_root
from .prompts import SYSTEM_PROMPT, build_user_message, diffstat, output_schema
from .safe_mode import DEFAULT_MAX_FILES, DEFAULT_MAX_LINES, apply_safe_mode, mask_text

LARGE_DIFF_WARN_LINES = 3000
# 도구 폴더(main.py가 있는 곳)의 .env — 어느 프로젝트에서 실행해도 같은 키 파일을 쓴다.
DEFAULT_ENV_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
WIDTH = 60


def info(msg: str) -> None:
    print(f"[INFO] {msg}")


def warn(msg: str) -> None:
    print(f"[WARN] {msg}")


def error(msg: str, hint: str | None = None) -> None:
    print(f"[ERROR] {msg}", file=sys.stderr)
    if hint:
        print(f"        {hint}", file=sys.stderr)


def section(title: str, body: str) -> None:
    print(f"\n{f' {title} ':-^{WIDTH}}")
    print(body)


def check_shape(data: dict, mode: str) -> None:
    """프롬프트로만 형식을 지시한 경우(neito/openai) 응답이 스키마 모양인지 확인한다."""
    needed = {"commit": ["commit"], "pr": ["pr"], "all": ["commit", "pr"]}[mode]
    missing = [k for k in needed if not isinstance(data.get(k), dict)]
    if missing:
        raise AIClientError(
            f"응답 JSON에 {', '.join(missing)} 항목이 없습니다. 받은 키: {', '.join(data) or '(없음)'}",
            hint="다시 실행하거나 --model 로 다른 모델을 사용해 보세요.",
        )


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)

    api = common.add_argument_group("AI API 옵션")
    defaults = ", ".join(f"{p.name}={p.model}" for p in PROVIDERS.values())
    api.add_argument(
        "--provider", default=None, choices=list(PROVIDERS),
        help="요청 형식/서버 (기본: AI_PROVIDER 환경변수 → 키가 sk-ant- 로 시작하면 anthropic → 그 외 neito)",
    )
    api.add_argument("--model", default=None, help=f"사용할 모델 (기본: AI_MODEL 환경변수 또는 {defaults})")
    api.add_argument(
        "--max-tokens", type=int, default=None,
        help="응답 최대 토큰 수 — 추론(thinking) 토큰 포함 (기본: Messages 형식 16000, OpenAI 형식 4000)",
    )
    api.add_argument(
        "--temperature", type=float, default=None,
        help="샘플링 무작위성 0.0~1.0 (기본: 미전송). 최신 모델은 지원하지 않으므로 지원 모델과 함께 사용",
    )
    api.add_argument(
        "--effort", default=None, choices=["low", "medium", "high", "xhigh", "max", "off"],
        help="추론 깊이 (neito·anthropic: output_config.effort, 기본 medium / OpenAI 형식: reasoning_effort, 기본 미전송)",
    )
    api.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help=f"요청 타임아웃 초 (기본: {DEFAULT_TIMEOUT})")

    inp = common.add_argument_group("입력/안전 옵션")
    inp.add_argument(
        "--source", default="auto", choices=["auto", "staged", "all"],
        help="수집 범위. auto=staged가 있으면 staged만, 없으면 작업 트리 전체 (기본: auto)",
    )
    inp.add_argument("--base", default=None, help="PR 기준 브랜치. 지정 시 `git diff <base>...HEAD` 사용 (예: main)")
    inp.add_argument("--context", default=None, help="변경 이유/요구사항 등 프롬프트에 추가할 설명")
    inp.add_argument("--lang", default="ko", choices=["ko", "en"], help="출력 언어 (기본: ko)")
    inp.add_argument(
        "--safe-mode", action=argparse.BooleanOptionalAction, default=True,
        help="민감정보 마스킹 + 전송량 제한 (기본: 켜짐, 끄려면 --no-safe-mode)",
    )
    inp.add_argument("--max-files", type=int, default=DEFAULT_MAX_FILES, help=f"안전 모드 최대 전송 파일 수 (기본: {DEFAULT_MAX_FILES})")
    inp.add_argument("--max-lines", type=int, default=DEFAULT_MAX_LINES, help=f"안전 모드 최대 전송 diff 줄 수 (기본: {DEFAULT_MAX_LINES})")

    out = common.add_argument_group("출력 옵션")
    out.add_argument("--dry-run", action="store_true", help="API를 호출하지 않고 전송될 요청 내용만 출력")
    inp.add_argument(
        "--env-file", default=None, metavar="PATH",
        help="API Key를 읽을 .env 파일 (기본: 도구 폴더의 .env). 이미 설정된 환경변수가 우선",
    )
    out.add_argument("--save", metavar="PATH", default=None, help="커밋 메시지를 파일로 저장 (git commit -F PATH 로 사용)")

    parser = argparse.ArgumentParser(
        prog="python main.py",
        description="git status / git diff 를 바탕으로 커밋 메시지와 PR 초안을 AI로 생성합니다.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="{commit,pr,all}")
    sub.add_parser("commit", parents=[common], help="커밋 메시지 생성")
    sub.add_parser("pr", parents=[common], help="PR 제목/본문 생성")
    sub.add_parser("all", parents=[common], help="커밋 메시지 + PR 초안을 한 번의 호출로 생성")
    return parser


def run(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    mode = args.command
    if (args.max_tokens is not None and args.max_tokens <= 0) or args.max_files <= 0 or args.max_lines <= 0:
        error("--max-tokens, --max-files, --max-lines 는 1 이상이어야 합니다.")
        return 2
    if args.temperature is not None and not 0.0 <= args.temperature <= 1.0:
        error("--temperature 는 0.0~1.0 사이여야 합니다.")
        return 2

    # .env 파일의 값을 환경변수로 등록한다. (export 로 이미 설정한 값이 있으면 그 값을 쓴다)
    env_file = args.env_file or DEFAULT_ENV_FILE
    if args.env_file and not os.path.isfile(env_file):
        error(f"--env-file 로 지정한 파일이 없습니다: {env_file}")
        return 1
    loaded = load_dotenv(env_file)
    if loaded:
        info(f"{env_file} 에서 환경변수 로드: {', '.join(loaded)}")

    # API Key는 dry-run이 아닐 때 가장 먼저 확인해 불필요한 작업을 막는다.
    try:
        if not args.dry_run:
            get_api_key()
        provider = resolve_provider(args.provider)
    except AIClientError as exc:
        error(str(exc), exc.hint)
        return 1
    if args.effort == "off":
        effort = None
    else:
        effort = args.effort or provider.effort
    opts = AIRequestOptions(
        provider=provider,
        model=args.model or os.environ.get("AI_MODEL", "").strip() or provider.model,
        max_tokens=args.max_tokens or provider.max_tokens,
        base_url=resolve_base_url(provider),
        temperature=args.temperature,
        effort=effort,
        timeout=args.timeout,
    )

    # 1) Git 변경 사항 수집 -------------------------------------------------
    try:
        ensure_repo_root()
        changes = collect_changes(source=args.source, base=args.base)
    except GitError as exc:
        error(str(exc))
        return 1

    info(f"현재 브랜치: {changes.branch}")
    info(f"Git status 수집 완료: {len(changes.entries)}개 파일 변경 감지")
    if changes.is_empty:
        target = "PR 초안" if mode == "pr" else "커밋 메시지"
        info(f"변경 사항이 없습니다. {target}를 생성하지 않고 종료합니다.")
        if args.source == "staged":
            info("staged 변경이 없습니다. `git add` 후 다시 실행하거나 --source all 을 사용하세요.")
        return 0
    info(f"Git diff 수집 완료: {len(changes.files)}개 파일, {changes.diff_line_count}줄 ({changes.source})")

    # 2) 안전 모드 -----------------------------------------------------------
    files = changes.files
    status_text = changes.status_text
    if args.safe_mode:
        files, report = apply_safe_mode(files, max_files=args.max_files, max_lines=args.max_lines)
        status_text = mask_text(status_text)
        info(
            f"safe-mode ON: 마스킹 {report.masked_total}건, 전송 {report.sent_lines}/{report.original_lines}줄 "
            f"(최대 {args.max_files}파일/{args.max_lines}줄)"
        )
        for rule, n in sorted(report.masked.items()):
            info(f"  - 마스킹 {rule}: {n}건")
        if report.excluded_files:
            warn(f"민감 파일로 판단되어 내용 제외: {', '.join(report.excluded_files)}")
        if report.omitted_files:
            warn(f"파일 수/줄 수 제한으로 제외(파일명만 전달): {', '.join(report.omitted_files)}")
        if report.truncated_files:
            warn(f"줄 수 제한으로 일부만 전송: {', '.join(report.truncated_files)}")
    else:
        warn("safe-mode OFF: diff 원문이 마스킹 없이 그대로 전송됩니다.")
        if changes.diff_line_count > LARGE_DIFF_WARN_LINES:
            warn(f"diff가 {changes.diff_line_count}줄로 큽니다. 비용이 커질 수 있습니다.")

    diff_text = "".join(f.text if f.text.endswith("\n") else f.text + "\n" for f in files)
    if not diff_text.strip():
        warn("전송할 diff 내용이 없습니다 (모두 제외됨). 파일 목록만으로 생성합니다.")

    # 3) 프롬프트 + 요청 구성 -------------------------------------------------
    user_message = build_user_message(
        mode, changes, diff_text, status_text, diffstat(changes), lang=args.lang, context=args.context
    )
    request = build_request(SYSTEM_PROMPT, user_message, output_schema(mode), opts)
    if opts.temperature is not None:
        if provider.kind == "anthropic":
            warn(
                f"--temperature 지정: API 버전 {request.headers['anthropic-version']}로 요청합니다. "
                "최신 Claude 모델(예: claude-opus-5-5)은 temperature를 받지 않습니다."
            )
        else:
            warn("--temperature 지정: gpt-5 계열 같은 추론형 모델은 temperature를 거부할 수 있습니다.")

    if args.dry_run:
        info("dry-run: API를 호출하지 않습니다. (AI API 호출 횟수: 0회)")
        auth = "x-api-key" if provider.kind == "anthropic" else "authorization: Bearer <key>"
        section("Request", f"provider: {provider.name}\nPOST {request.url}\n"
                + json.dumps(request.headers, ensure_ascii=False, indent=2) + f"\n({auth} 헤더는 실제 전송 시에만 추가)")
        printable = json.loads(json.dumps({k: v for k, v in request.body.items() if k not in ("system", "messages")}))
        fmt = printable.get("output_config", {}).get("format")
        if fmt:
            fmt["schema"] = f"<JSON schema: {', '.join(fmt['schema']['properties'])}>"
        section("Request Params", json.dumps(printable, ensure_ascii=False, indent=2))
        system_text = request.body["system"] if "system" in request.body else request.body["messages"][0]["content"]
        section("System Prompt", system_text)
        section("User Message", user_message)
        print("-" * WIDTH)
        return 0

    # 4) API 호출 (1회) -------------------------------------------------------
    info(f"AI API 요청 중... (provider={provider.name}, POST {request.url})")
    info(f"  model={opts.model}, max_tokens={opts.max_tokens}, effort={opts.effort or '-'}, "
         f"temperature={opts.temperature if opts.temperature is not None else '-'}")
    try:
        result = send(request, opts)
        check_shape(result.data, mode)
    except AIClientError as exc:
        error(str(exc), exc.hint)
        info("AI API 호출 횟수: 1회 (실패)")
        return 1
    usage = result.usage
    info(
        f"AI API 호출 횟수: 1회 | 응답 모델: {result.model} | "
        f"토큰 input={usage.get('input') or '?'} output={usage.get('output') or '?'}"
    )

    # 5) 후처리 + 검증 + 출력 -------------------------------------------------
    data = result.data
    print("[DONE] " + {"commit": "커밋 메시지", "pr": "PR 초안", "all": "커밋 메시지 + PR 초안"}[mode] + " 생성 완료")

    stat_lines = "\n".join(f"  {e.code} {e.path}  ({e.label})" for e in changes.entries) or "  (status 항목 없음)"
    section("Change Summary", f"{str(data.get('summary', '')).strip()}\n\n변경 파일:\n{stat_lines}")

    checks: list[str] = []
    notes: list[str] = []
    if "commit" in data:
        commit = render_commit(data["commit"])
        notes += commit.notes
        checks += validate_commit_message(commit.text)
        section("Commit Message", commit.text)
        if args.save:
            with open(args.save, "w", encoding="utf-8") as fp:
                fp.write(commit.text + "\n")
    if "pr" in data:
        title, pr_body = render_pr(data["pr"])
        notes += title.notes + pr_body.notes
        checks += validate_pr_title(title.text) + validate_pr_body(pr_body.text)
        section("PR Title", title.text)
        section("PR Body", pr_body.text)
    print("-" * WIDTH)

    for n in notes:
        info(f"후처리: {n}")
    for c in checks:
        print(f"[CHECK] {c}")
    if not checks:
        print("[CHECK] 형식 검증 통과 (제목 길이 / 템플릿 섹션 / 불릿)")
    if args.save and "commit" in data:
        info(f"커밋 메시지를 {args.save} 에 저장했습니다. 검토 후: git commit -F {args.save}")
    info("생성된 문구는 초안입니다. 내용을 검토한 뒤 적용하세요.")
    return 1 if any(c.startswith("[ERROR]") for c in checks) else 0


def main() -> None:
    try:
        sys.exit(run())
    except KeyboardInterrupt:
        error("사용자가 중단했습니다.")
        sys.exit(130)
