"""Grundplattan för HTTP-hanteraren.

Åtkomstkontroll, JSON-svar, och det som alla rutter delar: att prata
uppströms med Ollama och att strömma tillbaka till webbläsaren."""
import hmac
import ipaddress
import json
import os
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

from http.server import BaseHTTPRequestHandler
from studio import backends as _backends
from studio.config import TOKEN, LISTEN_HOST, keep_alive_value
from studio.logging_util import get_logger as _get_logger
_log = _get_logger(__name__)


MAX_BODY_BYTES = int(os.environ.get("OLLAMA_STUDIO_MAX_BODY", str(64 * 1024 * 1024)))

_ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"} | {
    h.strip().lower() for h in os.environ.get("OLLAMA_STUDIO_ALLOWED_HOSTS", "").split(",") if h.strip()
}
if LISTEN_HOST not in ("0.0.0.0", "::", ""):
    _ALLOWED_HOSTS.add(LISTEN_HOST.lower())



def _host_name(value):
    value = (value or "").strip().lower()
    if value.startswith("["):
        idx = value.find("]")
        if idx != -1:
            return value[1:idx]
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def _is_allowed_host(host_str):
    """Allow configured hostnames and loopback addresses, not arbitrary DNS names."""
    raw = (host_str or "").strip()
    if not raw:
        return False
    try:
        parsed = urllib.parse.urlsplit("//" + raw)
        if parsed.username is not None or parsed.password is not None or parsed.path or parsed.query or parsed.fragment:
            return False
        name = (parsed.hostname or "").lower()
        _ = parsed.port  # Reject malformed or out-of-range ports.
    except ValueError:
        return False
    if not name:
        return False
    if "*" in _ALLOWED_HOSTS or name in _ALLOWED_HOSTS:
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _origin_of(value):
    """(schema, värd, port) för en URL, med standardport ifylld; None om ogiltig."""
    try:
        p = urllib.parse.urlsplit((value or "").strip())
        if p.scheme not in ("http", "https") or not p.hostname:
            return None
        return p.scheme, p.hostname.lower(), p.port or (443 if p.scheme == "https" else 80)
    except ValueError:
        return None


class BaseHandler(BaseHTTPRequestHandler):
    """Grundplattan för HTTP-hanteraren."""

    def end_headers(self):
        self.send_header("X-Ollama-Studio", "1")
        super().end_headers()

    timeout = 30

    # Tystare loggning
    # C0/C1-kontrolltecken skrivs som \xNN så att en begäran inte kan förfalska
    # loggrader eller skicka terminalkoder (Issue #203).
    _LOG_CTRL = {c: "\\x%02x" % c for c in (*range(0x20), *range(0x7f, 0xa0))}

    def log_message(self, fmt, *args):
        msg = (fmt % args).translate(self._LOG_CTRL)
        sys.stderr.write("%s - %s\n" % (self.address_string(), msg))

    # ---- hjälpare ----
    def _host_ok(self):
        """Host-validering mot DNS-rebinding (Issue #14)."""
        return _is_allowed_host(self.headers.get("Host"))

    def _auth_ok(self):
        if not TOKEN:
            return True
        client_token = self.headers.get("X-Auth-Token", "")
        if not client_token:
            auth_header = self.headers.get("Authorization", "")
            if auth_header.lower().startswith("bearer "):
                client_token = auth_header[7:].strip()
        # Hantera icke-ASCII-tokens säkert med compare_digest (Issue #37, #270):
        # http.server avkodar headers som Latin-1, så curl/skript ger UTF-8-bytes
        # medan webbläsarens fetch() ger Latin-1-bytes. Godta båda formerna.
        if not client_token:
            return False
        raw = client_token.encode("latin-1", "replace")
        cands = [TOKEN.encode("utf-8")]
        try:
            lat = TOKEN.encode("latin-1")
            if lat != cands[0]:
                cands.append(lat)
        except UnicodeEncodeError:
            pass
        return any(hmac.compare_digest(raw, c) for c in cands)

    def _csrf_ok(self):
        """CSRF-skydd: verifierar att tillståndsförändrande POST-anrop inte kommer cross-site (Issue #14).

        Origin/Referer jämförs som hel origin – schema, värd och port – så att en sida
        på en annan lokal port inte räknas som samma sajt (Issue #121)."""
        host = self.headers.get("Host")
        if not _is_allowed_host(host):
            return False

        if TOKEN and self._auth_ok():
            return True

        sec_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_site and sec_site not in ("same-origin", "none"):
            return False

        # Bakom en TLS-terminerande proxy är sidans schema https. En cross-origin-
        # förfrågan från en webbläsare kan inte sätta den här headern utan CORS.
        scheme = (self.headers.get("X-Forwarded-Proto") or "http").split(",")[0].strip().lower()
        expected = _origin_of("%s://%s" % (scheme, host))

        origin = self.headers.get("Origin")
        if origin is not None:
            return origin != "null" and expected is not None and _origin_of(origin) == expected

        ref = self.headers.get("Referer")
        if ref:
            return expected is not None and _origin_of(ref) == expected

        # Varken Origin eller Referer: frontendens egen header, eller verktyg (curl,
        # tester) mot loopback utan webbläsarheaders.
        if self.headers.get("X-Requested-With") == "ollama-studio":
            return True
        return _host_name(host) in ("127.0.0.1", "localhost", "::1")

    def _security_headers(self):
        """Säkerhetsheaders mot clickjacking, MIME-sniffing m.m. (Issue #33)."""
        self.send_header("X-Frame-Options", "DENY")
        # Appens egna stilmallar och typsnitt är lokala (Issue #202). https: behålls för
        # förhandsvisningar av genererade sidor – srcdoc-iframes ärver denna policy.
        self.send_header("Content-Security-Policy",
                         "frame-ancestors 'none'; object-src 'none'; base-uri 'none'; "
                         "style-src 'self' 'unsafe-inline' https:; font-src 'self' data: https:")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")

    def send_response(self, *args, **kwargs):
        self._response_started = True
        return super().send_response(*args, **kwargs)

    def _guarded(self, handler):
        """Kör en request-hanterare; ett oväntat fel blir 500 JSON i stället för en bruten
        anslutning med stacktrace (Issue #145)."""
        self._response_started = False
        try:
            return handler()
        except Exception:
            _log.exception("unhandled error for %s", getattr(self, "path", "?"))
            if not getattr(self, "_response_started", False):
                try:
                    self._send_json({"error": "internal error"}, 500)
                except Exception:
                    _log.debug("could not send 500", exc_info=True)

    _VENDOR_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "vendor")
    _VENDOR_TYPES = {".css": "text/css; charset=utf-8", ".woff2": "font/woff2"}

    def _send_vendor(self, name):
        """Lokalt vendorerade stilmallar och typsnitt (Issue #202). Bara platta filnamn
        med kända ändelser – inga undermappar, inga andra filer."""
        import re as _re
        ext = os.path.splitext(name)[1].lower()
        if not _re.fullmatch(r"[A-Za-z0-9_.-]+", name or "") or name.startswith(".") \
                or ext not in self._VENDOR_TYPES:
            return self._send_json({"error": "not found"}, 404)
        full = os.path.join(self._VENDOR_DIR, name)
        if not os.path.isfile(full):
            return self._send_json({"error": "not found"}, 404)
        with open(full, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", self._VENDOR_TYPES[ext])
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=604800")
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, obj, status=200):
        try:
            body = json.dumps(obj, allow_nan=False).encode("utf-8")
        except ValueError:
            _log.error("non-finite JSON value in response", exc_info=True)
            status = 500
            body = b'{"error": "internal error"}'
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _upstream_get(self, path, base=None, timeout=8):
        b_url = (base or _backends.PRIMARY["url"]).rstrip("/")
        from studio.llama_bridge import detect_backend_type, llama_server_models, llama_server_version
        if detect_backend_type(b_url, timeout=timeout) == "llama_server":
            if path in ("/api/tags", "/api/models"):
                return {"models": llama_server_models(b_url, timeout=timeout)}
            if path in ("/api/version", "/version"):
                return llama_server_version(b_url, timeout=timeout)
        req = urllib.request.Request(b_url + path)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _proxy_stream(self, upstream_path, payload, base=None):
        """POSTa till en Ollama-backend (eller Antigravity / llama-server) och strömma NDJSON-svaret rad för rad till webbläsaren."""
        m_str = str(payload.get("model") or "")
        if m_str.startswith("antigravity:") or m_str.startswith("gemini:") or m_str.startswith("claude:"):
            from studio.antigravity_bridge import AntigravityStream
            try:
                upstream = AntigravityStream(payload.get("messages") or [], m_str)
            except Exception as e:
                return self._send_json({"error": str(e)}, 502)
        elif m_str.startswith("omniroute:"):
            from studio.omniroute_bridge import OmniRouteStream
            try:
                upstream = OmniRouteStream(payload.get("messages") or [], m_str,
                                           opts=payload.get("options"))
            except Exception as e:
                return self._send_json({"error": str(e)}, 502)
        else:
            b_url = (base or _backends.PRIMARY["url"]).rstrip("/")
            from studio.llama_bridge import detect_backend_type, LlamaServerStream
            if detect_backend_type(b_url) == "llama_server" and upstream_path == "/api/chat":
                try:
                    upstream = LlamaServerStream(b_url, payload.get("messages") or [],
                                                 model=payload.get("model"),
                                                 opts=payload.get("options"))
                except Exception as e:
                    return self._send_json({"error": str(e)}, 502)
            else:
                try:
                    body = json.dumps(payload).encode()
                    req = urllib.request.Request(b_url + upstream_path, data=body,
                                                 method="POST",
                                                 headers={"Content-Type": "application/json"})
                    upstream = urllib.request.urlopen(req, timeout=120)
                except Exception as e:
                    return self._send_json({"error": str(e)}, 502)

        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        try:
            for raw in upstream:
                if not raw:
                    continue
                self.wfile.write(raw if raw.endswith(b"\n") else raw + b"\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            # Webbläsaren avbröt – sluta strömma
            pass
        except Exception as e:
            _log.warning("upstream stream failed", exc_info=True)
            try:
                self._emit({"error": "Uppströmsfel: %s" % e})
            except (BrokenPipeError, ConnectionResetError):
                pass
        finally:
            try:
                upstream.close()
            except Exception:
                _log.debug("ignored exception", exc_info=True)
                pass

    def _emit(self, obj):
        """Skicka en NDJSON-rad till webbläsaren."""
        self.wfile.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        self.wfile.flush()

    def _emit_content(self, text):
        self._emit({"message": {"content": text}})

    # ---- Chatt med auto-webbsök -----------------------------------------
    def _open_chat_stream(self, messages, model, opts, base):
        """Öppna en strömmande chatt mot en Ollama-backend, llama-server, Antigravity eller OmniRoute."""
        m_str = str(model or "")
        if m_str.startswith("antigravity:") or m_str.startswith("gemini:") or m_str.startswith("claude:"):
            from studio.antigravity_bridge import AntigravityStream
            return AntigravityStream(messages, m_str)
        if m_str.startswith("omniroute:"):
            from studio.omniroute_bridge import OmniRouteStream
            return OmniRouteStream(messages, m_str, opts=opts)

        b_url = (base or _backends.PRIMARY["url"]).rstrip("/")
        from studio.llama_bridge import detect_backend_type, LlamaServerStream
        if detect_backend_type(b_url) == "llama_server":
            return LlamaServerStream(b_url, messages, model=model, opts=opts)

        payload = {"model": model, "messages": messages, "stream": True}
        if opts:
            payload["options"] = opts
        if keep_alive_value():
            payload["keep_alive"] = keep_alive_value()
        body = json.dumps(payload).encode()
        req = urllib.request.Request(b_url + "/api/chat", data=body,
                                     method="POST",
                                     headers={"Content-Type": "application/json"})
        return urllib.request.urlopen(req, timeout=300)


def _s(data, key, default=""):
    """Ett strängfält ur en JSON-kropp, strippat. Icke-strängar (tal, listor, objekt)
    blir default – de får aldrig nå .strip() och krascha hanteraren (Issue #145)."""
    v = data.get(key) if isinstance(data, dict) else None
    return v.strip() if isinstance(v, str) else default
