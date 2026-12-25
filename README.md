# Mogrid

[![CI](https://github.com/yechan-7942/mogrid/actions/workflows/test.yml/badge.svg)](https://github.com/yechan-7942/mogrid/actions/workflows/test.yml)

무료 LLM API(Groq, Gemini, OpenRouter, Mistral, NVIDIA NIM) + 로컬 LLM(Ollama) + 로컬
codex CLI와 Antigravity(`agy`) CLI를 여러 개 묶은 CLI 에이전트. 터미널에서 할 일을 말로 던지면 Claude Code처럼 실제 파일을 직접
읽고 수정하면서 작업을 이어간다. provider 하나가 막히면 알아서 다음 걸로 넘어가는
폴백 라우터가 이 프로젝트의 핵심이다.

## 왜 만들었나

유료 API 없이도 "터미널에서 말로 작업을 시키면 파일을 직접 읽고 고치는" 경험을
만들어보고 싶어서 시작했다. 무료 티어 하나만 쓰면 rate limit이나 서버 오류에
금방 막히길래, provider를 여러 개 체인으로 엮어서 하나가 죽어도 다음 걸로 자동
전환되게 했다.

## 핵심 동작

1. 작업을 요청하면 agent loop가 모델에게 프롬프트와 tool 목록을 같이 보낸다.
2. 모델이 `{"tool": ..., "args": ...}` 형태로 응답하면 실제로 실행한다. 파일을
   읽고(`read_file`), 부분만 고치고(`edit_file`), 새로 쓰고(`write_file`), 검색하는
   (`search_files`) 등 파일 시스템을 직접 건드리는 tool들이라 "말로만 설명"하지 않고
   진짜로 파일이 바뀐다. 실행 결과는 다시 모델에 넘겨서 다음 스텝으로 이어간다.
3. 타임아웃, 빈 응답, 서버 오류가 발생하면 라우터가 다음 provider로 전환한다.
   시작점 순환과 429 처리 방식은 아래 [폴백 아키텍처](#폴백-아키텍처)에 정리되어 있다.
4. `run_command`나 기존 파일 덮어쓰기처럼 되돌리기 어려운 행동은 실행 전에 확인을
   받는다.
5. 세션 기록은 프로젝트 디렉토리별로 나눠서 저장하고, 너무 길어지면 통째로 자르는
   대신 넘치는 만큼만 LLM으로 요약해서 압축한다.
6. 프롬프트는 매 스텝 통째로 다시 보내므로(그래야 폴백으로 provider가 바뀌어도
   맥락이 그대로 이어진다) 작업 히스토리가 곧 반복되는 토큰 비용이 된다. 그래서
   최근 몇 개만 온전히 남기고 오래된 항목은 더 강하게 줄인다 — 모델이 보고 행동하는
   건 방금 읽은 파일 내용 같은 최근 기록이기 때문.
7. 자주 하는 작업의 절차는 **스킬**(마크다운 파일)로 적어두면, 관련된 작업일 때
   모델이 알아서 불러다 그대로 따른다. 아래 [스킬](#스킬) 참고.

## 폴백 아키텍처

기본 순서는 `groq → gemini → openrouter → mistral → nvidia → ollama → agy → codex`다.
프로세스 안에서 매 호출마다 무료 API와 로컬 Ollama 사이에서 시작점을 한 칸씩 돌린다.
이 그룹이 모두 실패하면 계정 할당량을 쓰는 `agy`와 `codex`를 시도한다.
3회 연속 실패한 provider는 10분간 같은 그룹의 맨 뒤로 보낸다. 호출 결과와 실패 사유는
`mogrid status`에서 확인할 수 있다. 여러 프로세스의 사용량 갱신은 잠금으로 순서를
맞추고, 완성된 JSON을 한 번에 교체해 읽는 중간에 파일이 잘리는 일을 막는다.

| Provider | 기본 타임아웃과 재시도 |
|---|---|
| Groq, Gemini, OpenRouter, Mistral | HTTP 연결·읽기 타임아웃 기본 30초. 429의 `Retry-After`가 정수 `0` 또는 `1`초이고 시간 예산이 남으면 한 번 재시도한다. 재시도에는 남은 시간만 넘긴다. 그 외 429와 타임아웃은 다음 provider로 넘긴다. Groq의 `tool_use_failed`도 같은 재시도 1회를 사용한다. |
| NVIDIA NIM | 연결 10초, 읽기 기본 60초. 429나 모델 오류가 발생하면 같은 키로 다음 모델을 순차 시도한다. 모델을 새로 시도할 수 있는 기본 예산은 150초다. 401이나 일반 연결 실패는 다음 provider로 넘긴다. |
| Antigravity, Codex | CLI 서브프로세스마다 180초. |
| Ollama | 콜드 스타트를 고려해 HTTP 연결·읽기 타임아웃 기본 300초. |

HTTP 타임아웃은 연결과 읽기에 적용된다. 폴백 체인 전체의 소요 시간은 거친 provider의 응답 시간에 따라 달라진다.

## 설치

**Python 3.10 이상**이 필요하다. CI는 Ubuntu에서 Python 3.10·3.12, Windows에서 3.12로 실행한다.

### 전역 설치 (어느 터미널, 어느 디렉터리에서든 `mogrid` 실행)

```bash
uv tool install --editable .
```

[uv](https://docs.astral.sh/uv/)가 저장소를 격리된 환경에 설치하고 `mogrid` 실행
파일을 `~/.local/bin`(PATH에 이미 잡혀 있어야 함)에 연결해준다. `--editable`이라
저장소 코드를 고치면 재설치 없이 바로 반영된다. 지울 때는 `uv tool uninstall mogrid`.

### 개발용 설치 (이 저장소 안에서만)

```bash
python3 -m venv venv && source venv/bin/activate
pip install -e .
```

이 방식은 venv를 활성화한 셸에서만 `mogrid`가 잡힌다. 코드를 직접 고치며 개발할
때 쓰고, 어디서든 커맨드로 쓰고 싶으면 위 전역 설치 쪽을 쓰면 된다.

### API 키 설정

```bash
mogrid setup
```

provider별 키 발급 페이지를 브라우저로 열어주고, 붙여넣은 키를 `.env`에 저장해준다
(로그인/발급 자체는 직접 해야 한다). `.env`는 실행한 위치부터 위로 올라가며 찾으니,
전역 설치로 쓸 때 키를 어디서든 찾게 하려면 홈 디렉터리에서 `mogrid setup`을 한 번
해두면 된다.

## 사용법

```bash
mogrid                # 대화형 모드
mogrid "작업 설명"     # 한 번 실행 모드
mogrid setup           # provider API 키 설정 마법사
mogrid check-models    # provider별 기본 모델이 아직 살아있는지 점검
mogrid status          # provider별 호출 사용량
mogrid skills          # 등록된 스킬 목록
mogrid skills new 이름  # 스킬 템플릿 생성 (--global이면 전역)
mogrid undo            # 마지막 작업이 바꾼 파일을 작업 전 상태로 복구
mogrid sessions        # 프로젝트별 저장된 세션 목록 (delete <이름>으로 삭제)
mogrid smoke           # 각 provider를 실제로 한 번 호출해 tool 호출 JSON 형식으로 답하는지 점검
mogrid eval [작업...]  # 고정 작업 세트로 에이전트 품질 점검 (실제 LLM 호출, 작업 이름으로 일부만 실행)
```

`status`, `skills`, `skills new`, `undo`, `sessions`는 대화형 모드에서도 같은 이름으로 쓸 수 있고, 대화형 모드에서 `reset`은 현재 프로젝트의 세션 기록을 비운다.

`mogrid eval`은 작업마다 임시 프로젝트를 만들고 모델에 파일 도구만 제공한다.
명령 도구, 자동 검증, 스킬 읽기는 평가 중 비활성화한다. `fix-bug`는 분모 수정 여부를
Python 구문 트리로 검사한다.

대화형 모드로 들어가면 환영 배너에서 provider 설정 현황과 현재 작업 디렉터리를
보여준다. `check-models`는 각 provider의 `/models` 목록을 실제로 조회해서 코드에
적힌 기본 모델이 아직 살아있는지 확인한다(키가 없는 provider는 건너뛴다) — 무료
티어 모델은 며칠 사이에도 사라지거나 유료로 바뀌는 일이 흔해서, 하나라도
누락/에러면 종료 코드 1을 반환한다.

한 번 실행 모드에서는 `run_command`, 기존 파일 덮어쓰기 같은 위험한 행동을 기본
차단한다. 확인 없이 바로 실행하려면:

```bash
mogrid "작업 설명" --yes
# 또는
MOGRID_AUTO_APPROVE=1 mogrid "작업 설명"
```

대화형 모드에서는 매번 직접 y/N으로 확인받는다.

명령 실행(`run_command`) 확인만 항상 건너뛰려면 `.env`에 `MOGRID_AUTO_APPROVE_COMMANDS=1`을
넣는다 — 대화형/한 번 실행 모드 모두에 적용되고, 실행한 명령은 `[자동 승인]`으로 화면에 남는다.
기존 파일 덮어쓰기 확인은 그대로 유지된다.

작업 하나당 최대 스텝 수는 기본 50이고, `.env`의 `MOGRID_MAX_STEPS`로 바꿀 수 있다. 스텝을
늘려도 프롬프트 크기는 그대로지만 provider 호출 횟수(무료 티어 한도)는 그만큼 더 쓴다.

### 예시

```
$ mogrid "notes.txt에 '리팩터링 아이디어: 세션 요약 개선' 한 줄을 추가하고 git status로 확인해줘"

[tool] append_file(path="notes.txt", content="리팩터링 아이디어: 세션 요약 개선\n")
[확인 필요] run_command 실행: git status
계속하시겠습니까? [y/N]: y
[tool] run_command(command="git status")
  → 출력: notes.txt 수정됨 (unstaged)

notes.txt에 한 줄을 추가했고, git status로 반영된 것을 확인했습니다.
```

첫 provider(groq)가 실패해도 라우터가 자동으로 gemini로 넘어가고, 기존 내용을
보존하는 `append_file`은 확인 없이 바로 실행되지만 `run_command`는 확인을 거친다.

## 안전장치와 복구

- **되돌리기**: 에이전트가 파일을 바꿀 때마다 작업 직전 원본을 `~/.mogrid/undo/`에
  백업한다(프로젝트당 최근 10개 작업). `mogrid undo`가 마지막 작업의 변경을 전부
  되돌린다 — 수정한 파일은 복원하고, 작업 중 새로 만든 파일은 삭제한다. 백업을 못 만들면
  파일 수정 자체를 멈춘다. `run_command`의 부수효과(패키지 설치, git 조작)는 되돌리지 못한다.
- **diff 미리보기**: 기존 파일 덮어쓰기 확인에 현재 내용 대비 변경 diff가 같이 뜬다.
- **위험 명령 경고**: `git push --force`, `git reset --hard`, `git clean -f`, `docker rm`,
  `pip uninstall`, `npm publish`, 쓰기 `curl` 같은 되돌리기 어려운 명령은 확인창에 `⚠ 위험`이
  붙고, `MOGRID_AUTO_APPROVE_COMMANDS=1`이어도 항상 묻는다(`--yes`는 그 실행에 대한
  명시적 동의라 그대로 존중).
- **헛도는 루프 차단**: 직전과 똑같은 읽기 호출이나 이미 실패한 호출을 반복하면 실행하지 않고
  알려주고, 같은 종류의 실패가 8번 연속되면 남은 스텝을 태우지 않고 멈춘다. `edit_file`이
  old_string을 못 찾으면 현재 파일 내용을 에러에 붙여서 돌려준다.
- **provider 서킷 브레이커**: 연속 3번 실패한 provider는 10분간 체인 맨 뒤로 밀린다
  (제외가 아니라 후순위라, 나머지가 다 죽으면 여전히 시도한다). `mogrid status`에 표시된다.

## 선택 기능

`.env`에서 켠다.

| 변수 | 효과 |
|---|---|
| `MOGRID_AUTO_VERIFY=1` | 파일을 고친 뒤 최종 답변 전에 테스트를 자동 실행(`package.json`의 test 스크립트, pytest 설정, `tests/`의 unittest를 감지). 실패하면 출력을 모델에게 돌려줘 고치게 한다(최대 3회). 실행은 일반 `run_command`와 같은 확인을 거친다. |
| `MOGRID_VERIFY_COMMAND` | 자동 검증에 쓸 명령을 직접 지정(허용 명령어만). 설정하면 `MOGRID_AUTO_VERIFY` 없이도 켜진다. |
| `MOGRID_AUTO_APPROVE=1` | 한 번 실행 모드에서 `--yes`와 같다(`run_command`·덮어쓰기 확인 생략). |
| `MOGRID_PROJECT_ROOT` | 작업 샌드박스와 세션/undo 저장 기준이 되는 프로젝트 루트(기본: 현재 디렉터리). |
| `MOGRID_AGY_BIN` / `MOGRID_AGY_MODEL` | agy CLI 경로 / 모델(기본 `gemini-4-hydrogen-low`). |
| `MOGRID_CODEX_BIN` / `MOGRID_CODEX_MODEL` | codex CLI 실행 파일 경로 / 사용할 모델 지정. |

프로젝트 루트에 `MOGRID.md`를 두면 그 내용(최대 2000자)이 항상 시스템 프롬프트에 실린다 — 코딩
규칙, 테스트 방법처럼 매번 적용돼야 하는 지침용이다. 매 스텝 재전송되므로 짧게 쓸 것. 스킬처럼 남이
쓴 저장소의 파일은 지시문이니 확인하고 쓰는 게 안전하다(응답 형식과 규칙을 바꿀 권한은 없다고 프롬프트에 명시한다).

## 스킬

매번 같은 설명을 반복하는 대신, 작업 절차를 마크다운으로 적어두면 모델이 관련된
작업일 때 알아서 불러다 따른다.

```markdown
---
description: 새 LLM provider를 폴백 라우터에 추가할 때 따라야 할 절차
---

1. `router/<이름>_client.py`를 만든다. `groq_client.py`의 구조를 그대로 따른다.
2. `router/fallback.py`의 `PROVIDERS`에 등록한다.
3. 테스트를 만들되 `requests.post`를 반드시 모킹한다.
```

이 파일을 `.mogrid/skills/add-provider.md`로 저장하면 끝이다.

```
$ mogrid "NVIDIA 말고 Together AI도 폴백에 추가해줘"

[agent_loop] step 1: load_skill({'name': 'add-provider'}) 호출
[agent_loop] step 2: read_file({'path': 'router/groq_client.py'}) 호출
...
```

**위치** — 프로젝트별 `.mogrid/skills/`와 전역 `~/.mogrid/skills/`(`MOGRID_SKILLS_DIR`로
변경 가능). 이름이 같으면 프로젝트 쪽이 이긴다. 파일 이름이 곧 스킬 이름이고,
참고 파일을 같이 두고 싶으면 `<이름>/SKILL.md` 형태도 된다 — 프로젝트 스킬이면 `load_skill`이
같은 폴더의 다른 파일 목록을 모델에게 알려준다(전역 스킬 폴더는 샌드박스 밖이라 알리지 않는다).
`mogrid skills new <이름>`으로 템플릿을 만들 수 있다.

**왜 `description`이 중요한가** — mogrid는 스킬 **본문을 프롬프트에 넣지 않는다.**
이름과 `description` 한 줄만 항상 보여주고, 본문은 모델이 `load_skill`을 호출했을 때만
가져온다. 시스템 프롬프트는 매 스텝 통째로 재전송되기 때문에, 본문까지 상주시키면
스킬 서너 개만 있어도 무료 티어 모델의 컨텍스트가 감당을 못 한다. 그래서 모델이
"이 스킬을 부를지 말지"를 판단하는 근거는 오직 `description` 한 줄이다 — 언제 쓰는
스킬인지가 거기 드러나야 한다.

등록 상태와 잘못된 파일은 `mogrid skills`로 확인한다(대화형 모드에서는 `skills`).

> 스킬 본문은 에이전트에게 주는 지시문이고, 에이전트는 `run_command`를 쓸 수 있다.
> 남의 저장소를 클론해서 작업한다면 그 안의 `.mogrid/skills/`도 남이 쓴 지시문이니,
> 내용을 한 번 보고 쓰는 게 안전하다.

## 폴더 구조

| 경로 | 역할 |
|---|---|
| `router/` | provider별 API 클라이언트 + 폴백 로직, provider별 모델 가용성 점검(`health_check.py`) |
| `agent_loop/` | 요청-응답-tool실행 루프, 세션 영속성/요약 |
| `tools/` | 모델이 호출하는 파일 조작/명령 실행/작업 추적 tool들, 스킬 탐색/로드(`skills.py`), 되돌리기(`undo.py`), 위험 명령 판정(`risky_commands.py`), 자동 검증(`verify.py`) |
| `tests/` | unittest 테스트 스위트 (provider별, tool별, agent_loop, session, skills) |
| `evals/` | 고정 작업 세트 (`mogrid eval`)와 모의 라우터 벤치마크 |
| `main.py` | CLI 진입점 (대화형 모드 / 한 번 실행 모드 / `setup` / `check-models` / `status` / `skills` / `undo` / `sessions` / `smoke` / `eval`) |
| `.mogrid/skills/` | 이 저장소에서 쓰는 스킬 (작업 절차를 적어둔 마크다운) |
| `banner.py` | 대화형 모드 시작 시 보여주는 환영 배너 |
| `colors.py` | 터미널 컬러 출력 (TTY/`NO_COLOR` 자동 감지) |
| `.github/workflows/test.yml` | push/PR마다 테스트 스위트 자동 실행 |

## 테스트

```bash
python3 -m unittest discover -s tests -t .
python3 -m evals.router_benchmark
```

단위 테스트는 외부 API를 모킹하며, GitHub Actions는 `main`의 push와 PR에서 같은
테스트를 실행한다. 라우터 벤치마크는 고정 HTTP 응답과 가상 시간으로 Groq 단독과
Groq → OpenRouter 폴백을 비교한다. 정상 응답, 타임아웃, 일시적·지속적 429, 전체
실패 시나리오의 모의 지연, 호출 횟수, 최종 실패율을 출력한다. 두 명령 모두 네트워크
연결과 API 키 없이 실행할 수 있다.

## 알려진 한계

무료/약한 모델을 여러 개 체인으로 묶은 구조라, 유료 프론티어 모델 하나만 쓰는
것과는 다른 종류의 실패가 난다.

- **간접적으로 표현된 작업 지시에 약하다.** "시스템 프롬프트를 만드는 함수를
  찾아줘"처럼 함수/파일 이름을 직접 언급하지 않고 돌려 말하면, 경로를 추측했다가
  틀리고 또 다른 경로를 추측하며 헤매는 경우가 있다. 경로를 못 찾았다는 에러가 나면
  다시 추측하지 말고 search_files로 키워드를 검색하라는 힌트를 결과에 기계적으로
  덧붙여(`agent_loop/loop.py: add_not_found_hint`) 완화했다 — 다만 애초에 설명에서
  검색어를 잘 뽑아내는지는 여전히 모델 역량에 달려 있어서 근본 해결은 아니다.
- **코드를 직접 수정하는 대신 설명만 하고 끝내는 경우가 있다.** tool을 호출하지
  않고 파일을 만들었다고 말로만 답하는 사례가 실사용 중 발견됐다. 시스템 프롬프트
  규칙을 강화하고, history에 write_file/edit_file/append_file 호출이 없는데 파일
  작업 완료를 주장하면 기계적으로 재시도시키는 검증(`agent_loop/loop.py:
  claims_unverified_file_action`)을 추가해 완화했다 — 다만 키워드 기반 휴리스틱이라
  이 패턴에서 벗어난 새로운 형태의 "말로만 때우기"까지 다 잡아내진 못한다.
- **무료 티어 모델 로스터가 자주 바뀐다.** provider가 기본으로 쓰던 모델이 며칠
  뒤 통째로 사라지거나(404) 유료 전환되는 일이 흔하다. 코드에 적힌 모델 이름을
  그대로 믿지 말고, `mogrid check-models`로 실제 가용성을 확인할 것.
- **추론(reasoning) 모델은 최종 답을 빈 문자열로 반환할 때가 있다.** 추론 토큰이
  응답 예산을 다 써버리면 `content`가 비어서 반환되는 provider가 있다 — 이런
  경우 해당 provider 호출을 명시적으로 실패 처리하고 다음 provider로 넘기도록
  해뒀지만, 근본적으로는 모델 쪽 특성이라 새 provider/모델을 추가할 때마다 같은
  문제가 재발할 수 있다.

## 참고

- API 키는 항상 `.env`에서 읽고, 하드코딩하지 않는다.
- 출력은 터미널(TTY)에서만 색이 입혀지고, 파이프로 리다이렉트되거나 `NO_COLOR`
  환경변수가 설정되어 있으면 자동으로 일반 텍스트로 나간다 (`colors.py`).
- Ollama는 로컬 서버(기본 `http://localhost:11434`, `OLLAMA_BASE_URL`로 변경
  가능)라 API 키가 없고, 콜드 스타트 시 응답까지 2~3분 걸릴 수 있어 timeout을
  다른 provider보다 훨씬 크게 잡아뒀다.
- codex는 HTTP API가 아니라 로컬에 설치된 `codex` CLI를 서브프로세스로 부른다.
  인증은 `codex login`으로 이미 해둔 ChatGPT 로그인을 그대로 쓰므로 API 키가
  필요 없다. 설치나 로그인이 안 돼 있으면 건너뛴다. ChatGPT의 에이전트 할당량을
  사용한다. Mogrid는 자체 tool 루프를 쓰므로 codex는 읽기 전용 샌드박스에서 텍스트를
  생성하는 역할만 한다.

- Antigravity는 설치된 `agy` CLI의 기존 로그인을 사용한다. 별도 API 키는 필요 없다.
  `agy models`로 모델 목록을 확인하고 `MOGRID_AGY_MODEL`로 선택할 수 있다.
  빈 임시 폴더에서 `--mode plan --sandbox`로 호출하고 계정 할당량을 사용한다.
  현재 CLI는 프롬프트를 인자로 받으므로 OS 인자 길이 제한을 넘으면 다음 provider로 전환한다.

## 라이선스

[MIT License](LICENSE).
