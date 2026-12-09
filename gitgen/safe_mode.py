"""안전 모드: diff를 AI API로 보내기 전에 민감정보를 가리고 전송량을 제한한다.

(A) 마스킹  : API Key / 토큰 / 비밀번호 / 이메일 / 전화번호 등 패턴을 [MASKED:종류]로 치환
(B) 전송 제한: 최대 N개 파일, 최대 M줄까지만 전송 (초과분은 파일명만 알려준다)
(+) 민감 파일 제외: .env, *.pem, id_rsa 같은 파일은 내용 자체를 보내지 않는다
"""

from __future__ import annotations

import fnmatch
import os
import re
from collections import Counter
from dataclasses import dataclass, field

from .git_collector import FileDiff

DEFAULT_MAX_FILES = 10
DEFAULT_MAX_LINES = 200

SENSITIVE_FILE_PATTERNS = [
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.keystore",
    "id_rsa*",
    "id_ed25519*",
    "credentials*.json",
    "*secret*",
    ".npmrc",
    ".pypirc",
    ".netrc",
]

# 비밀값을 담는 이름: password / api_key / token / secret ... 그리고 한글 표현
_SECRET_NAME = (
    r"(?i)(\b[A-Za-z0-9_.\-]*"
    r"(?:api[_\-]?key|secret|token(?!s)|passw(?:or)?d|pwd|private[_\-]?key|access[_\-]?key"
    r"|비밀번호|패스워드|비번|암호(?!화)|토큰|인증\s?키|시크릿)"
    r"[A-Za-z0-9_.\-]*[\"']?[ \t]*[:=][ \t]*)"  # 공백만 허용 (줄바꿈을 넘어 다음 줄을 가리지 않게)
)

# 코드로 취급할 확장자. 그 밖의 파일(.txt .md .env .yaml .ini .json 확장자 없음 …)은 "문서"로 본다.
CODE_EXTENSIONS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".java", ".kt", ".kts", ".scala", ".go", ".rb",
    ".php", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".rs", ".swift", ".m", ".mm", ".dart", ".lua",
    ".sh", ".bash", ".zsh", ".ps1", ".sql", ".vue", ".svelte", ".html", ".css", ".scss",
}

# (이름, 정규식, 치환 문자열, 적용 범위) — 순서가 중요하다. 구체적인 패턴을 먼저 적용한다.
# 적용 범위: "all" 모든 파일 / "code" 코드 파일만 / "doc" 문서 파일만
MASK_RULES: list[tuple[str, re.Pattern[str], str, str]] = [
    (
        "PRIVATE_KEY",
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S),
        "[MASKED:PRIVATE_KEY]",
        "all",
    ),
    ("ANTHROPIC_KEY", re.compile(r"sk-ant-[A-Za-z0-9_\-]{10,}"), "[MASKED:API_KEY]", "all"),
    ("OPENAI_KEY", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{20,}"), "[MASKED:API_KEY]", "all"),
    ("AWS_ACCESS_KEY", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[MASKED:AWS_KEY]", "all"),
    ("GITHUB_TOKEN", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), "[MASKED:GITHUB_TOKEN]", "all"),
    ("SLACK_TOKEN", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"), "[MASKED:SLACK_TOKEN]", "all"),
    ("GOOGLE_API_KEY", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}"), "[MASKED:API_KEY]", "all"),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"), "[MASKED:JWT]", "all"),
    ("BEARER", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]{16,}=*"), "Bearer [MASKED:TOKEN]", "all"),
    # password="hello world", "secret": '...' → 변수명은 남기고 따옴표 안의 값(공백 포함)을 가린다.
    # 앞 규칙이 이미 가린 값([MASKED:API_KEY] 등)은 다시 가리지 않는다. (종류 표시·건수 유지)
    (
        "SECRET_ASSIGNMENT",
        re.compile(_SECRET_NAME + r"([\"'])(?![^\"'\n]*\[MASKED:)([^\"'\n]+)\2"),
        r"\1\2[MASKED:SECRET]\2",
        "all",
    ),
    # 문서(.txt .md .env .yaml …): password=1234, 비밀번호: hello world → 줄 끝까지 값으로 보고 가린다.
    # $API_KEY / ${TOKEN} 같은 환경변수 참조는 실제 값이 아니므로 가리지 않는다.
    (
        "SECRET_ASSIGNMENT",
        re.compile(_SECRET_NAME + r"(?![^\n]*\[MASKED:)(?!\$\{?[A-Za-z_])(\S[^\n]*?)[ \t]*$", re.M),
        r"\1[MASKED:SECRET]",
        "doc",
    ),
    # 코드: API_KEY=abcdef123456 처럼 따옴표 없는 값 — password = get_password() 같은 코드를
    # 가리지 않도록 12자 이상, 함수 호출/속성 접근이 아닌 경우만.
    (
        "SECRET_ASSIGNMENT",
        re.compile(_SECRET_NAME + r"([A-Za-z0-9_\-+/=]{12,})(?![A-Za-z0-9_(.])"),
        r"\1[MASKED:SECRET]",
        "code",
    ),
    ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"), "[MASKED:EMAIL]", "all"),
    ("KR_RRN", re.compile(r"\b\d{6}-[1-4]\d{6}\b"), "[MASKED:RRN]", "all"),
    ("PHONE", re.compile(r"\b01[016789][-. ]?\d{3,4}[-. ]?\d{4}\b"), "[MASKED:PHONE]", "all"),
]


@dataclass
class SafeModeReport:
    masked: Counter = field(default_factory=Counter)
    excluded_files: list[str] = field(default_factory=list)  # 민감 파일이라 내용 제외
    omitted_files: list[str] = field(default_factory=list)  # 파일 수 제한으로 제외
    truncated_files: list[str] = field(default_factory=list)  # 줄 수 제한으로 일부만 전송
    original_lines: int = 0
    sent_lines: int = 0

    @property
    def masked_total(self) -> int:
        return sum(self.masked.values())


def is_sensitive_file(path: str) -> bool:
    name = os.path.basename(path)
    return any(fnmatch.fnmatch(name.lower(), pat) for pat in SENSITIVE_FILE_PATTERNS)


def is_document(path: str) -> bool:
    """코드 파일이 아니면 문서로 본다. (문서는 따옴표 없는 값도 줄 끝까지 가린다)"""
    return os.path.splitext(path)[1].lower() not in CODE_EXTENSIONS


def mask_text(text: str, counter: Counter | None = None, document: bool = False) -> str:
    """민감정보 패턴을 치환한다. counter가 주어지면 규칙별 치환 횟수를 누적한다."""
    for name, pattern, repl, scope in MASK_RULES:
        if (scope == "doc" and not document) or (scope == "code" and document):
            continue
        text, n = pattern.subn(repl, text)
        if n and counter is not None:
            counter[name] += n
    return text


def apply_safe_mode(
    files: list[FileDiff],
    max_files: int = DEFAULT_MAX_FILES,
    max_lines: int = DEFAULT_MAX_LINES,
) -> tuple[list[FileDiff], SafeModeReport]:
    report = SafeModeReport(original_lines=sum(f.line_count for f in files))
    result: list[FileDiff] = []
    budget = max_lines

    for f in files:
        if is_sensitive_file(f.path):
            report.excluded_files.append(f.path)
            continue
        if len(result) >= max_files or budget <= 0:
            report.omitted_files.append(f.path)
            continue

        lines = mask_text(f.text, report.masked, document=is_document(f.path)).splitlines(keepends=True)
        if len(lines) > budget:
            omitted = len(lines) - budget
            lines = lines[:budget] + [f"... [safe-mode] 이 파일의 나머지 {omitted}줄은 전송하지 않았습니다.\n"]
            report.truncated_files.append(f.path)
            budget = 0
        else:
            budget -= len(lines)
        result.append(FileDiff(f.path, "".join(lines)))

    report.sent_lines = sum(f.line_count for f in result)
    return result, report


def mask_status_lines(text: str) -> str:
    """git status 출력(파일 경로)에도 이메일 등이 섞일 수 있어 같은 마스킹을 적용한다."""
    return mask_text(text)
