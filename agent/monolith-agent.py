#!/usr/bin/env python3
"""MONOLITH agent tools: web search, web pages, a terminal and your files, for the MONOLITH chat.

  monolith-agent.py serve     OpenAPI tool server on 127.0.0.1:8832 (add it to Open WebUI as a tool server)
  monolith-agent.py token     print the bearer token Open WebUI needs
  monolith-agent.py link      (root) hand these tools to Open WebUI's MONOLITH models, no copy-paste of keys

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


# ---------- hand the tools to Open WebUI (run as root by the updater) ----------
OWUI_TOOL_ID = "monolith_hands"
OWUI_TOOL = r'''
"""
title: MONOLITH Hands
author: MONOLITH
version: 1.0
description: Terminal, files, git, web search and long-term memory on this computer, through the MONOLITH agent (security and money actions wait for approval in the dashboard).
"""
import asyncio, json, urllib.request
from pydantic import BaseModel, Field


class Tools:
    class Valves(BaseModel):
        base_url: str = Field(default="http://127.0.0.1:__PORT__", description="MONOLITH agent on the host")
        token: str = Field(default="", description="Set by MONOLITH")

    def __init__(self):
        self.valves = self.Valves()

    def _call(self, name, args, timeout):
        body = json.dumps({k: v for k, v in args.items() if v is not None}).encode()
        req = urllib.request.Request(self.valves.base_url.rstrip("/") + "/" + name, data=body, method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + self.valves.token})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r).get("result", "")
        except Exception as e:
            return f"MONOLITH agent not answering ({type(e).__name__}: {e}). On the computer: systemctl status monolith-agent"

    async def _go(self, emit, label, name, args, timeout=200):
        if emit:
            await emit({"type": "status", "data": {"description": label, "done": False}})
        out = await asyncio.to_thread(self._call, name, args, timeout)
        if emit:
            await emit({"type": "status", "data": {"description": label, "done": True}})
        return out

    async def run_command(self, command: str, cwd: str = "", timeout: int = 120, __event_emitter__=None) -> str:
        """
        Run a bash command on the user's own Linux computer, as the user (git, ls, grep, python, builds, anything).
        Use it to look at local git repos (for example: cd ~/Documents/code/monolith && git status), find files, and run code.
        Security or money commands are not run; they wait for the user's approval in the MONOLITH dashboard.
        :param command: The bash command.
        :param cwd: Folder to run in (default: home).
        :param timeout: Seconds to allow (default 120, max 1800).
        """
        return await self._go(__event_emitter__, "⌨ " + command[:80], "run_command", {"command": command, "cwd": cwd, "timeout": timeout}, max(60, min(int(timeout or 120), 1800)) + 30)

    async def read_file(self, path: str, start: int = 1, count: int = 400, __event_emitter__=None) -> str:
        """
        Read a text file on the user's computer, with line numbers.
        :param path: File path, ~ allowed.
        :param start: First line (default 1).
        :param count: How many lines (default 400).
        """
        return await self._go(__event_emitter__, "📄 " + path, "read_file", {"path": path, "start": start, "count": count})

    async def write_file(self, path: str, content: str, append: bool = False, __event_emitter__=None) -> str:
        """
        Create, overwrite or append to a file in the user's home folder.
        :param path: File path, ~ allowed.
        :param content: The text to write.
        :param append: Add to the end instead of replacing.
        """
        return await self._go(__event_emitter__, "✏ " + path, "write_file", {"path": path, "content": content, "append": append})

    async def list_dir(self, path: str = "~", __event_emitter__=None) -> str:
        """
        List a folder on the user's computer.
        :param path: Folder path (default: home).
        """
        return await self._go(__event_emitter__, "📁 " + path, "list_dir", {"path": path})

    async def web_search(self, query: str, max_results: int = 8, __event_emitter__=None) -> str:
        """
        Search the web (private SearXNG on this computer). Use for anything current.
        :param query: What to search for.
        :param max_results: How many results (default 8).
        """
        return await self._go(__event_emitter__, "🔎 " + query, "web_search", {"query": query, "max_results": max_results})

    async def fetch_url(self, url: str, max_chars: int = 12000, __event_emitter__=None) -> str:
        """
        Read a web page as text.
        :param url: The address.
        :param max_chars: How much text to return (default 12000).
        """
        return await self._go(__event_emitter__, "🌐 " + url[:80], "fetch_url", {"url": url, "max_chars": max_chars})

    async def memory_search(self, query: str, __event_emitter__=None) -> str:
        """
        Search the user's long-term memory (shared by every model and harness on this computer). Use before answering anything about the user, their businesses, projects, people, boats or machines.
        :param query: Two or three words.
        """
        return await self._go(__event_emitter__, "🧠 " + query, "memory_search", {"query": query})

    async def memory_remember(self, fact: str, about: str = "", importance: int = 3, __event_emitter__=None) -> str:
        """
        Save one durable fact the user stated, or something they asked you to remember. Never passwords, keys or account numbers.
        :param fact: One fact, in plain words.
        :param about: Who or what it is about.
        :param importance: 1 to 5.
        """
        return await self._go(__event_emitter__, "🧠 saving", "memory_remember", {"fact": fact, "about": about, "importance": importance})

    async def check_approval(self, id: str, __event_emitter__=None) -> str:
        """
        See whether the user approved a held action, and its output.
        :param id: The approval id the held action gave.
        """
        return await self._go(__event_emitter__, "⏳ approval " + id, "check_approval", {"id": id})
'''.replace("__PORT__", str(PORT))

OWUI_LINK = r"""
import json, sqlite3, sys, time
inp = json.loads(sys.stdin.read())
TID = inp["id"]
db = sqlite3.connect("/app/backend/data/webui.db")
cols = [r[1] for r in db.execute("pragma table_info(tool)")]
if not cols:
    print(json.dumps({"ok": False, "why": "Open WebUI has no tool table"})); sys.exit()
admin = db.execute("select id from user where role='admin' order by created_at limit 1").fetchone()
uid = admin[0] if admin else ""
now = int(time.time())
meta = json.dumps({"description": "Terminal, files, git, web search and memory on this computer.",
                   "manifest": {"title": "MONOLITH Hands", "version": "1.0"}})
row = db.execute("select id from tool where id=?", (TID,)).fetchone()
vals = {"id": TID, "user_id": uid, "name": "MONOLITH Hands", "content": inp["code"], "specs": json.dumps(inp["specs"]),
        "meta": meta, "valves": json.dumps(inp["valves"]), "created_at": now, "updated_at": now}
if "access_control" in cols and not row:
    vals["access_control"] = None
use = {k: v for k, v in vals.items() if k in cols}
if row:
    keep = {k: v for k, v in use.items() if k not in ("id", "created_at", "user_id")}
    db.execute("update tool set " + ",".join(k + "=?" for k in keep) + " where id=?", list(keep.values()) + [TID])
else:
    db.execute("insert into tool (" + ",".join(use) + ") values (" + ",".join("?" * len(use)) + ")", list(use.values()))

def js(x):
    try:
        v = json.loads(x) if x else {}
        return json.loads(v) if isinstance(v, str) else (v or {})
    except Exception:
        return {}

mcols = [r[1] for r in db.execute("pragma table_info(model)")]
done = []
if mcols:
    have = {r[0]: r for r in db.execute("select id, name, meta, params from model").fetchall()}
    want = set(inp["models"]) | {i for i, r in have.items() if "monolith" in ((r[1] or "") + i).lower()}
    for mid in sorted(want):
        r = have.get(mid)
        m, prm = (js(r[2]), js(r[3])) if r else ({}, {})
        ids = m.get("toolIds") or []
        if TID not in ids:
            ids.append(TID)
        m["toolIds"] = ids
        prm.setdefault("function_calling", "native")
        if r:
            db.execute("update model set meta=?, params=?, updated_at=? where id=?", (json.dumps(m), json.dumps(prm), now, mid))
        else:
            m.setdefault("description", "MONOLITH local brain")
            v = {"id": mid, "user_id": uid, "base_model_id": None, "name": mid, "meta": json.dumps(m), "params": json.dumps(prm),
                 "access_control": None, "is_active": 1, "created_at": now, "updated_at": now}
            u = {k: x for k, x in v.items() if k in mcols}
            db.execute("insert into model (" + ",".join(u) + ") values (" + ",".join("?" * len(u)) + ")", list(u.values()))
        done.append(mid)
db.commit()
print(json.dumps({"ok": True, "tool": "updated" if row else "installed", "models": done}))
"""


def owui_specs():
    specs = []
    hide = set()
    for name, (fn, props, req) in TOOLS.items():
        if name in hide:
            continue
        specs.append({"name": name, "description": (fn.__doc__ or name).strip(),
                      "parameters": {"type": "object", "properties": {k: {"type": v} for k, v in props.items()}, "required": req}})
    return specs


def brain_models():
    for port in (os.environ.get("MONOLITH_PORT", "18080"), "18080"):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/models", timeout=10) as r:
                return [m["id"] for m in json.load(r).get("data", []) if m.get("id")]
        except Exception:
            pass
    return []


def link():
    """Register MONOLITH Hands in Open WebUI and switch it on for the MONOLITH models. Safe to repeat."""
    try:
        names = subprocess.run(["docker", "ps", "--format", "{{.Names}} {{.Image}}"], capture_output=True, text=True, timeout=20).stdout.split("\n")
    except Exception as e:
        return {"ok": False, "why": f"docker: {e}"}
    webui = next((ln.split()[0] for ln in names if "open-webui" in ln), None)
    if not webui:
        return {"ok": False, "why": "Open WebUI is not running (it starts when the chat app is Open WebUI)"}
    payload = json.dumps({"id": OWUI_TOOL_ID, "code": OWUI_TOOL, "specs": owui_specs(), "models": brain_models(),
                          "valves": {"base_url": f"http://127.0.0.1:{PORT}", "token": token()}})
    p = subprocess.run(["docker", "exec", "-i", "-w", "/app/backend", webui, "python3", "-c", OWUI_LINK],
                       input=payload, capture_output=True, text=True, timeout=90)
    last = (p.stdout or "").strip().splitlines()
    try:
        out = json.loads(last[-1]) if last else {"ok": False, "why": (p.stderr or "no answer")[-400:]}
    except ValueError:
        out = {"ok": False, "why": last[-1][-400:]}
    if out.get("ok"):  # Open WebUI caches models and tools; a restart makes the change show up
        subprocess.run(["docker", "restart", webui], capture_output=True, timeout=120)
    return out


def main():
    a = sys.argv[1:]
    if not a or a[0] == "serve":
        token()
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        print(f"MONOLITH agent tools on http://127.0.0.1:{PORT} (openapi: /openapi.json)", flush=True)
        srv.serve_forever()
    elif a[0] == "token":
        print(token())
    elif a[0] == "link":
        print(json.dumps(link()))
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
