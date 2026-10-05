import difflib

# 확인 프롬프트에 실리는 diff라서 길면 오히려 못 읽는다. 사람이 "뭐가 바뀌는지"
# 판단할 만큼만 보여주고 나머지는 줄 수로 알린다.
MAX_DIFF_LINES = 40


def render_diff(old: str, new: str, path: str, max_lines: int = MAX_DIFF_LINES) -> str:
    diff = list(
        difflib.unified_diff(
            old.splitlines(),
            new.splitlines(),
            fromfile=f"{path} (현재)",
            tofile=f"{path} (변경 후)",
            lineterm="",
            n=2,
        )
    )
    if not diff:
        return "(내용 변경 없음)"
    if len(diff) > max_lines:
        hidden = len(diff) - max_lines
        diff = diff[:max_lines] + [f"... (diff {hidden}줄 더 있음)"]
    return "\n".join(diff)
