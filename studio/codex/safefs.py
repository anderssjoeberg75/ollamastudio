"""Läs filer i ett träd utan att följa symlänkar ut ur det (Issue #136, #151).

Klonade repon kan innehålla symlänkar till t.ex. ~/.ssh eller /proc/self/environ,
och en FIFO med ett källkodsnamn får en vanlig open() att hänga för alltid."""
import os
import stat


def protected_paths():
    """Filer med hemligheter i klartext: inställningsdatabasen (med SQLite-sidofiler) och
    den genererade åtkomsttokenen. Läses vid varje anrop – DB_PATH kan ändras (Issue #192)."""
    from .. import config
    db = os.path.realpath(config.DB_PATH)
    token = os.path.realpath(os.path.join(os.path.dirname(config.DB_PATH), ".ollama_studio_token"))
    return {db, db + "-journal", db + "-wal", db + "-shm", token}


def _protected_identities(paths=None):
    """(st_dev, st_ino) för befintliga skyddade filer – fångar hårdlänkar och skiftläge (Issue #219)."""
    ids = set()
    for p in (protected_paths() if paths is None else paths):
        try:
            st = os.stat(p)
            ids.add((st.st_dev, st.st_ino))
        except OSError:
            pass
    return ids


def is_protected(path):
    try:
        paths = protected_paths()
        real = os.path.realpath(path)
        if real in paths:
            return True
        norm_real = os.path.normcase(real)
        if any(os.path.normcase(p) == norm_real for p in paths):
            return True
        ids = _protected_identities(paths)
        if ids:
            for stat_fn in (os.stat, os.lstat):
                try:
                    st = stat_fn(path)
                    if (st.st_dev, st.st_ino) in ids:
                        return True
                except OSError:
                    pass
        return False
    except Exception:
        return True


def is_safe_regular_file(root_real, full):
    """Sant för en vanlig fil (inte symlänk, FIFO, enhet) som ligger inom root_real."""
    try:
        st = os.lstat(full)
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode):
        return False
    if is_protected(full):
        return False
    real = os.path.realpath(full)
    try:
        return os.path.commonpath([root_real, real]) == root_real
    except ValueError:
        return False


def open_regular_text(root_real, full, errors="replace"):
    """Öppna en säker vanlig fil som text. Kastar OSError för allt annat.

    Kontrollen görs igen på den öppnade filen (O_NOFOLLOW + fstat), så att en fil
    som byts ut mellan insamling och läsning inte kan smita igenom."""
    if not is_safe_regular_file(root_real, full):
        raise OSError("not a regular file inside the tree: %s" % full)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(full, flags)
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise OSError("not a regular file: %s" % full)
        if (fst.st_dev, fst.st_ino) in _protected_identities():
            raise OSError("protected file: %s" % full)
        return os.fdopen(fd, "r", encoding="utf-8", errors=errors)
    except Exception:
        os.close(fd)
        raise
