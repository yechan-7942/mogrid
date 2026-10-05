import os

from tools.sandbox import project_root

# 프로젝트별 상시 지침(코딩 규칙, 테스트 방법, 건드리면 안 되는 곳 등)을 적어두는 파일.
# 스킬과 달리 "관련된 작업일 때만"이 아니라 항상 적용돼야 하는 내용이라 시스템 프롬프트에 싣는다.
# 시스템 프롬프트는 매 스텝 통째로 재전송되므로(무료 티어의 분당 토큰 제한을 그대로 깎는다)
# 상한을 작게 두고, 넘치면 조용히 자르지 않고 사용자에게 알려서 파일을 줄이게 한다.
CONTEXT_FILE_NAME = "MOGRID.md"
MAX_CONTEXT_CHARS = 2000


def load_project_context() -> tuple[str, bool]:
    """(지침 본문, 잘렸는지). 파일이 없거나 못 읽으면 ("", False)."""
    path = os.path.join(project_root(), CONTEXT_FILE_NAME)
    if not os.path.isfile(path):
        return "", False
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read().strip()
    except (OSError, UnicodeDecodeError):
        return "", False
    if len(text) > MAX_CONTEXT_CHARS:
        return text[:MAX_CONTEXT_CHARS], True
    return text, False
