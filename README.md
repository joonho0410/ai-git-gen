# AI Git Commit / PR Generator

`git status`, `git diff` 결과를 AI API(코디세이 네이토 게이트웨이 또는 Anthropic Claude API)에 보내 **커밋 메시지**와 **Pull Request 초안(제목/본문)** 을 만들어 주는 Python CLI 도구입니다.

- 명령 1회 = AI API 호출 1회 (`commit` / `pr` / `all`)
- 결과는 JSON 스키마로 받아 프로그램이 템플릿을 조립 → 길이·형식 규칙을 항상 검증/후처리
- 안전 모드(기본 ON): API Key·토큰·이메일 등 마스킹, 민감 파일 제외, 전송량 제한
- 결과는 **초안**입니다. 터미널에 출력만 하며 `git commit`, `git push`, PR 생성은 하지 않습니다.

```
git status ─┐                     ┌─ 안전 모드(마스킹/제한) ─┐
            ├─> 변경 사항 수집 ───┤                          ├─> 프롬프트 구성 ─> AI API (1회)    
git diff  ──┘                     └──────────────────────────┘                          │
                                                                                       v
                       터미널 출력 <── 검증(길이/섹션/불릿) <── 후처리(템플릿 조립) <── JSON 응답
```

---

## 1. 설치

필요 환경: Python 3.10 이상, Git

```bash
git clone <이 리포지토리 URL>
cd <리포지토리 폴더>

python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt    # 외부 의존성은 requests 하나
```

## 2. 환경변수(API Key) 설정

API Key는 코드에 넣지 않고 **환경변수로** 읽습니다. 다음 키를 쓸 수 있습니다.

| 키 | 발급처 | provider | 요청 주소 / 인증 헤더 |
|---|---|---|---|
| 코디세이 **네이토** 키 (Anthropic 호환) | 코디세이 네이토 콘솔 | `neito` (기본) | `POST https://copa.codyssey.kr/v1/messages` / `x-api-key` |
| 코디세이 네이토 키 (OpenAI 호환) | 코디세이 네이토 콘솔 | `neito-openai` | `POST https://copa.codyssey.kr/v1/chat/completions` / `Authorization: Bearer` |
| Anthropic 공식 키 (`sk-ant-…`) | [Claude Console](https://platform.claude.com/) (claude.ai Pro/Max 구독과는 별도 결제) | `anthropic` | `POST https://api.anthropic.com/v1/messages` / `x-api-key` |
| 그 밖의 OpenAI 호환 키 | 각 서비스 | `openai` | `AI_BASE_URL` + `/chat/completions` / `Authorization: Bearer` |

provider는 `--provider` 옵션 → `AI_PROVIDER` 환경변수 → 키 모양(`sk-ant-`로 시작하면 `anthropic`, 그 외는 `neito`) 순서로 정해집니다. 키 종류와 provider가 맞지 않으면 401/403 오류가 나고, 도구가 provider를 바꾸라고 안내합니다.

### 방법 1: `.env` 파일 (권장)

```bash
cp .env.example .env      # 도구 폴더(main.py가 있는 곳)에 복사
chmod 600 .env            # 내 계정만 읽을 수 있게 (macOS / Linux)
```

`.env`를 열어 `YOUR_KEY` 자리에 발급받은 키를 넣습니다. 나머지 항목은 필요할 때만 주석을 풀어 씁니다.

```dotenv
AI_API_KEY=발급받은_키
# AI_PROVIDER=neito          # neito | neito-openai | anthropic | openai
# AI_MODEL=claude-sonnet-4   # 비우면 provider 기본 모델
# AI_BASE_URL=https://copa.codyssey.kr
```

- 실행할 때마다 `.env`를 읽어 **환경변수로 등록**합니다. 로그에는 키 이름만 나오고 값은 출력하지 않습니다.
- `.env`는 `.gitignore`에 들어 있어 커밋되지 않습니다. 저장소에 올라가는 것은 키가 없는 `.env.example`뿐입니다.
- 도구 폴더의 `.env`를 읽으므로 다른 프로젝트 루트에서 실행해도 같은 키를 씁니다. 다른 파일을 쓰려면 `--env-file PATH`로 지정합니다.
- 안전 모드는 diff에 `.env` 파일이 있어도 그 내용을 전송하지 않습니다.

> README, 코드, `.env.example`처럼 커밋되는 파일에는 실제 키를 절대 적지 마세요. 공개 저장소에 올라간 키는 바로 악용될 수 있습니다. 실수로 올렸다면 발급한 콘솔에서 그 키를 즉시 폐기(revoke)하고 새로 발급하세요.

### 방법 2: 터미널에서 직접 설정

```bash
# macOS / Linux (현재 터미널에만 적용, 계속 쓰려면 ~/.zshrc 등에 추가)
export AI_API_KEY="YOUR_KEY"

# Windows PowerShell
$env:AI_API_KEY="YOUR_KEY"
```

| 환경변수 | 설명 |
|---|---|
| `AI_API_KEY` | API Key (필수). `ANTHROPIC_API_KEY` 이름도 인식 (`AI_API_KEY`가 우선) |
| `AI_PROVIDER` | `neito` / `neito-openai` / `anthropic` / `openai` |
| `AI_MODEL` | 사용할 모델. `--model`이 우선 |
| `AI_BASE_URL` | API 주소. `https://copa.codyssey.kr/v1/messages`처럼 전체 경로를 적어도 됩니다 |

이미 설정된 환경변수가 `.env`보다 우선합니다.

### 네이토에서 쓸 수 있는 모델

`GET https://copa.codyssey.kr/v1/models`로 확인한 목록입니다 (2026-12 기준).

- Anthropic 호환(`neito`): `claude-opus-4-8` (기본), `claude-opus-4-7`, `claude-sonnet-4`, `claude-haiku-4`
- OpenAI 호환(`neito-openai`): `gpt-5-mini` (기본), `gpt-5.4`, `gpt-5.4-mini`, `gpt-5.5`, `gemini-3-flash`, `gemini-3.1-flash-lite`, `gemini-3.1-pro`

## 3. 사용법

**Git 저장소의 루트 디렉토리(.git이 있는 곳)** 에서 실행합니다. 다른 프로젝트에 쓰려면 그 프로젝트 루트에서 이 저장소의 `main.py`를 경로로 실행하세요.

```bash
cd ~/my-project
python ~/tools/ai-git-gen/main.py commit
```

### 명령

| 명령 | 설명 |
|---|---|
| `python main.py commit` | 커밋 메시지 생성 |
| `python main.py pr` | PR 제목 + 본문(Why / What / How to Test) 생성 |
| `python main.py all` | 변경 요약 + 커밋 메시지 + PR 초안을 **한 번의 API 호출**로 생성 |

### 주요 옵션

| 옵션 | 기본값 | 설명 |
|---|---|---|
| `--provider` | 자동 | `neito` / `neito-openai` / `anthropic` / `openai` ([2장](#2-환경변수api-key-설정) 참고) |
| `--model` | provider별 (`neito`: `claude-opus-4-8`) | 사용할 모델 |
| `--max-tokens` | Messages 형식 `16000` / OpenAI 형식 `4000` | 응답 최대 토큰 수(모델의 사고 토큰 포함). 너무 작으면 응답이 잘려 오류 처리됨 |
| `--effort` | Messages 형식 `medium` / OpenAI 형식 미전송 | 모델이 얼마나 깊게 생각할지 (`low`/`medium`/`high`/`xhigh`/`max`/`off`) |
| `--temperature` | 미전송 | 샘플링 무작위성 0.0~1.0. 아래 [파라미터 설명](#5-api-파라미터가-결과에-주는-영향) 참고 |
| `--source` | `auto` | 수집 범위: `auto`(staged가 있으면 staged만, 없으면 작업 트리 전체) / `staged` / `all` |
| `--base` | 없음 | PR용 기준 브랜치. 지정하면 `git diff <base>...HEAD` 로 브랜치의 커밋된 변경을 수집 |
| `--context` | 없음 | 변경 이유·요구사항 등 diff에 드러나지 않는 맥락 (Why 섹션 품질이 좋아짐) |
| `--lang` | `ko` | 출력 언어 `ko` / `en` |
| `--safe-mode` / `--no-safe-mode` | ON | 민감정보 마스킹 + 전송량 제한 |
| `--max-files` / `--max-lines` | `10` / `200` | 안전 모드에서 전송할 최대 파일 수 / diff 줄 수 |
| `--dry-run` | - | API를 호출하지 않고, 전송될 헤더·파라미터·프롬프트만 출력 (API Key 불필요) |
| `--save PATH` | - | 커밋 메시지를 파일로 저장 → 검토 후 `git commit -F PATH` |
| `--env-file PATH` | 도구 폴더의 `.env` | API Key를 읽을 파일 |
| `--timeout` | `120` | 요청 타임아웃(초) |

### 사용 예시

```bash
# 1) 커밋 메시지: 스테이징한 변경으로 생성하고 파일로 저장해 커밋
git add -A
python main.py commit --save .commit_msg.txt
git commit -F .commit_msg.txt        # 내용 검토/수정 후 실행

# 2) PR 초안: feature 브랜치에서 main 대비 커밋된 변경으로 생성
git switch feature/login
python main.py pr --base main --context "로그인 실패 시 원인을 알 수 없다는 CS 문의가 많았음"

# 3) 한 번에: 변경 요약 + 커밋 + PR
python main.py all

# 4) 파라미터 바꿔 보기
python main.py commit --effort low --max-tokens 4000
python main.py commit --model claude-sonnet-4 --temperature 0.2 --effort off
python main.py commit --provider neito-openai --model gpt-5-mini

# 5) 무엇이 전송되는지 먼저 확인 (API 호출 없음)
python main.py all --dry-run
```

## 4. 출력 예시

> 아래는 네이토 키(`claude-opus-4-8`)로 이 저장소를 대상으로 실제 실행한 결과입니다. 같은 변경이라도 실행할 때마다 표현은 달라질 수 있습니다.

### 커밋 메시지 (`python main.py commit`)

이 저장소의 네이토 지원 변경을 staged 한 뒤 실행했습니다. 이 결과를 검토해 실제 커밋 `feat(ai_client): 네이토 등 멀티 provider 지원 추가`에 그대로 썼습니다.

```text
$ python main.py commit --max-lines 400 --context "코디세이 네이토 키로 401/403이 나던 문제: 요청 경로와 인증 헤더를 네이토 형식에 맞춤" --save .commit_msg.txt
[INFO] /Users/me/ai-git-gen/.env 에서 환경변수 로드: ANTHROPIC_API_KEY
[INFO] 현재 브랜치: feature/neito-provider
[INFO] Git status 수집 완료: 4개 파일 변경 감지
[INFO] Git diff 수집 완료: 4개 파일, 757줄 (staged 변경 (`git diff --cached`))
[INFO] safe-mode ON: 마스킹 2건, 전송 401/757줄 (최대 10파일/400줄)
[INFO]   - 마스킹 SECRET_ASSIGNMENT: 2건
[WARN] 파일 수/줄 수 제한으로 제외(파일명만 전달): gitgen/formatter.py, tests/test_gitgen.py
[WARN] 줄 수 제한으로 일부만 전송: gitgen/cli.py
[INFO] AI API 요청 중... (provider=neito, POST https://copa.codyssey.kr/v1/messages)
[INFO]   model=claude-opus-4-8, max_tokens=16000, effort=medium, temperature=-
[INFO] AI API 호출 횟수: 1회 | 응답 모델: claude-opus-4-8 | 토큰 input=11111 output=434
[DONE] 커밋 메시지 생성 완료

---------------------- Change Summary ----------------------
AI 클라이언트에 provider 추상화를 도입해 네이토 게이트웨이(Anthropic/OpenAI 호환), Anthropic 공식, OpenAI 호환 API를 선택적으로 호출할 수 있게 했다. 네이토 키로 발생하던 401/403 문제를 요청 경로와 인증 헤더를 형식에 맞춰 해결했다.

변경 파일:
  M  gitgen/ai_client.py  (수정)
  M  gitgen/cli.py  (수정)
  M  gitgen/formatter.py  (수정)
  M  tests/test_gitgen.py  (수정)

---------------------- Commit Message ----------------------
feat(ai_client): 네이토 등 멀티 provider 지원 추가

- ai_client.py에 Provider 데이터클래스와 PROVIDERS 목록, resolve_provider/resolve_base_url/endpoint_url을 추가해 anthropic/openai 요청 형식을 분기 처리
- build_request와 send를 kind별로 분리하고 OpenAI 호환은 Authorization Bearer, Anthropic은 x-api-key로 인증 헤더 설정
- parse_openai_response와 extract_json을 추가하고 코드 블록 포함 응답 파싱 및 상태코드별 힌트(401/403/405/502 등) 보강
------------------------------------------------------------
[INFO] 후처리: 본문 불릿 4개 중 앞의 3개만 남겼습니다.
[CHECK] 형식 검증 통과 (제목 길이 / 템플릿 섹션 / 불릿)
[INFO] 커밋 메시지를 .commit_msg.txt 에 저장했습니다. 검토 후: git commit -F .commit_msg.txt
[INFO] 생성된 문구는 초안입니다. 내용을 검토한 뒤 적용하세요.
```

### 변경 요약 + 커밋 + PR 한 번에 (`python main.py all --base <첫 커밋>`)

```text
[INFO] AI API 요청 중... (provider=anthropic, POST https://copa.codyssey.kr/v1/messages)
[INFO]   model=claude-opus-4-8, max_tokens=16000, effort=medium, temperature=-
[INFO] AI API 호출 횟수: 1회 | 응답 모델: claude-opus-4-8 | 토큰 input=7252 output=848
[DONE] 커밋 메시지 + PR 초안 생성 완료

---------------------- Change Summary ----------------------
git status와 git diff 결과를 Claude API에 보내 커밋 메시지와 PR 초안을 생성하는 Python CLI 도구를 추가했습니다. 안전 모드 마스킹, 전송량 제한, 프롬프트 구성, 출력 포맷팅 등 전체 파이프라인을 구성했습니다.

---------------------- Commit Message ----------------------
feat(gitgen): git diff 기반 커밋/PR 초안 자동 생성 도구 추가

- ai_client.py와 prompts.py로 Claude API 호출 및 프롬프트 구성, formatter.py로 출력 포맷 조립
- git_collector.py로 status/diff 수집, safe_mode.py로 민감정보 마스킹 및 전송량 제한 추가
- cli.py에 commit/pr/all 명령과 옵션 처리 추가, README.md에 설치·사용법 문서화

------------------------- PR Title -------------------------
feat: git diff 기반 커밋/PR 초안 자동 생성 기능 추가

------------------------- PR Body --------------------------
## Why
- 커밋 메시지와 PR 설명 작성에 시간이 들고 팀원마다 형식이 달라 리뷰가 어려웠습니다
- 민감정보가 외부 API로 전송되는 것을 막을 안전 장치가 필요했습니다

## What
- cli.py에 commit/pr/all 명령과 model, effort, source, base, context 등 옵션 처리 추가
- git_collector.py로 git status/diff 수집, prompts.py로 프롬프트 구성, ai_client.py로 Claude API 1회 호출
- safe_mode.py로 API Key·토큰·이메일 마스킹과 민감 파일 제외, 파일/줄 수 전송 제한 추가
- formatter.py로 JSON 응답을 템플릿으로 조립하고 길이·섹션·불릿 형식 검증
- dotenv.py로 .env 파일에서 API Key 로드, .env.example과 .gitignore, README.md 문서 추가

## How to Test
- pip install -r requirements.txt 후 ANTHROPIC_API_KEY를 .env에 설정
- python main.py all --dry-run 으로 API 호출 없이 전송될 프롬프트와 파라미터 확인
- git add 후 python main.py commit 실행해 커밋 메시지 생성 확인
- python -m pytest tests/test_gitgen.py 로 테스트 실행
------------------------------------------------------------
[CHECK] 형식 검증 통과 (제목 길이 / 템플릿 섹션 / 불릿)
```

> 검토 포인트: 마지막 불릿의 `pytest`는 requirements에 없습니다. 이 저장소에서는 `python -m unittest discover -s tests`가 맞으므로, 실제 PR에 쓸 때는 이렇게 고쳐야 합니다. AI 초안을 그대로 쓰지 않고 검토해야 하는 이유입니다. (이 실행은 provider를 직접 `anthropic` + 네이토 주소로 지정했던 시점의 결과입니다. 지금은 기본값 `neito`가 같은 요청을 보냅니다.)

### 오류/예외 상황

```text
$ python main.py commit            # API Key 미설정
[ERROR] AI_API_KEY 환경변수가 설정되지 않았습니다.
        도구 폴더의 .env 파일에 AI_API_KEY=YOUR_KEY 를 적거나 (cp .env.example .env), 예) export AI_API_KEY="YOUR_KEY" 로 설정하세요. (ANTHROPIC_API_KEY 이름도 인식합니다)

$ python main.py commit            # 변경 사항 없음
[INFO] 현재 브랜치: main
[INFO] Git status 수집 완료: 0개 파일 변경 감지
[INFO] 변경 사항이 없습니다. 커밋 메시지를 생성하지 않고 종료합니다.

$ python main.py commit --provider anthropic   # 네이토 키를 Anthropic 공식 서버로 보냄 (실제 겪은 오류)
[ERROR] API 호출 실패 (HTTP 401, authentication_error): invalid x-api-key
        API Key가 올바르지 않거나, 키를 발급한 곳과 다른 서버로 요청했습니다. AI_API_KEY와 --provider(AI_PROVIDER)를 확인하세요.
[INFO] AI API 호출 횟수: 1회 (실패)

$ python main.py commit --provider neito-openai   # Anthropic 호환 네이토 키를 OpenAI 경로로 보냄 (실제 겪은 오류)
[ERROR] API 호출 실패 (HTTP 403, permission_error): This API key is not allowed for the OpenAI-compatible API. Use an OpenAI-compatible key.
        이 API Key로는 해당 API/모델을 쓸 수 없습니다. 키 종류(Anthropic 호환 / OpenAI 호환)에 맞는 --provider를 쓰세요. (예: neito ↔ neito-openai)

$ python main.py commit --model claude-opus-5-5   # 네이토에 없는 모델 (실제 겪은 오류)
[ERROR] API 호출 실패 (HTTP 404, not_found_error): Model not found.
        요청 경로나 모델 이름이 잘못되었습니다. AI_BASE_URL, --provider, --model 값을 확인하세요. (네이토 모델 예: claude-opus-4-8, claude-sonnet-4)

$ python main.py commit            # 네트워크 끊김
[ERROR] 네트워크 오류로 API 서버(https://copa.codyssey.kr/v1/messages)에 연결하지 못했습니다: ConnectionError
        인터넷 연결, 프록시, 방화벽, AI_BASE_URL 설정을 확인하세요.

$ cd src && python ../main.py commit   # 저장소 루트가 아님
[ERROR] 현재 디렉토리가 Git 저장소 루트가 아닙니다. `git init` 된 프로젝트의 루트 디렉토리(.git이 있는 곳)에서 실행하세요.
```

| 상황 | 처리 |
|---|---|
| API Key 없음 | `.env`와 환경변수 모두 없으면 호출 전에 중단, 설정 방법 안내 |
| 네트워크 오류 / 타임아웃 | 원인(연결 실패, 시간 초과)과 확인할 점 출력 |
| HTTP 4xx/5xx | 상태 코드 + API의 `error.type`/`message` + 상태별 조치 안내 (401 키·provider 확인, 403 키 종류, 404 경로·모델명, 429 한도 등) |
| `stop_reason: max_tokens` / `finish_reason: length` | 응답이 잘렸음을 알리고 `--max-tokens` 증가 안내 |
| `stop_reason: refusal` | 모델이 거절했음을 알림 (지원 모델은 서버 측 fallback이 먼저 재시도) |
| 응답 JSON 파싱 실패 / 필요한 항목 누락 | 원문 일부 또는 받은 키 목록과 함께 오류 출력 (코드 블록으로 감싼 JSON은 자동으로 꺼냄) |

## 5. API 파라미터가 결과에 주는 영향

요청은 SDK 없이 `requests`로 직접 만듭니다 (`gitgen/ai_client.py`). 흐름은 **요청 구성 → 전송 → 응답 처리 → 예외 대응** 입니다.

```http
POST https://copa.codyssey.kr/v1/messages        # provider=neito (Anthropic 공식이면 api.anthropic.com)
x-api-key: $AI_API_KEY
anthropic-version: 2026-10-21
content-type: application/json

{
  "model": "claude-opus-4-8",
  "max_tokens": 16000,
  "system": "<규칙/양식을 담은 시스템 프롬프트>",
  "messages": [{"role": "user", "content": "<branch>…</branch><status>…</status><diff>…</diff>"}],
  "output_config": {"effort": "medium", "format": {"type": "json_schema", "schema": {…}}}
}
```

OpenAI 호환 provider(`neito-openai`, `openai`)는 같은 내용을 Chat Completions 형식으로 보냅니다. 응답은 `choices[0].message.content`에서 읽습니다.

```http
POST https://copa.codyssey.kr/v1/chat/completions
Authorization: Bearer $AI_API_KEY

{"model": "gpt-5-mini", "max_tokens": 4000,
 "messages": [{"role": "system", "content": "<시스템 프롬프트 + JSON 스키마 지시>"}, {"role": "user", "content": "…"}]}
```

| 파라미터 | 역할 | 결과에 주는 영향 |
|---|---|---|
| `model` | 어떤 모델이 생성할지 | 큰 모델일수록 diff 해석·요약 품질이 높고, 토큰 단가가 비쌉니다. |
| `max_tokens` | 응답 길이의 **상한** | 결과 품질을 올리는 값이 아니라 안전장치입니다. 최신 모델은 답하기 전에 사고(thinking) 토큰을 쓰고 그것도 여기에 포함되므로, 너무 낮으면 응답이 중간에 잘립니다(`stop_reason: max_tokens` → 오류 처리). 실제로 쓴 토큰만 과금됩니다. |
| `effort` | 생각의 깊이 | `low`는 빠르고 싸며 단순 변경에 충분, `high` 이상은 큰 리팩터링처럼 맥락 파악이 어려운 diff에서 요약이 정확해지지만 느리고 비쌉니다. |
| `temperature` | 다음 단어 선택의 무작위성 | 낮을수록(0.0) 같은 입력에 비슷한 문구, 높을수록(1.0) 표현이 다양해집니다. 커밋 메시지처럼 형식이 정해진 작업은 낮은 값이 유리합니다. |
| `output_config.format` | 응답을 JSON 스키마로 강제 (Messages 형식) | 제목/불릿/섹션이 항상 분리된 필드로 오므로 형식이 깨지지 않습니다. OpenAI 형식은 게이트웨이 지원 여부가 달라 스키마를 프롬프트로 지시하고, 응답을 파싱·검증합니다. |

**temperature 주의**: Anthropic API 버전 `2026-10-21`부터 `temperature`/`top_p`/`top_k`는 보내면 400 오류이고, `claude-opus-4-8`처럼 최근 Claude 모델은 어떤 버전에서도 받지 않습니다(`effort`로 조절). `gpt-5` 계열 추론형 모델도 temperature를 거부할 수 있습니다. 그래서 이 도구는 기본으로 temperature를 보내지 않고, `--temperature`를 지정했을 때만 보냅니다(Messages 형식은 이전 API 버전 `2023-06-01` 헤더 사용). 실험하려면 `--model claude-sonnet-4 --effort off --temperature 0.2`처럼 받는 모델과 함께 쓰세요. 받지 않는 모델이면 API 오류를 보여 주고 이유를 안내합니다.

## 6. 프롬프트 설계

`gitgen/prompts.py`

1. **역할과 데이터 분리** — 규칙·양식은 `system`, 실제 변경 사항은 사용자 메시지에 둡니다.
2. **XML 태그로 입력 구획** — `<branch>`, `<source>`, `<status>`, `<diffstat>`, `<diff>`, `<context>`. 모델이 무엇이 지시고 무엇이 데이터인지 헷갈리지 않고, diff 안의 문장을 지시로 따르지 않도록 명시합니다.
3. **양식을 구체적으로** — Conventional Commits의 type 목록과 의미, 제목 50자/최대 72자, 불릿 개수, PR의 Why/What/How to Test에 각각 무엇을 쓰는지 적습니다.
4. **사실 기반** — diff에 없는 내용, 존재하지 않는 테스트 스크립트를 지어내지 않도록 하고, `--context`로 받은 변경 이유는 Why에 우선 반영합니다.
5. **구조화된 출력** — `output_config.format`의 JSON 스키마로 `{summary, commit:{type,scope,subject,body[]}, pr:{title,why[],what[],how_to_test[]}}` 를 받습니다. 템플릿 조립은 프로그램이 하므로 헤더 누락 같은 형식 오류가 생기지 않습니다.

## 7. 출력 형식 검증과 후처리

`gitgen/formatter.py` — 재요청 대신 **후처리** 방식이라 API 호출이 늘지 않습니다.

| 대상 | 규칙 | 위반 시 처리 |
|---|---|---|
| 커밋 제목 | 50자 권장, 최대 72자, 한 줄, 끝 마침표 없음 | 72자 초과 → scope 제거 후에도 길면 단어 경계에서 자름. 50자 초과는 `[WARN]` |
| 커밋 본문 | 제목과 빈 줄로 구분, 핵심 변경 불릿 최대 3개 | 초과 불릿 제거 |
| PR 제목 | 최대 80자, 한 줄 | 초과 시 자름 |
| PR 본문 | `## Why`, `## What`, `## How to Test` 필수, 섹션마다 불릿 1개 이상 | 빈 섹션은 `(작성 필요)` 불릿을 넣고 알림 |
| 공통 | 이모지·굵게 표시 제거, 불릿 앞 기호(`-`, `*`, `1.`) 중복 정리 | 자동 정리 |

후처리 후 최종 텍스트를 다시 검증해 `[CHECK]` 줄로 결과를 보여주고, 규칙 위반(`[ERROR]`)이 남으면 종료 코드 1을 반환합니다.

## 8. 안전 모드 (민감정보 보호)

`git diff`에는 API Key, 비밀번호, 이메일 같은 값이 섞일 수 있습니다. 안전 모드(기본 ON, `gitgen/safe_mode.py`)는 전송 전에 다음을 적용합니다.

| 정책 | 기준 |
|---|---|
| **(A) 마스킹** | Anthropic/OpenAI/Google API Key, AWS Access Key, GitHub/Slack 토큰, JWT, `Bearer` 토큰, PEM 개인키, 비밀값 대입(아래 표), 이메일, 휴대폰 번호, 주민등록번호 → `[MASKED:종류]` |
| **(B) 전송 제한** | 최대 **10개 파일**, 최대 **200줄** (`--max-files`, `--max-lines`로 조정). 넘는 파일은 이름과 +/- 줄 수만 전달 |
| **민감 파일 제외** | `.env`, `.env.*`, `*.pem`, `*.key`, `*.p12`, `id_rsa*`, `credentials*.json`, `*secret*`, `.npmrc`, `.netrc` 등은 내용을 보내지 않음 |

**비밀값 대입 규칙** — 이름에 `password`, `passwd`, `pwd`, `secret`, `token`, `api_key`, `access_key`, `private_key`, `비밀번호`, `패스워드`, `비번`, `암호`, `토큰`, `인증키`, `시크릿`이 들어가고 `=` 또는 `:`로 값을 넣는 경우입니다. 코드 파일과 문서 파일은 규칙이 다릅니다.

| 예 | 문서 (`.txt` `.md` `.env` `.yaml` `.json` 등) | 코드 (`.py` `.js` `.java` 등) |
|---|---|---|
| `password="hello world"` | 따옴표 안 값 마스킹 | 따옴표 안 값 마스킹 |
| `password=1234`, `비밀번호: 내 비번 1234` | 줄 끝까지 마스킹 | 그대로 (12자 이상만 마스킹) |
| `API_KEY=abcdef1234567890` | 마스킹 | 마스킹 |
| `password = get_password()`, `token = None` | 마스킹 | 그대로 (코드이므로) |
| `max_tokens: 16000`, `x-api-key: $AI_API_KEY`, `암호화 방식: AES` | 그대로 | 그대로 |

코드 파일에서 짧은 값을 따옴표 없이 대입하면(`password = abc123`) 변수인지 값인지 구별할 수 없어서 가리지 않습니다. 이런 값은 커밋하지 않는 것이 우선입니다.

- 실행 로그에 마스킹 건수, 전송 줄 수, 제외된 파일이 표시됩니다.
- `--dry-run`으로 실제 전송될 프롬프트를 미리 확인할 수 있습니다.
- `--no-safe-mode`는 diff 원문을 그대로 보냅니다. 민감정보가 없다고 확인한 경우에만 쓰세요.
- 마스킹은 정규식 기반이라 모든 비밀을 잡지는 못합니다. 애초에 비밀 값을 커밋하지 않는 것이 우선입니다.

## 9. 비용과 요청 횟수

- **명령 1회 = API 호출 1회**입니다. 자동 재시도나 재생성을 하지 않으며, 로그에 호출 횟수와 입력/출력 토큰 수를 출력합니다.
- 커밋과 PR이 모두 필요하면 `commit`, `pr`을 따로 실행하지 말고 `all`로 한 번에 생성하세요.
- 비용은 대부분 diff 크기(입력 토큰)에 비례합니다. 안전 모드의 200줄 제한이 비용 상한 역할도 합니다. `--no-safe-mode`로 3,000줄이 넘는 diff를 보내면 경고가 나옵니다.
- 단순한 변경은 `--effort low`, 더 가볍게 쓰려면 네이토의 `--model claude-sonnet-4`나 `claude-haiku-4`를 쓸 수 있습니다. 실제 실행에서 1회 호출은 입력 약 7천~1만 1천 토큰, 출력 약 400~850 토큰이었습니다.
- 프롬프트를 바꾸며 실험할 때는 먼저 `--dry-run`으로 입력을 확인하세요(호출 0회).
- 429(요청 한도 초과)가 나오면 잠시 기다렸다가 다시 실행하세요.

## 10. 주의사항

- 생성 결과는 정답이 아니라 **초안**입니다. 사실과 다른 내용이 없는지 확인한 뒤 적용하세요.
- 안전 모드의 줄 수 제한 때문에 큰 변경은 일부만 보고 요약합니다. 중요한 변경이면 `--max-lines`를 늘리거나 `--context`로 보충하세요.
- 이 도구는 `git status`, `git diff`만 실행합니다. 커밋, push, GitHub PR 생성은 사용자가 직접 합니다.

## 11. 프로젝트 구조

```
.
├── main.py                 # 실행 진입점 (python main.py ...)
├── gitgen/
│   ├── dotenv.py           # .env 파일을 읽어 환경변수로 등록
│   ├── cli.py              # 옵션 파싱과 전체 흐름(수집 → 안전 모드 → 요청 → 검증 → 출력)
│   ├── git_collector.py    # git status / git diff 실행 및 파일 단위 파싱
│   ├── safe_mode.py        # 마스킹 규칙, 민감 파일 제외, 전송량 제한
│   ├── prompts.py          # 시스템 프롬프트, 사용자 메시지 구성, 출력 JSON 스키마
│   ├── ai_client.py        # Claude Messages API REST 호출, 응답/오류 처리
│   └── formatter.py        # 템플릿 조립, 길이/섹션 후처리와 검증
├── tests/test_gitgen.py    # 단위 + 가짜 API 서버를 이용한 전체 흐름 테스트
├── .env.example            # API Key 설정 템플릿 (복사해서 .env로 사용)
├── requirements.txt
└── README.md
```

## 12. 테스트

실제 API를 호출하지 않습니다. 로컬 가짜 서버로 요청 구성, 정상 응답, 401, 네트워크 오류, `max_tokens` 잘림, 안전 모드 ON/OFF, 변경 없음, API Key 누락을 확인합니다.

```bash
python -m unittest discover -s tests -v
```

## 13. 브랜치 작업 흐름

`main`에서 기능별 브랜치를 만들어 작업하고 `--no-ff`로 병합했습니다. `git log --graph --oneline --all`로 흐름을 볼 수 있습니다.

| 브랜치 | 내용 |
|---|---|
| `feature/git-collector` | git status / diff 수집과 파싱 |
| `feature/safe-mode` | 민감정보 마스킹과 전송 제한 |
| `feature/ai-client` | Claude API REST 연동과 오류 처리 |
| `feature/commit-pr-generator` | 프롬프트, 출력 검증, CLI 명령 |
| `docs/readme` | 사용 가이드 |
| `feature/dotenv` | `.env` 파일로 API Key 설정 |
| `feature/neito-provider` | 코디세이 네이토 게이트웨이(Anthropic/OpenAI 호환) 지원 |
