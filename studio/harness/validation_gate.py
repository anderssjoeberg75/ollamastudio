"""Never-Submit Filter & 7-Question Validation Gate (Issue #91).

Inspirerad av pentest-agents (rules/never-submit.md & rules/hunting.md).
Filtrerar deterministiskt bort ihåliga, teoretiska och icke-utnyttjbara fynd
innan eller under VVS-fasen, och genomför Rule 0 / 7-Question Gate-bedömning.
"""

import re
from typing import Dict, Any, Tuple, Optional

# Kända "Never-Submit"-mönster (om de inte ingår i en bevisad exploateringskedja)
NEVER_SUBMIT_PATTERNS = [
    (r"\bmissing\s+((security\s+)?headers?|(the\s+)?(x-frame-options|csp|hsts|strict-transport-security|content-security-policy)\b)",
     "Missing security headers without demonstrable exploitation PoC"),
    (r"\b(missing\s+(spf|dkim|dmarc))\b",
     "Email authentication record omission (SPF/DKIM/DMARC)"),
    (r"\b(graphql\s+introspection(\s+enabled)?)\b",
     "GraphQL introspection alone without unauthorized mutation or auth bypass"),
    (r"\b(banner\s+disclosure|server\s+version\s+leak(age)?|software\s+version\s+disclosure)\b",
     "Version or banner disclosure without direct CVE exploitation proof"),
    (r"\b(self-xss|self\s+xss)\b",
     "Self-XSS without social engineering or CSRF chain"),
    (r"\b(open\s+redirect)\b",
     "Open redirect alone without credential/token leak or OAuth account takeover chain"),
    (r"\b(cors\s+wildcard|permissive\s+cors)\b",
     "Permissive CORS without credentialed data exfiltration PoC"),
    (r"\b(logout\s+csrf)\b",
     "Logout CSRF without state manipulation impact"),
    (r"\b(rate\s+limit(ing)?(\s+missing|\s+bypass)?)\b",
     "Rate limiting deficiency on non-financial/non-auth endpoints"),
    (r"\b(cookie\s+flags?|missing\s+httponly|missing\s+secure\s+flag)\b",
     "Missing cookie flags alone without token theft or session takeover"),
    (r"\b(internal\s+ip(\s+disclosure)?|private\s+ip\s+in\s+error)\b",
     "Internal IP address in error message without direct SSRF/pivot capability"),
    (r"\b(oidc\s+discovery|well-known/openid-configuration)\b",
     "Public discovery endpoint (OIDC/OAuth .well-known) is public by specification"),
]


def _poc_text(value):
    if isinstance(value, (list, tuple)):
        value = "\n".join(map(str, value))
    return str(value or "").strip()


# Verkliga injektions-/åtkomstklasser filtreras aldrig bort av Never-Submit (Issue #157).
_NEVER_FILTER_CWES = {"79", "89", "78", "22", "918"}

# Mönster som bara får skickas in som del av en bevisad kedja.
_CHAIN_REQUIRED = ("redirect", "headers", "banner", "self-xss")


def check_never_submit(candidate: Dict[str, Any], defer_chainable: bool = False) -> Tuple[bool, Optional[str]]:
    """Kontrollerar om ett fynd matchar Never-Submit-listan och saknar bevisad kedja.

    Mönstren matchas mot titel och CWE – inte mot den fria problemtexten, där en riktig
    XSS kan nämna "no Content-Security-Policy". Med defer_chainable=True avvisas
    kedjeberoende fynd inte här: de märks med pending_never_submit och avgörs efter
    att kedjorna byggts (Issue #157).

    Returnerar (is_never_submit, reason).
    """
    if candidate.get("is_chained") or candidate.get("chain"):
        return False, None

    if set(re.findall(r"CWE[-_ ]?(\d+)", str(candidate.get("cwe") or ""), re.IGNORECASE)) & _NEVER_FILTER_CWES:
        return False, None

    text_to_check = f"{candidate.get('title', '')} {candidate.get('cwe', '')}".lower()

    for pattern, reason in NEVER_SUBMIT_PATTERNS:
        if re.search(pattern, text_to_check, re.IGNORECASE):
            if any(k in pattern for k in _CHAIN_REQUIRED):
                if defer_chainable:
                    candidate["pending_never_submit"] = reason
                    return False, None
                return True, reason
            poc = _poc_text(candidate.get("poc")).lower()
            problem = str(candidate.get("problem", "") or "").lower()
            if not poc or poc in ("n/a", "none") or "theoretical" in text_to_check or "theoretical" in problem:
                return True, reason

    return False, None


def _score(candidate, key):
    """Läs en VVS-poäng: vvs_validation först, sedan kandidaten, standard 1.0.
    Oläsbart värde räknas som 0.0 – grinden fallerar stängd (Issue #157)."""
    v = candidate.get("vvs_validation")
    v = v if isinstance(v, dict) else {}
    raw = v.get(key, candidate.get(key, 1.0))
    if isinstance(raw, bool):
        return 0.0
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 0.0


def evaluate_7question_gate(candidate: Dict[str, Any], code_context: str = "") -> Tuple[bool, str, Dict[str, bool]]:
    """Kör 7-Question Validation Gate (Rule 0 / First-NO-Kills).
    
    Frågor:
    Q1: Finns en direkt attackyta (tillgänglig endpoint/input)?
    Q2: Kan detta utnyttjas av en angripare UTAN orimliga förutsättningar?
    Q3: Orsakar sårbarheten påvisbar skada (dataexfiltrering, manipulation, RCE, auth-bypass)?
    Q4: Saknas sanitering/kontroll i den faktiska källkoden?
    Q5: Är detta inte bara en stil- eller best-practice-avvikelse?
    Q6: Är målresursen/filen aktiv och inte död/oanvänd kod?
    Q7: Kan en konkret fungerande PoC/payload formuleras?

    Returnerar (passed, verdict_summary, answers).
    """
    title = str(candidate.get("title", ""))
    problem = str(candidate.get("problem", ""))
    comb = f"{title} {problem}".lower()
    
    answers = {}
    first_fail = None

    # Q1: Entrypoint
    answers["Q1_has_entrypoint"] = _score(candidate, "direct_entrypoint") >= 0.3
    if not answers["Q1_has_entrypoint"] and first_fail is None:
        first_fail = "Gate Fail [Q1]: No reachable entrypoint or input vector identified."

    # Q2: Preconditions
    theoretical_phrases = ["could theoretically", "if an attacker with root", "requires physical access", "hypothetical"]
    answers["Q2_realistic_preconditions"] = not any(p in comb for p in theoretical_phrases)
    if not answers["Q2_realistic_preconditions"] and first_fail is None:
        first_fail = "Gate Fail [Q2]: Requires unrealistic attacker preconditions or theoretical access."

    # Q3: Real Harm / Impact
    harmless_phrases = ["wrong implementation but harmless", "best practice only", "no security impact", "informational only"]
    answers["Q3_causes_real_harm"] = not any(p in comb for p in harmless_phrases)
    if not answers["Q3_causes_real_harm"] and first_fail is None:
        first_fail = "Gate Fail [Q3]: Defect causes no measurable security harm or privilege gain."

    # Q4: Missing Sanitization
    answers["Q4_lacks_sanitization"] = _score(candidate, "no_sanitization_found") >= 0.3
    if not answers["Q4_lacks_sanitization"] and first_fail is None:
        first_fail = "Gate Fail [Q4]: Robust framework sanitization or casting exists in flow."

    # Q5: Not purely stylistic
    answers["Q5_not_stylistic"] = not ("code quality" in comb or "lint warning" in comb)
    if not answers["Q5_not_stylistic"] and first_fail is None:
        first_fail = "Gate Fail [Q5]: Pure code-style/linter item, not a functional vulnerability."

    # Q6: Active code
    answers["Q6_active_code"] = not ("deprecated and unreferenced" in comb or "unused dead code" in comb)
    if not answers["Q6_active_code"] and first_fail is None:
        first_fail = "Gate Fail [Q6]: Code is unreachable or dead."

    # Q7: Practical PoC feasibility
    poc = _poc_text(candidate.get("poc"))
    answers["Q7_poc_feasible"] = bool(poc and poc.lower() not in ("none", "n/a", "no poc")) or _score(candidate, "exploitation_feasibility") >= 0.4
    if not answers["Q7_poc_feasible"] and first_fail is None:
        first_fail = "Gate Fail [Q7]: Unable to formulate any actionable exploit payload or reproduction step."

    if first_fail is not None:
        return False, first_fail, answers

    return True, "Passed 7-Question Validation Gate (Rule 0 verified)", answers
