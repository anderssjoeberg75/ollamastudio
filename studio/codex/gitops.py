"""git-kommandon mot arbetsytan.

Kör git-CLI:t med arbetsytan som cwd. Sidoeffekter (gren, commit, push)
drivs av användarens knappar eller av ett godkänt verktygsanrop – aldrig
av modellen på egen hand."""
import os
import re
import shutil
import subprocess
import threading
import urllib.parse

from ..config import code_workspace_root, setting_str


def git_available():
    return shutil.which("git") is not None


# Repo-styrd konfiguration som annars kör kod på värden (Issue #125, #148):
# fsmonitor/hooks/ext-protokoll/pager/extern diff, och bara repon som git
# hittar på egen hand när arbetsytan själv ser ut som ett bart repo.
_GIT_HARDEN = [
    "-c", "safe.bareRepository=explicit",
    "-c", "core.fsmonitor=false",
    "-c", "core.hooksPath=/dev/null",
    "-c", "protocol.ext.allow=never",
    "-c", "core.pager=cat",
    "-c", "diff.ignoreSubmodules=all",
    "-c", "status.submoduleSummary=false",
    "-c", "submodule.recurse=false",
    # Inget i repots konfiguration får starta program på värden (Issue #186, #251).
    "-c", "commit.gpgSign=false",
    "-c", "tag.gpgSign=false",
    "-c", "credential.helper=",
    "-c", "core.sshCommand=ssh",
    "-c", "core.attributesFile=/dev/null",
    "-c", "remote.origin.receivepack=git-receive-pack",
    "-c", "remote.origin.uploadpack=git-upload-pack",
]

# Drivrutiner som .gitattributes kan koppla till godtyckliga kommandon.
_DRIVER_KEYS_RE = r"^(filter|diff|merge)\..*\.(clean|smudge|process|textconv|command|driver)$"


def _driver_overrides(root, env):
    """`-c <nyckel>=` för varje filter-/diff-/merge-drivrutin som repots egen
    konfiguration definierar (--local och ev. --worktree, inkl. include).
    Användarens globala ~/.gitconfig (t.ex. git-lfs med required=true) lämnas
    orörd (Issue #186, #229)."""
    keys = set()
    for scope in ("--local", "--worktree"):
        try:
            p = subprocess.run(
                ["git"] + _GIT_HARDEN + ["config", scope, "--includes", "--name-only",
                                         "--get-regexp", _DRIVER_KEYS_RE],
                cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=10, env=env,
            )
            if p.returncode == 0 and p.stdout:
                keys.update(p.stdout.split())
        except Exception:
            pass
    out = []
    for key in sorted(keys):
        out += ["-c", key + "="]
    return out


def _git(args, timeout=30, extra_env=None, cwd=None):
    """Kör git i arbetsytans rot (eller `cwd`). Returnerar (returkod, stdout, stderr)."""
    root = cwd or code_workspace_root()
    if not root:
        return 1, "", "No workspace"
    if not git_available():
        return 1, "", "git is not installed on the server"
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"   # fråga aldrig efter lösenord interaktivt
    env["GCM_INTERACTIVE"] = "never"   # förhindra interaktiva dialoger från Git Credential Manager
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_ATTR_NOSYSTEM"] = "1"
    # Leta aldrig upp ett föräldrarepo ovanför arbetsytan (Issue #148).
    env["GIT_CEILING_DIRECTORIES"] = os.path.dirname(os.path.realpath(root))
    env.pop("GIT_EXTERNAL_DIFF", None)
    if extra_env:
        env.update(extra_env)
    try:
        push_harden = ["-c", "protocol.file.allow=never"] if (args and args[0] == "push") else []
        p = subprocess.run(["git"] + _GIT_HARDEN + push_harden + _driver_overrides(root, env) + list(args), cwd=root,
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, env=env)
        return p.returncode, (p.stdout or "").rstrip("\r\n"), (p.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return 1, "", "git took too long (timeout)"
    except Exception as e:
        return 1, "", str(e)


def git_is_repo():
    """Sant bara när arbetsytans rot själv är toppen av ett git-repo (Issue #148)."""
    root = code_workspace_root()
    if not root:
        return False
    rc, out, _ = _git(["rev-parse", "--show-toplevel"])
    if rc != 0 or not out:
        return False
    norm = lambda p: os.path.normcase(os.path.realpath(p))
    return norm(out) == norm(root)


def git_current_branch():
    rc, out, _ = _git(["rev-parse", "--abbrev-ref", "HEAD"])
    return out if rc == 0 else ""


def git_remote_info(push=False):
    """Information om origin-URL: provider, host, slug, owner, repo, scheme."""
    args = ["remote", "get-url"] + (["--push"] if push else []) + ["origin"]
    rc, url, _ = _git(args)
    if rc != 0 or not url:
        return None
    url = url.strip()
    scheme = "https"
    host = ""
    path = ""
    port = None

    m_ssh = re.match(r"^git@([^:]+):(.+?)(?:\.git)?/?$", url)
    if m_ssh:
        host = m_ssh.group(1)
        path = m_ssh.group(2)
        scheme = "ssh"
    else:
        try:
            parsed = urllib.parse.urlsplit(url)
            scheme = parsed.scheme.lower()
            host = parsed.hostname or ""
            port = parsed.port
            path = parsed.path.lstrip("/")
            if path.endswith(".git"):
                path = path[:-4]
        except ValueError:
            return None

    path = path.strip("/")
    parts = path.split("/")
    owner = parts[0] if parts else ""
    repo = parts[-1] if len(parts) > 1 else parts[0] if parts else ""

    gl_url = (setting_str("gitlab_url") or "").lower()
    gl_host = ""
    gl_port = None
    gl_scheme = ""
    if gl_url:
        parsed_gl = urllib.parse.urlparse(gl_url)
        gl_host = parsed_gl.hostname or gl_url.replace("http://", "").replace("https://", "").split("/")[0]
        gl_port = parsed_gl.port
        gl_scheme = parsed_gl.scheme

    provider = "git"
    h_low = host.lower()
    if h_low == "github.com" and port in (None, 443):
        provider = "github"
    elif gl_host and gl_host == h_low and (scheme == "ssh" or (scheme == gl_scheme and port == gl_port)):
        provider = "gitlab"

    return {
        "url": url,
        "provider": provider,
        "scheme": scheme,
        "host": host,
        "port": port,
        "gitlab_scheme": gl_scheme,
        "gitlab_port": gl_port,
        "slug": path,
        "owner": owner,
        "repo": repo,
    }


def git_remote_slug():
    """(owner, repo) från origin-URL, eller (None, None)."""
    info = git_remote_info()
    if info and info["owner"] and info["repo"]:
        return info["owner"], info["repo"]
    return None, None


def git_status_info():
    """Sammanfattning av arbetsytans git-läge för UI:t."""
    if not git_is_repo():
        return {"repo": False}
    rc, out, _ = _git(["status", "--porcelain", "--ignore-submodules=all"])
    changes = [l for l in out.splitlines() if l.strip()] if rc == 0 else []
    info = git_remote_info()
    owner, repo = (info["owner"], info["repo"]) if info else (None, None)
    provider = info.get("provider", "git") if info else "git"
    slug = info.get("slug", "") if info else ""
    if not slug and owner and repo:
        slug = f"{owner}/{repo}"

    has_token = False
    if provider == "gitlab":
        has_token = bool(setting_str("gitlab_token"))
    elif provider == "github":
        has_token = bool(setting_str("github_token"))
    else:
        has_token = bool(setting_str("gitlab_token") or setting_str("github_token"))

    return {
        "repo": True,
        "branch": git_current_branch(),
        "changed": len(changes),
        "files": [l[3:] if len(l) > 3 else l for l in changes[:50]],
        "owner": owner, "repo_name": repo,
        "slug": slug,
        "provider": provider,
        "has_token": has_token,
    }


def git_diff_text(path=None):
    args = ["diff", "--no-ext-diff", "--no-textconv", "--ignore-submodules=all"]
    if path:
        args += ["--", path]
    rc, out, err = _git(args)
    return out if rc == 0 else ("ERROR: " + err)


def git_create_branch(name):
    name = (name or "").strip()
    if not re.match(r"^[\w./-]{1,100}$", name):
        return False, "Ogiltigt grennamn"
    rc, out, err = _git(["checkout", "-b", name])
    return (rc == 0), (err or out)


def git_commit_all(message):
    message = (message or "").strip()
    if not message:
        return False, "Tomt commit-meddelande"
    if not git_is_repo():
        return False, "Arbetsytan är inte ett git-repo"
    rc, _, err = _git(["add", "-A", "--", "."])
    if rc != 0:
        return False, err
    ident = []
    rc_e, email, _ = _git(["config", "user.email"])
    if not (rc_e == 0 and email):
        ident = ["-c", "user.email=ollama-studio@localhost", "-c", "user.name=Ollama Studio"]
    rc, out, err = _git(ident + ["commit", "-m", message])
    if rc != 0:
        return False, (err or out or "commit failed")
    return True, (out or "commit ok")


def git_auth_env(token, provider="gitlab", scope=None):
    """Skapar miljövariabler för Git-autentisering via extraHeader.
    Undviker att token exponeras i URL, processargument (ps) eller sparas i .git/config."""
    if not token:
        return {}
    import base64
    if provider == "gitlab":
        # GitLab Git over HTTP kräver HTTP Basic auth ('oauth2:<token>').
        # PRIVATE-TOKEN stöds i REST API men inte i alla Git Smart HTTP-servrar.
        b64 = base64.b64encode(("oauth2:%s" % token).encode("ascii")).decode("ascii")
        headers = [
            "Authorization: Basic %s" % b64,
            "PRIVATE-TOKEN: %s" % token,
        ]
    else:  # github
        b64 = base64.b64encode(("x-access-token:%s" % token).encode("ascii")).decode("ascii")
        headers = [
            "Authorization: Basic %s" % b64,
        ]
    env = {"GIT_CONFIG_COUNT": str(len(headers))}
    for idx, hdr in enumerate(headers):
        env["GIT_CONFIG_KEY_%d" % idx] = "http.%s.extraHeader" % scope if scope else "http.extraHeader"
        env["GIT_CONFIG_VALUE_%d" % idx] = hdr
    return env


def git_push(branch=None):
    branch = (branch or git_current_branch() or "").strip()
    if not branch:
        return False, "No branch to push"
    info = git_remote_info()
    push_info = git_remote_info(push=True)
    provider = info.get("provider") if info else ""
    token = ""
    extra_env = None
    destination = "origin"

    if provider in ("github", "gitlab"):
        if (not push_info or push_info.get("host", "").lower() != info.get("host", "").lower()
                or push_info.get("port") != info.get("port")):
            return False, "Push remote host does not match the configured origin"
        slug = info.get("slug", "")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+", slug) or any(
                part in (".", "..") for part in slug.split("/")):
            return False, "Invalid remote repository path"
        scheme = "https" if provider == "github" else (info.get("gitlab_scheme") if info.get("scheme") == "ssh" else info.get("scheme"))
        if scheme not in ("http", "https"):
            return False, "Unsupported remote URL scheme"
        host = info["host"]
        if ":" in host:
            host = f"[{host}]"
        port = info.get("gitlab_port") if info.get("scheme") == "ssh" and provider == "gitlab" else info.get("port")
        if port:
            host = f"{host}:{port}"
        destination = f"{scheme}://{host}/{slug}.git"
        token = setting_str("github_token" if provider == "github" else "gitlab_token")
        if token:
            extra_env = git_auth_env(token, provider, scope=f"{scheme}://{host}/")

    rc, out, err = _git(["push", "--receive-pack=git-receive-pack", "-u", destination,
                         "HEAD:refs/heads/" + branch],
                        timeout=120, extra_env=extra_env)
    # Maskera känd token och generiska embedded credentials i URL:er (user:pass@host)
    def _sanitize(text):
        if not text:
            return ""
        if token:
            text = text.replace(token, "***")
        text = re.sub(r'://([^:@\s]+):([^@\s]+)@', r'://\1:***@', text)
        return text

    err = _sanitize(err)
    out = _sanitize(out)
    return (rc == 0), (err or out or ("pushed " + branch))

