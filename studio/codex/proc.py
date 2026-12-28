"""Kör kommandon så att en timeout dödar hela processträdet (Issue #199, #222).

subprocess.run dödar bara det direkta barnet vid timeout; allt det startat
(npm → sh → node, testservrar, xdist-arbetare) lever vidare. Här startas
kommandot i en egen processgrupp/session som dödas i sin helhet, och utdata
kan begränsas löpande i läsartrådar så en skenande process aldrig fyller RAM."""
import os
import signal
import subprocess
import threading
import time


def _kill_tree(p):
    if os.name == "posix":
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    else:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)


kill_tree = _kill_tree


def _drain_capped(stream, buf, cap, truncated_ev, kill_fn):
    """Läs en binär pipe tills EOF och behåll högst `cap` bytes i minnet (Issue #222)."""
    try:
        while True:
            chunk = stream.read(16384)
            if not chunk:
                break
            if len(buf) < cap:
                rem = cap - len(buf)
                if len(chunk) <= rem:
                    buf.extend(chunk)
                else:
                    buf.extend(chunk[:rem])
                    if not truncated_ev.is_set():
                        truncated_ev.set()
                        kill_fn()
            else:
                if not truncated_ev.is_set():
                    truncated_ev.set()
                    kill_fn()
    except OSError:
        pass
    finally:
        try:
            stream.close()
        except OSError:
            pass


def run_killable(cmd, *, timeout, cwd=None, env=None, text=True, input=None, output_cap=None):
    """Som subprocess.run(..., capture_output=True): returnerar CompletedProcess och
    kastar subprocess.TimeoutExpired – efter att hela processgruppen dödats.

    Med `output_cap` (antal bytes per ström) läses stdout/stderr i två trådar med
    begränsade buffertar; när taket passeras dödas processträdet och resultatet
    märks med `res.truncated = True`."""
    if output_cap is None:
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
        res = subprocess.CompletedProcess(cmd, p.returncode, out, err)
        res.truncated = False
        return res

    cap = max(1, int(output_cap))
    kw = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env, text=False,
              stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL)
    if os.name == "posix":
        kw["start_new_session"] = True
    else:
        kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    p = subprocess.Popen(cmd, **kw)

    out_buf = bytearray()
    err_buf = bytearray()
    truncated = threading.Event()
    kill_lock = threading.Lock()
    killed = [False]

    def _kill_once():
        with kill_lock:
            if not killed[0]:
                killed[0] = True
                _kill_tree(p)

    t_out = threading.Thread(target=_drain_capped, args=(p.stdout, out_buf, cap, truncated, _kill_once), daemon=True)
    t_err = threading.Thread(target=_drain_capped, args=(p.stderr, err_buf, cap, truncated, _kill_once), daemon=True)
    t_out.start()
    t_err.start()

    if input is not None and p.stdin is not None:
        raw_in = input.encode("utf-8") if isinstance(input, str) else input
        def _feed():
            try:
                p.stdin.write(raw_in)
            except OSError:
                pass
            finally:
                try:
                    p.stdin.close()
                except OSError:
                    pass
        threading.Thread(target=_feed, daemon=True).start()

    deadline = time.monotonic() + timeout if timeout is not None else None
    try:
        p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_once()
        t_out.join(timeout=5)
        t_err.join(timeout=5)
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        raise
    except BaseException:
        _kill_once()
        t_out.join(timeout=5)
        t_err.join(timeout=5)
        p.wait()
        raise

    _kill_once()
    rem = max(1.0, (deadline - time.monotonic())) if deadline is not None else 5.0
    t_out.join(timeout=min(5.0, rem))
    t_err.join(timeout=min(5.0, rem))

    if text:
        out_val = out_buf.decode("utf-8", errors="replace")
        err_val = err_buf.decode("utf-8", errors="replace")
        if truncated.is_set():
            if len(out_buf) >= cap:
                out_val += "\n… (truncated)"
            if len(err_buf) >= cap:
                err_val += "\n… (truncated)"
    else:
        out_val = bytes(out_buf)
        err_val = bytes(err_buf)
    res = subprocess.CompletedProcess(cmd, p.returncode, out_val, err_val)
    res.truncated = truncated.is_set()
    return res
