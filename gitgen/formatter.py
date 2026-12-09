"""AI 결과물을 실무 규칙에 맞게 다듬고(후처리) 검증한다.

규칙
- 커밋 제목: 50자 이내 권장, 최대 72자 (초과 시 잘라냄)
- PR 제목  : 최대 80자 (초과 시 잘라냄)
- PR 본문  : ## Why / ## What / ## How to Test 헤더 필수, 섹션마다 불릿 1개 이상
- 공통     : 한 줄 제목 강제(줄바꿈 제거), 끝 마침표 제거, 불릿 앞 기호 정리, 이모지 제거
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .prompts import COMMIT_TYPES

COMMIT_TITLE_RECOMMENDED = 50
COMMIT_TITLE_MAX = 72
COMMIT_BODY_MAX_BULLETS = 3
PR_TITLE_MAX = 80
PR_SECTIONS = [("why", "Why"), ("what", "What"), ("how_to_test", "How to Test")]

_EMOJI = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF️]")
_BULLET_PREFIX = re.compile(r"^\s*(?:[-*•·]|\d+[.)])\s+")


@dataclass
class Rendered:
    text: str
    notes: list[str] = field(default_factory=list)  # 후처리 내역 / 경고


def clean_line(text: str) -> str:
    text = _EMOJI.sub("", str(text))
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)  # **굵게** 제거
    return re.sub(r"\s+", " ", text).strip()


def clean_title(text: str) -> str:
    return clean_line(text).rstrip(".。 ")


def clean_bullet(text: str) -> str:
    return clean_line(_BULLET_PREFIX.sub("", str(text)))


def as_list(value) -> list:
    """JSON 스키마를 프롬프트로만 지시한 경우 배열 대신 문자열이 올 수 있어 리스트로 맞춘다."""
    if value is None:
        return []
    if isinstance(value, str):
        return [line for line in value.splitlines() if line.strip()]
    return list(value) if isinstance(value, (list, tuple)) else [value]


def truncate(text: str, limit: int) -> str:
    """limit 글자 이내로 자른다. 가능하면 단어 경계에서 자르고 '…'를 붙인다."""
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    space = cut.rfind(" ")
    if space > limit * 0.6:
        cut = cut[:space]
    return cut.rstrip(" ,:;-") + "…"


def render_commit(data: dict) -> Rendered:
    notes: list[str] = []
    ctype = clean_line(data.get("type", "chore")).lower() or "chore"
    if ctype not in COMMIT_TYPES:
        notes.append(f"알 수 없는 커밋 type '{ctype}'를 'chore'로 바꿨습니다.")
        ctype = "chore"
    scope = clean_line(data.get("scope", "")).lower()
    subject = clean_title(data.get("subject", "")) or "변경 사항 반영"

    title = f"{ctype}({scope}): {subject}" if scope else f"{ctype}: {subject}"
    if len(title) > COMMIT_TITLE_MAX and scope:
        title = f"{ctype}: {subject}"
        notes.append(f"제목이 {COMMIT_TITLE_MAX}자를 넘어 scope '({scope})'를 제거했습니다.")
    if len(title) > COMMIT_TITLE_MAX:
        title = truncate(title, COMMIT_TITLE_MAX)
        notes.append(f"제목이 {COMMIT_TITLE_MAX}자를 넘어 잘라냈습니다.")

    bullets = [b for b in (clean_bullet(x) for x in as_list(data.get("body"))) if b]
    if len(bullets) > COMMIT_BODY_MAX_BULLETS:
        notes.append(f"본문 불릿 {len(bullets)}개 중 앞의 {COMMIT_BODY_MAX_BULLETS}개만 남겼습니다.")
        bullets = bullets[:COMMIT_BODY_MAX_BULLETS]

    text = title
    if bullets:
        text += "\n\n" + "\n".join(f"- {b}" for b in bullets)
    return Rendered(text, notes)


def render_pr(data: dict) -> tuple[Rendered, Rendered]:
    """(PR 제목, PR 본문)"""
    title_notes: list[str] = []
    title = clean_title(data.get("title", ""))
    if len(title) > PR_TITLE_MAX:
        title = truncate(title, PR_TITLE_MAX)
        title_notes.append(f"PR 제목이 {PR_TITLE_MAX}자를 넘어 잘라냈습니다.")

    body_notes: list[str] = []
    sections = []
    for key, header in PR_SECTIONS:
        bullets = [b for b in (clean_bullet(x) for x in as_list(data.get(key))) if b]
        if not bullets:
            bullets = ["(작성 필요) AI가 이 섹션을 채우지 못했습니다. 직접 작성해 주세요."]
            body_notes.append(f"'{header}' 섹션이 비어 있어 작성 필요 표시를 넣었습니다.")
        sections.append(f"## {header}\n" + "\n".join(f"- {b}" for b in bullets))
    return Rendered(title, title_notes), Rendered("\n\n".join(sections), body_notes)


# ---------------------------------------------------------------------------
# 검증: 최종 텍스트가 규칙을 만족하는지 확인한다. (반환: 위반/경고 메시지 목록, 비어 있으면 통과)
# ---------------------------------------------------------------------------


def validate_commit_message(text: str) -> list[str]:
    issues: list[str] = []
    lines = text.splitlines()
    title = lines[0] if lines else ""
    if not title.strip():
        issues.append("[ERROR] 커밋 제목이 비어 있습니다.")
    elif len(title) > COMMIT_TITLE_MAX:
        issues.append(f"[ERROR] 커밋 제목 {len(title)}자 > 최대 {COMMIT_TITLE_MAX}자")
    elif len(title) > COMMIT_TITLE_RECOMMENDED:
        issues.append(f"[WARN] 커밋 제목 {len(title)}자 > 권장 {COMMIT_TITLE_RECOMMENDED}자")
    if len(lines) > 1 and lines[1].strip():
        issues.append("[ERROR] 제목과 본문 사이에 빈 줄이 필요합니다.")
    body = [line for line in lines[2:] if line.strip()]
    if body and not any(line.startswith("- ") for line in body):
        issues.append("[WARN] 본문에 불릿(- ) 요약이 없습니다.")
    return issues


def validate_pr_title(title: str) -> list[str]:
    if not title.strip():
        return ["[ERROR] PR 제목이 비어 있습니다."]
    if "\n" in title:
        return ["[ERROR] PR 제목은 한 줄이어야 합니다."]
    if len(title) > PR_TITLE_MAX:
        return [f"[ERROR] PR 제목 {len(title)}자 > 최대 {PR_TITLE_MAX}자"]
    return []


def validate_pr_body(body: str) -> list[str]:
    issues: list[str] = []
    headers = [h for _, h in PR_SECTIONS]
    found: dict[str, list[str]] = {}
    current = None
    for line in body.splitlines():
        m = re.match(r"^##\s+(.+?)\s*$", line)
        if m:
            current = m.group(1)
            found.setdefault(current, [])
        elif current and line.strip().startswith("- "):
            found[current].append(line)
    for h in headers:
        if h not in found:
            issues.append(f"[ERROR] '## {h}' 섹션 헤더가 없습니다.")
        elif not found[h]:
            issues.append(f"[ERROR] '## {h}' 섹션에 불릿이 없습니다.")
    return issues
