#!/usr/bin/env python3
"""MANAGE REPOS: backs up every GitHub repo and gist your accounts can reach, keeps a readable copy
of each for MONOLITH (READ on every repo, automatically), and holds the per-repo WRITE switches.

  monolith-repos.py run                       back up everything + refresh MONOLITH's read copies
  monolith-repos.py status                    show the last report (with WRITE switches)
  monolith-repos.py write OWNER/REPO on|off   flip MONOLITH's WRITE switch for one repo
  monolith-repos.py restore OWNER/REPO [DEST] make a normal working copy from the backup

READ-ONLY toward GitHub: it only lists and fetches, it never pushes, deletes or changes anything there.
Layout:  ~/monolith/backups/git/<owner>/<repo>.git        full mirror (all branches, tags, notes, history)
         ~/monolith/backups/git/<owner>/<repo>.wiki.git   wiki mirror, when the repo has one
         ~/monolith/backups/git/gists/<account>/<id>.git  gists
         ~/monolith/backups/git/_snapshots/<date>/...     weekly git bundles (kept 8 weeks); force-pushes can't erase these
         ~/monolith/backups/git/STATUS.json               last run report (MONOLITH and the dashboard read this)
         ~/monolith/code/<owner>/<repo>                   MONOLITH's READ copy (default branch, refreshed nightly)
Tokens:  ~/monolith/state/repos/tokens/<account>  (mode 600, written by the installer from gh)
Switches:~/monolith/state/repos/write.json        {"OWNER/REPO": true} = MONOLITH may write. Default: off.
"""
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

HOME = os.path.expanduser("~")
DATA = os.environ.get("MONO_DATA", f"{HOME}/monolith")
ROOT = os.environ.get("GITBACKUP_ROOT", f"{DATA}/backups/git")
TOKENS = os.environ.get("GITBACKUP_TOKENS", f"{DATA}/state/repos/tokens")
CODE = os.environ.get("GITBACKUP_CODE", f"{DATA}/code")
SWITCHES = os.environ.get("GITBACKUP_SWITCHES", f"{DATA}/state/repos/write.json")
SELF_REPO, SELF_DIR = "OWNER/monolith", f"{DATA}/repo"
API = os.environ.get("GITBACKUP_API", "https://api.github.com")
KEEP_WEEKS = int(os.environ.get("GITBACKUP_KEEP_WEEKS", "8"))
SNAP_DIR = f"{ROOT}/_snapshots"
STATUS = f"{ROOT}/STATUS.json"
LOG = f"{ROOT}/backup.log"


def log(msg):
    line = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def accounts():
    if not os.path.isdir(TOKENS):
        return {}
    out = {}
    for name in sorted(os.listdir(TOKENS)):
        tok = open(os.path.join(TOKENS, name)).read().strip()
        if tok:
            out[name] = tok
    return out


def api(path, token):
    """GET every page of a GitHub API list."""
    items, url = [], f"{API}{path}{'&' if '?' in path else '?'}per_page=100"
    while url:
        req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                                   "Authorization": f"Bearer {token}",
                                                   "User-Agent": "monolith-repos"})
        with urllib.request.urlopen(req, timeout=60) as r:
            items += json.load(r)
            nxt = None
            for part in (r.headers.get("Link") or "").split(","):
                if 'rel="next"' in part:
                    nxt = part[part.find("<") + 1:part.find(">")]
            url = nxt
    return items


def git(args, token=None, cwd=None, timeout=3600):
    """Run git with the token supplied through a one-shot credential helper (never written to disk)."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    pre = []
    if token:
        env["GB_TOKEN"] = token
        pre = ["-c", "credential.helper=",
               "-c", 'credential.helper=!f() { echo username=x-access-token; echo "password=$GB_TOKEN"; }; f']
    p = subprocess.run(["git"] + pre + args, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout + p.stderr).strip()


def du(path):
    total = 0
    for dp, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(dp, f))
            except OSError:
                pass
    return total


def mirror(url, dest, token):
    """Create or refresh a full mirror. No --prune: branches deleted on GitHub stay in the backup."""
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if os.path.isdir(os.path.join(dest, "refs")):
        rc, out = git(["remote", "set-url", "origin", url], cwd=dest)
        rc, out = git(["fetch", "--quiet", "origin", "+refs/*:refs/*"], token=token, cwd=dest)
        return rc, out, "updated"
    tmp = dest + ".partial"
    shutil.rmtree(tmp, ignore_errors=True)
    rc, out = git(["clone", "--quiet", "--mirror", url, tmp], token=token)
    if rc == 0:
        os.replace(tmp, dest)
        return 0, out, "new"
    shutil.rmtree(tmp, ignore_errors=True)
    return rc, out, "failed"


def restore_test(dest):
    """Prove the backup restores: clone it to a temp folder and check out the default branch."""
    with tempfile.TemporaryDirectory() as t:
        rc, out = git(["clone", "--quiet", dest, os.path.join(t, "r")], timeout=1800)
        if rc:
            return False, out[-300:]
        rc, head = git(["rev-parse", "--short", "HEAD"], cwd=os.path.join(t, "r"))
        if rc:  # empty repo (no commits) is fine
            rc2, refs = git(["show-ref"], cwd=dest)
            return (not refs.strip()), "empty repo" if not refs.strip() else head
        return True, head.strip()


def snapshot(dest, label, week_dir):
    """Weekly bundle of every ref. Kept KEEP_WEEKS weeks, so a force-push or deletion can't erase history."""
    rc, refs = git(["show-ref"], cwd=dest)
    if not refs.strip():
        return "empty"
    os.makedirs(week_dir, exist_ok=True)
    out = os.path.join(week_dir, label.replace("/", "__") + ".bundle")
    if os.path.exists(out):
        return "exists"
    rc, msg = git(["bundle", "create", "--quiet", out, "--all"], cwd=dest)
    return "ok" if rc == 0 else f"failed: {msg[-200:]}"


def switches():
    try:
        return json.load(open(SWITCHES))
    except (OSError, ValueError):
        return {SELF_REPO: True}


def set_switch(name, on):
    s = switches()
    s[name] = bool(on)
    os.makedirs(os.path.dirname(SWITCHES), exist_ok=True)
    tmp = SWITCHES + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f, indent=1, sort_keys=True)
    os.replace(tmp, SWITCHES)
    log(f"WRITE switch {name} -> {'ON' if on else 'off'}")


def read_copy(full_name, mirror_dir, clone_url, default_branch):
    """MONOLITH's readable working copy. Never overwrites uncommitted work or a feature branch."""
    if full_name == SELF_REPO:
        return SELF_DIR, "self (~/monolith/repo)"
    owner, name = full_name.split("/", 1)
    dest = os.path.join(CODE, owner, name)
    br = default_branch or "main"
    if not os.path.isdir(os.path.join(dest, ".git")):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        rc, out = git(["clone", "--quiet", "-o", "backup", mirror_dir, dest])
        if rc:
            return dest, f"clone failed: {out[-120:]}"
        git(["remote", "add", "origin", clone_url], cwd=dest)
        return dest, "new"
    git(["fetch", "--quiet", "backup"], cwd=dest)
    rc, cur = git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=dest)
    rc2, st = git(["status", "--porcelain"], cwd=dest)
    if cur.strip() != br or st.strip():
        return dest, f"left alone (on {cur.strip()}, {'has changes' if st.strip() else 'clean'})"
    rc, out = git(["merge", "--quiet", "--ff-only", f"backup/{br}"], cwd=dest)
    return dest, "refreshed" if rc == 0 else f"not fast-forward, left alone: {out[-100:]}"


def prune_snapshots():
    if not os.path.isdir(SNAP_DIR):
        return
    weeks = sorted(d for d in os.listdir(SNAP_DIR) if d[:4].isdigit())
    for old in weeks[:-KEEP_WEEKS]:
        shutil.rmtree(os.path.join(SNAP_DIR, old), ignore_errors=True)
        log(f"removed old snapshot week {old}")


def run():
    os.makedirs(ROOT, exist_ok=True)
    accts = accounts()
    if not accts:
        log("no account tokens found; run the installer")
        return 2
    t0 = time.time()
    week_dir = os.path.join(SNAP_DIR, datetime.date.today().strftime("%G-W%V"))
    seen, results = {}, []

    # 1. find every repo each account can reach (owned, collaborator, org member) and every gist it owns
    for acct, tok in accts.items():
        try:
            repos = api("/user/repos?affiliation=owner,collaborator,organization_member&sort=full_name", tok)
        except Exception as e:
            log(f"{acct}: could not list repos: {e}")
            results.append({"name": f"{acct} (account)", "ok": False, "error": f"list failed: {e}"})
            continue
        for r in repos:
            seen.setdefault(r["full_name"], {"repo": r, "token": tok, "via": acct})
        try:
            for g in api("/gists", tok):
                seen.setdefault(f"gist:{acct}/{g['id']}", {"gist": g, "token": tok, "via": acct})
        except Exception as e:
            log(f"{acct}: could not list gists: {e}")
        log(f"{acct}: {len(repos)} repos visible")

    # 2. mirror each one, test a restore, snapshot weekly
    for key in sorted(seen):
        item, tok = seen[key], seen[key]["token"]
        if "gist" in item:
            g = item["gist"]
            name, url = key, g["git_pull_url"]
            dest = os.path.join(ROOT, "gists", item["via"], f"{g['id']}.git")
        else:
            r = item["repo"]
            name, url = r["full_name"], r["clone_url"]
            dest = os.path.join(ROOT, r["owner"]["login"], f"{r['name']}.git")
        rec = {"name": name, "via": item["via"], "path": dest,
               "default_branch": item.get("repo", {}).get("default_branch")}
        rc, out, how = mirror(url, dest, tok)
        rec["action"] = how
        if rc:
            rec.update(ok=False, error=out[-300:])
            log(f"FAIL {name}: {out[-200:]}")
            results.append(rec)
            continue
        ok, head = restore_test(dest)
        rec.update(ok=ok, restore_test="pass" if ok else "FAIL", head=head)
        rec["snapshot"] = snapshot(dest, name.replace("gist:", "gist__"), week_dir)
        if "repo" in item and item["repo"].get("has_wiki"):
            wrc, _, _ = mirror(url[:-4] + ".wiki.git", dest[:-4] + ".wiki.git", tok)
            rec["wiki"] = "ok" if wrc == 0 else "none"
        if "repo" in item and ok:
            rp, how2 = read_copy(name, dest, url, item["repo"].get("default_branch"))
            rec.update(read_copy=rp, read_copy_state=how2, write=bool(switches().get(name, False)))
        rec["size_mb"] = round(du(dest) / 1e6, 1)
        rec["last_commit"] = git(["log", "-1", "--all", "--format=%cI"], cwd=dest)[1][:25]
        log(f"{'OK  ' if ok else 'FAIL'} {name} ({how}, {rec['size_mb']} MB, restore {rec['restore_test']})")
        results.append(rec)

    prune_snapshots()
    report = {
        "finished": datetime.datetime.now().isoformat(timespec="seconds"),
        "seconds": round(time.time() - t0),
        "accounts": list(accts),
        "total": len(results),
        "ok": sum(1 for r in results if r.get("ok")),
        "failed": [r["name"] for r in results if not r.get("ok")],
        "total_mb": round(du(ROOT) / 1e6, 1),
        "items": results,
    }
    tmp = STATUS + ".tmp"
    with open(tmp, "w") as f:
        json.dump(report, f, indent=1)
    os.replace(tmp, STATUS)
    log(f"DONE: {report['ok']}/{report['total']} backed up, {report['total_mb']} MB total, "
        f"{len(report['failed'])} failed {report['failed'] or ''}")
    return 0 if not report["failed"] else 1


def status():
    if not os.path.exists(STATUS):
        print("no backup has run yet")
        return 1
    s = json.load(open(STATUS))
    print(f"last run {s['finished']} ({s['seconds']}s): {s['ok']}/{s['total']} OK, {s['total_mb']} MB")
    for r in s["items"]:
        w = "WRITE" if switches().get(r["name"]) else "read "
        print(f"  {'OK  ' if r.get('ok') else 'FAIL'} {w} {r['name']:<45} {r.get('size_mb', '?'):>8} MB  "
              f"last commit {r.get('last_commit', '-')}  {r.get('error', '')[:80]}")
    return 0


def restore(name, dest=None):
    owner, repo = name.split("/", 1)
    src = os.path.join(ROOT, owner, repo if repo.endswith(".git") else repo + ".git")
    if not os.path.isdir(src):
        print(f"no backup at {src}")
        return 1
    dest = dest or os.path.join(os.getcwd(), repo.removesuffix(".git"))
    rc, out = git(["clone", src, dest])
    print(out or f"restored {name} to {dest}")
    return rc


if __name__ == "__main__":
    a = sys.argv[1:] or ["status"]
    if a[0] == "run":
        sys.exit(run())
    if a[0] == "status":
        sys.exit(status())
    if a[0] == "write" and len(a) == 3 and a[2] in ("on", "off"):
        set_switch(a[1], a[2] == "on")
        sys.exit(0)
    if a[0] == "restore" and len(a) >= 2:
        sys.exit(restore(a[1], a[2] if len(a) > 2 else None))
    print(__doc__)
