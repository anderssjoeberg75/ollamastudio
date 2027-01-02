"""Självuppdatering: "Uppdatera"-knappen hämtar senaste kod och startar om.

git pull i projektmappen (APP_DIR) – skild från Codex arbetsyta."""
import os
import subprocess
import sys
import threading
import time

from .codex.gitops import git_available
from . import config
from studio.logging_util import get_logger as _get_logger
_log = _get_logger(__name__)


# --------------------------------------------------------------------------
# Självuppdatering: "Uppdatera"-knappen hämtar senaste kod (git pull) i APP_DIR
# och startar om processen så den nya koden träder i kraft. Kräver att appmappen
# är ett git-repo. Skild från Codex git-hjälparna (som jobbar mot arbetsytan).
# --------------------------------------------------------------------------
_update_lock = threading.Lock()


def _git(d, *args, timeout=120):
    """git i appmappen med fast språk – utdata tolkas aldrig, men felmeddelanden blir förutsägbara."""
    env = dict(os.environ, LC_ALL="C", LANG="C")
    return subprocess.run(["git"] + list(args), cwd=d, env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)


def _head(d):
    r = _git(d, "rev-parse", "HEAD", timeout=30)
    return (r.stdout or "").strip() if r.returncode == 0 else ""


def self_update():
    """git pull --ff-only i appmappen. Returnerar {ok, output, restart, updated}.
    Startar INTE om själv – handlern gör det efter att svaret skickats.

    Säkerhet (Issue #141): körs aldrig parallellt, vägrar vid ocommittade ändringar i
    spårade filer, avgör "redan uppdaterad" via HEAD-sha (inte språkberoende text) och
    rullar tillbaka med reset --keep, som aldrig raderar lokala ändringar."""
    if not _update_lock.acquire(blocking=False):
        return {"ok": False, "output": "Uppdatering pågår redan.", "restart": False}
    try:
        return _self_update_locked()
    finally:
        _update_lock.release()


def _self_update_locked():
    d = config.APP_DIR
    if not git_available():
        return {"ok": False, "output": "git är inte installerat på servern.", "restart": False}
    if not os.path.isdir(os.path.join(d, ".git")):
        return {"ok": False,
                "output": "Appmappen (%s) är inget git-repo – kan inte hämta uppdateringar. "
                          "Klona projektet från GitHub för att kunna uppdatera härifrån." % d,
                "restart": False}
    try:
        dirty = _git(d, "status", "--porcelain", "--untracked-files=no", timeout=30)
        if dirty.returncode != 0 or (dirty.stdout or "").strip():
            return {"ok": False,
                    "output": "Appmappen har ocommittade ändringar i spårade filer – uppdaterar inte "
                              "(de skulle annars kunna gå förlorade):\n" + (dirty.stdout or dirty.stderr or "").strip(),
                    "restart": False}
        old = _head(d)
        if not old:
            # Ingen känd utgångspunkt att återställa till – uppdatera inte (Issue #196).
            return {"ok": False, "output": "Kunde inte läsa nuvarande commit – uppdaterar inte.",
                    "restart": False}
        r = _git(d, "pull", "--ff-only")
    except Exception as e:
        return {"ok": False, "output": "git pull gick inte: %s" % e, "restart": False}
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    if r.returncode != 0:
        return {"ok": False,
                "output": out or ("git pull misslyckades (kod %d)" % r.returncode),
                "restart": False}
    new = _head(d)
    already = bool(old) and old == new
    if not already:
        # Säkerhetsnät: starta bara om ifall den hämtade koden faktiskt kompilerar och kan importeras (Issue #53)
        # Om repot har ett studio/-paket kontrollerar vi import av studio.web.server och ollama_web,
        # annars (t.ex. minimala testrepon) kompileras alla befintliga python-filer.
        import tempfile
        try:
            with tempfile.TemporaryDirectory() as tmp:
                test_env = dict(os.environ, OLLAMA_STUDIO_DB=os.path.join(tmp, "check.db"))
                test_env["PYTHONPATH"] = d + (os.pathsep + test_env["PYTHONPATH"] if "PYTHONPATH" in test_env else "")
                if os.path.isdir(os.path.join(d, "studio")):
                    chk = subprocess.run(
                        [sys.executable, "-c", "import studio.web.server, ollama_web"],
                        cwd=d, env=test_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60
                    )
                else:
                    chk = subprocess.run(
                        [sys.executable, "-m", "compileall", "-q", d],
                        cwd=d, env=test_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60
                    )
            failed, detail = chk.returncode != 0, (chk.stderr or chk.stdout or "").strip()
        except (subprocess.TimeoutExpired, OSError) as e:
            # Kontrollen kunde inte köras – koden räknas som overifierad (Issue #196).
            failed, detail = True, "the import check failed or timed out: %s" % e
        if failed:
            if old:
                _git(d, "reset", "--keep", old, timeout=60)
            return {"ok": False,
                    "output": "Ny kod importeras inte – återställd, startar INTE om:\n" + detail,
                    "restart": False}
    return {"ok": True, "output": out or "Redan uppdaterad.",
            "restart": not already, "updated": not already}


def _restart_process():
    """Ersätt den nuvarande processen med en ny (plockar upp nyss hämtad kod).
    Återvänder aldrig. Den lyssnande socketen stängs och porten återanvänds
    (HTTPServer sätter SO_REUSEADDR), så den nya processen kan binda direkt."""
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        _log.debug("ignored exception", exc_info=True)
        pass
    script = os.path.abspath(sys.argv[0])
    os.execv(sys.executable, [sys.executable, script] + sys.argv[1:])
