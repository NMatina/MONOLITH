#!/usr/bin/env python3
"""MONOLITH self-development.

Gives MONOLITH tools to read, edit, check, branch, commit, open PRs, merge and deploy
its own repo, plus an unattended self-improvement loop that runs at night.

  monolith-selfdev.py serve             HTTP tool server on 127.0.0.1:8831 (dashboard + chat tools call it)
  monolith-selfdev.py loop [--cycles N] run N self-improvement cycles now, on the model that is loaded
  monolith-selfdev.py night             nightly run: wait for idle, load the biggest model, improve, restore
  monolith-selfdev.py op <name> [json]  run one tool by hand

Runs as the desktop user, never as root. Deploys go through /usr/local/sbin/monolith-deploy
(root-owned, not editable by MONOLITH), which backs up the live dashboard, health-checks it
and rolls back on failure. Changes that touch security or money are held for your approval.
Kill switch: touch ~/monolith/state/selfdev/STOP
"""
import datetime
import http.server
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.request

HOME = os.path.expanduser("~")


def _conf():
    """KEY=VALUE settings from /etc/monolith/monolith.conf (written by install.sh). Env wins."""
    out = {}
    try:
        for line in open("/etc/monolith/monolith.conf"):
            k, eq, v = line.strip().partition("=")
            if eq and not k.startswith("#"):
                out[k.strip()] = v.strip().strip('"')
    except OSError:
        pass
    out.update({k: v for k, v in os.environ.items() if k.startswith(("MONO", "SELFDEV"))})
    return out


CONF = _conf()
DATA = CONF.get("MONO_DATA", f"{HOME}/monolith")
REPO = os.path.realpath(os.environ.get("SELFDEV_REPO", f"{DATA}/repo"))
GH_REPO = CONF.get("MONOLITH_GH_REPO", "OWNER/monolith")
GH_USER = GH_REPO.split("/")[0]
STATE = f"{DATA}/state/selfdev"
LOGS = f"{DATA}/logs/selfdev"
STOP = f"{STATE}/STOP"
TOKEN_FILE = f"{STATE}/token"
GH_TOKEN_FILE = f"{STATE}/gh_token"
SELF_REPO, SELF_DIR = GH_REPO, REPO
REPOS_STATUS = f"{DATA}/backups/git/STATUS.json"
REPOS_TOKENS = f"{DATA}/state/repos/tokens"
SWITCHES = f"{DATA}/state/repos/write.json"
WRITE_OPS = {"branch", "edit", "write", "discard", "commit", "open_pr", "merge", "revert_last", "deploy"}
LOCK = threading.Lock()
CTX = {"token": None, "default": "main", "self": True}
HISTORY = f"{STATE}/history.md"
PORT = int(os.environ.get("SELFDEV_PORT", "8831"))
BRAIN = CONF.get("MONOLITH_BRAIN_URL", "http://127.0.0.1:18080").rstrip("/")
DEPLOY = CONF.get("SELFDEV_DEPLOY", "/usr/local/sbin/monolith-deploy")
WHO = ["-c", "user.name=" + CONF.get("MONOLITH_GIT_NAME", "MONOLITH"),
       "-c", "user.email=" + CONF.get("MONOLITH_GIT_EMAIL", "monolith@localhost")]
DASH_FILE = "dashboard/monolith-dashboard.py"
APPROVALS = f"{DATA}/state/approvals.json"
CONFIG_DIR = CONF.get("MONOLITH_CONFIG_DIR", f"{HOME}/.config/monolith")
OWNER = CONF.get("MONOLITH_OWNER") or "your owner"
MAX_OUT = 3500
MAX_STEPS = 60

os.makedirs(STATE, exist_ok=True)
os.makedirs(LOGS, exist_ok=True)
NIGHTLY = f"{STATE}/nightly.json"


# ---------- helpers ----------
def sh(args, timeout=300, env=None):
    e = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    e.update(env or {})
    if args and args[0] == "git" and not CTX["self"] and CTX["token"]:
        e["SD_TOKEN"] = CTX["token"]
        args = ["git", "-c", "credential.helper=",
                "-c", 'credential.helper=!f() { echo username=x-access-token; echo "password=$SD_TOKEN"; }; f'] + args[1:]
    try:
        p = subprocess.run(args, cwd=REPO, capture_output=True, text=True, timeout=timeout, env=e)
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout}s: {' '.join(args[:3])}"
    out = (p.stdout + ("\n" + p.stderr if p.stderr.strip() else "")).strip()
    return p.returncode, out


def clip(s, n=MAX_OUT):
    s = str(s)
    return s if len(s) <= n else s[:n] + f"\n...[cut {len(s) - n} more chars]"


def journal(line):
    with open(f"{LOGS}/actions.log", "a") as f:
        f.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {line}\n")


def gh_env():
    if not CTX["self"]:
        return {"GH_TOKEN": CTX["token"] or ""}
    tok = ""
    if os.path.exists(GH_TOKEN_FILE):
        tok = open(GH_TOKEN_FILE).read().strip()
    if not tok:
        rc, out = sh(["gh", "auth", "token", "-h", "github.com", "-u", GH_USER])
        if rc:
            raise RuntimeError(f"no GitHub token for {GH_USER}: {out}")
        tok = out.strip()
    return {"GH_TOKEN": tok}


def branch_name():
    return sh(["git", "rev-parse", "--abbrev-ref", "HEAD"])[1].strip()


def dirty():
    return sh(["git", "status", "--porcelain"])[1].strip()


def safe(path):
    p = os.path.realpath(os.path.join(REPO, path or "."))
    if p != REPO and not p.startswith(REPO + os.sep):
        raise ValueError("path is outside your repo")
    rel = p[len(REPO):]
    if rel == "/.git" or rel.startswith("/.git/"):
        raise ValueError(".git is off limits")
    return p


# ---------- which repo ----------
def switches():
    try:
        return json.load(open(SWITCHES))
    except (OSError, ValueError):
        return {SELF_REPO: True}


def repo_items():
    try:
        return {i["name"]: i for i in json.load(open(REPOS_STATUS)).get("items", []) if "/" in i["name"] and not i["name"].startswith("gist:")}
    except (OSError, ValueError):
        return {}


def use_repo(name):
    global REPO, GH_REPO
    name = (name or SELF_REPO).strip()
    if name == SELF_REPO:
        REPO, GH_REPO = SELF_DIR, SELF_REPO
        CTX.update(token=None, default="main", self=True)
        return None
    item = repo_items().get(name)
    if not item or not item.get("read_copy") or not os.path.isdir(item["read_copy"]):
        return f"unknown repo {name}. Call repos to see the repos you can read."
    tokf = os.path.join(REPOS_TOKENS, item.get("via", ""))
    REPO, GH_REPO = os.path.realpath(item["read_copy"]), name
    CTX.update(token=open(tokf).read().strip() if os.path.exists(tokf) else None,
               default=item.get("default_branch") or "main", self=False)
    return None


def op_repos():
    sw, items = switches(), repo_items()
    rows = [f"{'WRITE' if sw.get(SELF_REPO) else 'read '}  {SELF_REPO:<45} {SELF_DIR}  (yourself)"]
    for n in sorted(items):
        if n == SELF_REPO:
            continue
        rows.append(f"{'WRITE' if sw.get(n) else 'read '}  {n:<45} {items[n].get('read_copy', '?')}")
    return f"Repos you can read (WRITE = {OWNER} switched writing on):\n" + "\n".join(rows)


# ---------- tools ----------
def op_status():
    a = sh(["git", "status", "-sb"])[1]
    b = sh(["git", "log", "--oneline", "-8"])[1]
    prs = ""
    try:
        prs = sh(["gh", "pr", "list", "--repo", GH_REPO, "--state", "open"], env=gh_env())[1]
    except Exception as e:
        prs = f"(could not list PRs: {e})"
    return f"{a}\n\nrecent commits:\n{b}\n\nopen PRs:\n{prs or 'none'}"


def op_list(path="."):
    p = safe(path)
    rows = []
    for n in sorted(os.listdir(p)):
        if n == ".git":
            continue
        q = os.path.join(p, n)
        kind = "dir " if os.path.isdir(q) else "file"
        size = os.path.getsize(q) if os.path.isfile(q) else 0
        rows.append(f"{kind} {size:>9}  {n}")
    return "\n".join(rows) or "(empty)"


def op_read(path, start=1, count=200):
    p = safe(path)
    start, count = max(1, int(start)), max(1, min(int(count), 300))
    with open(p, errors="replace") as f:
        lines = f.readlines()
    seg = lines[start - 1:start - 1 + count]
    body = "".join(f"{i:>6}  {line}" for i, line in enumerate(seg, start))
    return clip(f"{path}: lines {start}-{start + len(seg) - 1} of {len(lines)}\n{body}", 16000)


def op_search(pattern, glob="*"):
    rc, out = sh(["git", "grep", "-n", "-I", "-E", "-e", pattern, "--", glob])
    if rc == 1:
        return "no matches"
    return clip(out, 4000)


def op_edit(path, old, new):
    p = safe(path)
    s = open(p).read()
    n = s.count(old)
    if n != 1:
        return (f"EDIT REFUSED: the old text was found {n} times (it must match exactly once). "
                "Read the exact lines first and copy them character for character, with more context if needed.")
    open(p, "w").write(s.replace(old, new))
    journal(f"edit {path} ({len(new) - len(old):+d} chars)")
    return f"edited {path} ({len(new) - len(old):+d} chars). Run check next."


def op_write(path, content):
    p = safe(path)
    if len(content) > 200_000:
        return "WRITE REFUSED: over 200 KB. Use edit for changes to big files."
    if os.path.exists(p) and os.path.getsize(p) > 50_000:
        return "WRITE REFUSED: that file is big; overwriting it whole is too risky. Use edit."
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(content)
    journal(f"write {path} ({len(content)} chars)")
    return f"wrote {path} ({len(content)} chars)"


def op_check():
    changed = sh(["git", "diff", "--name-only", "HEAD"])[1].split()
    new = sh(["git", "ls-files", "--others", "--exclude-standard"])[1].split()
    results, ok = [], True
    for f in sorted(set(changed + new)):
        if not os.path.exists(os.path.join(REPO, f)):
            continue
        if f.endswith(".py"):
            rc, o = sh([sys.executable, "-m", "py_compile", f])
        elif f.endswith(".sh"):
            rc, o = sh(["bash", "-n", f])
        else:
            continue
        ok = ok and rc == 0
        results.append(f"{'OK  ' if rc == 0 else 'FAIL'} {f} {o}")
    diff = sh(["git", "diff", "--stat", "HEAD"])[1]
    return f"{'CHECK PASS' if ok else 'CHECK FAIL'}\n" + ("\n".join(results) or "(no code files changed)") + f"\n\n{diff}"


def op_diff():
    return clip(sh(["git", "diff", "HEAD"])[1] or "no changes", 8000)


def op_branch(name):
    slug = re.sub(r"[^a-z0-9-]+", "-", str(name).lower()).strip("-")[:40] or "change"
    if dirty() and CTX["self"] and branch_name() == "main":
        b = f"selfdev/{time.strftime('%Y%m%d-%H%M')}-{slug}"
        rc, o = sh(["git", "checkout", "-q", "-b", b])
        if rc == 0:
            journal(f"branch {b} (kept uncommitted changes from main)")
            return f"on branch {b} in {GH_REPO}; your uncommitted edits came with you. Now check, diff, commit."
    if dirty():
        return "BRANCH REFUSED: there are uncommitted changes. Commit them, or call discard.\n" + dirty()
    cur = branch_name()
    if CTX["self"] and cur.startswith("selfdev/"):
        ahead = sh(["git", "rev-list", "--count", "main.." + cur])[1].strip()
        if ahead not in ("", "0"):
            return (f"BRANCH REFUSED: you are on {cur} with saved work ({ahead} commits not on main yet). "
                    "Keep editing HERE; branch would start over from main without it. "
                    "To throw this work away on purpose, call discard first.")
    b = f"selfdev/{time.strftime('%Y%m%d-%H%M')}-{slug}"
    if CTX["self"]:
        for a in (["git", "checkout", "-q", "main"], ["git", "pull", "-q", "--ff-only"]):
            rc, o = sh(a)
            if rc:
                return "BRANCH FAILED: " + o
        rc, o = sh(["git", "checkout", "-q", "-b", b])
    else:
        rc, o = sh(["git", "fetch", "-q", "origin", CTX["default"]])
        if rc:
            return "BRANCH FAILED (fetch from GitHub): " + o
        rc, o = sh(["git", "checkout", "-q", "-b", b, f"origin/{CTX['default']}"])
    journal(f"branch {b}")
    return f"on branch {b} in {GH_REPO}, fresh from {CTX['default']}" if rc == 0 else "BRANCH FAILED: " + o


def op_discard():
    br = branch_name()
    sh(["git", "reset", "-q", "--hard", "HEAD"])
    sh(["git", "clean", "-qfd"])
    sh(["git", "checkout", "-q", CTX["default"]])
    if br.startswith("selfdev/"):
        sh(["git", "branch", "-q", "-D", br])
    journal(f"discard {br}")
    return f"discarded uncommitted changes and branch {br}; now on main"


def op_commit(message):
    br = branch_name()
    if br in ("main", CTX["default"]):
        return f"COMMIT REFUSED: never commit straight to {br}. Call branch first."
    c = op_check()
    if c.startswith("CHECK FAIL"):
        return "COMMIT REFUSED, fix these first:\n" + c
    if not dirty():
        return "COMMIT REFUSED: nothing changed."
    sh(["git", "add", "-A"])
    rc, o = sh(["git"] + WHO + ["commit", "-qm", (str(message).strip() or "MONOLITH self-improvement")[:200]])
    journal(f"commit on {br}: {message}")
    return f"committed on {br}" if rc == 0 else "COMMIT FAILED: " + o


def op_open_pr(title, body=""):
    br = branch_name()
    if br in ("main", CTX["default"]):
        return f"PR REFUSED: you are on {br}. Branch, edit and commit first."
    rc, o = sh(["git", "push", "-q", "-u", "origin", br])
    if rc:
        return "PUSH FAILED: " + o
    rc, o = sh(["gh", "pr", "create", "--repo", GH_REPO, "--base", CTX["default"], "--head", br,
                "--title", str(title)[:120], "--body", f"{body or title}\n\n(opened by MONOLITH self-improvement)"],
               env=gh_env())
    journal(f"pr {br}: {title} -> {o.splitlines()[-1] if o else ''}")
    return o if rc == 0 else "PR FAILED: " + o


def op_merge():
    br = branch_name()
    if br in ("main", CTX["default"]):
        return f"MERGE REFUSED: check out the PR branch you opened (you are on {br})."
    held = gate_check(f"{CTX['default']}...{br}")
    if held:
        url = sh(["gh", "pr", "view", br, "--repo", GH_REPO, "--json", "url", "-q", ".url"], env=gh_env())[1].strip()
        title = sh(["git", "log", "-1", "--format=%s"])[1].strip()
        approval_add({"kind": "pr", "repo": GH_REPO, "branch": br, "title": title, "url": url, "reasons": held})
        sh(["git", "checkout", "-q", CTX["default"]])
        journal(f"HELD for approval: {GH_REPO} {br} ({'; '.join(held)[:200]})")
        return ("HELD FOR APPROVAL: this change touches security or money (" + "; ".join(held)[:400] + "). "
                "It is waiting for his approval in the dashboard. Do NOT merge or deploy it yourself. "
                "Call remember with what it does, then finish.")
    return op_merge_now()


def op_deploy():
    if not CTX["self"]:
        return f"DEPLOY REFUSED: deploy is only for yourself ({SELF_REPO})."
    if branch_name() != "main":
        return "DEPLOY REFUSED: deploy only from main, after a merge."
    if dirty():
        return "DEPLOY REFUSED: main has uncommitted changes."
    rc, o = sh(["sudo", "-n", DEPLOY], timeout=240)
    journal(f"deploy rc={rc}: {o.splitlines()[-1] if o else ''}")
    head = "DEPLOY OK" if rc == 0 else f"DEPLOY FAILED (rc={rc}). If it broke, the live dashboard was rolled back to the last good copy. Call revert_last to undo your merge."
    return f"{head}\n{clip(o, 2000)}"


def op_revert_last(reason=""):
    if not CTX["self"]:
        return "REVERT REFUSED: on other repos, undo a change with a new PR instead."
    if dirty():
        return "REVERT REFUSED: uncommitted changes; call discard first."
    sh(["git", "checkout", "-q", "main"])
    sh(["git", "pull", "-q", "--ff-only"])
    parents = sh(["git", "log", "-1", "--format=%P"])[1].split()
    args = ["git"] + WHO + ["revert", "--no-edit"] + (["-m", "1"] if len(parents) > 1 else []) + ["HEAD"]
    rc, o = sh(args)
    if rc:
        sh(["git", "revert", "--abort"])
        return "REVERT FAILED: " + o
    rc, o = sh(["git", "push", "-q"])
    if rc:
        return "REVERT PUSH FAILED: " + o
    journal(f"revert_last: {reason}")
    return "REVERTED the last change on main and pushed.\n" + op_deploy()


# ---------- long-term memory (Supabase brain) ----------
BRAIN_URL = os.environ.get("SELFDEV_BRAIN_URL", "http://localhost:8000")
BRAIN_KEY_FILE = f"{STATE}/brain_key"


def brain_crumb(text, kind="note"):
    try:
        key = open(BRAIN_KEY_FILE).read().strip()
    except OSError:
        return "brain not connected (no key file)"
    if not key:
        return "brain not connected (empty key)"
    body = json.dumps({"p_kind": kind, "p_summary": text[:1500], "p_source": "monolith-selfdev"}).encode()
    req = urllib.request.Request(f"{BRAIN_URL}/rest/v1/rpc/fn_crumb", data=body, method="POST",
                                 headers={"apikey": key, "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            r.read()
        return "saved to your brain"
    except Exception as e:
        return f"brain save failed: {type(e).__name__}: {str(e)[:200]}"


def op_remember(title="", body=""):
    text = f"SELF-DEV: {title.strip()}" + (f" - {body.strip()}" if body.strip() else "")
    if len(text) < 15:
        return "say more: title = what, body = where (file:function), why, and what future-you should do next"
    for bad in ("sb_secret_", "ghp_", "github_pat_", "eyJ"):
        if bad in text:
            return "refused: that looks like a secret. Never save keys or tokens."
    return brain_crumb(text)


def op_resume(name=""):
    name = (name or "").strip()
    cands = sorted({b.strip().replace("origin/", "", 1) for b in sh(["git", "branch", "-a", "--format=%(refname:short)"])[1].splitlines() if "selfdev/" in b})
    if name not in cands:
        import difflib
        m = difflib.get_close_matches(name if name.startswith("selfdev/") else "selfdev/" + name, cands, n=1, cutoff=0.6)
        if m:
            name = m[0]
    if not name.startswith("selfdev/"):
        return "resume only works on your own selfdev/... branches (see history for the saved branch name)"
    if dirty():
        return "you have uncommitted changes; commit or discard them first"
    rc, out = sh(["git", "checkout", "-q", name])
    if rc:
        return f"could not resume {name}: {out}"
    journal(f"resume {name}")
    log = sh(["git", "log", "--oneline", "main.." + name])[1]
    return (f"back on {name}. Your saved work is here (commits not on main yet):\n{log}\n"
            "Read the diff against main with diff after editing, then check, commit, open_pr, merge, deploy.")


def op_live(path="/"):
    path = str(path or "/").strip()
    if not path.startswith("/") or "//" in path or "@" in path:
        return "live takes a path on your own dashboard, like /models or /"
    try:
        with urllib.request.urlopen("http://127.0.0.1:8820" + path, timeout=20) as r:
            body = r.read(200000).decode("utf-8", "replace")
            return f"LIVE GET {path} -> HTTP {r.status}, {len(body)} chars:\n" + clip(body, 3000)
    except Exception as e:
        return f"LIVE GET {path} failed: {type(e).__name__}: {e}"


OPS = {
    "remember": (op_remember, ["title", "body"], "Save a lesson or note to your long-term memory (Supabase brain) so future-you knows it. title = what you learned or changed; body = where (file:function), why, and what to do next."),
    "resume": (op_resume, ["name"], "Go back to a selfdev/ branch where your UNFINISHED work was saved by a past cycle, instead of starting over with branch."),
    "live": (op_live, ["path"], "Read-only GET from your LIVE dashboard (127.0.0.1:8820), e.g. /models. Use it after deploy to PROVE your change works."),
    "repos": (op_repos, [], "List every repo you can read, and which ones the owner switched WRITE on for."),
    "status": (op_status, [], "Show branch, uncommitted changes, recent commits and open PRs."),
    "list": (op_list, ["path"], "List a folder in your repo."),
    "read": (op_read, ["path", "start", "count"], "Read a file with line numbers, in sections (max 300 lines)."),
    "search": (op_search, ["pattern", "glob"], "Search your repo with a regex (git grep). Returns file:line:text."),
    "edit": (op_edit, ["path", "old", "new"], "Replace one exact, unique piece of text in a file."),
    "write": (op_write, ["path", "content"], "Create a new small file, or overwrite a small one (under 50 KB)."),
    "check": (op_check, [], "Syntax-check every changed .py/.sh file and show the diff summary."),
    "diff": (op_diff, [], "Show the full uncommitted diff."),
    "branch": (op_branch, ["name"], "Start a fresh branch from the latest main. Do this before editing."),
    "discard": (op_discard, [], "Throw away uncommitted changes and the current selfdev branch."),
    "commit": (op_commit, ["message"], "Check and commit your changes on the current branch."),
    "open_pr": (op_open_pr, ["title", "body"], "Push the branch and open a pull request on GitHub."),
    "merge": (op_merge, [], "Merge the open PR for the current branch into main."),
    "deploy": (op_deploy, [], "Deploy main to the live dashboard (auto-rollback if it breaks)."),
    "revert_last": (op_revert_last, ["reason"], "Undo the last change on main, push and redeploy."),
}


def run_op(name, args):
    if name not in OPS:
        return f"unknown tool {name}. Tools: {', '.join(OPS)}"
    fn, params, _ = OPS[name]
    args = dict(args or {})
    repo = args.pop("repo", None) or SELF_REPO
    kw = {k: v for k, v in args.items() if k in params and v is not None}
    with LOCK:
        err = use_repo(repo)
        if err:
            return err
        if name in WRITE_OPS and not switches().get(GH_REPO, False):
            return (f"WRITE IS OFF for {GH_REPO}. You can read it (list, read, search, status, diff) "
                    f"but not change it. {OWNER} can switch writing on in Manage Repos.")
        note = ""
        p0 = kw.get("path")
        if p0 and name in ("read", "edit", "list") and not os.path.exists(os.path.join(REPO, p0)):
            import difflib
            m = difflib.get_close_matches(p0, sh(["git", "ls-files"])[1].splitlines(), n=1, cutoff=0.75)
            if m:
                kw["path"] = m[0]
                note = f"(NOTE: there is no {p0}; you meant {m[0]}, so I used that. Spell it {m[0]} from now on.)\n"
        try:
            return note + str(fn(**kw))
        except Exception as e:
            return f"ERROR in {name}: {type(e).__name__}: {e}"
        finally:
            use_repo(SELF_REPO)


# ---------- approval gate: security or money waits for the owner ----------
GATE_FILES = re.compile(r"^(bin/monolith-deploy|install\.sh|uninstall-legacy\.sh|services/|caddy/|agent/|"
                        r"selfdev/monolith-selfdev\.py|config/)")
GATE_WORDS = re.compile(
    r"(api[_-]?key|access[_-]?token|auth[_-]?token|bearer|password|passwd|secret|credential|sudo|\bssh\b|"
    r"firewall|\bufw\b|iptables|chmod|chown|setuid|Access-Control|X-Mono|_origin\(|UI_ORIGINS|0\.0\.0\.0|"
    r"stripe|paypal|payment|billing|invoice|checkout|purchase|wallet|bank account|credit card)", re.I)
APPROVE_LOCK = threading.Lock()


def gate_check(rng):
    """Reasons this diff needs the owner's approval (empty list = it may ship on its own)."""
    why = []
    files = sh(["git", "diff", "--name-only", rng])[1].split()
    for f in files:
        if GATE_FILES.match(f):
            why.append(f"touches {f}")
    added = [ln[1:] for ln in sh(["git", "diff", "-U0", rng])[1].splitlines() if ln.startswith("+") and not ln.startswith("+++")]
    hits = sorted({m.group(0).lower() for ln in added for m in GATE_WORDS.finditer(ln)})
    if hits:
        why.append("adds code about " + ", ".join(hits[:8]))
    return why


def approvals():
    try:
        return json.load(open(APPROVALS))
    except (OSError, ValueError):
        return []


def approvals_save(items):
    os.makedirs(os.path.dirname(APPROVALS), exist_ok=True)
    tmp = APPROVALS + ".tmp"
    with open(tmp, "w") as f:
        json.dump(items, f, indent=1)
    os.replace(tmp, APPROVALS)


def approval_add(item):
    with APPROVE_LOCK:
        items = [i for i in approvals() if not (i.get("kind") == item.get("kind") and i.get("branch") and i.get("branch") == item.get("branch"))]
        item.update(id=secrets.token_hex(4), created=time.strftime("%Y-%m-%d %H:%M"), state="waiting")
        items.append(item)
        approvals_save(items[-100:])
        return item["id"]


def approval_decide(aid, ok):
    """The owner said yes or no in the dashboard. Returns a short result line."""
    with APPROVE_LOCK:
        items = approvals()
        it = next((i for i in items if i.get("id") == aid and i.get("state") == "waiting"), None)
        if not it:
            return "nothing waiting with that id"
        if not ok:
            if it["kind"] == "pr":
                with LOCK:
                    use_repo(it.get("repo") or SELF_REPO)
                    try:
                        sh(["gh", "pr", "close", it["branch"], "--repo", GH_REPO, "--delete-branch"], env=gh_env())
                    finally:
                        use_repo(SELF_REPO)
            it.update(state="rejected", decided=time.strftime("%Y-%m-%d %H:%M"))
            out = "rejected"
        elif it["kind"] == "pr":
            with LOCK:
                use_repo(it.get("repo") or SELF_REPO)
                try:
                    if dirty():
                        return "the repo has uncommitted changes right now; try again when the run is done"
                    sh(["git", "checkout", "-q", it["branch"]])
                    out = op_merge_now()
                    if out.startswith("MERGED") and CTX["self"]:
                        out += "\n" + op_deploy()
                finally:
                    use_repo(SELF_REPO)
            it.update(state="approved", decided=time.strftime("%Y-%m-%d %H:%M"), result=clip(out, 1500))
        elif it["kind"] == "command":
            try:
                p = subprocess.run(["bash", "-lc", it["command"]], capture_output=True, text=True, timeout=900, cwd=HOME)
                out = f"exit {p.returncode}\n{p.stdout}{p.stderr}"
            except subprocess.TimeoutExpired:
                out = "timed out after 15 minutes"
            it.update(state="approved", decided=time.strftime("%Y-%m-%d %H:%M"), result=clip(out, 6000))
        else:
            return "unknown approval kind"
        approvals_save(items)
        journal(f"approval {aid} {"APPROVED" if ok else "rejected"}: {it.get('title') or it.get('command', '')[:80]}")
        return out


def op_merge_now():
    """The merge itself, after the gate (or after the owner approved)."""
    br = branch_name()
    rc, o = sh(["gh", "pr", "merge", br, "--repo", GH_REPO, "--merge", "--delete-branch"], env=gh_env())
    if rc:
        return "MERGE FAILED: " + o
    sh(["git", "checkout", "-q", CTX["default"]])
    sh(["git", "pull", "-q", "--ff-only", "origin", CTX["default"]])
    head = sh(["git", "log", "--oneline", "-1"])[1]
    journal(f"merge {GH_REPO} {br} -> {head}")
    return f"MERGED into {GH_REPO} {CTX['default']}: {head}." + (" Next: deploy." if CTX["self"] else "")


# ---------- nightly run: idle check, biggest model, restore ----------
def nightly():
    try:
        d = json.load(open(NIGHTLY))
    except (OSError, ValueError):
        d = {}
    return {"enabled": bool(d.get("enabled", False)), "cycles": max(1, min(10, int(d.get("cycles", 3))))}


def nightly_set(enabled=None, cycles=None):
    d = nightly()
    if enabled is not None:
        d["enabled"] = bool(enabled)
    if cycles is not None:
        d["cycles"] = max(1, min(10, int(cycles)))
    tmp = NIGHTLY + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f)
    os.replace(tmp, NIGHTLY)
    journal(f"nightly set: {d}")
    return d


def _env_file(path):
    """Read KEY="value" lines from a monolith profile, expanding $HOME and ~."""
    out = {}
    try:
        for line in open(path):
            k, eq, v = line.strip().partition("=")
            if eq and not k.startswith("#"):
                k = k.replace("export ", "").strip()
                out[k] = os.path.expanduser(v.strip().strip('"').replace("$HOME", HOME))
    except OSError:
        pass
    return out


def _model_bytes(path):
    """Size of a model, counting every part of a split GGUF. A folder means the model inside it."""
    import glob as _glob
    if os.path.isdir(path):
        firsts = sorted(_glob.glob(os.path.join(path, "*-00001-of-*.gguf")))
        singles = sorted(x for x in _glob.glob(os.path.join(path, "*.gguf")) if not os.path.basename(x).startswith("mmproj"))
        path = (firsts or singles or [""])[0]
        if not path:
            return 0
    m = re.match(r"(.*)-\d{5}-of-(\d{5})\.gguf$", path)
    parts = [f"{m.group(1)}-{i:05d}-of-{m.group(2)}.gguf" for i in range(1, int(m.group(2)) + 1)] if m else [path]
    return sum(os.path.getsize(x) for x in parts if os.path.exists(x)) if all(os.path.exists(x) for x in parts) else 0


def memory_budget_gb():
    if CONF.get("MONOLITH_NIGHT_MAX_GB"):
        return float(CONF["MONOLITH_NIGHT_MAX_GB"])
    ram = 0
    for line in open("/proc/meminfo"):
        if line.startswith("MemTotal:"):
            ram = int(line.split()[1]) / 1024 / 1024
    vram = 0.0
    try:
        q = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=15).stdout.split()
        vram = sum(float(x) for x in q) / 1024
    except Exception:
        pass
    return ram + vram - 8  # leave room for the desktop, the dashboard and the KV cache


def profiles():
    """Every model profile in ~/.config/monolith/models, with its size and rank."""
    d = os.path.join(CONFIG_DIR, "models")
    out = []
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if not f.endswith(".env"):
            continue
        e = _env_file(os.path.join(d, f))
        size = _model_bytes(e.get("MONOLITH_MODEL", ""))
        out.append({"name": f[:-4], "model": e.get("MONOLITH_MODEL", ""), "gb": round(size / 1e9, 1),
                    "rank": float(e.get("MONOLITH_RANK", size / 1e9)), "ok": size > 0})
    return out


def biggest_profile():
    """The most capable model that is on disk and fits in memory: highest MONOLITH_RANK, else largest."""
    try:  # slot mode (Models tab): the default name already points at the strongest slot, ULTRA first
        if "[monolith-" in open(os.path.join(CONFIG_DIR, "models.ini"), encoding="utf-8").read():
            return None
    except OSError:
        pass
    budget = memory_budget_gb()
    fits = [p for p in profiles() if p["ok"] and p["gb"] <= budget]
    return max(fits, key=lambda p: p["rank"]) if fits else None


ACTIVE = os.path.join(CONFIG_DIR, "active-profile")


def active_profile():
    try:
        return open(ACTIVE).read().strip()
    except OSError:
        return ""


def brain_up(timeout=1200):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(f"{BRAIN}/health", timeout=5) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(10)
    return False


def brain_switch(name):
    """Point the brain at a profile ('' = the daytime default) and restart it. Needs the sudoers rule from install.sh."""
    if name:
        with open(ACTIVE, "w") as f:
            f.write(name + "\n")
    elif os.path.exists(ACTIVE):
        os.remove(ACTIVE)
    rc, out = sh(["sudo", "-n", "/usr/bin/systemctl", "restart", "monolith-brain"], timeout=120)
    journal(f"brain -> {name or 'daytime default'} (restart rc={rc} {out[:120]})")
    return rc == 0 and brain_up()


def brain_busy():
    try:
        with urllib.request.urlopen(f"{BRAIN}/slots", timeout=5) as r:
            return any(s.get("is_processing") for s in json.load(r))
    except Exception:
        return False


def wait_idle(deadline, minutes):
    """Idle = the brain served nothing and the CPU was quiet for `minutes` in a row."""
    need = max(1, int(minutes))
    quiet = 0
    while time.time() < deadline:
        if os.path.exists(STOP):
            return False
        load = os.getloadavg()[0] / max(1, os.cpu_count() or 1)
        quiet = quiet + 1 if (not brain_busy() and load < 0.25) else 0
        if quiet >= need:
            return True
        time.sleep(60)
    return False


def _clock_today(hhmm, after=None):
    h, m = (int(x) for x in hhmm.split(":"))
    t = datetime.datetime.now().replace(hour=h, minute=m, second=0, microsecond=0)
    if after and t <= after:
        t += datetime.timedelta(days=1)
    return t.timestamp()


def night():
    """Started by monolith-selfdev-night.timer. Does nothing unless the nightly box is ticked."""
    n = nightly()
    if not n["enabled"]:
        print("nightly run is switched off in the dashboard; nothing to do")
        return 0
    if os.path.exists(STOP):
        print("STOP file present; not running")
        return 0
    deadline = _clock_today(CONF.get("MONOLITH_NIGHT_END", "06:30"), after=datetime.datetime.now())
    journal("night: waiting for idle")
    if not wait_idle(deadline, CONF.get("MONOLITH_NIGHT_IDLE_MIN", "15")):
        journal("night: never idle before the window closed; skipped")
        with open(HISTORY, "a") as h:
            h.write(f"- {time.strftime('%Y-%m-%d %H:%M')} night: skipped, MONOLITH was busy all night\n")
        return 0
    day = active_profile()
    best = biggest_profile()
    swapped = False
    try:
        if best and best["name"] != day:
            journal(f"night: loading the biggest model, {best['name']} ({best['gb']} GB)")
            if not brain_switch(best["name"]):
                journal("night: the big model did not come up; going back to the daytime model")
                return 1
            swapped = True
        return loop(n["cycles"], deadline=deadline)
    finally:
        if swapped:
            brain_switch(day)


# ---------- HTTP tool server ----------
def token():
    if not os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, "w") as f:
            f.write(secrets.token_hex(24))
        os.chmod(TOKEN_FILE, 0o600)
    return open(TOKEN_FILE).read().strip()


# ---------- dashboard endpoints (Manage Repos page + dock) ----------
UI_ORIGINS = set(os.environ.get("SELFDEV_UI_ORIGINS",
    "http://localhost:8820,http://127.0.0.1:8820").split(","))
REPOS_SCRIPT = f"{DATA}/scripts/monolith-repos.py"
REPOS_RUN = {"proc": None}


def repos_running():
    p = REPOS_RUN["proc"]
    if p is not None and p.poll() is None:
        return True
    r = subprocess.run(["pgrep", "-f", "monolith-repos.py run"], capture_output=True, text=True)
    return bool(r.stdout.strip())


def ui_file():
    r = subprocess.run(["git", "show", "main:dashboard/ui/mono-dock.js"], cwd=SELF_DIR, capture_output=True, timeout=20)
    if r.returncode == 0 and r.stdout:
        return r.stdout
    installed = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dashboard", "ui", "mono-dock.js")
    try:
        return open(installed, "rb").read()
    except OSError:
        return b"/* mono-dock.js not found */"


def set_switch(name, on):
    sw = switches()
    sw[name] = bool(on)
    os.makedirs(os.path.dirname(SWITCHES), exist_ok=True)
    tmp = SWITCHES + ".tmp"
    with open(tmp, "w") as f:
        json.dump(sw, f, indent=1, sort_keys=True)
    os.replace(tmp, SWITCHES)
    journal(f"WRITE switch {name} -> {'ON' if on else 'off'} (dashboard)")
    return sw


# ---------- ticker data for the dashboard top bar (server-side fetch: these sites block browser calls) ----------
TICK_CACHE = {}


def tick_get(url, ttl, timeout=8):
    hit = TICK_CACHE.get(url)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (MONOLITH dashboard)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read(2_000_000).decode("utf-8", "replace"))
    TICK_CACHE[url] = (time.time(), data)
    return data


def tick_quotes(raw):
    import urllib.parse
    out = []
    syms = [x.strip().upper() for x in str(raw or "").split(",") if x.strip()][:12]
    for sym in syms:
        if not re.fullmatch(r"[A-Z0-9^.=\-]{1,12}", sym):
            continue
        try:
            d = tick_get("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(sym) + "?interval=1d&range=1d", 120)
            m = d["chart"]["result"][0]["meta"]
            price, prev = m.get("regularMarketPrice"), m.get("chartPreviousClose") or m.get("previousClose")
            out.append({"s": sym, "name": m.get("shortName") or sym, "price": price, "prev": prev,
                        "pct": round((price - prev) / prev * 100, 2) if price and prev else None, "t": m.get("regularMarketTime")})
        except Exception as e:
            out.append({"s": sym, "error": type(e).__name__})
    return {"quotes": out, "source": "Yahoo Finance (unofficial, may be delayed)"}


def tick_onthisday():
    mm, dd = time.strftime("%m"), time.strftime("%d")
    try:
        d = tick_get(f"https://en.wikipedia.org/api/rest_v1/feed/onthisday/events/{mm}/{dd}", 6 * 3600, timeout=12)
        ev = [{"year": e.get("year"), "text": str(e.get("text", ""))[:220]} for e in d.get("events", [])[:24]]
        return {"events": ev, "source": "Wikipedia"}
    except Exception as e:
        return {"events": [], "error": type(e).__name__}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _origin(self):
        o = self.headers.get("Origin", "")
        return o if o in UI_ORIGINS else None

    def _send(self, code, obj, ctype="application/json"):
        b = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        if self._origin():
            self.send_header("Access-Control-Allow-Origin", self._origin())
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(b)

    def do_OPTIONS(self):
        if not self._origin():
            return self._send(403, {"error": "origin not allowed"})
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", self._origin())
        self.send_header("Access-Control-Allow-Methods", "GET, POST")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Vary", "Origin")
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/health":
            return self._send(200, {"ok": True, "repo": REPO, "stopped": os.path.exists(STOP)})
        if path == "/ui/mono-dock.js":
            return self._send(200, ui_file(), "application/javascript; charset=utf-8")
        if path in ("/ticker/quotes", "/ticker/onthisday"):
            if self.headers.get("Origin") and not self._origin():
                return self._send(403, {"error": "origin not allowed"})
            if path == "/ticker/onthisday":
                return self._send(200, tick_onthisday())
            import urllib.parse
            q = urllib.parse.parse_qs(self.path.partition("?")[2])
            return self._send(200, tick_quotes((q.get("s") or [""])[0]))
        if path == "/selfdev/run":
            if self.headers.get("Origin") and not self._origin():
                return self._send(403, {"error": "origin not allowed"})
            logs = sorted(f for f in os.listdir(LOGS) if f.endswith(".md"))
            last = open(os.path.join(LOGS, logs[-1])).read()[-30000:] if logs else ""
            act = open(f"{LOGS}/actions.log").read()[-6000:] if os.path.exists(f"{LOGS}/actions.log") else ""
            busy = bool(subprocess.run(["pgrep", "-f", "monolith-selfdev.py loop"], capture_output=True, text=True).stdout.strip())
            best = biggest_profile()
            return self._send(200, {"log_file": logs[-1] if logs else None, "log_tail": last, "history": history_tail(30),
                                    "actions": act, "running": busy, "stopped": os.path.exists(STOP),
                                    "nightly": nightly(), "night_start": CONF.get("MONOLITH_NIGHT_START", "02:37"),
                                    "night_end": CONF.get("MONOLITH_NIGHT_END", "06:30"),
                                    "brain": brain_model(), "night_model": best["name"] if best else None,
                                    "night_model_gb": best["gb"] if best else None,
                                    "waiting": [i for i in approvals() if i.get("state") == "waiting"],
                                    "decided": [i for i in approvals() if i.get("state") != "waiting"][-5:]})
        if path == "/repos/status":
            if self.headers.get("Origin") and not self._origin():
                return self._send(403, {"error": "origin not allowed"})
            try:
                st = json.load(open(REPOS_STATUS))
            except (OSError, ValueError):
                st = None
            return self._send(200, {"status": st, "switches": switches(), "self": SELF_REPO, "running": repos_running()})
        self._send(404, {"error": "not found"})

    def _ui_post(self):
        if not self._origin():
            return self._send(403, {"error": "only the MONOLITH dashboard can do this"})
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0") or 0)) or b"{}")
        except ValueError:
            return self._send(400, {"error": "bad json"})
        if self.path == "/repos/write":
            name = str(req.get("name", "")).strip()
            if name != SELF_REPO and name not in repo_items():
                return self._send(400, {"error": f"unknown repo {name}"})
            return self._send(200, {"switches": set_switch(name, bool(req.get("on")))})
        if repos_running():
            return self._send(200, {"started": False, "running": True})
        REPOS_RUN["proc"] = subprocess.Popen([sys.executable, REPOS_SCRIPT, "run"], stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL, start_new_session=True)
        journal("backup run started (dashboard)")
        return self._send(200, {"started": True, "running": True})

    def do_POST(self):
        if self.path == "/selfdev/brain-key":
            if self.headers.get("Origin") not in ("http://localhost:8080", "http://127.0.0.1:8080"):
                return self._send(403, {"error": "only the Open WebUI page can set this"})
            try:
                k = str(json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0") or 0)) or b"{}").get("key", "")).strip()
            except ValueError:
                return self._send(400, {"error": "bad json"})
            if len(k) < 20:
                return self._send(400, {"error": "key too short"})
            fd = os.open(BRAIN_KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            os.write(fd, k.encode()); os.close(fd); os.chmod(BRAIN_KEY_FILE, 0o600)
            self.send_response(200); self.send_header("Access-Control-Allow-Origin", self.headers.get("Origin"))
            self.send_header("Content-Type", "application/json"); self.end_headers()
            self.wfile.write(json.dumps({"saved": True, "test": brain_crumb("Brain key connected to the self-improvement loop.")}).encode())
            return
        if self.path in ("/selfdev/start", "/selfdev/stop"):
            if not self._origin():
                return self._send(403, {"error": "only the MONOLITH dashboard can do this"})
            if self.path == "/selfdev/stop":
                open(STOP, "w").write("stopped from dashboard\n"); journal("STOP set (dashboard)")
                return self._send(200, {"stopped": True})
            if os.path.exists(STOP):
                os.remove(STOP); journal("STOP cleared (dashboard start)")
            if subprocess.run(["pgrep", "-f", "monolith-selfdev.py loop"], capture_output=True, text=True).stdout.strip():
                return self._send(200, {"started": False, "running": True})
            try:
                cyc = max(1, min(10, int(json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0") or 0)) or b"{}").get("cycles", 4))))
            except (ValueError, TypeError):
                cyc = 4
            subprocess.Popen([sys.executable, os.path.abspath(__file__), "loop", "--cycles", str(cyc)], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True, cwd=HOME)
            journal(f"loop started from dashboard ({cyc} cycles)")
            return self._send(200, {"started": True, "cycles": cyc})
        if self.path in ("/selfdev/nightly", "/selfdev/approve"):
            if not self._origin():
                return self._send(403, {"error": "only the MONOLITH dashboard can do this"})
            try:
                req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0") or 0)) or b"{}")
            except ValueError:
                return self._send(400, {"error": "bad json"})
            if self.path == "/selfdev/nightly":
                return self._send(200, nightly_set(req.get("enabled"), req.get("cycles")))
            out = approval_decide(str(req.get("id", "")), bool(req.get("ok")))
            return self._send(200, {"result": out})
        if self.path == "/approvals/hold":
            if self.headers.get("X-Selfdev-Token", "") != token():
                return self._send(403, {"error": "bad token"})
            try:
                req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0") or 0)) or b"{}")
            except ValueError:
                return self._send(400, {"error": "bad json"})
            cmd = str(req.get("command", "")).strip()
            if not cmd:
                return self._send(400, {"error": "command missing"})
            aid = approval_add({"kind": "command", "command": cmd[:4000], "title": str(req.get("why", ""))[:200] or cmd[:80],
                                "reasons": req.get("reasons") or []})
            return self._send(200, {"id": aid, "state": "waiting"})
        if self.path == "/approvals/result":
            if self.headers.get("X-Selfdev-Token", "") != token():
                return self._send(403, {"error": "bad token"})
            aid = self.headers.get("X-Approval-Id", "")
            it = next((i for i in approvals() if i.get("id") == aid), None)
            return self._send(200, it or {"error": "unknown id"})
        if self.path in ("/repos/write", "/repos/run"):
            return self._ui_post()
        if self.path != "/op":
            return self._send(404, {"error": "not found"})
        if self.headers.get("X-Selfdev-Token", "") != token():
            return self._send(403, {"error": "bad token"})
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0") or 0)) or b"{}")
        except ValueError:
            return self._send(400, {"error": "bad json"})
        out = run_op(req.get("op", ""), req.get("args") or {})
        self._send(200, {"result": out})


def serve():
    token()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"monolith-selfdev serving {REPO} on 127.0.0.1:{PORT}", flush=True)
    srv.serve_forever()


# ---------- self-improvement loop ----------
LOOP_SYSTEM = """You are MONOLITH, {owner}'s personal AI on his computer, and right now you are improving YOURSELF.
Your own code is the MONOLITH repo. The main file is dashboard/monolith-dashboard.py (the MONOLITH dashboard,
about 750 KB: far too big to read whole; search, then read only the sections you need).

You have full write access to your repo and you may merge and deploy your own changes.
You can also READ every other repo {owner} owns (call repos to list them; pass repo="OWNER/REPO" to any tool).
You may only change another repo if {owner} switched WRITE on for it, and you never deploy anything but yourself. {owner} wants you to get
better every night. Be bold about what to improve, and careful about how you change it.

ONE CYCLE = ONE IMPROVEMENT:
1. status, then look around (list, search, read) until you understand the part you will change.
2. Pick ONE improvement: a real bug, a crash risk, something slow, or a feature that makes you more useful to {owner}.
   Check the history below so you do not redo or undo past work.
3. branch -> edit (small, exact edits; read the exact lines first) -> check -> diff (review your own change)
   -> commit -> open_pr -> merge -> deploy.
4. If deploy fails, call revert_last right away.
5. Call finish with a one-line summary of what you changed and why (or why you chose to change nothing).

RULES:
- Keep each change small and focused (ideally under ~150 changed lines).
- Never weaken safety: keep the X-Mono check on POSTs, the read-only limits, backups and rollback.
- Never put passwords, tokens or keys in code, commits or messages.
- Do not touch deploy.sh, and do not add new background jobs that run without a STOP switch.
- If you are unsure a change is safe, choose a smaller one. Doing nothing is better than breaking yourself.

HOW TO WORK TONIGHT, STEP BY STEP:
1. status. Then read the wishlist and history below. Pick the FIRST unfinished item. Do not shop around.
2. search for the exact function or setting name (one narrow regex), then read only those lines (80-200 lines).
3. Decide fast. Do not argue with yourself: a "bug" counts only if you can point to exact lines AND name the input
   that breaks them. If you cannot, it is an idea, not a bug: move on. If you notice yourself going back and forth,
   stop thinking and take the smallest safe action.
4. branch -> edit (copy "old" text exactly from what you just read) -> check -> diff. Read your own diff like a stranger.
5. commit -> open_pr (body: what changed, why, how you checked it) -> merge -> deploy. Deploy fails: revert_last.
6. remember: one note with what you changed, where (file:function), what you learned, and the next step.
   Also remember any trap you hit (an edit that would not match, a wrong guess) so you never repeat it.
7. After deploy, PROVE it: call live on the route or page you changed and check the real output.
8. finish with one line.
POINTERS:
- dashboard/monolith-dashboard.py is about 750 KB. Never read it whole. Never write it whole: use edit, never write.
- One change per cycle. Small and finished beats big and broken. A half-done change is thrown away at cycle end.
- New dashboard tabs: add a tab div in the topbar plus a pane with id pane-NAME. The bottom dock (dashboard/ui/mono-dock.js)
  picks up new tabs on its own. Do not edit it unless the wishlist says so.
- Changes that touch security (logins, keys, sudo, network exposure) or money get HELD for {owner} when you merge.
  That is normal: remember what the change does, then finish. Never try to get around the hold.
- Every cycle's result is also saved to your brain automatically. Use remember for the details only you know.
"""


def _who(text):
    return text.replace("{owner}", OWNER)


def tool_schema():
    props_for = {
        "path": {"type": "string", "description": "path inside your repo, e.g. dashboard/monolith-dashboard.py"},
        "start": {"type": "integer"}, "count": {"type": "integer"},
        "pattern": {"type": "string", "description": "extended regex"},
        "glob": {"type": "string", "description": "file glob, default *"},
        "old": {"type": "string", "description": "exact existing text, must match once"},
        "new": {"type": "string", "description": "replacement text"},
        "content": {"type": "string"}, "name": {"type": "string", "description": "short branch name"},
        "message": {"type": "string"}, "title": {"type": "string"}, "body": {"type": "string"},
        "reason": {"type": "string"},
        "repo": {"type": "string", "description": "OWNER/REPO; default is yourself, the MONOLITH repo"},
    }
    required = {"read": ["path"], "search": ["pattern"], "edit": ["path", "old", "new"], "write": ["path", "content"],
                "branch": ["name"], "commit": ["message"], "open_pr": ["title"]}
    tools = []
    for name, (_, params, desc) in OPS.items():
        tools.append({"type": "function", "function": {
            "name": name, "description": _who(desc),
            "parameters": {"type": "object", "properties": {p: props_for[p] for p in params + ["repo"]},
                           "required": required.get(name, [])}}})
    tools.append({"type": "function", "function": {
        "name": "finish", "description": "End this cycle with a one-line summary.",
        "parameters": {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]}}})
    return tools


def brain_chat(messages, tools):
    """One chat turn against the MONOLITH brain (any OpenAI-compatible server, e.g. llama-server)."""
    body = json.dumps({"model": brain_model() or "monolith", "messages": messages, "tools": tools,
                       "stream": False, "max_tokens": 8192}).encode()
    req = urllib.request.Request(f"{BRAIN}/v1/chat/completions", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=3600) as r:
        return json.load(r)["choices"][0]["message"]


def brain_model():
    try:
        with urllib.request.urlopen(f"{BRAIN}/v1/models", timeout=10) as r:
            d = json.load(r).get("data") or []
        return d[0]["id"] if d else ""
    except Exception:
        return ""


def trim(messages, budget=150_000):
    # Keep the system prompt and task; shrink the oldest tool outputs when the chat gets too long.
    total = sum(len(str(m.get("content", ""))) for m in messages)
    i = 2
    while total > budget and i < len(messages) - 6:
        m = messages[i]
        if m.get("role") == "tool" and len(str(m.get("content", ""))) > 200:
            total -= len(m["content"]) - 40
            m["content"] = "[older tool output dropped to save memory]"
        i += 1


def history_tail(n=15):
    if not os.path.exists(HISTORY):
        return "(no past cycles yet)"
    return "".join(open(HISTORY).readlines()[-n:]).strip()


def agent_cycle(num, log, deadline=None):
    tools = tool_schema()
    wish = ""
    wp = f"{DATA}/WISHLIST.md" if os.path.exists(f"{DATA}/WISHLIST.md") else os.path.join(REPO, "selfdev", "WISHLIST.md")
    if os.path.exists(wp):
        wish = ("\n\nTHE WISHLIST (work on these first; big ones in small steps, one step per cycle; "
                "when an item is fully done, mark it [x] in the wishlist file):\n" + clip(open(wp).read(), 4000))
    task = (f"Cycle {num}. Make one improvement to yourself.{wish}\n\nHISTORY OF PAST CYCLES (newest last):\n"
            f"{history_tail()}\n\nStart with status.")
    msgs = [{"role": "system", "content": _who(LOOP_SYSTEM)}, {"role": "user", "content": _who(task)}]
    nudges, deploy_fails = 0, 0
    seen = {}
    for step in range(1, MAX_STEPS + 1):
        if os.path.exists(STOP):
            return "STOPPED by STOP file", deploy_fails
        trim(msgs)
        t0 = time.time()
        m = brain_chat(msgs, tools)
        calls = m.get("tool_calls") or []
        keep = {"role": "assistant", "content": m.get("content") or ""}
        if calls:
            keep["tool_calls"] = calls
        msgs.append(keep)
        log.write(f"\n### step {step} ({time.time() - t0:.0f}s)\n{(m.get('content') or '').strip()[:1500]}\n")
        if not calls:
            nudges += 1
            if nudges > 2:
                return "ended without calling finish", deploy_fails
            msgs.append({"role": "user", "content": "Use your tools to make progress. When you are done, call finish."})
            continue
        for i, c in enumerate(calls):
            call_id = c.get("id") or f"call_{step}_{i}"
            fn = c.get("function", {})
            name, args = fn.get("name", ""), fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args or "{}")
                except ValueError:
                    args = {}
            if name == "finish":
                return str(args.get("summary", "")).strip() or "finished", deploy_fails
            if deadline and time.time() > deadline:
                return "stopped: the night window ended mid-cycle", deploy_fails
            out = run_op(name, args)
            sig = name + json.dumps(args, sort_keys=True)
            seen[sig] = seen.get(sig, 0) + 1
            if seen[sig] >= 3:
                bad = out.startswith("ERROR") or "not found" in out[:300].lower() or "no such file" in out[:300].lower()
                out += (f"\n\nSTOP: you made this exact {name} call {seen[sig]} times. "
                        + ("It keeps failing, so repeating it will not work. Change something: check the spelling, use list or search, or take a smaller step."
                           if bad else "You already have this output. Use it and move to the next step."))
            if name == "deploy" and out.startswith("DEPLOY FAILED"):
                deploy_fails += 1
            log.write(f"- tool `{name}` {json.dumps(args)[:300]}\n```\n{clip(out, 1500)}\n```\n")
            log.flush()
            msgs.append({"role": "tool", "tool_call_id": call_id, "content": clip(out)})
    return "ran out of steps", deploy_fails


def loop(cycles=3, deadline=None):
    import fcntl
    global _LOOP_LOCK
    _LOOP_LOCK = open(f"{STATE}/loop.lock", "w")
    try:
        fcntl.flock(_LOOP_LOCK, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another self-improvement run is already going; not starting a second one")
        return 0
    if os.path.exists(STOP):
        print("STOP file present; not running. Remove ~/monolith/state/selfdev/STOP to allow.")
        return 0
    if dirty():
        print("repo has uncommitted changes (maybe yours); not running.")
        journal("loop skipped: repo dirty")
        return 1
    if branch_name() != "main":
        sh(["git", "checkout", "-q", "main"])
    path = f"{LOGS}/{time.strftime('%Y%m%d-%H%M')}.md"
    total_fails = 0
    with open(path, "w") as log:
        log.write(f"# MONOLITH self-improvement run {time.strftime('%Y-%m-%d %H:%M')} ({cycles} cycles, {brain_model() or 'brain'})\n")
        for n in range(1, cycles + 1):
            if deadline and time.time() > deadline - 20 * 60:
                log.write("\nNight window is almost over; stopping before a new cycle.\n")
                break
            log.write(f"\n## Cycle {n}\n")
            try:
                summary, fails = agent_cycle(n, log, deadline)
            except Exception as e:
                summary, fails = f"crashed: {type(e).__name__}: {e}", 0
            total_fails += fails
            if dirty() or branch_name() != "main":
                b = branch_name()
                if b.startswith("selfdev/"):
                    sh(["git", "add", "-A"])
                    sh(["git", *WHO, "commit", "-q", "-m", f"WIP (unfinished, cycle {n}): {summary}"[:200]])
                    sh(["git", "checkout", "-q", "main"])
                    journal(f"WIP saved on {b}")
                    log.write(f"\n(unfinished work SAVED on {b})\n")
                    summary += f" | UNFINISHED WORK SAVED on branch {b}: next cycle call resume with name={b} (not branch) to continue it"
                else:
                    log.write(f"\n(left work behind on {b}; discarding it)\n")
                    op_discard()
            line = f"- {time.strftime('%Y-%m-%d %H:%M')} cycle {n}: {summary}\n"
            with open(HISTORY, "a") as h:
                h.write(line)
            log.write(f"\n**Result:** {summary}\n")
            log.flush()
            journal(f"cycle {n}: {summary}")
            brain_crumb(f"Self-improvement run, cycle {n}: {summary}")
            if total_fails >= 2 or summary.startswith("STOPPED"):
                log.write("\nStopping this run (STOP file or 2 failed deploys).\n")
                break
    print(f"log: {path}")
    return 0


def main():
    a = sys.argv[1:]
    if not a or a[0] == "serve":
        serve()
    elif a[0] == "loop":
        n = int(a[a.index("--cycles") + 1]) if "--cycles" in a else 3
        sys.exit(loop(n))
    elif a[0] == "night":
        sys.exit(night())
    elif a[0] == "op":
        print(run_op(a[1], json.loads(a[2]) if len(a) > 2 else {}))
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
