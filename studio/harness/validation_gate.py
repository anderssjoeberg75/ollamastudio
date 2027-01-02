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


# Verkliga injektions-/åtkomstklasser filtreras aldrig bort av Never-Submit – FÖRUTSATT att
# fyndets innehåll faktiskt stöder klassen (Issue #157, #330).
_NEVER_FILTER_CWES = {"79", "89", "78", "22", "918"}

_CWE_SUPPORT_PATTERNS = {
    "89": re.compile(
        r"\b(?:sql|sqli|sqlite\d*|postgres\w*|mysql|mariadb|mssql|oracle|nosql|"
        r"cursor\.execute|db\.execute|rawquery|database\s+query|sql\s+query|select\s+.+\s+from)\b",
        re.IGNORECASE,
    ),
    "79": re.compile(
        r"\b(?:xss|cross[- ]site\s+scripting|innerhtml|outerhtml|document\.write|"
        r"dangerouslysetinnerhtml|html\s+injection|dom[- ]based)\b|\bon(?:load|error)\s*=|<script|<svg",
        re.IGNORECASE,
    ),
    "78": re.compile(
        r"\b(?:command\s+injection|os\s+command|shell\s+injection|rce|remote\s+code\s+execution|"
        r"subprocess|os\.system|os\.popen|child_process|sh\s+-c|bash\s+-c|pull_request_target)\b|"
        r"run:\s*.*?\$\{\{",
        re.IGNORECASE,
    ),
    "22": re.compile(
        r"\b(?:path\s+traversal|directory\s+traversal|lfi|local\s+file|arbitrary\s+file)\b|\.\./|\.\.\\",
        re.IGNORECASE,
    ),
    "918": re.compile(
        r"\b(?:ssrf|server[- ]side\s+request|urlopen|outbound\s+request|metadata|169\.254)\b",
        re.IGNORECASE,
    ),
}

# Mönster som bara får skickas in som del av en bevisad kedja.
_CHAIN_REQUIRED = ("redirect", "headers", "banner", "self-xss")

_AUTH_SCHEME_PREFIX_RE = re.compile(r"^(?:authorization\s*:\s*)?(?:bearer|token|basic|apikey|api-key)\s+", re.I)
_VENDOR_KEY_PREFIX_RE = re.compile(
    r"^(?:(?:sk|pk|rk|ak|ghp|gho|ghu|ghs|ghr|glpat|xox[abprs]|ya29)"
    r"(?:[_-](?:live|test|prod|sandbox))?[_-]|AKIA)",
    re.I,
)
_PLACEHOLDER_WORD_RE = re.compile(
    r"(?:^|[_-])(?:your|my|our|din|ditt|dina|ert|era)(?:[_-]|$)|"
    r"(?:your[_-]?(?:personal[_-]?)?(?:api[_-]?)?(?:key|token|secret|password|pat|cred\w*)|"
    r"din[_-]?(?:api[_-]?)?(?:nyckel|token|hemlighet)|ditt[_-]?(?:l[öo]senord|token)|"
    r"byt[_-]?ut\w*|ange[_-]?nyckel\w*|platsh[åa]llare|changeme|change[_-]?me|"
    r"replace[_-]?(?:me|this|with\w*)|insert[_-]?(?:your|key|token|secret|here)\w*|"
    r"put[_-]?your\w*|placeholder|example[_-]?(?:key|token|secret)?|"
    r"sample[_-]?(?:key|token|secret)?|dummy[_-]?(?:key|token|secret)?|"
    r"(?:api[_-]?)?(?:key|token|secret)[_-]?here|redacted)",
    re.I,
)
_GENERIC_LABEL_WORDS = frozenset({
    "YOUR", "MY", "OUR", "PERSONAL", "API", "KEY", "KEYS", "TOKEN", "TOKENS",
    "SECRET", "SECRETS", "PASSWORD", "PASS", "AUTH", "BEARER", "ACCESS",
    "PRIVATE", "PUBLIC", "CLIENT", "ID", "GITHUB", "GITLAB", "OPENAI",
    "ANTHROPIC", "PROVIDER", "WRITE", "READ", "ADMIN", "USER",
    "DIN", "DITT", "NYCKEL", "HEMLIGHET", "LOSENORD", "LÖSENORD",
    "EXAMPLE", "SAMPLE", "DEMO", "PLACEHOLDER", "HERE", "VALUE", "DEFAULT",
})


def cwe_matches_finding(cwe_id_or_num: Any, candidate: Dict[str, Any]) -> bool:
    """Kontrollerar att en CWE i _NEVER_FILTER_CWES faktiskt har stöd i fyndets text (#330)."""
    nums = re.findall(r"\d+", str(cwe_id_or_num or ""))
    if not nums:
        return False
    num = nums[0]
    pat = _CWE_SUPPORT_PATTERNS.get(num)
    if pat is None:
        return True
    blob = " ".join(
        str(candidate.get(k) or "")
        for k in ("title", "problem", "source_to_sink", "attack_vector")
    )
    return bool(pat.search(blob))


def is_placeholder_secret(value: Any) -> bool:
    """Avgör om ett angivet nyckel-/hemlighetsvärde är en platshållare i dokumentation eller exempel (#329)."""
    s = str(value or "").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"', "`"):
        s = s[1:-1].strip()
    s = _AUTH_SCHEME_PREFIX_RE.sub("", s).strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"', "`"):
        s = s[1:-1].strip()
    if not s or len(s) < 3:
        return True
    low = s.lower()
    if low in {"none", "null", "n/a", "na", "nil", "true", "false", "redacted", "masked", "empty"}:
        return True
    # Miljövariabler, GitHub Actions/mall-uttryck och vinkel-/hakparenteser
    if s.startswith("$") or "${{" in s or "{{" in s or "{%" in s:
        return True
    if (s.startswith("<") and s.endswith(">")) or (s.startswith("[") and s.endswith("]")):
        return True
    if any(env_fn in low for env_fn in ("os.environ", "os.getenv", "process.env", "env[")):
        return True

    core = _VENDOR_KEY_PREFIX_RE.sub("", s)
    for part in (s, core):
        if not part:
            return True
        p_low = part.lower()
        if re.fullmatch(r"[x*._#-]{3,}", p_low) or re.search(r"x{4,}|\*{4,}", p_low):
            return True
        if re.fullmatch(r"0{5,}|12345\d*|abcdef[a-f0-9]*", p_low):
            return True
        if _PLACEHOLDER_WORD_RE.search(part):
            return True
        if re.fullmatch(r"[A-Z][A-Z0-9_]*", part):
            words = [w for w in part.split("_") if w]
            if words and all(w in _GENERIC_LABEL_WORDS for w in words):
                return True
    return False


def _is_hardcoded_secret_candidate(candidate: Dict[str, Any]) -> bool:
    cwe_nums = set(re.findall(r"CWE[-_ ]?(\d+)", str(candidate.get("cwe") or ""), re.I))
    if cwe_nums & {"798", "259", "321"}:
        return True
    title_low = str(candidate.get("title") or "").lower()
    return bool(
        re.search(r"\bhard[- ]?coded\b", title_low)
        and re.search(r"\b(?:api[_ -]?key|key|token|secret|password|credential)\b", title_low)
    )


def _extract_secret_literals(text: str) -> list:
    if not text:
        return []
    found = []

    def _add(v):
        v = str(v or "").strip().rstrip(",;)")
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"', "`"):
            v = v[1:-1].strip()
        if v and v not in found:
            found.append(v)

    for m in re.finditer(r"\$\{\{\s*secrets\.[A-Za-z0-9_]+\s*\}\}", text):
        _add(m.group(0))
    for m in re.finditer(
        r"Authorization\s*:\s*(?:(?:Bearer|Token|Basic|ApiKey)\s+)?(\$\{\{[^}]+\}\}|<[^>]+>|[^\s\"'`,;]+)",
        text,
        re.I,
    ):
        _add(m.group(1))
    for m in re.finditer(r"\bBearer\s+(\$\{\{[^}]+\}\}|<[^>]+>|[A-Za-z0-9_.$:-]{3,})", text):
        _add(m.group(1))
    for m in re.finditer(
        r"\b[A-Za-z0-9_]*(?:key|token|secret|password|passwd|pwd|pat)[A-Za-z0-9_]*\s*[:=]\s*"
        r"(\$\{\{[^}]+\}\}|\"[^\n\"]{2,160}\"|'[^\n']{2,160}'|\$[A-Za-z_][A-Za-z0-9_]*|<[^>\n]{2,60}>)",
        text,
        re.I,
    ):
        _add(m.group(1))
    for m in re.finditer(
        r"(?:api[_ -]?key|secret|token|password)\s+['\"`]([^'\"`\n]{3,160})['\"`]",
        text,
        re.I,
    ):
        _add(m.group(1))
    for m in re.finditer(
        r"\b(?:os\.getenv|os\.environ\.get)\s*\(\s*['\"][^'\"]+['\"]\s*,\s*(['\"][^\n'\"]{2,160}['\"])",
        text,
    ):
        _add(m.group(1))
    for m in re.finditer(r"\b(?:sk|pk|ghp|gho|glpat|xox[abprs])[_-][A-Za-z0-9_<>${}-]{3,}", text):
        _add(m.group(0))
    return found


def _focused_source_text(code_context: str, line_no: Any) -> str:
    if not code_context:
        return ""
    try:
        target = int(line_no or 0)
    except (TypeError, ValueError):
        target = 0
    if target <= 0:
        return code_context
    picked = []
    for raw in code_context.splitlines():
        m = re.match(r"^\s*(\d+):\s*(.*)$", raw)
        if m and abs(int(m.group(1)) - target) <= 2:
            picked.append(m.group(2))
    return "\n".join(picked) if picked else code_context


def _all_secrets_are_placeholders(candidate: Dict[str, Any], code_context: str = "") -> bool:
    if not _is_hardcoded_secret_candidate(candidate):
        return False
    if code_context:
        focused = _focused_source_text(code_context, candidate.get("line"))
        src_vals = _extract_secret_literals(focused)
        if src_vals:
            return all(is_placeholder_secret(v) for v in src_vals)
        if any(fn in focused.lower() for fn in ("os.environ", "os.getenv", "process.env")):
            return True
    cand_vals = _extract_secret_literals(
        f"{candidate.get('title', '')}\n{candidate.get('problem', '')}\n{_poc_text(candidate.get('poc'))}"
    )
    return bool(cand_vals) and all(is_placeholder_secret(v) for v in cand_vals)


_UNTRUSTED_GHA_EXPR_RE = re.compile(
    r"\$\{\{\s*(?:inputs\.|github\.event\.(?:inputs\.|issue|comment|pull_request|discussion|review|commits|head_commit|pages|workflow_run))",
    re.I,
)


def _yaml_has_untrusted_run_interpolation(text: str) -> bool:
    """Linjär O(N)-skanning efter opålitliga `${{ inputs.* }}` / `${{ github.event.* }}` i `run:`-steg (ingen ReDoS)."""
    if not text or "${{" not in text:
        return False
    in_run_block = False
    run_indent = 0
    for raw_line in text.splitlines():
        line = re.sub(r"^\s*\d+:\s?", "", raw_line)
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" \t"))
        if in_run_block:
            if indent > run_indent:
                if _UNTRUSTED_GHA_EXPR_RE.search(line):
                    return True
                continue
            in_run_block = False
        m = re.match(r"^[ \t]*-?[ \t]*run[ \t]*:[ \t]*(.*)$", line)
        if m:
            rest = m.group(1).strip()
            if rest.startswith(("|", ">")):
                in_run_block = True
                run_indent = indent
            elif _UNTRUSTED_GHA_EXPR_RE.search(rest):
                return True
    return False


def _has_real_ci_vuln_signal(candidate: Dict[str, Any], code_context: str = "") -> bool:
    blob = "\n".join([
        str(candidate.get("title") or ""),
        str(candidate.get("problem") or ""),
        str(candidate.get("source_to_sink") or ""),
        _poc_text(candidate.get("poc")),
        code_context or "",
    ])
    low = blob.lower()
    if any(trig in low for trig in ("pull_request_target", "workflow_run", "issue_comment")):
        return True
    if _yaml_has_untrusted_run_interpolation(code_context or "") or _yaml_has_untrusted_run_interpolation(blob):
        return True
    if _UNTRUSTED_GHA_EXPR_RE.search(str(candidate.get("source_to_sink") or "")) and "run" in low:
        return True
    if re.search(
        r"(?:echo|printf|printenv|curl|wget|tee)[^\n]*\$\{\{\s*secrets\.|upload-artifact[^\n]*secret",
        blob,
        re.I,
    ):
        return True
    return False


def _is_benign_ci_secret_env(candidate: Dict[str, Any], code_context: str = "") -> bool:
    """Avvisa falska CI-hemlighetslarm där `${{ secrets.X }}` bara skickas via `env:` i ett
    kontrollerat flöde (`workflow_dispatch`/egna grenar) utan opålitlig kod eller loggläcka (#330)."""
    f_low = str(candidate.get("file") or "").replace("\\", "/").lower()
    blob = "\n".join([
        str(candidate.get("title") or ""),
        str(candidate.get("problem") or ""),
        str(candidate.get("source_to_sink") or ""),
        _poc_text(candidate.get("poc")),
        code_context or "",
    ])
    is_ci = (
        ".github/workflows/" in f_low
        or (
            f_low.endswith((".gitlab-ci.yml", ".yml", ".yaml"))
            and ("workflow_dispatch" in blob.lower() or "${{ secrets." in blob or "github actions" in blob.lower())
        )
    )
    if not is_ci:
        return False
    if _has_real_ci_vuln_signal(candidate, code_context=code_context):
        return False
    if not re.search(r"(?:\$\{\{\s*secrets\.|credential\s+hygiene|secrets?\s+in\s+env)", blob, re.I):
        return False
    return True


def reconcile_cvss_with_poc(
    candidate: Dict[str, Any],
    cvss_info: Optional[Dict[str, Any]],
    code_context: str = "",
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Jämför CVSS-vektorns `PR:N` med PoC:ns förutsättningar (#330).

    - Om PoC:n kräver en privilegierad token och bara startar ett administrativt/dispatch-anrop
      som avsett utan läcka eller injektion returneras `(cvss_info, rejection_reason)`.
    - Om fyndet är äkta men PoC:n kräver autentiserad token sänks `PR:N` till `PR:H` (admin/write)
      eller `PR:L` och poängen räknas om med `base_score`."""
    if not cvss_info or "/PR:N/" not in str(cvss_info.get("vector") or ""):
        return cvss_info, None

    poc = _poc_text(candidate.get("poc"))
    attack_vec = str(candidate.get("attack_vector") or "")
    title_low = str(candidate.get("title") or "").lower()
    cwe_low = str(candidate.get("cwe") or "").lower()

    # Om själva sårbarheten är auth-bypass, hårdkodad/läckt token, CSRF eller open redirect är PR:N korrekt
    if any(k in title_low or k in cwe_low for k in (
        "auth bypass", "authentication bypass", "unauthenticated", "hardcoded", "hard-coded",
        "cwe-798", "cwe-287", "cwe-306", "cwe-352", "cwe-601", "csrf", "open redirect",
    )):
        return cvss_info, None

    uses_auth_token = bool(
        re.search(
            r"Authorization\s*:\s*(?:Bearer|token|Basic)\b|PRIVATE-TOKEN\s*:|X-(?:Admin|Auth)-Token\s*:|\bgh\s+(?:workflow\s+run|api)\b",
            poc,
            re.I,
        )
        or re.search(r"\brequires?\s+(?:an?\s+)?(?:authenticated|logged[- ]in|admin|write)\s+(?:token|user|access|privilege)", attack_vec, re.I)
    )
    if not uses_auth_token:
        return cvss_info, None

    is_dispatch_poc = bool(re.search(r"/actions/workflows/[^/\s]+/dispatches\b|\bgh\s+workflow\s+run\b", poc, re.I))
    if is_dispatch_poc and not _has_real_ci_vuln_signal(candidate, code_context=code_context):
        return cvss_info, "PoC requires a repository write token and only triggers workflow_dispatch as intended"

    needs_high_priv = is_dispatch_poc or bool(
        re.search(r"\b(?:admin|superuser|root|write[_ -]?token|repo[_ -]?write)\b", f"{poc} {attack_vec} {title_low}", re.I)
    )
    new_pr = "PR:H" if needs_high_priv else "PR:L"
    new_vec = str(cvss_info["vector"]).replace("/PR:N/", f"/{new_pr}/")
    from .cvss_v31 import base_score
    recalculated = base_score(new_vec)
    return (recalculated or cvss_info), None


def check_never_submit(
    candidate: Dict[str, Any],
    defer_chainable: bool = False,
    code_context: str = "",
) -> Tuple[bool, Optional[str]]:
    """Kontrollerar om ett fynd matchar Never-Submit-listan och saknar bevisad kedja.

    Mönstren matchas mot titel och CWE – inte mot den fria problemtexten, där en riktig
    XSS kan nämna "no Content-Security-Policy". Med defer_chainable=True avvisas
    kedjeberoende fynd inte här: de märks med pending_never_submit och avgörs efter
    att kedjorna byggts (Issue #157).

    Returnerar (is_never_submit, reason).
    """
    if candidate.get("is_chained") or candidate.get("chain"):
        return False, None

    if _all_secrets_are_placeholders(candidate, code_context=code_context):
        return True, "Placeholder/example credential value (not a real hardcoded secret)"

    if _is_benign_ci_secret_env(candidate, code_context=code_context):
        return True, "Safe CI secret usage in env: on trusted workflow without untrusted code or leak"

    cwe_nums = set(re.findall(r"CWE[-_ ]?(\d+)", str(candidate.get("cwe") or ""), re.IGNORECASE))
    if any(cwe_matches_finding(num, candidate) for num in (cwe_nums & _NEVER_FILTER_CWES)):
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
    is_placeholder = _all_secrets_are_placeholders(candidate, code_context=code_context)
    is_benign_ci = _is_benign_ci_secret_env(candidate, code_context=code_context)
    answers["Q3_causes_real_harm"] = (
        not any(p in comb for p in harmless_phrases)
        and not is_placeholder
        and not is_benign_ci
    )
    if not answers["Q3_causes_real_harm"] and first_fail is None:
        if is_placeholder:
            first_fail = "Gate Fail [Q3]: Claimed secret is a documentation/config placeholder, not a live credential."
        elif is_benign_ci:
            first_fail = "Gate Fail [Q3]: CI workflow passes secret via env: on trusted trigger without leak."
        else:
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
