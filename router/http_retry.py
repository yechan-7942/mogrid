import time

import requests


def post_with_retry(url, *, headers, json, timeout, retry_tool_use=False):
    deadline = time.monotonic() + timeout
    response = requests.post(url, headers=headers, json=json, timeout=timeout)

    if response.status_code == 429:
        # shortcut: 0~1초로 명시된 대기만 처리한다. 더 긴 대기나 HTTP-date가 필요하면 정책을 확장한다.
        retry_after = response.headers.get("Retry-After", "").strip()
        if retry_after not in {"0", "1"}:
            return response
        delay = int(retry_after)
    elif retry_tool_use and response.status_code == 400 and "tool_use_failed" in response.text:
        delay = 0
    else:
        return response

    if deadline - time.monotonic() <= delay:
        return response
    if delay:
        time.sleep(delay)

    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return response
    return requests.post(url, headers=headers, json=json, timeout=remaining)
