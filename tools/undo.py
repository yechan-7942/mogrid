import json
import os
import shutil
import time

from tools.file_tools import ToolError
from tools.sandbox import project_root

# 에이전트가 파일을 잘못 고쳤을 때 작업 단위로 되돌리기 위한 백업. 세션 파일과 같은 이유로
# (대상 저장소에 흔적을 남기지 않으려고) 프로젝트 폴더 안이 아니라 mogrid 홈 아래에,
# 프로젝트별로 나눠서 둔다. 한 번의 run_agent()가 건드린 파일은 "그 작업 직전 상태"로만
# 한 번 저장한다 — 같은 파일을 여러 번 고쳐도 되돌리면 작업 시작 전으로 돌아가야 한다.
UNDO_DIR = os.path.expanduser("~/.mogrid/undo")
# 디스크가 무한정 불어나지 않게 프로젝트당 최근 작업 N개까지만 보관한다.
MAX_UNDO_RUNS = 10
MANIFEST_NAME = "manifest.json"

_active = False
_current_run_dir: str | None = None
_current_manifest: dict | None = None


class UndoError(Exception):
    pass


def _project_undo_dir() -> str:
    safe_name = project_root().strip(os.sep).replace(os.sep, "-") or "root"
    return os.path.join(UNDO_DIR, safe_name)


def begin_run() -> None:
    """새 작업 시작. 디렉터리는 첫 스냅샷이 생길 때 만든다(파일을 안 건드린 작업은 흔적 없음)."""
    global _active, _current_run_dir, _current_manifest
    _active = True
    _current_run_dir = None
    _current_manifest = None


def end_run() -> None:
    global _active, _current_run_dir, _current_manifest
    _active = False
    _current_run_dir = None
    _current_manifest = None


def _ensure_run() -> None:
    global _current_run_dir, _current_manifest
    if _current_run_dir is not None:
        return
    base = _project_undo_dir()
    os.makedirs(base, exist_ok=True)
    # 같은 초에 두 작업이 시작돼도 안 겹치게 마이크로초까지 쓴다(이름순 = 시간순).
    name = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1_000_000) % 1_000_000:06d}"
    run_dir = os.path.join(base, name)
    os.makedirs(run_dir)
    _current_run_dir = run_dir
    _current_manifest = {"root": project_root(), "entries": []}
    _prune_old_runs(base)


def _prune_old_runs(base: str) -> None:
    runs = sorted(d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d)))
    for old in runs[:-MAX_UNDO_RUNS]:
        shutil.rmtree(os.path.join(base, old), ignore_errors=True)


def _write_manifest() -> None:
    with open(os.path.join(_current_run_dir, MANIFEST_NAME), "w", encoding="utf-8") as f:
        json.dump(_current_manifest, f, ensure_ascii=False, indent=2)


def snapshot(target: str) -> None:
    """파일을 바꾸기 직전에 호출한다. 작업이 활성화돼 있지 않으면(테스트 등) 아무것도 안 한다."""
    if not _active:
        return
    if os.path.isdir(target):
        return
    root = project_root()
    rel = os.path.relpath(target, root)
    try:
        _ensure_run()
        if any(e["path"] == rel for e in _current_manifest["entries"]):
            return  # 이 작업 안에서 이미 원본을 저장했다
        existed = os.path.isfile(target)
        entry = {"path": rel, "existed": existed, "backup": None}
        if existed:
            backup_name = f"{len(_current_manifest['entries'])}.bak"
            shutil.copy2(target, os.path.join(_current_run_dir, backup_name))
            entry["backup"] = backup_name
        _current_manifest["entries"].append(entry)
        _write_manifest()
    except OSError as e:
        # 백업 없이 파일을 바꾸면 "되돌릴 수 있다"는 전제가 조용히 깨진다 — 바꾸기 전에 막는다.
        raise ToolError(f"되돌리기용 백업을 만들지 못해 파일 수정을 중단했습니다: {e}")


def list_runs() -> list[str]:
    base = _project_undo_dir()
    if not os.path.isdir(base):
        return []
    return sorted(d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d)))


def undo_last_run() -> list[str]:
    """가장 최근 작업이 바꾼 파일을 작업 전 상태로 되돌리고, 처리한 항목 설명을 돌려준다."""
    runs = list_runs()
    if not runs:
        raise UndoError("되돌릴 작업 기록이 없습니다.")
    run_dir = os.path.join(_project_undo_dir(), runs[-1])
    try:
        with open(os.path.join(run_dir, MANIFEST_NAME), "r", encoding="utf-8") as f:
            manifest = json.load(f)
        root = manifest["root"]
        entries = manifest["entries"]
    except (OSError, json.JSONDecodeError, KeyError) as e:
        raise UndoError(f"백업 기록이 손상되어 되돌릴 수 없습니다: {run_dir} ({e})")

    report = []
    # 나중에 만든 것부터 되돌린다.
    for entry in reversed(entries):
        target = os.path.join(root, entry["path"])
        try:
            if entry["existed"]:
                shutil.copy2(os.path.join(run_dir, entry["backup"]), target)
                report.append(f"복원: {entry['path']}")
            elif os.path.isfile(target):
                os.remove(target)
                report.append(f"삭제(작업 중 새로 만든 파일): {entry['path']}")
        except OSError as e:
            raise UndoError(f"{entry['path']}를 되돌리는 중 오류가 발생했습니다: {e}")
    # 전부 성공했을 때만 기록을 지운다 — 중간에 실패하면 다시 시도할 수 있게 남겨둔다.
    shutil.rmtree(run_dir, ignore_errors=True)
    return report
