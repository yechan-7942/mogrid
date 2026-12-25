import json
import os
import sys
import tempfile
from contextlib import contextmanager
from datetime import date, datetime

from colors import yellow

if os.name == "nt":
    import msvcrt
else:
    import fcntl

# provider별 실제 잔여 할당량을 조회하는 공식 API가 없는 provider가 대부분이라(무료
# 티어), mogrid를 통해 실제로 호출한 횟수를 로컬에 누적 기록하는 방식으로 대신한다.
# 세션(agent_loop/session.py)과 달리 프로젝트별로 나누지 않는다 — API 사용량은
# provider 쪽에서 프로젝트 구분 없이 하나로 집계되기 때문에, 기록도 전역 하나로 둔다.
USAGE_FILE = os.path.expanduser("~/.mogrid/usage.json")


class UsageError(Exception):
    pass


class UsageFormatError(UsageError):
    pass


def _today() -> str:
    return date.today().isoformat()


def _empty_record() -> dict:
    return {
        "total_success": 0,
        "total_fail": 0,
        "today_date": _today(),
        "today_success": 0,
        "today_fail": 0,
        "last_used": None,
        "last_error": None,
        "last_failed": None,
        "consecutive_fail": 0,
    }


# 서킷 브레이커: 연속으로 TRIP_THRESHOLD번 실패한 provider는 COOLDOWN_SECONDS 동안 체인의
# 같은 그룹의 맨 뒤로 미룬다. 계속 죽어
# 있는 provider(키 만료, 서버 장애, codex/ollama의 긴 타임아웃)를 매 스텝 맨 앞에서 두드리느라
# 스텝마다 시간만 버리는 걸 막는다. 상태를 usage.json에 두는 이유: 한 번 실행 모드는 매번 새
# 프로세스라, 메모리에만 두면 학습한 게 다음 실행에 전달되지 않는다.
TRIP_THRESHOLD = 3
COOLDOWN_SECONDS = 600


def is_tripped(record: dict | None, now: datetime | None = None) -> bool:
    if not record or record.get("consecutive_fail", 0) < TRIP_THRESHOLD:
        return False
    last_failed = record.get("last_failed")
    if not last_failed:
        return False
    try:
        failed_at = datetime.fromisoformat(last_failed)
    except ValueError:
        return False
    return ((now or datetime.now()) - failed_at).total_seconds() < COOLDOWN_SECONDS


@contextmanager
def _usage_lock(path: str):
    # usage.json을 교체해도 각 프로세스가 같은 잠금 파일을 계속 사용한다.
    with open(path + ".lock", "a+b") as lock:
        if os.name == "nt":
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            yield


def _read_usage(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise UsageFormatError(f"사용량 파일이 손상되었습니다: {path} ({e})") from e
    if not isinstance(data, dict):
        raise UsageFormatError(f"사용량 파일 형식이 올바르지 않습니다 (dict가 아님): {path}")
    return data


def load_usage(path: str | None = None) -> dict:
    path = os.path.abspath(path or USAGE_FILE)
    try:
        if os.name != "nt":
            return _read_usage(path)
        if not os.path.exists(path):
            return {}
        # Windows에서는 열린 파일을 교체하지 못할 수 있어 읽기도 잠금으로 보호한다.
        with _usage_lock(path):
            return _read_usage(path)
    except OSError as e:
        raise UsageError(f"사용량 파일을 읽는 중 오류가 발생했습니다: {path} ({e})") from e


def _write_usage(path: str, data: dict) -> None:
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=os.path.dirname(path),
            prefix=".usage-", suffix=".tmp", delete=False,
        ) as f:
            temp_path = f.name
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, path)
        temp_path = None
    finally:
        if temp_path is not None:
            try:
                os.unlink(temp_path)
            except FileNotFoundError:
                pass


def save_usage(data: dict, path: str | None = None) -> None:
    make_parent = path is None
    path = os.path.abspath(path or USAGE_FILE)
    try:
        if make_parent:
            os.makedirs(os.path.dirname(path), exist_ok=True)
        with _usage_lock(path):
            _write_usage(path, data)
    except OSError as e:
        raise UsageError(f"사용량 파일을 저장하는 중 오류가 발생했습니다: {path} ({e})") from e


def _roll_today(record: dict) -> dict:
    # 날짜가 바뀌었으면 "오늘" 집계만 리셋한다. 전체 누적(total_*)은 그대로 둔다.
    if record.get("today_date") != _today():
        record["today_date"] = _today()
        record["today_success"] = 0
        record["today_fail"] = 0
    return record


def _record(provider: str, *, success: bool, error_text: str | None) -> None:
    path = os.path.abspath(USAGE_FILE)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with _usage_lock(path):
            try:
                data = _read_usage(path)
            except UsageFormatError as e:
                print(yellow(f"[경고] 사용량 파일을 읽지 못해 새로 시작합니다: {e}"), file=sys.stderr)
                data = {}

            record = _roll_today(data.get(provider) or _empty_record())
            if success:
                record["total_success"] += 1
                record["today_success"] += 1
                record["last_used"] = datetime.now().isoformat(timespec="seconds")
                record["consecutive_fail"] = 0
            else:
                record["consecutive_fail"] = record.get("consecutive_fail", 0) + 1
                record["total_fail"] += 1
                record["today_fail"] += 1
                record["last_error"] = error_text
                # last_error는 다음 실패 전까지 남으므로, 시각이 없으면 이미 해결된 옛 실패인지
                # 지금도 실패 중인지 구분할 수 없다.
                record["last_failed"] = datetime.now().isoformat(timespec="seconds")
            data[provider] = record
            _write_usage(path, data)
    except OSError as e:
        print(yellow(f"[경고] 사용량 기록을 저장하지 못했습니다: {path} ({e})"), file=sys.stderr)


def record_success(provider: str) -> None:
    _record(provider, success=True, error_text=None)


def record_failure(provider: str, error_text: str) -> None:
    _record(provider, success=False, error_text=error_text)
