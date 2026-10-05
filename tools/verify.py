import json
import os
import re

from tools.exec_tools import ALLOWED_COMMANDS
from tools.sandbox import project_root

# 파일을 고친 뒤 테스트를 돌려보는 자동 검증. 켜는 건 사용자 몫이다(MOGRID_AUTO_VERIFY=1) —
# 테스트는 시간이 걸리고(run_command 타임아웃 60초) 프로젝트마다 부작용이 다르며, 켜져 있어도
# 실행은 일반 run_command와 똑같이 확인 절차를 거친다.
AUTO_VERIFY_ENV = "MOGRID_AUTO_VERIFY"
# 자동 감지가 틀리거나 더 좁게 돌리고 싶을 때 쓰는 직접 지정. 허용 명령어 목록은 그대로 적용된다.
VERIFY_COMMAND_ENV = "MOGRID_VERIFY_COMMAND"


def auto_verify_enabled() -> bool:
    return os.environ.get(AUTO_VERIFY_ENV) == "1" or bool(os.environ.get(VERIFY_COMMAND_ENV))


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return ""


def detect_verify_command() -> str | None:
    """프로젝트의 테스트 명령을 추정한다. 확신이 없으면 None — 틀린 명령을 돌리느니 안 돌린다."""
    override = os.environ.get(VERIFY_COMMAND_ENV, "").strip()
    if override:
        program = override.split()[0]
        return override if program in ALLOWED_COMMANDS else None

    root = project_root()

    package_json = os.path.join(root, "package.json")
    if os.path.isfile(package_json):
        try:
            scripts = json.loads(_read_text(package_json)).get("scripts", {})
        except (json.JSONDecodeError, AttributeError):
            scripts = {}
        test_script = scripts.get("test") if isinstance(scripts, dict) else None
        # npm init의 기본값("no test specified")은 항상 실패하는 자리표시자다.
        if isinstance(test_script, str) and "no test specified" not in test_script:
            return "npm test"

    pyproject = _read_text(os.path.join(root, "pyproject.toml"))
    uses_pytest = (
        os.path.isfile(os.path.join(root, "pytest.ini"))
        or os.path.isfile(os.path.join(root, "conftest.py"))
        or re.search(r"^\[tool\.pytest", pyproject, re.MULTILINE) is not None
    )
    if uses_pytest:
        return "python3 -m pytest -q"

    tests_dir = os.path.join(root, "tests")
    if os.path.isdir(tests_dir) and any(
        name.startswith("test") and name.endswith(".py") for name in os.listdir(tests_dir)
    ):
        # unittest 스타일이면 이쪽이 맞고, pytest 스타일이면 위 설정 파일 분기에서 걸렸어야 한다.
        return "python3 -m unittest discover -s tests -t ."
    return None


def verification_failed(output: str) -> bool:
    return not output.startswith("(exit code: 0)")
