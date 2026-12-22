"""Kör kommandon så att en timeout dödar hela processträdet (Issue #199).

subprocess.run dödar bara det direkta barnet vid timeout; allt det startat
(npm → sh → node, testservrar, xdist-arbetare) lever vidare. Här startas
kommandot i en egen processgrupp/session som dödas i sin helhet."""
import os
import signal
import subprocess


def _kill_tree(p):
    if os.name == "posix":
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    else:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)


def run_killable(cmd, *, timeout, cwd=None, env=None, text=True, input=None):
    """Som subprocess.run(..., capture_output=True): returnerar CompletedProcess och
    kastar subprocess.TimeoutExpired – efter att hela processgruppen dödats."""
    kw = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env, text=text,
              stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL)
    if text:
        kw["encoding"] = "utf-8"
        kw["errors"] = "replace"
    if os.name == "posix":
        kw["start_new_session"] = True
    else:
        kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    p = subprocess.Popen(cmd, **kw)
    try:
        out, err = p.communicate(input=input, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(p)
        p.communicate()
        raise
    except BaseException:
        _kill_tree(p)
        p.wait()
        raise
    # Även efter ett normalt avslut kan barn ha lämnats kvar i gruppen.
    _kill_tree(p)
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)
