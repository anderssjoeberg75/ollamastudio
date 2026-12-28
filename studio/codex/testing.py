"""Automatisk testverifiering för projekt i Ollama Studio.

Kör projektets testsvit (pytest, npm test, cargo test, go test) efter att
säkerhetsfynd eller refaktoriseringar har åtgärdats, för att verifiera att
koden fungerar och att inga regressioner introducerats.
"""
import os
import subprocess

from .proc import run_killable
from ..config import code_workspace_root
from .commands import code_run_enabled, safe_env
from .sandbox import run_in_sandbox, sandbox_enabled
from studio.logging_util import get_logger as _get_logger
_log = _get_logger(__name__)


def find_test_runner(root=None):
    """Identifierar lämplig test-runner och kommando för projektet."""
    workspace = root or code_workspace_root()
    if not workspace or not os.path.isdir(workspace):
        return None, "Ingen giltig arbetsyta"

    has_pytest_files = False
    tests_dir = os.path.join(workspace, "tests")
    if os.path.isdir(tests_dir):
        for root_dir, _, files in os.walk(tests_dir):
            if any(f.startswith("test_") or f.endswith("_test.py") for f in files):
                has_pytest_files = True
                break

    if has_pytest_files or os.path.exists(os.path.join(workspace, "pytest.ini")) or os.path.exists(os.path.join(workspace, "pyproject.toml")):
        return ["python3", "-m", "pytest", "-q"], "python_pytest"

    # 2. Node / NPM-projekt
    package_json = os.path.join(workspace, "package.json")
    if os.path.exists(package_json):
        return ["npm", "test", "--", "--passWithNoTests"], "node_npm"

    # 3. Go-projekt
    if os.path.exists(os.path.join(workspace, "go.mod")):
        return ["go", "test", "./..."], "go"

    # 4. Rust-projekt
    if os.path.exists(os.path.join(workspace, "Cargo.toml")):
        return ["cargo", "test"], "rust"

    return None, "Inget känt testramverk detekterat i projektet"


def run_project_tests(root=None, timeout=120):
    """Kör projektets tester och returnerar (passed, summary, details).

    Returnerar:
    - passed (bool | None): True om testerna gick igenom, None om de inte kördes
    - summary (str): Kortfattat resultat (t.ex. "312 passerade, 0 fel")
    - details (str): De sista raderna ur testkörningsloggen
    """
    workspace = root or code_workspace_root()
    if not workspace:
        return None, "Ingen aktiv arbetsyta för testverifiering", ""
    if not code_run_enabled():
        return None, "Kommandokörning är avstängd", ""

    cmd, runner_type = find_test_runner(workspace)
    if not cmd:
        return None, "Inga automatiserade tester konfigurerade", runner_type

    env = safe_env()
    env["PYTHONPATH"] = f".:{env.get('PYTHONPATH', '')}"

    # Do not resolve executables from the untrusted workspace, including an
    # activated repository-local virtual environment.
    root_path = os.path.normcase(os.path.realpath(workspace))
    def outside_workspace(part):
        if not os.path.isabs(part):
            return False
        path = os.path.normcase(os.path.realpath(part))
        try:
            return os.path.commonpath([root_path, path]) != root_path
        except ValueError:  # Different drives on Windows.
            return True

    env["PATH"] = os.pathsep.join(
        part for part in env.get("PATH", os.defpath).split(os.pathsep)
        if outside_workspace(part)
    )

    if sandbox_enabled():
        passed, output = run_in_sandbox(cmd, cwd=workspace, timeout=timeout,
                                        env=env, allowed_root=workspace)
        lines = [line.strip() for line in output.strip().splitlines() if line.strip()]
        return passed, lines[-1] if lines else "", "\n".join(lines[-20:])

    if not env["PATH"]:
        return False, "Ingen betrodd sökväg för testkommandon", ""

    try:
        # Egen processgrupp + begränsad utdatabuffert (Issue #199, #222).
        from .commands import CODE_RUN_OUTPUT_CAP
        p = run_killable(cmd, cwd=workspace, timeout=timeout, env=env,
                         output_cap=CODE_RUN_OUTPUT_CAP * 4)
    except subprocess.TimeoutExpired:
        return False, f"Testkörning avbröts (timeout efter {timeout}s)", ""
    except Exception as e:
        return False, f"Kunde inte köra tester: {e}", ""

    raw_out = (p.stdout or "") + ("\n" + (p.stderr or "") if p.stderr else "")
    lines = [line.strip() for line in raw_out.strip().splitlines() if line.strip()]

    # Extrahera sammanfattning från pytest / npm
    summary = ""
    for line in reversed(lines):
        if any(keyword in line.lower() for keyword in ("passed", "failed", "error", "ok", "test result:")):
            summary = line
            break
    if not summary and lines:
        summary = lines[-1]

    passed = (p.returncode == 0)
    details = "\n".join(lines[-20:]) if len(lines) > 20 else "\n".join(lines)
    return passed, summary or (f"Exit code {p.returncode}"), details
