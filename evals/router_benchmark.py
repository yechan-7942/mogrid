"""고정된 HTTP 응답과 가상 시간으로 라우터의 지연·실패율을 비교한다."""

import time
from collections import deque
from statistics import mean
from unittest.mock import Mock, patch

import requests

from router import fallback
from router.groq_client import GROQ_API_URL
from router.openrouter_client import OPENROUTER_API_URL

# 각 응답의 형태는 (상태 코드, Retry-After)다. 0은 타임아웃을 뜻한다.
SCENARIOS = {
    "healthy": ([(200, None)], [(200, None)]),
    "timeout": ([(0, None)], [(200, None)]),
    "transient-429": ([(429, "1"), (200, None)], [(503, None)]),
    "persistent-429": ([(429, "1"), (429, "1")], [(200, None)]),
    "all-fail": ([(429, "60")], [(503, None)]),
}


def run_benchmark(*, use_fallback: bool) -> list[tuple[str, bool, float, int]]:
    names = {"groq", "openrouter"} if use_fallback else {"groq"}
    providers = [provider for provider in fallback.PROVIDERS if provider[0] in names]
    results = []

    for name, (groq, openrouter) in SCENARIOS.items():
        responses = {GROQ_API_URL: deque(groq), OPENROUTER_API_URL: deque(openrouter)}
        elapsed = 0.0

        def advance(seconds):
            nonlocal elapsed
            elapsed += seconds

        def post(url, *, timeout, **kwargs):
            status, retry_after = responses[url].popleft()
            if status == 0:
                advance(timeout)
                raise requests.exceptions.Timeout()

            advance(0.05)
            headers = {"Retry-After": retry_after} if retry_after is not None else {}
            return Mock(
                status_code=status,
                headers=headers,
                json=Mock(return_value={"choices": [{"message": {"content": "ok"}}]}),
            )

        with (
            patch.dict("os.environ", {"GROQ_API_KEY": "benchmark", "OPENROUTER_API_KEY": "benchmark"}),
            patch.object(fallback, "PROVIDERS", providers),
            patch.object(fallback, "_rotation", 0),
            patch.object(fallback, "load_usage", return_value={}),
            patch.object(fallback, "record_success"),
            patch.object(fallback, "record_failure"),
            patch.object(requests, "post", side_effect=post) as mock_post,
            patch.object(time, "monotonic", side_effect=lambda: elapsed),
            patch.object(time, "sleep", side_effect=advance),
        ):
            try:
                ok = fallback.call_llm("benchmark") == "ok"
            except fallback.AllProvidersFailedError:
                ok = False
            results.append((name, ok, elapsed, mock_post.call_count))

    return results


def main() -> None:
    for label, use_fallback in (("Groq 단독", False), ("Groq → OpenRouter", True)):
        results = run_benchmark(use_fallback=use_fallback)
        failures = sum(not ok for _, ok, _, _ in results)
        average = mean(elapsed for _, _, elapsed, _ in results)
        print(f"{label} | 실패율 {failures / len(results):.0%} ({failures}/{len(results)}) | 평균 {average:.3f}s")
        for name, ok, elapsed, calls in results:
            print(f"  {name:<15} {'성공' if ok else '실패'}  {elapsed:6.3f}s  HTTP {calls}회")


if __name__ == "__main__":
    main()
