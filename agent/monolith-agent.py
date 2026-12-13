#!/usr/bin/env python3
"""MONOLITH Hands: the terminal, every file, a real browser, web search and the shared memory, for every harness and model.

  monolith-agent.py serve     OpenAPI tool server on 127.0.0.1:8832 (add it to Open WebUI as a tool server)
  monolith-agent.py token     print the bearer token Open WebUI needs
  monolith-agent.py mcp       the same tools as an MCP server on stdio (DSH, Hermes, Claude Code, any MCP harness)
  monolith-agent.py call T J  run tool T with JSON arguments J from any shell (monolith-hands call ...)
  monolith-agent.py tools     list the tools
  monolith-agent.py link      (root) hand these tools to Open WebUI's MONOLITH models, no copy-paste of keys

Runs as the desktop user, never as root, so it can do what you can do and nothing more.
Anything that touches security (sudo, keys, passwords, SSH, firewall, opening ports, wiping your home)
or money (payments, purchases, wallets, banking) is NOT run: it is held in the dashboard until you approve it.
Stdlib only.
"""
import glob
import html
import html.parser
import json
import os
import re
import secrets
import subprocess
import sys
import time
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
            "Tell your user it is waiting for their OK in the MONOLITH dashboard (Harness tab > Hands, or the yellow badge). After they approve, call check_approval with this id to see the output.")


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
    """Run a bash command on this computer, as the user (git, builds, scripts, anything). Commands the user has not
    allowed wait for approval in the MONOLITH dashboard; read-only basics (ls, cat, grep, find, git status/log/diff...) run at once."""
    cmd = str(command or "").strip()
    if not cmd:
        return "no command given"
    verdict, why = command_verdict(cmd)
    if verdict == "deny":
        return "NOT RUN: " + why
    if verdict == "ask":
        return hold(cmd if not cwd else f"cd {sh_quote(cwd)} && {cmd}", "agent wants to run a command", why)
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
    """Read a text file anywhere on the computer, with line numbers."""
    if perms()["read"] == "off":
        return "reading files is switched off in the MONOLITH dashboard (Harness > Hands)"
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
    """Create, overwrite or append to a text file (waits for approval unless the user allowed writing)."""
    p = _path(path)
    return file_op("write", {"path": p, "content": str(content), "append": bool(append)},
                   f"{'append to' if append else 'write'} {p.replace(HOME, '~')} ({len(str(content))} characters)")


def list_dir(path="~"):
    """List any folder on the computer: kind, size and name of each entry."""
    if perms()["read"] == "off":
        return "reading files is switched off in the MONOLITH dashboard (Harness > Hands)"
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


# ---------- permissions (Harness > Hands in the dashboard edits this file) ----------
CONF_DIR = os.environ.get("MONOLITH_CONF", f"{HOME}/.config/monolith")
HANDS_FILE = f"{CONF_DIR}/hands.json"
PENDING = f"{STATE}/pending"
SAFE_COMMANDS = [
    "ls", "ll", "cat", "head", "tail", "less", "more", "grep", "egrep", "rg", "find", "fd", "locate", "pwd", "echo", "printf",
    "wc", "file", "stat", "tree", "du", "df", "free", "uname", "date", "whoami", "id", "hostname", "which", "type", "whereis",
    "ps", "pgrep", "uptime", "nvidia-smi", "lsblk", "lscpu", "lspci", "lsusb", "sensors", "ip a", "ip addr", "ip route",
    "git status", "git log", "git diff", "git show", "git branch", "git remote", "git rev-parse", "git ls-files", "git blame",
    "git tag", "git describe", "git config --get", "git stash list", "git rev-list", "git shortlog", "git count-objects", "git reflog",
    "git grep", "git cat-file", "git name-rev", "git for-each-ref", "git worktree list", "git fetch --dry-run", "sort", "uniq", "cut", "tr", "jq", "column", "realpath",
    "readlink", "basename", "dirname", "md5sum", "sha256sum", "diff", "cmp", "journalctl", "systemctl status",
    "systemctl is-active", "systemctl list-units", "docker ps", "python3 --version", "node --version", "env", "printenv",
    "monolith models list", "monolith-memory search", "monolith-memory boot", "monolith-memory recent", "cd", "true", "test",
]
RISKY_FLAGS = re.compile(r"(\s-delete\b|\s-exec\b|\s-execdir\b|\s-ok\b|\s-fprint|\s-D\b|\s--delete\b|\s-d\s|\s--force\b|\s-f\b)")
DEFAULT_PERMS = {"read": "allow", "write": "ask", "edit": "ask", "move": "ask", "delete": "ask", "commands": "ask",
                 "browser": "allow", "studio": "allow", "allow_commands": SAFE_COMMANDS,
                 "deny_commands": ["rm -rf /", "rm -rf ~", "rm -rf $HOME", "mkfs", "dd if=", ":(){", "shutdown", "reboot", "poweroff",
                                   "chmod -R 777 /", "> /dev/sd", "of=/dev/"]}
MODES = ("allow", "ask", "off")


def perms():
    p = json.loads(json.dumps(DEFAULT_PERMS))
    try:
        mine = json.load(open(HANDS_FILE))
        for k, v in mine.items():
            if k in ("allow_commands", "deny_commands") and isinstance(v, list):
                p[k] = [str(x).strip() for x in v if str(x).strip()]
            elif k in p and v in MODES:
                p[k] = v
    except (OSError, ValueError):
        pass
    return p


def sh_quote(s):
    return "'" + str(s).replace("'", "'\"'\"'") + "'"


def command_verdict(cmd):
    """allow / ask / deny, and why."""
    p = perms()
    low = re.sub(r"\s+", " ", cmd.strip())
    for d in p["deny_commands"]:
        if d and d in low:
            return "deny", f"'{d}' is on the never-run list"
    if p["commands"] == "off":
        return "deny", "the terminal is switched off in the MONOLITH dashboard (Harness > Hands)"
    why = gate(cmd)
    if why:
        return "ask", why
    if p["commands"] == "allow":
        return "allow", []
    rest = re.sub(r"\d?>\s*/dev/null|2>&1|&>\s*/dev/null", "", low)
    if re.search(r"`|\$\(|>|<\(|\bsudo\b|\beval\b|\bxargs\b", rest):
        return "ask", ["not on the allowed list: writes, substitutions or xargs"]
    for seg in re.split(r"\|\||&&|;|\||\n|&", rest):
        seg = seg.strip()
        if not seg:
            continue
        if RISKY_FLAGS.search(" " + seg) and not seg.startswith(("grep", "rg", "cut", "sort", "head", "tail", "git log", "git diff", "date", "df", "du", "ls")):
            return "ask", [f"not on the allowed list: {seg[:80]}"]
        seg = re.sub(r"^git\s+(?:-C\s+\S+\s+|--no-pager\s+|-c\s+\S+\s+)+", "git ", seg)  # git -C <repo> log == git log
        if not any(seg == a or seg.startswith(a + " ") for a in p["allow_commands"]):
            return "ask", [f"not on the allowed list: {seg.split()[0] if seg.split() else seg}"]
    return "allow", []


def file_op(kind, args, desc):
    """Do a file change now, or stage it and hold it for approval, per Hands permissions."""
    mode = perms()[{"write": "write", "copy": "write", "mkdir": "write", "edit": "edit", "move": "move", "delete": "delete"}[kind]]
    for k in ("path", "src", "dst"):
        if k in args and PROTECTED_PATHS.search(args[k]):
            mode = "ask" if mode != "off" else "off"
    if mode == "off":
        return f"NOT DONE: {kind} is switched off in the MONOLITH dashboard (Harness > Hands)"
    if mode == "allow":
        return do_file_op(kind, args)
    os.makedirs(PENDING, mode=0o700, exist_ok=True)
    rid = secrets.token_hex(6)
    with open(os.path.join(PENDING, rid + ".json"), "w") as f:
        json.dump({"kind": kind, "args": args, "desc": desc}, f)
    return hold(f"{sys.executable} {os.path.realpath(__file__)} apply {rid}", "agent wants to " + desc, [desc])


def _trash(p):
    if subprocess.run(["gio", "trash", p], capture_output=True).returncode == 0:
        return "moved to the Trash (restore it from Files > Trash)"
    t = os.path.join(HOME, ".local/share/Trash")
    os.makedirs(f"{t}/files", exist_ok=True)
    os.makedirs(f"{t}/info", exist_ok=True)
    base = os.path.basename(p.rstrip("/")) or "item"
    name, n = base, 1
    while os.path.exists(f"{t}/files/{name}"):
        n += 1
        name = f"{base}.{n}"
    with open(f"{t}/info/{name}.trashinfo", "w") as f:
        f.write(f"[Trash Info]\nPath={urllib.parse.quote(p)}\nDeletionDate={__import__('time').strftime('%Y-%m-%dT%H:%M:%S')}\n")
    os.rename(p, f"{t}/files/{name}")
    return "moved to the Trash (restore it from Files > Trash)"


def do_file_op(kind, a):
    import shutil
    if kind == "write":
        os.makedirs(os.path.dirname(a["path"]) or "/", exist_ok=True)
        with open(a["path"], "a" if a.get("append") else "w") as f:
            f.write(a["content"])
        return f"{'appended to' if a.get('append') else 'wrote'} {a['path']} ({len(a['content'])} characters)"
    if kind == "edit":
        text = open(a["path"], errors="strict").read()
        n = text.count(a["old"])
        if n != 1:
            return f"NOT CHANGED: the old text appears {n} times in {a['path']}; give a longer, unique piece"
        with open(a["path"], "w") as f:
            f.write(text.replace(a["old"], a["new"], 1))
        return f"edited {a['path']}"
    if kind == "move":
        dst = a["dst"]
        if os.path.isdir(dst):
            dst = os.path.join(dst, os.path.basename(a["src"].rstrip("/")))
        if os.path.exists(dst):
            return f"NOT MOVED: {dst} already exists"
        shutil.move(a["src"], dst)
        return f"moved {a['src']} -> {dst}"
    if kind == "copy":
        dst = a["dst"]
        if os.path.isdir(dst):
            dst = os.path.join(dst, os.path.basename(a["src"].rstrip("/")))
        if os.path.exists(dst):
            return f"NOT COPIED: {dst} already exists"
        (shutil.copytree if os.path.isdir(a["src"]) else shutil.copy2)(a["src"], dst)
        return f"copied {a['src']} -> {dst}"
    if kind == "mkdir":
        os.makedirs(a["path"], exist_ok=True)
        return f"folder ready: {a['path']}"
    if kind == "delete":
        if not os.path.lexists(a["path"]):
            return f"nothing at {a['path']}"
        return f"{a['path']}: " + _trash(a["path"])
    return "unknown file operation"


def apply_pending(rid):
    """Run one approved, staged change (called by the approval list)."""
    if not re.fullmatch(r"[0-9a-f]{12}", rid or ""):
        return "bad id"
    f = os.path.join(PENDING, rid + ".json")
    try:
        job = json.load(open(f))
    except (OSError, ValueError):
        return "that change is gone (already done or cancelled)"
    os.remove(f)
    if job["kind"] == "browser":
        return browser_call(job["args"]["action"], job["args"]["body"])
    if job["kind"] == "blender":
        return _blender(job["args"])
    return do_file_op(job["kind"], job["args"])


def edit_file(path, old, new):
    """Replace one exact, unique piece of text in a file (waits for approval unless the user allowed editing)."""
    p = _path(path)
    if not os.path.isfile(p):
        return f"no such file: {p}"
    try:
        n = open(p, errors="strict").read().count(str(old))
    except UnicodeDecodeError:
        return "that is not a text file"
    if n != 1:
        return f"the old text appears {n} times in {p}; give a longer, unique piece (copy it exactly from read_file)"
    return file_op("edit", {"path": p, "old": str(old), "new": str(new)}, f"edit {p.replace(HOME, '~')}")


def move_path(src, dst):
    """Move or rename a file or folder (waits for approval unless the user allowed moving)."""
    a, b = _path(src), _path(dst)
    if not os.path.lexists(a):
        return f"nothing at {a}"
    return file_op("move", {"src": a, "dst": b}, f"move {a.replace(HOME, '~')} to {b.replace(HOME, '~')}")


def copy_path(src, dst):
    """Copy a file or folder (counts as writing)."""
    a, b = _path(src), _path(dst)
    if not os.path.lexists(a):
        return f"nothing at {a}"
    return file_op("copy", {"src": a, "dst": b}, f"copy {a.replace(HOME, '~')} to {b.replace(HOME, '~')}")


def make_folder(path):
    """Create a folder (counts as writing)."""
    p = _path(path)
    return file_op("mkdir", {"path": p}, f"create the folder {p.replace(HOME, '~')}")


def delete_path(path):
    """Delete a file or folder by moving it to the Trash, so it can be restored (waits for approval unless the user allowed deleting)."""
    p = os.path.abspath(os.path.expanduser(str(path or "")))
    if p in ("/", HOME) or not os.path.lexists(p):
        return "refusing" if p in ("/", HOME) else f"nothing at {p}"
    return file_op("delete", {"path": p}, f"delete {p.replace(HOME, '~')} (to the Trash)")


SKIP_DIRS = ["/proc", "/sys", "/dev", "/run", "/snap", "/tmp/.X11-unix", "/var/lib/docker", "/var/snap"]


def search_files(name="", text="", path="/", max_results=100):
    """Find files anywhere on the computer by part of their name and/or by text inside them."""
    if perms()["read"] == "off":
        return "reading files is switched off in the MONOLITH dashboard (Harness > Hands)"
    root = _path(path or "/")
    n = max(1, min(int(max_results or 100), 500))
    name, text = str(name or "").strip(), str(text or "").strip()
    if not name and not text:
        return "give part of a file name, some text to look for, or both"
    prune = []
    for d in SKIP_DIRS:
        prune += ["-path", d, "-o"]
    cmd = ["find", root, "(", *prune[:-1], ")", "-prune", "-o", "-type", "f"]
    if name:
        cmd += ["-iname", f"*{name}*"]
    cmd += ["-print"]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        files = [f for f in p.stdout.splitlines() if f]
    except subprocess.TimeoutExpired as e:
        files = [f for f in (e.stdout or b"").decode(errors="replace").splitlines() if f]
    if not text:
        return f"{len(files)} found under {root}" + (f" (first {n})" if len(files) > n else "") + ":\n" + "\n".join(files[:n])
    hits = []
    if name:
        for f in files[:5000]:
            r = subprocess.run(["grep", "-IlsF", "-e", text, f], capture_output=True, text=True)
            if r.stdout.strip():
                hits.append(f)
            if len(hits) >= n:
                break
    else:
        ex = []
        for d in SKIP_DIRS:
            ex += ["--exclude-dir", os.path.basename(d)] if root != "/" else []
        try:
            r = subprocess.run(["grep", "-rIlsF", *ex, "-e", text, root] if root != "/" else
                               ["grep", "-rIlsF", "-e", text, *[d for d in glob.glob("/*") if d not in SKIP_DIRS and os.path.isdir(d)]],
                               capture_output=True, text=True, timeout=120)
            hits = r.stdout.splitlines()[:n]
        except subprocess.TimeoutExpired as e:
            hits = (e.stdout or b"").decode(errors="replace").splitlines()[:n]
    return f"{len(hits)} files contain {text!r}" + (" (stopped early)" if len(hits) >= n else "") + ":\n" + "\n".join(hits)


# ---------- the browser (tools/monolith-browser, one real Chromium shared by every harness) ----------
BROWSER = os.environ.get("MONOLITH_BROWSER_URL", "http://127.0.0.1:8835")


def browser_call(action, body):
    try:
        req = urllib.request.Request(f"{BROWSER}/{action}", data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + token()})
        with urllib.request.urlopen(req, timeout=120) as r:
            out = json.load(r)
    except Exception as e:
        return f"the MONOLITH browser is not answering ({type(e).__name__}: {e}). On the computer: systemctl status monolith-browser"
    return out.get("text") or out.get("error") or json.dumps(out)[:4000]


def _browse(action, body, desc):
    mode = perms()["browser"]
    if mode == "off":
        return "the browser is switched off in the MONOLITH dashboard (Harness > Hands)"
    why = gate(" ".join(str(v) for v in body.values()))
    if mode == "ask" or why:
        os.makedirs(PENDING, mode=0o700, exist_ok=True)
        rid = secrets.token_hex(6)
        with open(os.path.join(PENDING, rid + ".json"), "w") as f:
            json.dump({"kind": "browser", "args": {"action": action, "body": body}, "desc": desc}, f)
        return hold(f"{sys.executable} {os.path.realpath(__file__)} apply {rid}", "agent wants to " + desc, why or [desc])
    return browser_call(action, body)


def browser_open(url):
    """Open a web page in MONOLITH's browser (a real Chromium you can watch). Returns the page text and numbered [refs] for links, buttons and fields."""
    return _browse("open", {"url": str(url)}, f"open {url} in the browser")


def browser_look():
    """Read the current browser page again: text plus numbered [refs] for everything you can click or type into."""
    return _browse("snapshot", {}, "read the browser page")


def browser_click(ref="", text=""):
    """Click a link or button on the current page by its [ref] number from browser_look, or by its visible text."""
    return _browse("click", {"ref": str(ref or ""), "text": str(text or "")}, f"click {ref or text} in the browser")


def browser_type(ref, text, submit=False):
    """Type into a field on the current page by its [ref] number (never passwords or card numbers; the user types those). submit presses Enter."""
    return _browse("type", {"ref": str(ref), "text": str(text), "submit": bool(submit)}, f"type into field {ref} in the browser")


def browser_key(key):
    """Press a key in the browser, like Enter, Escape, Tab, ArrowDown, PageDown."""
    return _browse("press", {"key": str(key)}, f"press {key} in the browser")


def browser_scroll(direction="down"):
    """Scroll the current page up or down."""
    return _browse("scroll", {"direction": str(direction or "down")}, "scroll the browser")


def browser_back():
    """Go back one page in the browser."""
    return _browse("back", {}, "go back in the browser")


def browser_tabs(switch_to=-1, close=-1, new_url=""):
    """List the browser's tabs; or switch to tab N, close tab N, or open a new tab at new_url."""
    return _browse("tabs", {"switch": int(switch_to if switch_to is not None else -1), "close": int(close if close is not None else -1),
                            "new": str(new_url or "")}, "change browser tabs")


def browser_screenshot():
    """Take a picture of the current browser page. Returns where the PNG was saved."""
    return _browse("screenshot", {}, "take a browser screenshot")


def memory_boot():
    """The user's standing rules, to read at the start of a session and follow."""
    try:
        _, _, page = _get(MEMORY + "/boot", timeout=30)
        page = page[:12000]
    except Exception as e:
        return "memory is not reachable (%s): run  sudo monolith-memory setup" % e
    try:
        page += "\n\nSKILLS (when a task matches one, skill_get it first and follow it):\n" + skill_list()
        waiting = [c for c in _jload(CANDS, {}).values() if c.get("status") in ("pending", "approved")]
        for c in waiting[:3]:
            page += ("\n\nSKILL SUGGESTION %s (%s): done %d times: %s. %s"
                     % (c["id"], c["status"], c.get("count", 0), _human_pattern(c["pattern"]),
                        "The user said yes in the dashboard: make it now (skill_answer with yes gives the steps)." if c["status"] == "approved"
                        else "Ask the user: should I make a skill for it? then skill_answer."))
    except Exception:
        pass
    return page


def hands_rules():
    """What you may do right now on this computer without asking (the user sets this in the dashboard)."""
    p = perms()
    lines = [f"{k}: {p[k]}" for k in ("read", "write", "edit", "move", "delete", "commands", "browser", "studio")]
    return ("allow = done at once, ask = waits for the user's OK in the MONOLITH dashboard, off = refused\n" + "\n".join(lines) +
            "\ncommands that run at once (ask mode): " + ", ".join(p["allow_commands"]))


# ---------- the neural net (through the memory service on 8834) ----------
def _mem(method, path, body=None):
    try:
        req = urllib.request.Request(MEMORY + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read().decode()[:16000]
    except urllib.error.HTTPError as e:
        return "memory said: " + e.read().decode(errors="replace")[:600]
    except Exception as e:
        return "memory is not reachable (%s): run  sudo monolith-memory setup" % e


def brain_recall(query):
    """Think with the neural net: finds neurons and facts for these words, then follows their synapses to the strongest
    connected neurons (weight x synapse strength). Use this before answering anything about the user or their world."""
    return _mem("GET", "/recall?q=" + urllib.parse.quote(str(query or "")))


def brain_neuron(slug):
    """Open one neuron: its full text, weight, counters and every synapse (in and out, with weights)."""
    return _mem("GET", "/neuron?slug=" + urllib.parse.quote(str(slug or "")))


def brain_overview():
    """The shape of the neural net: how many neurons of each kind, synapse types, the strongest neurons."""
    return _mem("GET", "/overview")


def brain_write(title="", short="", long="", kind="", slug="", weight=None, tags=""):
    """Create a neuron (a rule, idea, project, person, lesson...) or change one by its slug. Weight 0..100 (default 50)."""
    return _mem("POST", "/neuron", {"title": title, "short": short, "long": long, "kind": kind, "slug": slug, "weight": weight, "tags": tags})


def brain_link(from_slug, to_slug, type="relates_to", weight=1.0, note=""):
    """Make a synapse between two neurons, or change its strength (0.1 weak .. 5 very strong). Types like relates_to, depends_on, part_of, contradicts, supersedes."""
    return _mem("POST", "/link", {"from": from_slug, "to": to_slug, "type": type, "weight": weight, "note": note})


def brain_reinforce(slug="", from_slug="", to_slug="", amount=1, reason=""):
    """Strengthen what proved right, weaken what proved wrong (negative amount): a neuron by slug, or a synapse by from_slug + to_slug."""
    return _mem("POST", "/reinforce", {"slug": slug, "from": from_slug, "to": to_slug, "amount": amount, "reason": reason})


def brain_cofire(slugs):
    """Neurons you used together for one answer (comma-separated slugs): their synapses grow stronger, or get created."""
    sl = [x.strip() for x in (slugs if isinstance(slugs, list) else str(slugs or "").split(",")) if x.strip()]
    return _mem("POST", "/cofire", {"slugs": sl})


def memory_edit(id, fact="", details="", importance=None):
    """Correct a stored fact by its id (from memory_search or brain_recall)."""
    return _mem("POST", "/fact", {"id": id, "fact": fact, "details": details, "importance": importance})


def memory_forget(id):
    """Retire a stored fact by its id (when the user says it is wrong or asks to forget it)."""
    return _mem("POST", "/forget", {"id": id})


# ---------- the MONOLITH dashboard: tabs, music, visualizers, themes, the offline library ----------
DASH = os.environ.get("MONOLITH_DASHBOARD_URL", "http://127.0.0.1:8820")


def _dash(path, body=None):
    try:
        req = urllib.request.Request(DASH + path, method="POST" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "X-Mono": "1"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    except Exception as e:
        return {"msg": f"the MONOLITH dashboard is not answering ({type(e).__name__}: {e})"}


def monolith_info():
    """What MONOLITH has: its tabs, music stations, visualizers, themes, system readings, what is playing, and approvals waiting."""
    return json.dumps(_dash("/hands/info"), indent=1)[:12000]


def monolith_do(action, value=""):
    """Work the MONOLITH dashboard: action = open_tab (value = tab id), play_station (value = station id), pause_music, next_song,
    set_volume (value = 0-100), set_theme (value = theme id), set_visualizer (value = name), get_stat (value = cpu, ram, gpu, vram,
    disk, temperature, uptime or models). See monolith_info for the ids."""
    return _dash("/hands/do", {"action": str(action), "value": str(value or "")}).get("msg") or "done"


def library_search(query):
    """Search MONOLITH's offline library (Wikipedia, books, engine manuals...) and get passages with their sources. Works with no internet."""
    r = _dash("/libsearch", {"q": str(query or "")})
    ps = r.get("passages") or []
    if not ps:
        return r.get("err") or r.get("msg") or "nothing in the offline library for that"
    return clip("\n\n".join(f"[{i + 1}] {p.get('source', '')}  {p.get('url', '')}\n{(p.get('text') or '').strip()}" for i, p in enumerate(ps)), 16000)


# ---------- the swarm (tools/monolith-swarm): named workers in parallel, then @verifier ----------
def _swarm(*args):
    tool = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "tools", "monolith-swarm")
    try:
        p = subprocess.run([sys.executable, tool, *args], capture_output=True, text=True, timeout=60)
        return (p.stdout or p.stderr).strip()[:16000]
    except Exception as e:
        return f"the swarm could not start ({type(e).__name__}: {e})"


def swarm_roles():
    """The worker roles the swarm can use (researcher, coder, operator, librarian, verifier, plus any the user added)."""
    return _swarm("roles")


def swarm_start(goal, workers=""):
    """Start a swarm in the background: named workers run at the same time on the local brain with MONOLITH Hands and the
    neural net, then @verifier checks their work. workers (optional) is a JSON list like
    [{"name": "find-prices", "role": "researcher", "task": "..."}]; leave it empty and the brain plans them. Returns a run id."""
    try:
        plan = json.loads(workers) if isinstance(workers, str) and workers.strip() else (workers or [])
    except ValueError:
        return "workers must be a JSON list of {name, role, task}"
    return _swarm("start", str(goal), json.dumps(plan)) if plan else _swarm("start", str(goal))


def swarm_status(id=""):
    """A swarm run's progress, each worker's report, and @verifier's final answer once done (no id: the latest runs)."""
    return _swarm("status", *( [str(id)] if id else []))


# ---------- the studio: pictures (ComfyUI) and 3D (Blender) ----------
COMFY = os.environ.get("MONOLITH_COMFY_URL", "http://127.0.0.1:8188")
COMFY_MODELS = os.path.expanduser(os.environ.get("MONOLITH_COMFY_MODELS", "~/models/comfyui"))
PICTURES = os.path.expanduser("~/Pictures/MONOLITH")
WORKFLOW_DIRS = [os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "studio", "workflows"),
                 os.path.expanduser("~/.config/monolith/workflows")]


def _workflows():
    out = {}
    for d in WORKFLOW_DIRS:
        if os.path.isdir(d):
            for f in sorted(os.listdir(d)):
                if f.endswith(".json"):
                    try:
                        w = json.load(open(os.path.join(d, f)))
                        meta = w.get("_monolith") or {}
                        name = meta.get("name") or f[:-5]
                        meta["ready"] = all(os.path.exists(os.path.join(COMFY_MODELS, n)) for n in meta.get("needs", []))
                        out[name] = (meta, w)
                    except (OSError, ValueError):
                        pass
    return out


def picture_models():
    """The picture recipes MONOLITH can draw with, and whether their model files are downloaded yet."""
    ws = _workflows()
    if not ws:
        return "no picture recipes found"
    return "\n".join(f"{n}: {'READY' if m['ready'] else 'model not downloaded yet'} - {m.get('about', '')}" for n, (m, _) in ws.items())


def _free_gpu_for_pictures():
    """On a small card (under 16 GB) the brain and ComfyUI cannot both fit: unload the brain's models (the router loads them
    again on the next chat) and wait for ComfyUI, which restarts by itself once the card has room."""
    try:
        mibs = [int(x) for x in subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                                               capture_output=True, text=True, timeout=20).stdout.split()]
    except Exception:
        return ""
    if not mibs or max(mibs) >= 16000:
        return ""
    brain = "http://127.0.0.1:%s" % os.environ.get("MONOLITH_PORT", "18080")
    freed = []
    try:
        with urllib.request.urlopen(brain + "/models", timeout=5) as r:
            for m in json.load(r).get("data", []):
                st = m.get("status") or {}
                if (st.get("value") if isinstance(st, dict) else st) in ("loaded", "loading"):
                    req = urllib.request.Request(brain + "/models/unload", data=json.dumps({"model": m["id"]}).encode(),
                                                 headers={"Content-Type": "application/json"}, method="POST")
                    urllib.request.urlopen(req, timeout=60).read()
                    freed.append(m["id"])
    except Exception:
        pass
    try:  # the engine boost: PolyStrata servers give the card back too
        st = json.load(open(os.path.join(DATA, "state", "strata.json")))
        for alias, m in (st.get("models") or {}).items():
            if m.get("ready") and m.get("port"):
                req = urllib.request.Request("http://127.0.0.1:%d/unload?wait=60" % m["port"], data=b"{}",
                                             headers={"Content-Type": "application/json"}, method="POST")
                try:
                    if json.load(urllib.request.urlopen(req, timeout=70)).get("status") == "unloaded":
                        freed.append(alias + " (PolyStrata)")
                except Exception:
                    pass
    except (OSError, ValueError):
        pass
    for _ in range(45):  # ComfyUI comes back within ~10 s of the card having room
        try:
            urllib.request.urlopen(COMFY + "/system_stats", timeout=3).read()
            break
        except Exception:
            time.sleep(2)
    return (" (freed the GPU for it: unloaded %s; the brain loads again on the next chat)" % ", ".join(freed)) if freed else ""


def draw_image(prompt, width=None, height=None, steps=None, seed=None, negative="", recipe=""):
    """Draw a picture on this computer (ComfyUI). Returns where the PNG was saved (~/Pictures/MONOLITH). Describe the picture
    in detail: subject, setting, light, style, any text to put in it."""
    if perms()["studio"] == "off":
        return "the studio is switched off in the MONOLITH dashboard (Harness > Hands)"
    ws = _workflows()
    pick = ws.get(recipe) if recipe else next((v for v in ws.values() if v[0]["ready"]), None)
    if not pick:
        return "no picture model is downloaded yet (see picture_models); ask the user to get one in the Studio add-on"
    meta, w = pick
    d = meta.get("defaults", {})
    vals = {"prompt": str(prompt), "negative": str(negative or ""), "width": int(width or d.get("width", 1024)),
            "height": int(height or d.get("height", 1024)), "steps": int(steps or d.get("steps", 8)),
            "seed": int(seed) if seed not in (None, "", -1) else secrets.randbelow(2**31), "prefix": "monolith/" + time.strftime("%Y%m%d-%H%M%S")}

    def fill(x):
        if isinstance(x, dict):
            return {k: fill(v) for k, v in x.items() if k != "_monolith"}
        if isinstance(x, list):
            return [fill(v) for v in x]
        if isinstance(x, str) and x.startswith("{{") and x.endswith("}}"):
            return vals.get(x[2:-2], x)
        return x
    graph = fill(w)
    freed = _free_gpu_for_pictures()
    try:
        req = urllib.request.Request(COMFY + "/prompt", data=json.dumps({"prompt": graph, "client_id": "monolith-hands"}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=30) as r:
            pid = json.load(r)["prompt_id"]
    except urllib.error.HTTPError as e:
        return "ComfyUI refused the picture: " + e.read().decode(errors="replace")[:800]
    except Exception as e:
        return f"ComfyUI is not answering ({type(e).__name__}: {e}); switch it on in the dashboard (Harness > Add-ons > ComfyUI)"
    t0 = time.time()
    while time.time() - t0 < 1800:
        time.sleep(2)
        try:
            with urllib.request.urlopen(f"{COMFY}/history/{pid}", timeout=15) as r:
                h = json.load(r).get(pid)
        except Exception:
            continue
        if not h:
            continue
        st = (h.get("status") or {})
        if st.get("status_str") == "error":
            msgs = [m for m in st.get("messages", []) if m and m[0] == "execution_error"]
            return "the picture failed: " + json.dumps(msgs[-1][1] if msgs else st)[:800]
        imgs = [i for o in (h.get("outputs") or {}).values() for i in o.get("images", [])]
        if imgs:
            paths = [os.path.join(PICTURES, i.get("subfolder", ""), i["filename"]) for i in imgs]
            return (f"drew {len(paths)} picture(s) with {meta.get('name')} in {int(time.time() - t0)}s (seed {vals['seed']}){freed}:\n" + "\n".join(paths))
    return f"still drawing after 30 minutes (ComfyUI job {pid}); look in {PICTURES} later"


def blender_run(script, blend_file="", timeout=600):
    """Run a Blender Python script in the background (build scenes, models, renders). Blender scripts can do anything, so this
    waits for the user's OK unless they allowed it. Save renders and files under ~/Pictures/MONOLITH or the user's folders."""
    exe = next((p for p in ("/snap/bin/blender", "/usr/bin/blender", "/usr/local/bin/blender") if os.path.exists(p)), None)
    if not exe:
        return "Blender is not installed (dashboard: Harness > Add-ons > Blender)"
    args = {"exe": exe, "script": str(script), "blend": os.path.expanduser(str(blend_file)) if blend_file else "", "timeout": int(timeout or 600)}
    p = perms()
    allowed = p["commands"] == "allow" or "blender" in p["allow_commands"]
    if p["commands"] == "off":
        return "the terminal is switched off in the MONOLITH dashboard (Harness > Hands)"
    if not allowed:
        os.makedirs(PENDING, mode=0o700, exist_ok=True)
        rid = secrets.token_hex(6)
        with open(os.path.join(PENDING, rid + ".json"), "w") as f:
            json.dump({"kind": "blender", "args": args, "desc": "run a Blender script"}, f)
        first = " / ".join(x.strip() for x in str(script).strip().splitlines()[:3])[:160]
        return hold(f"{sys.executable} {os.path.realpath(__file__)} apply {rid}", "agent wants to run a Blender script: " + first,
                    ["Blender Python can change files"])
    return _blender(args)


def _blender(a):
    os.makedirs(PICTURES, exist_ok=True)
    tmp = os.path.join(STATE, "blender-%d.py" % os.getpid())
    with open(tmp, "w") as f:
        f.write(a["script"])
    cmd = [a["exe"], "-b"] + ([a["blend"]] if a["blend"] else []) + ["--python", tmp]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=max(30, min(a["timeout"], 7200)), cwd=PICTURES)
        out = f"exit {r.returncode}\n" + clip((r.stdout[-6000:] + ("\n[stderr]\n" + r.stderr[-3000:] if r.stderr.strip() else "")).strip())
    except subprocess.TimeoutExpired:
        out = "Blender timed out"
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return out



def agenda_add(title, due="", repeat="", notes="", about=""):
    """Put a reminder (with a due date/time, local time like 2026-12-20 14:30) or a to-do (no date) on the user's agenda.
    Its weight in the neural net rises as the due time comes closer (100 on the day), and it shows at every session start
    when due within two days. repeat: daily, weekly, monthly or yearly. about: comma-separated neuron slugs it concerns."""
    return _mem("POST", "/agenda", {"title": title, "due": due, "repeat": repeat, "notes": notes, "about": about})


def agenda(days=60):
    """The user's agenda: overdue items, reminders due in the next N days (default 60) and to-dos, most urgent first."""
    return _mem("GET", "/agenda?days=%d" % int(days or 60))


def agenda_done(slug):
    """Mark an agenda item done (a repeating one moves to its next date)."""
    return _mem("POST", "/agenda/done", {"slug": slug})


# ---------- skills: the neural net's procedural memory (Agent Skills standard, agentskills.io) ----------
# A skill = a folder with SKILL.md (name + description up front, steps below), read by every harness, and a neuron of
# kind "skill" in the neural net wired to the Skill library hub. Hands logs what agents DO; when the same action or the
# same run of actions happens 3 times, the agent is told to ask the user "should I make a skill?".
import hashlib

SKILL_HOMES = [".agents/skills", ".dsh/skills", ".hermes/skills", ".claude/skills"]
BUILTIN_SKILLS = ("monolith-memory", "monolith-hands", "monolith-swarm", "how-to-make-a-skill")
ACTIONS = f"{STATE}/actions.jsonl"
CANDS = f"{STATE}/skill-candidates.json"
SKILL_SYNC = f"{STATE}/skill-sync.json"
REPEAT = 3          # times before asking
GAP = 1800          # seconds of quiet that end one occasion
PROC = "%d-%d" % (os.getpid(), int(time.time()))
NOT_LOGGED = {"memory_boot", "memory_search", "memory_remember", "memory_edit", "memory_forget", "agenda", "agenda_add", "agenda_done",
              "brain_recall", "brain_neuron", "brain_overview", "brain_write", "brain_link", "brain_reinforce", "brain_cofire",
              "check_approval", "hands_rules", "monolith_info", "picture_models", "swarm_roles", "swarm_status",
              "browser_look", "browser_screenshot", "browser_scroll", "browser_tabs",
              "skill_list", "skill_get", "skill_save", "skill_suggestions", "skill_answer"}
DOING = {"run_command", "write_file", "edit_file", "move_path", "copy_path", "make_folder", "delete_path", "browser_open",
         "browser_click", "browser_type", "browser_key", "fetch_url", "web_search", "draw_image", "blender_run", "swarm_start", "monolith_do"}
QUIET_CMDS = {"ls", "cat", "pwd", "echo", "head", "tail", "grep", "find", "df", "du", "free", "whoami", "date", "which", "ps", "wc",
              "true", "cd", "file", "stat", "uptime", "id", "env", "printenv", "history", "clear"}
FAILED = re.compile(r"^(ERROR|HELD|NOT RUN|refused|timed out|exit [1-9]|ComfyUI is not answering|ComfyUI refused|the picture failed|"
                    r"no picture model|unknown tool|could not|memory is not reachable|the studio is switched off|no skill)", re.I)
STOP = {"the", "a", "an", "of", "for", "to", "in", "on", "and", "or", "how", "what", "is", "best", "with", "my", "near", "vs"}


def _words(t, n):
    return [w for w in re.findall(r"[a-z0-9]+", str(t).lower()) if w not in STOP and len(w) > 1][:n]


def _sig(tool, a):
    """The shape of an action, so similar actions match: 'run:git pull', 'browser_open:sdfish.com', 'edit_file:monolith/*.py'."""
    a = a or {}
    if tool == "run_command":
        w = str(a.get("command", "")).split()
        while w and (w[0] in ("sudo", "env", "nohup", "time", "nice") or re.match(r"^\w+=", w[0])):
            w = w[1:]
        if not w:
            return ""
        head = os.path.basename(w[0])
        sub = next((x for x in w[1:3] if re.match(r"^[a-z][a-z0-9_-]*$", x)), "")
        return ("run:%s %s" % (head, sub)).strip()
    if tool in ("browser_open", "fetch_url"):
        return "%s:%s" % (tool, re.sub(r"^www\.", "", urllib.parse.urlparse(str(a.get("url", ""))).netloc or "?"))
    if tool in ("write_file", "edit_file", "move_path", "copy_path", "make_folder", "delete_path"):
        pth = str(a.get("path") or a.get("src") or "")
        ext = os.path.splitext(pth)[1]
        return "%s:%s/*%s" % (tool, os.path.basename(os.path.dirname(pth.rstrip("/"))) or "~", ext)
    if tool == "web_search":
        w = sorted(_words(a.get("query", ""), 8), key=lambda x: (-len(x), x))
        return "web_search:" + (w[0] if w else "")  # the main subject word: "tide chart Ensenada" ~ "Ensenada tide"
    if tool == "swarm_start":
        return "swarm_start:" + " ".join(_words(a.get("goal", ""), 3))
    if tool == "draw_image":
        return "draw_image:" + (a.get("recipe") or "default")
    if tool == "monolith_do":
        return "monolith_do:%s %s" % (a.get("action", ""), a.get("value", ""))
    if tool == "browser_click":
        return "browser_click:" + " ".join(_words(a.get("text", ""), 3))
    return tool


def _brief(a):
    a = {k: v for k, v in (a or {}).items() if k not in ("content", "script", "new", "old")}
    return json.dumps(a)[:240]


def _jload(path, default):
    try:
        return json.load(open(path))
    except (OSError, ValueError):
        return default


def _jsave(path, obj):
    tmp = path + ".tmp%d" % os.getpid()
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def log_action(tool, args):
    """Append one action to the shared log; returns a note for the agent when a pattern just hit 3 times."""
    if tool in NOT_LOGGED or tool not in TOOLS:
        return ""
    sig = _sig(tool, args)
    if not sig:
        return ""
    try:
        with open(ACTIONS, "a") as f:
            f.write(json.dumps({"t": int(time.time()), "p": PROC, "tool": tool, "sig": sig, "args": _brief(args)}) + "\n")
        if os.path.getsize(ACTIONS) > 3_000_000:
            lines = open(ACTIONS).readlines()[-6000:]
            open(ACTIONS, "w").writelines(lines)
        return skill_detect(announce=True)
    except Exception:
        return ""


def _occasions(events):
    occ, last = [], {}
    for e in events:
        k = e.get("p")
        if k not in last or e["t"] - last[k][0] > GAP:
            occ.append([])
            last[k] = [e["t"], len(occ) - 1]
        else:
            last[k][0] = e["t"]
        occ[last[k][1]].append(e)
    return occ


def _is_doing(sig):
    tool = sig.split(":")[0]
    if sig.startswith("run:"):
        return sig[4:].split()[0] not in QUIET_CMDS
    return tool in DOING


def _patterns(events):
    """Count actions and runs of 2-4 actions that repeat. Single actions count once per occasion (a loop in one sitting is not
    a habit); runs count every time they happen."""
    single, runs, examples = {}, {}, {}
    for occ in _occasions(events):
        seq, ev = [], []
        for e in occ:
            if not seq or seq[-1] != e["sig"]:
                seq.append(e["sig"])
                ev.append(e)
        seen = set()
        for i, sg in enumerate(seq):
            if _is_doing(sg) and sg not in seen and (sg.startswith("run:") or ":" in sg):
                seen.add(sg)
                single[(sg,)] = single.get((sg,), 0) + 1
                examples.setdefault((sg,), []).append(ev[i]["args"])
        for n in (2, 3, 4):
            i = 0
            used = {}
            while i + n <= len(seq):
                pat = tuple(seq[i:i + n])
                if len(set(pat)) == n and any(_is_doing(x) for x in pat) and used.get(pat, -1) <= i:
                    runs[pat] = runs.get(pat, 0) + 1
                    examples.setdefault(pat, []).append(" > ".join(x["args"][:80] for x in ev[i:i + n]))
                    used[pat] = i + n
                i += 1
    counts = {**single, **runs}
    hits = {p: c for p, c in counts.items() if c >= REPEAT}
    # keep the longest: drop a pattern inside a longer one that repeats as often
    keep = {}
    for p, c in hits.items():
        if any(len(q) > len(p) and c2 >= c and any(q[j:j + len(p)] == p for j in range(len(q) - len(p) + 1)) for q, c2 in hits.items()):
            continue
        keep[p] = c
    return keep, examples


def _skill_patterns():
    pats = set()
    for s in _skill_files().values():
        if s.get("pattern"):
            pats.add(s["pattern"])
    return pats


def skill_detect(announce=False):
    try:
        events = [json.loads(x) for x in open(ACTIONS).readlines()[-4000:]]
    except (OSError, ValueError):
        return ""
    found, examples = _patterns(events)
    cands = _jload(CANDS, {})
    covered = _skill_patterns()
    note = []
    for pat, count in sorted(found.items(), key=lambda x: (-len(x[0]), -x[1])):
        text = " > ".join(pat)
        cid = hashlib.sha1(text.encode()).hexdigest()[:8]
        c = cands.get(cid) or {"id": cid, "pattern": text, "status": "new", "first": int(time.time())}
        c.update(count=count, last=int(time.time()), examples=examples.get(pat, [])[-3:])
        if text in covered:
            c["status"] = "made"
        if c["status"] == "snoozed" and count >= c.get("snoozed_at", 0) + REPEAT:
            c["status"] = "new"
        if c["status"] == "new":
            c["status"] = "pending"
            if announce:
                note.append(c)
        cands[cid] = c
    _jsave(CANDS, cands)
    if not note:
        return ""
    c = note[0]
    n = c["count"]
    nth = "%d%s" % (n, "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th"))
    return ("\n\n[MONOLITH skills] This is the %s time this has been done: %s\nAsk the user now, in one line: "
            "\"I've done this %d times - should I make a skill for it?\" Then call skill_answer {\"id\": \"%s\", \"answer\": "
            "\"yes\" | \"not now\" | \"never\"}. On yes, skill_answer tells you how to write it."
            % (nth, _human_pattern(c["pattern"]), c["count"], c["id"]))


def _human_pattern(p):
    return " then ".join(x.replace("run:", "run `").replace(":", " ") + ("`" if x.startswith("run:") else "") for x in p.split(" > "))


def _front(text):
    """name, description, version and MONOLITH pattern from a SKILL.md's frontmatter."""
    out = {}
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.S)
    if not m:
        return out, text
    for line in m.group(1).splitlines():
        mm = re.match(r"^\s*([A-Za-z_-]+):\s*(.*)$", line)
        if mm:
            k, v = mm.group(1).lower(), mm.group(2).strip().strip('"').strip("'")
            if k in ("name", "description", "version", "monolith-pattern") and v:
                out[k] = v
    return out, m.group(2)


def _skill_files():
    """Every skill on this computer, by name (first home wins): {name: {description, version, path, pattern, mtime}}."""
    seen = {}
    for d in SKILL_HOMES:
        root = os.path.join(HOME, d)
        for f in sorted(glob.glob(os.path.join(root, "*", "SKILL.md"))):
            name = os.path.basename(os.path.dirname(f))
            if name in seen:
                seen[name]["homes"].append(d)
                continue
            try:
                fm, _ = _front(open(f, encoding="utf-8", errors="replace").read(20000))
            except OSError:
                continue
            seen[name] = {"name": fm.get("name") or name, "description": fm.get("description", ""), "version": fm.get("version", ""),
                          "pattern": fm.get("monolith-pattern", ""), "path": f, "mtime": int(os.path.getmtime(f)), "homes": [d]}
    return seen


def _sync_skills(limit=8):
    """Mirror skill files into the neural net (kind skill, wired to the Skill library), including ones Hermes or the user made."""
    state = _jload(SKILL_SYNC, {})
    done = 0
    for name, s in _skill_files().items():
        if state.get(name) == s["mtime"] or done >= limit:
            continue
        try:
            body = open(s["path"], encoding="utf-8", errors="replace").read(60000)
        except OSError:
            continue
        r = _mem("POST", "/skill", {"name": name, "description": s["description"], "body": body, "version": s["version"]})
        if r.startswith("{"):
            state[name] = s["mtime"]
            done += 1
    if done:
        _jsave(SKILL_SYNC, state)
    return done


def skill_list():
    """Every skill the agents here know (name and when to use it). Load the full steps with skill_get before doing a task that matches."""
    try:
        _sync_skills()
    except Exception:
        pass
    sk = _skill_files()
    if not sk:
        return "no skills yet"
    return "\n".join("- %s (v%s): %s" % (n, s["version"] or "1.0", s["description"][:300]) for n, s in sorted(sk.items()))


def skill_get(name):
    """Open one skill: its full SKILL.md (follow it) and the names of any extra files in its folder (read them only if needed)."""
    s = _skill_files().get(str(name).strip())
    if not s:
        return "no skill %r. skill_list shows them all" % name
    folder = os.path.dirname(s["path"])
    extra = [os.path.relpath(f, folder) for f in glob.glob(os.path.join(folder, "**", "*"), recursive=True)
             if os.path.isfile(f) and not f.endswith("SKILL.md")][:40]
    _mem("POST", "/skill/used", {"name": s["name"]})
    out = open(s["path"], encoding="utf-8", errors="replace").read(40000)
    if extra:
        out += "\n\n(other files in %s: %s)" % (folder, ", ".join(extra))
    return out


def _bump_version(v):
    try:
        return "%.1f" % (float(v) + 0.1)
    except (TypeError, ValueError):
        return "1.0"


def skill_save(name, description, instructions, pattern_id=""):
    """Make a skill, or improve one (same name: its version goes up by .1). name: lowercase-with-dashes. description: what it does
    AND when to use it (the trigger words). instructions: the steps in Markdown. Follow the how-to-make-a-skill skill first."""
    name, description, instructions = str(name).strip().lower(), " ".join(str(description).split()), str(instructions).strip()
    if not re.match(r"^[a-z0-9]+(-[a-z0-9]+)*$", name) or len(name) > 64:
        return "name must be lowercase letters, numbers and single dashes, at most 64 characters (like fix-wifi-drops)"
    if name in BUILTIN_SKILLS:
        return "%s is built into MONOLITH; pick another name" % name
    if not description or len(description) > 1024 or "<" in description or ">" in description:
        return "description: 1 to 1024 characters, no < or >, saying what it does and when to use it"
    if len(instructions) < 40:
        return "instructions are too short: write the steps"
    if re.search(r"(api[_-]?key|password|secret|token)\s*[:=]\s*\S{8,}", instructions, re.I):
        return "the instructions seem to contain a secret; skills must never hold keys or passwords"
    cur = _skill_files().get(name)
    version = _bump_version(cur["version"]) if cur else "1.0"
    cands = _jload(CANDS, {})
    pattern = (cands.get(pattern_id) or {}).get("pattern", "") or (cur or {}).get("pattern", "")
    body = instructions
    if not body.lstrip().startswith("#"):
        body = "# %s\n\n%s" % (name.replace("-", " ").capitalize(), body)
    text = ("---\nname: %s\ndescription: %s\nmetadata:\n  version: \"%s\"\n  made-by: monolith\n  updated: \"%s\"\n%s---\n\n%s\n"
            % (name, json.dumps(description)[1:-1].replace('\\"', '"'), version, time.strftime("%Y-%m-%d"),
               ("  monolith-pattern: \"%s\"\n" % pattern.replace('"', "'")) if pattern else "", body))
    homes = []
    for d in SKILL_HOMES:
        if d != ".agents/skills" and not os.path.isdir(os.path.join(HOME, d.split("/")[0])):
            continue
        folder = os.path.join(HOME, d, name)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "SKILL.md"), "w", encoding="utf-8") as f:
            f.write(text)
        homes.append("~/" + d)
    net = _mem("POST", "/skill", {"name": name, "description": description, "body": text, "version": version, "pattern": pattern})
    st = _jload(SKILL_SYNC, {})
    st[name] = int(os.path.getmtime(os.path.join(HOME, ".agents/skills", name, "SKILL.md")))
    _jsave(SKILL_SYNC, st)
    if pattern_id and pattern_id in cands:
        cands[pattern_id]["status"] = "made"
        cands[pattern_id]["skill"] = name
        _jsave(CANDS, cands)
    return "skill %s v%s saved for every harness (%s) and in the neural net: %s" % (name, version, ", ".join(homes), net[:300])


def skill_suggestions():
    """Repeated actions that could become skills (waiting for the user's answer), and skills already made from them."""
    skill_detect()
    c = _jload(CANDS, {})
    return json.dumps(sorted([v for v in c.values() if v.get("status") in ("pending", "approved", "snoozed")],
                             key=lambda v: -v.get("count", 0)), indent=1)[:12000]


def skill_answer(id, answer):
    """The user's answer to "should I make a skill?": yes, not now, or never."""
    cands = _jload(CANDS, {})
    c = cands.get(str(id).strip())
    if not c:
        return "no suggestion %r (skill_suggestions lists them)" % id
    a = str(answer).strip().lower()
    if a.startswith("y") or a in ("ok", "sure", "approved", "make it"):
        c["status"] = "approved"
        msg = ("Approved. Now: 1) skill_get how-to-make-a-skill and follow it. 2) Write the skill from what was done (examples below), "
               "making the steps general enough for the next time. 3) skill_save with pattern_id \"%s\". Then tell the user its name.\n"
               "Repeated: %s\nExamples:\n%s" % (c["id"], _human_pattern(c["pattern"]), "\n".join("- " + x for x in c.get("examples", []))))
    elif a.startswith("nev") or a in ("no never", "don't ask"):
        c["status"] = "never"
        msg = "OK, never asking about that one again."
    else:
        c["status"] = "snoozed"
        c["snoozed_at"] = c.get("count", 0)
        msg = "OK, not now. MONOLITH asks again only after %d more times." % REPEAT
    _jsave(CANDS, cands)
    return msg


BASE_PROMPT_FILES = [os.path.expanduser("~/.config/monolith/base-prompt.md"),
                     os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "prompts", "base.md")]


def base_prompt():
    """MONOLITH's base system prompt (the user's own version wins over the shipped one)."""
    for f in BASE_PROMPT_FILES:
        try:
            t = open(f, encoding="utf-8").read().strip()
            if t:
                return t
        except OSError:
            pass
    return ""


S, I, B = "string", "integer", "boolean"
TOOLS = {
    # memory: the neural net every model and harness shares
    "memory_boot": (memory_boot, {}, []),
    "memory_search": (memory_search, {"query": (S, "two or three words")}, ["query"]),
    "memory_remember": (memory_remember, {"fact": (S, "one fact in plain words"), "about": (S, "who or what it is about"),
                                          "importance": (I, "1 to 5")}, ["fact"]),
    "agenda_add": (agenda_add, {"title": (S, "what"), "due": (S, "local date/time like 2026-12-20 14:30; empty = to-do"),
                                "repeat": (S, "daily, weekly, monthly or yearly"), "notes": (S, "details"),
                                "about": (S, "comma-separated neuron slugs it concerns")}, ["title"]),
    "agenda": (agenda, {"days": (I, "how far ahead, default 60")}, []),
    "agenda_done": (agenda_done, {"slug": (S, "the item's slug from agenda")}, ["slug"]),
    # skills: procedures every agent can reuse (files in ~/.agents/skills and neurons of kind skill)
    "skill_list": (skill_list, {}, []),
    "skill_get": (skill_get, {"name": (S, "skill name from skill_list")}, ["name"]),
    "skill_save": (skill_save, {"name": (S, "lowercase-with-dashes"), "description": (S, "what it does and when to use it"),
                                "instructions": (S, "the steps, Markdown"), "pattern_id": (S, "suggestion id, if it came from one")},
                   ["name", "description", "instructions"]),
    "skill_suggestions": (skill_suggestions, {}, []),
    "skill_answer": (skill_answer, {"id": (S, "suggestion id"), "answer": (S, "yes, not now, or never")}, ["id", "answer"]),
    "memory_edit": (memory_edit, {"id": (S, "fact id"), "fact": (S, "corrected fact"), "details": (S, "more detail"), "importance": (I, "1 to 5")}, ["id"]),
    "memory_forget": (memory_forget, {"id": (S, "fact id")}, ["id"]),
    "brain_recall": (brain_recall, {"query": (S, "what you are thinking about")}, ["query"]),
    "brain_neuron": (brain_neuron, {"slug": (S, "neuron slug")}, ["slug"]),
    "brain_overview": (brain_overview, {}, []),
    "brain_write": (brain_write, {"title": (S, "neuron title"), "short": (S, "one-line summary"), "long": (S, "full text"),
                                  "kind": (S, "rule, fact, project, person, lesson, idea..."), "slug": (S, "existing slug to change it"),
                                  "weight": (I, "0..100"), "tags": (S, "comma-separated")}, []),
    "brain_link": (brain_link, {"from_slug": (S, "neuron slug"), "to_slug": (S, "neuron slug"), "type": (S, "relates_to, depends_on, part_of..."),
                                "weight": ("number", "0.1..5"), "note": (S, "why they connect")}, ["from_slug", "to_slug"]),
    "brain_reinforce": (brain_reinforce, {"slug": (S, "a neuron"), "from_slug": (S, "or a synapse's start"), "to_slug": (S, "and its end"),
                                          "amount": ("number", "+ strengthen, - weaken"), "reason": (S, "why")}, []),
    "brain_cofire": (brain_cofire, {"slugs": (S, "comma-separated slugs used together")}, ["slugs"]),
    # MONOLITH itself: tabs, music, visualizers, themes, the offline library
    "monolith_info": (monolith_info, {}, []),
    "monolith_do": (monolith_do, {"action": (S, "open_tab, play_station, pause_music, next_song, set_volume, set_theme, set_visualizer, get_stat"),
                                  "value": (S, "the tab, station, level, theme, visualizer or reading")}, ["action"]),
    "library_search": (library_search, {"query": (S, "what to look up")}, ["query"]),
    # the studio
    "picture_models": (picture_models, {}, []),
    "draw_image": (draw_image, {"prompt": (S, "the picture, in detail"), "width": (I, "pixels, default 1024"), "height": (I, "pixels, default 1024"),
                                "steps": (I, "default from the recipe"), "seed": (I, "same seed = same picture"), "negative": (S, "what to avoid"),
                                "recipe": (S, "a name from picture_models")}, ["prompt"]),
    "blender_run": (blender_run, {"script": (S, "Blender Python (bpy) script"), "blend_file": (S, "optional .blend to open first"),
                                  "timeout": (I, "seconds, default 600")}, ["script"]),
    # the swarm
    "swarm_roles": (swarm_roles, {}, []),
    "swarm_start": (swarm_start, {"goal": (S, "the whole job"), "workers": (S, "optional JSON list of {name, role, task}")}, ["goal"]),
    "swarm_status": (swarm_status, {"id": (S, "run id from swarm_start")}, []),
    # the terminal
    "run_command": (run_command, {"command": (S, "the bash command"), "timeout": (I, "seconds, default 120, max 1800"),
                                  "cwd": (S, "folder to run in, default home")}, ["command"]),
    "check_approval": (check_approval, {"id": (S, "the approval id a held action gave")}, ["id"]),
    "hands_rules": (hands_rules, {}, []),
    # files
    "list_dir": (list_dir, {"path": (S, "folder, ~ allowed")}, []),
    "search_files": (search_files, {"name": (S, "part of a file name"), "text": (S, "text inside the file"),
                                    "path": (S, "where to look, default the whole computer"), "max_results": (I, "default 100")}, []),
    "read_file": (read_file, {"path": (S, "file path, ~ allowed"), "start": (I, "first line, default 1"), "count": (I, "lines, default 400")}, ["path"]),
    "write_file": (write_file, {"path": (S, "file path"), "content": (S, "the text"), "append": (B, "add to the end")}, ["path", "content"]),
    "edit_file": (edit_file, {"path": (S, "file path"), "old": (S, "exact text to replace, unique in the file"), "new": (S, "replacement")}, ["path", "old", "new"]),
    "move_path": (move_path, {"src": (S, "what to move"), "dst": (S, "new path or folder")}, ["src", "dst"]),
    "copy_path": (copy_path, {"src": (S, "what to copy"), "dst": (S, "new path or folder")}, ["src", "dst"]),
    "make_folder": (make_folder, {"path": (S, "folder to create")}, ["path"]),
    "delete_path": (delete_path, {"path": (S, "file or folder (goes to the Trash)")}, ["path"]),
    # the web
    "web_search": (web_search, {"query": (S, "what to search for"), "max_results": (I, "default 8")}, ["query"]),
    "fetch_url": (fetch_url, {"url": (S, "full http(s) address"), "max_chars": (I, "default 12000")}, ["url"]),
    "browser_open": (browser_open, {"url": (S, "address")}, ["url"]),
    "browser_look": (browser_look, {}, []),
    "browser_click": (browser_click, {"ref": (S, "[ref] number from the page"), "text": (S, "or the visible text")}, []),
    "browser_type": (browser_type, {"ref": (S, "[ref] number of the field"), "text": (S, "what to type"), "submit": (B, "press Enter after")}, ["ref", "text"]),
    "browser_key": (browser_key, {"key": (S, "Enter, Escape, Tab, ArrowDown, PageDown...")}, ["key"]),
    "browser_scroll": (browser_scroll, {"direction": (S, "up or down")}, []),
    "browser_back": (browser_back, {}, []),
    "browser_tabs": (browser_tabs, {"switch_to": (I, "tab number to show"), "close": (I, "tab number to close"), "new_url": (S, "open a new tab here")}, []),
    "browser_screenshot": (browser_screenshot, {}, []),
}


def _schema(props, req):
    return {"type": "object", "properties": {k: {"type": v[0], "description": v[1]} for k, v in props.items()}, "required": req}


def _doc(fn):
    return re.sub(r"\s+", " ", (fn.__doc__ or "").strip())


def openapi():
    paths = {}
    for name, (fn, props, req) in TOOLS.items():
        paths[f"/{name}"] = {"post": {
            "operationId": name, "summary": _doc(fn)[:120], "description": _doc(fn),
            "requestBody": {"required": True, "content": {"application/json": {"schema": _schema(props, req)}}},
            "responses": {"200": {"description": "result", "content": {"application/json": {"schema": {
                "type": "object", "properties": {"result": {"type": "string"}}}}}}}}}
    return {"openapi": "3.1.0",
            "info": {"title": "MONOLITH Hands", "version": "5.0",
                     "description": "Terminal, every file, a real browser, web search and the shared memory on this computer. "
                                    "What needs the user's OK waits in the MONOLITH dashboard."},
            "servers": [{"url": f"http://127.0.0.1:{PORT}"}],
            "components": {"securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}},
            "security": [{"bearer": []}], "paths": paths}


def token():
    if not os.path.exists(TOKEN_FILE):
        fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, secrets.token_hex(24).encode())
        os.close(fd)
    return open(TOKEN_FILE).read().strip()


def call(name, args):
    if name not in TOOLS:
        return f"unknown tool {name}"
    fn, props, _ = TOOLS[name]
    kw = {k: v for k, v in (args or {}).items() if k in props and v is not None and v != ""}
    try:
        out = str(fn(**kw))
    except Exception as e:
        return f"ERROR in {name}: {type(e).__name__}: {e}"
    if not FAILED.match(out):
        out += log_action(name, kw)
    return out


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
        self._send(200, {"result": call(name, args)})


# ---------- MCP (stdio): DSH, Hermes, Claude Code and any MCP harness start this ----------
MCP_INSTRUCTIONS = ("MONOLITH Hands: this computer's terminal, every file, a real browser, web search and the user's long-term memory "
                    "(the neural net, shared with every other model), plus MONOLITH's tabs, music, visualizers and offline library. "
                    "Call memory_boot at the start; brain_recall before answering about the user (it follows the synapses); "
                    "memory_remember / brain_write for what they state; brain_link and brain_cofire to wire related neurons; "
                    "brain_reinforce what proved right or wrong. When a task matches a skill (memory_boot lists them), skill_get it first; "
                    "when MONOLITH says something was done 3 times, ask the user whether to make it a skill. Anything held for approval: tell the user it waits in the MONOLITH "
                    "dashboard (Harness > Hands), then check_approval.")


def mcp():
    def send(obj):
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        mid, method, params = msg.get("id"), msg.get("method", ""), msg.get("params") or {}
        if mid is None:
            continue
        if method == "initialize":
            res = {"protocolVersion": params.get("protocolVersion") or "2025-06-18", "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "monolith", "version": "5.0"}, "instructions": (base_prompt() + "\n\n" + MCP_INSTRUCTIONS).strip()}
        elif method == "ping":
            res = {}
        elif method == "tools/list":
            res = {"tools": [{"name": n, "description": _doc(fn), "inputSchema": _schema(props, req)} for n, (fn, props, req) in TOOLS.items()]}
        elif method == "tools/call":
            name = params.get("name", "")
            out = call(name, params.get("arguments") or {})
            content = [{"type": "text", "text": out}]
            if name == "browser_screenshot":
                m = re.search(r"(/\S+\.png)", out)
                if m and os.path.exists(m.group(1)):
                    import base64
                    content.append({"type": "image", "mimeType": "image/png", "data": base64.b64encode(open(m.group(1), "rb").read()).decode()})
            res = {"content": content, "isError": out.startswith(("ERROR", "unknown tool"))}
        elif method in ("resources/list", "prompts/list"):
            res = {method.split("/")[0]: []}
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"unknown method {method}"}})
            continue
        send({"jsonrpc": "2.0", "id": mid, "result": res})


# ---------- hand the tools to Open WebUI (run as root by the updater) ----------
OWUI_TOOL_ID = "monolith_hands"
OWUI_HEAD = '''"""
title: MONOLITH Hands
author: MONOLITH
version: 5.0
description: Terminal, every file, a real browser, web search and the shared long-term memory on this computer, through the MONOLITH agent. What needs the user's OK waits in the MONOLITH dashboard.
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

    async def _go(self, emit, name, args):
        if emit:
            await emit({"type": "status", "data": {"description": "🖐 " + name, "done": False}})
        out = await asyncio.to_thread(self._call, name, args, 1900)
        if emit:
            await emit({"type": "status", "data": {"description": "🖐 " + name, "done": True}})
        return out
'''
PYT = {S: "str", I: "int", B: "bool", "number": "float"}


def owui_code():
    out = [OWUI_HEAD.replace("__PORT__", str(PORT))]
    for name, (fn, props, req) in TOOLS.items():
        sig = ["self"] + [f"{k}: {PYT[v[0]]}" for k, v in props.items() if k in req] + \
              [f"{k}: {PYT[v[0]]} = None" for k, v in props.items() if k not in req] + ["__event_emitter__=None"]
        doc = "\n".join(["        " + _doc(fn)] + [f"        :param {k}: {v[1]}" for k, v in props.items()])
        args = "{" + ", ".join(f"{k!r}: {k}" for k in props) + "}"
        out.append(f"\n    async def {name}({', '.join(sig)}) -> str:\n        \"\"\"\n{doc}\n        \"\"\"\n"
                   f"        return await self._go(__event_emitter__, {name!r}, {args})\n")
    return "".join(out)


def owui_specs():
    return [{"name": n, "description": _doc(fn), "parameters": _schema(props, req)} for n, (fn, props, req) in TOOLS.items()]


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
meta = json.dumps({"description": "Terminal, every file, a real browser, web search and memory on this computer.",
                   "manifest": {"title": "MONOLITH Hands", "version": "5.0"}})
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
        sysp = prm.get("system") or ""
        if inp.get("system") and (not sysp.strip() or "[MONOLITH base prompt]" in sysp):  # never overwrite a prompt you wrote yourself
            prm["system"] = "[MONOLITH base prompt]\n" + inp["system"]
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
    payload = json.dumps({"id": OWUI_TOOL_ID, "code": owui_code(), "specs": owui_specs(), "models": brain_models(), "system": base_prompt(),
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
        print(f"MONOLITH Hands on http://127.0.0.1:{PORT} (openapi: /openapi.json)", flush=True)
        srv.serve_forever()
    elif a[0] == "token":
        print(token())
    elif a[0] == "mcp":
        mcp()
    elif a[0] == "link":
        print(json.dumps(link()))
    elif a[0] == "apply" and len(a) > 1:
        print(apply_pending(a[1]))
    elif a[0] == "call" and len(a) > 1:
        try:
            args = json.loads(a[2]) if len(a) > 2 else {}
        except ValueError:
            sys.exit("the second argument must be JSON, like '{\"path\": \"~\"}'")
        global PROC
        PROC = "cli-%d" % os.getppid()  # calls from one shell session count as one sitting
        print(call(a[1], args))
    elif a[0] == "tools":
        for n, (fn, props, req) in TOOLS.items():
            print(f"{n}({', '.join(props)}): {_doc(fn)[:100]}")
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
