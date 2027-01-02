"""Exploit Chain Builder & Capability Mapping (Issue #92).

Inspirerad av pentest-agents (rules/chain-table.md & chain_builder).
Mappar enskilda sårbarhetsfynd till attacker-primitiver (capabilities)
och bygger A -> B -> Terminal Impact exploateringskedjor.
"""

import json
import re

from .cvss_v31 import base_score

from typing import List, Dict, Any, Optional

# Kända capability-transformationer (Output från A -> Input till B)
CAPABILITY_RULES = [
    {
        "source_vuln": ["open_redirect", "redirect"],
        "target_vuln": ["oauth_leak", "oauth", "token_theft", "session_theft"],
        "combined_impact": "Account Takeover via OAuth Token Theft",
        "combined_cwe": "CWE-601/CWE-384",
        "combined_severity": "critical",
        "combined_vector": "CVSS:3.1/AV:N/AC:L/PR:N/UI:R/S:C/C:H/I:H/A:N"
    },
    {
        "source_vuln": ["ssrf", "dns_ssrf"],
        "target_vuln": ["internal_service", "cloud_metadata", "unauth_api", "rce"],
        "combined_impact": "Cloud IAM Compromise or Remote Code Execution via SSRF Pivot",
        "combined_cwe": "CWE-918/CWE-284",
        "combined_severity": "critical",
        "combined_vector": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:C/C:H/I:H/A:N"
    },
    {
        "source_vuln": ["path_traversal", "lfi", "file_read"],
        "target_vuln": ["secret_leak", "api_key", "password", "env_leak", "rce"],
        "combined_impact": "Full Infrastructure Compromise via Credential Exfiltration & LFI",
        "combined_cwe": "CWE-22/CWE-552",
        "combined_severity": "critical",
        "combined_vector": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:C/C:H/I:H/A:N"
    },
    {
        "source_vuln": ["cors_misconfiguration", "cors_wildcard"],
        "target_vuln": ["sensitive_data", "authenticated_api", "csrf"],
        "combined_impact": "Cross-Origin Account Data Exfiltration",
        "combined_cwe": "CWE-942/CWE-352",
        "combined_severity": "high",
        "combined_vector": "CVSS:3.1/AV:N/AC:L/PR:N/UI:R/S:U/C:H/I:L/A:N"
    },
    {
        "source_vuln": ["csrf", "missing_anti_csrf"],
        "target_vuln": ["state_change", "account_update", "password_reset", "privilege_escalation"],
        "combined_impact": "Unauthorized Privilege Escalation via Forged State Change",
        "combined_cwe": "CWE-352/CWE-269",
        "combined_severity": "high",
        "combined_vector": "CVSS:3.1/AV:N/AC:L/PR:N/UI:R/S:U/C:H/I:H/A:N"
    },
    {
        "source_vuln": ["prompt_injection", "llm_injection"],
        "target_vuln": ["tool_execution", "file_access", "privilege_escalation", "data_leak"],
        "combined_impact": "Arbitrary Tool Execution & Workspace Compromise via Indirect Prompt Injection",
        "combined_cwe": "CWE-77/CWE-20",
        "combined_severity": "critical",
        "combined_vector": "CVSS:3.1/AV:N/AC:L/PR:N/UI:R/S:C/C:H/I:H/A:N"
    }
]


# CWE-id -> capability. Id:t är entydigt; text används bara som reserv (Issue #157).
_CWE_CAPABILITY = {
    "78": "rce", "77": "rce", "94": "rce", "95": "rce",
    "22": "path_traversal", "23": "path_traversal", "36": "path_traversal", "98": "path_traversal",
    "918": "ssrf", "601": "open_redirect", "89": "sqli", "352": "csrf", "942": "cors_misconfiguration",
    "798": "secret_leak", "522": "secret_leak", "312": "secret_leak", "256": "secret_leak",
    "269": "privilege_escalation", "1427": "prompt_injection",
}

# Ordgränsregex – aldrig nakna delsträngar som "rce" (reso*urce*) eller "llm" (Issue #157).
_TEXT_CAPABILITY = [
    ("open_redirect", r"\bopen[ _-]?redirect|\bunvalidated redirect"),
    ("ssrf", r"\bssrf\b|server[ -]side request forgery"),
    ("path_traversal", r"\b(path|directory) traversal\b|\blfi\b|local file inclusion"),
    ("cors_misconfiguration", r"\bcors\b"),
    ("csrf", r"\bcsrf\b|cross[ -]site request forgery"),
    ("prompt_injection", r"\bprompt injection\b|\bllm[ _-]?injection\b"),
    ("sqli", r"\bsql ?injection\b|\bsqli\b"),
    ("rce", r"\brce\b|remote code execution|\bcommand injection\b|\bcode injection\b"),
    ("oauth_leak", r"\b(access|refresh|oauth|bearer|session)[ _-]?tokens?\b"),
    ("secret_leak", r"\b(hard-?coded|leak(ed|s|age)?|expos(ed|ure)|disclos(ed|ure)|plain-?text)\b.*"
                    r"\b(secrets?|credentials?|passwords?|api[ _-]?keys?)\b|"
                    r"\b(secrets?|credentials?|passwords?|api[ _-]?keys?)\b.*"
                    r"\b(leak(ed|s|age)?|expos(ed|ure)|disclos(ed|ure)|hard-?coded)\b"),
    ("privilege_escalation", r"\bprivilege escalation\b|\broot (access|privileges?)\b"),
]


def _cwe_numbers(value):
    return re.findall(r"CWE[-_ ]?(\d+)", str(value or ""), re.IGNORECASE)


def classify_capability(candidate: Dict[str, Any]) -> str:
    """Klassificerar vad för capability ett fynd tillhandahåller angriparen.

    CWE-id först; annars ordgränsregex mot titeln (inte mot den fria problemtexten,
    där t.ex. "Source-to-sink" står i nästan varje fynd)."""
    for num in _cwe_numbers(candidate.get("cwe")):
        cap = _CWE_CAPABILITY.get(num)
        if cap:
            return cap
    t = str(candidate.get("title", "") or "").lower()
    for cap, pattern in _TEXT_CAPABILITY:
        if re.search(pattern, t):
            return cap
    return "generic_defect"


def build_exploit_chains(findings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Analyserar en lista med fynd och bygger sammansatta exploateringskedjor.
    
    Returnerar en lista med nya syntetiserade kedje-fynd.
    """
    if len(findings) < 2:
        return []

    # Tagga alla fynd med deras attacker capability
    for f in findings:
        f["capability"] = classify_capability(f)

    chains = []

    for rule in CAPABILITY_RULES:
        sources = [f for f in findings if f["capability"] in rule["source_vuln"]]
        targets = [f for f in findings if f["capability"] in rule["target_vuln"]]
        used_targets = set()
        cvss = base_score(rule["combined_vector"])

        # Högst en kedja per källfynd och regel, och varje mål används en gång (Issue #157).
        for src in sources:
            for idx, tgt in enumerate(targets):
                if tgt is src or idx in used_targets:
                    continue
                if src.get("id") is not None and src.get("id") == tgt.get("id"):
                    continue
                used_targets.add(idx)
                src["is_chained"] = True
                tgt["is_chained"] = True

                chain_id = f"CHAIN-{len(chains)+1}"
                refs = []
                seen_refs = set()
                for ref in (src.get("framework_refs") or []) + (tgt.get("framework_refs") or []):
                    key = json.dumps(ref, sort_keys=True)
                    if key not in seen_refs:
                        seen_refs.add(key)
                        refs.append(ref)

                def _link_conf(c):
                    import math
                    try:
                        v = float((c.get("vvs_validation") or {}).get("calculated_confidence", 0.0))
                        return v if math.isfinite(v) else 0.0
                    except (TypeError, ValueError):
                        return 0.0

                found_by = []
                for fb_list in (src.get("found_by"), tgt.get("found_by")):
                    items = fb_list if isinstance(fb_list, (list, tuple)) else ([fb_list] if fb_list else [])
                    for who in items:
                        if who and who not in found_by:
                            found_by.append(str(who))

                chain_finding = {
                    "id": chain_id,
                    "title": f"[EXPLOIT CHAIN] {rule['combined_impact']} ({src.get('file', 'N/A')} -> {tgt.get('file', 'N/A')})",
                    "severity": cvss["severity"],
                    "cwe": rule["combined_cwe"],
                    "cvss": dict(cvss),
                    "found_by": found_by or ["Exploit Chain Builder"],
                    "vvs_validation": {"calculated_confidence": min(_link_conf(src), _link_conf(tgt))},
                    "file": f"{src.get('file', 'N/A')} -> {tgt.get('file', 'N/A')}",
                    "line": src.get("line", 1),
                    "problem": (
                        f"Composite exploit chain linking 2 vulnerabilities:\n"
                        f"Link 1: {src.get('title')} ({src.get('file')})\n"
                        f"Link 2: {tgt.get('title')} ({tgt.get('file')})\n\n"
                        f"By chaining Link 1 with Link 2, the attacker escalates privileges from partial bypass to: {rule['combined_impact']}."
                    ),
                    "attack_vector": f"Chain: {src.get('attack_vector', 'Web')} -> {tgt.get('attack_vector', 'Internal/Auth')}",
                    "fix": (
                        f"Remediation requires severing the chain:\n"
                        f"1. Fix {src.get('file')}: {src.get('fix', 'Sanitize input')}\n"
                        f"2. Fix {tgt.get('file')}: {tgt.get('fix', 'Apply strict validation')}"
                    ),
                    "poc": (
                        f"# Step 1 (Trigger primitive):\n{src.get('poc', '# PoC A')}\n\n"
                        f"# Step 2 (Escalate to terminal impact):\n{tgt.get('poc', '# PoC B')}"
                    ),
                    "chain_links": [src.get("id"), tgt.get("id")],
                    "is_chained": True,
                    "framework_refs": refs
                }
                chains.append(chain_finding)
                break

    return chains
