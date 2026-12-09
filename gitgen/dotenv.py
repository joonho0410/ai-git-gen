""".env 파일을 읽어 환경변수로 등록한다 (외부 의존성 없음).

- 이미 설정된 환경변수는 덮어쓰지 않는다. (export 한 값이 .env보다 우선)
- 형식: KEY=VALUE, `export KEY=VALUE`, 따옴표("..." / '...'), # 주석, 빈 줄
- .env는 .gitignore에 포함되어 커밋되지 않는다. 키를 코드나 README에 직접 쓰지 않는다.
"""

from __future__ import annotations

import os
import re

_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def parse_dotenv(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _LINE.match(line)
        if not m:
            continue
        key, value = m.group(1), m.group(2)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        else:
            value = re.sub(r"\s+#.*$", "", value)  # 따옴표 없는 값 뒤의 주석 제거
        values[key] = value
    return values


def load_dotenv(path: str) -> list[str]:
    """path의 .env를 읽어 os.environ에 없는 항목만 등록하고, 등록한 키 이름 목록을 반환한다."""
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8-sig") as fp:  # 메모장 등이 붙이는 BOM 제거
        values = parse_dotenv(fp.read())
    loaded = []
    for key, value in values.items():
        if value and not os.environ.get(key):
            os.environ[key] = value
            loaded.append(key)
    return loaded
