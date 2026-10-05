import os
import tempfile
import time
from unittest.mock import patch

from agent_loop.loop import AgentLoopError, run_agent
from evals.tasks import TASKS, EvalTask
from tools.sandbox import PROJECT_ROOT_ENV
import tools.undo as undo

# 실제 LLM을 호출하므로 호출 한도를 쓴다 — 사용자가 직접 `mogrid eval`로 돌릴 때만 실행된다.
# 확인(confirm)은 임시 폴더 안에서만 일어나므로 전부 승인한다.


def run_eval_task(task: EvalTask) -> tuple[bool, str, float]:
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as undo_dir:
        for rel, content in task.files.items():
            path = os.path.join(root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
        # 평가가 사용자의 실제 undo 기록을 건드리지 않도록 격리한다.
        with patch.dict(os.environ, {PROJECT_ROOT_ENV: os.path.realpath(root)}), patch.object(
            undo, "UNDO_DIR", undo_dir
        ):
            try:
                run_agent(task.prompt, confirm=lambda reason: True)
            except AgentLoopError as e:
                return False, f"에이전트 실패: {str(e)[:200]}", time.monotonic() - started
            ok, detail = task.check(os.path.realpath(root))
    return ok, detail, time.monotonic() - started


def run_evals(names: list[str] | None = None) -> list[tuple[str, bool, str, float]]:
    tasks = [t for t in TASKS if not names or t.name in names]
    return [(t.name, *run_eval_task(t)) for t in tasks]
