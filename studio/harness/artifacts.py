"""Var harnessen sparar rapporter, fynd, brain och journal (Issue #185).

Aldrig i det granskade repot: ett klonat repo är opålitligt och kan committa
symlänkar som `.vulnerability-harness/journal.jsonl -> ../../../.bashrc`. Allt
sparas i stället under appens datakatalog, en katalog per granskat träd (nyckel
= sha256 av trädets realpath), så brain/journal ändå följer projektet mellan körningar."""
import hashlib
import os
import re

from .. import config


def artifact_root():
    return os.path.join(os.path.dirname(os.path.abspath(config.DB_PATH)), "harness-artifacts")


def artifact_dir(root_dir, create=True):
    real = os.path.realpath(root_dir or ".")
    key = hashlib.sha256(real.encode("utf-8", "surrogateescape")).hexdigest()[:16]
    label = re.sub(r"[^A-Za-z0-9._-]", "-", os.path.basename(real))[:40] or "root"
    path = os.path.join(artifact_root(), "%s-%s" % (label, key))
    if create:
        os.makedirs(artifact_root(), mode=0o700, exist_ok=True)
        os.makedirs(path, mode=0o700, exist_ok=True)
        os.chmod(path, 0o700)
    return path
