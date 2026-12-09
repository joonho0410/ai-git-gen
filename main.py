"""AI 기반 Git 커밋/PR 자동 생성기 실행 파일.

사용 예)
    python main.py commit
    python main.py pr --base main
    python main.py all --dry-run
"""

import sys

if sys.version_info < (3, 10):
    sys.exit("[ERROR] Python 3.10 이상이 필요합니다.")

from gitgen.cli import main  # noqa: E402

if __name__ == "__main__":
    main()
