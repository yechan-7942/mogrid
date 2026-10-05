import time

from agent_loop.loop import AgentLoopError, extract_json
from router.fallback import PROVIDERS

# 단위 테스트는 전부 모킹이라 provider 쪽 API/모델 동작이 바뀌어도 통과한다. check-models는 모델이
# "목록에 있는지"만 보고, 목록에 있어도 호출하면 404인 경우가 흔하다(CLAUDE.md). 이 점검은 실제로
# 한 번 호출해서 에이전트 루프가 요구하는 형식(tool 호출 JSON)으로 답하는지까지 본다.
# 호출 한도를 쓰므로 사용자가 직접 실행할 때만 돌아간다(CI/테스트에 넣지 않는다).
SMOKE_PROMPT = (
    "아래 형식의 JSON 객체 하나만 응답해라. 설명이나 다른 텍스트는 덧붙이지 마라.\n"
    '{"tool": "list_files", "args": {"path": "."}}'
)
_MISSING_KEY_MARKER = "설정되어 있지 않습니다"

# (provider 이름, 상태, 상세, 걸린 시간(초)). 상태: ok / bad_format / error / skipped
SmokeResult = tuple[str, str, str, float]


def smoke_test_provider(name: str, call_fn, error_cls) -> SmokeResult:
    started = time.monotonic()
    try:
        raw = call_fn(SMOKE_PROMPT)
    except error_cls as e:
        elapsed = time.monotonic() - started
        text = str(e)
        if _MISSING_KEY_MARKER in text:
            return name, "skipped", text, elapsed
        return name, "error", text[:300], elapsed
    elapsed = time.monotonic() - started

    try:
        parsed = extract_json(raw)
    except AgentLoopError as e:
        return name, "bad_format", f"JSON으로 파싱되지 않음: {str(e)[:200]}", elapsed
    if parsed.get("tool") != "list_files":
        return name, "bad_format", f"요청한 tool 호출 형식이 아님: {str(parsed)[:200]}", elapsed
    return name, "ok", "tool 호출 JSON 왕복 성공", elapsed


def run_smoke_tests(providers=None) -> list[SmokeResult]:
    # 순차로 돈다 — 짧은 시간에 병렬로 두드리면 503/401로 막히는 provider가 있다(CLAUDE.md).
    results = []
    for name, call_fn, error_cls in providers if providers is not None else PROVIDERS:
        results.append(smoke_test_provider(name, call_fn, error_cls))
    return results
