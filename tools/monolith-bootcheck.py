#!/usr/bin/env python3
"""MONOLITH boot check. Runs 2 and 10 minutes after login. Writes a verbose report ONLY when something is wrong.
Report: ~/monolith/logs/boot-errors.log (history) and ~/monolith/logs/boot-errors-latest.txt (newest)."""
import os, re, subprocess, time, collections, urllib.request
H = os.path.expanduser("~"); LOG = os.environ.get("MONO_DATA", H + "/monolith") + "/logs"; os.makedirs(LOG, exist_ok=True)

def sh(cmd, t=25):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=t).stdout.strip()
    except Exception as e:
        return "(could not run %s: %s)" % (cmd[0], type(e).__name__)

def up(url):
    try:
        urllib.request.urlopen(url, timeout=6).read(200); return True
    except Exception as e:
        return getattr(e, "code", 0) in (401, 403, 404)

def check(label):
    errs, detail = [], []
    upt = float(open("/proc/uptime").read().split()[0]); hz = os.sysconf("SC_CLK_TCK")
    stuck = []
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                st = open("/proc/" + p + "/stat").read(); name = st[st.index("(") + 1:st.rindex(")")]; f = st[st.rindex(")") + 2:].split()
                if f[0] == "D": stuck.append(((upt - int(f[19]) / hz), name, p))
            except Exception: pass
    if len(stuck) > 15:
        stuck.sort(reverse=True)
        errs.append("%d processes are stuck (kernel hang)" % len(stuck))
        detail.append("STUCK PROCESSES by name: %s" % collections.Counter(n for _, n, _ in stuck).most_common(8))
        detail.append("OLDEST STUCK: " + "; ".join("%s pid %s since %.0f s after boot" % (n, p, upt - a) for a, n, p in stuck[:6]))
    kern = sh(["journalctl", "-k", "-b", "--no-pager", "-o", "short-monotonic"])
    bad = [l for l in kern.splitlines() if re.search(r"rcu.*stall|blocked for more than|hung task|BUG:|Oops|Hardware Error|Machine check|mce:|soft lockup|hard LOCKUP|NVRM: Xid|I/O error|EXT4-fs error|Out of memory", l)]
    if bad:
        errs.append("%d kernel error lines (first: %s)" % (len(bad), bad[0][-110:]))
        detail.append("KERNEL ERRORS (first 25):\n" + "\n".join(bad[:25]))
    for scope in ([], ["--user"]):
        f = sh(["systemctl"] + scope + ["--failed", "--no-legend", "--plain"])
        rows = [l.split()[0] for l in f.splitlines() if l.strip() and not l.startswith("(")]
        if rows:
            errs.append("failed %s services: %s" % ("user" if scope else "system", ", ".join(rows)))
            for u in rows[:6]:
                detail.append("LOG for %s:\n%s" % (u, sh(["journalctl"] + scope + ["-b", "-u", u, "--no-pager", "-n", "40"])))
    for name, url in (("Ollama", "http://127.0.0.1:11434/api/version"), ("Dashboard", "http://127.0.0.1:8820/"), ("Open WebUI", "http://127.0.0.1:8080/"), ("Self-dev service", "http://127.0.0.1:8831/health")):
        if not up(url): errs.append(name + " is not answering")
    loops = [b for b in os.listdir("/sys/block") if b.startswith("loop") and "syscheck" in (open("/sys/block/%s/loop/backing_file" % b).read() if os.path.exists("/sys/block/%s/loop/backing_file" % b) else "")]
    if len(loops) > 2: errs.append("%d leftover snapd test volumes (unmount is hanging)" % len(loops))
    if not errs: return False
    rep = ["=" * 78, "MONOLITH BOOT CHECK  %s  (%s, up %.0f min, load %s)" % (time.strftime("%Y-%m-%d %H:%M:%S"), label, upt / 60, open("/proc/loadavg").read().split()[0]),
           "PROBLEMS:"] + ["  - " + e for e in errs] + ["", "DETAIL:"] + detail
    rep += ["", "ALL ERROR-LEVEL LOG LINES THIS BOOT (last 60):", sh(["journalctl", "-b", "-p", "3", "--no-pager", "-n", "60"])]
    text = "\n".join(rep) + "\n"
    open(LOG + "/boot-errors.log", "a").write(text); open(LOG + "/boot-errors-latest.txt", "w").write(text)
    return True

if __name__ == "__main__":
    import sys
    if "--now" in sys.argv: print("problems found" if check("manual") else "all clear"); sys.exit(0)
    time.sleep(120); check("2 min after login"); time.sleep(480); check("10 min after login")
