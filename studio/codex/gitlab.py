"""GitLab: lista dina repon, hämta hem ett, och öppna merge requests.

Stödjer såväl privata/egna GitLab-instanser (t.ex. gitlab.example.com) som gitlab.com.
Hämtade repon hamnar under OLLAMA_STUDIO_REPOS_DIR, en undermapp per repo.
"""
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from ..config import setting_str, settings_set
from . import gitops
from .gitops import (_git, git_auth_env, git_available, git_current_branch, git_is_repo,
                     git_remote_info)
from .github import (code_repos_root, local_repo_state, local_repos,
                     _rmtree_force, _update_existing_clone, _valid_branch,
                     remove_local_repo, repo_dir_name)
from studio.logging_util import get_logger as _get_logger
_log = _get_logger(__name__)

_repos_cache = {"at": 0, "items": [], "key": None}
_repos_lock = threading.Lock()


def gitlab_base_url():
    """Hämtar bas-URL för GitLab från inställningar (Issue #19, #28)."""
    raw = setting_str("gitlab_url")
    return raw.strip().rstrip("/")


def gitlab_api_url():
    """API-endpoint (v4) för GitLab."""
    return gitlab_base_url() + "/api/v4"


def parse_gitlab_target(target):
    """Tolkar ett angivet repo (antingen URL eller slug som "ägare/namn").

    Returnerar (scheme, host, slug, clean_url) eller (None, None, None, None).
    """
    raw = (target or "").strip()
    if not raw:
        return None, None, None, None

    # SSH-format: git@host:owner/repo.git
    m_ssh = re.match(r"^git@([^:]+):(.+?)(?:\.git)?/?$", raw)
    if m_ssh:
        host = m_ssh.group(1)
        slug = m_ssh.group(2).strip("/")
        base = gitlab_base_url()
        parsed_base = urllib.parse.urlparse(base) if base else None
        scheme = parsed_base.scheme if parsed_base and parsed_base.scheme else "https"
        clean_url = "%s://%s/%s.git" % (scheme, host, slug)
        return scheme, host, slug, clean_url

    # HTTP/HTTPS-format: http(s)://host/owner/repo.git
    m_http = re.match(r"^(https?)://(?:[^@]+@)?([^/]+)/(.+?)(?:\.git)?/?$", raw)
    if m_http:
        scheme = m_http.group(1)
        host = m_http.group(2)
        slug = m_http.group(3).strip("/")
        clean_url = "%s://%s/%s.git" % (scheme, host, slug)
        return scheme, host, slug, clean_url

    # Slug-format: owner/repo eller group/subgroup/repo. Kräver en konfigurerad
    # GitLab-URL med schema och värd – ingen hårdkodad reservvärd (Issue #126).
    base = gitlab_base_url()
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None, None, None, None
    scheme = parsed.scheme
    host = parsed.netloc
    slug = raw.strip("/").removesuffix(".git")
    if not re.match(r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+$", slug):
        return None, None, None, None
    clean_url = "%s://%s/%s.git" % (scheme, host, slug)
    return scheme, host, slug, clean_url


def gitlab_list_repos(limit=200, ttl=120, force=False):
    """Hämtar repon användaren har tillgång till på GitLab.

    Returnerar (lista, felmeddelande).
    """
    token = setting_str("gitlab_token")
    if not token:
        return [], "Ingen GitLab-token angiven (⚙ Inställningar)"

    base = gitlab_base_url()
    limit = max(0, int(limit))
    if not limit:
        return [], None
    cache_key = (base, hashlib.sha256(token.encode()).hexdigest(), limit)
    with _repos_lock:
        if not force and _repos_cache.get("key") == cache_key and (time.time() - _repos_cache["at"]) < ttl:
            return _repos_cache["items"], None

    data = []
    page = 1
    try:
        while len(data) < limit:
            url = (base + "/api/v4/projects?membership=true&per_page=%d&order_by=last_activity_at&page=%d"
                   % (min(100, limit), page))
            req = urllib.request.Request(url, headers={
                "PRIVATE-TOKEN": token,
                "Accept": "application/json",
                "User-Agent": "OllamaStudio"
            })
            with urllib.request.urlopen(req, timeout=15) as resp:
                batch = json.loads(resp.read().decode("utf-8", errors="replace"))
                next_page = resp.headers.get("X-Next-Page", "")
            if not isinstance(batch, list):
                break
            data.extend(batch[:limit - len(data)])
            if not next_page or not str(next_page).isdigit() or int(next_page) <= page:
                break
            page = int(next_page)
    except urllib.error.HTTPError as e:
        detail = "kontrollera att din GitLab-token har rättigheter (read_api eller api)" if e.code in (401, 403) else ""
        return [], "GitLab svarade %d%s" % (e.code, (" – " + detail) if detail else "")
    except Exception as e:
        return [], "Kunde inte nå GitLab (%s): %s" % (base, e)

    items = []
    for p in data if isinstance(data, list) else []:
        if not isinstance(p, dict) or not p.get("path_with_namespace"):
            continue
        items.append({
            "slug": p["path_with_namespace"],
            "name": p.get("name") or p["path_with_namespace"],
            "private": (p.get("visibility") != "public"),
            "branch": p.get("default_branch") or "main",
            "desc": (p.get("description") or "")[:120],
            "pushed": p.get("last_activity_at") or "",
            "http_url": p.get("http_url_to_repo") or "",
            "web_url": p.get("web_url") or "",
        })

    with _repos_lock:
        _repos_cache.update({"at": time.time(), "items": items, "key": cache_key})
    return items, None


def _same_origin(url, base):
    """Samma schema, värd och port (standardport räknas som angiven)."""
    try:
        a, b = urllib.parse.urlsplit(url), urllib.parse.urlsplit(base)
        if not (a.hostname and b.hostname) or a.scheme != b.scheme:
            return False
        default = 443 if a.scheme == "https" else 80
        return a.hostname.lower() == b.hostname.lower() and (a.port or default) == (b.port or default)
    except ValueError:
        return False


def gitlab_fetch_repo(target, branch=""):
    """Klona (eller uppdatera) ett GitLab-repo och peka arbetsytan dit.

    `target` kan vara en slug (t.ex. "grupp/projekt", kräver inställd GitLab-URL)
    eller en full URL (t.ex. "https://gitlab.example.com/grupp/projekt.git").
    Token skrivs aldrig till .git/config: vi klonar via autentiserad URL och
    återställer ren origin-URL.
    """
    scheme, host, slug, clean_url = parse_gitlab_target(target)
    if not slug:
        return False, ("Ogiltigt GitLab-repo (ange ägare/namn med GitLab-URL inställd "
                       "under ⚙ Inställningar, eller en full url)"), ""
    if host == "github.com":
        from .github import github_fetch_repo
        return github_fetch_repo(slug, branch=branch)
    if not git_available():
        return False, "git är inte installerat på servern", ""

    token = setting_str("gitlab_token")
    root = code_repos_root(create=True)
    if not root:
        return False, "Kunde inte skapa mappen för hämtade repon", ""

    target_dir = os.path.join(root, repo_dir_name(slug, host=host))
    auth_env = None
    if token and _same_origin(clean_url, gitlab_base_url()):
        # Token bara till exakt den konfigurerade GitLab-värden, och bara för den (Issue #126).
        tgt = urllib.parse.urlsplit(clean_url)
        auth_env = git_auth_env(token, "gitlab", scope="%s://%s/" % (tgt.scheme, tgt.netloc))
    branch = (branch or "").strip()

    def hide(text):
        if not token:
            return text or ""
        return (text or "").replace(token, "***")

    if os.path.isdir(os.path.join(target_dir, ".git")):
        return _update_existing_clone(target_dir, clean_url, slug, branch, auth_env, hide)
    if branch and not _valid_branch(branch, root):
        return False, "Ogiltigt grennamn: %s" % branch, ""

    args = ["clone", "--depth", "50"]
    if branch:
        args += ["--branch", branch]
    args += ["--", clean_url, target_dir]
    rc, _out, err = _git(args, timeout=600, cwd=root, extra_env=auth_env)
    if rc != 0:
        return False, "Kloningen misslyckades: " + hide(err)[:300], ""

    current = (_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=target_dir)[1] or "").strip()
    return True, "%s hämtat från GitLab (gren %s)" % (slug, current or "?"), target_dir


def gitlab_create_mr(title, body, target_branch=None, source_branch=None):
    """Öppna en merge request via GitLab REST API v4. Returnerar (ok, url_eller_fel)."""
    token = setting_str("gitlab_token")
    if not token:
        return False, "Ingen GitLab-token angiven (⚙ Inställningar)"

    info = git_remote_info()
    if not info or info.get("provider") != "gitlab" or not info.get("slug"):
        return False, "Hittar inte GitLab-repo (origin måste peka på konfigurerat GitLab-repo)"

    slug = info["slug"]
    encoded_project = urllib.parse.quote(slug, safe="")

    source_branch = (source_branch or git_current_branch() or "").strip()
    target_branch = (target_branch or setting_str("gitlab_base") or "main").strip()
    if not source_branch:
        return False, "Ingen gren att öppna Merge Request från"
    if source_branch == target_branch:
        return False, "Käll- och mål-gren är samma (%s) – skapa en ny gren först" % target_branch

    payload = json.dumps({
        "source_branch": source_branch,
        "target_branch": target_branch,
        "title": title or source_branch,
        "description": body or ""
    }).encode("utf-8")

    api = gitlab_api_url()
    url = "%s/projects/%s/merge_requests" % (api, encoded_project)
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "PRIVATE-TOKEN": token,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "OllamaStudio"
        }
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return True, data.get("web_url", "Merge Request skapad")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8")).get("message", "")
        except Exception:
            _log.debug("ignored exception", exc_info=True)
            msg = ""
        return False, "GitLab HTTP %d: %s" % (e.code, msg or "kunde inte skapa Merge Request")
    except Exception as e:
        return False, str(e)


def _normalize_gl_slug(project_slug):
    """'grupp/under/projekt' ur en slug, HTTPS-URL eller SSH-URL (Issue #194).

    En URL mot en annan värd än den konfigurerade GitLab-servern ger "" – tokenen
    skickas aldrig dit."""
    s = (project_slug or "").strip()
    if not s:
        return ""
    if "://" in s or s.startswith("git@"):
        s = s.split("/-/", 1)[0]
        _scheme, host, slug, _url = parse_gitlab_target(s)
        configured = (urllib.parse.urlsplit(gitlab_base_url() or "").hostname or "").lower()
        if not host or not configured or host.split("@")[-1].split(":")[0].lower() != configured:
            return ""
        s = slug or ""
    s = s.split("/-/", 1)[0].strip("/")
    if s.endswith(".git"):
        s = s[:-4]
    return s if re.fullmatch(r"[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)+", s) else ""


def gitlab_create_issue(title, description="", labels=None, project_slug=None):
    """Skapa ett Work Item / Issue via GitLab REST API v4. Returnerar (ok, url_eller_fel)."""
    token = setting_str("gitlab_token")
    if not token:
        return False, "Ingen GitLab-token angiven (⚙ Inställningar)"

    slug = _normalize_gl_slug(project_slug) if (project_slug or "").strip() else ""
    if (project_slug or "").strip() and not slug:
        return False, "Ogiltigt GitLab-projekt (eller en annan värd än den konfigurerade)"
    if not slug:
        info = git_remote_info()
        if not info or not info.get("slug"):
            return False, "Hittar inte GitLab-repo (origin måste peka på ett git-repo)"
        slug = info["slug"]

    encoded_project = urllib.parse.quote(slug, safe="")

    payload_dict = {
        "title": title or "Säkerhetsfynd",
        "description": description or ""
    }
    if labels:
        payload_dict["labels"] = labels if isinstance(labels, str) else ",".join(labels)

    payload = json.dumps(payload_dict).encode("utf-8")
    api = gitlab_api_url()
    url = "%s/projects/%s/issues" % (api, encoded_project)
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "PRIVATE-TOKEN": token,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "OllamaStudio"
        }
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return True, data.get("web_url", "Issue skapad")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8")).get("message", "")
        except Exception:
            _log.debug("ignored exception", exc_info=True)
            msg = ""
        return False, "GitLab HTTP %d: %s" % (e.code, msg or "kunde inte skapa issue")
    except Exception as e:
        return False, str(e)


_TEMPLATE_HEADING_RE = re.compile(
    r"^\s*(?:#{1,6}\s+.*|[-*_]{3,}|\*\*(?:title|titel)\s*:?\*\*.*|(?:title|titel)\s*:.*)$",
    re.IGNORECASE,
)
_TEMPLATE_PREFIX_RE = re.compile(
    r"^\s*(?:\*\*)?(?:description|beskrivning|location(?:\s*&\s*affected\s+code)?|"
    r"plats(?:\s*&\s*berörd\s+kod)?|problem(?:\s*&\s*[^:\n]{1,40})?|"
    r"step-by-step[^:\n]{0,40}|steg-för-steg[^:\n]{0,40}|"
    r"acceptance\s+criteria[^:\n]{0,40}|acceptanskriterier[^:\n]{0,40}|"
    r"verifiering|verification|åtgärd(?:splan)?|lösning|labels?)\s*:?(?:\*\*)?\s*",
    re.IGNORECASE,
)


def default_labels_for_title(title, default_prio="P2"):
    """Välj standardetiketter utifrån titelns prefix (Issue #331)."""
    low = str(title or "").strip().lower()
    suffix = f",{default_prio}" if default_prio else ""
    if low.startswith("[sectest"):
        return f"security,sectest{suffix}"
    if low.startswith("[sec") or low.startswith("[sa"):
        return f"security{suffix}"
    if low.startswith("[ponytail") or re.search(
        r"(\[ponytail|delete:|stdlib:|native:|reuse:|yagni:|shrink:|överarbet|förenkl|död kod|komplexitet|refactor)",
        low,
    ):
        return f"refactor,ponytail{suffix}"
    return f"security{suffix}"


def meaningful_issue_body(description):
    """Returnerar beskrivningstexten som återstår efter att tomma mallrubriker och
    `**Title:**` / `**Description:**`-etiketter har rensats bort (Issue #331)."""
    if not description:
        return ""
    kept = []
    for raw_line in str(description).splitlines():
        if _TEMPLATE_HEADING_RE.match(raw_line):
            continue
        cleaned = _TEMPLATE_PREFIX_RE.sub("", raw_line).strip()
        if cleaned:
            kept.append(cleaned)
    return "\n".join(kept).strip()


def extract_findings_from_text(text):
    """Extrahera strukturerade säkerhetsfynd ur modellens svarstext om inga TOOL create_issue anropades.
    Delar upp både markdown-rubriker (###) och numrerade listpunkter (1. **...**) i separata issues,
    men håller ihop underrubriker (Problem, Plats, Steg-för-steg, Åtgärd, Acceptans etc.) med sitt fynd.
    """
    if not text:
        return []

    # Om texten innehåller JSON (t.ex. ```json ... ``` eller ren JSON-lista)
    json_match = re.search(r'```(?:json)?\s*(\[\s*\{.*?\}\s*\])\s*```', text, re.DOTALL)
    candidate_json = json_match.group(1) if json_match else text.strip()
    if candidate_json.startswith("[") and candidate_json.endswith("]"):
        try:
            parsed = json.loads(candidate_json)
            if isinstance(parsed, list):
                res = []
                for item in parsed:
                    if isinstance(item, dict) and item.get("title"):
                        t = item["title"].strip()
                        d = (item.get("description") or "").strip()
                        if len(meaningful_issue_body(d)) < 20:
                            continue
                        l = item.get("labels") or default_labels_for_title(t, default_prio="P2")
                        res.append({"title": t, "description": d, "labels": l})
                return res
        except Exception:
            _log.debug("ignored exception", exc_info=True)
            pass

    # Underrubriker som hör till ett fynd och INTE ska brytas ut till ett nytt issue
    SUB_SECTIONS = (
        'plats', 'berörd kod', 'problem', 'säkerhetsrisk', 'risk', 'beskrivning',
        'steg', 'steg-för-steg', 'åtgärd', 'åtgärdsplan', 'lösning', 'kodexempel',
        'exempel', 'acceptans', 'acceptanskriterier', 'verifiering', 'test',
        'före', 'efter'
    )

    # Identifiera huvudsektioner (### rubriker som inte är subsektioner)
    raw_sections = [s.strip() for s in re.split(r'\n(?=#{2,4}\s+)', text) if s.strip()]
    merged_sections = []
    for sec in raw_sections:
        lines = sec.splitlines()
        if not lines:
            continue
        header = lines[0].lstrip('#').strip().lower()
        if merged_sections and any(header.startswith(sub) for sub in SUB_SECTIONS):
            # Detta är en underrubrik till föregående sektion – slå ihop!
            merged_sections[-1] += "\n\n" + sec
        else:
            merged_sections.append(sec)

    # Om en sektion innehåller flera numrerade fyndpunkter (1. [SEC] ...):
    refined = []
    for sec in merged_sections:
        numbered = [n.strip() for n in re.split(r'\n(?=\s*(?:\d+[\.\)]|[-*]\s+\*\*)\s*(?:\[|SEC|PONYTAIL))', sec) if n.strip()]
        if len(numbered) > 1:
            refined.extend(numbered)
        else:
            refined.append(sec)

    findings = []
    for item in refined:
        lines = item.splitlines()
        if not lines:
            continue
        raw_title = lines[0].lstrip('#').strip()
        cleaned_title = re.sub(r'^(?:\d+[\.\)]|[-*])\s*', '', raw_title).strip('* :')
        low = cleaned_title.lower()

        if any(low.startswith(skip) for skip in (
            'sammanfattning', 'översikt', 'slutsats', 'rekommendation',
            'metod', 'identifierade risker', 'identifierade sårbarheter', 'resultat',
            'skisser', 'plan'
        ) + SUB_SECTIONS):
            continue

        is_ponytail = bool(re.search(r'(\[ponytail|delete:|stdlib:|native:|reuse:|yagni:|shrink:|överarbet|förenkl|död kod|komplexitet|refactor)', low))
        is_security = bool(re.search(r'(\[sec|\[sa|sårbarhet|vulnerability|risk|brist|problem|\.py\b|auth|token|sql|ssrf|undantag|lagring|export|mfa)', low))
        is_finding = bool((is_ponytail or is_security or re.match(r'^\d+[\.\)]', raw_title)) and len(cleaned_title) >= 5)

        if is_finding and len(lines) > 1:
            desc = '\n'.join(lines[1:]).strip()
            if len(meaningful_issue_body(desc)) >= 20:
                if is_ponytail:
                    title_prefix = "" if cleaned_title.startswith('[') else "[PONYTAIL] "
                else:
                    title_prefix = "" if cleaned_title.startswith('[') else "[SEC] "
                final_title = f"{title_prefix}{cleaned_title}"
                default_labels = default_labels_for_title(final_title, default_prio="P2")
                findings.append({
                    "title": final_title,
                    "description": desc,
                    "labels": default_labels
                })
    return findings


def gitlab_list_issues(project_slug=None, state="opened", max_items=200, raise_on_error=False):
    """Lista issues från GitLab för ett projekt med fullt stöd för paginering."""
    token = (setting_str("gitlab_token") or os.environ.get("GITLAB_TOKEN") or "").strip()
    if not token:
        if raise_on_error:
            raise RuntimeError("No GitLab token configured")
        return []
    if (project_slug or "").strip():
        slug = _normalize_gl_slug(project_slug)     # tom = ogiltig/främmande värd → inget anrop
    else:
        info = git_remote_info()
        slug = info.get("slug") if info else ""
    if not slug:
        if raise_on_error:
            raise RuntimeError("Invalid GitLab project slug")
        return []
    encoded_project = urllib.parse.quote(slug, safe="")
    api = gitlab_api_url()
    all_issues = []
    page = 1
    truncated = False
    while len(all_issues) < max_items:
        per_page = min(100, max_items - len(all_issues))
        url = f"{api}/projects/{encoded_project}/issues?state={state}&per_page={per_page}&page={page}"
        req = urllib.request.Request(
            url,
            headers={
                "PRIVATE-TOKEN": token,
                "Accept": "application/json",
                "User-Agent": "OllamaStudio"
            }
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if not data or not isinstance(data, list):
                    break
                all_issues.extend(data)
                next_page = resp.headers.get("X-Next-Page")
                if not next_page or not str(next_page).isdigit():
                    break
                if len(all_issues) >= max_items:
                    truncated = True
                    break
                page = int(next_page)
        except Exception:
            if raise_on_error:
                raise
            _log.debug("ignored exception", exc_info=True)
            break
    if truncated and raise_on_error:
        raise RuntimeError("GitLab issue listing truncated at %d items" % max_items)
    return all_issues[:max_items]


def gitlab_comment_issue(issue_iid, note, project_slug=None):
    """Lägg till en kommentar/anteckning på ett issue i GitLab."""
    token = (setting_str("gitlab_token") or os.environ.get("GITLAB_TOKEN") or "").strip()
    if not token or not note:
        return False, "Ingen token eller anteckning"
    if (project_slug or "").strip():
        slug = _normalize_gl_slug(project_slug)     # tom = ogiltig/främmande värd → inget anrop
    else:
        info = git_remote_info()
        slug = info.get("slug") if info else ""
    if not slug:
        return False, "Inget repo-slug"
    encoded_project = urllib.parse.quote(slug, safe="")
    url = f"{gitlab_api_url()}/projects/{encoded_project}/issues/{issue_iid}/notes"
    payload = json.dumps({"body": note}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "PRIVATE-TOKEN": token,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "OllamaStudio"
        }
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status in (200, 201), "Kommentar sparad"
    except Exception as e:
        return False, str(e)


def gitlab_close_issue(issue_iid, project_slug=None):
    """Stäng ett issue i GitLab när det har åtgärdats."""
    token = (setting_str("gitlab_token") or os.environ.get("GITLAB_TOKEN") or "").strip()
    if not token:
        return False, "Ingen GitLab-token"
    if (project_slug or "").strip():
        slug = _normalize_gl_slug(project_slug)     # tom = ogiltig/främmande värd → inget anrop
    else:
        info = git_remote_info()
        slug = info.get("slug") if info else ""
    if not slug:
        return False, "Inget repo-slug"
    encoded_project = urllib.parse.quote(slug, safe="")
    url = f"{gitlab_api_url()}/projects/{encoded_project}/issues/{issue_iid}?state_event=close"
    req = urllib.request.Request(
        url,
        data=b"",
        method="PUT",
        headers={
            "PRIVATE-TOKEN": token,
            "Accept": "application/json",
            "User-Agent": "OllamaStudio"
        }
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status in (200, 201), "Stängd"
    except Exception as e:
        return False, str(e)




