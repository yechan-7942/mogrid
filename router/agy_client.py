"""Antigravity CLI를 Mogrid의 텍스트 생성 provider로 연결한다."""

import json
import os
import subprocess
import tempfile

DEFAULT_MODEL = "gemini-4-hydrogen-low"


class AgyError(Exception):
    pass


def call_agy(prompt: str, timeout: int = 180) -> str:
    # .env 로딩 뒤에도 설정이 적용되도록 호출 시점에 읽는다.
    binary = os.getenv("MOGRID_AGY_BIN", "agy")
    model = os.getenv("MOGRID_AGY_MODEL", DEFAULT_MODEL)
    # 자체 에이전트가 저장소를 수정하지 않도록 빈 작업 폴더 + plan + sandbox 사용.
    # disable-slash-commands는 plan 모드를 무효화하므로 함께 쓰지 않는다.
    with tempfile.TemporaryDirectory(prefix="mogrid-agy-") as workdir:
        cmd = [binary, "--output-format", "json", "--mode", "plan", "--sandbox",
               "--model", model, "--print-timeout", f"{timeout}s", f"--print={prompt}"]
        try:
            result = subprocess.run(cmd, cwd=workdir, capture_output=True,
                                    text=True, timeout=timeout)
        except FileNotFoundError:
            raise AgyError(f"agy CLI('{binary}')를 찾을 수 없습니다.")
        except subprocess.TimeoutExpired:
            raise AgyError(f"agy가 {timeout}초 내에 응답하지 않았습니다.")
        except OSError as e:
            raise AgyError(f"agy를 실행하지 못했습니다: {e}")

    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise AgyError(f"agy가 실패했습니다 (exit={result.returncode}): {detail}")
    try:
        payload = json.loads(result.stdout)
    except (ValueError, TypeError) as e:
        raise AgyError(f"agy JSON 응답을 읽지 못했습니다: {e}")
    if not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
        raise AgyError(f"agy가 성공 응답을 반환하지 않았습니다: {payload}")
    content = payload.get("response")
    if not isinstance(content, str) or not content.strip():
        raise AgyError("agy 응답에 텍스트가 비어 있습니다.")
    return content.strip()
