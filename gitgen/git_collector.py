"""git status / git diff 실행 결과를 수집해 프로그램 입력으로 변환한다.

Git 연동 범위는 과제 제약에 따라 `git status`, `git diff` 두 명령으로 제한한다.
(추적되지 않은 새 파일의 내용도 `git diff --no-index`로 가져온다.)
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field

# 한글 파일명이 \354\225... 처럼 이스케이프되지 않도록 quotepath를 끈다.
_GIT = ["git", "-c", "core.quotepath=false"]
_DIFF_FLAGS = ["--no-color", "--no-ext-diff"]


class GitError(Exception):
    """Git 실행 환경이 올바르지 않거나 명령이 실패했을 때."""


@dataclass
class StatusEntry:
    code: str  # porcelain XY 코드 (예: "M ", " M", "??", "A ")
    path: str

    @property
    def staged(self) -> bool:
        return self.code[0] not in (" ", "?")

    @property
    def unstaged(self) -> bool:
        return self.code[1] != " " or self.code == "??"

    @property
    def label(self) -> str:
        if self.code == "??":
            return "새 파일(untracked)"
        letter = self.code[0] if self.code[0] != " " else self.code[1]
        return {
            "M": "수정",
            "A": "추가",
            "D": "삭제",
            "R": "이름 변경",
            "C": "복사",
            "U": "충돌",
            "T": "타입 변경",
        }.get(letter, letter)


@dataclass
class FileDiff:
    path: str
    text: str

    @property
    def added(self) -> int:
        return sum(
            1 for line in self.text.splitlines() if line.startswith("+") and not line.startswith("+++")
        )

    @property
    def removed(self) -> int:
        return sum(
            1 for line in self.text.splitlines() if line.startswith("-") and not line.startswith("---")
        )

    @property
    def line_count(self) -> int:
        return len(self.text.splitlines())


@dataclass
class GitChanges:
    branch: str
    status_text: str
    entries: list[StatusEntry]
    files: list[FileDiff] = field(default_factory=list)
    source: str = ""  # 어떤 변경을 수집했는지 (사람이 읽는 설명)

    @property
    def diff_text(self) -> str:
        return "".join(f.text if f.text.endswith("\n") else f.text + "\n" for f in self.files)

    @property
    def diff_line_count(self) -> int:
        return sum(f.line_count for f in self.files)

    @property
    def is_empty(self) -> bool:
        return not self.files


def run_git(args: list[str], ok_codes: tuple[int, ...] = (0,)) -> str:
    try:
        proc = subprocess.run(
            _GIT + args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise GitError("git 명령을 찾을 수 없습니다. Git이 설치되어 있는지 확인하세요.") from exc
    if proc.returncode not in ok_codes:
        msg = proc.stderr.strip() or proc.stdout.strip()
        raise GitError(f"git {' '.join(args)} 실패: {msg}")
    return proc.stdout


def ensure_repo_root(path: str = ".") -> None:
    """CLI는 Git이 초기화된 프로젝트 루트에서 실행되어야 한다."""
    if not os.path.exists(os.path.join(path, ".git")):
        raise GitError(
            "현재 디렉토리가 Git 저장소 루트가 아닙니다. "
            "`git init` 된 프로젝트의 루트 디렉토리(.git이 있는 곳)에서 실행하세요."
        )


def parse_status(text: str) -> tuple[str, list[StatusEntry]]:
    """`git status --porcelain=v1 --branch` 출력을 (브랜치, 항목 목록)으로 변환."""
    branch = "(unknown)"
    entries: list[StatusEntry] = []
    for line in text.splitlines():
        if line.startswith("## "):
            head = line[3:]
            if head.startswith("No commits yet on "):
                branch = head[len("No commits yet on "):]
            elif head.startswith("HEAD (no branch)"):
                branch = "HEAD (detached)"
            else:
                branch = head.split("...")[0].split(" ")[0]
            continue
        if len(line) < 4:
            continue
        code, path = line[:2], line[3:]
        if " -> " in path:  # rename: "old -> new"
            path = path.split(" -> ", 1)[1]
        entries.append(StatusEntry(code=code, path=path.strip('"')))
    return branch, entries


def split_diff(diff_text: str) -> list[FileDiff]:
    """하나의 diff 텍스트를 파일 단위로 나눈다."""
    files: list[FileDiff] = []
    current: list[str] = []

    def flush() -> None:
        if current:
            files.append(FileDiff(path=_path_from_header(current[0]), text="".join(current)))

    for line in diff_text.splitlines(keepends=True):
        if line.startswith("diff --git "):
            flush()
            current = [line]
        elif current:
            current.append(line)
    flush()
    return files


def _path_from_header(header: str) -> str:
    # "diff --git a/foo.py b/foo.py" -> "foo.py"
    header = header.rstrip("\n")
    if " b/" in header:
        return header.rsplit(" b/", 1)[1]
    return header.split(" ")[-1]


def _untracked_diff(path: str) -> list[FileDiff]:
    # 새 파일은 /dev/null 과 비교해 "추가된 내용" 형태의 diff를 얻는다. (차이가 있으면 종료 코드 1)
    out = run_git(["diff", *_DIFF_FLAGS, "--no-index", "--", os.devnull, path], ok_codes=(0, 1))
    diffs = split_diff(out)
    for d in diffs:
        d.path = path
    return diffs


def collect_changes(source: str = "auto", base: str | None = None) -> GitChanges:
    """변경 사항을 수집한다.

    source:
      - "auto"   : staged 변경이 있으면 staged만, 없으면 작업 트리 전체(unstaged + untracked)
      - "staged" : `git diff --cached` 만
      - "all"    : staged + unstaged + untracked 전체
    base: 지정하면 `git diff <base>...HEAD` (브랜치에서 커밋된 변경, PR용)
    """
    status_text = run_git(["status", "--porcelain=v1", "--branch", "--untracked-files=all"])
    branch, entries = parse_status(status_text)

    if base:
        diff = run_git(["diff", *_DIFF_FLAGS, f"{base}...HEAD"])
        return GitChanges(branch, status_text, entries, split_diff(diff), f"`git diff {base}...HEAD`")

    staged = split_diff(run_git(["diff", *_DIFF_FLAGS, "--cached"]))
    if source == "staged" or (source == "auto" and staged):
        return GitChanges(branch, status_text, entries, staged, "staged 변경 (`git diff --cached`)")

    files = list(staged) if source == "all" else []
    files += split_diff(run_git(["diff", *_DIFF_FLAGS]))
    for entry in entries:
        if entry.code == "??":
            files += _untracked_diff(entry.path)

    # 같은 파일이 staged/unstaged 양쪽에 있으면 한 덩어리로 합친다.
    merged: dict[str, FileDiff] = {}
    for f in files:
        if f.path in merged:
            merged[f.path].text += f.text
        else:
            merged[f.path] = FileDiff(f.path, f.text)
    desc = "staged + unstaged + untracked 전체" if source == "all" else "작업 트리 변경 (unstaged + untracked)"
    return GitChanges(branch, status_text, entries, list(merged.values()), desc)
