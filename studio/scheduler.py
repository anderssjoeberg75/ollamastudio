"""Schemaläggare för återkommande granskningar i GitHub/GitLab.

Låter användaren schemalägga automatiska säkerhets- och ponytail-genomgångar
av valda repon. Granskningen körs i bakgrunden via Codex-protokollet,
och varje identifierat fynd sparas som ett Issue i repot (GitHub eller GitLab).
"""
import ast
import datetime
import difflib
import inspect
import io
import json
import keyword
import math
import os
import re
import sqlite3
import textwrap
import threading
import time
import tokenize
import urllib.error
import urllib.parse
import urllib.request
import uuid

from . import backends
from . import config
from .config import agent_parallelism
from .config import (
    _settings_lock, code_max_steps, code_options,
    code_workspace_root, prefs_all, setting_str, settings_set
)
from .logging_util import get_logger

log = get_logger("ollamastudio.scheduler")
from .codex.context import (
    TOOL_RESULT_PREFIX, cap_tool_result, code_char_budget,
    code_result_cap, prune_convo
)
from .codex.gitlab import (
    default_labels_for_title, extract_findings_from_text,
    gitlab_create_issue, gitlab_fetch_repo, meaningful_issue_body
)
from .codex.github import (
    github_create_issue, github_fetch_repo, github_list_issues,
    github_close_issue, github_comment_issue
)
from .codex.permissions import AgentRun, RepeatGuard
from .codex.protocol import (
    agent_system_prompt, agent_tool_exec, parse_tool_call, strip_edits
)
from studio.logging_util import get_logger as _get_logger
_log = _get_logger(__name__)

def _provider_for(project, provider=""):
    """Resolve a repository provider without guessing when credentials are ambiguous."""
    provider = (provider or "").strip().lower()
    if provider and provider not in ("github", "gitlab"):
        raise ValueError("Invalid repository provider")
    project = (project or "").strip()
    host = ""
    if "://" in project:
        host = (urllib.parse.urlsplit(project).hostname or "").lower()
    elif project.startswith("git@") and ":" in project:
        host = project[4:].split(":", 1)[0].lower()
    gitlab_host = (urllib.parse.urlsplit(setting_str("gitlab_url") or "").hostname or "").lower()
    host_provider = "github" if host == "github.com" else "gitlab" if host and host == gitlab_host else ""
    if host and (not host_provider or (provider and provider != host_provider)):
        raise ValueError("Repository provider does not match the configured host")
    if provider or host_provider:
        return provider or host_provider
    github, gitlab = bool(setting_str("github_token")), bool(setting_str("gitlab_token"))
    if github != gitlab:
        return "github" if github else "gitlab"
    raise ValueError("Repository provider is ambiguous; select GitHub or GitLab")


# Etikett på issues som Studio själv skapar. Auto-fix rör bara sådana (Issue #127).
STUDIO_ISSUE_LABEL = "ollama-studio"


def _with_studio_label(labels):
    if isinstance(labels, str):
        items = [l.strip() for l in labels.split(",") if l.strip()]
    else:
        items = [str(l).strip() for l in (labels or []) if str(l).strip()]
    if STUDIO_ISSUE_LABEL not in items:
        items.append(STUDIO_ISSUE_LABEL)
    return items


def _create_repo_issue(title, description="", labels=None, project_slug=None, provider=""):
    from .codex.issue_text import safe_issue_markdown
    labels = _with_studio_label(labels)
    description = safe_issue_markdown(description)
    if _provider_for(project_slug, provider) == "github":
        return github_create_issue(title, description=description, labels=labels, project_slug=project_slug)
    return gitlab_create_issue(title, description=description, labels=labels, project_slug=project_slug)


def _close_repo_issue(issue_iid, project_slug=None, provider=""):
    if _provider_for(project_slug, provider) == "github":
        return github_close_issue(issue_iid, project_slug=project_slug)
    from .codex.gitlab import gitlab_close_issue
    return gitlab_close_issue(issue_iid, project_slug=project_slug)


def _comment_repo_issue(issue_iid, note, project_slug=None, provider=""):
    if _provider_for(project_slug, provider) == "github":
        return github_comment_issue(issue_iid, note, project_slug=project_slug)
    from .codex.gitlab import gitlab_comment_issue
    return gitlab_comment_issue(issue_iid, note, project_slug=project_slug)


def _token_login(provider):
    """Användarnamnet som hör till den konfigurerade tokenen, eller ""."""
    if provider == "github":
        from .codex import github as _gh
        token, url = setting_str("github_token"), _gh.GITHUB_API + "/user"
        headers = {"Authorization": "Bearer " + (token or ""), "Accept": "application/vnd.github+json",
                   "User-Agent": "OllamaStudio"}
        field = "login"
    else:
        from .codex.gitlab import gitlab_api_url
        token, url = setting_str("gitlab_token"), gitlab_api_url() + "/user"
        headers = {"PRIVATE-TOKEN": token or "", "User-Agent": "OllamaStudio"}
        field = "username"
    if not token:
        return ""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace") or "{}")
        return str(data.get(field) or "") if isinstance(data, dict) else ""
    except Exception as e:
        log.debug("could not resolve token user: %s", e)
        return ""


def _issue_author(issue):
    author = issue.get("author") or issue.get("user") or ""
    if isinstance(author, dict):
        author = author.get("username") or author.get("login") or ""
    return str(author or "")


def _open_fix_request(provider, title, body, base_branch, head_branch):
    """Öppna en PR (GitHub) eller MR (GitLab) för en auto-fix-gren."""
    if provider == "github":
        from .codex.github import github_create_pr
        return github_create_pr(title, body, base=base_branch, head=head_branch)
    from .codex.gitlab import gitlab_create_mr
    return gitlab_create_mr(title, body, target_branch=base_branch, source_branch=head_branch)


def _list_repo_issues(project_slug=None, state="opened", provider="", max_items=200, raise_on_error=False):
    if _provider_for(project_slug, provider) == "github":
        gh_state = "open" if state in ("opened", "open") else "all"
        return github_list_issues(project_slug=project_slug, state=gh_state,
                                  max_items=max_items, raise_on_error=raise_on_error)
    from .codex.gitlab import gitlab_list_issues
    gl_state = "opened" if state in ("opened", "open") else state
    return gitlab_list_issues(project_slug=project_slug, state=gl_state,
                              max_items=max_items, raise_on_error=raise_on_error)

_running_jobs = set()
_running_lock = threading.Lock()
_repo_locks = {}
_repo_locks_guard = threading.Lock()
_scheduler_started = False
_scheduler_lock = threading.Lock()


def _repo_lock(provider, slug):
    """Lås per (provider, slug) så två scheman aldrig granskar samma klon samtidigt (Issue #228)."""
    key = ((provider or "").lower(), (slug or "").lower())
    with _repo_locks_guard:
        lock = _repo_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _repo_locks[key] = lock
        return lock


def compute_next_run(interval_hours, run_time="", from_time=None, anchor=None):
    """Beräknar unix-timestamp för nästa schemalagda körning.

    Med `anchor` behålls intervallet från föregående schemalagda tid.
    Missade intervall hoppas över och en framtida tid behålls vid manuell körning.

    Om `run_time` anges (t.ex. '02:00' eller '23:30'):
    - Beräknas nästa körning till det klockslaget.
    - Om klockslaget redan passerat idag schemaläggs det till nästa intervallpunkt.
    - Om intervallet är mindre än 24h (t.ex. 6h eller 12h) stegras från klockslaget till nästa punkt efter nu.
    """
    base_ts = from_time if from_time is not None else time.time()
    now = datetime.datetime.fromtimestamp(base_ts)
    run_time = (run_time or "").strip()
    interval = max(1, int(interval_hours or 24))
    if anchor is not None and anchor > 0:
        if anchor > base_ts:
            return anchor
        # Stega i lokal väggklocktid så att 02:00 förblir 02:00 över sommar-/vintertid
        # (Issue #204). Hoppa först nästan hela vägen för att slippa en lång loop.
        step = datetime.timedelta(hours=interval)
        skip = max(0, int((base_ts - anchor) // (interval * 3600)) - 1)
        cand = datetime.datetime.fromtimestamp(anchor) + skip * step
        while cand.timestamp() <= base_ts:
            cand += step
        if run_time and interval % 24 == 0:
            try:
                h, m = (run_time.split(":") + ["0"])[:2]
                cand = cand.replace(hour=int(h), minute=int(m), second=0, microsecond=0)
            except ValueError:
                pass
            while cand.timestamp() <= base_ts:
                cand += step
        return cand.timestamp()
    if run_time:
        try:
            parts = run_time.split(":")
            hour = int(parts[0])
            minute = int(parts[1]) if len(parts) > 1 else 0
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                target_today = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if target_today > now:
                    return target_today.timestamp()
                # Klockslaget har redan passerat idag (Issue #40)
                cand = target_today
                step_delta = datetime.timedelta(hours=interval)
                while cand <= now:
                    cand += step_delta
                return cand.timestamp()
        except Exception:
            _log.debug("ignored exception", exc_info=True)
            pass
    return (now + datetime.timedelta(hours=interval)).timestamp()



def scheduler_db_init():
    """Initierar tabellen för schemalagda jobb om den saknas samt migrerar kolumner."""
    with _settings_lock:
        conn = sqlite3.connect(config.DB_PATH)
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schedules ("
                "id TEXT PRIMARY KEY, "
                "project TEXT NOT NULL, "
                "branch TEXT DEFAULT '', "
                "run_security INTEGER DEFAULT 1, "
                "run_ponytail INTEGER DEFAULT 1, "
                "interval_hours INTEGER DEFAULT 24, "
                "next_run REAL DEFAULT 0, "
                "last_run REAL DEFAULT 0, "
                "last_status TEXT DEFAULT '', "
                "enabled INTEGER DEFAULT 1, "
                "prod_server TEXT DEFAULT '', "
                "prod_token TEXT DEFAULT '', "
                "run_time TEXT DEFAULT '', "
                "run_test INTEGER DEFAULT 1, "
                "sec_mode TEXT DEFAULT 'safe', "
                "run_resolve INTEGER DEFAULT 0)"
            )
            # Migrera om schedules-tabellen redan fanns utan prod_server/prod_token/run_time/run_test/sec_mode/run_resolve
            cur = conn.execute("PRAGMA table_info(schedules)")
            existing_cols = {row[1] for row in cur.fetchall()}
            if "prod_server" not in existing_cols:
                conn.execute("ALTER TABLE schedules ADD COLUMN prod_server TEXT DEFAULT ''")
            if "prod_token" not in existing_cols:
                conn.execute("ALTER TABLE schedules ADD COLUMN prod_token TEXT DEFAULT ''")
            if "run_time" not in existing_cols:
                conn.execute("ALTER TABLE schedules ADD COLUMN run_time TEXT DEFAULT ''")
            if "run_test" not in existing_cols:
                if "run_pentest" in existing_cols:
                    # Äldre databaser hade kolumnen run_pentest. Byt namn på den så att
                    # befintliga schemans på/av-val för säkerhetstest bevaras (SQLite ≥ 3.25).
                    conn.execute("ALTER TABLE schedules RENAME COLUMN run_pentest TO run_test")
                else:
                    conn.execute("ALTER TABLE schedules ADD COLUMN run_test INTEGER DEFAULT 1")
            if "sec_mode" not in existing_cols:
                conn.execute("ALTER TABLE schedules ADD COLUMN sec_mode TEXT DEFAULT 'safe'")
            if "run_resolve" not in existing_cols:
                conn.execute("ALTER TABLE schedules ADD COLUMN run_resolve INTEGER DEFAULT 0")
            if "provider" not in existing_cols:
                conn.execute("ALTER TABLE schedules ADD COLUMN provider TEXT DEFAULT ''")
            # Flera repon per schema och schemalagd sårbarhetsskanning.
            for col, decl in (("scope", "TEXT DEFAULT 'single'"), ("targets", "TEXT DEFAULT ''"),
                              ("run_harness", "INTEGER DEFAULT 0"),
                              ("harness_profile", "TEXT DEFAULT 'standard'"),
                              ("harness_issues", "INTEGER DEFAULT 0")):
                if col not in existing_cols:
                    conn.execute("ALTER TABLE schedules ADD COLUMN %s %s" % (col, decl))
            conn.commit()
        finally:
            conn.close()
    config.secure_db_permissions(config.DB_PATH)


SCHEDULE_SCOPES = ("single", "selected", "all")
HARNESS_PROFILES = ("quick", "standard", "deep")
_SLUG_OK = __import__("re").compile(r"^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)+$")


def _multi_fields(row):
    try:
        targets = json.loads(row[18] or "[]")
    except (ValueError, TypeError):
        targets = []
    return {
        "scope": (row[17] or "single") if (row[17] or "single") in SCHEDULE_SCOPES else "single",
        "targets": [t for t in targets if isinstance(t, str)],
        "run_harness": bool(row[19]),
        "harness_profile": row[20] if row[20] in HARNESS_PROFILES else "standard",
        "harness_issues": bool(row[21]),
    }


def _clean_targets(raw):
    out = []
    for t in raw if isinstance(raw, list) else []:
        t = t.strip().strip("/") if isinstance(t, str) else ""
        if t and _SLUG_OK.match(t) and t not in out:
            out.append(t)
    return out


def schedule_targets(job):
    """De repon ett schema ska granska, som [(slug, leverantör)].

    "all" läses om vid varje körning – nya repon (även privata) kommer med automatiskt."""
    scope = job.get("scope") or "single"
    provider = (job.get("provider") or "").strip().lower()
    if scope == "selected":
        return [(t, _provider_for(t, provider)) for t in job.get("targets") or []]
    if scope == "all":
        out = []
        if provider in ("", "github") and config.setting_str("github_token"):
            from .codex.github import github_list_repos
            items, err = github_list_repos(limit=1000, force=True)
            if err:
                log.warning("schedule %s: could not list GitHub repos: %s", job.get("id"), err)
            out += [(r["slug"], "github") for r in items or [] if r.get("slug")]
        if provider in ("", "gitlab") and config.setting_str("gitlab_token"):
            from .codex.gitlab import gitlab_list_repos
            items, err = gitlab_list_repos(limit=1000, force=True)
            if err:
                log.warning("schedule %s: could not list GitLab repos: %s", job.get("id"), err)
            out += [(r["slug"], "gitlab") for r in items or [] if r.get("slug")]
        return out
    return [(job["project"], _provider_for(job["project"], provider))] if job.get("project") else []


def _run_harness_scan(slug, provider, profile, create_issues, status_cb=None, branch=""):
    """Kör Vulnerability Harness mot ett repo och vänta tills den är klar.
    Returnerar (ok, antal bekräftade fynd)."""
    from .harness.engine import start_vulnerability_harness
    kw = dict(project=slug, provider=provider, profile=profile, create_issues=create_issues,
              send_email=False, return_runner=True)
    if branch:
        kw["branch"] = branch
    run_id, runner = start_vulnerability_harness(**kw)
    if status_cb:
        status_cb("Sårbarhetsskanning av %s (%s)…" % (slug, run_id))
    runner.join(timeout=6 * 3600)
    return getattr(runner, "status", "") == "completed", len(getattr(runner, "confirmed", None) or [])


def schedule_list():
    """Hämtar alla schemalagda jobb från databasen."""
    scheduler_db_init()
    jobs = []
    with _settings_lock:
        conn = sqlite3.connect(config.DB_PATH)
        try:
            cur = conn.execute(
                "SELECT id, project, branch, run_security, run_ponytail, "
                "interval_hours, next_run, last_run, last_status, enabled, prod_server, prod_token, run_time, run_test, sec_mode, run_resolve, provider, "
                "scope, targets, run_harness, harness_profile, harness_issues "
                "FROM schedules ORDER BY project ASC"
            )
            for row in cur.fetchall():
                jid = row[0]
                with _running_lock:
                    is_running = jid in _running_jobs
                jobs.append({
                    "id": jid,
                    "project": row[1],
                    "branch": row[2] or "",
                    "run_security": bool(row[3]),
                    "run_ponytail": bool(row[4]),
                    "interval_hours": row[5] or 24,
                    "next_run": row[6] or 0.0,
                    "last_run": row[7] or 0.0,
                    "last_status": row[8] or "",
                    "enabled": bool(row[9]),
                    "prod_server": row[10] or "",
                    "has_prod_token": bool(row[11]),
                    "run_time": row[12] or "",
                    "run_test": bool(row[13]) if (len(row) > 13 and row[13] is not None) else True,
                    "sec_mode": (row[14] if len(row) > 14 and row[14] else "safe") or "safe",
                    "run_resolve": bool(row[15]) if (len(row) > 15 and row[15] is not None) else False,
                    "provider": row[16] or "",
                    "running": is_running,
                    **_multi_fields(row),
                })
        finally:
            conn.close()
    return jobs


def schedule_get(job_id):
    """Hämtar ett specifikt jobb via ID."""
    scheduler_db_init()
    with _settings_lock:
        conn = sqlite3.connect(config.DB_PATH)
        try:
            cur = conn.execute(
                "SELECT id, project, branch, run_security, run_ponytail, "
                "interval_hours, next_run, last_run, last_status, enabled, prod_server, prod_token, run_time, run_test, sec_mode, run_resolve, provider, "
                "scope, targets, run_harness, harness_profile, harness_issues "
                "FROM schedules WHERE id = ?", (job_id,)
            )
            row = cur.fetchone()
            if not row:
                return None
            with _running_lock:
                is_running = row[0] in _running_jobs
            return {
                "id": row[0],
                "project": row[1],
                "branch": row[2] or "",
                "run_security": bool(row[3]),
                "run_ponytail": bool(row[4]),
                "interval_hours": row[5] or 24,
                "next_run": row[6] or 0.0,
                "last_run": row[7] or 0.0,
                "last_status": row[8] or "",
                "enabled": bool(row[9]),
                "prod_server": row[10] or "",
                "has_prod_token": bool(row[11]),
                "run_time": row[12] or "",
                "run_test": bool(row[13]) if (len(row) > 13 and row[13] is not None) else True,
                "sec_mode": (row[14] if len(row) > 14 and row[14] else "safe") or "safe",
                "run_resolve": bool(row[15]) if (len(row) > 15 and row[15] is not None) else False,
                "provider": row[16] or "",
                "running": is_running,
                **_multi_fields(row),
            }
        finally:
            conn.close()


def _finite_ts(v):
    """Validera att en tidsstämpel är ett ändligt flyttal (Issue #246)."""
    import math
    try:
        f = float(v)
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid next_run") from exc
    if not math.isfinite(f):
        raise ValueError("Invalid next_run")
    return f


def _req_str_field(data, key):
    v = data.get(key)
    if v is None:
        return ""
    if not isinstance(v, str):
        raise ValueError("Invalid %s (expected string)" % key)
    return v.strip()


def schedule_save(job_data):
    """Skapar eller uppdaterar ett schemalagt jobb och synkar produktionsserver samt säkerhetsläge."""
    import math
    scheduler_db_init()
    if not isinstance(job_data, dict):
        raise ValueError("Invalid schedule payload")
    job_id = _req_str_field(job_data, "id") or uuid.uuid4().hex[:10]
    project = _req_str_field(job_data, "project")
    provider = _req_str_field(job_data, "provider").lower()
    if provider and provider not in ("github", "gitlab"):
        raise ValueError("Invalid repository provider")
    branch = _req_str_field(job_data, "branch")
    run_security = 1 if job_data.get("run_security", True) else 0
    run_ponytail = 1 if job_data.get("run_ponytail", True) else 0
    # Läs nya nyckeln run_test, men acceptera äldre run_pentest från gamla API-anrop.
    run_test = 1 if job_data.get("run_test", job_data.get("run_pentest", True)) else 0
    run_resolve = 1 if job_data.get("run_resolve", False) else 0
    raw_interval = job_data.get("interval_hours")
    if raw_interval in (None, ""):
        interval_hours = 24
    else:
        try:
            iv_f = float(raw_interval)
            if not math.isfinite(iv_f):
                raise ValueError("Invalid interval_hours")
            interval_hours = max(1, min(8760, int(iv_f)))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Invalid interval_hours") from exc
    enabled = 1 if job_data.get("enabled", True) else 0
    run_time = _req_str_field(job_data, "run_time")
    sec_mode = _req_str_field(job_data, "sec_mode").lower()

    # Omfång: ett repo, valda repon eller alla repon i kontot – plus schemalagd sårbarhetsskanning.
    prev = schedule_get(job_id) or {}
    scope = str(job_data.get("scope") or prev.get("scope") or "single").strip().lower()
    if scope not in SCHEDULE_SCOPES:
        raise ValueError("Invalid schedule scope")
    targets = _clean_targets(job_data["targets"]) if "targets" in job_data else list(prev.get("targets") or [])
    run_harness = 1 if job_data.get("run_harness", prev.get("run_harness", False)) else 0
    harness_profile = str(job_data.get("harness_profile") or prev.get("harness_profile") or "standard")
    harness_profile = harness_profile if harness_profile in HARNESS_PROFILES else "standard"
    harness_issues = 1 if job_data.get("harness_issues", prev.get("harness_issues", False)) else 0
    if scope == "selected":
        if not targets:
            raise ValueError("Select at least one repository")
        project = "%d repos: %s" % (len(targets), ", ".join(targets[:3]) + (" …" if len(targets) > 3 else ""))
    elif scope == "all":
        project = "All repositories" + (" (%s)" % provider.capitalize() if provider else "")
    else:
        targets = []
        project = project or prev.get("project", "")
        if not project:
            raise ValueError("Select a repository")
    multi = scope != "single"

    prod_server = "" if multi else _req_str_field(job_data, "prod_server")
    prod_token_input = None if multi else job_data.get("prod_token")
    # Tomt tokenfält i formuläret betyder "oförändrad", aldrig "rensa" (Issue #153).
    if not isinstance(prod_token_input, str) or not prod_token_input.strip():
        prod_token_input = None
    pt_mode_stored = bool(config.project_target_get(project).get("sec_mode")) if (project and not multi) else False

    # Om ingen prod_server eller sec_mode angavs i jobbet, kolla om det finns sparat för projektet i project_targets
    if not multi and (not prod_server or not sec_mode):
        pt = config.project_target_get(project)
        if not prod_server and pt.get("prod_server"):
            prod_server = pt["prod_server"]
            if prod_token_input is None:
                prod_token_input = pt.get("prod_token", "")
        if not sec_mode and pt.get("sec_mode"):
            sec_mode = pt["sec_mode"]

    now = time.time()
    existing = schedule_get(job_id)
    if existing:
        if "provider" not in job_data:
            provider = existing.get("provider", "")
        if not project:
            project = existing.get("project", "")
        if "branch" not in job_data:
            branch = existing.get("branch", "")
        if "run_security" not in job_data:
            run_security = 1 if existing.get("run_security") else 0
        if "run_ponytail" not in job_data:
            run_ponytail = 1 if existing.get("run_ponytail") else 0
        if "run_test" not in job_data and "run_pentest" not in job_data:
            run_test = 1 if existing.get("run_test", True) else 0
        if "run_resolve" not in job_data:
            run_resolve = 1 if existing.get("run_resolve") else 0
        if "interval_hours" not in job_data:
            interval_hours = existing.get("interval_hours", 24)
        if "enabled" not in job_data:
            enabled = 1 if existing.get("enabled") else 0
        if "run_time" not in job_data:
            run_time = existing.get("run_time", "")
        if not prod_server and "prod_server" not in job_data:
            prod_server = existing.get("prod_server", "")
        if not sec_mode and "sec_mode" not in job_data:
            sec_mode = existing.get("sec_mode", "safe")

        time_changed = (
            ("run_time" in job_data and run_time != (existing.get("run_time") or "")) or
            ("interval_hours" in job_data and interval_hours != existing.get("interval_hours"))
        )
        if "next_run" in job_data and job_data["next_run"]:
            next_run = _finite_ts(job_data["next_run"])
        elif time_changed or not existing.get("next_run"):
            next_run = compute_next_run(interval_hours, run_time, from_time=now)
        else:
            next_run = float(existing.get("next_run") or compute_next_run(interval_hours, run_time, from_time=now))
        last_run = float(existing.get("last_run") or 0.0)
        last_status = job_data.get("last_status") if "last_status" in job_data else existing.get("last_status", "")
        if prod_token_input is None:
            with _settings_lock:
                c = sqlite3.connect(config.DB_PATH)
                try:
                    r = c.execute("SELECT prod_token FROM schedules WHERE id = ?", (job_id,)).fetchone()
                    prod_token = r[0] if r else ""
                finally:
                    c.close()
        else:
            prod_token = prod_token_input.strip()
    else:
        if "next_run" in job_data and job_data["next_run"]:
            next_run = _finite_ts(job_data["next_run"])
        else:
            next_run = compute_next_run(interval_hours, run_time, from_time=now)
        last_run = 0.0
        last_status = ""
        prod_token = (prod_token_input or "").strip()

    if sec_mode not in ("safe", "full", "passive"):
        sec_mode = "safe"

    # Spara även till centrala project_targets
    # Ett schema får aldrig radera projektets token eller sänka dess sparade läge (Issue #153).
    if (prod_server or prod_token) and not multi:
        config.project_target_set(project, prod_server, prod_token or None,
                                  sec_mode=None if pt_mode_stored else sec_mode)

    with _settings_lock:
        conn = sqlite3.connect(config.DB_PATH)
        try:
            conn.execute(
                "INSERT INTO schedules(id, project, branch, run_security, run_ponytail, "
                "interval_hours, next_run, last_run, last_status, enabled, prod_server, prod_token, run_time, run_test, sec_mode, run_resolve, provider) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET "
                "project=excluded.project, branch=excluded.branch, "
                "run_security=excluded.run_security, run_ponytail=excluded.run_ponytail, "
                "run_test=excluded.run_test, run_resolve=excluded.run_resolve, "
                "interval_hours=excluded.interval_hours, next_run=excluded.next_run, "
                "enabled=excluded.enabled, last_status=excluded.last_status, "
                "prod_server=excluded.prod_server, prod_token=excluded.prod_token, "
                "run_time=excluded.run_time, sec_mode=excluded.sec_mode, provider=excluded.provider",
                (job_id, project, branch, run_security, run_ponytail,
                 interval_hours, next_run, last_run, last_status, enabled, prod_server, prod_token, run_time, run_test, sec_mode, run_resolve, provider)
            )
            conn.execute("UPDATE schedules SET scope=?, targets=?, run_harness=?, harness_profile=?, "
                         "harness_issues=? WHERE id=?",
                         (scope, json.dumps(targets), run_harness, harness_profile, harness_issues, job_id))
            conn.commit()
        finally:
            conn.close()

    return schedule_get(job_id)


def schedule_delete(job_id):
    """Tar bort ett jobb från schemat."""
    scheduler_db_init()
    with _settings_lock:
        conn = sqlite3.connect(config.DB_PATH)
        try:
            conn.execute("DELETE FROM schedules WHERE id = ?", (job_id,))
            conn.commit()
        finally:
            conn.close()
    return True


def _update_job_status(job_id, status=None, last_run=None, next_run=None):
    """Uppdaterar status och tider för ett jobb."""
    with _settings_lock:
        conn = sqlite3.connect(config.DB_PATH)
        try:
            updates = []
            params = []
            if status is not None:
                updates.append("last_status = ?")
                params.append(status)
            if last_run is not None:
                updates.append("last_run = ?")
                params.append(last_run)
            if next_run is not None:
                updates.append("next_run = ?")
                params.append(next_run)
            if updates:
                params.append(job_id)
                conn.execute("UPDATE schedules SET " + ", ".join(updates) + " WHERE id = ?", params)
                conn.commit()
        finally:
            conn.close()


def _get_active_code_model(base_url=None):
    """Hämtar vald Codex-modell eller den mest optimala modellen för kodgranskning."""
    try:
        m = (prefs_all().get("code_model") or "").strip()
        if m and m.lower() != "auto":
            return m
    except Exception:
        _log.debug("ignored exception", exc_info=True)
        pass
    base = base_url or backends.select_optimal_backend()
    from .llama_bridge import detect_backend_type, llama_server_models
    try:
        if detect_backend_type(base) == "llama_server":
            models = llama_server_models(base)
        else:
            req = urllib.request.Request(base.rstrip("/") + "/api/tags")
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace") or "{}")
                models = data.get("models") or []
        if models:
            from .models import select_optimal_model
            optimal = select_optimal_model(models, task="code")
            if optimal:
                return optimal
            return models[0].get("name") or models[0].get("model") or ""
    except Exception:
        _log.debug("ignored exception", exc_info=True)
        pass
    return ""


def _get_local_ollama_model(base_url=None, task="general"):
    """Hämtar en lokal Llama/Ollama-modell."""
    base = base_url or backends.select_optimal_backend(task=task)
    from .llama_bridge import detect_backend_type, llama_server_models
    try:
        targets = [base]
        for b in targets:
            if detect_backend_type(b) == "llama_server":
                models = llama_server_models(b)
            else:
                req = urllib.request.Request(b.rstrip("/") + "/api/tags")
                with urllib.request.urlopen(req, timeout=2) as resp:
                    data = json.loads(resp.read().decode("utf-8", "replace") or "{}")
                    models = data.get("models") or []
            if models:
                from .models import select_optimal_model
                optimal_sec = select_optimal_model(models, task="security")
                if optimal_sec:
                    return optimal_sec
                optimal_code = select_optimal_model(models, task="code")
                if optimal_code:
                    return optimal_code
                return models[0].get("name") or models[0].get("model") or ""
    except Exception:
        _log.debug("ignored exception", exc_info=True)
        pass
    return "llama3.2:latest"


def _get_best_model_for_task(task_type, text="", labels="", base_url=None):
    """Väljer den bäst lämpade modellen för en specifik granskningsuppgift.

    - 'security' / 'ponytail' / 'resolve': Väljer den bästa modellen som finns att
      tillgå (Claude Sonnet 5.5 för säkerhet, Gemini Flash för snabba tester/förenklingar,
      eller bästa lokala Ollama-modell).
    """
    # Om användaren explicit sparat en specifik Codex-modell som inte är 'auto'
    try:
        user_m = (prefs_all().get("code_model") or "").strip()
        if user_m and user_m.lower() != "auto":
            return user_m
    except Exception:
        _log.debug("ignored exception", exc_info=True)
        pass

    installed_local = []
    base = base_url or backends.select_optimal_backend()
    from .llama_bridge import detect_backend_type, llama_server_models
    try:
        if detect_backend_type(base) == "llama_server":
            for m in llama_server_models(base):
                nm = m.get("name") or m.get("model") or ""
                if nm:
                    installed_local.append(nm)
        else:
            req = urllib.request.Request(base.rstrip("/") + "/api/tags")
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace") or "{}")
                for m in data.get("models") or []:
                    nm = m.get("name") or m.get("model") or ""
                    if nm:
                        installed_local.append(nm)
    except Exception:
        _log.debug("ignored exception", exc_info=True)
        pass

    from .codex.router import select_best_model_for_task
    route_info = select_best_model_for_task(
        text or task_type,
        labels=labels or task_type,
        installed_models=installed_local
    )
    chosen = route_info.get("model") if isinstance(route_info, dict) else route_info
    return chosen or _get_active_code_model(base_url=base_url)


SECURITY_AUDIT_PROMPT = (
    "Perform a complete security audit of the project according to the rules in .agents/skills/security-audit/SKILL.md.\n\n"
    "METHODOLOGY & REQUIREMENTS:\n"
    "1. Examine the production source code carefully with TOOL search and TOOL read_file.\n"
    "2. Review authentication, sessions, database queries, input sanitization, tokens, API keys and error messages.\n"
    "   - Every finding MUST identify a concrete untrusted input source, data path and dangerous sink in production code.\n"
    "   - NON-FINDINGS (NEVER report these): importing a standard module (`os`, `subprocess`, `socket`, etc.) without an exploitable sink; "
    "test files (`tests/`, `test_*.py`, `*_test.py`, `*.test.js`, `conftest.py`) calling code with mock/test inputs (point to the production file if a real bug exists; only real hardcoded secrets in test files may be reported); "
    "or findings whose vulnerability class (e.g. SSRF) does not match the mechanism described.\n"
    "3. FOR EACH INDIVIDUAL FINDING / VULNERABILITY: immediately invoke the tool TOOL create_issue with:\n"
    "   - title: \"[SEC-X] Descriptive title for this specific problem\"\n"
    "   - description: A complete and detailed remediation report formatted in markdown so anyone can solve the problem:\n"
    "       ### Location & Affected code\n"
    "       Exact file name, function and line number.\n"
    "       ### Problem & Security risk\n"
    "       What the problem is, untrusted source -> data path -> dangerous sink, why it is a risk and the potential consequence.\n"
    "       ### Step-by-step remediation plan & Code examples\n"
    "       Exact instructions and full code examples (before/after) showing exactly how the code should change.\n"
    "       ### Acceptance criteria & Verification\n"
    "       How the developer or tester confirms that the fix works.\n"
    "   - labels: \"security,P1\" (or P2/P3)\n"
    "4. IMPORTANT: Create EXACTLY ONE separate issue per finding. NEVER put multiple findings in the same issue.\n"
    "5. Conclude with a short summary of the issues created."
)

TEST_AUDIT_PROMPT = (
    "Perform a disciplined, authorized security test against the project's target environment and APIs "
    "according to .agents/skills/openclaw-redteam/SKILL.md, .agents/rules/redteam.md and relevant SecOpsAgentKit skills "
    "(dast-zap, dast-nuclei, dast-ffuf, webapp-sqlmap, webapp-nikto, recon-nmap).\n\n"
    "METHODOLOGY & SAFETY REQUIREMENTS:\n"
    "1. Identify exposed endpoints, API routes, authentication mechanisms and network services via the code and server.\n"
    "2. All testing against the target server must use strictly non-destructive (benign) payloads and stay strictly within scope.\n"
    "3. FOR EACH INDIVIDUAL VULNERABILITY / SECURITY-TEST FINDING: immediately invoke the tool TOOL create_issue with:\n"
    "   - title: \"[SECTEST-X] Descriptive title for the finding\"\n"
    "   - description: A complete report formatted in markdown:\n"
    "       ### Target & Endpoint\n"
    "       URL / endpoint and HTTP method.\n"
    "       ### Vulnerability & Attack vector\n"
    "       Description of the vulnerability, weakness and potential consequence (CWE/OWASP).\n"
    "       ### Evidence & Reproduction steps (PoC)\n"
    "       How the vulnerability was demonstrated in a safe way.\n"
    "       ### Remediation proposal\n"
    "       Concrete remediation plan for how the system is secured.\n"
    "   - labels: \"security,sectest,P1\" (or P2/P3)\n"
    "4. IMPORTANT: Create EXACTLY ONE separate issue per finding. NEVER put multiple findings in the same issue.\n"
    "5. Conclude with a short summary of the security-test steps performed."
)

PONYTAIL_AUDIT_PROMPT = (
    "Read .agents/skills/ponytail-audit/SKILL.md and perform a whole-codebase audit (ponytail audit) to identify over-engineering, unnecessary complexity, duplicated logic and dead code.\n\n"
    "METHODOLOGY & REQUIREMENTS:\n"
    "1. Examine the source code carefully with TOOL tree {} and TOOL search / TOOL read_file.\n"
    "2. Identify places where the standard library can replace custom code, unnecessary abstractions/wrappers, unused code or excessive complexity (tags: delete, stdlib, native, reuse, yagni, shrink).\n"
    "   - Before claiming any variable, import or function is unused, search for ALL occurrences across the file and repository and list them.\n"
    "   - NON-FINDINGS (NEVER report these): `TODO`/`FIXME`/`deprecated` as a substring inside another word (e.g. 'Metodologia' or identifier `todo`), "
    "in prose/checklists/regexes, in test names/docstrings checking deprecated code removal, or in active error handling recognizing provider 'deprecated' responses; "
    "variables/lists that are read or iterated after assignment; proposals where Before and After code are identical; or changes that silently delete side-effecting calls.\n"
    "3. FOR EACH INDIVIDUAL FINDING / SIMPLIFICATION POINT: immediately invoke the tool TOOL create_issue with:\n"
    "   - title: \"[PONYTAIL-X] Descriptive title for the simplification\"\n"
    "   - description: A complete and detailed remediation report formatted in markdown so anyone can implement the simplification:\n"
    "       ### Location & Affected code\n"
    "       Exact file name, function and line number.\n"
    "       ### Problem & Over-engineering / Complexity\n"
    "       Why this is unnecessary, over-engineered, duplicated or dead code, all verified usages found by search, and which simplification tag applies (delete/stdlib/native/reuse/yagni/shrink).\n"
    "       ### Step-by-step simplification plan & Code examples\n"
    "       Exact instructions and full code examples (before/after) showing how the code is removed or replaced with simpler/stdlib code.\n"
    "       ### Acceptance criteria & Verification\n"
    "       How the developer or tester confirms that the tests still pass and the functionality is preserved.\n"
    "   - labels: \"refactor,ponytail,P2\" (or P3)\n"
    "4. IMPORTANT: Create EXACTLY ONE separate issue per finding. NEVER put multiple findings in the same issue.\n"
    "5. Conclude with a summary of how many lines/dependencies can be saved."
)


def _run_single_headless_pass(prompt, model, project_slug, base_url=None, return_full_text=False, provider="",
                              allow_edits=False, issue_sink=None, allow_issues=True, max_steps=None):
    """Kör ett granskningsvarv i bakgrunden och returnerar (antal_issues, felmeddelande).

    Granskningar ändrar aldrig koden; bara auto-fix-passet skickar allow_edits=True (Issue #127)."""
    mode = "auto_edit" if allow_edits else "ask"
    sys_prompt = agent_system_prompt(mode)
    convo = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": prompt}
    ]
    ctx = AgentRun(lambda ev: None, mode, headless=True,
                   policy={"git": False, "run": False, "edit": bool(allow_edits)})
    guard = RepeatGuard()
    cfg_steps = code_max_steps()
    if max_steps is None:
        max_steps = cfg_steps if cfg_steps > 0 else 25
    else:
        max_steps = max(5, min(200, int(max_steps)))
    base = base_url or backends.select_optimal_backend()

    step = 0
    full = ""
    while step < max_steps:
        step += 1
        sent = prune_convo(convo, code_char_budget())
        if model.startswith("antigravity:") or model.startswith("gemini:") or model.startswith("claude:"):
            from .antigravity_bridge import AntigravityStream
            try:
                stream = AntigravityStream(sent, model, headless=True)
                chunks = []
                for line in stream:
                    try:
                        obj = json.loads(line.decode("utf-8"))
                        delta = (obj.get("message") or {}).get("content") or ""
                        if delta:
                            chunks.append(delta)
                    except Exception:
                        _log.debug("ignored exception", exc_info=True)
                        continue
                full = "".join(chunks)
                if any(err_sig in full for err_sig in ("AGY_ERROR:", "Individual quota reached", "RESOURCE_EXHAUSTED", "quota exceeded")):
                    # Modellen har nått kvotgräns. Gör automatisk fallback till nästa tillgängliga modell
                    fallback_model = "antigravity:gemini-4-argon-medium" if "claude" in model else "antigravity:gemini-3.8-flash-medium"
                    try:
                        stream = AntigravityStream(sent, fallback_model, headless=True)
                        fallback_chunks = []
                        for line in stream:
                            try:
                                obj = json.loads(line.decode("utf-8"))
                                delta = (obj.get("message") or {}).get("content") or ""
                                if delta:
                                    fallback_chunks.append(delta)
                            except Exception:
                                _log.debug("ignored exception", exc_info=True)
                                continue
                        fallback_full = "".join(fallback_chunks)
                        if fallback_full and "AGY_ERROR:" not in fallback_full:
                            full = fallback_full
                            model = fallback_model
                    except Exception:
                        _log.debug("ignored exception", exc_info=True)
                        pass
            except Exception as e:
                setattr(ctx, "last_error", "Antigravity-fel (%s): %s" % (model, e))
                break
        elif model.startswith("omniroute:"):
            from .omniroute_bridge import omniroute_complete
            try:
                full = omniroute_complete(sent, model, opts=code_options())
            except Exception as e:
                setattr(ctx, "last_error", "OmniRoute-fel (%s): %s" % (model, e))
                break
        else:
            from .llama_bridge import detect_backend_type
            is_llama = (detect_backend_type(base) == "llama_server")
            if is_llama:
                # llama-server stödjer OpenAI-kompatibla /v1/chat/completions
                payload = {
                    "model": model,
                    "messages": sent,
                    "stream": False,
                }
                opts = code_options() or {}
                if "temperature" in opts:
                    payload["temperature"] = opts["temperature"]
                if "num_predict" in opts:
                    payload["max_tokens"] = opts["num_predict"]
                body = json.dumps(payload).encode("utf-8")
                req = urllib.request.Request(
                    base.rstrip("/") + "/v1/chat/completions",
                    data=body,
                    method="POST",
                    headers={"Content-Type": "application/json"}
                )
            else:
                payload = {
                    "model": model,
                    "messages": sent,
                    "stream": False,
                    "options": code_options()
                }
                body = json.dumps(payload).encode("utf-8")
                req = urllib.request.Request(
                    base.rstrip("/") + "/api/chat",
                    data=body,
                    method="POST",
                    headers={"Content-Type": "application/json"}
                )
            from .harness.engine import urlopen_with_backoff
            try:
                with urlopen_with_backoff(req, timeout=300, max_retries=2) as resp:
                    resp_obj = json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
            except urllib.error.URLError as e:
                setattr(ctx, "last_error", "Nätverks-/timeoutfel mot %s: %s" % (base, e))
                break
            except Exception as e:
                setattr(ctx, "last_error", "Anropsfel mot %s: %s" % (base, e))
                break

            if is_llama:
                choices = resp_obj.get("choices") or []
                full = ((choices[0].get("message") or {}).get("content") or "") if choices else ""
            else:
                full = (resp_obj.get("message") or {}).get("content") or ""
        if not full:
            break

        call = parse_tool_call(full)
        if call and guard.see(call["name"], call["args"]) != "stop":
            if call["name"] == "create_issue":
                if not allow_issues:
                    result = "ERROR: creating issues is not allowed while fixing"
                else:
                    args = dict(call.get("args") or {})
                    title = args.get("title") or args.get("titel") or ""
                    desc = args.get("description") or args.get("desc") or ""
                    labels = args.get("labels") or default_labels_for_title(title, default_prio="")
                    if issue_sink is not None:
                        ok, res = issue_sink.create(title, desc, labels=labels)
                    else:
                        ok, res = _create_repo_issue(title, desc, labels=labels, project_slug=project_slug, provider=provider)
                    if ok:
                        ctx.issues_created = getattr(ctx, "issues_created", 0) + 1
                    result = ("OK: Skapade issue %s" if ok else "FEL: %s") % res
            else:
                result, _meta = agent_tool_exec(call["name"], call["args"], ctx)

            convo.append({"role": "assistant", "content": full})
            convo.append({
                "role": "user",
                "content": "%s (%s):\n%s" % (
                    TOOL_RESULT_PREFIX, call["name"],
                    cap_tool_result(result, code_result_cap())
                )
            })
            continue

        # Applicera eventuella filblock (*** FILE: sökväg ... *** END) som modellen returnerat
        from .codex.protocol import parse_edits
        edits = parse_edits(full) if allow_edits else []
        if edits:
            for ed in edits:
                try:
                    from .codex.workspace import ws_write_file
                    ws_write_file(ed["path"], ed["content"])
                except Exception:
                    _log.debug("ignored exception", exc_info=True)
                    pass

        msg = strip_edits(full)
        if allow_issues and msg and not getattr(ctx, "issues_created", 0):
            findings = extract_findings_from_text(msg)
            for f in findings:
                if issue_sink is not None:
                    ok, res = issue_sink.create(f["title"], f["description"], labels=f.get("labels"))
                else:
                    ok, res = _create_repo_issue(
                        f["title"], f["description"],
                        labels=f.get("labels"), project_slug=project_slug, provider=provider
                    )
                if ok:
                    ctx.issues_created = getattr(ctx, "issues_created", 0) + 1
        break

    if return_full_text:
        return getattr(ctx, "issues_created", 0), getattr(ctx, "last_error", None), full
    return getattr(ctx, "issues_created", 0), getattr(ctx, "last_error", None)


# --------------------------------------------------------------------------
# Granskningslag: flera agenter granskar var sin del av repot parallellt.
# --------------------------------------------------------------------------
def _review_skip(name):
    from .codex.workspace import CODE_SKIP_DIRS
    return name == ".git" or name in CODE_SKIP_DIRS


def _file_weight(filepath):
    """Vikt för en enskild fil: 1 basenhet + 1 per 4 KB så att monolitfiler balanseras
    mot många småfiler utan att ändra småfilers vikt (Issue #209)."""
    try:
        sz = os.path.getsize(filepath)
    except OSError:
        sz = 0
    return 1 + max(0, sz) // 4096


def _source_weight(path, cap=50000):
    """Sammanlagd vikt under en sökväg, utan vendor- och .git-kataloger (Issue #226, #209)."""
    if os.path.isfile(path):
        return _file_weight(path)
    n = 0
    for dirpath, dirnames, filenames in os.walk(path):
        dirnames[:] = [d for d in dirnames if not _review_skip(d)]
        for f in filenames:
            if not _review_skip(f):
                n += _file_weight(os.path.join(dirpath, f))
                if n >= cap:
                    return n
    return n


def _partition_repo(root, n):
    """Dela repot i högst n delar med ungefär lika många filer: [[relativa sökvägar], ...].

    En katalog som dominerar (t.ex. src/) delas en nivå ner om den har flera
    underkataloger, så att agenterna inte alla hamnar i samma del."""
    def entries(rel):
        base = os.path.join(root, rel) if rel else root
        out = []
        for name in sorted(os.listdir(base)):
            if _review_skip(name):
                continue
            r = os.path.join(rel, name).replace(os.sep, "/") if rel else name
            w = _source_weight(os.path.join(root, r))
            if w:
                out.append([r, w])
        return out

    try:
        items = entries("")
    except OSError:
        return []
    for _ in range(2):                       # högst två nivåer ner
        if len(items) >= n:
            break
        items.sort(key=lambda x: -x[1])
        for i, (rel, w) in enumerate(items):
            full = os.path.join(root, rel)
            subdirs = [d for d in os.listdir(full) if os.path.isdir(os.path.join(full, d)) and not _review_skip(d)] \
                if os.path.isdir(full) else []
            if len(subdirs) >= 2:
                items[i:i + 1] = entries(rel)
                break
        else:
            break
    if not items:
        return []
    bins = [[[], 0] for _ in range(max(1, min(n, len(items))))]
    for rel, w in sorted(items, key=lambda x: (-x[1], x[0])):
        target = min(bins, key=lambda b: b[1])
        target[0].append(rel)
        target[1] += w
    return [sorted(b[0]) for b in bins if b[0]]


_KNOWN_EXTENSIONLESS_FILES = frozenset({
    "dockerfile", "makefile", "jenkinsfile", "vagrantfile", "procfile",
    "gemfile", "pipfile", ".env", ".htaccess", "sshd_config", "login.defs",
})
_PROSE_OR_DATA_EXTS = frozenset({
    ".md", ".markdown", ".txt", ".rst", ".json", ".po", ".pot", ".csv", ".lock",
})
_KEYWORD_TITLE_RE = re.compile(r"\b(todos?|fixmes?|xxx|deprecated)\b", re.I)
_FILE_REF_RE = re.compile(
    r"(?<![:/\w])((?:[\w.-]+/)*[\w.-]+\.[A-Za-z][A-Za-z0-9]{0,7})\b"
)
_BEFORE_AFTER_RE = re.compile(
    r"(?:before|före)\s*:?\s*(?:\*\*)?\s*```[^\n]*\n(.*?)```.*?"
    r"(?:after|efter)\s*:?\s*(?:\*\*)?\s*```[^\n]*\n(.*?)```",
    re.I | re.S,
)


def _extract_file_candidates(title, description=""):
    import re
    text = f"{title or ''}\n{description or ''}"
    out = []
    for m in _FILE_REF_RE.finditer(text):
        cand = m.group(1).strip().strip("`'\".,:;()[]")
        low = cand.lower()
        # Filtrera bort vanliga modulattribut/metoduttryck som urllib.request, os.path, cursor.execute
        if "/" not in cand and low.split(".")[-1] not in {
            "py", "js", "ts", "jsx", "tsx", "mjs", "cjs", "vue", "svelte",
            "go", "rs", "java", "kt", "kts", "swift", "c", "h", "cpp", "hpp", "cs",
            "php", "rb", "pl", "sh", "bash", "zsh", "ps1", "bat",
            "html", "htm", "css", "scss", "sql", "yml", "yaml", "toml", "ini", "cfg", "conf",
            "json", "xml", "md", "rst", "txt", "tf", "bicep", "sol", "service", "rules", "po", "csv", "lock",
            "production", "development", "local", "example",
        }:
            continue
        if cand not in out:
            out.append(cand)
    for tok in re.findall(r"(?:[\w.-]+/)*[\w.-]+", text):
        base = tok.rsplit("/", 1)[-1].lower()
        if base in _KNOWN_EXTENSIONLESS_FILES and tok not in out:
            out.append(tok)
    return out


def _is_test_path(path):
    norm = path.replace("\\", "/").strip("/")
    parts = [p.lower() for p in norm.split("/") if p]
    if any(p in ("tests", "test", "__tests__", "spec", "specs") for p in parts[:-1]):
        return True
    base = parts[-1] if parts else ""
    return (
        base == "conftest.py"
        or base.startswith("test_")
        or "_test." in base
        or ".test." in base
        or ".spec." in base
    )


def _resolve_in_workspace(root, rel_cand):
    if not root or not rel_cand:
        return None
    from .codex.safefs import is_safe_regular_file
    root_real = os.path.realpath(root)
    raw_join = os.path.join(root_real, rel_cand.lstrip("/"))
    if is_safe_regular_file(root_real, raw_join):
        return os.path.realpath(raw_join)
    # Om bara basnamnet angavs (t.ex. evaluate.py), sök upp unik match i arbetsytan
    if "/" not in rel_cand and "\\" not in rel_cand:
        matches = []
        for dirpath, dirnames, filenames in os.walk(root_real, followlinks=False):
            dirnames[:] = [d for d in dirnames if not _review_skip(d)]
            if rel_cand in filenames:
                cand_full = os.path.join(dirpath, rel_cand)
                if is_safe_regular_file(root_real, cand_full):
                    matches.append(os.path.realpath(cand_full))
                    if len(matches) > 3:
                        break
        if len(matches) == 1:
            return matches[0]
    return None


def _extract_cited_lines(title, description=""):
    import re
    text = f"{title or ''}\n{description or ''}"
    nums = [int(n) for n in re.findall(r"\b(?:line|lines|rad|rader)\s*:?\s*(\d{1,7})\b", text, re.I)]
    nums += [int(n) for n in re.findall(r"\.[A-Za-z0-9]{1,6}:(\d{1,7})\b", text)]
    return [n for n in nums if n > 0]


def _has_keyword_in_code_comment(filepath, keywords, cited_lines, root=None):
    from .codex.safefs import open_regular_text

    ext = os.path.splitext(filepath)[1].lower()
    if ext in _PROSE_OR_DATA_EXTS:
        return False
    try:
        root_real = os.path.realpath(root) if root else os.path.dirname(os.path.realpath(filepath))
        with open_regular_text(root_real, filepath) as fh:
            src = fh.read(300000)
    except OSError:
        return False

    kw_alts = "|".join(re.escape(k.rstrip("s")) + "s?" if k.lower().startswith(("todo", "fixme")) else re.escape(k)
                       for k in keywords)
    kw_re = re.compile(rf"\b(?:{kw_alts})\b", re.I)

    def _line_ok(lineno):
        return not cited_lines or any(abs(lineno - c) <= 3 for c in cited_lines)

    if ext == ".py":
        try:
            for tok in tokenize.generate_tokens(io.StringIO(src).readline):
                if tok.type == tokenize.COMMENT and _line_ok(tok.start[0]) and kw_re.search(tok.string):
                    return True
        except (tokenize.TokenError, IndentationError):
            pass
        return False

    for idx, line in enumerate(src.splitlines(), 1):
        if not _line_ok(idx):
            continue
        stripped = re.sub(r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')""", '""', line)
        comment = ""
        for marker in ("//", "/*", "#"):
            pos = stripped.find(marker)
            if pos != -1:
                comment = stripped[pos:]
                break
        if comment and kw_re.search(comment):
            return True
    return False


def _python_unused_claim_is_actually_used(filepath, title, description, cited_lines, root=None):
    """Returnerar True om ett 'unused'-påstående i en Python-fil är falskt (namnet läses i Load-läge
    eller existerar inte alls som oanvänd tilldelning i filen) (Issue #332)."""
    from .codex.safefs import is_safe_regular_file, open_regular_text

    try:
        root_real = os.path.realpath(root) if root else os.path.dirname(os.path.realpath(filepath))
        with open_regular_text(root_real, filepath) as fh:
            src = fh.read(300000)
        tree = ast.parse(src)
    except (OSError, SyntaxError):
        return False

    text = f"{title or ''}\n{description or ''}"
    names = []
    for pat in (
        r"`([A-Za-z_]\w*)`",
        r"(?:unused|oanvänd\w*)\s+(?:outer\s+|local\s+)?(?:variable|variabel|function|funktion|helper|import|list|lista|dict|method|metod|parameter|argument)?\s*['\"]?([A-Za-z_]\w*)['\"]?",
        r"\b(?:variable|variabel|function|funktion|helper|list|lista|import)\s+['\"`]?([A-Za-z_]\w*)['\"`]?\s+(?:is|är|in)\b",
    ):
        for m in re.finditer(pat, text, re.I):
            ident = m.group(1)
            if (
                ident not in keyword.kwlist
                and ident.lower() not in {"unused", "outer", "local", "variable", "function", "helper", "import", "code", "in", "the", "file", "line", "todo_comment"}
                and not ident.endswith(".py")
                and ident not in names
            ):
                names.append(ident)

    def _scope_bindings_and_loads(scope_node):
        stores, loads = set(), set()

        def _visit(node):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    stores.add(child.name)
                    # Propagera enbart fria closure-läsningar (ej skuggade av inre lokala variabler)
                    inner_stores, inner_loads = _scope_bindings_and_loads(child)
                    loads.update(inner_loads - inner_stores)
                    continue
                if isinstance(child, ast.Name):
                    if isinstance(child.ctx, ast.Store):
                        stores.add(child.id)
                    elif isinstance(child.ctx, ast.Load):
                        loads.add(child.id)
                elif isinstance(child, (ast.Import, ast.ImportFrom)):
                    for alias in child.names:
                        bound = alias.asname or alias.name.split(".")[0]
                        if bound != "*":
                            stores.add(bound)
                elif isinstance(child, ast.arguments):
                    for a in (child.posonlyargs + child.args + child.kwonlyargs):
                        stores.add(a.arg)
                    if child.vararg:
                        stores.add(child.vararg.arg)
                    if child.kwarg:
                        stores.add(child.kwarg.arg)
                _visit(child)

        _visit(scope_node)
        return stores, loads

    scopes = [tree] + [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    scope_info = [(s, *_scope_bindings_and_loads(s)) for s in scopes]

    if not names and cited_lines:
        for n in ast.walk(tree):
            lineno = getattr(n, "lineno", 0)
            if any(abs(lineno - c) <= 2 for c in cited_lines):
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id not in names:
                    names.append(n.id)
                elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name not in names:
                    names.append(n.name)

    if not names:
        return False

    for ident in names:
        defining_scopes = [(s, st, ld) for (s, st, ld) in scope_info if ident in st]
        if not defining_scopes:
            continue
        if all(ident in ld for (_s, _st, ld) in defining_scopes):
            return True
        if root and any(isinstance(s, ast.Module) and ident not in ld for (s, _st, ld) in defining_scopes):
            root_real = os.path.realpath(root)
            self_real = os.path.realpath(filepath)
            scanned = 0
            stop_scan = False
            for dirpath, dirnames, filenames in os.walk(root_real, followlinks=False):
                if stop_scan:
                    break
                dirnames[:] = [d for d in dirnames if not _review_skip(d)]
                for fn in filenames:
                    if not fn.endswith(".py"):
                        continue
                    cand_path = os.path.join(dirpath, fn)
                    if not is_safe_regular_file(root_real, cand_path):
                        continue
                    if os.path.realpath(cand_path) == self_real:
                        continue
                    scanned += 1
                    if scanned > 200:
                        stop_scan = True
                        break
                    try:
                        with open_regular_text(root_real, cand_path) as fh:
                            other_src = fh.read(200000)
                        if ident not in other_src:
                            continue
                        other_tree = ast.parse(other_src)
                        for node in ast.walk(other_tree):
                            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id == ident:
                                return True
                            if isinstance(node, ast.Attribute) and node.attr == ident:
                                return True
                            if isinstance(node, ast.ImportFrom) and any(a.name == ident for a in node.names):
                                return True
                    except (OSError, SyntaxError):
                        continue
        return False
    return True


_PURE_CALL_NAMES = frozenset({
    "len", "bool", "int", "float", "str", "bytes", "list", "dict", "set", "frozenset", "tuple",
    "range", "enumerate", "zip", "map", "filter", "sorted", "reversed", "min", "max", "sum",
    "any", "all", "abs", "round", "isinstance", "issubclass", "getattr", "hasattr", "repr",
    "append", "extend", "insert", "copy", "get", "items", "keys", "values",
    "strip", "lstrip", "rstrip", "split", "splitlines", "join", "replace", "lower", "upper",
    "startswith", "endswith", "format", "encode", "decode", "print",
})


def _silently_dropped_calls(before_code, after_code, prose_low):
    import ast
    import textwrap

    def _calls(snippet):
        try:
            tree = ast.parse(textwrap.dedent(snippet))
        except SyntaxError:
            try:
                indented = "\n".join("    " + ln for ln in textwrap.dedent(snippet).splitlines())
                tree = ast.parse("def _wrap():\n" + indented)
            except SyntaxError:
                return None
        names = set()
        defined = {
            n.name for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name != "_wrap"
        }
        for n in ast.walk(tree):
            if isinstance(n, ast.Call):
                fn = n.func.id if isinstance(n.func, ast.Name) else (n.func.attr if isinstance(n.func, ast.Attribute) else "")
                if fn and fn not in _PURE_CALL_NAMES and fn not in defined:
                    names.add(fn)
        return names

    b_calls = _calls(before_code)
    a_calls = _calls(after_code)
    if b_calls is None or a_calls is None:
        return []
    return sorted(fn for fn in (b_calls - a_calls) if fn.lower() not in prose_low)


def _validate_issue_candidate(title, description, labels=None, root=None):
    """Deterministiskt kvalitets- och brusfilter före issue-skapande (#327, #328, #331, #332).
    Returnerar (ok, felmeddelande_om_ej_ok)."""
    import re

    title_str = str(title or "").strip()
    desc_str = str(description or "").strip()
    body_clean = meaningful_issue_body(desc_str)
    if len(body_clean) < 15:
        return False, "missing problem description – provide location, problem explanation and remediation"

    file_cands = _extract_file_candidates(title_str, desc_str)
    is_sectest = title_str.lower().startswith("[sectest")
    has_endpoint = is_sectest and bool(re.search(r"(?:https?://\S+|\b(?:GET|POST|PUT|DELETE|PATCH)\s+/\S+)", f"{title_str}\n{desc_str}"))
    if not file_cands and not has_endpoint:
        return False, "missing file path – specify the exact affected file and line number"

    # #332: Identiska Before/After-kodblock eller tyst borttagna funktionsanrop med sidoeffekter
    ba = _BEFORE_AFTER_RE.search(desc_str)
    if ba:
        raw_before, raw_after = ba.group(1), ba.group(2)
        norm_before = re.sub(r"\s+", " ", raw_before).strip()
        norm_after = re.sub(r"\s+", " ", raw_after).strip()
        if norm_before == norm_after:
            return False, "before and after code blocks are identical"
        prose_only = (title_str + "\n" + desc_str[:ba.start()] + "\n" + desc_str[ba.end():]).lower()
        dropped = _silently_dropped_calls(raw_before, raw_after, prose_only)
        if dropped:
            return False, "proposal removes call(s) without explaining side effects: " + ", ".join(dropped)

    low_title = title_str.lower()
    comb = f"{title_str}\n{desc_str}"
    cited_lines = _extract_cited_lines(title_str, desc_str)
    eff_labels = str(labels or default_labels_for_title(title_str, default_prio="")).lower()
    is_ponytail = low_title.startswith("[ponytail") or "ponytail" in eff_labels
    is_security = (low_title.startswith("[sec") or "security" in eff_labels) and not is_ponytail

    # #327: Ordträffar på TODO/FIXME/XXX/deprecated
    kw_hits = _KEYWORD_TITLE_RE.findall(title_str)
    if kw_hits and (is_ponytail or re.search(r"\b(remove|delete|clean|replace|ta\s+bort|rensa|unused|obsolete|stale)\b", low_title)):
        if any(os.path.splitext(p)[1].lower() in _PROSE_OR_DATA_EXTS for p in file_cands):
            return False, "keyword match, not a finding"
        if root:
            resolved = [p for p in (_resolve_in_workspace(root, c) for c in file_cands) if p]
            if not resolved or not any(_has_keyword_in_code_comment(p, kw_hits, cited_lines, root=root) for p in resolved):
                return False, "keyword match, not a finding"

    # #328: Säkerhetsgranskning på testfiler, rena modulimporter eller fel klass
    if is_security:
        is_secret_leak = bool(re.search(
            r"\b(hard[- ]?coded|committed\s+(?:secret|key|token|credential|password)|"
            r"live\s+(?:api[_ -]?)?(?:key|token|secret)|exposed\s+(?:api[_ -]?)?(?:key|token|secret)|"
            r"private[_ -]?key|api[_ -]?key\s*[:=]|secret[_ -]?key)\b",
            comb,
            re.I,
        ))
        if file_cands and all(_is_test_path(p) for p in file_cands) and not is_secret_leak:
            return False, "security finding targets only test files – report the production file if vulnerable"

        if re.search(
            r"\bimports?\s+(?:the\s+)?`?(?:os|sys|subprocess|socket|shutil|tempfile|json|re|pathlib)`?(?:\s+module)?\b",
            desc_str,
            re.I,
        ) and not re.search(
            r"(?:\b(?:os|sys|subprocess|socket|shutil|tempfile|pathlib)\.\w+\s*\(|\b(?:system|popen|urlopen|Request|eval|exec|loads|execute|open|chmod|remove|unlink|rmtree|mktemp)\s*\(|shell\s*=\s*True)",
            desc_str,
        ):
            return False, "importing a standard module without an exploitable sink is not a vulnerability"

        if re.search(r"\b(?:ssrf|server[- ]side\s+request\s+forgery)\b", title_str, re.I):
            has_net = bool(re.search(
                r"\b(?:url|urls|http|https|urlopen|request|requests|fetch|axios|redirect|webhook|host|endpoint|socket|dns|metadata)\b",
                desc_str,
                re.I,
            ))
            has_cmd_only = bool(re.search(r"\b(?:arbitrary\s+system\s+commands?|os\s+commands?|command\s+injection)\b", desc_str, re.I))
            if not has_net or (has_cmd_only and not re.search(r"\b(?:url|http|https|urlopen|fetch)\b", desc_str, re.I)):
                return False, "finding class (SSRF) contradicts the described mechanism"

    # #332: "unused"-påståenden för Python som i själva verket läses i Load-läge
    if root and not kw_hits and re.search(
        r"\b(?:unused|never\s+(?:used|read|called)|created\s+but\s+never\s+used|oanvänd\w*)\b",
        comb,
        re.I,
    ):
        py_files = [p for p in (_resolve_in_workspace(root, c) for c in file_cands if c.lower().endswith(".py")) if p]
        if py_files and all(_python_unused_claim_is_actually_used(p, title_str, desc_str, cited_lines, root=root) for p in py_files):
            return False, "claimed unused symbol is actually read in the code"

    return True, ""


class _IssueSink:
    """Gemensam issue-skapare för parallella agenter: samma fynd blir bara en issue,
    och redan öppna eller stängda issues med samma titel/fil skapas inte igen (Issue #227, #259)."""

    def __init__(self, project_slug, provider):
        self.project_slug, self.provider = project_slug, provider
        self.lock = threading.Lock()
        self.count = 0
        self.disabled = False
        try:
            existing = _list_repo_issues(
                project_slug=project_slug, state="all", provider=provider,
                max_items=1000, raise_on_error=True
            ) or []
        except Exception as e:
            log.warning("Issue listing failed for %s (%s) – disabling issue creation: %s",
                        project_slug, provider, e)
            self.disabled = True
            existing = []
        self.titles = [
            (
                self._norm(i.get("title")),
                self._extract_paths(i.get("title"), i.get("description") or i.get("body") or ""),
                self._extract_cwes(i.get("title"), i.get("description") or i.get("body") or ""),
                _extract_cited_lines(i.get("title"), i.get("description") or i.get("body") or ""),
            )
            for i in existing if isinstance(i, dict)
        ]

    @staticmethod
    def _norm(title):
        import re
        stripped = re.sub(r"^\[[a-z]+-[\w]+\]\s*", "", str(title or "").strip(), flags=re.I)
        return re.sub(r"\W+", " ", stripped.lower()).strip()

    @staticmethod
    def _extract_paths(title, description=""):
        import re
        found = re.findall(r"[\w./-]+\.\w{1,5}", str(title or ""))
        if not found and description:
            found = re.findall(r"[\w./-]+\.\w{1,5}", str(description))[:4]
        return frozenset(p.lower() for p in found)

    @staticmethod
    def _extract_cwes(title, description=""):
        import re
        text = f"{title or ''}\n{description or ''}"
        return frozenset(re.findall(r"\bCWE[-_ ]?(\d{1,5})\b", text, flags=re.I))

    def _seen(self, key, paths, cwes, lines=None):
        lines = lines or []
        for t, t_paths, t_cwes, t_lines in self.titles:
            if key == t:
                return True
            if paths == t_paths and difflib.SequenceMatcher(None, key, t).ratio() >= 0.9:
                return True
            if paths and paths == t_paths and cwes and t_cwes and (cwes & t_cwes):
                if lines and t_lines and min(abs(a - b) for a in lines for b in t_lines) > 25:
                    continue
                return True
        return False

    def create(self, title, description="", labels=None):
        if self.disabled:
            return False, "issue listing failed – not creating issues"
        eff_labels = labels or default_labels_for_title(title, default_prio="")
        valid, reason = _validate_issue_candidate(
            title, description, labels=eff_labels, root=code_workspace_root()
        )
        if not valid:
            return False, reason
        key = self._norm(title)
        paths = self._extract_paths(title, description)
        cwes = self._extract_cwes(title, description)
        lines = _extract_cited_lines(title, description)
        entry = (key, paths, cwes, lines)
        with self.lock:
            if not key or self._seen(key, paths, cwes, lines):
                return False, "duplicate of an issue already reported"
            self.titles.append(entry)
        ok, res = _create_repo_issue(title, description, labels=eff_labels, project_slug=self.project_slug,
                                     provider=self.provider)
        with self.lock:
            if ok:
                self.count += 1
            else:
                try:
                    self.titles.remove(entry)
                except ValueError:
                    pass
        return ok, res


def _effective_squad_parallelism(model="", base_url=None):
    kind = "ollama"
    n_back = max(1, len(getattr(backends, "BACKENDS", None) or [1]))
    m_low = str(model or "").lower()
    if m_low.startswith(("omniroute:", "antigravity:", "claude:", "gemini:")):
        kind = "cloud"
    else:
        try:
            from .llama_bridge import detect_backend_type
            if detect_backend_type(base_url or backends.select_optimal_backend()) == "llama_server":
                kind = "llama_server"
        except Exception:
            pass
    try:
        return agent_parallelism(backend_kind=kind, num_backends=n_back)
    except TypeError:
        return agent_parallelism()


def _run_review_squad(prompt, model, project_slug, base_url=None, provider="", status_cb=None):
    """Kör granskningen som ett lag: en agent per del av repot, parallellt, följt av ett
    kort sammanhållande tvärpass när flera delar returnerar sammanfattningar (Issue #209).
    Returnerar (antal skapade issues, [fel])."""
    import contextvars
    from concurrent.futures import ThreadPoolExecutor
    root = code_workspace_root()
    par = _effective_squad_parallelism(model=model, base_url=base_url)
    parts = _partition_repo(root, par) if root else []
    if not parts:
        parts = [[]]
    sink = _IssueSink(project_slug, provider)
    total = len(parts)
    active_lock = threading.Lock()
    active_scopes = {}

    def _emit_active():
        if not status_cb:
            return
        with active_lock:
            items = [f"agent {k}: {v}" for k, v in sorted(active_scopes.items())]
        if items:
            status_cb(
                "%d/%d granskningsagenter aktiva i %s (%s)…"
                % (len(items), total, project_slug, "; ".join(items)[:180])
            )

    def scoped(i, paths):
        if not paths:
            return prompt
        return (prompt + "\n\nASSIGNED SCOPE (agent %d of %d): review ONLY these paths – other agents "
                "cover the rest of the repository at the same time, so do not report findings outside "
                "your scope:\n%s" % (i, total, "\n".join("- " + p for p in paths)))

    def _steps_for_part(paths):
        cfg = code_max_steps()
        if cfg > 0:
            return cfg
        if not root or not paths:
            return 25
        weight = sum(_source_weight(os.path.join(root, p), cap=200) for p in paths)
        return max(25, min(60, 18 + weight))

    def _call_headless_pass(pass_prompt, steps):
        params = inspect.signature(_run_single_headless_pass).parameters
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        kw = {"base_url": base_url, "provider": provider, "issue_sink": sink}
        if has_var_kw or "return_full_text" in params:
            kw["return_full_text"] = True
        if has_var_kw or "max_steps" in params:
            kw["max_steps"] = steps
        return _run_single_headless_pass(pass_prompt, model, project_slug, **kw)

    def _worker(i, paths):
        scope_label = ", ".join(paths[:2]) + ("…" if len(paths) > 2 else "") if paths else "all"
        with active_lock:
            active_scopes[i] = scope_label
        _emit_active()
        try:
            return _call_headless_pass(scoped(i, paths), _steps_for_part(paths))
        finally:
            with active_lock:
                active_scopes.pop(i, None)
            _emit_active()

    if status_cb:
        status_cb("%d granskningsagenter arbetar parallellt i %s…" % (total, project_slug))
    with ThreadPoolExecutor(max_workers=total) as pool:
        futures = [pool.submit(contextvars.copy_context().run, _worker, i, paths)
                   for i, paths in enumerate(parts, 1)]
        errors = []
        summaries = []
        for i, fut in enumerate(futures, 1):
            try:
                res = fut.result()
                err = res[1] if isinstance(res, tuple) and len(res) > 1 else None
                txt = res[2] if isinstance(res, tuple) and len(res) > 2 else ""
                if txt and str(txt).strip():
                    summaries.append((i, parts[i - 1], str(txt).strip()[:1500]))
            except Exception as e:
                err = str(e)
            if err:
                errors.append("[agent %d/%d] %s" % (i, total, err))

    if total > 1 and len(summaries) >= 2:
        if status_cb:
            status_cb("Kör sammanhållande tvärkontroll mellan %d delar i %s…" % (len(summaries), project_slug))
        notes = "\n\n".join(
            f"--- Agent {idx} ({', '.join(ps[:4])}) ---\n{sm}" for idx, ps, sm in summaries
        )
        synth_prompt = (
            prompt
            + "\n\nCROSS-PARTITION SYNTHESIS PASS:\n"
            "The repository was reviewed in separate partitions. Read the partition summaries below and "
            "verify ONLY cross-boundary issues that span two or more partitions (for example untrusted data "
            "passing from routes/web into database/command modules). Do not repeat single-file issues already filed.\n\n"
            + notes
        )
        try:
            s_res = _call_headless_pass(synth_prompt, 12)
            s_err = s_res[1] if isinstance(s_res, tuple) and len(s_res) > 1 else None
            if s_err:
                errors.append("[synthesis] %s" % s_err)
        except Exception as e:
            errors.append("[synthesis] %s" % e)

    return sink.count, errors


def _run_resolve_findings_pass(project_slug, status_cb=None, base_url=None, provider=""):
    """Åtgärdar öppna fynd som Studio själv rapporterat, ett i taget (Issue #127).

    Bara issues med Studios etikett OCH skrivna av tokenens egen användare tas med:
    issue-text i ett publikt repo kan annars skrivas av vem som helst. Varje fix görs
    på en egen gren från en ren arbetsyta, testas, och pushas som PR/MR först när
    testerna gått igenom. Issuet stängs inte här – det gör PR:en när den mergas."""
    from .codex import gitops

    try:
        provider = _provider_for(project_slug, provider)
    except ValueError as e:
        return 0, [str(e)]
    issues = _list_repo_issues(project_slug=project_slug, state="opened", provider=provider)
    login = _token_login(provider) if issues else ""
    issues = [i for i in (issues or [])
              if STUDIO_ISSUE_LABEL in [str(l) for l in (i.get("labels") or [])]
              and login and _issue_author(i) == login]
    if not issues:
        return 0, []
    base_branch = gitops.git_current_branch()
    if not base_branch or base_branch == "HEAD":
        return 0, ["Ingen utcheckad gren – auto-fix hoppades över"]
    # Bygg alltid worktree på origin/<gren>, aldrig på lokala opushade commits i klonen (Issue #218).
    rc, base_commit, err = gitops._git([
        "rev-parse", "--verify", "--quiet",
        "refs/remotes/origin/%s^{commit}" % base_branch
    ])
    if rc != 0 or not base_commit:
        return 0, ["Grenen %s finns inte på origin – auto-fix hoppades över" % base_branch]

    # Issue #193: allt sker i en egen worktree från den committade basen. Användarens
    # checkout (osparade ändringar, andra filer) rörs aldrig, och bara agentens
    # ändringar kan hamna i committen.
    import shutil
    import tempfile
    from .config import workspace_override
    clone = code_workspace_root()
    holder = tempfile.mkdtemp(prefix="ollama-studio-fix-")
    worktree = os.path.join(holder, "wt")
    rc, _out, err = gitops._git(["worktree", "add", "--detach", worktree, base_commit])
    if rc != 0:
        shutil.rmtree(holder, ignore_errors=True)
        return 0, ["Kunde inte skapa en isolerad arbetskopia – auto-fix hoppades över: %s" % err]
    try:
        with workspace_override(worktree):
            return _resolve_in_worktree(issues, project_slug, provider, base_branch, base_commit,
                                        status_cb=status_cb, base_url=base_url)
    finally:
        gitops._git(["worktree", "remove", "--force", worktree], cwd=clone)
        gitops._git(["worktree", "prune"], cwd=clone)
        shutil.rmtree(holder, ignore_errors=True)


def _resolve_in_worktree(issues, project_slug, provider, base_branch, base_commit, status_cb=None,
                         base_url=None):
    """Själva fix-loopen; körs med arbetsytan pekad på en isolerad worktree."""
    from .codex.router import select_best_model_for_task
    from .codex import gitops
    from .codex import testing

    def git(*args):
        return gitops._git(list(args))

    def dirty():
        rc, out, _ = git("status", "--porcelain", "--untracked-files=all")
        return rc != 0 or bool((out or "").strip())

    def discard_changes():
        git("reset", "--hard", "-q", "HEAD")
        git("clean", "-fdq")             # bara i den egna worktreen – aldrig användarens klon

    # Hämta installerade lokala modeller för att ge till routern
    installed_local = []
    base = base_url or backends.select_optimal_backend()
    from .llama_bridge import detect_backend_type, llama_server_models
    try:
        if detect_backend_type(base) == "llama_server":
            for m in llama_server_models(base):
                nm = m.get("name") or m.get("model") or ""
                if nm:
                    installed_local.append(nm)
        else:
            req = urllib.request.Request(base.rstrip("/") + "/api/tags")
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace") or "{}")
                for m in data.get("models") or []:
                    nm = m.get("name") or m.get("model") or ""
                    if nm:
                        installed_local.append(nm)
    except Exception as e:
        log.debug("could not list local models for routing: %s", e)

    resolved_count = 0
    errors = []

    for issue in issues:
        iid = issue.get("iid") or issue.get("id")
        title = issue.get("title") or ""
        desc = issue.get("description") or ""
        raw_labels = issue.get("labels") or []
        labels = [str(l) for l in raw_labels] if isinstance(raw_labels, list) else [str(raw_labels)]

        full_text = f"{title}\n{desc}"
        # Välj aldrig en extern agent för issue-text (Issue #124).
        route_info = select_best_model_for_task(
            full_text,
            labels=labels,
            installed_models=installed_local,
            prefer_local=True,
        )
        chosen_model = route_info.get("model") if isinstance(route_info, dict) else route_info
        rec_agent = route_info.get("agent") if isinstance(route_info, dict) else ""

        agent_guidance = ""
        if rec_agent:
            try:
                from .codex.skills import get_agent
                ag_text = get_agent(rec_agent)
                if ag_text:
                    agent_guidance = f"\n\nSPECIALIST DIRECTIVE ({rec_agent}):\n{ag_text[:1200]}\n"
            except Exception:
                _log.debug("ignored exception", exc_info=True)

        if status_cb:
            status_cb("Åtgärdar fynd #%s ('%s') med modell %s..." % (iid, title[:35], chosen_model))

        fix_prompt = (
            "Your task is to fix the following finding in the source code:\n\n"
            "TITLE: %s\n"
            "LABELS: %s\n\n"
            "DESCRIPTION & REMEDIATION PLAN:\n%s%s\n\n"
            "METHODOLOGY & REQUIREMENTS:\n"
            "1. Examine the affected code with TOOL read_file or TOOL search.\n"
            "2. Make the necessary corrections with TOOL edit_file or TOOL write_file (or *** FILE: path ... *** END).\n"
            "3. Do not touch unrelated code. Follow the YAGNI and Ponytail principles.\n"
            "4. If the problem is ALREADY fixed in the source code, respond 'ALREADY_FIXED' and briefly explain why no change is needed.\n"
            "5. Conclude with a short summary of what was fixed."
            % (title, ", ".join(labels), desc, agent_guidance)
        )

        branch = None
        try:
            pass_res = _run_single_headless_pass(
                fix_prompt, chosen_model, project_slug, base_url=base, return_full_text=True,
                provider=provider, allow_edits=True, allow_issues=False
            )
            fix_err = pass_res[1]
            resp_text = pass_res[2] if len(pass_res) >= 3 else ""
            if fix_err:
                errors.append("Issue #%s: %s" % (iid, fix_err))
                continue
            if not dirty():
                if "already_fixed" in (resp_text or "").lower():
                    _comment_repo_issue(
                        iid,
                        "Automatisk kontroll (modell %s): modellen bedömer att fyndet redan är åtgärdat. "
                        "Issuet lämnas öppet för manuell bekräftelse." % chosen_model,
                        project_slug=project_slug, provider=provider)
                continue

            branch = "ollama-studio/fix-%s-%d-%s" % (iid, int(time.time()), uuid.uuid4().hex[:6])
            rc, _out, err = git("checkout", "-q", "-b", branch)
            if rc != 0:
                branch = None
                errors.append("Issue #%s: kunde inte skapa grenen %s: %s" % (iid, branch, err))
                continue
            ok_commit, commit_err = gitops.git_commit_all(
                "fix: resolve %s (issue #%s)\n\nAuto-resolved by Ollama Studio Codex using model %s."
                % (title, iid, chosen_model))
            if not ok_commit:
                errors.append("Issue #%s: commit misslyckades: %s" % (iid, commit_err))
                continue

            if status_cb:
                status_cb("Kör projektets tester för fynd #%s innan något pushas..." % iid)
            passed, test_summary, _ = testing.run_project_tests()
            if passed is not True:
                reason = "testerna misslyckades" if passed is False else "inga tester kördes"
                errors.append("Issue #%s: %s (%s) – inget pushades" % (iid, reason, test_summary))
                continue

            ok_push, push_err = gitops.git_push(branch)
            if not ok_push:
                errors.append("Issue #%s: push misslyckades: %s" % (iid, push_err))
                continue
            ok_pr, pr_res = _open_fix_request(
                provider, "fix: %s" % title,
                "Fixes #%s\n\nAuto-resolved by Ollama Studio using model %s. Tests: %s"
                % (iid, chosen_model, test_summary), base_branch, branch)
            note = ("Föreslagen åtgärd: %s" % pr_res) if ok_pr else (
                "Åtgärden finns på grenen `%s` (PR kunde inte skapas: %s)" % (branch, pr_res))
            _comment_repo_issue(iid, note, project_slug=project_slug, provider=provider)
            resolved_count += 1
            if status_cb:
                status_cb("Fynd #%s åtgärdat och testat – %s" % (iid, note))
        except Exception as e:
            errors.append("Issue #%s: %s" % (iid, e))
        finally:
            # Nästa issue börjar alltid från den rena basen, och den lokala fix-grenen städas bort (Issue #127, #228).
            discard_changes()
            git("checkout", "-q", "--detach", base_commit)
            if branch:
                git("branch", "-D", branch)
            discard_changes()

    return resolved_count, errors


def run_headless_audit(project, branch="", run_security=True, run_ponytail=True,
                       status_cb=None, prod_server="", prod_token="", sec_mode="safe", run_resolve=False, provider="", **_kwargs):
    """Kör hela granskningen mot ett valt repo (GitHub eller GitLab) och sparar fynden som Issues.

    Modellval:
    - Granskningsmoment (säkerhetsgranskning, ponytail, resolve): Körs med bästa
      modellen som finns att tillgå (Claude Sonnet 5.5, Gemini Flash eller lokal).
    """
    token_gh = setting_str("github_token")
    token_gl = setting_str("gitlab_token")
    if not token_gh and not token_gl:
        return False, "Ingen GitHub- eller GitLab-token konfigurerad under ⚙ Inställningar", 0, 0

    try:
        provider = _provider_for(project, provider)
    except ValueError as e:
        return False, str(e), 0, 0
    base_url = backends.select_optimal_backend()
    sec_model = _get_best_model_for_task("security", text="Säkerhetsgranskning SAST", labels="security", base_url=base_url)
    pny_model = _get_best_model_for_task("ponytail", text="Ponytail förenkling", labels="ponytail", base_url=base_url)

    mode = (sec_mode or "safe").strip().lower()
    if mode not in ("safe", "full", "passive"):
        mode = "safe"

    mode_instructions = {
        "safe": (
            "SECURITY LEVEL & TEST MODE: SAFE (NON-DESTRUCTIVE)\n"
            "- Use exclusively harmless (benign) payloads and probes.\n"
            "- No attacks that may cause denial-of-service, data loss or performance impact.\n"
            "- Verify vulnerabilities with safe evidence (e.g. reading version headers, syntax checks, harmless strings)."
        ),
        "full": (
            "SECURITY LEVEL & TEST MODE: FULL SECURITY TEST (ACTIVE TESTING)\n"
            "- Perform a full active security check and security testing.\n"
            "- In-depth vulnerability verification with realistic Proof-of-Concept (PoC) for identified weaknesses.\n"
            "- Verify bypasses, authentication flaws, SQL injections and input validation."
        ),
        "passive": (
            "SECURITY LEVEL & TEST MODE: PASSIVE ANALYSIS\n"
            "- Passive inspection only: review source code, HTTP headers, TLS certificates, open services and configuration files.\n"
            "- Send NO active fuzzing, injection or intrusion payloads against the target server."
        ),
    }

    is_github = provider == "github"
    provider_name = "GitHub" if is_github else "GitLab"
    if status_cb:
        status_cb("Optimal hårdvara (%s) vald. Modeller: (%s, %s). Hämtar %s från %s..."
                  % (base_url, sec_model, pny_model, project, provider_name))

    if is_github:
        from studio.codex.github import github_fetch_repo
        ok, msg, target_dir = github_fetch_repo(project, branch)
    else:
        ok, msg, target_dir = gitlab_fetch_repo(project, branch)
    if not ok or not target_dir:
        return False, "Kunde inte hämta repot: " + msg, 0, 0

    from .config import workspace_override

    sec_count = 0
    pny_count = 0
    res_count = 0
    errors = []

    try:
        with workspace_override(target_dir):
            if run_security:
                sec_prompt = SECURITY_AUDIT_PROMPT + "\n\n" + mode_instructions.get(mode, mode_instructions["safe"])
                if status_cb:
                    status_cb("Kör säkerhetsgranskning (kod/SAST, läge: %s) mot %s (%s på %s)..." % (mode, project, sec_model, base_url))
                sec_count, sec_errs = _run_review_squad(sec_prompt, sec_model, project, base_url=base_url,
                                                        provider=provider, status_cb=status_cb)
                if sec_errs:
                    errors.append("Säkerhetsgranskning: " + "; ".join(sec_errs))

            if run_ponytail:
                if status_cb:
                    status_cb("Kör ponytail-audit mot %s (%s på %s)..." % (project, pny_model, base_url))
                pny_count, pny_errs = _run_review_squad(PONYTAIL_AUDIT_PROMPT, pny_model, project,
                                                        base_url=base_url, provider=provider, status_cb=status_cb)
                if pny_errs:
                    errors.append("Ponytail-audit: " + "; ".join(pny_errs))

            if run_resolve:
                if status_cb:
                    status_cb("Hämtar öppna fynd och kör automatisk åtgärd (Auto-Fix)...")
                res_count, res_errs = _run_resolve_findings_pass(project, status_cb=status_cb, base_url=base_url, provider=provider)
                if res_errs:
                    errors.append("Åtgärda fynd: " + "; ".join(res_errs))
    except Exception as e:
        errors.append(f"Fel under granskning: {e}")

    total = sec_count + pny_count + res_count
    models_used = []
    for m in (sec_model if run_security else None, pny_model if run_ponytail else None):
        if m and m not in models_used:
            models_used.append(m)
    models_str = ", ".join(models_used) if models_used else (sec_model or pny_model)

    if errors and total == 0:
        summary = "Fel under körning (%s på %s): %s" % (models_str, base_url, "; ".join(errors))
        return False, summary, sec_count, pny_count

    parts = []
    if run_security:
        parts.append("%d säkerhets-" % sec_count)
    if run_ponytail:
        parts.append("%d ponytail-" % pny_count)
    if run_resolve:
        parts.append("%d åtgärdade fynd" % res_count)
    parts_str = " och ".join(parts) if len(parts) <= 2 else (", ".join(parts[:-1]) + " och " + parts[-1])
    summary = ("Klar (%s på %s): %s punkter behandlade." % (models_str, base_url, parts_str)) if parts else "Klar: Inga moment valda."
    return True, summary, sec_count, pny_count



def _execute_job(job_id):
    """Tråd-funktion som kör ett schemalagt jobb."""
    with _running_lock:
        if job_id in _running_jobs:
            return
        _running_jobs.add(job_id)

    job = schedule_get(job_id)
    if not job:
        with _running_lock:
            _running_jobs.discard(job_id)
        return

    now_str = time.strftime("%Y-%m-%d %H:%M")
    _update_job_status(job_id, status="Körs nu (%s)..." % now_str)

    def on_status(msg):
        _update_job_status(job_id, status=msg)

    claimed = False
    try:
        eff = config.effective_project_target(job["project"])
        target_server = (job.get("prod_server") or "").strip() or eff.get("prod_server", "")
        target_mode = (job.get("sec_mode") or "").strip() or eff.get("sec_mode", "safe")
        target_token = ""
        if (job.get("prod_server") or "").strip():
            with _settings_lock:
                c = sqlite3.connect(config.DB_PATH)
                try:
                    r = c.execute("SELECT prod_token FROM schedules WHERE id = ?", (job_id,)).fetchone()
                    target_token = r[0] if r else ""
                finally:
                    c.close()
        if not target_token:
            target_token = eff.get("prod_token", "")

        interval = max(1, job.get("interval_hours", 24))
        run_time = job.get("run_time", "")
        next_run = compute_next_run(interval, run_time, from_time=time.time(), anchor=job.get("next_run"))

        # Claim tidigt så att next_run flyttas fram även om fel inträffar (Issue #39, #241)
        _update_job_status(job_id, status="Kör granskning…", next_run=next_run)
        claimed = True

        targets = schedule_targets(job)
        if not targets:
            raise RuntimeError("no repositories to audit (check the GitHub/GitLab token)")
        multi = job.get("scope", "single") != "single"
        # Issue #265: döda flaggan run_test styr inte längre granskningen.
        review = bool(job.get("run_security", True)) or bool(job.get("run_ponytail", True)) or \
            bool(job.get("run_resolve", False))
        ok_count, harness_found, notes, failed_notes = 0, 0, [], []
        for idx, (slug, provider) in enumerate(targets, 1):
            prefix = ("[%d/%d] %s: " % (idx, len(targets), slug)) if multi else ""

            def on_repo_status(msg, _p=prefix):
                on_status(_p + msg)
            repo_ok, summary = True, []
            target_branch = "" if multi else (job.get("branch") or "")
            try:
                with _repo_lock(provider, slug):
                    if review:
                        if multi:
                            eff_t = config.effective_project_target(slug)
                            srv, tok, mode = eff_t.get("prod_server", ""), eff_t.get("prod_token", ""), \
                                eff_t.get("sec_mode", "safe")
                        else:
                            srv, tok, mode = target_server, target_token, target_mode
                        a_ok, a_sum, _sec, _pny = run_headless_audit(
                            project=slug,
                            branch=target_branch,
                            run_security=job.get("run_security", True),
                            run_ponytail=job.get("run_ponytail", True),
                            status_cb=on_repo_status,
                            prod_server=srv,
                            prod_token=tok,
                            sec_mode=mode,
                            run_resolve=job.get("run_resolve", False),
                            provider=provider,
                        )
                        repo_ok = repo_ok and a_ok
                        summary.append(a_sum)
                    if job.get("run_harness"):
                        h_kw = {"status_cb": on_repo_status}
                        if target_branch:
                            h_kw["branch"] = target_branch
                        h_ok, found = _run_harness_scan(slug, provider, job.get("harness_profile", "standard"),
                                                        bool(job.get("harness_issues")), **h_kw)
                        harness_found += found
                        repo_ok = repo_ok and h_ok
                        summary.append("harness: %d confirmed" % found if h_ok else "harness failed")
            except Exception as e:
                repo_ok = False
                summary.append("error: %s" % e)
                log.warning("schedule %s: %s failed: %s", job_id, slug, e)
            ok_count += 1 if repo_ok else 0
            note_text = "; ".join(summary) or "nothing to run"
            notes.append("%s – %s" % (slug, note_text))
            if not repo_ok:
                failed_notes.append("%s: %s" % (slug, note_text))
        finish_str = time.strftime("%Y-%m-%d %H:%M")
        if multi:
            status_text = "%d/%d repos OK%s (%s)" % (
                ok_count, len(targets),
                (", %d confirmed vulnerabilities" % harness_found) if job.get("run_harness") else "", finish_str)
            if ok_count < len(targets) and failed_notes:
                status_text += " · " + " | ".join(failed_notes)[:300]
        else:
            ok = ok_count == 1
            text = "; ".join(notes[0].split(" – ", 1)[1:]) if notes else ""
            status_text = ("%s (%s)" % (text, finish_str)) if ok else ("Fel: %s (%s)" % (text, finish_str))
        # Issue #241: skriv inte över next_run igen – claimen satte den redan och användaren kan ha ändrat schemat.
        _update_job_status(job_id, status=status_text, last_run=time.time())
    except Exception as e:
        finish_str = time.strftime("%Y-%m-%d %H:%M")
        err_kw = {"status": "Oväntat fel: %s (%s)" % (e, finish_str)}
        if not claimed:
            interval = max(1, job.get("interval_hours", 24)) if isinstance(job, dict) else 24
            run_time = job.get("run_time", "") if isinstance(job, dict) else ""
            err_kw["next_run"] = compute_next_run(interval, run_time, from_time=time.time(), anchor=job.get("next_run"))
        _update_job_status(job_id, **err_kw)
    finally:
        with _running_lock:
            _running_jobs.discard(job_id)


def schedule_run_job_async(job_id):
    """Startar ett schemalagt jobb i en bakgrundstråd omedelbart."""
    t = threading.Thread(target=_execute_job, args=(job_id,), daemon=True)
    t.start()
    return True


def _scheduler_loop():
    """Bakgrundstråd som kontrollerar och triggar schemalagda jobb."""
    while True:
        try:
            now = time.time()
            jobs = schedule_list()
            for j in jobs:
                if j.get("enabled") and not j.get("running"):
                    if j.get("next_run", 0) <= now:
                        schedule_run_job_async(j["id"])
        except Exception as e:
            log.warning("scheduler tick failed: %s", e, exc_info=True)
        time.sleep(30)


def start_scheduler():
    """Startar schemaläggartråden vid appstart (singleton)."""
    global _scheduler_started
    with _scheduler_lock:
        if _scheduler_started:
            return
        _scheduler_started = True
        scheduler_db_init()
        t = threading.Thread(target=_scheduler_loop, daemon=True)
        t.start()
