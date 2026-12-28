"""Codex arbetsyta: path-jail, läs/skriv/sök i projektmappen, och ångra-stacken.

All disk-åtkomst i Codex går genom den här modulen. Ingenting utanför
arbetsytans rot går att nå – ws_resolve() är grinden."""
import difflib
import fnmatch
import os
import re
import stat
import threading

from ..config import code_workspace_root
from studio.logging_util import get_logger as _get_logger
_log = _get_logger(__name__)


# --------------------------------------------------------------------------
# Kodassistent – arbetsyta (jail), verktyg och agent-protokoll
# --------------------------------------------------------------------------
CODE_MAX_STEPS = 0            # 0 = obegränsat antal verktygsvarv (⚙ Inställningar)
CODE_READ_LINES = 400         # rader per read_file utan uttryckligt intervall
CODE_MAX_EDIT_BYTES = 5000000     # 5 MB – tak för edit_file/write_file
CODE_SEARCH_MAX_BYTES = 20000000  # 20 MB – search hoppar bara över absurt stora filer
CODE_SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv",
                  ".idea", ".vscode", "dist", "build", ".mypy_cache"}

_PROTECTED_DIRS = {".git"}
# Filer som får git att tolka arbetsytans rot som ett bart repo (Issue #148).
_BARE_REPO_NAMES = {"head", "config", "packed-refs", "objects", "refs"}


def _dir_has_head(dirpath):
    """Sant om katalogen redan innehåller en HEAD-fil (skiftlägesokänsligt)."""
    try:
        if os.path.lexists(os.path.join(dirpath, "HEAD")):
            return True
        if os.path.isdir(dirpath):
            return any(e.lower().rstrip(". ") == "head" for e in os.listdir(dirpath))
    except OSError:
        pass
    return False


def _ws_guard_write(full):
    """Spärr mot skrivning i skyddade kataloger som .git/ eller barta repon (Issue #58, #148, #260)."""
    root = os.path.realpath(code_workspace_root() or "")
    if not root:
        return
    rel = os.path.relpath(os.path.realpath(full), root)
    raw_parts = [p for p in rel.replace("\\", "/").split("/") if p and p != "."]
    parts = [p.lower().rstrip(". ") for p in raw_parts]
    if any(p in _PROTECTED_DIRS for p in parts):
        raise ValueError("Skrivning i .git/ är inte tillåten")
    if parts and parts[-1] == "head":
        raise ValueError("Skrivningen skulle göra arbetsytan till ett git-repo och är inte tillåten")
    if parts and parts[0] in _BARE_REPO_NAMES and not os.path.lexists(os.path.join(root, ".git")):
        raise ValueError("Skrivningen skulle göra arbetsytan till ett git-repo och är inte tillåten")
    for i, p in enumerate(parts):
        if p in _BARE_REPO_NAMES:
            parent_dir = os.path.join(root, *raw_parts[:i]) if i else root
            if _dir_has_head(parent_dir):
                raise ValueError("Skrivningen skulle göra arbetsytan till ett git-repo och är inte tillåten")


def _open_for_write(root, rel, create=True, binary=False):
    """Öppna en fil för skrivning under root utan att följa symlänkar i någon komponent (Issue #215)."""
    from .safefs import _protected_identities, is_protected
    root_real = os.path.realpath(root)
    raw = str(rel or "").replace("\\", "/")
    parts = [p for p in raw.split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        raise ValueError("Ogiltig relativ sökväg: %s" % rel)
    norm_parts = [p.lower().rstrip(". ") for p in parts]
    if any(p in _PROTECTED_DIRS for p in norm_parts):
        raise ValueError("Skrivning i .git/ är inte tillåten")
    if norm_parts[-1] == "head":
        raise ValueError("Skrivningen skulle göra arbetsytan till ett git-repo och är inte tillåten")

    mode = "wb" if binary else "w"
    fdopen_kw = {} if binary else {"encoding": "utf-8", "newline": ""}
    protected_ids = _protected_identities()

    supports_dir_fd = (
        hasattr(os, "O_DIRECTORY")
        and hasattr(os, "O_NOFOLLOW")
        and os.open in getattr(os, "supports_dir_fd", set())
    )
    if supports_dir_fd:
        cur_fd = os.open(root_real, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for part in parts[:-1]:
                try:
                    next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=cur_fd)
                except FileNotFoundError:
                    if not create:
                        raise
                    try:
                        os.mkdir(part, 0o755, dir_fd=cur_fd)
                    except FileExistsError:
                        pass
                    next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=cur_fd)
                os.close(cur_fd)
                cur_fd = next_fd
            flags = os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW | (os.O_CREAT if create else 0)
            fd = os.open(parts[-1], flags, 0o644, dir_fd=cur_fd)
        finally:
            os.close(cur_fd)
        try:
            fst = os.fstat(fd)
            if not stat.S_ISREG(fst.st_mode):
                raise OSError("Target is not a regular file")
            if (fst.st_dev, fst.st_ino) in protected_ids:
                raise ValueError("Protected file cannot be overwritten")
            return os.fdopen(fd, mode, **fdopen_kw)
        except Exception:
            os.close(fd)
            raise

    # Windows / system utan dir_fd: gå igenom komponenterna och avvisa symlänkar, verifiera fstat.
    cur_path = root_real
    for part in parts[:-1]:
        cur_path = os.path.join(cur_path, part)
        if os.path.islink(cur_path):
            raise OSError("Refusing to traverse symlink directory: %s" % part)
        if not os.path.exists(cur_path):
            if not create:
                raise FileNotFoundError(cur_path)
            os.makedirs(cur_path, exist_ok=True)
        elif not os.path.isdir(cur_path):
            raise NotADirectoryError(cur_path)
    full = os.path.join(cur_path, parts[-1])
    if os.path.islink(full):
        raise OSError("Refusing to write through symlink: %s" % parts[-1])
    if is_protected(full):
        raise ValueError("Protected file cannot be overwritten")
    pre_st = None
    try:
        pre_st = os.lstat(full)
        if not stat.S_ISREG(pre_st.st_mode):
            raise OSError("Target is not a regular file")
    except FileNotFoundError:
        pre_st = None
    flags = (os.O_WRONLY | os.O_TRUNC
             | (os.O_CREAT if create else 0)
             | getattr(os, "O_NOFOLLOW", 0)
             | (getattr(os, "O_BINARY", 0) if binary else 0))
    fd = os.open(full, flags, 0o644)
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise OSError("Target is not a regular file")
        if (fst.st_dev, fst.st_ino) in protected_ids:
            raise ValueError("Protected file cannot be overwritten")
        if pre_st is not None and (fst.st_dev, fst.st_ino) != (pre_st.st_dev, pre_st.st_ino):
            raise OSError("Target file changed during open")
        real_full = os.path.realpath(full)
        if real_full != root_real and not real_full.startswith(root_real + os.sep):
            raise ValueError("The path is outside the workspace")
        return os.fdopen(fd, mode, **fdopen_kw)
    except Exception:
        os.close(fd)
        raise


def _read_raw_nofollow(full):
    """Läs råa bytes utan att följa symlänk i sista komponenten."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(full, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("Not a regular file: %s" % full)
        with os.fdopen(fd, "rb") as f:
            fd = None
            return f.read()
    finally:
        if fd is not None:
            os.close(fd)


def ws_resolve(rel):
    """Lös en relativ sökväg till en absolut väg inom arbetsytan. Kastar ValueError
    om något ligger utanför roten (path-jail)."""
    root = code_workspace_root()
    if not root:
        raise ValueError("No workspace is configured")
    raw = (rel or "").strip()
    # Strippa eventuell enhetsbokstav på Windows (t.ex. C:\ vägar)
    if len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha():
        raw = raw[2:]
    # Strippa både framåt- och bakåtlutande snedstreck tidigt
    rel = raw.lstrip("/\\")
    full = os.path.realpath(os.path.join(root, rel))
    if full != root and not full.startswith(root + os.sep):
        raise ValueError("The path is outside the workspace")
    from .safefs import is_protected
    if is_protected(full):
        # Inställningsdatabasen och tokenfilen innehåller hemligheter (Issue #192, #219).
        raise ValueError("Protected file: %s holds Ollama Studio's secrets" % os.path.basename(full))
    return full


def _ws_rel(full):
    root = code_workspace_root() or ""
    return os.path.relpath(full, root) if root else full


def ws_list_dir(rel="."):
    full = ws_resolve(rel)
    if not os.path.isdir(full):
        raise ValueError("Inte en mapp: " + rel)
    dirs, files = [], []
    from .safefs import is_protected
    for name in sorted(os.listdir(full)):
        if name in CODE_SKIP_DIRS:
            continue
        p = os.path.join(full, name)
        if is_protected(p):
            continue
        if os.path.isdir(p):
            dirs.append(name + "/")
        else:
            try:
                files.append("%s (%d B)" % (name, os.path.getsize(p)))
            except OSError:
                files.append(name)
    return {"path": _ws_rel(full), "dirs": dirs, "files": files}


def ws_read_file(rel, start=None, end=None, window=None):
    """Läs en fil, alltid som ett radfönster med radnummer.

    Utan intervall gavs förut HELA filen tillbaka. En fil på några tusen rader
    fyller då hela modellens kontextfönster i ett enda verktygsanrop, och resten
    av körningen får inte plats. Nu läses ett fönster i taget och modellen får
    veta hur den bläddrar vidare."""
    full = ws_resolve(rel)
    if not os.path.isfile(full):
        raise ValueError("No such file: " + rel)
    win = CODE_READ_LINES if window is None else max(1, int(window))
    try:
        first = max(1, int(start)) if start else 1
    except (TypeError, ValueError):
        first = 1
    try:
        last = int(end) if end else first + win - 1
    except (TypeError, ValueError):
        last = first + win - 1
    if last < first:
        last = first
    last = min(last, first + win - 1)         # be om hur mycket som helst – vi ger ett fönster
    # Läs RADVIS: bara fönstret hamnar i minnet, så filens storlek spelar ingen roll.
    picked, total = [], 0
    with open(full, "r", encoding="utf-8", errors="replace") as f:
        for n, line in enumerate(f, 1):
            total = n
            if first <= n <= last:
                picked.append("%d\t%s" % (n, line.rstrip("\n")))
    e = min(last, total)
    body = "\n".join(picked)
    return {"path": _ws_rel(full), "start": first, "end": e, "total": total,
            "more": e < total, "content": body}


def ws_search(query, max_results=40, regex=False, ignore_case=False, glob=None):
    """Sök i arbetsytan (ren Python; hoppar över binärt/stora filer).

    Var förut bara ren delsträngssökning. En kodagent behöver mer: `regex` för
    mönster, `ignore_case`, och `glob` för att bara söka i vissa filer (t.ex.
    "*.py") – annars drunknar träfflistan och taket slår i innan rätt fil hittas."""
    root = code_workspace_root()
    if not root:
        raise ValueError("No workspace")
    q = (query or "").strip()
    if not q:
        return {"query": q, "hits": []}
    if regex:
        try:
            pat = re.compile(q, re.IGNORECASE if ignore_case else 0)
        except re.error as e:
            raise ValueError("Invalid regular expression: %s" % e)
        match = lambda line: pat.search(line) is not None      # noqa: E731
    elif ignore_case:
        low = q.lower()
        match = lambda line: low in line.lower()               # noqa: E731
    else:
        match = lambda line: q in line                         # noqa: E731
    pats = [p.strip() for p in re.split(r"[,\s]+", glob or "") if p.strip()]
    hits, scanned, skipped = [], 0, []
    from .safefs import is_safe_regular_file, open_regular_text
    root_real = os.path.realpath(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in CODE_SKIP_DIRS]
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = _ws_rel(full).replace(os.sep, "/")
            if pats and not any(fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(name, p)
                                for p in pats):
                continue
            if not is_safe_regular_file(root_real, full):
                continue                     # symlänk ut ur trädet, FIFO, enhet (Issue #136)
            try:
                if os.path.getsize(full) > CODE_SEARCH_MAX_BYTES:
                    skipped.append(rel)      # hoppa aldrig över i tysthet
                    continue
                scanned += 1
                with open_regular_text(root_real, full, errors="strict") as f:
                    for n, line in enumerate(f, 1):
                        if match(line):
                            hits.append({"path": rel, "line": n,
                                         "text": line.rstrip()[:200]})
                            if len(hits) >= max_results:
                                return {"query": q, "hits": hits, "truncated": True,
                                        "scanned": scanned, "skipped": skipped}
            except (OSError, UnicodeDecodeError):
                continue
    return {"query": q, "hits": hits, "scanned": scanned, "skipped": skipped}


def ws_tree(max_entries=500):
    """En kompakt fil-trädlista för UI:t (relativa sökvägar, mappar hoppas per CODE_SKIP_DIRS)."""
    root = code_workspace_root()
    if not root:
        return []
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in CODE_SKIP_DIRS)
        for name in sorted(filenames):
            out.append(_ws_rel(os.path.join(dirpath, name)).replace(os.sep, "/"))
            if len(out) >= max_entries:
                return out
    return out


def _closest_snippet(text, query, max_lines=6):
    """Hjälpfunktion för att hitta det närmaste textpartiet i filen när en matchning misslyckas."""
    lines = text.splitlines()
    q_lines = [q.strip() for q in query.splitlines() if q.strip()]
    if not q_lines:
        return ""
    first_q = q_lines[0].lower()
    for i, line in enumerate(lines):
        if first_q in line.lower() or (len(first_q) > 8 and difflib.SequenceMatcher(None, first_q, line.strip().lower()).ratio() > 0.65):
            start = max(0, i - 2)
            end = min(len(lines), i + max_lines)
            return "\n".join("%d\t%s" % (n + 1, lines[n]) for n in range(start, end))
    return ""


def _read_text_strict(full):
    """Läs en fil som (rådata, UTF-8-text). Kastar ValueError för icke-UTF-8 – att
    redigera den som text skulle tyst ersätta varje sådan byte med U+FFFD (Issue #155)."""
    raw = _read_raw_nofollow(full)
    try:
        return raw, raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("The file is not UTF-8 text - refusing to edit it (it would be corrupted)")


def ws_write_file(rel, content, mode="overwrite"):
    """Skriv en fil inom arbetsytan. Stödjer mode='overwrite' (standard) eller 'append'.
    Returnerar en diff. Det gamla innehållet läggs på ångra-stacken så en skrivning alltid
    går att backa (även i fria händer-läget)."""
    root = os.path.realpath(code_workspace_root() or "")
    full = ws_resolve(rel)
    _ws_guard_write(full)
    if content is None:
        raise ValueError("No content")
    is_append = str(mode or "").strip().lower() == "append"
    rel_path = os.path.relpath(full, root)
    existed = os.path.lexists(full) and not os.path.isdir(full)
    old = ""
    old_raw = None
    if existed:
        if is_append:
            old_raw, old = _read_text_strict(full)
        else:
            # Ren överskrivning: avkodningen behövs bara för diffen; ångra sparar rådata.
            old_raw = _read_raw_nofollow(full)
            old = old_raw.decode("utf-8", errors="replace")

    new_content = (old + content) if (is_append and existed) else content
    if len(new_content.encode("utf-8")) > CODE_MAX_EDIT_BYTES:
        raise ValueError("Content too large (>%d B)" % CODE_MAX_EDIT_BYTES)

    with _open_for_write(root, rel_path, create=True) as f:
        f.write(new_content)
    undo_push(rel_path, old_raw if existed else None)
    _analysis_changed(rel_path)
    return {"path": rel_path, "created": not existed,
            "mode": "append" if is_append else "overwrite",
            "diff": ws_diff(old, new_content, rel_path)}


def _replace_preserving_line_endings(text, old_text, new_text):
    """Ersätt old_text med new_text i blandade radslut utan att konvertera övriga rader (Issue #273).

    Returnerar (updated, status, count) där status är 'ok', 'none' eller 'multi'."""
    norm_old = str(old_text).replace("\r\n", "\n")
    norm_new = str(new_text if new_text is not None else "").replace("\r\n", "\n")

    def _find_matches(needle):
        if "\n" not in needle:
            pat = re.compile(re.escape(needle))
        else:
            pat = re.compile(r"\r?\n".join(re.escape(part) for part in needle.split("\n")))
        return list(pat.finditer(text))

    def _apply_match(m, repl_lf):
        matched = m.group(0)
        seps = re.findall(r"\r?\n", matched)
        if not seps or "\n" not in repl_lf:
            repl = repl_lf
        elif all(s == "\r\n" for s in seps):
            repl = repl_lf.replace("\n", "\r\n")
        elif all(s == "\n" for s in seps):
            repl = repl_lf
        else:
            new_parts = repl_lf.split("\n")
            if len(new_parts) - 1 == len(seps):
                out = [new_parts[0]]
                for sep, part in zip(seps, new_parts[1:]):
                    out.append(sep)
                    out.append(part)
                repl = "".join(out)
            else:
                repl = repl_lf
        return text[:m.start()] + repl + text[m.end():]

    matches = _find_matches(norm_old)
    if len(matches) == 1:
        return _apply_match(matches[0], norm_new), "ok", 1
    if len(matches) > 1:
        return text, "multi", len(matches)

    old_stripped = norm_old.strip()
    if old_stripped and old_stripped != norm_old:
        s_matches = _find_matches(old_stripped)
        if len(s_matches) == 1:
            return _apply_match(s_matches[0], norm_new.strip()), "ok", 1
        if len(s_matches) > 1:
            return text, "fuzzy_multi", len(s_matches)
    return text, "none", 0


def compute_edit(cur, old_text, new_text, rel=""):
    """Ren funktion: filens nya innehåll efter att old_text bytts mot new_text.

    Delas av förhandsvisningen (protocol) och skrivningen (ws_edit_file), så det
    användaren godkänner är exakt det som skrivs (Issue #145). Kastar ValueError
    om texten saknas eller inte är unik."""
    all_crlf = ("\r\n" in cur) and (cur.count("\r\n") == cur.count("\n"))
    norm_old = str(old_text).replace("\r\n", "\n")
    norm_new = str(new_text if new_text is not None else "").replace("\r\n", "\n")

    if not all_crlf and "\r\n" in cur:
        updated, status, count = _replace_preserving_line_endings(cur, old_text, new_text)
        if status == "ok":
            return updated
        if status == "fuzzy_multi":
            raise ValueError("Fuzzy match for %r occurs %d times in %s - include more surrounding lines to make it unique" % (norm_old[:40], count, rel))
        if status == "multi":
            raise ValueError("The text occurs %d times in %s - include more surrounding lines to make it unique" % (count, rel))
        snippet = _closest_snippet(cur.replace("\r\n", "\n"), norm_old)
        hint = ("\nNearest lines in the file right now:\n" + snippet) if snippet else ""
        raise ValueError("Could not find the text in %s - it must match exactly, character for character.%s" % (rel, hint))

    # Normalisera radbrytningar (helt LF eller helt CRLF)
    norm_cur = cur.replace("\r\n", "\n")
    hits = norm_cur.count(norm_old)
    match_used = norm_old
    if hits == 0:
        # Prova fuzzy whitespace-matchning (t.ex. olika indrag eller blanksteg i början/slutet)
        old_stripped = norm_old.strip()
        if old_stripped and old_stripped != norm_old:
            s_hits = norm_cur.count(old_stripped)
            if s_hits == 1:
                match_used = old_stripped
                hits = 1
                norm_new = norm_new.strip()
            elif s_hits > 1:
                raise ValueError("Fuzzy match for %r occurs %d times in %s - include more surrounding lines to make it unique" % (norm_old[:40], s_hits, rel))
        if hits == 0:
            snippet = _closest_snippet(norm_cur, norm_old)
            hint = ("\nNearest lines in the file right now:\n" + snippet) if snippet else ""
            raise ValueError("Could not find the text in %s - it must match exactly, character for character.%s" % (rel, hint))
    if hits > 1:
        raise ValueError("The text occurs %d times in %s - include more surrounding lines to make it unique" % (hits, rel))

    updated = norm_cur.replace(match_used, norm_new, 1)
    # Issue #46, #273: Bevara CRLF bara om originalfilen var helt CRLF
    if all_crlf:
        updated = updated.replace("\n", "\r\n")

    return updated


def ws_edit_file(rel, old_text, new_text):
    """Byt ut en exakt textbit i en fil – motsvarigheten till Claude Codes Edit.
    Biten måste finnas exakt EN gång (eller entydigt med fuzzy whitespace-matching);
    annars vet vi inte vilken som menades."""
    root = os.path.realpath(code_workspace_root() or "")
    full = ws_resolve(rel)
    _ws_guard_write(full)
    if not os.path.isfile(full):
        raise ValueError("No such file: " + rel)
    if os.path.getsize(full) > CODE_MAX_EDIT_BYTES:
        raise ValueError("The file is too large to edit in one pass (>%d B)" % CODE_MAX_EDIT_BYTES)
    if not old_text:
        raise ValueError("old_text saknas – ange texten som ska bytas ut")
    cur_raw, cur = _read_text_strict(full)

    updated = compute_edit(cur, old_text, new_text, rel)
    if len(updated.encode("utf-8")) > CODE_MAX_EDIT_BYTES:
        raise ValueError("Content too large (>%d B)" % CODE_MAX_EDIT_BYTES)

    rel_path = os.path.relpath(full, root)
    with _open_for_write(root, rel_path, create=False) as f:
        f.write(updated)
    undo_push(rel_path, cur_raw)
    _analysis_changed(rel_path)
    return {"path": rel_path, "created": False,
            "diff": ws_diff(cur, updated, rel_path)}


def apply_batch(text, edits):
    """Applicera batch-edits utan att skriva till disk. Returnerar (modified_text, applied_count, errors) (Issue #59)."""
    all_crlf = ("\r\n" in text) and (text.count("\r\n") == text.count("\n"))
    mixed = ("\r\n" in text) and not all_crlf
    modified = text if mixed else text.replace("\r\n", "\n")
    applied_count = 0
    errors = []

    for i, ed in enumerate(edits or []):
        if not isinstance(ed, dict):
            errors.append("edit %d: must be an object with old_text and new_text" % i)
            continue
        old = str(ed.get("old_text", ed.get("old", "")) or "").replace("\r\n", "\n")
        new = str(ed.get("new_text", ed.get("new", "")) or "").replace("\r\n", "\n")
        if not old:
            errors.append("edit %d: old_text is empty" % i)
            continue
        if mixed:
            next_mod, status, count = _replace_preserving_line_endings(modified, old, new)
            if status == "ok":
                modified = next_mod
                applied_count += 1
            elif status in ("multi", "fuzzy_multi"):
                errors.append("edit %d: the text %r occurs %d times (must be unique)" % (i, old[:40], count))
            else:
                errors.append("edit %d: could not find %r" % (i, old[:40]))
            continue
        hits = modified.count(old)
        if hits == 0:
            old_s = old.strip()
            if old_s and old_s != old and modified.count(old_s) == 1:
                modified = modified.replace(old_s, new.strip(), 1)
                applied_count += 1
                continue
            errors.append("edit %d: could not find %r" % (i, old[:40]))
            continue
        if hits > 1:
            errors.append("edit %d: the text %r occurs %d times (must be unique)" % (i, old[:40], hits))
            continue
        modified = modified.replace(old, new, 1)
        applied_count += 1
    return modified, applied_count, errors


def compute_batch(cur, edits):
    """Ren funktion: (nytt innehåll, antal ändringar) för en batch, inklusive CRLF-
    återställning. Delas av förhandsvisningen och skrivningen (Issue #201, #273)."""
    modified, applied_count, errors = apply_batch(cur, edits)
    if errors:
        raise ValueError("; ".join(errors) + (" (applied %d changes before the error)" % applied_count
                                              if applied_count else ""))
    # Issue #46, #273: Bevara CRLF bara om originalfilen var helt CRLF
    all_crlf = ("\r\n" in cur) and (cur.count("\r\n") == cur.count("\n"))
    if all_crlf:
        modified = modified.replace("\n", "\r\n")
    return modified, applied_count


def ws_edit_file_batch(rel, edits):
    """Applicera en lista med kirurgiska sök-och-ersätt ändringar [{old_text, new_text}, ...]
    i filen sekventiellt i ett enda svep (Issue #46, #58, #59)."""
    if not isinstance(edits, list) or not edits:
        raise ValueError("edits must be a non-empty list of {old_text, new_text}")
    root = os.path.realpath(code_workspace_root() or "")
    full = ws_resolve(rel)
    _ws_guard_write(full)
    if not os.path.isfile(full):
        raise ValueError("No such file: " + rel)
    cur_raw, cur = _read_text_strict(full)

    modified, applied_count = compute_batch(cur, edits)

    if len(modified.encode("utf-8")) > CODE_MAX_EDIT_BYTES:
        raise ValueError("Content too large (>%d B)" % CODE_MAX_EDIT_BYTES)

    rel_path = os.path.relpath(full, root)
    with _open_for_write(root, rel_path, create=False) as f:
        f.write(modified)
    undo_push(rel_path, cur_raw)
    _analysis_changed(rel_path)
    return {"path": rel_path, "created": False, "applied": applied_count,
            "diff": ws_diff(cur, modified, rel_path)}


# ---- Ångra: varje skrivning sparar sitt gamla innehåll ----------------------
# Fria händer-läget är bara tryggt om det går att backa. Stacken lever i minnet
# (försvinner vid omstart) och håller de senaste ändringarna.
CODE_UNDO_MAX = 50
_undo_stack = []            # [{"path": rel, "before": bytes | None}] – senaste sist (rådata, Issue #155)
_undo_lock = threading.Lock()


def _analysis_changed(rel):
    """Filen ändrades – symbolindexet och projektöversikten är inte längre sanna."""
    try:
        from .analyze import invalidate
        invalidate(code_workspace_root())
    except Exception:
        _log.debug("ignored exception", exc_info=True)
        pass


def _undo_root():
    try:
        root = code_workspace_root()
        return os.path.realpath(root) if root else ""
    except Exception:
        return ""


def undo_push(rel, before):
    # Posten minns sin arbetsyta: en headless-körning i ett annat repo får aldrig
    # ångras mot huvudarbetsytans samnamnade filer (Issue #145).
    root = _undo_root()
    try:
        real = os.path.realpath(os.path.join(root, rel)) if root else ""
    except Exception:
        real = ""
    with _undo_lock:
        # real: var filen faktiskt låg vid skrivningen – Ångra vägrar om den flyttat (Issue #188).
        _undo_stack.append({"path": rel, "before": before, "root": root, "real": real})
        del _undo_stack[:-CODE_UNDO_MAX]


def undo_clear():
    """Töm ångra-stacken. Görs när arbetsytan byts – de gamla posterna pekar då på
    filer i ett annat projekt och skulle skriva över fel saker."""
    with _undo_lock:
        del _undo_stack[:]


def undo_available(rel=None):
    root = _undo_root()
    with _undo_lock:
        mine = [it for it in _undo_stack if it.get("root", root) == root]
        if rel is None:
            return len(mine)
        return sum(1 for it in mine if it["path"] == rel)


def undo_file(rel):
    """Backa den senaste skrivningen av en fil. Returnerar (ok, meddelande)."""
    rel = (rel or "").strip()
    root = _undo_root()
    with _undo_lock:
        idx = None
        for i in range(len(_undo_stack) - 1, -1, -1):
            if _undo_stack[i]["path"] == rel and _undo_stack[i].get("root", root) == root:
                idx = i
                break
        if idx is None:
            return False, "There is nothing to undo for %s" % (rel or "(empty path)")
        item = _undo_stack.pop(idx)
    try:
        full = ws_resolve(item["path"])     # posten hör till den aktuella roten (se ovan)
        try:
            _ws_guard_write(full)
            if item.get("real") and os.path.realpath(full) != item["real"]:
                raise ValueError("The path now points somewhere else (a directory was replaced "
                                 "by a link) – refusing to undo %s" % item["path"])
        except ValueError as e:
            with _undo_lock:
                _undo_stack.append(item)
            return False, str(e)
        if item["before"] is None:
            if os.path.isfile(full) and not os.path.islink(full):
                os.remove(full)
            return True, "Removed %s again (the file did not exist before)" % item["path"]
        before = item["before"]
        if isinstance(before, str):
            before = before.encode("utf-8")
        rel_path = os.path.relpath(full, root)
        with _open_for_write(root, rel_path, create=True, binary=True) as f:
            f.write(before)
        return True, "Restored %s to the content before the change" % item["path"]
    except Exception as e:
        return False, str(e)


def ws_diff(old, new, path=""):
    """Unified diff mellan gammalt och nytt innehåll."""
    a = (old or "").split("\n")
    b = (new or "").split("\n")
    return "\n".join(difflib.unified_diff(
        a, b, fromfile="a/" + path, tofile="b/" + path, lineterm=""))


def ws_current(rel, max_bytes=None):
    """Nuvarande innehåll (eller '' om filen inte finns) – för diff mot ett förslag."""
    cap = CODE_MAX_EDIT_BYTES if max_bytes is None else max_bytes
    try:
        full = ws_resolve(rel)
    except Exception:
        _log.debug("ignored exception", exc_info=True)
        return ""
    if not os.path.isfile(full):
        return ""
    try:
        st = os.stat(full)
    except OSError:
        return ""
    if cap is not None and st.st_size > cap:
        raise ValueError("Filen är för stor (>%d B)" % cap)
    try:
        with open(full, "r", encoding="utf-8", errors="replace", newline="") as f:
            return f.read(cap + 1) if cap is not None else f.read()
    except Exception:
        _log.debug("ignored exception", exc_info=True)
        return ""
