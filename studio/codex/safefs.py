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


def is_protected(path):
    try:
        return os.path.realpath(path) in protected_paths()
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
    real = os.path.realpath(full)
    if real in protected_paths():
        return False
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
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("not a regular file: %s" % full)
        return os.fdopen(fd, "r", encoding="utf-8", errors=errors)
    except Exception:
        os.close(fd)
        raise
