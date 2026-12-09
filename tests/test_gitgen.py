"""외부 네트워크 없이 실행되는 테스트.

    python -m unittest discover -s tests -v

AI API는 로컬 가짜 서버(ANTHROPIC_BASE_URL)로 대체해 요청 구성/응답 처리/오류 처리를 검증한다.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from gitgen import ai_client, cli, dotenv, formatter, safe_mode
from gitgen.git_collector import FileDiff, parse_status, split_diff

# 실제 키처럼 보이는 문자열이 저장소에 그대로 남지 않도록 조합해서 만든다.
FAKE_ANTHROPIC_KEY = "sk-" + "ant-" + "api03-" + "x" * 30
FAKE_GITHUB_TOKEN = "gh" + "p_" + "A1b2C3d4" * 5


# ---------------------------------------------------------------------------
# safe mode
# ---------------------------------------------------------------------------
class SafeModeTest(unittest.TestCase):
    def test_masks_keys_emails_and_assignments(self):
        text = (
            f'+API_KEY = "{FAKE_ANTHROPIC_KEY}"\n'
            f"+token: {FAKE_GITHUB_TOKEN}\n"
            "+contact = dev.team@example.com\n"
            '+password = "hunter2!"\n'
            "+DB_PASSWORD=supersecretvalue123\n"
            "+aws = AKIAIOSFODNN7EXAMPLE\n"
            "+phone 010-1234-5678\n"
        )
        from collections import Counter

        counter: Counter = Counter()
        masked = safe_mode.mask_text(text, counter)
        for secret in (FAKE_ANTHROPIC_KEY, FAKE_GITHUB_TOKEN, "dev.team@example.com", "hunter2!",
                       "supersecretvalue123", "AKIAIOSFODNN7EXAMPLE", "010-1234-5678"):
            self.assertNotIn(secret, masked)
        self.assertIn("API_KEY", masked)  # 변수명은 남는다
        self.assertGreaterEqual(sum(counter.values()), 7)

    def test_already_masked_value_is_not_masked_again(self):
        from collections import Counter

        counter: Counter = Counter()
        masked = safe_mode.mask_text(
            f'+api_key = "{FAKE_ANTHROPIC_KEY}"\n+token: "{FAKE_GITHUB_TOKEN}"\n+password = "hunter2!"\n', counter
        )
        # 구체적인 종류 표시가 SECRET으로 덮어써지지 않고, 값 1개당 1건으로 센다
        self.assertIn('api_key = "[MASKED:API_KEY]"', masked)
        self.assertIn('token: "[MASKED:GITHUB_TOKEN]"', masked)
        self.assertIn('password = "[MASKED:SECRET]"', masked)
        self.assertEqual(counter, Counter({"ANTHROPIC_KEY": 1, "GITHUB_TOKEN": 1, "SECRET_ASSIGNMENT": 1}))

    def test_masks_documents_line_values(self):
        doc = (
            '+password="hello world"\n'
            "+password=1234\n"
            "+DB password: my pass 99\n"
            "+비밀번호: 한글 비번 1234\n"
            "+  api_token: abc\n"
            "+password=\n"
            "+next line stays\n"
            "+암호화 방식: AES-256\n"
        )
        sent, report = safe_mode.apply_safe_mode([FileDiff("docs/test.txt", doc)])
        text = sent[0].text
        for secret in ("hello world", "1234", "my pass 99", "한글 비번", "abc"):
            self.assertNotIn(secret, text)
        self.assertIn('+password="[MASKED:SECRET]"', text)
        self.assertIn("+비밀번호: [MASKED:SECRET]", text)
        self.assertIn("+password=\n+next line stays", text)  # 빈 값은 다음 줄로 넘어가 가리지 않는다
        self.assertIn("AES-256", text)  # "암호화"는 비밀번호가 아님
        more, _ = safe_mode.apply_safe_mode([FileDiff("README.md", "+max_tokens: 16000\n+x-api-key: $AI_API_KEY\n")])
        self.assertIn("max_tokens: 16000", more[0].text)  # tokens(복수)는 비밀값 이름이 아님
        self.assertIn("x-api-key: $AI_API_KEY", more[0].text)  # 환경변수 참조는 그대로
        self.assertEqual(report.masked["SECRET_ASSIGNMENT"], 5)

    def test_code_files_keep_code_but_mask_quoted(self):
        code = '+password = get_password()\n+token = None\n+password = "hello world"\n+API_KEY=abcdef1234567890\n'
        sent, _ = safe_mode.apply_safe_mode([FileDiff("app/settings.py", code)])
        text = sent[0].text
        self.assertIn("+password = get_password()", text)
        self.assertIn("+token = None", text)
        self.assertIn('+password = "[MASKED:SECRET]"', text)
        self.assertIn("+API_KEY=[MASKED:SECRET]", text)

    def test_does_not_mask_plain_code(self):
        code = '+api_key = os.environ.get("ANTHROPIC_API_KEY")\n+token = get_token()\n'
        self.assertEqual(safe_mode.mask_text(code), code)

    def test_limits_files_and_lines(self):
        files = [FileDiff(f"f{i}.py", "".join(f"+line {j}\n" for j in range(50))) for i in range(15)]
        sent, report = safe_mode.apply_safe_mode(files, max_files=10, max_lines=120)
        self.assertEqual(len(sent), 3)  # 50 + 50 + 20(잘림)
        self.assertLessEqual(report.sent_lines, 121)  # 120줄 + 생략 안내 1줄
        self.assertEqual(report.truncated_files, ["f2.py"])
        self.assertEqual(len(report.omitted_files), 12)

    def test_excludes_sensitive_files(self):
        files = [FileDiff(".env", "+KEY=abc\n"), FileDiff("app.py", "+print(1)\n")]
        sent, report = safe_mode.apply_safe_mode(files)
        self.assertEqual([f.path for f in sent], ["app.py"])
        self.assertEqual(report.excluded_files, [".env"])


# ---------------------------------------------------------------------------
# .env 로딩
# ---------------------------------------------------------------------------
class DotenvTest(unittest.TestCase):
    def test_parse(self):
        values = dotenv.parse_dotenv(
            '# 주석\n\nANTHROPIC_API_KEY="abc def"\nexport AI_API_KEY=xyz  # 메모\nBROKEN LINE\nEMPTY=\n'
        )
        self.assertEqual(values, {"ANTHROPIC_API_KEY": "abc def", "AI_API_KEY": "xyz", "EMPTY": ""})

    def test_load_does_not_override_existing(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, ".env")
            with open(path, "w") as f:
                f.write("GITGEN_TEST_A=from_file\nGITGEN_TEST_B=from_file\n")
            os.environ["GITGEN_TEST_A"] = "from_env"
            try:
                loaded = dotenv.load_dotenv(path)
                self.assertEqual(loaded, ["GITGEN_TEST_B"])
                self.assertEqual(os.environ["GITGEN_TEST_A"], "from_env")
                self.assertEqual(os.environ["GITGEN_TEST_B"], "from_file")
            finally:
                os.environ.pop("GITGEN_TEST_A", None)
                os.environ.pop("GITGEN_TEST_B", None)
        self.assertEqual(dotenv.load_dotenv("/nonexistent/.env"), [])


# ---------------------------------------------------------------------------
# formatter (후처리 + 검증)
# ---------------------------------------------------------------------------
class FormatterTest(unittest.TestCase):
    def test_commit_render_and_validate(self):
        r = formatter.render_commit(
            {"type": "feat", "scope": "cli", "subject": "커밋 메시지 생성 명령 추가.",
             "body": ["- cli.py에 commit 명령 추가", "* 길이 검증 적용"]}
        )
        self.assertEqual(r.text.splitlines()[0], "feat(cli): 커밋 메시지 생성 명령 추가")
        self.assertIn("- cli.py에 commit 명령 추가", r.text)
        self.assertNotIn("- - ", r.text)
        self.assertEqual(formatter.validate_commit_message(r.text), [])

    def test_commit_title_is_trimmed_to_72(self):
        r = formatter.render_commit({"type": "fix", "scope": "very-long-scope", "subject": "word " * 30, "body": []})
        self.assertLessEqual(len(r.text), 72)
        self.assertTrue(r.notes)

    def test_pr_body_has_sections_even_if_empty(self):
        title, body = formatter.render_pr({"title": "x" * 100, "why": ["배경"], "what": [], "how_to_test": ["실행"]})
        self.assertLessEqual(len(title.text), 80)
        self.assertEqual(formatter.validate_pr_body(body.text), [])
        self.assertIn("## What\n- (작성 필요)", body.text)

    def test_validate_pr_body_detects_missing(self):
        issues = formatter.validate_pr_body("## Why\n- a\n\n## What\n")
        self.assertTrue(any("What" in i for i in issues))
        self.assertTrue(any("How to Test" in i for i in issues))


# ---------------------------------------------------------------------------
# git 출력 파싱
# ---------------------------------------------------------------------------
class GitParseTest(unittest.TestCase):
    def test_parse_status(self):
        branch, entries = parse_status("## feature/x...origin/feature/x [ahead 1]\n M a.py\nA  b.py\n?? c.py\n")
        self.assertEqual(branch, "feature/x")
        self.assertEqual([e.path for e in entries], ["a.py", "b.py", "c.py"])
        self.assertEqual(entries[2].label, "새 파일(untracked)")

    def test_split_diff(self):
        diff = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n+x\ndiff --git a/b.py b/b.py\n-y\n"
        files = split_diff(diff)
        self.assertEqual([f.path for f in files], ["a.py", "b.py"])
        self.assertEqual((files[0].added, files[1].removed), (1, 1))


# ---------------------------------------------------------------------------
# AI API (가짜 서버) + CLI 전체 흐름
# ---------------------------------------------------------------------------
class FakeAPI(BaseHTTPRequestHandler):
    responses: list[tuple[int, dict]] = []
    requests: list[dict] = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers["content-length"])
        FakeAPI.requests.append(
            {"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
             "body": json.loads(self.rfile.read(length))}
        )
        status, payload = FakeAPI.responses.pop(0)
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def ok_message(data: dict) -> dict:
    return {
        "model": "claude-opus-5-5",
        "stop_reason": "end_turn",
        "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
        "usage": {"input_tokens": 1200, "output_tokens": 300},
    }


ALL_RESULT = {
    "summary": "계산기 모듈에 나눗셈 함수를 추가했습니다.",
    "commit": {"type": "feat", "scope": "calc", "subject": "나눗셈 함수 추가", "body": ["calc.py에 divide 추가"]},
    "pr": {"title": "feat: 나눗셈 함수 추가", "why": ["나눗셈 기능 요청"], "what": ["calc.py에 divide 추가"],
           "how_to_test": ["python -c 'import calc; print(calc.divide(4, 2))'"]},
}


class CLIFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeAPI)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        FakeAPI.responses, FakeAPI.requests = [], []
        self.tmp = tempfile.TemporaryDirectory()
        self.old_cwd = os.getcwd()
        os.chdir(self.tmp.name)
        git = ["git", "-c", "user.name=test", "-c", "user.email=test@localhost"]
        subprocess.run(["git", "init", "-q", "-b", "main"], check=True)
        with open("calc.py", "w") as f:
            f.write("def add(a, b):\n    return a + b\n")
        subprocess.run(git + ["add", "."], check=True)
        subprocess.run(git + ["commit", "-qm", "init"], check=True)
        self.env = {k: os.environ.get(k) for k in (
            "ANTHROPIC_API_KEY", "AI_API_KEY", "ANTHROPIC_BASE_URL", "AI_BASE_URL", "AI_PROVIDER", "AI_MODEL")}
        for k in self.env:
            os.environ.pop(k, None)
        os.environ["ANTHROPIC_API_KEY"] = "test-key"
        os.environ["AI_PROVIDER"] = "anthropic"
        os.environ["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{self.server.server_port}"
        self.old_env_file = cli.DEFAULT_ENV_FILE
        cli.DEFAULT_ENV_FILE = os.path.join(self.tmp.name, "no-such.env")

    def tearDown(self):
        cli.DEFAULT_ENV_FILE = self.old_env_file
        os.chdir(self.old_cwd)
        self.tmp.cleanup()
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def run_cli(self, *argv) -> tuple[int, str]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = cli.run(list(argv))
        return code, buf.getvalue()

    def change_file(self):
        with open("calc.py", "a") as f:
            f.write(f"\ndef divide(a, b):\n    # owner: someone@example.com\n    return a / b\n")

    def test_no_changes(self):
        code, out = self.run_cli("commit")
        self.assertEqual(code, 0)
        self.assertIn("변경 사항이 없습니다", out)
        self.assertEqual(FakeAPI.requests, [])

    def test_missing_api_key(self):
        os.environ.pop("ANTHROPIC_API_KEY")
        code, out = self.run_cli("commit")
        self.assertEqual(code, 1)
        self.assertIn("AI_API_KEY 환경변수가 설정되지 않았습니다", out)

    def test_env_file_provides_key(self):
        self.change_file()
        os.environ.pop("ANTHROPIC_API_KEY")
        env_path = os.path.join(self.tmp.name, "keys.env")
        with open(env_path, "w") as f:
            f.write('ANTHROPIC_API_KEY="key-from-file"\n')
        FakeAPI.responses = [(200, ok_message({"summary": "s", "commit": ALL_RESULT["commit"]}))]
        try:
            code, out = self.run_cli("commit", "--env-file", env_path)
            self.assertEqual(code, 0, out)
            self.assertEqual(FakeAPI.requests[0]["headers"]["x-api-key"], "key-from-file")
            self.assertIn("환경변수 로드: ANTHROPIC_API_KEY", out)
            self.assertNotIn("key-from-file", out)  # 키 값은 출력하지 않는다
        finally:
            os.environ.pop("ANTHROPIC_API_KEY", None)

    def test_neito_openai_compatible_flow(self):
        self.change_file()
        os.environ.pop("ANTHROPIC_API_KEY")
        os.environ["AI_PROVIDER"] = "neito-openai"
        os.environ["AI_API_KEY"] = "sk-cody-test"
        # 사용자가 전체 경로를 적어도 /chat/completions 가 중복되지 않아야 한다
        os.environ["AI_BASE_URL"] = os.environ.pop("ANTHROPIC_BASE_URL") + "/v1/chat/completions"
        content = "```json\n" + json.dumps(ALL_RESULT, ensure_ascii=False) + "\n```"
        FakeAPI.responses = [(200, {
            "model": "gpt-5-mini",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 900, "completion_tokens": 250},
        })]
        code, out = self.run_cli("all")
        self.assertEqual(code, 0, out)
        req = FakeAPI.requests[0]
        self.assertEqual(req["path"], "/v1/chat/completions")
        self.assertEqual(req["headers"]["authorization"], "Bearer sk-cody-test")
        self.assertNotIn("x-api-key", req["headers"])
        self.assertEqual(req["body"]["model"], "gpt-5-mini")
        self.assertEqual([m["role"] for m in req["body"]["messages"]], ["system", "user"])
        self.assertNotIn("temperature", req["body"])
        self.assertNotIn("reasoning_effort", req["body"])
        self.assertIn("provider=neito-openai", out)
        self.assertIn("feat(calc): 나눗셈 함수 추가", out)
        self.assertIn("input=900 output=250", out)

    def test_neito_length_and_bad_shape(self):
        self.change_file()
        os.environ["AI_PROVIDER"] = "neito-openai"
        os.environ["AI_BASE_URL"] = os.environ.pop("ANTHROPIC_BASE_URL") + "/v1"
        FakeAPI.responses = [
            (200, {"choices": [{"finish_reason": "length", "message": {"content": ""}}]}),
            (200, {"choices": [{"finish_reason": "stop", "message": {"content": '{"summary": "s"}'}}]}),
            (404, {"error": {"message": "Not Found", "type": "invalid_request_error"}}),
        ]
        code, out = self.run_cli("commit")
        self.assertEqual(code, 1)
        self.assertIn("max_tokens 한도", out)
        code, out = self.run_cli("commit")
        self.assertEqual(code, 1)
        self.assertIn("commit 항목이 없습니다", out)
        code, out = self.run_cli("commit")
        self.assertIn("HTTP 404", out)
        self.assertIn("AI_BASE_URL", out)

    def test_neito_messages_flow(self):
        self.change_file()
        os.environ.pop("AI_PROVIDER")  # sk-ant- 가 아닌 키 → neito (Messages 형식) 자동 선택
        os.environ["AI_BASE_URL"] = os.environ.pop("ANTHROPIC_BASE_URL") + "/v1"  # 끝의 /v1 은 떼어 낸다
        FakeAPI.responses = [(200, ok_message({"summary": "s", "commit": ALL_RESULT["commit"]}))]
        code, out = self.run_cli("commit")
        self.assertEqual(code, 0, out)
        req = FakeAPI.requests[0]
        self.assertEqual(req["path"], "/v1/messages")
        self.assertEqual(req["headers"]["x-api-key"], "test-key")
        self.assertEqual(req["body"]["model"], "claude-opus-4-8")
        self.assertNotIn("fallbacks", req["body"])

    def test_provider_auto_detect(self):
        os.environ.pop("AI_PROVIDER")
        os.environ["ANTHROPIC_API_KEY"] = "sk-" + "ant-whatever"
        self.assertEqual(ai_client.resolve_provider().name, "anthropic")
        os.environ["ANTHROPIC_API_KEY"] = "sk-cody-live-whatever"
        self.assertEqual(ai_client.resolve_provider().name, "neito")
        self.assertEqual(ai_client.resolve_provider("openai").name, "openai")

    def test_all_flow_single_call(self):
        self.change_file()
        FakeAPI.responses = [(200, ok_message(ALL_RESULT))]
        code, out = self.run_cli("all", "--model", "claude-opus-5-5", "--max-tokens", "5000", "--effort", "low")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(FakeAPI.requests), 1)
        req = FakeAPI.requests[0]
        self.assertEqual(req["headers"]["x-api-key"], "test-key")
        self.assertEqual(req["body"]["max_tokens"], 5000)
        self.assertEqual(req["body"]["output_config"]["effort"], "low")
        self.assertNotIn("temperature", req["body"])
        sent = req["body"]["messages"][0]["content"]
        self.assertIn("divide", sent)
        self.assertNotIn("someone@example.com", sent)  # safe-mode 기본 ON
        for header in ("Change Summary", "Commit Message", "PR Title", "PR Body", "## How to Test"):
            self.assertIn(header, out)
        self.assertIn("feat(calc): 나눗셈 함수 추가", out)
        self.assertIn("AI API 호출 횟수: 1회", out)

    def test_no_safe_mode_sends_raw(self):
        self.change_file()
        FakeAPI.responses = [(200, ok_message({"summary": "s", "commit": ALL_RESULT["commit"]}))]
        code, out = self.run_cli("commit", "--no-safe-mode")
        self.assertEqual(code, 0, out)
        self.assertIn("someone@example.com", FakeAPI.requests[0]["body"]["messages"][0]["content"])

    def test_temperature_uses_legacy_version(self):
        self.change_file()
        FakeAPI.responses = [(200, ok_message({"summary": "s", "commit": ALL_RESULT["commit"]}))]
        code, out = self.run_cli("commit", "--model", "claude-sonnet-4-6", "--temperature", "0.2")
        self.assertEqual(code, 0, out)
        req = FakeAPI.requests[0]
        self.assertEqual(req["body"]["temperature"], 0.2)
        self.assertEqual(req["headers"]["anthropic-version"], ai_client.ANTHROPIC_LEGACY_API_VERSION)
        self.assertNotIn("fallbacks", req["body"])

    def test_auth_error_message(self):
        self.change_file()
        FakeAPI.responses = [(401, {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}})]
        code, out = self.run_cli("pr")
        self.assertEqual(code, 1)
        self.assertIn("HTTP 401", out)
        self.assertIn("authentication_error", out)

    def test_network_error_message(self):
        self.change_file()
        os.environ["ANTHROPIC_BASE_URL"] = "http://127.0.0.1:9"  # 닫힌 포트
        code, out = self.run_cli("commit")
        self.assertEqual(code, 1)
        self.assertIn("네트워크 오류", out)

    def test_max_tokens_truncation(self):
        self.change_file()
        FakeAPI.responses = [(200, {"stop_reason": "max_tokens", "content": [], "usage": {}})]
        code, out = self.run_cli("commit", "--max-tokens", "10")
        self.assertEqual(code, 1)
        self.assertIn("max_tokens", out)

    def test_dry_run_does_not_call_api(self):
        self.change_file()
        os.environ.pop("ANTHROPIC_API_KEY")
        code, out = self.run_cli("commit", "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertEqual(FakeAPI.requests, [])
        self.assertIn("<diff>", out)


if __name__ == "__main__":
    unittest.main()
