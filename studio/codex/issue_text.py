"""Sanitering av LLM-genererade issue-texter för GitHub och GitLab (Issue #239)."""
import re

VALID_SEVERITIES = ("critical", "high", "medium", "low", "info")


def normalize_severity(sev, default="medium"):
    """Normalisera allvarlighetsgrad till en giltig etikett."""
    s = str(sev or "").strip().lower()
    return s if s in VALID_SEVERITIES else default


def fence_for(text):
    """Returnera ett backtick-stängsel längre än alla backtick-följder i texten."""
    n = max([len(m) for m in re.findall(r"`+", str(text or ""))] + [2]) + 1
    return "`" * max(3, n)


def safe_issue_markdown(text, cap=60000):
    """Neutralisera GitLab quick actions, @-omnämnanden och begränsa textlängden."""
    s = str(text or "")
    s = re.sub(r"(?m)^(\s*)/", "\\1\u200b/", s)
    s = re.sub(r"@(?=[A-Za-z0-9_-])", "@\u200b", s)
    if cap and len(s) > cap:
        s = s[:cap] + "\n\n…(trunkerat)"
    return s
