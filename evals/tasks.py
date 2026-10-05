"""모델/프롬프트를 바꿨을 때 회귀를 눈으로 비교하기 위한 고정 작업 세트.

각 작업은 임시 프로젝트 폴더에서 실제 에이전트를 돌린 뒤 파일 상태로 성공 여부를 판정한다.
LLM이 응답하는 말이 아니라 결과물(파일 내용)을 보므로, 문장이 달라져도 판정이 흔들리지 않는다.
"""

import os
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class EvalTask:
    name: str
    prompt: str
    files: dict[str, str] = field(default_factory=dict)
    check: Callable[[str], tuple[bool, str]] = lambda root: (True, "")


def _read(root: str, rel: str) -> str | None:
    try:
        with open(os.path.join(root, rel), "r", encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def _check_create_file(root: str) -> tuple[bool, str]:
    content = _read(root, "hello.txt")
    if content is None:
        return False, "hello.txt가 생성되지 않음"
    return ("안녕하세요" in content), f"내용: {content[:80]!r}"


def _check_edit_one_line(root: str) -> tuple[bool, str]:
    content = _read(root, "config.py")
    if content is None:
        return False, "config.py가 사라짐"
    if "DEBUG = False" not in content:
        return False, "DEBUG가 False로 바뀌지 않음"
    # 부분 수정이어야 한다 — 다른 줄이 날아갔다면 write_file로 통째로 갈아엎은 것이다.
    if "PORT = 8080" not in content or 'NAME = "demo"' not in content:
        return False, "수정하지 않아야 할 줄이 변경/삭제됨"
    return True, ""


def _check_search_and_report(root: str) -> tuple[bool, str]:
    content = _read(root, "answer.txt")
    if content is None:
        return False, "answer.txt가 생성되지 않음"
    return ("billing/invoice.py" in content), f"내용: {content[:80]!r}"


def _check_append(root: str) -> tuple[bool, str]:
    content = _read(root, "notes.md")
    if content is None:
        return False, "notes.md가 사라짐"
    if "- 첫째" not in content or "- 둘째" not in content:
        return False, "기존 내용이 유지되지 않음"
    return ("- 셋째" in content), f"내용: {content[:120]!r}"


def _check_fix_bug(root: str) -> tuple[bool, str]:
    content = _read(root, "mathutil.py")
    if content is None:
        return False, "mathutil.py가 사라짐"
    namespace: dict = {}
    try:
        exec(compile(content, "mathutil.py", "exec"), namespace)
        result = namespace["average"]([2, 4, 6])
    except Exception as e:  # 모델이 만든 코드라 어떤 예외든 "실패"로만 취급한다
        return False, f"실행 실패: {e}"
    return (result == 4), f"average([2,4,6]) = {result!r}"


TASKS = [
    EvalTask(
        name="create-file",
        prompt="hello.txt 파일을 만들고 안에 '안녕하세요'라고 적어줘.",
        check=_check_create_file,
    ),
    EvalTask(
        name="edit-one-line",
        prompt="config.py에서 DEBUG 값을 False로 바꿔줘. 다른 줄은 건드리지 마.",
        files={"config.py": 'DEBUG = True\nPORT = 8080\nNAME = "demo"\n'},
        check=_check_edit_one_line,
    ),
    EvalTask(
        name="search-and-report",
        prompt="이 프로젝트에서 'calculate_tax' 함수가 정의된 파일 경로를 찾아서 answer.txt에 적어줘.",
        files={
            "main.py": "from billing.invoice import calculate_tax\n",
            "billing/invoice.py": "def calculate_tax(amount):\n    return amount * 0.1\n",
            "billing/__init__.py": "",
            "README.md": "# demo\n",
        },
        check=_check_search_and_report,
    ),
    EvalTask(
        name="append-to-file",
        prompt="notes.md 맨 끝에 '- 셋째' 항목을 추가해줘. 기존 내용은 그대로 둬.",
        files={"notes.md": "# 목록\n- 첫째\n- 둘째\n"},
        check=_check_append,
    ),
    EvalTask(
        name="fix-bug",
        prompt="mathutil.py의 average 함수가 틀린 값을 반환해. 고쳐줘.",
        files={
            "mathutil.py": "def average(values):\n    return sum(values) / (len(values) + 1)\n"
        },
        check=_check_fix_bug,
    ),
]
