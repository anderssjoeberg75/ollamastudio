"""Kommandokörning: av som standard, allowlist styr, aldrig via en shell.

Skyddet som alltid gäller – även i läget 'fria händer': ingen shell, ingen
kedjning, kör i arbetsytan, timeout och utskriftstak."""
import os
import re
import shlex
import subprocess

from ..config import code_enabled, code_workspace_root, setting_bool, setting_str


# --------------------------------------------------------------------------
# Kodassistent – kommandokörning (fas 4). Av som standard; allowlist styr.
# Ingen shell, ingen kedjning, jailad till arbetsytan, timeout + utskriftstak.
# --------------------------------------------------------------------------
CODE_RUN_OUTPUT_CAP = 20000
# Blockera shell-operatorer (kedjning/pipe/omdirigering). Parenteser/klammer tillåts –
# vi kör aldrig via shell (shlex.split + subprocess-lista), så de är ofarliga i argument
# (t.ex. python -c "print(1)").
_SHELL_META = re.compile(r"[;&|<>`\n\r]")

# Issue #27: Delad säker miljö som rensar alla tokens och hemligheter
_SECRET_ENV_RE = re.compile(r"(TOKEN|SECRET|PASSWORD|API_KEY|ACCESS_KEY|PRIVATE|CREDENTIAL|_KEY$)", re.I)


def safe_env(extra=None):
    """Rensar bort alla hemligheter ur processmiljön före kommandokörning (Issue #27)."""
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV_RE.search(k)}
    if extra:
        env.update(extra)
    return env


# Issue #123: allowlistade kommandon körs utan godkännande, så extra argument
# vitlistas per verktyg i stället för att svartlistas. Flaggor som inte står här
# (t.ex. pytest --basetemp, make -f, go --exec, --output-file) kräver godkännande.
# Positionella argument måste ligga inom arbetsytan och får inte vara VAR=värde.
_FLAG = "flag"        # fristående flagga
_VALUE = "value"      # tar ett värde (nästa argument eller --flagga=värde)
_PATH = "path"        # tar en sökväg som måste ligga inom arbetsytan
ALLOWED_FLAGS = {
    "pytest": {"-q": _FLAG, "-v": _FLAG, "-vv": _FLAG, "-x": _FLAG, "-s": _FLAG, "-l": _FLAG,
               "--lf": _FLAG, "--ff": _FLAG, "--sw": _FLAG, "--co": _FLAG, "--collect-only": _FLAG,
               "--no-header": _FLAG, "-k": _VALUE, "-m": _VALUE, "--tb": _VALUE,
               "--maxfail": _VALUE, "--durations": _VALUE},
    "unittest": {"-v": _FLAG, "-q": _FLAG, "-f": _FLAG, "-b": _FLAG, "-c": _FLAG,
                 "-k": _VALUE, "-p": _VALUE, "-s": _PATH, "-t": _PATH},
    "ruff": {"--fix": _FLAG, "--diff": _FLAG, "--statistics": _FLAG, "-q": _FLAG,
             "--quiet": _FLAG, "--select": _VALUE, "--ignore": _VALUE},
    "flake8": {"--count": _FLAG, "--statistics": _FLAG, "-q": _FLAG, "--show-source": _FLAG,
               "--select": _VALUE, "--ignore": _VALUE, "--max-line-length": _VALUE},
    "go": {"-v": _FLAG, "-race": _FLAG, "-short": _FLAG, "-cover": _FLAG,
           "-run": _VALUE, "-count": _VALUE, "-timeout": _VALUE},
    "cargo": {"--release": _FLAG, "-q": _FLAG, "--quiet": _FLAG, "--lib": _FLAG, "--doc": _FLAG,
              "-p": _VALUE, "--package": _VALUE, "--test": _VALUE},
}


def _inside_workspace(arg):
    root = code_workspace_root()
    if not root:
        return False
    base = os.path.realpath(root)
    full = os.path.realpath(os.path.join(base, os.path.expanduser(arg) if arg.startswith("~") else arg))
    try:
        return os.path.commonpath([base, full]) == base
    except ValueError:
        return False


def _extra_args_allowed(tool, args):
    """Sant om varje extra argument är en vitlistad flagga eller en sökväg i arbetsytan."""
    flags = ALLOWED_FLAGS.get(tool, {})
    i = 0
    while i < len(args):
        arg = args[i]
        if arg.startswith("-"):
            name, eq, value = arg.partition("=")
            kind = flags.get(name)
            if kind is None:
                return False
            if kind == _FLAG:
                if eq:
                    return False
            else:
                if not eq:
                    i += 1
                    if i >= len(args):
                        return False
                    value = args[i]
                if kind == _PATH and not _inside_workspace(value):
                    return False
        elif "=" in arg or not _inside_workspace(arg):
            return False
        i += 1
    return True


def code_run_enabled():
    return code_enabled() and setting_bool("code_run_enabled")


def code_run_allowlist():
    raw = setting_str("code_run_allowlist")
    items = re.split(r"[\n,;]+", raw)
    return [i.strip() for i in items if i.strip()]


def code_run_timeout():
    try:
        return max(1, min(600, int(setting_str("code_run_timeout") or "120")))
    except ValueError:
        return 120


def _split_cmd(cmd):
    """Dela upp kommandorad i argument, med stöd för både POSIX och Windows-sökvägar."""
    cmd = (cmd or "").strip()
    if not cmd:
        return []
    if os.name == "nt":
        raw_toks = shlex.split(cmd, posix=False)
        toks = []
        for t in raw_toks:
            if len(t) >= 2 and ((t[0] == '"' and t[-1] == '"') or (t[0] == "'" and t[-1] == "'")):
                toks.append(t[1:-1])
            else:
                toks.append(t)
        return toks
    return shlex.split(cmd)


def code_run_allowed(cmd):
    """Är kommandot tillåtet enligt allowlist? Kontrollerar allowlist och deny-flags (Issue #18)."""
    cmd = (cmd or "").strip()
    if not cmd or _SHELL_META.search(cmd):
        return False
    try:
        toks = _split_cmd(cmd)
    except ValueError:
        return False
    if not toks:
        return False

    for allowed in code_run_allowlist():
        try:
            atoks = _split_cmd(allowed)
        except ValueError:
            continue
        wildcard = len(atoks) > 1 and atoks[-1] == "*"
        if wildcard:
            atoks = atoks[:-1]
        if not atoks or toks[:len(atoks)] != atoks:
            continue
        extra_args = toks[len(atoks):]
        # "verktyg *" i listan är ett uttryckligt val att tillåta alla argument.
        if wildcard or not extra_args:
            return True
        tool = atoks[0].lower()
        if tool in ("python", "python3") and len(atoks) >= 3 and atoks[1] == "-m":
            tool = atoks[2].lower()
        if _extra_args_allowed(tool, extra_args):
            return True
    return False


def run_command(cmd, force=False):
    """Kör ett kommando i arbetsytan. Returnerar (ok, text).

    `force` hoppar över allowlisten – används bara när användaren uttryckligen
    godkänt kommandot i rutan, eller kör i läget "fria händer". Det hoppar aldrig
    över `code_run_enabled()`. Skyddet som ALLTID
    gäller: ingen shell, ingen kedjning, kör i arbetsytan, timeout och utskriftstak."""
    root = code_workspace_root()
    if not root:
        return False, "Ingen Codex-arbetsyta är konfigurerad"
    if not code_run_enabled():
        return False, "Command execution is disabled (enable it under ⚙ Settings)"
    if not force and not code_run_allowed(cmd):
        return False, ("The command is not allowed by the allowlist. Allowed prefixes: "
                       + ", ".join(code_run_allowlist()))
    if force and (not (cmd or "").strip() or _SHELL_META.search(cmd or "")):
        # Även ett godkänt kommando får inte kedja/omdirigera – vi kör aldrig via shell.
        return False, "The command contains characters that are not allowed (; & | < > `)"
    try:
        toks = _split_cmd(cmd)
    except ValueError as e:
        return False, "Could not parse the command: %s" % e
    env = safe_env()
    from .sandbox import run_in_sandbox, sandbox_enabled
    if sandbox_enabled():
        return run_in_sandbox(toks, cwd=root, timeout=code_run_timeout(), env=env,
                              output_cap=CODE_RUN_OUTPUT_CAP, allowed_root=root)

    try:
        p = subprocess.run(toks, cwd=root, capture_output=True, text=True,
                           timeout=code_run_timeout(), env=env,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return False, "The command was aborted (timeout after %ds)" % code_run_timeout()
    except FileNotFoundError:
        return False, "Program not found: %s" % toks[0]
    except Exception as e:
        return False, str(e)
    out = (p.stdout or "") + (("\n" + p.stderr) if p.stderr else "")
    out = out.strip()
    if len(out) > CODE_RUN_OUTPUT_CAP:
        out = out[:CODE_RUN_OUTPUT_CAP] + "\n… (truncated)"
    header = "exit %d" % p.returncode
    return (p.returncode == 0), header + ("\n" + out if out else "")
