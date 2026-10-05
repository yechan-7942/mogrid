import argparse
import os
import sys
import webbrowser
from datetime import datetime
from getpass import getpass, getuser
from typing import Callable

from dotenv import find_dotenv, load_dotenv, set_key

from agent_loop.loop import AgentLoopError, run_agent
from agent_loop.session import (
    MAX_SESSION_ENTRIES,
    SessionError,
    delete_session,
    list_sessions,
    load_session,
    session_file_path,
    save_session,
    session_prompt_entries,
    trim_session,
)
from agent_loop.summarizer import SUMMARY_PREFIX, summarize_entries
from banner import render_welcome_banner
from colors import bold, cyan, dim, green, red, yellow
from router.fallback import PROVIDERS, AllProvidersFailedError
from router.health_check import run_all_checks
from evals.run_evals import run_evals
from evals.tasks import TASKS
from router.smoke import run_smoke_tests
from router.usage import COOLDOWN_SECONDS, UsageError, is_tripped, load_usage
from tools.skills import SkillError, create_skill, discover_skills, global_skills_dir, project_skills_dir
from tools.undo import UndoError, undo_last_run

try:
    # import만 해도 input()이 readline 줄 편집을 쓴다. 없으면 터미널 기본 편집이
    # 바이트 단위로 지워서, 한글(3바이트)에 백스페이스를 치면 깨진 바이트가 남는다.
    import readline  # noqa: F401
except ImportError:  # Windows 등 readline이 없는 환경
    pass

PROVIDER_SETUP = [
    ("GROQ_API_KEY", "Groq", "https://console.groq.com/keys"),
    ("GEMINI_API_KEY", "Gemini (Google AI Studio)", "https://aistudio.google.com/app/apikey"),
    ("OPENROUTER_API_KEY", "OpenRouter", "https://openrouter.ai/keys"),
    ("MISTRAL_API_KEY", "Mistral", "https://console.mistral.ai/api-keys"),
    ("NVIDIA_API_KEY", "NVIDIA NIM", "https://build.nvidia.com/settings/api-keys"),
]


def read_line(prompt: str) -> str:
    # readline이 있어도 터미널/IME 조합에 따라 깨진 UTF-8이 들어올 수 있다.
    # 그 줄은 이미 소비됐으므로 프로세스를 죽이지 말고 다시 입력받는다.
    while True:
        try:
            return input(prompt)
        except UnicodeDecodeError:
            print(yellow("[경고] 입력에 깨진 글자가 섞여 있어 읽지 못했습니다. 다시 입력해 주세요."), file=sys.stderr)


def run_setup() -> None:
    env_path = find_dotenv(usecwd=True)
    if not env_path:
        env_path = os.path.join(os.getcwd(), ".env")
        open(env_path, "a", encoding="utf-8").close()
    load_dotenv(env_path)

    print(f"API 키는 {env_path}에 저장된다.\n")
    print(
        "각 provider마다 키 발급 페이지를 브라우저로 열어줄 테니, 로그인 후 발급받은 "
        "키를 여기에 붙여넣어라. 로그인/키 발급은 직접 해야 한다 — 필요 없는 provider는 "
        "Enter로 건너뛰면 된다."
    )

    for env_var, label, url in PROVIDER_SETUP:
        if os.getenv(env_var):
            answer = (
                read_line(f"\n{label}({env_var})은 이미 설정되어 있다. 새로 발급받아 교체할까? (y/N): ")
                .strip()
                .lower()
            )
            if answer != "y":
                continue

        print(f"\n[{label}] 키 발급 페이지를 연다: {url}")
        if not webbrowser.open(url):
            print("브라우저를 자동으로 열지 못했다. 위 URL을 직접 열어라.")

        key = getpass(f"{label} API 키를 붙여넣어라 (건너뛰려면 Enter): ").strip()
        if not key:
            print(f"{label} 건너뜀.")
            continue

        set_key(env_path, env_var, key)
        os.chmod(env_path, 0o600)
        os.environ[env_var] = key
        print(f"{label} 저장 완료.")

    print("\n설정 완료. mogrid를 실행하면 방금 저장한 키들이 자동으로 로드된다.")


_STATUS_LABELS = {"ok": "OK", "missing": "누락", "error": "에러", "skipped": "건너뜀"}
_STATUS_COLORS = {"ok": green, "missing": red, "error": red, "skipped": dim}


def run_check_models() -> int:
    print(bold(cyan("provider별 기본 모델 가용성 확인 중...\n")))
    exit_code = 0
    for provider, status, detail in run_all_checks():
        color = _STATUS_COLORS.get(status, dim)
        label = _STATUS_LABELS.get(status, status)
        print(f"[{color(label)}] {provider}: {detail}")
        if status in ("missing", "error"):
            exit_code = 1
    return exit_code


_PROVIDER_DISPLAY_NAMES = {
    "groq": "Groq",
    "gemini": "Gemini",
    "openrouter": "OpenRouter",
    "mistral": "Mistral",
    "nvidia": "NVIDIA NIM",
    "ollama": "Ollama",
    "codex": "Codex CLI",
}


def run_status() -> int:
    try:
        data = load_usage()
    except UsageError as e:
        print(red(f"[에러] 사용량 파일을 읽지 못했습니다: {e}"), file=sys.stderr)
        return 1

    print(bold(cyan("provider별 사용량 (mogrid를 통해 호출된 기록 기준)\n")))
    for name, _, _ in PROVIDERS:
        label = _PROVIDER_DISPLAY_NAMES.get(name, name)
        record = data.get(name)
        if not record:
            print(f"[{dim('기록 없음')}] {label}")
            continue

        today = f"오늘 성공 {record['today_success']}회"
        if record["today_fail"]:
            today += f", 실패 {record['today_fail']}회"
        total = f"전체 성공 {record['total_success']}회"
        if record["total_fail"]:
            total += f", 실패 {record['total_fail']}회"
        last_used = record.get("last_used") or "-"

        print(f"[{green('사용됨')}] {label}: {today} / {total} (마지막 성공: {last_used})")
        if is_tripped(record):
            print(
                yellow(
                    f"    연속 {record['consecutive_fail']}회 실패 중이라 "
                    f"{COOLDOWN_SECONDS // 60}분간 후순위로 밀려 있습니다."
                )
            )
        if record.get("last_error"):
            last_failed = record.get("last_failed")
            if not last_failed:
                when = "시각 미기록"  # last_failed 필드가 생기기 전에 기록된 실패
            elif record.get("last_used") and record["last_used"] > last_failed:
                when = f"{last_failed}, 이후 정상 호출됨"
            else:
                when = last_failed
            print(dim(f"    마지막 실패 사유 ({when}): {record['last_error'][:200]}"))

    print(dim("\n실제 provider 쪽 잔여 할당량이 아니라, mogrid를 거쳐 호출된 횟수입니다."))
    return 0


_SMOKE_COLORS = {"ok": green, "bad_format": red, "error": red, "skipped": dim}
_SMOKE_LABELS = {"ok": "OK", "bad_format": "형식 불량", "error": "에러", "skipped": "건너뜀"}


def run_smoke() -> int:
    print(bold(cyan("provider별 실제 호출 점검 (호출 한도를 소량 사용합니다)\n")))
    exit_code = 0
    for name, status, detail, seconds in run_smoke_tests():
        color = _SMOKE_COLORS.get(status, dim)
        print(f"[{color(_SMOKE_LABELS.get(status, status))}] {name} ({seconds:.1f}초): {detail}")
        if status in ("bad_format", "error"):
            exit_code = 1
    return exit_code


def run_eval(args: list[str]) -> int:
    known = {t.name for t in TASKS}
    unknown = [a for a in args if a not in known]
    if unknown:
        print(red(f"[에러] 알 수 없는 평가 작업: {', '.join(unknown)}"), file=sys.stderr)
        print(f"사용 가능: {', '.join(sorted(known))}", file=sys.stderr)
        return 1
    print(bold(cyan("고정 작업 세트 평가 (실제 LLM을 호출합니다)\n")))
    results = run_evals(args or None)
    for name, ok, detail, seconds in results:
        label = green("통과") if ok else red("실패")
        suffix = f" - {detail}" if detail else ""
        print(f"[{label}] {name} ({seconds:.1f}초){suffix}")
    passed = sum(1 for _, ok, _, _ in results if ok)
    print(f"\n{passed}/{len(results)} 통과")
    return 0 if passed == len(results) else 1


def run_sessions(args: list[str]) -> int:
    if args[:1] == ["delete"]:
        if len(args) != 2:
            print(red("[에러] 사용법: mogrid sessions delete <세션 이름>"), file=sys.stderr)
            return 1
        try:
            delete_session(args[1])
        except SessionError as e:
            print(red(f"[에러] {e}"), file=sys.stderr)
            return 1
        print(f"세션을 삭제했습니다: {args[1]}")
        return 0
    if args:
        print(red("[에러] 사용법: mogrid sessions [delete <세션 이름>]"), file=sys.stderr)
        return 1

    sessions = list_sessions()
    print(bold(cyan("프로젝트별 저장된 세션\n")))
    if not sessions:
        print(dim("저장된 세션이 없습니다."))
        return 0
    current = os.path.splitext(os.path.basename(session_file_path()))[0]
    for item in sessions:
        marker = green(" (현재 프로젝트)") if item["name"] == current else ""
        count = "손상됨" if item["entries"] is None else f"{item['entries']}개 기록"
        when = datetime.fromtimestamp(item["mtime"]).strftime("%Y-%m-%d %H:%M") if item["mtime"] else "-"
        print(f"{item['name']}{marker}: {count}, 마지막 수정 {when}")
    print(dim("\n현재 프로젝트의 세션은 자동으로 이어받습니다. 지우려면: mogrid sessions delete <이름>"))
    return 0


def run_skills_new(args: list[str]) -> int:
    scope = "global" if "--global" in args else "project"
    names = [a for a in args if a != "--global"]
    if len(names) != 1:
        print(red("[에러] 사용법: mogrid skills new <이름> [--global]"), file=sys.stderr)
        return 1
    try:
        path = create_skill(names[0], scope)
    except SkillError as e:
        print(red(f"[에러] {e}"), file=sys.stderr)
        return 1
    print(f"스킬 템플릿을 만들었습니다: {path}")
    print(dim("TODO 부분(description과 본문)을 직접 채워야 모델이 제대로 쓸 수 있습니다."))
    return 0


def run_skills() -> int:
    skills, errors = discover_skills()

    print(bold(cyan("사용 가능한 스킬\n")))
    if not skills:
        print(dim("등록된 스킬이 없습니다."))
    for skill in sorted(skills.values(), key=lambda s: s.name):
        origin = "프로젝트" if skill.source == "project" else "전역"
        print(f"[{green(origin)}] {bold(skill.name)}: {skill.description}")
        print(dim(f"    {skill.path}"))

    # 깨진 스킬은 조용히 빠지면 "왜 안 불러지지"로 한참 헤매게 된다 — 이 명령의 존재
    # 이유 절반이 이 목록이다.
    if errors:
        print(red(bold("\n읽지 못한 스킬 파일\n")))
        for path, message in errors:
            print(f"[{red('에러')}] {path}: {message}")

    print(
        dim(
            f"\n스킬 위치: {project_skills_dir()} (프로젝트), {global_skills_dir()} (전역). "
            "이름이 같으면 프로젝트 쪽이 우선합니다."
        )
    )
    return 1 if errors else 0


def run_undo() -> int:
    try:
        report = undo_last_run()
    except UndoError as e:
        print(red(f"[에러] {e}"), file=sys.stderr)
        return 1
    print(bold(cyan("마지막 작업이 바꾼 파일을 되돌렸습니다\n")))
    for line in report:
        print(f"  {line}")
    print(dim("\nrun_command로 실행한 명령의 부수효과(패키지 설치, git 조작 등)는 되돌리지 않습니다."))
    return 0


def _colorize_diff(text: str) -> str:
    lines = []
    for line in text.split("\n"):
        if line.startswith(("+++", "---")):
            lines.append(bold(line))
        elif line.startswith("+"):
            lines.append(green(line))
        elif line.startswith("-"):
            lines.append(red(line))
        else:
            lines.append(line)
    return "\n".join(lines)


def interactive_confirm(reason: str) -> bool:
    answer = read_line(
        f"\n{yellow(bold('[확인 필요]'))} {_colorize_diff(reason)}\n진행할까요? (y/N): "
    ).strip().lower()
    return answer == "y"


def one_shot_confirm(auto_approve: bool):
    def _confirm(reason: str) -> bool:
        if auto_approve:
            return True
        print(
            red(f"[차단됨] 확인이 필요한 작업이라 비대화형 모드에서는 실행하지 않았습니다: {reason}"),
            file=sys.stderr,
        )
        print(
            dim("실행하려면 --yes 옵션이나 MOGRID_AUTO_APPROVE=1 환경변수를 사용하세요."),
            file=sys.stderr,
        )
        return False

    return _confirm


def has_any_provider_key() -> bool:
    return any(os.getenv(env_var) for env_var, _, _ in PROVIDER_SETUP)


_no_key_hint_shown = False


def print_no_key_hint_if_needed() -> None:
    # 키가 하나도 없으면 fallback이 provider 5개를 순서대로 다 찍어보고 나서야
    # 실패한다 - 그 전에 원인을 바로 알려준다. 프로세스당 한 번만 보여준다
    # (대화형 모드에서 작업마다 반복 출력되면 소음이 된다).
    global _no_key_hint_shown
    if _no_key_hint_shown or has_any_provider_key():
        return
    _no_key_hint_shown = True
    print(
        yellow(
            "[안내] 설정된 provider API 키가 없습니다. 'mogrid setup'으로 키를 등록하세요. "
            "(키가 필요 없는 로컬 Ollama나 codex CLI가 준비돼 있으면 그걸로 시도합니다.)"
        ),
        file=sys.stderr,
    )


def run_task(
    task: str, session_history: list[str], confirm: Callable[[str], bool] | None = None
) -> str | None:
    print_no_key_hint_if_needed()
    try:
        # 프롬프트에 실을 때만 더 강하게 줄인 사본을 넘긴다 — 호출자가 들고 있는
        # session_history 원본은 그대로 둬야 요약/저장이 온전한 기록을 쓴다.
        result = run_agent(
            task,
            session_history=session_prompt_entries(session_history),
            confirm=confirm,
        )
    except AgentLoopError as e:
        print(red(f"[에러] 작업을 완료하지 못했습니다: {e}"), file=sys.stderr)
        return None
    print(green(bold("\n=== 최종 결과 ===")))
    print(result)
    return result


def summarize_session_if_needed(session_history: list[str]) -> list[str]:
    if len(session_history) <= MAX_SESSION_ENTRIES:
        return trim_session(session_history)

    # 그냥 자르면 오래된 작업 기록이 통째로 사라진다. 넘치는 만큼만 LLM으로 요약해서
    # 한 항목으로 압축하고, 최근 기록은 그대로 유지한다.
    keep_count = MAX_SESSION_ENTRIES - 1
    to_summarize = session_history[:-keep_count]
    recent = session_history[-keep_count:]
    try:
        summary = summarize_entries(to_summarize)
    except AllProvidersFailedError as e:
        print(yellow(f"[경고] 세션 요약에 실패해 오래된 기록을 요약 없이 정리합니다: {e}"), file=sys.stderr)
        return trim_session(session_history)
    return trim_session([f"{SUMMARY_PREFIX}{summary}"] + recent)


def load_session_safely() -> list[str]:
    try:
        return load_session()
    except SessionError as e:
        print(yellow(f"[경고] 이전 세션을 불러오지 못해 새로 시작합니다: {e}"), file=sys.stderr)
        return []


def save_session_safely(session_history: list[str]) -> None:
    try:
        save_session(session_history)
    except SessionError as e:
        print(yellow(f"[경고] 세션을 저장하지 못했습니다: {e}"), file=sys.stderr)


def run_interactive() -> None:
    try:
        user = getuser()
    except OSError:
        user = None
    print(render_welcome_banner(user=user))
    session_history = load_session_safely()
    while True:
        try:
            task = read_line(f"\n{bold(cyan('작업 >'))} ").strip()
        except EOFError:
            print()
            break
        except KeyboardInterrupt:
            print()
            break
        if not task:
            continue
        if task in ("exit", "quit"):
            break
        if task == "reset":
            session_history = []
            save_session_safely(session_history)
            print(dim("세션을 초기화했습니다."))
            continue
        if task == "status":
            run_status()
            continue
        if task == "skills":
            run_skills()
            continue
        if task.startswith("skills new "):
            run_skills_new(task.split()[2:])
            continue
        if task == "undo":
            run_undo()
            continue
        if task == "sessions":
            run_sessions([])
            continue
        result = run_task(task, session_history, confirm=interactive_confirm)
        if result is not None:
            session_history.append(f"작업: {task}\n결과: {result}")
            session_history = summarize_session_if_needed(session_history)
            save_session_safely(session_history)


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "setup":
        run_setup()
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "check-models":
        sys.exit(run_check_models())
    if len(sys.argv) >= 2 and sys.argv[1] == "status":
        sys.exit(run_status())
    if len(sys.argv) >= 3 and sys.argv[1] == "skills" and sys.argv[2] == "new":
        sys.exit(run_skills_new(sys.argv[3:]))
    if len(sys.argv) >= 2 and sys.argv[1] == "skills":
        sys.exit(run_skills())
    if len(sys.argv) >= 2 and sys.argv[1] == "smoke":
        sys.exit(run_smoke())
    if len(sys.argv) >= 2 and sys.argv[1] == "eval":
        sys.exit(run_eval(sys.argv[2:]))
    if len(sys.argv) >= 2 and sys.argv[1] == "sessions":
        sys.exit(run_sessions(sys.argv[2:]))
    if len(sys.argv) >= 2 and sys.argv[1] == "undo":
        sys.exit(run_undo())

    parser = argparse.ArgumentParser(
        prog="mogrid",
        description="파일을 읽고 쓰며 작업을 수행하는 에이전트 CLI",
    )
    parser.add_argument(
        "task",
        nargs="?",
        default=None,
        help="한 번 실행할 작업 설명. 생략하면 대화형 모드로 진입한다. "
        "'setup'을 주면 provider API 키 설정 마법사를, 'check-models'를 주면 "
        "각 provider의 기본 모델이 아직 살아있는지, 'status'를 주면 provider별 "
        "호출 사용량을, 'skills'를 주면 등록된 스킬 목록을, 'undo'를 주면 마지막 작업이 바꾼 파일을 되돌리고, 'sessions'를 주면 프로젝트별 저장된 세션을 보거나 지우고, 'smoke'를 주면 각 provider를 실제로 한 번 호출해 tool 호출 JSON 형식으로 답하는지, 'eval'을 주면 고정 작업 세트로 에이전트 품질을 점검한다.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="한 번 실행 모드에서 확인이 필요한 작업(run_command, 기존 파일 덮어쓰기)도 "
        "묻지 않고 진행한다. 대화형 모드에는 영향 없음(항상 직접 확인받음).",
    )
    args = parser.parse_args()

    if args.task:
        auto_approve = args.yes or os.environ.get("MOGRID_AUTO_APPROVE") == "1"
        session_history = load_session_safely()
        result = run_task(args.task, session_history, confirm=one_shot_confirm(auto_approve))
        if result is not None:
            session_history.append(f"작업: {args.task}\n결과: {result}")
            session_history = summarize_session_if_needed(session_history)
            save_session_safely(session_history)
        else:
            # run_task가 None을 반환했다는 건 작업이 실패했다는 뜻이다 — 여기서
            # exit code를 0으로 두면 스크립트/CI에서 성공 여부를 판단할 수 없다.
            sys.exit(1)
    else:
        run_interactive()


if __name__ == "__main__":
    main()
