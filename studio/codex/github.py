"""GitHub: lista dina repon, hämta hem ett, och öppna pull requests.

Hämtade repon hamnar under OLLAMA_STUDIO_REPOS_DIR, en undermapp per repo."""
import json
import os
import re
import shutil
import stat
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from ..config import code_workspace_root, setting_str, settings_set
from . import gitops
from .gitops import (_git, git_available, git_current_branch, git_is_repo,
                     git_remote_slug)
from studio.logging_util import get_logger as _get_logger
_log = _get_logger(__name__)


GITHUB_API = "https://api.github.com"


# --------------------------------------------------------------------------
# Hämta ett GitHub-repo och gör det till arbetsyta. Alternativet till att
# själv skapa mappar på servern: välj repo i en lista, koden klonas ner och
# Codex pekas om dit. Commit/push/PR sköts sedan av funktionerna ovan.
# --------------------------------------------------------------------------
GITHUB_API = "https://api.github.com"
_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
_NEXT_LINK_RE = re.compile(r'<([^>]+)>\s*;\s*rel="next"')
_repos_cache = {"at": 0, "items": [], "token": ""}
_repos_lock = threading.Lock()


def code_repos_root(create=False):
    """Mappen där hämtade repon hamnar (en undermapp per repo)."""
    raw = setting_str("code_repos_dir")
    path = os.path.expanduser(raw) if raw else os.path.join(
        os.path.expanduser("~"), "ollama-studio-repos")
    try:
        path = os.path.realpath(path)
    except Exception:
        _log.debug("ignored exception", exc_info=True)
        return None
    if create:
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            return None
    return path


_GH_URL_RE = re.compile(r"^(?:https?://(?:www\.)?github\.com/|git@github\.com:)(.*)$", re.IGNORECASE)


def _normalize_gh_slug(slug_or_url):
    """Normaliserar full GitHub-URL eller slug till 'ägare/repo' (Issue #57).

    GitHub-URL:er kan ha mer sökväg efter repot (/tree/main, /issues/5) – då
    gäller de två första segmenten. En slug utan URL behåller alla segment så
    att GitLab-undergrupper (grupp/under/projekt) inte kortas och krockar.
    """
    val = (slug_or_url or "").strip()
    if not val:
        return ""
    m = _GH_URL_RE.match(val)
    parts = [p for p in (m.group(1) if m else val).split("/") if p]
    if m:
        parts = parts[:2]
    if parts:
        parts[-1] = parts[-1].removesuffix(".git")
    return "/".join(parts)


def repo_dir_name(slug, host="github.com"):
    """Entydigt mappnamn för ett repo inklusive host och hash mot kollisioner (Issue #55)."""
    norm_slug = _normalize_gh_slug(slug)
    parts = [p for p in norm_slug.strip("/").split("/") if p]
    if host.lower() in ("github.com", "github") and len(parts) == 2:
        # Bakåtkompatibel standard för GitHub owner/repo: owner__name
        safe = "%s__%s" % (re.sub(r"[^A-Za-z0-9._-]", "-", parts[0]),
                           re.sub(r"[^A-Za-z0-9._-]", "-", parts[1]))
        return safe
    # För subgroups (GitLab) eller andra hosts: undvik kollisioner med hash
    safe = re.sub(r"[^A-Za-z0-9._-]", "-", norm_slug.replace("/", "__"))
    import hashlib
    h = hashlib.sha1(f"{host.lower()}/{norm_slug.lower()}".encode()).hexdigest()[:8]
    return f"{safe}__{h}"


def github_list_repos(limit=200, ttl=120, force=False):
    """Repon användaren har tillgång till (publika + privata), nyast uppdaterade först.

    Returnerar (lista, felmeddelande). Kort cache per token – listan används i
    en rullmeny som kan öppnas ofta.
    """
    token = setting_str("github_token")
    if not token:
        return [], "Ingen GitHub-token angiven (⚙ Inställningar)"
    with _repos_lock:
        if (not force and _repos_cache.get("token") == token
                and _repos_cache["items"] and (time.time() - _repos_cache["at"]) < ttl):
            return _repos_cache["items"], None
    cap = max(1, int(limit))
    per_page = max(1, min(100, cap))
    next_url = (GITHUB_API + "/user/repos?per_page=%d&visibility=all&sort=pushed&affiliation="
                "owner,collaborator,organization_member" % per_page)
    items = []
    while next_url and len(items) < cap:
        req = urllib.request.Request(next_url, headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "OllamaStudio"})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                hdrs = getattr(resp, "headers", None) or {}
                link_hdr = hdrs.get("Link") or hdrs.get("link") or ""
        except urllib.error.HTTPError as e:
            detail = "kontrollera att token har rättigheten repo" if e.code in (401, 403) else ""
            return [], "GitHub svarade %d%s" % (e.code, (" – " + detail) if detail else "")
        except Exception as e:
            return [], "Kunde inte nå GitHub: %s" % e
        for r in data if isinstance(data, list) else []:
            if not isinstance(r, dict) or not r.get("full_name"):
                continue
            items.append({
                "slug": r["full_name"],
                "private": bool(r.get("private")),
                "branch": r.get("default_branch") or "main",
                "desc": (r.get("description") or "")[:120],
                "pushed": r.get("pushed_at") or "",
            })
            if len(items) >= cap:
                break
        m = _NEXT_LINK_RE.search(link_hdr if isinstance(link_hdr, str) else "")
        cand = m.group(1) if m else ""
        next_url = cand if cand.startswith(GITHUB_API + "/") else ""
    with _repos_lock:
        _repos_cache.update({"at": time.time(), "items": items, "token": token})
    return items, None


def _norm_remote(url):
    u = (url or "").strip().rstrip("/")
    if u.endswith(".git"):
        u = u[:-4]
    try:
        p = urllib.parse.urlsplit(u)
        if p.scheme and p.hostname:
            port = p.port
            netloc = p.hostname.lower() + (":%d" % port if port else "")
            return "%s://%s%s" % (p.scheme.lower(), netloc, p.path)
    except ValueError:
        pass
    return u


def _valid_branch(branch, cwd):
    """Ett grennamn, aldrig en flagga (Issue #134)."""
    if not branch or branch.startswith("-"):
        return False
    return _git(["check-ref-format", "--branch", branch], cwd=cwd)[0] == 0


def _update_existing_clone(target, clean_url, slug, branch, auth_env, hide, fetch_source=None):
    """Uppdatera en befintlig klon utan att röra fel gren eller fel repo.

    Returnerar (ok, meddelande, sökväg). Rör aldrig en katalog vars origin pekar
    på ett annat repo (Issue #135), byter aldrig gren över osparade ändringar och
    snabbspolar bara grenen mot sin egen origin-gren (Issue #134)."""
    branch = (branch or "").strip()
    if branch and not _valid_branch(branch, target):
        return False, "Ogiltigt grennamn: %s" % branch, target
    cur_origin = (_git(["remote", "get-url", "origin"], cwd=target)[1] or "").strip()
    if not cur_origin:
        _git(["remote", "add", "origin", clean_url], cwd=target)
    elif _norm_remote(cur_origin) != _norm_remote(clean_url):
        return False, ("Katalogen %s tillhör ett annat repo (%s) – inget ändrades"
                       % (target, hide(cur_origin))), target

    current = (_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=target)[1] or "").strip()
    want = branch or (current if current != "HEAD" else "")
    fetch = ["fetch", fetch_source or "origin", "--prune"]
    if want:
        fetch.append("+refs/heads/%s:refs/remotes/origin/%s" % (want, want))
    rc, _out, err = _git(fetch, timeout=180, cwd=target, extra_env=auth_env)
    if rc != 0:
        return False, "Kunde inte hämta uppdateringar: " + hide(err)[:300], target

    dirty = bool((_git(["status", "--porcelain"], cwd=target)[1] or "").strip())
    if dirty:
        if branch and branch != current:
            return False, ("Osparade ändringar i %s – bytte inte till grenen %s"
                           % (current or "?", branch)), target
        return True, ("%s hämtat – dina osparade ändringar i %s är kvar"
                      % (slug, current or "?")), target

    if branch and branch != current:
        has_local = _git(["rev-parse", "--verify", "--quiet", "refs/heads/" + branch], cwd=target)[0] == 0
        args = (["checkout", branch, "--"] if has_local
                else ["checkout", "-b", branch, "refs/remotes/origin/" + branch, "--"])
        rc, _out, err = _git(args, timeout=60, cwd=target)
        if rc != 0:
            return False, "Kunde inte byta till grenen %s: %s" % (branch, hide(err)[:300]), target
        current = branch

    rc = 1
    if want:
        rc = _git(["merge", "--ff-only", "refs/remotes/origin/" + want], timeout=60, cwd=target)[0]
    note = ("uppdaterad" if rc == 0
            else "hämtat (grenen %s ligger före/isär – inget slogs ihop)" % (current or "?"))
    return True, "%s %s (gren %s)" % (slug, note, current or "?"), target


def _clone_source(owner, name):
    """Var koden hämtas ifrån (testerna pekar om den till ett lokalt repo)."""
    return "https://github.com/%s/%s.git" % (owner, name)


def github_fetch_repo(slug, branch=""):
    """Klona (eller uppdatera) ett repo och peka arbetsytan dit.

    Returnerar (ok, meddelande, sökväg). Token skrivs aldrig till .git/config:
    vi klonar via en autentiserad URL och sätter sedan tillbaka en ren origin,
    precis som git_push() gör vid pushen.
    """
    raw = (slug or "").strip().strip("/")
    if "://" in raw or raw.startswith("git@"):
        if not _GH_URL_RE.match(raw):
            return False, "Ogiltig GitHub-URL (bara github.com stöds)", ""
        slug = _normalize_gh_slug(raw)
    else:
        slug = raw[:-4] if raw.endswith(".git") else raw
    if not _SLUG_RE.match(slug):
        return False, "Ogiltigt repo-namn (väntar ägare/namn)", ""
    if not git_available():
        return False, "git är inte installerat på servern", ""
    token = setting_str("github_token")
    if not token:
        return False, "Ingen GitHub-token angiven (⚙ Inställningar)", ""
    root = code_repos_root(create=True)
    if not root:
        return False, "Kunde inte skapa mappen för hämtade repon", ""

    owner, _, name = slug.partition("/")
    clean_url = "https://github.com/%s/%s.git" % (owner, name)
    target = os.path.join(root, repo_dir_name(slug, host="github.com"))
    auth_env = gitops.git_auth_env(token, "github", scope="https://github.com/") if token else None
    branch = (branch or "").strip()

    def hide(text):
        return (text or "").replace(token, "***")

    if os.path.isdir(os.path.join(target, ".git")):
        return _update_existing_clone(target, clean_url, slug, branch, auth_env, hide,
                                      fetch_source=_clone_source(owner, name))
    if branch and not _valid_branch(branch, root):
        return False, "Ogiltigt grennamn: %s" % branch, ""
    clone_source = _clone_source(owner, name)

    args = ["clone", "--depth", "50"]
    if branch:
        args += ["--branch", branch]
    args += ["--", clone_source, target]
    rc, _out, err = _git(args, timeout=600, cwd=root, extra_env=auth_env)
    if rc != 0:
        return False, "Kloningen misslyckades: " + hide(err)[:300], ""
    _git(["remote", "set-url", "origin", clean_url], cwd=target)
    current = (_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=target)[1] or "").strip()
    return True, "%s hämtat (gren %s)" % (slug, current or "?"), target


def local_repo_state(path):
    """Osparade ändringar och opushade commits i ett hämtat repo.

    Används för varningen innan man raderar: siffrorna säger exakt vad som
    försvinner. `ahead` är None när grenen inte finns på origin (då är allt
    lokalt arbete opushat).
    """
    if not os.path.isdir(os.path.join(path, ".git")):
        return {"repo": False}
    branch = (_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=path)[1] or "").strip()
    dirty = [l for l in (_git(["status", "--porcelain"], cwd=path)[1] or "").splitlines()
             if l.strip()]
    ahead = None
    if branch:
        rc, out, _err = _git(["rev-list", "--count", "origin/%s..HEAD" % branch], cwd=path)
        if rc == 0 and out.strip().isdigit():
            ahead = int(out.strip())
    return {"repo": True, "branch": branch, "dirty": len(dirty), "ahead": ahead}


def local_repos():
    """Repon som redan är hämtade till servern, med deras git-läge."""
    root = code_repos_root()
    out = []
    if not root or not os.path.isdir(root):
        return out
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return out
    for name in names:
        path = os.path.join(root, name)
        if not os.path.isdir(os.path.join(path, ".git")):
            continue
        owner, _, repo = name.partition("__")
        state = local_repo_state(path)
        state.update({"slug": "%s/%s" % (owner, repo) if repo else name, "path": path})
        out.append(state)
    return out


def _rmtree_force(path):
    """Radera en mapp. Returnerar None vid lyckat, annars felet.

    Git-objekt är skrivskyddade. På vissa system (och alltid på Windows) stoppar
    det shutil.rmtree, så vid fel tar vi bort skrivskyddet och försöker igen.
    """
    try:
        shutil.rmtree(path)
        return None
    except OSError as first:
        try:
            for root, dirs, files in os.walk(path):
                for name in dirs + files:
                    try:
                        os.chmod(os.path.join(root, name), 0o700)
                    except OSError:
                        pass
            try:
                os.chmod(path, 0o700)
            except OSError:
                pass
            shutil.rmtree(path)
            return None
        except OSError as second:
            return second or first


def remove_local_repo(slug):
    """Radera ett hämtat repo från disken. Returnerar (ok, meddelande).

    Raderar bara inuti mappen för hämtade repon – aldrig en arbetsyta som
    användaren pekat ut själv, och aldrig något utanför den roten.
    """
    slug = (slug or "").strip().strip("/")
    if not _SLUG_RE.match(slug):
        return False, "Ogiltigt repo-namn (väntar ägare/namn)"
    root = code_repos_root()
    if not root:
        return False, "Ingen mapp för hämtade repon"
    target = os.path.realpath(os.path.join(root, repo_dir_name(slug)))
    if not target.startswith(os.path.realpath(root) + os.sep):
        return False, "Sökvägen ligger utanför mappen för hämtade repon"
    if not os.path.isdir(target):
        return False, "%s är inte hämtat" % slug
    if not os.path.isdir(os.path.join(target, ".git")):
        return False, "Mappen ser inte ut som ett git-repo – raderar inget"
    error = _rmtree_force(target)
    if error is not None:
        return False, "Kunde inte radera %s: %s" % (target, error)
    if os.path.exists(target):
        # Säg aldrig "borttaget" om mappen finns kvar – då letar man på fel ställe.
        return False, ("Mappen finns kvar efter raderingsförsöket: %s "
                       "(kontrollera rättigheterna för användaren som kör servern)" % target)
    # Pekade arbetsytan hit? Släpp den, annars hamnar Codex i ett spöke.
    if os.path.realpath(setting_str("code_workspace") or "") == target:
        settings_set({"code_workspace": ""})
    return True, "%s borttaget från servern" % slug


def github_create_pr(title, body, base=None, head=None):
    """Öppna en pull request via GitHub REST. Returnerar (ok, url_eller_fel)."""
    token = setting_str("github_token")
    if not token:
        return False, "Ingen GitHub-token angiven (⚙ Inställningar)"
    owner, repo = git_remote_slug()
    if not (owner and repo):
        return False, "Hittar inte GitHub-repo (origin måste peka på github.com)"
    head = (head or git_current_branch() or "").strip()
    base = (base or setting_str("github_base") or "main").strip()
    if not head:
        return False, "Ingen gren (head) att öppna PR från"
    if head == base:
        return False, "Head- och bas-gren är samma (%s) – skapa en ny gren först" % base
    payload = json.dumps({"title": title or head, "head": head, "base": base,
                          "body": body or ""}).encode("utf-8")
    req = urllib.request.Request(
        "https://api.github.com/repos/%s/%s/pulls" % (owner, repo),
        data=payload, method="POST",
        headers={"Authorization": "Bearer " + token,
                 "Accept": "application/vnd.github+json",
                 "User-Agent": "OllamaStudio",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return True, data.get("html_url", "PR skapad")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8")).get("message", "")
        except Exception:
            _log.debug("ignored exception", exc_info=True)
            msg = ""
        return False, "GitHub HTTP %d: %s" % (e.code, msg or "kunde inte skapa PR")
    except Exception as e:
        return False, str(e)


def github_create_issue(title, description="", labels=None, project_slug=None):
    """Skapa ett Issue via GitHub REST API v3/v4. Returnerar (ok, url_eller_fel)."""
    token = setting_str("github_token") or os.environ.get("GITHUB_TOKEN", "")
    if not token:
        return False, "Ingen GitHub-token angiven (⚙ Inställningar)"

    slug = _normalize_gh_slug(project_slug)
    if not slug:
        owner, repo = git_remote_slug()
        if owner and repo:
            slug = f"{owner}/{repo}"
    if not slug:
        return False, "Hittar inte GitHub-repo (origin måste peka på ett GitHub-repo)"

    if not _SLUG_RE.match(slug):
        return False, f"Ogiltigt GitHub-repo format: {slug}"

    owner, repo = slug.split("/", 1)
    payload_dict = {
        "title": title or "Säkerhetsfynd",
        "body": description or ""
    }
    if labels:
        if isinstance(labels, str):
            payload_dict["labels"] = [l.strip() for l in labels.split(",") if l.strip()]
        elif isinstance(labels, list):
            payload_dict["labels"] = labels

    payload = json.dumps(payload_dict).encode("utf-8")
    url = f"{GITHUB_API}/repos/{owner}/{repo}/issues"
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "OllamaStudio"
        }
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return True, data.get("html_url", "Issue skapad")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8")).get("message", "")
        except Exception:
            _log.debug("ignored exception", exc_info=True)
            msg = ""
        return False, f"GitHub HTTP {e.code}: {msg or 'kunde inte skapa Issue'}"
    except Exception as e:
        return False, str(e)


def github_list_issues(project_slug=None, state="open", max_items=200, raise_on_error=False):
    """Lista issues från GitHub för ett repo med stöd för paginering."""
    token = setting_str("github_token") or os.environ.get("GITHUB_TOKEN", "")
    if not token:
        if raise_on_error:
            raise RuntimeError("No GitHub token configured")
        return []

    slug = _normalize_gh_slug(project_slug)
    if not slug:
        owner, repo = git_remote_slug()
        if owner and repo:
            slug = f"{owner}/{repo}"
    if not slug or "/" not in slug:
        if raise_on_error:
            raise RuntimeError("Invalid GitHub repository slug")
        return []

    owner, repo = slug.split("/", 1)
    all_issues = []
    page = 1
    per_page = min(100, max_items)
    truncated = False
    while len(all_issues) < max_items:
        url = f"{GITHUB_API}/repos/{owner}/{repo}/issues?state={state}&per_page={per_page}&page={page}"
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/vnd.github+json",
                "User-Agent": "OllamaStudio"
            }
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if not data or not isinstance(data, list):
                break
            for item in data:
                # Filtrera bort PRs då GitHub API listar PRs som issues också
                if "pull_request" in item:
                    continue
                all_issues.append({
                    "id": item.get("id"),
                    "iid": item.get("number"),
                    "title": item.get("title", ""),
                    "description": item.get("body", "") or "",
                    "web_url": item.get("html_url", ""),
                    "labels": [lbl.get("name") if isinstance(lbl, dict) else str(lbl) for lbl in item.get("labels", [])],
                    "state": item.get("state", "open"),
                    "author": (item.get("user") or {}).get("login", "") if isinstance(item.get("user"), dict) else "",
                })
            if len(data) < per_page:
                break
            if len(all_issues) >= max_items:
                truncated = True
                break
            page += 1
        except Exception:
            if raise_on_error:
                raise
            _log.debug("ignored exception", exc_info=True)
            break
    if truncated and raise_on_error:
        raise RuntimeError("GitHub issue listing truncated at %d items" % max_items)
    return all_issues[:max_items]


def github_comment_issue(issue_number, note, project_slug=None):
    """Lägg till en kommentar på ett issue i GitHub."""
    token = setting_str("github_token") or os.environ.get("GITHUB_TOKEN", "")
    if not token or not note:
        return False, "Ingen token eller anteckning"

    slug = _normalize_gh_slug(project_slug)
    if not slug:
        owner, repo = git_remote_slug()
        if owner and repo:
            slug = f"{owner}/{repo}"
    if not slug or "/" not in slug:
        return False, "Inget repo-slug"

    owner, repo = slug.split("/", 1)
    url = f"{GITHUB_API}/repos/{owner}/{repo}/issues/{issue_number}/comments"
    payload = json.dumps({"body": note}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "OllamaStudio"
        }
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status in (200, 201), "Kommentar sparad"
    except Exception as e:
        return False, str(e)


def github_close_issue(issue_number, project_slug=None):
    """Stäng ett issue i GitHub när det har åtgärdats."""
    token = setting_str("github_token") or os.environ.get("GITHUB_TOKEN", "")
    if not token:
        return False, "Ingen GitHub-token"

    slug = _normalize_gh_slug(project_slug)
    if not slug:
        owner, repo = git_remote_slug()
        if owner and repo:
            slug = f"{owner}/{repo}"
    if not slug or "/" not in slug:
        return False, "Inget repo-slug"

    owner, repo = slug.split("/", 1)
    url = f"{GITHUB_API}/repos/{owner}/{repo}/issues/{issue_number}"
    payload = json.dumps({"state": "closed"}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="PATCH",
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "OllamaStudio"
        }
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status in (200, 201), "Stängd"
    except Exception as e:
        return False, str(e)
