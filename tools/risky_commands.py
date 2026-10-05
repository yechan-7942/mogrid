import shlex

# 허용 목록(exec_tools.ALLOWED_COMMANDS)에 든 명령이라도 되돌릴 수 없는 결과를 내는 형태가 있다.
# `rm -rf`나 `curl | sh`는 허용 목록과 shell=False 때문에 애초에 실행되지 않으므로 여기서 다루지
# 않는다 — 이 목록은 "실행은 되지만 위험한" 것들만 대상으로 한다.
# 판정은 보수적으로: 오탐은 확인 한 번 더 받는 비용이지만 미탐은 작업물/원격 저장소 손실이다.


def _has_flag(args: list[str], *flags: str) -> bool:
    for arg in args:
        if arg in flags:
            return True
        # -fd 처럼 묶인 단일 문자 옵션도 잡는다 (git clean -fd)
        if arg.startswith("-") and not arg.startswith("--"):
            if any(len(f) == 2 and f[1] in arg[1:] for f in flags if f.startswith("-") and not f.startswith("--")):
                return True
    return False


def risky_reason(command: str) -> str | None:
    try:
        parts = shlex.split(command)
    except ValueError:
        return None
    if not parts:
        return None
    program, args = parts[0], parts[1:]

    if program == "git" and args:
        sub, rest = args[0], args[1:]
        if sub == "push" and (_has_flag(rest, "-f", "--force", "--force-with-lease", "--delete", "-d") or any(a.startswith("+") for a in rest)):
            return "원격 저장소의 기록을 덮어쓰거나 삭제할 수 있는 git push"
        if sub == "reset" and "--hard" in rest:
            return "커밋하지 않은 변경을 전부 버리는 git reset --hard"
        if sub == "clean" and _has_flag(rest, "-f", "--force"):
            return "추적되지 않는 파일을 영구 삭제하는 git clean"
        if sub in ("checkout", "restore") and ("." in rest or "--" in rest):
            return "작업 중인 변경을 버릴 수 있는 git checkout/restore"
        if sub == "branch" and _has_flag(rest, "-D"):
            return "병합 여부와 상관없이 브랜치를 삭제하는 git branch -D"
        if sub == "stash" and rest[:1] in (["drop"], ["clear"]):
            return "stash를 영구 삭제하는 git stash drop/clear"

    if program in ("docker", "docker-compose"):
        words = set(args)
        if words & {"rm", "rmi", "prune", "down"} or ("-v" in args and "down" in words):
            return "컨테이너/이미지/볼륨을 삭제하는 docker 명령"

    if program in ("pip", "pip3") and args[:1] == ["uninstall"]:
        return "패키지를 제거하는 pip uninstall"
    if program == "python3" or program == "python":
        if args[:3] in (["-m", "pip", "uninstall"],):
            return "패키지를 제거하는 pip uninstall"

    if program in ("npm", "yarn") and args[:1] in (["publish"], ["unpublish"]):
        return "패키지를 외부 레지스트리에 게시/삭제하는 명령"

    if program == "curl":
        for i, arg in enumerate(args):
            if arg in ("-X", "--request") and i + 1 < len(args) and args[i + 1].upper() != "GET":
                return "서버에 쓰기 요청을 보내는 curl"
            if arg in ("-d", "--data", "--data-raw", "--data-binary", "-F", "--form", "-T", "--upload-file"):
                return "서버에 데이터를 보내는 curl"
    return None
