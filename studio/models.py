"""Modellkatalog och sökning i Ollamas bibliotek.

Katalogen delas med skrivbordsappen via catalog.py (enda källan). Biblioteket
på ollama.com har inget publikt API, så sidan skrapas – med en inbäddad
reservlista om det inte går."""
import concurrent.futures
import html as _html
import json
import os
import re
import threading
import time
import sys
import urllib.error
import urllib.parse
import urllib.request

from .config import APP_DIR, HF, hf_enabled, hf_token
from .websearch import _strip_html
from studio.logging_util import get_logger as _get_logger
_log = _get_logger(__name__)


# --------------------------------------------------------------------------
# Kurerad katalog över populära modeller. Delas med skrivbordsappen via
# catalog.py (enda källan) så listorna inte tyst glider isär (board #8). Om
# filen saknas faller vi tillbaka på en liten inbäddad lista så webbservern
# fortfarande fungerar fristående utan externa beroenden.
# --------------------------------------------------------------------------
try:
    from catalog import CATALOG
except Exception:
    _log.debug("ignored exception", exc_info=True)
    CATALOG = [  # reservlista (kort) – full katalog finns i catalog.py
        {"pull": "llama3.2",   "name": "Llama 3.2 3B", "size": "~2.0 GB", "tag": "Rekommenderad",
         "desc": "Bra allround-modell för chatt och vardagsuppgifter. Lagom liten."},
        {"pull": "qwen2.5:3b", "name": "Qwen 2.5 3B",  "size": "~1.9 GB", "tag": "Flerspråkig",
         "desc": "Alibabas modell. Mycket bra på svenska och andra språk."},
        {"pull": "mistral",    "name": "Mistral 7B",   "size": "~4.1 GB", "tag": "Allround",
         "desc": "Populär och snabb modell för allmän användning."},
    ]


# --------------------------------------------------------------------------
# Sök i Ollamas modellbibliotek (ollama.com). Det finns inget publikt API, så
# vi hämtar sökträffsidan och plockar ut /library/<namn>-länkarna. Går det inte
# (ingen internet, ändrad sida) faller sökningen tillbaka på den inbyggda
# katalogen i catalog.py – UI:t fungerar likadant, med färre träffar.
# --------------------------------------------------------------------------
OLLAMA_LIBRARY_URL = "https://ollama.com/search"
LIBRARY_CACHE_TTL = 300          # sekunder – sökningen körs medan man skriver
_library_cache = {}              # query -> (tidpunkt, träffar)
_library_lock = threading.Lock()

_LIB_LINK_RE = re.compile(r'href="/library/([A-Za-z0-9][\w.\-]*)"')
_LIB_DESC_RE = re.compile(r"<p[^>]*>(.*?)</p>", re.DOTALL)
_LIB_SIZE_RE = re.compile(r">\s*(\d+(?:\.\d+)?[bm])\s*<", re.IGNORECASE)
# "10.2M Pulls", "72 Tags", "Updated 3 weeks ago" – statistik, inte storlekar
_LIB_STATS_RE = re.compile(r"[\d.]+\s*[KMB]?\s*(?:Pulls?|Tags?|Downloads?)|Updated[^<]*",
                           re.IGNORECASE)
_LIB_TAG_STRIP_RE = re.compile(r"<[^>]+>")


def parse_ollama_library(html, limit=20):
    """Plocka ut modeller ur sökträffsidan på ollama.com.

    Vi letar efter länkar till /library/<namn> och läser blocket som följer:
    beskrivningen ur första <p> och storlekstaggarna (t.ex. "8b"). Medvetet
    tolerant – ändras sidans markup får vi i värsta fall bara namnen.
    """
    out, seen = [], set()
    html = html or ""
    for match in _LIB_LINK_RE.finditer(html):
        name = match.group(1)
        if not name or name in seen:
            continue
        seen.add(name)
        block = html[match.end():match.end() + 1500]
        block = block.split('href="/library/')[0]        # stanna vid nästa modell
        # Nedladdningssiffror ("10.2M Pulls") ser ut som storlekar – hitta dem i
        # den taggfria texten och håll dem utanför storlekslistan.
        plain = " ".join(_LIB_TAG_STRIP_RE.sub(" ", block).split())
        stats = {m.lower() for m in re.findall(r"([\d.]+\s*[KMB]?)\s*(?:Pulls?|Tags?|Downloads?)",
                                               plain, re.IGNORECASE)}
        block = _LIB_STATS_RE.sub(" ", block)            # bort med pulls/tags/datum
        sizes = []
        for size in _LIB_SIZE_RE.findall(block):
            size = size.lower()
            if size in stats or size.rstrip("bm") in {t.rstrip("kmb ") for t in stats}:
                continue
            if size not in sizes and len(sizes) < 8:
                sizes.append(size)
        desc = ""
        for raw in _LIB_DESC_RE.findall(block):
            text = " ".join(_strip_html(_LIB_TAG_STRIP_RE.sub(" ", raw)).split())
            if len(text) > len(desc):
                desc = text
        out.append({"pull": name, "name": name, "desc": desc[:200], "sizes": sizes,
                    "source": "ollama",
                    "url": "https://ollama.com/library/" + name})
        if len(out) >= limit:
            break
    return out


def ollama_library_search(query, limit=20, timeout=8):
    """Sök i Ollamas bibliotek. Returnerar [] vid nätverksfel (aldrig undantag)."""
    query = (query or "").strip()
    if not query:
        return []
    now = time.time()
    with _library_lock:
        hit = _library_cache.get(query.lower())
        if hit and now - hit[0] < LIBRARY_CACHE_TTL:
            return hit[1]
    url = OLLAMA_LIBRARY_URL + "?" + urllib.parse.urlencode({"q": query})
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "OllamaStudio/1.0", "Accept": "text/html"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            html = resp.read(600000).decode("utf-8", errors="replace")
        found = parse_ollama_library(html, limit)
    except Exception:
        _log.debug("ignored exception", exc_info=True)
        return []
    with _library_lock:
        _library_cache[query.lower()] = (now, found)
        if len(_library_cache) > 100:                     # håll cachen liten
            _library_cache.clear()
    return found


# --------------------------------------------------------------------------
# Hela biblioteket (ollama.com/library): alla modeller som går att hämta, med
# varje storleksvariant och dess ungefärliga minnesbehov. Används av modellistan
# så att den alltid är aktuell; hårdvarufiltret i UI:t räknar per variant.
# --------------------------------------------------------------------------
OLLAMA_FULL_LIBRARY_URL = "https://ollama.com/library"
FULL_LIBRARY_TTL = 6 * 3600
_full_library_cache = {}
_full_library_lock = threading.Lock()

_CAPABILITIES = ("tools", "thinking", "vision", "embedding", "audio", "cloud")
# 8b, 0.6b, 101m, 8x7b (MoE), e2b (effektiva parametrar, t.ex. gemma3n)
_VARIANT_RE = re.compile(r"^(?:(\d+)x)?(e)?(\d+(?:\.\d+)?)([bm])$")
_SPAN_RE = re.compile(r"<span[^>]*>([^<]*)</span>")
_PULLS_RE = re.compile(r"([\d.]+)\s*([KMB]?)$")
# Ungefär 4-bitarskvantiserad vikt (Ollamas standard) inklusive overhead per miljard parametrar.
BYTES_PER_B_PARAM = int(0.62 * 1024 ** 3)


def variant_params(tag):
    """Ungefärligt antal miljarder parametrar för en storlekstagg, annars None.

    MoE (8x7b) delar lager mellan experterna: ~83 % av N×M (Mixtral 8x7b = 46,7B).
    Effektiva storlekar (e2b) har fler faktiska vikter än namnet säger (~2,5×)."""
    m = _VARIANT_RE.match((tag or "").strip().lower())
    if not m:
        return None
    experts, effective, num, unit = m.groups()
    n = float(num) / (1000.0 if unit == "m" else 1.0)
    if experts:
        n = int(experts) * n * 0.83
    if effective:
        n *= 2.5
    return round(n, 3)


def _variant(name, tag):
    params = variant_params(tag)
    return {"tag": tag, "pull": "%s:%s" % (name, tag), "params_b": params,
            "est_bytes": int(params * BYTES_PER_B_PARAM) if params else 0}


def _pulls_count(text):
    m = _PULLS_RE.match((text or "").strip())
    if not m:
        return 0
    mult = {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[m.group(2)]
    try:
        return int(float(m.group(1)) * mult)
    except ValueError:
        return 0


def parse_library_page(html):
    """Alla modeller på ollama.com/library: [{pull, name, desc, sizes, variants,
    capabilities, cloud_only, pulls, url, source}]. Tolerant mot ändrad markup:
    varje <li> med en /library/<namn>-länk är en modell, och texten i dess
    <span>-taggar klassas som förmåga, storlek eller statistik."""
    out, seen = [], set()
    for block in re.split(r"(?=<li\b)", html or ""):
        link = _LIB_LINK_RE.search(block)
        if not link:
            continue
        name = link.group(1)
        if name in seen:
            continue
        seen.add(name)
        spans = [" ".join(_html.unescape(t).split()) for t in _SPAN_RE.findall(block)]
        spans = [t for t in spans if t]
        caps, sizes, pulls = [], [], 0
        for i, text in enumerate(spans):
            low = text.lower()
            if i + 1 < len(spans) and spans[i + 1].lower().startswith("pull"):
                pulls = _pulls_count(text)      # "47.5M" följt av "Pulls" – inte en storlek
            elif low in _CAPABILITIES and low not in caps:
                caps.append(low)
            elif _VARIANT_RE.match(low) and low not in sizes:
                sizes.append(low)
        desc = ""
        for raw in _LIB_DESC_RE.findall(block):
            text = " ".join(_strip_html(_LIB_TAG_STRIP_RE.sub(" ", raw)).split())
            if text and not re.search(r"\bPulls?\b", text) and len(text) > len(desc):
                desc = text
        out.append({
            "pull": name, "name": name, "desc": desc[:300], "sizes": sizes,
            "variants": [_variant(name, t) for t in sizes],
            "capabilities": [c for c in caps if c != "cloud"],
            "cloud": "cloud" in caps, "cloud_only": "cloud" in caps and not sizes,
            "pulls": pulls, "source": "ollama",
            "url": "https://ollama.com/library/" + name,
        })
    return out


def _fetch_library_html(timeout=15):
    req = urllib.request.Request(OLLAMA_FULL_LIBRARY_URL, headers={
        "User-Agent": "OllamaStudio/1.0", "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(4_000_000).decode("utf-8", errors="replace")


def _builtin_library():
    """Den inbyggda katalogen i samma form – används utan internet."""
    out = []
    for item in CATALOG:
        name, _, tag = item["pull"].partition(":")
        tag = tag or next((t for t in re.findall(r"(\d+(?:\.\d+)?[bm])\b", item.get("name", "").lower())), "")
        variant = _variant(name, tag) if tag else {"tag": "latest", "pull": item["pull"],
                                                   "params_b": None, "est_bytes": 0}
        variant["pull"] = item["pull"]
        out.append(dict(item, sizes=[tag] if tag else [], variants=[variant], capabilities=[],
                        cloud=False, cloud_only=False, pulls=0, source="ollama",
                        url="https://ollama.com/library/" + name))
    return out


LIBRARY_FAIL_TTL = 300


def ollama_library_all(force=False):
    """Hela biblioteket, cachat i FULL_LIBRARY_TTL. Aldrig undantag: utan nät (eller
    om sidan inte gick att tolka) serveras gammal cache som stale=True om sådan finns,
    annars den inbyggda katalogen (cachat kort i LIBRARY_FAIL_TTL, Issue #244)."""
    now = time.time()
    with _full_library_lock:
        hit = _full_library_cache.get("all")
        if hit and not force:
            ttl = FULL_LIBRARY_TTL if hit.get("source") == "ollama.com" else LIBRARY_FAIL_TTL
            if now - hit["fetched_at"] < ttl:
                return hit
            if hit.get("source") == "ollama.com" and now - hit.get("failed_at", 0) < LIBRARY_FAIL_TTL:
                return dict(hit, stale=True)
    try:
        found = parse_library_page(_fetch_library_html())
    except Exception as e:
        _log.info("Ollama library unavailable (%s) – using built-in catalog", e)
        found = []
    if not found:
        with _full_library_lock:
            prev = _full_library_cache.get("all")
            if prev and prev.get("source") == "ollama.com":
                prev["failed_at"] = now
                return dict(prev, stale=True)
            fallback = {"source": "builtin", "fetched_at": now, "models": _builtin_library()}
            _full_library_cache["all"] = fallback
            return fallback
    result = {"source": "ollama.com", "fetched_at": now, "models": found}
    with _full_library_lock:
        _full_library_cache["all"] = result
    return result


def catalog_matches(query, limit=20):
    """Träffar ur den inbyggda katalogen (fungerar utan internet)."""
    q = (query or "").strip().lower()
    if not q:
        return []
    out = []
    for item in CATALOG:
        haystack = " ".join([item.get("pull", ""), item.get("name", ""),
                             item.get("tag", ""), item.get("desc", "")]).lower()
        if q in haystack:
            entry = dict(item)
            entry["source"] = "ollama"
            out.append(entry)
        if len(out) >= limit:
            break
    return out


def model_search(query, limit=20):
    """Sök i både Ollamas bibliotek och på Hugging Face – parallellt.

    Katalogträffar läggs först (de har beskrivning och storlek), sedan övriga
    biblioteksträffar och till sist GGUF-modeller från Hugging Face.
    """
    query = (query or "").strip()
    if not query:
        return {"query": "", "library": [], "hf": []}

    def _hf():
        if not hf_enabled():
            return []
        try:
            term, _owner = HF.search_terms(query)
            found = HF.search_models(term or query, limit=limit, token=hf_token())
            ranked = HF.rank_candidates(query, found, min_similarity=0.0)
            for m in ranked:
                m["pull"] = HF.pull_ref(m["id"])
                m["source"] = "hf"
            return ranked
        except Exception:
            _log.debug("ignored exception", exc_info=True)
            return []

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        lib_future = pool.submit(ollama_library_search, query, limit)
        hf_future = pool.submit(_hf)
        library = lib_future.result()
        hf_hits = hf_future.result()

    curated = catalog_matches(query, limit)
    known = {c["pull"] for c in curated}
    merged = curated + [m for m in library if m["pull"] not in known]
    return {"query": query, "library": merged[:limit], "hf": hf_hits[:limit]}


def select_optimal_model(models, task="code"):
    """Väljer den mest optimala modellen för uppgiften bland tillgängliga modeller.

    `models` kan vara en lista av strängar eller dictar med 'name' / 'model'.
    För 'code' / 'audit':
      - Prioriterar kod-specialiserade modeller (qwen2.5-coder > deepseek-coder > övriga coder).
      - Balanserar resonemangsförmåga och VRAM-krav för optimal körning på GPU.
    """
    if not models:
        return ""

    names = []
    for m in models:
        if isinstance(m, dict):
            names.append(m.get("name") or m.get("model") or "")
        elif isinstance(m, str):
            names.append(m)
    names = [n.strip() for n in names if n and n.strip()]
    if not names:
        return ""

    def _score(name):
        n = name.lower()
        score = 0
        if task in ("code", "audit", "security", "ponytail", "test"):
            # Kodspecialisering - Llama prioriteras alltid i första hand
            if any(k in n for k in ("llama3.2", "llama3.1", "llama3", "llama-3", "codellama")):
                score += 1200
            elif "llama" in n:
                score += 1100
            elif "qwen2.5-coder" in n or "qwen2.5_coder" in n:
                score += 1000
            elif any(k in n for k in ("coder", "starcoder", "deepseek-coder", "codeqwen")):
                score += 750
            elif "code" in n or "devstral" in n:
                score += 550
            elif "qwen" in n:
                score += 400
            elif any(k in n for k in ("mistral", "command-r")):
                score += 300
            elif "gemma" in n:
                score += 150
            else:
                score += 50

            # Storleksbonus – parsa numeriskt så att 13b/72b inte matchar 3b/2b (Issue #47)
            m = re.search(r"(?:^|[^\d.])(\d+(?:\.\d+)?)b\b", n)
            size = float(m.group(1)) if m else None
            if size is None:
                pass
            elif size < 4:
                score -= 100
            elif size <= 13:
                score += 100
            elif size <= 14:
                score += 150
            elif size <= 34:
                score += 50
            else:
                score -= 100

        return score

    ranked = sorted(names, key=_score, reverse=True)
    return ranked[0]

