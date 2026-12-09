#!/usr/bin/env python3
"""
MONOLITH DOCTOR 0.1.0 - lets MONOLITH look at his own computer.

A small read-only root helper on 127.0.0.1:8875 plus an Open WebUI tool ("MONOLITH System Doctor")
that MONOLITH FAST and MONOLITH HIGH can call from AI Chat.

What MONOLITH can see (all read-only):
  services   systemd failures (system + your user units), key MONOLITH services, Docker containers
  logs       journal errors, kernel log, previous boot, MONOLITH log, voice log, Ollama, Open WebUI, any unit
  hardware   CPU load/temps/throttling, RAM/swap/pressure/OOM kills, disks/inodes/SMART, NVIDIA GPU
  network    interfaces, route, DNS, internet, listening ports
  models     Ollama (models, what's loaded, CPU vs GPU), Open WebUI, MONOLITH, voice, Kiwix
  crash      "why does <app> crash": app logs, coredumps, segfaults, OOM, GPU driver/Vulkan/OpenGL
  diagnose   all of the above, explained in plain words with suggested fixes

Changing anything is suggest-only. A fix runs only from a short allowlist (restart a service or
container, trim the journal, clean apt cache, drop dangling Docker images) and only after you
clicks Confirm in the AI Chat pop-up (or types "yes" in the terminal for --fix).

Install:    cd ~/Downloads && sudo python3 monolith-doctor.py --install
Terminal:   python3 ~/monolith/apps/monolith-doctor.py --diagnose
            python3 ~/monolith/apps/monolith-doctor.py --crash "beyond all reason"
            sudo python3 ~/monolith/apps/monolith-doctor.py --fix <fix id>
Remove:     sudo python3 ~/monolith/apps/monolith-doctor.py --uninstall
Stdlib only, Python 3.10+.
"""
import json, os, pwd, re, secrets, shutil, socket, subprocess, sys, threading, time, urllib.request, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "0.1.0"
PORT = int(os.environ.get("MONO_DOCTOR_PORT", "8875"))
UNIT_NAME = "monolith-doctor"
TOKEN_FILE = "/etc/monolith-doctor.token"
TOOL_ID = "monolith_system_doctor"


def _owner():
    for n in (os.environ.get("MONO_USER"), os.environ.get("SUDO_USER")):
        if n and n != "root":
            try:
                return pwd.getpwnam(n)
            except KeyError:
                pass
    try:
        for d in sorted(os.listdir("/home")):
            if os.path.isdir(f"/home/{d}/monolith"):
                return pwd.getpwnam(d)
    except Exception:
        pass
    return pwd.getpwuid(os.getuid())


OWNER = _owner()
USER, HOME, UID = OWNER.pw_name, OWNER.pw_dir, OWNER.pw_uid
DATA = os.environ.get("MONO_DATA", f"{HOME}/monolith")
APP_PATH = f"{DATA}/apps/monolith-doctor.py"
LOG_DIR = f"{DATA}/logs"
FIX_LOG = f"{LOG_DIR}/doctor-fixes.log"

# Services MONOLITH depends on. port=None means "no port to probe".
KEY_SERVICES = [
    # name, how to check, unit, port, http path, why it matters
    ("MONOLITH dashboard", "system", "monolith-dashboard.service", 8820, "/", "the dashboard, AI Chat commands and the library search"),
    ("Ollama (runs the models)", "system", "ollama.service", 11434, "/api/version", "MONOLITH FAST and MONOLITH HIGH cannot think without it"),
    ("Open WebUI (AI Chat)", "docker", "open-webui", 8080, "/health", "the AI Chat page"),
    ("Docker", "system", "docker.service", None, None, "Open WebUI and the brain run in Docker"),
    ("Hey MONOLITH voice", "user", "hey-monolith.service", 8870, "/", "the voice assistant"),
    ("Kiwix library", "any", "", 8890, "/", "offline Wikipedia and the library"),
    ("MONOLITH brain (Supabase)", "any", "", 8000, None, "long-term memory"),
]
LOG_SOURCES = {
    "errors": "system journal, errors only (this boot)",
    "kernel": "kernel log (this boot)",
    "previous-boot": "errors from the boot before this one (useful after a freeze or crash)",
    "monolith": "MONOLITH dashboard log",
    "voice": "Hey MONOLITH voice log",
    "ollama": "Ollama model server",
    "openwebui": "Open WebUI container",
    "doctor": "this doctor",
    "unit:NAME": "any systemd unit, e.g. unit:docker",
    "file:PATH": "any text log file under /var/log or the home folder",
}


# ------------------------------------------------------------------ helpers
def sh(cmd, timeout=12, user=False, env=None):
    """Run a command (never through a shell). user=True runs it as you, with your desktop session env."""
    if user and os.geteuid() == 0 and UID != 0:
        rt = f"/run/user/{UID}"
        e = {"HOME": HOME, "USER": USER, "XDG_RUNTIME_DIR": rt, "DBUS_SESSION_BUS_ADDRESS": f"unix:path={rt}/bus",
             "DISPLAY": os.environ.get("DISPLAY", ":0"), "PATH": "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"}
        if os.path.exists(f"{rt}/wayland-0"):
            e["WAYLAND_DISPLAY"] = "wayland-0"
        for xa in (f"{rt}/gdm/Xauthority", f"{HOME}/.Xauthority"):
            if os.path.exists(xa):
                e["XAUTHORITY"] = xa
                break
        e.update(env or {})
        cmd = ["runuser", "-u", USER, "--", "env"] + [f"{k}={v}" for k, v in e.items()] + list(cmd)
    elif env:
        env = {**os.environ, **env}
    if not shutil.which(cmd[0]):
        return 127, ""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env if not user else None, errors="replace")
        return p.returncode, (p.stdout or "") + (("\n" + p.stderr) if p.returncode and p.stderr else "")
    except subprocess.TimeoutExpired:
        return 124, ""
    except Exception as e:
        return 1, f"{type(e).__name__}: {e}"


def out(cmd, timeout=12, **kw):
    return sh(cmd, timeout, **kw)[1]


def read(path, default=""):
    try:
        with open(path, errors="replace") as f:
            return f.read()
    except Exception:
        return default


def tail_file(path, lines=80, maxbytes=400_000):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - maxbytes))
            data = f.read().decode("utf-8", "replace")
        return "\n".join(data.splitlines()[-lines:])
    except Exception as e:
        return f"(cannot read {path}: {e})"


def gb(n):
    return f"{n / 1024 ** 3:.1f} GB"


def http_probe(port, path="/", timeout=3):
    t = time.time()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path or '/'}", timeout=timeout) as r:
            body = r.read(200_000)
            return {"up": True, "code": r.status, "ms": int((time.time() - t) * 1000), "body": body}
    except urllib.error.HTTPError as e:
        return {"up": True, "code": e.code, "ms": int((time.time() - t) * 1000), "body": b""}
    except Exception as e:
        return {"up": False, "why": type(e).__name__ + (f": {e.reason}" if hasattr(e, "reason") else ""), "ms": int((time.time() - t) * 1000)}


def port_open(port, timeout=1.5):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except Exception:
        return False


def journal(args, lines=80, timeout=15):
    return out(["journalctl", "--no-pager", "-q", "-o", "short-iso", "-n", str(lines)] + args, timeout)


def unit_state(unit, user=False):
    base = ["systemctl"] + (["--user", "-M", f"{USER}@"] if user else [])
    rc, txt = sh(base + ["show", unit, "-p", "LoadState,ActiveState,SubState,Result,NRestarts,ExecMainStatus,UnitFileState"])
    d = dict(l.split("=", 1) for l in txt.splitlines() if "=" in l)
    return d


def find_webui():
    o = out(["docker", "ps", "-a", "--format", "{{.Names}}\t{{.Image}}\t{{.Status}}"])
    for l in o.splitlines():
        p = l.split("\t")
        if len(p) >= 2 and "open-webui" in (p[0] + p[1]):
            return p[0]
    return None


# ------------------------------------------------------------------ collectors
UNIT_RX = re.compile(r"^[\w@.:\\-]+\.(service|socket|mount|timer|target|path|scope|slice|swap|automount)$")


def c_services():
    r = {"failed_system": [], "failed_user": [], "key": [], "containers": [], "systemd": "", "user_manager": True}
    r["systemd"] = out(["systemctl", "is-system-running"]).strip()
    for l in out(["systemctl", "list-units", "--failed", "--no-legend", "--plain", "--no-pager"]).splitlines():
        w = l.replace("●", " ").split()
        if w and UNIT_RX.match(w[0]):
            r["failed_system"].append(w[0])
    rc, txt = sh(["systemctl", "--user", "-M", f"{USER}@", "list-units", "--failed", "--no-legend", "--plain", "--no-pager"])
    if rc not in (0, 1):
        r["user_manager"] = False
    r["failed_user"] = [w[0] for w in (l.replace("●", " ").split() for l in txt.splitlines()) if w and UNIT_RX.match(w[0])]
    for c in out(["docker", "ps", "-a", "--format", "{{json .}}"], 20).splitlines():
        try:
            j = json.loads(c)
            r["containers"].append({"name": j.get("Names"), "image": j.get("Image"), "state": j.get("State"), "status": j.get("Status")})
        except Exception:
            pass
    for name, kind, unit, port, path, why in KEY_SERVICES:
        k = {"name": name, "unit": unit, "why": why, "kind": kind, "installed": True}
        if kind in ("system", "user"):
            s = unit_state(unit, user=(kind == "user"))
            k["installed"] = s.get("LoadState") not in (None, "", "not-found")
            k["state"] = f"{s.get('ActiveState', '?')} ({s.get('SubState', '?')})"
            k["active"] = s.get("ActiveState") == "active"
            k["restarts"] = int(s.get("NRestarts", "0") or 0)
            k["result"] = s.get("Result", "")
        elif kind == "docker":
            c = next((c for c in r["containers"] if unit in (c["name"] or "") + (c["image"] or "")), None)
            k["installed"] = c is not None
            k["unit"] = c["name"] if c else unit
            k["state"] = c["status"] if c else "no container"
            k["active"] = bool(c and c["state"] == "running" and "unhealthy" not in (c["status"] or ""))
        if port:
            k["port"] = port
            if path:
                p = http_probe(port, path)
                k["answers"] = p["up"] and p.get("code", 500) < 500
                k["ms"] = p["ms"]
                k["http"] = p.get("code") or p.get("why")
            else:
                k["answers"] = port_open(port)
            if kind == "any":
                k["installed"] = k["answers"] or bool(re.search(rf":{port}\b", out(["ss", "-ltnH"])))
                k["active"] = k["answers"]
                k["state"] = "answering" if k["answers"] else "not answering"
            if kind == "system" and not k["installed"] and k["answers"]:
                k["installed"], k["active"], k["state"] = True, True, "running (not as a systemd unit)"
        r["key"].append(k)
    return r


def _temps():
    t = []
    base = "/sys/class/hwmon"
    try:
        for h in sorted(os.listdir(base)):
            chip = read(f"{base}/{h}/name").strip()
            for f in sorted(os.listdir(f"{base}/{h}")):
                m = re.match(r"temp(\d+)_input$", f)
                if not m:
                    continue
                v = read(f"{base}/{h}/{f}").strip()
                if not v.lstrip("-").isdigit():
                    continue
                label = read(f"{base}/{h}/temp{m.group(1)}_label").strip() or f"temp{m.group(1)}"
                crit = read(f"{base}/{h}/temp{m.group(1)}_crit").strip()
                t.append({"chip": chip, "label": label, "c": int(v) / 1000, "crit": int(crit) / 1000 if crit.isdigit() else None})
    except Exception:
        pass
    return t


def _psi(kind):
    txt = read(f"/proc/pressure/{kind}")
    m = re.search(r"some avg10=([\d.]+) avg60=([\d.]+) avg300=([\d.]+)", txt)
    return {"avg10": float(m.group(1)), "avg60": float(m.group(2)), "avg300": float(m.group(3))} if m else None


def _gpu():
    g = {"nvidia_smi": bool(shutil.which("nvidia-smi")), "cards": [], "driver": "", "error": ""}
    lspci = out(["lspci"])
    g["pci"] = [l.split(": ", 1)[-1] for l in lspci.splitlines() if re.search(r"VGA|3D controller|Display controller", l)]
    g["nvidia_module"] = read("/proc/driver/nvidia/version").splitlines()[:1]
    if g["nvidia_smi"]:
        rc, o = sh(["nvidia-smi", "--query-gpu=name,driver_version,temperature.gpu,utilization.gpu,memory.used,memory.total,power.draw,fan.speed,pstate,clocks_throttle_reasons.active",
                    "--format=csv,noheader,nounits"], 15)
        if rc:
            g["error"] = o.strip()[-300:]
        for l in o.splitlines():
            p = [x.strip() for x in l.split(",")]
            if len(p) >= 6 and rc == 0:
                num = lambda x: float(x) if re.match(r"^[\d.]+$", x) else None
                g["cards"].append({"name": p[0], "driver": p[1], "temp": num(p[2]), "util": num(p[3]), "mem_used": num(p[4]), "mem_total": num(p[5]),
                                   "power": p[6] if len(p) > 6 else "", "fan": p[7] if len(p) > 7 else "", "pstate": p[8] if len(p) > 8 else "",
                                   "throttle": p[9] if len(p) > 9 else ""})
                g["driver"] = p[1]
        g["procs"] = out(["nvidia-smi", "--query-compute-apps=pid,process_name,used_memory", "--format=csv,noheader"], 10).strip()
    return g


def _disks():
    d, seen = [], set()
    skip = ("tmpfs", "devtmpfs", "squashfs", "overlay", "proc", "sysfs", "cgroup", "cgroup2", "devpts", "mqueue", "debugfs", "tracefs",
            "securityfs", "pstore", "bpf", "autofs", "fusectl", "configfs", "hugetlbfs", "efivarfs", "nsfs", "ramfs", "fuse.portal", "binfmt_misc", "fuse.gvfsd-fuse")
    for l in read("/proc/mounts").splitlines():
        p = l.split()
        if len(p) < 3 or p[2] in skip or p[0] in seen or p[1].startswith(("/snap", "/var/snap", "/var/lib/docker", "/run", "/boot/efi")):
            continue
        seen.add(p[0])
        try:
            s = os.statvfs(p[1])
        except Exception:
            continue
        tot = s.f_blocks * s.f_frsize
        if tot < 2 << 30:
            continue
        free = s.f_bavail * s.f_frsize
        ipct = 100 * (1 - s.f_favail / s.f_files) if s.f_files else 0
        d.append({"mount": p[1], "dev": p[0], "fs": p[2], "total": tot, "free": free, "pct": round(100 * (tot - free) / tot, 1), "inode_pct": round(ipct, 1),
                  "readonly": "ro" in p[3].split(",")})
    return d


def _smart():
    if not shutil.which("smartctl"):
        return None
    res = []
    for l in out(["smartctl", "--scan"]).splitlines():
        dev = l.split()[0] if l.strip() else ""
        if not dev:
            continue
        o = out(["smartctl", "-H", "-A", dev], 20)
        h = re.search(r"(overall-health self-assessment test result|SMART Health Status):\s*(\S+)", o)
        bad = {}
        for attr in ("Reallocated_Sector_Ct", "Current_Pending_Sector", "Offline_Uncorrectable", "Media and Data Integrity Errors", "Percentage Used", "Critical Warning"):
            m = re.search(rf"{re.escape(attr)}.*?(\d+)\s*%?\s*$", o, re.M)
            if m:
                bad[attr] = int(m.group(1))
        res.append({"dev": dev, "health": h.group(2) if h else "unknown", "attrs": bad})
    return res


def c_hardware():
    mi = {l.split(":")[0]: int(l.split()[1]) * 1024 for l in read("/proc/meminfo").splitlines() if len(l.split()) >= 2 and l.split()[1].isdigit()}
    cpu = re.search(r"model name\s*:\s*(.+)", read("/proc/cpuinfo"))
    la = read("/proc/loadavg").split()
    freqs = []
    try:
        for c in os.listdir("/sys/devices/system/cpu"):
            v = read(f"/sys/devices/system/cpu/{c}/cpufreq/scaling_cur_freq").strip()
            if v.isdigit():
                freqs.append(int(v) / 1000)
    except Exception:
        pass
    maxf = read("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq").strip()
    up = float(read("/proc/uptime", "0").split()[0] or 0)
    top = out(["ps", "-eo", "pid,user,pcpu,pmem,rss,comm", "--sort=-pcpu", "--no-headers"]).splitlines()[:6]
    topm = out(["ps", "-eo", "pid,user,pcpu,pmem,rss,comm", "--sort=-rss", "--no-headers"]).splitlines()[:6]
    ooms = [l for l in journal(["-k", "--since", "-7d", "-g", "Out of memory|oom-kill|Killed process"], 40).splitlines() if l.strip() and "No entries" not in l]
    therm = [l for l in journal(["-k", "-b", "-g", "throttl|temperature above threshold|critical temperature|thermal"], 20).splitlines() if l.strip() and "No entries" not in l]
    return {
        "cpu": {"model": cpu.group(1).strip() if cpu else "?", "cores": os.cpu_count(), "load": [float(x) for x in la[:3]] if la else [],
                "mhz_now": round(sum(freqs) / len(freqs)) if freqs else None, "mhz_max": int(maxf) // 1000 if maxf.isdigit() else None,
                "pressure": _psi("cpu"), "top": top},
        "temps": _temps(), "thermal_log": therm[-8:],
        "ram": {"total": mi.get("MemTotal", 0), "available": mi.get("MemAvailable", 0), "swap_total": mi.get("SwapTotal", 0),
                "swap_free": mi.get("SwapFree", 0), "pressure": _psi("memory"), "top": topm, "oom_kills_7d": ooms[-12:]},
        "io_pressure": _psi("io"),
        "disks": _disks(), "smart": _smart(), "gpu": _gpu(),
        "uptime_h": round(up / 3600, 1), "reboot_required": os.path.exists("/var/run/reboot-required"),
        "kernel": os.uname().release,
    }


def c_network():
    ifs = []
    try:
        for n in sorted(os.listdir("/sys/class/net")):
            if n == "lo" or n.startswith(("veth", "br-", "docker", "virbr")):
                continue
            ifs.append({"name": n, "state": read(f"/sys/class/net/{n}/operstate").strip(), "wifi": os.path.exists(f"/sys/class/net/{n}/wireless")})
    except Exception:
        pass
    addrs = out(["ip", "-br", "addr"]).strip()
    route = out(["ip", "route", "show", "default"]).strip()
    dns_ok, dns_why = False, ""
    try:
        socket.setdefaulttimeout(3)
        socket.gethostbyname("ubuntu.com")
        dns_ok = True
    except Exception as e:
        dns_why = str(e)
    finally:
        socket.setdefaulttimeout(None)
    net_ok = False
    for host in (("1.1.1.1", 443), ("8.8.8.8", 53)):
        try:
            socket.create_connection(host, timeout=2.5).close()
            net_ok = True
            break
        except Exception:
            pass
    listen = []
    for l in out(["ss", "-ltnpH"]).splitlines():
        p = l.split()
        if len(p) >= 4:
            m = re.search(r'users:\(\("([^"]+)"', l)
            listen.append({"addr": p[3], "proc": m.group(1) if m else ""})
    return {"interfaces": ifs, "addresses": addrs, "default_route": route, "dns_ok": dns_ok, "dns_error": dns_why,
            "internet": net_ok, "listening": listen}


def c_models():
    r = {"ollama": {}, "services": []}
    v = http_probe(11434, "/api/version")
    r["ollama"]["up"] = v["up"]
    if v["up"]:
        try:
            r["ollama"]["version"] = json.loads(v["body"]).get("version")
        except Exception:
            pass
        t = http_probe(11434, "/api/tags", 8)
        try:
            r["ollama"]["models"] = [{"name": m["name"], "size": m.get("size", 0)} for m in json.loads(t["body"]).get("models", [])]
        except Exception:
            r["ollama"]["models"] = []
        p = http_probe(11434, "/api/ps", 8)
        try:
            r["ollama"]["loaded"] = [{"name": m["name"], "size": m.get("size", 0), "vram": m.get("size_vram", 0), "until": m.get("expires_at", "")}
                                     for m in json.loads(p["body"]).get("models", [])]
        except Exception:
            r["ollama"]["loaded"] = []
        r["ollama"]["ms"] = v["ms"]
    else:
        r["ollama"]["why"] = v.get("why")
    for name, kind, unit, port, path, why in KEY_SERVICES:
        if port and port != 11434:
            p = http_probe(port, path or "/") if path else {"up": port_open(port), "ms": 0}
            r["services"].append({"name": name, "port": port, "up": p["up"], "ms": p.get("ms"), "code": p.get("code") or p.get("why")})
    return r


# ------------------------------------------------------------------ logs
def c_logs(source="errors", lines=80, search=""):
    lines = max(5, min(int(lines or 80), 400))
    g = ["-g", search] if search else []
    s = (source or "errors").strip()
    if s == "errors":
        txt = journal(["-b", "-p", "err"] + g, lines)
    elif s == "kernel":
        txt = journal(["-k", "-b"] + g, lines)
    elif s in ("previous-boot", "previous_boot", "last-boot"):
        txt = journal(["-b", "-1", "-p", "warning"] + g, lines)
        txt = "Boots on record:\n" + "\n".join(out(["journalctl", "--list-boots", "--no-pager"]).splitlines()[-5:]) + "\n\n" + txt
    elif s == "monolith":
        txt = tail_file(f"{LOG_DIR}/dashboard.log", lines * 3)
        txt = _grep(txt, search, lines) + "\n\n--- journal ---\n" + journal(["-u", "monolith-dashboard"] + g, 30)
    elif s == "voice":
        txt = _grep(tail_file(f"{DATA}/state/voice/hey-monolith.log", lines * 3), search, lines) + "\n\n--- journal ---\n" + \
              journal(["_SYSTEMD_USER_UNIT=hey-monolith.service"] + g, 30)
    elif s == "ollama":
        txt = journal(["-u", "ollama"] + g, lines)
        if not txt.strip() or "No entries" in txt:
            c = next((l.split()[0] for l in out(["docker", "ps", "--format", "{{.Names}} {{.Image}}"]).splitlines() if "ollama" in l), None)
            txt = _grep(out(["docker", "logs", "--tail", str(lines * 3), c], 20), search, lines) if c else "(no Ollama logs found)"
    elif s in ("openwebui", "open-webui", "webui"):
        c = find_webui()
        txt = _grep(out(["docker", "logs", "--tail", str(lines * 3), c], 20), search, lines) if c else "(Open WebUI container not found)"
    elif s == "doctor":
        txt = journal(["-u", UNIT_NAME] + g, lines) + "\n\n--- fixes applied ---\n" + tail_file(FIX_LOG, 30)
    elif s.startswith("unit:"):
        u = s[5:].strip()
        if not re.match(r"^[\w@.:-]+$", u):
            return "unit name not allowed"
        txt = journal(["-u", u] + g, lines)
        if "No entries" in txt or not txt.strip():
            txt = journal([f"_SYSTEMD_USER_UNIT={u if '.' in u else u + '.service'}"] + g, lines)
    elif s.startswith("file:"):
        p = os.path.realpath(os.path.expanduser(s[5:].strip().replace("~", HOME, 1)))
        if not (p.startswith("/var/log/") or p.startswith(HOME + "/") or p.startswith("/tmp/")) or not os.path.isfile(p):
            return "only existing files under /var/log, /tmp or the home folder can be read"
        if any(x in p for x in ("/.ssh/", "/.gnupg/", "/.password-store/", "/keyrings/", ".token", "id_rsa", "id_ed25519")):
            return "that file holds secrets, not logs; not reading it"
        txt = _grep(tail_file(p, lines * 4), search, lines)
    else:
        return f"unknown source '{s}'. Sources: " + ", ".join(f"{k} ({v})" for k, v in LOG_SOURCES.items())
    txt = (txt or "").strip() or "(nothing logged)"
    return f"=== {s} (last {lines} lines{', matching ' + search if search else ''}) ===\n" + txt[-6000:]


def _grep(txt, pat, lines):
    if not pat:
        return "\n".join(txt.splitlines()[-lines:])
    try:
        rx = re.compile(pat, re.I)
    except re.error:
        rx = re.compile(re.escape(pat), re.I)
    return "\n".join([l for l in txt.splitlines() if rx.search(l)][-lines:])


# ------------------------------------------------------------------ app crash recon
ERR_RX = re.compile(r"(?i)\b(error|fatal|segfault|segmentation|sigsegv|sigabrt|sigbus|exception|crash|abort|assert|panic|"
                    r"out of memory|bad_alloc|vk_error|vulkan|opengl|glx|egl|shader|device lost|xid|core dumped|stack ?trace|backtrace|"
                    r"failed|cannot|could not|unable)\b")
KNOWN_APPS = {  # extra names an app's process or files go by
    "beyondallreason": ["spring", "spring-headless", "recoil", "beyond-all-reason", "Beyond-All-Reason", "bar-launcher", "byar"],
}


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _aliases(name):
    n = _norm(name)
    al = {n}
    words = re.findall(r"[a-z0-9]+", name.lower())
    if len(words) > 1:
        al |= {"-".join(words), "_".join(words), " ".join(words)}
    for k, v in KNOWN_APPS.items():
        if n == k or n in k or (len(n) >= 3 and k.startswith(n)):
            al |= {_norm(x) for x in v} | {k}
    # .desktop launchers tell us the real program name
    execs = []
    for d in (f"{HOME}/.local/share/applications", "/usr/share/applications", "/var/lib/flatpak/exports/share/applications",
              f"{HOME}/.local/share/flatpak/exports/share/applications", "/var/lib/snapd/desktop/applications"):
        try:
            for f in os.listdir(d):
                if not f.endswith(".desktop"):
                    continue
                t = read(f"{d}/{f}")
                nm = re.search(r"^Name=(.+)$", t, re.M)
                if nm and (n in _norm(nm.group(1)) or n in _norm(f)):
                    ex = re.search(r"^Exec=(.+)$", t, re.M)
                    if ex:
                        execs.append(f"{d}/{f}: {ex.group(1)}")
                        prog = os.path.basename(ex.group(1).split()[0].strip('"'))
                        if prog not in ("env", "flatpak", "sh", "bash", "steam"):
                            al.add(re.sub(r"\d+$", "", _norm(re.sub(r"[-_.]?v?\d[\d.]*(\.AppImage)?$", "", prog.rsplit(".", 1)[0] if prog.endswith(".AppImage") else prog))))
                        sid = re.search(r"steam://rungameid/(\d+)", t)
                        if sid:
                            execs.append(f"steam app id {sid.group(1)}")
        except Exception:
            pass
    for k, v in KNOWN_APPS.items():   # again, now that launchers may have told us the real name
        if k in {_norm(a) for a in al}:
            al |= {_norm(x) for x in v} | {k}
    al = {a for a in al if len(_norm(a)) >= 3}
    if any(len(_norm(a)) >= 5 for a in al):
        al = {a for a in al if len(_norm(a)) >= 4}   # short names like "bar" match too much (toolbar, ...)
    return sorted(al), execs


def _steam(aliases):
    hits = []
    for lib in (f"{HOME}/.steam/steam/steamapps", f"{HOME}/.local/share/Steam/steamapps", f"{HOME}/.var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps"):
        try:
            for f in os.listdir(lib):
                if f.startswith("appmanifest_"):
                    t = read(f"{lib}/{f}")
                    nm = re.search(r'"name"\s+"([^"]+)"', t)
                    if nm and any(_norm(a) in _norm(nm.group(1)) for a in aliases):
                        aid = re.search(r'"appid"\s+"(\d+)"', t).group(1)
                        hits.append({"appid": aid, "name": nm.group(1), "lib": lib, "compat": f"{lib}/compatdata/{aid}"})
        except Exception:
            pass
    return hits


def _find_logs(aliases, extra_dirs=()):
    roots = [f"{HOME}/.local/state", f"{HOME}/.local/share", f"{HOME}/.config", f"{HOME}/.cache", f"{HOME}/Documents", f"{HOME}/Games",
             f"{HOME}/Applications", f"{HOME}/.var/app", f"{HOME}/snap", f"{HOME}/.wine", HOME, "/tmp"] + list(extra_dirs)
    keys = [_norm(a) for a in aliases]
    logname = re.compile(r"(?i)(log|crash|infolog|dmp|stderr|stdout|error|report|\.txt$|backtrace)")
    found, seen, budget = [], set(), [60000]

    def walk(d, depth, matched):
        if depth > 6 or budget[0] <= 0:
            return
        try:
            ents = list(os.scandir(d))
        except Exception:
            return
        for e in ents:
            budget[0] -= 1
            try:
                if e.is_symlink():
                    continue
                m = matched or any(k in _norm(e.name) for k in keys)
                if e.is_dir():
                    if e.name in ("node_modules", ".git", "__pycache__", "monolith", "pool", "maps", "pkgs", "games") and not m:
                        continue
                    if d == HOME and not m and e.name not in ("Documents", "Games", "Applications"):
                        continue   # from $HOME itself only look at matching folders
                    walk(e.path, depth + 1, m)
                elif m and logname.search(e.name) and e.path not in seen:
                    st = e.stat()
                    if st.st_size < 50_000_000:
                        seen.add(e.path)
                        found.append({"path": e.path, "mtime": st.st_mtime, "size": st.st_size})
            except Exception:
                pass

    for r in roots:
        if os.path.isdir(r):
            walk(r, 0 if r != HOME else 5, False)
    return sorted(found, key=lambda x: -x["mtime"])


def c_crash(app, days=14):
    app = (app or "").strip()
    if not app:
        return {"error": "say which app"}
    aliases, launchers = _aliases(app)
    rx = "|".join(re.escape(a) for a in sorted({a for a in aliases} | {app}, key=len, reverse=True) if len(a) >= 3)
    r = {"app": app, "aliases": aliases, "launchers": launchers, "since_days": days}
    steam = _steam(aliases)
    r["steam"] = steam
    extra = [s["compat"] for s in steam]
    logs = _find_logs(aliases, extra)
    for s in steam:
        pl = f"{HOME}/steam-{s['appid']}.log"
        if os.path.exists(pl):
            logs.insert(0, {"path": pl, "mtime": os.path.getmtime(pl), "size": os.path.getsize(pl)})
    r["log_files"] = [{"path": l["path"].replace(HOME, "~"), "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(l["mtime"])), "kb": l["size"] // 1024}
                      for l in logs[:12]]
    r["log_excerpts"] = []
    for l in logs[:4]:
        t = tail_file(l["path"], 2500, 2_000_000)
        ls = t.splitlines()
        errs = [x for x in ls if ERR_RX.search(x)]
        r["log_excerpts"].append({"path": l["path"].replace(HOME, "~"), "error_lines": errs[-25:], "last_lines": ls[-25:]})
    # coredumps
    cd = []
    o = out(["coredumpctl", "list", "--no-pager", "--no-legend", "--since", f"-{days}d"], 20)
    for line in o.splitlines():
        if re.search(rx, line, re.I):
            cd.append(line.strip())
    r["coredumps"] = cd[-10:]
    if cd:
        pid = re.search(r"\s(\d+)\s+\d+\s+\d+\s+(SIG\w+|\d+)", cd[-1])
        info = out(["coredumpctl", "info", "--no-pager", pid.group(1)] if pid else ["coredumpctl", "info", "--no-pager", "-1"], 30)
        keep = []
        for l in info.splitlines():
            if re.search(r"^\s*(PID|Signal|Timestamp|Command Line|Executable|Message|Storage)|#\d+\s", l) and len(keep) < 40:
                keep.append(l.rstrip())
        r["last_coredump"] = keep
    r["journal"] = [l for l in journal(["--since", f"-{days}d", "-g", f"(?i)({rx})"], 60, 30).splitlines() if l.strip() and "No entries" not in l][-40:]
    r["kernel"] = [l for l in journal(["-k", "--since", f"-{days}d", "-g", "(?i)(segfault|general protection|traps:|NVRM|Xid|oom-kill|Out of memory|amdgpu.*(fault|timeout|reset)|i915.*(hang|reset)|GPU fault|ring .* timeout)"], 60, 30).splitlines()
                   if l.strip() and "No entries" not in l][-30:]
    r["kernel_this_app"] = [l for l in r["kernel"] if re.search(rx, l, re.I)]
    r["running_now"] = [l for l in out(["ps", "-eo", "pid,etime,pcpu,rss,args", "--no-headers"]).splitlines() if re.search(rx, l, re.I) and "monolith-doctor" not in l][:6]
    r["graphics"] = c_graphics()
    hw = c_hardware()
    r["ram"] = {"total": gb(hw["ram"]["total"]), "available": gb(hw["ram"]["available"]), "swap_total": gb(hw["ram"]["swap_total"]),
                "swap_used": gb(hw["ram"]["swap_total"] - hw["ram"]["swap_free"]), "oom_kills_7d": hw["ram"]["oom_kills_7d"][-6:]}
    r["temps_now"] = _temp_summary(hw)
    r["clues"] = _crash_clues(r)
    return r


def c_graphics():
    g = _gpu()
    rt = f"/run/user/{UID}"
    sess = "wayland" if os.path.exists(f"{rt}/wayland-0") else "x11"
    r = {"session": sess, "gpu": g, "vulkan": "", "opengl": "", "icds": [], "nvidia_libs_match": None, "prime": ""}
    try:
        for d in ("/usr/share/vulkan/icd.d", "/etc/vulkan/icd.d"):
            if os.path.isdir(d):
                r["icds"] += [f"{d}/{f}" for f in os.listdir(d)]
    except Exception:
        pass
    if shutil.which("vulkaninfo"):
        v = out(["vulkaninfo", "--summary"], 20, user=True)
        keep = [l.strip() for l in v.splitlines() if re.search(r"(?i)(deviceName|driverName|driverInfo|apiVersion|deviceType|ERROR|failed)", l)]
        r["vulkan"] = "\n".join(keep[:16]) or v.strip()[-600:]
    else:
        r["vulkan"] = "vulkaninfo not installed (apt package: vulkan-tools)"
    if shutil.which("glxinfo"):
        o = out(["glxinfo", "-B"], 20, user=True)
        keep = [l.strip() for l in o.splitlines() if re.search(r"(?i)(OpenGL renderer|OpenGL vendor|OpenGL core profile version|OpenGL version|direct rendering|Accelerated|Error|unable)", l)]
        r["opengl"] = "\n".join(keep[:10]) or o.strip()[-400:]
    else:
        r["opengl"] = "glxinfo not installed (apt package: mesa-utils)"
    mod = read("/proc/driver/nvidia/version")
    mv = re.search(r"Kernel Module(?: for \S+)?\s+([\d.]+)", mod)
    if mv and g.get("driver"):
        r["nvidia_libs_match"] = mv.group(1) == g["driver"]
        r["nvidia_kernel_module"] = mv.group(1)
    if "Driver/library version mismatch" in g.get("error", ""):
        r["nvidia_libs_match"] = False
    if shutil.which("prime-select"):
        r["prime"] = out(["prime-select", "query"]).strip()
    r["nvidia_packages"] = [l.split()[1] + " " + l.split()[2] for l in out(["dpkg", "-l"], 20).splitlines()
                            if l.startswith("ii") and re.match(r"(nvidia-driver|libnvidia-gl|nvidia-utils|nvidia-dkms|libvulkan1|mesa-vulkan)", l.split()[1])][:12]
    return r


def _crash_clues(r):
    c = []
    gfx = r["graphics"]
    alltxt = "\n".join(sum([e["error_lines"] for e in r["log_excerpts"]], [])) + "\n" + "\n".join(r["journal"] + r["kernel"] + r.get("last_coredump", []))
    if re.search(r"(?i)llvmpipe|softpipe|software rasterizer", gfx.get("opengl", "") + gfx.get("vulkan", "")):
        c.append("The desktop is drawing with SOFTWARE rendering (llvmpipe), not the NVIDIA card. Games crash or crawl like this. The NVIDIA driver is not being used.")
    if gfx.get("nvidia_libs_match") is False:
        c.append("The NVIDIA driver in memory and the NVIDIA driver files on disk are different versions (an update happened without a reboot). Games that use the GPU will fail until a reboot.")
    if gfx["gpu"].get("pci") and any("NVIDIA" in p for p in gfx["gpu"]["pci"]) and not gfx["gpu"].get("cards"):
        c.append("An NVIDIA card is in the machine but nvidia-smi can't talk to it: " + (gfx["gpu"].get("error") or "driver not loaded"))
    if re.search(r"(?i)\bXid\b", alltxt):
        xs = sorted(set(re.findall(r"Xid \(PCI:[^)]+\): (\d+)", alltxt)))
        c.append("The NVIDIA driver reported Xid errors " + (", ".join(xs) if xs else "") + " (GPU faults). 13/31/43 usually mean the game or driver hit a GPU bug; 79 means the card fell off the bus (power or overheating); 48/63/64/94/95 point at VRAM trouble.")
    if [l for l in r["ram"]["oom_kills_7d"] if any(_norm(a)[:5] in _norm(l) for a in r["aliases"])] or re.search(r"(?i)out of memory|bad_alloc|std::bad_alloc", alltxt):
        c.append("Memory ran out: either the kernel's OOM killer stopped the game or the game itself logged 'out of memory'.")
    elif r["ram"]["oom_kills_7d"]:
        c.append(f"The OOM killer stopped {len(r['ram']['oom_kills_7d'])} process(es) in the last week (see ram). If the game was running, memory pressure may be involved.")
    if r["kernel_this_app"] or r["coredumps"]:
        sig = re.findall(r"Signal:\s*\d+\s*\((\w+)\)", "\n".join(r.get("last_coredump", [])))
        lib = re.findall(r"segfault at .*? in ([^\s\[]+)", "\n".join(r["kernel_this_app"]))
        c.append("The game itself crashed" + (f" with {sig[-1]}" if sig else "") + (f" inside {lib[-1]}" if lib else "") +
                 f" ({len(r['coredumps'])} core dump(s), {len(r['kernel_this_app'])} kernel crash line(s)). A crash inside libnvidia*/libGL*/libvulkan* points at the graphics driver; inside the game's own files points at the game or its data.")
    logtxt = "\n".join(sum([e["error_lines"] for e in r["log_excerpts"]], []))
    crash = re.findall(r"(?i).*(has crashed|segmentation fault|sigsegv|sigabrt|sigbus|sigill|sigfpe|unhandled exception|fatal error|terminate called|core dumped).*", logtxt)
    if crash:
        frames = re.findall(r"(lib(?:nvidia[\w-]*|GLX?[\w_]*|EGL[\w_]*|vulkan|GL|drm|dxvk[\w]*|SDL2[\w-]*|openal|pulse|asound)[\w.+-]*\.so[\w.]*)", logtxt)
        line = re.search(r"(?i)[^\n]*(has crashed|segmentation fault|sigsegv|sigabrt|fatal error|unhandled exception)[^\n]*", logtxt).group(0).strip()
        c.append("The game's own log records the crash: \"" + line[-180:] + "\"" + (
            f". The crash stack goes through {', '.join(sorted(set(frames))[:3])}, which is the graphics/sound driver side, so a driver problem is the prime suspect."
            if frames else ". The stack doesn't name a driver library, so the game, a mod/widget, or its data is the first suspect."))
    if re.search(r"(?i)hang detection|watchdog", logtxt):
        c.append("The game's watchdog saw it freeze before the crash (\"hang detection\"). That usually means the GPU or a disk read stalled, or the game ran out of memory.")
    if re.search(r"(?i)vk_error_device_lost|device lost|VK_ERROR", alltxt):
        c.append("Vulkan reported 'device lost': the GPU reset mid-game. Common causes: driver bug, overheating, unstable overclock, or not enough power to the card.")
    if re.search(r"(?i)(GLSL|shader).*(error|fail)|failed to compile", alltxt):
        c.append("Shader compile errors in the game log. Usually a driver or graphics-settings problem; lowering graphics settings or updating the driver is the usual fix.")
    hot = [t for t in r["temps_now"] if t[1] >= 85]
    if hot:
        c.append("Running hot right now: " + ", ".join(f"{n} {v:.0f}°C" for n, v in hot) + ". Heat alone can crash games under load.")
    if not r["log_files"] and not r["coredumps"] and not r["journal"]:
        c.append("No logs, core dumps or journal lines mention this app. Check the spelling, or start the game from a terminal once so its output is captured.")
    return c


def _temp_summary(hw):
    res = []
    cpu = [t for t in hw["temps"] if t["chip"] in ("coretemp", "k10temp", "zenpower", "cpu_thermal") or re.search(r"(?i)package|tctl|tdie", t["label"])]
    if cpu:
        res.append(("CPU", max(t["c"] for t in cpu)))
    for t in hw["temps"]:
        if t["chip"].startswith("nvme"):
            res.append((f"NVMe {t['label']}", t["c"]))
            break
    for g in hw["gpu"].get("cards", []):
        if g.get("temp") is not None:
            res.append((f"GPU {g['name']}", g["temp"]))
    return res


# ------------------------------------------------------------------ diagnose
OFFERED = {}   # fix id -> {"what", "cmd", "at"}


def _offer(fid, what, cmd):
    OFFERED[fid] = {"what": what, "cmd": cmd, "at": time.time()}
    return fid


def diagnose():
    t0 = time.time()
    res = {}
    threads = []

    def run(k, f):
        try:
            res[k] = f()
        except Exception as e:
            res[k] = {"error": f"{type(e).__name__}: {e}"}

    for k, f in (("services", c_services), ("hardware", c_hardware), ("network", c_network), ("models", c_models)):
        th = threading.Thread(target=run, args=(k, f), daemon=True)
        th.start()
        threads.append(th)
    for th in threads:
        th.join(60)
    F = []

    def add(sev, area, title, detail, fix_text="", fix_id=None):
        F.append({"severity": sev, "area": area, "title": title, "detail": detail, "suggested_fix": fix_text, "fix_id": fix_id})

    sv, hw, nw, md = res.get("services", {}), res.get("hardware", {}), res.get("network", {}), res.get("models", {})
    # services
    for u in sv.get("failed_system", []):
        why = journal(["-u", u, "-p", "warning"], 4).strip().splitlines()[-2:]
        add("high" if u.endswith(".service") else "medium", "services", f"{u} has failed",
            "It stopped with an error. Last lines: " + " | ".join(why) if why else "It stopped with an error.",
            f"Read its log (logs unit:{u}) to see why, then restart it.", _offer(f"restart_unit:{u}", f"restart {u}", ["systemctl", "restart", u]))
    for u in sv.get("failed_user", []):
        add("medium", "services", f"{u} (your own user service) has failed", "It stopped with an error.",
            "Restart it.", _offer(f"restart_user_unit:{u}", f"restart your user service {u}", ["systemctl", "--user", "-M", f"{USER}@", "restart", u]))
    for k in sv.get("key", []):
        if not k.get("installed"):
            continue
        name, unit = k["name"], k["unit"]
        if not k.get("active") or (k.get("port") and k.get("answers") is False):
            fid = None
            if k["kind"] == "system":
                fid = _offer(f"restart_unit:{unit}", f"restart {name} ({unit})", ["systemctl", "restart", unit])
            elif k["kind"] == "user":
                fid = _offer(f"restart_user_unit:{unit}", f"restart {name}", ["systemctl", "--user", "-M", f"{USER}@", "restart", unit])
            elif k["kind"] == "docker":
                fid = _offer(f"restart_container:{unit}", f"restart the {unit} container", ["docker", "restart", unit])
            sev = "low" if k["kind"] in ("user", "any") else "high"
            add(sev, "services", f"{name} is not working",
                f"State: {k.get('state', '?')}" + (f", nothing answers on port {k['port']}" if k.get("port") and not k.get("answers") else "") + f". It matters because it runs {k['why']}.",
                "Restart it, and read its log if it stops again." if fid else "Check that it is installed and started.", fid)
        elif k.get("restarts", 0) >= 3:
            add("medium", "services", f"{name} keeps restarting", f"systemd restarted it {k['restarts']} times since boot, so it is crashing and coming back.",
                f"Read its log: logs unit:{unit}")
        elif k.get("ms", 0) > 3000:
            add("low", "services", f"{name} is slow to answer", f"It took {k['ms'] / 1000:.1f} s to answer.", "Usually the machine is busy; see CPU and RAM.")
    for c in sv.get("containers", []):
        st = (c.get("status") or "")
        if "Restarting" in st or "unhealthy" in st or (c.get("state") == "exited" and not re.search(r"Exited \(0\)", st)):
            if any(c["name"] == k["unit"] and not k.get("active") for k in sv.get("key", [])):
                continue
            add("medium", "services", f"Docker container {c['name']} is {st}", f"Image {c['image']}.", "Restart it, and check: logs with docker logs.",
                _offer(f"restart_container:{c['name']}", f"restart container {c['name']}", ["docker", "restart", c["name"]]))
    if sv and not sv.get("user_manager", True):
        add("low", "services", "Can't see your own user services", "The user service manager didn't answer (is you logged in?).", "")
    # hardware: temps
    for n, v in _temp_summary(hw) if hw and "temps" in hw else []:
        if v >= 90:
            add("high", "hardware", f"{n} is very hot: {v:.0f}°C",
                "At this heat the chip slows itself down and can shut the machine off or crash programs. Normal under load is below about 80°C.",
                "Check that the fans spin, clean dust from the cooler and vents, make sure air can flow. If it stays hot when idle, the cooler or its thermal paste needs attention.")
        elif v >= 80:
            add("medium", "hardware", f"{n} is warm: {v:.0f}°C", "Getting close to where it slows itself down.", "Check fans and airflow; watch it under load.")
    if hw.get("thermal_log"):
        add("medium", "hardware", "The CPU slowed itself down because of heat this boot", "Kernel says: " + hw["thermal_log"][-1][-200:],
            "Improve cooling: fans, dust, airflow, thermal paste.")
    cpu = hw.get("cpu", {})
    if cpu.get("load") and cpu.get("cores") and cpu["load"][1] > cpu["cores"] * 1.5:
        add("medium", "hardware", "The CPU is overloaded", f"Average load {cpu['load'][1]:.1f} on {cpu['cores']} threads. Busiest: " + "; ".join(" ".join(l.split()[2:]) for l in cpu.get("top", [])[:3]),
            "Find what is busy (top list above) and stop it if it shouldn't be running.")
    ram = hw.get("ram", {})
    if ram.get("total"):
        avail = ram["available"] / ram["total"]
        if avail < 0.08:
            add("high", "hardware", "RAM is almost full", f"Only {gb(ram['available'])} of {gb(ram['total'])} free. Biggest users: " + "; ".join(" ".join(l.split()[5:]) + " " + gb(int(l.split()[4]) * 1024) for l in ram.get("top", [])[:3] if len(l.split()) > 5),
                "Close the biggest programs or unload a model in Ollama.")
        if ram.get("swap_total") and (ram["swap_total"] - ram["swap_free"]) / ram["swap_total"] > 0.6:
            add("medium", "hardware", "Swap is heavily used", f"{gb(ram['swap_total'] - ram['swap_free'])} of {gb(ram['swap_total'])} swap in use, which makes everything slow.", "Free RAM; a reboot clears it.")
        if ram.get("pressure") and ram["pressure"]["avg60"] > 10:
            add("medium", "hardware", "Programs are waiting on memory", f"Memory pressure {ram['pressure']['avg60']}% over the last minute.", "Free RAM.")
        if ram.get("oom_kills_7d"):
            victims = sorted(set(re.findall(r"Killed process \d+ \(([^)]+)\)", "\n".join(ram["oom_kills_7d"]))))
            add("high", "hardware", "The system ran out of memory and killed programs", f"In the last 7 days the OOM killer stopped: {', '.join(victims) or 'see log'}. Latest: {ram['oom_kills_7d'][-1][:200]}",
                "Something used all the RAM. Run fewer big things at once (games + big models), or add swap.")
    if hw.get("io_pressure") and hw["io_pressure"]["avg60"] > 25:
        add("medium", "hardware", "The disk is a bottleneck", f"IO pressure {hw['io_pressure']['avg60']}% over the last minute.", "Something is reading or writing heavily (downloads, indexing, backups).")
    for d in hw.get("disks", []):
        if d["readonly"] and d["mount"] in ("/", "/home") or (d["readonly"] and d["mount"].startswith(HOME)):
            add("high", "disk", f"{d['mount']} has gone READ-ONLY", "Linux does this when it sees disk errors, to protect the data.", "Back up important files now, then check the disk (SMART) and run fsck from a live USB.")
        if d["pct"] >= 95:
            add("high", "disk", f"{d['mount']} is full: {d['pct']}%", f"Only {gb(d['free'])} free of {gb(d['total'])}. Downloads, models and logs will fail.", _space_tips(d))
        elif d["pct"] >= 90:
            add("medium", "disk", f"{d['mount']} is nearly full: {d['pct']}%", f"{gb(d['free'])} free of {gb(d['total'])}.", _space_tips(d))
        if d["inode_pct"] >= 90:
            add("medium", "disk", f"{d['mount']} is running out of file slots (inodes {d['inode_pct']}%)", "Too many small files.", "Find folders with huge file counts (caches, thumbnails).")
    for s in hw.get("smart") or []:
        if s["health"].upper() not in ("PASSED", "OK", "UNKNOWN"):
            add("high", "disk", f"Disk {s['dev']} reports it is FAILING", f"SMART health: {s['health']}.", "Back up now and plan to replace this disk.")
        bad = {k: v for k, v in s["attrs"].items() if (k in ("Reallocated_Sector_Ct", "Current_Pending_Sector", "Offline_Uncorrectable", "Media and Data Integrity Errors", "Critical Warning") and v > 0) or (k == "Percentage Used" and v >= 90)}
        if bad:
            add("medium", "disk", f"Disk {s['dev']} shows wear or bad sectors", ", ".join(f"{k}={v}" for k, v in bad.items()), "Back up, watch these numbers; if they grow, replace the disk.")
    kerr = [l for l in journal(["-k", "-b", "-p", "err", "-g", r"I/O error|EXT4-fs error|BTRFS error|nvme.*(timeout|reset)|ata\d.*(failed|error)|Hardware Error|mce:|EDAC"], 20).splitlines() if l.strip() and "No entries" not in l]
    if kerr:
        add("high", "hardware", "The kernel logged hardware or disk errors this boot", " | ".join(x[-160:] for x in kerr[-3:]), "Back up, then check the disk (SMART) and cables. Memory errors (MCE/EDAC) mean the RAM or CPU needs testing (memtest86+).")
    g = hw.get("gpu", {})
    if g:
        nv = any("NVIDIA" in p for p in g.get("pci", []))
        if nv and not g.get("cards"):
            mism = "mismatch" in (g.get("error") or "")
            add("high", "gpu", "The NVIDIA card is not usable", (g.get("error") or "nvidia-smi is missing or the driver isn't loaded") +
                (". The driver was updated but the old one is still in memory." if mism else ""),
                "Reboot to load the updated driver." if mism else "Reinstall the driver: sudo ubuntu-drivers install, then reboot.")
        for c in g.get("cards", []):
            if c.get("mem_total") and c.get("mem_used", 0) / c["mem_total"] > 0.95:
                add("low", "gpu", f"GPU memory is full ({c['mem_used']:.0f}/{c['mem_total']:.0f} MiB)", "New models will load slower or partly on the CPU. Users: " + (g.get("procs") or "?").replace("\n", "; "), "Unload idle models or close GPU programs.")
            thr = c.get("throttle") or ""
            if re.match(r"0x0*[1-9a-f]", thr) and int(thr, 16) & 0x68:
                add("medium", "gpu", "The GPU is slowing itself down", f"Throttle reasons {thr} (heat or power).", "Check GPU fans and airflow.")
        xid = [l for l in journal(["-k", "--since", "-7d", "-g", "NVRM: Xid"], 10).splitlines() if "Xid" in l]
        if xid:
            add("medium", "gpu", "The NVIDIA driver logged GPU errors (Xid) this week", xid[-1][-200:], "Ask me to investigate the crash of the program that was running; 79 means power/heat, 13/31/43 a program or driver bug.")
    if hw.get("reboot_required"):
        add("low", "system", "A reboot is waiting", "Updates were installed that need a restart.", "Reboot when convenient.")
    # journal size
    ju = re.search(r"take up ([\d.]+)([MGT])", out(["journalctl", "--disk-usage"]))
    if ju and (float(ju.group(1)) * {"M": 1 / 1024, "G": 1, "T": 1024}[ju.group(2)]) > 2:
        add("low", "disk", f"System logs use {ju.group(1)}{ju.group(2)}", "The journal has grown large.", "Trim it to 500 MB.",
            _offer("vacuum_journal", "trim the system journal to 500 MB", ["journalctl", "--vacuum-size=500M"]))
    # network
    if nw:
        if not nw.get("default_route") and not nw.get("internet"):
            add("medium", "network", "No route to the outside world", "The machine has no default gateway, so no internet.", "Check the cable/Wi-Fi.")
        elif not nw.get("internet"):
            add("medium", "network", "No internet", "There is a gateway but nothing answers outside.", "Check the router/modem.")
        elif not nw.get("dns_ok"):
            add("medium", "network", "Names don't resolve (DNS)", f"Internet works but DNS fails: {nw.get('dns_error')}.", "Restart systemd-resolved.",
                _offer("restart_unit:systemd-resolved.service", "restart DNS (systemd-resolved)", ["systemctl", "restart", "systemd-resolved.service"]))
        if nw.get("interfaces") and not any(i["state"] == "up" for i in nw["interfaces"]):
            add("medium", "network", "No network connection is up", ", ".join(f"{i['name']} {i['state']}" for i in nw["interfaces"]), "Plug in or connect Wi-Fi.")
    # models
    ol = md.get("ollama", {})
    if md:
        if not ol.get("up"):
            pass  # already covered by key services
        else:
            if not ol.get("models"):
                add("high", "models", "Ollama has no models", "MONOLITH FAST and HIGH can't run.", "Pull or restore the models (Models / Backups in MONOLITH).")
            for m in ol.get("loaded", []):
                if m["size"] and m["vram"] < m["size"] * 0.5 and g.get("cards"):
                    add("medium", "models", f"{m['name']} is running mostly on the CPU",
                        f"Only {gb(m['vram'])} of {gb(m['size'])} is on the GPU (6 GB card). Answers will be slow.", "Use a smaller model or a smaller context, or free GPU memory.")
    sev_rank = {"high": 0, "medium": 1, "low": 2}
    F.sort(key=lambda f: sev_rank.get(f["severity"], 3))
    ok = []
    if sv.get("key"):
        ok.append("services: " + ", ".join(f"{k['name'].split(' (')[0]} {'OK' if k.get('active') and k.get('answers', True) else 'DOWN'}" for k in sv["key"] if k.get("installed")))
    ts = _temp_summary(hw) if hw.get("temps") is not None else []
    if ts:
        ok.append("temps: " + ", ".join(f"{n} {v:.0f}°C" for n, v in ts))
    if ram.get("total"):
        ok.append(f"RAM {gb(ram['total'] - ram['available'])} used of {gb(ram['total'])}" + (f", swap {gb(ram['swap_total'] - ram['swap_free'])}/{gb(ram['swap_total'])}" if ram.get("swap_total") else ""))
    if cpu.get("load"):
        ok.append(f"CPU load {cpu['load'][0]:.1f}/{cpu['load'][1]:.1f}/{cpu['load'][2]:.1f} on {cpu['cores']} threads")
    if hw.get("disks"):
        ok.append("disks: " + ", ".join(f"{d['mount']} {d['pct']:.0f}%" for d in hw["disks"]))
    for c in g.get("cards", []):
        ok.append(f"GPU {c['name']} {c.get('temp')}°C, {c.get('mem_used'):.0f}/{c.get('mem_total'):.0f} MiB, driver {c.get('driver')}")
    if ol.get("up"):
        ok.append(f"Ollama {ol.get('version', '')} with {len(ol.get('models', []))} models, loaded: " + (", ".join(m["name"] for m in ol.get("loaded", [])) or "none"))
    if nw:
        ok.append(f"network: internet {'yes' if nw.get('internet') else 'NO'}, DNS {'yes' if nw.get('dns_ok') else 'NO'}")
    ok.append(f"up {hw.get('uptime_h', '?')} h, kernel {hw.get('kernel', '?')}, systemd says {sv.get('systemd', '?')}")
    return {"when": time.strftime("%Y-%m-%d %H:%M:%S %Z"), "took_s": round(time.time() - t0, 1), "host": socket.gethostname(),
            "problems": F, "vitals": ok, "raw": res}


def _space_tips(d):
    tips = ["See what is big with: sudo du -xh --max-depth=2 " + d["mount"] + " | sort -h | tail -20"]
    if d["mount"] in ("/", "/var"):
        tips.append("trim old logs, clean the apt cache, remove unused Docker images")
        _offer("apt_clean", "clean the apt package cache", ["apt-get", "clean"])
        _offer("prune_docker_dangling", "remove dangling (untagged, unused) Docker images", ["docker", "image", "prune", "-f"])
        _offer("vacuum_journal", "trim the system journal to 500 MB", ["journalctl", "--vacuum-size=500M"])
        tips.append("(fix ids: vacuum_journal, apt_clean, prune_docker_dangling)")
    return "; ".join(tips) + "."


# ------------------------------------------------------------------ text renderers (for a 9B model: short and plain)
def t_diagnose(d):
    L = [f"MONOLITH SYSTEM CHECK on {d['host']} at {d['when']} (took {d['took_s']} s)"]
    P = d["problems"]
    if not P:
        L.append("\nNo problems found.")
    else:
        L.append(f"\n{len(P)} problem(s), worst first:")
        for i, f in enumerate(P, 1):
            L.append(f"\n{i}. [{f['severity'].upper()}] {f['title']}\n   What it means: {f['detail']}")
            if f["suggested_fix"]:
                L.append(f"   Suggested fix: {f['suggested_fix']}")
            if f["fix_id"]:
                L.append(f"   MONOLITH can do this for you after you confirm: fix id \"{f['fix_id']}\"")
    L.append("\nVitals:\n- " + "\n- ".join(d["vitals"]))
    L.append("\n(Read-only check. Nothing was changed. To run a fix, you must ask for it and click Confirm.)")
    return "\n".join(L)


def t_services(s):
    L = [f"systemd: {s.get('systemd')}", "Key MONOLITH services:"]
    for k in s.get("key", []):
        if not k.get("installed"):
            L.append(f"- {k['name']}: not installed")
            continue
        L.append(f"- {k['name']}: {'OK' if k.get('active') and k.get('answers', True) else 'PROBLEM'} | {k.get('state', '')}"
                 + (f" | port {k['port']} {'answers' if k.get('answers') else 'NOT answering'}" if k.get("port") else "")
                 + (f" in {k['ms']} ms" if k.get("ms") and k.get("answers") else "") + (f" | restarted {k['restarts']}x" if k.get("restarts") else ""))
    L.append("Failed system units: " + (", ".join(s.get("failed_system", [])) or "none"))
    L.append(f"Failed user units ({USER}): " + (", ".join(s.get("failed_user", [])) or "none"))
    L.append("Docker containers: " + ("; ".join(f"{c['name']} {c['status']}" for c in s.get("containers", [])) or "none"))
    return "\n".join(L)


def t_hardware(h):
    c, r = h["cpu"], h["ram"]
    L = [f"CPU {c['model']} ({c['cores']} threads), load {' '.join(map(str, c['load']))}, now {c['mhz_now']} MHz (max {c['mhz_max']})"
         + (f", pressure {c['pressure']['avg60']}%" if c.get("pressure") else "")]
    L.append("Busiest: " + " | ".join(" ".join(x.split()[2:]) for x in c["top"][:5]) + "  (cols: %cpu %mem rssKB name)")
    L.append("Temperatures: " + (", ".join(f"{t['chip']}/{t['label']} {t['c']:.0f}°C" for t in h["temps"][:14]) or "no sensors visible"))
    if h["thermal_log"]:
        L.append("Thermal events this boot:\n  " + "\n  ".join(h["thermal_log"][-4:]))
    L.append(f"RAM {gb(r['total'] - r['available'])} used / {gb(r['total'])}, swap {gb(r['swap_total'] - r['swap_free'])} / {gb(r['swap_total'])}"
             + (f", pressure {r['pressure']['avg60']}%" if r.get("pressure") else ""))
    L.append("Biggest memory users: " + " | ".join(" ".join(x.split()[5:]) + " " + gb(int(x.split()[4]) * 1024) for x in r["top"][:5] if len(x.split()) > 5))
    L.append("OOM kills (7 days): " + ("\n  " + "\n  ".join(r["oom_kills_7d"][-6:]) if r["oom_kills_7d"] else "none"))
    L.append("Disks: " + "; ".join(f"{d['mount']} {d['pct']}% used, {gb(d['free'])} free{' READ-ONLY' if d['readonly'] else ''}" for d in h["disks"]))
    if h["smart"] is not None:
        L.append("SMART: " + ("; ".join(f"{s['dev']} {s['health']} {s['attrs']}" for s in h["smart"]) or "no disks"))
    else:
        L.append("SMART: smartctl not installed (apt package smartmontools)")
    g = h["gpu"]
    L.append("GPU: " + ("; ".join(f"{x['name']} {x['temp']}°C util {x['util']}% mem {x['mem_used']}/{x['mem_total']} MiB power {x['power']} W fan {x['fan']}% driver {x['driver']} throttle {x['throttle']}" for x in g["cards"])
                        or (g.get("error") or "no NVIDIA GPU readable") + " | PCI: " + "; ".join(g.get("pci", []))))
    if g.get("procs"):
        L.append("GPU programs: " + g["procs"].replace("\n", "; "))
    L.append(f"Uptime {h['uptime_h']} h, kernel {h['kernel']}" + (", REBOOT REQUIRED" if h["reboot_required"] else ""))
    return "\n".join(L)


def t_network(n):
    L = ["Interfaces: " + ", ".join(f"{i['name']} {i['state']}{' (wifi)' if i['wifi'] else ''}" for i in n["interfaces"]),
         "Addresses:\n  " + n["addresses"].replace("\n", "\n  "), "Default route: " + (n["default_route"] or "NONE"),
         f"Internet: {'yes' if n['internet'] else 'NO'}, DNS: {'yes' if n['dns_ok'] else 'NO ' + n['dns_error']}",
         "Listening ports: " + ", ".join(sorted({f"{l['addr'].rsplit(':', 1)[-1]}({l['proc']})" for l in n["listening"]}, key=lambda x: int(re.match(r'\d+', x).group()) if re.match(r'\d+', x) else 0))]
    return "\n".join(L)


def t_models(m):
    o = m["ollama"]
    if not o.get("up"):
        L = [f"Ollama: DOWN ({o.get('why')}). MONOLITH FAST/HIGH can't answer until it is back."]
    else:
        L = [f"Ollama {o.get('version')} answering in {o.get('ms')} ms",
             "Models: " + ", ".join(f"{x['name']} ({gb(x['size'])})" for x in o.get("models", [])),
             "Loaded now: " + (", ".join(f"{x['name']} {gb(x['size'])}, {100 * x['vram'] // max(1, x['size'])}% on GPU" for x in o.get("loaded", [])) or "none")]
    L += [f"{s['name']} :{s['port']} {'up' if s['up'] else 'DOWN'}" + (f" ({s['ms']} ms)" if s["up"] and s.get("ms") else f" ({s.get('code')})" if not s["up"] else "") for s in m["services"]]
    return "\n".join(L)


def t_crash(r):
    if r.get("error"):
        return r["error"]
    L = [f"CRASH RECON for '{r['app']}' (read-only, last {r['since_days']} days)", "Looked for names: " + ", ".join(r["aliases"])]
    if r["launchers"]:
        L.append("Launchers: " + " | ".join(r["launchers"][:4]))
    if r["steam"]:
        L.append("Steam: " + ", ".join(f"{s['name']} appid {s['appid']}" for s in r["steam"]))
    L.append("\nWHAT THE EVIDENCE POINTS AT:\n- " + ("\n- ".join(r["clues"]) if r["clues"] else "nothing conclusive yet; see the raw evidence below"))
    L.append("\nLog files found (newest first): " + ("\n  " + "\n  ".join(f"{l['path']} ({l['modified']}, {l['kb']} KB)" for l in r["log_files"]) if r["log_files"] else "none"))
    for e in r["log_excerpts"][:2]:
        L.append(f"\n--- {e['path']}: error-looking lines ---\n" + ("\n".join(x[-200:] for x in e["error_lines"][-12:]) or "(none)"))
        L.append(f"--- {e['path']}: last lines ---\n" + "\n".join(x[-200:] for x in e["last_lines"][-8:]))
    L.append("\nCore dumps: " + ("\n  " + "\n  ".join(r["coredumps"]) if r["coredumps"] else "none"))
    if r.get("last_coredump"):
        L.append("Latest core dump:\n  " + "\n  ".join(r["last_coredump"][:25]))
    L.append("\nKernel lines about this app: " + ("\n  " + "\n  ".join(r["kernel_this_app"][-8:]) if r["kernel_this_app"] else "none"))
    other = [x for x in r["kernel"] if x not in r["kernel_this_app"]]
    if other:
        L.append("Other kernel crash/GPU/OOM lines: \n  " + "\n  ".join(other[-8:]))
    L.append("\nJournal lines naming it: " + ("\n  " + "\n  ".join(x[-220:] for x in r["journal"][-15:]) if r["journal"] else "none"))
    gx = r["graphics"]
    L.append(f"\nGRAPHICS: session {gx['session']}, PRIME {gx['prime'] or 'n/a'}, NVIDIA kernel/driver match: {gx['nvidia_libs_match']}")
    L.append("GPU: " + ("; ".join(f"{c['name']} driver {c['driver']} {c['temp']}°C mem {c['mem_used']}/{c['mem_total']} MiB" for c in gx["gpu"]["cards"]) or gx["gpu"].get("error") or "not readable"))
    L.append("Vulkan:\n  " + gx["vulkan"].replace("\n", "\n  "))
    L.append("OpenGL:\n  " + gx["opengl"].replace("\n", "\n  "))
    L.append("Vulkan drivers (ICDs): " + (", ".join(os.path.basename(x) for x in gx["icds"]) or "none found"))
    if gx.get("nvidia_packages"):
        L.append("Packages: " + ", ".join(gx["nvidia_packages"]))
    ra = r["ram"]
    L.append(f"\nRAM now: {ra['available']} free of {ra['total']}, swap {ra['swap_used']} used of {ra['swap_total']}")
    L.append("OOM kills (7 days): " + ("\n  " + "\n  ".join(ra["oom_kills_7d"]) if ra["oom_kills_7d"] else "none"))
    L.append("Temperatures now: " + ", ".join(f"{n} {v:.0f}°C" for n, v in r["temps_now"]))
    if r["running_now"]:
        L.append("Running right now: " + " | ".join(x[:160] for x in r["running_now"]))
    L.append("\n(Nothing was changed.)")
    txt = "\n".join(L)
    return txt if len(txt) <= 7500 else txt[:7400] + "\n…(cut to fit; ask for read_logs file:PATH for more)"


# ------------------------------------------------------------------ fixes (allowlisted, confirmed)
def fix_allowed(fid):
    """Return (what, cmd) for an allowlisted fix id, else (None, reason)."""
    if fid in OFFERED and time.time() - OFFERED[fid]["at"] < 3 * 3600:
        return OFFERED[fid]["what"], OFFERED[fid]["cmd"]
    m = re.match(r"^(restart_unit|restart_user_unit|restart_container):([\w@.:-]+)$", fid or "")
    if m:
        kind, name = m.groups()
        if kind == "restart_unit":
            if unit_state(name).get("LoadState") != "loaded":
                return None, f"{name} is not a loaded systemd unit"
            if name in ("systemd-journald.service", "dbus.service", "systemd-logind.service", "gdm.service", "gdm3.service", "display-manager.service", "sshd.service", "ssh.service"):
                return None, f"restarting {name} could log you out or lock you out, so the doctor won't"
            return f"restart {name}", ["systemctl", "restart", name]
        if kind == "restart_user_unit":
            return f"restart your user service {name}", ["systemctl", "--user", "-M", f"{USER}@", "restart", name]
        names = out(["docker", "ps", "-a", "--format", "{{.Names}}"]).split()
        if name not in names:
            return None, f"no container named {name}"
        return f"restart container {name}", ["docker", "restart", name]
    fixed = {"vacuum_journal": ("trim the system journal to 500 MB", ["journalctl", "--vacuum-size=500M"]),
             "apt_clean": ("clean the apt package cache", ["apt-get", "clean"]),
             "prune_docker_dangling": ("remove dangling (untagged, unused) Docker images", ["docker", "image", "prune", "-f"]),
             "reset_failed": ("clear the 'failed' marks on stopped services", ["systemctl", "reset-failed"])}
    if fid in fixed:
        return fixed[fid]
    return None, "not an allowed fix. Allowed: restart_unit:<unit>, restart_user_unit:<unit>, restart_container:<name>, " + ", ".join(fixed)


def run_fix(fid, by):
    what, cmd = fix_allowed(fid)
    if not what:
        return {"ok": False, "msg": cmd}
    rc, o = sh(cmd, 120)
    msg = f"{'done' if rc == 0 else 'FAILED'}: {what} (exit {rc})" + (f"\n{o.strip()[-800:]}" if o.strip() else "")
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(FIX_LOG, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} by={by} fix={fid} cmd={' '.join(cmd)} rc={rc}\n")
    except Exception:
        pass
    return {"ok": rc == 0, "msg": msg, "what": what}


# ------------------------------------------------------------------ HTTP server
def token():
    return read(TOKEN_FILE).strip()


class H(BaseHTTPRequestHandler):
    server_version = f"MONOLITHDoctor/{VERSION}"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="text/plain; charset=utf-8"):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = {k: v[-1] for k, v in urllib.parse.parse_qs(u.query).items()}
        js = q.get("fmt") == "json"
        try:
            p = u.path.rstrip("/") or "/"
            if p == "/":
                d = diagnose()
                return self._send(200, "<!doctype html><meta charset=utf-8><title>MONOLITH Doctor</title><body style='background:#111;color:#ddd;font:14px monospace;padding:16px'>"
                                  "<pre style='white-space:pre-wrap'>" + t_diagnose(d).replace("&", "&amp;").replace("<", "&lt;") + "</pre>", "text/html; charset=utf-8")
            if p == "/health":
                return self._send(200, json.dumps({"ok": True, "version": VERSION, "user": USER}), "application/json")
            fn = {"/diagnose": (diagnose, t_diagnose), "/services": (c_services, t_services), "/hardware": (c_hardware, t_hardware),
                  "/network": (c_network, t_network), "/models": (c_models, t_models)}.get(p)
            if fn:
                d = fn[0]()
                if js and p == "/diagnose":
                    d = {k: v for k, v in d.items() if k != "raw"} if q.get("raw") != "1" else d
                return self._send(200, json.dumps(d, default=str) if js else fn[1](d), "application/json" if js else "text/plain; charset=utf-8")
            if p == "/logs":
                return self._send(200, c_logs(q.get("source", "errors"), q.get("lines", 80), q.get("search", "")))
            if p == "/crash":
                d = c_crash(q.get("app", ""), int(q.get("days", 14)))
                return self._send(200, json.dumps(d, default=str) if js else t_crash(d), "application/json" if js else "text/plain; charset=utf-8")
            if p == "/fix/check":
                what, cmd = fix_allowed(q.get("id", ""))
                return self._send(200, json.dumps({"allowed": bool(what), "what": what or cmd, "cmd": " ".join(cmd) if what else ""}), "application/json")
            return self._send(404, "unknown. Try /diagnose /services /hardware /network /models /logs?source= /crash?app=")
        except Exception as e:
            import traceback
            return self._send(500, f"doctor error: {type(e).__name__}: {e}\n{traceback.format_exc()[-1500:]}")

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        if u.path != "/fix":
            return self._send(404, "unknown")
        if self.headers.get("Origin") or self.headers.get("Sec-Fetch-Mode"):
            return self._send(403, json.dumps({"ok": False, "msg": "fixes can't be started from a web page"}), "application/json")
        try:
            b = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 10000)) or b"{}")
        except Exception:
            b = {}
        t = token()
        if not t or not secrets.compare_digest(str(b.get("token", "")), t):
            return self._send(403, json.dumps({"ok": False, "msg": "bad token"}), "application/json")
        if b.get("confirmed_by_user") is not True:
            return self._send(400, json.dumps({"ok": False, "msg": "you have not confirmed"}), "application/json")
        self._send(200, json.dumps(run_fix(str(b.get("fix_id", "")), b.get("by", "ai-chat"))), "application/json")


def serve():
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    srv.daemon_threads = True
    print(f"MONOLITH Doctor {VERSION} on http://127.0.0.1:{PORT} (user {USER})", flush=True)
    srv.serve_forever()


# ------------------------------------------------------------------ Open WebUI tool
TOOL_CODE = r'''"""
title: MONOLITH System Doctor
author: MONOLITH
version: __VERSION__
description: Lets MONOLITH look at his own computer (read-only): services, logs, hardware, temperatures, network, model servers, app crashes. Fixes only after the user clicks Confirm.
"""
import asyncio, json, urllib.parse, urllib.request
from pydantic import BaseModel, Field


class Tools:
    class Valves(BaseModel):
        base_url: str = Field(default="http://127.0.0.1:__PORT__", description="MONOLITH Doctor helper on the host")
        token: str = Field(default="", description="Set by the installer; needed only for fixes")

    def __init__(self):
        self.valves = self.Valves()

    def _get(self, path, params=None, timeout=90):
        urls = [self.valves.base_url.rstrip("/"), "http://host.docker.internal:__PORT__", "http://172.17.0.1:__PORT__"]
        last = ""
        for base in urls:
            try:
                q = ("?" + urllib.parse.urlencode(params)) if params else ""
                with urllib.request.urlopen(base + path + q, timeout=timeout) as r:
                    return r.read().decode("utf-8", "replace")
            except Exception as e:
                last = f"{type(e).__name__}: {e}"
        return ("The MONOLITH Doctor helper is not answering (" + last + "). On the computer run: "
                "sudo systemctl status monolith-doctor   or reinstall with   cd ~/Downloads && sudo python3 monolith-doctor.py --install")

    async def _run(self, emit, label, path, params=None):
        if emit:
            await emit({"type": "status", "data": {"description": "🩺 " + label + "…", "done": False}})
        txt = await asyncio.to_thread(self._get, path, params)
        if emit:
            await emit({"type": "status", "data": {"description": "🩺 " + label, "done": True}})
        return txt

    async def diagnose_computer(self, __event_emitter__=None) -> str:
        """
        Full health check of MONOLITH's own computer: services, model servers, CPU, RAM, temperatures, disks, GPU, network and recent errors.
        Use this whenever the user asks what is wrong with the computer, why something is slow or broken, or asks you to check yourself.
        It returns the problems worst-first in plain words with suggested fixes. Explain them to the user simply; never claim you changed anything.
        """
        return await self._run(__event_emitter__, "Checking the whole computer", "/diagnose")

    async def investigate_app_crash(self, app_name: str, __event_emitter__=None) -> str:
        """
        Read-only investigation of why a program or game crashes or won't start (for example "Beyond All Reason", "Steam", "Firefox").
        Finds the app's own log files, core dumps, kernel segfault lines, OOM kills, and checks the GPU driver, Vulkan and OpenGL.
        :param app_name: The program's name as the user says it.
        """
        return await self._run(__event_emitter__, f"Investigating {app_name} crashes", "/crash", {"app": app_name})

    async def check_services(self, __event_emitter__=None) -> str:
        """
        Status of MONOLITH's services (MONOLITH, Ollama, Open WebUI, Docker, voice, Kiwix, brain), failed systemd units and Docker containers.
        """
        return await self._run(__event_emitter__, "Checking services", "/services")

    async def check_hardware(self, __event_emitter__=None) -> str:
        """
        CPU load, temperatures and throttling, RAM, swap, out-of-memory kills, disk space, disk health (SMART) and the NVIDIA GPU.
        """
        return await self._run(__event_emitter__, "Reading hardware", "/hardware")

    async def check_network(self, __event_emitter__=None) -> str:
        """
        Network interfaces, IP addresses, default route, internet and DNS, and which ports are listening.
        """
        return await self._run(__event_emitter__, "Checking network", "/network")

    async def check_ai_models(self, __event_emitter__=None) -> str:
        """
        Health of the model servers: Ollama, installed and loaded models (and whether they run on GPU or CPU), Open WebUI, MONOLITH, voice, Kiwix.
        """
        return await self._run(__event_emitter__, "Checking model servers", "/models")

    async def read_logs(self, source: str = "errors", lines: int = 80, search: str = "", __event_emitter__=None) -> str:
        """
        Read recent log lines from the computer.
        :param source: One of: errors (system errors this boot), kernel, previous-boot, monolith, voice, ollama, openwebui, doctor, unit:NAME (any systemd unit, e.g. unit:docker), file:PATH (a log file in /var/log or the home folder).
        :param lines: How many lines (default 80, max 400).
        :param search: Optional word or regex to filter lines, e.g. "error" or "nvidia".
        """
        return await self._run(__event_emitter__, f"Reading {source} log", "/logs", {"source": source, "lines": lines, "search": search})

    async def apply_fix(self, fix_id: str, __event_emitter__=None, __event_call__=None) -> str:
        """
        Run ONE suggested fix (a fix id from diagnose_computer, such as restart_unit:ollama.service or vacuum_journal).
        Only call this when the user has clearly asked for that specific fix to be done. The user must click Confirm in a pop-up; if they don't, nothing happens.
        :param fix_id: The fix id exactly as diagnose_computer showed it.
        """
        try:
            chk = json.loads(await asyncio.to_thread(self._get, "/fix/check", {"id": fix_id}, 20))
        except Exception:
            return "The MONOLITH Doctor helper is not answering, so no fix was run."
        if not chk.get("allowed"):
            return f"Not allowed, nothing was changed: {chk.get('what')}"
        if __event_call__ is None:
            return "This chat can't show a confirmation pop-up, so nothing was changed. Run it in a terminal instead: sudo python3 ~/monolith/apps/monolith-doctor.py --fix " + fix_id
        ok = await __event_call__({"type": "confirmation", "data": {"title": "MONOLITH wants to change the computer",
                                    "message": f"Allow MONOLITH to {chk['what']}?\n\nCommand: {chk['cmd']}"}})
        if ok is not True:
            return "you did not confirm, so nothing was changed."
        if __event_emitter__:
            await __event_emitter__({"type": "status", "data": {"description": "🔧 " + chk["what"] + "…", "done": False}})

        def post():
            req = urllib.request.Request(self.valves.base_url.rstrip("/") + "/fix", method="POST", headers={"Content-Type": "application/json"},
                                         data=json.dumps({"fix_id": fix_id, "token": self.valves.token, "confirmed_by_user": True, "by": "ai-chat"}).encode())
            try:
                with urllib.request.urlopen(req, timeout=150) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                try:
                    return json.loads(e.read())
                except Exception:
                    return {"ok": False, "msg": f"HTTP {e.code}"}
            except Exception as e:
                return {"ok": False, "msg": f"{type(e).__name__}: {e}"}

        r = await asyncio.to_thread(post)
        if __event_emitter__:
            await __event_emitter__({"type": "status", "data": {"description": ("✅ " if r.get("ok") else "❌ ") + (r.get("what") or fix_id), "done": True}})
        return r.get("msg", "no answer")
'''.replace("__VERSION__", VERSION).replace("__PORT__", str(PORT))

# tool specs stored in Open WebUI's tool table (what the model sees)
TOOL_SPECS = [
    {"name": "diagnose_computer", "description": "Full health check of MONOLITH's own computer: services, model servers, CPU, RAM, temperatures, disks, GPU, network and recent errors. Use whenever the user asks what is wrong with the computer or asks you to check yourself.",
     "parameters": {"type": "object", "properties": {}, "required": []}},
    {"name": "investigate_app_crash", "description": "Read-only investigation of why a program or game crashes: its logs, core dumps, segfaults, OOM kills, GPU driver, Vulkan and OpenGL.",
     "parameters": {"type": "object", "properties": {"app_name": {"type": "string", "description": "The program's name as the user says it."}}, "required": ["app_name"]}},
    {"name": "check_services", "description": "Status of MONOLITH's services, failed systemd units and Docker containers.", "parameters": {"type": "object", "properties": {}, "required": []}},
    {"name": "check_hardware", "description": "CPU load, temperatures, RAM, swap, OOM kills, disk space, SMART and the NVIDIA GPU.", "parameters": {"type": "object", "properties": {}, "required": []}},
    {"name": "check_network", "description": "Network interfaces, route, internet, DNS and listening ports.", "parameters": {"type": "object", "properties": {}, "required": []}},
    {"name": "check_ai_models", "description": "Health of Ollama, installed and loaded models (GPU or CPU), Open WebUI, MONOLITH, voice and Kiwix.", "parameters": {"type": "object", "properties": {}, "required": []}},
    {"name": "read_logs", "description": "Read recent log lines from the computer.",
     "parameters": {"type": "object", "properties": {
         "source": {"type": "string", "description": "errors, kernel, previous-boot, monolith, voice, ollama, openwebui, doctor, unit:NAME or file:PATH", "default": "errors"},
         "lines": {"type": "integer", "description": "How many lines (default 80, max 400)", "default": 80},
         "search": {"type": "string", "description": "Optional word or regex to filter lines", "default": ""}}, "required": []}},
    {"name": "apply_fix", "description": "Run ONE suggested fix id from diagnose_computer, only when the user clearly asked for it. The user must click Confirm.",
     "parameters": {"type": "object", "properties": {"fix_id": {"type": "string", "description": "The fix id exactly as diagnose_computer showed it."}}, "required": ["fix_id"]}},
]

OWUI_TOOL_REG = r'''
import json, sqlite3, sys, time
inp = json.loads(sys.stdin.read())
code, TID, valves, specs = inp["code"], inp["id"], inp["valves"], inp["specs"]
db = sqlite3.connect("/app/backend/data/webui.db")
cols = [r[1] for r in db.execute("pragma table_info(tool)")]
if not cols:
    print(json.dumps({"ok": False, "why": "Open WebUI has no tool table"})); sys.exit()
admin = db.execute("select id from user where role='admin' order by created_at limit 1").fetchone()
now = int(time.time())
meta = json.dumps({"description": "Lets MONOLITH look at his own computer (read-only). Fixes only after you click Confirm.",
                   "manifest": {"title": "MONOLITH System Doctor", "version": inp["version"]}})
row = db.execute("select valves from tool where id=?", (TID,)).fetchone()
vals = {"id": TID, "user_id": admin[0] if admin else "", "name": "MONOLITH System Doctor", "content": code, "specs": json.dumps(specs),
        "meta": meta, "valves": json.dumps(valves), "created_at": now, "updated_at": now}
if "access_control" in cols and not row:
    vals["access_control"] = None
use = {k: v for k, v in vals.items() if k in cols}
if row:
    keep = {k: v for k, v in use.items() if k not in ("id", "created_at", "user_id")}
    db.execute("update tool set " + ",".join(k + "=?" for k in keep) + " where id=?", list(keep.values()) + [TID])
else:
    db.execute("insert into tool (" + ",".join(use) + ") values (" + ",".join("?" * len(use)) + ")", list(use.values()))
attached = []
mcols = [r[1] for r in db.execute("pragma table_info(model)")]
if mcols:
    for mid, name, meta_s in db.execute("select id, name, meta from model").fetchall():
        if "monolith" not in (name or "").lower() and "monolith" not in (mid or "").lower():
            continue
        try:
            m = json.loads(meta_s) if meta_s else {}
            if isinstance(m, str): m = json.loads(m)
        except Exception:
            m = {}
        ids = m.get("toolIds") or []
        if TID not in ids:
            ids.append(TID); m["toolIds"] = ids
            db.execute("update model set meta=?, updated_at=? where id=?", (json.dumps(m), now, mid))
        attached.append(name or mid)
db.commit()
print(json.dumps({"ok": True, "why": ("updated" if row else "installed"), "models": attached, "specs": len(specs)}))
'''


def register_tool(tok):
    webui = find_webui()
    if not webui:
        return {"ok": False, "why": "Open WebUI container not found (is Docker running?)"}
    payload = json.dumps({"code": TOOL_CODE, "id": TOOL_ID, "version": VERSION, "specs": TOOL_SPECS,
                          "valves": {"base_url": f"http://127.0.0.1:{PORT}", "token": tok}})
    try:
        p = subprocess.run(["docker", "exec", "-i", "-w", "/app/backend", webui, "python3", "-c", OWUI_TOOL_REG], input=payload,
                           capture_output=True, text=True, timeout=90)
        last = (p.stdout or "").strip().splitlines()
        return json.loads(last[-1]) if last else {"ok": False, "why": (p.stderr or "no answer")[-400:]}
    except Exception as e:
        return {"ok": False, "why": f"{type(e).__name__}: {e}"}


# ------------------------------------------------------------------ install
UNIT_TEXT = """[Unit]
Description=MONOLITH Doctor (read-only system checks for MONOLITH)
After=network-online.target docker.service

[Service]
Environment=MONO_USER={user}
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 {app} --serve
Restart=always
RestartSec=5
Nice=5

[Install]
WantedBy=multi-user.target
"""


def install():
    if os.geteuid() != 0:
        sys.exit("Run with sudo:  cd ~/Downloads && sudo python3 monolith-doctor.py --install")
    print(f"MONOLITH Doctor {VERSION} for user {USER} ({HOME})")
    os.makedirs(os.path.dirname(APP_PATH), exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    src = os.path.realpath(__file__)
    if src != os.path.realpath(APP_PATH):
        shutil.copy2(src, APP_PATH)
    os.chmod(APP_PATH, 0o755)
    for p in (os.path.dirname(APP_PATH), LOG_DIR):
        try:
            os.chown(p, UID, OWNER.pw_gid)
        except Exception:
            pass
    print(f"  [ok] program  -> {APP_PATH}")
    tok = token()
    if not tok:
        tok = secrets.token_urlsafe(24)
        fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.write(fd, tok.encode())
        os.close(fd)
    print(f"  [ok] fix key  -> {TOKEN_FILE} (root only)")
    with open(f"/etc/systemd/system/{UNIT_NAME}.service", "w") as f:
        f.write(UNIT_TEXT.format(user=USER, app=APP_PATH))
    subprocess.run(["systemctl", "daemon-reload"])
    subprocess.run(["systemctl", "enable", UNIT_NAME], capture_output=True)
    subprocess.run(["systemctl", "restart", UNIT_NAME])
    ok = False
    for _ in range(30):
        if http_probe(PORT, "/health", 2)["up"]:
            ok = True
            break
        time.sleep(0.5)
    print(f"  [{'ok' if ok else '!!'}] service  -> {UNIT_NAME}.service on 127.0.0.1:{PORT}" + ("" if ok else "  (not answering; see: journalctl -u monolith-doctor -n 30)"))
    missing = [p for p, pkg in (("smartctl", "smartmontools"), ("vulkaninfo", "vulkan-tools"), ("glxinfo", "mesa-utils")) if not shutil.which(p)]
    r = register_tool(tok)
    if r.get("ok"):
        print(f"  [ok] AI Chat  -> tool 'MONOLITH System Doctor' {r['why']}, switched on for: {', '.join(r.get('models') or []) or 'no MONOLITH models found (switch it on per model in Workspace > Models)'}")
    else:
        print(f"  [!!] AI Chat  -> could not add the tool: {r.get('why')}")
    if missing:
        pk = {"smartctl": "smartmontools", "vulkaninfo": "vulkan-tools", "glxinfo": "mesa-utils"}
        print(f"  [..] optional -> for disk health and graphics checks: sudo apt install {' '.join(pk[m] for m in missing)}")
    print("\nQuick check right now:\n")
    try:
        print(t_diagnose(diagnose()))
    except Exception as e:
        print(f"(check failed: {e})")
    print("\nDone. In AI Chat ask MONOLITH things like: 'check yourself', 'why is the computer slow', 'why does Beyond All Reason crash'.")
    print("If MONOLITH doesn't use the tool, reload the AI Chat page (Ctrl+Shift+R) once.")


def uninstall():
    if os.geteuid() != 0:
        sys.exit("Run with sudo.")
    subprocess.run(["systemctl", "disable", "--now", UNIT_NAME], capture_output=True)
    for p in (f"/etc/systemd/system/{UNIT_NAME}.service", TOKEN_FILE):
        try:
            os.remove(p)
        except FileNotFoundError:
            pass
    subprocess.run(["systemctl", "daemon-reload"])
    webui = find_webui()
    if webui:
        code = (f"import sqlite3,json;c=sqlite3.connect('/app/backend/data/webui.db');c.execute(\"delete from tool where id='{TOOL_ID}'\");"
                "[c.execute('update model set meta=? where id=?',(json.dumps({**m,'toolIds':[t for t in m.get('toolIds',[]) if t!='" + TOOL_ID + "']}),i)) "
                "for i,s in c.execute('select id,meta from model').fetchall() for m in [json.loads(s or '{}')] if isinstance(m,dict) and '" + TOOL_ID + "' in (m.get('toolIds') or [])];c.commit();print('ok')")
        print("Open WebUI tool removed:", out(["docker", "exec", webui, "python3", "-c", code], 30).strip())
    print(f"MONOLITH Doctor removed. {APP_PATH} and {FIX_LOG} left in place.")


def cli_fix(fid):
    if os.geteuid() != 0:
        sys.exit("Fixes need sudo:  sudo python3 " + APP_PATH + " --fix " + fid)
    diagnose() if fid not in OFFERED else None
    what, cmd = fix_allowed(fid)
    if not what:
        sys.exit("Not allowed: " + cmd)
    a = input(f"MONOLITH Doctor will {what}\n  command: {' '.join(cmd)}\nType yes to go ahead: ").strip().lower()
    if a != "yes":
        sys.exit("Nothing changed.")
    print(run_fix(fid, "terminal")["msg"])


def main():
    a = sys.argv[1:]
    if not a or a[0] in ("-h", "--help"):
        print(__doc__)
        return
    cmd = a[0]
    if cmd == "--install":
        install()
    elif cmd == "--uninstall":
        uninstall()
    elif cmd == "--serve":
        serve()
    elif cmd == "--diagnose":
        d = diagnose()
        print(json.dumps(d, indent=1, default=str) if "--json" in a else t_diagnose(d))
    elif cmd == "--crash" and len(a) > 1:
        d = c_crash(" ".join(x for x in a[1:] if x != "--json"))
        print(json.dumps(d, indent=1, default=str) if "--json" in a else t_crash(d))
    elif cmd in ("--services", "--hardware", "--network", "--models"):
        f = {"--services": (c_services, t_services), "--hardware": (c_hardware, t_hardware), "--network": (c_network, t_network), "--models": (c_models, t_models)}[cmd]
        print(f[1](f[0]()))
    elif cmd == "--logs":
        print(c_logs(a[1] if len(a) > 1 else "errors", a[2] if len(a) > 2 else 80, a[3] if len(a) > 3 else ""))
    elif cmd == "--fix" and len(a) > 1:
        cli_fix(a[1])
    elif cmd == "--register-tool":
        print(register_tool(token()))
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
