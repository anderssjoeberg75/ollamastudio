"""Docker-sandbox för Codex-kommandokörning (Agentor-arkitektur).

Isolerar kommandokörning i en Docker-container med arbetsytan monterad som /workspace.
Skyddar värddatorn mot oavsiktliga systemändringar eller skadlig kod, och ger
en konsekvent Linux-utvecklingsmiljö oavsett om värden kör Windows, Mac eller Linux.
"""
import os
import shutil
import subprocess
import time
import uuid

from ..config import setting_bool, setting_str
from studio.logging_util import get_logger as _get_logger
_log = _get_logger(__name__)


_docker_cache_time = 0
_docker_cached_status = None


def docker_available(force_refresh=False):
    """Kontrollera om Docker CLI och daemon är tillgängliga."""
    global _docker_cache_time, _docker_cached_status
    now = time.time()
    if not force_refresh and _docker_cached_status is not None and (now - _docker_cache_time) < 30:
        return _docker_cached_status

    docker_bin = shutil.which("docker")
    if not docker_bin:
        _docker_cached_status = False
        _docker_cache_time = now
        return False

    try:
        res = subprocess.run([docker_bin, "info", "--format", "{{.ServerVersion}}"],
                             capture_output=True, text=True, timeout=3,
                             stdin=subprocess.DEVNULL)
        _docker_cached_status = (res.returncode == 0)
    except Exception:
        _log.debug("ignored exception", exc_info=True)
        _docker_cached_status = False

    _docker_cache_time = now
    return _docker_cached_status


def sandbox_enabled():
    """Är Docker sandbox aktiverad i inställningarna?"""
    return setting_bool("code_sandbox_enabled")


def sandbox_image():
    """Vilken container-image som ska användas för sandlådan."""
    img = setting_str("code_sandbox_image")
    return img.strip() if img and img.strip() else "python:3.12-slim"


def sandbox_info():
    """Information om sandlådans status för UI och API."""
    avail = docker_available()
    en = sandbox_enabled()
    return {
        "enabled": en,
        "available": avail,
        "image": sandbox_image(),
        "active": en and avail,
        "status_text": "Aktiv (Docker)" if (en and avail) else ("Ej tillgänglig (Docker saknas)" if en else "Avstängd (Körs lokalt)")
    }


def _inside(path, root):
    """Är path samma som, eller under, root? (båda redan realpath:ade)"""
    return path == root or path.startswith(root + os.sep)


def _remove_planted_git(git_dir, had_git):
    """Ta bort en .git som containern skapade i en arbetsyta utan repo (Issue #186).
    Returnerar True om något togs bort."""
    if had_git or not os.path.lexists(git_dir):
        return False
    try:
        if os.path.isdir(git_dir) and not os.path.islink(git_dir):
            shutil.rmtree(git_dir)
        else:
            os.unlink(git_dir)
    except OSError as e:
        _log.warning("could not remove planted .git at %s: %s", git_dir, e)
    return True


def run_in_sandbox(toks, cwd, timeout=120, env=None, output_cap=20000, allowed_root=None):
    """Kör kommandot inuti en Docker-container med cwd monterat till /workspace.

    `allowed_root` begränsar vilken värdkatalog som får monteras (Issue #119).
    Anroparen skickar in arbetsytans rot; utan den är funktionen bara avsedd för
    interna anrop med känd cwd. Returnerar (ok, text).
    """
    if not isinstance(toks, (list, tuple)) or not toks:
        return False, "Inget kommando angavs"
    if not all(isinstance(t, str) and "\x00" not in t for t in toks):
        return False, "Kommandot innehåller ogiltiga tecken"

    abs_cwd = os.path.realpath(cwd)
    if not os.path.isdir(abs_cwd):
        return False, "Arbetskatalogen finns inte: %s" % cwd
    if allowed_root:
        root = os.path.realpath(allowed_root)
        if not _inside(abs_cwd, root):
            return False, "Arbetskatalogen ligger utanför tillåten rot"

    if not docker_available():
        return False, "Docker sandbox är aktiverad men Docker daemon hittades inte eller är inte igång."

    img = sandbox_image()

    # Bygg docker run anrop
    # -i: interaktiv ström (utan tty), stdin=DEVNULL stänger den
    # -v: montera lokal arbetsyta
    # -w /workspace: arbetskatalog i containern
    # --rm: städa upp containern efter körning
    # Hardening: cap resources, block privilege escalation, drop all
    # capabilities and run as the host user so the container cannot write
    # root-owned files or reach host git through .git (Issue #125). Network is
    # left on by default; see code_sandbox_isolate_network.
    cname = "ostudio-" + uuid.uuid4().hex[:12]
    cmd = [
        "docker", "run", "--rm", "-i",
        "--name", cname,
        "--security-opt", "no-new-privileges",
        "--cap-drop", "ALL",
        "--pids-limit", "512",
        "--memory", "2g", "--memory-swap", "2g",
        "--cpus", "2",
    ]
    # Opt-in full nätisolering (se inställningen). AV som default så nmap m.fl. funkar.
    if setting_bool("code_sandbox_isolate_network"):
        cmd += ["--network", "none"]
    if hasattr(os, "getuid"):
        cmd += ["--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp"]
    cmd += [
        "-v", f"{abs_cwd}:/workspace",
        "-w", "/workspace",
    ]
    # .git skrivskyddat: kod i containern får inte plantera hooks/fsmonitor som
    # host-gitkommandon sedan kör (Issue #125).
    git_dir = os.path.join(abs_cwd, ".git")
    had_git = os.path.lexists(git_dir)
    if had_git:
        cmd += ["-v", f"{git_dir}:/workspace/.git:ro"]

    # Skicka med ofarliga miljövariabler vid behov
    if env:
        for k in ("CI", "PYTHONUNBUFFERED", "TERM"):
            if k in env:
                cmd.extend(["-e", f"{k}={env[k]}"])

    cmd.append(img)
    cmd.extend(toks)

    try:
        p = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            stdin=subprocess.DEVNULL
        )
    except subprocess.TimeoutExpired:
        # Issue #56: Döda containern vid timeout
        try:
            subprocess.run(["docker", "rm", "-f", cname], capture_output=True, timeout=15)
        except Exception:
            pass
        _remove_planted_git(git_dir, had_git)
        return False, f"Timeout efter {timeout}s – containern {cname} stoppad"
    except Exception as e:
        _remove_planted_git(git_dir, had_git)
        return False, f"Kunde inte köra i sandlåda: {e}"
    if _remove_planted_git(git_dir, had_git):
        return False, ("[sandbox: %s] blockerat: kommandot skapade .git i arbetsytan – den har tagits bort "
                       "(host-git skulle annars köra dess filter)" % img)

    out = (p.stdout or "") + (("\n" + p.stderr) if p.stderr else "")
    out = out.strip()
    if len(out) > output_cap:
        out = out[:output_cap] + "\n… (avkortat)"

    header = f"[sandbox: {img}] exit {p.returncode}"
    return (p.returncode == 0), header + ("\n" + out if out else "")
