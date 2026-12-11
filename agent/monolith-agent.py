#!/usr/bin/env python3
"""MONOLITH agent tools: web search, web pages, a terminal and your files, for the MONOLITH chat.

  monolith-agent.py serve     OpenAPI tool server on 127.0.0.1:8832 (add it to Open WebUI as a tool server)
  monolith-agent.py token     print the bearer token Open WebUI needs

Runs as the desktop user, never as root, so it can do what you can do and nothing more.
Anything that touches security (sudo, keys, passwords, SSH, firewall, opening ports, wiping your home)
or money (payments, purchases, wallets, banking) is NOT run: it is held in the dashboard until you approve it.
Stdlib only.
"""
import html
import html.parser
import json
import os
import re
import secrets
import subprocess
import sys
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOME = os.path.expanduser("~")
DATA = os.environ.get("MONO_DATA", f"{HOME}/monolith")
STATE = f"{DATA}/state/agent"
TOKEN_FILE = f"{STATE}/token"
SELFDEV = os.environ.get("MONOLITH_SELFDEV_URL", "http://127.0.0.1:8831")
SELFDEV_TOKEN = f"{DATA}/state/selfdev/token"
PORT = int(os.environ.get("MONOLITH_AGENT_PORT", "8832"))
UA = "Mozilla/5.0 (X11; Linux x86_64) MONOLITH-agent/2.0"
MAX_OUT = 12000
os.makedirs(STATE, exist_ok=True)

# ---------- the approval gate ----------
SECURITY = re.compile(
    r"(\bsudo\b|\bsu\s|\bpasswd\b|\bchpasswd\b|\busermod\b|\buseradd\b|\bvisudo\b|sudoers|"
    r"\bssh\b|\bscp\b|\bssh-keygen\b|authorized_keys|\.ssh/|\.gnupg|\bgpg\b|keyring|secret-tool|"
    r"\bufw\b|iptables|nftables|firewall-cmd|0\.0\.0\.0|--host\s+0|port[-_ ]?forward|ngrok|cloudflared|"
    r"\bchmod\s+[0-7]*7[0-7]*\b|\bchmod\s+[ugoa]*\+s|\bchown\b|"
    r"api[_-]?key|access[_-]?token|auth[_-]?token|password|credential|"
    r"rm\s+-[a-z]*r[a-z]*f?\s+(/|~|\$HOME)(\s|$|/\*))", re.I)
MONEY = re.compile(
    r"(stripe|paypal|venmo|zelle|payment|checkout|purchase|\bbuy\b|\border\b.*(api|place)|billing|invoice|"
    r"wallet|crypto|bitcoin|\beth\b|\bbank\b|credit card|card number|transfer funds)", re.I)
PROTECTED_PATHS = re.compile(r"(/\.ssh/|/\.gnupg/|/\.config/monolith/|/state/(selfdev|agent)/|sudoers|/\.netrc$|\.env$|credentials)")


def gate(text):
    why = []
    for name, rx in (("security", SECURITY), ("money", MONEY)):
        hits = sorted({m.group(0).strip().lower() for m in rx.finditer(text)})
        if hits:
            why.append(f"{name}: " + ", ".join(hits[:6]))
    return why


def hold(command, why, reasons):
    """Hand a command to the dashboard's approval list. Returns the waiting message."""
    try:
        tok = open(SELFDEV_TOKEN).read().strip()
        req = urllib.request.Request(f"{SELFDEV}/approvals/hold", method="POST",
                                     data=json.dumps({"command": command, "why": why, "reasons": reasons}).encode(),
                                     headers={"Content-Type": "application/json", "X-Selfdev-Token": tok})
        with urllib.request.urlopen(req, timeout=15) as r:
            aid = json.load(r)["id"]
    except Exception as e:
        return f"HELD, but the approval list could not be reached ({type(e).__name__}). Nothing was run. Ask your user to run it."
    return (f"HELD FOR APPROVAL (approval id {aid}): this touches " + "; ".join(reasons) + ". Nothing was run. "
            "Tell your user it is waiting in the dashboard (Settings > MONOLITH). After they approve, call check_approval with this id to see the output.")


# ---------- tools ----------
def clip(s, n=MAX_OUT):
    s = str(s)
    return s if len(s) <= n else s[:n] + f"\n...[cut {len(s) - n} more characters]"


class _Text(html.parser.HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head", "nav", "footer"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip, self.links = [], 0, []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag in ("p", "br", "div", "li", "h1", "h2", "h3", "h4", "tr"):
            self.out.append("\n")
        if tag == "a":
            href = dict(attrs).get("href")
            if href and href.startswith("http") and len(self.links) < 40:
                self.links.append(href)

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)

    def text(self):
        t = re.sub(r"[ \t\r\f\v]+", " ", "".join(self.out))
        return re.sub(r"\n\s*\n+", "\n\n", t).strip()


def _get(url, timeout=25, limit=3_000_000):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        ctype = r.headers.get("Content-Type", "")
        return r.status, ctype, r.read(limit).decode("utf-8", "replace")


SEARXNG = os.environ.get("MONOLITH_SEARXNG_URL", "http://127.0.0.1:8888")


def searxng_search(q, n):
    """MONOLITH's own SearXNG (add-on), when it is running. None when it is not."""
    try:
        _, _, page = _get(SEARXNG + "/search?format=json&q=" + urllib.parse.quote(q), timeout=20)
        res = json.loads(page).get("results") or []
    except Exception:
        return None
    rows = ["%d. %s\n   %s\n   %s" % (i + 1, r.get("title", ""), r.get("url", ""), (r.get("content") or "").strip())
            for i, r in enumerate(res[:n])]
    return "\n".join(rows) or None


def web_search(query, max_results=8):
    """Search the web (MONOLITH's SearXNG when it is on, otherwise DuckDuckGo). Title, link and snippet per result."""
    q = str(query or "").strip()
    if not q:
        return "give me something to search for"
    found = searxng_search(q, int(max_results or 8))
    if found:
        return found
    _, _, page = _get("https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(q))
    rows = []
    for m in re.finditer(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>.*?'
                         r'(?:<a[^>]+class="result__snippet"[^>]*>(.*?)</a>)?', page, re.S):
        link = m.group(1)
        if "uddg=" in link:
            link = urllib.parse.unquote(urllib.parse.parse_qs(urllib.parse.urlparse(link).query).get("uddg", [link])[0])
        title = html.unescape(re.sub("<[^>]+>", "", m.group(2))).strip()
        snip = html.unescape(re.sub("<[^>]+>", "", m.group(3) or "")).strip()
        rows.append(f"{len(rows) + 1}. {title}\n   {link}\n   {snip}")
        if len(rows) >= int(max_results or 8):
            break
    return "\n".join(rows) or "no results (the search page may have changed, or the network is down)"


MEMORY = os.environ.get("MONOLITH_MEMORY_URL", "http://127.0.0.1:8834")


def memory_search(query):
    """Search the user's long-term memory (facts and rules). Use before answering anything about the user or their world."""
    try:
        _, _, page = _get(MEMORY + "/search?q=" + urllib.parse.quote(str(query or "")), timeout=30)
        return page[:12000]
    except Exception as e:
        return "memory is not reachable (%s): run  sudo monolith-memory setup" % e


def memory_remember(fact, about="", importance=3):
    """Save one durable fact the user stated (a decision, a preference, a correction) to long-term memory."""
    body = json.dumps({"fact": fact, "about": about or None, "importance": importance or 3, "source": "agent"}).encode()
    try:
        req = urllib.request.Request(MEMORY + "/remember", data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read().decode()[:2000]
    except Exception as e:
        return "could not save (%s)" % e


def fetch_url(url, max_chars=12000):
    """Open a web page and return its readable text (and the links on it)."""
    u = str(url or "").strip()
    if not re.match(r"https?://", u):
        return "give a full http(s) address"
    status, ctype, body = _get(u)
    if "html" in ctype or body.lstrip().startswith("<"):
        p = _Text()
        p.feed(body)
        text = p.text() + ("\n\nLINKS:\n" + "\n".join(p.links) if p.links else "")
    else:
        text = body
    return f"HTTP {status} {u}\n\n" + clip(text, int(max_chars or 12000))


def run_command(command, timeout=120, cwd=""):
    """Run a shell command on this computer, as you. Security or money commands wait for you's approval."""
    cmd = str(command or "").strip()
    if not cmd:
        return "no command given"
    why = gate(cmd)
    if why:
        return hold(cmd, "agent wants to run a command", why)
    t = max(1, min(int(timeout or 120), 1800))
    wd = os.path.expanduser(cwd) if cwd else HOME
    try:
        p = subprocess.run(["bash", "-lc", cmd], capture_output=True, text=True, timeout=t, cwd=wd)
    except subprocess.TimeoutExpired:
        return f"timed out after {t}s (raise timeout, up to 1800, for long jobs)"
    out = (p.stdout or "") + (("\n[stderr]\n" + p.stderr) if p.stderr.strip() else "")
    return f"exit {p.returncode}\n" + clip(out.strip() or "(no output)")


def _path(p):
    return os.path.realpath(os.path.expanduser(str(p or "~")))


def read_file(path, start=1, count=400):
    """Read a text file with line numbers (any file you can read)."""
    p = _path(path)
    if PROTECTED_PATHS.search(p):
        return "that file holds keys or MONOLITH's own guardrails; ask your user to open it"
    start, count = max(1, int(start or 1)), max(1, min(int(count or 400), 2000))
    with open(p, errors="replace") as f:
        lines = f.readlines()
    seg = lines[start - 1:start - 1 + count]
    body = "".join(f"{i:>6}  {ln}" for i, ln in enumerate(seg, start))
    return clip(f"{p}: lines {start}-{start + len(seg) - 1} of {len(lines)}\n{body}", 40000)


def write_file(path, content, append=False):
    """Create, overwrite or append to a file in your home folder."""
    p = _path(path)
    if not (p == HOME or p.startswith(HOME + os.sep)):
        return "I can only write inside your home folder; for system files, use run_command (it may need you's approval)"
    if PROTECTED_PATHS.search(p):
        return hold(f"write {len(str(content))} characters to {p}", "agent wants to change a protected file",
                    ["security: protected file " + p.replace(HOME, "~")])
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a" if append else "w") as f:
        f.write(str(content))
    return f"{'appended to' if append else 'wrote'} {p} ({len(str(content))} characters)"


def list_dir(path="~"):
    """List a folder: kind, size and name of each entry."""
    p = _path(path)
    rows = []
    for n in sorted(os.listdir(p))[:500]:
        q = os.path.join(p, n)
        try:
            kind = "dir " if os.path.isdir(q) else "link" if os.path.islink(q) else "file"
            size = os.path.getsize(q) if kind == "file" else 0
        except OSError:
            kind, size = "????", 0
        rows.append(f"{kind} {size:>12}  {n}")
    return f"{p}\n" + ("\n".join(rows) or "(empty)")


def check_approval(id):
    """See whether you approved a held action, and its output."""
    try:
        tok = open(SELFDEV_TOKEN).read().strip()
        req = urllib.request.Request(f"{SELFDEV}/approvals/result", method="POST", data=b"{}",
                                     headers={"X-Selfdev-Token": tok, "X-Approval-Id": str(id)})
        with urllib.request.urlopen(req, timeout=15) as r:
            it = json.load(r)
    except Exception as e:
        return f"could not reach the approval list: {type(e).__name__}"
    if it.get("error"):
        return it["error"]
    return f"{it.get('state', '?').upper()}" + (f"\n{it['result']}" if it.get("result") else "")


TOOLS = {
    "memory_search": (memory_search, {"query": "string"}, ["query"]),
    "memory_remember": (memory_remember, {"fact": "string", "about": "string", "importance": "integer"}, ["fact"]),
    "web_search": (web_search, {"query": "string", "max_results": "integer"}, ["query"]),
    "fetch_url": (fetch_url, {"url": "string", "max_chars": "integer"}, ["url"]),
    "run_command": (run_command, {"command": "string", "timeout": "integer", "cwd": "string"}, ["command"]),
    "read_file": (read_file, {"path": "string", "start": "integer", "count": "integer"}, ["path"]),
    "write_file": (write_file, {"path": "string", "content": "string", "append": "boolean"}, ["path", "content"]),
    "list_dir": (list_dir, {"path": "string"}, []),
    "check_approval": (check_approval, {"id": "string"}, ["id"]),
}


def openapi():
    paths = {}
    for name, (fn, props, req) in TOOLS.items():
        paths[f"/{name}"] = {"post": {
            "operationId": name, "summary": (fn.__doc__ or name).strip().split("\n")[0],
            "description": (fn.__doc__ or "").strip(),
            "requestBody": {"required": True, "content": {"application/json": {"schema": {
                "type": "object", "properties": {k: {"type": v} for k, v in props.items()}, "required": req}}}},
            "responses": {"200": {"description": "result", "content": {"application/json": {"schema": {
                "type": "object", "properties": {"result": {"type": "string"}}}}}}}}}
    return {"openapi": "3.1.0",
            "info": {"title": "MONOLITH agent", "version": "2.0",
                     "description": "Web search, web pages, a terminal and files on this computer. "
                                    "Security and money actions wait for you's approval."},
            "servers": [{"url": f"http://127.0.0.1:{PORT}"}],
            "components": {"securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}},
            "security": [{"bearer": []}], "paths": paths}


def token():
    if not os.path.exists(TOKEN_FILE):
        fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, secrets.token_hex(24).encode())
        os.close(fd)
    return open(TOKEN_FILE).read().strip()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _authed(self):
        return secrets.compare_digest(self.headers.get("Authorization", ""), "Bearer " + token())

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/health":
            return self._send(200, {"ok": True})
        if path in ("/openapi.json", "/openapi"):
            return self._send(200, openapi())
        self._send(404, {"error": "not found"})

    def do_POST(self):
        name = self.path.split("?")[0].strip("/")
        if name not in TOOLS:
            return self._send(404, {"error": f"unknown tool {name}"})
        if not self._authed():
            return self._send(401, {"error": "bad or missing bearer token"})
        try:
            args = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0") or 0)) or b"{}")
        except ValueError:
            return self._send(400, {"error": "bad json"})
        fn, props, _ = TOOLS[name]
        kw = {k: v for k, v in (args or {}).items() if k in props and v is not None}
        try:
            out = fn(**kw)
        except Exception as e:
            out = f"ERROR in {name}: {type(e).__name__}: {e}"
        self._send(200, {"result": out})


def main():
    a = sys.argv[1:]
    if not a or a[0] == "serve":
        token()
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        print(f"MONOLITH agent tools on http://127.0.0.1:{PORT} (openapi: /openapi.json)", flush=True)
        srv.serve_forever()
    elif a[0] == "token":
        print(token())
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
