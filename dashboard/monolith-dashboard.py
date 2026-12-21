#!/usr/bin/env python3
"""MONOLITH 2.0 - the dashboard: AI chat, library, music, system, downloads, backups, logs.
MONOLITH Dashboard — localhost dashboard: system, disk pie, downloads, resume, error logs.
Install / reinstall from wherever this file lives:   sudo python3 monolith-dashboard.py --install  (installs the service copy in /opt/monolith/dashboard)
Uses port 8820, or the next free port up to 8860. Stdlib only. Runs as root (reads snap Ollama blobs)."""
VERSION = "MONOLITH 8.9 · 2026-12-20"
RELEASE = "8.9"
import socket, collections, urllib.parse, base64, zlib, stat
import os, re, glob, json, time, shutil, struct, threading, subprocess, platform, urllib.request, urllib.error
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote

def _read_conf(path="/etc/monolith/monolith.conf"):
    """Install-time settings (MONO_USER, MONO_HOME, MONO_DATA...). Environment variables win."""
    try:
        for line in open(path):
            k, eq, v = line.strip().partition("=")
            if eq and not k.startswith("#"):
                os.environ.setdefault(k.strip(), v.strip().strip('"'))
    except OSError:
        pass


_read_conf()
HOME = os.environ.get("MONO_HOME") or os.path.expanduser("~")
USER = os.environ.get("MONO_USER") or os.path.basename(HOME)
HARNESS = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "harness", "monolith-harness")


def harness_call(*args):
    """Run the harness manager as the MONOLITH user and return its JSON answer."""
    cmd = [HARNESS, *args]
    if os.geteuid() == 0:
        cmd = ["runuser", "-u", USER, "--", *cmd]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120,
                       env={**os.environ, "HOME": HOME})
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip()[-400:] or "monolith-harness failed")
    return json.loads(r.stdout or "{}")


MODELS_TOOL = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "tools", "monolith-models")
REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
MODELS_LOCK = threading.Lock()


def models_query(*args, timeout=120):
    """Run the model manager as the MONOLITH user and return its JSON answer (errors come back as {"error"})."""
    cmd = [MODELS_TOOL, *args]
    if os.geteuid() == 0:
        cmd = ["runuser", "-u", USER, "--", *cmd]
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout,
                           env={**os.environ, "HOME": HOME, "MONO_HOME": HOME, "MONO_DATA": DATA})
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"error": str(e)}
    if r.returncode:
        return {"error": (r.stderr or r.stdout).strip().splitlines()[-1][:300] if (r.stderr or r.stdout).strip() else "monolith-models failed"}
    try:
        return json.loads(r.stdout or "{}")
    except ValueError:
        return {"error": "monolith-models gave no answer"}


def models_state():
    st = dict(cached("models_state", 2, lambda: models_query("state", timeout=60)))

    def har():
        try:
            hs = harness_call("state")
            return {"chat": hs.get("chat"), "dsh_installed": hs.get("installed")}
        except Exception:
            return {"chat": chat_mode(), "dsh_installed": False}
    st["harness"] = cached("models_harness", 15, har)
    return st


def models_act(body):
    act = str(body.get("act", ""))
    slot = str(body.get("slot", ""))
    if act in ("assign", "load", "unload") and slot not in ("low", "medium", "high", "ultra", "uncensored", "apocalypse"):
        return {"msg": "unknown slot"}
    if act == "assign":
        path = str(body.get("path", ""))
        if path != "none" and not (path.startswith("/") and path.endswith(".gguf") and "\n" not in path):
            return {"msg": "pick an installed model"}
        with MODELS_LOCK:
            r = models_query("assign", slot, path, timeout=180)
        _TTL.pop("models_state", None)
        if r.get("error"):
            return {"msg": "could not set it: " + r["error"]}
        return {"msg": "%s %s · brain %s" % (slot.upper(), "cleared" if path == "none" else "set", r.get("brain", ""))}
    if act in ("load", "unload"):
        r = models_query(act, slot, timeout=60)
        return {"msg": ("%s %s" % (slot.upper(), "loading" if act == "load" else "unloaded")) if r.get("success") else
                "the brain said no: %s" % (r.get("error") or (r.get("message") or r))}
    if act == "download":
        repo, quant = str(body.get("repo", "")), str(body.get("quant", ""))
        if not REPO_RE.fullmatch(repo) or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", quant):
            return {"msg": "bad repo or size"}
        r = models_query("download", repo, quant, timeout=120)
        if r.get("error"):
            return {"msg": "could not start: " + r["error"]}
        return {"ok": True, "msg": "⬇ downloading %s %s (%.1f GB)" % (repo, quant, (r.get("total") or 0) / 1e9)}
    if act in ("stop", "resume", "remove"):
        jid = str(body.get("id", ""))
        if not re.fullmatch(r"[0-9]{1,12}-[A-Za-z0-9-]{1,80}|hf-[0-9a-f]{16}", jid):
            return {"msg": "unknown download"}
        r = models_query(act, jid, timeout=60)
        _TTL.pop("models_state", None)
        return {"msg": r.get("error") or r.get("msg") or "done"}
    if act == "delete":
        path = str(body.get("path", ""))
        if not (path.startswith("/") and path.endswith(".gguf") and "\n" not in path):
            return {"msg": "pick an installed model"}
        with MODELS_LOCK:
            r = models_query("delete", path, timeout=120)
        _TTL.pop("models_state", None)
        return {"msg": r.get("error") or r.get("msg")}
    return {"msg": "unknown action"}


ADDONS_TOOL = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "tools", "monolith-addons")
ADDONS_LOCK = threading.Lock()


def addons_call(*args, timeout=60):
    """The add-ons manager runs as root (Docker, services); it installs and runs Hermes as the MONOLITH user."""
    cmd = [ADDONS_TOOL, *args] if os.geteuid() == 0 else ["sudo", "-n", ADDONS_TOOL, *args]
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout,
                           env={**os.environ, "MONO_USER": USER, "MONO_HOME": HOME})
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"error": str(e), "msg": "add-ons: %s" % e}
    if r.returncode:
        err = (r.stderr or r.stdout).strip().splitlines()
        return {"error": err[-1] if err else "failed", "msg": err[-1] if err else "failed"}
    try:
        return json.loads(r.stdout or "{}")
    except ValueError:
        return {"error": "no answer"}


def harness_state():
    try:
        st = harness_call("state")
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
        return {"installed": False, "enabled": False, "plugins": [], "service": "missing", "error": str(e), "dsh_version": "?"}
    r = subprocess.run(["systemctl", "is-active", "monolith-harness"], stdout=subprocess.PIPE, text=True)
    st["service"] = r.stdout.strip() or "unknown"
    try:
        _us = json.load(open(os.path.join(DATA, "state", "update-settings.json")))
        st["harness_nightly"] = bool(_us.get("harness_nightly", True))
        st["webui_nightly"] = bool(_us.get("webui_nightly", True))
    except (OSError, ValueError):
        st["harness_nightly"] = True
        st["webui_nightly"] = True
    hu = st.get("updates") or {}
    if time.time() - (hu.get("checked") or 0) > 6 * 3600 and time.time() - UPDATE_KICK.get("h", 0) > 900:
        UPDATE_KICK["h"] = time.time()   # look for harness updates on its own every 6 hours
        subprocess.Popen(harness_cmd("updates"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                         env={**os.environ, "HOME": HOME})
    return st


def harness_set(body):
    ident, on = str(body.get("id", "")), bool(body.get("on"))
    if not re.fullmatch(r"[a-z]{2,20}", ident) and not re.fullmatch(r"(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*", ident):
        return {"msg": "unknown switch"}
    try:
        harness_call("set", ident, "on" if on else "off")
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
        return {"msg": "could not change it: %s" % e}
    if ident == "harness":
        subprocess.run(["systemctl", "enable" if on else "disable", "--now", "--no-block", "monolith-harness"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        return {"msg": "Harness " + ("starting (about 30 seconds)" if on else "switched off")}
    subprocess.run(["systemctl", "try-restart", "--no-block", "monolith-harness"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    return {"msg": ("switched on" if on else "switched off") + ". DSH is restarting (about 30 seconds)"}


def harness_url():
    try:
        return open(os.path.join(DATA, "state", "harness", "url"), encoding="utf-8").read().strip()
    except OSError:
        return ""


BRAIN = {"state": None, "info": None, "info_at": 0}


def _brain_env():
    """The brain's settings: ~/.config/monolith/monolith.env, then the active model profile on top."""
    cfg = os.path.join(HOME, ".config", "monolith")
    env = {}
    paths = [os.path.join(cfg, "monolith.env")]
    try:
        prof = open(os.path.join(cfg, "active-profile"), encoding="utf-8").read().strip()
        if prof:
            paths.append(os.path.join(cfg, "models", prof if prof.endswith(".env") else prof + ".env"))
    except OSError:
        pass
    for path in paths:
        try:
            for line in open(path, encoding="utf-8"):
                m = re.match(r'\s*(?:export\s+)?([A-Z_][A-Z0-9_]*)=(.*)$', line)
                if m:
                    env[m.group(1)] = m.group(2).strip().strip('"').strip("'")
        except OSError:
            pass
    return env


def brain_info():
    if BRAIN["info"] and time.time() - BRAIN["info_at"] < 60:
        return BRAIN["info"]
    env = _brain_env()
    model = env.get("MONOLITH_MODEL", "").replace("$HOME", HOME)
    try:  # slot mode: the default is the strongest filled slot
        sl = json.load(open(os.path.join(HOME, ".config", "monolith", "slots.json")))
        top = next((sl[k] for k in ("ultra", "high", "medium", "low") if sl.get(k)), None)
        if top:
            model = top
    except (OSError, ValueError, AttributeError):
        pass
    size = 0
    try:
        files = sorted(glob.glob(os.path.join(model, "**", "*.gguf"), recursive=True)) if os.path.isdir(model) else [model]
        if files and re.search(r"-0+1-of-\d+\.gguf$", files[0]):
            files = glob.glob(re.sub(r"-0+1-of-(\d+)\.gguf$", r"-*-of-\1.gguf", files[0]))
        size = sum(os.path.getsize(f) for f in files if os.path.exists(f))
    except OSError:
        pass
    gpu = ""
    try:
        gpu = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"], capture_output=True,
                             text=True, timeout=5).stdout.strip().replace("\n", " + ")
    except (OSError, subprocess.TimeoutExpired):
        pass
    extra = env.get("MONOLITH_EXTRA_ARGS", "")
    BRAIN["info"] = {"model": os.path.basename(model.rstrip("/")) or "?", "alias": env.get("MONOLITH_ALIAS", "brain"),
                     "ctx": env.get("MONOLITH_CTX", "?") if (env.get("MONOLITH_CTX") or "").isdigit() else "auto (fits free memory)", "size_gb": round(size / 1e9, 1), "gpu": gpu,
                     "experts_in_ram": "--n-cpu-moe" in extra or "-ot" in extra, "mtp": "draft-mtp" in extra}
    BRAIN["info_at"] = time.time()
    return BRAIN["info"]


def brain_state():
    base = (os.environ.get("MONOLITH_BRAIN_URL") or "http://127.0.0.1:18080").rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    try:
        with urllib.request.urlopen(base + "/health", timeout=1.5) as r:
            state = "ok" if r.status == 200 else "loading"
    except urllib.error.HTTPError as e:
        state = "loading" if e.code == 503 else "down"
    except (OSError, ValueError):
        state = "down"
    if state == "ok":  # slot mode: the router answers at once; the default model may still be loading
        try:
            with urllib.request.urlopen(base + "/models", timeout=2) as r:
                ms = json.load(r).get("data") or []
            sts = [(m.get("status") or {}).get("value") for m in ms if isinstance(m.get("status"), dict)]
            if "loading" in sts:
                state = "loading"
        except (OSError, ValueError, AttributeError):
            pass
    elapsed = None
    try:
        mono = int(subprocess.run(["systemctl", "show", "-p", "ExecMainStartTimestampMonotonic", "--value", "monolith-brain"],
                                  capture_output=True, text=True, timeout=5).stdout.strip() or 0)
        if mono:
            elapsed = float(open("/proc/uptime").read().split()[0]) - mono / 1e6
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    hist_path = os.path.join(DATA, "state", "brain-loads.json")
    try:
        hist = json.load(open(hist_path))
    except (OSError, ValueError):
        hist = []
    if BRAIN["state"] in ("loading", "down") and state == "ok" and elapsed and 5 < elapsed < 1800:
        hist = (hist + [round(elapsed, 1)])[-6:]  # learn how long a load takes on this machine
        try:
            with open(hist_path + ".tmp", "w") as f:
                json.dump(hist, f)
            os.replace(hist_path + ".tmp", hist_path)
        except OSError:
            pass
    if state == "ok" and not BRAIN.get("n_ctx"):
        try:
            with urllib.request.urlopen(base + "/props", timeout=2) as r:
                p = json.load(r)
            if p.get("role") == "router":
                with urllib.request.urlopen(base + "/props?autoload=false&model=" + quote(brain_info().get("alias") or "qwen4"), timeout=2) as r:
                    p = json.load(r)
            BRAIN["n_ctx"] = (p.get("default_generation_settings") or {}).get("n_ctx") or p.get("n_ctx")
        except (OSError, ValueError):
            pass
    if state != "ok":
        BRAIN["n_ctx"] = None
    BRAIN["state"] = state
    expect = round(sum(hist) / len(hist), 1) if hist else 90
    return {"state": state, "elapsed": round(elapsed, 1) if elapsed is not None else None, "expect": expect,
            "learned": bool(hist), **brain_info(), **({"ctx": BRAIN["n_ctx"]} if BRAIN.get("n_ctx") else {})}


UPDATER = "/usr/local/sbin/monolith-update"


def update_status():
    st_dir = os.path.join(DATA, "state")
    try:
        with open(os.path.join(st_dir, "update.json"), encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {"state": "unknown", "message": "not checked yet"}
    try:
        with open(os.path.join(st_dir, "update-settings.json"), encoding="utf-8") as f:
            st["nightly"] = bool(json.load(f).get("nightly", True))
    except (OSError, ValueError):
        st["nightly"] = True
    st["at_time"] = os.environ.get("MONOLITH_UPDATE_AT", "06:47")
    # look again every 6 hours on its own (a quick git fetch)
    if st.get("state") != "updating" and time.time() - st.get("checked", 0) > 6 * 3600 and os.path.exists(UPDATER) \
            and time.time() - UPDATE_KICK["at"] > 600:
        UPDATE_KICK["at"] = time.time()
        subprocess.Popen([UPDATER, "check"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return st


UPDATE_KICK = {"at": 0}


def update_action(u, body):
    if not os.path.exists(UPDATER):
        return {"msg": "the updater is not installed yet: run ./install.sh once"}
    if u == "/update/check":
        r = subprocess.run([UPDATER, "check"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)
        st = update_status()
        return {"msg": st.get("message", r.stderr[-200:])}
    if u == "/update/apply":
        r = subprocess.run(["systemd-run", "--unit=monolith-update-now", "--collect", "--quiet", UPDATER, "apply"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
        return {"msg": "Updating MONOLITH… the page reloads by itself when it's done" if r.returncode == 0 else
                "an update is already running" if "already" in r.stderr else "could not start: " + r.stderr[-200:]}
    if u == "/update/settings":
        path = os.path.join(DATA, "state", "update-settings.json")
        try:
            cur = json.load(open(path, encoding="utf-8"))
        except (OSError, ValueError):
            cur = {}
        for k in ("nightly", "harness_nightly", "webui_nightly", "everything_nightly"):
            if k in body:
                cur[k] = bool(body[k])
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(cur, f)
        os.replace(path + ".tmp", path)
        return {"msg": "saved"}
    return {"msg": "unknown"}


def chat_mode():
    """Which app the MONOLITH chat tab shows: "dsh" (DeepSeek Harness) or "openwebui". Only that one runs."""
    try:
        with open(os.path.join(DATA, "state", "harness", "state.json"), encoding="utf-8") as f:
            m = json.load(f).get("chat")
    except (OSError, ValueError):
        m = None
    return m if m in ("dsh", "openwebui") else "openwebui"


def chat_url():
    return "/harness/open" if chat_mode() == "dsh" else AI_URL


def owui_container():
    item = next((i["name"] for i in ADDONS.get("items", []) if i["kind"] == "docker" and "open-webui" in (i.get("version") or "") + i["name"]), None)
    if item:
        return item
    try:
        out = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}} {{.Image}}"], capture_output=True, text=True, timeout=15).stdout
        return next((l.split()[0] for l in out.splitlines() if "open-webui" in l), "open-webui")
    except (OSError, subprocess.TimeoutExpired):
        return "open-webui"


def chat_switch(body):
    which = body.get("which")
    if which not in ("dsh", "openwebui"):
        return {"msg": "pick dsh or openwebui"}
    r = subprocess.run(harness_cmd("chat", which), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30,
                       env={**os.environ, "HOME": HOME})
    if r.returncode:
        return {"msg": "could not switch: " + (r.stderr or r.stdout).strip()[-300:]}
    owui = owui_container()

    def q(cmd):
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)

    def work():
        if which == "dsh":
            q(["systemctl", "enable", "--now", "monolith-harness"])
            q(["docker", "update", "--restart=no", owui])   # stays off after a reboot too
            q(["docker", "stop", owui])
        else:
            q(["docker", "update", "--restart=unless-stopped", owui])
            q(["docker", "start", owui])
            q(["systemctl", "disable", "--now", "monolith-harness"])
            time.sleep(20)   # MONOLITH Hands (terminal, files, git, web, memory) stays linked to the MONOLITH models
            agent = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "agent", "monolith-agent.py")
            if os.path.exists(agent):
                subprocess.run(["python3", agent, "link"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=240,
                               env={**os.environ, "HOME": HOME, "MONO_DATA": DATA})
    threading.Thread(target=work, daemon=True).start()
    return {"msg": "Switching the chat to " + ("DeepSeek Harness" if which == "dsh" else "Open WebUI") +
            ". The other one stops. Give it about 30 seconds.", "chat": which}


# ---------------------------------------------------------------- 4.5: MONOLITH Hands (every agent, every harness)
PREFIX_DIR = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
HANDS_FILE = os.path.join(HOME, ".config", "monolith", "hands.json")
HANDS_KEYS = ("read", "write", "edit", "move", "delete", "commands", "browser", "studio")
VIZ_NAMES = re.findall(r"vzReg\(\{name:'([^']+)'", open(__file__, encoding="utf-8").read())


def approvals_file():
    return os.path.join(DATA, "state", "approvals.json")


def hands_perms():
    try:
        out = subprocess.run(["python3", os.path.join(PREFIX_DIR, "agent", "monolith-agent.py"), "call", "hands_rules", "{}"],
                             capture_output=True, text=True, timeout=20, env={**os.environ, "HOME": HOME, "MONO_DATA": DATA})
    except Exception:
        out = None
    p = {}
    try:
        p = json.load(open(HANDS_FILE))
    except (OSError, ValueError):
        pass
    txt = out.stdout if out else ""
    for line in txt.splitlines():
        k, _, v = line.partition(": ")
        if k in HANDS_KEYS and k not in p:
            p[k] = v.strip()
        if line.startswith("commands that run at once") and "allow_commands" not in p:
            p["allow_commands"] = [c.strip() for c in line.split(":", 1)[1].split(",") if c.strip()]
    return p


def hands_waiting():
    try:
        items = json.load(open(approvals_file()))
    except (OSError, ValueError):
        items = []
    return [{k: i.get(k) for k in ("id", "title", "command", "reasons", "created")} for i in items if i.get("state") == "waiting"]


def hands_state():
    def up(url):
        try:
            with urllib.request.urlopen(url, timeout=3) as r:
                return json.load(r)
        except Exception:
            return None
    b = up("http://127.0.0.1:8835/health")
    return {"perms": hands_perms(), "waiting": hands_waiting(), "agent": bool(up("http://127.0.0.1:8832/health")),
            "browser": (b or {}).get("mode") if b else None, "memory": bool(up("http://127.0.0.1:8834/health"))}


def hands_set(body):
    try:
        cur = json.load(open(HANDS_FILE))
    except (OSError, ValueError):
        cur = {}
    for k in HANDS_KEYS:
        if body.get(k) in ("allow", "ask", "off"):
            cur[k] = body[k]
    if isinstance(body.get("allow_commands"), list):
        cur["allow_commands"] = [str(c).strip()[:120] for c in body["allow_commands"] if str(c).strip()][:300]
    os.makedirs(os.path.dirname(HANDS_FILE), exist_ok=True)
    save_json(HANDS_FILE, cur, indent=1)
    give_to_user(HANDS_FILE)
    return {"msg": "Hands permissions saved", "perms": hands_perms()}


def hands_approve(body):
    aid, ok = str(body.get("id", ""))[:20], bool(body.get("ok"))
    try:
        req = urllib.request.Request("http://127.0.0.1:8831/selfdev/approve", method="POST", data=json.dumps({"id": aid, "ok": ok}).encode(),
                                     headers={"Content-Type": "application/json", "Origin": "http://127.0.0.1:8820"})
        with urllib.request.urlopen(req, timeout=900) as r:
            out = json.load(r).get("result", "")
    except Exception as e:
        return {"msg": f"could not reach the approval service: {e}"}
    if ok and body.get("always"):  # approve and allow this kind of command from now on
        it = next((i for i in (json.load(open(approvals_file())) if os.path.exists(approvals_file()) else []) if i.get("id") == aid), {})
        first = " ".join((it.get("command") or "").split()[:1])
        if first and not first.startswith("/") and first not in ("sudo", "rm", "bash", "sh", "python3", "curl"):
            p = hands_perms()
            hands_set({"allow_commands": list(dict.fromkeys((p.get("allow_commands") or []) + [first]))})
            out += f"\n(from now on '{first}' runs without asking)"
    return {"msg": ("Approved. " if ok else "Rejected. ") + str(out)[:400]}


def _agent_as_user(tool, args):
    cmd = ["python3", os.path.join(PREFIX_DIR, "agent", "monolith-agent.py"), "call", tool, json.dumps(args)]
    if os.geteuid() == 0:
        cmd = ["runuser", "-u", USER, "--", "env", f"HOME={HOME}", f"MONO_DATA={DATA}", *cmd]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=60).stdout.strip()
    except Exception as e:
        return f"could not run Hands: {e}"


def skills_state():
    out, seen = [], set()
    for d in (".agents/skills", ".dsh/skills", ".hermes/skills", ".claude/skills"):
        for f in sorted(glob.glob(os.path.join(HOME, d, "*", "SKILL.md"))):
            name = os.path.basename(os.path.dirname(f))
            if name in seen:
                continue
            seen.add(name)
            try:
                head = open(f, encoding="utf-8", errors="replace").read(6000)
            except OSError:
                continue
            g = lambda k: (re.search(r"^\s*%s:\s*(.+)$" % k, head, re.M) or [None, ""])[1].strip().strip('"')
            out.append({"name": name, "description": g("description")[:400], "version": g("version") or "1.0", "home": d,
                        "builtin": name in ("monolith-memory", "monolith-hands", "monolith-swarm", "how-to-make-a-skill")})
    try:
        cands = json.load(open(os.path.join(DATA, "state", "agent", "skill-candidates.json")))
    except (OSError, ValueError):
        cands = {}
    sugg = sorted([c for c in cands.values() if c.get("status") in ("pending", "approved")], key=lambda c: -c.get("count", 0))
    return {"skills": out, "suggestions": sugg[:20]}


def skills_answer(body):
    cid, ans = str(body.get("id", ""))[:12], str(body.get("answer", ""))[:12]
    r = _agent_as_user("skill_answer", {"id": cid, "answer": ans})
    if ans.startswith("y"):
        r = "Approved: the next agent session makes this skill (memory_boot tells it). Or say 'make that skill' in any chat."
    return {"msg": r.splitlines()[0][:300] if r else "done"}


def hands_info():
    try:
        viz = json.load(open(VIZ_FILE)).get("name")
    except (OSError, ValueError):
        viz = None
    return {"tabs": NEEDLE_TABS, "stations": {s["id"]: s["name"] for s in STATIONS}, "themes": {k: v["label"] for k, v in THEMES.items()},
            "visualizers": VIZ_NAMES, "visualizer_now": viz, "readings": NEEDLE_STATS,
            "page_open": time.time() - NEEDLE_PAGE["seen"] < 6, "approvals_waiting": len(hands_waiting()),
            "how": "monolith_do(action, value): open_tab, play_station, pause_music, next_song, set_volume, set_theme, set_visualizer, get_stat; library_search for the offline books"}


def hands_do(body):
    act, val = str(body.get("action", "")), str(body.get("value", "")).strip()
    args = {"open_tab": lambda: {"tab": val}, "play_station": lambda: {"station": val} if val else {}, "pause_music": dict, "next_song": dict,
            "set_volume": lambda: {"level": max(0, min(100, int(float(val or 50))))}, "set_theme": lambda: {"theme": val},
            "set_visualizer": lambda: {"name": next((v for v in VIZ_NAMES if v.lower() == val.lower()), val)},
            "get_stat": lambda: {"metric": val or "cpu"}}.get(act)
    if not args:
        return {"msg": "unknown action; try " + ", ".join(["open_tab", "play_station", "pause_music", "next_song", "set_volume", "set_theme", "set_visualizer", "get_stat"])}
    a = args()
    if act == "open_tab" and val not in NEEDLE_TABS:
        return {"msg": "tabs: " + ", ".join(NEEDLE_TABS)}
    if act == "play_station" and val and val not in {s["id"] for s in STATIONS}:
        return {"msg": "stations: " + ", ".join(s["id"] for s in STATIONS)}
    if act == "set_theme" and val not in THEMES:
        return {"msg": "themes: " + ", ".join(THEMES)}
    if act == "set_visualizer" and a["name"] not in VIZ_NAMES:
        return {"msg": "visualizers: " + ", ".join(VIZ_NAMES)}
    msgs = needle_run([{"name": act, "arguments": a}])
    LOG.info("ACTION hands %s %r -> %s", act, val, msgs)
    return {"msg": " · ".join(m for m in msgs if m) or "done"}



# ---------------------------------------------------------------- 4.9: the swarm (named workers + @verifier)
SWARM_TOOL = os.path.join(PREFIX_DIR, "tools", "monolith-swarm")


def swarm_call(*args, timeout=60):
    cmd = ["python3", SWARM_TOOL, *args]
    if os.geteuid() == 0:
        cmd = ["runuser", "-u", USER, "--", *cmd]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout,
                       env={**os.environ, "HOME": HOME, "MONO_DATA": DATA})
    try:
        return json.loads(r.stdout or "null")
    except ValueError:
        return {"error": (r.stderr or r.stdout).strip()[-400:]}


def swarm_state(rid=""):
    if rid:
        return swarm_call("status", re.sub(r"[^\w-]", "", rid)[:40])
    return {"runs": swarm_call("status") or []}


def swarm_start_ui(body):
    goal = str(body.get("goal", "")).strip()[:3000]
    if not goal:
        return {"msg": "give the swarm a job"}
    r = swarm_call("start", goal)
    return {"msg": f"Swarm started ({r.get('id')}). Workers run on your brain, then @verifier checks them." if isinstance(r, dict) and r.get("id") else f"could not start: {r}", "id": (r or {}).get("id") if isinstance(r, dict) else None}



def engines_call(method, path, body=None, timeout=30):
    try:
        req = urllib.request.Request("http://127.0.0.1:8836" + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return {"msg": json.load(e).get("error", {}).get("message", "failed")}
        except Exception:
            return {"msg": "HTTP %s" % e.code}
    except Exception as e:
        return {"msg": "the engines service is not answering (%s)" % e, "down": True}


def studio_draw(body):
    prompt = str(body.get("prompt", "")).strip()[:2000]
    if not prompt:
        return {"msg": "describe the picture"}
    cmd = ["python3", os.path.join(PREFIX_DIR, "agent", "monolith-agent.py"), "call", "draw_image", json.dumps({"prompt": prompt})]
    if os.geteuid() == 0:
        cmd = ["runuser", "-u", USER, "--", *cmd]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=1900, env={**os.environ, "HOME": HOME, "MONO_DATA": DATA})
    out = (r.stdout or r.stderr).strip()
    return {"msg": out[:600], "ok": out.startswith("drew")}



# ---------------------------------------------------------------- 6.6: the base prompt every model and harness gets first
def prompt_files():
    return os.path.join(HOME, ".config", "monolith", "base-prompt.md"), os.path.join(PREFIX_DIR, "prompts", "base.md")


def prompt_state():
    mine, ship = prompt_files()
    for f, custom in ((mine, True), (ship, False)):
        try:
            t = open(f, encoding="utf-8").read()
            if t.strip():
                return {"text": t, "custom": custom}
        except OSError:
            pass
    return {"text": "", "custom": False}


def prompt_set(body):
    mine, _ = prompt_files()
    if body.get("reset"):
        try:
            os.remove(mine)
        except OSError:
            pass
    else:
        text = str(body.get("text", "")).strip()
        if len(text) < 20:
            return {"msg": "that is too short to be a base prompt"}
        os.makedirs(os.path.dirname(mine), exist_ok=True)
        with open(mine, "w", encoding="utf-8") as f:
            f.write(text[:20000] + "\n")
        give_to_user(mine)

    def apply():  # DSH + shared AGENTS.md, Hermes, then Open WebUI's MONOLITH models
        env = {**os.environ, "MONO_USER": USER, "MONO_HOME": HOME, "HOME": HOME, "MONO_DATA": DATA}
        subprocess.run([os.path.join(PREFIX_DIR, "tools", "monolith-memory"), "setup"], capture_output=True, timeout=300, env=env)
        subprocess.run(["python3", os.path.join(PREFIX_DIR, "agent", "monolith-agent.py"), "link"], capture_output=True, timeout=300, env=env)
    threading.Thread(target=apply, daemon=True).start()
    return {"msg": "Base prompt saved. Every harness gets it from its next new conversation (Open WebUI restarts in a moment)."}


# ---- extension store (catalog built nightly by monolith-harness catalog)
HSTORE = {"mtime": 0, "data": None, "readme": {}}
H_NAME_RE = re.compile(r"^(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*$")


def h_dir():
    return os.path.join(DATA, "state", "harness")


def harness_cmd(*args):
    cmd = [HARNESS, *args]
    return ["runuser", "-u", USER, "--", *cmd] if os.geteuid() == 0 else cmd


def _hjson(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def store_data():
    path = os.path.join(h_dir(), "catalog.json")
    try:
        m = os.path.getmtime(path)
    except OSError:
        return None
    if m != HSTORE["mtime"]:
        HSTORE["data"], HSTORE["mtime"] = _hjson(path, None), m
    return HSTORE["data"]


def store_refresh(force=False):
    meta = _hjson(os.path.join(h_dir(), "catalog.json.meta"), {})
    if meta.get("status") == "refreshing" and time.time() - meta.get("started", 0) < 3600:
        return False
    d = store_data()
    if not force and d and time.time() - HSTORE["mtime"] < 86400:
        return False
    subprocess.Popen(harness_cmd("catalog"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, env={**os.environ, "HOME": HOME})
    return True


def store_installed():
    st = _hjson(os.path.join(h_dir(), "state.json"), {})
    names = set((st.get("extras") or {}).keys())
    builtin = _hjson(os.path.join(os.path.dirname(HARNESS), "plugins.json"), {}).get("plugins", [])
    names |= {p["package"] for p in builtin}
    return names


def harness_store(q):
    d = store_data()
    store_refresh()
    meta = _hjson(os.path.join(h_dir(), "catalog.json.meta"), {})
    if not d:
        return {"meta": meta or {"status": "refreshing"}, "items": None}
    meta = {**meta, "dsh": d.get("dsh"), "count": d.get("count"), "counts": d.get("counts"), "updated": d.get("updated")}
    show = q.get("show", ["compatible"])[0]
    allow = {"compatible": ("yes", "warn"), "untested": ("yes", "warn", "untested")}.get(show)
    words = [w for w in q.get("q", [""])[0].lower().split() if w][:8]
    cat = q.get("cat", [""])[0]
    inst, votes = store_installed(), _hjson(os.path.join(h_dir(), "ratings.json"), {})
    pool, cats = [], collections.Counter()
    for it in d.get("items", []):
        if allow and (it["compat"] not in allow or it.get("banned")):
            continue
        if words:
            hay = (it["name"] + " " + it["title"] + " " + it.get("desc", "") + " " + it.get("desc_other", "") + " " +
                   " ".join(it.get("tags", []))).lower()
            if not all(w in hay for w in words):
                continue
        cats[it.get("cat") or "other"] += 1
        if cat and (it.get("cat") or "other") != cat:
            continue
        pool.append(it)
    sort = q.get("sort", ["stars"])[0]
    if sort == "new":
        pool.sort(key=lambda i: i.get("pushed") or "", reverse=True)
    elif sort == "name":
        pool.sort(key=lambda i: i["title"].lower())
    page = max(0, min(400, int(q.get("page", ["0"])[0] or 0)))
    chunk = pool[page * 48:(page + 1) * 48]
    out = []
    for it in chunk:
        v = votes.get(it["name"]) or {}
        out.append({**it, "installed": it["name"] in inst, "vote": v.get("vote", 0)})
    return {"meta": meta, "total": len(pool), "more": (page + 1) * 48 < len(pool), "items": out,
            "cats": [{"cat": k, "count": n} for k, n in cats.most_common(18)]}


def _hfetch(url, limit=400000):
    req = urllib.request.Request(url, headers={"User-Agent": "monolith"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read(limit).decode("utf-8", "replace")


def harness_detail(name):
    if not H_NAME_RE.match(name or ""):
        return {}
    d = store_data() or {}
    it = next((i for i in d.get("items", []) if i["name"] == name), {})
    vote = _hjson(os.path.join(h_dir(), "ratings.json"), {}).get(name, {})
    if name not in HSTORE["readme"]:
        ver, repo, text = it.get("version") or "latest", it.get("repo") or "", ""
        urls = ["https://cdn.jsdelivr.net/npm/%s@%s/%s" % (name, ver, f) for f in ("README.en.md", "README.md", "readme.md", "Readme.md")]
        if re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            urls += ["https://raw.githubusercontent.com/%s/HEAD/README.md" % repo]
        for u in urls:
            try:
                text = _hfetch(u)
                if text.strip():
                    break
            except (OSError, ValueError):
                continue
        imgs = []
        for src in re.findall(r'!\[[^\]]*\]\(\s*<?([^)\s>]+)', text) + re.findall(r'<img[^>]+src=["\']([^"\']+)', text, flags=re.I):
            low = src.lower()
            if any(b in low for b in ("shields.io", "badge", "codecov", "travis", "github.com/actions", "badgen", ".svg", "star-history")):
                continue
            if src.startswith("//"):
                src = "https:" + src
            elif not src.startswith("http"):
                if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
                    continue
                src = "https://raw.githubusercontent.com/%s/HEAD/%s" % (repo, src.lstrip("./"))
            if src.startswith("https://") and src not in imgs:
                imgs.append(src)
            if len(imgs) >= 6:
                break
        if len(HSTORE["readme"]) > 300:
            HSTORE["readme"].clear()
        HSTORE["readme"][name] = {"readme": text[:60000], "images": imgs}
    return {**HSTORE["readme"][name], "vote": vote}


def harness_ext(body):
    action, name = str(body.get("action", "")), str(body.get("name", ""))
    if action == "refresh":
        return {"msg": "Reading all the plugin directories again (2 to 4 minutes)" if store_refresh(True) else "Already refreshing"}
    if not H_NAME_RE.match(name):
        return {"msg": "not a valid extension name"}
    if action == "rate":
        vote = body.get("vote") if body.get("vote") in ("up", "down", "clear") else "clear"
        subprocess.run(harness_cmd("rate", name, vote, str(body.get("note", ""))[:500]), timeout=30,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={**os.environ, "HOME": HOME})
        return {"msg": "saved"}
    if action not in ("add", "remove"):
        return {"msg": "unknown action"}
    it = next((i for i in (store_data() or {}).get("items", []) if i["name"] == name), {})
    if action == "add" and it.get("risk") and not body.get("confirm"):
        return {"msg": "needs your OK", "need_confirm": it["risk"]}
    spec = "%s@%s" % (name, it["version"]) if action == "add" and it.get("version") else name

    def work():
        subprocess.run(harness_cmd(action, spec), timeout=1800, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       env={**os.environ, "HOME": HOME})
        subprocess.run(["systemctl", "try-restart", "--no-block", "monolith-harness"], timeout=30,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    threading.Thread(target=work, daemon=True).start()
    return {"msg": ("Installing %s. DSH restarts by itself when it's done." if action == "add" else "Removing %s.") % (it.get("title") or name)}
PORT = int(os.environ.get("MONO_PORT", "8820"))
PORT_FILE = "/run/monolith-dashboard.port"
DATA = os.environ.get("MONO_DATA", f"{HOME}/monolith")   # ONE home for everything MONOLITH owns
KIWIX, SHELF = f"{DATA}/kiwix", f"{DATA}/kiwix/library"
BOOKS = f"{DATA}/books"
BACKUP, GUTEN = f"{DATA}/models/backup", f"{BOOKS}/gutenberg"
MEDIA, MAPS, BACKUPS = f"{DATA}/media", f"{DATA}/maps", f"{DATA}/backups"
OLLAMA = "http://127.0.0.1:11434"
OLLAMA_MODELS = os.environ.get("OLLAMA_MODELS", f"{DATA}/models/ollama")
OLLAMA_DIRS = [f"{OLLAMA_MODELS}/blobs"]
STATE_DIR = os.environ.get("MONO_STATE", f"{DATA}/state")
LOG_DIR = os.environ.get("MONO_LOGS", f"{DATA}/logs")
LIBRARY_URL = os.environ.get("MONO_LIBRARY_URL", "http://localhost:8890")
AI_URL = os.environ.get("MONO_AI_URL", "http://localhost:8080")
for d in (STATE_DIR, LOG_DIR):
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
PULLS_FILE = f"{STATE_DIR}/pulls.json"
IGNORE_FILE = f"{LOG_DIR}/dismissed.txt"
ERRLOG = f"{LOG_DIR}/download-errors.log"

import logging, logging.handlers, traceback
LOG = logging.getLogger("dash")
LOG.setLevel(logging.DEBUG)
try:
    _h = logging.handlers.RotatingFileHandler(f"{LOG_DIR}/dashboard.log", maxBytes=5_000_000, backupCount=5)
    _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s [%(threadName)s] %(message)s"))
    LOG.addHandler(_h)
except Exception as e:
    print("cannot open log file:", e, flush=True)
_c = logging.StreamHandler(); _c.setLevel(logging.WARNING); LOG.addHandler(_c)


def _desktop_user():
    import pwd
    account = pwd.getpwnam(USER)
    return account.pw_uid, account.pw_gid, account.pw_dir


def _desktop_own_fd(fd):
    if os.geteuid() == 0:
        uid, gid, _ = _desktop_user()
        os.fchown(fd, uid, gid)


@contextmanager
def _desktop_dir(path, *, create=False, restore_owner=False, mode=0o755):
    """Open directories below HOME by descriptor. Symlinks cannot redirect the walk."""
    parts = os.path.relpath(path, HOME).split(os.sep)
    if ".." in parts:
        raise PermissionError("directory is outside the configured home")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        fd = os.open(HOME, flags)
        stack.callback(os.close, fd)
        for part in parts:
            if part == ".":
                continue
            created = False
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(part, mode, dir_fd=fd)
                    created = True
                except FileExistsError:
                    pass
                child = os.open(part, flags, dir_fd=fd)
            stack.callback(os.close, child)
            if created or (restore_owner and os.geteuid() == 0 and os.fstat(child).st_uid == 0):
                _desktop_own_fd(child)
            fd = child
        yield fd


def give_to_user(path):
    """Files are written as root; hand them to the user so he can read/delete them."""
    if os.geteuid() != 0:
        return
    try:
        uid, gid, _ = _desktop_user()
        os.chown(path, uid, gid, follow_symlinks=False)
    except (OSError, KeyError):
        pass


_TTL = {}


def cached(key, ttl, fn):
    """Remember fn() for ttl seconds — for things that are expensive to ask every second (pgrep, big globs)."""
    hit = _TTL.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    v = fn(); _TTL[key] = (time.time(), v)
    return v


def port_up(url):
    """True when something answers on the URL's port (cheap TCP connect, no HTTP)."""
    p = urlparse(url)
    try:
        with socket.create_connection((p.hostname or "127.0.0.1", p.port or 80), timeout=0.4):
            return True
    except OSError:
        return False


def save_json(path, obj, **kw):
    """Write JSON to a temp file and swap it in, so a crash or power cut can't leave a half-written file."""
    tmp = f"{path}.tmp-{os.urandom(12).hex()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, **kw)
            f.flush(); os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except Exception:
            pass
        raise


def loop(fn, every):
    """Run fn forever; log every crash with a full traceback instead of dying silently."""
    def run():
        while True:
            try:
                fn()
            except Exception:
                LOG.error("%s crashed:\n%s", fn.__name__, traceback.format_exc())
            time.sleep(every)
    run.__name__ = fn.__name__
    return run
# digests of pulls started before the dashboard existed
PULLS = {}
try:
    PULLS.update(json.load(open(PULLS_FILE)))
except Exception:
    pass

HIST, JOBS, FAILS = {}, {}, {}
SPEED = {}
TOTAL_SPEED = collections.deque(maxlen=93)      # rate history / running jobs / failures (key -> info)
STATE = {"items": [], "extra": {}, "errors": []}
DISK = {"parts": None, "at": None}
CPU_PREV = [None]
LOCK = threading.Lock()


def save_pulls():
    try:
        save_json(PULLS_FILE, PULLS, indent=1)
    except Exception:
        pass


def log_path(key):
    return f"{LOG_DIR}/{re.sub(r'[^A-Za-z0-9._-]', '_', key)[:120]}.log"


def tail(path, n=40):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2); size = f.tell(); f.seek(max(0, size - 60000))
            return "\n".join(f.read().decode("utf-8", "replace").splitlines()[-n:])
    except Exception:
        return ""


ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def running(pattern):
    return subprocess.run(["pgrep", "-f", "--", pattern], capture_output=True).returncode == 0


# ---------------------------------------------------------------- progress readers
def aria2_progress(ctrl, want_map=False):
    with open(ctrl, "rb") as f:
        d = f.read()
    be = struct.unpack(">H", d[0:2])[0] == 1
    u32 = lambda b: struct.unpack(">I" if be else "<I", b)[0]
    u64 = lambda b: struct.unpack(">Q" if be else "<Q", b)[0]
    p = 6; p += 4 + u32(d[p:p + 4])
    piece = u32(d[p:p + 4]); p += 4
    total = u64(d[p:p + 8]); p += 16
    bl = u32(d[p:p + 4]); p += 4
    if not piece:
        raise ValueError("zero aria2 piece length")
    pieces = (total + piece - 1) // piece
    size = (pieces + 7) // 8
    bits = bytearray(d[p:p + min(bl, size)])
    if len(bits) == size and pieces % 8:
        bits[-1] &= (0xff << (8 - pieces % 8)) & 0xff
    done = sum(bin(b).count("1") for b in bits) * piece
    if total % piece and len(bits) == size and bits[-1] & (0x80 >> ((pieces - 1) % 8)):
        done -= piece - total % piece
    if not want_map:
        return min(done, total), total
    cells = min(160, pieces)
    m = []
    for c in range(cells):
        a, b = c * pieces // cells, max(c * pieces // cells + 1, (c + 1) * pieces // cells)
        got = sum(1 for i in range(a, min(b, len(bits) * 8)) if bits[i // 8] & (0x80 >> (i % 8)))
        m.append(round(got / (b - a), 3))
    return min(done, total), total, m, pieces


PART_PREV = {}
HOSTS = {}
_HQ = collections.deque()


def _resolver():
    while True:
        try:
            ip = _HQ.popleft()
        except IndexError:
            time.sleep(0.5); continue
        try:
            HOSTS[ip] = socket.gethostbyaddr(ip)[0]
        except Exception:
            HOSTS[ip] = ip


def host_of(ip):
    if ip not in HOSTS:
        HOSTS[ip] = ip; _HQ.append(ip)
    h = HOSTS[ip]
    parts = h.split(".")
    return ".".join(parts[-3:]) if len(parts) > 3 and not h.replace(".", "").isdigit() else h


def _tcp_table():
    t = {}
    for fn, v6 in (("/proc/net/tcp", False), ("/proc/net/tcp6", True)):
        try:
            for l in open(fn).readlines()[1:]:
                f = l.split()
                if f[3] != "01":      # ESTABLISHED only
                    continue
                rip, rport = f[2].split(":")
                if v6:
                    b = bytes.fromhex(rip)
                    words = [b[i:i + 4][::-1] for i in range(0, 16, 4)]
                    raw = b"".join(words)
                    ip = socket.inet_ntop(socket.AF_INET6, raw)
                    if ip.startswith("::ffff:"):
                        ip = ip[7:]
                else:
                    ip = socket.inet_ntoa(bytes.fromhex(rip)[::-1])
                if ip.startswith(("127.", "::1")) or ip == "::1":
                    continue
                t[f[9]] = (ip, int(rport, 16))
        except Exception:
            pass
    return t


def conn_map():
    """pid -> {cmd, conns:[ip]} for downloader processes."""
    tcp = _tcp_table(); out = {}
    for pd in glob.glob("/proc/[0-9]*"):
        try:
            comm = open(pd + "/comm").read().strip()
            if comm not in ("aria2c", "ollama", "wget", "curl"):
                continue
            cmd = open(pd + "/cmdline", "rb").read().replace(b"\0", b" ").decode("utf-8", "replace")
            ips = []
            for fd in os.listdir(pd + "/fd"):
                try:
                    l = os.readlink(f"{pd}/fd/{fd}")
                except Exception:
                    continue
                if l.startswith("socket:["):
                    ino = l[8:-1]
                    if ino in tcp:
                        ips.append(tcp[ino][0])
            out[int(pd.split("/")[-1])] = {"comm": comm, "cmd": cmd, "ips": ips}
        except Exception:
            continue
    return out


def ollama_items():
    out = []
    for base in OLLAMA_DIRS:
        if not os.path.isdir(base):
            continue
        for f in glob.glob(f"{base}/*-partial"):
            done = total = 0
            parts = []
            for c in glob.glob(f + "-*"):
                try:
                    j = json.load(open(c)); total += j.get("Size", 0); done += j.get("Completed", 0)
                    parts.append((j.get("Offset", 0), j.get("Size", 0), j.get("Completed", 0), c))
                except Exception:
                    pass
            total = total or os.path.getsize(f)
            done = min(total, max(done, os.stat(f).st_blocks * 512))
            dig = os.path.basename(f).replace("-partial", "").replace("sha256-", "")[:12]
            cells = 160; mp = [0.0] * cells; cs = total / cells if total else 1
            pinfo = {"total": len(parts), "done": 0, "active": 0}
            for off, size, comp, c in parts:
                prev = PART_PREV.get(c, comp); PART_PREV[c] = comp
                if size and comp >= size:
                    pinfo["done"] += 1
                elif comp > prev:
                    pinfo["active"] += 1
                a, b = off, off + comp
                for i in range(int(a // cs), min(cells, int(b // cs) + 1)):
                    lo, hi = i * cs, (i + 1) * cs
                    mp[i] += max(0, min(b, hi) - max(a, lo)) / cs
            out.append({"kind": "ollama", "key": "ollama:" + dig, "group": "Ollama model",
                        "name": PULLS.get(dig, "sha256-" + dig), "model": PULLS.get(dig),
                        "done": done, "total": total, "map": [round(min(1, x), 3) for x in mp] if parts else [],
                        "parts": pinfo, "match": "ollama", "folder": base})
    return out


def aria2_items(folder, kind, group):
    out = []
    if not os.path.isdir(folder):
        return out
    for ctrl in glob.glob(f"{folder}/*.aria2"):
        target = ctrl[:-6]
        mp, pieces = [], 0
        try:
            done, total, mp, pieces = aria2_progress(ctrl, True)
        except Exception:
            done, total = (os.path.getsize(target) if os.path.exists(target) else 0), 0
        n = os.path.basename(target)
        out.append({"kind": kind, "key": f"{kind}:{n}", "group": group, "name": n, "done": done, "total": total,
                    "map": mp, "pieces": pieces, "match": n, "folder": folder})
    return out


def backup_items():
    out = aria2_items(BACKUP, "backup", "Model backup")
    seen = {i["name"] for i in out}
    for f in glob.glob(f"{BACKUP}/*"):
        n = os.path.basename(f)
        if n in seen or n.endswith((".aria2", ".sh", ".log", ".txt")) or os.path.isdir(f):
            continue
        if time.time() - os.path.getmtime(f) < 180:          # still growing (curl/wget)
            out.append({"kind": "backup", "key": f"backup:{n}", "group": "Model backup",
                        "name": n, "done": os.path.getsize(f), "total": 0, "folder": BACKUP})
    return out


# ---------------------------------------------------------------- resume / pull jobs
KIWIX_CATS = ["wikipedia", "wiktionary", "wikibooks", "wikiversity", "wikivoyage", "wikisource", "wikiquote",
              "wikinews", "gutenberg", "ifixit", "stack_exchange", "libretexts", "other", "zimit", "mooc",
              "phet", "ted", "vikidia", "wikihow", "devdocs", "freecodecamp", "videos"]


def kiwix_path(name):
    first = name.split("_")[0].split(".")[0].lower()
    cats = sorted(KIWIX_CATS, key=lambda c: 0 if c.startswith(first) or first.startswith(c) else 1)
    for c in cats:
        try:
            r = urllib.request.urlopen(urllib.request.Request(
                f"https://download.kiwix.org/zim/{c}/{name}", method="HEAD"), timeout=8)
            if r.status < 400:
                return f"{c}/{name}"
        except Exception:
            continue
    return None


def fix_owner():
    """Library/backup files must belong to the user, or his own scripts get 'Permission denied'."""
    if os.geteuid() != 0:
        return 0
    try:
        uid, gid, _ = _desktop_user()
    except KeyError:
        return 0
    n = 0
    for d in (KIWIX, SHELF, BACKUP, GUTEN, f"{MEDIA}/movies", f"{MEDIA}/cartoons", f"{MEDIA}/audio", MAPS, BACKUPS):
        try:
            with _desktop_dir(d) as directory, os.scandir(directory) as entries:
                if os.fstat(directory).st_uid != uid:
                    os.fchown(directory, uid, gid)
                    n += 1
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                        if stat.S_ISREG(info.st_mode) and info.st_uid != uid:
                            os.chown(entry.name, uid, gid, dir_fd=directory, follow_symlinks=False)
                            n += 1
                    except OSError:
                        continue
        except OSError:
            continue
    if n:
        LOG.info("fix_owner: gave %d files back to %s", n, USER)
    return n


LIB_QUEUE = collections.deque()
QUEUE_LOCK = threading.RLock()
QUEUE_FILE = f"{STATE_DIR}/download-queue.json"
VIZ_FILE = f"{STATE_DIR}/visualizer.json"           # 1.2.1: which visualizer you picked


def save_queue():
    with QUEUE_LOCK:
        try:
            act = [k for k, j in list(JOBS.items()) if k.startswith(("library:", "media:")) and j.get("proc") and j["proc"].poll() is None]
            save_json(QUEUE_FILE, {"queue": list(LIB_QUEUE), "active": act, "known_path": KNOWN_PATH.copy(), "saved": time.time()})
            return True
        except Exception:
            LOG.exception("could not save download queue")
            return False


def queue_download(key):
    """Only the queue worker launches book and media transfers."""
    if running(re.escape(key.split(":", 2)[-1])):
        return "already downloading"
    with QUEUE_LOCK:
        proc = JOBS.get(key, {}).get("proc")
        if proc is not None and proc.poll() is None:
            return "already downloading"
        if key not in LIB_QUEUE:
            LIB_QUEUE.append(key)
            if not save_queue():
                LIB_QUEUE.pop()
                return "could not save the download queue — check the dashboard log"
        return f"queued #{LIB_QUEUE.index(key) + 1} — {key.split(':')[-1]}"


def restore_queue():
    try:
        with open(QUEUE_FILE) as f:
            q = json.load(f)
    except Exception:
        return
    KNOWN_PATH.update(q.get("known_path") or {})
    for k in (q.get("active") or []) + (q.get("queue") or []):
        if not isinstance(k, str) or not k.startswith(("library:", "media:")):
            continue
        name = k.split(":", 2)[-1]
        if running(re.escape(name)):
            continue            # still downloading (it survived the restart)
        if k.startswith("library:") and os.path.exists(f"{SHELF}/{name}"):
            continue            # already done
        if k.startswith("media:"):
            fields = k.split(":", 2)
            folder = next((c.get("folder") for c in CATS if c["id"] == fields[1]), None)
            if len(fields) != 3 or not folder or not name or os.path.basename(name) != name:
                continue
            target = os.path.join(folder, name)
            if os.path.isfile(target) and os.path.getsize(target) and not os.path.exists(target + ".aria2"):
                continue
        if k not in LIB_QUEUE:
            LIB_QUEUE.append(k)
    if LIB_QUEUE:
        LOG.info("restored download queue after restart: %s", list(LIB_QUEUE))


def lib_busy():
    if any(k.startswith(("library:", "media:")) and j.get("proc") and j["proc"].poll() is None for k, j in list(JOBS.items())):
        return True
    return running(r"kiwix-get|aria2c .*(kiwix|media|maps)")


def spawn(key, cmd, cwd=None, as_root=False):
    lp = log_path(key)
    full = cmd if as_root else ["runuser", "-u", USER, "--"] + cmd
    with open(lp, "a") as lf:
        lf.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')}  START{' (as root)' if as_root else ''}: {' '.join(cmd)}\n"); lf.flush()
        p = subprocess.Popen(full, stdout=lf, stderr=subprocess.STDOUT, cwd=cwd or HOME, start_new_session=True)
    JOBS[key] = {"proc": p, "log": lp, "started": time.time()}
    FAILS.pop(key, None)
    give_to_user(lp)
    save_queue()
    LOG.info("JOB START %s pid=%s cmd=%s log=%s", key, p.pid, cmd, lp)


def start_library(key, name):
    lp = log_path(key)
    fix_owner()
    with open(lp, "a") as f:
        f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')}  looking up {name} on download.kiwix.org\n")
    path = KNOWN_PATH.get(name) or kiwix_path(name)
    if not path:
        FAILS[key] = {"at": time.strftime("%H:%M:%S"), "code": "not-found",
                      "msg": f"Could not find {name} in any download.kiwix.org folder (it may have been replaced by a newer edition). Checked: {', '.join(KIWIX_CATS)}",
                      "tail": tail(lp)}
        return "not found on kiwix.org"
    getter = shutil.which("kiwix-get") or "/usr/local/bin/kiwix-get"
    if os.path.exists(getter):
        spawn(key, [getter, path], KIWIX, as_root=True)
    else:
        spawn(key, ["aria2c", "-c", "-x", "8", "-s", "8", "--file-allocation=none", "--console-log-level=warn",
                    "--summary-interval=30", "--follow-metalink=mem", "-d", KIWIX,
                    f"https://download.kiwix.org/zim/{path}.meta4"], KIWIX, as_root=True)
    return "resuming " + path


def pull_model(key, model):
    if not re.fullmatch(r"[A-Za-z0-9._:/@+-]{2,200}", model):
        return "bad model name"
    if key in JOBS and JOBS[key].get("thread") and JOBS[key]["thread"].is_alive():
        return "already pulling"
    lp = log_path(key)

    def run():
        last = ""
        with open(lp, "a") as lf:
            lf.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')}  PULL {model}\n")
            try:
                req = urllib.request.Request(f"{OLLAMA}/api/pull", data=json.dumps({"model": model, "stream": True}).encode(),
                                             headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=120) as r:
                    for line in r:
                        j = json.loads(line or b"{}")
                        if "error" in j:
                            raise RuntimeError(j["error"])
                        dg = j.get("digest", "")
                        if dg:
                            d12 = dg.replace("sha256:", "")[:12]
                            if PULLS.get(d12) != model:
                                PULLS[d12] = model; save_pulls()
                        st = j.get("status", "")
                        if st != last:
                            lf.write(f"{time.strftime('%H:%M:%S')}  {st}\n"); lf.flush(); last = st
                lf.write(f"{time.strftime('%H:%M:%S')}  DONE\n")
                FAILS.pop(key, None)
            except Exception as e:
                lf.write(f"{time.strftime('%H:%M:%S')}  ERROR: {type(e).__name__}: {e}\n{traceback.format_exc()}\n"); lf.flush()
                LOG.error("PULL FAILED %s: %s\n%s", model, e, traceback.format_exc())
                FAILS[key] = {"at": time.strftime("%H:%M:%S"), "code": type(e).__name__, "msg": str(e), "tail": tail(lp)}

    t = threading.Thread(target=run, daemon=True); t.start()
    JOBS[key] = {"thread": t, "log": lp, "started": time.time()}
    FAILS.pop(key, None)
    return "pulling " + model


def retry_all():
    keys = [e["key"] for e in STATE.get("errors", []) if e.get("key") and e["key"].startswith("library:")]
    keys.sort(key=lambda k: ("survivorlibrary" in k or "wikipedia" in k or "gutenberg" in k, k))   # giant books last
    out = [resume(k) for k in keys]
    return f"{len(keys)} books: " + "; ".join(o.split(" — ")[0] for o in out) if keys else "nothing to retry"


def resume(key):
    kind, _, name = key.partition(":")
    if kind in ("library", "media"):
        return queue_download(key)
    if kind == "ollama":
        m = PULLS.get(name)
        return pull_model(key, m) if m else "unknown model for this download, use the Pull box with its name"
    if kind in ("backup",):
        if running("get.sh"):
            return "backup script already running"
        spawn("backup:get.sh", ["bash", f"{BACKUP}/get.sh"], BACKUP)
        return "backup script restarted"
    if kind == "music":
        return music_all_toggle(False if name == "pause" else True)
    if kind == "gutenberg":
        if running("grab.sh"):
            return "already running"
        spawn("gutenberg:grab", ["bash", f"{GUTEN}/grab.sh"], GUTEN)
        return "gutenberg grabber restarted"
    return "nothing to resume"


def watch_jobs():
    for key, j in list(JOBS.items()):
        p = j.get("proc")
        if p is not None and p.poll() is not None:
            LOG.info("JOB END %s exit=%s", key, p.returncode)
            JOBS.pop(key, None); save_queue()
            if key.startswith(("library:", "backup:", "gutenberg:", "media:")):
                fix_owner()
            if p.returncode != 0:
                LOG.error("DOWNLOAD FAILED %s (exit %s) — last lines:\n%s", key, p.returncode, tail(j["log"], 15))
                FAILS[key] = {"at": time.strftime("%H:%M:%S"), "code": f"exit {p.returncode}",
                              "msg": "process exited with an error", "tail": tail(j["log"])}

    with QUEUE_LOCK:
        key = LIB_QUEUE[0] if LIB_QUEUE else None
    if key is None or lib_busy():
        return
    # Keep the head on disk while resolving its URL and launching its process.
    # Submissions can append behind it throughout the lookup.
    name = key.split(":", 2)[-1]
    try:
        if not running(re.escape(name)):
            LOG.info("queue: starting %s", key)
            if key.startswith("media:"):
                start_media(key)
            else:
                start_library(key, name)
    except Exception as e:
        LOG.exception("queue start failed for %s", key)
        FAILS[key] = {"at": time.strftime("%H:%M:%S"), "code": "start-failed",
                      "msg": str(e), "tail": tail(log_path(key))}
    with QUEUE_LOCK:
        LIB_QUEUE.popleft()
        save_queue()


# ---------------------------------------------------------------- error log scanner
ERR = re.compile(r"(?i)(\berror\b|fail|errorcode=|exception|refused|timed? ?out|\b40[34]\b|cannot|no space|denied|corrupt|checksum mismatch|stalled)")
NOISE = re.compile(r"(?i)if there are any errors, then see the log file|QUEUE_DONE|\(OK\):download completed\.\(ERR\):error occurred|\(ERR\):error occurred\.")
SEEN_FILE = f"{STATE_DIR}/seen-errors.json"
try:
    _sj = json.load(open(SEEN_FILE))
    SEEN_ERR = set(tuple(x) for x in _sj.get("err", []))
    SEEN_FAIL = set(tuple(x) for x in _sj.get("fail", []))
except Exception:
    SEEN_ERR = set(); SEEN_FAIL = set()


def save_seen():
    try:
        save_json(SEEN_FILE, {"err": [list(x) for x in list(SEEN_ERR)[-20000:]], "fail": [list(x) for x in SEEN_FAIL]})
    except Exception:
        pass


ARIA_TS = re.compile(r"^(\d{2})/(\d{2}) (\d{2}):(\d{2}):(\d{2})")


def line_time(l, fallback):
    """When did this error REALLY happen? aria2 lines carry 'MM/DD HH:MM:SS'; our own lines 'YYYY-MM-DD HH:MM:SS'."""
    m = ARIA_TS.match(l)
    if m:
        y = time.localtime().tm_year
        try:
            t = time.mktime((y, int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5)), 0, 0, -1))
            return t if t <= time.time() + 60 else time.mktime((y - 1, int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5)), 0, 0, -1))
        except Exception:
            return fallback
    try:
        return time.mktime(time.strptime(l[:19], "%Y-%m-%d %H:%M:%S"))
    except Exception:
        return fallback
DEFAULT_DISMISS = ["download-gutenberg.log", "gutenberg_en_all"]   # full Gutenberg pack was swapped out on purpose


def dismissed():
    try:
        return set(l.strip() for l in open(IGNORE_FILE) if l.strip()) | set(DEFAULT_DISMISS)
    except Exception:
        return set(DEFAULT_DISMISS)


def scan_logs_once():
    found, resolved = [], []
    ign = dismissed()
    files = glob.glob(f"{KIWIX}/*.log") + glob.glob(f"{BACKUP}/*.log") + glob.glob(f"{GUTEN}/*.log") + \
        [f for f in glob.glob(f"{LOG_DIR}/*.log") if not f.endswith(("dashboard.log", "download-errors.log"))]
    for f in files:
        src = f.replace(HOME, "~"); base = os.path.basename(f)
        if any(x in base for x in ign) or src in ign:
            continue
        if time.time() - os.path.getmtime(f) > 7 * 86400:
            continue
        raw = tail(f, 600).splitlines()
        lines = [ANSI.sub("", l) for l in raw if ERR.search(l) and not NOISE.search(l)]
        if not lines:
            continue
        # verbose error file: every new error line, once
        new = [l for l in lines if (src, l) not in SEEN_ERR]
        if new:
            try:
                with open(ERRLOG, "a") as ef:
                    mt = os.path.getmtime(f)
                    for l in new:
                        ef.write(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(line_time(l, mt)))}  {src}  {l}\n")
                        SEEN_ERR.add((src, l))
                save_seen()
                give_to_user(ERRLOG)
            except Exception:
                LOG.error("cannot write %s\n%s", ERRLOG, traceback.format_exc())
        entry = {"src": src, "when": time.strftime("%m-%d %H:%M", time.localtime(os.path.getmtime(f))),
                 "lines": lines[-15:], "count": len(lines), "status": "error", "key": None}
        m = re.match(r"download-(.+)\.log$", base)
        if m and KIWIX in f:
            book = m.group(1); zim = book if book.endswith(".zim") else book + ".zim"
            entry["book"] = zim
            title = re.sub(r"_\d{4}-\d{2}\.zim$", "", zim)
            title_core = re.sub(r"_(maxi|nopic|mini)$", "", title)
            onshelf = os.path.exists(f"{SHELF}/{zim}") or any(
                os.path.basename(z).startswith(title_core + "_") for z in glob.glob(f"{SHELF}/*.zim"))
            if onshelf:
                entry["status"] = "resolved"; entry["note"] = "finished later — on the shelf"
            elif os.path.exists(f"{KIWIX}/{zim}.aria2"):
                entry["status"] = "unfinished"; entry["key"] = f"library:{zim}"; entry["note"] = "half downloaded — can resume"
            elif os.path.exists(f"{KIWIX}/{zim}"):
                entry["status"] = "unfinished"; entry["key"] = f"library:{zim}"; entry["note"] = "downloaded but not shelved (check/zimcheck failed?)"
            else:
                entry["status"] = "failed"; entry["key"] = f"library:{zim}"; entry["note"] = "never finished — nothing on disk"
            if running(re.escape(zim)):
                entry["status"] = "retrying"; entry["note"] = "downloading again right now"
        (resolved if entry["status"] in ("resolved", "retrying") else found).append(entry)
    for unit in ("snap.ollama.listener", "snap.ollama.ollama", "ollama"):
        try:
            o = subprocess.run(["journalctl", "-u", unit, "--since", "-1h", "--no-pager", "-o", "short-iso"],
                               capture_output=True, text=True, timeout=10).stdout
            lines = [l for l in o.splitlines() if re.search(r"(?i)(pull|download|blob).*(error|fail|timeout)|(error|fail).*(pull|download|blob)", l)]
            if lines and f"journal: {unit}" not in ign:
                found.append({"src": f"journal: {unit}", "when": "last 1h", "lines": lines[-15:], "count": len(lines),
                              "status": "error", "key": None})
        except Exception:
            LOG.debug("journal %s unreadable", unit)
    pend = load_pending(); changed = False
    listed = {e.get("book") for e in found + resolved}
    for zim, info in list(pend.items()):
        title_core = re.sub(r"_(maxi|nopic|mini)$", "", re.sub(r"_\d{4}-\d{2}\.zim$", "", zim))
        if os.path.exists(f"{SHELF}/{zim}") or any(os.path.basename(z).startswith(title_core + "_") for z in glob.glob(f"{SHELF}/*.zim")):
            pend.pop(zim); changed = True; LOG.info("pending book now on shelf: %s", zim); continue
        if zim in listed:
            continue
        busy = running(re.escape(zim))
        found.append({"src": "saved list (logs were cleared)", "when": info.get("since", ""), "book": zim,
                      "lines": [info.get("last_error", "")] if info.get("last_error") else [], "count": 0,
                      "status": "unfinished" if os.path.exists(f"{KIWIX}/{zim}.aria2") else "failed",
                      "key": None if busy else f"library:{zim}",
                      "note": "downloading again now" if busy else "still not downloaded — " + info.get("why", "")})
    if changed:
        save_pending(pend)
    for e in found:
        if e.get("book") and e.get("status") in ("failed", "unfinished"):
            sig = (e["book"], e.get("status"), (e.get("lines") or [""])[-1][:120])
            if sig not in SEEN_FAIL:
                SEEN_FAIL.add(sig)
                LOG.error("DOWNLOAD %s: %s — %s — last error: %s", e["status"].upper(), e["book"], e.get("note", ""), (e.get("lines") or ["?"])[-1][:300])
                save_seen()
    order = {"failed": 0, "unfinished": 1, "error": 2}
    found.sort(key=lambda e: order.get(e["status"], 3))
    STATE["errors"] = found
    STATE["resolved"] = resolved
    try:
        STATE["errcounts"] = err_counts()
    except Exception:
        LOG.error("err_counts failed\n%s", traceback.format_exc())
    LOG.debug("log scan: %d open, %d resolved", len(found), len(resolved))


def err_counts():
    now = time.time(); hour = day = 0
    def stamp(l):
        try:
            return time.mktime(time.strptime(l[:19], "%Y-%m-%d %H:%M:%S"))
        except Exception:
            return None
    seen_h, seen_d = set(), set()
    unread = 0
    for f, want in ((ERRLOG, None), (f"{LOG_DIR}/dashboard.log", (" ERROR ", " WARNING ", "CRITICAL"))):
        for l in tail(f, 5000).splitlines():
            if want and not any(w in l for w in want):
                continue
            t = stamp(l)
            if t is None:
                unread += 1
                continue
            key = re.sub(r"\d+", "#", l[19:])[:160]      # same problem repeated = 1
            if now - t <= 3600 and key not in seen_h:
                seen_h.add(key); hour += 1
            if now - t <= 86400 and key not in seen_d:
                seen_d.add(key); day += 1
    p0 = []
    if unread:
        LOG.debug("log lines with no timestamp (not a problem): %s", unread)
    for k, f in FAILS.items():
        p0.append(f"download failed: {k.split(':', 1)[1]} ({f.get('code')})")
    for e in STATE.get("errors", []):
        if e.get("status") == "failed" and e.get("book"):
            p0.append(f"book never finished: {e['book']}")
    try:
        du = shutil.disk_usage("/")
        if du.free / du.total < 0.05:
            p0.append(f"disk almost full: {gbs(du.free)} free")
    except Exception:
        pass
    b = NERD.get("backup") or {}
    if b.get("ok"):
        if not b.get("drive_mounted"):
            p0.append("BACKUP drive is not connected" + (f" ({b['err']})" if b.get("err") else ""))
        if b.get("newest_snap") and now - b["newest_snap"] > 36 * 3600:
            p0.append("newest backup snapshot is older than 36 hours")
    for dev, sm in (NERD.get("smart") or {}).items():
        if sm.get("ok") is False or (sm.get("errors") or 0) > 0:
            p0.append(f"drive {dev} health problem")
    for t in NERD.get("temps") or []:
        lim = t.get("crit") or 95
        if t["c"] >= lim - 3:
            p0.append(f"overheating: {t['chip']} {t['label']} {t['c']}°C")
    for it in ADDONS.get("items", []):
        if it.get("autostart") and it.get("running") is False and it["kind"] in ("docker", "systemd", "snap"):
            p0.append(f"service down: {it['name']}")
    return {"p0": len(p0), "p0_list": p0[:20], "hour": hour, "day": day, "at": time.strftime("%H:%M:%S")}


def dismiss(src):
    pend = load_pending()
    for z in list(pend):
        if z in src:
            pend.pop(z)
    save_pending(pend)
    with open(IGNORE_FILE, "a") as f:
        f.write((src if src.startswith("journal") else os.path.basename(src)) + "\n")
    give_to_user(IGNORE_FILE)
    LOG.info("dismissed %s", src)
    scan_logs_once()
    return "dismissed"


# ---------------------------------------------------------------- system + disk
def sysinfo():
    i = {}
    try:
        for l in open("/proc/cpuinfo"):
            if l.startswith("model name"):
                i["cpu"] = l.split(":", 1)[1].strip(); break
        i["threads"] = os.cpu_count()
        # Linux already includes guest time in user and nice.
        a = [int(x) for x in open("/proc/stat").readline().split()[1:9]]
        idle, tot = a[3] + a[4], sum(a)
        if CPU_PREV[0]:
            di, dt = idle - CPU_PREV[0][0], tot - CPU_PREV[0][1]
            i["cpu_pct"] = round(100 * (1 - di / dt), 1) if dt else 0
        CPU_PREV[0] = (idle, tot)
        i["load"] = open("/proc/loadavg").read().split()[:3]
        m = {l.split(":")[0]: int(l.split()[1]) * 1024 for l in open("/proc/meminfo")}
        i["ram_total"], i["ram_used"] = m["MemTotal"], m["MemTotal"] - m["MemAvailable"]
        i["uptime"] = float(open("/proc/uptime").read().split()[0])
        try:
            i["os"] = [l.split("=", 1)[1].strip().strip('"') for l in open("/etc/os-release") if l.startswith("PRETTY_NAME")][0]
        except Exception:
            i["os"] = platform.system()
        i["kernel"] = platform.release()
    except Exception as e:
        i["err"] = str(e)
    g = GPU_NOW       # filled 4x a second by gpu_stream(); no need to start another nvidia-smi here
    if g and time.time() - g.get("t", 0) < 5 and g.get("total"):
        i["gpu"] = {"name": g.get("name", "GPU"), "vram_used": g["used"] * 1048576, "vram_total": g["total"] * 1048576,
                    "util": f"{g['util']:g}", "temp": f"{g['temp']:g}", "power": f"{g['power']:.2f}"}
    else:
        i["gpu"] = None
    try:
        ps = json.load(urllib.request.urlopen(f"{OLLAMA}/api/ps", timeout=2))
        i["loaded"] = [{"name": m["name"], "size": m.get("size", 0), "vram": m.get("size_vram", 0)} for m in ps.get("models", [])]
    except Exception:
        i["loaded"] = None
    return i


def du(path):
    try:
        o = subprocess.run(["du", "-sxb", path], capture_output=True, text=True, timeout=600).stdout.split()
        return int(o[0]) if o else 0
    except Exception:
        return 0


DISK_NEXT = [0]


def disk_loop():
    if time.time() >= DISK_NEXT[0]:
        DISK_NEXT[0] = time.time() + 300
        total, used, free = shutil.disk_usage("/")
        mdir = du(f"{DATA}/models")
        models = mdir + sum(du(d[:-6]) for d in OLLAMA_DIRS
                            if os.path.isdir(d) and not d.startswith(f"{DATA}/models/"))
        library = du(KIWIX) + du(BOOKS)
        docker = du("/var/lib/docker")
        yours = max(0, du(HOME) - mdir - library)
        system = max(0, used - models - library - docker - yours)
        DISK["parts"] = [["Models", models], ["Library", library], ["Your files", yours],
                         ["Docker", docker], ["OS & system", system], ["Free", free]]
        DISK["at"] = time.strftime("%H:%M")
        LOG.debug("disk measured: %s", DISK["parts"])


# ---------------------------------------------------------------- live graphs
GRAPH_SERIES = ("t", "cpu", "mem", "swap", "rx", "tx", "gpu", "vram")
GRAPH = {key: [] for key in GRAPH_SERIES}
GRAPH.update(cores=0, mem_now={}, net_now={}, vram_owners=[])
GRAPH_LOCK = threading.Lock()


def graph_view(since):
    from bisect import bisect_right
    with GRAPH_LOCK:
        first = bisect_right(GRAPH["t"], since) if since else 0
        view = dict(GRAPH)
        for key in GRAPH_SERIES:
            view[key] = GRAPH[key][first:]
    view["now"] = time.time()
    return view


GPREV = {"cores": None, "net": None}


GPU_NOW = {}
GPUS_NOW = {}   # 8.8: every card, by nvidia-smi index (the Command tab)


def gpu_stream():
    """One long-running nvidia-smi printing every 250 ms (cheap), instead of spawning it 4x a second."""
    while True:
        try:
            p = subprocess.Popen(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,clocks.gr,clocks.mem,fan.speed,pstate,power.limit,clocks.max.gr,utilization.memory,name,index",
                                  "--format=csv,noheader,nounits", "-lms", "250"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            for line in p.stdout:
                f = [x.strip() for x in line.split(",")]
                try:
                    num = lambda v: float(v) if v not in ("[N/A]", "", "N/A") else 0
                    gi = int(num(f[13])) if len(f) > 13 else 0   # 8.8: one line per card; GPU_NOW stays card 0
                    GPUS_NOW[gi] = {"util": num(f[0]), "used": num(f[1]), "total": num(f[2]), "temp": num(f[3]), "power": num(f[4]),
                                    "plimit": num(f[9]), "name": f[12] if len(f) > 12 else "GPU", "t": time.time()}
                    if gi:
                        continue
                    GPU_NOW.update(util=num(f[0]), used=num(f[1]), total=num(f[2]), temp=num(f[3]), power=num(f[4]),
                                   clk=num(f[5]), memclk=num(f[6]), fan=num(f[7]), pstate=f[8], plimit=num(f[9]), maxclk=num(f[10]),
                                   memutil=num(f[11]) if len(f) > 11 else 0, name=f[12] if len(f) > 12 else "GPU", t=time.time())
                except Exception:
                    pass
            p.wait()
        except FileNotFoundError:
            return
        except Exception:
            LOG.warning("gpu stream failed\n%s", traceback.format_exc())
        time.sleep(5)


GRAPH_KEEP = 270   # 0.25 s x 270 = 67 s, a bit more than the 60 s window
EMA = {}


def ema(key, v, a):
    p = EMA.get(key)
    EMA[key] = v if p is None else p + (v - p) * a
    return EMA[key]


def graph_loop():
    prev_cores, prev_net = GPREV["cores"], GPREV["net"]
    try:
        cores = []
        for l in open("/proc/stat"):
            if re.match(r"cpu\d+ ", l):
                a = [int(x) for x in l.split()[1:9]]
                cores.append((a[3] + a[4], sum(a)))
        now = time.time()
        GPREV["cores"] = cores
        rx = tx = 0
        for l in open("/proc/net/dev").readlines()[2:]:
            ifc, v = l.split(":", 1)
            ifc = ifc.strip()
            if ifc == "lo" or ifc.startswith(("veth", "docker", "br-", "virbr", "tailscale")):
                continue
            v = v.split(); rx += int(v[0]); tx += int(v[8])
        GPREV["net"] = (rx, tx, now)
        if not prev_cores or len(prev_cores) != len(cores) or not prev_net:
            return
        pct = [round(ema(f"c{k}", 100 * (1 - (c[0] - p[0]) / (c[1] - p[1])) if c[1] > p[1] else 0, .45), 1)
               for k, (c, p) in enumerate(zip(cores, prev_cores))]
        m = {l.split(":")[0]: int(l.split()[1]) * 1024 for l in open("/proc/meminfo")}
        used = m["MemTotal"] - m["MemAvailable"]; sw = m["SwapTotal"] - m["SwapFree"]
        dt = max(1e-3, now - prev_net[2])
        rxr = ema("rx", max(0, (rx - prev_net[0]) / dt), .35); txr = ema("tx", max(0, (tx - prev_net[1]) / dt), .35)
        g = GPU_NOW.copy() if now - GPU_NOW.get("t", 0) < 3 else {}
        point = {"t": round(now, 3), "cpu": pct, "mem": round(100 * used / m["MemTotal"], 2),
                 "swap": round(100 * sw / m["SwapTotal"], 2) if m["SwapTotal"] else 0,
                 "rx": round(rxr), "tx": round(txr), "gpu": round(ema("g", g["util"], .5), 1) if g else 0,
                 "vram": round(100 * g["used"] / g["total"], 2) if g.get("total") else 0}
        with GRAPH_LOCK:
            for key, value in point.items():
                GRAPH[key].append(value)
                del GRAPH[key][:-GRAPH_KEEP]
            GRAPH.update(cores=len(pct), gpu_now=g, has_gpu=bool(g),
                         mem_now={"used": used, "total": m["MemTotal"], "cache": m.get("Cached", 0) + m.get("Buffers", 0),
                                  "swap": sw, "swap_total": m["SwapTotal"]},
                         net_now={"rx": rxr, "tx": txr, "rx_total": rx, "tx_total": tx})
    except Exception:
        LOG.warning("graph sample failed\n%s", traceback.format_exc())


# ---------------------------------------------------------------- sampler
def sample():
    if True:
        now = time.time()
        items = ollama_items() + aria2_items(KIWIX, "library", "Library book") + backup_items() + music_items()
        for c in CATS:
            if "folder" in c:
                for it in aria2_items(c["folder"], "media", c["name"]):
                    it["key"] = f"media:{c['id']}:{it['name']}"; items.append(it)
        try:
            cm = conn_map()
        except Exception:
            cm = {}; LOG.warning("conn_map failed\n%s", traceback.format_exc())
        for it in items:
            if it.get("folder"):
                it["folder_short"] = it["folder"].replace(HOME, "~")
            m = it.get("match") or it["name"]
            if m == "ollama":
                pids = [p for p, v in cm.items() if v["comm"] == "ollama"]
            else:
                pids = [p for p, v in cm.items() if m in v["cmd"] or m.replace(".zim", "") in v["cmd"]]
            ips = [ip for p in pids for ip in cm[p]["ips"]]
            hc = collections.Counter(host_of(ip) for ip in ips)
            it["pids"] = pids; it["conns"] = len(ips); it["hosts"] = dict(hc.most_common(8))
            it["shared"] = it["kind"] == "ollama"
        with LOCK:
            for it in items:
                h = HIST.setdefault(it["key"], {"pts": [], "moved": now})
                pts = h["pts"]
                if pts and it["done"] > pts[-1][1]:
                    h["moved"] = now
                pts.append((now, it["done"]))
                while pts and now - pts[0][0] > 30:
                    pts.pop(0)
                rate = 0.0
                if len(pts) > 1 and pts[-1][0] > pts[0][0]:
                    rate = max(0.0, (pts[-1][1] - pts[0][1]) / (pts[-1][0] - pts[0][0]))
                it["rate"] = rate
                sh = SPEED.setdefault(it["key"], collections.deque(maxlen=93)); sh.append(round(rate))
                it["speed_hist"] = list(sh)
                it["peak"] = max(sh) if sh else 0
                nz = [x for x in sh if x > 0]
                it["avg"] = sum(nz) / len(nz) if nz else 0
                it["active"] = rate > 0
                it["idle_s"] = int(now - h["moved"])
                it["eta"] = (it["total"] - it["done"]) / rate if rate > 0 and it["total"] else None
                it["job"] = it["key"] in JOBS
                it["fail"] = FAILS.get(it["key"])
                it["has_log"] = os.path.exists(log_path(it["key"]))
            live = {i["key"] for i in items}
            for k in list(HIST):
                if k not in live:
                    HIST.pop(k, None)
        # failures for things no longer on disk (e.g. a pull that errored before starting)
        for k, f in FAILS.items():
            if k not in live:
                items.append({"kind": k.split(":")[0], "key": k, "group": "Failed", "name": k.split(":", 1)[1],
                              "done": 0, "total": 0, "rate": 0, "active": False, "idle_s": 0, "eta": None,
                              "job": k in JOBS, "fail": f, "has_log": os.path.exists(log_path(k))})
        items.sort(key=lambda r: (not r.get("fail"), not r["active"], r["group"], r["name"]))
        TOTAL_SPEED.append(round(sum(i.get("rate", 0) for i in items)))
        STATE["total_hist"] = list(TOTAL_SPEED)
        gut_count, gut_bytes = cached("gut", 30, lambda: (lambda fs: (len(fs), sum(os.path.getsize(f) for f in fs if os.path.exists(f))))(glob.glob(f"{GUTEN}/**/*.txt", recursive=True)))
        shelf = glob.glob(f"{SHELF}/*.zim")
        STATE["items"] = items
        STATE["extra"] = {
            "disk_free": shutil.disk_usage(HOME).free, "disk_total": shutil.disk_usage(HOME).total,
            "shelf": len(shelf), "shelf_bytes": sum(os.path.getsize(f) for f in shelf),
            "gut_count": gut_count, "gut_bytes": gut_bytes,
            "gut_running": cached("grab", 5, lambda: running("grab.sh")), "gut_exists": os.path.exists(f"{GUTEN}/grab.sh"),
            "time": time.strftime("%H:%M:%S"), "sys": sysinfo(), "disk": DISK,
            "links": {"library": LIBRARY_URL, "ai": chat_url()}, "chat": chat_mode(), "version": VERSION,
            "svc": cached("svc", 4, lambda: {"ai": port_up("http://127.0.0.1:%d" % int(os.environ.get("MONOLITH_HARNESS_PORT") or 3080)) if chat_mode() == "dsh" else port_up(AI_URL), "lib": port_up(LIBRARY_URL)}), "libcats": LIBCATS, "queue": list(LIB_QUEUE), "logdir": LOG_DIR.replace(HOME, "~"),
        }


# ---------------------------------------------------------------- 8.8 ⌘ COMMAND: one screen for the whole machine
# Modes reconfigure the brains in one click; the timeline keeps 12 hours of load and shows the next 12 hours of jobs;
# attention, activity and protection gather what used to live in five tabs. History is one sample a minute.
CMD_FILE = os.path.join(STATE_DIR, "command.json")
CMD_HIST = collections.deque(maxlen=720)
CMD_ACT = collections.deque(maxlen=80)
CMD_LOCK = threading.Lock()
CMD_CFG = {"swarm_slot": "high", "mode": ""}
CMD_MODES = [
    {"id": "focus",  "label": "FOCUS",  "sub": "one big brain, full power"},
    {"id": "swarm",  "label": "SWARM",  "sub": "many agents at once"},
    {"id": "create", "label": "CREATE", "sub": "cards free for Studio"},
    {"id": "idle",   "label": "IDLE",   "sub": "everything unloaded, quiet"},
]


def cmd_load_file():
    try:
        with open(CMD_FILE, encoding="utf-8") as f:
            d = json.load(f)
        CMD_CFG.update({k: v for k, v in (d.get("cfg") or {}).items() if k in CMD_CFG})
        for h in d.get("hist") or []:
            if isinstance(h, dict) and time.time() - h.get("t", 0) < 43200:
                CMD_HIST.append(h)
        for a in d.get("act") or []:
            if isinstance(a, dict):
                CMD_ACT.append(a)
    except (OSError, ValueError):
        pass


def cmd_save_file():
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        tmp = CMD_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"cfg": CMD_CFG, "hist": list(CMD_HIST), "act": list(CMD_ACT)}, f)
        os.replace(tmp, CMD_FILE)
        give_to_user(CMD_FILE)
    except OSError:
        pass


def cmd_event(text, kind="info"):
    with CMD_LOCK:
        if CMD_ACT and CMD_ACT[-1].get("text") == text and time.time() - CMD_ACT[-1].get("t", 0) < 120:
            return
        CMD_ACT.append({"t": time.time(), "text": text[:160], "kind": kind})


def cmd_gpus():
    now = time.time()
    return [dict(v, i=k) for k, v in sorted(GPUS_NOW.items()) if now - v.get("t", 0) < 10]


def cmd_brains():
    """Slots with their state, plus busy/total request slots for the loaded ones (never wakes a brain)."""
    st = models_state() or {}
    rows = []
    for r in st.get("slots") or []:
        if not r.get("path"):
            continue
        row = {"slot": r["slot"], "name": os.path.basename(r["path"]).replace(".gguf", ""), "status": r.get("status"),
               "default": r.get("default"), "lora": bool(r.get("lora"))}
        if r.get("status") == "loaded":
            def slots_of(name=r["name"]):
                with urllib.request.urlopen("http://127.0.0.1:18081/slots?autoload=false&model=" + quote(name), timeout=2) as x:
                    return json.load(x)
            try:
                sl = cached("cmd_slots_" + r["slot"], 2, slots_of)
                row["busy"] = sum(1 for x in sl if x.get("is_processing"))
                row["parallel"] = len(sl)
                row["ctx"] = max((x.get("n_ctx") or 0) for x in sl) if sl else 0
            except Exception:
                pass
        rows.append(row)
    return rows


def cmd_detect(brains, gpus):
    loaded = [b for b in brains if b.get("status") in ("loaded", "loading")]
    if not loaded:
        comfy = any(g.get("used", 0) > 2500 for g in gpus) and port_up("http://127.0.0.1:8188")
        return "create" if comfy else "idle"
    if any(b["slot"] == CMD_CFG.get("swarm_slot") and (b.get("busy") or 0) >= 2 for b in loaded):
        return "swarm"
    if CMD_CFG.get("mode") in ("swarm", "focus") and any(b["slot"] == (CMD_CFG.get("swarm_slot") if CMD_CFG["mode"] == "swarm" else next((x["slot"] for x in brains if x.get("default")), "")) for b in loaded):
        return CMD_CFG["mode"]
    return "focus"


def cmd_age(t):
    if not t:
        return None
    try:
        return time.time() - float(t)
    except (TypeError, ValueError):
        return None


def cmd_protection():
    b = NERD.get("backup") or {}
    out = []
    snap = b.get("newest_snap")
    snap_t = None
    if isinstance(snap, (int, float)):
        snap_t = snap
    elif isinstance(snap, str):
        try:
            snap_t = time.mktime(time.strptime(snap[:19].replace("_", " ").replace("T", " "), "%Y-%m-%d %H-%M-%S"))
        except ValueError:
            try:
                snap_t = time.mktime(time.strptime(snap[:16].replace("T", " "), "%Y-%m-%d %H:%M"))
            except ValueError:
                snap_t = None
    age = cmd_age(snap_t)
    out.append({"id": "timeshift", "label": "Timeshift snapshot", "ok": age is not None and age < 36 * 3600 and b.get("drive_mounted", True),
                "age": age, "note": "%d snapshots" % (b.get("snap_count") or 0) if b else "not read yet"})
    bundles = glob.glob(os.path.join(HOME, "Documents", "code-backups", "**", "*.bundle"), recursive=True)
    newest = max((os.path.getmtime(f) for f in bundles), default=0)
    age = cmd_age(newest) if newest else None
    out.append({"id": "code", "label": "Code bundles", "ok": age is not None and age < 8 * 86400, "age": age,
                "note": "%d repos" % len(bundles) if bundles else "none found"})
    up = update_status()
    age = cmd_age(up.get("at") or up.get("checked"))
    out.append({"id": "update", "label": "MONOLITH update", "ok": up.get("state") in ("current", "updated", "available"),
                "age": age, "note": (up.get("message") or "")[:60]})
    try:
        eng = open(os.path.join(HOME, "engines", "llama.cpp", "build", ".monolith-tag")).read().strip()
        age = cmd_age(os.path.getmtime(os.path.join(HOME, "engines", "llama.cpp", "build", ".monolith-tag")))
    except OSError:
        eng, age = "", None
    out.append({"id": "engine", "label": "Engine build", "ok": bool(eng), "age": age, "note": eng or "unknown"})
    return out


def cmd_schedule():
    """The next 12 hours of planned jobs, as minutes from now."""
    now = time.time()
    lt = time.localtime(now)
    items = []

    def nxt(hh, mm):
        t = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, 0, 0, 0, -1))
        return t if t > now else t + 86400
    up = update_status()
    if up.get("nightly", True):
        try:
            hh, mm = [int(x) for x in str(up.get("at_time", "06:47")).split(":")[:2]]
            items.append({"t": nxt(hh, mm), "label": "Nightly update (MONOLITH, engine, harness)"})
        except ValueError:
            pass
    items.append({"t": now + (900 - (now % 900)), "label": "Backup check"})
    sched = (NERD.get("backup") or {}).get("schedule")
    if sched:
        items.append({"t": nxt(0, 0), "label": "Timeshift (%s)" % str(sched)[:30]})
    return sorted([dict(x, m=round((x["t"] - now) / 60)) for x in items if x["t"] - now <= 12 * 3600], key=lambda x: x["t"])


def cmd_attention(gpus, prot, brains):
    a = []
    for g in gpus:
        if g.get("temp", 0) >= 85:
            a.append({"level": "red", "text": "GPU %d at %d°C" % (g["i"], g["temp"])})
        elif g.get("temp", 0) >= 80:
            a.append({"level": "amber", "text": "GPU %d warm: %d°C" % (g["i"], g["temp"])})
    for p in prot:
        if not p["ok"]:
            a.append({"level": "amber", "text": "%s needs a look" % p["label"]})
    for b in brains:
        if b.get("status") == "failed" or b.get("failed"):
            a.append({"level": "red", "text": "%s brain failed to load" % b["slot"].upper()})
    ec = STATE.get("errcounts") or {}
    if (ec.get("p0") or 0) > 0:
        a.append({"level": "red", "text": "%d critical errors in the logs" % ec["p0"]})
    return a


def cmd_sample():
    gpus = cmd_gpus()
    si = (STATE.get("extra") or {}).get("sys") or {}
    try:
        brains = cmd_brains()
    except Exception:
        brains = []
    with CMD_LOCK:
        CMD_HIST.append({"t": round(time.time()), "cpu": si.get("cpu_pct"),
                         "ram": round(100 * si["ram_used"] / si["ram_total"]) if si.get("ram_total") else None,
                         "gpu": [round(g.get("util", 0)) for g in gpus],
                         "busy": sum(b.get("busy") or 0 for b in brains)})
        prev = CMD_CFG.get("_seen") or {}
        now_st = {b["slot"]: b.get("status") for b in brains}
    for k, v in now_st.items():
        if prev.get(k) != v and prev:
            cmd_event("%s brain %s" % (k.upper(), v), "brain")
    CMD_CFG["_seen"] = now_st
    if len(CMD_HIST) % 10 == 0:
        cmd_save_file()


def command_state():
    gpus = cmd_gpus()
    brains = cmd_brains()
    prot = cached("cmd_prot", 30, cmd_protection)
    si = (STATE.get("extra") or {}).get("sys") or {}
    disks = []
    for label, path in (("NVMe", HOME), ("SLOW STORAGE", "/media/%s/SLOW STORAGE" % USER)):
        try:
            du_ = shutil.disk_usage(path)
            disks.append({"label": label, "used": du_.used, "total": du_.total})
        except OSError:
            pass
    detected = cmd_detect(brains, gpus)
    with CMD_LOCK:
        hist = list(CMD_HIST)
        act = list(CMD_ACT)[-14:][::-1]
    return {"now": time.time(), "modes": CMD_MODES, "mode": detected, "want": CMD_CFG.get("mode"), "swarm_slot": CMD_CFG.get("swarm_slot"),
            "gpus": gpus, "brains": brains, "sys": {k: si.get(k) for k in ("cpu", "threads", "cpu_pct", "load", "ram_total", "ram_used", "uptime", "os", "kernel")},
            "disks": disks, "protection": prot, "schedule": cmd_schedule(), "attention": cmd_attention(gpus, prot, brains),
            "activity": act, "hist": hist, "version": VERSION}


def command_mode(body):
    m = str(body.get("mode", ""))
    if m == "swarm_slot":
        s = str(body.get("slot", ""))
        if s not in ("low", "medium", "high", "ultra", "uncensored"):
            return {"msg": "unknown slot"}
        CMD_CFG["swarm_slot"] = s
        cmd_save_file()
        return {"msg": "SWARM now uses %s" % s.upper()}
    if m not in [x["id"] for x in CMD_MODES]:
        return {"msg": "unknown mode"}
    st = models_state() or {}
    slots = [r for r in st.get("slots") or [] if r.get("path")]
    top = next((r["slot"] for r in slots if r.get("default")), None)
    want = {"focus": top, "swarm": CMD_CFG.get("swarm_slot") if any(r["slot"] == CMD_CFG.get("swarm_slot") for r in slots) else top}.get(m)
    msgs = []
    for r in slots:
        if r.get("status") in ("loaded", "loading") and r["slot"] != want:
            msgs.append(models_act({"act": "unload", "slot": r["slot"]}).get("msg", ""))
    if want and not any(r["slot"] == want and r.get("status") in ("loaded", "loading") for r in slots):
        msgs.append(models_act({"act": "load", "slot": want}).get("msg", ""))
    CMD_CFG["mode"] = m
    _TTL.pop("models_state", None)
    cmd_event("mode → %s%s" % (m.upper(), " (" + want.upper() + ")" if want else ""), "mode")
    cmd_save_file()
    return {"msg": "%s: %s" % (m.upper(), "; ".join(x for x in msgs if x) or "already set")}



PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>MONOLITH Dashboard</title>
<meta name=viewport content="width=device-width,initial-scale=1">
<style>
*{box-sizing:border-box}
html,body{height:100%;margin:0}
body{background:#0d1117;color:#c9d1d9;font:clamp(11px,0.72vw,14px) var(--font,ui-monospace,Menlo,monospace);overflow:hidden}
.topbar{display:flex;align-items:center;gap:1vw;height:48px;padding:0 1vw;border-bottom:1px solid #30363d;background:#0d1117}
.tabs{display:flex;gap:4px;height:100%;align-items:flex-end}
.tab{white-space:nowrap;flex:none;display:inline-flex;align-items:center;justify-content:center;gap:.45em;height:2.35em;box-sizing:border-box;line-height:1;padding:0 1.1em;border:var(--bw,1px) solid #30363d;border-bottom:none;border-radius:8px 8px 0 0;background:#161b22;color:#8b949e;cursor:pointer;font-weight:bold;user-select:none}
.tab>span:empty{display:none}.tab.act{background:#0d1117;color:#58d6ff;border-color:#58d6ff;position:relative;top:1px}
.tab .pop{margin-left:0;display:inline-flex;align-items:center;color:#6e7681;text-decoration:none;font-weight:normal}.tab .pop:hover{color:#58d6ff}
.topbar .sub{margin-left:auto;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0;flex:1 1 0;text-align:right}
.pane{display:none;height:calc(100vh - 48px)}.pane.act{display:block}#pane-ai,#pane-lib{position:relative}.svcdown{display:none;position:absolute;inset:0;z-index:2;background:#0d1117;align-items:center;justify-content:center;text-align:center;padding:2em}.svcdown.on{display:flex}.svcdown>div{max-width:34em;border:var(--bw,1px) solid #30363d;border-radius:calc(14px*var(--rk,1));padding:1.6em 1.8em;background:rgba(88,214,255,.04)}.svcdown .sdi{font-size:2.6em;margin-bottom:.2em}.svcdown b{color:#e6edf3;font-size:1.15em}.svcdown p{color:#8b949e;line-height:1.5;margin:.7em 0 1.1em}.svcdown code{color:#58d6ff}
.pane iframe{display:block;width:100%;height:100%;border:0;background:#fff}
/* models tab: installed Ollama models, read-only */
#pane-models.act{display:flex;flex-direction:column}
.mdl-wrap{flex:1;min-height:0;display:flex;flex-direction:column;padding:14px 16px;--ma:var(--dk-acc,#58d6ff)}
.mdl-head{display:flex;align-items:center;gap:10px;margin-bottom:12px;flex-wrap:wrap}
.mdl-head b{letter-spacing:.08em}
.mdl-head input{max-width:340px;background:#0d1117;border:var(--bw,1px) solid #30363d;color:#e6edf3;border-radius:calc(6px*var(--rk,1));padding:.35em .8em;min-width:240px}
.mdl-views{display:flex;gap:4px;margin-left:auto}
.mdl-views button{background:#0d1117;border:1px solid #30363d;color:#8b949e;border-radius:6px;padding:.35em .9em;cursor:pointer;font-weight:600;letter-spacing:.04em}
.mdl-views button.on{color:#0d1117;background:var(--ma);border-color:var(--ma)}
.mdl-scroll{flex:1;min-height:0;overflow:auto;padding-right:4px}
.mdl-h{font-size:.78em;letter-spacing:.14em;color:#8b949e;margin:16px 0 8px;display:flex;align-items:center;gap:8px}
.mdl-h:after{content:"";flex:1;height:1px;background:linear-gradient(90deg,#30363d,transparent)}
.mslots{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}
@media (max-width:1000px){.mslots{grid-template-columns:repeat(2,minmax(0,1fr))}}
.mslot{--sc:#3fb950;position:relative;border:1px solid color-mix(in srgb,var(--sc) 45%,#30363d);border-radius:12px;padding:12px 13px 11px;min-height:150px;
 background:linear-gradient(160deg,color-mix(in srgb,var(--sc) 12%,#0d1117),#0d1117 60%);display:flex;flex-direction:column;gap:6px;transition:transform .15s,box-shadow .15s}
.mslot[data-s=apocalypse]{--sc:#ff3b30;grid-column:1/-1;min-height:0;background:repeating-linear-gradient(135deg,rgba(255,59,48,.07) 0 14px,transparent 14px 28px),#0d1117}
.mslot[data-s=apocalypse] .warn{color:#ff8a80;font-size:.82em}
.mslot[data-s=uncensored]{--sc:#ffb020}.mslot .note{color:#8b949e;font-size:.82em}
.mslot[data-s=medium]{--sc:#58d6ff}.mslot[data-s=high]{--sc:#a371f7}.mslot[data-s=ultra]{--sc:#ff5fa2}
.mslot.drop{transform:scale(1.03);box-shadow:0 0 0 2px var(--sc),0 0 24px color-mix(in srgb,var(--sc) 50%,transparent)}
.mslot .tier{font-weight:800;letter-spacing:.2em;color:var(--sc);font-size:1.05em;display:flex;align-items:center;gap:8px}
.mslot .tier .bars{display:flex;gap:2px;align-items:flex-end}.mslot .tier .bars i{width:4px;background:#30363d;border-radius:1px}
.mslot .tier .bars i.on{background:var(--sc)}
.mslot .mname{color:#e6edf3;font-weight:600;word-break:break-word;line-height:1.25}
.mslot .empty{color:#6e7681;font-style:italic;flex:1;display:flex;align-items:center;justify-content:center;border:1px dashed #30363d;border-radius:8px;padding:8px;text-align:center}
.mslot .acts{display:flex;gap:5px;margin-top:auto;flex-wrap:wrap}
.mslot select{flex:1;min-width:0;background:#0d1117;border:1px solid #30363d;color:#c9d1d9;border-radius:6px;padding:.25em}
.mbtn{background:#161b22;border:1px solid #30363d;color:#c9d1d9;border-radius:6px;padding:.28em .7em;cursor:pointer;font-size:.85em;white-space:nowrap}
.mbtn:hover{border-color:var(--ma);color:#fff}.mbtn.go{border-color:var(--ma);color:var(--ma)}.mbtn:disabled{opacity:.4;cursor:default}
.mchip{display:inline-block;font-size:.72em;padding:1px 7px;border-radius:4px;border:1px solid #30363d;color:#8b949e;margin:0 3px 3px 0;letter-spacing:.03em}
.mchip.loaded{color:#3fb950;border-color:#3fb95088;background:rgba(63,185,80,.1)}
.mchip.loading{color:#d29922;border-color:#d2992288;animation:mpulse 1.2s infinite}
.mchip.bad{color:#ff5f6d;border-color:#ff5f6d88}.mchip.def{color:#0d1117;background:var(--sc,var(--ma));border-color:transparent;font-weight:700}
.mchip.disk{color:#ff3b30;border-color:#ff3b3066}.mchip.gpu{color:#3fb950;border-color:#3fb95066}.mchip.mixed{color:#d29922;border-color:#d2992266}.mchip.no{color:#ff5f6d;border-color:#ff5f6d66}
@keyframes mpulse{50%{opacity:.45}}
.mhar{display:flex;gap:8px;flex-wrap:wrap}
.mhar div{border:1px solid #30363d;border-radius:8px;padding:7px 11px;background:#0d1117;font-size:.86em;color:#c9d1d9}
.mhar div b{color:#e6edf3}.mhar .off{opacity:.5}
.mrow{border:1px solid #30363d;border-radius:10px;padding:10px 12px;margin-bottom:8px;background:#0d1117;display:flex;gap:12px;align-items:center}
.mrow[draggable=true]{cursor:grab}.mrow:hover{border-color:color-mix(in srgb,var(--ma) 50%,#30363d)}
.mrow .mi{flex:1;min-width:0}.mrow .mi b{color:#e6edf3}.mrow .mp{color:#6e7681;font-size:.78em;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mrow .ms{display:flex;gap:4px}.mrow .mda{display:flex;gap:6px;flex:none}.mrow .mda .mbtn{min-width:6.5em}
.mrow .ms button{width:2.1em;font-weight:800}
.mrow .ms button[data-s=apocalypse]{color:#ff3b30}.mrow .ms button[data-s=low]{color:#3fb950}.mrow .ms button[data-s=medium]{color:#58d6ff}.mrow .ms button[data-s=high]{color:#a371f7}.mrow .ms button[data-s=ultra]{color:#ff5fa2}.mrow .ms button[data-s=uncensored]{color:#ffb020}
.mrow .ms button.in{background:currentColor}.mrow .ms button.in span{color:#0d1117}
.mgb{font-variant-numeric:tabular-nums;color:#c9d1d9;font-weight:600;min-width:5em;text-align:right}
.mdlbar{height:6px;border-radius:3px;background:#21262d;overflow:hidden;margin-top:6px}
.mdlbar i{display:block;height:100%;background:linear-gradient(90deg,var(--ma),#a371f7);transition:width .6s}
.mlib .mrow{flex-wrap:wrap;cursor:pointer}.mlib .mq{width:100%;display:none;margin-top:6px}.mlib .open .mq{display:block}
.mq table{width:100%;border-collapse:collapse;font-size:.88em}.mq td{padding:4px 6px;border-top:1px solid #21262d}
.mq tr.best td{background:color-mix(in srgb,var(--ma) 8%,transparent)}
.mdl-empty{text-align:center;color:#8b949e;padding:2.5em 1em}
.bar{height:5px;background:#21262d;border-radius:calc(3px*var(--rk,1));overflow:hidden;margin:.4em 0}
.bar .fill{height:100%;background:linear-gradient(90deg,#58d6ff,#a371f7)}
.none{color:#8b949e;text-align:center;padding:4em 2em}
/* 1.2.7: Library is a section bar: Kiwix library | Engines (the engines page is MONOLITH's own, so it works even when Kiwix is down) */
#pane-lib.act{display:flex;flex-direction:column}.libbar{flex:none;display:flex;align-items:center;gap:4px;padding:4px 8px;background:#0d1117;border-bottom:1px solid #30363d}
.libbar button{background:transparent;border:var(--bw,1px) solid #30363d;color:#8b949e;border-radius:calc(6px*var(--rk,1));padding:.2em .8em;cursor:pointer;font-size:.9em}.libbar button.act{color:#e6edf3;border-color:#58d6ff;background:rgba(88,214,255,.10)}
.libpop{margin-left:auto;color:#8b949e;text-decoration:none;padding:0 .4em}.libpop:hover{color:#58d6ff}
.libsec{flex:1;min-height:0;position:relative;display:none}.libsec.on{display:block}
.libbar button .ln{color:#6e7681;font-size:.85em;margin-left:.35em}
#ls-gen.on{display:flex;flex-direction:column}.lgtop{flex:none;display:flex;align-items:center;gap:.8em;padding:.7em 1em}.lgtop b{font-size:1.15em;color:#e6edf3}#lg-n{color:#8b949e;font-size:.85em}
#lg-q{margin-left:auto;background:#0d1117;border:var(--bw,1px) solid #30363d;color:#e6edf3;border-radius:calc(6px*var(--rk,1));padding:.3em .6em;width:16em;flex:0 0 16em}.lgtop button{background:#161b22;border:var(--bw,1px) solid #30363d;color:#e6edf3;border-radius:calc(6px*var(--rk,1));padding:.3em .8em;cursor:pointer}
#lg-list{flex:1;min-height:0;overflow:auto;padding:0 1em 1em;display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:8px;align-content:start}
.lgi{border:var(--bw,1px) solid #30363d;border-radius:calc(8px*var(--rk,1));padding:.6em .75em;background:#0d1117;cursor:pointer;min-width:0}.lgi:hover{border-color:#58d6ff;background:rgba(88,214,255,.06)}
.lgi b{display:block;color:#e6edf3;font-size:.92em;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.lgi span{color:#8b949e;font-size:.78em}.lgi .zt{color:#58d6ff}
.lgsub{grid-column:1/-1;color:#8b949e;font-size:.8em;text-transform:uppercase;letter-spacing:.08em;margin-top:.6em}
.lgempty{grid-column:1/-1;border:1px dashed #30363d;border-radius:calc(10px*var(--rk,1));padding:2em;text-align:center;color:#8b949e;line-height:1.6}.lgempty code{color:#58d6ff}
#lg-view{display:none;flex:1;min-height:0;flex-direction:column}#ls-gen.view #lg-view{display:flex}#ls-gen.view #lg-list,#ls-gen.view .lgtop{display:none}
.lgvbar{flex:none;display:flex;align-items:center;gap:1em;padding:.4em .8em;border-bottom:1px solid #30363d}.lgvbar button{background:#161b22;border:var(--bw,1px) solid #30363d;color:#e6edf3;border-radius:calc(6px*var(--rk,1));padding:.25em .8em;cursor:pointer}
.lgvbar b{color:#e6edf3;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;flex:1}.lgvbar a{color:#8b949e}
#lg-vbody{flex:1;min-height:0;position:relative;background:#000}#lg-vbody iframe{width:100%;height:100%;border:0;background:#fff}#lg-vbody video{width:100%;height:100%;display:block;background:#000}
.lgdl{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;background:#0d1117;color:#8b949e;text-align:center;line-height:1.7}.lgdl a{color:#58d6ff}
.logs{display:grid;grid-template-columns:minmax(220px,24%) 1fr;grid-template-rows:minmax(0,1fr);height:100%;min-height:0;overflow:hidden}
.loglist{min-height:0;overflow:auto;border-right:1px solid #30363d;padding:.6em}
.lf{padding:.4em .6em;border-radius:calc(6px*var(--rk,1));cursor:pointer;margin-bottom:2px}.lf:hover{background:#161b22}.lf.act{background:#1f2937;outline:1px solid #58d6ff}
.lf .n{color:#c9d1d9;word-break:break-all}.lgrp{color:#58d6ff;font-size:.85em;margin:.8em 0 .3em}
.logview{display:flex;flex-direction:column;min-width:0;min-height:0;height:100%;overflow:hidden}
.logbar{display:flex;gap:.6em;align-items:center;padding:.5em .8em;border-bottom:1px solid #30363d}
#logtext{flex:1;min-height:0;margin:0;border:0;border-radius:0;max-height:none;overflow:auto;font-size:.85em;line-height:1.35}
#logtext .e{color:#ff7b72;background:#f8514914}
.wrap{display:grid;grid-template-columns:1fr 1fr;gap:1vw;height:100%;padding:1.2vh 1vw}
.folder{display:flex;align-items:center;gap:.5em;font-size:.85em;color:#8b949e;margin:.2em 0 .4em;min-width:0}
.folder span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.fbtn{margin:0;padding:1px 7px;font-size:1.05em;background:#0d1117;border-color:#30363d}.fbtn:hover{border-color:#d29922;background:#d2992222}
.gpubox{flex:1 1 0;min-height:140px;padding:0;overflow:hidden;background:radial-gradient(ellipse at 30% 50%,#0f1726,#070a10 75%);border-color:#30363d}
#gpuviz{width:100%;height:100%;display:block;background:transparent;box-shadow:none}
.errrow{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;flex:none;height:9vh;min-height:66px}
.epill{position:relative;cursor:pointer;padding:0 1em;display:flex;align-items:center;gap:.7em;overflow:hidden;
background:linear-gradient(135deg,#0d1420,#070a10);clip-path:polygon(14px 0,100% 0,100% calc(100% - 14px),calc(100% - 14px) 100%,0 100%,0 14px);
border:var(--bw,1px) solid #2a3442;transition:filter .15s,transform .15s;isolation:isolate}
.epill::before{content:'';position:absolute;inset:0;z-index:-1;background:repeating-linear-gradient(0deg,rgba(255,255,255,.03) 0 1px,transparent 1px 3px)}
.epill::after{content:'';position:absolute;left:0;top:0;bottom:0;width:4px;background:var(--ec,#3fb950);box-shadow:0 0 12px var(--ec,#3fb950)}
.epill:hover{filter:brightness(1.3);transform:translateY(-1px)}
.epill b{font-family:'DSEG7 Classic','Courier New',ui-monospace,monospace;font-size:clamp(28px,4.2vh,52px);font-weight:bold;line-height:1;color:var(--ec,#3fb950);text-shadow:0 0 10px var(--ec,#3fb950),0 0 26px color-mix(in srgb,var(--ec,#3fb950) 40%,transparent);min-width:1.6ch;text-align:right}
.epill .lbl{font-size:.78em;letter-spacing:.14em;color:#9fb0c2;font-weight:bold;line-height:1.25}
.epill .ico{margin-left:auto;font-size:1.4em;opacity:.35}
.epill.hot{--ec:#ff4d5e;border-color:#ff4d5e88;background:linear-gradient(135deg,#2a0e14,#0a0608)}
.epill.p0.hot{animation:p0pulse 1.4s infinite}@keyframes p0pulse{50%{box-shadow:inset 0 0 40px #ff4d5e66}}
.epill.warm{--ec:#ffb020;border-color:#ffb02066}
.epill.calm{--ec:#3fb950}.epill.go2{--ec:#58d6ff;border-color:#58d6ff66}.epill.go2 b{font-family:inherit;font-size:clamp(22px,3.4vh,40px)}.epill.go2 .lbl{color:#58d6ff}
.issues{border-bottom:1px solid #30363d;padding-bottom:.6em;margin-bottom:.6em;max-height:55%;overflow:auto}
.mbg{position:fixed;inset:0;background:rgba(2,6,12,.55);backdrop-filter:blur(6px);display:none;align-items:center;justify-content:center;z-index:20}
.mbg.open{display:flex;animation:fadein .2s}@keyframes fadein{from{opacity:0}to{opacity:1}}
.mwin{width:min(1500px,94vw);height:82vh;display:flex;flex-direction:column;background:linear-gradient(160deg,rgba(30,45,70,.55),rgba(10,15,24,.75));backdrop-filter:blur(18px) saturate(140%);
border:var(--bw,1px) solid rgba(120,200,255,.35);border-radius:calc(16px*var(--rk,1));box-shadow:0 0 0 1px rgba(88,214,255,.15),0 0 60px rgba(88,214,255,.18),inset 0 1px 0 rgba(255,255,255,.12);padding:1em;animation:pop .25s cubic-bezier(.2,.9,.3,1.2)}
@keyframes pop{from{transform:scale(.94);opacity:0}to{transform:scale(1);opacity:1}}
.mhead{display:flex;gap:1em;align-items:center;margin-bottom:.8em}#m-title{font-size:1.3em;font-weight:bold;color:#fff;text-shadow:0 0 10px #58d6ff;text-transform:uppercase;letter-spacing:.08em}
.mhead input{margin-left:auto;max-width:320px}
.mcols{flex:1;display:grid;grid-template-columns:1.25fr 1fr 1fr;gap:1em;min-height:0}
.mcard.failc{border-color:#f85149;background:rgba(248,81,73,.08);box-shadow:0 0 14px #f8514933}.mcard.failc .t{color:#ff7b72}
.tile .fail{position:absolute;right:26px;bottom:3px;font-size:.7em;color:#fff;background:#da3633;padding:0 6px;border-radius:calc(8px*var(--rk,1));box-shadow:0 0 8px #f85149}
.dlc.bad .ring{filter:grayscale(1) brightness(.7)}
.mcard.dragging{opacity:.4;transform:scale(.97)}.mcard.pending{border-color:#3fb950;box-shadow:0 0 14px #3fb95055;animation:pend 1s infinite}@keyframes pend{50%{box-shadow:0 0 24px #3fb95099}}
.mcol{display:flex;flex-direction:column;min-height:0;background:rgba(5,9,16,.45);border:var(--bw,1px) solid rgba(88,214,255,.18);border-radius:calc(12px*var(--rk,1));padding:.7em}
.mcol h4{margin:0 0 .6em;color:#58d6ff;letter-spacing:.1em}.mlist{flex:1;overflow:auto;padding-right:4px}
.mcol.drop.hot{border-color:#3fb950;box-shadow:0 0 30px #3fb95066 inset}.dz{border:1px dashed rgba(88,214,255,.35);border-radius:calc(10px*var(--rk,1));padding:.8em;text-align:center;color:#8b949e;margin-top:.5em}
.mcard{background:rgba(22,27,34,.75);border:var(--bw,1px) solid #30363d;border-radius:calc(10px*var(--rk,1));padding:.55em .7em;margin-bottom:6px;transition:transform .12s,border-color .12s}
.mcard[draggable=true]{cursor:grab}.mcard[draggable=true]:hover{transform:translateX(-3px);border-color:#58d6ff}
.mcard .t{color:#e6edf3;font-weight:bold;font-size:.92em}.mcard .s{color:#8b949e;font-size:.8em;margin-top:.15em}
.mcard .row2{display:flex;align-items:center;gap:.5em;margin-top:.3em;font-size:.82em}
.mbar{height:8px;background:#0d1117;border-radius:calc(4px*var(--rk,1));overflow:hidden;margin-top:.35em}.mbar i{display:block;height:100%;background:linear-gradient(90deg,#1f6feb,#3fb950);box-shadow:0 0 8px #58d6ff}
.bigdrop{border:2px dashed rgba(88,214,255,.45);border-radius:calc(14px*var(--rk,1));padding:2.2em 1em;text-align:center;color:#c9d1d9;margin-bottom:.8em;transition:.2s}
.bigdrop.hot{border-color:#3fb950;background:rgba(63,185,80,.08);box-shadow:0 0 30px #3fb95055}
.nnwrap{position:relative;height:100%;overflow:hidden}#nn-canvas{position:absolute;inset:0;width:100%;height:100%;display:block;cursor:grab}
.nntop{position:absolute;left:12px;right:12px;top:10px;display:flex;align-items:center;gap:.8em;pointer-events:none}.nntop>*{pointer-events:auto}
.nntop b{color:#e6f7ff;letter-spacing:.12em;text-shadow:0 0 10px #58d6ff}.nntop input{margin-left:auto;max-width:300px;background:rgba(5,9,16,.8)}
.nnleg{position:absolute;left:12px;bottom:34px;background:rgba(6,10,18,.82);backdrop-filter:blur(8px);border:var(--bw,1px) solid rgba(88,214,255,.25);border-radius:calc(12px*var(--rk,1));padding:.7em .9em;font-size:.85em;min-width:190px;display:flex;flex-direction:column;gap:.15em}
.nnleg b{color:#58d6ff;font-size:.8em;letter-spacing:.14em}.nnl{display:flex;align-items:center;gap:.5em;cursor:pointer}.nnl.off{opacity:.3}.nnl span{margin-left:auto;color:#8b949e}
.nnl i{width:10px;height:10px;border-radius:50%;flex:none}.nnl i.ln{width:18px;height:2px;border-radius:calc(1px*var(--rk,1))}
.nncard{position:absolute;right:12px;top:54px;bottom:34px;width:min(400px,32vw);overflow:auto;display:none;background:rgba(8,13,22,.88);backdrop-filter:blur(14px);border:var(--bw,1px) solid rgba(88,214,255,.3);border-radius:calc(14px*var(--rk,1));padding:1em;box-shadow:0 0 40px rgba(88,214,255,.12)}
.nnh{font-size:1.15em;font-weight:bold;margin-bottom:.3em;text-shadow:0 0 10px currentColor}.nnk{display:flex;gap:.5em;align-items:center;flex-wrap:wrap;margin-bottom:.4em}
.nncard p{color:#c9d1d9;line-height:1.45;margin:.4em 0}.nnlong{white-space:pre-wrap;font-size:.9em;color:#9fb0c2}
.nnrow{padding:.3em .4em;border-radius:calc(6px*var(--rk,1));cursor:pointer;font-size:.88em;color:#c9d1d9}.nnrow:hover{background:rgba(88,214,255,.1)}
.nnhelp{position:absolute;left:50%;transform:translateX(-50%);bottom:8px;color:#6e7681;font-size:.78em}
.ecob{flex:none;padding:.3em .8em;border-radius:calc(12px*var(--rk,1));font-size:.8em;white-space:nowrap;border:var(--bw,1px) solid #30363d;background:#0d1117;color:#8b949e;margin-left:.6em}
.ecob.auto{color:#3fb950;border-color:#3fb95066}.ecob.eco{color:#58d6ff;border-color:#58d6ff66}.ecob.max{color:#ffb020;border-color:#ffb02066}
.bkwrap{display:flex;flex-direction:column;height:100%;padding:1.2vh 1vw;gap:1vh}.bkhead{display:flex;align-items:center;gap:.8em}.bkhead b{color:#58d6ff;font-size:1.2em;letter-spacing:.1em}
.topbar h1{flex:none;white-space:nowrap}
.relb{flex:none;margin-left:-.6vw;padding:.1em .5em;font-size:.72em;font-weight:bold;letter-spacing:.06em;color:#0d1117;background:linear-gradient(135deg,#58d6ff,#a371f7);border:0;border-radius:calc(6px*var(--rk,1));cursor:pointer;box-shadow:0 0 12px #58d6ff66}
.relb:hover{box-shadow:0 0 18px #a371f7}.about h2{margin:.2em 0 .1em;color:#58d6ff;letter-spacing:.08em}.about .feat{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:.6em;margin-top:.8em}
.about .feat div{border:var(--bw,1px) solid #30363d;border-radius:calc(10px*var(--rk,1));padding:.55em .7em;background:rgba(88,214,255,.03)}.about .feat b{color:#e6edf3}.about .feat p{margin:.25em 0 0;color:#8b949e;font-size:.85em;line-height:1.4}.mini{margin-left:auto;display:flex;align-items:center;gap:.28em;flex:1 1 150px;max-width:340px;min-width:150px;padding:.2em .45em;border:var(--bw,1px) solid #30363d;border-radius:calc(10px*var(--rk,1));background:linear-gradient(160deg,#111826,#0a0e15);box-shadow:inset 0 0 12px rgba(0,0,0,.6)}
.mini button{padding:.1em .42em;font-size:.95em;line-height:1.2;background:transparent;border:var(--bw,1px) solid #30363d;border-radius:calc(6px*var(--rk,1));color:#c9d1d9;cursor:pointer}.mini button:hover{border-color:#58d6ff;color:#58d6ff}
.mini canvas{width:62px;height:22px;flex:none;background:transparent;box-shadow:none}
.mini .mt{min-width:0;flex:1;overflow:hidden;cursor:pointer;display:flex;flex-direction:column;line-height:1.15}.mini .mt b{font-size:.76em;color:#e6edf3;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.mini .mt span{font-size:.66em;color:#8b949e;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tabs{min-width:0;overflow-x:auto;overflow-y:hidden;scrollbar-width:none}.tabs::-webkit-scrollbar{display:none}
/* music player: a small floating panel, bottom-right by default, drag it anywhere by its grip */
body>.mini,#mini{position:fixed!important;left:0;top:0;right:auto!important;bottom:auto!important;z-index:8999;margin:0!important;width:auto!important;max-width:none!important;min-width:0!important;flex:none!important;height:auto!important;
 padding:.4em .6em .4em .35em!important;gap:.4em!important;--s:1;--lift:0px;--tilt:0deg;transform:translateY(var(--lift)) rotate(var(--tilt)) scale(var(--s));transform-origin:0 0;
 box-shadow:0 6px 24px rgba(0,0,0,.55),inset 0 0 12px rgba(0,0,0,.6);opacity:.94;transition:opacity .2s,box-shadow .25s,transform .25s cubic-bezier(.2,.9,.3,1.3);visibility:hidden}
#mini.placed{visibility:visible}#mini:hover{opacity:1}
#mini .mt{display:none!important}#mini canvas{width:96px!important;height:30px!important;cursor:grab;touch-action:none}#mini.drag canvas{cursor:grabbing}
#mini button{font-size:1.05em!important;padding:.2em .5em!important}#mini #mu-mute.on{color:#ff2a6d;border-color:#ff2a6d}
#mini .mgrip{flex:none;width:14px;align-self:stretch;margin-right:.2em;border-radius:5px;cursor:grab;touch-action:none;
 background:radial-gradient(circle,#8b949e 1.1px,transparent 1.6px) 0 0/7px 6px,linear-gradient(180deg,#1c2433,#0d121b);box-shadow:inset 0 1px 0 rgba(255,255,255,.08),inset 0 -1px 0 rgba(0,0,0,.6);transition:background-color .2s}
#mini .mgrip:hover{background:radial-gradient(circle,#58d6ff 1.1px,transparent 1.6px) 0 0/7px 6px,linear-gradient(180deg,#1c2a3d,#0d1520)}
#mini.drag{--s:1.07;--lift:-4px;opacity:1;transition:box-shadow .2s,transform .12s ease-out;box-shadow:0 0 0 1px #58d6ff,0 0 22px rgba(88,214,255,.55),0 22px 44px rgba(0,0,0,.65)}
#mini.drag .mgrip{cursor:grabbing}
#mini.land{animation:miniland .5s cubic-bezier(.2,.9,.3,1.4)}
@keyframes miniland{0%{--s:1.07}35%{--s:.94}65%{--s:1.03}100%{--s:1}}
@property --s{syntax:'<number>';inherits:false;initial-value:1}
.mini-ring{position:fixed;z-index:8998;pointer-events:none;border:2px solid #58d6ff;border-radius:12px;animation:miniring .6s ease-out forwards}
@keyframes miniring{from{opacity:.9;transform:scale(1)}to{opacity:0;transform:scale(1.25)}}@media(max-width:1480px){.tab{font-size:.85em}.topbar h1{font-size:1.1em}}.tab{padding:0 clamp(.45em,.75vw,1.1em)!important}
.muwrap{display:flex;flex-direction:column;height:100%;padding:1.2vh 1vw;gap:1vh}.muhead{display:flex;align-items:center;gap:.8em;flex:0 0 auto;white-space:nowrap;min-width:0}.muhead>b{flex:none}#mu-cache{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;display:flex;align-items:center;gap:.4em}#mu-cache>*{flex:none}.muhead button{flex:none;padding:.15em .55em}.muhead b{color:#58d6ff;font-size:1.2em;letter-spacing:.1em}
.musub{display:flex;gap:.35em}.musubb{border:var(--bw,1px) solid #30363d;background:#161b22;border-radius:calc(8px*var(--rk,1));padding:.35em .9em;font-weight:bold;color:#8b949e;cursor:pointer}.musubb.act{color:#58d6ff;border-color:#58d6ff;box-shadow:0 0 10px #58d6ff44}
.mugrid{flex:1;min-height:0;display:grid;grid-template-columns:1fr 1.5fr 1.05fr;gap:.8vw}
.must{display:grid;grid-template-columns:2.2em 1fr auto;gap:.5em;align-items:center;padding:.5em;border:var(--bw,1px) solid #21262d;border-radius:calc(10px*var(--rk,1));margin:.3em 0;cursor:pointer}.must:hover{border-color:#30363d;background:rgba(88,214,255,.05)}
.must{padding:.3em .5em;margin:.2em 0}.must .g{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.must .musti{font-size:1.35em}
.must.sel{border-color:#58d6ff;box-shadow:0 0 12px #58d6ff33}.must.live .musti{animation:mupulse 1.2s ease-in-out infinite}.musti{font-size:1.6em;text-align:center;filter:drop-shadow(0 0 6px #58d6ff88)}
@keyframes mupulse{50%{transform:scale(1.15);filter:drop-shadow(0 0 12px #58d6ff)}}
.mutr{display:grid;grid-template-columns:1fr auto auto auto;gap:.5em;align-items:center;padding:.35em .4em;border-bottom:1px solid #21262d;cursor:pointer;font-size:.86em}.mutr:hover{background:rgba(88,214,255,.06)}.mutr.cur{background:rgba(88,214,255,.12);color:#e6edf3}
.mufav{background:transparent;border:0;color:#ff7b9c;cursor:pointer;font-size:1.05em}
.munowt{font-size:1.05em;font-weight:bold;color:#e6edf3;margin-bottom:.15em}.mubig{display:flex;gap:.5em;margin:.5em 0}.mubig button{font-size:1.05em;padding:.3em .9em}
#mu-q{flex:0 0 auto!important;height:2.1em!important}#mu-viz{flex:0 0 auto!important;width:100%;height:17vh!important;min-height:90px;background:radial-gradient(ellipse at 50% 90%,#101a2b,#06090e 70%);border:var(--bw,1px) solid #21262d;border-radius:calc(10px*var(--rk,1));box-shadow:inset 0 0 24px rgba(0,0,0,.7);margin-bottom:.5em}#vzpw{position:relative;flex:0 0 auto;margin-bottom:.5em}#vz-prev{display:block;flex:0 0 auto!important;width:100%;height:auto!important;aspect-ratio:16/9;cursor:zoom-in;background:radial-gradient(ellipse at 50% 90%,#101a2b,#06090e 70%);border:var(--bw,1px) solid #21262d;border-radius:calc(10px*var(--rk,1));box-shadow:inset 0 0 24px rgba(0,0,0,.7)}
#vzpcap{position:absolute;left:.5em;top:8px;display:flex;gap:.3em;align-items:center;font-size:.78em;color:#c9d1d9;background:rgba(5,7,13,.6);border:var(--bw,1px) solid #30363d;border-radius:calc(6px*var(--rk,1));padding:.1em .3em;opacity:.25;transition:opacity .2s}#vzpw:hover #vzpcap{opacity:1}#vzpcap button{padding:0 .45em;font-size:1em;line-height:1.4}
.mueq{display:flex;flex-wrap:wrap;gap:.3em;align-items:flex-end}.mueqb{display:flex;flex-direction:column;align-items:center;gap:.2em;flex:1;min-width:2.6em}.mueqb input{writing-mode:vertical-lr;direction:rtl;height:90px;width:22px}
.mueqb b{font-size:.75em;color:#8b949e}.mueqp{flex-basis:100%;display:flex;flex-wrap:wrap;gap:.3em;margin-top:.4em}.mueqp button{padding:.2em .6em;font-size:.8em;text-transform:capitalize}
.artwrap{display:flex;flex-direction:column;height:100%;padding:1.2vh 1vw;gap:1vh}.arthead{display:flex;align-items:center;gap:.5em}.arthead b{color:#58d6ff;font-size:1.2em;letter-spacing:.1em}
.artgrid{flex:1;min-height:0;display:grid;grid-template-columns:.75fr 1.7fr 1.55fr;gap:.8vw}
#art-ed{flex:1;min-height:0;width:100%;box-sizing:border-box;resize:none;background:#0b0f14;color:#e6edf3;border:var(--bw,1px) solid #30363d;border-radius:calc(8px*var(--rk,1));padding:.7em;font:13px/1.45 ui-monospace,monospace;tab-size:4;white-space:pre;overflow:auto;outline:none}
#art-ed:focus{border-color:#58d6ff;box-shadow:0 0 10px #58d6ff33}#art-name.dirty:after{content:' ● unsaved';color:#ffd33d;font-size:.8em}
#art-out{flex:1;min-height:0;margin:0;background:#05080c;color:#7ee787;border:var(--bw,1px) solid #30363d;border-radius:calc(8px*var(--rk,1));padding:.7em;font:12.5px/1.4 ui-monospace,monospace;overflow:auto;white-space:pre-wrap}
#art-frame{flex:1;min-height:0;width:100%;border:var(--bw,1px) solid #30363d;border-radius:calc(8px*var(--rk,1));background:#fff}
.afile{display:grid;grid-template-columns:1.4em 1fr auto;gap:.4em;padding:.35em .4em;border-radius:calc(6px*var(--rk,1));cursor:pointer;font-size:.86em}.afile:hover{background:rgba(88,214,255,.07)}.afile.sel{background:rgba(88,214,255,.14);box-shadow:inset 2px 0 #58d6ff}
.arun{font-size:.8em;padding:.25em .4em;cursor:pointer;border-radius:calc(6px*var(--rk,1))}.arun:hover{background:rgba(88,214,255,.07)}
.bkgrid{flex:1;min-height:0;display:grid;grid-template-columns:.8fr 1.3fr 1.55fr .9fr;gap:.8vw}
.kitrow{display:grid;grid-template-columns:1.7em 1fr auto auto;gap:.5em;align-items:center;padding:.38em .3em;border-bottom:1px solid #21262d;font-size:.85em}
.kitrow:hover{background:rgba(88,214,255,.06)}.kitrow .ki{font-size:1.3em;text-align:center;filter:drop-shadow(0 0 6px #58d6ff88)}
.kitrow .nm{color:#e6edf3;font-weight:bold}.kitrow .bigbar{height:7px;margin:.25em 0}
.kst{font-size:.78em;font-weight:bold;padding:.15em .5em;border-radius:calc(6px*var(--rk,1));white-space:nowrap}
.kst.ready{color:#3fb950;border:var(--bw,1px) solid #3fb95066}.kst.missing{color:#8b949e;border:var(--bw,1px) solid #30363d}.kst.failed{color:#f85149;border:var(--bw,1px) solid #f8514966}
.kst.downloading,.kst.verifying,.kst.extracting,.kst.resolving{color:#58d6ff;border:var(--bw,1px) solid #58d6ff66;box-shadow:0 0 8px #58d6ff55}.kst.queued{color:#ffd33d;border:var(--bw,1px) solid #ffd33d55}
.kitbtns button{padding:.2em .55em;font-size:.82em}
.usbbtn{background:linear-gradient(135deg,#6e40c9,#1f6feb);color:#fff;border:0;font-weight:bold;padding:.45em 1em;box-shadow:0 0 14px #6e40c977}
.snaprow{display:grid;grid-template-columns:1.6fr .8fr .5fr 1fr auto;gap:.6em;align-items:center;padding:.45em .5em;border-bottom:1px solid #21262d;font-size:.88em}
.snaprow:hover{background:rgba(88,214,255,.06)}.snaprow .tg{font-weight:bold;color:#ffd33d}
.usbdev{border:var(--bw,1px) solid #30363d;border-radius:calc(10px*var(--rk,1));padding:.6em .8em;margin:.3em 0;cursor:pointer}.usbdev.sel{border-color:#a371f7;box-shadow:0 0 14px #a371f755}
.optrow{display:flex;gap:.6em;flex-wrap:wrap;margin:.5em 0}.optrow label{border:var(--bw,1px) solid #30363d;border-radius:calc(8px*var(--rk,1));padding:.4em .7em;cursor:pointer}.optrow input{width:auto}
.danger{border:var(--bw,1px) solid #f85149;background:rgba(248,81,73,.08);border-radius:calc(10px*var(--rk,1));padding:.7em .9em;margin:.6em 0;color:#ffa198}
.bigbar{height:16px;background:#0d1117;border-radius:calc(8px*var(--rk,1));overflow:hidden;margin:.4em 0}.bigbar i{display:block;height:100%;background:linear-gradient(90deg,#6e40c9,#58d6ff,#3fb950);box-shadow:0 0 12px #58d6ff;transition:width .8s}
.sysgrid{display:grid;grid-template-columns:1.25fr 1fr 1fr;grid-template-rows:1fr 1fr 1fr;gap:1vh .8vw;height:100%;padding:1.2vh 1vw}
.sc{background:linear-gradient(160deg,#161b22,#0b1018);border:var(--bw,1px) solid #30363d;border-radius:calc(12px*var(--rk,1));padding:.7em .9em;min-height:0;overflow:auto;box-shadow:inset 0 0 24px rgba(0,0,0,.5)}
.sc.big{grid-row:span 2}.sc h3{margin:0 0 .5em;font-size:1em;color:#58d6ff;text-shadow:0 0 8px #58d6ff66}
.pbar{display:grid;grid-template-columns:minmax(120px,38%) 1fr 70px 58px;gap:.6em;align-items:center;margin:.28em 0;font-size:.9em}
.pbar .nm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#e6edf3}.pbar .nm small{color:#6e7681}
.track{height:12px;background:#0d1117;border-radius:calc(6px*var(--rk,1));overflow:hidden;box-shadow:inset 0 1px 3px #000}
.track i{display:block;height:100%;border-radius:calc(6px*var(--rk,1));background:linear-gradient(90deg,#1f6feb,#58d6ff);box-shadow:0 0 10px #58d6ff88;transition:width .8s ease}
.tbar{display:grid;grid-template-columns:minmax(90px,42%) 1fr 54px;gap:.5em;align-items:center;margin:.2em 0;font-size:.86em}
.minichart{width:100%;height:64px;display:block;border-radius:calc(6px*var(--rk,1));background:#05070c;margin-bottom:.4em}
.freq{display:grid;grid-template-columns:repeat(8,1fr);gap:4px}
.freq div{border-radius:calc(5px*var(--rk,1));padding:.35em .2em;text-align:center;font-size:.78em;color:#fff;text-shadow:0 0 4px #000;transition:background .8s}
.kv{display:grid;grid-template-columns:1fr auto;gap:.15em .8em;font-size:.9em}.kv b{color:#e6edf3;text-align:right}
.ok{color:#3fb950}.warnc{color:#d29922}
#pane-ai{position:relative}
#nboot{position:absolute;inset:0;z-index:30;display:none;overflow:hidden;background:#05060a;font-family:ui-monospace,Menlo,Consolas,monospace;color:#e8e6d9;--y:#f3e600;--c:#00f0ff;--m:#ff2a6d}
#nboot.on{display:block;animation:nbin .5s ease-out}#nboot.out{animation:nbout 1.1s ease-in forwards}#nboot.down{--y:#ff2a6d}
@keyframes nbin{from{opacity:0;filter:brightness(3) saturate(0)}to{opacity:1}}@keyframes nbout{0%{opacity:1}30%{opacity:1;filter:brightness(2.2)}100%{opacity:0;filter:brightness(1) blur(6px)}}
#nb-c{position:absolute;inset:0;width:100%;height:100%}
.nb-scan{position:absolute;inset:0;pointer-events:none;background:repeating-linear-gradient(0deg,rgba(255,255,255,.035) 0 1px,transparent 1px 3px);mix-blend-mode:overlay;animation:nbscan 7s linear infinite}
@keyframes nbscan{from{background-position:0 0}to{background-position:0 300px}}
.nb-vig{position:absolute;inset:0;pointer-events:none;background:radial-gradient(ellipse at center,transparent 45%,rgba(0,0,0,.85))}
.nb-hud{position:absolute;inset:18px;pointer-events:none}
.nb-cn{position:absolute;width:34px;height:34px;border:2px solid var(--y);filter:drop-shadow(0 0 6px var(--y))}.nb-cn.tl{left:0;top:0;border-right:0;border-bottom:0}.nb-cn.tr{right:0;top:0;border-left:0;border-bottom:0}.nb-cn.bl{left:0;bottom:0;border-right:0;border-top:0}.nb-cn.br{right:0;bottom:0;border-left:0;border-top:0}
.nb-top{position:absolute;left:50px;right:50px;top:6px;display:flex;align-items:center;gap:1.2em;justify-content:space-between}
.nb-tag{font-size:12px;letter-spacing:.3em;color:var(--y);border:1px solid var(--y);padding:2px 8px;clip-path:polygon(0 0,100% 0,100% 70%,92% 100%,0 100%)}
.nb-title{font-size:clamp(16px,2.2vw,30px);font-weight:900;letter-spacing:.32em;color:var(--y);text-shadow:0 0 12px var(--y);position:relative;transform:skewX(-8deg)}
.nb-title.gl::before,.nb-title.gl::after{content:attr(data-t);position:absolute;left:0;top:0;width:100%}
.nb-title.gl::before{color:var(--c);transform:translate(-3px,1px);clip-path:inset(10% 0 55% 0);text-shadow:none}.nb-title.gl::after{color:var(--m);transform:translate(3px,-1px);clip-path:inset(60% 0 5% 0);text-shadow:none}
.nb-h{font-size:11px;letter-spacing:.25em;color:var(--y);margin-bottom:8px;opacity:.9}
.nb-left,.nb-right{position:absolute;top:70px;width:min(330px,26vw);font-size:12px;line-height:1.75;background:linear-gradient(90deg,rgba(243,230,0,.06),transparent);border-left:2px solid var(--y);padding:10px 12px}
.nb-left{left:6px}.nb-right{right:6px;border-left:0;border-right:2px solid var(--c);background:linear-gradient(270deg,rgba(0,240,255,.06),transparent);text-align:right}
.nb-left b{color:var(--c);font-weight:normal}.nb-right div{color:#9aa4b2;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.nb-right div.new{color:var(--c);text-shadow:0 0 8px var(--c)}
.nb-bot{position:absolute;left:50px;right:50px;bottom:8px;display:flex;align-items:flex-end;gap:22px;pointer-events:auto}
.nb-pct{font-size:clamp(48px,7vw,96px);font-weight:900;line-height:.85;color:var(--y);text-shadow:0 0 18px var(--y),0 0 40px rgba(243,230,0,.35);transform:skewX(-10deg);min-width:2.2em;font-variant-numeric:tabular-nums}.nb-pct small{font-size:.35em;margin-left:4px}
.nb-barw{flex:1;padding-bottom:6px}.nb-lab{display:flex;justify-content:space-between;font-size:12px;letter-spacing:.22em;color:var(--c);margin-bottom:6px}
.nb-bar{position:relative;height:14px;border:1px solid var(--y);clip-path:polygon(0 0,100% 0,100% 100%,12px 100%,0 calc(100% - 12px));background:rgba(243,230,0,.06)}
.nb-bar i{position:absolute;left:0;top:0;bottom:0;width:0;background:repeating-linear-gradient(-45deg,var(--y) 0 8px,#c9bd00 8px 14px);box-shadow:0 0 14px var(--y);transition:width .6s ease-out}
.nb-bar b{position:absolute;top:-4px;bottom:-4px;width:3px;background:#fff;box-shadow:0 0 10px #fff,0 0 20px var(--c);left:0;transition:left .6s ease-out}
.nb-seg{display:flex;gap:3px;margin-top:6px}.nb-seg i{flex:1;height:4px;background:rgba(0,240,255,.15)}.nb-seg i.on{background:var(--c);box-shadow:0 0 6px var(--c)}
.nb-hide{all:unset;cursor:pointer;font-size:12px;letter-spacing:.2em;color:var(--y);border:1px solid var(--y);padding:6px 12px;margin-bottom:6px}.nb-hide:hover{background:var(--y);color:#000}
#nb-done{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%) skewX(-8deg);font-size:clamp(28px,5vw,64px);font-weight:900;letter-spacing:.3em;color:var(--c);text-shadow:0 0 20px var(--c),0 0 60px var(--c);opacity:0;white-space:nowrap}
#nboot.out #nb-done{animation:nbdone 1.1s ease-out}@keyframes nbdone{0%{opacity:0;letter-spacing:1em}25%{opacity:1;letter-spacing:.3em}100%{opacity:0}}
#nb-chip{display:none;margin-left:.6em;cursor:pointer;font-family:ui-monospace,monospace;font-size:11px;letter-spacing:.18em;color:#f3e600;border:1px solid #f3e600;padding:2px 8px;box-shadow:0 0 8px rgba(243,230,0,.4);animation:nbchip 1.2s ease-in-out infinite;white-space:nowrap}
#nb-chip.on{display:inline-block}#nb-chip b{color:#00f0ff}@keyframes nbchip{50%{box-shadow:0 0 16px rgba(243,230,0,.8)}}
/* bottom menu auto-hide: after 10 s unused it swells, then shrinks into a neon line; hover the line to bring it back */
#mono-dock{transform-origin:50% 100%}
#mono-dock.dk-going{animation:dkgo 1.15s cubic-bezier(.5,0,.75,0) forwards;pointer-events:none}
#mono-dock.dk-gone{visibility:hidden;pointer-events:none;animation:none}
#mono-dock.dk-back{animation:dkback .55s cubic-bezier(.2,.9,.3,1.25)}
@keyframes dkgo{0%{transform:translateX(-50%) scale(1);opacity:1}22%{transform:translateX(-50%) scale(1.2);opacity:1;filter:brightness(1.35)}
 70%{transform:translateX(-50%) scale(.55,.18);opacity:.9;filter:brightness(1.8) saturate(1.6)}100%{transform:translateX(-50%) scale(.42,.03);opacity:0;filter:brightness(2.5)}}
@keyframes dkback{0%{transform:translateX(-50%) scale(.42,.03);opacity:0;filter:brightness(2.5)}55%{transform:translateX(-50%) scale(1.05);opacity:1;filter:brightness(1.3)}100%{transform:translateX(-50%) scale(1);filter:none}}
#dk-line{position:fixed;left:50%;bottom:0;transform:translateX(-50%);z-index:8990;height:34px;display:flex;flex-direction:column;align-items:center;justify-content:flex-end;padding:0 18px 7px;cursor:pointer;
 opacity:0;pointer-events:none;transition:opacity .45s ease;--nl:var(--dk-acc,#58d6ff)}
#dk-line.on{opacity:1;pointer-events:auto}
#dk-line .bar{position:relative;flex:none;height:4px;width:100%;border-radius:4px;overflow:hidden;
 background:linear-gradient(90deg,transparent,color-mix(in srgb,var(--nl) 65%,transparent) 12%,var(--nl) 50%,color-mix(in srgb,var(--nl) 65%,transparent) 88%,transparent);
 box-shadow:0 0 8px var(--nl),0 0 20px color-mix(in srgb,var(--nl) 55%,transparent);animation:dkbreath 2.6s ease-in-out infinite}
#dk-line .bar::after{content:"";position:absolute;top:0;bottom:0;width:22%;left:-25%;background:linear-gradient(90deg,transparent,#fff,transparent);opacity:.85;animation:dksweep 2.8s ease-in-out infinite}
#dk-line .cue{flex:none;font:600 10px/1 ui-monospace,Menlo,monospace;letter-spacing:.32em;color:var(--nl);text-shadow:0 0 8px var(--nl);margin-bottom:5px;opacity:.75;animation:dkcue 2.6s ease-in-out infinite;white-space:nowrap}
#dk-line:hover .bar{height:6px;box-shadow:0 0 14px var(--nl),0 0 34px var(--nl)}#dk-line:hover .cue{opacity:1}
@keyframes dkbreath{50%{box-shadow:0 0 14px var(--nl),0 0 32px color-mix(in srgb,var(--nl) 70%,transparent)}}
@keyframes dksweep{0%{left:-25%}60%,100%{left:105%}}
@keyframes dkcue{0%,100%{transform:translateY(0);opacity:.55}50%{transform:translateY(-3px);opacity:1}}
.hupd{display:flex;gap:.7em;align-items:center;flex-wrap:wrap;padding:.5em .8em;border:1px solid #30363d;border-radius:8px}.hupd b{color:#8b949e;letter-spacing:.12em}.hupd.ready{border-color:#3fb950;background:rgba(63,185,80,.08);box-shadow:0 0 12px rgba(63,185,80,.25)}.hupd.ready b{color:#3fb950}.hupd button{background:#161b22;border:1px solid #30363d;color:#e6edf3;border-radius:6px;padding:.3em .8em;cursor:pointer}.hupd .upgo{background:#238636;border-color:#2ea043;font-weight:bold}
.upbox{display:flex;gap:.7em;align-items:center;flex-wrap:wrap;margin:.6em 0 1em;padding:.7em .9em;border:1px solid #1f6feb;border-radius:8px;background:rgba(31,111,235,.08)}.upbox b{color:#58d6ff;letter-spacing:.12em}.upbox button{background:#161b22;border:1px solid #30363d;color:#e6edf3;border-radius:6px;padding:.35em .9em;cursor:pointer}.upbox .upgo{background:#238636;border-color:#2ea043;font-weight:bold}.upbox ul{margin:.3em 0 0;padding-left:1.2em}
.relb.upd{box-shadow:0 0 0 2px #3fb950,0 0 10px #3fb950}.relb.upd::after{content:" ⬆";color:#3fb950}
.hchat{display:flex;gap:.7em;align-items:center;flex-wrap:wrap;padding:.6em .8em;border:1px solid #1f6feb;border-radius:8px;background:rgba(31,111,235,.08)}.hchat b{color:#58d6ff;letter-spacing:.12em}.hchat button{background:#161b22;border:1px solid #30363d;color:#8b949e;border-radius:6px;padding:.4em 1em;cursor:pointer;font-weight:bold}.hchat button.busy{opacity:.6;animation:mpulse 1.2s infinite}.hchat button.act{color:#fff;border-color:#3fb950;background:rgba(63,185,80,.18);box-shadow:0 0 10px rgba(63,185,80,.3)}
.hsw{display:inline-flex;gap:0}.hsw button{background:#161b22;border:1px solid #30363d;color:#8b949e;padding:.3em .9em;cursor:pointer}.hsw button:first-child{border-radius:6px 0 0 6px}.hsw button:last-child{border-radius:0 6px 6px 0}.hsw button.act{color:#e6edf3;border-color:#58d6ff;background:rgba(88,214,255,.12)}
.hcost{padding:.5em .8em;border:1px solid #30363d;border-radius:8px;background:rgba(88,214,255,.05)}.hcost .bar{height:8px;background:#21262d;border-radius:4px;overflow:hidden;margin-top:.4em}.hcost .bar i{display:block;height:100%;background:linear-gradient(90deg,#58d6ff,#a371f7)}
.hbar{display:flex;gap:.6em;align-items:center;flex-wrap:wrap}.hbar input{flex:1 1 22em;background:#0d1117;border:1px solid #30363d;color:#e6edf3;border-radius:6px;padding:.45em .7em}.hbar select{background:#0d1117;border:1px solid #30363d;color:#e6edf3;border-radius:6px;padding:.4em}
.hcats{display:flex;gap:.4em;flex-wrap:wrap}.hcats button{background:transparent;border:1px solid #30363d;color:#8b949e;border-radius:99px;padding:.15em .8em;cursor:pointer;font-size:.88em}.hcats button.act{color:#e6edf3;border-color:#58d6ff;background:rgba(88,214,255,.12)}
.hgrid{flex:1;min-height:0;overflow:auto;display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:.8em;align-content:start;padding-right:4px}
.hcard{border:1px solid #30363d;border-radius:10px;padding:.8em;background:rgba(22,27,34,.7);display:flex;flex-direction:column;gap:.45em;cursor:pointer;transition:border-color .15s}.hcard:hover{border-color:#58d6ff}
.hcard .top{display:flex;gap:.6em;align-items:center;text-align:left}.hcard .top>div{flex:1;min-width:0}.hcard img.av{width:38px;height:38px;border-radius:8px;flex:none;background:#21262d}.hcard .t{font-weight:bold;color:#e6edf3;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.hcard .by{font-size:.85em;color:#8b949e}
.hcard .d{color:#c9d1d9;font-size:.92em;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden;min-height:3.6em}
.hbadges{display:flex;gap:.35em;flex-wrap:wrap;font-size:.8em}.hb{padding:.05em .5em;border-radius:99px;border:1px solid #30363d;color:#8b949e;white-space:nowrap}.hb.ok{color:#3fb950;border-color:#238636}.hb.warn{color:#d29922;border-color:#9e6a03}.hb.bad{color:#f85149;border-color:#da3633}.hb.info{color:#58d6ff;border-color:#1f6feb}
.hcard .foot{display:flex;gap:.5em;align-items:center;margin-top:auto}.hcard .foot button,.hdet-actions button{background:#238636;border:1px solid #2ea043;color:#fff;border-radius:6px;padding:.3em .9em;cursor:pointer;font-weight:bold}.hcard .foot button.inst{background:transparent;color:#3fb950;border-color:#238636}
.hshots{display:flex;gap:.6em;overflow-x:auto;margin:.6em 0}.hshots img{max-height:300px;max-width:100%;border-radius:8px;border:1px solid #30363d;background:#0d1117}
.hreadme{white-space:pre-wrap;font-size:.9em;color:#c9d1d9;background:#0d1117;border:1px solid #30363d;border-radius:8px;padding:.8em;max-height:45vh;overflow:auto}
.hdet-actions{display:flex;gap:.6em;align-items:center;flex-wrap:wrap;margin:.6em 0}.hdet-actions .vote{background:#161b22;border-color:#30363d;color:#e6edf3;font-weight:normal}.hdet-actions .vote.on{border-color:#58d6ff;background:rgba(88,214,255,.15)}
.addwrap{display:flex;flex-direction:column;height:100%;padding:1.2vh 1vw;gap:1vh}
.addhead{display:flex;align-items:center;gap:1em}.addhead b{color:#58d6ff;font-size:1.2em}
.addlist{flex:1;min-height:0;overflow:auto;padding-right:4px}
.asec{color:#58d6ff;font-weight:bold;margin:1.2em 0 .5em;display:flex;align-items:center;gap:.6em}.asec .g{font-weight:normal}
.agrp{color:#8b949e;font-size:.85em;margin:.6em 0 .3em .3em}
.arow{display:grid;grid-template-columns:18px minmax(180px,1.4fr) minmax(120px,1fr) 150px 150px 92px auto 90px;gap:.8em;align-items:center;
background:linear-gradient(160deg,#161b22,#0f141b);border:var(--bw,1px) solid #30363d;border-radius:calc(10px*var(--rk,1));padding:.55em .9em;margin-bottom:5px}
.arow:hover{border-color:#58d6ff66}.arow .nm{color:#fff;font-weight:bold;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.arow .ver{color:#8b949e;font-size:.82em;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.led{width:11px;height:11px;border-radius:50%;background:#6e7681}.led.on{background:#3fb950;box-shadow:0 0 8px #3fb950}.led.off{background:#f85149;box-shadow:0 0 6px #f8514988}
.ports a{color:#58d6ff;margin-right:.5em;text-decoration:none}.ports a:hover{text-decoration:underline}
.sw{position:relative;width:42px;height:22px;border-radius:calc(11px*var(--rk,1));background:#30363d;cursor:pointer;transition:.25s;display:inline-block;vertical-align:middle}
.sw::after{content:'';position:absolute;top:3px;left:3px;width:16px;height:16px;border-radius:50%;background:#c9d1d9;transition:.25s}
.sw.on{background:#238636}.sw.on::after{left:23px;background:#fff}.sw.na{opacity:.25;cursor:default}
button.warn{border-color:#f85149;color:#ff7b72}.btns button{margin-left:4px}.btns button.warn{border-color:#f85149;color:#ff7b72}
.aset{grid-column:1/-1;background:#0d1117;border:var(--bw,1px) solid #30363d;border-radius:calc(8px*var(--rk,1));padding:.7em .9em;margin-top:.3em;display:grid;grid-template-columns:180px 1fr;gap:.25em 1em;font-size:.88em}
.aset .k{color:#8b949e}.aset .v{color:#c9d1d9;word-break:break-all;white-space:pre-wrap}
.aset input{width:100%}
.dlwrap{display:flex;flex-direction:column;height:100%;padding:1.2vh 1vw;gap:1.2vh}
.dlhead{display:grid;grid-template-columns:minmax(200px,18%) 1fr;gap:1vw;height:30vh;min-height:170px}
.dlstat,.dlchart{background:linear-gradient(160deg,#161b22,#0f141b);border:var(--bw,1px) solid #30363d;border-radius:calc(12px*var(--rk,1));padding:1em;display:flex;flex-direction:column;min-height:0}
.dlstat{justify-content:center}.bignum{font-size:2.6em;font-weight:bold;background:linear-gradient(90deg,#58d6ff,#3fb950);-webkit-background-clip:text;color:transparent;line-height:1.1}
.dlchart canvas{flex:1;min-height:40px}
.dlgrid{flex:1;min-height:0;overflow:auto;display:grid;grid-template-columns:repeat(auto-fill,minmax(560px,1fr));gap:1vw;align-content:start;padding-right:4px}
.dlc{background:linear-gradient(160deg,#161b22,#0f141b);border:var(--bw,1px) solid #30363d;border-radius:calc(12px*var(--rk,1));padding:1em;display:grid;grid-template-columns:120px 1fr;gap:1em;position:relative;overflow:hidden}
.dlc.live{border-color:#1f6feb;box-shadow:0 0 0 1px #1f6feb55,0 0 24px #1f6feb22}
.dlc.bad{border-color:#f85149}
.ring{width:120px;height:120px;position:relative}.ring svg{display:block}
.ring .pct{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;font-weight:bold;font-size:1.35em;color:#fff}
.ring .pct small{font-size:.55em;color:#8b949e;font-weight:normal}
.dlc h4{margin:0 0 .2em;font-size:1.05em;color:#fff;word-break:break-all}
.badge{display:inline-block;padding:1px 8px;border-radius:calc(10px*var(--rk,1));font-size:.78em;margin-right:6px;border:var(--bw,1px) solid #30363d;color:#8b949e}
.badge.ollama{color:#a371f7;border-color:#a371f766}.badge.library{color:#58d6ff;border-color:#58d6ff66}.badge.backup{color:#d29922;border-color:#d2992266}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:.4em;margin:.5em 0}.stats div{background:#0d1117;border-radius:calc(6px*var(--rk,1));padding:.35em .5em}.stats b{display:block;color:#e6edf3}
.spark{width:100%;height:46px;display:block;margin:.3em 0}
.pmap{width:100%;height:30px;display:block;margin:.3em 0}
.threads{font-size:.85em;color:#8b949e;display:flex;flex-wrap:wrap;gap:.3em .9em;align-items:center}
.threads .dot{display:inline-block;width:7px;height:7px;border-radius:50%;background:#3fb950;box-shadow:0 0 6px #3fb950;margin-right:3px;animation:pulse 1.2s infinite}
@keyframes pulse{50%{opacity:.35}}
.hostchip{background:#0d1117;border:var(--bw,1px) solid #30363d;border-radius:calc(10px*var(--rk,1));padding:0 7px}
.left,.right{display:flex;flex-direction:column;gap:1vh;min-height:0;min-width:0}
h1{color:#58d6ff;font-size:1.45em;margin:0}h2{color:#58d6ff;font-size:1.05em;margin:0 0 .5vh}
.head{display:flex;align-items:center;gap:.8vw;flex-wrap:wrap}.sub{color:#8b949e}
a.big{display:inline-block;padding:.45em 1em;border-radius:calc(8px*var(--rk,1));font-weight:bold;text-decoration:none;color:#0d1117}
a.lib{background:#58d6ff}a.ai{background:#3fb950}
.cards{display:flex;gap:.6vw;flex-wrap:nowrap}
.card{background:#161b22;border:var(--bw,1px) solid #30363d;border-radius:calc(8px*var(--rk,1));padding:.6em .8em;flex:1 1 0;min-width:0;overflow:hidden;white-space:nowrap}
.card>*{overflow:hidden;text-overflow:ellipsis}
#cards{justify-content:space-between;gap:.6vh}#cards .card{flex:none;padding:.45em .8em}
.card b{display:block;font-size:1.1em;color:#fff;overflow:hidden;text-overflow:ellipsis}
.store{display:flex;gap:.6vw;align-items:stretch}
.store{flex:none;height:20vh;min-height:128px}
.holo{display:flex;gap:.6vw;align-items:center;flex:0 0 42%;padding:.4em .6em;background:radial-gradient(ellipse at 40% 60%,#0f1d2e,#070b12 70%);border-color:#1f6feb55;box-shadow:inset 0 0 40px rgba(31,111,235,.15)}
#pie3d{flex:1 1 58%;height:100%;min-width:0;background:transparent;box-shadow:none}
.leg3{flex:1 1 42%;font-size:.82em;display:flex;flex-direction:column;gap:0;line-height:1.25;min-width:0}
.leg3 div{display:flex;align-items:center;gap:.4em;white-space:nowrap;overflow:hidden}.leg3 i{width:.8em;height:.8em;border-radius:calc(2px*var(--rk,1));flex:none}
.leg3 b{margin-left:auto;color:#e6edf3}
.tiles{flex:1;display:grid;grid-template-columns:repeat(4,1fr);grid-template-rows:repeat(3,1fr);gap:4px;min-width:0}
.tile{position:relative;overflow:hidden;cursor:pointer;padding:.15em .6em .2em;min-width:0;display:flex;flex-direction:column;justify-content:center;
clip-path:polygon(10px 0,100% 0,100% calc(100% - 10px),calc(100% - 10px) 100%,0 100%,0 10px);
background:#0a0f18;border:var(--bw,1px) solid transparent;transition:transform .15s,filter .15s;isolation:isolate}
.tile::before{content:'';position:absolute;inset:0;z-index:-2;background:linear-gradient(90deg,var(--c) 0%,color-mix(in srgb,var(--c) 55%,transparent) calc(var(--f) - 1%),transparent var(--f));opacity:.38;transition:all 1.2s cubic-bezier(.2,.8,.2,1)}
.tile::after{content:'';position:absolute;inset:0;z-index:-1;background:repeating-linear-gradient(0deg,rgba(255,255,255,.035) 0 1px,transparent 1px 3px);pointer-events:none}
.tile .edge{position:absolute;left:0;bottom:0;height:3px;width:var(--f);background:var(--c);box-shadow:0 0 10px var(--c),0 0 22px var(--c);transition:width 1.2s cubic-bezier(.2,.8,.2,1)}
.tile .frame{position:absolute;inset:0;border:var(--bw,1px) solid color-mix(in srgb,var(--c) 45%,transparent);clip-path:inherit;pointer-events:none}
.tile .t1{display:flex;align-items:center;gap:.4em;font-weight:bold;white-space:nowrap;overflow:hidden;line-height:1.25;text-transform:uppercase;letter-spacing:.01em;font-size:.8em;color:#e6edf3;text-shadow:0 0 6px var(--c)}
.tile .t1 .pct{margin-left:auto;color:var(--c);font-size:1.05em;text-shadow:0 0 8px var(--c)}
.tile .t2{font-size:.76em;color:#9fb3c8;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;line-height:1.3;padding-right:1.4em}
.tile .t3{font-size:.72em;color:#6e7681;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tile.empty .t1{color:#8b949e;text-shadow:none}
.tile:hover{transform:translateY(-1px);filter:brightness(1.25)}.tile:hover .t1{animation:glitch .35s steps(2) 2}
@keyframes glitch{0%{transform:translate(0)}25%{transform:translate(-1px,1px);text-shadow:-2px 0 #f0f,2px 0 #0ff}50%{transform:translate(1px,-1px)}75%{transform:translate(-1px,0);text-shadow:2px 0 #f0f,-2px 0 #0ff}100%{transform:translate(0)}}
.tile .fb{position:absolute;right:5px;bottom:2px;font-size:.85em;opacity:.55}.tile .fb:hover{opacity:1}
.box{background:#161b22;border:var(--bw,1px) solid #30363d;border-radius:calc(8px*var(--rk,1));padding:.6em .8em}
.grow{flex:1 1 0;min-height:0;display:flex;flex-direction:column}
.scroll{flex:1 1 0;min-height:0;overflow:auto;padding-right:4px}
.row{background:#161b22;border:var(--bw,1px) solid #30363d;border-radius:calc(8px*var(--rk,1));padding:.6em .8em;margin-bottom:.6vh}
.row.fail{border-color:#f85149}.top{display:flex;justify-content:space-between;gap:10px;align-items:flex-start}
.g{color:#8b949e;font-size:.86em}.bar{height:10px;background:#21262d;border-radius:calc(6px*var(--rk,1));overflow:hidden;margin:6px 0 3px}
.fill{height:100%;background:linear-gradient(90deg,#1f6feb,#58d6ff,#3fb950)}.stop .fill{background:#6e7681}
.on{color:#3fb950}.off{color:#d29922}.bad{color:#f85149}
button{background:#21262d;color:#c9d1d9;border:var(--bw,1px) solid #30363d;border-radius:calc(6px*var(--rk,1));padding:3px 9px;font:inherit;cursor:pointer;margin-left:6px}
button.go{background:#238636;color:#fff;border-color:#2ea043}button:disabled{opacity:.4;cursor:default}
pre{background:#0d1117;border:var(--bw,1px) solid #30363d;border-radius:calc(6px*var(--rk,1));padding:6px;white-space:pre-wrap;font-size:.85em;max-height:22vh;overflow:auto;margin:6px 0 0}
pre.err{color:#ffa198;border-color:#f8514966}
input{background:#0d1117;color:#c9d1d9;border:var(--bw,1px) solid #30363d;border-radius:calc(6px*var(--rk,1));padding:4px 8px;font:inherit;flex:1;min-width:0}
.pullrow{display:flex;align-items:center;gap:6px;margin-bottom:.6vh}
.none{color:#8b949e;padding:4px 0}
#toast{position:fixed;right:20px;bottom:76px;background:#1f6feb;color:#fff;padding:10px 14px;border-radius:calc(8px*var(--rk,1));display:none;z-index:9}
.leds{display:grid;grid-template-columns:repeat(3,1fr);gap:.6vw;flex:none}
.ledm{background:linear-gradient(180deg,#0c1118,#06090e);border:var(--bw,1px) solid #2a3340;border-radius:calc(8px*var(--rk,1));padding:.45em .7em .4em;box-shadow:inset 0 0 18px rgba(0,0,0,.8),inset 0 1px 0 rgba(255,255,255,.04);min-width:0}
.ledm .lh{display:flex;align-items:baseline;justify-content:space-between;gap:.5em}
.ledm .lh span{color:#7d8b99;font-weight:bold;letter-spacing:.2em;font-size:.82em}
.ledm .lh b{font-family:'DSEG7 Classic','Courier New',ui-monospace,monospace;font-size:1.35em;color:#7CFFB2;text-shadow:0 0 6px #3fb950,0 0 14px #3fb95066;letter-spacing:.04em;white-space:nowrap}
.ledm canvas{width:100%;height:20px;display:block;margin:.3em 0 .2em;background:transparent;box-shadow:none}
.ledm .ls{font-size:.72em;color:#5f6b78;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.dials{display:grid;grid-template-columns:1fr 1fr;gap:.6vw;height:24vh;min-height:150px;flex:none}
.dials.d4{grid-template-columns:repeat(4,1fr);gap:.5vw;height:31vh;min-height:190px}
.dial{background:radial-gradient(ellipse at 50% 70%,#101826,#0a0e15 70%);border:var(--bw,1px) solid #30363d;border-radius:calc(12px*var(--rk,1));min-height:0;display:flex;box-shadow:inset 0 0 30px rgba(0,0,0,.7)}
.dial{flex-direction:column}.dial canvas{width:100%;height:100%;flex:1;background:transparent;box-shadow:none;border-radius:calc(12px*var(--rk,1));min-height:0}
.dial canvas.hist{flex:0 0 22%;height:22%;border-radius:0 0 12px 12px;background:rgba(0,0,0,.35);border-top:1px solid rgba(88,214,255,.12)}
.panel{background:#161b22;border:var(--bw,1px) solid #30363d;border-radius:calc(8px*var(--rk,1));padding:.6em .8em;display:flex;flex-direction:column;min-height:0}
.panel.cpu{flex:1 1 0}.row3{flex:.66 1 0;min-height:0;display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:1vh}.row3 .panel{min-width:0}.row3 .leg2{gap:.2em .8em}.panel.mem .xl,.panel.net .xl,.panel.gpu .xl{display:none}
.panel.mem h3,.panel.net h3,.panel.gpu h3{font-size:.85em;margin:0 0 .15em}.panel.mem .leg2,.panel.net .leg2,.panel.gpu .leg2{font-size:.76em}
.panel.gauges{flex:2.75 1 0;background:radial-gradient(ellipse at 50% 0%,#15171b,#060708 70%);padding:.45em .55em}.panel.gauges h3{margin:0}
.gzgrid{flex:1;min-height:0;display:grid;grid-template-columns:repeat(4,minmax(0,1fr));grid-template-rows:repeat(3,minmax(0,1fr)) minmax(0,1.45fr) minmax(0,1fr);grid-auto-flow:row dense;gap:0 2px}.gzgrid .gz.w2{grid-column:span 2}.gzgrid .gz.w3{grid-column:span 3}
.gz{min-height:0;min-width:0;display:flex;background:none;border:0;box-shadow:none;padding:4px 0}.gz:nth-child(n+5){border-top:1px solid rgba(139,148,158,.5)}
.gz canvas{width:100%;height:100%;flex:1;min-height:0;background:transparent;box-shadow:none;border-radius:0}
.panel h3{margin:0 0 .4em;font-size:1em;color:#c9d1d9}
canvas{width:100%;flex:1 1 0;min-height:30px;display:block;background:#05070c;border-radius:calc(6px*var(--rk,1));box-shadow:inset 0 2px 10px rgba(0,0,0,.8),0 0 0 1px rgba(88,214,255,.08)}
.xl{display:flex;justify-content:space-between;color:#6e7681;font-size:.78em;margin:2px 72px 3px 0}
.leg{display:grid;grid-template-columns:repeat(8,1fr);gap:0 .6em;font-size:.78em;white-space:nowrap}
.leg span,.leg2 span{overflow:hidden;text-overflow:ellipsis}
.leg span i,.leg2 span i{display:inline-block;width:.9em;height:.6em;margin-right:.35em;border-radius:calc(2px*var(--rk,1));vertical-align:middle}
.leg2{display:flex;gap:1.5em;font-size:.86em;flex-wrap:wrap}
details summary{cursor:pointer}input[type=range],input[type=checkbox],input[type=radio]{accent-color:#58d6ff}
@media(max-width:1000px){body{overflow:auto}.row3{grid-template-columns:1fr}.right,.left{height:auto;flex:none}.panel.cpu,.row3,.panel.gauges{flex:none!important}.row3 .panel{height:26vh}.panel.gauges{height:auto!important}.gzgrid{grid-template-columns:repeat(2,minmax(0,1fr));grid-template-rows:none;grid-auto-rows:190px}.gz:nth-child(n+3){border-top:1px solid rgba(139,148,158,.5)}.wrap{grid-template-columns:1fr;height:auto}.grow,.scroll{flex:none}.panel{height:32vh}}

/* 1.2.8: the Needle command bar is no longer a tiny box in the top bar. Press / anywhere: a big bar opens in the middle of the screen.
   (Typing the same commands in AI Chat, MONOLITH FAST or HIGH, is the main way.) */
/* MONOLITH intercom. The same six-digit accents feed the page's theme remapper and the gauge cluster. */
.howrap{display:inline-flex;align-items:center;flex:0 0 auto}
.homic{--phosphor:#2edcff;--signal:var(--phosphor);height:36px;width:114px;box-sizing:border-box;display:grid;grid-template-columns:27px 1fr;align-items:stretch;gap:6px;padding:3px 8px 3px 3px;color:var(--signal);border:var(--bw,1px) solid #46505d;border-radius:4px 8px 4px 4px;background:linear-gradient(170deg,#28313b 0%,#19212a 42%,#0b1015 100%);box-shadow:inset 0 1px 0 #45505c,inset 0 -1px 0 #05080b,0 1px 3px #040609;cursor:pointer;touch-action:none;user-select:none}
.homic:hover{border-color:var(--signal)}.homic:focus-visible{outline:2px solid var(--phosphor);outline-offset:2px}
.hokey{position:relative;display:grid;place-items:center;background:linear-gradient(150deg,#25323c,#161e25);border:var(--bw,1px) solid #3a4651;border-bottom-color:#0b0e13;border-radius:calc(3px*var(--rk,1));box-shadow:inset 1px 1px 0 #4b5760,1px 1px 1px #06090b}
.homic:active .hokey,.homic.ptt .hokey{box-shadow:inset 1px 1px 3px #030609}
.hocapsule{box-sizing:border-box;position:absolute;width:7px;height:12px;top:4px;border:var(--bw,1px) solid currentColor;border-radius:calc(4px*var(--rk,1));background:repeating-linear-gradient(0deg,transparent 0 2px,currentColor 2px 3px);opacity:.9}
.hoyoke{box-sizing:border-box;width:13px;height:9px;position:absolute;top:11px;border:1.5px solid currentColor;border-top:0;border-radius:0 0 7px 7px}
.hoyoke::after{content:"";position:absolute;left:50%;transform:translateX(-50%);top:7px;width:6px;height:4px;background:linear-gradient(currentColor,currentColor) center/1px 100% no-repeat,linear-gradient(currentColor,currentColor) bottom/100% 1px no-repeat}
.hoscope{position:relative;display:flex;flex-direction:column;justify-content:center;gap:4px;min-width:0}
.hophase{display:flex;align-items:center;gap:5px;color:inherit;font:700 10px/1 "Barlow Semi Condensed","Arial Narrow",ui-monospace,monospace;letter-spacing:.075em;white-space:nowrap}
.hophase::before{content:"";width:4px;height:4px;box-sizing:border-box;border:var(--bw,1px) solid currentColor;transform:rotate(45deg);flex:none}
.hobar{position:relative;display:block;height:6px;background:repeating-linear-gradient(90deg,#36424c 0 3px,transparent 3px 5px);overflow:visible}
.hobar i{display:block;width:0;height:100%;background:repeating-linear-gradient(90deg,var(--signal) 0 3px,transparent 3px 5px);transition:width .06s linear}
.hobar b{display:none;position:absolute;bottom:-1px;height:8px;width:1px;background:#fff0b0;box-shadow:0 0 2px #030507}
.homic.lock .hophase::before,.homic.ptt .hophase::before,.homic.awake .hophase::before,.homic.speaking .hophase::before{background:currentColor;box-shadow:0 0 5px currentColor}
.homic.lock,.homic.ptt,.homic.awake{border-color:var(--signal);box-shadow:inset 0 0 6px color-mix(in srgb,var(--signal) 24%,transparent),0 0 6px color-mix(in srgb,var(--signal) 20%,transparent)}
.homic.thinking{--signal:#ad93fb}.homic.speaking{--signal:#86eabc}.homic.error{--signal:#ff786e}
.homic.off,.homic.waiting,.homic.starting{--signal:#a4adb5}.homic.muted{--signal:#e3ab74}
.homic.off .hokey{color:#7d8892}.homic.muted .hokey::after{content:"";position:absolute;width:21px;height:2px;background:currentColor;box-shadow:0 1px #151c24;transform:rotate(-48deg)}
@media(max-width:1200px){.homic{width:97px;grid-template-columns:24px 1fr;gap:4px;padding-right:5px}.hophase{font-size:9px}}
@media(max-width:560px){.homic{width:72px;grid-template-columns:15px 1fr;gap:2px;padding:3px 3px 3px 1px}.hokey{border:0;background:none;box-shadow:none}.hophase{font-size:8px;letter-spacing:0;gap:2px}.hophase::before{display:none}}
@media(prefers-reduced-motion:reduce){.hobar i{transition:none}}
#ndbg{display:none;position:fixed;inset:0;z-index:390;background:rgba(2,6,12,.55)}#ndbg.on{display:block}
.ndw{display:none;position:fixed;left:50%;top:14vh;transform:translateX(-50%);width:min(760px,92vw);z-index:400}.ndw.on{display:block}
.nd{position:relative;height:58px;box-sizing:border-box;display:flex;align-items:center;gap:.7em;padding:0 1.1em;border:var(--bw,1px) solid #58d6ff;border-radius:calc(12px*var(--rk,1));background:#010409;box-shadow:0 0 24px #58d6ff44,0 18px 40px #000a}
.nd input{flex:1;min-width:0;background:transparent;border:0;outline:0;color:#e6edf3;font:inherit;font-size:1.3em}
.nd .ndi{font-size:1em;color:#8b949e;cursor:help}.nd .ndd{width:.7em;height:.7em;border-radius:50%;background:#8b949e;flex:none}
.nd .ndd.ready{background:#3fb950;box-shadow:0 0 6px #3fb950}.nd .ndd.loading{background:#d29922}.nd .ndd.error,.nd .ndd.missing{background:#f85149}
#ndpop{display:none;position:absolute;top:calc(100% + 8px);left:0;right:0;z-index:60;padding:.9em 1.1em;border:var(--bw,1px) solid #30363d;border-radius:calc(12px*var(--rk,1));background:#0d1117;box-shadow:0 12px 32px #000b;font-size:1em;line-height:1.55}
#ndpop.open{display:block}#ndpop .ndr{margin:.15em 0}#ndpop code{color:#58d6ff}#ndpop button{margin:.4em .4em 0 0}
#ndpop .ndh{color:#8b949e;font-size:.9em;margin-top:.4em}
#viz{display:none;position:fixed;inset:0;z-index:300;background:#000;cursor:none}#viz.open{display:block}#viz:not(.idle){cursor:default}
#vz-c{position:absolute;inset:0;width:100%;height:100%;display:block}
#vz-hud{position:absolute;left:0;right:0;bottom:0;display:flex;align-items:center;gap:1em;padding:1em 1.4em;background:linear-gradient(transparent,#000c);transition:opacity .4s;font-family:ui-monospace,monospace}
#viz.idle #vz-hud,#viz.idle #vz-x{opacity:0}
#vz-hud button,#vz-x{background:#0d1117aa;border:var(--bw,1px) solid #30363d;color:#e6edf3;border-radius:calc(8px*var(--rk,1));padding:.35em .7em;font-size:1.05em;cursor:pointer}
#vz-hud button:hover,#vz-x:hover{border-color:#58d6ff;box-shadow:0 0 10px #58d6ff66}
#vz-name{color:#58d6ff;font-weight:bold;letter-spacing:.06em;text-transform:uppercase;white-space:nowrap}#vz-title{color:#c9d1d9;opacity:.85;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;flex:1}
#vz-dots{display:flex;gap:6px}#vz-dots i{width:10px;height:10px;border-radius:50%;background:#30363d;cursor:pointer}#vz-dots i.act{background:#58d6ff;box-shadow:0 0 8px #58d6ff}#vz-dots i.soon{opacity:.35;cursor:default}
#vz-x{position:absolute;top:1em;right:1.2em;transition:opacity .4s}
.vzbtn{margin-left:.4em}

/* 1.2.4: the Now playing column is a 90s hi-fi component. Hardware greys are neutral (no hue), so themes leave the metal alone and only recolour the lights. */
#mu-col{display:flex;flex-direction:column;gap:.7vh;overflow:hidden}
#mu-now{display:flex;gap:1em;align-items:center;flex:0 0 auto;min-height:0;padding:8px 10px;border-radius:calc(4px*var(--rk,1));background:#050505;border:var(--bw,1px) solid #0b0b0b;box-shadow:inset 0 0 0 1px #3c3c3c,inset 0 2px 8px rgba(0,0,0,.9)}
#mu-art{flex:none;border-radius:calc(3px*var(--rk,1));background:#111;box-shadow:0 2px 8px rgba(0,0,0,.8),0 0 0 1px #000,0 0 0 3px #2a2a2a;object-fit:cover;display:block}
.muart0{flex:none;display:flex;align-items:center;justify-content:center;border-radius:calc(3px*var(--rk,1));background:radial-gradient(circle at 30% 25%,#3a3a3a,#111);box-shadow:0 2px 8px rgba(0,0,0,.8),0 0 0 1px #000,0 0 0 3px #2a2a2a}
.mutx{min-width:0;flex:1}.mutx b{display:block;font-size:1.4em;line-height:1.2;color:#e6edf3;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.mutx .ar{display:block;color:#58d6ff;font-size:1.1em;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin:.2em 0 .45em}
.mutx .sm{display:block;font-size:.8em;line-height:1.45;color:#8b949e;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.mutx .sm a{color:#8b949e}.mutx .sm.lic{white-space:normal;overflow:visible}
.hifi{position:relative;flex:1 1 auto;min-height:0;display:flex;flex-direction:column;gap:1vh;padding:1.6vh 16px 1.2vh;border-radius:calc(7px*var(--rk,1));
background:repeating-linear-gradient(90deg,rgba(255,255,255,.035) 0 1px,rgba(0,0,0,.05) 1px 2px,rgba(255,255,255,.015) 2px 4px),linear-gradient(180deg,#4a4a4a 0%,#2b2b2b 7%,#232323 60%,#1a1a1a 100%);
border:var(--bw,1px) solid #000;box-shadow:inset 0 1px 0 rgba(255,255,255,.28),inset 0 -1px 0 rgba(255,255,255,.06),inset 0 -6px 10px rgba(0,0,0,.45),0 8px 18px rgba(0,0,0,.75)}
.hfs{position:absolute;width:9px;height:9px;border-radius:50%;background:radial-gradient(circle at 35% 30%,#d6d6d6,#6b6b6b 55%,#2a2a2a);box-shadow:0 1px 1px rgba(0,0,0,.8)}
.hfs:after{content:"";position:absolute;left:1px;right:1px;top:4px;height:1px;background:#222;transform:rotate(35deg)}
.hfs.a{left:5px;top:5px}.hfs.b{right:5px;top:5px}.hfs.c{left:5px;bottom:5px}.hfs.d{right:5px;bottom:5px}
.hf-disp{position:relative;flex:1 1 0;min-height:56px;border-radius:calc(4px*var(--rk,1));background:#030303;border:2px solid #0b0b0b;box-shadow:inset 0 0 0 1px #3c3c3c,inset 0 3px 12px rgba(0,0,0,.95),0 1px 0 rgba(255,255,255,.12)}
.hf-disp:after{content:"";position:absolute;inset:0;border-radius:calc(3px*var(--rk,1));pointer-events:none;background:linear-gradient(165deg,rgba(255,255,255,.10),rgba(255,255,255,.02) 38%,transparent 40%)}
#mu-viz{display:block;width:100%!important;height:100%!important;min-height:0!important;margin:0!important;border:0!important;border-radius:calc(3px*var(--rk,1));background:transparent!important;box-shadow:none!important}
.hf-mid{flex:1.25 1 0;min-height:84px;display:flex;gap:6px}
.hf-scale{display:flex;flex-direction:column;justify-content:space-between;padding:6px 0 18px;font:bold 9px/1 Arial,sans-serif;color:#bdbdbd;text-shadow:0 1px 0 #000}
.hf-sl{flex:1;display:flex;gap:4px;min-height:0}
.hf-b{flex:1;display:flex;flex-direction:column;align-items:center;min-width:0}
.hf-slot{position:relative;flex:1;min-height:0;width:100%;display:flex;justify-content:center}
.hf-slot:before{content:"";position:absolute;top:4px;bottom:4px;left:50%;width:6px;margin-left:-3px;border-radius:calc(3px*var(--rk,1));background:#050505;box-shadow:inset 0 1px 3px #000,0 1px 0 rgba(255,255,255,.15)}
.hf-slot:after{content:"";position:absolute;left:12%;right:12%;top:50%;border-top:1px solid rgba(190,190,190,.35)}
.hf-slot input{position:relative;z-index:1;writing-mode:vertical-lr;direction:rtl;-webkit-appearance:none;appearance:none;background:transparent;margin:0;width:100%;max-width:36px;height:100%;cursor:ns-resize}
.hf-slot input::-webkit-slider-runnable-track{background:transparent;border:0}
.hf-slot input::-webkit-slider-thumb{-webkit-appearance:none;width:30px;height:15px;border-radius:calc(2px*var(--rk,1));border:var(--bw,1px) solid #111;
background:linear-gradient(180deg,#f2f2f2 0%,#b9b9b9 38%,#2c2c2c 44%,#2c2c2c 56%,#9c9c9c 62%,#dcdcdc 100%);box-shadow:0 3px 4px rgba(0,0,0,.75),inset 0 1px 0 #fff}
.hf-slot input::-moz-range-thumb{width:30px;height:15px;border-radius:calc(2px*var(--rk,1));border:var(--bw,1px) solid #111;background:linear-gradient(180deg,#f2f2f2,#b9b9b9 38%,#2c2c2c 44%,#2c2c2c 56%,#9c9c9c 62%,#dcdcdc);box-shadow:0 3px 4px rgba(0,0,0,.75)}
.hf-b b{font:bold 9px/1 Arial,sans-serif;color:#cfcfcf;text-shadow:0 1px 0 #000;margin-top:4px;letter-spacing:.04em}
.hf-ctl{flex:0 0 auto;display:flex;flex-wrap:wrap;justify-content:center;align-items:center;gap:8px}
.hf-tr{display:flex;gap:4px}
.hf-tr button,.hf-pre button{border:var(--bw,1px) solid #0a0a0a;border-radius:calc(3px*var(--rk,1));color:#1a1a1a;cursor:pointer;background:linear-gradient(180deg,#e9e9e9,#a8a8a8);box-shadow:0 2px 2px rgba(0,0,0,.7),inset 0 1px 0 #fff}
.hf-tr button{width:30px;height:26px;font-size:12px;padding:0}.hf-tr button.pp{width:38px}
.hf-tr button:active,.hf-pre button:active{transform:translateY(1px);box-shadow:0 1px 1px rgba(0,0,0,.7)}
.hf-pre{flex:1 1 150px;display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:4px 4px;min-width:0}
.hf-pre button{position:relative;height:17px;padding:0 1px 0 9px;font:bold 7.5px/1 Arial,sans-serif;text-transform:uppercase;letter-spacing:0;overflow:hidden;white-space:nowrap;background:linear-gradient(180deg,#3c3c3c,#202020);color:#cfcfcf;box-shadow:0 2px 2px rgba(0,0,0,.7),inset 0 1px 0 rgba(255,255,255,.18)}
.hf-pre button:before{content:"";position:absolute;left:4px;top:6px;width:4px;height:4px;border-radius:50%;background:#401010}
.hf-pre button.on:before{background:#ff5c8a;box-shadow:0 0 5px #ff5c8a}
.hf-knob{flex:none;width:44px;height:44px;border-radius:50%;cursor:ns-resize;background:repeating-conic-gradient(from -135deg,#bdbdbd 0 1.5deg,transparent 1.5deg 27deg) ;padding:4px;-webkit-mask:none}
.hf-kcap{width:100%;height:100%;border-radius:50%;position:relative;background:radial-gradient(circle at 40% 30%,#fafafa 0%,#bcbcbc 30%,#6e6e6e 70%,#3a3a3a 100%);box-shadow:0 3px 5px rgba(0,0,0,.8),inset 0 -2px 3px rgba(0,0,0,.4)}
.hf-kcap:after{content:"";position:absolute;left:50%;top:4px;width:3px;height:10px;margin-left:-1.5px;border-radius:calc(2px*var(--rk,1));background:#58d6ff;box-shadow:0 0 4px #58d6ff}
#vzpw{position:relative;flex:0 0 auto;display:flex;justify-content:center}
.hf-div{flex:0 0 auto;height:2px;margin:.2vh 2px;background:linear-gradient(90deg,transparent,#58d6ff 20%,#a371f7 80%,transparent);opacity:.55;border-radius:calc(1px*var(--rk,1))}
#vzfs{position:absolute;right:8px;top:8px;z-index:2;padding:.2em .6em;font-size:.8em;border-radius:calc(6px*var(--rk,1));background:rgba(5,7,13,.65);border:var(--bw,1px) solid #58d6ff;color:#e6edf3;cursor:pointer}#vzfs:hover{background:#58d6ff;color:#05070d}#vzbtns{position:absolute;right:8px;top:8px;z-index:2;display:flex;gap:6px}#vzbtns #vzfs{position:static}#vzframefs{padding:.2em .6em;font-size:.8em;border-radius:calc(6px*var(--rk,1));background:rgba(5,7,13,.65);border:var(--bw,1px) solid #58d6ff;color:#e6edf3;cursor:pointer}
@media (max-height:760px){.mutx .sm{display:none}.hf-mid{min-height:70px}.hifi{gap:.6vh}}
#vz-prev{display:block;flex:none;width:100%;height:auto;cursor:zoom-in;background:#05070d;border:var(--bw,1px) solid #21262d;border-radius:calc(8px*var(--rk,1));box-shadow:inset 0 0 24px rgba(0,0,0,.7)}
#vzpcap{opacity:0!important}#vzpw:hover #vzpcap{opacity:1!important}
/* 8.8 ⌘ COMMAND: instruments */
#pane-command{overflow:auto;background:radial-gradient(ellipse at 30% 0%,#161b2e 0%,#0d1117 60%)}
.cmd{display:grid;grid-template-columns:1.15fr 1fr 1fr;gap:12px;padding:12px 14px 18px;max-width:1900px;margin:0 auto}
.cmd .cp{background:linear-gradient(180deg,#161b22,#0f141b);border:1px solid #30363d;border-radius:10px;padding:10px 12px;position:relative;box-shadow:0 0 0 1px #0d1117 inset,0 6px 24px #00000055}
.cmd .cp::before{content:"";position:absolute;left:10px;right:10px;top:0;height:1px;background:linear-gradient(90deg,transparent,#a371f7aa,transparent)}
.cmd .ch{display:flex;align-items:center;gap:.6em;font-size:.82em;letter-spacing:.18em;color:#8b949e;text-transform:uppercase;margin-bottom:8px}
.cmd .ch b{color:#c9d1d9;letter-spacing:.14em}.cmd .ch .rt{margin-left:auto;color:#6e7681;letter-spacing:.05em;text-transform:none}
.cmd .span2{grid-column:span 2}.cmd .span3{grid-column:1/-1}
.cmdhero{display:flex;align-items:center;gap:14px;flex-wrap:wrap}
.cmdhero h2{margin:0;font-size:1.5em;text-shadow:0 0 18px #a371f788;letter-spacing:.28em;color:#c9d1d9}.cmdhero h2 i{font-style:normal;color:#a371f7}
.cmdhero .st{color:#6e7681;font-size:.85em;letter-spacing:.1em}
.cmdmodes{display:flex;gap:8px;margin-left:auto;flex-wrap:wrap}
.cmdmode{min-width:9.5em;text-align:left;background:#0d1117;border:1px solid #30363d;border-radius:8px;color:#8b949e;padding:.55em .8em;cursor:pointer;font:inherit}
.cmdmode b{display:block;color:#c9d1d9;letter-spacing:.2em;font-size:.95em}.cmdmode small{font-size:.78em}
.cmdmode:hover{border-color:#a371f7}.cmdmode.on{border-color:#a371f7;box-shadow:0 0 14px #a371f766,0 0 0 1px #a371f7 inset;background:#a371f714}
.cmdmode.on b::after{content:" ●";color:#3fb950;font-size:.8em}
.cmdmode.det{border-style:dashed}
.cringrow{display:flex;gap:10px;flex-wrap:wrap;justify-content:space-around;align-items:center}
.cring{position:relative;display:inline-block;text-align:center}.cring svg{display:block}
.cring .rv{position:absolute;left:0;right:0;top:50%;transform:translateY(-58%);font-weight:bold;color:#e6edf3;line-height:1}
.cring .rl{position:absolute;left:0;right:0;top:50%;transform:translateY(55%);color:#8b949e;font-size:.72em;letter-spacing:.16em;text-transform:uppercase}
.cring .rs{color:#6e7681;font-size:.75em;margin-top:2px;max-width:12em;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.seg{display:flex;gap:2px;height:.85em;margin:3px 0 7px}.seg i{flex:1;background:#21262d;border-radius:1px}.seg i.on{background:#a371f7;box-shadow:0 0 5px #a371f799}
.seg i.on.w{background:#d29922;box-shadow:0 0 5px #d2992299}.seg i.on.r{background:#f85149;box-shadow:0 0 5px #f8514999}
.meter{display:flex;justify-content:space-between;font-size:.82em;color:#8b949e}.meter b{color:#c9d1d9;font-weight:normal}
.cmdrow{display:flex;align-items:center;gap:.6em;padding:.35em 0;border-bottom:1px dashed #21262d;font-size:.9em}.cmdrow:last-child{border-bottom:none}
.cmdrow .dot{width:.6em;height:.6em;border-radius:50%;background:#6e7681;flex:none}.cmdrow .dot.ok{background:#3fb950;box-shadow:0 0 6px #3fb950}.cmdrow .dot.bad{background:#d29922;box-shadow:0 0 6px #d29922}.cmdrow .dot.red{background:#f85149;box-shadow:0 0 6px #f85149}.cmdrow .dot.live{background:#a371f7;box-shadow:0 0 8px #a371f7;animation:cmdp 1.4s infinite}
@keyframes cmdp{50%{opacity:.35}}
.cmdrow .r{margin-left:auto;color:#6e7681;white-space:nowrap}
.cmdbig{font-size:2.1em;color:#e6edf3;font-weight:bold;line-height:1}.cmdbig small{font-size:.4em;color:#8b949e;letter-spacing:.15em;margin-left:.3em}
.cmdkpis{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-bottom:8px}.cmdkpis>div{background:#0d1117;border:1px solid #21262d;border-radius:8px;padding:.5em .6em}
.cmdkpis label{display:block;font-size:.7em;letter-spacing:.18em;color:#6e7681;text-transform:uppercase}
#cmd-tl{width:100%;height:190px;display:block}
.cmdtlk{display:flex;gap:1.2em;font-size:.78em;color:#8b949e;margin-top:4px}.cmdtlk i{display:inline-block;width:.9em;height:.25em;vertical-align:middle;margin-right:.35em}
.cmdstrip{display:flex;gap:14px;align-items:center;flex-wrap:wrap;padding:6px 12px;margin:0 0 8px;border:1px solid #30363d;border-radius:10px;background:linear-gradient(90deg,#161b22,#0f141b);cursor:pointer}
.cmdstrip:empty{display:none}.cmdstrip .lbl{font-size:.72em;letter-spacing:.2em;color:#6e7681}
#topg{display:inline-flex;gap:4px;align-items:center;cursor:pointer}#topg:empty{display:none}
@media (max-width:1200px){.cmd{grid-template-columns:1fr 1fr}.cmd .span2{grid-column:1/-1}}
</style></head><body>
<div class=topbar><h1 id=logo title="loading…">⬛ MONOLITH</h1><span id=nb-chip onclick="tab('ai');NB.show()" title="the brain is loading its model">⬡ NEURAL CORE <b id=nb-chipv>SYNC</b></span><button class=relb id=relb onclick="aboutOpen()" title="what's in MONOLITH 8.9">8.9</button><button class=relb style="margin-left:0;padding:.1em .35em" onclick="themeOpen()" title="colour theme">🎨</button><span id=topg onclick="tab('command')"></span><span class=howrap><button type=button id=homic class="homic off" aria-label="Hold to talk to MONOLITH" aria-pressed="false" aria-describedby="hophase" title="Hey MONOLITH: offline"
 onpointerdown="hoPtt(event,true)" onpointerup="hoPtt(event,false)" onpointercancel="hoPtt(event,false)" onlostpointercapture="hoPtt(event,false)"
 onkeydown="hoKey(event,true)" onkeyup="hoKey(event,false)" onblur="if(typeof HO.pointer==='string')hoRelease()" onclick="if(event.detail===0&&HO.up)hoPost('/wake',{})" oncontextmenu="event.preventDefault();hoPost('/mute',{})">
<span class=hokey aria-hidden=true><i class=hocapsule></i><i class=hoyoke></i></span>
<span class=hoscope><span class=hophase id=hophase>OFFLINE</span><span class=hobar id=hobar aria-hidden=true><i id=holv></i><b id=hogt></b></span></span></button></span>
<div class=tabs>
<div class=tab data-t=ai onclick="tab('ai')">🤖 MONOLITH<a class=pop id=ai href="http://localhost:8080" target=_blank title="open in its own tab" onclick="event.stopPropagation()">↗</a></div>
<div class=tab data-t=harness onclick="tab('harness')">🛠 Harness<a class=pop href="/harness/open" target=_blank title="open DSH in its own tab" onclick="event.stopPropagation()">↗</a></div>
<div class=tab data-t=lib onclick="tab('lib')">📚 Library<a class=pop id=lib href="http://localhost:8890" target=_blank title="open in its own tab" onclick="event.stopPropagation()">↗</a></div>
<div class=tab data-t=art onclick="tab('art')">🧪 Artifacts</div>
<div class=tab data-t=music onclick="tab('music')">🎵 Music</div>
<div class=tab data-t=neural onclick="tab('neural')">🧠 Neural Net</div>
<div class=tab data-t=dash onclick="tab('dash')">📊 Dashboard</div>
<div class=tab data-t=sys onclick="tab('sys')">🛰 System</div>
<div class=tab data-t=bk onclick="tab('bk')">💾 Backups</div>
<div class=tab data-t=dl onclick="tab('dl')">⬇ Downloads <span id=dlbadge class=on></span></div>
<div class=tab data-t=add onclick="tab('add')">🧩 Add-ons</div>
<div class=tab data-t=logs onclick="tab('logs')">📜 Logs <span id=logbadge class=bad></span></div>
<div class=tab data-t=models onclick="tab('models')">🧬 Models</div>
<div class=tab data-t=term onclick="tab('term')">⌨ Terminal</div>
<div class=tab data-t=studio onclick="tab('studio')">🎨 Studio</div>
<div class=tab data-t=command onclick="tab('command')">⌘ Command</div>
</div>
<div class=mini id=mini><span class=mgrip id=mgrip title="drag to move the music player (double-click: back to the corner)"></span><button onclick="muPrev()" title="previous">⏮</button><button id=mu-pp onclick="muToggle()" title="play / pause">▶</button><button onclick="muNext()" title="next">⏭</button><button id=mu-mute onclick="muMute()" title="mute">🔊</button>
<canvas id=mu-eqc title="drag to move · double-click to open Music"></canvas><div class=mt onclick="tab('music')" title="open Music"><b id=mu-t>🎵 press ▶ for music</b><span id=mu-s>MONOLITH Synth · classical · free</span></div></div>
<audio id=mu-audio preload=auto></audio><button id=ecobtn style="display:none" class=ecob onclick="ecoCycle()" title="AUTO: full speed while you use the page, slower when idle, no glow when the GPU is busy · ECO: always light · MAX: always full">⚡ AUTO</button><div class=sub id=sub style="display:none">loading…</div></div>
<div class=pane id=pane-command><div class=cmd>
<div class="cp span3"><div class=cmdhero><div><h2>MONOLITH<i>//</i>COMMAND</h2><div class=st id=cmd-sub>reading the machine…</div></div>
<div class=cmdmodes id=cmd-modes></div></div></div>
<div class="cp"><div class=ch><b>GPU</b> utilisation<span class=rt id=cmd-gname></span></div><div class=ringrow id=cmd-gpu></div></div>
<div class="cp"><div class=ch><b>Memory</b><span class=rt>VRAM · RAM · disks</span></div><div id=cmd-mem></div></div>
<div class="cp"><div class=ch><b>CPU</b><span class=rt id=cmd-cpun></span></div><div class=ringrow id=cmd-cpu></div></div>
<div class="cp"><div class=ch><b>AI models</b><span class=rt>live brains</span></div><div class=cmdkpis id=cmd-kpi></div><div id=cmd-brains></div></div>
<div class="cp"><div class=ch><b>Need attention</b><span class=rt id=cmd-attn-n></span></div><div id=cmd-attn></div></div>
<div class="cp"><div class=ch><b>Protection</b><span class=rt>backups · updates</span></div><div id=cmd-prot></div></div>
<div class="cp span2"><div class=ch><b>Timeline</b><span class=rt>past 12 h load · next 12 h jobs</span></div><canvas id=cmd-tl></canvas>
<div class=cmdtlk><span><i style="background:#a371f7"></i>GPU</span><span><i style="background:#39d0c0"></i>CPU</span><span><i style="background:#3fb950"></i>RAM</span><span><i style="background:#d29922"></i>planned job</span></div></div>
<div class="cp"><div class=ch><b>Mission control</b><span class=rt>coming up</span></div><div id=cmd-sched></div><div class=ch style="margin-top:10px"><b>Activity</b></div><div id=cmd-act></div></div>
</div></div>
<div class=pane id=pane-dash>
<div class=wrap><div class=left>
<div class=leds id=sys style="display:none">
<div class=ledm><div class=lh><span>CPU</span><b id=n-cpu>–</b></div><canvas id=led-cpu></canvas><div class=ls id=ls-cpu></div></div>
<div class=ledm><div class=lh><span>RAM</span><b><span id=n-ram>–</span></b></div><canvas id=led-ram></canvas><div class=ls id=ls-ram></div></div>
<div class=ledm><div class=lh><span>GPU</span><b id=n-gpu>–</b></div><canvas id=led-gpu></canvas><div class=ls id=ls-gpu></div></div></div>
<div class="dials d4"><div class=dial><canvas id=d-cpu></canvas><canvas id=h-cpu class=hist></canvas></div><div class=dial><canvas id=d-ram></canvas><canvas id=h-ram class=hist></canvas></div><div class=dial><canvas id=d-gpu></canvas><canvas id=h-gpu class=hist></canvas></div><div class=dial><canvas id=d-net></canvas><canvas id=h-net class=hist></canvas></div></div>
<div class=store><div class="box holo"><canvas id=pie3d></canvas><div id=legend class=leg3></div></div>
<div class=tiles id=cards></div></div>
<div class="box grow" style="flex:.5;min-height:96px"><h2>DOWNLOADS</h2>
<div class=pullrow><span class=g>Pull model:</span><input id=pm placeholder="e.g. hf.co/unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_XL"><button class=go onclick="pull()">Pull</button></div>
<div class=scroll id=list></div></div>
<div class="box gpubox"><canvas id=gpuviz></canvas></div>
<div class=errrow id=errrow>
<div class="epill p0" id=ep-p0 onclick="tab('logs')"><b>–</b><span class=lbl>P0<br>CRITICAL</span><span class=ico>🔴</span></div>
<div class=epill id=ep-h onclick="tab('logs')"><b>–</b><span class=lbl>ERRORS<br>LAST HOUR</span><span class=ico>⏱</span></div>
<div class=epill id=ep-d onclick="tab('logs')"><b>–</b><span class=lbl>ERRORS<br>LAST DAY</span><span class=ico>📅</span></div>
<div class="epill go2" onclick="tab('logs')"><b>📜</b><span class=lbl>LOG<br>FILES &gt;&gt;&gt;</span></div></div>
</div>
<div class=right>
<div class="panel cpu"><h3>▾ CPU <span class=g id=cpuavg></span></h3><canvas id=ccpu></canvas><div class=xl><span>1 min</span><span>45 s</span><span>30 s</span><span>15 s</span><span>now</span></div><div id=cpuleg class=leg></div></div>
<div class=row3><div class="panel mem"><h3>▾ Memory and Swap</h3><canvas id=cmem></canvas><div class=xl><span>1 min</span><span>45 s</span><span>30 s</span><span>15 s</span><span>now</span></div><div id=memleg class=leg2></div></div>
<div class="panel net"><h3>▾ Network</h3><canvas id=cnet></canvas><div class=xl><span>1 min</span><span>45 s</span><span>30 s</span><span>15 s</span><span>now</span></div><div id=netleg class=leg2></div></div>
<div class="panel gpu"><h3>▾ Graphics card</h3><canvas id=cgpu></canvas><div class=xl><span>1 min</span><span>45 s</span><span>30 s</span><span>15 s</span><span>now</span></div><div id=gpuleg class=leg2></div></div>
</div><div class="panel gauges"><h3>▾ Gauges <span class=g>· live</span></h3><div class=gzgrid id=gzgrid></div></div>
</div></div>
</div>
<div class=pane id=pane-neural><div class=nnwrap><canvas id=nn-canvas></canvas>
<div class=nntop><b>🧠 MONOLITH · NEURAL NET</b><span class=g id=nn-status>loading brain…</span><input id=nn-q placeholder="search memories… (Enter to fly)" oninput="nnSearch(this.value)" onkeydown="nnSearch(this.value)"><button onclick="nnReset()">⟲ reset view</button><button onclick="nnLoad(true)">↻ reload brain</button></div>
<div class=nnleg id=nn-legend></div><div class=nncard id=nn-card></div>
<div class=nnhelp>scroll = zoom · drag = pan · drag node = move · click = placard · double-click = fly to</div></div></div>
<div class=pane id=pane-sys><div class=cmdstrip onclick="tab('command')" title="open ⌘ Command"></div><div class=sysgrid>
<div class="sc big"><h3>🧠 Top memory users <span class=g>grouped by app · real memory (PSS)</span></h3><div id=s-procs></div></div>
<div class=sc><h3>🌡 Temperatures</h3><canvas id=s-temph class=minichart></canvas><div id=s-temps></div></div>
<div class=sc><h3>💾 Backups</h3><div id=s-backup></div></div>
<div class=sc><h3>⚡ Core clocks <span class=g id=s-freqsub></span></h3><div id=s-freq class=freq></div></div>
<div class=sc><h3>🗄 Disks</h3><div id=s-disk></div><div id=s-smart></div></div>
<div class=sc><h3>🛰 Internet latency</h3><canvas id=s-lat class=minichart></canvas><div id=s-latv></div></div>
<div class=sc><h3>🎮 Graphics card</h3><div id=s-gpu></div><div style="margin-top:.7em"><span class=g>dashboard animation:</span> <button class=ecob id=ecobtn2 onclick="ecoCycle()">⚡ AUTO</button><div class=g style="font-size:.78em;margin-top:.3em">AUTO = smooth while you use it, slower when idle, no glow when the GPU is busy · ECO = always light · MAX = always full</div></div></div>
<div class=sc><h3>🧮 Kernel counters</h3><div id=s-sys></div></div>
</div></div>
<div class=pane id=pane-music><div class=muwrap>
<div class=muhead><b>🎵 MUSIC</b>
<button type=button id=mu-voice-start style="display:none" onclick="muAllowWebStart()">Start synth</button>
<span class=g id=mu-cache style="margin-left:auto"></span><button onclick="toast('refreshing lists…');post('/music/rebuild',{})" title="re-read the free music catalogs">⟳</button></div>
<div class=mugrid><div class=sc><h3>📻 Stations <span class=g id=mu-stn></span></h3><div id=mu-stations></div></div>
<div class=sc style="display:flex;flex-direction:column"><h3 id=mu-lh>Songs</h3><input id=mu-q placeholder="search songs, artists, albums…" oninput="muRenderList()" style="width:100%;margin-bottom:.4em"><div id=mu-list style="flex:1;min-height:0;overflow:auto"></div></div>
<div class=sc id=mu-col><div id=vzpw><canvas id=vz-prev title="the visualizer: click for full screen" onclick="vzOpen()"></canvas><div id=vzpcap><button onclick="event.stopPropagation();vzPick(-1)" title="previous visualizer">‹</button><span id=vzpn></span><button onclick="event.stopPropagation();vzPick(1)" title="next visualizer">›</button></div><div id=vzbtns><button id=vzframefs onclick="event.stopPropagation();monoFrameFs()" title="put the whole MONOLITH dashboard full screen">⛶ FULL SCREEN</button><button id=vzfs onclick="event.stopPropagation();vzOpen()" title="run the visualizer full screen (V)">▶ PREVIEW VISUALIZER</button></div><script>function monoFrameFs(){try{if(document.fullscreenElement)document.exitFullscreen();else document.documentElement.requestFullscreen().catch(function(){})}catch(e){}}function monoFsLabel(){var b=document.getElementById('vzframefs');if(!b)return;var on=document.fullscreenElement===document.documentElement;b.textContent=on?'⛶ EXIT FULL SCREEN':'⛶ FULL SCREEN';b.title=on?'leave full screen (Esc)':'put the whole MONOLITH dashboard full screen'}document.addEventListener('fullscreenchange',monoFsLabel);(function(){var f=document.getElementById('vzframefs'),v=document.getElementById('vzfs');if(!f||!v)return;var s=getComputedStyle(v),a=s.borderTopColor;f.style.borderColor=a;f.onmouseenter=function(){f.style.background=a;f.style.color='#05070d'};f.onmouseleave=function(){f.style.background='';f.style.color=''}})();</script></div>
<div class=hf-div></div>
<div class=hifi><i class="hfs a"></i><i class="hfs b"></i><i class="hfs c"></i><i class="hfs d"></i>
<div id=mu-now></div>
<div class=hf-disp><canvas id=mu-viz></canvas></div>
<div class=hf-mid><div class=hf-scale><i>+12</i><i>0</i><i>−12</i></div><div id=mu-eq class=hf-sl></div></div>
<div class=hf-ctl><div class=hf-tr><button onclick="muPrev()" title="previous">⏮</button><button id=hf-pp class=pp onclick="muToggle()" title="play / pause">▶</button><button onclick="muNext()" title="next">⏭</button></div>
<div id=mu-pre class=hf-pre></div><div class=hf-knob id=hf-knob title="volume (drag or scroll)"><div class=hf-kcap id=hf-kcap></div></div></div></div>
</div></div></div></div></div></div>
<div class=pane id=pane-art><div class=artwrap>
<div class=arthead><b>🧪 ARTIFACTS</b><span class=g id=art-sub></span>
<span style="margin-left:auto"></span><input id=art-args placeholder="arguments (optional)" style="max-width:220px"><button class=usbbtn onclick="artRun()" title="Ctrl+Enter">▶ Run</button><button onclick="artStop()">■ Stop</button>
<button id=art-save class=go onclick="artSave()" title="Ctrl+S" disabled>💾 Save</button><button onclick="artPreview(true)" title="open the page in its own tab">↗ open</button><button onclick="openF(ART.full||'~/monolith/artifacts')">📂</button><button onclick="artDel()" title="moves to .trash">🗑</button></div>
<div class=artgrid><div class=sc><h3>📄 Files</h3><input id=art-newname placeholder="＋ new file, e.g. snake.html ↵" onkeydown="if(event.key==='Enter')artNew()" style="width:100%;margin-bottom:.4em"><div id=art-files></div><h3 style="margin-top:.8em">⏱ Runs</h3><div id=art-runs></div></div>
<div class=sc style="display:flex;flex-direction:column"><h3 id=art-name>pick a file on the left</h3><textarea id=art-ed readonly spellcheck=false placeholder="MONOLITH saves code here with save_artifact — or write your own" oninput="ADIRTY=true;document.getElementById('art-name').classList.add('dirty')"></textarea></div>
<div class=sc style="display:flex;flex-direction:column"><h3 id=art-outh>▶ Output</h3><pre id=art-out>Press ▶ Run for programs (.py .sh .js …) — they run as you, not root, and stop after 2 minutes.
HTML pages preview here live, in a locked sandbox.</pre><iframe id=art-frame sandbox="allow-scripts allow-forms allow-modals allow-popups allow-pointer-lock" style="display:none"></iframe>
<div style="display:flex;gap:.4em;margin-top:.4em"><input id=art-in placeholder="type input for the running program — Enter sends" onkeydown="if(event.key==='Enter')artInput()"><button onclick="artInput()">send</button></div></div></div></div></div>
<div class=pane id=pane-harness><div class=addwrap><div class=cmdstrip onclick="tab('command')" title="open ⌘ Command"></div><div class=addhead><b>🛠 Harness</b>
<span class=hsw><button id=hv-inst class=act onclick="hView('inst')">Installed</button><button id=hv-store onclick="hView('store')" style="font-weight:bold;color:#3fb950">🧩 ADD EXTENSIONS</button></span>
<span class=g id=h-sub>loading…</span><span style="margin-left:auto"></span>
<label class=g><input type=checkbox id=h-on style="flex:none;width:auto" onchange="hSet('harness',this.checked)"> Harness on</label>
<button onclick="window.open('/harness/open','_blank')">Open DSH ↗</button></div>
<div class=hchat><b>CHAT APP</b><span class=g>the 🤖 MONOLITH tab shows one, the other is stopped:</span>
<button id=hc-dsh onclick="hChat('dsh')">🐋 DeepSeek Harness</button><button id=hc-openwebui onclick="hChat('openwebui')">💬 Open WebUI</button><span class=g id=hc-note></span></div>
<div class=hchat id=hwebui style="margin-top:.5em;flex-wrap:wrap"><b>AUTO-UPDATE</b><span class=g id=wu-msg>…</span><span style="margin-left:auto"></span>
<label class=g><input type=checkbox id=wu-all style="flex:none;width:auto" onchange="wuSet('everything_nightly',this.checked)"> Update everything every night</label>
<label class=g><input type=checkbox id=wu-night style="flex:none;width:auto" onchange="wuSet('webui_nightly',this.checked)"> incl. Open WebUI</label>
<button onclick="wuGo()">⬆ Update everything now</button>
<div class=g id=wu-list style="flex-basis:100%;font-size:.85em;margin-top:.3em"></div></div>
<div class=hchat id=hengines style="margin-top:.5em;border-color:#58a6ff;background:rgba(88,166,255,.07);flex-wrap:wrap"><b style="color:#79c0ff">🧩 ENGINES</b><span class=g>one door per kind of work; pick what sits behind it. Every app (chat, agents, Studio) uses the door, so switching changes nothing in them.</span>
<div id=en-rows style="flex-basis:100%;margin-top:.3em"></div></div>
<div class=hchat id=hboost style="margin-top:.5em;border-color:#f0883e;background:rgba(240,136,62,.07);flex-wrap:wrap"><b style="color:#ffa657">⚡ ENGINE BOOST</b><span class=g>PolyStrata (Strata engine) beside llama.cpp</span>
<span id=sb-modes><button data-m=off onclick="sbSet('off')" title="No gate: llama.cpp answers everything, exactly as before">Off</button><button data-m=on onclick="sbSet('on')" title="Every slot PolyStrata can serve goes to PolyStrata">On</button><button data-m=auto onclick="sbSet('auto')" title="A slot goes to PolyStrata only where a race on THIS computer showed it faster with right answers; anything it can't handle (images, other models) stays on llama.cpp">Auto</button></span>
<button id=sb-install onclick="sbSet('install')" title="Download PolyStrata's latest release and set it up for every slot it can serve (uses your model files in place)">⬇ Install</button>
<button id=sb-race onclick="sbSet('race')" title="Measure both engines on the same prompt now (a few minutes). Auto also races by itself when the hardware, an engine or a model changes, while the brain is idle">🏁 Race now</button>
<div id=sb-info style="flex-basis:100%;margin-top:.3em;font-size:.88em" class=g>checking…</div></div>
<div class=hchat id=haddons style="margin-top:.5em;border-color:#a371f7;background:rgba(163,113,247,.07)"><b style="color:#d2a8ff">ADD-ONS</b>
<button id=ha-searxng onclick="haSet('searxng')" title="Private web search for the agent, Hermes and Open WebUI">🔎 Web search (SearXNG)</button>
<button id=ha-hermes onclick="haSet('hermes')" title="Nous Research's agent: tools, memory, skills, on your own brain">⚕ Hermes agent</button>
<button id=ha-comfyui onclick="haSet('comfyui')" title="ComfyUI: draw pictures, make video and 3D on your GPU (Studio tab)">🎨 ComfyUI</button>
<button id=ha-blender onclick="haSet('blender')" title="Blender 3D (latest); agents can script it with blender_run">🧊 Blender</button>
<span id=ha-mem class=g title="MONOLITH memory: one door to the memory database for every harness (127.0.0.1:8834)">🧠 memory…</span>
<span class=g id=ha-note>checking…</span></div>
<div id=ha-help class=g style="display:none;margin:.4em .2em 0;font-size:.85em;line-height:1.5"></div>
<div class=hchat id=hhands style="margin-top:.5em;border-color:#3fb950;background:rgba(63,185,80,.06);flex-wrap:wrap"><b style="color:#7ee787">🖐 HANDS</b><span class=g id=hh-st>checking…</span>
<div id=hh-perm style="flex-basis:100%;display:flex;gap:.9em;flex-wrap:wrap;margin-top:.3em"></div>
<details style="flex-basis:100%;margin-top:.3em"><summary class=g style="cursor:pointer">Terminal commands that run without asking (one per line; a line matches that command and anything after it)</summary><textarea id=hh-cmds rows=6 style="width:100%;margin-top:.3em;font-family:ui-monospace,monospace"></textarea><button onclick="hhSaveCmds()">Save list</button></details>
<div id=hh-wait style="flex-basis:100%;margin-top:.3em"></div></div>
<div class=hchat id=hprompt style="margin-top:.5em;border-color:#d29922;background:rgba(210,153,34,.06);flex-wrap:wrap"><b style="color:#e3b341">📜 BASE PROMPT</b><span class=g id=bp-note>what every model and harness on MONOLITH is told first (Open WebUI, DSH, Hermes, the agent, the swarm)</span>
<textarea id=bp-text rows=10 style="flex-basis:100%;width:100%;margin-top:.4em;font-family:ui-monospace,monospace;font-size:.85em"></textarea>
<div style="flex-basis:100%;display:flex;gap:.5em;margin-top:.3em"><button onclick="bpSave()">💾 Save and apply everywhere</button><button onclick="bpReset()">↺ Back to MONOLITH's</button></div></div>
<div class=hchat id=hskills style="margin-top:.5em;border-color:#a371f7;background:rgba(163,113,247,.06);flex-wrap:wrap"><b style="color:#d2a8ff">🧩 SKILLS</b><span class=g id=sk-note>saved procedures every model and harness can reuse (neural net kind "skill" + ~/.agents/skills). After the same action happens 3 times, MONOLITH asks: make it a skill?</span>
<div id=sk-sugg style="flex-basis:100%;margin-top:.3em"></div><div id=sk-list style="flex-basis:100%;margin-top:.3em;font-size:.88em"></div></div>
<div class=hchat id=hswarm style="margin-top:.5em;border-color:#58a6ff;background:rgba(88,166,255,.06);flex-wrap:wrap"><b style="color:#79c0ff">🐝 SWARM</b><span class=g>named workers run at the same time on your brain with Hands and the neural net, then @verifier checks them</span>
<div style="flex-basis:100%;display:flex;gap:.5em;margin-top:.4em"><input id=sw-goal placeholder="Give the swarm a job, e.g. compare 3 marine VHF radios under $300 and save the best pick to memory" style="flex:1" onkeydown="if(event.key==='Enter')swGo()"><button onclick="swGo()">🐝 Start</button></div>
<div id=sw-runs style="flex-basis:100%;margin-top:.4em"></div></div>
<div class=hupd id=hupd><b id=hu-t>HARNESS UPDATES</b><span id=hu-msg class=g>…</span><span style="margin-left:auto"></span>
<label class=g><input type=checkbox id=hu-night style="flex:none;width:auto" onchange="huNight(this.checked)"> Update the harness every night</label>
<button onclick="huCheck()">⟳ Check</button><button id=hu-go class=upgo style="display:none" onclick="huGo()">⬆ Update harness</button><div id=hu-list class=g style="flex-basis:100%"></div></div>
<div id=h-inst style="display:flex;flex-direction:column;gap:.6em;min-height:0;flex:1">
<div class=hcost id=h-cost></div>
<div style="display:flex;gap:.6em;align-items:center"><span class=g>DeepSeek Harness (DSH) running on your MONOLITH brain. Tick a plugin to switch it on or off. DSH restarts by itself, which takes about 30 seconds.</span><span style="margin-left:auto"></span><button onclick="hAll(true)">All on</button><button onclick="hAll(false)">All off</button></div>
<div class=addlist id=h-list></div></div>
<div id=h-store style="display:none;flex-direction:column;gap:.6em;min-height:0;flex:1">
<div class=hbar><input id=hs-q placeholder="search 16,000+ DSH extensions…" oninput="clearTimeout(HS.t);HS.t=setTimeout(()=>hStore(true),250)">
<select id=hs-show onchange="hStore(true)"><option value=compatible>Works with your DSH</option><option value=untested>…plus untested</option><option value=all>Everything</option></select>
<select id=hs-sort onchange="hStore(true)"><option value=stars>Most stars</option><option value=new>Recently updated</option><option value=name>Name</option></select>
<button onclick="hExt({action:'refresh'})" title="read all the plugin directories again">↻ Refresh catalog</button><span class=g id=hs-meta></span></div>
<div class=hcats id=hs-cats></div>
<div class=hgrid id=hs-grid></div>
<div style="text-align:center;padding:.6em"><button id=hs-more onclick="hStore(false)" style="display:none">Load more</button></div></div>
</div></div>
<div id=hdet class=mbg onclick="if(event.target===this)this.classList.remove('open')"><div class=mwin style="height:auto;max-height:90vh;width:min(1100px,94vw);overflow:auto;padding:1.2em" id=hdet-body></div></div>
<div class=pane id=pane-bk><div class=bkwrap><div class=cmdstrip onclick="tab('command')" title="open ⌘ Command"></div>
<div class=bkhead><b>💾 BACKUPS</b><span class=g id=bk-sub>reading Timeshift…</span>
<input id=bk-comment placeholder="comment for a new snapshot (optional)" style="max-width:320px;margin-left:auto"><button class=go onclick="bkSnap()">📸 Snapshot now</button>
<button class=usbbtn onclick="bkUsbOpen('all')">🔌 Make rescue / restore USB stick</button></div>
<div class=bkgrid><div class=sc><h3>🗄 Backup drive</h3><div id=bk-drive></div></div>
<div class="sc bksn"><h3>📸 Every snapshot <span class=g id=bk-n></span><button style="float:right" onclick="bkSize('ALL')">📏 measure ALL</button></h3><div id=bk-list></div></div>
<div class=sc><h3>🧰 Rescue kit <span class=g id=kit-sub></span></h3><div class=kitbtns style="display:flex;gap:.4em;flex-wrap:wrap;margin-bottom:.4em">
<button class=go onclick="kitAct('get',['all'])">⬇ get / update ALL</button><button onclick="kitAct('verify')">✔ verify all</button><button onclick="kitAct('scan')">⟳ find ISOs</button><button onclick="kitAct('open')">📂 open</button><button onclick="kitAct('cancel')">✕ stop queue</button></div>
<div id=kit-list></div><h3 style="margin-top:.7em">💿 ISOs found on this PC <span class=g id=kit-scan></span></h3><div id=kit-found></div></div>
<div class=sc><h3>🛟 How to restore</h3><pre id=bk-guide class=nnlong style="font-size:.8em"></pre><h3 style="margin-top:.8em">🧠 Brain dumps</h3><div id=bk-dumps></div></div></div>
<div id=bk-usbjob></div></div></div>
<div id=usbmodal class=mbg onclick="if(event.target===this)bkUsbClose()"><div class=mwin style="height:auto;max-height:86vh;width:min(760px,94vw)"><div class=mhead><span id=m-title>🔌 MAKE RESCUE / RESTORE USB STICK</span><button style="margin-left:auto" onclick="bkUsbClose()">✕</button></div><div id=usbbody style="overflow:auto"></div></div></div>
<div class=pane id=pane-dl><div class=dlwrap>
<div class=dlhead>
<div class=dlstat><div class=g>TOTAL SPEED</div><div class=bignum id=dl-speed>–</div><div class=g id=dl-sub></div></div>
<div class=dlchart><canvas id=c-total></canvas><div class=xl><span>3 min</span><span>2 min</span><span>1 min</span><span>now</span></div><div id=dl-leg class=leg2></div></div>
</div>
<div class=dlgrid id=dlgrid></div></div></div>
<div class=pane id=pane-add><div class=addwrap><div class=addhead><b>🧩 Add-ons</b><span class=g id=add-sub>scanning…</span>
<input id=add-q placeholder="filter…" oninput="renderAdd()" style="max-width:260px;margin-left:auto"></div><div class=addlist id=addlist></div></div></div>
<div class=pane id=pane-logs><div class=logs><div class=loglist><div style="display:none"><span id=errsub></span><span id=qline></span><div id=p0list></div><div id=errs></div><div id=resolved></div></div><div id=loglist>loading…</div></div>
<div class=logview><div class=logbar><button class=fbtn title="open this log's folder" onclick="if(LOGP)openF(LOGP.slice(0,LOGP.lastIndexOf('/')))">📁</button><b id=logname class=g>pick a log on the left</b><span style="margin-left:auto"></span>
<label class=g><input type=checkbox id=allold style="flex:none;width:auto" onchange="loadLogs()"> show older logs</label>
<label class=g><input type=checkbox id=onlyerr style="flex:none;width:auto" onchange="renderLog()"> errors only</label>
<label class=g><input type=checkbox id=follow checked style="flex:none;width:auto"> follow live</label>
<button onclick="showLog(true)">↻ Refresh</button><button id=clrbtn onclick="clearLogs()" title="archive a copy, then empty every log">🧹 Clear logs</button></div><div id=logmore style="padding:.3em .8em"></div><pre id=logtext></pre></div></div></div>
<div id=ndbg onclick="ndHide()"></div><div class=ndw id=ndw><div class=nd id=nd><span class=ndd id=ndd title="Needle: not checked yet"></span><input id=ndq placeholder="Type a command, like: put on some jazz" title="Needle command box: press / and type, for example: put on jazz" autocomplete=off spellcheck=false onkeydown="if(event.key==='Enter')ndGo();if(event.key==='Escape'){this.blur();ndHide()}" onfocus="ndHelp()"><span class=ndi onclick="ndHelp(true)" title="what can I say?">?</span><div id=ndpop></div></div></div>
<div class=pane id=pane-lib><div class=libbar id=libbar><button data-ls=kiwix onclick="libSec('kiwix')">📚 Kiwix library</button><button data-ls=eng onclick="libSec('eng')">🔧 Engines</button><a class=libpop id=libpop href="/engines" target=_blank title="open this section in its own tab">↗</a></div>
<div class=libsec id=ls-kiwix><div class=svcdown id=sd-lib><div><div class=sdi>📚</div><b>The Library is not answering</b><p>Nothing is listening on <code>localhost:8890</code>, so there is nothing to show yet. Kiwix (the offline Wikipedia server) is probably stopped. Start it from the Add-ons tab; this page loads by itself as soon as it answers.</p><button onclick="tab('add')">🧩 Open Add-ons</button> <button onclick="svcRetry('lib')">↻ Try again</button></div></div><iframe id=f-lib data-src="http://localhost:8890"></iframe></div>
<div class=libsec id=ls-eng><iframe id=f-eng data-src="/engines"></iframe></div>
<div class=libsec id=ls-gen><div class=lgtop><b id=lg-h></b><span id=lg-n></span><input id=lg-q placeholder="filter…" oninput="lgRender()" autocomplete=off spellcheck=false><button onclick="document.getElementById('lg-up').click()">＋ Add files</button><input type=file id=lg-up multiple hidden onchange="lgSend(this.files);this.value=''"></div>
<div id=lg-list ondragover="event.preventDefault()" ondrop="event.preventDefault();lgSend(event.dataTransfer.files)"></div>
<div id=lg-view><div class=lgvbar><button onclick="lgClose()">‹ Back to the shelf</button><b id=lg-vt></b><a id=lg-vo target=_blank>open in its own tab ↗</a></div><div id=lg-vbody></div></div></div></div>
<div class=pane id=pane-ai><div id=nboot><canvas id=nb-c></canvas><div class=nb-scan></div><div class=nb-vig></div>
<div class=nb-hud><i class="nb-cn tl"></i><i class="nb-cn tr"></i><i class="nb-cn bl"></i><i class="nb-cn br"></i>
<div class=nb-top><span class=nb-tag>SYS//MONOLITH</span><span id=nb-title class=nb-title data-t="NEURAL CORE BOOT SEQUENCE">NEURAL CORE BOOT SEQUENCE</span><span class=nb-tag id=nb-clock>T+00:00</span></div>
<div class=nb-left><div class=nb-h>// LINK DIAGNOSTICS</div><div id=nb-info></div></div>
<div class=nb-right><div class=nb-h>// SYNAPTIC LOG</div><div id=nb-log></div></div>
<div class=nb-bot><div class=nb-pct><span id=nb-pct>00</span><small>%</small></div><div class=nb-barw><div class=nb-lab><span id=nb-stage>INITIALIZING</span><span id=nb-eta></span></div><div class=nb-bar><i id=nb-fill></i><b id=nb-tick></b></div>
<div class=nb-seg id=nb-seg></div></div><button class=nb-hide onclick="NB.hide()">HIDE ▸</button></div>
<div id=nb-done>LINK ESTABLISHED</div></div></div><div class=svcdown id=sd-ai><div><div class=sdi>🤖</div><b>The chat is not answering yet</b><p>The chat app you picked in the Harness tab (DeepSeek Harness or Open WebUI) is stopped or still starting. Right after switching, give it about 30 seconds; this page loads by itself as soon as it answers.</p><button onclick="tab('harness')">🛠 Harness tab</button> <button onclick="svcRetry('ai')">↻ Try again</button></div></div><iframe id=f-ai data-src="http://localhost:8080" allow="clipboard-read; clipboard-write; microphone; camera"></iframe></div>
<div class=pane id=pane-term><div style="display:flex;flex-direction:column;height:calc(100vh - 150px);padding:10px 14px;gap:6px">
<div class=g style="font-size:.85em">A real terminal on this computer (you, not root). Paste commands here; <code>sudo</code> asks for your password as usual. Only reachable from this computer.</div>
<iframe id=f-term title="terminal" style="flex:1;width:100%;border:1px solid #30363d;border-radius:8px;background:#0d1117"></iframe>
<div class=g id=term-note style="display:none">The terminal is not running. Update MONOLITH (it installs it), or: <code>sudo /opt/monolith/tools/monolith-term-setup</code></div></div></div>
<div class=pane id=pane-studio><div style="display:flex;flex-direction:column;height:calc(100vh - 150px);padding:10px 14px;gap:6px">
<div style="display:flex;gap:.5em;align-items:center;flex-wrap:wrap"><b style="color:#d2a8ff">🎨 STUDIO</b><span class=g id=st-note>ComfyUI: pictures, video and 3D on your own GPU. Pictures save to ~/Pictures/MONOLITH. Every agent can draw too (draw_image) and drive Blender (blender_run).</span>
<span style="margin-left:auto"></span><input id=st-q placeholder="Quick draw: describe a picture" style="width:28em" onkeydown="if(event.key==='Enter')stDraw()"><button onclick="stDraw()">🖌 Draw</button></div>
<iframe id=f-studio title="ComfyUI" style="flex:1;width:100%;border:1px solid #30363d;border-radius:8px;background:#0d1117"></iframe>
<div class=g id=studio-off style="display:none">ComfyUI is off. Switch it on in the Harness tab (Add-ons → 🎨 ComfyUI). The first start installs it and starts downloading Z-Image-Turbo (about 21 GB).</div></div></div>
<div class=pane id=pane-models><div class=mdl-wrap><div class=cmdstrip onclick="tab('command')" title="open ⌘ Command"></div>
<div class=mdl-head><b>🧬 MODELS</b><span class=g id=mdl-sub>looking…</span>
<input id=mdl-q placeholder="filter installed…" oninput=mdlRender()>
<div class=mdl-views><button id=mv-mine class=on onclick="mdlView('mine')">SLOTS &amp; INSTALLED</button><button id=mv-lib onclick="mdlView('lib')">📚 LIBRARY</button></div></div>
<div class=mdl-scroll id=mdl-mine>
<div id=mdl-eng style="display:none;margin:4px 0 8px;padding:8px 12px;border:1px solid #d29922;border-radius:8px;background:rgba(210,153,34,.1);color:#e3b341"></div>
<div class=mdl-h>BRAIN SLOTS</div><div class=mslots id=mslots></div>
<div class=mdl-h>WHERE THE SLOTS SHOW UP</div><div class=mhar id=mhar></div>
<div id=mdl-dlwrap style="display:none"><div class=mdl-h>DOWNLOADS</div><div id=mdl-dl></div></div>
<div class=mdl-h>INSTALLED <span id=mdl-n></span></div><div id=mdl-inst></div>
</div>
<div class="mdl-scroll mlib" id=mdl-lib style="display:none">
<div class=mdl-head style="margin:0 0 8px"><input id=ml-q placeholder="search Hugging Face (e.g. qwen, glm, unsloth coder)…" onkeydown="if(event.key==='Enter')libFind()"><button class=mbtn onclick=libFind()>Search</button><span class=g id=ml-sub></span></div>
<div id=ml-list></div></div>
</div></div>
<div id=aboutm class=mbg onclick="if(event.target===this)this.classList.remove('open')"><div class="mwin about" style="height:auto;max-height:88vh;width:min(1000px,94vw);overflow:auto">
<div class=mhead><span>⬛ MONOLITH <b style="color:#a371f7">8.5</b></span><button style="margin-left:auto" onclick="document.getElementById('aboutm').classList.remove('open')">✕</button></div>
<div style="padding:.2em .4em 1em"><div class=g id=about-ver></div>
<div class=upbox id=upbox><b>UPDATES</b> <span id=up-msg class=g>…</span><span style="margin-left:auto"></span>
<label class=g><input type=checkbox id=up-night style="flex:none;width:auto" onchange="upSet(this.checked)"> Update every night <span id=up-at></span></label>
<button onclick="upCheck()">⟳ Check for updates</button><button id=up-go class=upgo style="display:none" onclick="upApply()">⬆ Update now</button>
<div id=up-list class=g style="flex-basis:100%"></div></div><h2>MONOLITH's home. Everything offline, everything in ~/monolith.</h2>
<div class=feat>
<div><b>🤖 AI Chat</b><p>MONOLITH FAST and HIGH in Open WebUI 0.13.4, with brain boot, tools, live charts (Visualizations) and code that saves to Artifacts.</p></div>
<div><b>🧬 Models</b><p>Four brain slots, LOW · MEDIUM · HIGH · ULTRA. Drag any installed model into one and every chat app (DSH, Open WebUI, the agent) gets it. Live downloads with resume, and a Hugging Face library that marks what fits your cards.</p></div>
<div><b>📚 Library</b><p>Kiwix shelf of 51 books, 12 drag-and-drop collections (reference, repair, medical, survival, money, books, movies, cartoons, maps, audio, games, rescue).</p></div>
<div><b>🧪 Artifacts</b><p>Code MONOLITH writes lands in ~/monolith/artifacts. Edit, run as you with live input, preview pages in a locked sandbox, every version kept.</p></div>
<div><b>🎵 Music</b><p>MONOLITH Synth composes chill synth house live, forever, zero disk. Plus thousands of free songs, one station per genre, saved offline as you play. EQ + mini player on every tab.</p></div>
<div><b>🧠 Neural Net</b><p>MONOLITH's brain as a living map: neurons by category, synapses, meaning links. Always visible.</p></div>
<div><b>📊 Dashboard</b><p>CPU, RAM, GPU and network dials, 16 analog gauges, smooth live charts, disk pie, error counters.</p></div>
<div><b>🛰 System</b><p>Top memory users, temperatures, NVMe health, core clocks, internet latency, kernel counters, graphics card.</p></div>
<div><b>💾 Backups</b><p>Every Timeshift snapshot, snapshot-now, restore USB stick, and a fully offline Rescue Kit (Mint, Zorin, Ventoy, Rescuezilla, SystemRescue…).</p></div>
<div><b>⬇ Downloads · 🧩 Add-ons · 📜 Logs</b><p>Multi-thread download tracking with resume, every service and container, every error logged and explained.</p></div>
<div><b>🎨 Themes</b><p>Eight colour themes from the 🎨 button: Neon Ice, Synthwave, Amber CRT, Phosphor, Ember, Deep Sea, Command (purple), Ghost.</p></div>
<div><b>🪡 Needle commands</b><p>Type what you want in the ⌘ box (or press /): “put on jazz”, “synthwave theme”, “unload monolith”, “look up penicillin”, “how much vram”. A 35 MB model on the CPU turns it into an action. No GPU, no internet.</p></div>
<div><b>⛶ Visualizer</b><p>Music → ⛶ Visualizer (or V): full-screen visuals driven by the song that's playing. ← → switch, Esc exits. #1 Neon Horizon, #2 Event Horizon (a black hole that bends light around the music), #3 Fractal Bloom (a kaleidoscope that folds into itself), #4 Plasma Storm (a plasma globe wired to the song), #5 Pulsar Ridges (the last seconds of the song as a mountain range of light), #6 Aurora (northern lights over a lake), #7 Warp Tunnel (fly through a tunnel built from the song). The one you pick stays picked and plays in the Now playing panel as a live preview.</p></div>
<div><b>🔧 Library › Engines</b><p>Offline gasoline and diesel engine reference (58 engines, 17 field guides), searchable and printable. Firing orders, oil, valve lash, weak points and service tips.</p></div>
<div><b>🎮 Games</b><p>All 923 free games from Ubuntu's repos with drag-to-install, plus a TOP pack. Launchers and offline installers in ~/monolith/games.</p></div>
</div>
<p class=g style="margin-top:1em;font-size:.82em">Built for MONOLITH (i9-13900KF · 64 GB · RTX 3050). See Logs for diagnostics.</p></div></div></div>
<div id=modal class=mbg onclick="if(event.target===this)closeCat()"><div class=mwin><div class=mhead><span id=m-title></span><input id=m-q placeholder="search available…" oninput="renderCat()"><button onclick="closeCat()">✕</button></div>
<div class=mcols><div class=mcol id=c-av><h4>🌐 AVAILABLE <span class=g id=n-av></span> <span class=g style="float:right">drag → to download</span></h4><div class=mlist id=l-av></div></div>
<div class="mcol drop" id=c-dl ondragenter="dragIn(event)" ondragover="dragIn(event)" ondragleave="dragOut(event)" ondrop="dropGet(event)"><h4>⬇ DOWNLOADING <span class=g id=n-dl></span></h4><div class=mlist id=l-dl></div><div class=dz>⤓ drop here to download</div></div>
<div class=mcol id=c-have><h4>✅ HAVE <span class=g id=n-have></span></h4><div class=mlist id=l-have></div></div></div></div></div>
<div id=themem class=mbg onclick="if(event.target===this)this.classList.remove('open')"><div class="mwin about" style="height:auto;max-height:88vh;width:min(860px,94vw);overflow:auto">
<div class=mhead><span>🎨 COLOUR THEME</span><button style="margin-left:auto" onclick="document.getElementById('themem').classList.remove('open')">✕</button></div>
<div style="padding:.2em .4em 1em"><div class=feat id=themelist></div>
<p class=g style="margin-top:1em;font-size:.82em">Red, amber and green keep their meaning in every theme. Picking a theme reloads the page; music carries on with your next click.</p></div></div></div>
<div id=viz onmousemove="vzHud()" onclick="vzHud()"><canvas id=vz-c></canvas><button id=vz-x onclick="vzClose()" title="exit (Esc)">✕</button><div id=vz-hud><button onclick="vzGo(-1)" title="previous visualization (←)">◀</button><span id=vz-name></span><button onclick="vzGo(1)" title="next visualization (→)">▶</button><span id=vz-dots></span><span id=vz-title></span><button onclick="muPrev()" title="previous song">⏮</button><button id=vz-pp onclick="muToggle()" title="play / pause (space)">▶</button><button onclick="muNext()" title="next song (N)">⏭</button></div></div>
<div id=toast></div>
<script>
// ================= GPU eco mode: one frame governor for every animated canvas =================
var ECO={mode:(function(){try{return localStorage.getItem('mono-eco')||'auto'}catch(e){return 'auto'}})(),lastInput:performance.now(),last:{},glow:true};
['mousemove','mousedown','wheel','keydown','touchstart'].forEach(ev=>window.addEventListener(ev,()=>{ECO.lastInput=performance.now()},{passive:true}));
function ecoFps(){if(document.hidden)return 0;if(ECO.mode==='max')return 60;const active=performance.now()-ECO.lastInput<3000;
const gbusy=G&&G.gpu_now&&G.gpu_now.util>80;if(ECO.mode==='eco')return active?30:8;return active?60:(gbusy?8:20)}
function ecoGlow(){if(ECO.mode==='max')return true;if(ECO.mode==='eco')return performance.now()-ECO.lastInput<3000;const gbusy=G&&G.gpu_now&&G.gpu_now.util>80;return !(gbusy&&performance.now()-ECO.lastInput>3000)}
function ecoTick(key){const fps=ecoFps();if(!fps)return false;const now=performance.now();if(now-(ECO.last[key]||0)<1000/fps-3)return false;ECO.last[key]=now;ECO.glow=ecoGlow();return true}
// glow switch: when off, every shadowBlur becomes 0 (glow is the most expensive part of drawing)
(function(){const d=Object.getOwnPropertyDescriptor(CanvasRenderingContext2D.prototype,'shadowBlur');if(!d||!d.set)return;
Object.defineProperty(CanvasRenderingContext2D.prototype,'shadowBlur',{configurable:true,get(){return d.get.call(this)},set(v){d.set.call(this,ECO.glow?v:0)}})})();
function ecoCycle(){ECO.mode={auto:'eco',eco:'max',max:'auto'}[ECO.mode];try{localStorage.setItem('mono-eco',ECO.mode)}catch(e){}ecoBadge()}
function ecoBadge(){const b2=document.getElementById('ecobtn2');if(b2){b2.textContent=`⚡ ${ECO.mode.toUpperCase()} · ${ecoFps()}fps${ECO.glow?'':' · no glow'}`;b2.className='ecob '+ECO.mode}const b=document.getElementById('ecobtn');if(!b)return;const fps=ecoFps();b.textContent=`⚡ ${ECO.mode.toUpperCase()} · ${fps}fps${ECO.glow?'':' · no glow'}`;b.className='ecob '+ECO.mode}
setInterval(ecoBadge,1000);

const gb=b=>b>=1e9?(b/1e9).toFixed(2)+' GB':(b/1e6).toFixed(1)+' MB';
const t=s=>{if(s==null)return'--';s=Math.round(s);const h=Math.floor(s/3600),m=Math.floor(s%3600/60);return h?h+'h '+m+'m':m+'m '+(s%60)+'s'};
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
// jq(): for a value inside onclick="f('…')": escape it as a JS string first, then for the HTML attribute
const jq=s=>esc(String(s??'').replace(/\\/g,'\\\\').replace(/'/g,"\\'").replace(/\r?\n/g,'\\n'));
const open_={};
function toast(m){const e=document.getElementById('toast');e.textContent=m;e.style.display='block';setTimeout(()=>e.style.display='none',5000)}
var HSTATE=null,HS={page:0,cat:'',items:[],t:0,busy:false},HJOB=0;
function hView(v){for(const k of ['inst','store']){document.getElementById('h-'+k).style.display=k===v?'flex':'none';document.getElementById('hv-'+k).classList.toggle('act',k===v)}
try{localStorage.setItem('mono-hview',v)}catch(e){}if(v==='store'&&!HS.items.length)hStore(true)}
function hTok(n){return n==null?'?':n>=1000?(n/1000).toFixed(1)+'K':String(n)}
async function hLoad(){haLoad();const el=document.getElementById('h-list');try{const s=await fetch('/harness/state').then(r=>r.json());HSTATE=s;
document.getElementById('h-on').checked=!!s.enabled;
for(const k of ['dsh','openwebui'])document.getElementById('hc-'+k).classList.toggle('act',s.chat===k);
{const u=s.updates,g=s.upgrade||{},box=document.getElementById('hupd'),ready=!!(u&&u.ready)&&g.state!=='updating';box.classList.toggle('ready',ready);
document.getElementById('hu-t').textContent=g.state==='updating'?'UPDATING…':(ready?'⬆ UPDATE READY':'HARNESS UPDATES');document.getElementById('hu-go').style.display=ready?'inline-block':'none';
let m=g.state==='updating'?g.message:(g.state==='error'?g.message:(ready?'':'Up to date'+(u&&u.checked?' · checked '+new Date(u.checked*1000).toLocaleString():'')));
let L=[];if(u){if(u.dsh.target!==u.dsh.current)L.push('DSH '+u.dsh.current+' → <b style="color:#e6edf3">'+esc(u.dsh.target)+'</b>');
for(const p of u.plugins||[])L.push(esc(p.name)+' '+esc(p.current)+' → <b style="color:#e6edf3">'+esc(p.target)+'</b>'+(p.checked?'':' <span class=g>(no declared range; the trial start checks it)</span>'));
if(u.dsh.latest!==u.dsh.target&&(u.dsh.blocked||[]).length)L.push('<span class=bad>DSH '+esc(u.dsh.latest)+' is out, waiting for: '+u.dsh.blocked.map(b=>esc(b.name)).join(', ')+'</span>')}
document.getElementById('hu-msg').textContent=m||'';document.getElementById('hu-list').innerHTML=L.length&&(ready||L.some(x=>x.includes('waiting')))?L.join(' · '):'';
document.getElementById('hu-night').checked=s.harness_nightly!==false;if(g.state==='updating'){clearTimeout(HJOB);HJOB=setTimeout(hLoad,3000)}}
document.getElementById('hc-note').textContent=s.chat==='dsh'?'DeepSeek Harness is your chat. Open WebUI is stopped.':'Open WebUI is your chat. DeepSeek Harness is stopped.';
const on=s.plugins.filter(p=>p.on).length;document.getElementById('h-sub').textContent=!s.installed?'not installed yet: run ./install.sh':(!s.enabled?'switched off':(s.service==='active'?'running':'starting… ('+s.service+')')+' · '+on+' of '+s.plugins.length+' plugins on · DSH '+s.dsh_version);
let est=s.base_cost||0;for(const p of s.plugins)if(p.on&&p.cost)est+=p.cost;const used=s.overhead||est,ctx=s.context||16384,pct=Math.min(100,Math.round(used*100/ctx));
document.getElementById('h-cost').innerHTML=`<b>DSH sends ${s.overhead?'':'about '}${hTok(used)} tokens with every message</b> before your own words: its instructions plus the tools of the plugins that are on. That is <b>${pct}%</b> of your ${hTok(ctx)} context.${s.overhead?' <span class=g>(measured '+esc(s.overhead_at||'')+')</span>':' <span class=g>(estimate until your first DSH chat measures it)</span>'}<div class=bar><i style="width:${pct}%"></i></div>`;
const j=s.job;if(j&&j.status==='running'&&Date.now()/1000-j.at<900){document.getElementById('h-sub').textContent+=' · '+j.action+'ing '+j.name+'…';clearTimeout(HJOB);HJOB=setTimeout(hLoad,3000)}
el.innerHTML=s.plugins.map(p=>`<label style="display:flex;gap:.8em;align-items:flex-start;padding:.7em .4em;border-bottom:1px solid #ffffff14;cursor:pointer"><input type=checkbox style="flex:none;width:auto;margin-top:.25em" ${p.on?'checked':''} onchange="hSet('${jq(p.id)}',this.checked)"><span style="flex:1"><b>${esc(p.title)}</b> <span class=g>${esc(p.version||'')}</span>${p.installed?'':' <span class=bad>(not installed)</span>'}${p.model_route?' <span class=g>· required for the local model</span>':''}${p.extra?' <span class="hb info">added from the store</span>':''}<br><span class=g>${esc(p.why)}</span></span><span class=g style="flex:none;text-align:right;min-width:8em">${p.cost==null?'cost measured<br>after first chat':(p.cost?'≈'+hTok(p.cost)+' tokens':'0 tokens')+'<br>per message'}${p.extra?`<br><button style="margin-top:.3em" onclick="event.preventDefault();hExt({action:'remove',name:'${jq(p.name)}'})">Remove</button>`:''}</span></label>`).join('')}
catch(e){el.textContent='could not read the harness state: '+e}}
var HA=null;
async function haLoad(){try{HA=await fetch('/addons/state').then(r=>r.json())}catch(e){return}if(!HA||HA.error){document.getElementById('ha-note').textContent=HA&&HA.error||'';return}
for(const k of ['searxng','hermes','comfyui','blender']){const b=document.getElementById('ha-'+k),a=HA[k]||{};b.classList.toggle('act',!!(a.on&&a.running));b.classList.remove('busy')}
fetch('/memory/state').then(r=>r.json()).then(m=>{const e=document.getElementById('ha-mem');e.textContent=m.ok?'🧠 memory connected':'🧠 memory offline';e.style.color=m.ok?'#3fb950':'#f85149';e.title=m.ok?'Every harness reads and writes memory through 127.0.0.1:8834 (skill: monolith-memory)':(m.error||'')+' : run  sudo monolith-memory setup'}).catch(()=>{});
const sx=HA.searxng||{},he=HA.hermes||{},co=HA.comfyui||{},bl=HA.blender||{};for(const [k,a] of [['comfyui',co],['blender',bl]]){const b=document.getElementById('ha-'+k);if(b&&a.installing)b.classList.add('busy')}
document.getElementById('ha-note').textContent=[sx.on?(sx.running?'search running':'search starting…'):'',he.on?(he.running?'Hermes running':'Hermes starting…'):'',co.installing?'ComfyUI installing…':co.on?(co.running?'ComfyUI running':'ComfyUI starting…'):'',bl.installing?'Blender installing…':bl.installed?'Blender ready':'',HA.docker?'':'(web search needs Docker)'].filter(Boolean).join(' · ')||'both off';
const h=[];if(sx.on)h.push(`<b>Open WebUI web search:</b> Admin Settings → Web Search → engine <code>searxng</code>, query URL <code>${sx.url}/search?q=&lt;query&gt;</code>`);
if(he.on&&he.key)h.push(`<b>Hermes in Open WebUI:</b> Admin Settings → Connections → OpenAI → ➕ URL <code>${he.url}</code>, key <code>${esc(he.key)}</code>. It shows up as a model you can pick.`);
const hb=document.getElementById('ha-help');hb.innerHTML=h.join('<br>');hb.style.display=h.length?'block':'none'}
async function haSet(k){const a=(HA||{})[k]||{},on=!a.on;if(on&&k==='hermes'&&!a.installed&&!confirm('Install Hermes (Nous Research) now? It downloads about 1 GB and takes a few minutes. It thinks with your own brain.'))return;
if(on&&k==='comfyui'&&!a.installed&&!confirm('Install ComfyUI now? About 5 GB of software, then it downloads Z-Image-Turbo (about 21 GB) to draw with. Takes a while on your connection.'))return;
if(on&&k==='blender'&&!a.installed&&!confirm('Install Blender (latest, about 400 MB)?'))return;
document.getElementById('ha-'+k).classList.add('busy');toast(on?'⏳ switching '+k+' on…':'switching '+k+' off…');
const r=await fetch('/addons/set',{method:'POST',headers:{'X-Mono':'1','Content-Type':'application/json'},body:JSON.stringify({name:k,on})}).then(r=>r.json()).catch(e=>({msg:String(e)}));toast(r.msg||'done');haLoad()}
var HH=null;
async function hhLoad(){try{HH=await fetch('/hands/state').then(r=>r.json())}catch(e){return}if(!HH||!HH.perms)return;
const st=document.getElementById('hh-st');if(st)st.textContent=[HH.agent?'tools on':'tools OFF',HH.browser?'browser '+HH.browser:'browser off',HH.memory?'neural net on':'neural net OFF'].join(' · ')+' · for every harness and model (DSH and Hermes over MCP, Open WebUI as a tool, anything else: monolith-hands)';
const L={read:'👁 See files',write:'✏ Write files',edit:'🩹 Edit files',move:'↔ Move files',delete:'🗑 Delete (to Trash)',commands:'⌨ Terminal',browser:'🌐 Browser',studio:'🎨 Draw'};
const pe=document.getElementById('hh-perm');if(pe&&!pe.contains(document.activeElement))pe.innerHTML=Object.keys(L).map(k=>`<label class=g>${L[k]} <select style="width:auto" onchange="hhSet('${k}',this.value)">${['allow','ask','off'].map(m=>`<option value=${m} ${HH.perms[k]===m?'selected':''}>${m==='allow'?'allowed':m==='ask'?'ask me':'off'}</option>`).join('')}</select></label>`).join('');
const ta=document.getElementById('hh-cmds');if(ta&&document.activeElement!==ta)ta.value=(HH.perms.allow_commands||[]).join('\n');
const w=HH.waiting||[],wb=document.getElementById('hh-wait');
if(wb)wb.innerHTML=w.length?'<b style="color:#f0b72f">WAITING FOR YOUR OK</b>'+w.map(i=>`<div style="padding:.5em 0;border-top:1px solid #ffffff14"><b>${esc(i.title||'')}</b> <span class=g>${esc(i.created||'')}</span><br><code style="white-space:pre-wrap;word-break:break-all">${esc((i.command||'').slice(0,500))}</code><br><span class=g>${esc((i.reasons||[]).join('; '))}</span><br><button onclick="hhOk('${jq(i.id)}',true)">✔ Approve</button> <button onclick="hhOk('${jq(i.id)}',true,true)" title="also run this command without asking from now on">✔ Approve + always allow</button> <button onclick="hhOk('${jq(i.id)}',false)">✖ Reject</button></div>`).join(''):'<span class=g>Nothing waiting for your OK.</span>';
hhBadge(w.length)}
function hhPost(u,b){return fetch(u,{method:'POST',headers:{'X-Mono':'1','Content-Type':'application/json'},body:JSON.stringify(b)}).then(r=>r.json()).catch(e=>({msg:String(e)}))}
async function hhSet(k,v){const r=await hhPost('/hands/set',{[k]:v});toast(r.msg);hhLoad()}
async function hhSaveCmds(){const l=document.getElementById('hh-cmds').value.split('\n').map(x=>x.trim()).filter(Boolean);const r=await hhPost('/hands/set',{allow_commands:l});toast(r.msg);hhLoad()}
async function hhOk(id,ok,always){toast(ok?'⏳ doing it…':'rejecting…');const r=await hhPost('/hands/approve',{id,ok,always:!!always});toast(r.msg);hhLoad()}
function hhBadge(n){let b=document.getElementById('hh-badge');if(!b){b=document.createElement('div');b.id='hh-badge';b.style.cssText='position:fixed;left:14px;bottom:76px;z-index:9999;background:#f0b72f;color:#000;font-weight:700;padding:.45em .9em;border-radius:999px;cursor:pointer;box-shadow:0 2px 12px #0008;display:none';b.onclick=()=>{tab('harness');setTimeout(()=>{const h=document.getElementById('hhands');if(h)h.scrollIntoView({behavior:'smooth'})},400)};document.body.appendChild(b)}b.textContent='🖐 '+n+' waiting for your OK';b.style.display=n?'block':'none'}
setTimeout(hhLoad,1500);setInterval(hhLoad,8000);
var SWO=null;
async function swLoad(){let d;try{d=await fetch('/swarm/state').then(r=>r.json())}catch(e){return}const el=document.getElementById('sw-runs');if(!el)return;const runs=(d&&d.runs)||[];
el.innerHTML=runs.length?runs.map(r=>`<div style="padding:.4em 0;border-top:1px solid #ffffff14;cursor:pointer" onclick="swOpen('${jq(r.id)}')"><b>${esc(r.goal)}</b> <span class=g>${esc(r.created||'')} · ${esc(r.state)}</span><br><span class=g>${(r.workers||[]).map(esc).join(' · ')}</span><div id=sw-d-${r.id.replace(/[^\w-]/g,'')}></div></div>`).join(''):'<span class=g>No swarm runs yet.</span>';
if(SWO)swOpen(SWO,true)}
async function swOpen(id,keep){if(SWO===id&&!keep){SWO=null;swLoad();return}SWO=id;const r=await fetch('/swarm/state?id='+encodeURIComponent(id)).then(r=>r.json()).catch(()=>null);const box=document.getElementById('sw-d-'+id.replace(/[^\w-]/g,''));if(!r||!box)return;
const ws=(r.workers||[]).concat(r.verifier?[r.verifier]:[]);
box.innerHTML=ws.map(w=>`<div style="margin:.4em 0 0 .8em"><b>${w.name==='verifier'?'@verifier':esc(w.name)}</b> <span class=g>${esc(w.role)} · ${esc(w.state||'')} ${w.model?'· '+esc(w.model):''} · ${(w.steps||[]).length} tool calls</span>${w.report?`<div style="white-space:pre-wrap;font-size:.9em;margin-top:.2em">${esc(w.report.slice(0,3000))}</div>`:''}</div>`).join('')+(r.answer?`<div style="margin:.5em 0 0 .8em;padding:.5em;border:1px solid #3fb95066;border-radius:6px"><b style="color:#7ee787">FINAL ANSWER</b><div style="white-space:pre-wrap">${esc(r.answer)}</div></div>`:'')}
async function swGo(){const g=document.getElementById('sw-goal');if(!g.value.trim())return;const r=await hhPost('/swarm/start',{goal:g.value.trim()});toast(r.msg);if(r.id){g.value='';SWO=r.id}setTimeout(swLoad,1500)}
setTimeout(swLoad,2000);setInterval(swLoad,10000);
async function stDraw(){const q=document.getElementById('st-q');const p=q.value.trim();if(!p)return;toast('🖌 drawing… (first picture loads the model, about a minute)');const r=await hhPost('/studio/draw',{prompt:p});toast(r.msg||'done');if(r.ok){q.value='';const f=document.getElementById('f-studio');if(f.dataset.on)f.src=f.src}}
async function wuLoad(){try{const w=await fetch('/webui/state').then(r=>r.json());const e=document.getElementById('wu-msg');
if(e)e.textContent=w.running?'updating now…':(w.finished?'last run '+w.finished:'MONOLITH, the harness, Open WebUI, the engine, ComfyUI, Hermes, SearXNG, the browser, system packages (graphics driver held)');
document.getElementById('wu-all').checked=w.everything!==false;document.getElementById('wu-night').checked=w.nightly!==false;
const l=document.getElementById('wu-list');if(l)l.innerHTML=Object.entries(w.results||{}).map(([k,v])=>`<div><b>${esc(k)}</b>: ${esc(String(v))}</div>`).join('');if(w.running)setTimeout(wuLoad,8000)}catch(e){}}
async function wuSet(k,on){await hhPost('/update/settings',{[k]:on});toast(on?'on':'off')}
async function wuGo(){if(!confirm('Update everything now? Open WebUI and the brain restart along the way (each is backed up and rolled back by itself if the new version fails). Takes a while.'))return;const r=await hhPost('/update/everything',{});toast(r.msg);setTimeout(wuLoad,5000)}
setTimeout(wuLoad,2500);
async function skLoad(){try{const r=await fetch('/skills/state').then(r=>r.json());
const sg=document.getElementById('sk-sugg');if(sg)sg.innerHTML=(r.suggestions||[]).map(c=>`<div style="padding:.35em .5em;margin:.2em 0;border:1px solid #a371f7;border-radius:6px"><b>Make a skill?</b> done ${c.count} times: <code>${esc(c.pattern)}</code> ${c.status==='approved'?'<span class=g>(approved, the next agent session makes it)</span>':`<button onclick="skAns('${c.id}','yes')">✅ Make it</button><button onclick="skAns('${c.id}','not now')">Not now</button><button onclick="skAns('${c.id}','never')">Never</button>`}</div>`).join('');
const l=document.getElementById('sk-list');if(l)l.innerHTML=(r.skills||[]).map(k=>`<div><b>${esc(k.name)}</b> <span class=g>v${esc(k.version)}${k.builtin?' · built in':''}</span> ${esc(k.description)}</div>`).join('')||'<span class=g>no skills yet</span>'}catch(e){}}
async function skAns(id,answer){const r=await hhPost('/skills/answer',{id,answer});toast(r.msg);skLoad()}
setTimeout(skLoad,2700);setInterval(skLoad,60000);
var EN=null;const EN_CAPS={image:'🖼 Pictures'};
async function enLoad(){try{EN=await fetch('/engines/state').then(r=>r.json())}catch(e){return}const box=document.getElementById('en-rows');if(!box)return;
if(!EN||EN.down||EN.msg){box.innerHTML='<span class=g>'+esc((EN&&EN.msg)||'engines service not answering')+'</span>';return}
box.innerHTML=Object.entries(EN).map(([cap,c])=>{const pv=c.providers.find(p=>p.name===c.provider)||c.providers[0];
const popt=c.providers.map(p=>`<option value="${p.name}" ${p.name===c.provider?'selected':''}>${esc(p.title)}${p.healthy?'':' (not running)'}</option>`).join('');
const mopt=['<option value=auto>auto (the best ready model)</option>'].concat((pv.models||[]).map(m=>`<option value="${esc(m.id)}" ${m.id===c.model?'selected':''} ${m.ready?'':'disabled'}>${esc(m.id)}${m.ready?'':' (not downloaded)'}</option>`)).join('');
const api=pv.name==='openai-compatible'?`<div style="margin:.3em 0"><input id=en-url-${cap} placeholder="URL, e.g. http://other-pc:8080/v1" value="${esc(pv.settings.base_url||'')}" style="width:18em"> <input id=en-key-${cap} placeholder="API key (optional)" value="${esc(pv.settings.api_key||'')}" style="width:10em"> <input id=en-mod-${cap} placeholder="model name (optional)" value="${esc(pv.settings.model||'')}" style="width:10em"> <button onclick="enApi('${cap}')">Save</button></div>`:'';
return `<div style="padding:.3em 0;border-top:1px solid #30363d"><b>${EN_CAPS[cap]||esc(cap)}</b> → <select onchange="enSel('${cap}',this.value,'auto')">${popt}</select> <select onchange="enSel('${cap}','${pv.name}',this.value)">${mopt}</select>
<span class=g>now: ${esc(c.using.provider)} / ${esc(c.using.model||'none ready')} · ${pv.healthy?'<span style="color:#3fb950">running</span>':'<span style="color:#f85149">not running</span>'}</span>${c.webui?`<div class=g style="font-size:11px">Open WebUI: ${esc(c.webui.msg)}</div>`:''}
<label class=g title="Nightly: update the systems and pull new versions of the selected model family"><input type=checkbox ${c.update!=='off'?'checked':''} onchange="enOpt('${cap}','update',this.checked?'everything':'off')"> self-update</label>
<label class=g title="If the selected one fails, another ready engine answers"><input type=checkbox ${c.fallback?'checked':''} onchange="enOpt('${cap}','fallback',this.checked)"> fallback</label>${api}</div>`}).join('')}
async function enSel(cap,provider,model){const r=await hhPost('/engines/select',{cap,provider,model});toast(r.msg||'done');enLoad()}
async function enOpt(cap,key,value){const r=await hhPost('/engines/set',{cap,provider:'*',key,value});toast(r.msg||'saved');enLoad()}
async function enApi(cap){for(const [k,id] of [['base_url','en-url-'],['api_key','en-key-'],['model','en-mod-']]){const v=document.getElementById(id+cap).value;if(k==='api_key'&&v==='•••')continue;await hhPost('/engines/set',{cap,provider:'openai-compatible',key:k,value:v})}toast('saved');enLoad()}
setTimeout(enLoad,3300);setInterval(enLoad,45000);
var SB=null;
async function sbLoad(){try{SB=await fetch('/strata/state').then(r=>r.json())}catch(e){return}if(!SB)return;
document.querySelectorAll('#sb-modes button').forEach(b=>{b.style.outline=b.dataset.m===SB.mode?'2px solid #ffa657':'';b.disabled=!SB.installed&&b.dataset.m!=='off'});
const ib=document.getElementById('sb-install');ib.textContent=SB.installing?'⏳ installing…':SB.installed?'⟳ Re-set up':'⬇ Install';ib.classList.toggle('busy',!!SB.installing);
document.getElementById('sb-race').classList.toggle('busy',!!SB.racing);document.getElementById('sb-race').disabled=!SB.installed||SB.mode==='off';
const rows=[];for(const [a,sl] of Object.entries(SB.slots||{})){const m=(SB.models||{})[a],r=(SB.races||{})[a];
let line=`<b>${esc(a)}</b>: `+(m&&m.ready?'PolyStrata ready':sl.polystrata?'PolyStrata can serve it (install)':'llama.cpp only (PolyStrata does not run this model)');
if(r&&r.llama)line+=` · race ${esc(r.when)}: llama.cpp ${r.llama.prefill}/${r.llama.decode} tok/s, PolyStrata ${r.strata.prefill}/${r.strata.decode} tok/s (read/write) → <b style="color:${r.winner==='strata'?'#3fb950':'#d29922'}">${r.winner==='strata'?'PolyStrata':'llama.cpp'}</b> <span class=g>(${esc(r.why)})</span>`;
else if(m&&m.ready&&SB.mode==='auto')line+=' · not raced yet: llama.cpp answers until a race shows PolyStrata is faster';rows.push(line)}
const g=SB.gate_stats||{};const last=g.last?` · last request → ${g.last.engine==='strata'?'PolyStrata':'llama.cpp'} (${esc(g.last.why)})`:'';
document.getElementById('sb-info').innerHTML=(SB.version?`PolyStrata ${esc(SB.version)} · `:'')+`mode <b>${esc((SB.mode||'off').toUpperCase())}</b>`+(SB.mode!=='off'?` · served: llama.cpp ${g.llama||0}, PolyStrata ${g.strata||0}${g.fallbacks?', fallbacks '+g.fallbacks:''}${last}`:'')+'<br>'+rows.join('<br>')+(Object.keys(SB.skipped||{}).length?'<br><span class=g>not set up: '+Object.entries(SB.skipped).map(([a,w])=>esc(a)+' ('+esc(w)+')').join(', ')+'</span>':'')}
async function sbSet(m){if(m==='install'&&!confirm('Install PolyStrata now? It downloads its engine (about 1 GB) and checks your model files in place (no copies). Takes a while; the dashboard shows progress.'))return;
toast(m==='race'?'🏁 starting the race…':m==='install'?'⏳ installing PolyStrata…':'⚡ engine boost → '+m.toUpperCase()+'…');
const r=await hhPost('/strata/set',{m});toast(r.msg||'done');sbLoad()}
setTimeout(sbLoad,3100);setInterval(sbLoad,30000);
async function bpLoad(){try{const r=await fetch('/prompt/state').then(r=>r.json());const t=document.getElementById('bp-text');if(t&&document.activeElement!==t)t.value=r.text||'';const n=document.getElementById('bp-note');if(n&&r.custom)n.textContent='your own version (saved in ~/.config/monolith/base-prompt.md), told to every model and harness first'}catch(e){}}
async function bpSave(){const r=await hhPost('/prompt/set',{text:document.getElementById('bp-text').value});toast(r.msg);bpLoad()}
async function bpReset(){if(!confirm("Go back to MONOLITH's own base prompt?"))return;const r=await hhPost('/prompt/set',{reset:true});toast(r.msg);bpLoad()}
setTimeout(bpLoad,2600);
async function hChat(which){if(HSTATE&&HSTATE.chat===which){toast('Already your chat app');return}
const r=await fetch('/harness/chat',{method:'POST',headers:{'X-Mono':'1','Content-Type':'application/json'},body:JSON.stringify({which})}).then(r=>r.json());toast(r.msg);
setTimeout(hLoad,1500);setTimeout(()=>{const fa=document.getElementById('f-ai');if(fa){fa.dataset.src=which==='dsh'?'/harness/open':'';}if(typeof go==='function')go()},4000)}
async function huCheck(){document.getElementById('hu-msg').textContent='checking npm and GitHub…';const r=await fetch('/harness/upcheck',{method:'POST',headers:{'X-Mono':'1','Content-Type':'application/json'},body:'{}'}).then(r=>r.json()).catch(()=>({}));if(r.msg)toast(r.msg);hLoad()}
async function huGo(){if(!confirm('Update the harness now? DSH restarts (about 30 seconds). If it does not start cleanly, the old versions come back by themselves.'))return;const r=await fetch('/harness/upgrade',{method:'POST',headers:{'X-Mono':'1','Content-Type':'application/json'},body:'{}'}).then(r=>r.json());toast(r.msg);setTimeout(hLoad,1500)}
async function huNight(on){await fetch('/update/settings',{method:'POST',headers:{'X-Mono':'1','Content-Type':'application/json'},body:JSON.stringify({harness_nightly:on})});toast(on?'The harness updates itself every night':'Nightly harness updates off')}
async function hSet(id,on){if(id==='qwen'&&!on&&!confirm('Without this plugin DSH has no local model. Switch it off anyway?')){hLoad();return}toast(await post('/harness/set',{id,on}));setTimeout(hLoad,1500)}
async function hAll(on){toast(await post('/harness/set',{id:'all',on}));setTimeout(hLoad,1500)}
const HCOMPAT={yes:['ok','✓ Works with your DSH'],warn:['warn','⚠ Reported failing'],untested:['','? Untested'],no:['bad','✕ Not compatible'],unknown:['','? Unknown']};
function hBadges(i){const c=HCOMPAT[i.compat]||HCOMPAT.unknown;let h=`<span class="hb ${c[0]}" title="${esc(i.compat_why||'')}">${c[1]}</span>`;
if(i.installed)h+='<span class="hb info">installed</span>';if(i.official)h+='<span class="hb info">official</span>';if(i.featured)h+='<span class="hb info">featured</span>';
for(const r of i.risk||[])h+=`<span class="hb ${/BANNED/.test(r)?'bad':'warn'}">${esc(r)}</span>`;if(i.vote)h+=`<span class=hb>${i.vote>0?'👍 you liked it':'👎 you disliked it'}</span>`;return h}
async function hStore(reset){if(HS.busy)return;HS.busy=true;if(reset){HS.page=0;HS.items=[]}
const q=new URLSearchParams({q:document.getElementById('hs-q').value,cat:HS.cat,show:document.getElementById('hs-show').value,sort:document.getElementById('hs-sort').value,page:HS.page});
try{const d=await fetch('/harness/store?'+q).then(r=>r.json());const m=d.meta||{};
document.getElementById('hs-meta').textContent=m.status==='refreshing'?'reading the plugin directories… (first time takes 2 to 4 minutes)':(d.total!=null?d.total.toLocaleString()+' shown · '+(m.count||0).toLocaleString()+' known · '+((m.counts||{}).yes||0).toLocaleString()+' work with DSH '+(m.dsh||'')+(m.updated?' · updated '+new Date(m.updated).toLocaleDateString():''):'');
if(m.status==='refreshing'||!d.items){setTimeout(()=>{HS.busy=false;hStore(true)},8000);if(!d.items){document.getElementById('hs-grid').innerHTML='<div class=g>Building the extension catalog for the first time…</div>';return}}
document.getElementById('hs-cats').innerHTML=[['','All']].concat((d.cats||[]).map(c=>[c.cat,c.cat+' '+c.count])).map(([k,l])=>`<button class="${HS.cat===k?'act':''}" onclick="HS.cat='${jq(k)}';hStore(true)">${esc(l)}</button>`).join('');
HS.items=HS.items.concat(d.items);HS.page++;
document.getElementById('hs-grid').innerHTML=HS.items.length?HS.items.map((i,n)=>`<div class=hcard onclick="hDetail(${n})"><div class=top><img class=av loading=lazy src="https://github.com/${encodeURIComponent(i.owner||'github')}.png?size=80" onerror="this.style.visibility='hidden'"><div style="min-width:0"><div class=t>${esc(i.title)}</div><div class=by>${esc(i.owner||'')} · ⭐ ${(i.stars||0).toLocaleString()}${i.pushed?' · '+esc(i.pushed):''}</div></div></div>
<div class=d>${esc(i.desc||i.desc_other||'(no description)')}</div><div class=hbadges>${hBadges(i)}</div>
<div class=foot><span class=g style="font-size:.8em">${esc(i.cat||'')} · v${esc(i.version||'?')}</span><span style="margin-left:auto"></span>${i.installed?'<button class=inst onclick="event.stopPropagation()">✓ Installed</button>':(i.compat==='no'||i.banned?'':`<button onclick="event.stopPropagation();hAdd(${n})">Add extension</button>`)}</div></div>`).join(''):'<div class=g>Nothing matches. Try other words, or show untested ones.</div>';
document.getElementById('hs-more').style.display=d.more?'inline-block':'none'}catch(e){toast('store: '+e)}finally{HS.busy=false}}
async function hAdd(n){const i=HS.items[n];if(!i)return;let ok=true;
if((i.risk||[]).length)ok=confirm(i.title+' needs your OK:\n\n• '+i.risk.join('\n• ')+'\n\nInstall it anyway?');
else if(i.compat!=='yes')ok=confirm(i.title+' has not been checked against your DSH version. Install it anyway?');
if(!ok)return;await hExt({action:'add',name:i.name,confirm:true});i.installed=true;hStore(true)}
async function hExt(b){const r=await fetch('/harness/ext',{method:'POST',headers:{'X-Mono':'1','Content-Type':'application/json'},body:JSON.stringify(b)}).then(r=>r.json());toast(r.msg);if(b.action==='refresh')setTimeout(()=>hStore(true),3000);setTimeout(hLoad,1500);return r}
function hMd(t){t=t.replace(/<!--[\s\S]*?-->/g,'').replace(/<\/?[a-zA-Z][^>]*>/g,'').replace(/!\[[^\]]*\]\([^)]*\)/g,'').replace(/\[([^\]]+)\]\([^)]*\)/g,'$1').replace(/\n[ \t]*(?=\n)/g,'\n').replace(/\n{3,}/g,'\n\n').trim();return esc(t).replace(/^(#{1,4}) (.*)$/gm,(m,h,x)=>`<b style="color:#58d6ff;font-size:${1.25-h.length*.07}em">${x}</b>`).replace(/!\[[^\]]*\]\([^)]*\)/g,'').replace(/&lt;img[^&]*&gt;/g,'')}
async function hDetail(n){const i=HS.items[n];if(!i)return;const box=document.getElementById('hdet-body');document.getElementById('hdet').classList.add('open');
const head=`<div class=mhead><img src="https://github.com/${encodeURIComponent(i.owner||'github')}.png?size=96" style="width:56px;height:56px;border-radius:10px" onerror="this.style.visibility='hidden'"><div><div style="font-size:1.4em;font-weight:bold;color:#fff">${esc(i.title)}</div><div class=g>${esc(i.name)} v${esc(i.version||'?')} · by ${esc(i.owner||'?')} · ⭐ ${(i.stars||0).toLocaleString()}${i.license?' · '+esc(i.license):''}</div></div><button style="margin-left:auto" onclick="document.getElementById('hdet').classList.remove('open')">✕</button></div>`;
box.innerHTML=head+'<div class=g>loading the description and screenshots…</div>';
const d=await fetch('/harness/detail?name='+encodeURIComponent(i.name)).then(r=>r.json()).catch(()=>({}));const v=d.vote||{};
box.innerHTML=head+`<div class=hbadges style="font-size:.9em">${hBadges(i)}</div>
<p>${esc(i.desc||'')}${i.desc_other?'<br><span class=g>'+esc(i.desc_other)+'</span>':''}</p>
<div class=g>Compatibility: ${esc(i.compat_why||'?')}</div>
${(d.images||[]).length?`<div class=hshots>${d.images.map(u=>`<a href="${esc(u)}" target=_blank rel=noreferrer><img loading=lazy referrerpolicy=no-referrer src="${esc(u)}" onerror="this.parentNode.remove()"></a>`).join('')}</div>`:'<div class=g style="margin:.6em 0">No screenshots in its README.</div>'}
<div class=hdet-actions>${i.installed?`<button onclick="hExt({action:'remove',name:'${jq(i.name)}'});document.getElementById('hdet').classList.remove('open')" style="background:#da3633;border-color:#f85149">Remove</button>`:(i.compat==='no'||i.banned?'<span class=bad>Can\'t be installed on your DSH</span>':`<button onclick="document.getElementById('hdet').classList.remove('open');hAdd(${n})">Add extension</button>`)}
<button class="vote ${v.vote>0?'on':''}" onclick="hVote('${jq(i.name)}','up',${n})">👍</button><button class="vote ${v.vote<0?'on':''}" onclick="hVote('${jq(i.name)}','down',${n})">👎</button>
<input id=hdet-note placeholder="your note on this one…" value="${esc(v.note||'')}" style="flex:1;min-width:12em;background:#0d1117;border:1px solid #30363d;color:#e6edf3;border-radius:6px;padding:.35em .6em" onchange="hVote('${jq(i.name)}',${v.vote>0?"'up'":v.vote<0?"'down'":"'up'"},${n})">
${i.repo?`<a href="https://github.com/${esc(i.repo)}" target=_blank rel=noreferrer>GitHub ↗</a>`:''}<a href="https://www.npmjs.com/package/${esc(i.name)}" target=_blank rel=noreferrer>npm ↗</a></div>
${d.readme?`<div class=hreadme>${hMd(d.readme)}</div>`:'<div class=g>No README found.</div>'}`}
async function hVote(name,vote,n){const note=(document.getElementById('hdet-note')||{}).value||'';await hExt({action:'rate',name,vote,note});const i=HS.items[n];if(i)i.vote=vote==='up'?1:-1;hDetail(n)}
async function post(u,body){const r=await fetch(u,{method:'POST',headers:{'X-Mono':'1','Content-Type':'application/json'},body:JSON.stringify(body||{})});return (await r.json()).msg}
async function resume(k){toast('⏳ '+k);toast(await post('/resume',{key:k}));go()}
async function dismissE(src){toast(await post('/dismiss',{src:src}));go()}
async function pull(){const m=document.getElementById('pm').value.trim();if(!m)return;toast(await post('/pull',{model:m}));go()}
var MD={d:null,t:null,view:'mine',open:{},files:{}};
const MSL=['low','medium','high','ultra','uncensored','apocalypse'],MBARS={low:1,medium:2,high:3,ultra:4,uncensored:3,apocalypse:5};
async function mpost(body){try{const r=await fetch('/models/act',{method:'POST',headers:{'X-Mono':'1','Content-Type':'application/json'},body:JSON.stringify(body)}).then(r=>r.json());if(r.msg)toast(r.msg);return r}catch(e){toast('⚠ '+e)}}
function mdlView(v){MD.view=v;document.getElementById('mv-mine').classList.toggle('on',v==='mine');document.getElementById('mv-lib').classList.toggle('on',v==='lib');
document.getElementById('mdl-mine').style.display=v==='mine'?'block':'none';document.getElementById('mdl-lib').style.display=v==='lib'?'block':'none';
document.getElementById('mdl-q').style.display=v==='mine'?'':'none';if(v==='lib'&&!document.getElementById('ml-list').innerHTML)libFind()}
async function loadModels(){clearTimeout(MD.t);try{MD.d=await fetch('/models/state').then(r=>r.json())}catch(e){}mdlRender();
const busy=MD.d&&((MD.d.downloads||[]).some(j=>j.state==='downloading'||j.state==='queued')||(MD.d.slots||[]).some(s=>s.status==='loading'));
if(document.getElementById('pane-models').classList.contains('act'))MD.t=setTimeout(loadModels,busy?2500:10000)}
const mgb=g=>g>=100?g.toFixed(0)+' GB':g.toFixed(1)+' GB';
const mfit={gpu:'⚡ all on GPU',mixed:'◐ GPU + RAM (slower)',disk:'☢ reads from disk (APOCALYPSE only)',no:'✕ too big for this machine now'};
function mtitle(m){return (m.title&&m.title!==m.key?m.title+' ':'')+(m.quant||'')}
function mdlRender(){const d=MD.d;if(!d)return;const hw=d.hw||{};
document.getElementById('mdl-sub').textContent=`${(hw.gpus||[]).length} GPU · ${hw.vram_gb||0} GB VRAM · ${hw.ram_gb||0} GB RAM`+(d.router?' · slot mode':'')+` · rule: download ${(d.rules||{}).min_download_bits||8}-bit+, run ${(d.rules||{}).min_run_bits||6}-bit+`;
const eg=d.engine||{},ee=document.getElementById('mdl-eng');ee.style.display=eg.rebuild?'block':'none';if(eg.rebuild)ee.innerHTML=`⚠ <b>The brain engine was built for compute ${esc(eg.built)}, but the cards in this machine are ${esc(eg.gpus)}.</b> It cannot use the new card until it is rebuilt (10 to 20 minutes): run <code>monolith engine build</code> in the ⌨ Terminal tab.`;
const byPath={};(d.installed||[]).forEach(m=>byPath[m.path]=m);
const opts=(d.installed||[]).filter(m=>m.complete).map(m=>`<option value="${esc(m.path)}">${esc(mtitle(m))} · ${mgb(m.gb)}</option>`).join('');
document.getElementById('mslots').innerHTML=(d.slots||[]).map(s=>{const m=byPath[s.path];
const st=s.missing?'<span class="mchip bad">file missing</span>':s.failed?'<span class="mchip bad">failed to load</span>':s.status==='loaded'?'<span class="mchip loaded">● LOADED</span>':s.status==='loading'?'<span class="mchip loading">◌ LOADING</span>':s.path?'<span class=mchip>○ idle (loads when used)</span>':'';
const bars=(s.slot==='apocalypse'?[1,2,3,4,5]:[1,2,3,4]).map(i=>`<i class="${i<=MBARS[s.slot]?'on':''}" style="height:${4+i*3}px"></i>`).join('');
return `<div class=mslot data-s=${s.slot} ondragover="event.preventDefault();this.classList.add('drop')" ondragleave="this.classList.remove('drop')" ondrop="mdrop(event,'${s.slot}')">
<div class=tier><span class=bars>${bars}</span>${s.slot==='apocalypse'?'☢ APOCALYPSE':s.slot==='uncensored'?'🔓 UNCENSORED':s.slot.toUpperCase()}${s.default?'<span class="mchip def" title="The default model name every app uses">DEFAULT</span>':''}</div>${s.slot==='apocalypse'?'<div class=warn>The biggest brain you own. Never the default: it runs only when you pick monolith-apocalypse, and may take minutes per answer.</div>':s.slot==='uncensored'?'<div class=note>No refusals. Never the default: it runs only when you pick monolith-uncensored.</div>':''}
${s.path?`<div class=mname>${esc(m?mtitle(m):s.path.split('/').pop())}</div><div>${st}${m?`<span class="mchip ${m.fit}">${mfit[m.fit]}</span><span class=mchip>${mgb(m.gb)}</span>${m.vision?'<span class=mchip>👁 vision</span>':''}${m.mtp?'<span class=mchip>⚡ MTP</span>':''}`:''}${s.lora?`<span class=mchip title="${esc(s.lora)}">＋ add-on: ${esc(s.lora.split('/').pop().replace(/\.gguf$/,''))}</span>`:''}</div>
<div class=acts>${s.status==='loaded'?`<button class=mbtn onclick="mpost({act:'unload',slot:'${s.slot}'}).then(loadModels)">Unload</button>`:`<button class="mbtn go" onclick="mpost({act:'load',slot:'${s.slot}'}).then(loadModels)" ${d.router?'':'disabled title="Starts after the brain restarts in slot mode"'}>Load now</button>`}<button class=mbtn onclick="mset('${s.slot}','none')">Clear</button></div>`
:`<div class=empty>Drag a model here<br>or pick one below</div><div class=acts><select onchange="if(this.value)mset('${s.slot}',this.value)"><option value="">choose…</option>${opts}</select></div>`}</div>`}).join('');
const filled=(d.slots||[]).filter(s=>s.path),top=(d.slots||[]).find(s=>s.default),h=d.harness||{};
document.getElementById('mhar').innerHTML=filled.length?
`<div><b>DeepSeek Harness</b> · provider MONOLITH with ${filled.map(s=>s.slot.toUpperCase()).join(', ')}${h.dsh_installed?'':' <span class="mchip">not installed</span>'}${h.chat==='dsh'?' <span class="mchip loaded">chat app</span>':''}</div>
<div><b>Open WebUI</b> · model list shows monolith-${filled.map(s=>s.slot).join(', monolith-')}${h.chat==='openwebui'?' <span class="mchip loaded">chat app</span>':''}</div>
${d.slots.find(x=>x.slot==='uncensored'&&x.path)?'<div><b>🔓 UNCENSORED</b> · only as <code>monolith-uncensored</code>, never by default</div>':''}${d.slots.find(x=>x.slot==='apocalypse'&&x.path)?'<div><b>☢ APOCALYPSE</b> · only as <code>monolith-apocalypse</code>, never by default</div>':''}<div><b>Agent + night run</b> · <code>${esc(d.alias)}</code> → ${top?top.slot.toUpperCase():'-'}</div>
<div><b>Any OpenAI app</b> · <code>http://127.0.0.1:18080/v1</code></div>`
:`<div class=off>No slots set yet: the brain runs one model (<code>${esc(d.alias)}</code>) for every app. Put a model in a slot and DSH, Open WebUI and the agent all get the slots.</div>`;
const dl=d.downloads||[];document.getElementById('mdl-dlwrap').style.display=dl.length?'block':'none';
document.getElementById('mdl-dl').innerHTML=dl.map(j=>{const pct=j.total?Math.min(100,100*j.done/j.total):0;const eta=j.rate>0&&j.total?Math.round((j.total-j.done)/j.rate/60):null;
return `<div class=mrow><div class=mi><b>${esc(j.repo)}</b> <span class=mchip>${esc(j.quant)}</span> <span class="mchip ${j.state==='done'?'loaded':j.state==='downloading'?'loading':j.state==='failed'?'bad':''}">${esc(j.state)}</span>
<div class=mp>${j.total?`${gb(j.done)} of ${gb(j.total)} · ${pct.toFixed(1)}%`:gb(j.done)+' so far'}${j.rate>0&&j.state==='downloading'?` · ${(j.rate/1e6).toFixed(0)} MB/s`:''}${eta!==null&&j.state==='downloading'?` · about ${eta<60?eta+' min':(eta/60).toFixed(1)+' h'} left`:''}${j.external?` · ${j.parts} part${j.parts===1?'':'s'} · started with hf download`:''}${j.error?' · '+esc(j.error):''}</div>
${j.total?`<div class=mdlbar><i style="width:${pct}%"></i></div>`:''}</div>
<div class=mda>${j.state==='downloading'||j.state==='queued'?`<button class=mbtn onclick="mdo('stop','${esc(j.id)}')">⏸ Stop</button>`:j.state!=='done'?`<button class="mbtn go" ${j.external&&!j.can_resume?'disabled title="Started outside MONOLITH before 2.9: remove it and download that size from the Library"':''} onclick="mdo('resume','${esc(j.id)}')">▶ Resume</button>`:''}<button class=mbtn onclick="mdo('remove','${esc(j.id)}','${esc(j.repo+' '+j.quant)}',${j.state==='done'})">🗑 ${j.state==='done'?'Clear':'Remove'}</button></div></div>`}).join('');
const q=(document.getElementById('mdl-q').value||'').toLowerCase();const inst=(d.installed||[]).filter(m=>!q||(m.title+' '+m.quant+' '+m.path).toLowerCase().includes(q));
const inSlot={};(d.slots||[]).forEach(s=>{if(s.path)(inSlot[s.path]=inSlot[s.path]||[]).push(s.slot)});
document.getElementById('mdl-n').textContent=`· ${(d.installed||[]).length} model${(d.installed||[]).length===1?'':'s'} · ${mgb((d.installed||[]).reduce((a,m)=>a+m.gb,0))}`;
document.getElementById('mdl-inst').innerHTML=inst.length?inst.map(m=>`<div class=mrow draggable=${m.complete} ondragstart="event.dataTransfer.setData('text/plain',this.dataset.p)" data-p="${esc(m.path)}">
<div class=mi><b>${esc(m.title||m.key)}</b> <span class=mchip>${esc(m.quant||'?')}</span>${m.size_label?`<span class=mchip>${esc(m.size_label)}</span>`:''}<span class="mchip ${m.fit}">${mfit[m.fit]}</span>${m.vision?'<span class=mchip>👁 vision</span>':''}${m.mtp?'<span class=mchip>⚡ MTP</span>':''}${m.ctx_max?`<span class=mchip>${Math.round(m.ctx_max/1024)}K max context</span>`:''}${m.complete?'':`<span class="mchip bad">${m.parts}/${m.parts_total} parts</span>`}${m.bits&&m.bits<((d.rules||{}).min_run_bits||6)?`<span class="mchip bad" title="Below your rule: it cannot go in a slot">below ${(d.rules||{}).min_run_bits||6}-bit rule</span>`:''}
<div class=mp title="${esc(m.path)}">${esc(m.folder)}</div></div><div class=mgb>${mgb(m.gb)}</div>
<div class=ms title="Put in slot">${MSL.map(k=>`<button class="mbtn ${(inSlot[m.path]||[]).includes(k)?'in':''}" data-s=${k} ${m.complete?'':'disabled'} onclick="mset('${k}',this.closest('.mrow').dataset.p)"><span>${k==='apocalypse'?'☢':k==='uncensored'?'🔓':k[0].toUpperCase()}</span></button>`).join('')}<button class=mbtn title="Delete this model from disk" ${(inSlot[m.path]||[]).length?'disabled':''} onclick="mdel(this.closest('.mrow').dataset.p,'${esc(mtitle(m))}',${m.gb})">🗑</button></div></div>`).join('')
:`<div class=mdl-empty>No models found in ${(d.roots||[]).map(esc).join(', ')||'~/models'}.<br>Open the 📚 LIBRARY to get one.</div>`}
async function mdo(act,id,name,done){if(act==='remove'&&!done&&!confirm(`Stop ${name} and delete what it downloaded so far? Finished models are not touched.`))return;await mpost({act,id});loadModels()}
async function mdel(path,name,g){if(!confirm(`Delete ${name} (${mgb(g)}) from disk? This cannot be undone.`))return;await mpost({act:'delete',path});loadModels()}
function mdrop(e,slot){e.preventDefault();e.currentTarget.classList.remove('drop');const p=e.dataTransfer.getData('text/plain');if(p)mset(slot,p)}
async function mset(slot,path){toast('⏳ '+slot.toUpperCase()+(path==='none'?' cleared':' set')+', telling the brain…');await mpost({act:'assign',slot,path});loadModels()}
async function libFind(){const q=document.getElementById('ml-q').value.trim();document.getElementById('ml-sub').textContent='searching…';
let d;try{d=await fetch('/models/library?q='+encodeURIComponent(q)).then(r=>r.json())}catch(e){d={error:String(e)}}
document.getElementById('ml-sub').textContent=d.error?d.error:`${(d.models||[]).length} GGUF repos, most downloaded first`;
document.getElementById('ml-list').innerHTML=(d.models||[]).map(r=>`<div class=mrow data-r="${esc(r.repo)}" onclick="if(!event.target.closest('.mq'))libOpen(this)">
<div class=mi><b>${esc(r.repo)}</b> ${(r.tags||[]).map(t=>`<span class=mchip>${esc(t)}</span>`).join('')}<div class=mp>⬇ ${Number(r.downloads||0).toLocaleString()} · ♥ ${r.likes||0} · updated ${esc(r.updated)}</div></div><div class=g>sizes ▾</div>
<div class=mq></div></div>`).join('')}
async function libOpen(el){const repo=el.dataset.r;el.classList.toggle('open');if(!el.classList.contains('open'))return;const box=el.querySelector('.mq');box.innerHTML='<div class=g>reading the repo…</div>';
let d;try{d=await fetch('/models/files?repo='+encodeURIComponent(repo)).then(r=>r.json())}catch(e){d={error:String(e)}}
if(d.error){box.innerHTML='<div class=g>'+esc(d.error)+'</div>';return}
const hid=(d.quants||[]).filter(q=>!q.allowed).length;box.innerHTML=`<table>${(d.quants||[]).filter(q=>q.allowed).map(q=>`<tr class="${q.quant===d.best?'best':''}"><td><b>${esc(q.quant)}</b>${q.quant===d.best?' <span class="mchip loaded">best fit here</span>':''}</td><td class=mgb>${mgb(q.gb)}</td><td><span class="mchip ${q.fit}">${mfit[q.fit]}</span></td><td>${q.files>1?q.files+' parts':''}</td>
<td style="text-align:right"><button class="mbtn go" onclick="mget('${esc(repo)}','${esc(q.quant)}',${q.gb},'${q.fit}')">⬇ Download</button></td></tr>`).join('')}</table>${hid?`<div class=g style="margin-top:4px">${hid} smaller size${hid>1?'s':''} hidden: your rule is ${(d.rules||{}).min_download_bits||8}-bit or better</div>`:''}${!(d.quants||[]).some(q=>q.allowed)?'<div class=g>No size of this model meets your rule.</div>':''}${(d.side||[]).some(s=>/mmproj/i.test(s.path))?'<div class=g style="margin-top:4px">👁 vision file comes with it</div>':''}`}
async function mget(repo,quant,g,fit){if(!confirm(`Download ${repo} ${quant} (${mgb(g)})? It resumes if stopped.`+(fit==='no'?'\n\nIt is too big to run on this machine as it is now (fine if more graphics cards are coming).':'')))return;const r=await mpost({act:'download',repo,quant});if(r&&r.ok)mdlView('mine');loadModels()}
async function log(k){if(open_[k]){delete open_[k];go();return}const r=await fetch('/log?key='+encodeURIComponent(k)).then(r=>r.text());open_[k]=r||'(empty log)';go()}
var GO_N=0,SVC={};
function svcShow(s){for(const k of ['ai','lib']){const up=s[k]!==false,el=document.getElementById('sd-'+k),f=document.getElementById('f-'+k);if(el)el.classList.toggle('on',!up);
if(up&&SVC[k]===false&&f&&f.src)f.src=f.dataset.src;SVC[k]=up}}
async function svcRetry(k){toast('checking…');SVC[k]=false;await go()}
async function go(){if(document.hidden)return;try{
const d=await fetch('/api').then(r=>r.json());const e=d.extra;
if(GO_N++%2===0)try{renderDL(d)}catch(_){}
{const q=e.queue||[],ql=document.getElementById('qline');if(ql)ql.textContent=q.length?'queue: '+q.map(k=>k.split(':')[1].split('_')[0]).join(' → '):''}
if(e.links){document.getElementById('lib').href=e.links.library;document.getElementById('ai').href=e.links.ai;const fa=document.getElementById('f-ai');if(fa&&fa.dataset.src!==e.links.ai){fa.dataset.src=e.links.ai;if(fa.src)fa.src=e.links.ai}}
if(e.svc)svcShow(e.svc);
const act=d.items.filter(i=>i.active),sp=act.reduce((a,i)=>a+i.rate,0),nf=d.items.filter(i=>i.fail).length;
document.getElementById('logo').title=(e.version||'v?')+'  ·  '+e.time+'  ·  '+act.length+' downloads active  ·  eco '+ECO.mode;document.getElementById('sub').innerHTML=(e.version||'v?')+'  ·  '+e.time+'  ·  '+act.length+' active  ·  '+gb(sp)+'/s total'+(nf?'  ·  <span class=bad>'+nf+' FAILED</span>':'')+'  ·  refreshes every second';
const y=e.sys||{},g=y.gpu,pc=(a,b)=>b?Math.round(a/b*100)+'%':'';
const up=y.uptime?Math.floor(y.uptime/86400)+'d '+Math.floor(y.uptime%86400/3600)+'h':'';
document.getElementById('ls-cpu').textContent=`${(y.cpu||'').replace(/\(R\)|\(TM\)|Intel |Core /g,'').replace('13th Gen ','')} · ${y.threads} threads · load ${(y.load||[]).join(' ')}`;
document.getElementById('ls-ram').textContent=`of ${gb(y.ram_total||0)} · ${pc(y.ram_used,y.ram_total)} used`;
document.getElementById('ls-gpu').textContent=g?`${g.name.replace('NVIDIA GeForce ','')} · ${g.power} W · VRAM ${gb(g.vram_used)} / ${gb(g.vram_total)}`:'no NVIDIA card';
PIE.parts=(e.disk||{}).parts||null;PIE.at=(e.disk||{}).at;PIE.free=e.disk_free;PIE.total=e.disk_total;
if(PIE.parts){const T=PIE.parts.reduce((a,x)=>a+x[1],0);document.getElementById('legend').innerHTML=PIE.parts.map((x,i)=>`<div><i style="background:${PIEC[i]};box-shadow:0 0 6px ${PIEC[i]}"></i>${x[0]}<b>${gb(x[1])}</b><span class=g>${(x[1]/T*100).toFixed(0)}%</span></div>`).join('')+`<div class=g>measured ${PIE.at} · every 5 min</div>`}
const LC=e.libcats||{};const TC=['#58d6ff','#f0883e','#ff5c8a','#3fb950','#ffd33d','#a371f7','#ff7b72','#39d0d8','#7ee787','#d2a8ff','#ff9bce','#ffa657'];
document.getElementById('cards').innerHTML=(LC.cats||[]).map((c,i)=>{const f=Math.round((c.level||0)*100),col=TC[i%TC.length];
const pct=c.level>0?(f<1?'<1':f)+'%':'—';const sub=c.unit==='bytes'?`${c.detail} · ${gb(c.bytes||0)}`:`${c.detail}${c.bytes?' · '+gb(c.bytes):''}`;
const click=c.open==='tab:bk'?`tab('bk')`:`openCat('${c.id}')`;
const extra=c.id==='books'?(c.grabbing?'<span class=on>● grabbing</span>':`<span class=off>■ grabber stopped</span>`):'';
return `<div class="tile ${c.level>0?'':'empty'}" style="--c:${col};--f:${Math.max(f,c.level>0?3:0)}%" onclick="${click}" title="${esc((c.items||[]).join(', ')||c.detail)}">
<div class=frame></div><div class=edge></div>${c.failed?`<span class=fail>⚠ ${c.failed} failed</span>`:''}<div class=t1 title="${esc(c.name)}">${c.icon} ${esc(c.short||c.name)}<span class=pct>${pct}</span></div><div class=t2>${esc(sub)}${extra?' · '+extra:(c.items&&c.items.length?' · '+esc(c.items.slice(0,4).join(' · ')):'')}</div>
<span class=fb title="open folder" onclick="event.stopPropagation();openF('${jq(c.folder)}')">📁</span>${c.id==='books'&&!c.grabbing?`<span class=fb style="right:28px" title="resume Gutenberg grabber" onclick="event.stopPropagation();resume('gutenberg:grab')">▶</span>`:''}</div>`}).join('')||'<div class=none>sorting library…</div>';
const EC=d.errcounts||{};const setp=(id,v,hot)=>{const el=document.getElementById(id);if(!el)return;el.querySelector('b').textContent=v??'–';el.classList.toggle('hot',!!hot);el.classList.toggle('calm',v===0)};
setp('ep-p0',EC.p0,EC.p0>0);setp('ep-h',EC.hour,EC.hour>0);setp('ep-d',EC.day,false);
const ed=document.getElementById('ep-d');if(ed)ed.classList.toggle('warm',EC.day>0);
const p0e=document.getElementById('ep-p0');if(p0e)p0e.title=(EC.p0_list||[]).join('\n')||'nothing critical ✓';
const pl=document.getElementById('p0list');if(pl)pl.innerHTML=(EC.p0_list||[]).map(x=>`<div class=bad style="font-size:.85em">🔴 ${esc(x)}</div>`).join('');
document.getElementById('list').innerHTML=d.items.length?d.items.map(i=>{
const p=i.total?Math.min(100,i.done/i.total*100):0,k=esc(i.key);
let state=i.active?`<span class=on>●</span> ${gb(i.rate)}/s · ${t(i.eta)} left`
 :i.fail?`<span class=bad>✖ FAILED</span> at ${i.fail.at} (${esc(i.fail.code)})`
 :i.job?`<span class=on>⏳ starting…</span>`
 :`<span class=off>■ ${i.idle_s>120?'STALLED — no progress for '+t(i.idle_s):'stopped / waiting'}</span>`;
const canResume=!i.active&&!i.job&&(i.kind!=='ollama'||i.model);
return `<div class="row ${i.active?'':'stop'} ${i.fail?'fail':''}"><div class=top><div>${esc(i.name)}<div class=g>${esc(i.group)}${i.folder?` · <a href="#" onclick="openF('${jq(i.folder)}');return false" style="color:#58d6ff;text-decoration:none">📁 ${esc(i.folder_short||i.folder)}</a>`:''}</div></div>
<div style="text-align:right">${i.total?p.toFixed(1)+'%':''}<div class=g>${gb(i.done)}${i.total?' / '+gb(i.total):''}</div></div></div>
${i.total?`<div class=bar><div class=fill style="width:${p}%"></div></div>`:''}
<div class=g style="display:flex;justify-content:space-between;align-items:center"><span>${state}</span><span>
${canResume?`<button class=go onclick="resume('${jq(i.key)}')">▶ Resume</button>`:(i.kind==='ollama'&&!i.model&&!i.active?'<span class=g>name unknown — use Pull box</span>':'')}
${i.has_log||i.fail?`<button onclick="log('${jq(i.key)}')">${open_[i.key]?'Hide':'View'} log</button>`:''}</span></div>
${i.fail?`<pre class=err>${esc(i.fail.msg)}\n\n${esc(i.fail.tail)}</pre>`:''}
${open_[i.key]?`<pre>${esc(open_[i.key])}</pre>`:''}</div>`}).join('')
:'<div class=none>Nothing downloading right now.</div>';
const SC={failed:['bad','✖ FAILED'],unfinished:['off','■ UNFINISHED'],error:['bad','⚠ ERRORS']};
document.getElementById('errsub').textContent='(rescanned every 30s · full detail in '+(e.logdir||'~/monolith/logs')+'/download-errors.log and dashboard.log)';
document.getElementById('errs').innerHTML=(d.errors||[]).length?d.errors.map(x=>{const s=SC[x.status]||SC.error;return `<div class="row fail"><div class=top><div><b class=${s[0]}>${s[1]}</b> ${esc(x.book||x.src)}<div class=g>${esc(x.note||'')} · ${esc(x.src)} · ${x.count} error lines · last ${esc(x.when)}</div></div><span>${x.key?`<button class=go onclick="resume('${jq(x.key)}')">${x.status==='failed'?'↻ Retry':'▶ Resume'}</button>`:''}<button onclick="dismissE('${jq(x.src.startsWith('saved list')?x.book:x.src)}')">Dismiss</button></span></div><pre class=err>${esc(x.lines.join('\n'))}</pre></div>`}).join(''):'<div class=none>No open errors. ✓</div>';
const RV=d.resolved||[];document.getElementById('resolved').innerHTML=RV.length?`<details class=row><summary class=g>✓ ${RV.length} old errors already resolved (book finished later or is retrying) — click to see</summary>${RV.map(x=>`<div style="margin-top:8px"><span class=on>✓</span> ${esc(x.book||x.src)} <span class=g>${esc(x.note)} · ${x.count} old error lines</span></div>`).join('')}</details>`:'';
if(false)document.getElementById('errs').innerHTML=(d.errors||[]).length?d.errors.map(x=>`<div class="row fail"><div class=top><b class=bad>${esc(x.src)}</b><span class=g>${esc(x.when)}</span></div><pre class=err>${esc(x.lines.join('\n'))}</pre></div>`).join(''):'<div class=none>No errors found in download logs. ✓</div>';
}catch(err){document.getElementById('sub').textContent='dashboard offline: '+err}}
const cpuColor=i=>`hsl(${(i*137.5)%360},75%,58%)`;
function rate(b){return b>=1048576?(b/1048576).toFixed(1)+' MiB/s':b>=1024?(b/1024).toFixed(1)+' KiB/s':Math.round(b)+' B/s'}
function curve(x,pts,top,bot,cont){if(pts.length<2)return;if(cont)x.lineTo(pts[0][0],pts[0][1]);else x.moveTo(pts[0][0],pts[0][1]);
const cl=v=>Math.max(top,Math.min(bot,v));
for(let i=0;i<pts.length-1;i++){const p0=pts[i-1]||pts[i],p1=pts[i],p2=pts[i+1],p3=pts[i+2]||p2;
const c1x=p1[0]+(p2[0]-p0[0])/6,c1y=cl(p1[1]+(p2[1]-p0[1])/6),c2x=p2[0]-(p3[0]-p1[0])/6,c2y=cl(p2[1]-(p3[1]-p1[1])/6);
x.bezierCurveTo(c1x,c1y,c2x,c2y,p2[0],p2[1])}}
function hexA(col,a){if(col.startsWith('hsl'))return col.replace('hsl','hsla').replace(')',','+a+')');const n=parseInt(col.slice(1),16);return `rgba(${n>>16},${n>>8&255},${n&255},${a})`}
function pad(v,n){return v.length>=n?v:new Array(n-v.length).fill(v[0]).concat(v)}
function neon(x,pts,col,wid,top,bot,opt){opt=opt||{};const lite=opt.lite;
// 3D depth: dark extruded copy below/right
x.save();x.translate(lite?1.5:3,lite?2:4);x.beginPath();curve(x,pts,top,bot+6);x.strokeStyle='rgba(0,0,0,.55)';x.lineWidth=wid*1.6;x.filter=lite?'none':'blur(2px)';x.stroke();x.restore();
// outer glow (additive)
x.save();x.globalCompositeOperation='lighter';x.beginPath();curve(x,pts,top,bot);x.strokeStyle=hexA(col,lite?.18:.28);x.lineWidth=wid*(lite?2.6:4.5);
x.shadowColor=col;x.shadowBlur=lite?6:18;x.stroke();x.restore();
// colored body
x.beginPath();curve(x,pts,top,bot);x.strokeStyle=col;x.lineWidth=wid;x.shadowColor=col;x.shadowBlur=lite?3:8;x.stroke();x.shadowBlur=0;
// white-hot core
if(!lite){x.beginPath();curve(x,pts,top,bot);x.strokeStyle='rgba(255,255,255,.55)';x.lineWidth=Math.max(.6,wid*.35);x.stroke()}
// neon tip on newest point
if(opt.tip){const q=pts[pts.length-1];if(q[0]>0){x.save();x.globalCompositeOperation='lighter';const g=x.createRadialGradient(q[0],q[1],0,q[0],q[1],lite?6:11);
g.addColorStop(0,'rgba(255,255,255,.95)');g.addColorStop(.25,hexA(col,.9));g.addColorStop(1,hexA(col,0));x.fillStyle=g;x.beginPath();x.arc(q[0],q[1],lite?6:11,0,7);x.fill();x.restore()}}}
function neonFill(x,pts,col,top,bot){
// depth slab under the area
x.save();x.translate(0,5);x.beginPath();curve(x,pts,top,bot);x.lineTo(pts[pts.length-1][0],bot);x.lineTo(pts[0][0],bot);x.closePath();
x.fillStyle=hexA(col,.10);x.fill();x.restore();
x.beginPath();curve(x,pts,top,bot);x.lineTo(pts[pts.length-1][0],bot);x.lineTo(pts[0][0],bot);x.closePath();
const g=x.createLinearGradient(0,top,0,bot);g.addColorStop(0,hexA(col,.50));g.addColorStop(.55,hexA(col,.16));g.addColorStop(1,hexA(col,.02));x.fillStyle=g;x.fill();
// glossy top sheen
x.save();x.clip();const s2=x.createLinearGradient(0,top,0,top+(bot-top)*.35);s2.addColorStop(0,'rgba(255,255,255,.10)');s2.addColorStop(1,'rgba(255,255,255,0)');x.fillStyle=s2;x.fillRect(0,top,x.canvas.width,bot-top);x.restore()}
function neonBg(x,W,H,w,top,bot){const bg=x.createLinearGradient(0,0,0,H);bg.addColorStop(0,'#0a0f1a');bg.addColorStop(1,'#05070c');x.fillStyle=bg;x.fillRect(0,0,W,H);
const v=x.createRadialGradient(w/2,H*1.1,10,w/2,H*1.1,Math.max(w,H));v.addColorStop(0,'rgba(88,214,255,.07)');v.addColorStop(1,'rgba(88,214,255,0)');x.fillStyle=v;x.fillRect(0,0,W,H);
x.save();x.shadowColor='#58d6ff';x.shadowBlur=4;x.strokeStyle='rgba(88,214,255,.10)';x.lineWidth=1;
for(let i=0;i<=4;i++){const y=Math.round(top+(bot-top)*i/4)+.5;x.beginPath();x.moveTo(0,y);x.lineTo(w,y);x.stroke()}
for(let i=1;i<6;i++){const xx=Math.round(w*i/6)+.5;x.beginPath();x.moveTo(xx,0);x.lineTo(xx,H);x.stroke()}x.restore()}
function draw(id,series,max,fmt,T,fill){const c=document.getElementById(id),dpr=window.devicePixelRatio||1,W=c.clientWidth,H=c.clientHeight;
if(W<10||H<10)return;if(c.width!==Math.round(W*dpr))c.width=Math.round(W*dpr);if(c.height!==Math.round(H*dpr))c.height=Math.round(H*dpr);
const x=c.getContext('2d');x.setTransform(dpr,0,0,dpr,0,0);x.imageSmoothingEnabled=true;
const R=72,w=W-R,top=8,bot=H-6,WIN=60;x.clearRect(0,0,W,H);neonBg(x,W,H,w,top,bot);
x.fillStyle='#6e7681';x.font='10px ui-monospace,monospace';for(let i=0;i<=4;i++){const y=top+(bot-top)*i/4;x.fillText(fmt(max*(1-i/4)),w+6,y+3)}
x.save();x.beginPath();x.rect(0,0,w,H);x.clip();x.lineJoin='round';x.lineCap='round';
const ts=G.t,lite=series.length>6;
for(let [vals,col,wid] of series){if(!vals||vals.length<2)continue;
let pts=[];for(let i=0;i<vals.length&&i<ts.length;i++){pts.push([w-(T-ts[i])/WIN*w,top+(bot-top)*(1-Math.min(Math.max(vals[i],0),max)/max)])}
let a=0;while(a<pts.length-3&&pts[a+1][0]<-30)a++;pts=pts.slice(a);
if(pts.length<2)continue;if(pts[0][0]>-25)pts.unshift([-40,pts[0][1]]);
if(fill)neonFill(x,pts,col,top,bot);neon(x,pts,col,wid||1.4,top,bot,{lite:lite,tip:false})}
x.restore()}
let G=null,OFF=null,LASTT=0,DELAY=0.4,TW={},graphPending=false;
function merge(part){if(!G){G=part;return}
for(const k of ['t','cpu','mem','swap','rx','tx','gpu','vram']){G[k]=G[k].concat(part[k]||[]);if(G[k].length>270)G[k]=G[k].slice(-270)}
for(const k of ['cores','mem_now','net_now','gpu_now','has_gpu','vram_owners'])G[k]=part[k]}
async function graph(){if(document.hidden||graphPending)return;graphPending=true;try{const t0=Date.now();const part=await fetch('/graph'+(LASTT?'?since='+LASTT:'')).then(r=>r.json());const t1=Date.now();
const o=part.now-(t0+t1)/2000;OFF=OFF==null?o:OFF*.95+o*.05;merge(part);if(G.t.length)LASTT=G.t[G.t.length-1];
const last=G.cpu[G.cpu.length-1]||[];TW.cpu=last.length?last.reduce((a,b)=>a+b,0)/last.length:0;
const M=G.mem_now||{};TW.ram=M.used||0;TW.ramtot=M.total||1;const gg=G.gpu_now||{};TW.gpu=gg.util||0;TW.temp=gg.temp||0;
const N=G.net_now||{};TW.rx=N.rx||0;TW.tx=N.tx||0;
if(CUR==='dash'){
document.getElementById('cpuleg').innerHTML=last.map((v,k)=>`<span><i style="background:${cpuColor(k)}"></i>CPU${k+1} ${v.toFixed(1)}%</span>`).join('');
document.getElementById('memleg').innerHTML=`<span><i style="background:#f85149"></i>Memory ${gb(M.used||0)} (${(100*(M.used||0)/(M.total||1)).toFixed(1)}%) of ${gb(M.total||0)} · cache ${gb(M.cache||0)}</span><span><i style="background:#3fb950"></i>Swap ${gb(M.swap||0)} (${(100*(M.swap||0)/(M.swap_total||1)).toFixed(1)}%) of ${gb(M.swap_total||0)}</span>`;
document.getElementById('netleg').innerHTML=`<span><i style="background:#58a6ff"></i>Receiving ${rate(N.rx||0)} · total ${gb(N.rx_total||0)}</span><span><i style="background:#f0883e"></i>Sending ${rate(N.tx||0)} · total ${gb(N.tx_total||0)}</span>`;
document.getElementById('gpuleg').innerHTML=G.has_gpu?`<span><i style="background:#a371f7"></i>GPU load ${(gg.util||0).toFixed(0)}%</span><span><i style="background:#d29922"></i>VRAM ${gb((gg.used||0)*1048576)} / ${gb((gg.total||0)*1048576)}</span><span class=g>${(gg.temp||0).toFixed(0)}°C · ${(gg.power||0).toFixed(1)} W</span>`:'<span class=g>no NVIDIA card detected</span>'}
}catch(e){}finally{graphPending=false}}
const TWC={};function twv(k,sp){const t=TW[k];if(t==null)return null;TWC[k]=TWC[k]==null?t:TWC[k]+(t-TWC[k])*(sp||0.12);return TWC[k]}
// ---------- analog dials
let DTX=1;function dialBase(x,cx,cy,r,a0,a1,ticks,labels,title,accent){
x.save();x.lineCap='round';
// bezel
const bz=x.createRadialGradient(cx,cy,r*.2,cx,cy,r*1.12);bz.addColorStop(0,'#0b111b');bz.addColorStop(.85,'#0b111b');bz.addColorStop(.92,'#1e2a3a');bz.addColorStop(1,'#05070c');
x.fillStyle=bz;x.beginPath();x.arc(cx,cy,r*1.12,0,7);x.fill();
const chr=x.createLinearGradient(cx-r,cy-r*1.15,cx+r,cy+r*1.15);chr.addColorStop(0,'#5a6b80');chr.addColorStop(.35,'#1b2430');chr.addColorStop(.6,'#3b4a5c');chr.addColorStop(1,'#0b0f15');
x.strokeStyle=chr;x.lineWidth=Math.max(2,r*.035);x.beginPath();x.arc(cx,cy,r*1.12,0,7);x.stroke();
x.strokeStyle=hexA(accent,.18);x.lineWidth=1;x.shadowColor=accent;x.shadowBlur=12;x.beginPath();x.arc(cx,cy,r*1.075,0,7);x.stroke();x.shadowBlur=0;
// track
x.strokeStyle='rgba(255,255,255,.06)';x.lineWidth=r*.09;x.beginPath();x.arc(cx,cy,r*.86,a0,a1);x.stroke();
// ticks
for(let i=0;i<=ticks;i++){const a=a0+(a1-a0)*i/ticks,big=i%(ticks/ (labels.length-1))===0;
x.strokeStyle=big?hexA(accent,.95):'rgba(140,170,200,.35)';x.lineWidth=big?2:1;x.shadowColor=accent;x.shadowBlur=big?6:0;
x.beginPath();x.moveTo(cx+Math.cos(a)*r*(big?.70:.75),cy+Math.sin(a)*r*(big?.70:.75));x.lineTo(cx+Math.cos(a)*r*.80,cy+Math.sin(a)*r*.80);x.stroke()}
x.shadowBlur=0;x.fillStyle=DTX>1?'#a8b3bf':'#8b949e';x.font=`${DTX>1?'bold ':''}${Math.max(9,r*.09*DTX)}px ui-monospace,monospace`;x.textAlign='center';x.textBaseline='middle';
labels.forEach((l,i)=>{const a=a0+(a1-a0)*i/(labels.length-1);x.fillText(l,cx+Math.cos(a)*r*1.0,cy+Math.sin(a)*r*1.0)});
x.fillStyle=DTX>1?'#d0d7de':'#8b949e';x.font=`bold ${Math.max(10,r*.10*DTX)}px ui-monospace,monospace`;x.fillText(title,cx,cy-r*.32);x.restore()}
function glass(x,cx,cy,r){x.save();const gl=x.createLinearGradient(cx,cy-r*1.1,cx,cy-r*.05);gl.addColorStop(0,'rgba(255,255,255,.10)');gl.addColorStop(1,'rgba(255,255,255,0)');
x.fillStyle=gl;x.beginPath();x.ellipse(cx,cy-r*.42,r*.92,r*.62,0,Math.PI,0);x.fill();x.restore()}
function fitText(x,t,cx,y,maxW,px,bold){let f=px;do{x.font=`${bold?'bold ':''}${f}px ui-monospace,monospace`;if(x.measureText(t).width<=maxW)break;f-=.5}while(f>7);
if(x.measureText(t).width>maxW){while(t.length>3&&x.measureText(t+'…').width>maxW)t=t.slice(0,-1);t+='…'}x.fillText(t,cx,y)}
function dialText(x,cx,cy,r,big,col,sub,sub2){x.save();x.textAlign='center';x.textBaseline='middle';x.fillStyle='#fff';x.shadowColor=col;x.shadowBlur=12;
fitText(x,big,cx,cy+r*.36,r*1.1,Math.max(12,r*.19),true);x.shadowBlur=0;x.fillStyle='#9aa7b4';if(sub)fitText(x,sub,cx,cy+r*.55,r*.95,Math.max(8,r*.09));
if(sub2){x.fillStyle='#6e7681';fitText(x,sub2,cx,cy+r*.68,r*.8,Math.max(8,r*.085))}x.restore()}
function zone(x,cx,cy,r,f0,f1,col){x.save();x.strokeStyle=hexA(col,.38);x.lineWidth=r*.04;x.beginPath();x.arc(cx,cy,r*.66,A0+(A1-A0)*f0,A0+(A1-A0)*f1);x.stroke();x.restore()}
function lvl(v,lo,hi,c0){return v>hi?'#f85149':v>lo?'#ffd33d':c0}
function drawCpuDial(){const d=dialCanvas('d-cpu');if(!d)return;const {x,r,cx,cy}=d;dialBase(x,cx,cy,r,A0,A1,20,['0','20','40','60','80','100'],'CPU  %','#3fb950');
const v=TWC.cpu??0,a=A0+(A1-A0)*Math.min(1,v/100);zone(x,cx,cy,r,.7,.9,'#ffd33d');zone(x,cx,cy,r,.9,1,'#f85149');
arcFill(x,cx,cy,r,A0,a,lvl(v,70,90,'#3fb950'));needle(x,cx,cy,r,a,'#7ee787');glass(x,cx,cy,r);
const t=(document.getElementById('ls-cpu')||{}).textContent||'';const parts=t.split(' · ');dialText(x,cx,cy,r,v.toFixed(1)+'%','#3fb950',(parts[0]||'').slice(0,22),parts.slice(1).join(' · ').slice(0,28))}
function drawGpuDial(){const d=dialCanvas('d-gpu');if(!d)return;const {x,r,cx,cy}=d;dialBase(x,cx,cy,r,A0,A1,20,['0','20','40','60','80','100'],'GPU  %','#a371f7');
const v=TWC.gpu??0,tp=TWC.temp??0,vr=(G&&G.vram&&G.vram.length)?G.vram[G.vram.length-1]:0,a=A0+(A1-A0)*Math.min(1,v/100),av=A0+(A1-A0)*Math.min(1,vr/100);
zone(x,cx,cy,r,.85,1,'#f85149');
x.save();x.globalCompositeOperation='lighter';x.strokeStyle=hexA('#d29922',.85);x.lineWidth=r*.035;x.shadowColor='#d29922';x.shadowBlur=10;x.lineCap='round';x.beginPath();x.arc(cx,cy,r*.775,A0,Math.max(A0+.001,av));x.stroke();x.restore();
arcFill(x,cx,cy,r,A0,a,lvl(v,75,92,'#a371f7'));needle(x,cx,cy,r,a,'#d2a8ff');glass(x,cx,cy,r);
const t=(document.getElementById('ls-gpu')||{}).textContent||'';const has=!/no NVIDIA/.test(t);const vm=(t.match(/VRAM (.*)/)||[])[1]||'';
dialText(x,cx,cy,r,has?v.toFixed(0)+'%':'—','#a371f7',has?`${tp.toFixed(0)}°C · ${(t.split(' · ')[1]||'')}`:'no NVIDIA card',has?('VRAM '+vm).slice(0,26):'')}
function arcFill(x,cx,cy,r,a0,a,col){x.save();x.lineCap='round';x.globalCompositeOperation='lighter';x.strokeStyle=hexA(col,.85);x.lineWidth=r*.09;x.shadowColor=col;x.shadowBlur=14;
x.beginPath();x.arc(cx,cy,r*.86,a0,Math.max(a0+.001,a));x.stroke();x.restore()}
function needle(x,cx,cy,r,a,col,len){len=len||.78;x.save();
x.translate(cx+2,cy+3);x.rotate(a);x.fillStyle='rgba(0,0,0,.55)';x.beginPath();x.moveTo(-r*.12,-3);x.lineTo(r*len,0);x.lineTo(-r*.12,3);x.fill();x.setTransform(x.getTransform());x.restore();
x.save();x.translate(cx,cy);x.rotate(a);x.globalCompositeOperation='lighter';x.shadowColor=col;x.shadowBlur=16;
const g=x.createLinearGradient(-r*.12,0,r*len,0);g.addColorStop(0,hexA(col,.4));g.addColorStop(1,'#ffffff');x.fillStyle=g;
x.beginPath();x.moveTo(-r*.12,-r*.025);x.lineTo(r*len,0);x.lineTo(-r*.12,r*.025);x.closePath();x.fill();x.restore();
x.save();const hub=x.createRadialGradient(cx-2,cy-2,1,cx,cy,r*.09);hub.addColorStop(0,'#e6edf3');hub.addColorStop(1,'#30363d');x.fillStyle=hub;x.shadowColor=col;x.shadowBlur=8;x.beginPath();x.arc(cx,cy,r*.075,0,7);x.fill();x.restore()}
function dialCanvas(id,fill){const c=document.getElementById(id);if(!c)return null;const dpr=window.devicePixelRatio||1,W=c.clientWidth,H=c.clientHeight;if(W<20||H<20)return null;
if(c.width!==Math.round(W*dpr))c.width=Math.round(W*dpr);if(c.height!==Math.round(H*dpr))c.height=Math.round(H*dpr);const x=c.getContext('2d');x.setTransform(dpr,0,0,dpr,0,0);x.clearRect(0,0,W,H);
const r=fill?Math.min(W/2.45,H/2.3):Math.min(W*.38,H*.48),cx=W/2,cy=fill?H/2+r*.02:H*.56;return {x,W,H,r,cx,cy}}
const A0=Math.PI*.75,A1=Math.PI*2.25;
function drawRamDial(){const d=dialCanvas('d-ram');if(!d)return;const {x,r,cx,cy}=d;const tot=TW.ramtot||1,totG=tot/1e9;
const step=totG>96?32:totG>48?16:8,mx=Math.ceil(totG/step)*step,n=mx/step;const labels=Array.from({length:n+1},(_,i)=>i*step+'');
dialBase(x,cx,cy,r,A0,A1,n*4,labels,'RAM  GB','#f85149');
const v=twv('ramd',0.08)??0,f=Math.min(1,(v/1e9)/mx),a=A0+(A1-A0)*f;
// red zone above 85% of installed
const rz=A0+(A1-A0)*Math.min(1,totG*.85/mx);x.save();x.strokeStyle='rgba(248,81,73,.35)';x.lineWidth=r*.04;x.beginPath();x.arc(cx,cy,r*.66,rz,A0+(A1-A0)*Math.min(1,totG/mx));x.stroke();x.restore();
arcFill(x,cx,cy,r,A0,a,'#f85149');needle(x,cx,cy,r,a,'#ff7b72');glass(x,cx,cy,r);
x.save();x.textAlign='center';x.fillStyle='#fff';x.font=`bold ${Math.max(12,r*.17)}px ui-monospace,monospace`;x.shadowColor='#f85149';x.shadowBlur=10;
x.fillText((v/1e9).toFixed(2)+' GB',cx,cy+r*.42);x.shadowBlur=0;x.fillStyle='#8b949e';x.font=`${Math.max(9,r*.09)}px ui-monospace,monospace`;
x.fillText((100*v/tot).toFixed(1)+'% of '+totG.toFixed(1)+' GB',cx,cy+r*.62);x.restore()}
const LMIN=3,LMAX=8; // 1 KB/s .. 100 MB/s (log10 bytes)
function lf(v){return Math.min(1,Math.max(0,(Math.log10(Math.max(v,1))-LMIN)/(LMAX-LMIN)))}
function drawNetDial(){const d=dialCanvas('d-net');if(!d)return;const {x,r,cx,cy}=d;
dialBase(x,cx,cy,r,A0,A1,20,['1K','10K','100K','1M','10M','100M'],'NETWORK  B/s','#58a6ff');
const rx=twv('rxd',0.10)??0,tx=twv('txd',0.10)??0,ar=A0+(A1-A0)*lf(rx),at=A0+(A1-A0)*lf(tx);
arcFill(x,cx,cy,r,A0,ar,'#58a6ff');
x.save();x.globalCompositeOperation='lighter';x.strokeStyle=hexA('#f0883e',.8);x.lineWidth=r*.035;x.shadowColor='#f0883e';x.shadowBlur=10;x.lineCap='round';x.beginPath();x.arc(cx,cy,r*.775,A0,Math.max(A0+.001,at));x.stroke();x.restore();
needle(x,cx,cy,r,at,'#f0883e',.66);needle(x,cx,cy,r,ar,'#58a6ff',.80);glass(x,cx,cy,r);
x.save();x.textAlign='center';x.font=`bold ${Math.max(11,r*.14)}px ui-monospace,monospace`;x.fillStyle='#79c0ff';x.shadowColor='#58a6ff';x.shadowBlur=10;
x.fillText('↓ '+rate(rx),cx,cy+r*.40);x.fillStyle='#ffa657';x.shadowColor='#f0883e';x.fillText('↑ '+rate(tx),cx,cy+r*.60);x.restore()}
let NETMAX=1024;
function frame(){requestAnimationFrame(frame);if(!ecoTick('frame'))return;if(!G||!G.t||G.t.length<2||OFF==null)return;
const T=Date.now()/1000+OFF-DELAY;
const c=twv('cpu');if(c!=null){const e=document.getElementById('n-cpu');if(e)e.textContent=c.toFixed(1)+'%';const a=document.getElementById('cpuavg');if(a)a.textContent='avg '+c.toFixed(1)+'%'}
twv('ram');
const g=twv('gpu'),tp=twv('temp');if(g!=null){const e=document.getElementById('n-gpu');if(e)e.textContent=g.toFixed(0)+'% · '+tp.toFixed(0)+'°C'}
if(CUR!=='dash')return;
TW.ramd=TW.ram;TW.rxd=TW.rx;TW.txd=TW.tx;drawCpuDial();drawRamDial();drawGpuDial();drawNetDial();try{drawGauges()}catch(e){}
const CA=G.cpu.map(r=>r&&r.length?r.reduce((a,b)=>a+b,0)/r.length:0);
hist('h-cpu',CA,'#3fb950',v=>v/100,T);hist('h-ram',G.mem,'#ff4d5e',v=>v/100,T);hist('h-gpu',G.gpu||[],'#a371f7',v=>v/100,T);hist('h-net',G.rx,'#39d0d8',v=>lf(v),T);
draw('ccpu',Array.from({length:G.cores},(_,k)=>[G.cpu.map(r=>r[k]),cpuColor(k),1.3]),100,v=>Math.round(v)+' %',T,false);
draw('cmem',[[G.mem,'#f85149',2.2],[G.swap,'#3fb950',2.2]],100,v=>Math.round(v)+' %',T,true);
const vis=Math.min(240,G.t.length);const target=Math.max(1024,...G.rx.slice(-vis),...G.tx.slice(-vis))*1.2;NETMAX+=(target-NETMAX)*(target>NETMAX?0.25:0.02);
draw('cnet',[[G.rx,'#58a6ff',2.2],[G.tx,'#f0883e',2.2]],NETMAX,rate,T,true);
draw('cgpu',[[G.gpu,'#a371f7',2.2],[G.vram,'#d29922',2.2]],100,v=>Math.round(v)+' %',T,true)}
requestAnimationFrame(frame);
go();setInterval(go,1000);graph();setInterval(graph,250);


var CUR='ai',LOGP=null,LOGS=[];
// 1.2.7: Engines lives inside the Library tab; tab('eng') (old links, Needle "open engines") opens Library > Engines
var LIBSEC='kiwix';try{LIBSEC=localStorage.getItem('mono-libsec')==='eng'?'eng':'kiwix'}catch(e){}
// Each section names its handler: kiwix (the Kiwix server), page (a MONOLITH page such as Engines), docs (shelf + reader), video (shelf + player)
var LIBS=null,LGQ='',LGBUSY=false;
async function libLoad(){if(LGBUSY)return;LGBUSY=true;try{LIBS=await fetch('/libsec').then(r=>r.json());const bar=document.getElementById('libbar');if(!bar)return;
bar.innerHTML=LIBS.sections.map(s=>`<button data-ls="${s.id}" onclick="libSec('${s.id}')" title="${esc(s.name)}${s.folder?' · '+esc(s.folder):''}">${s.icon} ${esc(s.name)}${s.handler==='docs'||s.handler==='video'?`<span class=ln>${s.count}</span>`:''}</button>`).join('')+`<a class=libpop id=libpop target=_blank title="open this section in its own tab">↗</a>`;
if(!LIBS.sections.some(s=>s.id===LIBSEC))LIBSEC='kiwix';libSec(LIBSEC,true)}catch(e){console.error(e)}finally{LGBUSY=false}}
function libSec(k,keep){LIBSEC=k||'kiwix';try{localStorage.setItem('mono-libsec',LIBSEC)}catch(e){}
const s=LIBS&&LIBS.sections.find(x=>x.id===LIBSEC),h=s?s.handler:(LIBSEC==='eng'?'page':'kiwix'),box=h==='kiwix'?'kiwix':h==='page'?'eng':'gen';
document.querySelectorAll('.libbar button').forEach(b=>b.classList.toggle('act',b.dataset.ls===LIBSEC));document.querySelectorAll('.libsec').forEach(x=>x.classList.toggle('on',x.id==='ls-'+box));
const f=document.getElementById(box==='eng'?'f-eng':'f-lib');if(box!=='gen'&&f&&!f.src&&(box==='eng'||SVC.lib!==false))f.src=f.dataset.src;
const p=document.getElementById('libpop'),l=document.getElementById('lib');if(p){p.style.display=box==='gen'?'none':'';p.href=box==='eng'?'/engines':(l?l.href:'http://localhost:8890')}
if(box==='gen'&&s){if(!keep||document.getElementById('lg-h').dataset.s!==s.id){lgClose();document.getElementById('lg-q').value=LGQ=''}lgRender()}}
function kxBase(){const l=document.getElementById('lib');return (l&&l.href||(LIBS&&LIBS.kiwix)||'http://localhost:8890').replace(/\/$/,'')}
function lgRender(){const s=LIBS&&LIBS.sections.find(x=>x.id===LIBSEC);if(!s||!s.folder&&!s.zims)return;const h=document.getElementById('lg-h');h.textContent=s.icon+' '+s.name;h.dataset.s=s.id;
LGQ=(document.getElementById('lg-q').value||'').toLowerCase();const fs=(s.files||[]).filter(x=>!LGQ||x.f.toLowerCase().includes(LGQ)),zs=(s.zims||[]).filter(z=>!LGQ||z.toLowerCase().includes(LGQ));
document.getElementById('lg-n').textContent=(s.files||[]).length+' file'+((s.files||[]).length===1?'':'s')+((s.zims||[]).length?' · '+s.zims.length+' library book'+(s.zims.length===1?'':'s'):'');
const vid=s.handler==='video';let o='';
if(zs.length)o+=`<div class=lgsub>In the Kiwix library</div>`+zs.map(z=>`<div class=lgi onclick="lgZim('${jq(z)}')"><b title="${esc(z)}">${esc(z.replace(/_/g,' '))}</b><span class=zt>opens in Kiwix</span></div>`).join('');
if(fs.length)o+=(zs.length?`<div class=lgsub>Files on this computer</div>`:'')+fs.slice(0,600).map(x=>`<div class=lgi onclick="lgOpen('${jq(x.f)}')"><b title="${esc(x.f)}">${vid?'▶ ':''}${esc(x.f.split('/').pop())}</b><span>${gb(x.size)} · ${esc((x.f.match(/\.([^.]+)$/)||[])[1]||'').toUpperCase()}${x.f.includes('/')?' · '+esc(x.f.split('/').slice(0,-1).join('/')):''}</span></div>`).join('')+(fs.length>600?`<div class=lgsub>${fs.length-600} more: type in the filter to find them</div>`:'');
if(!o)o=LGQ?`<div class=lgempty>Nothing here matches “${esc(LGQ)}”.</div>`:`<div class=lgempty><b>${esc(s.name)} is empty for now.</b><br>Drop ${vid?'video files (MP4, WebM, MKV)':'PDF, EPUB or text files'} here, use <b>＋ Add files</b>, or copy them into <code>${esc(s.folder)}</code>.<br>${vid?'They play right here, with seeking.':'PDFs and text open right here; EPUB and other formats download to your usual reader.'}</div>`;
document.getElementById('lg-list').innerHTML=o}
function lgClose(){document.getElementById('ls-gen').classList.remove('view');document.getElementById('lg-vbody').innerHTML=''}
function lgShow(title,url,html){document.getElementById('lg-vt').textContent=title;const a=document.getElementById('lg-vo');a.href=url;document.getElementById('lg-vbody').innerHTML=html;document.getElementById('ls-gen').classList.add('view')}
function lgZim(z){const u=kxBase()+'/content/'+encodeURIComponent(z);lgShow(z.replace(/_/g,' '),u,`<iframe src="${esc(u)}"></iframe>`)}
function lgOpen(f){const s=LIBS.sections.find(x=>x.id===LIBSEC),u='/libfile?s='+encodeURIComponent(s.id)+'&f='+encodeURIComponent(f),ext=((f.match(/\.([^.]+)$/)||[])[1]||'').toLowerCase(),name=f.split('/').pop();
if(s.handler==='video')return lgShow(name,u,`<video src="${esc(u)}" controls autoplay></video>`);
if(['pdf','txt','md','html','htm'].includes(ext))return lgShow(name,u,`<iframe src="${esc(u)}"></iframe>`);
lgShow(name,u,`<div class=lgdl><div>${esc(ext.toUpperCase())} files can't be shown inside the browser.<br><a href="${esc(u)}" download>⬇ Open ${esc(name)} in your book reader</a></div></div>`)}
async function lgSend(files){const s=LIBS&&LIBS.sections.find(x=>x.id===LIBSEC);if(!s||!s.folder)return;for(const f of files){toast('⬆ copying '+f.name+' ('+gb(f.size)+')…');
try{const r=await fetch('/upload?cat='+encodeURIComponent(s.id)+'&name='+encodeURIComponent(f.name),{method:'POST',headers:{'X-Mono':'1'},body:f});toast((await r.json()).msg)}catch(e){toast('upload failed: '+e)}}libLoad()}
// ---- 8.8 ⌘ COMMAND: ring gauges, segment bars, timeline; also feeds the mini gauges sprinkled through other tabs
const CMD={d:null,busy:false};
function cmdEsc(s){return String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
function cmdCol(p){return p>=90?'#f85149':p>=75?'#d29922':'#a371f7'}
function cRing(pct,label,val,size,sub,col){pct=Math.max(0,Math.min(100,+pct||0));size=size||120;const r=size/2-9,c=size/2,a0=135,sweep=270,
 pt=(deg,rr)=>{const t=(deg-90)*Math.PI/180;return[c+rr*Math.cos(t),c+rr*Math.sin(t)]},arc=(d0,d1,rr)=>{const[x0,y0]=pt(d0+90,rr),[x1,y1]=pt(d1+90,rr);return`M${x0.toFixed(1)} ${y0.toFixed(1)}A${rr} ${rr} 0 ${d1-d0>180?1:0} 1 ${x1.toFixed(1)} ${y1.toFixed(1)}`};
 col=col||cmdCol(pct);let ticks='';for(let i=0;i<=27;i++){const d=a0+sweep*i/27,[x0,y0]=pt(d+90,r+6),[x1,y1]=pt(d+90,r+(i%9?3:1));ticks+=`<line x1="${x0.toFixed(1)}" y1="${y0.toFixed(1)}" x2="${x1.toFixed(1)}" y2="${y1.toFixed(1)}" stroke="${i/27*100<=pct?col:'#30363d'}" stroke-width="${i%9?1:2}"/>`}
 const end=a0+sweep*pct/100;
 return`<div class=cring><svg width=${size} height=${size} viewBox="0 0 ${size} ${size}">${ticks}<path d="${arc(a0,a0+sweep,r-4)}" stroke="#21262d" stroke-width="${size/13}" fill="none" stroke-linecap="round"/>`+
 (pct>0.5?`<path d="${arc(a0,end,r-4)}" stroke="${col}" stroke-width="${size/13}" fill="none" stroke-linecap=round style="filter:drop-shadow(0 0 4px ${col})"/>`:'')+
 `</svg><div class=rv style="font-size:${(size/4.6).toFixed(0)}px">${val!=null?val:Math.round(pct)+'<small style="font-size:.5em">%</small>'}</div><div class=rl>${cmdEsc(label)}</div>${sub!=null?`<div class=rs style="width:${size}px;margin:2px auto 0" title="${cmdEsc(sub)}">${cmdEsc(sub)}</div>`:''}</div>`}
function cSeg(pct,n){n=n||32;pct=Math.max(0,Math.min(100,+pct||0));let h='';for(let i=0;i<n;i++){const on=(i+.5)/n*100<=pct,w=(i/n)*100;h+=`<i class="${on?'on'+(w>=90?' r':w>=75?' w':''):''}"></i>`}return`<div class=seg>${h}</div>`}
function cmdGB(b){return (b/1073741824).toFixed(b>=1e11?0:1)}
function cmdAgo(s){if(s==null)return'never';s=Math.max(0,s);return s<90?'just now':s<5400?Math.round(s/60)+' min ago':s<172800?Math.round(s/3600)+' h ago':Math.round(s/86400)+' d ago'}
function cmdIn(m){return m<60?'in '+m+' min':'in '+Math.floor(m/60)+' h '+String(m%60).padStart(2,'0')}
function cmdMini(d){if(!d)return'';let h='';(d.gpus||[]).forEach(g=>{h+=cRing(g.util,'GPU'+(d.gpus.length>1?g.i:''),null,64)+cRing(g.total?100*g.used/g.total:0,'VRAM'+(d.gpus.length>1?g.i:''),null,64)});
 const s=d.sys||{};h+=cRing(s.cpu_pct,'CPU',null,64)+cRing(s.ram_total?100*s.ram_used/s.ram_total:0,'RAM',null,64);
 const live=(d.brains||[]).filter(b=>b.status==='loaded');h+=`<div><div class=lbl>MODE</div><div style="color:#a371f7;font-weight:bold;letter-spacing:.2em">${cmdEsc((d.mode||'').toUpperCase())}</div><div class=lbl style="margin-top:3px">${live.length?cmdEsc(live.map(b=>b.slot.toUpperCase()).join(' · ')):'NO BRAIN LOADED'}</div></div>`;return h}
function cmdTop(d){const el=document.getElementById('topg');if(!el||!d)return;let h='';(d.gpus||[]).slice(0,3).forEach(g=>{h+=cRing(g.util,'',null,30,null)});el.innerHTML=h;el.title='GPU load · open ⌘ Command';
 document.querySelectorAll('.pane.act .cmdstrip').forEach(x=>{x.innerHTML=cmdMini(d)})}
function cmdRender(d){CMD.d=d;cmdTop(d);if(CUR!=='command')return;const s=d.sys||{};
 document.getElementById('cmd-sub').textContent=(d.version||'')+' · up '+(s.uptime?(s.uptime>=86400?Math.floor(s.uptime/86400)+'d ':'')+Math.floor(s.uptime%86400/3600)+'h '+Math.floor(s.uptime%3600/60)+'m':'?')+' · load '+([].concat(s.load||[]).join(' ')||'?')+' · mode '+(d.mode||'').toUpperCase();
 document.getElementById('cmd-modes').innerHTML=(d.modes||[]).map(m=>`<button class="cmdmode${d.mode===m.id?' on':''}${d.want&&d.want!==d.mode&&d.want===m.id?' det':''}" onclick="cmdMode('${m.id}')" title="${cmdEsc(m.sub)}"><b>${m.label}</b><small>${cmdEsc(m.sub)}</small></button>`).join('');
 const gp=d.gpus||[];document.getElementById('cmd-gname').textContent=gp.length?gp.length+' card'+(gp.length>1?'s':''):'no card seen';
 document.getElementById('cmd-gpu').innerHTML=gp.length?gp.map(g=>cRing(g.util,'GPU '+g.i,null,gp.length>2?104:gp.length>1?128:156,(g.name||'').replace(/NVIDIA |GeForce |Tesla |-PCIE.*/g,'')+' · '+Math.round(g.temp)+'°C · '+Math.round(g.power)+'W')).join(''):'<div class=cmdrow>nvidia-smi is not answering</div>';
 let m='';gp.forEach(g=>{const p=g.total?100*g.used/g.total:0;m+=`<div class=meter><span>VRAM ${g.i}</span><b>${(g.used/1024).toFixed(1)} / ${(g.total/1024).toFixed(0)} GB</b></div>`+cSeg(p)});
 if(s.ram_total)m+=`<div class=meter><span>RAM</span><b>${cmdGB(s.ram_used)} / ${cmdGB(s.ram_total)} GB</b></div>`+cSeg(100*s.ram_used/s.ram_total);
 (d.disks||[]).forEach(x=>{m+=`<div class=meter><span>${cmdEsc(x.label)}</span><b>${cmdGB(x.total-x.used)} GB free</b></div>`+cSeg(100*x.used/x.total,24)});document.getElementById('cmd-mem').innerHTML=m;
 document.getElementById('cmd-cpun').textContent=(s.cpu||'').replace(/\(R\)|\(TM\)|CPU|Processor/g,'').trim()+(s.threads?' · '+s.threads+' threads':'');
 const g0=gp[0]||{};document.getElementById('cmd-cpu').innerHTML=cRing(s.cpu_pct,'CPU',null,128,'all threads')+(gp.length?cRing(Math.min(100,gp.reduce((a,g)=>a+g.temp,0)/gp.length),'GPU TEMP',Math.round(gp.reduce((a,g)=>a+g.temp,0)/gp.length)+'°',96,'average',gp.some(g=>g.temp>=80)?'#d29922':'#58d6ff')+cRing(g0.plimit?100*gp.reduce((a,g)=>a+g.power,0)/gp.reduce((a,g)=>a+(g.plimit||0),0):0,'POWER',Math.round(gp.reduce((a,g)=>a+g.power,0))+'W',96,'of the cards\' limit','#58d6ff'):'');
 const br=d.brains||[],live=br.filter(b=>b.status==='loaded'),run=live.reduce((a,b)=>a+(b.busy||0),0),par=live.reduce((a,b)=>a+(b.parallel||0),0);
 document.getElementById('cmd-kpi').innerHTML=`<div><label>Loaded</label><div class=cmdbig>${live.length}<small>/ ${br.length}</small></div></div><div><label>Running</label><div class=cmdbig>${run}<small>REQ</small></div></div><div><label>Free lanes</label><div class=cmdbig>${Math.max(0,par-run)}<small>/ ${par}</small></div></div>`;
 document.getElementById('cmd-brains').innerHTML=br.length?br.map(b=>`<div class=cmdrow><span class="dot ${b.status==='loaded'?(b.busy?'live':'ok'):b.status==='loading'?'live':b.failed?'red':''}"></span><b style="min-width:6.5em">${b.slot.toUpperCase()}</b><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${cmdEsc(b.name)}${b.lora?' +LoRA':''}${b.default?' ★':''}</span><span class=r>${b.status==='loaded'?(b.busy||0)+'/'+(b.parallel||'?')+' busy':cmdEsc(b.status)}</span></div>`).join(''):'<div class=cmdrow>no model slots set · see 🧬 Models</div>';
 const at=d.attention||[];document.getElementById('cmd-attn-n').textContent=at.length?at.length+' item'+(at.length>1?'s':''):'all clear';
 document.getElementById('cmd-attn').innerHTML=at.length?at.map(a=>`<div class=cmdrow><span class="dot ${a.level==='red'?'red':'bad'}"></span>${cmdEsc(a.text)}</div>`).join(''):'<div class=cmdrow><span class="dot ok"></span>Nothing needs you right now.</div>';
 document.getElementById('cmd-prot').innerHTML=(d.protection||[]).map(p=>`<div class=cmdrow><span class="dot ${p.ok?'ok':'bad'}"></span><span>${cmdEsc(p.label)}</span><span class=r title="${cmdEsc(p.note)}">${cmdAgo(p.age)} · ${cmdEsc((p.note||'').slice(0,26))}</span></div>`).join('');
 document.getElementById('cmd-sched').innerHTML=(d.schedule||[]).map(x=>`<div class=cmdrow><span class="dot" style="background:#d29922"></span>${cmdEsc(x.label)}<span class=r>${cmdIn(x.m)}</span></div>`).join('')||'<div class=cmdrow>nothing planned in the next 12 h</div>';
 document.getElementById('cmd-act').innerHTML=(d.activity||[]).map(a=>`<div class=cmdrow><span class="dot ${a.kind==='mode'?'live':''}"></span>${cmdEsc(a.text)}<span class=r>${new Date(a.t*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'})}</span></div>`).join('')||'<div class=cmdrow>quiet so far</div>';
 cmdTimeline(d)}
function cmdTimeline(d){const cv=document.getElementById('cmd-tl');if(!cv||!cv.offsetParent)return;const dpr=devicePixelRatio||1,W=cv.clientWidth,H=cv.clientHeight;cv.width=W*dpr;cv.height=H*dpr;const x=cv.getContext('2d');x.scale(dpr,dpr);
 const L=34,R=W-8,T=8,B=H-20,mid=L+(R-L)/2,now=d.now,X=t=>L+(t-(now-43200))/86400*(R-L),Y=v=>B-(B-T)*Math.max(0,Math.min(100,v))/100;
 x.font='10px ui-monospace,monospace';x.fillStyle='#6e7681';x.strokeStyle='#21262d';x.lineWidth=1;
 for(const v of[0,25,50,75,100]){x.beginPath();x.moveTo(L,Y(v));x.lineTo(R,Y(v));x.stroke();x.fillText(v+'%',2,Y(v)+3)}
 for(let h=-12;h<=12;h+=3){const px=X(now+h*3600);x.beginPath();x.moveTo(px,T);x.lineTo(px,B);x.stroke();x.fillText(h===0?'NOW':(h>0?'+':'')+h+'h',px-(h===0?10:9),H-6)}
 x.fillStyle='#a371f70d';x.fillRect(mid,T,R-mid,B-T);
 const hist=d.hist||[],line=(get,col,fill)=>{const pts=hist.filter(h=>get(h)!=null);if(pts.length<2)return;x.beginPath();pts.forEach((h,i)=>{const px=X(h.t),py=Y(get(h));i?x.lineTo(px,py):x.moveTo(px,py)});
  if(fill){x.lineTo(X(pts[pts.length-1].t),B);x.lineTo(X(pts[0].t),B);x.closePath();const g=x.createLinearGradient(0,T,0,B);g.addColorStop(0,col+'88');g.addColorStop(1,col+'05');x.fillStyle=g;x.fill();return}x.strokeStyle=col;x.lineWidth=1.4;x.stroke()};
 line(h=>h.gpu&&h.gpu.length?Math.max(...h.gpu):null,'#a371f7',true);line(h=>h.gpu&&h.gpu.length?Math.max(...h.gpu):null,'#a371f7');line(h=>h.cpu,'#39d0c0');line(h=>h.ram,'#3fb950');
 if(hist.length<2){x.fillStyle='#6e7681';x.fillText('collecting… one sample a minute',L+10,T+16)}
 x.strokeStyle='#a371f7';x.lineWidth=2;x.beginPath();x.moveTo(mid,T);x.lineTo(mid,B);x.stroke();
 (d.schedule||[]).forEach((s,i)=>{const px=X(s.t);x.fillStyle='#d29922';x.beginPath();x.moveTo(px,B);x.lineTo(px-5,B-9);x.lineTo(px+5,B-9);x.fill();x.strokeStyle='#d2992266';x.beginPath();x.moveTo(px,B-9);x.lineTo(px,T+14+i*12);x.stroke();x.fillStyle='#d29922';const t=s.label.split(' (')[0];x.fillText(t,Math.min(px+4,R-x.measureText(t).width),T+12+i*12)})}
async function cmdPoll(){if(CMD.busy)return;CMD.busy=true;try{const r=await fetch('/command/state');cmdRender(await r.json())}catch(e){}CMD.busy=false}
async function cmdMode(m){const el=document.getElementById('cmd-sub');el.textContent='switching to '+m.toUpperCase()+'…';try{el.textContent=await post('/command/mode',{mode:m})}catch(e){el.textContent='could not switch'}setTimeout(cmdPoll,800)}
setInterval(()=>{if(document.hidden)return;if(CUR==='command'||document.querySelector('.pane.act .cmdstrip'))cmdPoll();else if(Date.now()%10000<3100)cmdPoll()},3000);
window.addEventListener('resize',()=>{if(CMD.d&&CUR==='command')cmdTimeline(CMD.d)});
setTimeout(cmdPoll,1500);
function tab(t){if(t==='eng'){LIBSEC='eng';t='lib'}CUR=t;try{localStorage.setItem('mono-tab',t)}catch(e){}
document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('act',x.dataset.t===t));
document.querySelectorAll('.pane').forEach(x=>x.classList.toggle('act',x.id==='pane-'+t));if(t==='command'||document.querySelector('#pane-'+t+' .cmdstrip'))setTimeout(()=>CMD.d?cmdRender(CMD.d):cmdPoll(),0);
const f=document.getElementById('f-'+t);if(f&&!f.src)f.src=f.dataset.src;if(t==='art')setTimeout(artLoad,0);if(t==='music')setTimeout(()=>{muLoadStations();muRenderEq();muUI()},0);
if(t==='studio'){const f=document.getElementById('f-studio');if(!f.dataset.on){const u=location.protocol+'//'+location.hostname+':8188/';fetch(u,{mode:'no-cors'}).then(()=>{f.dataset.on=1;f.src=u;document.getElementById('studio-off').style.display='none'}).catch(()=>{document.getElementById('studio-off').style.display='block'})}}if(t==='term'){const f=document.getElementById('f-term');if(!f.dataset.on){f.dataset.on=1;const u=location.protocol+'//'+location.hostname+':7682/';fetch(u,{mode:'no-cors'}).then(()=>{f.src=u}).catch(()=>{document.getElementById('term-note').style.display='block'})}}if(t==='lib'){libSec(LIBSEC,true);libLoad()}if(t==='logs')loadLogs();if(t==='ai'&&window.NB&&NB&&document.getElementById('nb-chip').classList.contains('on'))NB.show();if(t==='harness'){hLoad();let hv='inst';try{hv=localStorage.getItem('mono-hview')||'inst'}catch(e){}hView(hv)}if(t==='bk')bkLoad();if(t==='neural'&&window.NN){if(!NN.loaded)nnLoad(false);NN.redraw=true;setTimeout(()=>{NN.redraw=true;if(NN.fitted)nnFit()},60)}if(t==='sys')nerd();if(t==='add')loadAdd();if(t==='dl'&&DL)renderDL(DL);if(t==='models')loadModels();history.replaceState(null,'','#'+t)}
var LOGBUF=[],LOGPAGE=0,LOGMORE=false,LOGSIG='',LOGBUSY=false;
async function loadLogs(){try{const all=document.getElementById('allold').checked;LOGS=await fetch('/logs'+(all?'?all=1':'')).then(r=>r.json());let g='',h='';
for(const l of LOGS){if(l.group!==g){g=l.group;h+=`<div class=lgrp>${esc(g)}</div>`}
h+=`<div class="lf ${l.path===LOGP?'act':''}" onclick="pick('${jq(l.path)}')"><div class=n>${esc(l.short.split('/').pop())}</div><div class=g>${gb(l.size)} · ${new Date(l.mtime*1000).toLocaleString()}${l.errors?` · <span class=bad>${l.errors} errors</span>`:''}</div></div>`}
document.getElementById('loglist').innerHTML=h||`<div class=none>no logs changed in the last 12 hours — tick "show older logs"</div>`;
const ne=LOGS.filter(l=>l.errors).length;document.getElementById('logbadge').textContent=ne?'('+ne+')':'';
if(!LOGP&&LOGS.length)pick(LOGS[0].path)}catch(e){}}
function pick(p){LOGP=p;LOGPAGE=0;LOGBUF=[];LOGSIG='';document.getElementById('logname').textContent=p;
document.querySelectorAll('.lf').forEach(x=>x.classList.toggle('act',x.getAttribute('onclick').includes("'"+p+"'")));showLog(true)}
async function showLog(force){if(!LOGP||LOGBUSY)return;const meta=LOGS.find(l=>l.path===LOGP);const sig=meta?meta.size+':'+meta.mtime:'';
if(!force&&sig&&sig===LOGSIG)return;LOGBUSY=true;
try{const r=await fetch('/logpage?page=0&size=500&path='+encodeURIComponent(LOGP)).then(r=>r.json());
LOGSIG=sig;if(LOGPAGE===0){LOGBUF=r.lines}else{LOGBUF=LOGBUF.concat([]);const tailNew=r.lines;LOGBUF=LOGBUF.slice(0,LOGBUF.length-500).concat(tailNew)}
if(LOGPAGE===0)LOGMORE=r.more;renderLog(true)}catch(e){}LOGBUSY=false}
async function olderLog(){if(!LOGP)return;LOGPAGE++;const el=document.getElementById('logtext'),h0=el.scrollHeight;
const r=await fetch('/logpage?page='+LOGPAGE+'&size=500&path='+encodeURIComponent(LOGP)).then(r=>r.json());
LOGBUF=r.lines.concat(LOGBUF);LOGMORE=r.more;renderLog(false);el.scrollTop=el.scrollHeight-h0}
const ERRJS=/(\berror\b|fail|errorcode=|exception|refused|timed? ?out|\b40[34]\b|cannot|no space|denied|corrupt|checksum mismatch|stalled|traceback)/i;
function renderLog(stick){const el=document.getElementById('logtext');const atBottom=el.scrollTop+el.clientHeight>=el.scrollHeight-30;
let lines=LOGBUF;if(document.getElementById('onlyerr').checked)lines=lines.filter(l=>ERRJS.test(l));
el.innerHTML=lines.map(l=>ERRJS.test(l)?`<span class=e>${esc(l)}</span>`:esc(l)).join('\n')||'(empty)';
document.getElementById('logmore').innerHTML=LOGMORE?`<button onclick="olderLog()">⬆ Load older (500 lines)</button> <span class=g>showing last ${LOGBUF.length.toLocaleString()} lines</span>`:`<span class=g>${LOGBUF.length.toLocaleString()} lines · start of file</span>`;
if(stick!==false&&(document.getElementById('follow').checked&&atBottom||el.dataset.first!==LOGP)){el.scrollTop=el.scrollHeight;el.dataset.first=LOGP}}
setInterval(async()=>{if(CUR==='logs'){await loadLogs();if(document.getElementById('follow').checked&&LOGPAGE===0)showLog(false)}},5000);
setInterval(()=>{if(CUR!=='logs')fetch('/logs').then(r=>r.json()).then(L=>{const ne=L.filter(l=>l.errors).length;document.getElementById('logbadge').textContent=ne?'('+ne+')':''}).catch(()=>{})},30000);
let T0=(location.hash||'').slice(1);try{T0=T0||localStorage.getItem('mono-tab')}catch(e){}T0=T0||'ai';


const DLC=['#58d6ff','#a371f7','#3fb950','#f0883e','#f778ba','#d29922','#79c0ff','#56d364'];
var DL=null;
function spark(c,vals,col){const dpr=window.devicePixelRatio||1,W=c.clientWidth,H=c.clientHeight;if(W<10)return;
c.width=W*dpr;c.height=H*dpr;const x=c.getContext('2d');x.setTransform(dpr,0,0,dpr,0,0);x.clearRect(0,0,W,H);
if(!vals||vals.length<2)return;vals=pad(vals,93);const mx=Math.max(1,...vals)*1.15,st=W/89;
const pts=vals.map((v,i)=>[W-(vals.length-1-i)*st,2+(H-4)*(1-v/mx)]);
x.lineJoin='round';x.lineCap='round';neonFill(x,pts,col,2,H-2);
neon(x,pts,col,2,2,H-2,{tip:true})}
function pmap(c,m,col){const dpr=window.devicePixelRatio||1,W=c.clientWidth,H=c.clientHeight;if(W<10)return;
c.width=W*dpr;c.height=H*dpr;const x=c.getContext('2d');x.setTransform(dpr,0,0,dpr,0,0);x.clearRect(0,0,W,H);
if(!m||!m.length){x.fillStyle='#21262d';x.fillRect(0,H/2-3,W,6);return}
const n=m.length,cols=Math.min(n,80),rows=Math.ceil(n/cols),gap=2,cw=(W-gap*(cols-1))/cols,ch=(H-gap*(rows-1))/rows;
m.forEach((v,i)=>{const cx=(i%cols)*(cw+gap),cy=Math.floor(i/cols)*(ch+gap);
x.fillStyle=v>=1?col:v>0?hexA(col,.25+.55*v):'#21262d';x.beginPath();x.roundRect?x.roundRect(cx,cy,cw,ch,2):x.rect(cx,cy,cw,ch);x.fill()})}
function ring(p,col,live){const r=50,c=2*Math.PI*r,o=c*(1-Math.max(0,Math.min(100,p))/100);
return `<svg width=120 height=120 viewBox="0 0 120 120"><circle cx=60 cy=60 r=${r} stroke="#21262d" stroke-width=11 fill=none></circle>
<circle cx=62 cy=63 r=${r} stroke="rgba(0,0,0,.6)" stroke-width=11 fill=none stroke-linecap=round stroke-dasharray="${c.toFixed(1)} ${c.toFixed(1)}" stroke-dashoffset="${o.toFixed(1)}" transform="rotate(-90 62 63)" style="filter:blur(2px)"></circle>
<circle cx=60 cy=60 r=${r} stroke="${col}" stroke-width=11 fill=none stroke-linecap=round stroke-dasharray="${c.toFixed(1)} ${c.toFixed(1)}" stroke-dashoffset="${o.toFixed(1)}" transform="rotate(-90 60 60)" style="filter:drop-shadow(0 0 ${live?9:4}px ${col}) drop-shadow(0 0 ${live?3:1}px ${col})"></circle>
<circle cx=60 cy=60 r=${r} stroke="rgba(255,255,255,.55)" stroke-width=3 fill=none stroke-linecap=round stroke-dasharray="${c.toFixed(1)} ${c.toFixed(1)}" stroke-dashoffset="${o.toFixed(1)}" transform="rotate(-90 60 60)"></circle></svg>`}
function stacked(c,items,total){const dpr=window.devicePixelRatio||1,W=c.clientWidth,H=c.clientHeight;if(W<10||H<10)return;
c.width=W*dpr;c.height=H*dpr;const x=c.getContext('2d');x.setTransform(dpr,0,0,dpr,0,0);x.clearRect(0,0,W,H);
const R=78,w=W-R,top=6,bot=H-4,st=w/89;const mx=Math.max(1024,...(total||[0]))*1.2;
neonBg(x,W,H,w,top,bot);x.fillStyle='#6e7681';x.font='10px ui-monospace,monospace';
for(let i=0;i<=4;i++){const y=top+(bot-top)*i/4;x.fillText(rate(mx*(1-i/4)),w+6,y+3)}
x.save();x.beginPath();x.rect(0,0,w,H);x.clip();x.lineJoin='round';
const n=93;let base=new Array(n).fill(0);
items.forEach((it,k)=>{let h=it.speed_hist||[];if(h.length<2)return;h=pad(h,93);const off=n-h.length;const col=DLC[k%DLC.length];
const topv=base.map((b,i)=>b+(i>=off?h[i-off]:0));
const P=topv.map((v,i)=>[w-(n-1-i)*st,top+(bot-top)*(1-v/mx)]),B=base.map((v,i)=>[w-(n-1-i)*st,top+(bot-top)*(1-v/mx)]).reverse();
x.beginPath();curve(x,P,top,bot);curve(x,B,top,bot,true);x.closePath();   // 1.3.0: one closed shape (a 2nd moveTo here drew the dark wedge)
const g=x.createLinearGradient(0,top,0,bot);g.addColorStop(0,hexA(col,.55));g.addColorStop(1,hexA(col,.08));x.fillStyle=g;x.fill();
neon(x,P,col,1.6,top,bot,{tip:true});base=topv});
if(total&&total.length>1){total=pad(total,93);const P=total.map((v,i)=>[w-(total.length-1-i)*st,top+(bot-top)*(1-v/mx)]);neon(x,P,'#e6f7ff',2.4,top,bot,{tip:true})}
x.restore()}
function renderDL(d){DL=d;const its=d.items.filter(i=>i.total||i.done||i.fail);
for(const e of (d.errors||[])){if(e.book&&(e.status==='failed'||e.status==='unfinished')&&!its.some(i=>i.name===e.book))
its.push({key:e.key||('library:'+e.book),kind:'library',group:'Library book',name:e.book,done:0,total:0,rate:0,active:false,fail:{msg:e.note||'failed',code:e.status,at:e.when,last:(e.lines||[]).slice(-1)[0]||''},folder_short:'~/monolith/kiwix/library',folder:''})}const act=its.filter(i=>i.active);
const sp=act.reduce((a,i)=>a+i.rate,0),left=its.reduce((a,i)=>a+Math.max(0,(i.total||0)-i.done),0);
document.getElementById('dlbadge').textContent=act.length?'('+act.length+')':'';
if(CUR!=='dl')return;
document.getElementById('dl-speed').textContent=rate(sp);
document.getElementById('dl-sub').innerHTML=`${act.length} active of ${its.length}<br>${gb(left)} left${sp>0?' · ~'+t(left/sp)+' total':''}<br>${its.reduce((a,i)=>a+(i.conns||0),0)} open connections`;
document.getElementById('dl-leg').innerHTML=its.map((it,k)=>`<span><i style="background:${DLC[k%DLC.length]}"></i>${esc(it.name.split('/').pop().slice(0,38))} ${rate(it.rate||0)}</span>`).join('')+'<span><i style="background:#fff"></i>total</span>';
const g=document.getElementById('dlgrid');
if(!its.length){g.innerHTML='<div class=none style="padding:2em">Nothing downloading right now. Use the Pull box on the Dashboard tab, or Resume a stopped download.</div>';return}
g.innerHTML=its.map((it,k)=>{const col=DLC[k%DLC.length],p=it.total?Math.min(100,it.done/it.total*100):0,kk=esc(it.key);
const st=it.kind==='music'&&it.music&&!it.active&&!it.fail?`<span class=${it.music.state==='disk'?'bad':it.music.on?'on':'off'}>${it.music.state==='disk'?'⚠':it.music.on?'●':'■'} ${esc(it.music.msg||it.music.state)}</span>`:it.active?`<span class=on>● downloading</span>`:it.fail?`<span class=bad>✖ FAIL — ${esc(it.fail.msg||'')}${it.fail.last?' · '+esc(it.fail.last.slice(0,140)):''}</span>`:it.job?`<span class=on>⏳ starting</span>`:`<span class=off>■ ${it.idle_s>120?'stalled '+t(it.idle_s):'paused'}</span>`;
const hosts=Object.entries(it.hosts||{}).map(([h,n])=>`<span class=hostchip>${esc(h)} ×${n}</span>`).join(' ');
const parts=it.parts?` · parts ${it.parts.active} active / ${it.parts.done} done / ${it.parts.total}`:it.pieces?` · ${it.pieces.toLocaleString()} pieces`:'';
const canResume=it.kind==='music'?!(it.music&&it.music.on):!it.active&&!it.job&&(it.kind!=='ollama'||it.model);
if(it.fail&&!it.total)return `<div class="dlc bad"><div class=ring>${ring(0,'#f85149',false)}<div class=pct>FAIL<small>✖</small></div></div><div style="min-width:0"><h4>${esc(it.name)}</h4><span class="badge ${it.kind}">${esc(it.group)}</span>${st}
<div class=threads style="margin-top:.8em"><span style="margin-left:auto"><button class=go onclick="resume('${jq(it.key)}')">↻ Retry</button><button onclick="tab('logs')">Logs</button></span></div></div></div>`;
return `<div class="dlc ${it.active?'live':''} ${it.fail?'bad':''}"><div class=ring>${ring(p,col,it.active)}<div class=pct>${p.toFixed(1)}%<small>${gb(it.done)}</small></div></div>
<div style="min-width:0"><h4>${esc(it.name)}</h4><span class="badge ${it.kind}">${esc(it.group)}</span>${st}
<div class=stats><div class=g>now<b>${rate(it.rate||0)}</b></div><div class=g>average<b>${rate(it.avg||0)}</b></div><div class=g>peak<b>${rate(it.peak||0)}</b></div><div class=g>time left<b>${t(it.eta)}</b></div></div>
<canvas class=spark data-k="${kk}" data-c="${col}"></canvas>
<div class=g>piece map${parts} · size ${it.total?gb(it.total):'?'}</div><canvas class=pmap data-k="${kk}" data-c="${col}"></canvas>
<div class=folder><button class=fbtn title="open this folder" onclick="openF('${jq(it.folder||'')}')">📁</button><span title="${esc(it.folder||'')}">${esc(it.folder_short||it.folder||'?')}/${esc(it.kind==='ollama'?'':it.name)}</span></div>
<div class=threads>${it.conns?`<span><span class=dot></span>${it.conns} connection${it.conns>1?'s':''}${it.shared?' (shared Ollama pool)':''}</span>`:'<span>0 connections</span>'}${it.pids&&it.pids.length?`<span>pid ${it.pids.join(', ')}</span>`:''}${hosts}
<span style="margin-left:auto">${it.kind==='music'&&it.music&&it.music.on?`<button onclick="resume('music:pause')">⏸ Pause</button>`:''}${canResume?`<button class=go onclick="resume('${jq(it.key)}')">▶ Resume</button>`:''}${it.has_log||it.fail?`<button onclick="tab('logs')">Logs</button>`:''}</span></div></div></div>`}).join('');
document.querySelectorAll('.spark').forEach(c=>{const it=its.find(i=>i.key===c.dataset.k);spark(c,it&&it.speed_hist,c.dataset.c)});
document.querySelectorAll('.pmap').forEach(c=>{const it=its.find(i=>i.key===c.dataset.k);pmap(c,it&&it.map,c.dataset.c)});
stacked(document.getElementById('c-total'),its,d.total_hist)}

try{tab(['ai','harness','lib','eng','art','music','neural','dash','sys','bk','dl','add','logs','models','term','studio','command'].includes(T0)?T0:'ai');}catch(e){console.error(e)}

var ADD=null,OPENSET={},ARM={};
async function loadAdd(){try{ADD=await fetch('/addons').then(r=>r.json());renderAdd()}catch(e){}}
function sw(on,id){if(on===null||on===undefined)return '<span class="sw na" title="no background service"></span>';
return `<span class="sw ${on?'on':''}" title="start automatically at boot" onclick="act('${id}','${on?'autostart-off':'autostart-on'}')"></span>`}
async function act(id,a,v){const key=id+'|'+a;if((a==='stop'||a==='autostart-off')&&!ARM[key]){ARM[key]=1;renderAdd();setTimeout(()=>{delete ARM[key];renderAdd()},3500);return}
delete ARM[key];toast('⏳ '+a+' '+id.split(':').pop());const m=await post('/addon',{id:id,action:a,value:v});toast(m);loadAdd()}
function setv(id,k){const el=document.getElementById('ed-'+btoa(id+k).replace(/=/g,''));act(id,'set',{key:k,value:el.value})}
function val(v){if(Array.isArray(v))return v.length?v.map(esc).join('\n'):'—';if(v&&typeof v==='object'){const e=Object.entries(v);return e.length?e.map(([a,b])=>esc(a)+' = '+esc(b)).join('\n'):'—'}return esc(v===''||v==null?'—':v)}
function renderAdd(){if(!ADD||CUR!=='add')return;const q=(document.getElementById('add-q').value||'').toLowerCase();
const its=ADD.items.filter(i=>!q||(i.name+' '+i.version+' '+i.section+' '+i.group).toLowerCase().includes(q));
const run=ADD.items.filter(i=>i.running).length;
document.getElementById('add-sub').textContent=`${ADD.items.length} items · ${run} running · scanned ${ADD.at||'…'} · rescans every 15s · secrets are masked`;
let h='',sec='',grp=null;
for(const it of its){if(it.section!==sec){sec=it.section;grp=null;const n=its.filter(x=>x.section===sec).length;h+=`<div class=asec>${esc(sec)} <span class=g>${n}</span></div>`}
if(it.group&&it.group!==grp){grp=it.group;h+=`<div class=agrp>▸ ${esc(grp)} (compose stack)</div>`}
const id=esc(it.id),open=OPENSET[it.id];
const led=it.running===true?'on':it.running===false?'off':'';
const ports=(it.ports||[]).map(p=>`<a href="http://localhost:${p}" target=_blank>:${p}</a>`).join('')||(it.link?`<a href="${esc(it.link)}" target=_blank>manage ↗</a>`:'<span class=g>—</span>');
const ctl=it.kind==='owui'?`<a class=g href="${esc(it.link)}" target=_blank>open in Open WebUI ↗</a>`:
`${it.running?`<button class="${ARM[it.id+'|stop']?'warn':''}" onclick="act('${id}','stop')" ${it.self?'disabled title="cannot stop the dashboard from itself"':''}>${ARM[it.id+'|stop']?'sure? click':'■ Stop'}</button>`:`<button class=go onclick="act('${id}','start')">▶ Start</button>`}<button onclick="act('${id}','restart')">↻ Restart</button>`;
h+=`<div class=arow><span class="led ${led}"></span><div style="min-width:0"><div class=nm title="${esc(it.name)}">${esc(it.name)}</div><div class=ver title="${esc(it.version)}">${esc(it.version)}</div></div>
<div class=ver title="${esc(it.status)}">${esc(it.status)}</div><div class=ports>${ports}</div>
<div class=g>${it.cpu?'CPU '+esc(it.cpu):''}${it.mem?'<br>RAM '+esc(it.mem):''}</div>
<div class=g>${sw(it.autostart,id)} ${it.autostart==null?'':ARM[it.id+'|autostart-off']?'<span class=bad>sure?</span>':'boot'}</div>
<div class=btns>${ctl}</div><button onclick="OPENSET['${id}']=!OPENSET['${id}'];renderAdd()">⚙ ${open?'▴':'▾'}</button>
${open?`<div class=aset>${Object.entries(it.settings||{}).map(([k,v])=>`<div class=k>${esc(k)}</div><div class=v>${val(v)}</div>`).join('')}
${Object.keys(it.editable||{}).length?`<div class=k style="color:#58d6ff;margin-top:.6em">Edit settings</div><div></div>`+Object.entries(it.editable).map(([k,v])=>{const eid='ed-'+btoa(it.id+k).replace(/=/g,'');return `<div class=k>${esc(k)}</div><div style="display:flex;gap:6px"><input id="${eid}" value="${esc(v)}"><button class=go onclick="setv('${id}','${jq(k)}')">Save</button></div>`}).join(''):''}</div>`:''}</div>`}
const ae=document.activeElement;if(ae&&ae.closest&&ae.closest('.aset'))return; // don't wipe a field being edited
document.getElementById('addlist').innerHTML=h||'<div class=none>nothing found</div>'}
setInterval(()=>{if(CUR==='add')loadAdd()},5000);

async function openF(p){if(!p)return;toast(await post('/open',{path:p}))}

var CLRARM=0;async function clearLogs(){const b=document.getElementById('clrbtn');if(!CLRARM){CLRARM=1;b.textContent='sure? click again';b.classList.add('warn');setTimeout(()=>{CLRARM=0;b.textContent='🧹 Clear logs';b.classList.remove('warn')},4000);return}
CLRARM=0;b.textContent='🧹 Clear logs';b.classList.remove('warn');toast(await post('/clearlogs',{}));LOGBUF=[];LOGSIG='';await loadLogs();showLog(true);go()}

async function retryAll(){toast(await post('/retryall',{}));go()}

var NERDD=null;
function tcol(c,crit){const hi=crit||95;const f=Math.max(0,Math.min(1,(c-30)/(hi-30)));const h=200-200*f;return `hsl(${h},90%,${55-10*f}%)`}
function fcol(mhz,mx){const f=Math.max(0,Math.min(1,mhz/mx));return `hsl(${220-220*f},85%,${22+30*f}%)`}
function ago(ts){if(!ts)return '—';const h=(Date.now()/1000-ts)/3600;return h<1?Math.round(h*60)+' min ago':h<48?h.toFixed(1)+' h ago':(h/24).toFixed(1)+' days ago'}
function mini(id,vals,col,max){const c=document.getElementById(id);if(!c)return;const dpr=window.devicePixelRatio||1,W=c.clientWidth,H=c.clientHeight;if(W<10)return;
c.width=W*dpr;c.height=H*dpr;const x=c.getContext('2d');x.setTransform(dpr,0,0,dpr,0,0);x.clearRect(0,0,W,H);neonBg(x,W,H,W,4,H-4);
const v=vals.filter(z=>z!=null);if(v.length<2)return;const mx=max||Math.max(...v)*1.25,mn=Math.min(...v)*.8;const st=W/(vals.length-1);
const pts=vals.map((z,i)=>[i*st,4+(H-8)*(1-((z??v[0])-mn)/((mx-mn)||1))]);neonFill(x,pts,col,4,H-4);neon(x,pts,col,2,4,H-4,{tip:true})}
async function nerd(){if(CUR!=='sys')return;try{const d=NERDD=await fetch('/nerd').then(r=>r.json());
const mx=Math.max(1,...d.procs.map(p=>p.mem));
document.getElementById('s-procs').innerHTML=d.procs.map(p=>`<div class=pbar><div class=nm title="${esc(p.name)}">${esc(p.name)} <small>×${p.n}</small></div><div class=track><i style="width:${(100*p.mem/mx).toFixed(1)}%"></i></div><b>${gb(p.mem)}</b><span class=g>${p.cpu.toFixed(1)}%</span></div>`).join('')||'<div class=none>reading…</div>';
mini('s-temph',d.temph,'#f0883e');
const T=d.temps.filter(t=>!/^temp\d+$/.test(t.label)||t.chip!=='coretemp');
const pkg=T.filter(t=>/package|tctl|composite|gpu|cpu/i.test(t.label));const cores=T.filter(t=>/^core/i.test(t.label));const other=T.filter(t=>!pkg.includes(t)&&!cores.includes(t));
const row=t=>`<div class=tbar><span class=g>${esc(t.chip)} · ${esc(t.label)}</span><div class=track><i style="width:${Math.min(100,t.c/(t.crit||100)*100)}%;background:${tcol(t.c,t.crit)};box-shadow:0 0 10px ${tcol(t.c,t.crit)}"></i></div><b style="color:${tcol(t.c,t.crit)}">${t.c.toFixed(0)}°C</b></div>`;
const cmax=cores.length?Math.max(...cores.map(c=>c.c)):null;
document.getElementById('s-temps').innerHTML=pkg.map(row).join('')+(cores.length?`<div class=tbar><span class=g>${cores.length} cores (hottest)</span><div class=track><i style="width:${cmax}%;background:${tcol(cmax)}"></i></div><b style="color:${tcol(cmax)}">${cmax.toFixed(0)}°C</b></div>`:'')+other.map(row).join('')||'<div class=none>no sensors found (install lm-sensors)</div>';
const b=d.backup||{};document.getElementById('s-backup').innerHTML=!b.ok?`<div class=warnc>⚠ ${esc(b.msg||'unknown')}</div>`:`<div class=kv>
<span>BACKUP drive</span><b class=${b.drive_mounted?'ok':'bad'}>${b.drive_mounted?'● '+esc((b.drive||{}).device||'found'):'✖ not found by Timeshift'}</b>
${b.drive?`<span>space</span><b>${b.drive.free_gb} GB free${b.drive.total_gb?' / '+b.drive.total_gb+' GB':''}</b>`:''}<span>Timeshift status</span><b class=${b.ts_status&&/ok/i.test(b.ts_status)?'ok':'warnc'}>${esc(b.ts_status||'?')} · ${esc(b.mode||'')}</b>
<span>newest snapshot</span><b class=${b.newest_snap&&(Date.now()/1000-b.newest_snap)<36*3600?'ok':'warnc'}>${ago(b.newest_snap)}</b>
<span>snapshots kept</span><b>${b.snap_count}</b>
<span>last brain dump</span><b class=${b.newest_dump&&(Date.now()/1000-b.newest_dump)<36*3600?'ok':'warnc'}>${ago(b.newest_dump)}</b>
<span>Timeshift running now</span><b>${b.timeshift_running?'yes':'no'}</b>
<span>schedule</span><b>${esc(typeof b.schedule==='object'?Object.entries(b.schedule||{}).filter(([k,v])=>v).map(([k,v])=>k+(v===true?'':' '+v)).join(', '):(b.schedule||'—'))}</b>
<span>status checked</span><b class=${b.generated_at&&(Date.now()/1000-b.generated_at)<3600?'ok':'warnc'}>${ago(b.generated_at)} · ${esc(b.source||'')}</b></div>`;
const fm=Math.max(5800,...d.freq);document.getElementById('s-freqsub').textContent=d.freq.length?`avg ${(d.freq.reduce((a,b)=>a+b,0)/d.freq.length/1000).toFixed(2)} GHz · max ${(Math.max(...d.freq)/1000).toFixed(2)} GHz`:'';
document.getElementById('s-freq').innerHTML=d.freq.map((f,i)=>`<div style="background:${fcol(f,fm)};box-shadow:0 0 ${f>4000?10:0}px ${fcol(f,fm)}" title="CPU${i+1}">${(f/1000).toFixed(1)}</div>`).join('');
document.getElementById('s-disk').innerHTML=Object.entries(d.disk||{}).map(([k,v])=>`<div class=tbar><span class=g>${k} ↓${rate(v.read)} ↑${rate(v.write)}</span><div class=track><i style="width:${v.busy}%;background:${v.busy>70?'#f85149':'#3fb950'}"></i></div><b>${v.busy.toFixed(0)}%</b></div>`).join('')||'<div class=none>…</div>';
document.getElementById('s-smart').innerHTML=Object.entries(d.smart||{}).map(([k,v])=>v.note?`<div class=g style="margin-top:.5em">${esc(v.note)}</div>`:`<div class=kv style="margin-top:.6em"><span>${esc(k)} ${esc(v.model||'')}</span><b class=${v.ok===false||v.errors?'bad':'ok'}>${v.ok===false?'✖ FAILING':'● healthy'}</b>
<span>wear used</span><b>${v.wear??'?'}%</b><span>written / read</span><b>${v.written_tb} / ${v.read_tb} TB</b><span>power-on</span><b>${v.hours??'?'} h (${((v.hours||0)/24).toFixed(0)} days)</b>
<span>spare · unsafe shutdowns · media errors</span><b>${v.spare??'?'}% · ${v.unsafe??'?'} · ${v.errors??'?'}</b><span>drive temp</span><b>${v.temp??'?'}°C</b></div>`).join('');
const L=d.lat||[];mini('s-lat',L.map(z=>z.cf),'#a371f7');const lv=L[L.length-1]||{};
const f2=v=>v==null?'<span class=bad>timeout</span>':v+' ms';document.getElementById('s-latv').innerHTML=`<div class=kv><span>Cloudflare 1.1.1.1</span><b>${f2(lv.cf)}</b><span>Google DNS 8.8.8.8</span><b>${f2(lv.g)}</b><span>download.kiwix.org</span><b>${f2(lv.kx)}</b></div>`;
const g=d.gpu||{};document.getElementById('s-gpu').innerHTML=g.total?`<div class=kv><span>load</span><b>${g.util}%</b><span>core clock</span><b>${g.clk} / ${g.maxclk} MHz</b><span>memory clock</span><b>${g.memclk} MHz</b>
<span>VRAM</span><b>${gb(g.used*1048576)} / ${gb(g.total*1048576)}</b><span>power</span><b>${(g.power||0).toFixed(1)} / ${g.plimit} W</b><span>fan</span><b>${g.fan}%</b><span>temp</span><b style="color:${tcol(g.temp,93)}">${g.temp}°C</b><span>power state</span><b>${esc(g.pstate||'')}</b></div>`:'<div class=none>no NVIDIA card detected</div>';
const s2=d.sys||{},up=s2.uptime||0;document.getElementById('s-sys').innerHTML=`<div class=kv><span>load (1 / 5 / 15 min)</span><b>${(s2.load||[]).join(' / ')}</b><span>processes · threads</span><b>${s2.procs??'?'} · ${s2.threads??'?'}</b>
<span>running · waiting on disk</span><b>${s2.running??'?'} · ${s2.blocked??'?'}</b><span>context switches / s</span><b>${(s2.ctxt_s||0).toLocaleString()}</b><span>interrupts / s</span><b>${(s2.intr_s||0).toLocaleString()}</b>
<span>new processes / s</span><b>${s2.forks_s??'?'}</b><span>TCP connections · listening</span><b>${s2.tcp_est??'?'} · ${s2.tcp_listen??'?'}</b><span>open files</span><b>${(s2.fds||0).toLocaleString()}</b>
<span>uptime</span><b>${Math.floor(up/86400)}d ${Math.floor(up%86400/3600)}h ${Math.floor(up%3600/60)}m</b></div>`+(()=>{const sp=d.spawn||{};
return `<div style="margin-top:.7em;color:#58d6ff;font-weight:bold;font-size:.85em">🧬 PROCESS SPAWNS <span class=g style="font-weight:normal">${esc(sp.method||'')}</span></div>
<div class=kv><span>new programs / s</span><b>${sp.exec_s??'?'}</b><span>forks / s</span><b>${sp.fork_s??'?'}</b><span>started by this dashboard / s</span><b>${sp.self_s??'?'}</b></div>
<div style="margin-top:.3em;font-size:.82em">${(sp.top||[]).map(x=>`<div style="display:flex;gap:.5em"><b style="color:#e6edf3;min-width:7ch;text-align:right">${x.per_min}/min</b><span>${esc(x.comm)}</span><span class=g>← ${esc(x.parent)}</span></div>`).join('')||'<span class=g>watching…</span>'}</div>`})();
}catch(e){console.error(e)}}
setInterval(nerd,1000);

var PIE={parts:null},PIEC=['#a371f7','#58d6ff','#2c3e5c','#f0883e','#ff5c8a','#3fb950'],PIEROT=0,PIEANIM=0;   // 1.1.2: Free green, Your files dark grey
function drawPie(){const c=document.getElementById('pie3d');if(!c||!PIE.parts)return;const dpr=window.devicePixelRatio||1,W=c.clientWidth,H=c.clientHeight;if(W<20||H<20)return;
if(c.width!==Math.round(W*dpr))c.width=Math.round(W*dpr);if(c.height!==Math.round(H*dpr))c.height=Math.round(H*dpr);
const x=c.getContext('2d');x.setTransform(dpr,0,0,dpr,0,0);x.clearRect(0,0,W,H);
const tilt=.82,cx=W/2,R=Math.min(W*.40,H*.40),cy=H*.47,depth=Math.max(8,R*.14),ri=R*.58;   // 1.1.2: stood up taller (was a flat .55 tilt)
PIEROT+=0.0016;PIEANIM=Math.min(1,PIEANIM+0.02);const ease=1-Math.pow(1-PIEANIM,3);
const P=PIE.parts,T=P.reduce((a,v)=>a+v[1],0)||1;let segs=[],acc=PIEROT;
P.forEach((p,i)=>{const sw=p[1]/T*Math.PI*2*ease;segs.push({a0:acc+0.012,a1:acc+sw-0.012,col:PIEC[i],i});acc+=sw});
const ell=(a,r,dy)=>[cx+Math.cos(a)*r,cy+Math.sin(a)*r*tilt+(dy||0)];
function ring(s,dy,fill){x.beginPath();let st=Math.max(12,Math.ceil((s.a1-s.a0)*40));
for(let k=0;k<=st;k++){const a=s.a0+(s.a1-s.a0)*k/st,[px,py]=ell(a,R,dy);k?x.lineTo(px,py):x.moveTo(px,py)}
for(let k=st;k>=0;k--){const a=s.a0+(s.a1-s.a0)*k/st,[px,py]=ell(a,ri,dy);x.lineTo(px,py)}x.closePath();x.fillStyle=fill;x.fill()}
// floor glow
const fg=x.createRadialGradient(cx,cy+depth+R*tilt*.4,R*.1,cx,cy+depth+R*tilt*.4,R*1.3);fg.addColorStop(0,'rgba(88,214,255,.18)');fg.addColorStop(1,'rgba(88,214,255,0)');
x.fillStyle=fg;x.beginPath();x.ellipse(cx,cy+depth+4,R*1.25,R*tilt*1.1,0,0,7);x.fill();
// extruded sides (outer wall), back to front
const order=[...segs].sort((a,b)=>Math.sin((a.a0+a.a1)/2)-Math.sin((b.a0+b.a1)/2));
for(const s of order){for(let d=depth;d>0;d-=2){ring(s,d,hexA(s.col,.10+.18*(1-d/depth)))}}
// tops with gradient + glow
for(const s of order){const mid=(s.a0+s.a1)/2,[gx,gy]=ell(mid,R);const g=x.createLinearGradient(cx,cy-R*tilt,gx,gy);
g.addColorStop(0,hexA(s.col,.55));g.addColorStop(1,hexA(s.col,.95));x.save();x.shadowColor=s.col;x.shadowBlur=s.i===2?0:18;ring(s,0,g);x.restore();
// bright outer rim
x.save();x.globalCompositeOperation='lighter';x.strokeStyle=hexA(s.col,s.i===2?.25:.9);x.lineWidth=1.6;x.shadowColor=s.col;x.shadowBlur=10;x.beginPath();
const st=Math.max(12,Math.ceil((s.a1-s.a0)*40));for(let k=0;k<=st;k++){const a=s.a0+(s.a1-s.a0)*k/st,[px,py]=ell(a,R);k?x.lineTo(px,py):x.moveTo(px,py)}x.stroke();x.restore()}
// holo rings + scan
x.save();x.globalCompositeOperation='lighter';x.strokeStyle='rgba(88,214,255,.35)';x.lineWidth=1;x.setLineDash([3,6]);x.beginPath();x.ellipse(cx,cy,R*1.12,R*tilt*1.12,0,0,7);x.stroke();
x.setLineDash([]);x.strokeStyle='rgba(88,214,255,.18)';x.beginPath();x.ellipse(cx,cy,ri*.86,ri*tilt*.86,0,0,7);x.stroke();
const sa=PIEROT*6;const [sx,sy]=ell(sa,R*1.12);x.fillStyle='#bff4ff';x.shadowColor='#58d6ff';x.shadowBlur=12;x.beginPath();x.arc(sx,sy,2.2,0,7);x.fill();x.restore();
// center readout
x.save();x.textAlign='center';x.textBaseline='middle';x.fillStyle='#fff';x.shadowColor='#58d6ff';x.shadowBlur=12;
x.font=`bold ${Math.max(12,R*.20)}px ui-monospace,monospace`;x.fillText(gb(PIE.free||0),cx,cy-R*.02);
x.shadowBlur=0;x.fillStyle='#8b949e';x.font=`${Math.max(9,R*.10)}px ui-monospace,monospace`;x.fillText('FREE of '+gb(PIE.total||0),cx,cy+R*.17);x.restore()}
(function pieLoop(){requestAnimationFrame(pieLoop);if(CUR==='dash'&&ecoTick('pie'))drawPie()})();

var CATV=null,CATID=null;
async function openCat(id){CATID=id;document.getElementById('modal').classList.add('open');document.getElementById('m-q').value='';await loadCat()}
function closeCat(){CATID=null;document.getElementById('modal').classList.remove('open')}
async function loadCat(){if(!CATID)return;try{const v=await fetch('/cat?id='+CATID).then(r=>r.json());if(DRAG)return;CATV=v;
PENDING=PENDING.filter(p=>Date.now()-p.t<15000&&!v.downloading.some(d=>d.file===p.file)&&!v.have.some(h=>h.file===p.file));renderCat()}catch(e){}}
var DRAG=false,PENDING=[];
setInterval(()=>{if(CATID&&!DRAG)loadCat()},2000);
document.addEventListener('dragstart',e=>{const c=e.target.closest&&e.target.closest('.mcard');if(c){DRAG=true;c.classList.add('dragging');e.dataTransfer.effectAllowed='copy'}});
document.addEventListener('dragend',e=>{DRAG=false;document.querySelectorAll('.mcard.dragging').forEach(x=>x.classList.remove('dragging'));document.getElementById('c-dl').classList.remove('hot')});
function dragIn(e){e.preventDefault();e.dataTransfer.dropEffect='copy';document.getElementById('c-dl').classList.add('hot')}
function dragOut(e){if(!e.currentTarget.contains(e.relatedTarget))e.currentTarget.classList.remove('hot')}
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeCat()});
function renderCat(){const v=CATV;if(!v)return;document.getElementById('m-title').textContent=v.icon+' '+v.name;
const q=(document.getElementById('m-q').value||'').toLowerCase();
document.getElementById('n-have').textContent='('+v.have.length+')';document.getElementById('n-dl').textContent='('+v.downloading.length+')';
document.getElementById('l-have').innerHTML=v.have.map(h=>`<div class=mcard><div class=t>${esc(h.file)}</div><div class=s>${gb(h.size)} · ${esc(h.date)}</div></div>`).join('')||'<div class=none>nothing yet</div>';
const FD=v.downloading.filter(d=>d.failed);v.downloading=v.downloading.filter(d=>!d.failed);
document.getElementById('l-dl').innerHTML=FD.map(d=>`<div class="mcard failc"><div class=t>✖ FAILED · ${esc(d.file)}</div><div class=s>${esc(d.why||'')}</div><div class=row2>${d.key?`<button class=go onclick="resume('${jq(d.key)}');loadCat()">↻ Retry</button>`:''}<button onclick="tab('logs');closeCat()">log</button></div></div>`).join('')+PENDING.map(p=>`<div class="mcard pending"><div class=t>${esc(p.file)}</div><div class=s>⏳ starting… checking the link</div></div>`).join('')+v.downloading.map(d=>{const p=d.total?Math.min(100,d.done/d.total*100):0;return `<div class=mcard><div class=t>${esc(d.file)}</div><div class=s>${d.queued?'⏳ queued — waits its turn':d.upload?'⬆ copying in…':(d.active?'● '+rate(d.rate||0):'■ paused')} ${d.total?'· '+gb(d.done)+' / '+gb(d.total):''}</div>${d.total?`<div class=mbar><i style="width:${p}%"></i></div>`:''}</div>`}).join('')||(PENDING.length?'':'<div class=none>nothing downloading — drag something here</div>');

if(v.apt){const av=v.available.filter(e=>!PENDING.some(p=>p.file===e.file)&&(!q||(e.title+' '+e.gid+' '+e.genre+' '+e.summary).toLowerCase().includes(q)));
document.getElementById('n-av').textContent='('+av.length+' of '+v.catalog_n+')';
document.getElementById('l-have').innerHTML=v.have.map(h=>`<div class=mcard><div class=t>🎮 ${esc(h.title)} <span class=g>${esc(h.genre)}</span></div><div class=s>▶ run: <b style="color:#7ee787;user-select:all">${esc(h.run)}</b> · ${gb(h.size)}</div></div>`).join('')||'<div class=none>nothing installed yet — drag a game to INSTALLING</div>';
document.getElementById('l-dl').innerHTML=FD.map(d=>`<div class="mcard failc"><div class=t>✖ FAILED · ${esc(d.title)}</div><div class=s>${esc(d.why||'')}</div><div class=row2><button class=go onclick="getGame('${d.gid}')">↻ Retry</button><button onclick="tab('logs');closeCat()">log</button></div></div>`).join('')+PENDING.map(p=>`<div class="mcard pending"><div class=t>${esc(p.file)}</div><div class=s>⏳ starting…</div></div>`).join('')+v.downloading.map(d=>`<div class=mcard><div class=t>🎮 ${esc(d.title)}</div><div class=s>${d.queued?'⏳ queued — one install at a time':'● '+esc(d.msg||'installing…')}</div>${d.active?`<div class=mbar><i style="width:${d.pct||3}%"></i></div>`:''}</div>`).join('')||(PENDING.length?'':'<div class=none>drag a game here to install it</div>');
const LIM=q?400:250;
const PK=v.pack||{};const packCard=`<div class=mcard style="border-color:#ffd33d;box-shadow:0 0 14px #ffd33d44"><div class=t>🏆 TOP PACK <span class=g>my 50 best picks, then the next-best, then the most-installed — until 25 GB</span></div>
<div class=s>${esc(PK.msg||'not planned yet — press Plan to measure it with real dependency sizes')}${PK.tiers&&PK.games?` · ⭐ ${PK.tiers.top} top · ➕ ${PK.tiers.next} next-best · 🔥 ${PK.tiers.popular} popular`:''}${PK.queue?` · <b class=ok>${PK.queue} left to install</b>`:''}</div>
<div class=row2>${PK.state==='planning'?'<span class=g>📏 planning…</span>':`<button onclick="packAct('plan')">📏 ${PK.state==='idle'||!PK.state?'Plan':'Re-plan'}</button>`}${PK.state==='ready'?`<button class=go style="margin-left:auto" onclick="packAct('go')">⬇ Install the pack (${PK.games} games, ${gb(PK.bytes)})</button>`:''}${PK.queue?`<button style="margin-left:auto" onclick="packAct('stop')">■ stop</button>`:''}</div></div>`;
document.getElementById('l-av').innerHTML=packCard+`<div class=g style="margin:.2em 0 .5em">Every game in Ubuntu's repo — free to download, installed &amp; verified by apt · ⭐ = hand-picked classics · type in search to find any of all ${v.catalog_n}</div>`+av.slice(0,LIM).map((e,i)=>`${i&&av[i-1].featured&&!e.featured?'<div class=g style="margin:.6em 0 .3em;border-top:1px solid #30363d;padding-top:.4em">ALL OTHER GAMES (A–Z)</div>':''}<div class=mcard draggable=true ondragstart="event.dataTransfer.setData('text/plain','G|${e.gid}')">
<div class=t>${e.featured?'⭐':'🎮'} ${esc(e.title)} <span class=g>${esc(e.genre)}</span>${e.needs_data?' <span class=warnc title="the package installs the engine; the game data must come from a copy you own">needs your data</span>':''}${e.multiverse?' <span class=g title="non-free license, still free to download">·nonfree-lic</span>':''}</div><div class=s>${esc(e.summary)}</div>
<div class=row2><span class=g>${gb(e.size)}${e.run?' · run: '+esc(e.run):''}</span><button class=go style="margin-left:auto" onclick="getGame('${e.gid}')">⬇ Install</button></div></div>`).join('')+(av.length>LIM?`<div class=none>…${av.length-LIM} more — type in search to find them</div>`:'')||(v.catalog_err?'<div class=none>reading the game list from apt…</div>':'<div class=none>you have every game ✓</div>');return}
if(v.media){document.getElementById('n-av').textContent='';
document.getElementById('l-av').innerHTML=`<div class=bigdrop id=bigdrop ondragover="event.preventDefault();this.classList.add('hot')" ondragleave="this.classList.remove('hot')" ondrop="dropFiles(event)">
<div style="font-size:2em">⤓</div><b>Drop ${v.id==='maps'?'map':v.id==='audio'?'audio':'video'} files here</b><div class=g>they're copied into ${esc(v.folder)}</div>
<div style="margin-top:.6em"><button onclick="document.getElementById('fpick').click()">or choose files…</button><input type=file id=fpick multiple style="display:none" onchange="sendFiles(this.files)"></div></div>
`+((v.available||[]).length?`<div class=g style="margin:.3em 0 .5em">✓ ${v.available.length} free items — every link tested working · drag into DOWNLOADING or press Get</div>`+v.available.filter(m=>!PENDING.some(p=>p.file===m.file)&&(!q||(m.title+' '+m.collection).toLowerCase().includes(q))).map(m=>`<div class=mcard draggable=true ondragstart="event.dataTransfer.setData('text/plain','M|'+'${esc(m.url)}')">
<div class=t>${esc(m.title)} <span class=g>${esc(String(m.year||''))}</span> <span class=ok title="link tested">✓</span></div><div class=s>${esc(m.collection)} · ${(m.downloads||0).toLocaleString()} downloads · <a href="${esc(m.page)}" target=_blank style="color:#58d6ff">page ↗</a></div>
<div class=row2><span class=g>${gb(m.size||0)}</span><button class=go style="margin-left:auto" onclick="getMedia('${jq(m.url)}')">⬇ Get</button></div></div>`).join(''):`<div class=none>${v.catalog_err?'⚠ '+esc(v.catalog_err):'checking free sources and testing every link… (first time takes a few minutes)'}</div>`)+
`<div class=g style="margin:.8em 0 .4em">More free sources:</div>`+(v.sources||[]).map(s=>`<div class=mcard><a href="${esc(s[1])}" target=_blank style="color:#58d6ff;text-decoration:none">${esc(s[0])} ↗</a></div>`).join('');return}
const av=v.available.filter(e=>!PENDING.some(p=>p.file===e.file)&&(!q||(e.title+' '+e.file+' '+e.summary).toLowerCase().includes(q)));
document.getElementById('n-av').textContent='('+av.length+(v.catalog_n?' of catalog '+v.catalog_n:'')+')';
document.getElementById('l-av').innerHTML=(v.catalog_err&&!v.catalog_n?`<div class=warnc>catalog not reachable yet: ${esc(v.catalog_err)}</div>`:'')+(av.slice(0,300).map(e=>`<div class=mcard draggable=true ondragstart="event.dataTransfer.setData('text/plain','${esc(e.path)}')">
<div class=t>${esc(e.title)} <span class=g>${esc(e.flavour||'')}</span></div><div class=s>${esc(e.summary)}</div>
<div class=row2><span class=g>${gb(e.size)} · ${esc(e.updated)}</span><button class=go style="margin-left:auto" onclick="getBook('${jq(e.path)}')">⬇ Get</button></div></div>`).join('')||(v.catalog_n?'<div class=none>you have everything in this category ✓</div>':'<div class=none>loading Kiwix catalog…</div>'))}
async function getBook(path){const f=path.split('/').pop();if(!PENDING.some(p=>p.file===f)){PENDING.push({file:f,t:Date.now()});renderCat()}toast(await post('/get',{path:path}));loadCat()}

// ===================== 🎵 MUSIC — live synth engine + free-music player, EQ, visualizers
class GenSynth{
constructor(ctx,out){this.ctx=ctx;this.on=false;this.hist=[];this.timer=null;
this.bus=ctx.createGain();this.bus.gain.value=.8;this.bus.connect(out);
this.duck=ctx.createGain();this.duck.connect(this.bus);
this.rev=ctx.createConvolver();this.rev.buffer=this.impulse(2.8);const rg=ctx.createGain();rg.gain.value=.32;this.rev.connect(rg);rg.connect(this.bus);
this.dly=ctx.createDelay(2);const fb=ctx.createGain();fb.gain.value=.36;const dl=ctx.createBiquadFilter();dl.type='lowpass';dl.frequency.value=2600;
this.dly.connect(dl);dl.connect(fb);fb.connect(this.dly);const dg=ctx.createGain();dg.gain.value=.26;dl.connect(dg);dg.connect(this.bus);
this.noise=this.noiseBuf()}
impulse(sec){const c=this.ctx,n=Math.floor(c.sampleRate*sec),b=c.createBuffer(2,n,c.sampleRate);for(let ch=0;ch<2;ch++){const d=b.getChannelData(ch);for(let i=0;i<n;i++)d[i]=(Math.random()*2-1)*Math.pow(1-i/n,2.6)}return b}
noiseBuf(){const c=this.ctx,b=c.createBuffer(1,c.sampleRate,c.sampleRate),d=b.getChannelData(0);for(let i=0;i<d.length;i++)d[i]=Math.random()*2-1;return b}
rng(seed){let a=seed>>>0;return()=>{a|=0;a=a+0x6D2B79F5|0;let t=Math.imul(a^a>>>15,1|a);t=t+Math.imul(t^t>>>7,61|t)^t;return((t^t>>>14)>>>0)/4294967296}}
song(seed){const r=this.rng(seed),pick=a=>a[Math.floor(r()*a.length)];
const A=['Neon','Velvet','Midnight','Glass','Solar','Lunar','Coral','Amber','Silver','Hidden','Electric','Golden','Quiet','Crystal','Ocean','Static','Distant','Soft','Pacific','Baja'],
N=['Tide','Grid','Drive','Bloom','Signal','Harbor','Echo','Orbit','Haze','Pulse','Mirage','Coast','Circuit','Dream','Skyline','Glow','Current','Horizon','Swell','Lagoon'];
return{seed,root:pick([45,46,47,48,50,52,53,55]),scale:[0,2,3,5,7,8,10],prog:pick([[0,5,2,6],[0,3,5,4],[5,3,0,4],[0,6,5,6],[3,4,0,0],[0,2,5,4],[5,6,0,0],[0,4,5,3]]),
bpm:116+Math.floor(r()*9),title:pick(A)+' '+pick(N),arpPat:pick([[0,1,2,3,2,1,0,1],[0,2,1,3,0,2,1,3],[0,1,2,1,3,2,1,2],[2,1,0,1,2,3,2,1]]),arpOct:pick([12,24]),
bassPat:pick([[2,6,10,14],[0,3,6,10,14],[2,6,7,10,14],[0,2,6,10,11,14]]),padCut:900+r()*1400,bars:96,swing:r()*.035}}
chord(s,deg){const n=[];for(const k of[0,2,4,6,8]){const d=deg+k;n.push(s.root+s.scale[d%7]+12*Math.floor(d/7))}return n}
hz(m){return 440*Math.pow(2,(m-69)/12)}
start(seed){if(this.on)return;this.on=true;if(!this.s)this.load(seed??Math.floor(Math.random()*1e9));this.next16=this.ctx.currentTime+.08;this.timer=setInterval(()=>this.tick(),25)}
stop(){this.on=false;clearInterval(this.timer)}
load(seed){this.s=this.song(seed);this.step=0;this.hist.push(seed);if(this.hist.length>60)this.hist.shift();this.dly.delayTime.value=60/this.s.bpm*.75;if(this.onsong)this.onsong(this.s)}
next(){this.load(Math.floor(Math.random()*1e9))}
prev(){if(this.hist.length>1){this.hist.pop();this.load(this.hist.pop())}else this.load(this.s.seed)}
section(bar){const b=bar%this.s.bars;
if(b<8)return{pad:1,hat:.5,kick:0,bass:0,arp:0,clap:0};if(b<24)return{pad:1,hat:1,kick:1,bass:1,arp:0,clap:1};
if(b<32)return{pad:1,hat:.3,kick:0,bass:0,arp:1,clap:0};if(b<36)return{pad:1,hat:1,kick:b%4<3?1:0,bass:1,arp:1,clap:0};
if(b<84)return{pad:1,hat:1,kick:1,bass:1,arp:1,clap:1};return{pad:1,hat:.5,kick:b<90?1:0,bass:b<90?1:0,arp:0,clap:0}}
tick(){const c=this.ctx;if(!this.on||c.state!=='running')return;const sp=60/this.s.bpm/4;
if(this.next16<c.currentTime-.5)this.next16=c.currentTime+.05;            // tab was asleep: don't burst-play missed notes
while(this.next16<c.currentTime+.15){this.play(this.step,this.next16+(this.step%2?this.s.swing*sp*4:0));this.next16+=sp;this.step++;if(this.step>=this.s.bars*16)this.next()}}
play(st,t){const s=this.s,bar=Math.floor(st/16),i=st%16,f=this.section(bar),beat=60/s.bpm,ch=this.chord(s,s.prog[Math.floor(bar/2)%4]);
if(i===0&&bar%2===0&&f.pad)this.pad(ch,t,beat*8);if(f.kick&&i%4===0){this.kick(t);this.sidechain(t,beat)}if(f.clap&&(i===4||i===12))this.clap(t);
if(f.hat){if(i%4===2)this.hat(t,.15*f.hat,.09);else if(i%2===1)this.hat(t,.045*f.hat,.03)}
if(f.bass&&s.bassPat.includes(i))this.bass(ch[0]-12+(i===14&&bar%4===3?7:0),t,beat*.45);
if(f.arp&&i%2===0)this.arp(ch[s.arpPat[(i/2)%8]%4]+s.arpOct,t,beat*.4,bar)}
env(g,t,a,peak,dur,rel){g.gain.setValueAtTime(0,t);g.gain.linearRampToValueAtTime(peak,t+a);g.gain.setValueAtTime(peak,t+Math.max(a,dur));g.gain.exponentialRampToValueAtTime(.0001,t+Math.max(a,dur)+rel)}
pad(notes,t,dur){const c=this.ctx,lp=c.createBiquadFilter();lp.type='lowpass';lp.frequency.setValueAtTime(this.s.padCut*.6,t);lp.frequency.linearRampToValueAtTime(this.s.padCut*1.3,t+dur*.6);lp.Q.value=.7;
const g=c.createGain();this.env(g,t,1.2,.06,dur-1.5,1.6);lp.connect(g);g.connect(this.duck);g.connect(this.rev);
for(const m of notes.slice(0,4))for(const det of[-7,7]){const o=c.createOscillator();o.type='sawtooth';o.frequency.value=this.hz(m+12);o.detune.value=det;o.connect(lp);o.start(t);o.stop(t+dur+1.8)}}
kick(t){const c=this.ctx,o=c.createOscillator(),g=c.createGain();o.type='sine';o.frequency.setValueAtTime(140,t);o.frequency.exponentialRampToValueAtTime(42,t+.12);g.gain.setValueAtTime(.9,t);g.gain.exponentialRampToValueAtTime(.001,t+.32);o.connect(g);g.connect(this.bus);o.start(t);o.stop(t+.35)}
sidechain(t,beat){const g=this.duck.gain;g.cancelScheduledValues(t);g.setValueAtTime(.3,t);g.linearRampToValueAtTime(1,t+beat*.55)}
nz(t,dur,type,freq,gain,dest){const c=this.ctx,s=c.createBufferSource();s.buffer=this.noise;const f=c.createBiquadFilter();f.type=type;f.frequency.value=freq;const g=c.createGain();
g.gain.setValueAtTime(gain,t);g.gain.exponentialRampToValueAtTime(.0001,t+dur);s.connect(f);f.connect(g);g.connect(dest||this.bus);s.start(t,Math.random()*.5);s.stop(t+dur+.02)}
hat(t,gain,dur){this.nz(t,dur,'highpass',7500,gain)}
clap(t){this.nz(t,.18,'bandpass',1500,.2);this.nz(t,.25,'bandpass',1500,.06,this.rev)}
bass(m,t,dur){const c=this.ctx,o=c.createOscillator(),o2=c.createOscillator(),lp=c.createBiquadFilter(),g=c.createGain(),g2=c.createGain();o.type='sine';o2.type='sawtooth';
o.frequency.value=o2.frequency.value=this.hz(m);lp.type='lowpass';lp.frequency.value=420;g2.gain.value=.25;o2.connect(g2);g2.connect(lp);o.connect(lp);lp.connect(g);this.env(g,t,.01,.4,dur,.08);g.connect(this.duck);
o.start(t);o2.start(t);o.stop(t+dur+.15);o2.stop(t+dur+.15)}
arp(m,t,dur,bar){const c=this.ctx,o=c.createOscillator(),lp=c.createBiquadFilter(),g=c.createGain();o.type='triangle';o.frequency.value=this.hz(m);lp.type='lowpass';lp.frequency.value=1800+1400*Math.sin(bar/4);
g.connect(this.dly);g.connect(this.bus);this.env(g,t,.005,.07,dur*.3,dur*.6);o.connect(lp);lp.connect(g);o.start(t);o.stop(t+dur+.1)}}


// ---------- 🎛 gauge cluster (16 analog gauges under the charts)
const last=a=>a&&a.length?a[a.length-1]:null;
const N_=()=>window.NERDD||{};
const GZ=[
{id:'cpuT',t:'CPU °C',lo:20,hi:100,lab:['20','40','60','80','100'],col:'#ff7b72',z:[[.75,.875,'#ffd33d'],[.875,1,'#f85149']],
 v:()=>{const T=N_().temps||[];const p=T.find(t=>t.chip==='coretemp'&&/package/i.test(t.label));const c=T.filter(t=>t.chip==='coretemp').map(t=>t.c);return p?p.c:c.length?Math.max(...c):null},f:v=>v.toFixed(0)+'°C'},
{id:'cpuF',t:'CPU GHz',lo:0,hi:6,lab:['0','1.5','3','4.5','6'],col:'#3fb950',v:()=>{const f=N_().freq||[];return f.length?f.reduce((a,b)=>a+b,0)/f.length/1000:null},f:v=>v.toFixed(2)},
{id:'load',t:'LOAD',lo:0,hi:32,lab:['0','8','16','24','32'],col:'#58d6ff',z:[[.75,.9,'#ffd33d'],[.9,1,'#f85149']],v:()=>{const s=N_().sys;return s&&s.load?parseFloat(s.load[0]):null},f:v=>v.toFixed(2)},
{id:'swap',t:'SWAP %',lo:0,hi:100,lab:['0','25','50','75','100'],col:'#3fb950',z:[[.7,.9,'#ffd33d'],[.9,1,'#f85149']],v:()=>G&&G.swap?last(G.swap):null,f:v=>v.toFixed(0)+'%'},
{id:'fork',t:'SPAWNS/s',lo:0,hi:300,lab:['0','75','150','225','300'],col:'#d2a8ff',z:[[.5,.8,'#ffd33d'],[.8,1,'#f85149']],v:()=>{const s=N_().sys;return s?s.forks_s:null},f:v=>v.toFixed(0)},
{id:'ctx',t:'CTX SW k/s',lo:0,hi:200,lab:['0','50','100','150','200'],col:'#79c0ff',v:()=>{const s=N_().sys;return s&&s.ctxt_s!=null?s.ctxt_s/1000:null},f:v=>v.toFixed(0)+'k'},
{id:'dbusy',t:'NVMe BUSY',lo:0,hi:100,lab:['0','25','50','75','100'],col:'#ffa657',z:[[.7,.9,'#ffd33d'],[.9,1,'#f85149']],v:()=>{const d=N_().disk||{};const k=Object.keys(d).find(k=>/^nvme/.test(k));return k?d[k].busy:null},f:v=>v.toFixed(0)+'%'},
{id:'dio',t:'DISK  R / W',log:true,lo:1e3,hi:1e9,lab:['1K','10K','100K','1M','10M','100M','1G'],col:'#58a6ff',col2:'#f0883e',
 v:()=>{const d=N_().disk||{};return Object.values(d).reduce((a,x)=>a+x.read,0)},v2:()=>{const d=N_().disk||{};return Object.values(d).reduce((a,x)=>a+x.write,0)},f:(v,w)=>rate((v||0)+(w||0))},
{id:'nvT',t:'NVMe °C',lo:20,hi:85,lab:['20','40','60','85'],col:'#ff9bce',z:[[.69,.85,'#ffd33d'],[.85,1,'#f85149']],
 v:()=>{const T=N_().temps||[];const c=T.find(t=>t.chip==='nvme'&&/composite/i.test(t.label))||T.find(t=>t.chip==='nvme');return c?c.c:null},f:v=>v.toFixed(0)+'°C'},
{id:'gT',t:'GPU °C',lo:20,hi:95,lab:['20','45','70','95'],col:'#a371f7',z:[[.8,.92,'#ffd33d'],[.92,1,'#f85149']],v:()=>{const g=N_().gpu;return g?g.temp:null},f:v=>v.toFixed(0)+'°C'},
{id:'gW',t:'GPU WATTS',lo:0,hi:70,lab:['0','20','40','70'],col:'#ffd33d',z:[[.85,1,'#f85149']],v:()=>{const g=N_().gpu;return g?g.power:null},f:v=>v.toFixed(0)+' W',hiF:()=>{const g=N_().gpu;return g&&g.plimit?g.plimit:70}},
{id:'vram',t:'VRAM %',lo:0,hi:100,lab:['0','25','50','75','100'],col:'#d29922',z:[[.85,.95,'#ffd33d'],[.95,1,'#f85149']],v:()=>G&&G.vram?last(G.vram):null,f:v=>v.toFixed(0)+'%'},
{id:'gFan',t:'IRIS CORE · GPU FAN',lo:0,hi:100,lab:['0','25','50','75','100'],col:'#39d0d8',v:()=>{const g=N_().gpu;return g?g.fan:null},rpm:()=>{const g=N_().gpu;return g&&g.fan_rpm>0?g.fan_rpm:null},f:v=>v.toFixed(0)+'%'},
{id:'gClk',t:'GPU MHz',lo:0,hi:2200,lab:['0','550','1100','1650','2200'],col:'#7ee787',v:()=>{const g=N_().gpu;return g?g.clk:null},f:v=>v.toFixed(0),hiF:()=>{const g=N_().gpu;return g&&g.maxclk?Math.ceil(g.maxclk/100)*100:2200}},
{id:'ping',t:'PING ms',log:true,lo:1,hi:1000,lab:['1','10','100','1000'],col:'#56d364',z:[[.6,.8,'#ffd33d'],[.8,1,'#f85149']],
 v:()=>{const l=last(N_().lat||[]);if(!l)return null;const a=[l.cf,l.g].filter(x=>x!=null);return a.length?a.reduce((p,q)=>p+q,0)/a.length:null},f:v=>v.toFixed(0)+' ms'},
{id:'t12',t:'12 H LOAD',lo:0,hi:100,lab:['0','50','100'],col:'#2edcff',v:()=>null,f:v=>v.toFixed(0)},
{id:'tcp',t:'TCP CONN',lo:0,hi:200,lab:['0','50','100','150','200'],col:'#ff7b72',v:()=>{const s=N_().sys;return s?s.tcp_est:null},f:v=>v.toFixed(0)}];
// ── 1.0.3: each metric gets the chart type that suits it ──
// 8.9: every gauge kept; the repeated rev counters become a mix of instruments, and a 12 h load graph is added.
const GZK={cpuT:'tach',cpuF:'bigspark',load:'bars',ctx:'line',
 swap:'segbar',nvT:'tach',dbusy:'hist',dio:'mirror',
 gT:'thermo',gW:'seg',vram:'ring',gClk:'bigspark',
 gFan:'iris',fork:'hist',ping:'hist',tcp:'big',t12:'tl12'};
const GZO=['cpuT','cpuF','load','ctx','swap','nvT','dbusy','dio','gT','gW','vram','gClk','gFan','fork','ping','tcp','t12'];
GZ.sort((a,b)=>GZO.indexOf(a.id)-GZO.indexOf(b.id));
function gzSample(g,raw,raw2){const t=performance.now();if(g.lt&&t-g.lt<1000)return;g.lt=t;g.h=g.h||[];g.h2=g.h2||[];g.h.push(raw);g.h2.push(raw2);if(g.h.length>60){g.h.shift();g.h2.shift()}}
function niceMax(v){if(!(v>0))return 1;const e=Math.pow(10,Math.floor(Math.log10(v))),m=v/e;return (m<=1?1:m<=2?2:m<=5?5:10)*e}
function zcol(g,fr){let c=g.col;for(const [f0,f1,cc] of (g.z||[]))if(fr>=f0)c=cc;return c}
function wHead(x,W,H,t){x.save();x.fillStyle=AMB;x.shadowColor=AMB;x.shadowBlur=6;x.font=`600 ${Math.max(11,Math.min(H*.1,W*.075))}px "Barlow Semi Condensed","Arial Narrow",ui-sans-serif,sans-serif`;t=t.toUpperCase();x.textAlign='center';x.textBaseline='top';x.fillText(t,W/2,H*.03);x.restore()}
function wVal(x,t,cx,cy,maxW,px,col,dim){x.save();x.textAlign='center';x.textBaseline='middle';x.fillStyle=dim?'#30415a':col;x.shadowColor=col;x.shadowBlur=10;fitText(x,t,cx,cy,maxW,px,true);x.restore()}
// 1.1.7: the live number sits top right inside the graph frame, right-aligned, so it never covers the line
function wValTR(x,t,p,H,col,dim){x.save();x.textAlign='right';x.textBaseline='top';x.fillStyle=dim?'#30415a':col;x.shadowColor=col;x.shadowBlur=10;fitText(x,t,p.R-6,p.T+3,(p.R-p.L)*.55,Math.max(12,H*.15),true);x.restore()}
function wPlot(x,W,H){const L=W*.08,R=W*.92,T=H*.2,B=H*.94;x.save();const cg=x.createLinearGradient(L,T,R,B);cg.addColorStop(0,'#d9dee3');cg.addColorStop(.5,'#3a414a');cg.addColorStop(1,'#aab1b8');x.fillStyle='#05080d';x.strokeStyle=cg;x.lineWidth=2;x.beginPath();x.roundRect?x.roundRect(L,T,R-L,B-T,8):x.rect(L,T,R-L,B-T);x.fill();x.stroke();x.strokeStyle='rgba(0,0,0,.9)';x.lineWidth=1;x.beginPath();x.roundRect?x.roundRect(L+2,T+2,R-L-4,B-T-4,6):x.rect(L+2,T+2,R-L-4,B-T-4);x.stroke();
for(let i=1;i<4;i++){const y=T+(B-T)*i/4;x.strokeStyle='rgba(46,220,255,.08)';x.beginPath();x.moveTo(L,y);x.lineTo(R,y);x.stroke()}x.restore();return {L,R,T,B}}
function wSmall(x,t,X,Y,al){x.save();x.fillStyle='rgba(112,231,255,.6)';x.font=`bold ${Math.max(9,Y.s)}px ui-monospace,monospace`;x.textAlign=al||'left';x.textBaseline='top';x.fillText(t,X,Y.y);x.restore()}
function wLine(x,W,H,g,raw){const p=wPlot(x,W,H),h=g.h||[],n=60,mx=niceMax(Math.max(1,...h.filter(v=>v!=null)));
const pts=h.map((v,i)=>[p.R-(h.length-1-i)*(p.R-p.L)/(n-1),v==null?null:p.B-(p.B-p.T)*Math.min(1,v/mx)]);
x.save();x.beginPath();let st=false;for(const [X,Y] of pts){if(Y==null){st=false;continue}st?x.lineTo(X,Y):x.moveTo(X,Y);st=true}
x.strokeStyle=g.col;x.lineWidth=2;x.shadowColor=g.col;x.shadowBlur=8;x.stroke();
const v=pts.filter(q=>q[1]!=null);if(v.length>1){x.lineTo(v[v.length-1][0],p.B);x.lineTo(v[0][0],p.B);x.closePath();const gr=x.createLinearGradient(0,p.T,0,p.B);gr.addColorStop(0,hexA(g.col,.35));gr.addColorStop(1,hexA(g.col,0));x.fillStyle=gr;x.shadowBlur=0;x.fill()}x.restore();
wSmall(x,'max '+g.f(mx),p.L+4,{y:p.T+3,s:H*.065});
wValTR(x,raw==null?'—':g.f(raw),p,H,g.col,raw==null)}
function wHist(x,W,H,g,raw,hi){const p=wPlot(x,W,H),h=g.h||[],n=60,bw=(p.R-p.L)/n;x.save();
h.forEach((v,i)=>{if(v==null)return;const fr=gzFrac(g,v,hi),X=p.R-(h.length-i)*bw,bh=Math.max(1.5,(p.B-p.T)*fr),c=zcol(g,fr);
x.fillStyle=hexA(c,i===h.length-1?1:.75);x.shadowColor=c;x.shadowBlur=i===h.length-1?10:0;x.fillRect(X+bw*.12,p.B-bh,bw*.76,bh)});x.restore();
wSmall(x,String(g.log?g.lab[g.lab.length-1]:Math.round(hi)),p.L+4,{y:p.T+3,s:H*.065});
const fr=gzFrac(g,raw,hi);wValTR(x,raw==null?'—':g.f(raw),p,H,zcol(g,fr),raw==null)}
function wPie(x,W,H,g,raw,sub){const cx=W/2,cy=H*.54,r=Math.min(W*.26,H*.29),fr=Math.min(1,Math.max(0,(raw||0)/100)),c=zcol(g,fr);x.save();x.lineCap='butt';
x.fillStyle='#050505';x.beginPath();x.arc(cx,cy,r*1.24,0,7);x.fill();chromeRing(x,cx,cy,r*1.24,Math.max(2,r*.07));x.strokeStyle='rgba(46,220,255,.08)';x.lineWidth=r*.34;x.beginPath();x.arc(cx,cy,r,0,7);x.stroke();
if(raw!=null){x.strokeStyle=c;x.shadowColor=c;x.shadowBlur=14;x.beginPath();x.arc(cx,cy,r,-Math.PI/2,-Math.PI/2+fr*Math.PI*2);x.stroke()}
x.shadowBlur=0;x.strokeStyle='rgba(0,0,0,.5)';x.lineWidth=1;for(let i=0;i<20;i++){const a=i/20*Math.PI*2;x.beginPath();x.moveTo(cx+Math.cos(a)*r*.83,cy+Math.sin(a)*r*.83);x.lineTo(cx+Math.cos(a)*r*1.17,cy+Math.sin(a)*r*1.17);x.stroke()}x.restore();
wVal(x,raw==null?'—':raw.toFixed(0)+'%',cx,cy,r*1.3,Math.max(13,r*.48),c,raw==null);
if(sub){x.save();x.fillStyle='#8b949e';x.font=`${Math.max(9,H*.065)}px ui-monospace,monospace`;x.textAlign='center';x.textBaseline='bottom';fitText(x,sub,cx,H*.995,W*.95,Math.max(9,H*.065));x.restore()}}
function wBig(x,W,H,g,raw,spark,sub){const h=g.h||[];if(spark&&h.filter(v=>v!=null).length>1){const vs=h.filter(v=>v!=null),mn=Math.min(...vs),mx=Math.max(...vs),rg=(mx-mn)||1,T=H*.62,B=H*.95;
x.save();x.beginPath();h.forEach((v,i)=>{if(v==null)return;const X=W*.06+(W*.88)*(i+60-h.length)/59,Y=B-(B-T)*(v-mn)/rg;i?x.lineTo(X,Y):x.moveTo(X,Y)});x.strokeStyle=hexA(g.col,.9);x.lineWidth=1.6;x.shadowColor=g.col;x.shadowBlur=6;x.stroke();x.restore();
wSmall(x,g.f(mn)+' – '+g.f(mx),W/2,{y:T-H*.085,s:H*.06},'center')}
wVal(x,raw==null?'—':g.f(raw),W/2,spark?H*.4:H*.52,W*.88,Math.max(16,H*(spark?.27:.36)),g.col,raw==null);
if(sub&&!spark){x.save();x.fillStyle='#8b949e';x.font=`${Math.max(9,H*.07)}px ui-monospace,monospace`;x.textAlign='center';x.textBaseline='top';x.fillText(sub,W/2,H*.75);x.restore()}}
function wBars(x,W,H,g){const s=N_().sys,ld=s&&s.load?s.load.map(parseFloat):[null,null,null],nc=G&&G.cores?G.cores:32,mx=Math.max(nc,...ld.filter(v=>v!=null));
const p={L:W*.1,R:W*.9,T:H*.24,B:H*.8},bw=(p.R-p.L)/3;x.save();
x.setLineDash([4,4]);x.strokeStyle='rgba(248,81,73,.55)';x.lineWidth=1;const cy=p.B-(p.B-p.T)*nc/mx;x.beginPath();x.moveTo(p.L,cy);x.lineTo(p.R,cy);x.stroke();x.setLineDash([]);
wSmall(x,nc+' cores',p.R,{y:cy-H*.075,s:H*.06},'right');
['1m','5m','15m'].forEach((lb,i)=>{const v=ld[i],X=p.L+i*bw+bw*.18,w=bw*.64;x.fillStyle='rgba(255,255,255,.05)';x.fillRect(X,p.T,w,p.B-p.T);
if(v!=null){const fr=v/mx,c=zcol(g,v/nc),bh=Math.max(2,(p.B-p.T)*fr);const gr=x.createLinearGradient(0,p.B,0,p.B-bh);gr.addColorStop(0,hexA(c,.35));gr.addColorStop(1,c);x.fillStyle=gr;x.shadowColor=c;x.shadowBlur=i?0:10;x.fillRect(X,p.B-bh,w,bh);x.shadowBlur=0}
x.fillStyle='#8b949e';x.font=`bold ${Math.max(9,H*.065)}px ui-monospace,monospace`;x.textAlign='center';x.textBaseline='top';x.fillText(lb,X+w/2,p.B+H*.02);
x.fillStyle='#fff';x.font=`bold ${Math.max(10,H*.085)}px ui-monospace,monospace`;x.textBaseline='bottom';x.fillText(v==null?'—':v.toFixed(2),X+w/2,H*.995)});x.restore()}
function wMirror(x,W,H,g){const p=wPlot(x,W,H),mid=(p.T+p.B)/2,h=g.h||[],h2=g.h2||[],n=60,mx=niceMax(Math.max(1024,...h.filter(v=>v!=null),...h2.filter(v=>v!=null)));
const L=(a,col,dir)=>{x.save();x.beginPath();x.moveTo(p.R-(a.length-1)*(p.R-p.L)/(n-1),mid);a.forEach((v,i)=>{const X=p.R-(a.length-1-i)*(p.R-p.L)/(n-1),Y=mid-dir*(mid-p.T)*Math.min(1,(v||0)/mx);x.lineTo(X,Y)});x.lineTo(p.R,mid);x.closePath();
x.fillStyle=hexA(col,.45);x.strokeStyle=col;x.lineWidth=1.5;x.shadowColor=col;x.shadowBlur=6;x.fill();x.stroke();x.restore()};
L(h,g.col,1);L(h2,g.col2,-1);x.save();x.strokeStyle='rgba(255,255,255,.25)';x.beginPath();x.moveTo(p.L,mid);x.lineTo(p.R,mid);x.stroke();x.restore();
const r=h[h.length-1],w=h2[h2.length-1],s=Math.max(9,H*.075);x.save();x.font=`bold ${s}px ui-monospace,monospace`;x.textBaseline='top';x.textAlign='left';x.fillStyle=g.col;x.fillText('R '+(r==null?'—':rate(r)),p.L+4,p.T+3);
x.textBaseline='bottom';x.fillStyle=g.col2;x.fillText('W '+(w==null?'—':rate(w)),p.L+4,p.B-3);x.textAlign='right';x.fillStyle='#6e7681';x.font=`${Math.max(8,H*.058)}px ui-monospace,monospace`;x.fillText(rate(mx),p.R-4,p.B-3);x.restore()}
let WFA=0,WFT=0;function wFan(x,W,H,g,raw){const t=performance.now(),dt=WFT?Math.min(.1,(t-WFT)/1000):0;WFT=t;WFA+=dt*(raw||0)/100*14;
const r=Math.min(W*.2,H*.27),cx=W*.3,cy=H*.54,c=g.col;x.save();x.strokeStyle=hexA(c,.5);x.lineWidth=2;x.beginPath();x.arc(cx,cy,r*1.08,0,7);x.stroke();
x.translate(cx,cy);x.rotate(WFA);x.fillStyle=hexA(c,raw?.8:.3);x.shadowColor=c;x.shadowBlur=raw?10:0;
for(let i=0;i<5;i++){x.rotate(Math.PI*2/5);x.beginPath();x.moveTo(0,0);x.quadraticCurveTo(r*.55,-r*.55,r*.98,-r*.12);x.quadraticCurveTo(r*.5,r*.12,0,0);x.fill()}
x.shadowBlur=0;x.fillStyle='#0b111b';x.beginPath();x.arc(0,0,r*.2,0,7);x.fill();x.restore();
const L=W*.56,R=W*.94,T=H*.68,bh=H*.08,fr=Math.min(1,(raw||0)/100);x.save();x.fillStyle='rgba(255,255,255,.07)';x.fillRect(L,T,R-L,bh);x.fillStyle=c;x.shadowColor=c;x.shadowBlur=8;x.fillRect(L,T,(R-L)*fr,bh);x.restore();
wVal(x,raw==null?'—':raw.toFixed(0)+'%',(L+R)/2,H*.46,R-L,Math.max(13,H*.24),c,raw==null)}
// ── 1.0.8: GPU °C as a thermometer (the round dials are CPU and NVMe) ──
let WTC=null;function wThermo(x,W,H,g,raw,hi){if(raw!=null)WTC=WTC==null?raw:WTC+(raw-WTC)*.18;else WTC=null;const v=WTC,fr=v==null?0:gzFrac(g,v,hi),c=v==null?g.col:zcol(g,fr);
const tx=W*.26,br=Math.max(7,Math.min(W*.1,H*.12)),tw=br*1.05,T=H*.19,by=H*.97-br*1.25,B=by-br*.75;x.save();
// glass: chrome outline, black inside
const path=(k)=>{x.beginPath();const w=tw/2+k;x.moveTo(tx-w,B);x.lineTo(tx-w,T+w);x.arc(tx,T+w,w,Math.PI,0);x.lineTo(tx+w,B);x.arc(tx,by,br+k,-Math.PI/2+Math.asin(Math.min(1,w/(br+k))),Math.PI*1.5-Math.asin(Math.min(1,w/(br+k))));x.closePath()};
const cg=x.createLinearGradient(tx-br,T,tx+br,by);cg.addColorStop(0,'#f2f5f8');cg.addColorStop(.35,'#7b8490');cg.addColorStop(.6,'#dfe4e9');cg.addColorStop(1,'#3a414a');
path(Math.max(2,br*.22));x.fillStyle=cg;x.fill();path(0);x.fillStyle='#05080d';x.fill();
// scale ticks + numbers on the right of the tube
const yAt=f=>B-(B-T-tw*.6)*f;x.lineWidth=1;x.font=`bold ${Math.max(10,H*.075)}px ui-monospace,monospace`;x.textAlign='left';x.textBaseline='middle';
for(let i=0;i<=15;i++){const f=i/15,y=yAt(f),big=i%5===0;x.strokeStyle=big?'#f4f6f8':'rgba(200,206,212,.5)';x.beginPath();x.moveTo(tx+tw/2+br*.35,y);x.lineTo(tx+tw/2+br*(big?.95:.65),y);x.stroke()}
const L=g.lab;L.forEach((l,i)=>{x.fillStyle='rgba(112,231,255,.6)';x.fillText(l,tx+tw/2+br*1.15,yAt(i/(L.length-1)))});
// warning bands on the left of the tube
for(const [f0,f1,zc] of (g.z||[])){x.fillStyle=hexA(zc,.85);x.fillRect(tx-tw/2-br*.55,yAt(f1),br*.22,yAt(f0)-yAt(f1))}
// mercury: bulb + column, glowing in the zone colour
x.shadowColor=c;x.shadowBlur=v==null?0:14;const mg=x.createLinearGradient(tx-tw/2,0,tx+tw/2,0);mg.addColorStop(0,hexA(c,.75));mg.addColorStop(.45,c);mg.addColorStop(1,hexA(c,.6));x.fillStyle=v==null?hexA(c,.25):mg;
x.beginPath();x.arc(tx,by,br*.72,0,7);x.fill();const top=yAt(Math.max(.02,fr));x.fillRect(tx-tw*.28,top,tw*.56,by-top);x.shadowBlur=0;
// glass glare
x.fillStyle='rgba(255,255,255,.10)';x.fillRect(tx-tw*.36,T+tw*.4,tw*.16,B-T-tw*.4);x.beginPath();x.arc(tx-br*.28,by-br*.28,br*.2,0,7);x.fill();x.restore();
// LCD readout + last-minute range
const lx=W*.72,lw=W*.42,lh=H*.26,ly=H*.36;x.save();x.fillStyle='#04080e';x.strokeStyle='rgba(46,220,255,.35)';x.lineWidth=1;x.beginPath();x.roundRect?x.roundRect(lx-lw/2,ly,lw,lh,6):x.rect(lx-lw/2,ly,lw,lh);x.fill();x.stroke();x.restore();
wVal(x,raw==null?'—':g.f(raw),lx,ly+lh/2+1,lw*.88,Math.max(13,lh*.66),c,raw==null);
const hs=(g.h||[]).filter(q=>q!=null);if(hs.length>1)wSmall(x,Math.min(...hs).toFixed(0)+'–'+Math.max(...hs).toFixed(0)+'°C · 1 min',lx,{y:ly+lh+H*.04,s:H*.058},'center')}
// ── 1.0.8: GPU fan as an LED bar meter (the spinning fans already live on the graphics-card picture) ──
function wSeg(x,W,H,g,raw,hi){const p=wPlot(x,W,H),n=12,fr=raw==null?0:gzFrac(g,raw,hi||g.hi||100),lit=raw==null?0:Math.round(fr*n),c=g.col;
const L=p.L+W*.05,R=p.R-W*.05,T=p.T+(p.B-p.T)*.58,B=p.B-(p.B-p.T)*.14,gap=(R-L)*.018,sw=(R-L-gap*(n-1))/n;x.save();
for(let i=0;i<n;i++){const X=L+i*(sw+gap),on=i<lit,hgt=(B-T)*(.45+.55*(i+1)/n);x.fillStyle=on?c:'rgba(255,255,255,.06)';x.shadowColor=c;x.shadowBlur=on?8:0;x.fillRect(X,B-hgt,sw,hgt)}x.restore();
wSmall(x,String(Math.round(hi||g.hi||100)),p.R-4,{y:p.T+3,s:H*.06},'right');wVal(x,raw==null?'—':g.f(raw),W/2,p.T+(p.B-p.T)*.3,W*.6,Math.max(13,H*.2),c,raw==null)}
// ── 1.0.9: GPU fan as a rev counter: wide half-moon sweep, LED segments, redline, needle ──
// 1.1.8: ONE small-gauge style for the whole Gauges column: the rev-counter (LED arc, scale numbers, needle, red zone).
// Works for any metric: range lo..hi (or hiF), scale from g.lab, amber/red zones from g.z. GPU FAN keeps its ×10 % face.
const WTACH={};function wTach(x,W,H,g,raw,hi,sub){hi=hi||g.hi||100;const lo=g.lo||0,fan=g.id==='gFan';
const TA=WTACH;if(raw!=null)TA[g.id]=TA[g.id]==null?raw:TA[g.id]+(raw-TA[g.id])*.15;else TA[g.id]=null;const v=TA[g.id],fr=v==null?0:Math.min(1,Math.max(0,(v-lo)/((hi-lo)||1)));
const cx=W/2,r=Math.min(W*.36,H*.55),cy=H*.18+r*1.12,a0=Math.PI*1.08,a1=Math.PI*1.92,A=f=>a0+(a1-a0)*f,c=g.col,RED='#ff3b1f',AMBR='#ffc233';
const zs=g.z||[],redAt=fan?.85:(zs.find(z=>/^#(f85149|ff3b1f)$/.test(z[2]))||[1.01])[0],ambAt=fan?2:(zs.find(z=>/^#(ffd33d|ffc233)$/.test(z[2]))||[2])[0];x.save();
// black face + chrome rim on the arc
x.fillStyle='#05080d';x.beginPath();x.arc(cx,cy,r*1.08,a0-.08,a1+.08);x.lineTo(cx+Math.cos(a1+.08)*r*.45,cy+Math.sin(a1+.08)*r*.45);x.arc(cx,cy,r*.45,a1+.08,a0-.08,true);x.closePath();x.fill();
const cg=x.createLinearGradient(cx-r,cy-r,cx+r,cy);cg.addColorStop(0,'#f2f5f8');cg.addColorStop(.3,'#7b8490');cg.addColorStop(.55,'#dfe4e9');cg.addColorStop(1,'#3a414a');x.strokeStyle=cg;x.lineWidth=Math.max(2,r*.045);x.beginPath();x.arc(cx,cy,r*1.08,a0-.08,a1+.08);x.stroke();
// LED segments lit up to the value; the top ones are the amber and red zones
const n=24,lit=v==null?0:Math.round(fr*n);for(let i=0;i<n;i++){const s0=A(i/n)+.012,s1=A((i+1)/n)-.012,f=(i+.5)/n,red=f>=redAt,amb=!red&&f>=ambAt,on=i<lit,col=red?RED:amb?AMBR:c;
x.strokeStyle=on?col:hexA(col,red||amb?.22:.08);x.shadowColor=col;x.shadowBlur=on?9:0;x.lineWidth=r*.15;x.beginPath();x.arc(cx,cy,r*.9,s0,s1);x.stroke()}x.shadowBlur=0;
// scale numbers
x.fillStyle='#f4f6f8';x.font=`bold ${Math.max(9,r*.13)}px "DIN Alternate","Barlow Semi Condensed","Arial Narrow",ui-sans-serif,sans-serif`;x.textAlign='center';x.textBaseline='middle';
const marks=fan?[0,2,4,6,8,10].map(k=>[k/10,String(k)]):(g.lab||[]).map(l=>[(parseFloat(l)-lo)/((hi-lo)||1),l]);
if(!fan&&g.hiF&&marks.length){marks[marks.length-1]=[1,String(Math.round(hi))]}
for(const [f,l] of marks){if(!(f>=0&&f<=1.001))continue;const a=A(f);x.fillText(l,cx+Math.cos(a)*r*.66,cy+Math.sin(a)*r*.66)}
// needle from the hub
if(v!=null){const a=A(fr);x.strokeStyle=c;x.shadowColor=c;x.shadowBlur=10;x.lineWidth=Math.max(2,r*.035);x.lineCap='round';x.beginPath();x.moveTo(cx+Math.cos(a)*r*.42,cy+Math.sin(a)*r*.42);x.lineTo(cx+Math.cos(a)*r*.98,cy+Math.sin(a)*r*.98);x.stroke();x.shadowBlur=0}
x.restore();
const rpm=fan&&g.rpm?g.rpm():null,txt=raw==null?'—':fan?(rpm?Math.round(rpm)+' rpm':raw.toFixed(0)+'%'):g.f(raw),tc=fr>=redAt?RED:fr>=ambAt?AMBR:c;
wVal(x,txt,cx,cy-r*.2,r*.72,Math.max(12,r*.26),tc,raw==null);
const cap=raw==null?'no reading':fan?(rpm?raw.toFixed(0)+'% fan':'fan speed · scale ×10 %'):(sub||'');
if(cap)wSmall(x,cap,cx,{y:Math.min(H*.93,cy+r*.02),s:H*.06},'center')}
// ── 8.9: three new instruments, so the Gauges column is not seven of the same rev counter ──
// RING: a ticked 270° ring with a glowing value arc (VRAM). SEGBAR: a stack of LED rows, like a memory meter (SWAP).
// 12 H: the last 12 hours of GPU / CPU / RAM load, one point a minute, kept across restarts (from /command/hist).
const WRING={};function wRing(x,W,H,g,raw,hi,sub){const lo=g.lo||0;hi=hi||g.hi||100;if(raw!=null)WRING[g.id]=WRING[g.id]==null?raw:WRING[g.id]+(raw-WRING[g.id])*.15;else WRING[g.id]=null;
const v=WRING[g.id],fr=v==null?0:Math.min(1,Math.max(0,(v-lo)/((hi-lo)||1))),c=zcol(g,fr),cx=W/2,cy=H*.56,r=Math.min(W*.3,H*.33),a0=Math.PI*.75,sw=Math.PI*1.5;x.save();
x.fillStyle='#05080d';x.beginPath();x.arc(cx,cy,r*1.22,0,7);x.fill();chromeRing(x,cx,cy,r*1.22,Math.max(2,r*.06));
for(let i=0;i<=36;i++){const f=i/36,a=a0+sw*f,big=i%9===0,on=v!=null&&f<=fr+.001,tc=zcol(g,f);x.strokeStyle=on?tc:'rgba(200,206,212,.22)';x.shadowColor=tc;x.shadowBlur=on&&big?6:0;x.lineWidth=big?2:1;
x.beginPath();x.moveTo(cx+Math.cos(a)*r*1.1,cy+Math.sin(a)*r*1.1);x.lineTo(cx+Math.cos(a)*r*(big?.98:1.03),cy+Math.sin(a)*r*(big?.98:1.03));x.stroke()}x.shadowBlur=0;
x.lineCap='round';x.lineWidth=r*.17;x.strokeStyle='rgba(46,220,255,.08)';x.beginPath();x.arc(cx,cy,r*.8,a0,a0+sw);x.stroke();
if(v!=null&&fr>.004){x.strokeStyle=c;x.shadowColor=c;x.shadowBlur=14;x.beginPath();x.arc(cx,cy,r*.8,a0,a0+sw*fr);x.stroke()}x.restore();
wVal(x,raw==null?'—':g.f(raw),cx,cy,r*1.15,Math.max(12,r*.42),c,raw==null);
if(sub)wSmall(x,sub,cx,{y:Math.min(H*.9,cy+r*1.24),s:H*.06},'center')}
function wSegbar(x,W,H,g,raw,hi,sub){const p=wPlot(x,W,H),rows=4,n=16,fr=raw==null?0:gzFrac(g,raw,hi||g.hi),lit=Math.round(fr*rows*n),c=zcol(g,fr);x.save();
const L=p.L+W*.04,R=p.R-W*.04,T=p.T+(p.B-p.T)*.42,B=p.B-(p.B-p.T)*.1,gy=(B-T)*.12,rh=(B-T-gy*(rows-1))/rows,gx=(R-L)*.012,cw=(R-L-gx*(n-1))/n;
for(let r=0;r<rows;r++)for(let i=0;i<n;i++){const k=r*n+i,on=k<lit,f=(k+.5)/(rows*n),cc=zcol(g,f);x.fillStyle=on?cc:'rgba(255,255,255,.06)';x.shadowColor=cc;x.shadowBlur=on?6:0;x.fillRect(L+i*(cw+gx),T+r*(rh+gy),cw,rh)}x.restore();
wValTR(x,raw==null?'—':g.f(raw),p,H,c,raw==null);if(sub)wSmall(x,sub,p.L+5,{y:p.T+4,s:H*.06})}
const T12={h:[],at:0,busy:false};
function t12Pull(){if(T12.busy||Date.now()-T12.at<60000)return;T12.busy=true;T12.at=Date.now();fetch('/command/hist').then(r=>r.json()).then(j=>{T12.h=j.hist||[];T12.now=j.now}).catch(()=>{}).finally(()=>T12.busy=false)}
function wTl12(x,W,H,g){t12Pull();const p=wPlot(x,W,H),now=T12.now||Date.now()/1000,X=t=>p.L+(p.R-p.L)*(1-(now-t)/43200),Y=v=>p.B-(p.B-p.T)*Math.max(0,Math.min(100,v))/100,h=T12.h;x.save();
x.strokeStyle='rgba(255,255,255,.07)';x.lineWidth=1;for(let k=1;k<4;k++){const xx=p.L+(p.R-p.L)*k/4;x.beginPath();x.moveTo(xx,p.T);x.lineTo(xx,p.B);x.stroke()}
const line=(get,col,fill)=>{const pts=h.filter(q=>get(q)!=null&&now-q.t<=43200);if(pts.length<2)return;x.beginPath();pts.forEach((q,i)=>{const px=X(q.t),py=Y(get(q));i?x.lineTo(px,py):x.moveTo(px,py)});
if(fill){x.lineTo(X(pts[pts.length-1].t),p.B);x.lineTo(X(pts[0].t),p.B);x.closePath();const gr=x.createLinearGradient(0,p.T,0,p.B);gr.addColorStop(0,hexA(col,.55));gr.addColorStop(1,hexA(col,.03));x.fillStyle=gr;x.fill();return}
x.strokeStyle=col;x.lineWidth=1.4;x.shadowColor=col;x.shadowBlur=5;x.stroke();x.shadowBlur=0};
const gp=q=>q.gpu&&q.gpu.length?Math.max(...q.gpu):null;line(gp,AMB,true);line(gp,AMB);line(q=>q.cpu,'#ffc233');line(q=>q.ram,'#3fb950');x.restore();
const s=Math.max(8,H*.058);x.save();x.font=`bold ${s}px ui-monospace,monospace`;x.textBaseline='top';x.textAlign='left';
x.fillStyle=AMB;x.fillText('GPU',p.L+4,p.T+3);x.fillStyle='#ffc233';x.fillText('CPU',p.L+4+s*2.6,p.T+3);x.fillStyle='#3fb950';x.fillText('RAM',p.L+4+s*5.2,p.T+3);
x.textBaseline='bottom';x.fillStyle='#6e7681';x.fillText('-12h',p.L+4,p.B-2);x.textAlign='right';x.fillText('now',p.R-4,p.B-2);
if(h.length<2){x.textAlign='center';x.textBaseline='middle';x.fillText('filling in · 1 point a minute',(p.L+p.R)/2,(p.T+p.B)/2)}x.restore()}
// ── 8.9: GPU FAN becomes the IRIS CORE. Outer scale ring = GPU load (lit segments; it turns, faster as load rises, full speed at 100 %).
// The iris = AI inference: shut when no brain is answering, opening wider the more requests are running. Fan % / rpm stay underneath.
const IRIS={a:0,rot:0,t:0,busy:0,par:0,loaded:0,at:0,pull:false};
function irisPull(){if(IRIS.pull||Date.now()-IRIS.at<3000)return;IRIS.pull=true;IRIS.at=Date.now();fetch('/command/busy').then(r=>r.json()).then(j=>{IRIS.busy=j.busy||0;IRIS.par=j.parallel||0;IRIS.loaded=j.loaded||0}).catch(()=>{}).finally(()=>IRIS.pull=false)}
function wIris(x,W,H,g,raw){irisPull();const now=performance.now(),dt=IRIS.t?Math.min(.1,(now-IRIS.t)/1000):0;IRIS.t=now;
const gp=N_().gpu||{},load=gp.util!=null?gp.util:0,lf=Math.min(1,Math.max(0,load/100));IRIS.rot+=dt*lf*1.4;
const want=IRIS.busy>0?Math.min(1,.45+.55*IRIS.busy/Math.max(1,IRIS.par||4)):0;IRIS.a+=(want-IRIS.a)*Math.min(1,dt*3);
const cx=W/2,cy=H*.58,R=Math.min(H*.4,W*.25),c=AMB,c2=NRED;x.save();
// scale ring: 32 lit/unlit segments, rotating
const n=32,lit=Math.round(lf*n);x.translate(cx,cy);x.rotate(IRIS.rot);
for(let i=0;i<n;i++){const a0=i/n*Math.PI*2+.03,a1=(i+1)/n*Math.PI*2-.03,on=i<lit;x.beginPath();x.arc(0,0,R,a0,a1);x.arc(0,0,R*.86,a1,a0,true);x.closePath();
x.fillStyle=on?(i/n>.9?'#ff3b1f':i/n>.75?'#ffc233':c):'rgba(46,220,255,.07)';x.shadowColor=c;x.shadowBlur=on?8:0;x.fill()}
x.shadowBlur=0;x.rotate(-IRIS.rot);
// inner dashed track turning the other way
x.rotate(-IRIS.rot*1.6);x.strokeStyle=hexA(c,.35);x.lineWidth=Math.max(1,R*.03);x.setLineDash([R*.06,R*.05]);x.beginPath();x.arc(0,0,R*.8,0,7);x.stroke();x.setLineDash([]);x.rotate(IRIS.rot*1.6);
// iris housing
const Ri=R*.74,ap=Ri*(.1+.78*IRIS.a);x.fillStyle='#05080d';x.beginPath();x.arc(0,0,Ri,0,7);x.fill();chromeRing(x,0,0,Ri,Math.max(1.5,R*.03));
// blades: 9 overlapping leaves around an aperture that opens and twists
const nb=9,tw=IRIS.a*1.1+IRIS.rot*.15;x.save();x.beginPath();x.arc(0,0,Ri*.97,0,7);x.clip();
for(let i=0;i<nb;i++){const a=i/nb*Math.PI*2+tw,px=Math.cos(a)*ap,py=Math.sin(a)*ap,ta=a+Math.PI/2+.35,ex=px+Math.cos(ta)*Ri*2,ey=py+Math.sin(ta)*Ri*2,a2=a+Math.PI*2/nb,qx=Math.cos(a2)*ap,qy=Math.sin(a2)*ap;
const gr=x.createLinearGradient(px,py,ex,ey);gr.addColorStop(0,hexA(c2,.55));gr.addColorStop(1,'rgba(10,16,28,.95)');x.fillStyle=gr;x.beginPath();x.moveTo(px,py);x.lineTo(ex,ey);x.lineTo(qx+Math.cos(ta+.7)*Ri*2,qy+Math.sin(ta+.7)*Ri*2);x.lineTo(qx,qy);x.closePath();x.fill();
x.strokeStyle=hexA(c,.55);x.lineWidth=1;x.beginPath();x.moveTo(px,py);x.lineTo(ex,ey);x.stroke()}x.restore();
// the opening: glows when the brains are working
if(IRIS.a>.02){const gl=x.createRadialGradient(0,0,0,0,0,ap);gl.addColorStop(0,hexA(c,.55));gl.addColorStop(1,hexA(c,.05));x.fillStyle=gl;x.beginPath();x.arc(0,0,ap*.98,0,7);x.fill()}
x.restore();
// core label
x.save();x.textAlign='center';x.textBaseline='middle';x.fillStyle=IRIS.a>.05?'#ffffff':hexA(c,.8);x.shadowColor=c;x.shadowBlur=IRIS.a>.05?10:4;
x.font=`bold ${Math.max(8,R*.12)}px ui-monospace,monospace`;x.fillText('MONOLITH CORE',cx,cy-R*.05);x.font=`${Math.max(7,R*.1)}px ui-monospace,monospace`;x.fillStyle=IRIS.busy?'#3fb950':'#8b949e';
x.fillText(IRIS.busy?'ACTIVE':IRIS.loaded?'READY':'ASLEEP',cx,cy+R*.13);x.restore();
// side captions, like the reference panel
const s=Math.max(8,H*.06),rpm=g.rpm?g.rpm():null;x.save();x.font=`bold ${s}px ui-monospace,monospace`;x.textBaseline='top';
x.textAlign='left';x.fillStyle=hexA(c,.75);x.fillText('SCALE RING · GPU LOAD',W*.03,H*.78);x.fillStyle='#e6edf3';x.fillText(Math.round(load)+'% · '+(lf>=.99?'full turn':'turning'),W*.03,H*.78+s*1.3);
x.textAlign='right';x.fillStyle=hexA(c,.75);x.fillText('IRIS · AI INFERENCE',W*.97,H*.78);x.fillStyle='#e6edf3';
x.fillText(IRIS.busy?'open · '+IRIS.busy+' running':IRIS.loaded?'closed · model idle':'closed · no brain loaded',W*.97,H*.78+s*1.3);
x.textAlign='left';x.textBaseline='top';x.fillStyle='#8b949e';x.fillText('FAN '+(raw==null?'—':raw.toFixed(0)+'%')+(rpm?' · '+Math.round(rpm)+' rpm':''),W*.03,H*.16);x.restore()}
function drawWidget(g,raw,raw2){const d=dialCanvas('gz-'+g.id,1);if(!d)return;const {x,W,H}=d,k=GZK[g.id],hi=g.hiF?g.hiF():g.hi;wHead(x,W,H,g.t.replace('  ',' '));
if(k==='ring'){let sub='';if(g.id==='vram'){const gp=N_().gpu;if(gp&&gp.total)sub=gb(gp.used*1048576)+' / '+gb(gp.total*1048576)}wRing(x,W,H,g,raw,hi,sub)}else if(k==='segbar'){let sub='';if(g.id==='swap'){const M=(G&&G.mem_now)||{};if(M.swap_total)sub=gb(M.swap||0)+' / '+gb(M.swap_total)}wSegbar(x,W,H,g,raw,hi,sub)}else if(k==='tl12')wTl12(x,W,H,g);else if(k==='iris')wIris(x,W,H,g,raw);else if(k==='line')wLine(x,W,H,g,raw);else if(k==='hist')wHist(x,W,H,g,raw,hi);else if(k==='mirror')wMirror(x,W,H,g);else if(k==='bars')wBars(x,W,H,g);else if(k==='fan')wFan(x,W,H,g,raw);else if(k==='thermo')wThermo(x,W,H,g,raw,hi);else if(k==='seg')wSeg(x,W,H,g,raw,hi);else if(k==='tach'){let sub='';if(g.id==='swap'){const M=(G&&G.mem_now)||{};if(M.swap_total)sub=gb(M.swap||0)+' / '+gb(M.swap_total)}else if(g.id==='vram'){const gp=N_().gpu;if(gp&&gp.total)sub=gb(gp.used*1048576)+' / '+gb(gp.total*1048576)}wTach(x,W,H,g,raw,hi,sub)}
else if(k==='pie'){let sub='';if(g.id==='swap'){const M=(G&&G.mem_now)||{};if(M.swap_total)sub=gb(M.swap||0)+' / '+gb(M.swap_total)}else{const gp=N_().gpu;if(gp&&gp.total)sub=gb(gp.used*1048576)+' / '+gb(gp.total*1048576)}wPie(x,W,H,g,raw,sub)}
else if(k==='bigspark')wBig(x,W,H,g,raw,true);else wBig(x,W,H,g,raw,false,g.id==='tcp'?'established':'')}

// ── 1.0.4: sports-car instrument cluster styling for the gauge area ──
// 1.0.7: written in the Neon Ice family, so the theme remap recolours the whole gauge panel for every theme
const AMB='#2edcff',NRED='#1a7dff';
const ZMAP=c=>c==='#f85149'?'#ff3b1f':c==='#ffd33d'?'#ffc233':c;
function chromeRing(x,cx,cy,R,w){const g=x.createLinearGradient(cx-R,cy-R,cx+R,cy+R);g.addColorStop(0,'#f2f5f8');g.addColorStop(.25,'#7b8490');g.addColorStop(.5,'#dfe4e9');g.addColorStop(.75,'#3a414a');g.addColorStop(1,'#c9ced4');
x.save();x.strokeStyle=g;x.lineWidth=w;x.beginPath();x.arc(cx,cy,R,0,7);x.stroke();x.restore()}
function clusterDial(x,cx,cy,r,g,hi,val,raw){const lab0=g.hiF?[0,.25,.5,.75,1].map(k=>String(Math.round(hi*k))):g.lab,n=lab0.length-1,tk=n*5;
x.save();
// cowl shadow + chrome bezel + black face
const cw=x.createRadialGradient(cx,cy+r*.08,r*1.0,cx,cy+r*.08,r*1.22);cw.addColorStop(0,'rgba(0,0,0,.85)');cw.addColorStop(1,'rgba(0,0,0,0)');x.fillStyle=cw;x.beginPath();x.arc(cx,cy+r*.08,r*1.22,0,7);x.fill();
const fc=x.createRadialGradient(cx,cy-r*.3,r*.1,cx,cy,r*1.05);fc.addColorStop(0,'#1b1e23');fc.addColorStop(1,'#040506');x.fillStyle=fc;x.beginPath();x.arc(cx,cy,r*1.04,0,7);x.fill();
chromeRing(x,cx,cy,r*1.06,Math.max(2,r*.06));
x.strokeStyle='rgba(0,0,0,.9)';x.lineWidth=1.5;x.beginPath();x.arc(cx,cy,r*1.025,0,7);x.stroke();
// warning / red zones as solid bands on the outer edge
for(const [f0,f1,c] of (g.z||[])){x.strokeStyle=hexA(ZMAP(c),.9);x.lineWidth=r*.075;x.beginPath();x.arc(cx,cy,r*.9,A0+(A1-A0)*f0,A0+(A1-A0)*f1);x.stroke()}
// ticks
x.lineCap='butt';for(let i=0;i<=tk;i++){const a=A0+(A1-A0)*i/tk,big=i%5===0,mid=!big&&i%5===2.5;const r0=big?r*.78:r*.86;
x.strokeStyle=big?'#f4f6f8':'rgba(200,206,212,.6)';x.lineWidth=big?Math.max(2,r*.035):Math.max(1,r*.014);x.beginPath();x.moveTo(cx+Math.cos(a)*r0,cy+Math.sin(a)*r0);x.lineTo(cx+Math.cos(a)*r*.95,cy+Math.sin(a)*r*.95);x.stroke()}
// numerals
x.fillStyle='#f4f6f8';x.textAlign='center';x.textBaseline='middle';x.font=`bold ${Math.max(9,r*.14)}px "DIN Alternate","Barlow Semi Condensed","Arial Narrow",ui-sans-serif,sans-serif`;
lab0.forEach((l,i)=>{const a=A0+(A1-A0)*i/n;x.fillText(l,cx+Math.cos(a)*r*.6,cy+Math.sin(a)*r*.6)});
// title, lit in amber
x.fillStyle=AMB;x.shadowColor=AMB;x.shadowBlur=6;x.font=`600 ${Math.max(9,r*.12)}px "Barlow Semi Condensed","Arial Narrow",ui-sans-serif,sans-serif`;x.fillText(g.t.toUpperCase(),cx,cy-r*.27);x.shadowBlur=0;
// LCD readout window
const lw=r*.62,lh=r*.26,ly=cy+r*.53;x.fillStyle='#04080e';x.strokeStyle='rgba(46,220,255,.35)';x.lineWidth=1;x.beginPath();x.roundRect?x.roundRect(cx-lw/2,ly,lw,lh,r*.05):x.rect(cx-lw/2,ly,lw,lh);x.fill();x.stroke();
let col=AMB;const fr=gzFrac(g,val,hi);for(const [f0,f1,c] of (g.z||[]))if(fr>=f0)col=ZMAP(c);
x.fillStyle=raw==null?'#30415a':col;x.shadowColor=col;x.shadowBlur=raw==null?0:10;fitText(x,raw==null?'—':g.f(val),cx,ly+lh/2+1,lw*.9,Math.max(10,lh*.72),true);x.shadowBlur=0;
// needle: orange-red, tapered, with chrome cap
const a=A0+(A1-A0)*fr;x.translate(cx,cy);x.rotate(a);x.fillStyle='rgba(0,0,0,.6)';x.beginPath();x.moveTo(-r*.2,r*.05);x.lineTo(r*.9,r*.02);x.lineTo(-r*.2,r*.09);x.fill();
x.shadowColor=NRED;x.shadowBlur=12;const ng=x.createLinearGradient(-r*.2,0,r*.9,0);ng.addColorStop(0,'#063c84');ng.addColorStop(.3,NRED);ng.addColorStop(1,'#8abdff');x.fillStyle=ng;
x.beginPath();x.moveTo(-r*.2,-r*.032);x.lineTo(r*.9,-r*.008);x.lineTo(r*.9,r*.008);x.lineTo(-r*.2,r*.032);x.closePath();x.fill();x.shadowBlur=0;x.setTransform(x.getTransform());x.restore();
x.save();const hb=x.createRadialGradient(cx-r*.03,cy-r*.03,1,cx,cy,r*.13);hb.addColorStop(0,'#3a3f46');hb.addColorStop(1,'#050607');x.fillStyle=hb;x.beginPath();x.arc(cx,cy,r*.12,0,7);x.fill();chromeRing(x,cx,cy,r*.12,Math.max(1.5,r*.025));
// glass glare
const gl=x.createLinearGradient(cx,cy-r,cx,cy);gl.addColorStop(0,'rgba(255,255,255,.07)');gl.addColorStop(1,'rgba(255,255,255,0)');x.fillStyle=gl;x.beginPath();x.ellipse(cx-r*.1,cy-r*.45,r*.85,r*.5,-.25,Math.PI,0);x.fill();x.restore()}
function clusterTheme(g){const o=Object.create(g);o.col=AMB;o.col2=NRED;o.z=(g.z||[]).map(([a,b,c])=>[a,b,ZMAP(c)]);return o}

function gzInit(){const el=document.getElementById('gzgrid');if(!el||el.childElementCount)return;el.innerHTML=GZ.map(g=>`<div class="gz${g.id==='gFan'?' w2':g.id==='t12'?' w3':''}" title="${g.t}"><canvas id="gz-${g.id}"></canvas></div>`).join('')}
function gzFrac(g,v,hi){if(v==null||!isFinite(v))return 0;if(g.log){const L=Math.log10(Math.max(v,g.lo));return Math.min(1,Math.max(0,(L-Math.log10(g.lo))/(Math.log10(hi)-Math.log10(g.lo))))}return Math.min(1,Math.max(0,(v-g.lo)/(hi-g.lo)))}
function drawGauges(){gzInit();DTX=1.4;try{for(const g of GZ){if(GZK[g.id]&&GZK[g.id]!=='gauge'){let r1=null,r2=null;try{r1=g.v();r2=g.v2?g.v2():null}catch(e){}if(r1!=null&&!isFinite(r1))r1=null;if(r2!=null&&!isFinite(r2))r2=null;gzSample(g,r1,r2);try{drawWidget(clusterTheme(g),r1,r2)}catch(e){console.warn('widget',g.id,e)}continue}const d=dialCanvas('gz-'+g.id,1);if(!d)continue;const {x,r,cx,cy}=d;const hi=g.hiF?g.hiF():g.hi;let raw=null;try{raw=g.v()}catch(e){}if(raw!=null&&isFinite(raw))g.cur=g.cur==null?raw:g.cur+(raw-g.cur)*.18;else raw=null;clusterDial(x,cx,cy,r,g,hi,g.cur,raw)}}finally{DTX=1}}
setInterval(async()=>{if(CUR!=='dash')return;try{window.NERDD=await fetch('/nerd').then(r=>r.json())}catch(e){}},1000);

const THEMES=/*MONO_THEMES*/[],THEME=/*MONO_THEME*/'neon';
function themeOpen(){document.getElementById('themelist').innerHTML=THEMES.map(t=>`<div style="cursor:pointer;${t.id===THEME?'outline:2px solid '+t.sw[2]+';':''}background:${t.sw[0]}" onclick="themeSet('${t.id}')">
<span style="display:flex;height:2.4em;border-radius:calc(6px*var(--rk,1));overflow:hidden;margin-bottom:.5em;border:var(--bw,1px) solid ${t.sw[1]}">${t.sw.map((c,i)=>`<i style="flex:${i<2?2:1};background:${c}"></i>`).join('')}</span>
<b style="color:${t.sw[2]}">${esc(t.label)}${t.id===THEME?' ✓':''}</b><p>${esc(t.desc)}</p></div>`).join('');document.getElementById('themem').classList.add('open')}
function themeSet(n){document.cookie='mono-theme='+n+';path=/;max-age=31536000;SameSite=Lax';location.reload()}
// ---- floating music player: bottom-right by default, drag by the grip, remembered across reboots
(function(){const KEY='mono-mini-pos',M=8;let pos=null;try{pos=JSON.parse(localStorage.getItem(KEY)||'null')}catch(e){}
function el(){return document.getElementById('mini')}
function size(m){return [m.offsetWidth,m.offsetHeight]}  // its resting size, whatever the animation is doing
function place(){const m=el();if(!m)return;if(m.parentNode!==document.body)document.body.appendChild(m);
 const [w,h]=size(m);let x,y;if(pos){x=pos.rx*(innerWidth-w);y=pos.ry*(innerHeight-h)}else{x=innerWidth-w-12;y=innerHeight-h-10}
 x=Math.max(M,Math.min(innerWidth-w-M,x));y=Math.max(M,Math.min(innerHeight-h-M,y));m.style.left=x+'px';m.style.top=y+'px';m.classList.add('placed')}
function ring(m){const r=m.getBoundingClientRect(),d=document.createElement('div');d.className='mini-ring';Object.assign(d.style,{left:r.left+'px',top:r.top+'px',width:r.width+'px',height:r.height+'px'});document.body.appendChild(d);setTimeout(()=>d.remove(),700)}
function start(ev){const m=el();if(!m||ev.button>0)return;ev.preventDefault();const g=ev.currentTarget;g.setPointerCapture(ev.pointerId);
 const ox=ev.clientX-parseFloat(m.style.left),oy=ev.clientY-parseFloat(m.style.top);let lx=ev.clientX,vx=0;m.classList.remove('land');m.classList.add('drag');
 function mv(e){const [w,h]=size(m);vx=vx*.7+(e.clientX-lx)*.3;lx=e.clientX;
  m.style.left=Math.max(M,Math.min(innerWidth-w-M,e.clientX-ox))+'px';m.style.top=Math.max(M,Math.min(innerHeight-h-M,e.clientY-oy))+'px';
  m.style.setProperty('--tilt',Math.max(-6,Math.min(6,vx*.6))+'deg')}
 function up(){g.removeEventListener('pointermove',mv);g.removeEventListener('pointerup',up);g.removeEventListener('pointercancel',up);
  m.classList.remove('drag');m.style.setProperty('--tilt','0deg');void m.offsetWidth;m.classList.add('land');setTimeout(()=>m.classList.remove('land'),520);
  const [w,h]=size(m);pos={rx:Math.max(0,Math.min(1,parseFloat(m.style.left)/Math.max(1,innerWidth-w))),ry:Math.max(0,Math.min(1,parseFloat(m.style.top)/Math.max(1,innerHeight-h)))};
  try{localStorage.setItem(KEY,JSON.stringify(pos))}catch(e){}setTimeout(()=>ring(m),60)}
 g.addEventListener('pointermove',mv);g.addEventListener('pointerup',up);g.addEventListener('pointercancel',up)}
function reset(){pos=null;try{localStorage.removeItem(KEY)}catch(e){}const m=el();m.classList.add('land');place();setTimeout(()=>{m.classList.remove('land');ring(m)},60)}
function init(){const g=document.getElementById('mgrip');if(!g)return;g.addEventListener('pointerdown',start);const eq=document.getElementById('mu-eqc');if(eq)eq.addEventListener('pointerdown',start);
 el().addEventListener('dblclick',e=>{if(e.target.closest('button'))return;e.preventDefault();tab('music')});
 setInterval(()=>{const m=el(),t=document.getElementById('mu-t'),u=document.getElementById('mu-s');if(m&&t)m.title=(t.textContent||'')+(u&&u.textContent?' · '+u.textContent:'')},2000);place();
 addEventListener('resize',place);new MutationObserver(()=>{const m=el();if(m&&m.parentNode!==document.body)place()}).observe(document.body,{childList:true,subtree:true})}
document.readyState==='loading'?document.addEventListener('DOMContentLoaded',init):init();setTimeout(place,1500)})();
// ---- neural core boot screen: shown over the chat while the brain loads its model
var NB=(function(){const R={st:null,shownFor:null,hidden:false,raf:0,p:0,shown:0,pts:null,syn:null,pulses:[],t0:0,log:[],last:'',stage:-1};
const STAGES=[[0,'INITIALIZING NEURAL LATTICE'],[.08,'MAPPING WEIGHT TENSORS'],[.25,'STREAMING CORTEX SHARDS'],[.45,'ROUTING EXPERT CLUSTERS'],[.62,'BINDING ATTENTION HEADS'],[.78,'CALIBRATING KV MEMORY'],[.9,'WARMING SYNAPTIC CACHE'],[.97,'HANDSHAKE // AWAITING CORE']];
const LOGS=['alloc tensor block 0x%h','map shard %n of weights','expert[%n] -> system RAM','attn.head[%n] bound','kv cache q8_0 slab %n','mtp draft head linked','rope freq table ok','layer %l/40 resident','cuda graph %h captured','synapse cluster %n online','gate tensor %h verified','vocab embed %n mapped'];
function el(i){return document.getElementById(i)}
function rnd(a,b){return a+Math.random()*(b-a)}
function build(){const P=[];const N=2600;
 for(let i=0;i<N;i++){let x,y,z,part=Math.random();
  if(part<.86){let d;do{d=[rnd(-1,1),rnd(-1,1),rnd(-1,1)]}while(Math.hypot(...d)>1||Math.hypot(...d)<.2);const L=Math.hypot(...d);d=d.map(v=>v/L);
   if(Math.abs(d[0])<.06)d[0]=.06*Math.sign(d[0]||1);const fold=1+.07*Math.sin(11*d[1]+4*d[2])*Math.sin(9*d[0]+3*d[2])+.04*Math.sin(23*d[2]);
   x=d[0]*.86*fold+Math.sign(d[0])*.05;y=d[1]*.74*fold;z=d[2]*1.12*fold;if(y<-.42)y=-.42+(y+.42)*.35}
  else if(part<.97){const a=rnd(0,6.283),b=rnd(-1,1),r=Math.sqrt(1-b*b);x=r*Math.cos(a)*.45;y=b*.2-.5;z=r*Math.sin(a)*.3-.7}
  else{x=rnd(-.08,.08);y=rnd(-.95,-.45);z=rnd(-.35,-.2)}
  const a=rnd(0,6.283),b=rnd(-1,1),r=rnd(2.2,4.5),q=Math.sqrt(1-b*b);
  P.push({tx:x,ty:y,tz:z,x:q*Math.cos(a)*r,y:b*r,z:q*Math.sin(a)*r,th:Math.pow(Math.random(),.9),hue:Math.random()})}
 const S=[];for(let k=0;k<900;k++){const i=(Math.random()*N)|0;let best=-1,bd=1e9;for(let t=0;t<24;t++){const j=(Math.random()*N)|0;if(j===i)continue;const a=P[i],b=P[j],d=(a.tx-b.tx)**2+(a.ty-b.ty)**2+(a.tz-b.tz)**2;if(d<bd){bd=d;best=j}}if(best>=0&&bd<.06)S.push([i,best])}
 R.pts=P;R.syn=S}
function frame(t){const c=el('nb-c');if(!c||!el('nboot').classList.contains('on')){R.raf=0;return}
 const W=c.clientWidth,H=c.clientHeight,dpr=Math.min(2,devicePixelRatio||1);if(c.width!==W*dpr||c.height!==H*dpr){c.width=W*dpr;c.height=H*dpr}
 const g=c.getContext('2d');g.setTransform(dpr,0,0,dpr,0,0);g.fillStyle='rgba(5,6,10,.42)';g.fillRect(0,0,W,H);
 // perspective grid floor
 const hz=H*.72;g.strokeStyle='rgba(0,240,255,.10)';g.lineWidth=1;g.beginPath();for(let i=-14;i<=14;i++){g.moveTo(W/2+i*18,hz);g.lineTo(W/2+i*W*.16,H)}
 const sh=(t/40)%40;for(let k=0;k<10;k++){const yy=hz+Math.pow((k*40+sh)/400,2)*(H-hz);g.moveTo(0,yy);g.lineTo(W,yy)}g.stroke();
 R.shown+=(R.p-R.shown)*.04;const P=R.pts,ang=t/5200,ca=Math.cos(ang),sa=Math.sin(ang),tilt=.32+.06*Math.sin(t/3100),ct=Math.cos(tilt),st=Math.sin(tilt);
 const sc=Math.min(W,H)*.34,cx=W/2,cy=H*.45,down=R.st&&R.st.state==='down';
 const proj=new Array(P.length);
 for(let i=0;i<P.length;i++){const p=P[i],on=R.shown>=p.th,k=on?.075:.012,jit=on?0:.004;
  p.x+=((on?p.tx:p.x*1.0004)-p.x)*k+rnd(-jit,jit);p.y+=((on?p.ty:p.y)-p.y)*k+rnd(-jit,jit);p.z+=((on?p.tz:p.z)-p.z)*k;
  let x=p.x*ca+p.z*sa,z=-p.x*sa+p.z*ca,y=p.y;const y2=y*ct-z*st,z2=y*st+z*ct;const f=3.2/(3.2+z2);
  const gx=p.tx*ca+p.tz*sa,gz=-p.tx*sa+p.tz*ca,gy2=p.ty*ct-gz*st,gz2=p.ty*st+gz*ct,gf=3.2/(3.2+gz2);
  proj[i]=[cx+x*sc*f,cy-y2*sc*f,z2,on,cx+gx*sc*gf,cy-gy2*sc*gf]}
 // hologram of the finished brain, so the shape is there from the first second
 g.fillStyle=down?'rgba(255,42,109,.10)':'rgba(0,240,255,.11)';for(let i=0;i<P.length;i+=2){const q=proj[i];if(!q[3])g.fillRect(q[4],q[5],1,1)}
 g.globalCompositeOperation='lighter';
 // synapses
 g.lineWidth=.6;for(const [a,b] of R.syn){const A=proj[a],B=proj[b];if(!A[3]||!B[3])continue;const al=.05+.12*(1-(A[2]+1.3)/2.6);g.strokeStyle=down?`rgba(255,42,109,${al})`:`rgba(0,240,255,${al})`;g.beginPath();g.moveTo(A[0],A[1]);g.lineTo(B[0],B[1]);g.stroke()}
 // firing pulses
 if(Math.random()<.5&&R.syn.length){const s=R.syn[(Math.random()*R.syn.length)|0];if(proj[s[0]][3]&&proj[s[1]][3])R.pulses.push({s,u:0,v:rnd(.03,.07),c:Math.random()<.25?'#f3e600':(Math.random()<.5?'#ff2a6d':'#ffffff')})}
 R.pulses=R.pulses.filter(q=>{q.u+=q.v;if(q.u>1)return false;const A=proj[q.s[0]],B=proj[q.s[1]];const x=A[0]+(B[0]-A[0])*q.u,y=A[1]+(B[1]-A[1])*q.u;g.fillStyle=q.c;g.shadowColor=q.c;g.shadowBlur=10;g.fillRect(x-1.5,y-1.5,3,3);g.shadowBlur=0;return true});
 // neurons
 for(let i=0;i<P.length;i++){const q=proj[i],d=(q[2]+1.3)/2.6,on=q[3];const s=on?2.6-d*1.5:1.3;
  if(down)g.fillStyle=`rgba(255,${40+80*(1-d)|0},${90+40*(1-d)|0},${on?.9-d*.5:.35})`;
  else if(on){const h=P[i].hue;g.fillStyle=h<.08?`rgba(243,230,0,${.95-d*.4})`:`rgba(${(255*d)|0},${(240-200*d)|0},${(255-40*d)|0},${.95-d*.55})`}else g.fillStyle='rgba(255,42,109,.35)';
  g.fillRect(q[0]-s/2,q[1]-s/2,s,s);if(on&&d<.35&&P[i].hue<.25){g.fillStyle='rgba(0,240,255,.10)';g.fillRect(q[0]-3,q[1]-3,6,6)}}
 g.globalCompositeOperation='source-over';
 // scan sweep through the brain
 const sy=cy-sc+((t/9)%(sc*2));g.fillStyle='rgba(243,230,0,.05)';g.fillRect(cx-sc*1.3,sy,sc*2.6,2);
 R.raf=requestAnimationFrame(frame)}
function hud(){const s=R.st;if(!s)return;const down=s.state==='down',el_=el('nboot');el_.classList.toggle('down',down);
 if(!R.first)R.first=Date.now();const exp=Math.max(10,s.expect||90),e=s.elapsed!=null?s.elapsed:(Date.now()-R.first)/1000;let p=down?Math.min(.12,e/exp):1-Math.exp(-2.3*e/exp);p=Math.min(.97,p);R.p=Math.max(R.p,p);
 const pct=Math.round(R.p*100);el('nb-pct').textContent=String(pct).padStart(2,'0');el('nb-fill').style.width=pct+'%';el('nb-tick').style.left=pct+'%';
 el('nb-seg').innerHTML=Array.from({length:24},(_,i)=>`<i class="${i<pct/100*24?'on':''}"></i>`).join('');
 let st=0;STAGES.forEach((x,i)=>{if(R.p>=x[0])st=i});el('nb-stage').textContent=down?'CORE OFFLINE // RESTARTING':STAGES[st][1];
 const m=Math.floor(e/60),sec=Math.floor(e%60);el('nb-clock').textContent='T+'+String(m).padStart(2,'0')+':'+String(sec).padStart(2,'0');
 const left=Math.max(0,exp-e);el('nb-eta').textContent=down?'':(s.learned?'ETA ~'+Math.ceil(left)+'s':'FIRST SYNC // LEARNING LOAD TIME');
 el('nb-info').innerHTML=[['CORE',s.alias],['WEIGHTS',s.model],['MASS',s.size_gb?s.size_gb+' GB':'?'],['CONTEXT',s.ctx+' tok'],['SILICON',s.gpu||'?'],['EXPERTS',s.experts_in_ram?'SYSTEM RAM':'VRAM'],['DRAFT',s.mtp?'MTP ONLINE':'OFF'],['AVG SYNC',s.learned?s.expect+'s':'—']].map(([k,v])=>`${k.padEnd(9,'.')} <b>${esc(String(v))}</b>`).join('<br>');
 if(st!==R.stage){R.stage=st;addLog('» '+STAGES[st][1].toLowerCase())}}
function addLog(t){R.log.unshift(t);R.log=R.log.slice(0,14);el('nb-log').innerHTML=R.log.map((x,i)=>`<div class="${i===0?'new':''}">${esc(x)}</div>`).join('')}
function chatter(){if(!el('nboot').classList.contains('on'))return;const f=LOGS[(Math.random()*LOGS.length)|0];addLog(f.replace('%h','0x'+((Math.random()*0xffffff)|0).toString(16).padStart(6,'0')).replace('%n',String((Math.random()*256)|0)).replace('%l',String(1+((Math.random()*40)|0))));setTimeout(chatter,rnd(260,900))}
function glitch(){const t=el('nb-title');if(!t||!el('nboot').classList.contains('on'))return;t.classList.add('gl');setTimeout(()=>t.classList.remove('gl'),rnd(80,240));setTimeout(glitch,rnd(900,3200))}
function show(){R.hidden=false;const b=el('nboot');if(b.classList.contains('on'))return;if(!R.pts)build();b.classList.remove('out');b.classList.add('on');R.t0=performance.now();hud();if(!R.raf)R.raf=requestAnimationFrame(frame);chatter();glitch()}
function done(){const b=el('nboot');if(!b.classList.contains('on'))return;R.p=1;R.shown=1;el('nb-pct').textContent='100';el('nb-fill').style.width='100%';el('nb-tick').style.left='100%';el('nb-stage').textContent='LINK ESTABLISHED';
 b.classList.add('out');R.first=0;setTimeout(()=>{b.classList.remove('on','out');R.p=0;R.shown=0;R.pts=null;R.log=[];R.stage=-1;const f=document.getElementById('f-ai');if(f&&f.src)f.src=f.src},1150)}
function hide(){R.hidden=true;el('nboot').classList.remove('on')}
async function poll(){let s=null;try{s=await fetch('/brain/state').then(r=>r.json())}catch(e){}
 if(s){R.st=s;const busy=s.state!=='ok';el('nb-chip').classList.toggle('on',busy);if(busy){el('nb-chipv').textContent=s.state==='down'?'OFFLINE':Math.round(Math.max(R.p,.01)*100)+'%';if(CUR==='ai'&&!R.hidden)show();hud()}
  else{R.hidden=false;done()}}
 setTimeout(poll,s&&s.state!=='ok'?1500:8000)}
setTimeout(poll,1200);return {show,hide,poll}})();
// ---- bottom menu auto-hide (10 s unused -> neon line; hover the line to bring the menu back)
(function(){const IDLE=10000;let t=0,line=null,state='shown';
function dock(){return document.getElementById('mono-dock')}
function mkLine(){if(line)return line;line=document.createElement('div');line.id='dk-line';line.title='mouse over to open the menu';
 line.innerHTML='<div class=cue>▲ MENU ▲</div><div class=bar></div>';document.body.appendChild(line);
 line.addEventListener('mouseenter',show);line.addEventListener('click',show);return line}
function size(){const d=dock();if(d&&line){const w=d.getBoundingClientRect().width;if(w>40)line.style.width=Math.round(Math.max(220,w*.42))+'px'}}
function arm(){clearTimeout(t);t=setTimeout(hide,IDLE)}
function hide(){const d=dock();if(!d||state!=='shown')return;if(d.matches(':hover')||d.contains(document.activeElement)){arm();return}
 mkLine();size();state='going';d.classList.remove('dk-back');d.classList.add('dk-going');
 setTimeout(()=>{if(state!=='going')return;line.classList.add('on')},700);
 setTimeout(()=>{if(state!=='going')return;d.classList.remove('dk-going');d.classList.add('dk-gone');state='gone'},1150)}
function show(){const d=dock();if(!d||state==='shown')return;state='shown';if(line)line.classList.remove('on');
 d.classList.remove('dk-going','dk-gone');void d.offsetWidth;d.classList.add('dk-back');setTimeout(()=>d.classList.remove('dk-back'),600);arm()}
function hook(){const d=dock();if(!d||d.dataset.ah)return;d.dataset.ah='1';
 for(const ev of ['mousemove','mouseenter','pointerdown','wheel','focusin'])d.addEventListener(ev,()=>{if(state==='shown')arm()},{passive:true});
 d.addEventListener('mouseleave',arm);arm()}
// number keys (the menu's shortcuts) bring it back too
addEventListener('keydown',e=>{if(/^[1-9]$/.test(e.key)&&!/INPUT|TEXTAREA|SELECT/.test((document.activeElement||{}).tagName||'')){show()}});
addEventListener('resize',size);
new MutationObserver(hook).observe(document.body,{childList:true});setTimeout(hook,1500);hook()})();
var UPST=null,UPPOLL=0;
async function upLoad(){try{const d=await fetch('/update/status').then(r=>r.json());UPST=d;
document.getElementById('relb').classList.toggle('upd',d.state==='available');
document.getElementById('up-msg').textContent=d.message||'';document.getElementById('up-night').checked=d.nightly!==false;document.getElementById('up-at').textContent='('+(d.at_time||'06:47')+')';
document.getElementById('up-go').style.display=d.state==='available'?'inline-block':'none';
const c=(d.commits||[]);document.getElementById('up-list').innerHTML=(d.state==='available'&&c.length?'<b style="color:#e6edf3;letter-spacing:0">What\'s new:</b><ul>'+c.slice(0,12).map(x=>'<li>'+esc(x.title)+' <span class=g>('+esc(x.date)+')</span></li>').join('')+'</ul>':'')+(d.needs_install?'<div class=bad>The last update changed installer settings: run <code>./install.sh</code> once from your MONOLITH folder.</div>':'')+(d.checked?'<div>Last checked '+new Date(d.checked*1000).toLocaleString()+'</div>':'');
if(d.state==='updating'){clearTimeout(UPPOLL);UPPOLL=setTimeout(upLoad,3000)}}catch(e){if(UPST&&UPST.state==='updating'){clearTimeout(UPPOLL);UPPOLL=setTimeout(upLoad,3000)}}}
async function upCheck(){document.getElementById('up-msg').textContent='checking GitHub…';const r=await fetch('/update/check',{method:'POST',headers:{'X-Mono':'1','Content-Type':'application/json'},body:'{}'}).then(r=>r.json()).catch(()=>({}));if(r.msg)toast(r.msg);upLoad()}
async function upApply(){if(!confirm('Update MONOLITH now? The dashboard restarts for a moment. If the new version does not come up, MONOLITH rolls back by itself.'))return;
const r=await fetch('/update/apply',{method:'POST',headers:{'X-Mono':'1','Content-Type':'application/json'},body:'{}'}).then(r=>r.json()).catch(()=>({msg:'started'}));toast(r.msg||'updating…');
const was=(UPST||{}).live_version;let n=0;const t=setInterval(async()=>{n++;try{const d=await fetch('/update/status').then(r=>r.json());if(d.state!=='updating'&&n>3){clearInterval(t);if(d.state==='current'){toast(d.message);setTimeout(()=>location.reload(),1500)}else{toast(d.message);upLoad()}}}catch(e){}if(n>200)clearInterval(t)},3000)}
async function upSet(on){await fetch('/update/settings',{method:'POST',headers:{'X-Mono':'1','Content-Type':'application/json'},body:JSON.stringify({nightly:on})});toast(on?'MONOLITH updates itself every night':'Nightly updates off. Use Check for updates.')}
setTimeout(upLoad,4000);setInterval(upLoad,600000);
function aboutOpen(){upLoad();const m=document.getElementById('aboutm');document.getElementById('about-ver').textContent=(document.getElementById('logo').title||'').split('·').slice(0,3).join('·');m.classList.add('open')}
document.addEventListener('keydown',e=>{if(e.key==='Escape'){document.getElementById('aboutm').classList.remove('open');document.getElementById('themem').classList.remove('open')}});
var MU={ctx:null,voiceCapture:false,st:null,queue:[],qi:-1,hist:[],title:'',sub:'',vol:+(localStorage.getItem('mu-vol')||.7),stations:[],info:{},lists:{},mtab:localStorage.getItem('mu-mtab')||'synth',
paused:false,playId:0,retryTimer:null,lastPlayAt:Number(localStorage.getItem('mu-last-play-at'))||0,
sel:localStorage.getItem('mu-st')||'gen',eqp:localStorage.getItem('mu-eq')||'chill',gains:null,favs:new Set(),wantOn:localStorage.getItem('mu-on')==='1'};
const EQF=[60,250,1000,4000,12000],EQN=['60','250','1k','4k','12k'];
const EQP={flat:[0,0,0,0,0],chill:[3,1,-1,1,2],bass:[7,3,0,-1,0],vocal:[-2,0,3,2,0],night:[2,1,0,-3,-6],bright:[-1,0,1,3,5]};
try{MU.gains=JSON.parse(localStorage.getItem('mu-gains')||'null')}catch(e){}
function muInit(){if(MU.ctx)return true;const C=window.AudioContext||window.webkitAudioContext;if(!C){toast('this browser has no Web Audio');return false}
const ctx=MU.ctx=new C();MU.in=ctx.createGain();let n=MU.in;
MU.eq=EQF.map((f,i)=>{const b=ctx.createBiquadFilter();b.type=i===0?'lowshelf':i===4?'highshelf':'peaking';b.frequency.value=f;b.Q.value=.9;n.connect(b);n=b;return b});
const comp=ctx.createDynamicsCompressor();comp.threshold.value=-14;comp.ratio.value=3;comp.attack.value=.01;comp.release.value=.2;n.connect(comp);
MU.out=ctx.createGain();MU.out.gain.value=MU.muted?0:MU.vol;comp.connect(MU.out);
// Both the synth and the song player use this output. Preserve the user's volume while the mic is held.
MU.voiceGain=ctx.createGain();MU.voiceGain.gain.value=MU.voiceCapture?0:1;MU.out.connect(MU.voiceGain);
MU.an=ctx.createAnalyser();MU.an.fftSize=256;MU.an.smoothingTimeConstant=.78;MU.voiceGain.connect(MU.an);MU.an.connect(ctx.destination);
MU.el=document.getElementById('mu-audio');MU.src=ctx.createMediaElementSource(MU.el);MU.src.connect(MU.in);
MU.el.addEventListener('ended',()=>{if(!MU.paused&&MU.st!=='gen'&&MU.el.ended){muStep(1,MU.playId);muLoadStations()}});
MU.el.addEventListener('error',()=>{if(!MU.paused&&MU.st&&MU.st!=='gen'&&MU.el.error)muFail()});
MU.el.addEventListener('playing',()=>{MU.errs=0;muUI()});MU.el.addEventListener('pause',()=>muUI());
['waiting','stalled','canplay','loadstart'].forEach(ev=>MU.el.addEventListener(ev,()=>muUI()));
MU.gen=new GenSynth(ctx,MU.in);MU.gen.onsong=s=>{if(MU.st==='gen'){MU.title='🤖 '+s.title;MU.tt=s.title;MU.sub=`MONOLITH Synth · ${s.bpm} BPM · seed ${s.seed}`;muUI();muMeta()}};
muEqSet(MU.gains||EQP[MU.eqp]||EQP.flat,true);
if('mediaSession' in navigator){for(const [a,f] of [['play',()=>muResume()],['pause',()=>muPause()],['nexttrack',()=>muNext()],['previoustrack',()=>muPrev()]])try{navigator.mediaSession.setActionHandler(a,f)}catch(e){}}
return true}
function muEqSet(g,quiet){MU.gains=g.slice();(MU.eq||[]).forEach((b,i)=>b.gain.value=g[i]);try{localStorage.setItem('mu-gains',JSON.stringify(g))}catch(e){}if(!quiet)muRenderEq()}
function muPreset(p){MU.eqp=p;try{localStorage.setItem('mu-eq',p)}catch(e){}muEqSet(EQP[p]);toast('EQ: '+p)}
function muVol(v){MU.vol=v;if(MU.out)MU.out.gain.value=MU.paused||MU.muted?0:v;try{localStorage.setItem('mu-vol',v)}catch(e){}}
function muVoiceCapture(active){
    active=!!active;
    if(MU.voiceCapture===active)return;
    MU.voiceCapture=active;
    if(!MU.voiceGain)return;
    const gain=MU.voiceGain.gain, now=MU.ctx.currentTime;
    gain.cancelScheduledValues(now);
    gain.setTargetAtTime(active ? 0 : 1, now, active ? 0.004 : 0.035);
}
function muOn(){return !MU.paused&&MU.ctx&&MU.ctx.state==='running'&&(MU.st==='gen'?MU.gen.on:!MU.el.paused)}
function muBeginPlay(at=Date.now()){
    if(at!=null)MU.localStarted=Math.max(MU.localStarted||0,at);
    clearTimeout(MU.retryTimer);
    MU.paused=false;
    MU.wantOn=false;
    if(at!=null){
        MU.lastPlayAt=Math.max(MU.lastPlayAt,at);
        try{
            if(MU.lastPlayAt>=Number(localStorage.getItem('mu-last-play-at'))){
                localStorage.setItem('mu-last-play-at',String(MU.lastPlayAt));
                localStorage.setItem('mu-on','1');
            }
        }catch(e){}
    }
    return ++MU.playId;
}
function muPause(wakeAt=0,persist=true){
    ++MU.playId;
    clearTimeout(MU.retryTimer);
    MU.paused=true;
    MU.wantOn=false;
    try{
        if(persist&&(!wakeAt||Number(localStorage.getItem('mu-last-play-at'))<=wakeAt))localStorage.setItem('mu-on','0');
    }catch(e){}
    if(MU.ctx){
        MU.out.gain.value=0;
        MU.el.pause();
        MU.gen.stop();
        MU.ctx.suspend().catch(()=>{});
    }
    muUI();
}
async function muReady(id){
    if(id!==MU.playId||!muInit())return false;
    await MU.ctx.resume();
    if(id!==MU.playId)return false;
    MU.out.gain.value=MU.muted?0:MU.vol;
    return true;
}
async function muResume(at=Date.now()){
    const playing=muOn(),id=muBeginPlay(at);
    if(playing)return;
    if(!MU.st)return muStartStation(MU.sel||'gen',null,id);
    if(!await muReady(id)||id!==MU.playId)return;
    if(MU.st==='gen')MU.gen.start();else MU.el.play().catch(()=>{});
    muUI();
}
function muMute(on){MU.muted=on===undefined?!MU.muted:!!on;try{localStorage.setItem('mu-muted',MU.muted?'1':'')}catch(e){}
 if(MU.out)MU.out.gain.value=MU.paused||MU.muted?0:MU.vol;if(MU.el)MU.el.muted=MU.muted;const b=document.getElementById('mu-mute');if(b){b.textContent=MU.muted?'🔇':'🔊';b.classList.toggle('on',MU.muted);b.title=MU.muted?'unmute':'mute'}}
setTimeout(()=>{try{if(localStorage.getItem('mu-muted'))muMute(true)}catch(e){}},500);
async function muToggle(){if(muOn())muPause();else await muResume()}
async function muList(id){if(MU.lists[id]&&id!=='mine')return MU.lists[id];const l=await fetch('/music/list?st='+id).then(r=>r.json()).catch(()=>[]);MU.lists[id]=l;return l}
function shuffle(a){a=a.slice();for(let i=a.length-1;i>0;i--){const j=Math.floor(Math.random()*(i+1));[a[i],a[j]]=[a[j],a[i]]}return a}
function muPlayStation(id,startTid=null,at=Date.now()){return muStartStation(id,startTid,muBeginPlay(at))}
async function muStartStation(id,startTid,request){
if(!await muReady(request))return;
const l=id==='gen'?null:await muList(id);
if(request!==MU.playId)return;
if(l&&!l.length){toast('this station is still loading its free-music list — try MONOLITH Synth meanwhile');return}
MU.st=id;MU.sel=id;MU.offline=false;MU.errs=0;try{localStorage.setItem('mu-st',id)}catch(e){}
if(id==='gen'){MU.el.pause();MU.gen.bus.gain.value=.8;MU.gen.start();if(MU.gen.s)MU.gen.onsong(MU.gen.s);muUI();muRenderStations();return}
MU.gen.bus.gain.value=0;MU.gen.stop();
let q=shuffle(l);if(startTid){const i=q.findIndex(t=>t.tid===startTid);if(i>0){const [t]=q.splice(i,1);q.unshift(t)}}
MU.queue=q;MU.qi=-1;MU.hist=[];muPlayIdx(0);muRenderStations()}
function muPlayIdx(i){if(MU.paused||!MU.queue.length)return;clearTimeout(MU.retryTimer);if(i>=MU.queue.length){
const previous=MU.queue[MU.qi]?.tid;MU.queue=shuffle(MU.queue);i=0;
if(MU.queue.length>1&&MU.queue[0].tid===previous){const different=MU.queue.findIndex(t=>t.tid!==previous);
if(different>0)[MU.queue[0],MU.queue[different]]=[MU.queue[different],MU.queue[0]];}}if(i<0)i=0;MU.qi=i;const t=MU.queue[i];
MU.el.src='/music/track/'+t.tid;MU.el.play().catch(()=>{});const st=(MU.stations.find(s=>s.id===MU.st)||{});
MU.title=(st.icon||'🎵')+' '+t.title;MU.tt=t.title;MU.sub=[t.artist,t.album].filter(Boolean).join(' · ');muUI();muMeta();muRenderList();
const nx=MU.queue[i+1];if(nx)fetch('/music/prefetch',{method:'POST',headers:{'X-Mono':'1','Content-Type':'application/json'},body:JSON.stringify({tid:nx.tid})}).catch(()=>{})}
function muNext(at=Date.now()){return muStep(1,muBeginPlay(at))}
function muPrev(at=Date.now()){return muStep(-1,muBeginPlay(at))}
async function muStep(dir,request){
    if(!MU.st)return muStartStation(MU.sel||'gen',null,request);
    if(!await muReady(request)||request!==MU.playId)return;
    if(MU.st==='gen'){
        MU.gen.start();
        if(dir>0)MU.gen.next();else MU.gen.prev();
    }else if(dir>0){
        MU.hist.push(MU.qi);muPlayIdx(MU.qi+1);
    }else if(MU.el.currentTime>4){
        MU.el.currentTime=0;MU.el.play().catch(()=>{});
    }else{muPlayIdx(MU.hist.length?MU.hist.pop():Math.max(0,MU.qi-1))}
}
function muMeta(){if('mediaSession' in navigator&&window.MediaMetadata)try{navigator.mediaSession.metadata=new MediaMetadata({title:MU.title.replace(/^\S+\s/,''),artist:MU.sub,album:'MONOLITH'})}catch(e){}}
function muUI(){musicBrowserPlaying();const pp=document.getElementById('mu-pp');if(pp)pp.textContent=muOn()?'⏸':'▶';const t=document.getElementById('mu-t');if(t)t.textContent=MU.title||'🎵 press ▶ for music';
const s=document.getElementById('mu-s');if(s)s.textContent=muBuf()?'⏳ downloading…':MU.sub||'MONOLITH Synth · AI · classical · free';const pp2=document.getElementById('hf-pp');if(pp2)pp2.textContent=muOn()?'⏸':'▶';muHead()}
// 1.2.4: album art (cached offline by the dashboard) with the song, artist, album and licence to its right.
// The art is shown as big as its real resolution allows, never blown up into a blur.
// 1.2.7: every cover is drawn at one fixed size (140px), scaled up or down to fit; only a very short screen shrinks it
function muArtSz(){const col=document.getElementById('mu-col');const h=col&&col.clientHeight||900,w=col&&col.clientWidth||500;return Math.round(Math.max(64,Math.min(140,h*.165,w*.3)))}
// 1.2.9: the licence gets its own line, written short (CC BY-NC-SA 3.0) so it is never cut off
function muLic(u){const m=String(u||'').match(/creativecommons\.org\/(licenses|publicdomain)\/([a-z-]+)\/?([\d.]+)?/i);
if(m)return m[1].toLowerCase()==='publicdomain'?(m[2].toLowerCase()==='zero'?'CC0 (public domain)':'Public domain'):'CC '+m[2].toUpperCase()+(m[3]?' '+m[3]:'');
return String(u||'').replace(/^https?:\/\/(www\.)?/,'').replace(/\/$/,'')}
function muHead(){const n=document.getElementById('mu-now');if(!n)return;const q=MU.st&&MU.st!=='gen'?MU.queue[MU.qi]:null;
const id=q&&q.page?(q.page.match(/details\/([^/?#]+)/)||[])[1]:'';const key=[MU.title,MU.sub,id,muBuf()].join('|');if(n.dataset.k===key)return;n.dataset.k=key;
const st=(MU.stations||[]).find(x=>x.id===MU.st)||{};const icon=MU.st==='gen'?'🤖':(st.icon||'🎵');
const title=MU.tt||(MU.title||'nothing playing').replace(/^\S+\s/,''),artist=MU.st==='gen'?'MONOLITH Synth':(q&&q.artist)||'',album=MU.st==='gen'?(MU.sub||'').replace(/^MONOLITH Synth · /,''):(q&&q.album)||'';
const lic=q&&q.lic?q.lic.replace(/^https?:\/\/(www\.)?/,'').replace(/\/$/,''):'';
const AZ=muArtSz();n.innerHTML=`<div class=muart0 id=mu-art0 style="width:${AZ}px;height:${AZ}px;font-size:${Math.round(AZ*.45)}px">${icon}</div>
<div class=mutx><b title="${esc(title)}">${esc(title)}</b><span class=ar>${esc(artist)}</span>${album?`<span class=sm>${esc(album)}</span>`:''}${muBuf()?'<span class=sm>⏳ downloading…</span>':''}${lic?`<span class="sm lic" title="${esc(q.lic)}">License: ${esc(muLic(q.lic))}</span>`:''}${q&&q.page?`<span class=sm><a href="${esc(q.page)}" target=_blank>album page ↗</a></span>`:''}</div>`;
if(id){const im=new Image();im.onload=()=>{if(n.dataset.k!==key)return;const col=document.getElementById('mu-col'),dpr=window.devicePixelRatio||1;
 const sz=muArtSz();
 const a0=document.getElementById('mu-art0');if(!a0)return;im.id='mu-art';im.width=sz;im.height=sz;im.style.width=sz+'px';im.style.height=sz+'px';im.title=title+(artist?' · '+artist:'');a0.replaceWith(im)};
 im.src='/mucover?id='+encodeURIComponent(id)}}
// ---- visualizers (mini in the top bar on every tab, big one on the Music tab)
var MUF=null,VFDP=null;
// 1.2.4: the hi-fi's LED spectrum display: 28 columns of lit segments, faint unlit segments behind them, falling peak dots
function muVfd(){const c=document.getElementById('mu-viz');if(!c)return;const W=c.clientWidth,H=c.clientHeight;if(W<10||H<10)return;const dpr=Math.min(1.5,window.devicePixelRatio||1);
if(c.width!==Math.round(W*dpr)||c.height!==Math.round(H*dpr)){c.width=Math.round(W*dpr);c.height=Math.round(H*dpr)}const x=c.getContext('2d');x.setTransform(dpr,0,0,dpr,0,0);x.clearRect(0,0,W,H);
const on=MU.an&&muOn();if(on){if(!MUF||MUF.length!==MU.an.frequencyBinCount)MUF=new Uint8Array(MU.an.frequencyBinCount);MU.an.getByteFrequencyData(MUF)}
const n=28,padX=8,padY=6,gx=3,cw=(W-padX*2-gx*(n-1))/n,sh=4,sg=2,rows=Math.max(4,Math.floor((H-padY*2+sg)/(sh+sg))),y0=H-padY;
if(!VFDP||VFDP.length!==n)VFDP=new Float32Array(n);
for(let i=0;i<n;i++){let v=0;if(on){const a=Math.floor(Math.pow(i/n,1.7)*MUF.length*.7)+1,b=Math.max(a+1,Math.floor(Math.pow((i+1)/n,1.7)*MUF.length*.7)+1);for(let k=a;k<b;k++)v=Math.max(v,MUF[k]);v/=255}
 const lit=Math.round(v*rows);VFDP[i]=Math.max(VFDP[i]-.012*rows/20,lit);const X=padX+i*(cw+gx);
 for(let r=0;r<rows;r++){const f=r/rows,Y=y0-(r+1)*(sh+sg)+sg,col=f>.86?'#ff5c8a':f>.66?'#ffd33d':'#58d6ff';
  if(r<lit){x.fillStyle=col;x.globalAlpha=1;x.shadowColor=col;x.shadowBlur=6}else{x.fillStyle=col;x.globalAlpha=.08;x.shadowBlur=0}x.fillRect(X,Y,cw,sh)}
 const pr=Math.round(VFDP[i]);if(pr>0&&pr<=rows){const f=(pr-1)/rows,col=f>.86?'#ff5c8a':f>.66?'#ffd33d':'#58d6ff';x.globalAlpha=1;x.shadowBlur=6;x.shadowColor=col;x.fillStyle=col;x.fillRect(X,y0-pr*(sh+sg)+sg,cw,sh)}}
x.globalAlpha=1;x.shadowBlur=0}
function muBars(id,n,big){const c=document.getElementById(id);if(!c)return;const dpr=window.devicePixelRatio||1,W=c.clientWidth,H=c.clientHeight;if(W<10||H<6)return;
if(c.width!==Math.round(W*dpr))c.width=Math.round(W*dpr);if(c.height!==Math.round(H*dpr))c.height=Math.round(H*dpr);const x=c.getContext('2d');x.setTransform(dpr,0,0,dpr,0,0);x.clearRect(0,0,W,H);
const on=MU.an&&muOn();if(on){if(!MUF||MUF.length!==MU.an.frequencyBinCount)MUF=new Uint8Array(MU.an.frequencyBinCount);MU.an.getByteFrequencyData(MUF)}
const bw=W/n,base=big?H*.72:H;x.save();x.globalCompositeOperation='lighter';
for(let i=0;i<n;i++){const k=Math.floor(Math.pow(i/n,1.6)*(MUF?MUF.length*.75:1));let v=on?MUF[k]/255:.06+.04*Math.sin(Date.now()/600+i);v=Math.max(.04,v);
const h=v*base*(big?.95:1),hue=190+i/n*120;x.fillStyle=`hsla(${hue},90%,${big?60:62}%,${big?.9:.95})`;x.shadowColor=`hsl(${hue},95%,60%)`;x.shadowBlur=big?14:6;
x.fillRect(i*bw+bw*.15,base-h,bw*.7,h);if(big){x.globalAlpha=.18;x.fillRect(i*bw+bw*.15,base+2,bw*.7,h*.35);x.globalAlpha=1}}x.restore()}
(function muLoop(){requestAnimationFrame(muLoop);if(!ecoTick('mu'))return;muBars('mu-eqc',14,false);if(CUR==='music'){muVfd();if(window.VZ&&VZ.list&&VZ.list.length&&!VZ.on){try{vzPreview()}catch(e){console.error(e)}}}})();
// ---- Music tab
async function muLoadStations(){try{const v=await fetch('/music/stations').then(r=>r.json());const changed=MU.info.cached!=null&&MU.info.cached!==v.cached;MU.stations=v.stations;MU.info=v;MU.favs=new Set(v.favs||[]);muRenderStations();
const dl=(v.downloading||[]).length;
document.getElementById('mu-cache').innerHTML=`<b class=${v.cached?'ok':''}>${v.cached} song${v.cached===1?'':'s'} saved offline</b> · ${gb(v.cache)}${v.cap?' of '+gb(v.cap):' · no size limit'} · ${esc(v.dir)}`+(v.all&&v.all.total?` · <b class=${v.all.done>=v.all.total?'ok':'on'}>all songs: ${v.all.done.toLocaleString()} / ${v.all.total.toLocaleString()} (${gb(v.all.bytes)} of ~${gb(v.all.est)})</b> <button onclick="post('/resume',{key:'${v.all.on?'music:pause':'music:all'}'}).then(m=>{toast(m);muLoadStations()})">${v.all.on?'⏸ pause':'⬇ download all'}</button> <button onclick="tab('dl')">see in Downloads</button>`+(v.all.state==='disk'?` · <span class=bad>${esc(v.all.msg)}</span>`:''):'')+(dl?` · <span class=on>⬇ ${dl} downloading</span>`:'')+(v.building?' · '+esc(v.msg):'')+(v.err?` · <span class=bad title="${esc(v.err)}">⚠ last download failed (hover)</span>`:'');
if(changed&&MU.sel&&MU.sel!=='gen'){delete MU.lists[MU.sel];muList(MU.sel).then(muRenderList)}}catch(e){}}
function muBuf(){return !!(MU.el&&MU.st&&MU.st!=='gen'&&!MU.el.paused&&MU.el.readyState<3)}
async function muFail(){const request=MU.playId;MU.errs=(MU.errs||0)+1;if(MU.errs<3){toast('that song would not load — trying the next one');clearTimeout(MU.retryTimer);
MU.retryTimer=setTimeout(()=>{if(request===MU.playId)muStep(1,request)},900);return}
MU.errs=0;const id=MU.st;delete MU.lists[id];const off=(await muList(id)).filter(t=>t.off);if(request!==MU.playId)return;
if(off.length&&!MU.offline){MU.offline=true;MU.queue=shuffle(off);MU.qi=-1;MU.hist=[];toast(`can't reach the Internet Archive — playing the ${off.length} song${off.length===1?'':'s'} saved offline for this station`);muPlayIdx(0);return}
MU.offline=false;toast("can't reach the Internet Archive and nothing is saved offline for this station — switching to MONOLITH Synth");muStartStation('gen',null,request)}
function muSub(t){MU.mtab=t;try{localStorage.setItem('mu-mtab',t)}catch(e){}document.querySelectorAll('.musubb').forEach(b=>b.classList.toggle('act',b.dataset.t===t));
muRenderStations()}
function muRenderStations(){const el=document.getElementById('mu-stations');if(!el)return;
const SL=MU.stations.filter(s=>s.gen||s.mine||s.n||MU.info.building);const sn=document.getElementById('mu-stn');if(sn)sn.textContent='· '+SL.length+' · one per genre';
el.innerHTML=SL.map(s=>`<div class="must ${s.id===MU.sel?'sel':''} ${s.id===MU.st&&muOn()?'live':''}" onclick="muSelect('${s.id}')">
<div class=musti>${s.icon}</div><div style="min-width:0" title="${esc(s.desc)}"><b>${esc(s.name)}</b><div class=g style="font-size:.8em">${esc(s.desc)}</div>
<div class=g style="font-size:.75em">${s.gen?'∞ endless · 0 MB':s.n?`${s.n} songs · ${s.offline} offline`:(MU.info.building?'⏳ loading list…':'no songs yet')}</div></div>
<button class=go onclick="event.stopPropagation();muPlayStation('${s.id}')">${s.id===MU.st&&muOn()?'♪':'▶'}</button></div>`).join('')}
async function muSelect(id){MU.sel=id;muRenderStations();document.getElementById('mu-lh').textContent='loading…';await muList(id);muRenderList()}
function muRenderList(){const el=document.getElementById('mu-list');if(!el)return;const st=MU.stations.find(s=>s.id===MU.sel)||{};const h=document.getElementById('mu-lh');
if(st.gen){h.textContent='🤖 MONOLITH Synth';el.innerHTML=`<div class=none style="text-align:left;line-height:1.6">MONOLITH composes chill synth house <b>live</b>: pads, deep bass, four-on-the-floor kick, hats, arps, reverb and sidechain pump.<br>
Every track is new (keys, chords, tempo 116–124 BPM, arrangement), about 3 minutes each, forever. It uses <b>no disk space</b> and works offline.<br>⏮ goes back to the previous song exactly, ⏭ makes a new one.</div>
<button class=go onclick="muPlayStation('gen')" style="margin-top:.6em">▶ Play MONOLITH Synth</button>`+(MU.gen&&MU.gen.hist.length?`<h3 style="margin-top:.8em">Recent songs</h3>`+MU.gen.hist.slice().reverse().slice(0,12).map(sd=>`<div class=mutr onclick="muPlayStation('gen');MU.gen.load(${sd})"><span>🤖 ${esc(MU.gen.song(sd).title)}</span><span class=g>${MU.gen.song(sd).bpm} BPM</span><span></span><span class=g>#${sd}</span></div>`).join(''):'');return}
const l=MU.lists[MU.sel]||[];const q=(document.getElementById('mu-q').value||'').toLowerCase();const cur=MU.st===MU.sel&&MU.queue[MU.qi]?MU.queue[MU.qi].tid:null;
h.textContent=`${st.icon||''} ${st.name||''} · ${l.length} songs`;
const f=l.filter(t=>!q||(t.title+' '+t.artist+' '+t.album).toLowerCase().includes(q)).slice(0,400);
el.innerHTML=f.map(t=>`<div class="mutr ${t.tid===cur?'cur':''}" onclick="muPlayStation('${MU.sel}','${t.tid}')"><span title="${esc(t.album)}">${t.tid===cur?'♪ ':''}${esc(t.title)}<div class=g style="font-size:.78em">${esc([t.artist,t.album].filter(Boolean).join(' · '))}</div></span>
<span class=g>${t.dur?Math.floor(t.dur/60)+':'+String(t.dur%60).padStart(2,'0'):''}</span><span title="${t.off?'saved offline':'streams, then saves'}" class=${t.off?'ok':'g'}>${t.off?'●':'○'}</span>
<button class=mufav onclick="event.stopPropagation();muFav('${t.tid}')" title="keep offline forever">${MU.favs.has(t.tid)?'♥':'♡'}</button></div>`).join('')||`<div class=none>${MU.sel==='mine'?'drop your own music files into ~/monolith/media/music/mine':MU.info.building?'⏳ loading the free-music list (first time takes a few minutes)…':'nothing here'}</div>`}
async function muFav(tid){const on=!MU.favs.has(tid);toast(await post('/music/fav',{tid,on}));on?MU.favs.add(tid):MU.favs.delete(tid);muRenderList()}
function muRenderEq(){const el=document.getElementById('mu-eq');if(!el)return;const g=MU.gains||EQP.flat;
el.innerHTML=EQN.map((n,i)=>`<label class=hf-b title="${n} Hz: ${g[i]>0?'+':''}${g[i]} dB"><span class=hf-slot><input type=range min=-12 max=12 step=1 value=${g[i]} oninput="const a=MU.gains.slice();a[${i}]=+this.value;muEqSet(a,true);this.closest('label').title='${n} Hz: '+(this.value>0?'+':'')+this.value+' dB';muPreLeds()"></span><b>${n}</b></label>`).join('');
const pr=document.getElementById('mu-pre');if(pr)pr.innerHTML=Object.keys(EQP).map(p=>`<button data-p="${p}" onclick="muPreset('${p}')">${p}</button>`).join('');muPreLeds();muKnob()}
function muPreLeds(){const g=MU.gains||EQP.flat;document.querySelectorAll('#mu-pre button').forEach(b=>b.classList.toggle('on',EQP[b.dataset.p].every((v,i)=>v===g[i])))}
function muKnob(){const c=document.getElementById('hf-kcap');if(c)c.style.transform=`rotate(${-135+MU.vol*270}deg)`}
(function(){let y0=null,v0=0;document.addEventListener('pointerdown',e=>{const k=e.target.closest&&e.target.closest('#hf-knob');if(!k)return;y0=e.clientY;v0=MU.vol;k.setPointerCapture&&k.setPointerCapture(e.pointerId);e.preventDefault()});
document.addEventListener('pointermove',e=>{if(y0==null)return;muVol(Math.max(0,Math.min(1,v0+(y0-e.clientY)/160)));muKnob()});
document.addEventListener('pointerup',()=>{y0=null});
document.addEventListener('wheel',e=>{const k=e.target.closest&&e.target.closest('#hf-knob');if(!k)return;e.preventDefault();muVol(Math.max(0,Math.min(1,MU.vol-Math.sign(e.deltaY)*.04)));muKnob()},{passive:false})})();
setInterval(()=>{if(CUR==='music')muLoadStations()},15000);
// 24/7: if music was on, start again on the first click anywhere (browsers only allow sound after you touch the page)
document.addEventListener('pointerdown',function once(e){if(e.target.closest&&e.target.closest('#mini,#homic'))return;if(MU.wantOn&&!MU.ctx&&localStorage.getItem('mu-on')==='1')muStartStation(MU.sel||'gen',null,muBeginPlay(null));document.removeEventListener('pointerdown',once,true)},true);
setTimeout(()=>{muLoadStations().then(()=>{document.querySelectorAll('.musubb').forEach(b=>b.classList.toggle('act',b.dataset.t===MU.mtab));muSelect(MU.sel||'gen')});muRenderEq();muUI();
if(MU.wantOn){const t=document.getElementById('mu-t');if(t)t.textContent='🎵 click anywhere to resume music'}},400);

var ART={files:[],runs:[]},ASEL=null,ADIRTY=false,ARUN=null;
let artOpenRequest=0,artSavePending=null;
async function artLoad(){if(CUR!=='art')return;try{ART=await fetch('/art/list').then(r=>r.json());artRender()}catch(e){}}
setInterval(artLoad,3000);
function artIcon(n){const e=(n.split('.').pop()||'').toLowerCase();return {py:'🐍',sh:'💲',bash:'💲',js:'🟨',mjs:'🟨',ts:'🔷',html:'🌐',htm:'🌐',svg:'🎨',md:'📝',txt:'📄',json:'🧾',csv:'📊',rb:'💎',lua:'🌙',php:'🐘',pl:'🐪',png:'🖼',jpg:'🖼',jpeg:'🖼',gif:'🖼',webp:'🖼'}[e]||'📄'}
function artRender(){document.getElementById('art-sub').textContent=`${ART.dir||''} · ${(ART.files||[]).length} files`;
document.getElementById('art-files').innerHTML=(ART.files||[]).map(f=>`<div class="afile ${f.name===ASEL?'sel':''}" data-n="${esc(f.name)}" onclick="artOpen(this.dataset.n)"><span>${artIcon(f.name)}</span><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(f.name)} · ${gb(f.size)}${f.versions?' · '+f.versions+' older versions':''}">${esc(f.name)}</span><span class=g>${ago(f.mtime)}</span></div>`).join('')||'<div class=none>empty — ask MONOLITH to write something, or type a name above</div>';
document.getElementById('art-runs').innerHTML=(ART.runs||[]).map(r=>`<div class=arun onclick="ARUN='${r.id}';artPoll()"><b class=${r.state==='done'?'ok':r.state==='running'?'':'bad'}>${r.state==='running'?'●':r.state==='done'?'✓':'✖'}</b> ${esc(r.name)} <span class=g>${ago(r.started)}${r.rc!=null?' · exit '+r.rc:''}</span></div>`).join('')||'<div class=none>nothing run yet</div>'}
async function artOpen(name){
    const request=++artOpenRequest;
    if(name===ASEL&&ADIRTY)return;
    if(ADIRTY&&!(await artSave(true)))return;
    if(request!==artOpenRequest)return;
    try{
        const resp=await fetch('/art/file?name='+encodeURIComponent(name));
        const file=await resp.json();
        if(request!==artOpenRequest)return;
        if(!resp.ok||file.err)throw new Error(file.err||'Could not open '+name);
        if(ADIRTY){toast('Your draft changed. Save it before switching files.');return}
        const ed=document.getElementById('art-ed');
        ed.value=file.content||'';
        ed.readOnly=!!file.binary;
        document.getElementById('art-save').disabled=ed.readOnly;
        ASEL=name;
        const heading=document.getElementById('art-name');
        heading.textContent=artIcon(name)+' '+name;
        heading.classList.remove('dirty');
        artRender();
        const item=(ART.files||[]).find(x=>x.name===name);
        if(item&&item.preview&&!item.run)artPreview(false);else artShowOut();
    }catch(e){if(request===artOpenRequest)toast(e.message)}
}
function artShowOut(){document.getElementById('art-frame').style.display='none';document.getElementById('art-out').style.display=''}
function artPreview(newtab){if(!ASEL)return;const url='/art/raw/'+encodeURIComponent(ASEL)+'?t='+Date.now();if(newtab){window.open(url,'_blank');return}
const fr=document.getElementById('art-frame');fr.src=url;fr.style.display='';document.getElementById('art-out').style.display='none';document.getElementById('art-outh').textContent='👁 Preview · '+ASEL}
async function artSave(quiet){
    const ed=document.getElementById('art-ed'),name=ASEL;
    if(!name||ed.readOnly)return false;
    if(artSavePending)return artSavePending;
    if(!ADIRTY){if(!quiet)toast(name+': no changes');return true}
    const content=ed.value;
    artSavePending=(async()=>{
        try{
            const msg=await post('/art/save',{name,content});
            if(msg!=='saved '+name&&msg!==name+': no changes')throw new Error(msg||'Save failed');
            if(ASEL!==name)return false;
            if(ed.value!==content){toast('Newer edits are still unsaved.');return false}
            ADIRTY=false;
            document.getElementById('art-name').classList.remove('dirty');
            if(!quiet){
                toast(msg);
                const item=(ART.files||[]).find(x=>x.name===name);
                if(item&&item.preview&&!item.run)artPreview(false);
            }
            artLoad();
            return true;
        }catch(e){toast(e.message);return false}
    })();
    try{return await artSavePending}finally{artSavePending=null}
}
function artTemplate(n){const e=n.split('.').pop().toLowerCase();return e==='py'?'name = input("What is your name? ")\nprint(f"Hello {name}, from MONOLITH!")\n':e==='html'?'<!doctype html>\n<html><body style="font-family:sans-serif;background:#0d1117;color:#e6edf3">\n<h1>Hello from MONOLITH</h1>\n<script>document.body.insertAdjacentHTML("beforeend","<p>"+new Date()+"</p>")</'+'script>\n</body></html>\n':e==='sh'?'#!/bin/bash\necho "hello from MONOLITH — $(date)"\n':e==='js'?'console.log("hello from MONOLITH", new Date())\n':''}
async function artNew(){const i=document.getElementById('art-newname');const n=i.value.trim();if(!n)return;toast(await post('/art/new',{name:n,content:artTemplate(n)}));i.value='';await artLoad();artOpen(n)}
async function artRun(){if(!ASEL){toast('pick a file first');return}if(ADIRTY&&!(await artSave(true)))return;const f=(ART.files||[]).find(x=>x.name===ASEL);if(f&&!f.run&&f.preview){artPreview(false);return}
const r=await fetch('/art/run',{method:'POST',headers:{'X-Mono':'1','Content-Type':'application/json'},body:JSON.stringify({name:ASEL,args:document.getElementById('art-args').value})}).then(r=>r.json());
toast(r.msg);if(r.id){ARUN=r.id;artShowOut();document.getElementById('art-out').textContent='';artPoll();document.getElementById('art-in').focus()}artLoad()}
async function artPoll(){if(!ARUN)return;const r=await fetch('/art/run?id='+ARUN).then(r=>r.json());if(r.err)return;artShowOut();const o=document.getElementById('art-out');
const bottom=o.scrollTop+o.clientHeight>=o.scrollHeight-24;o.textContent=r.out||'(no output yet)';if(bottom)o.scrollTop=o.scrollHeight;
document.getElementById('art-outh').innerHTML=`▶ ${esc(r.name)} · <span class=${r.state==='done'?'ok':r.state==='running'?'':'bad'}>${r.state}${r.rc!=null?' (exit '+r.rc+')':''}</span> <span class=g>${Math.round(((r.ended||Date.now()/1000)-r.started)*10)/10}s</span>`;
if(r.state==='running')setTimeout(artPoll,300);else artLoad()}
async function artStop(){if(ARUN){toast(await post('/art/stop',{id:ARUN}));artPoll()}}
async function artInput(){const i=document.getElementById('art-in');if(!ARUN){toast('nothing running');return}toast(await post('/art/input',{id:ARUN,text:i.value}));i.value='';artPoll()}
async function artDel(){if(!ASEL)return;toast(await post('/art/delete',{name:ASEL}));ASEL=null;ADIRTY=false;artOpenRequest++;const ed=document.getElementById('art-ed');ed.value='';ed.readOnly=true;document.getElementById('art-save').disabled=true;const h=document.getElementById('art-name');h.textContent='pick a file on the left';h.classList.remove('dirty');artLoad()}
document.addEventListener('keydown',e=>{if(CUR!=='art')return;if((e.ctrlKey||e.metaKey)&&e.key==='s'){e.preventDefault();artSave()}else if((e.ctrlKey||e.metaKey)&&e.key==='Enter'){e.preventDefault();artRun()}
else if(e.key==='Tab'&&e.target.id==='art-ed'&&!e.target.readOnly){e.preventDefault();const t=e.target,a=t.selectionStart;t.setRangeText('    ',a,t.selectionEnd,'end');t.dispatchEvent(new Event('input'))}});
async function packAct(a){toast(await post('/gamepack',{action:a}));loadCat()}
async function getGame(id){const g=((CATV&&CATV.available)||[]).find(x=>x.gid===id);const f=g?g.title:id;if(!PENDING.some(p=>p.file===f)){PENDING.push({file:f,t:Date.now()});renderCat()}toast(await post('/getgame',{id:id}));loadCat()}
async function getMedia(url){const f=decodeURIComponent(url.split('/').pop());if(!PENDING.some(p=>p.file===f)){PENDING.push({file:f,t:Date.now()});renderCat()}toast(await post('/getmedia',{cat:CATID,url:url}));loadCat()}
function dropGet(ev){ev.preventDefault();DRAG=false;document.getElementById('c-dl').classList.remove('hot');const p=ev.dataTransfer.getData('text/plain');if(!p)return;
if(p.startsWith('G|')){getGame(p.split('|')[1]);return}
const file=decodeURIComponent((p.startsWith('M|')?p.slice(2):p).split('/').pop());PENDING.push({file:file,t:Date.now()});renderCat();
if(p.startsWith('M|'))getMedia(p.slice(2));else getBook(p)}
function dropFiles(ev){ev.preventDefault();document.getElementById('bigdrop').classList.remove('hot');sendFiles(ev.dataTransfer.files)}
async function sendFiles(files){for(const f of files){toast('⬆ copying '+f.name+' ('+gb(f.size)+')…');
try{const r=await fetch('/upload?cat='+CATID+'&name='+encodeURIComponent(f.name),{method:'POST',headers:{'X-Mono':'1'},body:f});toast((await r.json()).msg)}catch(e){toast('upload failed: '+e)}}loadCat();go()}

function hist(id,vals,col,norm,T){const c=document.getElementById(id);if(!c||!vals||!G.t)return;const dpr=window.devicePixelRatio||1,W=c.clientWidth,H=c.clientHeight;if(W<10||H<6)return;
if(c.width!==Math.round(W*dpr))c.width=Math.round(W*dpr);if(c.height!==Math.round(H*dpr))c.height=Math.round(H*dpr);const x=c.getContext('2d');x.setTransform(dpr,0,0,dpr,0,0);x.clearRect(0,0,W,H);
const WIN=60,N=Math.max(30,Math.floor(W/5)),bw=W/N,ts=G.t;const bins=new Array(N).fill(null);
for(let i=0;i<vals.length&&i<ts.length;i++){const age=T-ts[i];if(age<0||age>WIN)continue;const b=N-1-Math.floor(age/WIN*N);if(b>=0&&b<N)bins[b]=Math.max(bins[b]??0,norm(vals[i]))}
let last=null;for(let b=0;b<N;b++){if(bins[b]==null)bins[b]=last;else last=bins[b]}
x.save();x.globalCompositeOperation='lighter';
for(let b=0;b<N;b++){const v=bins[b];if(v==null)continue;const h=Math.max(1.5,v*(H-3)),bx=b*bw+1,by=H-h;
const g=x.createLinearGradient(0,by,0,H);g.addColorStop(0,col);g.addColorStop(1,hexA(col,.12));x.fillStyle=g;x.shadowColor=col;x.shadowBlur=6;x.fillRect(bx,by,Math.max(1,bw-2),h);
x.fillStyle='rgba(255,255,255,.65)';x.shadowBlur=0;x.fillRect(bx,by,Math.max(1,bw-2),1)}
x.restore()}

var FANA=0,GPUT={};
function lerpc(a,b,t){return a.map((v,i)=>Math.round(v+(b[i]-v)*t))}
function heatRGB(c){const st=[[35,[56,139,253]],[50,[57,208,216]],[65,[63,185,80]],[75,[240,136,62]],[85,[248,81,73]],[95,[255,40,90]]];
if(c<=st[0][0])return st[0][1];for(let i=1;i<st.length;i++)if(c<=st[i][0]){const t=(c-st[i-1][0])/(st[i][0]-st[i-1][0]);return lerpc(st[i-1][1],st[i][1],t)}return st[st.length-1][1]}
const rgb=(a,al)=>`rgba(${a[0]},${a[1]},${a[2]},${al})`;
function rrect(x,X,Y,W,H,r){x.beginPath();x.moveTo(X+r,Y);x.arcTo(X+W,Y,X+W,Y+H,r);x.arcTo(X+W,Y+H,X,Y+H,r);x.arcTo(X,Y+H,X,Y,r);x.arcTo(X,Y,X+W,Y,r);x.closePath()}
function nbar(x,X,Y,W,H,f,col,label,val){x.fillStyle='#8b949e';x.font=`bold ${Math.max(9,H*.75)}px ui-monospace,monospace`;x.textBaseline='bottom';x.fillText(label,X,Y-2);
x.textAlign='right';x.fillStyle='#e6edf3';x.fillText(val,X+W,Y-2);x.textAlign='left';
rrect(x,X,Y,W,H,H/2);x.fillStyle='#0d1117';x.fill();const w=Math.max(H,W*Math.max(0,Math.min(1,f)));
x.save();rrect(x,X,Y,w,H,H/2);const g=x.createLinearGradient(X,0,X+w,0);g.addColorStop(0,hexA(col,.55));g.addColorStop(1,col);x.fillStyle=g;x.shadowColor=col;x.shadowBlur=12;x.fill();
x.globalCompositeOperation='lighter';rrect(x,X+2,Y+1,Math.max(0,w-4),Math.max(1,H*.3),H/4);x.fillStyle='rgba(255,255,255,.25)';x.fill();x.restore()}
function drawGPU(){const c=document.getElementById('gpuviz');if(!c||!G)return;const dpr=window.devicePixelRatio||1,W=c.clientWidth,H=c.clientHeight;if(W<50||H<50)return;
if(c.width!==Math.round(W*dpr))c.width=Math.round(W*dpr);if(c.height!==Math.round(H*dpr))c.height=Math.round(H*dpr);
const x=c.getContext('2d');x.setTransform(dpr,0,0,dpr,0,0);x.clearRect(0,0,W,H);
const g=G.gpu_now||{};if(!G.has_gpu){x.fillStyle='#8b949e';x.font='14px ui-monospace,monospace';x.fillText('no NVIDIA card detected',20,30);return}
for(const k of ['util','temp','used','total','power','plimit','fan','memutil','clk','maxclk','memclk']){const t=g[k]||0;GPUT[k]=GPUT[k]==null?t:GPUT[k]+(t-GPUT[k])*.08}
const T=GPUT,heat=heatRGB(T.temp),pad=12;
// ---- the card (left ~46%)
const cw=Math.min(W*.46,H*1.9),ch=Math.min(H-2*pad,cw*.5),cx0=pad,cy0=pad+Math.max(0,(H-2*pad-Math.min(H-2*pad,cw*.5))/2);  // 1.1.7: just the card, no text
x.save();rrect(x,cx0,cy0,cw,ch,10);const body=x.createLinearGradient(cx0,cy0,cx0,cy0+ch);body.addColorStop(0,'#1b2230');body.addColorStop(1,'#0b0f16');x.fillStyle=body;
x.shadowColor=rgb(heat,.9);x.shadowBlur=14+T.temp/4;x.fill();x.restore();
// heat haze over the card
x.save();rrect(x,cx0,cy0,cw,ch,10);x.clip();const hz=x.createRadialGradient(cx0+cw*.5,cy0+ch*.55,4,cx0+cw*.5,cy0+ch*.55,cw*.7);
const hi=Math.max(0,Math.min(1,(T.temp-30)/60));hz.addColorStop(0,rgb(heat,.15+.45*hi));hz.addColorStop(1,rgb(heat,0));x.fillStyle=hz;x.fillRect(cx0,cy0,cw,ch);
// pcb traces
x.strokeStyle=rgb(heat,.12);x.lineWidth=1;for(let i=0;i<9;i++){const yy=cy0+ch*(.12+i*.1);x.beginPath();x.moveTo(cx0,yy);x.lineTo(cx0+cw*.08,yy);x.lineTo(cx0+cw*.12,yy-6);x.stroke()}x.restore();
// outline
x.save();rrect(x,cx0,cy0,cw,ch,10);x.strokeStyle=rgb(heat,.95);x.lineWidth=1.6;x.shadowColor=rgb(heat,1);x.shadowBlur=10;x.stroke();x.restore();
// fans
const fanSpeed=(T.fan>0?T.fan:Math.max(8,T.util))/100;FANA+=0.02+fanSpeed*0.45;
const fr=Math.min(ch*.4,cw*.21);[[cx0+cw*.3,cy0+ch*.5],[cx0+cw*.72,cy0+ch*.5]].forEach(([fx,fy],n)=>{
x.save();x.beginPath();x.arc(fx,fy,fr+4,0,7);x.fillStyle='#05070c';x.fill();x.strokeStyle=rgb(heat,.55);x.lineWidth=1.5;x.shadowColor=rgb(heat,1);x.shadowBlur=8;x.stroke();x.restore();
x.save();x.translate(fx,fy);x.rotate(FANA*(n?-1:1));for(let b=0;b<9;b++){x.rotate(Math.PI*2/9);x.beginPath();x.moveTo(fr*.18,0);
x.quadraticCurveTo(fr*.6,-fr*.38,fr*.96,-fr*.12);x.quadraticCurveTo(fr*.6,fr*.02,fr*.18,fr*.1);x.closePath();const bg=x.createLinearGradient(0,0,fr,0);bg.addColorStop(0,'#2a3446');bg.addColorStop(1,rgb(heat,.55));x.fillStyle=bg;x.fill()}
x.beginPath();x.arc(0,0,fr*.2,0,7);x.fillStyle='#111823';x.fill();x.strokeStyle=rgb(heat,.8);x.stroke();x.restore()});
// ---- VRAM chips (middle)
const totGB=(T.total||1)/1024,cells=Math.max(4,Math.round(totGB*2)),used=(T.used||0)/1024;
const owners=(G.vram_owners||[]).map((o,i)=>({name:o.name.split(':')[0].replace('hf.co/',''),gb:o.vram/1e9,col:['#a371f7','#58d6ff','#ffd33d','#ff5c8a'][i%4]}));
const ownGB=owners.reduce((a,o)=>a+o.gb,0);const other=Math.max(0,used-ownGB);if(other>.05)owners.push({name:'desktop / other',gb:other,col:'#3fb950'});
const vch=Math.min(H-2*pad-14,cw*.5),vx=cx0+cw+18,vw=W*.24,vy=pad+14,cols=Math.min(cells,4),rows=Math.ceil(cells/cols),gap=5,cs=Math.min((vw-gap*(cols-1))/cols,(vch-gap*(rows-1))/rows);
x.fillStyle='#8b949e';x.font=`bold ${Math.max(10,H*.065)}px ui-monospace,monospace`;x.fillText(`VRAM ${used.toFixed(2)} / ${totGB.toFixed(1)} GB`,vx,pad+6);
let filled=0,oi=0,oleft=owners[0]?owners[0].gb:0;
for(let i=0;i<cells;i++){const r=Math.floor(i/cols),k=i%cols,X=vx+k*(cs+gap),Y=vy+r*(cs+gap);const cellGB=.5;
let frac=Math.max(0,Math.min(1,(used-i*cellGB)/cellGB));let col='#30363d';
if(frac>0){while(oi<owners.length&&oleft<=0.001){oi++;oleft=owners[oi]?owners[oi].gb:0}col=owners[oi]?owners[oi].col:'#58d6ff';oleft-=cellGB*frac}
x.save();rrect(x,X,Y,cs,cs,4);x.fillStyle='#0b0f16';x.fill();x.strokeStyle=frac>0?hexA(col,.9):'#21262d';x.lineWidth=1.2;if(frac>0){x.shadowColor=col;x.shadowBlur=10}x.stroke();x.restore();
if(frac>0){x.save();rrect(x,X+3,Y+3+(cs-6)*(1-frac),cs-6,(cs-6)*frac,3);const cg=x.createLinearGradient(0,Y,0,Y+cs);cg.addColorStop(0,col);cg.addColorStop(1,hexA(col,.35));x.fillStyle=cg;x.shadowColor=col;x.shadowBlur=8;x.fill();x.restore();
x.fillStyle='rgba(255,255,255,.35)';x.fillRect(X+cs*.25,Y+cs*.45,cs*.5,1);x.fillRect(X+cs*.25,Y+cs*.55,cs*.5,1)}}
let ly=vy+rows*(cs+gap)+6;x.font=`${Math.max(9,H*.055)}px ui-monospace,monospace`;
owners.slice(0,4).forEach(o=>{if(ly>H-4)return;x.fillStyle=o.col;x.fillRect(vx,ly-7,8,8);x.fillStyle='#c9d1d9';x.fillText(`${o.name.slice(0,22)} ${o.gb.toFixed(2)} GB`,vx+12,ly+1);ly+=Math.max(11,H*.07)});
// ---- level bars (right)
const bx=vx+vw+20,bw=W-bx-pad,bh=Math.max(8,H*.06),sp=(H-2*pad-10)/4.3;let by=pad+20;
nbar(x,bx,by,bw,bh,T.util/100,'#a371f7','CORE LOAD',T.util.toFixed(0)+'%');by+=sp;
nbar(x,bx,by,bw,bh,T.memutil/100,'#58d6ff','MEMORY CONTROLLER',T.memutil.toFixed(0)+'%');by+=sp;
nbar(x,bx,by,bw,bh,(T.power||0)/(T.plimit||1),'#ffd33d','POWER',`${(T.power||0).toFixed(1)} / ${(T.plimit||0).toFixed(0)} W`);by+=sp;
nbar(x,bx,by,bw,bh,Math.max(0,(T.temp-20)/75),rgb(heat,1),'TEMPERATURE',T.temp.toFixed(0)+'°C');
x.fillStyle='#6e7681';x.font=`${Math.max(9,H*.055)}px ui-monospace,monospace`;x.textBaseline='alphabetic';
x.fillText(`core ${T.clk.toFixed(0)}/${T.maxclk.toFixed(0)} MHz · mem ${T.memclk.toFixed(0)} MHz · fan ${T.fan.toFixed(0)}% · ${g.pstate||''}`,bx,H-6)}
(function gpuLoop(){requestAnimationFrame(gpuLoop);if(CUR==='dash'&&ecoTick('gpu'))drawGPU()})();

var PEAK={};
function ledBar(id,f,key){const c=document.getElementById(id);if(!c)return;const dpr=window.devicePixelRatio||1,W=c.clientWidth,H=c.clientHeight;if(W<20)return;
if(c.width!==Math.round(W*dpr))c.width=Math.round(W*dpr);if(c.height!==Math.round(H*dpr))c.height=Math.round(H*dpr);const x=c.getContext('2d');x.setTransform(dpr,0,0,dpr,0,0);x.clearRect(0,0,W,H);
f=Math.max(0,Math.min(1,f||0));const N=Math.max(16,Math.floor(W/9)),gap=2,sw=(W-gap*(N-1))/N;
let pk=PEAK[key]||{v:0,t:0};if(f>=pk.v){pk={v:f,t:performance.now()}}else if(performance.now()-pk.t>1200){pk.v=Math.max(f,pk.v-0.004)}PEAK[key]=pk;
const lit=f*N,pi=Math.min(N-1,Math.floor(pk.v*N-0.001));
for(let i=0;i<N;i++){const p=i/(N-1),col=p<.6?[63,220,110]:p<.82?[255,196,0]:[255,70,70];const X=i*(sw+gap);
const on=i<Math.floor(lit)?1:(i<lit?lit-i:0);
x.fillStyle=`rgba(${col[0]},${col[1]},${col[2]},${.10+.0*on})`;x.fillRect(X,0,sw,H);
if(on>0){x.save();x.shadowColor=`rgb(${col})`;x.shadowBlur=8;x.fillStyle=`rgba(${col[0]},${col[1]},${col[2]},${.35+.65*on})`;x.fillRect(X,0,sw,H);
x.fillStyle=`rgba(255,255,255,${.35*on})`;x.fillRect(X,1,sw,Math.max(1,H*.18));x.restore()}
if(i===pi&&pk.v>f+0.01){x.save();x.shadowColor='#fff';x.shadowBlur=8;x.fillStyle='rgba(255,255,255,.9)';x.fillRect(X,0,sw,H);x.restore()}}
// scanline sheen
x.fillStyle='rgba(0,0,0,.18)';for(let y=1;y<H;y+=3)x.fillRect(0,y,W,1)}
(function ledLoop(){requestAnimationFrame(ledLoop);if(CUR!=='dash'||!G||!ecoTick('led'))return;
ledBar('led-cpu',(TWC.cpu||0)/100,'cpu');ledBar('led-ram',(TWC.ram||0)/(TW.ramtot||1),'ram');ledBar('led-gpu',(TWC.gpu||0)/100,'gpu');
const r=document.getElementById('n-ram');if(r&&TWC.ram!=null)r.textContent=gb(TWC.ram)+' · '+(100*TWC.ram/(TW.ramtot||1)).toFixed(1)+'%'})();
// ================= MONOLITH neural net tab (self-contained) =================
var NN={d:null,nodes:[],links:[],byId:{},cam:{x:0,y:0,z:1},sel:null,hov:null,drag:null,pan:null,alpha:1,q:'',hidden:{},loaded:false,stars:null};
const NNCOL={rule:'#58d6ff',fact:'#ffd33d',person:'#ff5c8a',project:'#3fb950',place:'#f0883e',preference:'#a371f7'};
function nnColor(c){if(NNCOL[c])return NNCOL[c];if(c.startsWith('fact · ')){const k=c.slice(7);return {people:'#ff9bb8',identity:'#ffe58a',projects:'#8ee39b',places:'#ffb27a'}[k]||'#e6c86a'}return '#8b949e'}
function nnRadius(n){return 4+Math.sqrt(n.chars||1)*.42+Math.sqrt(n.weight||0)*.6}
async function nnLoad(force){try{const r=await fetch('/neural'+(force?'?force=1':'')).then(r=>r.json());
if(!r.data){document.getElementById('nn-status').textContent='⚠ '+(r.err||'brain not reachable');return}
const d=r.data,old=NN.byId;NN.d=d;NN.byId={};
// category hubs
const cats=Object.keys(d.cats);const hubs=cats.map((c,i)=>{const a=i/cats.length*Math.PI*2;const o=old['hub:'+c];return {id:'hub:'+c,type:'hub',cat:c,label:c.toUpperCase(),chars:0,weight:0,x:o?o.x:Math.cos(a)*420,y:o?o.y:Math.sin(a)*420,vx:0,vy:0,r:16+Math.sqrt(d.cats[c])*4}});
const core={id:'core',type:'core',cat:'core',label:'MONOLITH',x:0,y:0,vx:0,vy:0,r:34};
const idx={};NN.nodes=[core,...hubs,...d.nodes.map(n=>{const o=old[n.id];const h=hubs.find(h=>h.cat===n.cat);const k=(idx[n.cat]=(idx[n.cat]||0)+1),cnt=d.cats[n.cat]||1;
const ang=k*2.39996,rad=40+Math.sqrt(k/cnt)*(60+Math.sqrt(cnt)*38);return Object.assign(n,{x:o?o.x:h.x+Math.cos(ang)*rad,y:o?o.y:h.y+Math.sin(ang)*rad,vx:0,vy:0,r:nnRadius(n)})})];NN.fitted=!!Object.keys(old).length&&!force;
NN.nodes.forEach(n=>NN.byId[n.id]=n);
NN.links=[...hubs.map(h=>({s:'core',t:h.id,kind:'spine'})),...d.nodes.map(n=>({s:'hub:'+n.cat,t:n.id,kind:'member'})),...d.links];
NN.links.forEach(l=>{l.a=NN.byId[l.s];l.b=NN.byId[l.t]});NN.links=NN.links.filter(l=>l.a&&l.b);
NN.alpha=force||!NN.loaded?1:.3;NN.loaded=true;nnLegend();
const c=d.counts;document.getElementById('nn-status').textContent=`${c.neurons} neurons · ${c.facts} facts · ${c.synapses} synapses · ${c.meaning} meaning links · built ${d.built}`}catch(e){document.getElementById('nn-status').textContent='⚠ '+e}}
function nnLegend(){const d=NN.d;if(!d)return;const el=document.getElementById('nn-legend');
el.innerHTML='<b>NODE TYPES</b>'+Object.entries(d.cats).sort((a,b)=>b[1]-a[1]).map(([c,n])=>`<div class="nnl ${NN.hidden[c]?'off':''}" onclick="NN.hidden['${c}']=!NN.hidden['${c}'];nnLegend()"><i style="background:${nnColor(c)};box-shadow:0 0 8px ${nnColor(c)}"></i>${esc(c)}<span>${n}</span></div>`).join('')+
`<b style="margin-top:.6em">LINKS</b><div class=nnl><i class=ln style="background:#ffffff"></i>synapse (brain edge)</div><div class=nnl><i class=ln style="background:#58d6ff;opacity:.5"></i>similar meaning</div><div class=nnl><i class=ln style="background:#30363d"></i>belongs to</div>
<b style="margin-top:.6em">SIZE</b><div class=g style="font-size:.85em">bigger = more content + higher weight</div><div style="display:flex;align-items:flex-end;gap:8px;margin-top:4px">${[6,11,18].map(r=>`<span style="width:${r*2}px;height:${r*2}px;border-radius:50%;border:var(--bw,1px) solid #58d6ff;display:inline-block"></span>`).join('')}</div>
<div class=g style="margin-top:.6em;font-size:.8em">click a type to hide/show</div>`}
function nnTick(){const N=NN.nodes,L=NN.links;if(NN.alpha<0.003){if(!NN.fitted){NN.fitted=true;nnFit()}return}const a=NN.alpha;
for(let i=0;i<N.length;i++){const p=N[i];if(NN.hidden[p.cat])continue;for(let j=i+1;j<N.length;j++){const q=N[j];if(NN.hidden[q.cat])continue;let dx=q.x-p.x,dy=q.y-p.y,d2=dx*dx+dy*dy;
if(d2>640000)continue;if(d2<1){dx=Math.random()-.5;dy=Math.random()-.5;d2=1}const d=Math.sqrt(d2),min=p.r+q.r+10;let f=Math.min(6,(2600/d2))*a;if(d<min)f+=Math.min(3,(min-d)*.08);dx/=d;dy/=d;p.vx-=dx*f;p.vy-=dy*f;q.vx+=dx*f;q.vy+=dy*f}}
for(const l of L){const p=l.a,q=l.b;if(NN.hidden[p.cat]||NN.hidden[q.cat])continue;const dx=q.x-p.x,dy=q.y-p.y,d=Math.sqrt(dx*dx+dy*dy)||1;
const want=l.kind==='spine'?340+Math.sqrt(NN.d.cats[q.cat]||1)*55:l.kind==='member'?80+q.r*3:l.kind==='synapse'?140:180,k=l.kind==='meaning'?.002*(l.w||.6):l.kind==='synapse'?.008:.012;
const f=Math.max(-4,Math.min(4,(d-want)*k*a)),fx=dx/d*f,fy=dy/d*f;if(p.type!=='core'){p.vx+=fx;p.vy+=fy}if(q.type!=='core'){q.vx-=fx;q.vy-=fy}}
for(const n of N){if(n.type==='core'){n.x=0;n.y=0;n.vx=n.vy=0;continue}if(NN.drag&&NN.drag.n===n)continue;n.vx*=.78;n.vy*=.78;
const sp=Math.hypot(n.vx,n.vy);if(sp>12){n.vx*=12/sp;n.vy*=12/sp}if(!isFinite(n.vx)||!isFinite(n.vy)){n.vx=n.vy=0}n.x+=n.vx;n.y+=n.vy;if(!isFinite(n.x)||!isFinite(n.y)){n.x=(Math.random()-.5)*400;n.y=(Math.random()-.5)*400}}
NN.alpha*=.985;NN._ticks=(NN._ticks||0)+1;if(NN._ticks===240&&!NN.pan&&!NN.drag)nnFit()}
function nnFit(){const c=document.getElementById('nn-canvas');if(!c||!NN.nodes.length)return;let x0=1e9,y0=1e9,x1=-1e9,y1=-1e9;for(const n of NN.nodes){if(NN.hidden[n.cat])continue;x0=Math.min(x0,n.x-n.r);y0=Math.min(y0,n.y-n.r);x1=Math.max(x1,n.x+n.r);y1=Math.max(y1,n.y+n.r)}
const W=c.clientWidth,H=c.clientHeight-80,z=Math.max(.15,Math.min(2.2,Math.min(W/(x1-x0+120),H/(y1-y0+120))));const tx=(x0+x1)/2,ty=(y0+y1)/2+20/z,s=performance.now(),cx0=NN.cam.x,cy0=NN.cam.y,z0=NN.cam.z;
(function fly(){const k=Math.min(1,(performance.now()-s)/700),e=1-Math.pow(1-k,3);NN.cam.x=cx0+(tx-cx0)*e;NN.cam.y=cy0+(ty-cy0)*e;NN.cam.z=z0+(z-z0)*e;if(k<1)requestAnimationFrame(fly)})()}
function nnW2S(x,y,c){return [(x-NN.cam.x)*NN.cam.z+c.width/2/(window.devicePixelRatio||1),(y-NN.cam.y)*NN.cam.z+c.height/2/(window.devicePixelRatio||1)]}
function nnS2W(sx,sy,c){const W=c.width/(window.devicePixelRatio||1),H=c.height/(window.devicePixelRatio||1);return [(sx-W/2)/NN.cam.z+NN.cam.x,(sy-H/2)/NN.cam.z+NN.cam.y]}
function nnPick(sx,sy,c){const [wx,wy]=nnS2W(sx,sy,c);let best=null,bd=1e9;for(const n of NN.nodes){if(NN.hidden[n.cat])continue;const d=Math.hypot(n.x-wx,n.y-wy);if(d<n.r+6/NN.cam.z&&d<bd){bd=d;best=n}}return best}
function nnErr(e){if(!NN.errN){console.warn('neural net: skipped one item while drawing:',e)}NN.errN=(NN.errN||0)+1;NN.lastErr=String(e)}
function nnDraw(){const c=document.getElementById('nn-canvas');if(!c||CUR!=='neural')return;const dpr=window.devicePixelRatio||1,W=c.clientWidth,H=c.clientHeight;if(W<20)return;
if(c.width!==Math.round(W*dpr)||c.height!==Math.round(H*dpr)){c.width=Math.round(W*dpr);c.height=Math.round(H*dpr);NN.stars=null}
const x=c.getContext('2d');if(x.reset)x.reset();else{x.globalAlpha=1;x.globalCompositeOperation='source-over';x.shadowBlur=0}x.setTransform(dpr,0,0,dpr,0,0);
// background + stars
const bg=x.createRadialGradient(W/2,H/2,10,W/2,H/2,Math.max(W,H)*.75);bg.addColorStop(0,'#0b1424');bg.addColorStop(1,'#03050a');x.fillStyle=bg;x.fillRect(0,0,W,H);
if(!NN.stars)NN.stars=Array.from({length:260},()=>[Math.random()*W,Math.random()*H,Math.random()*1.3,Math.random()]);
for(const s of NN.stars){x.fillStyle=`rgba(180,210,255,${.15+.35*s[3]})`;x.fillRect(s[0],s[1],s[2],s[2])}
nnTick();if(!NN.fitted&&NN.nodes.length&&!NN.pan&&!NN.drag){NN._ft=(NN._ft||0)+1;if(NN._ft%20===1)nnFit()}const t=performance.now()/1000,z=NN.cam.z,sel=NN.sel,q=NN.q;
const nb=new Set();if(sel){nb.add(sel.id);for(const l of NN.links)if(l.a===sel||l.b===sel){nb.add(l.a.id);nb.add(l.b.id)}}
const dim=n=>(sel&&!nb.has(n.id))||(q&&!((n.label||'')+' '+(n.short||'')+' '+(n.tags||[]).join(' ')).toLowerCase().includes(q)&&n.type!=='core'&&n.type!=='hub');
// links
x.lineCap='round';
for(const l of NN.links){x.save();try{const p=l.a,r=l.b;if(!p||!r||NN.hidden[p.cat]||NN.hidden[r.cat])continue;const [x1,y1]=nnW2S(p.x,p.y,c),[x2,y2]=nnW2S(r.x,r.y,c);
const faded=dim(p)||dim(r);let col,w,al;
if(l.kind==='synapse'){col=nnColor(p.cat);w=1.2+(l.w||1)*.6+Math.min(3,(l.cofire||0)*.3);al=faded?.08:.85}
else if(l.kind==='meaning'){col='#58d6ff';w=.8+(l.w-.6)*6;al=faded?.04:.22+(l.w-.6)*1.2}
else if(l.kind==='spine'){col='#58d6ff';w=2;al=faded?.05:.35}else{col=nnColor(r.cat);w=.7;al=faded?.03:.18}
x.globalAlpha=al;x.strokeStyle=col;x.lineWidth=w*Math.max(.6,Math.min(1.6,z));if(l.kind==='synapse'&&!faded){x.shadowColor=col;x.shadowBlur=8}
x.beginPath();const mx=(x1+x2)/2+(y2-y1)*.08,my=(y1+y2)/2-(x2-x1)*.08;x.moveTo(x1,y1);x.quadraticCurveTo(mx,my,x2,y2);x.stroke();
// firing pulse along synapses
if(l.kind==='synapse'&&!faded){const ph=((t*.35+(String(l.s||'').length*7+String(l.t||'').length*3)%10/10)%1);const u=ph,px=(1-u)*(1-u)*x1+2*(1-u)*u*mx+u*u*x2,py=(1-u)*(1-u)*y1+2*(1-u)*u*my+u*u*y2;
x.globalAlpha=.9;x.fillStyle='#fff';x.shadowBlur=12;x.beginPath();x.arc(px,py,2*Math.max(.7,z),0,7);x.fill()}
// synapse label when zoomed
if(l.kind==='synapse'&&!faded&&z>1.1){x.globalAlpha=.8;x.shadowBlur=0;x.fillStyle='#c9d1d9';x.font='10px ui-monospace,monospace';x.textAlign='center';x.fillText(String(l.type||'').replace(/_/g,' '),mx,my-3)}
}catch(e){nnErr(e)}finally{x.restore()}}
// nodes
for(const n of NN.nodes){x.save();try{if(NN.hidden[n.cat]||!isFinite(n.x)||!isFinite(n.y))continue;const [sx,sy]=nnW2S(n.x,n.y,c),rr=Math.max(.5,n.r*z);if(sx<-60||sy<-60||sx>W+60||sy>H+60)continue;
const col=n.type==='core'?'#e6f7ff':n.type==='hub'?nnColor(n.cat):nnColor(n.cat),faded=dim(n)||n.old;
x.globalAlpha=faded?.15:1;
if(n.type==='core'){const pul=1+Math.sin(t*2)*.06;const g=x.createRadialGradient(sx,sy,0,sx,sy,rr*2.2*pul);g.addColorStop(0,'rgba(255,255,255,.95)');g.addColorStop(.3,'rgba(88,214,255,.8)');g.addColorStop(1,'rgba(88,214,255,0)');x.fillStyle=g;x.beginPath();x.arc(sx,sy,rr*2.2*pul,0,7);x.fill()}
else{const g=x.createRadialGradient(sx-rr*.3,sy-rr*.3,rr*.1,sx,sy,rr);g.addColorStop(0,'#ffffff');g.addColorStop(.25,col);g.addColorStop(1,hexA(col,.35));
x.shadowColor=col;x.shadowBlur=(n.type==='hub'?22:10)+(n===NN.hov||n===sel?14:0);x.fillStyle=g;x.beginPath();x.arc(sx,sy,rr,0,7);x.fill();
if(n.type==='hub'){x.shadowBlur=0;x.strokeStyle=hexA(col,.7);x.lineWidth=1.5;x.setLineDash([4,4]);x.beginPath();x.arc(sx,sy,rr+6*z,t%6.28,t%6.28+5.5);x.stroke();x.setLineDash([])}
if(n.boot){x.shadowBlur=0;x.strokeStyle='#fff';x.lineWidth=1.2;x.beginPath();x.arc(sx,sy,rr+3,0,7);x.stroke()}
if(n.violations>0){x.shadowBlur=0;x.fillStyle='#ff4d5e';x.beginPath();x.arc(sx+rr*.75,sy-rr*.75,Math.max(3,rr*.28),0,7);x.fill()}}
if(n===sel){x.shadowBlur=0;x.strokeStyle='#fff';x.lineWidth=2;x.beginPath();x.arc(sx,sy,rr+5,0,7);x.stroke()}
// labels
const show=n.type==='core'||n.type==='hub'||n===NN.hov||n===sel||(z>1.35&&!faded)||(q&&!faded&&n.type!=='hub');
if(show){x.shadowColor='#000';x.shadowBlur=6;x.fillStyle=n.type==='hub'?col:'#e6edf3';x.textAlign='center';
x.font=(n.type==='core'?'bold 14px':n.type==='hub'?'bold 12px':'11px')+' ui-monospace,monospace';const lb=n.label.length>34?n.label.slice(0,33)+'…':n.label;x.fillText(lb,sx,sy+rr+13)}
}catch(e){nnErr(e)}finally{x.restore()}}
// hover placard
if(NN.hov&&NN.hov!==sel&&NN.hov.type!=='core'){const n=NN.hov,[sx,sy]=nnW2S(n.x,n.y,c);const txt=n.type==='hub'?`${n.label} · ${NN.d.cats[n.cat]} nodes`:(n.short||n.label).slice(0,110);
x.save();x.font='12px ui-monospace,monospace';const w=Math.min(380,x.measureText(txt).width+24),px=Math.min(W-w-8,sx+14),py=Math.max(8,sy-40);
x.fillStyle='rgba(10,16,28,.92)';x.strokeStyle=nnColor(n.cat);x.lineWidth=1;rrect(x,px,py,w,26,6);x.fill();x.stroke();x.fillStyle='#e6edf3';x.textAlign='left';x.fillText(txt.length>52&&w>=380?txt.slice(0,52)+'…':txt,px+12,py+17);x.restore()}}
function nnPlacard(n){const el=document.getElementById('nn-card');if(!n||n.type==='core'){el.style.display='none';return}el.style.display='block';const col=nnColor(n.cat);
if(n.type==='hub'){const mem=NN.nodes.filter(m=>m.cat===n.cat&&m.type!=='hub').sort((a,b)=>b.r-a.r);el.innerHTML=`<div class=nnh style="color:${col}">${esc(n.label)}</div><div class=g>${mem.length} nodes · click one:</div>`+mem.map(m=>`<div class=nnrow onclick="nnFocus('${m.id}')">● ${esc(m.label.slice(0,60))}</div>`).join('');return}
const ln=NN.links.filter(l=>(l.a===n||l.b===n)&&(l.kind==='synapse'||l.kind==='meaning'));
el.innerHTML=`<div class=nnh style="color:${col}">${esc(n.label)}</div><div class=nnk><span class=badge style="border-color:${col};color:${col}">${esc(n.cat)}</span>${n.old?`<span class=badge style="color:#d29922">${esc(n.status)}</span>`:''}${n.slug?`<span class=g>${esc(n.slug)}</span>`:''}${n.boot?' <span class=badge>loads at boot</span>':''}</div>
${n.short&&n.short!==n.label?`<p>${esc(n.short)}</p>`:''}${n.long?`<details open><summary class=g>full text</summary><p class=nnlong>${esc(n.long)}</p></details>`:''}
<div class=kv style="margin:.6em 0">${n.type==='neuron'?`<span>weight</span><b>${n.weight}</b><span>times read</span><b>${n.reads}</b><span>consulted (30 days)</span><b>${n.consults}</b><span>reinforced</span><b>${n.reinforced}</b><span>violations</span><b class=${n.violations?'bad':''}>${n.violations}</b>${n.health!=null?`<span>health</span><b>${n.health}</b>`:''}${n.priority!=null?`<span>you priority</span><b>${n.priority}</b>`:''}`:
`<span>importance</span><b>${Math.round(n.weight/15)}</b><span>seen</span><b>${n.reads}×</b>${n.confidence!=null?`<span>confidence</span><b>${n.confidence}</b>`:''}${n.about?`<span>about</span><b>${esc(String(n.about))}</b>`:''}`}<span>content</span><b>${n.chars} chars</b><span>updated</span><b>${esc(n.updated||'')}</b></div>
${(n.tags||[]).length?`<div>${n.tags.map(t=>`<span class=badge>${esc(t)}</span>`).join(' ')}</div>`:''}
${ln.length?`<div class=g style="margin-top:.6em">connections (${ln.length})</div>`+ln.map(l=>{const o=l.a===n?l.b:l.a;return `<div class=nnrow onclick="nnFocus('${o.id}')"><span style="color:${l.kind==='synapse'?'#fff':'#58d6ff'}">${l.kind==='synapse'?'⟶ '+esc(l.type.replace(/_/g,' ')):'≈ '+Math.round(l.w*100)+'% similar'}</span> ${esc(o.label.slice(0,48))}</div>`}).join(''):''}`}
function nnFocus(id){const n=NN.byId[id];if(!n)return;NN.sel=n;nnPlacard(n);const s=performance.now(),x0=NN.cam.x,y0=NN.cam.y,z0=NN.cam.z,z1=Math.max(1.6,z0);
(function fly(){const k=Math.min(1,(performance.now()-s)/600),e=1-Math.pow(1-k,3);NN.cam.x=x0+(n.x-x0)*e;NN.cam.y=y0+(n.y-y0)*e;NN.cam.z=z0+(z1-z0)*e;if(k<1)requestAnimationFrame(fly)})()}
function nnReset(){NN.sel=null;nnPlacard(null);nnFit()}
function nnSearch(v){NN.q=(v||'').toLowerCase().trim();if(!NN.q)return;const hit=NN.nodes.find(n=>n.type!=='hub'&&n.type!=='core'&&((n.label||'')+' '+(n.short||'')).toLowerCase().includes(NN.q));if(hit&&event&&event.key==='Enter')nnFocus(hit.id)}
(function nnInit(){const c=document.getElementById('nn-canvas');if(!c)return;
c.addEventListener('wheel',e=>{e.preventDefault();const r=c.getBoundingClientRect(),sx=e.clientX-r.left,sy=e.clientY-r.top,[wx,wy]=nnS2W(sx,sy,c);const f=Math.exp(-e.deltaY*.0015);
NN.cam.z=Math.max(.15,Math.min(6,NN.cam.z*f));const [wx2,wy2]=nnS2W(sx,sy,c);NN.cam.x+=wx-wx2;NN.cam.y+=wy-wy2},{passive:false});
c.addEventListener('mousedown',e=>{const r=c.getBoundingClientRect(),sx=e.clientX-r.left,sy=e.clientY-r.top,n=nnPick(sx,sy,c);
if(n&&n.type!=='core'){NN.drag={n,moved:false};NN.alpha=Math.max(NN.alpha,.3)}else NN.pan={sx,sy,cx:NN.cam.x,cy:NN.cam.y,moved:false}});
window.addEventListener('mousemove',e=>{const r=c.getBoundingClientRect(),sx=e.clientX-r.left,sy=e.clientY-r.top;
if(NN.drag){const [wx,wy]=nnS2W(sx,sy,c);NN.drag.n.x=wx;NN.drag.n.y=wy;NN.drag.n.vx=NN.drag.n.vy=0;NN.drag.moved=true;return}
if(NN.pan){NN.cam.x=NN.pan.cx-(sx-NN.pan.sx)/NN.cam.z;NN.cam.y=NN.pan.cy-(sy-NN.pan.sy)/NN.cam.z;if(Math.abs(sx-NN.pan.sx)+Math.abs(sy-NN.pan.sy)>4)NN.pan.moved=true;return}
if(CUR==='neural'&&e.target===c){NN.hov=nnPick(sx,sy,c);c.style.cursor=NN.hov?'pointer':'grab'}});
window.addEventListener('mouseup',e=>{if(NN.drag){if(!NN.drag.moved){NN.sel=NN.drag.n;nnPlacard(NN.drag.n)}NN.drag=null}
else if(NN.pan){if(!NN.pan.moved){NN.sel=null;nnPlacard(null)}NN.pan=null}});
c.addEventListener('dblclick',e=>{const r=c.getBoundingClientRect(),n=nnPick(e.clientX-r.left,e.clientY-r.top,c);if(n)nnFocus(n.id);else nnReset()});
(function loop(){requestAnimationFrame(loop);if(CUR==='neural'&&(NN.drag||NN.pan||NN.alpha>0.003||NN.redraw||ecoTick('nn'))){NN.redraw=false;nnDraw()}})();
try{new ResizeObserver(()=>{NN.redraw=true}).observe(c)}catch(e){}
document.addEventListener('visibilitychange',()=>{NN.redraw=true});
setInterval(()=>{if(CUR==='neural')nnLoad(false)},60000)})();
if(CUR==='neural')nnLoad(false);

var BK=null,USB={dev:null,attachment:null,contents:'all',snap:null,kind:null};
async function bkLoad(){if(CUR!=='bk'&&!document.getElementById('usbmodal').classList.contains('open'))return;try{BK=await fetch('/backups').then(r=>r.json());bkRender();if(document.getElementById('usbmodal').classList.contains('open'))bkUsbRender()}catch(e){}}
setInterval(bkLoad,2000);
function bkRender(){const v=BK;if(!v)return;const b=v.backup||{},S=v.snapshots||[];
document.getElementById('bk-sub').textContent=`${S.length} snapshots · ${b.source||''} · checked ${ago(b.generated_at)}`+(v.snapjob.state==='running'?' · 📸 snapshot in progress…':v.snapjob.msg?' · '+v.snapjob.msg:'');
document.getElementById('bk-drive').innerHTML=`<div class=kv><span>status</span><b class=${b.drive_mounted?'ok':'bad'}>${b.drive_mounted?'● connected':'✖ '+esc(b.err||'not connected')}</b>
${b.drive?`<span>device</span><b>${esc(b.drive.device||'')}</b><span>free</span><b>${b.drive.free_gb} GB of ${b.drive.total_gb||'?'} GB</b>`:''}
<span>newest snapshot</span><b class=${b.newest_snap&&(Date.now()/1000-b.newest_snap)<36*3600?'ok':'warnc'}>${ago(b.newest_snap)}</b>
<span>schedule</span><b>${esc(typeof b.schedule==='object'?Object.entries(b.schedule||{}).map(([k,v])=>k+' '+v).join(', '):(b.schedule||'—'))}</b>
<span>Timeshift running now</span><b>${b.timeshift_running?'yes':'no'}</b><span>mode</span><b>${esc(b.mode||'RSYNC')}</b></div>
${b.drive&&b.drive.total_gb?`<div class=bigbar><i style="width:${100-100*b.drive.free_gb/b.drive.total_gb}%"></i></div><div class=g>${(100-100*b.drive.free_gb/b.drive.total_gb).toFixed(0)}% used</div>`:''}`;
document.getElementById('bk-n').textContent=`(${S.length})`+(v.all_size&&v.all_size.state==='ok'?' · all together '+gb(v.all_size.bytes):v.all_size&&v.all_size.state==='measuring'?' · measuring all…':'');
const TG={O:'on-demand',D:'daily',W:'weekly',M:'monthly',H:'hourly',B:'boot'};
document.getElementById('bk-list').innerHTML=S.map(x=>`<div class=snaprow><div><b style="color:#e6edf3">${esc(x.name.replace('_',' ').replace(/-(\d\d)-(\d\d)$/,':$1:$2'))}</b><div class=g>${esc(x.desc||'')}</div></div>
<span class=g>${ago(x.time)}</span><span class=tg title="${esc((x.tags||'').split('').map(t=>TG[t]||t).join(', '))}">${esc(x.tags||'·')}</span>
<span>${x.size?x.size.state==='ok'?gb(x.size.bytes):x.size.state==='measuring'?'<span class=g>measuring…</span>':'<span class=bad>?</span>':`<button onclick="bkSize('${jq(x.name)}')">📏 size</button>`}</span>
<button class=usbbtn style="padding:.25em .7em" onclick="bkUsbOpen('snap','${jq(x.name)}')">🔌 USB</button></div>`).join('')||'<div class=none>no snapshots found yet</div>';
document.getElementById('bk-guide').textContent=v.restore_txt;kitRender(v.kit);
document.getElementById('bk-dumps').innerHTML=(v.dumps||[]).map(d=>`<div class=snaprow style="grid-template-columns:1fr auto auto"><span>${esc(d.file)}</span><span class=g>${gb(d.size)}</span><span class=g>${ago(d.time)}</span></div>`).join('')||'<div class=none>no brain dumps found in ~/monolith/backups</div>';
const j=v.usbjob;document.getElementById('bk-usbjob').innerHTML=j.state==='idle'?'':`<div class="sc" style="border-color:${j.state==='failed'?'#f85149':j.state==='done'?'#3fb950':'#a371f7'}"><b>🔌 Restore USB: ${esc(j.stage)}</b><div class=bigbar><i style="width:${j.pct}%"></i></div><div class=g>${j.pct}% · ${esc(j.msg)}</div></div>`}
const KLBL={ready:'✓ ready',missing:'not yet',failed:'✖ failed',downloading:'⬇ ',verifying:'🔒 checking ',extracting:'📦 unpacking',resolving:'🔎 finding',queued:'⏳ queued'};
function kitRender(k){if(!k)return;
document.getElementById('kit-sub').textContent=`${k.ready}/${k.total} ready · ${gb(k.bytes)} · ${gb(k.free)} free`+(k.verify&&k.verify.at?` · verified ${ago(k.verify.at)}`:'');
document.getElementById('kit-list').innerHTML=k.rows.map(r=>{const busy=['downloading','verifying','extracting','resolving'].includes(r.state);
return `<div class=kitrow title="${esc(r.why)}"><span class=ki>${r.icon}</span><div><span class=nm>${esc(r.name)}</span> <span class=g>· ${esc(r.group)}${r.ver?' · '+esc(r.ver):''}</span>
${busy?`<div class=bigbar><i style="width:${r.pct}%"></i></div>`:''}<div class=g style="font-size:.9em;${r.state==='failed'?'color:#ffa198':''}">${esc(r.msg||r.why)}${busy&&r.speed?' · '+esc(r.speed)+(r.eta?' · '+esc(r.eta)+' left':''):''}</div></div>
<span class=g>${r.size?gb(r.size):r.est?'~'+gb(r.est):''}</span><span style="display:flex;gap:.3em;align-items:center"><span class="kst ${r.state}">${KLBL[r.state]||r.state}${busy&&r.state!=='resolving'&&r.state!=='extracting'?r.pct+'%':''}</span>
${busy||r.state==='queued'?'':`<button onclick="kitAct('get',['${r.id}'])" title="${r.state==='ready'?'check for a newer version':'get it'}">${r.state==='ready'?'⟳':'⬇'}</button>`}</span></div>`}).join('');
document.getElementById('kit-scan').textContent=k.scan_at?'scanned '+ago(k.scan_at):'scanning…';
document.getElementById('kit-found').innerHTML=(k.found||[]).map(f=>`<div class=kitrow style="grid-template-columns:1.7em 1fr auto auto"><span class=ki>${f.zorin?'🟦':'💿'}</span><div style="overflow:hidden"><span class=nm>${esc(f.path.split('/').pop())}</span><div class=g style="font-size:.85em;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(f.path)}</div>${f.job&&f.job.state!=='ready'?`<div class=g>${esc(f.job.state)} ${f.job.pct||0}% ${esc(f.job.msg||'')}</div>`:''}</div>
<span class=g>${gb(f.size)}</span>${f.inkit||(f.job&&f.job.state==='ready')?'<span class="kst ready">✓ in kit</span>':`<button onclick="kitAct('add',['${jq(f.path)}'])">➕ add</button>`}</div>`).join('')||'<div class=none>no ISO files found yet</div>'}
async function kitAct(a,ids){toast(await post('/kit',{action:a,ids:ids||[]}));bkLoad()}
async function bkSnap(){const c=document.getElementById('bk-comment').value;toast(await post('/snapnow',{comment:c}));bkLoad()}
async function bkSize(n){toast(await post('/snapsize',{name:n}));bkLoad()}
function bkUsbOpen(contents,snap){USB.contents=contents;USB.snap=snap||null;document.getElementById('usbmodal').classList.add('open');bkLoad()}
function bkUsbClose(){document.getElementById('usbmodal').classList.remove('open')}
function bkUsbRender(){const v=BK;if(!v)return;const el=document.getElementById('usbbody');const ae=document.activeElement;if(ae&&ae.id==='usbconfirm')return;
const devs=v.usb||[];if(USB.dev&&!devs.some(d=>d.dev===USB.dev&&d.attachment===USB.attachment)){USB.dev=null;USB.attachment=null}
const sz=USB.contents==='snap'?(v.snapshots.find(x=>x.name===USB.snap)||{}).size:USB.contents==='all'?v.all_size:{state:'ok',bytes:0};
const K=v.kit||{};if(USB.kind===null)USB.kind=K.ventoy?'kit':'mint';if(USB.kind==='kit'&&!K.ventoy)USB.kind='mint';
const base=USB.kind==='kit'?(K.bytes||0)+1e9:3.2e9;const need=base+((sz&&sz.state==='ok')?sz.bytes*1.06+512*1048576:0);const d=devs.find(x=>x.dev===USB.dev);
el.innerHTML=`<div class=g>STICK TYPE</div><div class=optrow>
<label style="${K.ventoy?'':'opacity:.45'}"><input type=radio name=uk ${USB.kind==='kit'?'checked':''} ${K.ventoy?'':'disabled'} onclick="USB.kind='kit';bkUsbRender()"> 🧰 <b>Full rescue kit</b> — boot menu with every tool, fully offline (${gb(K.bytes||0)})${K.ventoy?'':' · get Ventoy first'}</label>
<label><input type=radio name=uk ${USB.kind==='mint'?'checked':''} onclick="USB.kind='mint';bkUsbRender()"> 🐧 Linux Mint only (3.2 GB)</label></div>
${USB.kind==='kit'?`<p>Installs <b>Ventoy</b> from the kit, then copies <b>${(K.rows||[]).filter(r=>r.state==='ready').length} ready tools</b> (${(K.rows||[]).filter(r=>r.state==='ready').map(r=>esc(r.name)).join(', ')}). Boot menu picks any of them. No internet needed.${USB.contents!=='live'?' Plus a <b>MONOLITH-RESTORE</b> partition with your snapshots.':''}</p>`:`<p>Builds a stick that boots <b>Linux Mint ${esc(v.mint)}</b> (Timeshift built in)${USB.contents!=='live'?' plus a <b>MONOLITH-RESTORE</b> partition with your snapshots':''}. ${v.iso_saved?'<span class=ok>Mint ISO already saved ✓</span>':'The Mint ISO (~3 GB) downloads first and is checked against Mint\'s official SHA-256.'}</p>`}
<div class=g>WHAT GOES ON THE STICK</div><div class=optrow>
<label><input type=radio name=uc ${USB.contents==='live'?'checked':''} onclick="USB.contents='live';bkUsbRender()"> no snapshots</label>
<label><input type=radio name=uc ${USB.contents==='snap'?'checked':''} onclick="USB.contents='snap';USB.snap=USB.snap||(BK.snapshots[0]||{}).name;bkUsbRender()"> + one snapshot</label>
<label><input type=radio name=uc ${USB.contents==='all'?'checked':''} onclick="USB.contents='all';bkUsbRender()"> + EVERY snapshot</label></div>
${USB.contents==='snap'?`<select onchange="USB.snap=this.value;bkUsbRender()" style="background:#0d1117;color:#c9d1d9;border:var(--bw,1px) solid #30363d;border-radius:calc(6px*var(--rk,1));padding:.3em">${v.snapshots.map(x=>`<option ${x.name===USB.snap?'selected':''}>${x.name}</option>`).join('')}</select>`:''}
${USB.contents!=='live'?`<div style="margin:.4em 0">size needed: ${sz&&sz.state==='ok'?'<b>'+gb(need)+'</b>':sz&&sz.state==='measuring'?'<span class=g>measuring snapshot size…</span>':`<button onclick="bkSize('${USB.contents==='all'?'ALL':USB.snap}')">📏 measure it</button>`}</div>`:'<div style="margin:.4em 0">size needed: <b>'+gb(base)+'</b></div>'}
<div class=g style="margin-top:.6em">PICK THE USB STICK</div>${devs.length?devs.map(x=>`<div class="usbdev ${x.dev===USB.dev?'sel':''}" onclick="USB.dev=this.dataset.dev;USB.attachment=this.dataset.attachment;bkUsbRender()" data-dev="${esc(x.dev)}" data-attachment="${esc(x.attachment)}"><b>${esc(x.model)}</b> · ${gb(x.size)} · <span class=g>${esc(x.dev)} ${x.serial?'· …'+esc(x.serial):''}${x.mounted.length?' · open at '+esc(x.mounted.join(', ')):''}</span>
${x.size<need?` <span class=bad>too small</span>`:''}</div>`).join(''):'<div class=none>plug in a USB stick — it shows up here within 2 seconds</div>'}
${d?`<div class=danger>⚠ EVERYTHING on <b>${esc(d.model)} (${gb(d.size)}, ${esc(d.dev)})</b> will be ERASED. MONOLITH's own disks are never offered here.<br>Type <b>ERASE ${esc(d.name)}</b> to confirm:</div>
<div style="display:flex;gap:.6em"><input id=usbconfirm placeholder="ERASE ${esc(d.name)}"><button class=usbbtn onclick="bkUsbGo()">🔌 Make the restore stick</button></div>`:''}
${v.usbjob.state!=='idle'?`<div style="margin-top:.8em"><b>${esc(v.usbjob.stage)}</b><div class=bigbar><i style="width:${v.usbjob.pct}%"></i></div><div class=g>${v.usbjob.pct}% · ${esc(v.usbjob.msg)}</div></div>`:''}`}
async function bkUsbGo(){const c=document.getElementById('usbconfirm').value;toast(await post('/makeusb',{dev:USB.dev,attachment:USB.attachment,contents:USB.contents,snap:USB.snap,confirm:c,kind:USB.kind}));document.getElementById('usbconfirm').blur();bkLoad()}

// ── 1.1.0: Needle command box. The model only picks the action; this code does it. ──
const ND={st:null,busy:false,hist:[]};
function ndHide(){document.getElementById('ndpop').classList.remove('open');document.getElementById('nd').classList.remove('open');document.getElementById('ndw').classList.remove('on');document.getElementById('ndbg').classList.remove('on');const q=document.getElementById('ndq');if(document.activeElement===q)q.blur()}
function ndOpen(){document.getElementById('ndw').classList.add('on');document.getElementById('ndbg').classList.add('on');const q=document.getElementById('ndq');q.focus();ndHelp()}
function ndShow(html){const p=document.getElementById('ndpop');p.innerHTML=html;p.classList.add('open');document.getElementById('nd').classList.add('open')}
const ndEsc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'})[c]);
async function ndStatus(){try{ND.st=await fetch('/needle/status').then(r=>r.json());const d=document.getElementById('ndd');
d.className='ndd '+ND.st.state;d.title='Needle: '+ND.st.msg+(ND.st.load_s?` (loaded in ${ND.st.load_s}s)`:'')}catch(e){}}
function ndHelp(force){if(!force&&ND.hist.length)return ndShowHist();const s=ND.st||{};
ndShow(`<b>🪡 Needle</b> <span class=g>${ndEsc(s.msg||'')}</span>
<div class=ndh>Say it the way you'd say it:</div>
<div class=ndr><code>put on some jazz</code> · <code>next song</code> · <code>pause</code> · <code>volume 40</code></div>
<div class=ndr><code>switch to synthwave theme</code> · <code>open the logs</code></div>
<div class=ndr><code>load monolith</code> · <code>unload monolith to free vram</code> · <code>pull llama3.2:3b</code></div>
<div class=ndr><code>look up penicillin</code> · <code>how hot is the cpu</code> · <code>how much vram</code></div>
<div class=ndh>The same commands work typed into 🤖 AI Chat (MONOLITH FAST and MONOLITH HIGH). Esc closes this bar. Model folder: ${ndEsc(s.dir||'~/monolith/models/needle')}</div>`)}
function ndShowHist(){ndShow(ND.hist.slice(-4).map(h=>`<div class=ndr><span class=g>›</span> ${ndEsc(h.q)}<br>${h.html}</div>`).join('<hr style="border:0;border-top:1px solid #30363d">'))}
function ndCall(c){const a=c.arguments||{};return `<code>${ndEsc(c.name)}(${Object.entries(a).map(([k,v])=>k+'='+ndEsc(JSON.stringify(v))).join(', ')})</code>`}
async function ndAct(a){
// A music request and its wake notification can arrive on different connections.
// Apply the wake first and discard play requests overtaken by a newer activation.
if(a.wake_at)hoWake(a.wake_at);
if(a.do==='play_station'||a.do==='next_song'){
 const commandAt=Number.isFinite(a.t)?Math.floor(a.t*1000):Date.now();
 if((a.wake_at||commandAt)<HO.wakeAt)return;
 // Voice play follows its own wake but precedes any later wake, even after slow recognition.
 const playAt=a.wake_at?a.wake_at+0.5:commandAt;
 if(a.do==='next_song')await muNext(playAt);
 else if(a.station)await muPlayStation(a.station,null,playAt);
 else await muResume(playAt);
 return;
}
if(a.do==='pause_music'){muPause();return}
if(a.do==='set_volume'){const v=Math.max(0,Math.min(100,+a.level||0))/100;muVol(v);muKnob();return}
if(a.do==='set_theme'){if(a.theme&&a.theme!==THEME)setTimeout(()=>themeSet(a.theme),900);return}
if(a.do==='open_tab'){if(a.tab)tab(a.tab);return}
if(a.do==='set_visualizer'){const i=VZ.list.findIndex(v=>v.name.toLowerCase()===String(a.name||'').toLowerCase());if(i>=0){const v=VZ.list[i];if(v.init)v.init();vzOpen(i);vzSave()}return}
if(a.do==='search_library'){LIBSEC='kiwix';tab('lib');const f=document.getElementById('f-lib');if(f)f.src=a.url;return}}
async function ndGo(confirmCall){const q=document.getElementById('ndq');const text=q.value.trim();if(ND.busy||(!text&&!confirmCall))return;
ND.busy=true;const d=document.getElementById('ndd');const was=d.className;d.className='ndd loading';
let r;try{const res=await fetch('/needle',{method:'POST',headers:{'X-Mono':'1','Content-Type':'application/json'},body:JSON.stringify(confirmCall?{text,confirm:confirmCall}:{text})});r=await res.json()}
catch(e){r={msg:'the dashboard did not answer'}}ND.busy=false;d.className=was;
let html='';
if(r.ask){ND.pending=r.ask;html=`🤔 ${ndEsc(r.msg)} ${ndCall(r.ask)}<br><button onclick="ndGo(ND.pending)">Do it</button><button onclick="ndHide()">No</button>`}
else if(r.calls&&r.calls.length){html=r.calls.map(ndCall).join(' ')+(r.conf!=null?` <span class=g>${Math.round(r.conf*100)}%</span>`:'')+(r.ms!=null?` <span class=g>${r.ms} ms</span>`:'')+(r.msg?`<br>✅ ${ndEsc(r.msg)}`:'<br>✅ done');
for(const a of (r.acts||[])){try{await ndAct(a)}catch(e){html+=`<br>⚠ ${ndEsc(a.do)} failed in the page: ${ndEsc(e.message)}`}}
q.value=''}
else{html=(r.none?'🤷 ':'⚠ ')+ndEsc(r.msg||'no answer')}
ND.hist.push({q:confirmCall?('(confirmed) '+(text||confirmCall.name)):text,html});if(ND.hist.length>20)ND.hist.shift();ndShowHist();
ndStatus()}
document.addEventListener('keydown',e=>{if(e.key==='/'&&!/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName)&&!document.activeElement.isContentEditable){e.preventDefault();ndOpen()}});
ndStatus();setInterval(ndStatus,15000);
// ── 1.3.0: Hey MONOLITH (separate voice service on localhost:8870). One live stream (/events, ~15 a second) feeds the mic
// button and level bar. If the service isn't running the mic shows grey "offline" and we look again every 10 s.
var HO={base:'http://127.0.0.1:8870',es:null,up:false,at:null,wakeAt:0,seenWake:null,lockUntil:0,retry:null,
 pointer:null,down:false,remotePtt:false,ownsPtt:false,sent:false,sending:false,releaseRetry:null};
function hoWake(stamp){
 if(!Number.isSafeInteger(stamp)||stamp<=HO.wakeAt)return;
 HO.wakeAt=stamp;
 if(typeof muStartWake==='function')muStartWake(stamp);
 if(stamp>=MU.lastPlayAt)muPause(stamp);
}
function hoAudio(){
 muVoiceCapture(HO.down||HO.remotePtt||(HO.up&&HO.ownsPtt));
}
const HO_PHASE={off:'OFFLINE',muted:'MUTED',listening:'ARMED',hearing:'CHECKING',lock:'WAKE OK',awake:'COMMAND',ptt:'PTT LIVE',
 thinking:'THINKING',speaking:'SPEAKING',error:'MIC ERR',waiting:'WAITING',starting:'STARTING'};
function hoPhase(v){
 if(!v){HO.seenWake=null;HO.lockUntil=0;return 'off'}
 if(Number.isSafeInteger(v.wake_at)){
  const now=Date.now();
  // Baseline the first snapshot. A reconnect must not light the panel for an old wake.
  if(HO.seenWake!==null&&v.wake_at>HO.seenWake&&Math.abs(now-v.wake_at)<1500)HO.lockUntil=now+900;
  HO.seenWake=v.wake_at;
 }
 if(v.ptt)return 'ptt';
 if(v.muted)return 'muted';
 if(v.state==='error'||v.state==='waiting')return v.state;
 if(Date.now()<HO.lockUntil)return 'lock';
 return Object.hasOwn(HO_PHASE,v.state)?v.state:'listening';
}
function hoView(v){
 if(v)hoWake(v.wake_at);
 const b=document.getElementById('homic'),lv=document.getElementById('holv'),gt=document.getElementById('hogt'),label=document.getElementById('hophase');
 if(!b)return;
 const phase=hoPhase(v),name=HO_PHASE[phase];
 b.className='homic '+phase;
 b.ariaPressed=String(!!(v&&v.ptt));
 if(label.textContent!==name)label.textContent=name;
 if(!v){
  HO.at=null;HO.remotePtt=false;hoRelease();hoAudio();
  b.title='Hey MONOLITH is off: systemctl --user start hey-monolith (or install it once with sudo python3 hey-monolith.py --install)';
  lv.style.width='0';gt.style.display='none';return;
 }
 HO.remotePtt=!!v.ptt;hoAudio();
 if(HO.ownsPtt&&!HO.down)hoSyncPtt();
 b.title='Hey MONOLITH: '+name.toLowerCase()+' · hold mouse, Space, or Enter to talk · right-click to '+(v.muted?'unmute':'mute');
 const metering=!v.muted||v.ptt;
 lv.style.width=(metering?Math.round((v.bar||0)*100):0)+'%';
 gt.style.display=metering?'block':'none';gt.style.left='clamp(0px,'+Math.round((v.gate||0)*100)+'%,calc(100% - 1px))';
 if(HO.at!=null&&v.at&&v.at!==HO.at&&(v.heard||v.reply))toast('🎙 '+(v.heard||'')+(v.reply?' → '+v.reply:''));
 HO.at=v.at||0;
}
function hoConnect(){clearTimeout(HO.retry);if(HO.es){try{HO.es.close()}catch(e){}HO.es=null}
fetch(HO.base+'/level',{cache:'no-store'}).then(r=>r.json()).then(v=>{HO.up=true;hoView(v);
 if(!window.EventSource){HO.retry=setTimeout(hoConnect,1000);return}
 const es=new EventSource(HO.base+'/events');HO.es=es;es.onmessage=e=>{try{hoView(JSON.parse(e.data))}catch(_){}};
 es.onerror=()=>{es.close();if(HO.es===es)HO.es=null;HO.up=false;hoView(null);HO.retry=setTimeout(hoConnect,10000)}})
.catch(()=>{HO.up=false;hoView(null);HO.retry=setTimeout(hoConnect,10000)})}
async function hoPost(path,body){
 const abort=new AbortController(),timer=setTimeout(()=>abort.abort(),3000);
 try{
  const r=await fetch(HO.base+path,{method:'POST',headers:{'X-Mono':'1','Content-Type':'application/json'},
   body:JSON.stringify(body||{}),signal:abort.signal,keepalive:path==='/ptt'&&!body.down});
  return r.ok;
 }catch(e){return false}finally{clearTimeout(timer)}
}
async function hoSyncPtt(){
 if(!HO.ownsPtt||HO.sending||!HO.up||HO.releaseRetry!==null)return;
 const down=HO.down;
 if(down===HO.sent)return;
 HO.sending=true;
 const ok=await hoPost('/ptt',{down});
 HO.sending=false;
 if(ok){
  HO.sent=down;
  if(!down&&!HO.down){HO.ownsPtt=false;HO.remotePtt=false}
 }else{
  // A lost acknowledgement can still mean the daemon applied the request.
  HO.sent=null;
  if(down){HO.down=false;HO.pointer=null;toast('🎙 Hey MONOLITH did not confirm push-to-talk')}
  else if(!HO.down){
   HO.releaseRetry=setTimeout(()=>{HO.releaseRetry=null;hoSyncPtt()},1500);
  }
 }
 hoAudio();
 if(HO.ownsPtt&&HO.down!==HO.sent)hoSyncPtt();
}
function hoRelease(){
 if(!HO.down)return;
 HO.down=false;HO.pointer=null;hoAudio();hoSyncPtt();
}
function hoHold(id){
 if(HO.down)return;
 if(!HO.up){toast('🎙 Hey MONOLITH is offline');return}
 if(HO.remotePtt&&!HO.ownsPtt)return;
 HO.down=true;HO.ownsPtt=true;HO.pointer=id;
 hoAudio();hoSyncPtt();
}
function hoPtt(e,down){
 if(!down){if(e.pointerId===HO.pointer)hoRelease();return}
 if(e.button!==0||e.isPrimary===false||HO.down)return;
 e.preventDefault();
 hoHold(e.pointerId);
 if(HO.pointer===e.pointerId){try{e.currentTarget.setPointerCapture(e.pointerId)}catch(_){}}
}
function hoKey(e,down){
 if(e.key!==' '&&e.key!=='Enter')return;
 e.preventDefault();e.stopPropagation();
 const id='key:'+e.key;
 if(down){if(!e.repeat)hoHold(id)}
 else if(HO.pointer===id)hoRelease();
}
window.addEventListener('blur',hoRelease);
document.addEventListener('visibilitychange',()=>{if(document.hidden)hoRelease()});
window.addEventListener('pagehide',()=>{
 hoRelease();
 // Browsers can freeze this page before an outstanding press acknowledges.
 if(HO.ownsPtt)hoPost('/ptt',{down:false});
});
hoConnect();
// Keep the actual playback tab reachable even when the browser throttles timers in background tabs.
const musicTab={id:Array.from(crypto.getRandomValues(new Uint32Array(4)),n=>n.toString(16).padStart(8,'0')).join(''),
    desired:'',registered:'',reporting:false,polling:false,owned:false,closed:false};
function musicBrowserPost(kind,fields={}){
    return fetch('/music/browser/'+kind,{method:'POST',headers:{'Content-Type':'application/json','X-Mono':'1'},
        body:JSON.stringify({tab:musicTab.id,...fields}),cache:'no-store',keepalive:kind==='leave'}).then(r=>{
        if(!r.ok)throw Error('dashboard music control unavailable');
        return r.json();
    });
}
function musicBrowserPlaying(){
    if(musicTab.closed||!muOn()||!MU.st||MU.st!=='gen'&&MU.el.readyState<3)return;
    const tid=MU.st==='gen'?'':MU.queue[MU.qi]?.tid||'';
    const next_tid=MU.st==='gen'?'':MU.queue[MU.qi+1]?.tid||'';
    musicTab.desired=JSON.stringify({started:MU.localStarted||0,station:MU.st,tid,next_tid});
    if(musicTab.desired!==musicTab.registered&&!musicTab.reporting)musicBrowserRegister();
}
async function musicBrowserRegister(){
    musicTab.reporting=true;
    try{
        while(!musicTab.closed&&musicTab.desired&&musicTab.registered!==musicTab.desired){
            const sent=musicTab.desired;
            const r=await musicBrowserPost('claim',JSON.parse(sent));
            if(musicTab.closed)return;
            if(!r.owner){
                if(sent!==musicTab.desired)continue;
                musicTab.owned=false;musicTab.registered=sent;muPause(0,false);return;
            }
            musicTab.registered=sent;musicTab.owned=true;
            if(!musicTab.polling)musicBrowserPoll();
        }
    }catch(_){
        if(!musicTab.closed)setTimeout(musicBrowserPlaying,1500);
    }finally{musicTab.reporting=false}
}
async function musicBrowserExecute(a){
    if(Date.now()-a.t*1000>5000)return 'The playback request expired before the dashboard could apply it.';
    if(a.wake_at&&a.wake_at<HO.wakeAt)return 'A newer wake replaced that playback request.';
    const gen=MU.playId;
    const previous=MU.st==='gen'?null:MU.queue[MU.qi]?.tid;
    await ndAct(a);
    if(a.do==='pause_music')return 'Music paused.';
    if(a.do==='set_volume')return 'Volume set to '+Math.round(MU.vol*100)+' percent.';
    if(a.station&&a.station!==MU.st)return 'That station did not start.';
    if(!MU.st)return 'The dashboard has no active song.';
    // HTMLMediaElement.play resolves only when this element actually starts playing.
    if(MU.st!=='gen'&&!MU.paused&&MU.playId===gen+1)await MU.el.play();
    if(!muOn())return 'The dashboard did not start playback.';
    if(a.do==='next_song'&&previous&&previous===MU.queue[MU.qi]?.tid&&MU.st!=='gen')
        return 'This playlist only has one available track.';
    return (a.do==='next_song'?'Skipped to ':'Playing ')+(MU.tt||'the music')+'.';
}
async function musicBrowserPoll(){
    musicTab.polling=true;
    try{
        while(!musicTab.closed&&musicTab.owned){
            const r=await musicBrowserPost('poll');
            if(musicTab.closed)return;
            if(!r.owner){
                if(musicTab.reporting)continue;
                musicTab.owned=false;musicTab.registered=musicTab.desired;muPause(0,false);return;
            }
            if(r.action){
                let msg;
                try{msg=await musicBrowserExecute(r.action)}
                catch(_){msg='The dashboard could not play that request.'}
                await musicBrowserPost('ack',{seq:r.action.seq,msg});
            }
        }
    }catch(_){
        if(!musicTab.closed&&musicTab.owned)setTimeout(()=>{if(!musicTab.polling&&musicTab.owned&&!musicTab.closed)musicBrowserPoll()},1000);
    }finally{musicTab.polling=false}
}
window.addEventListener('pagehide',()=>{
    musicTab.closed=true;
    if(musicTab.owned||musicTab.reporting)musicBrowserPost('leave').catch(()=>{});
    musicTab.owned=false;musicTab.registered='';
});
window.addEventListener('pageshow',e=>{if(e.persisted){musicTab.closed=false;musicBrowserPlaying()}});

// ── 1.1.2: run commands that came from AI Chat (the chat's MONOLITH filter queues them on the server) ──
let musicStartTicket=null;
function muStartWake(stamp){
    if(musicStartTicket?.at&&stamp>musicStartTicket.at)muClearWebStart(musicStartTicket);
}
async function muStartPost(ticket,op){
    const r=await fetch('/music/web-start',{method:'POST',headers:{'Content-Type':'application/json','X-Mono':'1'},
        body:JSON.stringify({tab:musicTab.id,ticket,op})});
    return r.ok?r.json():{ok:false};
}
function muClearWebStart(ticket){
    if(musicStartTicket!==ticket)return;
    clearTimeout(ticket.timer);
    musicStartTicket=null;
    document.getElementById('mu-voice-start').style.display='none';
}
async function muAllowWebStart(){
    const ticket=musicStartTicket;if(!ticket||ticket.finishing)return;
    try{
        // resume() must be called during a trusted click when autoplay is blocked.
        if(!muInit())return muClearWebStart(ticket);
        await MU.ctx.resume();
        if(musicStartTicket!==ticket||ticket.finishing)return;
        ticket.finishing=true;
        const grant=await muStartPost(ticket.key,'consume');
        if(grant.ok&&(!HO.wakeAt||grant.at>=HO.wakeAt)){
            if(grant.tid){
                const tracks=await muList(grant.station);
                if(!tracks.some(t=>t.tid===grant.tid)){
                    toast('The requested track is no longer in this station.');
                    return muClearWebStart(ticket);
                }
            }
            if(musicStartTicket!==ticket||HO.wakeAt>grant.at)return muClearWebStart(ticket);
            await muPlayStation(grant.station,grant.tid,grant.at+0.5);
        }
        muClearWebStart(ticket);
    }catch(e){if(musicStartTicket===ticket)ticket.finishing=false}
}
async function muOfferWebStart(key){
    if(!/^[a-f0-9]{32}$/.test(key)||musicStartTicket?.key===key)return;
    const ticket={key,finishing:false};
    musicStartTicket=ticket;
    try{
        const claim=await muStartPost(key,'claim');
        if(musicStartTicket!==ticket)return;
        if(!claim.ok||claim.at<HO.wakeAt)return muClearWebStart(ticket);
        ticket.at=claim.at;
        ticket.timer=setTimeout(()=>muClearWebStart(ticket),90000);
        tab('music');muSelect(claim.station);
        const button=document.getElementById('mu-voice-start');
        button.textContent=claim.station==='gen'?'Start synth':'Start music';
        button.style.display='';
        muAllowWebStart();
    }catch(e){muClearWebStart(ticket)}
}
const musicLaunch=new URL(location.href);
window.addEventListener('pagehide',()=>{
    if(!musicStartTicket||musicStartTicket.finishing)return;
    fetch('/music/web-start',{method:'POST',headers:{'Content-Type':'application/json','X-Mono':'1'},
        body:JSON.stringify({tab:musicTab.id,ticket:musicStartTicket.key,op:'release'}),keepalive:true}).catch(()=>{});
});
if(musicLaunch.searchParams.has('music-start')){
    const key=musicLaunch.searchParams.get('music-start');
    musicLaunch.searchParams.delete('music-start');history.replaceState(null,'',musicLaunch);
    muOfferWebStart(key);
}
ND.actLast=null;async function ndPoll(){if(document.hidden)return;try{if(ND.actLast==null){const v0=await fetch('/needle/acts?peek=1').then(r=>r.json());ND.actLast=Math.max(0,v0.last-20000);}
const v=await fetch('/needle/acts?after='+ND.actLast).then(r=>r.json());if(v.music_offer&&!document.hidden)muOfferWebStart(v.music_offer);for(const a of v.acts){ND.actLast=Math.max(ND.actLast,a.id);try{await ndAct(a)}catch(e){}toast('🪡 from AI Chat: '+a.do.replace('_',' '))}ND.actLast=Math.max(ND.actLast,v.last)}catch(e){}}
setInterval(ndPoll,1000);ndPoll();

// ── 1.1.3: FULL-PAGE VISUALIZER. Framework: VZ.list holds visualizations; each gets the live audio (spectrum, waveform,
// bass/mid/treble, beats). Colours are hex so every theme recolours them. Light: canvas 2D, capped resolution, stops when hidden.
var VZ={on:false,i:0,list:[],t0:0,last:0,hud:0,a:null,avg:0,beatT:0,slots:12};
function vzReg(v){VZ.list.push(v)}
function vzAudio(){const A=VZ.a||(VZ.a={spec:new Uint8Array(1024),wave:new Uint8Array(2048),bass:0,mid:0,treb:0,level:0,beat:0,live:false});
const on=MU.ctx&&muOn();A.live=!!on;
if(on){if(!MU.van){MU.van=MU.ctx.createAnalyser();MU.van.fftSize=2048;MU.van.smoothingTimeConstant=.72;MU.out.connect(MU.van)}
MU.van.getByteFrequencyData(A.spec);MU.van.getByteTimeDomainData(A.wave)}
else{const t=performance.now()/1000;for(let i=0;i<1024;i++)A.spec[i]=Math.max(0,40*Math.exp(-i/90)*(.6+.4*Math.sin(t*1.3+i*.05)));for(let i=0;i<2048;i++)A.wave[i]=128+10*Math.sin(t*2+i*.02)}
const band=(a,b)=>{let s=0;for(let i=a;i<b;i++)s+=A.spec[i];return s/(b-a)/255};
const e=(k,v,sp)=>A[k]+=(v-A[k])*sp;e('bass',band(1,10),.5);e('mid',band(10,90),.4);e('treb',band(90,400),.4);A.level=(A.bass*2+A.mid+A.treb)/4;
VZ.avg=VZ.avg*.97+A.bass*.03;const now=performance.now();A.beat=Math.max(0,A.beat-.06);
if(on&&A.bass>VZ.avg*1.25+.04&&now-VZ.beatT>260){A.beat=1;VZ.beatT=now}return A}
function vzOpen(i){const o=document.getElementById('viz');if(i!=null)VZ.i=i;VZ.on=true;o.classList.add('open');VZ.t0=performance.now();
try{if(o.requestFullscreen&&!document.fullscreenElement)o.requestFullscreen().catch(()=>{})}catch(e){}
if(i!=null)vzSave();vzHud();vzName();if(!MU.ctx||!muOn())toast('press ⏯ (or space) to start the music');requestAnimationFrame(vzFrame)}
function vzClose(){VZ.on=false;document.getElementById('viz').classList.remove('open');try{if(document.fullscreenElement&&document.fullscreenElement.id==='viz')document.exitFullscreen()}catch(e){}}
function vzGo(d){VZ.i=(VZ.i+d+VZ.list.length)%VZ.list.length;const v=VZ.list[VZ.i];if(v.init)v.init();vzSave();vzName();vzHud()}
// 1.2.1: the chosen visualizer stays chosen until you change it: browser storage + the dashboard's state folder
function vzSave(){try{localStorage.setItem('mu-viz-i',VZ.i)}catch(e){}VZ.picked=true;fetch('/vizpick',{method:'POST',headers:{'X-Mono':'1','Content-Type':'application/json'},body:JSON.stringify({i:VZ.i,name:VZ.list[VZ.i].name})}).catch(()=>{})}
function vzPick(d){VZ.i=(VZ.i+d+VZ.list.length)%VZ.list.length;const v=VZ.list[VZ.i];if(v.init)v.init();vzSave();VZ.pn=''}
// 1.2.1: the Music page shows the chosen visualizer as a true preview: same shape as your monitor, same picture scaled down
function vzPreview(){const fps=Math.min(30,ecoFps());if(!fps)return;const now=performance.now();if(now-(VZ.pl||0)<1000/fps-3)return;VZ.pl=now;
const c=document.getElementById('vz-prev');if(!c)return;const SW=screen.width||1920,SH=screen.height||1080;const ar=SW+' / '+SH;if(c.style.aspectRatio!==ar)c.style.aspectRatio=ar;
const col=document.getElementById('mu-col'),pw=document.getElementById('vzpw');if(col&&pw){const avail=Math.max(60,Math.min(col.clientHeight*.38,col.clientHeight-500));const w=Math.floor(Math.min(pw.clientWidth,avail*SW/SH));if(c.style.width!==w+'px')c.style.width=w+'px'}
const W=c.clientWidth,H=c.clientHeight;if(W<20||H<10)return;if(c.width!==W||c.height!==H){c.width=W;c.height=H}
const x=c.getContext('2d'),k=W/SW;x.setTransform(k,0,0,H/SH,0,0);const A=vzAudio(),t=(now-VZ.t0)/1000,v=VZ.list[VZ.i];
try{v.draw(x,SW,SH,A,t)}catch(e){console.error(e)}x.setTransform(1,0,0,1,0,0);x.globalAlpha=1;x.globalCompositeOperation='source-over';
const nm=`${VZ.i+1} / ${VZ.list.length} · ${v.name}`;if(VZ.pn!==nm){VZ.pn=nm;const el=document.getElementById('vzpn');if(el)el.textContent=nm}}
function vzName(){const v=VZ.list[VZ.i];document.getElementById('vz-name').textContent=`${VZ.i+1} · ${v.name}`;
document.getElementById('vz-dots').innerHTML=Array.from({length:Math.max(VZ.slots,VZ.list.length)},(_,k)=>`<i class="${k===VZ.i?'act':''} ${k>=VZ.list.length?'soon':''}" title="${k<VZ.list.length?esc(VZ.list[k].name):'coming soon'}" onclick="event.stopPropagation();${k<VZ.list.length?`vzGo(${k}-VZ.i)`:''}"></i>`).join('')}
function vzHud(){VZ.hud=performance.now();document.getElementById('viz').classList.remove('idle')}
function vzFrame(now){if(!VZ.on)return;requestAnimationFrame(vzFrame);if(document.hidden)return;
if(now-VZ.last<15)return;VZ.last=now;                                     // ≤ 60 fps
const c=document.getElementById('vz-c'),dpr=Math.min(1.25,window.devicePixelRatio||1),W=c.clientWidth,H=c.clientHeight;
if(c.width!==Math.round(W*dpr)||c.height!==Math.round(H*dpr)){c.width=Math.round(W*dpr);c.height=Math.round(H*dpr);const v=VZ.list[VZ.i];if(v.init)v.init()}
const x=c.getContext('2d');x.setTransform(dpr,0,0,dpr,0,0);const A=vzAudio(),t=(now-VZ.t0)/1000;
try{VZ.list[VZ.i].draw(x,W,H,A,t)}catch(e){console.error(e)}
if(now-VZ.hud>3000)document.getElementById('viz').classList.add('idle');
const ti=document.getElementById('vz-title');const tt=(MU.title||'')+(MU.sub?'  ·  '+MU.sub:'');if(ti.textContent!==tt)ti.textContent=tt;
const pp=document.getElementById('vz-pp');const ps=muOn()?'⏸':'▶';if(pp.textContent!==ps)pp.textContent=ps}
document.addEventListener('keydown',e=>{if(!VZ.on)return;vzHud();
if(e.key==='Escape'){vzClose()}else if(e.key==='ArrowRight'){vzGo(1)}else if(e.key==='ArrowLeft'){vzGo(-1)}
else if(e.key===' '){e.preventDefault();muToggle()}else if(e.key==='n'){muNext()}else if(/^[1-9]$/.test(e.key)&&+e.key<=VZ.list.length){vzGo(+e.key-1-VZ.i)}});
document.addEventListener('fullscreenchange',()=>{if(!document.fullscreenElement&&VZ.on)vzClose()});

// ── visualization 1: NEON HORIZON ── synthwave sun built from the spectrum, waveform mountains, a grid that races with the bass
vzReg({name:'Neon Horizon',st:null,init(){this.st={z:0,stars:Array.from({length:180},()=>[Math.random(),Math.random()*.55,Math.random()])}},
draw(x,W,H,A,t){const s=this.st||(this.init(),this.st),hz=H*.6,cx=W/2;
// sky
const sky=x.createLinearGradient(0,0,0,hz);sky.addColorStop(0,'#05030f');sky.addColorStop(.6,'#1a0b33');sky.addColorStop(1,'#3a0f4a');x.fillStyle=sky;x.fillRect(0,0,W,hz);
x.fillStyle='#04020a';x.fillRect(0,hz,W,H-hz);
// stars twinkle with the treble
for(const st of s.stars){const a=.25+.75*Math.abs(Math.sin(t*(.5+st[2]*2)+st[2]*9))*(.4+A.treb*1.6);x.fillStyle=`rgba(230,237,243,${Math.min(1,a).toFixed(2)})`;x.fillRect(st[0]*W,st[1]*hz,1.4,1.4)}
// sun with radial spectrum rays
const R=Math.min(W,H)*.17*(1+A.bass*.22+A.beat*.06),sy=hz-R*.42;x.save();x.globalCompositeOperation='lighter';
const n=96;for(let i=0;i<n;i++){const k=Math.floor(Math.pow(i/n,1.5)*360)+2,v=A.spec[k]/255,ang=Math.PI+i/(n-1)*Math.PI;
const r0=R*1.08,r1=r0+v*R*1.4+2;x.strokeStyle=i%2?'#ff5c8a':'#a371f7';x.globalAlpha=.25+v*.75;x.lineWidth=Math.max(1.5,W/n*.35);
x.beginPath();x.moveTo(cx+Math.cos(ang)*r0,sy+Math.sin(ang)*r0);x.lineTo(cx+Math.cos(ang)*r1,sy+Math.sin(ang)*r1);x.stroke()}
x.globalAlpha=1;x.restore();
x.save();x.beginPath();x.arc(cx,sy,R,0,Math.PI*2);x.clip();const sg=x.createLinearGradient(0,sy-R,0,sy+R);sg.addColorStop(0,'#ffd33d');sg.addColorStop(.55,'#ff5c8a');sg.addColorStop(1,'#a371f7');
x.fillStyle=sg;x.fillRect(cx-R,sy-R,R*2,R*2);x.fillStyle='#1a0b33';for(let i=0;i<7;i++){const yy=sy+R*(.05+i*.14)+((t*18*(1+A.bass))%(R*.14)),hh=R*(.015+i*.012);x.fillRect(cx-R,yy,R*2,hh)}x.restore();
x.save();x.globalCompositeOperation='lighter';const glow=x.createRadialGradient(cx,sy,R*.5,cx,sy,R*2.6);glow.addColorStop(0,`rgba(255,92,138,${(.25+A.bass*.35+A.beat*.2).toFixed(2)})`);glow.addColorStop(1,'rgba(255,92,138,0)');x.fillStyle=glow;x.fillRect(0,0,W,hz);x.restore();
// waveform mountains on the horizon
const m=160,wv=A.wave;x.beginPath();x.moveTo(0,hz);for(let i=0;i<=m;i++){const k=Math.floor(i/m*(wv.length-1)),d=Math.abs(wv[k]-128)/128,edge=1-Math.abs(i/m-.5)*2;
const ridge=(Math.sin(i*.21+1.3)*.5+.5)*.55+(Math.sin(i*.07)*.5+.5)*.45;const yy=hz-H*(.03+.09*ridge*(1-edge*.6)+d*.22*(1-edge*.5));x.lineTo(i/m*W,yy);(s.rp||(s.rp=[]))[i]=yy}x.lineTo(W,hz);x.closePath();
x.fillStyle='#0a0618';x.fill();x.beginPath();s.rp.forEach((yy,i)=>i?x.lineTo(i/m*W,yy):x.moveTo(0,yy));
x.save();x.globalCompositeOperation='lighter';x.strokeStyle='#58d6ff';x.lineWidth=2;x.globalAlpha=.9;x.stroke();x.lineWidth=6;x.globalAlpha=.18;x.stroke();x.restore();
// racing grid floor
s.z=(s.z+.006+A.bass*.05+A.beat*.03)%1;x.save();x.beginPath();x.rect(0,hz,W,H-hz);x.clip();x.globalCompositeOperation='lighter';
const gc='#a371f7',fl=H-hz;for(let i=0;i<22;i++){const zz=(i+s.z)/22,y=hz+fl*Math.pow(zz,2.2);x.strokeStyle=gc;x.globalAlpha=Math.min(1,.12+zz*.9);x.lineWidth=.6+zz*2.2;x.beginPath();x.moveTo(0,y);x.lineTo(W,y);x.stroke()}
for(let i=-24;i<=24;i++){x.strokeStyle=gc;x.globalAlpha=.55;x.lineWidth=1.2;x.beginPath();x.moveTo(cx+i*W*.012,hz);x.lineTo(cx+i*W*.16,H);x.stroke()}
const fg=x.createLinearGradient(0,hz,0,hz+fl*.35);fg.addColorStop(0,'rgba(4,2,10,.95)');fg.addColorStop(1,'rgba(4,2,10,0)');x.globalCompositeOperation='source-over';x.globalAlpha=1;x.fillStyle=fg;x.fillRect(0,hz,W,fl*.35);x.restore();
// beat flash
if(A.beat>.05){x.fillStyle=`rgba(255,92,138,${(A.beat*.08).toFixed(3)})`;x.fillRect(0,0,W,H)}}});
// ── visualization 2: EVENT HORIZON ── a black hole eating your music. 4,400 particles orbit at Kepler speed (bass in the
// hot inner disk, treble at the cold rim); the waveform ripples the disk; gravity bends the far side of the disk and the
// stars over and under the shadow (two lensed images, like the real thing); the photon ring is an oscilloscope;
// beats fire relativistic jets, shockwaves and orbiting hot spots. Light trails come from fading, not clearing.
vzReg({name:'Event Horizon',st:null,
init(){const N=4400,P=new Float32Array(N*5),RIN=.17;
for(let i=0;i<N;i++){const o=i*5;P[o]=RIN+(1-RIN)*Math.pow(Math.random(),1.35);P[o+1]=Math.random()*Math.PI*2;
let g=0;for(let k=0;k<4;k++)g+=Math.random();P[o+2]=(g/4-.5)*.05;P[o+3]=Math.random();P[o+4]=0}
const hx=h=>[parseInt(h.slice(1,3),16),parseInt(h.slice(3,5),16),parseInt(h.slice(5,7),16)];
// colours stay hex literals so every theme recolours them: hot core → rim
const pal=['#fff4d6','#ffd33d','#ff8a3d','#ff5c8a','#a371f7','#58d6ff'];
this.st={N,P,RIN,pal,rgb:pal.map(hx),lt:0,fresh:true,hot:[],jets:[],waves:[],
stars:Array.from({length:320},()=>({a:Math.random()*Math.PI*2,d:Math.sqrt(Math.random()),b:Math.random(),s:Math.random()<.08?1.8:1}))}},
draw(x,W,H,A,t){const s=this.st||(this.init(),this.st);const dt=Math.min(.05,Math.max(.001,t-(s.lt||t-.016)));s.lt=t;
const M=Math.min(W,H),S=M*.66*(1+A.bass*.035+A.beat*.015),RS=S*.105*(1+A.bass*.04),TE=RS*1.75;
const spd=.55+A.level*1.6+A.beat*.8;
// trails: fade the last frame instead of clearing it
if(s.fresh){x.fillStyle='#05070d';x.fillRect(0,0,W,H);s.fresh=false}
x.globalCompositeOperation='source-over';x.fillStyle=`rgba(5,7,13,${(.30-A.level*.12).toFixed(3)})`;x.fillRect(0,0,W,H);
// camera: slow roll, breathing tilt, a kick on every beat
const tilt=.2+.09*Math.sin(t*.06)+A.mid*.05,st=Math.sin(tilt),ct=Math.cos(tilt),roll=.16*Math.sin(t*.043)+.05*Math.sin(t*.11);
const sh=A.beat*M*.006;x.save();x.translate(W/2+(Math.random()-.5)*sh,H*.5+(Math.random()-.5)*sh);x.rotate(roll);
x.globalCompositeOperation='lighter';
// lens: where a point at screen distance b from the hole is seen (primary outside, secondary flipped inside)
const lens=(px,py,flip)=>{const b=Math.hypot(px,py)||1e-4,q=Math.sqrt(b*b+4*TE*TE),k=(flip?(b-q):(b+q))/2/b;return[px*k,py*k]};
// stars, bent around the hole as the sky turns
const sky=Math.hypot(W,H)*.62;x.fillStyle='#e6edf3';
for(const o of s.stars){o.a+=dt*.012;const px=Math.cos(o.a)*o.d*sky,py=Math.sin(o.a)*o.d*sky;
const tw=.35+.65*Math.abs(Math.sin(t*(.4+o.b*1.7)+o.b*20));x.globalAlpha=Math.min(1,tw*(.35+A.treb*1.4)*(.5+o.b*.5));
let [lx,ly]=lens(px,py,false);if(Math.hypot(lx,ly)>RS*1.02)x.fillRect(lx,ly,o.s,o.s);
if(o.d*sky<TE*4){[lx,ly]=lens(px,py,true);const r=Math.hypot(lx,ly);if(r>RS*1.02){x.globalAlpha*=.6;x.fillRect(lx,ly,o.s,o.s)}}}
// disk particles → buckets (colour × brightness), one path each: back half lensed, front half straight
const NB=4,mk=()=>Array.from({length:s.pal.length*NB},()=>new Path2D());const back=mk(),front=mk();
const P=s.P,sp=A.spec,wv=A.wave,hot=s.hot,unit=M/700;
for(const h of hot){h.th+=dt*spd*.32/Math.pow(h.r,1.5);h.a*=Math.pow(.985,dt*60)}
while(hot.length&&hot[0].a<.04)hot.shift();
for(let i=0;i<s.N;i++){const o=i*5;let r=P[o],th=P[o+1];
th+=dt*spd*.32/Math.pow(r,1.5);r-=dt*.006*(1+A.bass*5)/r;
if(r<s.RIN){r=s.RIN+(1-s.RIN)*(.55+.45*Math.random());th=Math.random()*Math.PI*2}
P[o]=r;P[o+1]=th;const rn=(r-s.RIN)/(1-s.RIN),bin=1+Math.floor(Math.pow(rn,1.7)*330),e=sp[bin]/255;
const wi=Math.floor(((th%(Math.PI*2))/(Math.PI*2))*2047),rip=(wv[wi]-128)/128;
const rr=r*(1+e*.05),X=Math.cos(th)*rr,Z=Math.sin(th)*rr,Y=P[o+2]*(1+e*3)+rip*.06*rn;
let px=X*S,py=-(Z*st+Y*ct)*S;
let I=.18+e*1.05*(1-rn*.3)+(Math.random()<A.treb*.012?1:0);
for(const h of hot){let d=Math.abs(((th-h.th)%(Math.PI*2)+Math.PI*3)%(Math.PI*2)-Math.PI);I+=h.a*Math.exp(-d*d*9-(r-h.r)*(r-h.r)*80)*1.6}
I*=1+.55*Math.cos(th)*(1-rn*.3);                                    // Doppler beaming: the side coming at you is brighter
const ci=Math.min(s.pal.length-1,Math.floor(rn*s.pal.length+e*.4)),bi=Math.min(NB-1,Math.floor(I*NB*.75));if(I<.06)continue;
const sz=(.9+e*1.6+(1-rn)*.6)*unit*(1-Z*.25);
if(Z>0){const w=Math.min(1,Z/(r*.35));const[lx,ly]=lens(px,py,false);const qx=px+(lx-px)*w,qy=py+(ly-py)*w;
back[ci*NB+bi].rect(qx,qy,sz,sz);
if(w>.5){const[ux,uy]=lens(px,py,true);if(Math.hypot(ux,uy)>RS*1.04)back[ci*NB+Math.max(0,bi-1)].rect(ux,uy,sz*.8,sz*.8)}}
else front[ci*NB+bi].rect(px,py,sz,sz)}
const paint=bk=>{for(let c=0;c<s.pal.length;c++)for(let b=0;b<NB;b++){x.fillStyle=s.pal[c];x.globalAlpha=.25+b*.25;x.fill(bk[c*NB+b])}};
paint(back);
// shockwaves in the disk plane
for(const w of s.waves){w.r+=dt*(.9+w.r*.6);w.a*=Math.pow(.93,dt*60);x.globalAlpha=w.a;x.strokeStyle=w.c;x.lineWidth=(2+w.a*3)*unit;
x.beginPath();x.ellipse(0,0,w.r*S,w.r*S*st,0,0,Math.PI*2);x.stroke()}
s.waves=s.waves.filter(w=>w.a>.03&&w.r<2.4);
// glow around the shadow
x.globalAlpha=1;let g=x.createRadialGradient(0,0,RS*.9,0,0,RS*4.2);g.addColorStop(0,`rgba(255,138,61,${(.07+A.bass*.16+A.beat*.1).toFixed(3)})`);g.addColorStop(.35,`rgba(163,113,247,${(.03+A.mid*.08).toFixed(3)})`);g.addColorStop(1,'rgba(163,113,247,0)');
x.fillStyle=g;x.fillRect(-RS*4.2,-RS*4.2,RS*8.4,RS*8.4);
// the shadow itself: nothing comes back out
x.globalCompositeOperation='source-over';x.fillStyle='#000';x.beginPath();x.arc(0,0,RS,0,Math.PI*2);x.fill();
// photon ring = oscilloscope of the waveform
x.globalCompositeOperation='lighter';x.beginPath();const n=256;
for(let i=0;i<=n;i++){const a=i/n*Math.PI*2,k=Math.floor(i%n/n*2047),rad=RS*1.06*(1+(wv[k]-128)/128*.10);i?x.lineTo(Math.cos(a)*rad,Math.sin(a)*rad):x.moveTo(Math.cos(a)*rad,Math.sin(a)*rad)}
x.strokeStyle='#ffd33d';x.lineWidth=1.6*unit+A.beat*2;x.globalAlpha=.85;x.stroke();x.lineWidth=7*unit;x.globalAlpha=.12+A.level*.25;x.strokeStyle='#ff8a3d';x.stroke();
paint(front);
// relativistic jets along the spin axis
const emit=(n,v)=>{for(let k=0;k<n&&s.jets.length<1100;k++)s.jets.push({d:RS*1.05,v:M*(.5+Math.random()*.9)*v,sd:Math.random()<.5?-1:1,o:(Math.random()-.5)*.09,l:1,c:Math.random()<.35?'#e6edf3':'#58d6ff'})};
emit(Math.floor(A.bass*8*dt*60),1);
if(A.beat===1){emit(140,1.7);s.waves.push({r:s.RIN*1.05,a:.9,c:'#ff5c8a'});if(hot.length<7)hot.push({r:.3+Math.random()*.6,th:Math.random()*Math.PI*2,a:1})}
const jb={'#e6edf3':new Path2D(),'#58d6ff':new Path2D()};
for(const j of s.jets){j.d+=j.v*dt;j.v*=Math.pow(.992,dt*60);j.l-=dt*.55;const yy=-j.sd*j.d*ct,xx=j.o*j.d+Math.sin(j.d*.03+t*3)*j.d*.02;const z=(.8+j.l*1.6)*unit;jb[j.c].rect(xx-z/2,yy,z,z*3)}
s.jets=s.jets.filter(j=>j.l>0&&j.d<M*1.3);
// the beam core: a hot line that brightens with the bass
for(const sd of [-1,1]){const L=M*(.25+A.bass*.55+A.beat*.25);const bg=x.createLinearGradient(0,-sd*RS,0,-sd*(RS+L)*ct);bg.addColorStop(0,`rgba(230,237,243,${(.25+A.bass*.5).toFixed(3)})`);bg.addColorStop(.3,`rgba(88,214,255,${(.15+A.bass*.3).toFixed(3)})`);bg.addColorStop(1,'rgba(88,214,255,0)');
x.strokeStyle=bg;x.globalAlpha=1;x.lineWidth=(1.5+A.bass*3)*unit;x.beginPath();x.moveTo(0,-sd*RS);x.lineTo(0,-sd*(RS+L)*ct);x.stroke();x.lineWidth=(6+A.bass*10)*unit;x.globalAlpha=.25;x.stroke()}
x.globalAlpha=.75;for(const c in jb){x.fillStyle=c;x.fill(jb[c])}
x.restore();x.globalAlpha=1;x.globalCompositeOperation='source-over';
// beat flash
if(A.beat>.3){x.fillStyle=`rgba(255,244,214,${(A.beat*.035).toFixed(3)})`;x.fillRect(0,0,W,H)}}});
// ── visualization 3: FRACTAL BLOOM ── a living kaleidoscope. Every frame is fed back into itself (zoomed, turned, and a
// half-size copy nested inside, so the picture keeps folding into a fractal). Fresh seed is painted into one wedge and
// mirrored 6 to 12 ways: waveform ribbons, spectrum petals, treble sparks. Beats shift the colours, flip the spin and
// now and then change the symmetry. The feedback runs at reduced resolution (soft and cheap); a crisp mandala sits on top.
vzReg({name:'Fractal Bloom',st:null,
init(){this.st={a:document.createElement('canvas'),b:document.createElement('canvas'),fw:0,fh:0,rot:0,dir:1,beats:0,ci:0,n:8,ns:[6,8,10,12,8,7],
pal:['#58d6ff','#a371f7','#ff5c8a','#ffd33d','#3fb950','#ff8a3d','#e6edf3'],flash:0}},
draw(x,W,H,A,t){const s=this.st||(this.init(),this.st);const dt=Math.min(.05,Math.max(.001,t-(s.lt||t-.016)));s.lt=t;
const fw=Math.max(64,Math.round(W*.55)),fh=Math.max(64,Math.round(H*.55));
if(s.fw!==fw||s.fh!==fh){for(const c of [s.a,s.b]){c.width=fw;c.height=fh;const g=c.getContext('2d');g.fillStyle='#05070d';g.fillRect(0,0,fw,fh)}s.fw=fw;s.fh=fh}
if(A.beat===1){s.beats++;s.ci=(s.ci+1)%s.pal.length;s.flash=1;if(s.beats%8===0)s.dir=-s.dir;if(s.beats%24===0)s.n=s.ns[(s.ns.indexOf(s.n)+1)%s.ns.length]}
s.flash=Math.max(0,s.flash-dt*3);
const src=s.a,dst=s.b,d=dst.getContext('2d'),u=Math.min(fw,fh)/2;
// 1) feedback: last frame, zoomed outward and turned, plus a half-size copy nested in the middle
d.setTransform(1,0,0,1,0,0);d.globalCompositeOperation='source-over';d.globalAlpha=1;d.fillStyle='#05070d';d.fillRect(0,0,fw,fh);
s.rot+=s.dir*dt*(.12+A.mid*.9+A.beat*.4);
const z=1.018+A.bass*.04+A.beat*.03,tw=s.dir*dt*(.05+A.treb*.5);
d.translate(fw/2,fh/2);d.save();d.rotate(tw);d.scale(z,z);d.globalAlpha=.972-A.treb*.02;d.drawImage(src,-fw/2,-fh/2);d.restore();
d.save();d.rotate(-s.rot*.5);d.scale(.5,.5);d.globalAlpha=.10+A.beat*.12;d.drawImage(src,-fw/2,-fh/2);d.restore();
// 2) seed, painted into one wedge and mirrored all the way round
d.globalCompositeOperation='lighter';const n=s.n,wv=A.wave,sp=A.spec,P=s.pal,cA=P[s.ci],cB=P[(s.ci+2)%P.length],cC=P[(s.ci+4)%P.length];
for(let k=0;k<n;k++)for(const m of [1,-1]){d.save();d.rotate(k*Math.PI*2/n+s.rot);d.scale(1,m);
 // the bloom ring: a rose curve shaped by the spectrum, wobbling with the waveform; feedback pushes old rings outward
 d.beginPath();const rb=u*(.20+A.bass*.16+s.flash*.05);
 for(let i=0;i<=24;i++){const a=i/24*Math.PI/n,e=sp[2+Math.floor(Math.pow(i/24,1.5)*220)]/255,rr=rb*(1+.45*e)+(wv[i*80]-128)/128*u*.035;
  i?d.lineTo(Math.cos(a)*rr,Math.sin(a)*rr):d.moveTo(Math.cos(a)*rr,Math.sin(a)*rr)}
 d.strokeStyle=k%2?cC:cA;d.globalAlpha=.75;d.lineWidth=1.2+A.bass*2.4;d.stroke();
 // a short waveform spoke from the centre
 d.beginPath();const r0=u*.03,r1=u*(.10+A.level*.14);
 for(let i=0;i<=32;i++){const r=r0+(r1-r0)*i/32,y=(wv[i*60]-128)/128*u*.05*(i/32);i?d.lineTo(r,y):d.moveTo(r,y)}
 d.strokeStyle=cB;d.globalAlpha=.6;d.lineWidth=1;d.stroke();
 // spectrum petals
 d.fillStyle=cB;d.beginPath();for(let j=0;j<7;j++){const e=sp[2+Math.floor(Math.pow(j/6,1.6)*300)]/255;if(e<.12)continue;const r=u*(.05+j*.03),y=u*.02*Math.sin(t*1.7+j);
  d.moveTo(r+e*u*.03,y);d.arc(r,y,e*u*.02,0,Math.PI*2)}d.globalAlpha=.5;d.fill();
 // treble sparks
 if(A.treb>.05){d.fillStyle=cC;d.globalAlpha=.9;const q=Math.floor(A.treb*6);for(let j=0;j<q;j++){const r=u*(.05+Math.random()*.35),a=Math.random()*Math.PI/n;d.fillRect(Math.cos(a)*r,Math.sin(a)*r,1.5,1.5)}}
 // a beat throws a spoke right across the frame
 if(s.flash>.6){d.strokeStyle='#e6edf3';d.globalAlpha=s.flash*.7;d.lineWidth=1.2;d.beginPath();d.moveTo(r0,0);d.lineTo(u*.45,u*.03*Math.sin(t));d.stroke()}
 d.restore()}
d.setTransform(1,0,0,1,0,0);s.a=dst;s.b=src;
// 3) onto the screen: the soft feedback scaled up, then a crisp mandala and glow at full resolution
x.globalCompositeOperation='source-over';x.globalAlpha=1;x.imageSmoothingEnabled=true;x.drawImage(dst,0,0,W,H);
const cx=W/2,cy=H/2,U=Math.min(W,H)/2;x.save();x.translate(cx,cy);x.globalCompositeOperation='lighter';
let g=x.createRadialGradient(0,0,0,0,0,U*(.25+A.bass*.3));g.addColorStop(0,`rgba(230,237,243,${(.04+A.bass*.10+s.flash*.08).toFixed(3)})`);g.addColorStop(1,'rgba(163,113,247,0)');x.fillStyle=g;x.fillRect(-U,-U,U*2,U*2);
const bars=n*8,R=U*(.07+A.bass*.04);x.rotate(-s.rot*1.5);x.beginPath();
for(let i=0;i<bars;i++){const k=i%(bars/n),e=sp[2+Math.floor((k<bars/n/2?k:bars/n-1-k)*14)]/255,a=i/bars*Math.PI*2;
 x.moveTo(Math.cos(a)*R,Math.sin(a)*R);x.lineTo(Math.cos(a)*(R+e*U*.16),Math.sin(a)*(R+e*U*.16))}
x.strokeStyle=cA;x.lineWidth=2;x.globalAlpha=.85;x.stroke();
x.beginPath();x.arc(0,0,R*.92,0,Math.PI*2);x.strokeStyle=cB;x.lineWidth=1.5;x.globalAlpha=.7;x.stroke();x.restore();
// vignette keeps the eye in the middle
x.globalCompositeOperation='source-over';x.globalAlpha=1;const vg=x.createRadialGradient(cx,cy,U*.9,cx,cy,Math.hypot(cx,cy));vg.addColorStop(0,'rgba(5,7,13,0)');vg.addColorStop(1,'rgba(5,7,13,.45)');x.fillStyle=vg;x.fillRect(0,0,W,H)}});
// ── visualization 4: PLASMA STORM ── a plasma globe wired to the song. Lightning filaments crawl from the core to the glass,
// one per frequency band (louder band = fatter, brighter bolt), jagged by the live waveform; where they touch the glass it
// glows and throws sparks. Bass swells the core; every beat a bolt breaks out of the globe to the edge of the screen.
vzReg({name:'Plasma Storm',st:null,
init(){this.st={fil:Array.from({length:22},(_,i)=>({a:Math.random()*Math.PI*2,v:(Math.random()-.5)*.6,b:i})),sparks:[],strikes:[],ring:0,fresh:true,
pal:['#a371f7','#ff5c8a','#58d6ff','#d2a8ff']}},
draw(x,W,H,A,t){const s=this.st||(this.init(),this.st);const dt=Math.min(.05,Math.max(.001,t-(s.lt||t-.016)));s.lt=t;
const M=Math.min(W,H),cx=W/2,cy=H*.47,R=M*.36,core=R*(.10+A.bass*.05+A.beat*.03),wv=A.wave,sp=A.spec,unit=M/700;
// afterglow: fade instead of clear
x.globalCompositeOperation='source-over';x.globalAlpha=1;if(s.fresh){x.fillStyle='#05070d';x.fillRect(0,0,W,H);s.fresh=false}
x.fillStyle='rgba(5,7,13,.42)';x.fillRect(0,0,W,H);
// room light from the globe
let g=x.createRadialGradient(cx,cy,R*.2,cx,cy,M*.9);g.addColorStop(0,`rgba(163,113,247,${(.03+A.level*.07+A.beat*.08).toFixed(3)})`);g.addColorStop(1,'rgba(163,113,247,0)');x.fillStyle=g;x.fillRect(0,0,W,H);
// pedestal
const by=cy+R*.93;x.fillStyle='#0b0f16';x.beginPath();x.moveTo(cx-R*.28,by);x.lineTo(cx+R*.28,by);x.lineTo(cx+R*.55,H*.98);x.lineTo(cx-R*.55,H*.98);x.closePath();x.fill();
const pg=x.createLinearGradient(cx-R*.55,0,cx+R*.55,0);pg.addColorStop(0,'rgba(88,214,255,0)');pg.addColorStop(.5,`rgba(88,214,255,${(.25+A.level*.4).toFixed(3)})`);pg.addColorStop(1,'rgba(88,214,255,0)');
x.strokeStyle=pg;x.lineWidth=1.5;x.beginPath();x.moveTo(cx-R*.28,by);x.lineTo(cx+R*.28,by);x.stroke();
// a jagged bolt: midpoint displacement, kinks taken from the waveform so the lightning "plays" the song
const bolt=(x0,y0,x1,y1,rough,seed)=>{let p=[[x0,y0],[x1,y1]];for(let d=0;d<6;d++){const q=[p[0]];for(let i=1;i<p.length;i++){const [ax,ay]=p[i-1],[bx,by2]=p[i],L=Math.hypot(bx-ax,by2-ay);
 const k=Math.floor(((seed*131+d*37+i*17)%2048+2048)%2048),w=(wv[k]-128)/128,j=(w*.7+(Math.random()-.5)*.6)*L*rough;q.push([(ax+bx)/2-(by2-ay)/L*j,(ay+by2)/2+(bx-ax)/L*j],[bx,by2])}p=q}return p};
const stroke=(p,col,w,a)=>{x.beginPath();x.moveTo(p[0][0],p[0][1]);for(let i=1;i<p.length;i++)x.lineTo(p[i][0],p[i][1]);x.strokeStyle=col;x.lineWidth=w*4;x.globalAlpha=a*.18;x.stroke();x.lineWidth=w;x.globalAlpha=a;x.stroke();x.strokeStyle='#e6edf3';x.lineWidth=Math.max(.6,w*.35);x.globalAlpha=a*.8;x.stroke()};
x.globalCompositeOperation='lighter';
// inside the glass: faint gas glow
g=x.createRadialGradient(cx,cy,core,cx,cy,R);g.addColorStop(0,`rgba(255,92,138,${(.10+A.mid*.2).toFixed(3)})`);g.addColorStop(.6,`rgba(163,113,247,${(.05+A.mid*.08).toFixed(3)})`);g.addColorStop(1,'rgba(163,113,247,.02)');
x.fillStyle=g;x.beginPath();x.arc(cx,cy,R,0,Math.PI*2);x.fill();
// filaments, one per band
const nb=s.fil.length;
for(const f of s.fil){const lo=2+Math.floor(Math.pow(f.b/nb,1.7)*360),hi=2+Math.floor(Math.pow((f.b+1)/nb,1.7)*360);let e=0;for(let k=lo;k<=hi;k++)e+=sp[k];e=e/(hi-lo+1)/255;
 f.v+=(Math.random()-.5)*dt*3;f.v*=.98;f.a+=f.v*dt*(1+A.mid*2);
 if(e<.08&&!A.live)e=.1;if(e<.06)continue;
 const ex=cx+Math.cos(f.a)*R*.985,ey=cy+Math.sin(f.a)*R*.985,sx=cx+Math.cos(f.a)*core,sy=cy+Math.sin(f.a)*core;
 const col=s.pal[f.b%s.pal.length],p=bolt(sx,sy,ex,ey,.16+A.treb*.35,f.b*97+Math.floor(t*30));
 stroke(p,col,(1+e*3.2)*unit,Math.min(1,.25+e*1.2));
 // a side branch now and then
 if(e>.35&&Math.random()<.35){const m=p[Math.floor(p.length*(.35+Math.random()*.4))],ba=f.a+(Math.random()-.5)*1.4,rr=R*(.25+Math.random()*.3);
  stroke(bolt(m[0],m[1],m[0]+Math.cos(ba)*rr,m[1]+Math.sin(ba)*rr,.3,f.b+7),col,(.6+e)*unit,e*.7)}
 // the glass glows where the bolt lands, and throws sparks
 x.globalAlpha=1;const hg=x.createRadialGradient(ex,ey,0,ex,ey,R*(.07+e*.12));hg.addColorStop(0,`rgba(230,237,243,${Math.min(.9,e*1.1).toFixed(3)})`);hg.addColorStop(.3,`rgba(255,92,138,${Math.min(.6,e*.7).toFixed(3)})`);hg.addColorStop(1,'rgba(255,92,138,0)');
 x.fillStyle=hg;x.fillRect(ex-R*.2,ey-R*.2,R*.4,R*.4);
 if(Math.random()<e*.5&&s.sparks.length<400)s.sparks.push({x:ex,y:ey,vx:Math.cos(f.a)*(30+Math.random()*90)*unit+(Math.random()-.5)*60*unit,vy:Math.sin(f.a)*(30+Math.random()*90)*unit-20*unit,l:1,c:col})}
// the core electrode
x.globalAlpha=1;g=x.createRadialGradient(cx,cy,0,cx,cy,core*2.4);g.addColorStop(0,'rgba(230,237,243,.95)');g.addColorStop(.35,`rgba(255,92,138,${(.55+A.bass*.4).toFixed(3)})`);g.addColorStop(1,'rgba(163,113,247,0)');
x.fillStyle=g;x.beginPath();x.arc(cx,cy,core*2.4,0,Math.PI*2);x.fill();
// beat: a bolt breaks out of the globe to the edge of the screen, and a pressure ring rolls through the glass
if(A.beat===1){const a=Math.random()*Math.PI*2,ex=cx+Math.cos(a)*M*1.2,ey=cy+Math.sin(a)*M*1.2;s.strikes.push({p:bolt(cx+Math.cos(a)*R,cy+Math.sin(a)*R,ex,ey,.22,Math.floor(t*100)),l:1,c:s.pal[Math.floor(Math.random()*s.pal.length)]});s.ring=1}
for(const k of s.strikes){stroke(k.p,k.c,3*unit*k.l+1,k.l);k.l-=dt*3.2}s.strikes=s.strikes.filter(k=>k.l>0);
if(s.ring>0){x.globalAlpha=s.ring*.8;x.strokeStyle='#58d6ff';x.lineWidth=(1+s.ring*4)*unit;x.beginPath();x.arc(cx,cy,R*(1.02+(1-s.ring)*.5),0,Math.PI*2);x.stroke();s.ring-=dt*2.2}
// sparks: thrown off the glass, pulled down by gravity
const sb={};for(const p of s.sparks){p.vy+=260*unit*dt;p.x+=p.vx*dt;p.y+=p.vy*dt;p.l-=dt*1.1;(sb[p.c]||(sb[p.c]=new Path2D())).rect(p.x,p.y,1.6*unit+.6,1.6*unit+.6)}
s.sparks=s.sparks.filter(p=>p.l>0&&p.y<H);x.globalAlpha=.9;for(const c in sb){x.fillStyle=c;x.fill(sb[c])}
// the glass: rim, a highlight, and a reflection
x.globalAlpha=1;x.strokeStyle=`rgba(88,214,255,${(.25+A.level*.3).toFixed(3)})`;x.lineWidth=1.5*unit+.5;x.beginPath();x.arc(cx,cy,R,0,Math.PI*2);x.stroke();
x.strokeStyle='rgba(230,237,243,.13)';x.lineWidth=R*.04;x.lineCap='round';x.beginPath();x.arc(cx,cy,R*.86,Math.PI*1.12,Math.PI*1.38);x.stroke();
x.lineWidth=R*.02;x.globalAlpha=.6;x.beginPath();x.arc(cx,cy,R*.86,Math.PI*1.43,Math.PI*1.48);x.stroke();x.lineCap='butt';
// spectrum halo outside the glass
x.globalAlpha=.55;x.beginPath();const nh=120;for(let i=0;i<nh;i++){const a=-Math.PI/2+i/nh*Math.PI*2,k=2+Math.floor(Math.pow(Math.abs(i/nh*2-1),1.4)*300),e=sp[k]/255,r0=R*1.06,r1=r0+e*R*.22;
 x.moveTo(cx+Math.cos(a)*r0,cy+Math.sin(a)*r0);x.lineTo(cx+Math.cos(a)*r1,cy+Math.sin(a)*r1)}x.strokeStyle='#a371f7';x.lineWidth=Math.max(1,R*.012);x.stroke();
x.globalAlpha=1;x.globalCompositeOperation='source-over';
if(A.beat>.4){x.fillStyle=`rgba(230,237,243,${(A.beat*.05).toFixed(3)})`;x.fillRect(0,0,W,H)}}});
// ── visualization 5: PULSAR RIDGES ── the song's last few seconds as a mountain range of light. Every 1/30 s the mirrored
// spectrum becomes a new ridge at the front; older ridges roll back into the distance. Each ridge hides the ones behind it
// (true hidden-line drawing), colour shifts with depth, the camera drifts, and a beat throws the front ridge up in a flash.
vzReg({name:'Pulsar Ridges',st:null,
init(){const R=52,P=104;this.st={R,P,rows:Array.from({length:R},()=>new Float32Array(P)),head:0,acc:0,jolt:0,pal:['#58d6ff','#a371f7','#ff5c8a','#ffd33d'],fresh:1}},
draw(x,W,H,A,t){const s=this.st||(this.init(),this.st);const dt=Math.min(.05,Math.max(.001,t-(s.lt||t-.016)));s.lt=t;const R=s.R,P=s.P,sp=A.spec,wv=A.wave;
// 1) record a new ridge 30 times a second
s.acc+=dt*30;while(s.acc>=1){s.acc-=1;s.head=(s.head+1)%R;const row=s.rows[s.head];
 for(let i=0;i<P;i++){const d=Math.abs(i-(P-1)/2)/((P-1)/2),env=Math.exp(-d*d*4.5),bin=1+Math.floor(Math.pow(d,1.5)*320),e=sp[bin]/255;
  const w=(wv[Math.floor(i/P*2047)]-128)/128;row[i]=Math.max(0,e*(.25+.75*env)*(1+A.beat*.5)+env*Math.abs(w)*.18)}
 for(let n=0;n<2;n++)for(let i=1;i<P-1;i++)row[i]=(row[i-1]+row[i]*2+row[i+1])/4;            // soften into ridges
 if(A.beat===1)s.jolt=1}
s.jolt=Math.max(0,s.jolt-dt*2.5);
// 2) background
const bg=x.createLinearGradient(0,0,0,H);bg.addColorStop(0,'#05070d');bg.addColorStop(.55,'#0b0f1c');bg.addColorStop(1,'#05070d');x.globalCompositeOperation='source-over';x.globalAlpha=1;x.fillStyle=bg;x.fillRect(0,0,W,H);
const hz=H*.2,cx=W/2,sway=Math.sin(t*.13)*W*.06+Math.sin(t*.37)*W*.015;
let g=x.createRadialGradient(cx+sway*.3,hz,0,cx+sway*.3,hz,W*.6);g.addColorStop(0,`rgba(255,92,138,${(.10+A.level*.15).toFixed(3)})`);g.addColorStop(1,'rgba(255,92,138,0)');x.fillStyle=g;x.fillRect(0,0,W,H*.6);
x.globalAlpha=.3+A.treb*.5;x.strokeStyle='#58d6ff';x.lineWidth=1;x.beginPath();x.moveTo(0,hz);x.lineTo(W,hz);x.stroke();x.globalAlpha=1;
// 3) ridges, far to near; each filled with the background colour so it hides what's behind it
const frac=s.acc;
for(let k=R-1;k>=0;k--){const row=s.rows[(s.head-k+R)%R],z=(k+frac)/R,near=1-z,sc=.38+.62*Math.pow(near,1.6);
 const base=hz+(H*.93-hz)*Math.pow(near,1.7),amp=H*.36*sc*(k===0?1+s.jolt*.25:1),half=W*.47*sc,ox=cx+sway*z;
 x.beginPath();x.moveTo(ox-half,base);for(let i=0;i<P;i++){x.lineTo(ox-half+i/(P-1)*half*2,base-row[i]*amp)}x.lineTo(ox+half,base);x.closePath();
 x.fillStyle='#05070d';x.globalAlpha=1;x.fill();
 const ci=Math.min(s.pal.length-1,Math.floor(z*s.pal.length*1.1)),col=s.pal[ci];
 x.beginPath();for(let i=0;i<P;i++){const X=ox-half+i/(P-1)*half*2,Y=base-row[i]*amp;i?x.lineTo(X,Y):x.moveTo(X,Y)}
 x.strokeStyle=col;x.globalAlpha=Math.min(1,.18+near*.95);x.lineWidth=.7+near*1.8;x.stroke();
 if(k<4){x.globalCompositeOperation='lighter';x.lineWidth=(4-k)*2.2+s.jolt*6;x.globalAlpha=(.10+A.level*.12+s.jolt*.25)*(1-k/4);x.stroke();x.globalCompositeOperation='source-over'}}
// 4) the front ridge's peaks spit embers that float up
x.globalCompositeOperation='lighter';const fr=s.rows[s.head];s.emb=s.emb||[];
for(let i=0;i<P;i+=3)if(fr[i]>.55&&Math.random()<fr[i]*.12&&s.emb.length<260)s.emb.push({x:cx-W*.47+i/(P-1)*W*.94,y:H*.93-fr[i]*H*.36,vx:(Math.random()-.5)*20,vy:-40-Math.random()*80,l:1});
x.fillStyle='#ffd33d';for(const e of s.emb){e.x+=e.vx*dt;e.y+=e.vy*dt;e.vy*=.99;e.l-=dt*.7;x.globalAlpha=Math.max(0,e.l)*.9;x.fillRect(e.x,e.y,2,2)}s.emb=s.emb.filter(e=>e.l>0);
// 5) beat flash and a scan line across the horizon
if(s.jolt>.05){x.globalAlpha=s.jolt*.06;x.fillStyle='#e6edf3';x.fillRect(0,0,W,H)}
x.globalAlpha=1;x.globalCompositeOperation='source-over';
const vg=x.createRadialGradient(cx,H*.55,Math.min(W,H)*.45,cx,H*.55,Math.hypot(W,H)*.6);vg.addColorStop(0,'rgba(5,7,13,0)');vg.addColorStop(1,'rgba(5,7,13,.7)');x.fillStyle=vg;x.fillRect(0,0,W,H)}});
// ── visualization 6: AURORA ── northern lights over a still lake. Three curtains of light hang from the sky; across the
// screen the spectrum sets how far each fold of the curtain reaches down (bass on the left, treble on the right), the
// curtains sway and ripple, beats send a surge of brightness running along them and now and then a shooting star.
// The lake mirrors it all with a shimmer that follows the bass. Built from tiny pre-drawn gradient strips, so it stays light.
vzReg({name:'Aurora',st:null,
init(){const mk=(top,mid,bot)=>{const c=document.createElement('canvas');c.width=1;c.height=128;const g=c.getContext('2d'),gr=g.createLinearGradient(0,0,0,128);
 gr.addColorStop(0,top);gr.addColorStop(.55,mid);gr.addColorStop(.93,bot);gr.addColorStop(1,'rgba(230,237,243,0)');g.fillStyle=gr;g.fillRect(0,0,1,128);return c};
 const rnd=n=>Array.from({length:n},()=>Math.random());
 this.st={spr:[mk('rgba(255,92,138,0)','rgba(63,185,80,.55)','#7ee787'),mk('rgba(163,113,247,0)','rgba(88,214,255,.5)','#a5f3ff'),mk('rgba(255,92,138,0)','rgba(163,113,247,.5)','#ff9bce')],
 stars:Array.from({length:220},()=>rnd(3)),ridge:(()=>{let p=[];for(let i=0;i<=64;i++)p.push(.45+.35*Math.sin(i*.29)+.2*Math.sin(i*.83+1)+(Math.random()-.5)*.5);for(let r=0;r<1;r++)p=p.map((v,i)=>(p[Math.max(0,i-1)]+v*2+p[Math.min(64,i+1)])/4);return p})(),
 trees:Array.from({length:70},()=>rnd(2)),surge:[],shoot:null,beats:0,sm:new Float32Array(160)}},
draw(x,W,H,A,t){const s=this.st||(this.init(),this.st);const dt=Math.min(.05,Math.max(.001,t-(s.lt||t-.016)));s.lt=t;const sp=A.spec,hz=H*.64;
x.globalCompositeOperation='source-over';x.globalAlpha=1;
// sky
const sky=x.createLinearGradient(0,0,0,hz);sky.addColorStop(0,'#03050a');sky.addColorStop(.7,'#08111f');sky.addColorStop(1,'#0e1d2e');x.fillStyle=sky;x.fillRect(0,0,W,hz);
x.fillStyle='#e6edf3';for(const st of s.stars){const a=(.25+.75*Math.abs(Math.sin(t*(.3+st[2])+st[2]*40)))*(.4+A.treb*1.2);x.globalAlpha=Math.min(1,a*.8);x.fillRect(st[0]*W,st[1]*hz*.95,st[2]>.9?2:1.2,st[2]>.9?2:1.2)}
// spectrum across the screen, smoothed in time so the curtains breathe instead of flicker
const N=s.sm.length;for(let i=0;i<N;i++){const bin=1+Math.floor(Math.pow(i/N,1.8)*300);s.sm[i]+=(sp[bin]/255-s.sm[i])*.18}
if(A.beat===1){s.beats++;s.surge.push({p:Math.random()<.5?-.1:1.1,d:Math.random()<.5?1:-1,a:1});if(s.beats%6===0&&!s.shoot)s.shoot={x:Math.random()*W*.6+W*.2,y:Math.random()*hz*.35,vx:(Math.random()<.5?-1:1)*W*.9,vy:H*.25,l:1}}
for(const g of s.surge){g.p+=g.d*dt*.7;g.a-=dt*.45}s.surge=s.surge.filter(g=>g.a>0&&g.p>-.3&&g.p<1.3);
// three curtains, back to front
x.globalCompositeOperation='lighter';const sw=Math.max(2,W/260);
for(let L=0;L<3;L++){const spr=s.spr[L],ph=L*2.1,base=hz*(.50+L*.07),amp=hz*(.07+L*.02);
 for(let X=-sw;X<W+sw;X+=sw){const u=X/W,i=Math.min(N-1,Math.max(0,Math.floor(((u*.8+L*.1)%1)*N))),e=s.sm[i];
  let su=0;for(const g of s.surge)su+=g.a*Math.exp(-((u-g.p)*(u-g.p))*60);
  const fold=Math.sin(u*9+t*.35+ph)*amp+Math.sin(u*23-t*.8+ph)*amp*.35+Math.sin(u*3.1+t*.12)*amp*1.2,yb=base+fold,
   h=hz*(.10+e*.55+su*.12)*(1+.25*Math.sin(u*40+t*1.7+ph)),xx=X+Math.sin(u*14+t*.5+ph)*sw*3;
  x.globalAlpha=Math.min(.85,.05+e*.5+su*.35+A.level*.06);x.drawImage(spr,xx,yb-h,sw*2.2,h)}}
// shooting star
if(s.shoot){const q=s.shoot;q.x+=q.vx*dt;q.y+=q.vy*dt;q.l-=dt*1.4;x.globalAlpha=Math.max(0,q.l);x.strokeStyle='#e6edf3';x.lineWidth=1.6;x.beginPath();x.moveTo(q.x,q.y);x.lineTo(q.x-q.vx*.08,q.y-q.vy*.08);x.stroke();if(q.l<=0||q.y>hz)s.shoot=null}
x.globalCompositeOperation='source-over';x.globalAlpha=1;
// mountains and a pine shoreline
x.fillStyle='#05080d';x.beginPath();x.moveTo(0,hz);for(let i=0;i<=64;i++)x.lineTo(i/64*W,hz-s.ridge[i]*H*.13);x.lineTo(W,hz);x.closePath();x.fill();
x.fillStyle='#03050a';x.beginPath();for(const tr of s.trees){const tx=tr[0]*W,th=H*(.02+tr[1]*.05);x.moveTo(tx-th*.22,hz);x.lineTo(tx,hz-th);x.lineTo(tx+th*.22,hz)}x.fill();x.fillRect(0,hz-2,W,3);
// the lake: the sky mirrored in thin slices that shimmer with the bass
// (one copy of the sky into a small buffer at half size, then thin slices from that: cheap)
const m=x.getTransform(),depth=H-hz,band=3,bw=Math.max(32,Math.round(W*m.a/2)),bh=Math.max(16,Math.round(Math.min(hz,depth)*m.d/2));
const rb=s.rb||(s.rb=document.createElement('canvas'));if(rb.width!==bw||rb.height!==bh){rb.width=bw;rb.height=bh}
const rc=rb.getContext('2d');rc.setTransform(1,0,0,1,0,0);rc.drawImage(x.canvas,0,(hz-Math.min(hz,depth))*m.d,W*m.a,Math.min(hz,depth)*m.d,0,0,bw,bh);x.globalAlpha=.42;
const span=Math.min(hz,depth);for(let y=0;y<span;y+=band){const f=y/depth,off=Math.sin(y*.11+t*2.2)*(2+A.bass*14)*(.3+f),sy=(span-y-band)/span*bh;
 if(sy<0)break;x.drawImage(rb,0,sy,bw,band/span*bh,off,hz+y,W,band+.5)}
x.globalAlpha=1;const wg=x.createLinearGradient(0,hz,0,H);wg.addColorStop(0,'rgba(5,7,13,.15)');wg.addColorStop(1,'rgba(5,7,13,.85)');x.fillStyle=wg;x.fillRect(0,hz,W,H-hz);
// glints on the water
x.globalCompositeOperation='lighter';x.fillStyle='#a5f3ff';for(let k=0;k<30;k++){const gx=(Math.sin(k*91.7)*.5+.5)*W,gy=hz+(Math.sin(k*13.3)*.5+.5)*depth*.6+4,a=Math.max(0,Math.sin(t*1.5+k*2.7))*(.15+A.treb*.8);
 x.globalAlpha=a;x.fillRect(gx,gy,6+A.mid*16,1)}
x.globalAlpha=1;x.globalCompositeOperation='source-over'}});
// ── visualization 7: WARP TUNNEL ── fly through a tunnel built out of the song. Every gate is the spectrum wrapped around a
// circle (bass at the top, treble at the bottom), stamped the moment it was made, so the tunnel ahead is the music you just
// heard. The tunnel bends and twists, the speed follows the bass, a beat fires a white gate and a burst of warp streaks.
vzReg({name:'Warp Tunnel',st:null,
init(){this.st={rings:[],acc:0,ci:0,stars:Array.from({length:260},()=>({a:Math.random()*Math.PI*2,r:.3+Math.random()*2.5,z:Math.random()*30})),pos:0,boost:0,
pal:['#58d6ff','#a371f7','#ff5c8a','#58d6ff','#3fb950']}},
draw(x,W,H,A,t){const s=this.st||(this.init(),this.st);const dt=Math.min(.05,Math.max(.001,t-(s.lt||t-.016)));s.lt=t;
const V=36,ZF=30,SP=.75,sp=A.spec,M=Math.min(W,H),F=M*.55,cx=W/2,cy=H/2;
if(A.beat===1)s.boost=1;s.boost=Math.max(0,s.boost-dt*1.6);
const speed=4+A.bass*14+s.boost*16;s.pos+=speed*dt;
// tunnel centre line: a slow wandering curve; the camera rides it
const path=z=>[Math.sin((s.pos+z)*.045+t*.15)*2.2+Math.sin((s.pos+z)*.017)*1.4,Math.cos((s.pos+z)*.038+t*.11)*1.4];
const cam=path(0),cam2=path(3),look=[cam2[0]-cam[0],cam2[1]-cam[1]];
// move rings toward the camera, stamp new ones at the far end
for(const r of s.rings)r.z-=speed*dt;s.rings=s.rings.filter(r=>r.z>.35);
const far=s.rings.length?s.rings[s.rings.length-1].z:0;
for(let z=far+SP;z<ZF;z+=SP){const p=new Float32Array(V);for(let j=0;j<V;j++){const d=Math.abs(j/V*2-1),bin=1+Math.floor(Math.pow(1-d,1.6)*300);p[j]=sp[bin]/255}
 const q=Float32Array.from(p);for(let j=0;j<V;j++)p[j]=(q[(j+V-1)%V]+q[j]*2+q[(j+1)%V])/4;
 s.ci++;s.rings.push({z,p,c:s.boost>.85?'#e6edf3':s.pal[Math.floor(s.ci/9)%s.pal.length],gate:s.boost>.85,tw:s.ci*.11});if(s.boost>.85)s.boost=.84}
// background: dark with a glow at the vanishing point
x.globalCompositeOperation='source-over';x.globalAlpha=1;x.fillStyle='#05070d';x.fillRect(0,0,W,H);
const vp=[cx-look[0]*F*.08,cy-look[1]*F*.08];let g=x.createRadialGradient(vp[0],vp[1],0,vp[0],vp[1],M*.5);g.addColorStop(0,`rgba(163,113,247,${(.18+A.level*.25).toFixed(3)})`);g.addColorStop(1,'rgba(163,113,247,0)');x.fillStyle=g;x.fillRect(0,0,W,H);
const proj=(X,Y,z)=>[cx+(X-cam[0]-look[0]*z*.02)/z*F,cy+(Y-cam[1]-look[1]*z*.02)/z*F];
x.globalCompositeOperation='lighter';
// warp streaks
x.strokeStyle='#e6edf3';x.lineWidth=1;for(const q of s.stars){q.z-=speed*dt*1.4;if(q.z<.3){q.z=30;q.a=Math.random()*Math.PI*2;q.r=.3+Math.random()*2.5}
 const c=path(q.z),X=c[0]+Math.cos(q.a)*q.r,Y=c[1]+Math.sin(q.a)*q.r,[x1,y1]=proj(X,Y,q.z),[x2,y2]=proj(X,Y,q.z+.25+speed*.04);
 x.globalAlpha=Math.min(.8,(1-q.z/30)*(.3+s.boost));x.beginPath();x.moveTo(x1,y1);x.lineTo(x2,y2);x.stroke()}
// rings, far to near: the gate itself plus the long struts joining it to the next one
const pts=[];for(let k=s.rings.length-1;k>=0;k--){const r=s.rings[k],c=path(r.z),rot=r.tw+t*.25,P=[];
 for(let j=0;j<V;j++){const a=-Math.PI/2+j/V*Math.PI*2+rot,rr=1+r.p[j]*.9+(r.gate?.15:0);P.push(proj(c[0]+Math.cos(a)*rr*1.6,c[1]+Math.sin(a)*rr,r.z))}
 pts[k]=P;const near=1-r.z/ZF,fog=Math.pow(near,1.4);
 x.beginPath();for(let j=0;j<=V;j++){const q=P[j%V];j?x.lineTo(q[0],q[1]):x.moveTo(q[0],q[1])}
 x.strokeStyle=r.c;x.globalAlpha=Math.min(1,fog*(r.gate?1.2:.85));x.lineWidth=(r.gate?2.5:1.1)*(.4+near*2.2);x.stroke();
 if(r.gate){x.lineWidth*=4;x.globalAlpha*=.2;x.stroke()}
 const nx=pts[k+1];if(nx){x.beginPath();for(let j=0;j<V;j+=3){x.moveTo(P[j][0],P[j][1]);x.lineTo(nx[j][0],nx[j][1])}x.globalAlpha=fog*.35;x.lineWidth=.8+near;x.stroke()}
 // nodes light up with their band
 if(near>.35){x.fillStyle=r.c;for(let j=0;j<V;j++){if(r.p[j]<.45)continue;const q=P[j],sz=(1+r.p[j]*3)*near*2;x.globalAlpha=Math.min(1,fog*r.p[j]*1.3);x.fillRect(q[0]-sz/2,q[1]-sz/2,sz,sz)}}}
// beat flash + vignette
x.globalCompositeOperation='source-over';if(s.boost>.5){x.globalAlpha=(s.boost-.5)*.12;x.fillStyle='#e6edf3';x.fillRect(0,0,W,H)}
x.globalAlpha=1;const vg=x.createRadialGradient(cx,cy,M*.35,cx,cy,Math.hypot(cx,cy));vg.addColorStop(0,'rgba(5,7,13,0)');vg.addColorStop(1,'rgba(5,7,13,.65)');x.fillStyle=vg;x.fillRect(0,0,W,H)}});
// ── visualization 8: PHOSPHOR SCOPE ── a 70s lab oscilloscope in X-Y mode. The music's own waveform is plotted against a
// slightly delayed copy of itself, so pure tones draw circles, chords draw knots, drums smash it into static. Green phosphor
// keeps a fading afterglow, a second beam traces a Lissajous figure tuned to the two loudest bands, a beat flares the beam.
vzReg({name:'Phosphor Scope',st:null,
init(){this.st={gain:1,rot:0,flare:0,ab:[2,3],abT:0,ph:0,scan:null}},
draw(x,W,H,A,t){const s=this.st||(this.init(),this.st);const dt=Math.min(.05,Math.max(.001,t-(s.lt||t-.016)));s.lt=t;
const w=A.wave,sp=A.spec,M=Math.min(W,H),cx=W/2,cy=H/2,R=M*.40,SW=Math.min(W*.94,M*1.5),SH=M*.9,L=cx-SW/2,T=cy-SH/2;
if(A.beat===1)s.flare=1;s.flare=Math.max(0,s.flare-dt*2.2);
// afterglow: fade the old picture instead of clearing it
x.globalCompositeOperation='source-over';x.globalAlpha=.30-Math.min(.15,A.level*.12);x.fillStyle='#020503';x.fillRect(0,0,W,H);x.globalAlpha=1;
// bezel outside the screen (neutral metal) and the screen glass edge
x.fillStyle='#161616';x.fillRect(0,0,W,T);x.fillRect(0,T+SH,W,H-T-SH);x.fillRect(0,T,L,SH);x.fillRect(L+SW,T,W-L-SW,SH);
x.strokeStyle='#3a3a3a';x.lineWidth=M*.012;x.beginPath();x.roundRect?x.roundRect(L,T,SW,SH,M*.04):x.rect(L,T,SW,SH);x.stroke();
x.save();x.beginPath();x.roundRect?x.roundRect(L,T,SW,SH,M*.04):x.rect(L,T,SW,SH);x.clip();
// graticule: 10 x 8 divisions with minor ticks on the centre lines
const gx=SW/10,gy=SH/8;x.strokeStyle='#3fb950';x.globalAlpha=.10;x.lineWidth=1;x.beginPath();
for(let i=1;i<10;i++){x.moveTo(L+i*gx,T);x.lineTo(L+i*gx,T+SH)}for(let i=1;i<8;i++){x.moveTo(L,T+i*gy);x.lineTo(L+SW,T+i*gy)}x.stroke();
x.globalAlpha=.22;x.beginPath();for(let i=0;i<50;i++){const px=L+i*SW/50;x.moveTo(px,cy-4);x.lineTo(px,cy+4)}for(let i=0;i<40;i++){const py=T+i*SH/40;x.moveTo(cx-4,py);x.lineTo(cx+4,py)}x.stroke();
// beam 1: X-Y of the waveform against itself, delay follows the mids; auto-gain keeps it on the screen
const d=18+Math.floor(A.mid*40),N=1400;let mx=.02;for(let i=0;i<N;i+=7){mx=Math.max(mx,Math.abs(w[i]-128)/128,Math.abs(w[i+d]-128)/128)}
const tg=Math.min(4,.85/mx);s.gain=tg<s.gain?tg:s.gain+(tg-s.gain)*Math.min(1,dt*1.5);const g=s.gain*R*(1+s.flare*.12),XL=SW*.48,YL=SH*.48;s.rot+=dt*(.05+A.treb*.3);
const cr=Math.cos(Math.PI/4+s.rot*.2),sr=Math.sin(Math.PI/4+s.rot*.2);
x.globalCompositeOperation='lighter';x.lineJoin='round';
const beam=(col,wid,al)=>{x.strokeStyle=col;x.lineWidth=wid;x.globalAlpha=al;x.stroke()};
x.beginPath();for(let i=0;i<N;i+=2){const a=(w[i]-128)/128,b=(w[i+d]-128)/128,X=Math.max(-XL,Math.min(XL,(a*cr-b*sr)*g*1.25)),Y=Math.max(-YL,Math.min(YL,(a*sr+b*cr)*g));i?x.lineTo(cx+X,cy-Y):x.moveTo(cx+X,cy-Y)}
beam('#3fb950',10+s.flare*14,.05+s.flare*.05);beam('#3fb950',3.5,.22);beam('#e6edf3',1.1,.55+s.flare*.4);
// beam 2: Lissajous a:b from the two loudest bands; the phase drifts so the figure turns in 3D
s.abT-=dt;if(s.abT<=0){let b1=0,b2=0,v1=0,v2=0;const bands=[[2,6],[6,14],[14,30],[30,60],[60,120],[120,240]];
 bands.forEach(([p,q],k)=>{let v=0;for(let i=p;i<q;i++)v+=sp[i];v/=q-p;if(v>v1){v2=v1;b2=b1;v1=v;b1=k}else if(v>v2){v2=v;b2=k}});
 const na=b1+1,nb=b2+1===na?na+1:b2+1;if(na!==s.ab[0]||nb!==s.ab[1]){s.ab=[na,nb];s.abT=1.6}else s.abT=.4}
s.ph+=dt*(.25+A.bass*.8);const la=R*(.35+A.level*.55),[fa,fb]=s.ab;
x.beginPath();for(let k=0;k<=720;k++){const u=k/720*Math.PI*2,X=Math.sin(fa*u+s.ph)*la*1.25,Y=Math.sin(fb*u)*la;k?x.lineTo(cx+X,cy+Y):x.moveTo(cx+X,cy+Y)}
beam('#58d6ff',6,.05+A.level*.06);beam('#58d6ff',1.2,.25+A.level*.35);
// trace 3: the plain time-domain waveform along the bottom division, like CH1 on a second timebase
x.beginPath();for(let i=0;i<1024;i+=3){const px=L+i/1024*SW,py=T+SH*.875-(w[i]-128)/128*gy*.9;i?x.lineTo(px,py):x.moveTo(px,py)}beam('#ffc233',1.2,.35);
// screen glow, scanlines and the curved-glass sheen
x.globalCompositeOperation='source-over';
const gg=x.createRadialGradient(cx,cy,0,cx,cy,SW*.6);gg.addColorStop(0,`rgba(63,185,80,${(.04+s.flare*.08).toFixed(3)})`);gg.addColorStop(1,'rgba(63,185,80,0)');x.globalAlpha=1;x.fillStyle=gg;x.fillRect(L,T,SW,SH);
x.globalAlpha=.10;x.fillStyle='#000';for(let py=T;py<T+SH;py+=3)x.fillRect(L,py,SW,1);
x.globalAlpha=1;const sh=x.createLinearGradient(L,T,L+SW*.6,T+SH*.7);sh.addColorStop(0,'rgba(255,255,255,.07)');sh.addColorStop(.5,'rgba(255,255,255,0)');x.fillStyle=sh;x.fillRect(L,T,SW,SH);
x.restore();
// readouts on the bezel
x.globalAlpha=.75;x.fillStyle='#3fb950';x.font=`bold ${Math.round(M*.022)}px ui-monospace,monospace`;x.textBaseline='middle';
x.fillText(`CH1 X-Y  Δ${d}`,L+M*.02,T+SH+M*.035);x.fillText(`LISSAJOUS ${fa}:${fb}`,L+SW*.42,T+SH+M*.035);x.fillStyle='#ffc233';x.fillText('TIME',L+SW-M*.12,T+SH+M*.035);
x.globalAlpha=1}});
// ── visualization 9: CYMATICS ── a Chladni plate. A square steel plate, bolted in the middle, is driven by the song; 7,000
// grains of sand dance where the plate shakes and settle on the still lines, drawing the plate's standing-wave pattern. The
// loudest pitch picks the pattern, so a new note makes the sand scatter and regroup into a new figure; a beat throws it up.
vzReg({name:'Cymatics',st:null,
init(){const N=7000,px=new Float32Array(N),py=new Float32Array(N);for(let i=0;i<N;i++){px[i]=Math.random()*2-1;py[i]=Math.random()*2-1}
const modes=[[1,2],[1,3],[2,3],[1,4],[2,4],[3,4],[1,5],[2,5],[3,5],[4,5],[1,6],[3,6],[5,6],[2,7],[4,7],[6,7],[3,8],[5,8]];
this.st={N,px,py,modes,m:modes[2],mo:modes[2],mix:1,mT:0,kick:0,img:null,ic:null,hue:0,cols:['#58d6ff','#a371f7','#ff5c8a','#ffc233','#3fb950']}},
draw(x,W,H,A,t){const s=this.st||(this.init(),this.st);const dt=Math.min(.05,Math.max(.001,t-(s.lt||t-.016)));s.lt=t;
const sp=A.spec,M=Math.min(W,H),P=M*.84,L=(W-P)/2,T=(H-P)/2,cx=W/2,cy=H/2,PI=Math.PI;
// pick the mode from the loudest pitch (log-spaced so each note region has its own figure); hold each figure a moment
let pk=4,pv=0;for(let i=4;i<300;i++){const v=sp[i]*(1+i/300);if(v>pv){pv=v;pk=i}}
const want=s.modes[Math.min(s.modes.length-1,Math.floor(Math.log2(pk/4)/Math.log2(75)*s.modes.length))];
s.mT-=dt;if(want!==s.m&&s.mT<=0&&pv>60){s.mo=s.m;s.m=want;s.mix=0;s.mT=1.3;s.hue++}
s.mix=Math.min(1,s.mix+dt*.9);if(A.beat===1)s.kick=1;s.kick=Math.max(0,s.kick-dt*2.5);
const [n,m]=s.m,[n0,m0]=s.mo,mix=s.mix;
const f=(X,Y)=>{const u=(X+1)/2*PI,v=(Y+1)/2*PI;const a=Math.cos(n*u)*Math.cos(m*v)-Math.cos(m*u)*Math.cos(n*v);
 if(mix>=1)return a;const b=Math.cos(n0*u)*Math.cos(m0*v)-Math.cos(m0*u)*Math.cos(n0*v);return a*mix+b*(1-mix)};
// sand: each grain hops in proportion to how hard the plate moves under it, so it ends up on the still (nodal) lines
const drive=.35+A.level*1.1,hop=.045*drive*(1+s.kick*3)+(mix<1?.03:0),px=s.px,py=s.py;
for(let i=0;i<s.N;i++){const a=Math.abs(f(px[i],py[i]));const k=hop*(a+.012);px[i]+=(Math.random()-.5)*k;py[i]+=(Math.random()-.5)*k;
 if(px[i]<-1||px[i]>1||py[i]<-1||py[i]>1){px[i]=Math.max(-.999,Math.min(.999,px[i]));py[i]=Math.max(-.999,Math.min(.999,py[i]))}}
// room and plate (neutral metal so every theme keeps it steel)
x.globalCompositeOperation='source-over';x.globalAlpha=1;x.fillStyle='#07080b';x.fillRect(0,0,W,H);
const col=s.cols[s.hue%s.cols.length];
let g=x.createRadialGradient(cx,cy,P*.2,cx,cy,P*.85);g.addColorStop(0,'rgba(0,0,0,0)');g.addColorStop(1,'rgba(0,0,0,.6)');
x.fillStyle='#000';x.globalAlpha=.6;x.fillRect(L+P*.02,T+P*.03,P,P);x.globalAlpha=1;
const pg=x.createLinearGradient(L,T,L+P,T+P);pg.addColorStop(0,'#2f3134');pg.addColorStop(.5,'#1b1c1f');pg.addColorStop(1,'#26282b');x.fillStyle=pg;x.fillRect(L,T,P,P);
// a faint glow of where the plate is moving most (low-res field, smoothed when scaled)
const R=48;if(!s.ic){s.ic=document.createElement('canvas');s.ic.width=s.ic.height=R;s.img=s.ic.getContext('2d').createImageData(R,R)}
const rgb=[parseInt(col.slice(1,3),16),parseInt(col.slice(3,5),16),parseInt(col.slice(5,7),16)],d=s.img.data;
for(let j=0;j<R;j++)for(let i=0;i<R;i++){const a=Math.min(1,Math.abs(f(i/(R-1)*2-1,j/(R-1)*2-1))*.6),o=(j*R+i)*4;d[o]=rgb[0];d[o+1]=rgb[1];d[o+2]=rgb[2];d[o+3]=a*a*(40+A.level*60)}
s.ic.getContext('2d').putImageData(s.img,0,0);x.imageSmoothingEnabled=true;x.drawImage(s.ic,L,T,P,P);
x.strokeStyle='#4a4d52';x.lineWidth=2;x.strokeRect(L,T,P,P);x.strokeStyle='#0b0c0e';x.lineWidth=1;x.strokeRect(L+2,T+2,P-4,P-4);
// the sand: bright grains, plus a softer coloured layer under them
const sz=Math.max(1.2,P/520);x.fillStyle=col;x.globalAlpha=.35;x.beginPath();
for(let i=0;i<s.N;i+=2){x.rect(L+(px[i]+1)/2*P-sz,T+(py[i]+1)/2*P-sz,sz*2.2,sz*2.2)}x.fill();
x.fillStyle='#e6edf3';x.globalAlpha=.9;x.beginPath();const jit=s.kick*P*.006;
for(let i=0;i<s.N;i++){x.rect(L+(px[i]+1)/2*P+(jit?(Math.random()-.5)*jit:0),T+(py[i]+1)/2*P+(jit?(Math.random()-.5)*jit:0),sz,sz)}x.fill();
// centre bolt
x.globalAlpha=1;const bg=x.createRadialGradient(cx-P*.006,cy-P*.006,0,cx,cy,P*.022);bg.addColorStop(0,'#d0d0d0');bg.addColorStop(.6,'#6a6a6a');bg.addColorStop(1,'#202020');
x.fillStyle=bg;x.beginPath();x.arc(cx,cy,P*.022,0,PI*2);x.fill();x.strokeStyle='#111';x.lineWidth=2;x.beginPath();x.moveTo(cx-P*.012,cy);x.lineTo(cx+P*.012,cy);x.stroke();
// mode readout
x.globalAlpha=.6;x.fillStyle=col;x.font=`bold ${Math.round(M*.02)}px ui-monospace,monospace`;x.textBaseline='top';x.fillText(`MODE ${n}·${m}`,L,T+P+M*.015);
x.textAlign='right';x.fillText(`${Math.round(pk*24000/1024)} Hz`,L+P,T+P+M*.015);x.textAlign='left';
x.globalAlpha=1;x.fillStyle=g;x.fillRect(0,0,W,H)}});
// ── visualization 10: NIGHT CITY ── a skyline at night that is the equalizer. The front towers rise and fall with their
// band of the spectrum, windows switch on as their band gets louder, the back of the city breathes with the bass, rooftop
// beacons blink, searchlights sweep and flare on the beat, and the whole city shimmers upside down in the river below.
vzReg({name:'Night City',st:null,
init(){let seed=7;const rnd=()=>(seed=(seed*16807)%2147483647)/2147483647;
const layer=(n,y0,hMin,hMax,bands)=>{const b=[];let px=-.02;while(px<1.02){const w=.018+rnd()*.035*(bands?1:1.4);
 b.push({x:px,w,h:hMin+rnd()*(hMax-hMin),band:bands?Math.floor(Math.pow(b.length/(n||40),1.35)*260)+2:0,roof:rnd(),cols:Math.max(2,Math.round(w*180)),seed:Math.floor(rnd()*1e6),v:0,beacon:rnd()<.3,bp:rnd()*6});px+=w+.002+rnd()*.006}return b};
const back=layer(0,0,.18,.42,false),mid=layer(0,0,.14,.36,false),front=layer(46,0,.10,.55,true);front.forEach((b,i)=>b.band=Math.floor(Math.pow(i/front.length,1.5)*280)+2);
this.st={back,mid,front,lights:[{a:-.6,sp:.23},{a:.3,sp:-.17},{a:.9,sp:.29}],flash:0,stars:Array.from({length:160},()=>[rnd(),rnd()*.6,rnd()]),drift:0}},
draw(x,W,H,A,t){const s=this.st||(this.init(),this.st);const dt=Math.min(.05,Math.max(.001,t-(s.lt||t-.016)));s.lt=t;
const sp=A.spec,HY=H*.72,PI=Math.PI;if(A.beat===1)s.flash=1;s.flash=Math.max(0,s.flash-dt*2.4);s.drift+=dt;
// sky, stars, moon
x.globalCompositeOperation='source-over';x.globalAlpha=1;let g=x.createLinearGradient(0,0,0,HY);g.addColorStop(0,'#05070d');g.addColorStop(.7,'#1a1033');g.addColorStop(1,'#3a1640');x.fillStyle=g;x.fillRect(0,0,W,HY);
x.fillStyle='#e6edf3';for(const [sx,sy,sz] of s.stars){x.globalAlpha=.25+.5*Math.abs(Math.sin(t*.7+sz*30));x.fillRect(sx*W,sy*HY,1+sz*1.5,1+sz*1.5)}
const mx=W*.78,my=H*.17,mr=Math.min(W,H)*.06;x.globalAlpha=1;g=x.createRadialGradient(mx,my,mr*.8,mx,my,mr*4);g.addColorStop(0,'rgba(255,194,51,.18)');g.addColorStop(1,'rgba(255,194,51,0)');x.fillStyle=g;x.fillRect(mx-mr*4,my-mr*4,mr*8,mr*8);
x.fillStyle='#f2e6c9';x.beginPath();x.arc(mx,my,mr,0,PI*2);x.fill();x.fillStyle='#d9ccad';x.globalAlpha=.5;x.beginPath();x.arc(mx-mr*.3,my-mr*.2,mr*.18,0,PI*2);x.arc(mx+mr*.35,my+mr*.25,mr*.12,0,PI*2);x.fill();x.globalAlpha=1;
// searchlights behind the city
x.globalCompositeOperation='lighter';s.lights.forEach((l,k)=>{l.a+=l.sp*dt*(1+A.bass);if(Math.abs(l.a)>1.1)l.sp=-l.sp;const bx=W*(.2+k*.3),len=H*1.1,an=-PI/2+l.a*.6,sw=.05;
 const gr=x.createLinearGradient(bx,HY,bx+Math.cos(an)*len,HY+Math.sin(an)*len);const al=(.05+A.bass*.10+s.flash*.18).toFixed(3);gr.addColorStop(0,`rgba(88,214,255,${al})`);gr.addColorStop(1,'rgba(88,214,255,0)');
 x.fillStyle=gr;x.beginPath();x.moveTo(bx,HY);x.lineTo(bx+Math.cos(an-sw)*len,HY+Math.sin(an-sw)*len);x.lineTo(bx+Math.cos(an+sw)*len,HY+Math.sin(an+sw)*len);x.closePath();x.fill()});
x.globalCompositeOperation='source-over';
// buildings: draw one layer (and its reflection when asked)
const drawLayer=(L,col,winCol,scale,amp,lit,refl)=>{const wins=[],beacons=[];x.fillStyle=col;x.beginPath();
 for(const b of L){const v=b.band?sp[b.band]/255:A.bass;b.v+=(v-b.v)*Math.min(1,dt*(v>b.v?14:4));
  const h=(b.h*(1-amp)+b.h*amp*(.35+b.v*1.1))*H*scale,X=b.x*W,BW=b.w*W,top=HY-h;
  if(refl){x.rect(X,HY,BW,h*.9)}else{x.rect(X,top,BW,h);
   if(b.roof>.8){x.rect(X+BW*.4,top-h*.12,BW*.2,h*.12)}else if(b.roof>.65){x.rect(X+BW*.15,top-h*.05,BW*.7,h*.05)}
   if(b.beacon)beacons.push([X+BW/2,top-(b.roof>.8?h*.12:b.roof>.65?h*.05:0),b.bp])}
  if(lit){const cols=b.cols,rows=Math.max(2,Math.floor(h/(H*.022))),cw=BW/cols,rh=h/rows,thr=.12+b.v*.85;let r0=b.seed;
   for(let r=0;r<rows;r++)for(let c=0;c<cols;c++){r0=(r0*48271)%2147483647;if(r0/2147483647<thr)wins.push(X+c*cw+cw*.25,refl?HY+r*rh*.9+rh*.2:top+r*rh+rh*.25,cw*.5,rh*(refl?.35:.45),(r0>>8)&3)}}}
 x.fill();return [wins,beacons]};
const back=drawLayer(s.back,'#120d22','#a371f7',.9,.3,false,false);
drawLayer(s.mid,'#0d0b19','#a371f7',.8,.25,false,false);
const fr=drawLayer(s.front,'#06060c','#ffc233',1,.75,true,false);
// lit windows: most warm, some cool, a few pink
const wcol=['#ffc233','#ffc233','#58d6ff','#ff5c8a'];for(let k=0;k<4;k++){x.fillStyle=wcol[k];x.globalAlpha=.85;x.beginPath();const w=fr[0];for(let i=0;i<w.length;i+=5)if(w[i+4]===k)x.rect(w[i],w[i+1],w[i+2],w[i+3]);x.fill()}
// rooftop beacons
x.fillStyle='#ff3b1f';for(const [bx,by,bp] of fr[1]){const on=Math.sin(t*3+bp)>.4;x.globalAlpha=on?1:.15;x.fillRect(bx-2,by-6,4,4);if(on){x.globalAlpha=.25;x.beginPath();x.arc(bx,by-4,9,0,PI*2);x.fill()}}
// river: dark water, the city upside down, broken by ripples
x.globalAlpha=1;g=x.createLinearGradient(0,HY,0,H);g.addColorStop(0,'#0b0820');g.addColorStop(1,'#020205');x.fillStyle=g;x.fillRect(0,HY,W,H-HY);
x.save();x.beginPath();x.rect(0,HY,W,H-HY);x.clip();x.globalAlpha=.55;
const rf=drawLayer(s.front,'#0a0816','#ffc233',1,.75,true,true);
for(let k=0;k<4;k++){x.fillStyle=wcol[k];x.globalAlpha=.30;x.beginPath();const w=rf[0];for(let i=0;i<w.length;i+=5)if(w[i+4]===k){const wob=Math.sin(w[i+1]*.09+t*2.2)*W*.004*(1+A.mid*2);x.rect(w[i]+wob,w[i+1],w[i+2]*1.6,w[i+3])}x.fill()}
x.globalAlpha=1;x.strokeStyle='#05070d';x.lineWidth=2;for(let y=HY+3;y<H;y+=5+((y-HY)*.05)){x.globalAlpha=.6;x.beginPath();x.moveTo(0,y);x.lineTo(W,y);x.stroke()}
// moon path on the water
x.globalCompositeOperation='lighter';x.fillStyle='#ffc233';for(let y=HY+4;y<H;y+=6){const k=(y-HY)/(H-HY),ww=mr*(.6+k*2.5)*(.6+.4*Math.sin(y*.3+t*3));x.globalAlpha=.10*(1-k*.5);x.fillRect(mx-ww/2+Math.sin(y*.2+t)*8,y,ww,2)}
x.restore();
// shoreline glow + beat flash over the whole skyline
x.globalCompositeOperation='lighter';g=x.createLinearGradient(0,HY-H*.08,0,HY+H*.02);g.addColorStop(0,'rgba(255,92,138,0)');g.addColorStop(1,`rgba(255,92,138,${(.08+A.level*.12).toFixed(3)})`);x.globalAlpha=1;x.fillStyle=g;x.fillRect(0,HY-H*.08,W,H*.1);
if(s.flash>0){x.globalAlpha=s.flash*.08;x.fillStyle='#a371f7';x.fillRect(0,0,W,HY)}
x.globalCompositeOperation='source-over';x.globalAlpha=1}});
// ── visualization 11: SILK FLOW ── 3,000 threads of light carried by an invisible current. The current is a slowly
// churning field of curls; the bass speeds it up, the mids make it tighter and busier, the treble frays the threads, and
// every beat drops a whirlpool somewhere that pulls the silk into a spiral before it fades. Long trails, nothing is cleared.
vzReg({name:'Silk Flow',st:null,
init(){const N=3000,p=new Float32Array(N*3);for(let i=0;i<N;i++){p[i*3]=Math.random();p[i*3+1]=Math.random();p[i*3+2]=Math.random()*200}
this.st={N,p,vort:[],ph:0,fresh:true,cols:['#58d6ff','#a371f7','#ff5c8a','#ffc233']}},
draw(x,W,H,A,t){const s=this.st||(this.init(),this.st);const dt=Math.min(.05,Math.max(.001,t-(s.lt||t-.016)));s.lt=t;
const M=Math.min(W,H),PI=Math.PI;s.ph+=dt*(.08+A.mid*.25);
if(s.fresh||s.W!==W||s.H!==H){x.globalAlpha=1;x.globalCompositeOperation='source-over';x.fillStyle='#05070d';x.fillRect(0,0,W,H);s.fresh=false;s.W=W;s.H=H}
if(A.beat===1&&s.vort.length<5)s.vort.push({x:.15+Math.random()*.7,y:.15+Math.random()*.7,life:1,dir:Math.random()<.5?1:-1});
for(const v of s.vort)v.life-=dt*.45;s.vort=s.vort.filter(v=>v.life>0);
// fade the old trails a little each frame; a gentle, constant fade keeps the silk long and soft
x.globalCompositeOperation='source-over';x.globalAlpha=.035+A.treb*.03;x.fillStyle='#05070d';x.fillRect(0,0,W,H);
const k1=2.2+A.mid*2.5,ph=s.ph,sp=(.0016+A.bass*.0045+A.level*.001)*dt*60,fray=A.treb*.0025;
const ang=(u,v)=>Math.sin(u*k1+ph)*1.7+Math.cos(v*k1*1.3-ph*1.4)*1.7+Math.sin((u+v)*k1*.6+ph*.7)*1.2+Math.cos((u-v)*3.1-ph*.5)*.6;
x.globalCompositeOperation='lighter';x.lineWidth=Math.max(1.2,M/700);x.lineCap='round';
const p=s.p,N=s.N,G=s.cols.length;
for(let c=0;c<G;c++){x.strokeStyle=s.cols[c];x.globalAlpha=.24+A.level*.24;x.beginPath();
 for(let i=c;i<N;i+=G){let u=p[i*3],v=p[i*3+1];let a=ang(u*1.6,v);let dx=Math.cos(a),dy=Math.sin(a);
  for(const q of s.vort){const rx=u-q.x,ry=v-q.y,d2=rx*rx+ry*ry+.004,f=q.life*.03/d2;dx+=(-ry*q.dir-rx*.25)*f;dy+=(rx*q.dir-ry*.25)*f}
  const l=Math.hypot(dx,dy)||1,nu=u+dx/l*sp*(H/W)+(Math.random()-.5)*fray,nv=v+dy/l*sp;
  x.moveTo(u*W,v*H);x.lineTo(nu*W,nv*H);p[i*3]=nu;p[i*3+1]=nv;p[i*3+2]-=1;
  if(nu<0||nu>1||nv<0||nv>1||p[i*3+2]<0){p[i*3]=Math.random();p[i*3+1]=Math.random();p[i*3+2]=80+Math.random()*200}}
 x.stroke()}
// whirlpool cores glow while they last
for(const q of s.vort){const g=x.createRadialGradient(q.x*W,q.y*H,0,q.x*W,q.y*H,M*.06*q.life);g.addColorStop(0,`rgba(230,237,243,${(q.life*.035).toFixed(3)})`);g.addColorStop(1,'rgba(230,237,243,0)');x.globalAlpha=1;x.fillStyle=g;x.fillRect(q.x*W-M*.12,q.y*H-M*.12,M*.24,M*.24)}
x.globalCompositeOperation='source-over';x.globalAlpha=1}});
// ── visualization 12: TESSERACT ── a four-dimensional cube turning through the fourth dimension, shown the way a 3D cube's
// shadow looks on paper. The bass breathes its size, a beat kicks it into a faster turn through the hidden axis, every one of
// its 16 corners lights with its own band, and a smaller twin spins inside it the other way. Fading echoes trail the motion.
vzReg({name:'Tesseract',st:null,
init(){const V=[];for(let i=0;i<16;i++)V.push([i&1?1:-1,i&2?1:-1,i&4?1:-1,i&8?1:-1]);const E=[];for(let i=0;i<16;i++)for(let b=0;b<4;b++){const j=i^(1<<b);if(j>i)E.push([i,j])}
this.st={V,E,a:[0,0,0,0,0,0],kick:0,echo:[],stars:Array.from({length:220},()=>[Math.random()*2-1,Math.random()*2-1,Math.random()]),fov:0}},
draw(x,W,H,A,t){const s=this.st||(this.init(),this.st);const dt=Math.min(.05,Math.max(.001,t-(s.lt||t-.016)));s.lt=t;
const sp=A.spec,M=Math.min(W,H),cx=W/2,cy=H/2,PI=Math.PI;if(A.beat===1)s.kick=1;s.kick=Math.max(0,s.kick-dt*1.3);
// rotation speeds in the six planes: xy, xz, yz turn like a normal cube; xw, yw, zw turn through the 4th dimension
const rs=[.11,.17,.07,.31+A.bass*.5+s.kick*2.2,.19+A.mid*.4,.23+s.kick*1.2];for(let k=0;k<6;k++)s.a[k]+=rs[k]*dt;
const rot=(p,a)=>{let [X,Y,Z,Wd]=p,c,sn,u;
 c=Math.cos(a[0]);sn=Math.sin(a[0]);u=X*c-Y*sn;Y=X*sn+Y*c;X=u; c=Math.cos(a[1]);sn=Math.sin(a[1]);u=X*c-Z*sn;Z=X*sn+Z*c;X=u; c=Math.cos(a[2]);sn=Math.sin(a[2]);u=Y*c-Z*sn;Z=Y*sn+Z*c;Y=u;
 c=Math.cos(a[3]);sn=Math.sin(a[3]);u=X*c-Wd*sn;Wd=X*sn+Wd*c;X=u; c=Math.cos(a[4]);sn=Math.sin(a[4]);u=Y*c-Wd*sn;Wd=Y*sn+Wd*c;Y=u; c=Math.cos(a[5]);sn=Math.sin(a[5]);u=Z*c-Wd*sn;Wd=Z*sn+Wd*c;Z=u;return [X,Y,Z,Wd]};
const proj=(p,scale)=>{const k4=2.4/(2.4-p[3]*.9),X=p[0]*k4,Y=p[1]*k4,Z=p[2]*k4,k3=3.2/(3.2-Z*.55);return [cx+X*k3*scale,cy+Y*k3*scale,p[3],k3]};
// background: deep space, slow stars, a soft glow behind the shape
x.globalCompositeOperation='source-over';x.globalAlpha=1;x.fillStyle='#05070d';x.fillRect(0,0,W,H);
let g=x.createRadialGradient(cx,cy,0,cx,cy,M*.7);g.addColorStop(0,`rgba(163,113,247,${(.10+A.level*.14).toFixed(3)})`);g.addColorStop(1,'rgba(163,113,247,0)');x.fillStyle=g;x.fillRect(0,0,W,H);
x.fillStyle='#e6edf3';for(const st of s.stars){const z=(st[2]+t*.02)%1,k=1/(1.05-z);x.globalAlpha=z*.7;x.fillRect(cx+st[0]*W*.5*k*.5,cy+st[1]*H*.5*k*.5,1+z*1.5,1+z*1.5)}
const S=M*.135*(1+A.bass*.22+s.kick*.08);
const shape=(a,scale)=>s.V.map(v=>proj(rot(v,a),scale));
// echoes: the last few poses, faint
s.echo.unshift(s.a.slice());if(s.echo.length>7)s.echo.length=7;
x.globalCompositeOperation='lighter';x.lineCap='round';
const edges=(P,al,lw,cols)=>{for(let c=0;c<3;c++){x.strokeStyle=cols[c];x.globalAlpha=al;x.lineWidth=lw;x.beginPath();
 for(const [i,j] of s.E){const w=(P[i][2]+P[j][2])/2,bk=w>.35?0:w<-.35?2:1;if(bk!==c)continue;x.moveTo(P[i][0],P[i][1]);x.lineTo(P[j][0],P[j][1])}x.stroke()}};
const cols=['#58d6ff','#a371f7','#ff5c8a'];
for(let e=6;e>=2;e-=2){if(!s.echo[e])continue;edges(shape(s.echo[e],S),.06*(1-e/8),2,cols)}
// the inner twin turns the opposite way through the 4th dimension
const ai=s.a.map((v,k)=>k>=3?-v*1.3:v*.8),Pi=shape(ai,S*.42*(1+A.treb*.4));edges(Pi,.6,1.4,['#ffc233','#ffc233','#3fb950']);
// main body: a wide soft glow pass, then the crisp edges
const P=shape(s.a,S);edges(P,.12+s.kick*.1,8+s.kick*10,cols);edges(P,.85,1.8+A.level*1.5,cols);
// struts between the twin and the outer shape, lit by the mids
x.strokeStyle='#e6edf3';x.globalAlpha=.06+A.mid*.12;x.lineWidth=1;x.beginPath();for(let i=0;i<16;i++){x.moveTo(P[i][0],P[i][1]);x.lineTo(Pi[i][0],Pi[i][1])}x.stroke();
// corners: each one is a band of the spectrum
for(let i=0;i<16;i++){const b=2+Math.floor(Math.pow(i/15,1.6)*220),v=sp[b]/255,p=P[i],r=(2+v*9)*p[3];
 x.fillStyle=p[2]>0?'#58d6ff':'#ff5c8a';x.globalAlpha=.18*v+.05;x.beginPath();x.arc(p[0],p[1],r*3,0,PI*2);x.fill();
 x.fillStyle='#e6edf3';x.globalAlpha=.5+v*.5;x.beginPath();x.arc(p[0],p[1],r*.6+1,0,PI*2);x.fill()}
// beat: a ring wave from the centre
if(s.kick>0){x.strokeStyle='#a371f7';x.globalAlpha=s.kick*.35;x.lineWidth=2+s.kick*4;x.beginPath();x.arc(cx,cy,M*(.55-s.kick*.35),0,PI*2);x.stroke()}
x.globalCompositeOperation='source-over';x.globalAlpha=1;
const vg=x.createRadialGradient(cx,cy,M*.4,cx,cy,Math.hypot(cx,cy));vg.addColorStop(0,'rgba(5,7,13,0)');vg.addColorStop(1,'rgba(5,7,13,.7)');x.fillStyle=vg;x.fillRect(0,0,W,H)}});
try{VZ.i=Math.min(VZ.list.length-1,+(localStorage.getItem('mu-viz-i')||0)||0)}catch(e){VZ.i=0}
fetch('/vizpick').then(r=>r.json()).then(j=>{if(VZ.picked||!j||j.i==null)return;let i=VZ.list.findIndex(v=>v.name===j.name);if(i<0)i=+j.i;if(i>=0&&i<VZ.list.length&&i!==VZ.i){VZ.i=i;const v=VZ.list[i];if(v.init)v.init();try{localStorage.setItem('mu-viz-i',i)}catch(e){}}}).catch(()=>{});

document.addEventListener('keydown',e=>{if(e.key==='v'&&!VZ.on&&CUR==='music'&&!/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName))vzOpen()});
</script><script src="http://127.0.0.1:8831/ui/mono-dock.js"></script></body></html>"""



# ---------------------------------------------------------------- 🎨 THEMES: the whole page recoloured in one pass
# The page is written once in the "Neon Ice" palette. A theme is a hue map: the blue-grey surfaces move to `tint`,
# the cyan / blue / violet accents move to `cyan` / `blue` / `violet`. Status colours (red, amber, green) never move,
# so a warning looks like a warning in every theme. Pick one with the 🎨 button; the choice is kept in a cookie.
THEMES = {
    "neon":      {"label": "Neon Ice",   "desc": "the original: cyan on blue-black"},
    "synthwave": {"label": "Synthwave",  "desc": "hot pink and violet on deep purple", "tint": 268, "tint_sat": 1.5, "cyan": 318, "blue": 282, "violet": 190},
    "amber":     {"label": "Amber CRT",  "desc": "warm amber terminal glow",           "tint": 30,  "tint_sat": 1.0, "cyan": 38,  "blue": 24,  "violet": 50},
    "phosphor":  {"label": "Phosphor",   "desc": "green-screen hacker terminal",       "tint": 140, "tint_sat": 0.9, "cyan": 135, "blue": 160, "violet": 85},
    "ember":     {"label": "Ember",      "desc": "orange and crimson on charcoal",     "tint": 12,  "tint_sat": 0.8, "cyan": 20,  "blue": 345, "violet": 42},
    "deepsea":   {"label": "Deep Sea",   "desc": "teal and aqua on navy",              "tint": 205, "tint_sat": 1.7, "cyan": 165, "blue": 190, "violet": 215},
    "command":   {"label": "Command",    "desc": "violet and lavender on deep purple-black", "tint": 262, "tint_sat": 1.6, "cyan": 278, "blue": 256, "violet": 300},
    "ghost":     {"label": "Ghost",      "desc": "near-monochrome, calm and quiet",    "tint": 215, "tint_sat": 0.35, "cyan": 210, "blue": 210, "violet": 210, "accent_sat": 0.16},
}
_HEX = re.compile(r"(?<![&\w])#([0-9a-fA-F]{6})(?![0-9a-fA-F]{3})")
_RGB = re.compile(r"(rgba?\()\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})")
_PAGES = {}


def _theme_rgb(th, r, g, b):
    import colorsys
    h, l, sat = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
    hue = h * 360
    grey = 200 <= hue <= 226 and (sat < 0.6 or l < 0.2)
    if grey and "tint" in th:                                        # surfaces, borders, text
        h, sat = th["tint"] / 360, min(1.0, sat * th.get("tint_sat", 1.0))
    elif sat >= 0.5 and l >= 0.25:
        key = "cyan" if 180 <= hue < 202 else "blue" if 202 <= hue <= 226 else "violet" if 255 <= hue <= 272 else None
        if not key or key not in th:
            return r, g, b
        h, sat = th[key] / 360, sat * th.get("accent_sat", 1.0)
    else:
        return r, g, b
    return tuple(round(x * 255) for x in colorsys.hls_to_rgb(h, l, sat))


def _theme_html(name, html):
    """Any page written in Neon Ice colours, mapped into the chosen theme."""
    th = THEMES.get(name) or THEMES["neon"]
    if len(th) <= 2:
        return html
    def hexsub(m):
        n = int(m.group(1), 16)
        return "#%02x%02x%02x" % _theme_rgb(th, n >> 16, n >> 8 & 255, n & 255)
    def rgbsub(m):
        return m.group(1) + "%d,%d,%d" % _theme_rgb(th, int(m.group(2)), int(m.group(3)), int(m.group(4)))
    return _RGB.sub(rgbsub, _HEX.sub(hexsub, html))


# 1.1.4: 🔧 Engines, the offline gasoline + diesel engine reference (built in the engines thread, embedded to stay single-file)
ENGINES_Z = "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"
_ENG_PAGES = {}


def engines_page(name):
    name = name if name in THEMES else "neon"
    if name not in _ENG_PAGES:
        _ENG_PAGES[name] = _theme_html(name, zlib.decompress(base64.b64decode(ENGINES_Z)).decode("utf-8")).encode()
    return _ENG_PAGES[name]


def themed_page(name):
    """PAGE with every colour mapped into the chosen theme (built once per theme, then served from memory)."""
    name = name if name in THEMES else "neon"
    if name not in _PAGES:
        page = _theme_html(name, PAGE)
        sw = lambda t, c: "#%02x%02x%02x" % _theme_rgb(t, *c)
        info = [{"id": k, "label": t["label"], "desc": t["desc"], "sw": [sw(t, c) for c in ((13, 17, 23), (22, 27, 34), (88, 214, 255), (31, 111, 235), (163, 113, 247))]}
                for k, t in THEMES.items()]
        _PAGES[name] = page.replace("/*MONO_THEMES*/[]", json.dumps(info)).replace("/*MONO_THEME*/'neon'", json.dumps(name)).encode()
    return _PAGES[name]


# ---------------------------------------------------------------- 🧪 ARTIFACTS: code MONOLITH writes, kept in ~/monolith/artifacts, run from the dashboard
ART_DIR = f"{DATA}/artifacts"
ART_TEXT_LIMIT = 2_000_000
ART_EDIT_LOCK = threading.Lock()
ART_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\- ]{0,119}$")
ART_RUNNERS = {".py": ["python3", "-u"], ".sh": ["bash"], ".bash": ["bash"], ".js": ["node"], ".mjs": ["node"], ".rb": ["ruby"],
               ".pl": ["perl"], ".lua": ["lua"], ".php": ["php"], ".ts": ["npx", "--yes", "tsx"], ".r": ["Rscript"], ".R": ["Rscript"]}
ART_PREVIEW = {".html", ".htm", ".svg", ".md", ".txt", ".json", ".csv", ".png", ".jpg", ".jpeg", ".gif", ".webp"}
ART_RUNS = {}
ART_MIME = {".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".json": "application/json", ".csv": "text/plain; charset=utf-8",
            ".md": "text/plain; charset=utf-8", ".txt": "text/plain; charset=utf-8", ".css": "text/css", ".js": "text/javascript"}


def _art_dir(subdir=None, restore_owner=False):
    path = os.path.join(ART_DIR, subdir) if subdir else ART_DIR
    return _desktop_dir(path, create=True, restore_owner=restore_owner)


def _art_write_new(directory, name, data, mode):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            _desktop_own_fd(fd)
            os.fchmod(fd, mode)
            os.fsync(fd)
    except BaseException:
        os.unlink(name, dir_fd=directory)
        raise


def _art_init():
    readme = ("MONOLITH'S ARTIFACTS\n==================\nCode, scripts and web pages MONOLITH writes for you land here.\n"
              "Open them in the MONOLITH dashboard → 🧪 Artifacts: edit, ▶ Run (as you, not root, with a time limit) or preview pages live.\n"
              "Older versions are kept in .versions/ and deleted files in .trash/ — nothing is lost.\n")
    with _art_dir(restore_owner=True) as directory:
        try:
            _art_write_new(directory, "README.txt", readme.encode(), 0o644)
        except FileExistsError:
            pass


def _art_path(name):
    name = (name or "").strip()
    if not ART_NAME.fullmatch(name) or ".." in name:
        raise ValueError("bad file name — use letters, numbers, dots and dashes, like hangman.py")
    return os.path.join(ART_DIR, name)


def _art_open_read(directory, name):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(os.path.basename(_art_path(name)), flags, dir_fd=directory)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError("select a regular file")
    return os.fdopen(fd, "rb")


def art_list():
    _art_init(); out = []
    with _art_dir(".versions") as history:
        versions = collections.Counter(v.rpartition(".")[0] for v in os.listdir(history))
    with _art_dir() as directory, os.scandir(directory) as entries:
        for item in entries:
            name = item.name
            if not ART_NAME.fullmatch(name) or ".." in name:
                continue
            try:
                info = item.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            ext = os.path.splitext(name)[1]
            out.append({"name": name, "size": info.st_size, "mtime": info.st_mtime, "run": ext in ART_RUNNERS,
                        "preview": ext.lower() in ART_PREVIEW, "versions": versions[name]})
    out.sort(key=lambda item: -item["mtime"])
    runs = [{k: r[k] for k in ("id", "name", "state", "rc", "started", "ended")} for r in sorted(ART_RUNS.values(), key=lambda r: -r["started"])[:12]]
    return {"dir": ART_DIR.replace(HOME, "~"), "files": out, "runs": runs, "runners": sorted(ART_RUNNERS)}


def art_read(name):
    with _art_dir() as directory, _art_open_read(directory, name) as src:
        return _art_text(name, src)


def _art_text(name, src):
    raw = src.read(ART_TEXT_LIMIT + 1)
    if len(raw) > ART_TEXT_LIMIT:
        return {"name": name, "binary": True, "content": "(file over 2 MB — open it in a text editor)"}
    try:
        if b"\x00" not in raw:
            return {"name": name, "content": raw.decode("utf-8"), "binary": False}
    except UnicodeDecodeError:
        pass
    return {"name": name, "binary": True, "content": "(binary file)"}


def _art_version_name(name):
    return f"{name}.{time.strftime('%Y%m%d-%H%M%S')}-{os.urandom(8).hex()}"


def art_save(name, content, new=False):
    name = os.path.basename(_art_path(name))
    data = content.encode("utf-8")
    if len(data) > ART_TEXT_LIMIT or b"\x00" in data:
        raise ValueError("the editor accepts UTF-8 text up to 2 MB")
    mode = 0o755 if os.path.splitext(name)[1] in (".sh", ".py", ".bash") else 0o644
    with ART_EDIT_LOCK, _art_dir() as directory:
        try:
            with _art_open_read(directory, name) as src:
                old = _art_text(name, src)
                mode = os.fstat(src.fileno()).st_mode & 0o777
        except FileNotFoundError:
            old = None
        if old:
            if new:
                return f"{name} already exists"
            if old["binary"]:
                raise ValueError("this file cannot be edited in the dashboard")
            if old["content"] == content:
                return f"{name}: no changes"
            with _art_dir(".versions") as history:
                _art_write_new(history, _art_version_name(name), old["content"].encode("utf-8"), 0o600)
        tmp = ".edit-" + os.urandom(12).hex()
        _art_write_new(directory, tmp, data, mode)
        try:
            if old is None:
                os.link(tmp, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
            else:
                os.replace(tmp, name, src_dir_fd=directory, dst_dir_fd=directory)
        finally:
            try:
                os.unlink(tmp, dir_fd=directory)
            except FileNotFoundError:
                pass
    LOG.info("ARTIFACT saved %s (%d bytes)", name, len(data))
    return f"saved {name}"


def art_delete(name):
    name = os.path.basename(_art_path(name))
    with ART_EDIT_LOCK, _art_dir() as directory, _art_dir(".trash") as trash:
        if not stat.S_ISREG(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode):
            raise ValueError("select a regular file")
        os.rename(name, _art_version_name(name), src_dir_fd=directory, dst_dir_fd=trash)
    return f"moved {name} to .trash (recoverable)"


def art_run(name, args="", timeout=120):
    p = _art_path(name); ext = os.path.splitext(name)[1]
    runner = ART_RUNNERS.get(ext)
    if not runner:
        return {"msg": f"can't run {ext or 'this'} files — runnable: {' '.join(sorted(ART_RUNNERS))}"}
    if not shutil.which(runner[0]):
        return {"msg": f"{runner[0]} is not installed (sudo apt install {'nodejs' if runner[0] in ('node', 'npx') else runner[0]})"}
    if sum(1 for r in ART_RUNS.values() if r["state"] == "running") >= 3:
        return {"msg": "3 programs are already running — stop one first"}
    uid, gid, uhome = _desktop_user()
    rid = f"{int(time.time() * 1000):x}"
    import shlex
    try:
        extra = shlex.split(args or "")[:20]
    except ValueError:
        extra = []
    env = {"HOME": uhome, "USER": USER, "LOGNAME": USER, "PATH": f"{uhome}/.local/bin:/usr/local/bin:/usr/bin:/bin:/usr/games", "LANG": "C.UTF-8",
           "PYTHONUNBUFFERED": "1", "TERM": "dumb", "COLUMNS": "100"}

    def drop():                                      # run as you, never as root
        os.setsid(); os.setgid(gid); os.initgroups(USER, gid); os.setuid(uid)
        try:
            import resource
            resource.setrlimit(resource.RLIMIT_AS, (4 << 30, 4 << 30))          # 4 GB memory cap
            resource.setrlimit(resource.RLIMIT_NPROC, (256, 256))               # no fork bombs
        except Exception:
            pass
    proc = subprocess.Popen(runner + [p] + extra, cwd=ART_DIR, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            preexec_fn=drop, bufsize=0)
    r = {"id": rid, "name": name, "state": "running", "rc": None, "started": time.time(), "ended": None, "out": "", "proc": proc, "timeout": timeout}
    ART_RUNS[rid] = r

    def pump():
        try:
            while True:
                b = proc.stdout.read1(4096) if hasattr(proc.stdout, "read1") else proc.stdout.read(1)
                if not b:
                    break
                r["out"] = (r["out"] + b.decode("utf-8", "replace"))[-200_000:]
        except Exception:
            pass
        rc = proc.wait(); r.update(rc=rc, ended=time.time(), state=r["state"] if r["state"] in ("stopped", "timeout") else ("done" if rc == 0 else "failed"))
        LOG.info("ARTIFACT run %s %s -> %s", name, rid, rc)

    def watchdog():
        while proc.poll() is None:
            if time.time() - r["started"] > r["timeout"]:
                r["state"] = "timeout"; r["out"] += f"\n[stopped: ran longer than {r['timeout']} s]\n"
                try:
                    os.killpg(proc.pid, 9)
                except Exception:
                    proc.kill()
                break
            time.sleep(0.5)
    threading.Thread(target=pump, daemon=True).start(); threading.Thread(target=watchdog, daemon=True).start()
    for old in sorted(ART_RUNS.values(), key=lambda r: r["started"])[:-20]:
        if old["state"] != "running":
            ART_RUNS.pop(old["id"], None)
    return {"msg": f"▶ running {name} as {USER} (stops after {timeout} s)", "id": rid}


def art_input(rid, text):
    r = ART_RUNS.get(rid)
    if not r or r["state"] != "running":
        return "that program isn't running"
    try:
        r["proc"].stdin.write((text + "\n").encode()); r["proc"].stdin.flush(); r["out"] += text + "\n"
        return "sent"
    except Exception as e:
        return f"could not send: {e}"


def art_stop(rid):
    r = ART_RUNS.get(rid)
    if not r or r["state"] != "running":
        return "not running"
    r["state"] = "stopped"
    try:
        os.killpg(r["proc"].pid, 9)
    except Exception:
        r["proc"].kill()
    r["out"] += "\n[stopped by you]\n"
    return "stopped"


def art_run_view(rid):
    r = ART_RUNS.get(rid)
    if not r:
        return {"err": "unknown run"}
    return {k: r[k] for k in ("id", "name", "state", "rc", "started", "ended", "out", "timeout")}


# ---------------------------------------------------------------- 🎮 ~/monolith/games: launchers, offline installers, DOS folder
GAMES_DIR = f"{DATA}/games"


def games_dir_init():
    for d in (GAMES_DIR, f"{GAMES_DIR}/launchers", f"{GAMES_DIR}/debs", f"{GAMES_DIR}/debs/partial", f"{GAMES_DIR}/dos"):
        os.makedirs(d, exist_ok=True)
    rd = f"{GAMES_DIR}/README.txt"
    if not os.path.exists(rd):
        open(rd, "w").write(
            "MONOLITH GAMES\n==============\n"
            "launchers/  one launcher per installed game — double-click to play (right-click → Allow Launching the first time)\n"
            "debs/       the offline installers apt downloaded for every game — reinstall with no internet:\n"
            "              sudo apt install ./debs/<game>_*.deb\n"
            "dos/        put DOS games here; in DOSBox type:  mount c ~/monolith/games/dos  then  c:\n\n"
            "Why the games themselves live in /usr/games: Linux installs programs system-wide so updates, menus and\n"
            "dependencies work. Moving them would break them. Everything you need to find, launch and reinstall them is here.\n")
    try:
        uid, gid, _ = _desktop_user()
        subprocess.run(["chown", "-R", f"{uid}:{gid}", GAMES_DIR], capture_output=True, timeout=120)
    except Exception:
        pass


def game_launcher(g):
    """Put a double-click launcher for an installed game into ~/monolith/games/launchers."""
    try:
        games_dir_init()
        files = subprocess.run(["dpkg", "-L"] + g["pkgs"], capture_output=True, text=True, timeout=15).stdout.splitlines()
        desks = [f for f in files if f.startswith("/usr/share/applications/") and f.endswith(".desktop")]
        safe = re.sub(r"[^A-Za-z0-9 ._'-]", "", g.get("title") or g["id"]).strip() or g["id"]
        made = 0
        for d in desks[:3]:
            dst = f"{GAMES_DIR}/launchers/{os.path.basename(d)}"
            shutil.copy(d, dst); os.chmod(dst, 0o755); made += 1
        if not desks:
            bins = [f for f in files if re.match(r"^/usr/(games|bin)/[^/]+$", f) and os.path.isfile(f)]
            if bins:
                dst = f"{GAMES_DIR}/launchers/{safe}.desktop"
                open(dst, "w").write(f"[Desktop Entry]\nType=Application\nName={safe}\nExec={bins[0]}\nTerminal=true\nIcon=applications-games\nCategories=Game;\n")
                os.chmod(dst, 0o755); made += 1
        uid, gid, _ = _desktop_user()
        subprocess.run(["chown", "-R", f"{uid}:{gid}", f"{GAMES_DIR}/launchers", f"{GAMES_DIR}/debs"], capture_output=True, timeout=60)
        return made
    except Exception:
        LOG.error("game launcher %s\n%s", g.get("id"), traceback.format_exc())
        return 0



# ---------------------------------------------------------------- 🎵 MUSIC: live generative synth + free music (Creative Commons netlabels, public-domain classical)
MUSIC_DIR = f"{MEDIA}/music"
MUSIC_CACHE = f"{MUSIC_DIR}/cache"
MUSIC_COVERS = f"{MUSIC_DIR}/covers"          # 1.2.4: album art, fetched once from the Internet Archive and kept offline
_COVER_LOCK = threading.Lock()


def music_cover(ident):
    """(bytes, mime) of an album's cover art, or (None, None). Biggest real image in the item; the Archive's own thumbnail as a fallback."""
    if not re.match(r"^[A-Za-z0-9._-]{1,120}$", ident or ""):
        return None, None
    os.makedirs(MUSIC_COVERS, exist_ok=True)
    for ext, ct in ((".jpg", "image/jpeg"), (".png", "image/png")):
        f = f"{MUSIC_COVERS}/{ident}{ext}"
        if os.path.exists(f):
            return open(f, "rb").read(), ct
    miss = f"{MUSIC_COVERS}/{ident}.none"
    if os.path.exists(miss) and time.time() - os.path.getmtime(miss) < 86400:
        return None, None
    with _COVER_LOCK:
        url = None
        try:
            meta = _mu_meta(ident)
            imgs = [f for f in meta.get("files") or [] if re.search(r"\.(jpe?g|png)$", f.get("name", ""), re.I)
                    and not re.search(r"(?i)(_thumb|thumbs/|__ia_thumb|spectrogram)", f.get("name", ""))]
            if imgs:
                pref = lambda f: (bool(re.search(r"(?i)cover|front|folder|album|art", f["name"])), f.get("source") == "original", int(f.get("size") or 0))
                best = max((f for f in imgs if int(f.get("size") or 0) < 12e6), key=pref, default=None)
                if best:
                    url = f"https://archive.org/download/{ident}/{urllib.parse.quote(best['name'])}"
        except Exception:
            pass
        for u in [x for x in (url, f"https://archive.org/services/img/{ident}") if x]:
            try:
                r = urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "MONOLITH-dashboard"}), timeout=25)
                body = r.read(12_000_001)
                ct = r.headers.get("Content-Type", "")
                if len(body) > 12e6 or len(body) < 200 or not ct.startswith("image/"):
                    continue
                ext = ".png" if "png" in ct else ".jpg"
                with open(f"{MUSIC_COVERS}/{ident}{ext}", "wb") as fh:
                    fh.write(body)
                give_to_user(f"{MUSIC_COVERS}/{ident}{ext}")
                return body, ("image/png" if ext == ".png" else "image/jpeg")
            except Exception:
                continue
        try:
            open(miss, "w").close()
        except Exception:
            pass
    return None, None
MUSIC_MINE = f"{MUSIC_DIR}/mine"
MUSIC_CAP = int(float(os.environ.get("MONO_MUSIC_CAP_GB", "0")) * 1e9)     # total music cache cap (1.1.4); default 0 = off: your 1.1.3 rule, never delete saved music unless he sets MONO_MUSIC_CAP_GB.
# Download-all checks this before every download and will not take a track that would not fit, so the cache
# never runs past it. 0 still means "no cap" (nothing ever deleted, grows to fill the disk). you can raise
# or lower it with MONO_MUSIC_CAP_GB. This also caps on-demand eviction in _mu_publish so the whole cache
# (download-all + what you play by hand) stays within it.
MUSIC_RESERVE = int(float(os.environ.get("MONO_MUSIC_RESERVE_GB", "20")) * 1e9)  # downloading stops while the disk has less than this free
MUSIC_ALL_FILE = f"{STATE_DIR}/music-download-all.json"
MUSIC_CAT_FILE = f"{STATE_DIR}/music-catalog.json"
MUSIC_FAV_FILE = f"{STATE_DIR}/music-favorites.json"
_NL = 'collection:netlabels AND mediatype:audio AND '
STATIONS = [
    {"id": "gen", "icon": "🤖", "name": "MONOLITH Synth · live", "desc": "Endless chill synth house composed live by MONOLITH — new track every ~3 min, zero disk", "gen": True},
    {"id": "chill", "icon": "🌊", "name": "Chillout & Downtempo", "desc": "Chillout, downtempo, chillwave", "q": _NL + 'subject:(chillout OR "chill out" OR downtempo OR "chill house" OR chillwave)'},
    {"id": "synthwave", "icon": "🌆", "name": "Synthwave", "desc": "Synthwave, retrowave, nu disco", "q": _NL + 'subject:(synthwave OR retrowave OR outrun OR "nu disco" OR synthpop)'},
    {"id": "house", "icon": "🏠", "name": "Deep House", "desc": "Deep, tech and minimal house", "q": _NL + 'subject:("deep house" OR house OR "tech house" OR "minimal house")'},
    {"id": "techno", "icon": "🔊", "name": "Techno", "desc": "Techno, minimal, dub techno", "q": _NL + 'subject:(techno OR "minimal techno" OR "dub techno")'},
    {"id": "electro", "icon": "⚡", "name": "Electronica & IDM", "desc": "Electronica, IDM, electro", "q": _NL + 'subject:(electronica OR idm OR electro)'},
    {"id": "trance", "icon": "🌀", "name": "Trance", "desc": "Trance, progressive, psytrance", "q": _NL + 'subject:(trance OR psytrance OR "progressive trance" OR goa)'},
    {"id": "dnb", "icon": "🥁", "name": "Drum & Bass", "desc": "Drum and bass, jungle, breakbeat", "q": _NL + 'subject:("drum and bass" OR "drum & bass" OR dnb OR jungle OR breakbeat)'},
    {"id": "ambient", "icon": "🌌", "name": "Ambient", "desc": "Ambient, drone, space music", "q": _NL + 'subject:(ambient OR drone OR "space ambient")'},
    {"id": "classical", "icon": "🎻", "name": "Classical", "desc": "Orchestral, chamber, piano — public-domain recordings from Musopen",
     "q": 'collection:musopen AND mediatype:audio', "extra": ["MusopenCollectionAsFlac"], "rows": 45, "per": 60, "maxdur": 2700},
    {"id": "piano", "icon": "🎹", "name": "Piano", "desc": "Chopin, sonatas, nocturnes, études — picked from the Musopen recordings", "from": "classical",
     "match": r"(?i)chopin|piano|sonata|nocturne|etude|étude|prelude|waltz|ballade|mazurka|goldberg|scherzo|impromptu"},
    {"id": "jazz", "icon": "🎷", "name": "Jazz", "desc": "Jazz, nu-jazz, jazz-hop", "q": _NL + 'subject:(jazz OR "nu jazz" OR "jazz hop")'},
    {"id": "lofi", "icon": "☕", "name": "Lo-fi", "desc": "Lo-fi beats and chillhop", "q": _NL + 'subject:(lofi OR "lo-fi" OR chillhop OR "lo-fi hip hop")'},
    {"id": "hiphop", "icon": "🎤", "name": "Hip-hop", "desc": "Hip-hop, rap, trip-hop, instrumental beats", "q": _NL + 'subject:("hip hop" OR "hip-hop" OR hiphop OR rap OR "trip hop")'},
    {"id": "rock", "icon": "🎸", "name": "Rock & Indie", "desc": "Rock, indie, post-rock", "q": _NL + 'subject:(rock OR "indie rock" OR "post-rock" OR indie)'},
    {"id": "metal", "icon": "🤘", "name": "Metal", "desc": "Metal, doom, stoner", "q": _NL + 'subject:(metal OR "heavy metal" OR doom OR stoner)'},
    {"id": "punk", "icon": "🧷", "name": "Punk", "desc": "Punk, hardcore, garage", "q": _NL + 'subject:(punk OR "punk rock" OR hardcore OR garage)'},
    {"id": "pop", "icon": "🍬", "name": "Pop", "desc": "Pop, indie pop, dream pop", "q": _NL + 'subject:(pop OR "indie pop" OR "dream pop" OR electropop)'},
    {"id": "funk", "icon": "🕺", "name": "Funk, Soul & Disco", "desc": "Funk, soul, disco, groove", "q": _NL + 'subject:(funk OR soul OR disco OR groove)'},
    {"id": "reggae", "icon": "🌴", "name": "Reggae & Dub", "desc": "Reggae, dub, ska", "q": _NL + 'subject:(reggae OR dub OR ska OR dancehall)'},
    {"id": "world", "icon": "🌎", "name": "World & Latin", "desc": "World music, latin, cumbia", "q": _NL + 'subject:(world OR "world music" OR latin OR cumbia OR afrobeat)'},
    {"id": "folk", "icon": "🪕", "name": "Folk & Acoustic", "desc": "Folk, acoustic, singer-songwriter", "q": _NL + 'subject:(folk OR acoustic OR "singer-songwriter")'},
    {"id": "blues", "icon": "🎺", "name": "Blues & Country", "desc": "Blues, country, americana", "q": _NL + 'subject:(blues OR country OR americana OR bluegrass)'},
    {"id": "experimental", "icon": "🧪", "name": "Experimental", "desc": "Experimental, noise, avant-garde", "q": _NL + 'subject:(experimental OR noise OR "avant-garde" OR avantgarde)'},
    {"id": "soundtrack", "icon": "🎬", "name": "Soundtrack", "desc": "Cinematic, soundtrack, instrumental", "q": _NL + 'subject:(soundtrack OR cinematic OR "film music" OR instrumental)'},
    {"id": "chip", "icon": "👾", "name": "Chiptune", "desc": "8-bit and chiptune", "q": _NL + 'subject:(chiptune OR 8bit OR "8-bit" OR chipmusic)'},
    {"id": "mine", "icon": "📁", "name": "My music", "desc": "Your own files in ~/monolith/media/music/mine", "mine": True},
]
MUSIC = {"cat": {}, "at": 0, "building": False, "msg": "", "tried": 0, "err": "", "err_at": 0, "warned": 0}
TRACKS = {}
_MU_LOCK = threading.Lock()
_MU_CACHE_LOCK = threading.Lock()
_MU_DL = {}


def _mu_dur(x):
    try:
        if not x:
            return 0
        if ":" in str(x):
            s = 0
            for p in str(x).split(":"):
                s = s * 60 + float(p)
            return int(s)
        return int(float(x))
    except Exception:
        return 0


def _mu_tid(ident, name):
    import hashlib
    return hashlib.sha1(f"{ident}/{name}".encode()).hexdigest()[:14]


def _mu_pretty(t, artist=""):
    """'Aydio_-_01_-_Track' → 'Track'; 'quiz050-01-ryan_l-untitled' → 'ryan l untitled' """
    t = str(t).replace("_", " ").strip()
    parts = [p.strip() for p in re.split(r"\s+-\s+", t) if p.strip()]
    if len(parts) >= 3 and re.fullmatch(r"\d{1,3}", parts[1]):
        parts = parts[2:]
    elif len(parts) >= 2 and artist and parts[0].lower() == str(artist).lower():
        parts = parts[1:]
    t = " - ".join(parts) or t
    t = re.sub(r"^\d{1,3}[\s.-]+(?=\D)", "", t)
    return t[:120] or "untitled"


def _mu_tracks(meta, ident, per, maxdur):
    files = meta.get("files") or []
    groups = {}
    for f in files:
        n = f.get("name", "")
        if n.lower().endswith(".mp3"):
            groups.setdefault(re.sub(r"(?i)(_64kb|_vbr)?\.mp3$", "", n), []).append(f)
    md = meta.get("metadata") or {}
    album = md.get("title") if isinstance(md.get("title"), str) else ""
    creator = md.get("creator") if isinstance(md.get("creator"), str) else (md.get("creator") or [""])[0] if md.get("creator") else ""
    lic = md.get("licenseurl") or ""
    out = []
    for base, fs in sorted(groups.items()):
        size = lambda f: int(f.get("size") or 0)
        vbr = [f for f in fs if f["name"].lower().endswith("_vbr.mp3")]
        orig = [f for f in fs if not re.search(r"(?i)(_64kb|_vbr)\.mp3$", f["name"])]
        k64 = [f for f in fs if f["name"].lower().endswith("_64kb.mp3")]
        pick = (vbr or [f for f in orig if 0 < size(f) <= 20e6] or k64 or fs)[0]
        title = _mu_pretty(next((f.get("title") for f in fs if f.get("title")), "") or os.path.basename(base), creator)
        dur = max(_mu_dur(f.get("length")) for f in fs)
        if dur and (dur < 60 or dur > maxdur):
            continue
        artist = next((f.get("artist") or f.get("creator") for f in fs if f.get("artist") or f.get("creator")), "") or creator
        out.append({"tid": _mu_tid(ident, pick["name"]), "title": str(title)[:120], "artist": str(artist)[:80], "album": str(album)[:100],
                    "dur": dur, "size": size(pick), "lic": lic, "page": f"https://archive.org/details/{ident}",
                    "url": f"https://archive.org/download/{ident}/{urllib.parse.quote(pick['name'])}"})
        if len(out) >= per:
            break
    return out


def _mu_meta(ident):
    try:
        return ia_json(f"https://archive.org/metadata/{ident}")
    except Exception:
        return {}


def music_build(force=False):
    """Build the station catalog from the Internet Archive (once every few days, in the background)."""
    if MUSIC["building"]:
        return
    missing = [st["id"] for st in STATIONS if "q" in st and st["id"] not in MUSIC["cat"]]
    if not force and time.time() - MUSIC["tried"] < 900:
        return                                  # the last try was minutes ago (probably no internet): don't hammer, don't spam the log
    if not force and MUSIC["cat"] and time.time() - MUSIC["at"] < 3 * 86400 and not missing:
        return
    MUSIC.update(building=True, msg="reading free music catalogs…", tried=time.time())
    import concurrent.futures as cf
    cat = dict(MUSIC["cat"]); complete = True
    try:
        for st in STATIONS:
            if "q" not in st:
                continue
            MUSIC["msg"] = f"reading {st['name']}…"
            try:
                q = urllib.parse.quote(st["q"])
                d = ia_json(f"https://archive.org/advancedsearch.php?q={q}&fl[]=identifier&sort[]=downloads+desc&rows={st.get('rows', 60)}&output=json")
                ids = [x["identifier"] for x in d["response"]["docs"]] + st.get("extra", [])
            except Exception as e:
                # the Internet Archive is unreachable: the other stations would fail the same way, so stop here with ONE line
                LOG.warning("music catalog: the Internet Archive did not answer (%s) — keeping the saved lists, trying again later", e)
                MUSIC["msg"] = ""; complete = False; break
            tracks = []
            with cf.ThreadPoolExecutor(8) as ex:
                for ident, meta in zip(ids, ex.map(_mu_meta, ids)):
                    try:
                        tracks += _mu_tracks(meta, ident, st.get("per", 8), st.get("maxdur", 1800))
                    except Exception:
                        pass
            if tracks or st["id"] not in cat:      # an empty answer never wipes a list we already have
                cat[st["id"]] = tracks[:600]
        for st in STATIONS:
            if st.get("from") and st["from"] in cat:
                rx = re.compile(st["match"])
                cat[st["id"]] = [t for t in cat[st["from"]] if rx.search(t["title"] + " " + t["album"])]
        # only a build that reached the Archive counts as fresh; a failed one is tried again instead of waiting 3 days
        if not complete:                  # 1.1.3: a failed build (no internet) must never wipe the saved lists
            merged = dict(MUSIC["cat"]); merged.update({k: v for k, v in cat.items() if v}); cat = merged
        MUSIC.update(cat=cat, at=time.time() if complete else MUSIC["at"], msg="")
        try:
            if any(cat.values()):
                save_json(MUSIC_CAT_FILE, {"at": MUSIC["at"], "cat": cat})
        except Exception:
            pass
        _mu_index()
        LOG.info("music catalog: %s", {k: len(v) for k, v in cat.items()})
    except Exception as e:
        MUSIC["msg"] = f"catalog failed: {e}"; LOG.error("music build\n%s", traceback.format_exc())
    finally:
        MUSIC["building"] = False


def _mu_index():
    global TRACKS
    tracks = {}
    for sid, ts in MUSIC["cat"].items():
        for t in ts:
            tracks[t["tid"]] = dict(t, st=sid)
    for t in _mu_mine():
        tracks[t["tid"]] = dict(t, st="mine")
    TRACKS = tracks


def _mu_open_mine(path):
    # Resolve in-collection file aliases, then pin each real directory before opening the leaf.
    root = os.path.abspath(MUSIC_MINE)
    real = os.path.realpath(path)
    if os.path.commonpath((root, real)) != root or os.path.commonpath((root, os.path.abspath(path))) != root:
        raise PermissionError("track is outside My music")
    with _desktop_dir(os.path.dirname(real)) as directory:
        fd = os.open(os.path.basename(real), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError("track is not a regular file")
    return os.fdopen(fd, "rb")


def _mu_mine():
    out = []
    try:
        with _desktop_dir(MUSIC_MINE) as root:
            for subdir, dirs, names, directory in os.fwalk(".", dir_fd=root, follow_symlinks=False):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for name in names:
                    if name.startswith(".") or not re.search(r"(?i)\.(mp3|ogg|opus|flac|m4a|aac|wav)$", name):
                        continue
                    fp = os.path.normpath(os.path.join(MUSIC_MINE, subdir, name))
                    try:
                        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                        if stat.S_ISLNK(info.st_mode):
                            with _mu_open_mine(fp) as source:
                                info = os.fstat(source.fileno())
                        if stat.S_ISREG(info.st_mode):
                            out.append({"tid": "m" + _mu_tid("mine", fp)[1:], "title": os.path.splitext(name)[0], "artist": "",
                                        "album": "My music", "dur": 0, "size": info.st_size, "lic": "your file", "path": fp})
                    except OSError:
                        continue  # a file was moved or became unavailable during the scan
    except OSError as e:
        LOG.debug("cannot scan My music: %s", e)
    return sorted(out, key=lambda t: t["path"])


def music_load():
    for d in (MUSIC_CACHE, MUSIC_MINE):
        os.makedirs(d, exist_ok=True)
    for d in (MUSIC_DIR, MUSIC_CACHE, MUSIC_MINE):
        give_to_user(d)
    for f in glob.glob(f"{MUSIC_CACHE}/*.part"):        # half-finished downloads from before a restart
        try:
            os.remove(f)
        except Exception:
            pass
    try:
        j = json.load(open(MUSIC_CAT_FILE)); MUSIC.update(cat=j.get("cat", {}), at=j.get("at", 0))
    except Exception:
        pass
    _mu_index()


def music_tick():
    music_build()


def _mu_favs():
    try:
        return set(json.load(open(MUSIC_FAV_FILE)))
    except Exception:
        return set()


def _mu_cache_stats():
    fs = []
    for path in glob.glob(f"{MUSIC_CACHE}/*.mp3"):
        try:
            st = os.stat(path)
            fs.append((st.st_atime, st.st_size, path))
        except FileNotFoundError:
            continue
    return fs


def _mu_publish(j, fp):
    """Bulk downloads can fill unused space. Only on-demand playback can displace older tracks."""
    with _MU_CACHE_LOCK:
        fs = _mu_cache_stats() if MUSIC_CAP > 0 else []
        tot = sum(s for _, s, _ in fs) + j["done"]
        evictable = []
        if MUSIC_CAP > 0 and tot > MUSIC_CAP:
            favs = _mu_favs()
            evictable = sorted(row for row in fs if os.path.basename(row[2])[:-4] not in favs)
            space = MUSIC_CAP - tot + sum(row[1] for row in evictable)
            if j["background"] or (space < 0 and j["tid"] not in favs):
                os.remove(j["part"])
                j.update(state="deferred", needed=j["done"], err="music cache is full")
                return False
        os.replace(j["part"], fp)
        give_to_user(fp)
        for _, size, old in evictable:
            if tot <= MUSIC_CAP:
                break
            try:
                os.remove(old)
            except FileNotFoundError:
                pass
            except OSError as e:
                LOG.warning("could not evict cached music file %s: %s", old, e)
                continue
            tot -= size
        return True


def _mu_track(tid):
    t = TRACKS.get(tid)
    if not t and tid.startswith("m"):
        _mu_index(); t = TRACKS.get(tid)
    return t


def _mu_job(tid, background=False):
    """Start (or join) the one download of this track. The file grows in cache/<tid>.mp3.part and is renamed when complete."""
    t = _mu_track(tid)
    if not t or not t.get("url"):
        return None
    with _MU_LOCK:
        j = _MU_DL.get(tid)
        if j:
            if not background:
                j["background"] = False
            return j
        j = _MU_DL[tid] = {"tid": tid, "part": f"{MUSIC_CACHE}/{tid}.mp3.part", "done": 0, "size": 0, "state": "starting", "err": "",
                           "background": background, "status": None, "attempt": 0, "hdr": threading.Event(), "ev": threading.Event(), "at": time.time()}
    threading.Thread(target=_mu_fetch, args=(t, j), daemon=True, name="music_dl").start()
    return j


def _mu_fetch(t, j):
    fp = f"{MUSIC_CACHE}/{j['tid']}.mp3"; err = ""
    try:
        os.makedirs(MUSIC_CACHE, exist_ok=True)
        if os.path.isfile(fp):
            j.update(state="done", done=os.path.getsize(fp))
            return
        for attempt in range(3):
            try:
                j["attempt"] = attempt + 1
                req = urllib.request.Request(t["url"], headers={"User-Agent": "MONOLITH-dashboard"})
                j["done"] = 0
                with urllib.request.urlopen(req, timeout=30) as r, open(j["part"], "wb") as w:
                    j["size"] = int(r.headers.get("Content-Length") or 0)
                    j["state"] = "downloading"; j["hdr"].set()
                    while True:
                        b = r.read(1 << 16)
                        if not b:
                            break
                        w.write(b); w.flush(); j["done"] += len(b)
                if j["size"] and j["done"] < j["size"]:
                    raise IOError(f"connection dropped at {j['done']} of {j['size']} bytes")
                if j["done"] < 2000:
                    raise IOError("the server sent an empty file")
                if not _mu_publish(j, fp):
                    return
                j["state"] = "done"; err = ""
                MUSIC.update(err="", err_at=0)
                LOG.info("music saved offline: %s (%s)", t.get("title"), gbs(j["done"]))
                break
            except Exception as e:
                err = f"{type(e).__name__}: {e}"
                j["status"] = e.code if isinstance(e, urllib.error.HTTPError) else None
                if isinstance(e, urllib.error.HTTPError) and 400 <= e.code < 500:
                    break                         # any later retry belongs to the queue's backoff
                if attempt < 2:
                    time.sleep(1 + 2 * attempt)
        if err:
            j["state"] = "failed"; j["err"] = err
            MUSIC.update(err=f"could not download \"{t.get('title')}\": {err}", err_at=time.time())
            # one warning per 10 minutes is enough: with no internet every song fails the same way
            (LOG.warning if time.time() - MUSIC["warned"] > 600 else LOG.debug)("music fetch %s failed after %d attempt(s): %s", t.get("url"), j["attempt"], err)
            MUSIC["warned"] = time.time() if time.time() - MUSIC["warned"] > 600 else MUSIC["warned"]
            try:
                os.remove(j["part"])
            except Exception:
                pass
    except Exception:
        j["state"] = "failed"; j["err"] = "internal error"
        LOG.error("music download crashed\n%s", traceback.format_exc())
    finally:
        with _MU_LOCK:
            _MU_DL.pop(j["tid"], None)
        j["hdr"].set(); j["ev"].set()


def music_file(tid, wait=900):
    """Path of a track on disk. Used by prefetch and ♥: downloads the whole file first if it isn't saved yet."""
    t = _mu_track(tid)
    if not t:
        return None
    if t.get("path"):
        return t["path"]
    fp = f"{MUSIC_CACHE}/{tid}.mp3"
    if os.path.exists(fp):
        try:
            os.utime(fp, None)
        except Exception:
            pass
        return fp
    j = _mu_job(tid)
    if not j:
        return None
    j["ev"].wait(wait)
    return fp if os.path.exists(fp) else None


def music_stations():
    files = glob.glob(f"{MUSIC_CACHE}/*.mp3")
    cached_ids = {os.path.basename(f)[:-4] for f in files}
    used = 0
    for f in files:
        try:
            used += os.path.getsize(f)
        except OSError:
            pass
    out = []
    for st in STATIONS:
        ts = _mu_mine() if st.get("mine") else MUSIC["cat"].get(st["id"], [])
        out.append({k: st[k] for k in ("id", "icon", "name", "desc")} | {"gen": bool(st.get("gen")), "mine": bool(st.get("mine")), "n": len(ts),
                    "offline": sum(1 for t in ts if t["tid"] in cached_ids or t.get("path"))})
    dl = [{"tid": j["tid"], "done": j["done"], "size": j["size"]} for j in list(_MU_DL.values())]
    return {"stations": out, "cache": used, "cap": MUSIC_CAP, "cached": len(cached_ids), "building": MUSIC["building"], "msg": MUSIC["msg"],
            "at": MUSIC["at"], "dir": MUSIC_CACHE.replace(HOME, "~"), "favs": sorted(_mu_favs()), "downloading": dl,
            "err": MUSIC["err"] if time.time() - MUSIC["err_at"] < 600 else "",
            "all": {k: v for k, v in cached("music_all_view", 2, music_all_view).items() if k != "map"}}


# ---------------------------------------------------------------- 1.1.3: download EVERY song (Downloads tab: "All music")
# Runs by itself until every song in every station is saved, survives restarts, never deletes anything.
# Polite to the Internet Archive (2 at a time), retries failed songs later, and only pauses while the disk
# has less than MONO_MUSIC_RESERVE_GB (20 GB) free so the PC can't fill up.
MUSIC_ALL = {"on": True, "state": "idle", "msg": "", "cur": [], "fails": {}, "done_n": 0, "total_n": 0, "started": None}
_MU_ALL_LOCK = threading.RLock()
_MU_ALL_WAKE = threading.Event()


def _mu_all_save():
    with _MU_ALL_LOCK:
        try:
            save_json(MUSIC_ALL_FILE, {k: MUSIC_ALL[k] for k in ("on", "fails", "started")})
        except OSError as e:
            LOG.warning("could not save the music download queue: %s", e)


def _mu_all_load():
    try:
        with open(MUSIC_ALL_FILE) as f:
            j = json.load(f)
        fails = j.get("fails") or {}
        # Older versions marked every 4xx, or six network failures, permanently gone.
        for fail in fails.values():
            if fail.get("gone") and not re.search(r"HTTP Error (404|410)\b", fail.get("err", "")):
                fail.update(gone=False, next=0)
        MUSIC_ALL.update(on=bool(j.get("on", True)), fails=fails, started=j.get("started"))
    except Exception:
        MUSIC_ALL.update(on=True, started=time.time()); _mu_all_save()      # first run of 1.1.3: start, as asked


def _mu_all_list():
    """Every catalog song, stations interleaved so each station fills up evenly."""
    per = [[t for t in MUSIC["cat"].get(st["id"], []) if t.get("url")] for st in STATIONS if "q" in st]
    out, seen = [], set()
    for i in range(max((len(p) for p in per), default=0)):
        for p in per:
            if i < len(p) and p[i]["tid"] not in seen:
                seen.add(p[i]["tid"]); out.append(p[i])
    return out


def music_all_toggle(on=None):
    with _MU_ALL_LOCK:
        enabled = not MUSIC_ALL["on"] if on is None else bool(on)
        MUSIC_ALL["on"] = enabled
        if enabled:
            MUSIC_ALL["fails"] = {k: v for k, v in MUSIC_ALL["fails"].items() if v.get("gone") or v.get("needed")}
            MUSIC_ALL["started"] = MUSIC_ALL["started"] or time.time()
        _mu_all_save()
    _MU_ALL_WAKE.set()
    return "downloading every song, 2 at a time" if enabled else "paused (songs already saved stay)"


def _mu_bulk_download(track):
    tid = track["tid"]
    j = _mu_job(tid, background=True)
    if j and not j["ev"].wait(1800):
        return None  # still in flight; the next pass will join the existing job
    with _MU_ALL_LOCK:
        fails = MUSIC_ALL["fails"]
        if os.path.isfile(f"{MUSIC_CACHE}/{tid}.mp3"):
            if fails.pop(tid, None) is not None:
                _mu_all_save()
            return True
        if j and j.get("state") == "deferred":
            fails[tid] = {"needed": j["needed"]}
            _mu_all_save()
            return None
        n = fails.get(tid, {}).get("n", 0) + 1
        err = (j or {}).get("err", "")
        fails[tid] = {"n": n, "err": err[:200], "gone": (j or {}).get("status") in (404, 410),
                      "next": time.time() + min(6 * 3600, 300 * 2 ** min(n, 7))}
        _mu_all_save()
        return False


def music_all_loop():
    with _MU_ALL_LOCK:
        _mu_all_load()
    import concurrent.futures as cf
    streak = 0
    while True:
        try:
            _MU_ALL_WAKE.clear()
            if not MUSIC_ALL["on"]:
                MUSIC_ALL.update(state="paused", msg="paused", cur=[]); _MU_ALL_WAKE.wait(3); continue
            if not MUSIC["cat"]:
                MUSIC_ALL.update(state="waiting", msg="waiting for the music catalog (needs the internet once)"); _MU_ALL_WAKE.wait(30); continue
            free = shutil.disk_usage(MUSIC_DIR if os.path.isdir(MUSIC_DIR) else HOME).free
            if free < MUSIC_RESERVE:
                if MUSIC_ALL["state"] != "disk":
                    LOG.warning("music: download-all paused, only %s free (keeps %s free)", gbs(free), gbs(MUSIC_RESERVE))
                MUSIC_ALL.update(state="disk", cur=[], msg=f"paused: only {gbs(free)} free on the disk. MONOLITH keeps {gbs(MUSIC_RESERVE)} free "
                                 "so the PC keeps working. Free up space and it carries on by itself.")
                _MU_ALL_WAKE.wait(60); continue
            have = {os.path.basename(f)[:-4] for f in glob.glob(f"{MUSIC_CACHE}/*.mp3")}
            now = time.time()
            with _MU_ALL_LOCK:
                fails = dict(MUSIC_ALL["fails"])
            remaining = [t for t in _mu_all_list() if t["tid"] not in have]
            left = [t for t in remaining if not fails.get(t["tid"], {}).get("gone")]
            todo = [t for t in left if now >= fails.get(t["tid"], {}).get("next", 0)]
            if not todo:
                gone = len(remaining) - len(left)
                MUSIC_ALL.update(state="done" if not left else "retry", cur=[],
                                 msg=("every available song is saved offline" + (f" ({gone} unavailable)" if gone else ""))
                                 if not left else f"{len(left)} songs failed, trying them again later")
                _MU_ALL_WAKE.wait(120 if left else 600); continue
            if MUSIC_CAP > 0:
                room = MUSIC_CAP - sum(size for _, size, _ in _mu_cache_stats())
                todo = [t for t in todo if room > 0 and (fails.get(t["tid"], {}).get("needed") or t.get("size") or 0) <= room]
                if not todo:
                    MUSIC_ALL.update(state="cap", cur=[], msg="paused at the music cache limit; no pending track fits")
                    _MU_ALL_WAKE.wait(60); continue
            batch = todo[:2]
            MUSIC_ALL.update(state="running", cur=[t["title"] for t in batch], msg="")
            with cf.ThreadPoolExecutor(2) as ex:
                ok = list(ex.map(_mu_bulk_download, batch))
            streak = streak + 1 if all(v is False for v in ok) else 0
            if streak >= 3:                    # nothing works: probably no internet. Wait instead of burning through the list.
                MUSIC_ALL.update(state="offline", cur=[], msg="the Internet Archive is not answering, trying again in 2 minutes")
                _MU_ALL_WAKE.wait(120); streak = 0; continue
            _MU_ALL_WAKE.wait(0.5)
        except Exception:
            LOG.error("music download-all\n%s", traceback.format_exc()); time.sleep(30)


def music_all_view():
    lst = _mu_all_list()
    have = {os.path.basename(f)[:-4]: f for f in glob.glob(f"{MUSIC_CACHE}/*.mp3")}
    done_b, total_b, n_done = 0, 0, 0
    sizes = [t.get("size") or 0 for t in lst]
    avg = (sum(sizes) / max(1, sum(1 for x in sizes if x))) or 8e6
    cells, m = min(160, len(lst)) or 1, []
    for t in lst:
        sz = t.get("size") or avg
        total_b += sz
        if t["tid"] in have:
            n_done += 1
            try:
                done_b += os.path.getsize(have[t["tid"]])
            except OSError:
                done_b += sz
    for c in range(cells if lst else 0):
        a, b = c * len(lst) // cells, max(c * len(lst) // cells + 1, (c + 1) * len(lst) // cells)
        m.append(round(sum(1 for t in lst[a:b] if t["tid"] in have) / (b - a), 3))
    with _MU_ALL_LOCK:
        gone = sum(1 for t in lst if t["tid"] not in have and MUSIC_ALL["fails"].get(t["tid"], {}).get("gone"))
    MUSIC_ALL.update(done_n=n_done, total_n=len(lst))
    return {"on": MUSIC_ALL["on"], "state": MUSIC_ALL["state"], "msg": MUSIC_ALL["msg"], "cur": MUSIC_ALL["cur"],
            "done": n_done, "total": len(lst), "bytes": done_b, "est": total_b, "gone": gone, "map": m,
            "free": shutil.disk_usage(MUSIC_DIR if os.path.isdir(MUSIC_DIR) else HOME).free, "reserve": MUSIC_RESERVE}


def music_items():
    """The 'All music' card in the Downloads tab."""
    if not MUSIC["cat"]:
        return []
    v = cached("music_all_view", 2, music_all_view)
    name = f"All music · {v['done']:,} of {v['total']:,} songs"
    if v["cur"]:
        name += " · now: " + " + ".join(c[:40] for c in v["cur"])
    it = {"kind": "music", "key": "music:all", "group": "Music library", "name": name, "done": v["bytes"], "total": int(v["est"]),
          "folder": MUSIC_CACHE, "map": v["map"], "pieces": v["total"], "music": {k: v[k] for k in ("on", "state", "msg", "gone", "free", "reserve")}}
    return it and [it]


def music_list(sid):
    cached = {os.path.basename(f)[:-4] for f in glob.glob(f"{MUSIC_CACHE}/*.mp3")}
    ts = _mu_mine() if sid == "mine" else MUSIC["cat"].get(sid, [])
    if sid == "mine":
        for t in ts:
            TRACKS[t["tid"]] = dict(t, st="mine")
    return [{k: t.get(k) for k in ("tid", "title", "artist", "album", "dur", "lic", "page")} | {"off": t["tid"] in cached or bool(t.get("path"))} for t in ts]


def music_fav(tid, on):
    with _MU_CACHE_LOCK:
        f = _mu_favs()
        (f.add if on else f.discard)(tid)
        save_json(MUSIC_FAV_FILE, sorted(f))
    if on:
        threading.Thread(target=music_file, args=(tid,), daemon=True).start()
    return "♥ kept offline (never removed from the cache)" if on else "unkept"


# Recorded music can play without a browser. Only the private mpv child below is controlled.
class _DesktopMusic:
    def __init__(self):
        self.lock = threading.RLock()
        self.process = self.ipc = None
        self.buffer = b""
        self.request_id = 0
        self.station = self.tid = self.next_tid = None
        self.queue = []
        self.index = 0
        self.volume = 70
        self.latest_wake = 0
        self.last_play = 0

    def alive(self):
        return self.process is not None and self.process.poll() is None

    def close(self):
        if self.ipc is not None:
            self.ipc.close()                 # mpv exits on EOF of its exclusive IPC client
        if self.process is not None:
            try:
                self.process.wait(timeout=0.3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.ipc = self.process = None
        self.buffer = b""
        self.queue = []

    def command(self, *parts, timeout=0.8, optional=False):
        self.request_id += 1
        ident = self.request_id
        self.ipc.settimeout(timeout)
        self.ipc.sendall((json.dumps({"command": parts, "request_id": ident}) + "\n").encode())
        deadline = time.monotonic() + timeout
        while True:
            while b"\n" not in self.buffer:
                self.ipc.settimeout(max(0.001, deadline - time.monotonic()))
                chunk = self.ipc.recv(65536)
                if not chunk:
                    raise OSError("desktop player exited")
                self.buffer += chunk
            raw, self.buffer = self.buffer.split(b"\n", 1)
            reply = json.loads(raw)
            if reply.get("request_id") == ident:
                if reply.get("error") != "success" and not optional:
                    raise OSError("desktop player: " + str(reply.get("error")))
                return reply.get("data")
            if time.monotonic() >= deadline:
                raise TimeoutError("desktop player response timed out")

    def start(self, songs, index, station):
        import tempfile
        binary = shutil.which("mpv")
        if not binary:
            return False
        uid, gid, home = _desktop_user()
        if uid == 0 or (os.geteuid() != 0 and os.geteuid() != uid):
            raise OSError("the desktop music player must run as the desktop user")
        runtime = f"/run/user/{uid}"
        env = {"HOME": home, "USER": USER, "LOGNAME": USER, "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
               "XDG_RUNTIME_DIR": runtime, "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + runtime + "/bus"}
        credentials = dict(user=uid, group=gid, extra_groups=os.getgrouplist(USER, gid)) if os.geteuid() == 0 else {}
        port = music_dashboard_port()
        self.close()
        self.ipc, child = socket.socketpair()
        try:
            with child, tempfile.TemporaryFile() as playlist:
                playlist.write(b"#EXTM3U\n")
                for song in songs:
                    playlist.write(f"http://127.0.0.1:{port}/music/track/{song['tid']}\n".encode())
                playlist.seek(0)
                cmd = [binary, "--no-config", "--no-terminal", "--no-video", "--audio-display=no", "--no-ytdl",
                       "--load-scripts=no", "--loop-playlist=inf", f"--volume={self.volume}",
                       f"--input-ipc-client=fd://{child.fileno()}", f"--playlist-start={index}", "--playlist=-"]
                self.process = subprocess.Popen(cmd, stdin=playlist, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                                env=env, cwd="/", start_new_session=True, pass_fds=(child.fileno(),), **credentials)
            self.command("get_property", "mpv-version", timeout=2)
        except Exception:
            self.close()
            raise
        self.queue, self.station, self.index = songs, station, index
        return True

    def songs(self, station):
        import random
        if station:
            source = music_list(station)
        else:
            mine = [dict(song, station="mine") for song in music_list("mine")]
            saved = {os.path.basename(p)[:-4] for p in glob.glob(f"{MUSIC_CACHE}/*.mp3")}
            source = mine + [dict(song, off=song["tid"] in saved, station=key)
                             for key, tracks in MUSIC["cat"].items() for song in tracks]
        # Only catalog IDs are supplied to mpv. Start with immediately playable songs.
        tracks = {s["tid"]: s for s in source if re.fullmatch(r"[0-9a-fm]{14}", str(s.get("tid", "")))}
        ordered = list(tracks.values())
        random.shuffle(ordered)
        return sorted(ordered, key=lambda s: not s.get("off"))

    def remember(self, station, tid, next_tid):
        if station in {s["id"] for s in STATIONS}:
            self.station, self.tid, self.next_tid = station, tid, next_tid

    def apply(self, act, wake_at):
        action = act.get("do")
        if action not in ("play_station", "next_song", "pause_music", "set_volume"):
            return "This action is unavailable in the desktop music player."
        if wake_at and wake_at < self.latest_wake:
            return "A newer wake superseded that music request."
        active = self.alive()
        if action == "pause_music":
            if active:
                self.command("set_property", "pause", True)
            return "Music paused." if active else "Music is already paused."
        if action == "set_volume":
            self.volume = max(0, min(100, int(act["level"])))
            if active:
                self.command("set_property", "volume", self.volume)
            return f"Music volume set to {self.volume} percent."

        station = act.get("station")
        if station == "gen":
            return ("gen", None)                 # the procedural synth is rendered by Web Audio
        self.last_play = wake_at + 0.5 if wake_at else time.time() * 1000
        if active and (not station or station == self.station):
            # mpv briefly reports -1/unavailable while opening a file. The last
            # accepted selection remains the starting point for the next skip.
            playing_index = self.command("get_property", "playlist-pos", optional=True)
            index = playing_index if isinstance(playing_index, int) and 0 <= playing_index < len(self.queue) else self.index
            if action == "next_song":
                index = (index + 1) % len(self.queue)
                self.command("playlist-play-index", index)
            self.command("set_property", "pause", False)
        else:
            preferred = station or (self.station if self.station != "gen" else None)
            songs = self.songs(preferred)
            if not songs and preferred and not station:
                preferred, songs = None, self.songs(None)
            if not songs:
                if not station:
                    return ("gen", None)
                return "There are no tracks available for that station yet."
            indices = {song["tid"]: i for i, song in enumerate(songs)}
            index = 0
            if not station and self.tid in indices:
                index = indices[self.tid]
                if action == "next_song":
                    index = indices.get(self.next_tid, (index + 1) % len(songs))
            if not self.start(songs, index, preferred):
                target = songs[index]
                return (preferred or target["station"], target["tid"])
        self.index, self.tid = index, self.queue[index]["tid"]
        title = self.queue[index].get("title") or "the track"
        # mpv can acknowledge a play while the dashboard is still fetching its first audio.
        path = self.command("get_property", "path", optional=True)
        ready = (isinstance(path, str) and path.endswith("/music/track/" + self.tid)
                 and self.command("get_property", "audio-out-params", optional=True))
        return ("Playing " if ready else "Loading ") + title + "."


_DESKTOP_MUSIC = _DesktopMusic()


def native_music_owns_playback():
    with _DESKTOP_MUSIC.lock:
        return _DESKTOP_MUSIC.alive()


def native_music_remember(station, tid, next_tid=None):
    with _DESKTOP_MUSIC.lock:
        if not _DESKTOP_MUSIC.alive():
            _DESKTOP_MUSIC.remember(station, tid, next_tid)


def native_music_browser_takeover(station=None, tid=None, next_tid=None):
    with _DESKTOP_MUSIC.lock:
        _DESKTOP_MUSIC.close()
        _DESKTOP_MUSIC.remember(station, tid, next_tid)


def native_music_wake(wake_at):
    if type(wake_at) is not int or wake_at <= 0:
        return
    with _DESKTOP_MUSIC.lock:
        if wake_at <= _DESKTOP_MUSIC.latest_wake:
            return
        _DESKTOP_MUSIC.latest_wake = wake_at
        if _DESKTOP_MUSIC.alive() and wake_at >= _DESKTOP_MUSIC.last_play:
            try:
                _DESKTOP_MUSIC.command("set_property", "pause", True)
            except (OSError, ValueError):
                _DESKTOP_MUSIC.close()


def native_music_action(act, wake_at=None):
    # A new tab may have claimed playback between the first dispatch and this fallback.
    # Take locks in the same order as the browser's explicit takeover.
    with _BROWSER_CV:
        if _browser_live():
            owner_reply = browser_music_action(act, wake_at)
            if owner_reply is not None:
                return owner_reply
        with _DESKTOP_MUSIC.lock:
            try:
                answer = _DESKTOP_MUSIC.apply(act, wake_at)
            except (OSError, KeyError, ValueError) as exc:
                _DESKTOP_MUSIC.close()
                LOG.warning("desktop music: %s", exc)
                return f"Desktop music is unavailable: {exc}."
    if isinstance(answer, tuple):
        return browser_music_start(wake_at, *answer)
    return answer


# ---------------------------------------------------------------- 1.1.0: Needle 3 command box (offline, CPU only)
# Needle is a tiny tool-calling model (Cactus Compute, Apache 2.0). It never chats: it turns "put on jazz" into
# play_station(station="jazz"). It runs in its own venv as a separate process, so a missing or broken Needle
# can never take the dashboard down. 0 VRAM: the GPU stays with Ollama.
NEEDLE_DIR = os.environ.get("MONO_NEEDLE", f"{DATA}/models/needle")     # HOME is the desktop user's home, never root's
NEEDLE_PY = f"{NEEDLE_DIR}/venv/bin/python"
NEEDLE_MIN_CONF = float(os.environ.get("MONO_NEEDLE_CONF", "0.5"))       # minimum for automatic dispatch
NEEDLE = {"state": "off", "msg": "not started yet", "proc": None, "at": 0, "fails": 0, "next_try": 0, "load_s": None,
          "last": None}
_NEEDLE_LOCK = threading.Lock()
NEEDLE_TABS = {"ai": "AI Chat", "harness": "Harness (DSH coding agent)", "lib": "Library", "eng": "Library > Engines (gasoline and diesel reference)", "art": "Artifacts", "music": "Music", "neural": "Neural Net",
               "dash": "Dashboard", "sys": "System", "bk": "Backups", "dl": "Downloads", "add": "Add-ons", "logs": "Logs", "studio": "Studio (ComfyUI pictures)", "term": "Terminal", "models": "Models"}
NEEDLE_STATS = ["cpu", "ram", "gpu", "vram", "disk", "temperature", "uptime", "models"]
NEEDLE_FLOOR = float(os.environ.get("MONO_NEEDLE_FLOOR", "0.35"))   # suggest an ambiguous guess in the typed box
# These routing hints are sent to the model. The dashboard separately checks the wording
# and confidence of each proposed action before executing it.
# Plain ECMAScript regex (the engine's dialect): no lookbehind.
NEEDLE_TRIGGERS = {
    "play_station": r"^(?!.*\b(theme|colou?rs?)\b).*\b(play|put on|listen to|station|radio|music)\b",
    "pause_music": r"\b(pause|stop|silence|mute)\b",
    "next_song": r"\b(next|skip)\b",
    "set_volume": r"\b(volume|louder|quieter|turn it (up|down))\b",
    "set_theme": r"\b(theme|colou?rs?)\b",
    "open_tab": r"\b(open|go to)\b|\btab\b|\b(diesel|gas|gasoline|petrol) engines\b",
    "load_model": r"\b(load|warm up)\b",
    "unload_model": r"\b(unload|free (up )?(the )?vram)\b",
    "download_model": r"\b(pull|download)\b",
    "search_library": r"\b(look up|lookup|search|wiki|wikipedia|kiwix)\b",
    "get_stat": r"\b(how (much|hot|many|busy)|usage|temp|temperature|uptime)\b",
}


def _short_model(n):
    n = n.split("/")[-1].lower()
    return n[:-7] if n.endswith(":latest") else n


def needle_models():
    """Installed Ollama models (cached 60 s). [] when Ollama is down."""
    def f():
        try:
            return sorted(m["name"] for m in _ollama("/api/tags", timeout=3).get("models", []))
        except Exception:
            return []
    return cached("needle_models", 60, f)


def needle_tools(models=None):
    """The commands Needle may pick from. Few tools, plain names, closed sets as enums: what Needle is best at."""
    st = [s["id"] for s in STATIONS]
    names = ", ".join(f'{s["id"]} = {s["name"]}' for s in STATIONS)
    def t(name, desc, props=None, req=None):
        return {"name": name, "description": desc,
                "parameters": {"type": "object", "properties": props or {}, "required": req or []}}
    have = ", ".join(_short_model(m) for m in (models if models is not None else needle_models())[:12]) or "unknown"
    tools = [
        t("play_station", "Play music. Pick a station when the user names a genre or station. Stations: " + names,
          {"station": {"type": "string", "enum": st, "description": "station id"}}),
        t("pause_music", "Pause or stop the music."),
        t("next_song", "Skip to the next song."),
        t("set_volume", "Set the music volume in percent.",
          {"level": {"type": "integer", "minimum": 0, "maximum": 100}}, ["level"]),
        t("set_theme", "Change the dashboard colour theme.",
          {"theme": {"type": "string", "enum": list(THEMES), "description": ", ".join(f'{k} = {v["label"]}' for k, v in THEMES.items())}}, ["theme"]),
        t("open_tab", "Open a dashboard tab or page.",
          {"tab": {"type": "string", "enum": list(NEEDLE_TABS), "description": ", ".join(f"{k} = {v}" for k, v in NEEDLE_TABS.items())}}, ["tab"]),
        t("load_model", "Load an Ollama AI model into GPU memory so it is ready. Installed: " + have,
          {"model": {"type": "string", "description": "model name, as the user said it"}}, ["model"]),
        t("unload_model", "Unload an Ollama AI model from GPU memory to free VRAM. Installed: " + have,
          {"model": {"type": "string", "description": "model name, as the user said it"}}, ["model"]),
        t("download_model", "Download (pull) a new Ollama model from the internet.",
          {"model": {"type": "string", "description": "exact model tag, for example llama3.2:3b"}}, ["model"]),
        t("search_library", "Search the offline Kiwix library (Wikipedia and other books) for a topic.",
          {"query": {"type": "string", "description": "what to look up, copied from the request"}}, ["query"]),
        t("get_stat", "Report a system reading.",
          {"metric": {"type": "string", "enum": NEEDLE_STATS}}, ["metric"]),
    ]
    for x in tools:
        x["triggers"] = [NEEDLE_TRIGGERS[x["name"]]]
    return tools


def _needle_names(names):
    return "(?:" + "|".join(re.escape(n.lower().replace("&", "and")) for n in sorted(set(names))) + ")"


# The engine's trigger words help it propose a tool. Running that tool also requires
# an explicit request for the action. Ordinary speech often contains "music" or "next".
_STATION_WORDS = _needle_names([s["id"] for s in STATIONS] + [s["name"] for s in STATIONS] +
                               [part.strip() for s in STATIONS for part in re.split(r"[,&·]", s["name"])] +
                               ["music", "the music", "radio", "a song", "something", "hip hop", "lo fi", "synth"])
_THEME_WORDS = _needle_names([*THEMES, *(t["label"] for t in THEMES.values())])
_TAB_WORDS = _needle_names([*NEEDLE_TABS, *NEEDLE_TABS.values(), "engines", "gasoline engines", "diesel engines", "gas engines", "chat"])
_MODEL_WORDS = r"(?:(?:the )?model )?[\w.:/-]+(?: \d[\w.]*)*(?: model)?"
_METRIC_WORDS = r"(?:cpu|processor|gpu|graphics card|ram|memory|vram|disk|storage|temperature|uptime|models?)"
_NEEDLE_REQUEST = {
    "play_station": rf"(?:play|resume playback|(?:play|put on|listen to|start|resume) (?:some |the |my )?{_STATION_WORDS}(?: music| radio| station)?)",
    "pause_music": r"(?:pause|stop|mute|silence)(?: (?:the |my )?(?:music|song|track|radio|playback|audio|player|it))?",
    "next_song": (r"(?:play (?:the )?(?:next|nezxt)(?: (?:song|track|one))?"
                  r"|(?:next|skip)(?: (?:the |this )?(?:song|track|one))?"
                  r"|skip (?:to )?(?:the )?next(?: (?:song|track|one))?"
                  r"|skip (?:the )?current (?:song|track))"),
    "set_volume": r"(?:(?:set |change |turn )?(?:the )?volume(?: to)? (?:\d{1,3}(?:%| percent)?|up|down)|(?:turn (?:it|the volume) (?:up|down)|(?:a little )?(?:louder|quieter)))",
    "set_theme": rf"(?:(?:(?:switch|change|set) (?:the )?theme to |(?:use|switch to|change to|set) (?:the )?){_THEME_WORDS}(?: theme)?|{_THEME_WORDS} theme)",
    "open_tab": rf"(?:(?:open|show|switch to|go to) (?:the )?{_TAB_WORDS}(?: tab| page)?|{_TAB_WORDS} tab)",
    "load_model": rf"(?:load|warm up) {_MODEL_WORDS}",
    "unload_model": rf"(?:unload {_MODEL_WORDS}(?: to free(?: up)? (?:the )?vram)?|free(?: up)? (?:the )?vram)",
    "download_model": rf"(?:download|pull) {_MODEL_WORDS}",
    "search_library": r"(?:look up|lookup|search(?: (?:the )?(?:library|wikipedia|kiwix))?(?: for)?|wiki|wikipedia) .+",
    "get_stat": rf"(?:(?:show|check|report|list) (?:me )?(?:the )?|(?:how (?:much|hot|busy|many)(?: is| are)? (?:the )?)?|(?:what(?:'s| is) (?:the )?)){_METRIC_WORDS}(?: (?:usage|temperature|available|free|used|loaded|installed|do i have|is free|is available))?",
}


def needle_triggered(name, text):
    phrase = " ".join(text.casefold().replace("&", "and").split()).strip(" .!?")
    phrase = re.sub(r"^(?:(?:hey )?monolith[, ]+)?(?:please[, ]+)?(?:(?:could|can|would|will) you (?:please )?)?", "", phrase)
    phrase = re.sub(r"[, ]+please$", "", phrase).rstrip(" ,")
    pattern = _NEEDLE_REQUEST.get(name)
    return bool(pattern and re.fullmatch(pattern, phrase))


def _needle_prediction(result, text):
    calls = result.get("function_calls") or []
    guesses = calls or (result.get("suppressed_calls") or [])[:1]
    confidence = result.get("confidence")
    if type(confidence) not in (int, float) or not 0 <= confidence <= 1:
        confidence = None
    parts = re.split(r"\s+(?:and then|then|and)\s+|[;,]\s*", text, flags=re.I) if len(calls) > 1 else [text]
    explicit = len(guesses) == len(parts) and all(needle_triggered(c.get("name"), part) for c, part in zip(guesses, parts))
    auto = bool(calls) and explicit and confidence is not None and confidence >= NEEDLE_MIN_CONF
    return guesses, confidence, explicit, auto


def _needle_interpret(text):
    # An exact transport command has no model confidence score and needs no worker startup.
    if needle_triggered("next_song", text):
        return {}, [{"name": "next_song", "arguments": {}}], None, True, True
    result = needle_ask(text)
    return (result, *_needle_prediction(result, text))


def needle_history(text, calls, conf, outcome):
    """Every command and what happened, one JSON line each: the raw material for a fine-tune later."""
    try:
        with open(f"{STATE_DIR}/needle-history.jsonl", "a") as f:
            f.write(json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "text": text, "calls": calls,
                                "conf": conf, "outcome": outcome}) + "\n")
    except Exception:
        pass


NEEDLE_WORKER = r'''
import json, sys, time
out = sys.stdout
def say(o):
    out.write(json.dumps(o, default=str) + "\n"); out.flush()
try:
    t0 = time.time()
    import cactus
    tools = json.loads(sys.stdin.readline())["tools"]
    cactus.set_threads(int(sys.argv[1]) if len(sys.argv) > 1 else 2)
    agent = cactus.Cactus(tools=tools)
    agent.complete("hello")          # warm-up: the first call maps the weights
    agent.reset()
    say({"ready": True, "load_s": round(time.time() - t0, 2)})
except Exception as e:
    say({"ready": False, "err": "%s: %s" % (type(e).__name__, e)}); sys.exit(1)
for line in sys.stdin:
    try:
        q = json.loads(line)
        agent.reset()
        t1 = time.time()
        r = agent.complete(q["text"][:500])
        r["ms"] = round((time.time() - t1) * 1000)
        say({"id": q["id"], "r": r})
    except Exception as e:
        say({"id": q.get("id") if isinstance(q, dict) else None, "err": "%s: %s" % (type(e).__name__, e)})
'''


def _needle_env():
    env = {"PATH": "/usr/bin:/bin", "HOME": HOME, "LANG": "C.UTF-8",
           "CACTUS_LIB_PATH": f"{NEEDLE_DIR}/libcactus.so", "CACTUS_NEEDLE_WEIGHTS": f"{NEEDLE_DIR}/needle3.cact",
           "CACTUS_TELEMETRY": "0", "DO_NOT_TRACK": "1", "HF_HUB_OFFLINE": "1", "XDG_CACHE_HOME": f"{NEEDLE_DIR}/.cache"}
    try:     # needle.env from the installer wins (it may point somewhere else)
        for l in open(f"{NEEDLE_DIR}/needle.env"):
            m = re.match(r'\s*export\s+([A-Z_]+)=(.*)$', l)
            if m:
                env[m.group(1)] = m.group(2).strip().strip('"')
    except OSError:
        pass
    env["CACTUS_TELEMETRY"], env["DO_NOT_TRACK"], env["HF_HUB_OFFLINE"] = "0", "1", "1"   # offline box, always
    return env


def needle_missing():
    """What is missing from the Needle install, in plain words (or None when it looks complete)."""
    env = _needle_env()
    if not os.path.isdir(NEEDLE_DIR):
        return f"Needle is not installed: {NEEDLE_DIR.replace(HOME, '~')} does not exist"
    if not os.path.exists(NEEDLE_PY):
        return f"Needle's Python is missing ({NEEDLE_PY.replace(HOME, '~')}). Run ./install.sh again"
    for k, what in (("CACTUS_LIB_PATH", "engine libcactus.so"), ("CACTUS_NEEDLE_WEIGHTS", "weights needle3.cact")):
        if not os.path.exists(env[k]):
            return f"Needle's {what} is missing ({env[k].replace(HOME, '~')})"
    return None


def _needle_kill():
    p = NEEDLE.get("proc")
    NEEDLE["proc"] = None
    if p is None:
        return
    try:
        if p.poll() is None:
            p.kill()
        p.wait(timeout=3)
    except (OSError, subprocess.TimeoutExpired) as exc:
        LOG.warning("Needle worker cleanup: %s", exc)
    finally:
        for stream in (p.stdin, p.stdout):
            if stream:
                stream.close()


def _needle_read(p, timeout):
    """Read a complete JSON reply before the deadline, including lines already in the pipe."""
    import select
    deadline = time.monotonic() + timeout
    buf = getattr(p, "_needle_buffer", None)
    if buf is None:
        buf = p._needle_buffer = bytearray()
    while True:
        newline = buf.find(b"\n")
        if newline >= 0:
            line = buf[:newline]
            del buf[:newline + 1]
            try:
                reply = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if isinstance(reply, dict):
                return reply
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0 or len(buf) > 1024 * 1024:
            return None
        readable, _, _ = select.select([p.stdout], [], [], remaining)
        if not readable:
            return None
        chunk = os.read(p.stdout.fileno(), 65536)
        if not chunk:
            return None
        buf.extend(chunk)


def needle_start():
    """Start the worker (caller holds _NEEDLE_LOCK). Never raises."""
    if NEEDLE["proc"] and NEEDLE["proc"].poll() is None and NEEDLE["state"] == "ready":
        return True
    miss = needle_missing()
    if miss:
        NEEDLE.update(state="missing", msg=miss); return False
    if time.time() < NEEDLE["next_try"]:
        return False
    _needle_kill()
    NEEDLE.update(state="loading", msg="loading Needle…", at=time.time())
    kw = {}
    p = None
    try:
        if os.geteuid() == 0:
            import pwd
            pw = pwd.getpwnam(USER)
            if pw.pw_uid == 0:
                raise ValueError("Needle requires a non-root desktop account")
            kw = {"user": pw.pw_uid, "group": pw.pw_gid, "extra_groups": []}
        threads = max(1, min(4, (os.cpu_count() or 2) // 4))
        with open(f"{LOG_DIR}/needle.log", "a") as err_log:
            p = subprocess.Popen([NEEDLE_PY, "-I", "-u", "-c", NEEDLE_WORKER, str(threads)], cwd=NEEDLE_DIR, env=_needle_env(),
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err_log, text=True, bufsize=1,
                                 start_new_session=True, **kw)
        give_to_user(f"{LOG_DIR}/needle.log")
        models = needle_models(); NEEDLE["models"] = models
        p.stdin.write(json.dumps({"tools": needle_tools(models)}) + "\n"); p.stdin.flush()
        hello = _needle_read(p, 60)
    except Exception as e:
        hello = {"ready": False, "err": f"{type(e).__name__}: {e}"}
    if not hello or not hello.get("ready"):
        why = (hello or {}).get("err") or "Needle quit while loading"
        NEEDLE["fails"] += 1
        NEEDLE.update(state="error", msg=f"Needle failed to load: {why}. Details: ~/monolith/logs/needle.log",
                      next_try=time.time() + min(300, 10 * 2 ** min(5, NEEDLE["fails"])))
        LOG.error("needle: %s", why)
        if p:
            NEEDLE["proc"] = p; _needle_kill()
        return False
    NEEDLE.update(proc=p, state="ready", msg="ready", fails=0, next_try=0, load_s=hello.get("load_s"))
    LOG.info("needle: ready in %ss", hello.get("load_s"))
    return True


def needle_ask(text):
    with _NEEDLE_LOCK:
        if NEEDLE["state"] == "ready" and NEEDLE.get("models") is not None and needle_models() != NEEDLE["models"]:
            LOG.info("needle: Ollama models changed, reloading Needle with the new list"); _needle_kill(); NEEDLE["state"] = "off"
        if not needle_start():
            return {"err": NEEDLE["msg"], "state": NEEDLE["state"]}
        p = NEEDLE["proc"]; qid = int(time.time() * 1000)
        try:
            p.stdin.write(json.dumps({"id": qid, "text": text}) + "\n"); p.stdin.flush()
            a = _needle_read(p, 20)
        except Exception as e:
            a = {"err": str(e)}
        if a and a.get("id") == qid and "err" in a:          # one bad request; the worker itself is fine
            LOG.error("needle: %r -> %s", text, a["err"])
            return {"err": "Needle could not read that: " + a["err"]}
        if not a or a.get("id") != qid or "r" not in a:
            why = (a or {}).get("err") or "no answer in 20 s"
            LOG.error("needle: %s (restarting it)", why); _needle_kill(); NEEDLE.update(state="error", msg="Needle stopped answering: " + why)
            return {"err": "Needle stopped answering (" + why + "). It restarts on the next command."}
        return a["r"]


def _ollama(path, body=None, timeout=10):
    req = urllib.request.Request(OLLAMA + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=timeout))


def _match_model(said, names):
    """'monolith fast' -> the closest installed model name. Best token overlap wins; None when nothing fits."""
    toks = lambda s: set(re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", s.lower()))
    want = toks(said)
    if not want:
        return None
    best, score = None, 0
    sizes = {w for w in want if re.match(r"^\d+(\.\d+)?[bm]$", w)}       # "8b": a size the user named must match
    for n in names:
        have = toks(n.split("/")[-1])
        if sizes - have:
            continue
        s = len(want & have) + sum(0.5 for w in want for h in have if w != h and len(w) > 2 and (w in h or h in w))
        if s > score:
            best, score = n, s
    return best


def _fmt_bytes(b):
    return f"{b / 1e9:.1f} GB" if b >= 1e9 else f"{b / 1e6:.0f} MB"


def needle_stat(metric):
    i = (STATE.get("extra") or {}).get("sys") or {}
    g = i.get("gpu") or {}
    if metric == "cpu":
        return f"CPU {i.get('cpu_pct', '?')}% · load {' '.join(i.get('load') or [])}"
    if metric == "ram":
        return f"RAM {_fmt_bytes(i.get('ram_used', 0))} of {_fmt_bytes(i.get('ram_total', 0))} used"
    if metric == "gpu":
        return f"GPU {g.get('util', '?')}% · {g.get('temp', '?')}°C · {g.get('power', '?')} W" if g else "no GPU reading right now"
    if metric == "vram":
        return f"VRAM {_fmt_bytes(g.get('vram_used', 0))} of {_fmt_bytes(g.get('vram_total', 0))} used" if g else "no GPU reading right now"
    if metric == "disk":
        x = STATE.get("extra") or {}
        return f"Disk {_fmt_bytes(x.get('disk_free', 0))} free of {_fmt_bytes(x.get('disk_total', 0))}"
    if metric == "temperature":
        ts = NERD.get("temps") or []
        pick = [t for t in ts if t.get("chip") == "coretemp" and "Package" in t.get("label", "")][:1] + \
               [t for t in ts if t.get("chip") in ("k10temp", "zenpower")][:1] + \
               [t for t in ts if t.get("chip") == "nvme"][:1] + [t for t in ts if t.get("chip") == "nvidia"][:1]
        out = [f"{'CPU' if t['chip'] in ('coretemp', 'k10temp', 'zenpower') else t.get('label') or t['chip']} {t['c']:g}°C"
               for t in pick if isinstance(t.get("c"), (int, float))]
        return " · ".join(out) or "no temperature readings"
    if metric == "uptime":
        u = int(i.get("uptime", 0)); return f"up {u // 86400} d {u % 86400 // 3600} h {u % 3600 // 60} min"
    if metric == "models":
        l = i.get("loaded")
        if l is None:
            return "Ollama is not answering"
        return "loaded: " + (", ".join(f"{m['name']} ({_fmt_bytes(m.get('vram', 0))} VRAM)" for m in l) or "nothing")
    return "unknown reading"


def needle_do(call):
    """Run the server-side part of a call. Returns (message, browser-action or None)."""
    n, a = call.get("name"), call.get("arguments") or {}
    if n in ("play_station", "pause_music", "next_song", "set_volume", "set_theme", "open_tab", "set_visualizer"):
        return None, {"do": n, **a}                                      # the browser does these (player, cookie, tabs)
    if n == "search_library":
        q = str(a.get("query", "")).strip()
        return f"searching the Library for “{q}”", {"do": "search_library", "url": f"{LIBRARY_URL}/search?pattern={urllib.parse.quote(q)}"}
    if n == "get_stat":
        return needle_stat(a.get("metric")), None
    if n in ("load_model", "unload_model"):
        try:
            names = [m["name"] for m in _ollama("/api/tags", timeout=4).get("models", [])]
        except Exception:
            return "Ollama is not answering on :11434", None
        m = _match_model(str(a.get("model", "")), names)
        if not m:
            said = str(a.get("model", "")).strip()
            return (f"no installed model matches “{said}”. Installed: " + ", ".join(_short_model(x) for x in names[:8]) +
                    (f". To get it, say: pull {said.replace(' ', ':')}" if n == "load_model" and said else "")), None
        if n == "unload_model":
            threading.Thread(target=lambda: _ollama("/api/generate", {"model": m, "keep_alive": 0}, 60), daemon=True).start()
            return f"unloading {m.split('/')[-1]}", None
        def _load():
            try:
                _ollama("/api/generate", {"model": m, "keep_alive": "30m"}, 300); LOG.info("needle: loaded %s", m)
            except Exception as e:
                LOG.error("needle: load %s failed: %s", m, e)
        threading.Thread(target=_load, daemon=True).start()
        return f"loading {m.split('/')[-1]} into the GPU (kept 30 min)", None
    if n == "download_model":
        m = str(a.get("model", "")).strip()
        if not re.match(r"^[A-Za-z0-9][\w.\-/:]{0,150}$", m):
            return f"“{m}” is not a model name I can pull", None
        return pull_model("ollama-pull:" + m, m), None
    return f"Needle picked {n}, which MONOLITH doesn't know", None


def needle_command(text, confirm=None):
    """POST /needle. confirm = a call the user approved after a low-confidence ask."""
    text = str(text or "").strip()[:500]
    if confirm:
        calls, conf, r = [confirm], None, {}
        if confirm.get("name") not in NEEDLE_TRIGGERS:
            return {"msg": "unknown command"}
    else:
        if not text:
            return {"msg": "type a command"}
        r, calls, conf, explicit, auto = _needle_interpret(text)
        if "err" in r and "function_calls" not in r:
            return {"msg": r["err"], "state": NEEDLE["state"]}
        NEEDLE["last"] = {"text": text, "calls": calls, "conf": conf, "at": time.time()}
        if not auto:
            if calls and (explicit or (conf is not None and conf >= NEEDLE_FLOOR)):
                needle_history(text, calls, conf, "asked")
                return {"msg": "Did you mean this command?", "ask": calls[0], "conf": conf, "ms": r.get("ms")}
            needle_history(text, [], conf, "none")
            return {"msg": "Needle has no command for that. For questions, ask MONOLITH in 🤖 AI Chat.", "none": True, "ms": r.get("ms")}
    msgs, acts = [], []
    for c in calls[:4]:
        try:
            msg, act = needle_do(c)
        except Exception as e:
            LOG.error("needle: %s crashed\n%s", c, traceback.format_exc()); msg, act = f"{c.get('name')} failed: {e}", None
        if msg:
            msgs.append(msg)
        if act:
            acts.append(act)
    NEEDLE["last"] = {"text": text, "calls": calls, "conf": conf, "at": time.time()}
    needle_history(text, calls, conf, "confirmed" if confirm else "acted")
    LOG.info("ACTION needle %r -> %s conf=%s", text, json.dumps(calls)[:300], conf)
    return {"msg": " · ".join(msgs), "calls": calls, "acts": acts, "conf": conf, "ms": r.get("ms")}



# ---------------------------------------------------------------- 1.1.2: commands typed in AI Chat
# Open WebUI's "MONOLITH Commands" filter sends each short chat message here first. A clear command is carried out
# (music/theme/tab moves go to the open MONOLITH page through the acts queue below); anything else returns
# handled=False and the chat model answers as usual. Stricter than the ⌘ box: no "did you mean", questions pass through.
NEEDLE_ACTS = collections.deque(maxlen=50)            # browser-side actions waiting for an open MONOLITH page
_NEEDLE_ACT_ID = [0]
NEEDLE_PAGE = {"seen": 0}


# A tab that has actually played music keeps its place while paused, including after a wake.
# Each browser command is claimed once. A lost acknowledgement must never trigger a second skip.
_BROWSER_CV = threading.Condition()
_BROWSER_OWNER = {"tab": "", "started": 0, "seen": 0.0, "station": "", "tid": "", "next_tid": ""}
_BROWSER_COMMANDS = {}
_BROWSER_SEQ = 0


def _browser_live():
    return bool(_BROWSER_OWNER["tab"]) and time.monotonic() - _BROWSER_OWNER["seen"] < 18


def music_browser_request(kind, data):
    tab = data.get("tab")
    if not isinstance(tab, str) or not re.fullmatch(r"[a-zA-Z0-9-]{12,64}", tab):
        return {"owner": False}
    with _BROWSER_CV:
        owner = _BROWSER_OWNER
        if kind == "claim":
            started = data.get("started", 0)
            if type(started) not in (int, float) or not 0 <= started <= int(time.time() * 1000) + 60000:
                return {"owner": False}
            competing = _browser_live() and owner["tab"] != tab
            if competing and (not started or started <= owner["started"]):
                return {"owner": False}
            if (not started or not owner["tab"] and started <= owner["started"]) and native_music_owns_playback():
                return {"owner": False}
            station = data.get("station") if isinstance(data.get("station"), str) else ""
            tid = data.get("tid") if isinstance(data.get("tid"), str) else ""
            next_tid = data.get("next_tid") if isinstance(data.get("next_tid"), str) else ""
            station, tid, next_tid = station[:64], tid[:128], next_tid[:128]
            if started and (owner["tab"] != tab or owner["started"] < started):
                native_music_browser_takeover(station, tid, next_tid)
            if (station, tid, next_tid) != (owner["station"], owner["tid"], owner["next_tid"]):
                native_music_remember(station, tid, next_tid)
            owner.update(tab=tab, started=started, seen=time.monotonic(), station=station, tid=tid, next_tid=next_tid)
            _BROWSER_CV.notify_all()
            return {"owner": True}
        if kind == "ack":
            seq, msg = data.get("seq"), data.get("msg")
            req = _BROWSER_COMMANDS.get(seq) if type(seq) is int else None
            if req and req["tab"] == tab and req["claimed"] and isinstance(msg, str) and msg:
                req["msg"] = msg[:220]
                _BROWSER_CV.notify_all()
            return {}
        if owner["tab"] != tab:
            return {"owner": False}
        if kind == "leave":
            owner.update(tab="", seen=0)
            _BROWSER_CV.notify_all()
            return {"owner": False}
        if kind == "poll":
            owner["seen"] = time.monotonic()
            def pending():
                return next((r for r in _BROWSER_COMMANDS.values() if r["tab"] == tab and not r["claimed"]), None)
            _BROWSER_CV.wait_for(lambda: owner["tab"] != tab or pending() is not None, timeout=10)
            if owner["tab"] != tab:
                return {"owner": False}
            owner["seen"] = time.monotonic()
            req = pending()
            if req:
                req["claimed"] = True
                _BROWSER_CV.notify_all()
                return {"owner": True, "action": req["action"]}
            return {"owner": True}
        return {}


def browser_music_action(act, wake_at=None):
    """Return the owner's report, or None only if this action cannot still be executed in a tab."""
    global _BROWSER_SEQ
    with _BROWSER_CV:
        if not _browser_live():
            return None
        _BROWSER_SEQ += 1
        seq, tab = _BROWSER_SEQ, _BROWSER_OWNER["tab"]
        action = dict(act, seq=seq, t=time.time())
        if type(wake_at) is int and wake_at > 0:
            action["wake_at"] = wake_at
        req = {"tab": tab, "action": action, "claimed": False, "msg": ""}
        _BROWSER_COMMANDS[seq] = req
        _BROWSER_CV.notify_all()
        try:
            deadline = time.monotonic() + 1.25
            while not req["claimed"] and time.monotonic() < deadline:
                _BROWSER_CV.wait_for(lambda: req["claimed"] or _BROWSER_OWNER["tab"] != tab,
                                     timeout=max(0, deadline - time.monotonic()))
                if req["claimed"] or not _browser_live():
                    break
                if _BROWSER_OWNER["tab"] != tab:
                    tab = req["tab"] = _BROWSER_OWNER["tab"]
                    _BROWSER_CV.notify_all()
            if not req["claimed"]:
                if _BROWSER_OWNER["tab"] == tab:
                    # Retire this lease before falling back. A resumed tab must stop its old player.
                    _BROWSER_OWNER.update(tab="", seen=0)
                    _BROWSER_CV.notify_all()
                elif _browser_live():
                    return "The active player changed before the command reached it."
                return None
            _BROWSER_CV.wait_for(lambda: bool(req["msg"]), timeout=5)
            return req["msg"] or "The dashboard received the command. Playback has not been confirmed."
        finally:
            del _BROWSER_COMMANDS[seq]


# The procedural synth and installations without a desktop player use Web Audio.
# Offer an idle page the request before launching the Music tab. Only the claiming tab can consume it.
_WEB_START_COND = threading.Condition()
_WEB_START = {}
_WEB_START_WAKE = 0
_WEB_START_LAUNCH = -100.0


def music_dashboard_port():
    server = globals().get("srv")
    return server.server_port if server is not None else PORT


def _open_music_tab(ticket):
    uid, gid, home = _desktop_user()
    runtime = f"/run/user/{uid}"
    if not os.path.isdir(runtime):
        raise OSError("no desktop session")
    args = dict(user=uid, group=gid, extra_groups=os.getgrouplist(USER, gid)) if os.geteuid() == 0 else {}
    env = {"HOME": home, "USER": USER, "PATH": "/usr/local/bin:/usr/bin:/bin",
           "XDG_RUNTIME_DIR": runtime, "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/bus"}
    try:
        session = subprocess.run(["systemctl", "--user", "show-environment"], env=env, timeout=1,
                                 capture_output=True, text=True, **args)
        for line in session.stdout.splitlines():
            k, sep, v = line.partition("=")
            if sep and k in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE"):
                env[k] = v
    except (OSError, subprocess.TimeoutExpired):
        pass
    if "WAYLAND_DISPLAY" not in env:
        displays = [p for p in glob.glob(runtime + "/wayland-*") if not p.endswith(".lock")]
        if displays:
            env["WAYLAND_DISPLAY"] = os.path.basename(displays[0])
    env.setdefault("DISPLAY", ":0")
    url = f"http://localhost:{music_dashboard_port()}/?music-start={ticket}#music"
    proc = subprocess.Popen(["xdg-open", url], env=env, start_new_session=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **args)
    try:
        if proc.wait(timeout=0.3):
            raise OSError("desktop URL opener failed")
    except subprocess.TimeoutExpired:
        threading.Thread(target=proc.wait, daemon=True).start()


def browser_start_wake(stamp):
    global _WEB_START_WAKE
    with _WEB_START_COND:
        _WEB_START_WAKE = max(_WEB_START_WAKE, stamp)
        if _WEB_START.get("at", stamp) < _WEB_START_WAKE:
            _WEB_START.clear()
            _WEB_START_COND.notify_all()


def browser_start_offer():
    with _WEB_START_COND:
        if _WEB_START.get("expires", 0) > time.monotonic() and not _WEB_START.get("tab"):
            return _WEB_START["ticket"]
    return None


def browser_start_claim(body):
    tab, ticket, op = body.get("tab"), body.get("ticket"), body.get("op")
    if not isinstance(tab, str) or not re.fullmatch(r"[a-zA-Z0-9-]{8,64}", tab):
        return {"ok": False}
    with _WEB_START_COND:
        req = _WEB_START
        if not req or ticket != req["ticket"] or time.monotonic() >= req["expires"] or req.get("tab", tab) != tab:
            return {"ok": False}
        if op == "claim":
            req["tab"] = tab
        elif op == "release" and req.get("tab") == tab:
            req.pop("tab")
        elif op == "consume" and req.get("tab") == tab:
            req["result"] = "starting"
            req["expires"] = 0               # a reload or a second click cannot launch it twice
        else:
            return {"ok": False}
        _WEB_START_COND.notify_all()
        return {"ok": True, "at": req["at"], "station": req["station"], "tid": req["tid"]}


def browser_music_start(wake_at=None, station='gen', tid=None):
    global _WEB_START_LAUNCH
    stamp = wake_at or int(time.time() * 1000)
    label = 'MONOLITH Synth' if station == 'gen' else 'music'
    button = 'Start synth' if station == 'gen' else 'Start music'
    with _WEB_START_COND:
        if stamp < _WEB_START_WAKE:
            return "A newer wake canceled that music request."
        if (_WEB_START.get("expires", 0) > time.monotonic()
                and _WEB_START["station"] == station and _WEB_START["tid"] == tid):
            return f"The Music tab already has the playback request. Press {button} if prompted."
        ticket = os.urandom(16).hex()
        _WEB_START.clear()
        _WEB_START.update(ticket=ticket, at=stamp, station=station, tid=tid, expires=time.monotonic()+90)
        if time.time() - NEEDLE_PAGE["seen"] < 6:
            _WEB_START_COND.wait_for(lambda: _WEB_START.get("ticket") != ticket or _WEB_START.get("tab"), timeout=1.5)
        if _WEB_START.get("ticket") != ticket:
            return "A newer wake canceled that music request."
        if _WEB_START.get("result") == "starting":
            return f"Starting {label}."
        if _WEB_START.get("tab"):
            return f"The Music tab has the playback request. Press {button} if prompted."
        if time.monotonic() - _WEB_START_LAUNCH < 4:
            return "The Music tab is opening."
        _WEB_START_LAUNCH = time.monotonic()
    try:
        _open_music_tab(ticket)
    except (KeyError, OSError) as exc:
        LOG.warning("could not open MONOLITH Music: %s", exc)
        with _WEB_START_COND:
            if _WEB_START.get("ticket") == ticket:
                _WEB_START_LAUNCH = -100.0
        return f"Open MONOLITH Music at http://localhost:{music_dashboard_port()}/#music to start playback."
    return f"Opening MONOLITH Music. Press {button} if your browser asks."


def needle_acts_take(after, peek=False):
    NEEDLE_PAGE["seen"] = time.time()
    now = time.time()
    if peek:
        return {"acts": [], "last": max([_NEEDLE_ACT_ID[0]] + [a["id"] for a in NEEDLE_ACTS])}
    out = [a for a in list(NEEDLE_ACTS) if a["id"] > after and now - a["t"] < 20]
    for a in out:
        try:
            NEEDLE_ACTS.remove(a)                      # one page claims each action, so two open tabs don't both play
        except ValueError:
            pass
    result = {"acts": out, "last": _NEEDLE_ACT_ID[0]}
    offer = browser_start_offer()
    if offer:
        result["music_offer"] = offer
    return result


def needle_chat(text, wake_at=None):
    if type(wake_at) is not int or not 0 < wake_at <= 2**53 - 1:
        wake_at = None
    text = str(text or "").strip()
    if not text or len(text) > 200 or len(text.split()) > 14 or "\n" in text:
        return {"handled": False, "why": "not a short command"}
    r, calls, conf, _, auto = _needle_interpret(text)
    if "err" in r and "function_calls" not in r:
        return {"handled": False, "why": r["err"]}
    if not auto:
        needle_history(text, calls, conf, "chat-pass")
        return {"handled": False, "why": "no explicit, confident command", "conf": conf}
    msgs = needle_run(calls[:4], wake_at)
    NEEDLE["last"] = {"text": text, "calls": calls, "conf": conf, "at": time.time(), "from": "chat"}
    needle_history(text, calls, conf, "chat-acted")
    LOG.info("ACTION needle(chat) %r -> %s conf=%s", text, json.dumps(calls)[:300], conf)
    return {"handled": True, "msg": " · ".join(msgs) or "done", "calls": calls, "conf": conf}


def needle_run(calls, wake_at=None):
    """Carry out structured calls (Needle's tools): music goes to the player, tabs and themes to the open page."""
    msgs, page = [], time.time() - NEEDLE_PAGE["seen"] < 6
    for c in calls:
        try:
            msg, act = needle_do(c)
        except Exception as e:
            msg, act = f"{c.get('name')} failed: {e}", None
        if act and act.get("do") in ("play_station", "next_song", "pause_music", "set_volume"):
            try:
                result = browser_music_action(act, wake_at)
                if result is None:
                    result = native_music_action(act, wake_at)
                msgs.append(result)
            except Exception:
                LOG.exception("music dispatch failed")
                msgs.append("I couldn't confirm the music player completed that request.")
            continue
        if act:
            _NEEDLE_ACT_ID[0] = max(_NEEDLE_ACT_ID[0] + 1, int(time.time() * 1000))   # survives a dashboard restart
            action = {"id": _NEEDLE_ACT_ID[0], "t": time.time(), **act}
            if wake_at:
                action["wake_at"] = wake_at
            NEEDLE_ACTS.append(action)
            what = {"set_theme": f"theme switching to {act.get('theme')}", "set_visualizer": f"visualizer: {act.get('name')}",
                    "open_tab": f"opened the {NEEDLE_TABS.get(act.get('tab'), act.get('tab'))} tab"}.get(act["do"])
            msg = msg or what or "done"
            if not page:
                msg += " (open MONOLITH in the browser to hear/see it)"
        if msg:
            msgs.append(msg)
    return msgs


# ---------------------------------------------------------------- 1.1.3: AI Chat -> Needle, installed into Open WebUI automatically
# Open WebUI keeps its functions in its own SQLite file inside the container. MONOLITH (root, same PC) writes the
# "MONOLITH Commands" filter there, switched on and global, so typing a command in AI Chat just works. It only ever
# touches that one row (id monolith_commands), and only re-writes it when the code changed or the row is missing.
OWUI_FUNC_ID = "monolith_commands"
OWUI_FUNC = r'''"""
title: MONOLITH Commands
author: MONOLITH 1.2.8
version: 1.2.8
description: Commands typed in AI Chat ("put on some jazz", "next song", "synthwave theme", "unload monolith", "how much vram") are carried out by MONOLITH's Needle. Questions go to the model with matching passages from MONOLITH's offline library (Engines, Manuals, Text books, Kiwix), and the answer names its sources.
"""
# Installed and switched on automatically by MONOLITH (it re-installs it if it goes missing).
# To turn it off: Admin Panel -> Functions -> MONOLITH Commands -> switch off.
# Open WebUI runs in Docker with --network=host, so 127.0.0.1 is the PC itself, where MONOLITH listens.

import asyncio
import json
import urllib.request

from pydantic import BaseModel, Field


class Filter:
    class Valves(BaseModel):
        monolith_url: str = Field(default="http://127.0.0.1:8820", description="MONOLITH's address (8820, or the next free port up to 8860)")
        enabled: bool = Field(default=True, description="Send short chat messages to Needle first")
        library: bool = Field(default=True, description="Look questions up in MONOLITH's offline library and give the model the best passages")
        library_when_online: bool = Field(default=False, description="Also search the offline library while the internet is up")
        priority: int = Field(default=0, description="Filter order (lower runs first)")

    def __init__(self):
        self.valves = self.Valves()

    def _ask(self, text: str) -> dict:
        ports = [self.valves.monolith_url.rstrip("/")]
        if ports[0].endswith(":8820"):          # MONOLITH moves up a port when 8820 is busy
            ports += [ports[0][:-4] + str(p) for p in range(8821, 8825)]
        last = None
        for base in ports:
            try:
                req = urllib.request.Request(base + "/needle", data=json.dumps({"text": text, "source": "chat"}).encode(),
                                             headers={"Content-Type": "application/json", "X-Mono": "1"})
                return json.load(urllib.request.urlopen(req, timeout=25))
            except Exception as e:
                last = e
        return {"handled": False, "why": f"MONOLITH not reachable: {last}"}

    async def inlet(self, body: dict, __user__: dict = None, __event_emitter__=None) -> dict:
        if not self.valves.enabled:
            return body
        msgs = body.get("messages") or []
        if not msgs or msgs[-1].get("role") != "user":
            return body
        content = msgs[-1].get("content")
        if isinstance(content, list):
            content = " ".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
        text = (content or "").strip()
        if not text:
            return body
        r = await asyncio.to_thread(self._ask, text) if len(text) <= 200 else {"handled": False}
        if not r.get("handled"):
            if self.valves.library and len(text) >= 8 and (self.valves.library_when_online or not await asyncio.to_thread(self._online)):
                await self._library(text, msgs, body, __event_emitter__)
            return body
        done = r.get("msg") or "done"
        if __event_emitter__:
            try:
                await __event_emitter__({"type": "status", "data": {"description": "🪡 MONOLITH: " + done, "done": True}})
            except Exception:
                pass
        note = ("MONOLITH, the dashboard you run inside, has ALREADY carried out the user's last message as a command "
                f"through its Needle command model. Result: {done}. Reply in one short, friendly sentence confirming it "
                "(include any numbers from the result). Do not say you cannot control music, themes, models or the PC: "
                "MONOLITH did it.")
        msgs.insert(len(msgs) - 1, {"role": "system", "content": note})
        body["messages"] = msgs
        return body

    def _online(self) -> bool:
        # Internet up? Checked at most once a minute. Online = skip the offline library.
        import socket, time
        now = time.time()
        if now - getattr(self, "_net_at", 0) < 60:
            return self._net_ok
        ok = False
        for host in ("1.1.1.1", "8.8.8.8"):
            try:
                socket.create_connection((host, 53), timeout=1.5).close()
                ok = True
                break
            except OSError:
                pass
        self._net_at, self._net_ok = now, ok
        return ok

    def _post(self, path: str, data: dict, timeout: float) -> dict:
        ports = [self.valves.monolith_url.rstrip("/")]
        if ports[0].endswith(":8820"):
            ports += [ports[0][:-4] + str(p) for p in range(8821, 8825)]
        for base in ports:
            try:
                req = urllib.request.Request(base + path, data=json.dumps(data).encode(), headers={"Content-Type": "application/json", "X-Mono": "1"})
                r = json.load(urllib.request.urlopen(req, timeout=timeout)); r["_base"] = base
                return r
            except Exception:
                continue
        return {}

    async def _library(self, text, msgs, body, emit):
        if emit:
            try:
                await emit({"type": "status", "data": {"description": "📚 Searching the MONOLITH library…", "done": False}})
            except Exception:
                pass
        r = await asyncio.to_thread(self._post, "/libsearch", {"q": text}, 12)
        ps = r.get("passages") or []
        base = r.get("_base", "")
        if emit:
            try:
                await emit({"type": "status", "data": {"description": ("📚 Library: " + " · ".join(p["source"] for p in ps)) if ps else "📚 No library match", "done": True, "hidden": not ps}})
                for p in ps:
                    url = p.get("url") or ""
                    url = base + url if url.startswith("/") else url
                    await emit({"type": "citation", "data": {"document": [p.get("text", "")], "metadata": [{"source": p["source"], "url": url}],
                                                             "source": {"name": p["source"], "url": url}}})
            except Exception:
                pass
        if not ps:
            return
        ctx = "\n\n".join(f"[{i + 1}] SOURCE: {p['source']}\n{p.get('text', '').strip()}" for i, p in enumerate(ps))
        note = ("Passages from MONOLITH's offline library (the user's own reference shelf) that may help with the user's last message:\n\n"
                + ctx + "\n\nIf a passage answers the question, use its facts and name the source in the answer, like (Engines: Chevrolet Small Block). "
                "Prefer these facts over your memory when they disagree. If the passages don't fit the question, ignore them and do not mention them.")
        msgs.insert(len(msgs) - 1, {"role": "system", "content": note})
        body["messages"] = msgs
'''
OWUI_REG_PY = r'''
import json, sqlite3, sys, time
code = sys.stdin.read()
db = sqlite3.connect("/app/backend/data/webui.db")
cols = [r[1] for r in db.execute("pragma table_info(function)")]
if not cols:
    print(json.dumps({"ok": False, "why": "no function table"})); sys.exit()
row = db.execute("select content from function where id=?", (FID,)).fetchone()
if row and row[0] == code:
    print(json.dumps({"ok": True, "why": "already installed"})); sys.exit()
admin = db.execute("select id from user where role='admin' order by created_at limit 1").fetchone()
now = int(time.time())
meta = json.dumps({"description": "Commands typed in AI Chat are carried out by MONOLITH's Needle", "manifest": {"title": "MONOLITH Commands", "version": "1.2.8"}})
vals = {"id": FID, "user_id": admin[0] if admin else "", "name": "MONOLITH Commands", "type": "filter", "content": code, "meta": meta,
        "valves": None, "is_active": 1, "is_global": 1, "created_at": now, "updated_at": now}
use = {k: v for k, v in vals.items() if k in cols}
if row:
    keep = {k: v for k, v in use.items() if k not in ("id", "created_at", "user_id", "valves")}
    db.execute("update function set " + ",".join(k + "=?" for k in keep) + " where id=?", list(keep.values()) + [FID])
else:
    db.execute("insert into function (" + ",".join(use) + ") values (" + ",".join("?" * len(use)) + ")", list(use.values()))
db.commit()
print(json.dumps({"ok": True, "why": "updated" if row else "installed"}))
'''.replace("FID", repr(OWUI_FUNC_ID))
OWUI_REG = {"done": False, "msg": "not tried yet", "at": 0}


def owui_register():
    """Put MONOLITH Commands into Open WebUI (switched on, global). Safe to call again and again."""
    webui = next((i["name"] for i in ADDONS.get("items", []) if i["kind"] == "docker" and "open-webui" in (i.get("version") or "") + i["name"]), None)
    if not webui:
        try:
            out = subprocess.run(["docker", "ps", "--format", "{{.Names}} {{.Image}}"], capture_output=True, text=True, timeout=15).stdout
            webui = next((l.split()[0] for l in out.splitlines() if "open-webui" in l), None)
        except Exception:
            webui = None
    if not webui:
        OWUI_REG.update(msg="Open WebUI container not running", at=time.time()); return False
    try:
        p = subprocess.run(["docker", "exec", "-i", webui, "python3", "-c", OWUI_REG_PY], input=OWUI_FUNC, capture_output=True, text=True, timeout=60)
        r = json.loads((p.stdout or "").strip().splitlines()[-1]) if p.stdout.strip() else {"ok": False, "why": (p.stderr or "no answer")[-300:]}
    except Exception as e:
        r = {"ok": False, "why": f"{type(e).__name__}: {e}"}
    OWUI_REG.update(done=bool(r.get("ok")), msg=r.get("why", ""), at=time.time())
    (LOG.info if r.get("ok") else LOG.warning)("AI Chat commands (Open WebUI function %s): %s", OWUI_FUNC_ID, r.get("why"))
    return bool(r.get("ok"))


def libidx_loop():
    time.sleep(20)
    while True:
        try:
            libidx_build()
        except Exception:
            LOG.error("library index\n%s", traceback.format_exc())
        time.sleep(600)


def owui_register_loop():
    time.sleep(40)                       # let Docker and Open WebUI come up after a boot
    while True:
        try:
            owui_register()
        except Exception:
            LOG.error("owui register\n%s", traceback.format_exc())
        time.sleep(600)                  # every 10 min: puts it back if Open WebUI was reinstalled or the row deleted


def needle_status():
    if NEEDLE["state"] in ("off", "missing"):
        miss = needle_missing()
        NEEDLE.update(state="missing", msg=miss) if miss else NEEDLE.update(state="off", msg="installed · loads on the first command")
    return {k: NEEDLE[k] for k in ("state", "msg", "load_s", "last")} | {"dir": NEEDLE_DIR.replace(HOME, "~"), "min_conf": NEEDLE_MIN_CONF,
                                                                    "chat": {k: OWUI_REG[k] for k in ("done", "msg")}}


def needle_warm():
    """Load Needle in the background a little after boot, so the first command is instant."""
    time.sleep(25)
    if not needle_missing():
        with _NEEDLE_LOCK:
            needle_start()


ALLOWED_HOSTS = {"localhost", "127.0.0.1", "::1", socket.gethostname().lower()} | \
    {h.strip().lower() for h in os.environ.get("MONO_HOSTS", "").split(",") if h.strip()}


class H(BaseHTTPRequestHandler):
    timeout = 60  # release idle connections and interrupted uploads

    def log_message(self, *a):
        pass

    def send(self, body, ct="application/json", code=200, nocache=True):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ct)
        self.send_header("X-Content-Type-Options", "nosniff")
        if ct.startswith("text/html"):
            self.send_header("Content-Security-Policy", "frame-ancestors 'self'")
        if nocache:
            self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # tab closed before the response finished

    def send_file(self, fp, *, personal=False):
        """Stream a completed shelf file, including a single byte range for seeking."""
        if not fp:
            return self.send(json.dumps({"err": "not available"}), code=404)
        try:
            source = _mu_open_mine(fp) if personal else open(fp, "rb")
        except OSError:
            return self.send(json.dumps({"err": "not available"}), code=404)

        with source:
            size = os.fstat(source.fileno()).st_size
            start, end = 0, size - 1
            match = re.fullmatch(r"bytes=([0-9]*)-([0-9]*)", self.headers.get("Range", "").strip(), re.I)
            partial = match is not None and any(match.groups())
            if partial:
                # Extra digits are immaterial once an offset exceeds the file size.
                def offset(value):
                    return int((value.lstrip("0") or "0")[:len(str(size)) + 1])
                first, last = match.groups()
                if first:
                    start = offset(first)
                    if last:
                        end = min(end, offset(last))
                else:
                    start = max(0, size - offset(last))
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

            ext = os.path.splitext(fp)[1].lower()
            ct = {".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".opus": "audio/ogg", ".flac": "audio/flac", ".m4a": "audio/mp4",
                  ".aac": "audio/aac", ".wav": "audio/wav", ".pdf": "application/pdf", ".txt": "text/plain; charset=utf-8",
                  ".md": "text/plain; charset=utf-8", ".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
                  ".epub": "application/epub+zip", ".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm",
                  ".mkv": "video/x-matroska", ".mov": "video/quicktime", ".ogv": "video/ogg"}.get(ext, "application/octet-stream")
            self.send_response(206 if partial else 200)
            self.send_header("Content-Type", ct)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if ext in (".html", ".htm", ".svg", ".xhtml"):
                self.send_header("Content-Security-Policy", "sandbox")
            if ct == "application/octet-stream":
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(os.path.basename(fp)))
            left = end - start + 1
            self.send_header("Content-Length", str(left))
            if partial:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            source.seek(start)
            try:
                while left > 0:
                    chunk = source.read(min(1 << 16, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def send_track(self, tid):
        """Saved songs are served from disk (with seeking). New ones play AS they download and are kept when complete."""
        t = _mu_track(tid)
        if not t:
            return self.send(json.dumps({"err": "unknown track"}), code=404)
        if t.get("path"):
            return self.send_file(t["path"], personal=True)
        fp = f"{MUSIC_CACHE}/{tid}.mp3"
        if os.path.exists(fp):
            try:
                os.utime(fp, None)
            except Exception:
                pass
            return self.send_file(fp)
        j = _mu_job(tid)
        if not j:
            return self.send(json.dumps({"err": "not available"}), code=404)
        requested = self.headers.get("Range", "").strip().lower()
        if requested and requested != "bytes=0-":
            if not j["ev"].wait(300):
                return self.send(json.dumps({"err": "track is still downloading"}), code=504)
            if j["state"] != "done":
                return self.send(json.dumps({"err": j["err"] or "download interrupted"}), code=502)
            return self.send_file(fp)
        if not j["hdr"].wait(100) or j["state"] in ("failed", "deferred"):
            return self.send(json.dumps({"err": j["err"] or "the Internet Archive did not answer"}), code=502)
        attempt = j["attempt"]
        try:
            f = open(j["part"], "rb")
        except OSError:
            return self.send_file(fp)
        with f:
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg"); self.send_header("Cache-Control", "no-store")
            if j["size"]:
                self.send_header("Content-Length", str(j["size"]))
            self.end_headers()
            pos = 0
            try:
                while j["attempt"] == attempt:
                    avail = j["done"]
                    if pos < avail:
                        f.seek(pos)
                        chunk = f.read(min(1 << 16, avail - pos))
                        if chunk and j["attempt"] == attempt:
                            self.wfile.write(chunk)
                            pos += len(chunk)
                            continue
                    if j["ev"].is_set():
                        break
                    time.sleep(0.05)
            except (BrokenPipeError, ConnectionResetError):
                pass
        self.close_connection = True

    def host_ok(self):
        """Accept a single configured host with an optional numeric port."""
        hosts = self.headers.get_all("Host", [])
        authority = hosts[0].lower() if len(hosts) == 1 else ""
        m = re.fullmatch(r"(?:\[([0-9a-f:.]+)\]|([a-z0-9._-]+))(?::([0-9]{1,5}))?", authority)
        if m and (m[1] or m[2]) in ALLOWED_HOSTS and (m[3] is None or 0 < int(m[3]) <= 65535):
            return True
        LOG.warning("refused request with Host %r from %s", self.headers.get("Host"), self.client_address[0])
        self.send(json.dumps({"msg": "forbidden host"}), code=403)
        return False

    def do_GET(self):
        if not self.host_ok():
            return
        u = urlparse(self.path)
        if u.path == "/health":
            return self.send(json.dumps({"version": VERSION, "pid": os.getpid()}))
        if u.path == "/harness/state":
            return self.send(json.dumps(harness_state()))
        if u.path == "/brain/state":
            return self.send(json.dumps(brain_state()))
        if u.path == "/update/status":
            return self.send(json.dumps(update_status()))
        if u.path == "/harness/store":
            return self.send(json.dumps(harness_store(parse_qs(u.query))))
        if u.path == "/harness/detail":
            return self.send(json.dumps(harness_detail(parse_qs(u.query).get("name", [""])[0])))
        if u.path == "/harness/open":
            link = harness_url()
            # DSH's sign-in cookie is SameSite=Strict: it only survives arriving from the same site.
            # So open DSH under the same name the dashboard was opened with (monolith, localhost or 127.0.0.1).
            here = (self.headers.get("Host") or "").lower().split(":")[0]
            if link.startswith("http://127.0.0.1:") and here in ("monolith", "localhost"):
                link = "http://" + here + link[len("http://127.0.0.1"):]
            if not re.match(r"http://(127\.0\.0\.1|monolith|localhost):", link):
                return self.send("<p style='font:16px sans-serif'>DSH is not running yet. Give it a minute after a restart, "
                                 "and check the Harness tab says running.</p>", "text/html; charset=utf-8")
            self.send_response(302)
            self.send_header("Location", link)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            return
        if u.path == "/api":
            return self.send(json.dumps(STATE, default=str))
        if u.path == "/command/busy":
            try:
                br = cached("cmd_busy", 2, cmd_brains)
            except Exception:
                br = []
            live = [b for b in br if b.get("status") == "loaded"]
            return self.send(json.dumps({"busy": sum(b.get("busy") or 0 for b in live), "parallel": sum(b.get("parallel") or 0 for b in live), "loaded": len(live)}))
        if u.path == "/command/hist":
            with CMD_LOCK:
                return self.send(json.dumps({"now": time.time(), "hist": list(CMD_HIST)}))
        if u.path == "/command/state":
            return self.send(json.dumps(command_state(), default=str))
        if u.path == "/logs":
            q = parse_qs(u.query)
            return self.send(json.dumps(list_logs(0 if q.get("all", ["0"])[0] == "1" else 12)))
        if u.path == "/logpage":
            q = parse_qs(u.query)
            return self.send(json.dumps(read_log_page(q.get("path", [""])[0], int(q.get("page", ["0"])[0]), min(2000, int(q.get("size", ["500"])[0])))))
        if u.path == "/logfile":
            q = parse_qs(u.query)
            return self.send(read_log(q.get("path", [""])[0], int(q.get("n", ["800"])[0])), "text/plain; charset=utf-8")
        if u.path == "/cat":
            return self.send(json.dumps(category_view(parse_qs(u.query).get("id", [""])[0]), default=str))
        if u.path == "/music/stations":
            return self.send(json.dumps(music_stations(), default=str))
        if u.path == "/music/list":
            return self.send(json.dumps(music_list(parse_qs(u.query).get("st", [""])[0])))
        if u.path.startswith("/music/track/"):
            return self.send_track(u.path[13:].split("?")[0][:40])
        if u.path == "/art/list":
            return self.send(json.dumps(art_list(), default=str))
        if u.path == "/art/file":
            try:
                return self.send(json.dumps(art_read(parse_qs(u.query).get("name", [""])[0])))
            except Exception as e:
                return self.send(json.dumps({"err": str(e)}), code=404)
        if u.path == "/art/run":
            return self.send(json.dumps(art_run_view(parse_qs(u.query).get("id", [""])[0]), default=str))
        if u.path.startswith("/pictures/"):  # 7.4: pictures MONOLITH's image engine made, so chats can show them
            root = os.path.realpath(os.path.join(HOME, "Pictures", "MONOLITH"))
            full = os.path.realpath(os.path.join(root, urllib.parse.unquote(u.path[len("/pictures/"):])))
            ext = os.path.splitext(full)[1].lower()
            mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(ext)
            if not full.startswith(root + os.sep) or not mime or not os.path.isfile(full):
                return self.send("not found", "text/plain", code=404)
            data = open(full, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "max-age=86400")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if u.path.startswith("/art/raw/"):
            name = urllib.parse.unquote(u.path[9:])
            try:
                with _art_dir() as directory:
                    src = _art_open_read(directory, name)
            except (OSError, ValueError):
                return self.send("not found", "text/plain", code=404)
            with src:
                self.send_response(200)
                self.send_header("Content-Type", ART_MIME.get(os.path.splitext(name)[1].lower(), "text/plain; charset=utf-8"))
                self.send_header("Content-Security-Policy", "sandbox allow-scripts allow-forms allow-modals allow-popups allow-pointer-lock")
                self.send_header("X-Content-Type-Options", "nosniff"); self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(os.fstat(src.fileno()).st_size))
                self.end_headers()
                try:
                    shutil.copyfileobj(src, self.wfile)
                except (BrokenPipeError, ConnectionResetError):
                    pass
            return
        if u.path == "/kit":
            return self.send(json.dumps(kit_view(), default=str))
        if u.path == "/backups":
            return self.send(json.dumps(backups_view(), default=str))
        if u.path == "/neural":
            return self.send(json.dumps(neural_view(parse_qs(u.query).get("force", ["0"])[0] == "1"), default=str))
        if u.path == "/nerd":
            return self.send(json.dumps({**NERD, "gpu": GPU_NOW, "spawn": spawn_summary(), "now": time.time()}, default=str))
        if u.path == "/memory/state":
            def mem():
                try:
                    with urllib.request.urlopen("http://127.0.0.1:8834/recent?n=1", timeout=5) as r:
                        json.load(r)
                    return {"ok": True}
                except urllib.error.HTTPError as e:
                    return {"ok": False, "error": e.read().decode()[:200]}
                except Exception as e:
                    return {"ok": False, "error": str(e)[:200]}
            return self.send(json.dumps(cached("memory_state", 10, mem)))
        if u.path == "/addons/state":
            return self.send(json.dumps(cached("addons", 5, lambda: addons_call("state", timeout=30))))
        if u.path == "/hands/state":
            return self.send(json.dumps(cached("hands", 3, hands_state), default=str))
        if u.path == "/hands/info":
            return self.send(json.dumps(hands_info(), default=str))
        if u.path == "/webui/state":
            def wst():
                try:
                    w = json.load(open(os.path.join(DATA, "state", "autoupdate.json")))
                except (OSError, ValueError):
                    w = {}
                try:
                    us = json.load(open(os.path.join(DATA, "state", "update-settings.json")))
                except (OSError, ValueError):
                    us = {}
                w["nightly"], w["everything"] = bool(us.get("webui_nightly", True)), bool(us.get("everything_nightly", True))
                if subprocess.run(["systemctl", "is-active", "monolith-update-all"], capture_output=True, text=True).stdout.strip() == "active":
                    w["running"] = True
                return w
            return self.send(json.dumps(wst(), default=str))
        if u.path == "/prompt/state":
            return self.send(json.dumps(prompt_state()))
        if u.path == "/engines/state":
            return self.send(json.dumps(engines_call("GET", "/engines", timeout=40)))
        if u.path == "/strata/state":
            return self.send(json.dumps(addons_call("strata", "state", timeout=150), default=str))
        if u.path == "/skills/state":
            return self.send(json.dumps(skills_state(), default=str))
        if u.path == "/swarm/state":
            return self.send(json.dumps(swarm_state(parse_qs(u.query).get("id", [""])[0]), default=str))
        if u.path == "/models/state":
            return self.send(json.dumps(models_state(), default=str))
        if u.path == "/models/library":
            q = parse_qs(u.query).get("q", [""])[0][:80]
            return self.send(json.dumps(models_query("library", *q.split())))
        if u.path == "/models/files":
            repo = parse_qs(u.query).get("repo", [""])[0]
            if not REPO_RE.fullmatch(repo):
                return self.send(json.dumps({"error": "not a Hugging Face repo name"}))
            return self.send(json.dumps(models_query("files", repo)))
        if u.path == "/addons":
            return self.send(json.dumps(ADDONS, default=str))
        if u.path == "/needle/acts":
            try:
                after = int(parse_qs(u.query).get("after", ["0"])[0] or 0)
            except ValueError:
                after = 0
            return self.send(json.dumps(needle_acts_take(after, parse_qs(u.query).get("peek", ["0"])[0] == "1"), default=str))
        if u.path == "/mucover":
            body, ct = music_cover(parse_qs(u.query).get("id", [""])[0])
            if body is None:
                return self.send("{}", code=404)
            self.send_response(200); self.send_header("Content-Type", ct); self.send_header("Cache-Control", "max-age=86400")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
        if u.path == "/vizpick":
            try:
                return self.send(open(VIZ_FILE, encoding="utf-8").read())
            except Exception:
                return self.send("{}")
        if u.path == "/needle/status":
            return self.send(json.dumps(needle_status(), default=str))
        if u.path == "/graph":
            try:
                since = float(parse_qs(u.query).get("since", ["0"])[0])
            except ValueError:
                return self.send(json.dumps({"msg": "since must be a timestamp"}), code=400)
            return self.send(json.dumps(graph_view(since)))
        if u.path == "/libsec":
            return self.send(json.dumps(lib_sections()))
        if u.path == "/libfile":
            q = parse_qs(u.query)
            return self.send_file(lib_file(q.get("s", [""])[0], q.get("f", [""])[0]))
        if u.path == "/engines":
            ck = re.search(r"(?:^|;\s*)mono-theme=([a-z]+)", self.headers.get("Cookie") or "")
            return self.send(engines_page(ck.group(1) if ck else "neon"), "text/html; charset=utf-8")
        if u.path == "/log":
            k = parse_qs(u.query).get("key", [""])[0]
            return self.send(tail(log_path(k), 200), "text/plain; charset=utf-8")
        ck = re.search(r"(?:^|;\s*)mono-theme=([a-z]+)", self.headers.get("Cookie") or "")
        return self.send(themed_page(ck.group(1) if ck else "neon"), "text/html; charset=utf-8", nocache=True)

    def do_POST(self):
        if not self.host_ok():
            return
        # Native clients have no Origin. Browser actions must come from this dashboard.
        origins = self.headers.get_all("Origin", [])
        host = self.headers["Host"].lower()
        if self.headers.get_all("X-Mono") != ["1"] or (
                origins and (len(origins) != 1 or origins[0].lower() not in ("http://" + host, "https://" + host))):
            return self.send(json.dumps({"msg": "forbidden"}), code=403)
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get_all("Transfer-Encoding") or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,19}", lengths[0]):
            return self.send(json.dumps({"msg": "a valid Content-Length is required"}), code=400)
        length = int(lengths[0])
        u = urlparse(self.path).path
        if u == "/upload":
            return _upload(self, length)
        # The artifact editor can send a 2 MB text file with JSON escaping.
        limit = 12 * 1024**2 if u in ("/art/new", "/art/save") else 65536
        if length > limit:
            return self.send(json.dumps({"msg": "request body is too large"}), code=413)
        try:
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError("incomplete body")
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError("expected an object")
        except (ValueError, RecursionError, OSError):
            return self.send(json.dumps({"msg": "send a complete JSON object"}), code=400)
        if u == "/harness/set":
            return self.send(json.dumps(harness_set(body)))
        if u in ("/update/check", "/update/apply", "/update/settings"):
            return self.send(json.dumps(update_action(u, body)))
        if u == "/harness/upcheck":
            r = subprocess.run(harness_cmd("updates"), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=600,
                               env={**os.environ, "HOME": HOME})
            return self.send(json.dumps({"msg": "checked" if r.returncode == 0 else "check failed: " + r.stderr[-200:]}))
        if u == "/harness/upgrade":
            r = subprocess.run(["systemd-run", "--unit=monolith-harness-update", "--collect", "--quiet", UPDATER, "harness"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
            return self.send(json.dumps({"msg": "Updating the harness… (about a minute)" if r.returncode == 0 else
                                         "an update is already running" if "already" in r.stderr else "could not start: " + r.stderr[-200:]}))
        if u == "/addons/set":
            name, on = str(body.get("name", "")), bool(body.get("on"))
            if name not in ("searxng", "hermes", "comfyui", "blender"):
                return self.send(json.dumps({"msg": "unknown add-on"}))
            with ADDONS_LOCK:
                r = addons_call(name, "on" if on else "off", timeout=3600)
            _TTL.pop("addons", None)
            return self.send(json.dumps({"msg": r.get("msg") or r.get("error") or "done"}))
        if u == "/models/act":
            return self.send(json.dumps(models_act(body)))
        if u == "/command/mode":
            return self.send(json.dumps(command_mode(body)))
        if u in ("/webui/update", "/update/everything"):
            what = ["monolith-webui-update", "apply"] if u == "/webui/update" else ["monolith-addons", "update-all"]
            r = subprocess.run(["systemd-run", "--unit=monolith-" + ("webui-update" if u == "/webui/update" else "update-all"), "--collect", "--quiet",
                                "--property=KillMode=process", "--setenv=MONO_USER=" + USER, "--setenv=MONO_HOME=" + HOME,
                                os.path.join(PREFIX_DIR, "tools", what[0]), what[1]], capture_output=True, text=True, timeout=30)
            return self.send(json.dumps({"msg": ("Updating Open WebUI (backed up first, rolled back by itself if it fails)" if u == "/webui/update" else
                                                 "Updating everything (you can watch it in Harness > Auto-update)") if r.returncode == 0 else
                                         "an update is already running" if "already" in r.stderr else "could not start: " + r.stderr[-200:]}))
        if u == "/studio/draw":
            return self.send(json.dumps(studio_draw(body)))
        if u == "/prompt/set":
            return self.send(json.dumps(prompt_set(body)))
        if u in ("/engines/select", "/engines/set"):
            return self.send(json.dumps(engines_call("POST", u, body, timeout=40)))
        if u == "/strata/set":
            m = str(body.get("m", ""))
            act = {"off": "off", "on": "force", "auto": "auto", "install": "on", "race": "race", "update": "update"}.get(m)
            if not act:
                return self.send(json.dumps({"msg": "unknown choice"}))
            with ADDONS_LOCK:
                r = addons_call("strata", act, timeout=600)
            return self.send(json.dumps({"msg": r.get("msg") or r.get("error") or "done"}))
        if u == "/skills/answer":
            return self.send(json.dumps(skills_answer(body)))
        if u == "/swarm/start":
            return self.send(json.dumps(swarm_start_ui(body)))
        if u in ("/hands/set", "/hands/approve", "/hands/do"):
            _TTL.pop("hands", None)
            return self.send(json.dumps({"/hands/set": hands_set, "/hands/approve": hands_approve, "/hands/do": hands_do}[u](body), default=str))
        if u == "/harness/chat":
            return self.send(json.dumps(chat_switch(body)))
        if u == "/harness/ext":
            return self.send(json.dumps(harness_ext(body)))
        if u in ("/music/browser/claim", "/music/browser/poll", "/music/browser/ack", "/music/browser/leave"):
            return self.send(json.dumps(music_browser_request(u.rsplit("/", 1)[1], body)))
        if u == "/libsearch":
            try:
                return self.send(json.dumps(lib_search(str(body.get("q", "")))))
            except Exception as e:
                LOG.error("libsearch\n%s", traceback.format_exc())
                return self.send(json.dumps({"passages": [], "err": str(e)}))
        if u == "/vizpick":
            try:
                save_json(VIZ_FILE, {"i": int(body.get("i", 0)), "name": str(body.get("name", ""))[:60]})
                give_to_user(VIZ_FILE)
            except Exception as e:
                LOG.warning("vizpick: %s", e)
                return self.send(json.dumps({"msg": "could not save visualizer selection"}), code=400)
            return self.send("{}")
        if u == "/music/voice-wake":
            stamp = body.get("wake_at")
            if type(stamp) is not int or not 0 < stamp <= 2**53 - 1:
                return self.send(json.dumps({"ok": False}), code=400)
            browser_start_wake(stamp)
            native_music_wake(stamp)
            return self.send(json.dumps({"ok": True}))
        if u == "/music/web-start":
            return self.send(json.dumps(browser_start_claim(body)))
        if u == "/needle":
            try:
                c = body.get("confirm")
                if body.get("source") == "chat":
                    r = needle_chat(body.get("text", ""), body.get("wake_at"))
                else:
                    r = needle_command(body.get("text", ""), c if isinstance(c, dict) else None)
            except Exception as e:
                LOG.error("needle crashed\n%s", traceback.format_exc()); r = {"msg": f"Needle error: {e}"}
            return self.send(json.dumps(r, default=str))
        try:
            if u == "/resume":
                k = str(body.get("key", ""))
                valid = {i["key"] for i in STATE["items"]} | {"gutenberg:grab", "music:all", "music:pause"} | set(FAILS) | \
                    {e["key"] for e in STATE.get("errors", []) if e.get("key")}
                msg = resume(k) if k in valid else "unknown download"
            elif u == "/get":
                msg = get_book(str(body.get("path", "")))
            elif u == "/music/prefetch":
                threading.Thread(target=music_file, args=(str(body.get("tid", ""))[:20],), daemon=True).start(); msg = "prefetching"
            elif u == "/music/fav":
                msg = music_fav(str(body.get("tid", ""))[:20], bool(body.get("on")))
            elif u == "/music/rebuild":
                threading.Thread(target=music_build, args=(True,), daemon=True).start(); msg = "refreshing the free-music lists…"
            elif u == "/art/save":
                msg = art_save(str(body.get("name", "")), str(body.get("content", "")))
            elif u == "/art/new":
                msg = art_save(str(body.get("name", "")), str(body.get("content", "")), new=True)
            elif u == "/art/delete":
                msg = art_delete(str(body.get("name", "")))
            elif u == "/art/run":
                r = art_run(str(body.get("name", "")), str(body.get("args", ""))[:500], min(900, max(5, int(body.get("timeout") or 120))))
                LOG.info("ACTION /art/run %s -> %s", body.get("name"), r.get("msg"))
                return self.send(json.dumps(r))
            elif u == "/art/input":
                msg = art_input(str(body.get("id", "")), str(body.get("text", ""))[:4000])
            elif u == "/art/stop":
                msg = art_stop(str(body.get("id", "")))
            elif u == "/getgame":
                msg = get_game(str(body.get("id", "")))
            elif u == "/gamepack":
                a = str(body.get("action", ""))
                if a == "plan":
                    if PACK["state"] == "planning":
                        msg = "already planning"
                    else:
                        threading.Thread(target=pack_plan_job, daemon=True, name="pack_plan").start(); msg = "planning the TOP pack (about 1–2 minutes)…"
                elif a == "go":
                    msg = pack_go()
                elif a == "stop":
                    n = len(GAMEJOB["queue"]); GAMEJOB["queue"].clear(); PACK["state"] = "ready" if PACK["plan"] else "idle"; msg = f"stopped — {n} waiting games removed, the current one finishes"
                else:
                    msg = "unknown"
            elif u == "/getmedia":
                msg = get_media(str(body.get("cat", "")), str(body.get("url", "")))
            elif u == "/snapnow":
                msg = snapshot_now(str(body.get("comment", "")))
            elif u == "/snapsize":
                n = str(body.get("name", ""))
                threading.Thread(target=snap_size_job, args=(n,), daemon=True).start(); msg = "measuring " + n
            elif u == "/makeusb":
                msg = make_usb(str(body.get("dev", "")), str(body.get("contents", "")), str(body.get("snap", "")), str(body.get("confirm", "")),
                               "kit" if body.get("kind") == "kit" else "mint", str(body.get("attachment", "")))
            elif u == "/kit":
                ids = body.get("ids") or []
                msg = kit_action(str(body.get("action", "")), [str(x) for x in ids] if isinstance(ids, list) else [])
            elif u == "/retryall":
                msg = retry_all()
            elif u == "/clearlogs":
                msg = clear_logs()
            elif u == "/open":
                msg = open_folder(str(body.get("path", "")))
            elif u == "/addon":
                msg = addon_action(str(body.get("id", "")), str(body.get("action", "")), body.get("value"))
            elif u == "/dismiss":
                msg = dismiss(str(body.get("src", "")))
            elif u == "/pull":
                m = str(body.get("model", "")).strip()
                msg = pull_model("ollama-pull:" + m, m)
            else:
                msg = "unknown action"
            LOG.info("ACTION %s completed", u)
        except Exception as e:
            LOG.error("ACTION %s crashed\n%s", u, traceback.format_exc())
            msg = f"error: {e}"
        self.send(json.dumps({"msg": msg}))


# ---------------------------------------------------------------- add-ons (3rd-party software)
ADDONS = {"items": [], "at": None}
SECRET = re.compile(r"(?i)(key|secret|pass|token|jwt|salt|credential|private|auth)")
SNAP_SKIP = re.compile(r"^(core\d*|bare|snapd|snap-store|snapd-desktop-integration|firmware-updater|gtk-common-themes|gnome-[\w-]+|kf5-[\w-]+|mesa-[\w-]+|desktop-security-center|prompting-client|cups|ffmpeg-[\w-]+)$")
SELF_UNIT = "monolith-dashboard"


def sh(cmd, timeout=20):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0 and r.stderr.strip():
            LOG.debug("cmd %s -> %s: %s", cmd, r.returncode, r.stderr.strip()[:300])
        return r.stdout
    except Exception as e:
        LOG.debug("cmd %s failed: %s", cmd, e)
        return ""


def mask(k, v):
    return "••••••••" if SECRET.search(k or "") and v not in ("", None, "false", "true") else v


def listen_ports():
    """pid -> [ports], plus container-id -> [ports] via cgroup."""
    pid_ports, cid_ports = {}, {}
    for l in sh(["ss", "-ltnpH"]).splitlines():
        m = re.search(r":(\d+)\s+\S+\s+users:\((.*)\)", l)
        if not m:
            continue
        port = int(m.group(1))
        for pid in re.findall(r"pid=(\d+)", m.group(2)):
            pid = int(pid)
            pid_ports.setdefault(pid, set()).add(port)
            try:
                cg = open(f"/proc/{pid}/cgroup").read()
                c = re.search(r"([0-9a-f]{64})", cg)
                if c:
                    cid_ports.setdefault(c.group(1), set()).add(port)
            except Exception:
                pass
    return pid_ports, cid_ports


def proc_usage(pid):
    try:
        o = sh(["ps", "-o", "%cpu=,rss=,etimes=", "-p", str(pid)]).split()
        return {"cpu": float(o[0]), "mem": int(o[1]) * 1024, "up": int(o[2])}
    except Exception:
        return {}


def addons_once():
    items = []
    pid_ports, cid_ports = listen_ports()
    # ---------- docker
    ps = [json.loads(l) for l in sh(["docker", "ps", "-a", "--no-trunc", "--format", "{{json .}}"]).splitlines() if l.strip()]
    insp = {}
    if ps:
        try:
            for c in json.loads(sh(["docker", "inspect"] + [c["ID"] for c in ps]) or "[]"):
                insp[c["Id"]] = c
        except Exception:
            LOG.warning("docker inspect failed\n%s", traceback.format_exc())
    stats = {}
    for l in sh(["docker", "stats", "--no-stream", "--format", "{{json .}}"], 30).splitlines():
        try:
            j = json.loads(l); stats[j["Name"]] = j
        except Exception:
            pass
    webui = None
    for c in ps:
        i = insp.get(c["ID"], {}); cfg = i.get("Config", {}); hc = i.get("HostConfig", {}); st = i.get("State", {})
        name = c["Names"].lstrip("/")
        CID_NAME[c["ID"]] = name
        proj = (cfg.get("Labels") or {}).get("com.docker.compose.project", "")
        if "open-webui" in c["Image"]:
            webui = name
        ports = sorted(cid_ports.get(c["ID"], set()) | {int(x) for x in re.findall(r":(\d+)->", c.get("Ports", ""))})
        env = {}
        for e in cfg.get("Env") or []:
            k, _, v = e.partition("="); env[k] = mask(k, v)
        stt = stats.get(name, {})
        items.append({
            "id": "docker:" + name, "kind": "docker", "section": "Docker containers",
            "group": proj or "", "name": name, "version": c["Image"].split("/")[-1],
            "running": c["State"] == "running", "status": c["Status"], "ports": ports,
            "cpu": stt.get("CPUPerc", ""), "mem": (stt.get("MemUsage", "") or "").split(" / ")[0],
            "autostart": hc.get("RestartPolicy", {}).get("Name", "no") not in ("no", ""),
            "settings": {
                "Image": c["Image"], "Restart policy": hc.get("RestartPolicy", {}).get("Name", "no"),
                "Network": hc.get("NetworkMode", ""), "Started": st.get("StartedAt", "")[:19].replace("T", " "),
                "Compose project": proj, "Ports": c.get("Ports", "") or ", ".join(map(str, ports)),
                "Volumes": [f"{m.get('Source', m.get('Name', ''))} → {m.get('Destination')}" for m in i.get("Mounts", [])],
                "Environment": env, "Command": " ".join((cfg.get("Entrypoint") or []) + (cfg.get("Cmd") or []))[:300],
            }, "editable": {}})
    # ---------- snaps
    lines = sh(["snap", "list", "--unicode=never", "--color=never"]).splitlines()[1:]
    svc = {}
    for l in sh(["snap", "services"]).splitlines()[1:]:
        f = l.split()
        if len(f) >= 3:
            svc.setdefault(f[0].split(".")[0], []).append({"service": f[0], "startup": f[1], "current": f[2]})
    for l in lines:
        f = l.split()
        if len(f) < 4:
            continue
        name, ver, notes = f[0], f[1], f[-1]
        if SNAP_SKIP.match(name) or notes in ("base", "core", "snapd"):
            continue
        conf = {}
        try:
            conf = json.loads(sh(["snap", "get", "-d", name]) or "{}")
        except Exception:
            pass
        flat = {}

        def walk(d, pre=""):
            for k, v in (d or {}).items():
                if isinstance(v, dict):
                    walk(v, pre + k + ".")
                else:
                    flat[pre + k] = v
        walk(conf)
        services = svc.get(name, [])
        running = any(x["current"] == "active" for x in services) if services else None
        pids = [int(x) for x in sh(["pgrep", "-f", f"/snap/{name}/"]).split()][:3]
        ports = sorted({p for pid in pids for p in pid_ports.get(pid, set())})
        use = proc_usage(pids[0]) if pids else {}
        items.append({
            "id": "snap:" + name, "kind": "snap", "section": "Snap apps", "group": "", "name": name,
            "version": f"{ver} ({f[3] if len(f) > 3 else ''})", "running": running,
            "status": ", ".join(f"{x['service'].split('.')[-1]} {x['current']}" for x in services) or "app (no background service)",
            "ports": ports, "cpu": f"{use['cpu']:.1f}%" if use else "", "mem": gbs(use.get("mem", 0)) if use else "",
            "autostart": any(x["startup"] == "enabled" for x in services) if services else None,
            "settings": {"Version": ver, "Channel": f[3] if len(f) > 3 else "", "Publisher": f[4] if len(f) > 4 else "",
                         "Services": [f"{x['service']}  startup={x['startup']}  now={x['current']}" for x in services],
                         "Config": {k: mask(k, str(v)) for k, v in flat.items()}},
            "editable": {k: str(v) for k, v in flat.items() if not SECRET.search(k)} if services else {}})
    # ---------- systemd units added by hand
    for f in sorted(glob.glob("/etc/systemd/system/*.service")):
        if os.path.islink(f):
            continue
        unit = os.path.basename(f)[:-8]
        sp = dict(l.split("=", 1) for l in sh(["systemctl", "show", unit, "-p",
                  "ActiveState,SubState,UnitFileState,MainPID,Description,ExecMainStartTimestamp,FragmentPath,User"]).splitlines() if "=" in l)
        pid = int(sp.get("MainPID", "0") or 0)
        use = proc_usage(pid) if pid else {}
        txt = ""
        try:
            txt = "\n".join(mask(l.split("=")[0], l) if "=" in l and SECRET.search(l.split("=")[0]) else l
                            for l in open(f).read().splitlines())
        except Exception:
            pass
        items.append({
            "id": "systemd:" + unit, "kind": "systemd", "section": "System services", "group": "",
            "name": unit, "version": sp.get("Description", ""), "running": sp.get("ActiveState") == "active",
            "status": f"{sp.get('ActiveState')} ({sp.get('SubState')})", "ports": sorted(pid_ports.get(pid, set())),
            "cpu": f"{use['cpu']:.1f}%" if use else "", "mem": gbs(use.get("mem", 0)) if use else "",
            "autostart": sp.get("UnitFileState") == "enabled", "self": unit == SELF_UNIT,
            "settings": {"Description": sp.get("Description", ""), "Runs as": sp.get("User") or "root",
                         "Started": sp.get("ExecMainStartTimestamp", ""), "PID": pid, "Unit file": f, "Unit file text": txt},
            "editable": {}})
    # ---------- Open WebUI tools & functions (read from its own database)
    if webui:
        code = ("import sqlite3,json;c=sqlite3.connect('/app/backend/data/webui.db');"
                "t=[dict(id=r[0],name=r[1],kind='tool',active=True) for r in c.execute('select id,name from tool')];"
                "f=[dict(id=r[0],name=r[1],kind=r[2],active=bool(r[3])) for r in c.execute('select id,name,type,is_active from function')];"
                "print(json.dumps(t+f))")
        try:
            for x in json.loads(sh(["docker", "exec", webui, "python3", "-c", code]) or "[]"):
                items.append({"id": f"owui:{x['kind']}:{x['id']}", "kind": "owui", "section": "Open WebUI tools & functions",
                              "group": "", "name": x["name"], "version": f"{x['kind']} · id {x['id']}", "running": x["active"],
                              "status": "enabled" if x["active"] else "disabled", "ports": [], "cpu": "", "mem": "",
                              "autostart": None, "settings": {"Manage": "Open WebUI → Workspace → " + ("Tools" if x["kind"] == "tool" else "Functions")},
                              "editable": {}, "link": f"{AI_URL}/workspace/{'tools' if x['kind'] == 'tool' else 'functions'}"})
        except Exception:
            LOG.warning("open webui tool list failed\n%s", traceback.format_exc())
    ADDONS["items"] = items
    ADDONS["at"] = time.strftime("%H:%M:%S")
    LOG.debug("add-ons scan: %d items", len(items))


def gbs(b):
    return f"{b / 1e9:.2f} GB" if b >= 1e9 else f"{b / 1e6:.0f} MB"


def open_folder(path):
    real = os.path.realpath(os.path.expanduser(path.replace("~", HOME, 1)))
    allowed = [KIWIX, SHELF, BACKUP, GUTEN, LOG_DIR, DATA, MEDIA, MAPS, BACKUPS] + OLLAMA_DIRS
    if not os.path.isdir(real) or not any(real == os.path.realpath(a) or real.startswith(os.path.realpath(a) + "/") for a in allowed):
        LOG.warning("refused open folder: %s", path)
        return "that folder isn't one the dashboard opens"
    try:
        import pwd
        pw = pwd.getpwnam(USER); rt = f"/run/user/{pw.pw_uid}"
        env = {"HOME": HOME, "USER": USER, "XDG_RUNTIME_DIR": rt, "DBUS_SESSION_BUS_ADDRESS": f"unix:path={rt}/bus",
               "DISPLAY": ":0", "PATH": "/usr/local/bin:/usr/bin:/bin"}
        for w in glob.glob(f"{rt}/wayland-*"):
            if not w.endswith(".lock"):
                env["WAYLAND_DISPLAY"] = os.path.basename(w); break
        target = real
        if not os.access(real, os.R_OK | os.X_OK):
            LOG.info("open folder: %s not readable by %s", real, USER)
        subprocess.Popen(["runuser", "-u", USER, "--", "env"] + [f"{k}={v}" for k, v in env.items()] + ["xdg-open", target],
                         stdout=subprocess.DEVNULL, stderr=open(f"{LOG_DIR}/open-folder.log", "a"), start_new_session=True)
        LOG.info("opened folder %s", target)
        return "opening " + target.replace(HOME, "~")
    except Exception as e:
        LOG.error("open folder failed\n%s", traceback.format_exc())
        return f"could not open: {e}"


def addon_action(aid, action, value=None):
    kind, _, name = aid.partition(":")
    valid = {i["id"]: i for i in ADDONS["items"]}
    if aid not in valid:
        return "unknown add-on"
    it = valid[aid]
    if not re.fullmatch(r"[A-Za-z0-9._@:-]+", name):
        return "bad name"
    if it.get("self") and action in ("stop", "autostart-off"):
        return "refusing to stop the dashboard from inside itself"
    cmd = None
    if kind == "docker":
        cmd = {"start": ["docker", "start", name], "stop": ["docker", "stop", name], "restart": ["docker", "restart", name],
               "autostart-on": ["docker", "update", "--restart", "unless-stopped", name],
               "autostart-off": ["docker", "update", "--restart", "no", name]}.get(action)
    elif kind == "snap":
        cmd = {"start": ["snap", "start", name], "stop": ["snap", "stop", name], "restart": ["snap", "restart", name],
               "autostart-on": ["snap", "start", "--enable", name], "autostart-off": ["snap", "stop", "--disable", name]}.get(action)
        if action == "set" and isinstance(value, dict):
            k, v = str(value.get("key", "")), str(value.get("value", ""))
            if k not in it.get("editable", {}) or not re.fullmatch(r"[A-Za-z0-9._-]+", k) or "\n" in v:
                return "that setting can't be edited here"
            cmd = ["snap", "set", name, f"{k}={v}"]
    elif kind == "systemd":
        cmd = {"start": ["systemctl", "start", name], "stop": ["systemctl", "stop", name], "restart": ["systemctl", "restart", name],
               "autostart-on": ["systemctl", "enable", name], "autostart-off": ["systemctl", "disable", name]}.get(action)
    if not cmd:
        return "not supported for this item"
    if it.get("self") and action == "restart":
        LOG.info("ADDON self-restart requested")
        subprocess.Popen(["bash", "-c", f"sleep 1; systemctl restart {name}"], start_new_session=True)
        return "dashboard restarting — page reconnects in a few seconds"
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    LOG.info("ADDON %s %s -> exit %s\nstdout: %s\nstderr: %s", aid, cmd, r.returncode, r.stdout[-2000:], r.stderr[-2000:])
    try:
        addons_once()
    except Exception:
        LOG.error("add-on rescan failed\n%s", traceback.format_exc())
    return ("done: " if r.returncode == 0 else f"FAILED (exit {r.returncode}): ") + (r.stderr or r.stdout).strip()[-300:]


# ---------------------------------------------------------------- nerd data (System tab)
NERD = {"procs": [], "temps": [], "freq": [], "disk": {}, "smart": {}, "sys": {}, "lat": [], "backup": {}, "tempt": [], "temph": []}
_PREV = {"cpu": {}, "t": 0, "disk": None, "stat": None}
CID_NAME = {}
GROUPS = [(re.compile(r"(?i)^(chrome|chromium|chrome_crashpad|google-chrome|nacl_helper)"), "Chrome"),
          (re.compile(r"(?i)^(firefox|web content|isolated web|webextensions|rdd process|socket process|privileged cont|utility process)"), "Firefox"),
          (re.compile(r"(?i)^(ollama|llama-server|ollama_llama_server)"), "Ollama"),
          (re.compile(r"(?i)^(code|code-oss|electron)"), "VS Code / Electron"),
          (re.compile(r"(?i)^(brave)"), "Brave"), (re.compile(r"(?i)^(opera)"), "Opera"), (re.compile(r"(?i)^(msedge)"), "Edge"),
          (re.compile(r"(?i)^(gnome-shell|mutter|xwayland|xorg)"), "Desktop (GNOME)"),
          (re.compile(r"(?i)^(nautilus|tracker)"), "Files / search index"),
          (re.compile(r"(?i)^(dockerd|containerd|containerd-shim|docker-proxy)"), "Docker engine"),
          (re.compile(r"(?i)^(snapd|snap)"), "snapd"), (re.compile(r"(?i)^(aria2c)"), "aria2 downloads"),
          (re.compile(r"(?i)^(systemd|journald|systemd-.*)"), "systemd")]


def group_of(pid, comm, cmd):
    try:
        cg = open(f"/proc/{pid}/cgroup").read()
        c = re.search(r"([0-9a-f]{64})", cg)
        if c and c.group(1) in CID_NAME:
            return "🐳 " + CID_NAME[c.group(1)]
    except Exception:
        pass
    if "monolith-dashboard" in cmd:
        return "MONOLITH dashboard"
    if "monolith" in cmd and "agent" in cmd:
        return "MONOLITH Files Agent"
    for rx, name in GROUPS:
        if rx.match(comm):
            return name
    if comm in ("python3", "python", "bash", "sh", "node"):
        base = os.path.basename(cmd.split()[1]) if len(cmd.split()) > 1 else comm
        return f"{comm}: {base[:28]}"
    return comm


def nerd_procs():
    now = time.time(); hz = os.sysconf("SC_CLK_TCK"); dt = now - _PREV["t"] if _PREV["t"] else 0
    groups = {}; seen = {}
    for pd in glob.glob("/proc/[0-9]*"):
        pid = int(pd[6:])
        try:
            st = open(pd + "/stat").read(); r = st.rfind(")"); comm = st[st.find("(") + 1:r]; f = st[r + 2:].split()
            cpu_t = (int(f[11]) + int(f[12])) / hz
            cmd = open(pd + "/cmdline", "rb").read().replace(b"\0", b" ").decode("utf-8", "replace").strip() or comm
            pss = 0
            try:
                for l in open(pd + "/smaps_rollup"):
                    if l.startswith("Pss:"):
                        pss = int(l.split()[1]) * 1024; break
            except Exception:
                pss = int(open(pd + "/statm").read().split()[1]) * 4096
            g = group_of(pid, comm, cmd)
            prev = _PREV["cpu"].get(pid); seen[pid] = cpu_t
            cpu = 100 * (cpu_t - prev) / dt if prev is not None and dt > 0 else 0
            e = groups.setdefault(g, {"name": g, "mem": 0, "cpu": 0.0, "n": 0})
            e["mem"] += pss; e["cpu"] += max(0, cpu); e["n"] += 1
        except Exception:
            continue
    _PREV["cpu"] = seen; _PREV["t"] = now
    NERD["procs"] = sorted(groups.values(), key=lambda x: -x["mem"])[:14]
    NERD["sys"]["procs"] = len(seen)


def nerd_temps():
    out = []
    for hw in glob.glob("/sys/class/hwmon/hwmon*"):
        try:
            chip = open(hw + "/name").read().strip()
        except Exception:
            continue
        for ti in sorted(glob.glob(hw + "/temp*_input")):
            try:
                v = int(open(ti).read()) / 1000
                lab = ti.replace("_input", "_label")
                label = open(lab).read().strip() if os.path.exists(lab) else os.path.basename(ti).replace("_input", "")
                crit = None
                for k in ("_crit", "_max"):
                    fp = ti.replace("_input", k)
                    if os.path.exists(fp):
                        crit = int(open(fp).read()) / 1000; break
                if -40 < v < 150:
                    out.append({"chip": chip, "label": label, "c": round(v, 1), "crit": crit})
            except Exception:
                pass
    g = GPU_NOW
    if g and time.time() - g.get("t", 0) < 5:
        out.append({"chip": "nvidia", "label": "GPU", "c": g.get("temp", 0), "crit": 93})
    NERD["temps"] = out
    pk = next((t["c"] for t in out if t["chip"] == "coretemp" and "Package" in t["label"]), None) or \
        next((t["c"] for t in out if t["chip"] in ("k10temp", "zenpower")), None)
    if pk is not None:
        NERD["temph"].append(pk); NERD["tempt"].append(round(time.time(), 2))
        del NERD["temph"][:-150]; del NERD["tempt"][:-150]


def nerd_sys():
    fr = [float(l.split(":")[1]) for l in open("/proc/cpuinfo") if l.startswith("cpu MHz")]
    NERD["freq"] = [round(x) for x in fr]
    stat = {l.split()[0]: int(l.split()[1]) for l in open("/proc/stat") if l.split()[0] in ("ctxt", "intr", "processes", "procs_running", "procs_blocked")}
    now = time.time(); s = NERD["sys"]
    if _PREV["stat"]:
        pst, pt = _PREV["stat"]; d = now - pt
        s["ctxt_s"] = round((stat["ctxt"] - pst["ctxt"]) / d); s["intr_s"] = round((stat["intr"] - pst["intr"]) / d)
        s["forks_s"] = round((stat["processes"] - pst["processes"]) / d, 1)
    _PREV["stat"] = (stat, now)
    s["running"] = stat.get("procs_running"); s["blocked"] = stat.get("procs_blocked")
    s["load"] = open("/proc/loadavg").read().split()[:3]
    s["threads"] = int(open("/proc/loadavg").read().split()[3].split("/")[1])
    s["uptime"] = float(open("/proc/uptime").read().split()[0])
    try:
        est = sum(1 for fn in ("/proc/net/tcp", "/proc/net/tcp6") for l in open(fn).readlines()[1:] if l.split()[3] == "01")
        lis = sum(1 for fn in ("/proc/net/tcp", "/proc/net/tcp6") for l in open(fn).readlines()[1:] if l.split()[3] == "0A")
        s["tcp_est"], s["tcp_listen"] = est, lis
    except Exception:
        pass
    s["entropy"] = int(open("/proc/sys/kernel/random/entropy_avail").read()) if os.path.exists("/proc/sys/kernel/random/entropy_avail") else None
    s["fds"] = int(open("/proc/sys/fs/file-nr").read().split()[0])
    # disks
    cur = {}
    for l in open("/proc/diskstats"):
        f = l.split()
        if re.fullmatch(r"(nvme\d+n\d+|sd[a-z]+|vd[a-z]+)", f[2]):
            cur[f[2]] = (int(f[5]), int(f[9]), int(f[12]))
    if _PREV["disk"]:
        pc, pt = _PREV["disk"]; d = now - pt; disk = {}
        for k, (rs, ws, io) in cur.items():
            if k in pc:
                prs, pws, pio = pc[k]
                disk[k] = {"read": (rs - prs) * 512 / d, "write": (ws - pws) * 512 / d, "busy": min(100, (io - pio) / (d * 10))}
        NERD["disk"] = disk
    _PREV["disk"] = (cur, now)


def nerd_slow():
    # NVMe health
    sm = {}
    for dev in sorted(glob.glob("/dev/nvme[0-9]"))[:2]:
        j = None
        try:
            j = json.loads(sh(["smartctl", "-j", "-a", dev], 20) or "{}")
            h = j.get("nvme_smart_health_information_log") or {}
            if h:
                sm[dev] = {"model": j.get("model_name", ""), "wear": h.get("percentage_used"), "temp": h.get("temperature"),
                           "written_tb": round(h.get("data_units_written", 0) * 512000 / 1e12, 2), "read_tb": round(h.get("data_units_read", 0) * 512000 / 1e12, 2),
                           "hours": h.get("power_on_hours"), "unsafe": h.get("unsafe_shutdowns"), "errors": h.get("media_errors"),
                           "spare": h.get("available_spare"), "ok": (j.get("smart_status") or {}).get("passed")}
                continue
        except Exception:
            pass
        try:
            h = json.loads(sh(["nvme", "smart-log", dev, "-o", "json"], 20) or "{}")
            if h:
                sm[dev] = {"model": "", "wear": h.get("percent_used"), "temp": round(h.get("temperature", 273) - 273), "written_tb": round(h.get("data_units_written", 0) * 512000 / 1e12, 2),
                           "read_tb": round(h.get("data_units_read", 0) * 512000 / 1e12, 2), "hours": h.get("power_on_hours"), "unsafe": h.get("unsafe_shutdowns"),
                           "errors": h.get("media_errors"), "spare": h.get("avail_spare"), "ok": None}
        except Exception:
            pass
    if not sm:
        sm["none"] = {"note": "install smartmontools for drive health:  sudo apt install smartmontools"}
    NERD["smart"] = sm
    pass   # backups are checked by their own 15-minute loop (timeshift --list mounts the drive briefly)


TS_LAST = {}
TS_RAW = {"text": ""}


def timeshift_status():
    """Ask Timeshift directly. It mounts the backup drive only while it works, so a 'mounted?' check is wrong."""
    out = ""
    for cmd in (["timeshift", "--list", "--scripted"], ["timeshift", "--list"]):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                               env={**os.environ, "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root"})
            out = (r.stdout or "") + "\n" + (r.stderr or "")        # timeshift prints part of its listing on stderr
            if re.search(r"Device\s*:|snapshots?,", out):
                break
        except FileNotFoundError:
            out = "timeshift is not installed"; break
        except Exception as e:
            out = f"timeshift failed: {e}"
    TS_RAW["text"] = out[-3000:]
    if not re.search(r"Device\s*:|snapshots?,", out):
        LOG.warning("timeshift --list gave nothing usable:\n%s", out[-1500:])
        return None
    info = {"device": None, "mode": None, "status": None, "snapshots": [], "free_gb": None}
    for l in out.splitlines():
        m = re.match(r"^\s*(Device|Mode|Status|Path)\s*:\s*(.+)$", l)
        if m:
            info[m.group(1).lower()] = m.group(2).strip()
        m = re.search(r"(\d+)\s+snapshots?,\s*([\d.]+)\s*(GB|TB|MB)\s+free", l)
        if m:
            v = float(m.group(2)); info["free_gb"] = round(v * (1000 if m.group(3) == "TB" else 0.001 if m.group(3) == "MB" else 1), 1)
        m = re.search(r"(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})\s*([ODWMHB]*)\s*(.*)$", l)
        if m:
            try:
                t = time.mktime(time.strptime(m.group(1), "%Y-%m-%d_%H-%M-%S"))
            except Exception:
                t = None
            info["snapshots"].append({"name": m.group(1), "time": t, "tags": m.group(2), "desc": m.group(3).strip()})
    if info["device"]:
        try:
            dev = info["device"].split()[0]
            size = int(sh(["lsblk", "-bno", "SIZE", dev]).split()[0])
            info["total_gb"] = round(size / 1e9, 1)
        except Exception:
            info["total_gb"] = None
    return info


TS_CONF = "/etc/timeshift/timeshift.json"
TS_MNT = "/run/monolith-backup-check"


def _mount_of(dev_real):
    try:
        for l in open("/proc/mounts"):
            f = l.split()
            if os.path.realpath(f[0]) == dev_real:
                return f[1].replace("\\040", " ")
    except Exception:
        pass
    return None


def timeshift_disk():
    """Ground truth: read Timeshift's config, find its backup drive by UUID, and count the snapshot folders on it."""
    try:
        conf = json.load(open(TS_CONF))
    except Exception as e:
        return {"err": f"no Timeshift config ({e})"}
    uuid = conf.get("backup_device_uuid") or ""
    if not uuid:
        return {"err": "Timeshift has no backup drive set"}
    dev = f"/dev/disk/by-uuid/{uuid}"
    if not os.path.exists(dev):
        return {"device": None, "uuid": uuid, "err": "backup drive not connected", "connected": False}
    real = os.path.realpath(dev)
    mp = _mount_of(real); mounted_here = False
    try:
        if not mp:
            os.makedirs(TS_MNT, exist_ok=True)
            r = subprocess.run(["mount", "-o", "ro", real, TS_MNT], capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                return {"device": real, "uuid": uuid, "connected": True, "err": "could not mount read-only: " + r.stderr.strip()[:200]}
            mp = TS_MNT; mounted_here = True
        snaps = []
        base = os.path.join(mp, "timeshift", "snapshots")
        for d in sorted(glob.glob(os.path.join(base, "*"))):
            name = os.path.basename(d)
            if not re.match(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$", name):
                continue
            info = {}
            try:
                info = json.load(open(os.path.join(d, "info.json")))
            except Exception:
                pass
            try:
                t = float(info.get("created")) if str(info.get("created", "")).isdigit() else time.mktime(time.strptime(name, "%Y-%m-%d_%H-%M-%S"))
            except Exception:
                t = None
            snaps.append({"name": name, "time": t, "tags": "".join(x[:1].upper() for x in str(info.get("tags", "")).split()) or "",
                          "desc": info.get("comments", "")})
        st = os.statvfs(mp)
        return {"device": real, "uuid": uuid, "connected": True, "snapshots": snaps, "mode": "BTRFS" if conf.get("btrfs_mode") == "true" else "RSYNC",
                "status": "OK", "free_gb": round(st.f_bavail * st.f_frsize / 1e9, 1), "total_gb": round(st.f_blocks * st.f_frsize / 1e9, 1),
                "schedule": {k.replace("schedule_", ""): conf.get(k.replace("schedule_", "count_"), True) for k in
                             ("schedule_monthly", "schedule_weekly", "schedule_daily", "schedule_hourly", "schedule_boot") if conf.get(k) == "true"}}
    except Exception as e:
        LOG.warning("timeshift disk read failed\n%s", traceback.format_exc())
        return {"device": real, "uuid": uuid, "connected": True, "err": str(e)}
    finally:
        if mounted_here:
            subprocess.run(["umount", TS_MNT], capture_output=True, timeout=60)


def backup_once():
    old = {}
    try:
        old = json.load(open(f"{BACKUPS}/backup-status.json"))
    except Exception:
        pass
    ts = timeshift_disk()
    src = "read from the backup drive"
    if ts.get("err") and ts.get("connected") is not False:
        LOG.info("backup drive read: %s — falling back to timeshift --list", ts["err"])
        alt = timeshift_status() or {}
        if alt.get("snapshots"):
            ts = alt; src = "timeshift --list"
    if ts.get("snapshots") is not None or ts.get("connected") is False:
        TS_LAST.clear(); TS_LAST.update(ts)
    ts = TS_LAST or ts or {}
    running_now = running("timeshift")
    snaps = ts.get("snapshots") or []
    newest = max([x["time"] for x in snaps if x.get("time")] or [0]) or None
    # brain dumps: trust real files on disk
    dumps = []
    for pat in ("monolith/backups/**/*.sql*", "monolith/backups/**/*dump*", "monolith/backups/**/*.gz"):
        for f in glob.glob(f"{HOME}/{pat}", recursive=True):
            if os.path.isfile(f) and f not in [d["path"] for d in dumps]:
                dumps.append({"path": f, "file": os.path.basename(f), "time": os.path.getmtime(f), "size": os.path.getsize(f)})
    dumps.sort(key=lambda d: d["time"])
    nd = dumps[-1]["time"] if dumps else None
    drive = None
    if ts.get("free_gb") is not None:
        tot = ts.get("total_gb")
        drive = {"device": ts.get("device"), "free_gb": ts["free_gb"], "total_gb": tot,
                 "used_gb": round(tot - ts["free_gb"], 1) if tot else None}
    NERD["backup"] = {"ok": True, "source": src, "generated_at": time.time(), "drive_mounted": bool(ts.get("device")) and ts.get("connected") is not False,
                      "drive": drive, "snap_count": len(snaps), "newest_snap": newest, "newest_name": snaps[-1]["name"] if snaps else "",
                      "schedule": ts.get("schedule") or old.get("schedule"), "timeshift_running": running_now, "err": ts.get("err"), "dump_count": len(dumps), "newest_dump": nd,
                      "ts_status": ts.get("status"), "mode": ts.get("mode"), "ts_raw": TS_RAW["text"][-600:] if not snaps else ""}
    # write a correct status file in the same format MONOLITH's backup tool reads
    live = dict(old)
    live.update({"generated_at": int(time.time()), "drive_mounted": bool(ts.get("device")) and ts.get("connected") is not False, "drive": drive,
                 "snapshots": [{"name": x["name"], "time": x["time"], "tags": x["tags"]} for x in snaps],
                 "timeshift_running": running_now, "source": "MONOLITH dashboard (timeshift --list)",
                 "brain_dumps": [{"file": d["file"], "time": d["time"], "size_mb": round(d["size"] / 1e6, 1)} for d in dumps[-10:]] or old.get("brain_dumps")})
    try:
        os.makedirs(BACKUPS, exist_ok=True)
        fp = f"{BACKUPS}/backup-status-live.json"
        save_json(fp, live, indent=1); give_to_user(fp)
    except Exception:
        LOG.error("write live backup status failed\n%s", traceback.format_exc())


def tcp_ms(host, port):
    t = time.time()
    try:
        s2 = socket.create_connection((host, port), timeout=2); s2.close()
        return round((time.time() - t) * 1000, 1)
    except Exception:
        return None


def nerd_lat():
    NERD["lat"].append({"t": round(time.time(), 1), "cf": tcp_ms("1.1.1.1", 443), "g": tcp_ms("8.8.8.8", 53), "kx": tcp_ms("download.kiwix.org", 443)})
    del NERD["lat"][:-120]


def nerd_fast():
    nerd_sys(); nerd_temps()
    try:
        ps = json.load(urllib.request.urlopen(f"{OLLAMA}/api/ps", timeout=2))
        owners = [{"name": m["name"], "vram": m["size_vram"]} for m in ps.get("models", []) if m.get("size_vram")]
    except Exception:
        owners = []
    with GRAPH_LOCK:
        GRAPH["vram_owners"] = owners


# ---------------------------------------------------------------- library categories (9 tiles)
CATS = [
    {"id": "ref", "icon": "📚", "name": "Reference", "target": 80e9, "unit": "bytes",
     "rx": r"^(wikipedia(?!_en_medicine)|wiktionary|wikibooks|wikiversity|wikiquote|wikisource|wikinews|wikivoyage|vikidia|devdocs|archlinux|unix\.|askubuntu|superuser|ted_|phet|libretexts(?!.*biz)|openstax|khan|crashcourse|theworldfactbook|physics\.|chemistry\.|math\.|mathoverflow|security\.|dba\.|stats\.|astronomy\.|earthscience\.|biology\.stack)"},
    {"id": "build", "icon": "🔧", "name": "Repair & Build", "target": 20e9, "unit": "bytes",
     "rx": r"(ifixit|appropedia|cd3wd|lowtech|restarters|diy\.|woodworking|3dprinting|arduino|raspberrypi|robotics|electronics|engineering|crafts|bicycles|homebrew|mechanics|ham\.|amateur)"},
    {"id": "med", "icon": "🩺", "name": "Medical", "target": 5e9, "unit": "bytes",
     "rx": r"(medicine|wikem|medlineplus|health|nhs|who_|first.?aid|fas-military|military-medicine|mdwiki|biology|psychology)"},
    {"id": "surv", "icon": "🌾", "name": "Survival & Farm", "target": 240e9, "unit": "bytes",
     "rx": r"(survivor|energypedia|sustainab|gardening|cooking|outdoors|permaculture|farm|homestead|water|zimit_survival|post.?apoc|post-disaster|food-preparation|knots|zimgit-)"},
    {"id": "money", "icon": "💰", "name": "Money & Biz", "target": 5e9, "unit": "bytes",
     "rx": r"(money\.|economics|personal.?finance|libretexts.*biz|accounting|business|law\.|quant)"},
    {"id": "books", "icon": "📖", "name": "Books & Fiction", "target": 1100, "unit": "books",
     "rx": r"(gutenberg|scifi|literature|scifi\.|writing\.|poetry)"},
    {"id": "movies", "icon": "🎬", "name": "Movies & TV", "target": 100, "unit": "titles", "folder": f"{MEDIA}/movies",
     "ext": r"\.(mkv|mp4|avi|m4v|webm|mov)$"},
    {"id": "kids", "icon": "📺", "name": "Cartoons & Kids", "target": 100, "unit": "titles", "folder": f"{MEDIA}/cartoons",
     "ext": r"\.(mkv|mp4|avi|m4v|webm|mov)$"},
    {"id": "maps", "icon": "🗺", "name": "Maps", "target": 3, "unit": "maps", "folder": MAPS,
     "ext": r"\.(pmtiles|mbtiles|osm\.pbf|map|kmz|obf|zim)$"},
    {"id": "audio", "icon": "🎧", "name": "Audio & Radio", "target": 100, "unit": "files", "folder": f"{MEDIA}/audio",
     "ext": r"\.(mp3|m4b|m4a|ogg|opus|flac|zip)$"},
    {"id": "games", "icon": "🎮", "name": "Games", "target": 1, "unit": "games", "apt": True},
    {"id": "rescue", "icon": "🧰", "name": "Rescue Kit", "target": 1, "unit": "tools", "kit": True},
]

# ---- 🎮 Games: free + legal only (open source, or released as freeware by their makers), from Ubuntu's own repos
GAMES_FEATURED = [
    {"id": "nethack", "pkgs": ["nethack-console"], "title": "NetHack", "genre": "roguelike", "run": "nethack", "desc": "The legendary dungeon crawl (1987–today). Find the Amulet of Yendor."},
    {"id": "slashem", "pkgs": ["slashem"], "title": "Slash'EM", "genre": "roguelike", "run": "slashem", "desc": "NetHack with extra classes, monsters and dungeons."},
    {"id": "rogue", "pkgs": ["bsdgames-nonfree"], "title": "Rogue (1980)", "genre": "roguelike", "run": "rogue", "desc": "The original that named the genre."},
    {"id": "angband", "pkgs": ["angband"], "title": "Angband", "genre": "roguelike", "run": "angband", "desc": "Tolkien-themed deep dive to defeat Morgoth."},
    {"id": "moria", "pkgs": ["moria"], "title": "Moria", "genre": "roguelike", "run": "moria", "desc": "1983 classic, ancestor of Angband."},
    {"id": "crawl", "pkgs": ["crawl"], "title": "Dungeon Crawl Stone Soup", "genre": "roguelike", "run": "crawl", "desc": "The most polished modern roguelike."},
    {"id": "cataclysm", "pkgs": ["cataclysm-dda-curses"], "title": "Cataclysm: Dark Days Ahead", "genre": "survival", "run": "cataclysm", "desc": "Post-apocalyptic survival sandbox."},
    {"id": "bsd", "pkgs": ["bsdgames"], "title": "BSD classics (40+ games)", "genre": "classic", "run": "adventure · hangman · tetris-bsd · worm · trek", "desc": "Colossal Cave Adventure, Hangman, Tetris, Star Trek, Worm and more from 1970s Unix."},
    {"id": "sky", "pkgs": ["beneath-a-steel-sky"], "title": "Beneath a Steel Sky", "genre": "adventure", "run": "apps menu (ScummVM)", "desc": "1994 cyberpunk point-and-click — released free by Revolution."},
    {"id": "fotaq", "pkgs": ["flight-of-the-amazon-queen"], "title": "Flight of the Amazon Queen", "genre": "adventure", "run": "apps menu (ScummVM)", "desc": "1995 jungle adventure — released free by its makers."},
    {"id": "lure", "pkgs": ["lure-of-the-temptress"], "title": "Lure of the Temptress", "genre": "adventure", "run": "apps menu (ScummVM)", "desc": "1992 fantasy adventure — released free."},
    {"id": "drascula", "pkgs": ["drascula"], "title": "Drascula: The Vampire Strikes Back", "genre": "adventure", "run": "apps menu (ScummVM)", "desc": "1996 comedy vampire adventure — released free."},
    {"id": "doom", "pkgs": ["freedoom", "chocolate-doom"], "title": "Freedoom (Doom engine)", "genre": "shooter", "run": "chocolate-doom -iwad freedoom1.wad", "desc": "Free levels/art for the original Doom engine."},
    {"id": "tyrian", "pkgs": ["opentyrian"], "title": "OpenTyrian", "genre": "shooter", "run": "opentyrian", "desc": "1995 vertical shoot-'em-up (Tyrian 2.1 was released as freeware)."},
    {"id": "openttd", "pkgs": ["openttd", "openttd-opengfx"], "title": "OpenTTD (Transport Tycoon)", "genre": "strategy", "run": "openttd", "desc": "Build a transport empire. Free graphics included."},
    {"id": "freeciv", "pkgs": ["freeciv-client-gtk3", "freeciv-server"], "title": "Freeciv (Civilization)", "genre": "strategy", "run": "freeciv-gtk3", "desc": "Build a civilization from the stone age."},
    {"id": "pacman", "pkgs": ["pacman4console"], "title": "Pac-Man (terminal)", "genre": "arcade", "run": "pacman4console", "desc": "Pac-Man in your terminal."},
    {"id": "invaders", "pkgs": ["ninvaders"], "title": "Space Invaders (terminal)", "genre": "arcade", "run": "ninvaders", "desc": "Invaders in your terminal."},
    {"id": "bastet", "pkgs": ["bastet"], "title": "Bastet (evil Tetris)", "genre": "arcade", "run": "bastet", "desc": "Tetris that gives you the worst piece."},
    {"id": "nsnake", "pkgs": ["nsnake"], "title": "nSnake", "genre": "arcade", "run": "nsnake", "desc": "Classic snake."},
    {"id": "moonbuggy", "pkgs": ["moon-buggy"], "title": "Moon Buggy", "genre": "arcade", "run": "moon-buggy", "desc": "Jump the craters on the moon."},
    {"id": "lbreakout", "pkgs": ["lbreakout2"], "title": "LBreakout2", "genre": "arcade", "run": "lbreakout2", "desc": "Breakout/Arkanoid."},
    {"id": "ltris", "pkgs": ["ltris"], "title": "LTris", "genre": "arcade", "run": "ltris", "desc": "Tetris with graphics."},
    {"id": "greed", "pkgs": ["greed"], "title": "Greed", "genre": "puzzle", "run": "greed", "desc": "Eat numbers, don't trap yourself."},
    {"id": "sweep", "pkgs": ["freesweep"], "title": "Freesweep (Minesweeper)", "genre": "puzzle", "run": "freesweep", "desc": "Minesweeper in the terminal."},
    {"id": "kitten", "pkgs": ["robotfindskitten"], "title": "robotfindskitten", "genre": "puzzle", "run": "robotfindskitten", "desc": "A Zen simulation. You are robot. Find kitten."},
    {"id": "frotz", "pkgs": ["frotz"], "title": "Frotz (text adventures)", "genre": "adventure", "run": "frotz <story file>", "desc": "Plays Infocom-style interactive fiction (free stories at ifarchive.org)."},
    {"id": "chess", "pkgs": ["gnuchess"], "title": "GNU Chess", "genre": "board", "run": "gnuchess", "desc": "Strong chess engine for the terminal."},
    {"id": "dosbox", "pkgs": ["dosbox"], "title": "DOSBox", "genre": "emulator", "run": "dosbox", "desc": "Runs any DOS game you own or that was released free."},
]
GAMEJOB = {"queue": [], "cur": None, "pct": 0, "msg": ""}
GAME_FAIL = {}
_GSTAT = {"at": 0, "installed": set()}
_GCAT = {"at": 0, "list": [], "by": {}}
GAME_LOG = f"{LOG_DIR}/games-install.log"
_G_SKIP = re.compile(r"(^lib|-(data|common|dbg|dbgsym|dev|doc|music|sounds?|sfx|gfx|graphics|extras?|l10n|lang|levels|maps|themes?|fonts|textures|tools|core|ai|html|perl|python|tcl)$)")
_G_GENRE = [("roguelike", r"roguelike|rogue-like|dungeon"), ("emulator", r"emulat"), ("chess", r"\bchess"), ("cards", r"\bcard|solitaire|poker|patience"),
            ("board", r"board game|\bgo game|checkers|draughts|backgammon|mahjong|reversi|othello|sudoku"), ("shooter", r"shoot|\bfps\b|first.person"),
            ("strategy", r"strateg|tactic|civiliz|empire|war\b|wargame|tycoon"), ("racing", r"racing|\bkart|\bcar\b"), ("platform", r"platform|jump"),
            ("puzzle", r"puzzle|logic|tetris|sokoban|block"), ("adventure", r"adventure|interactive fiction|point.and.click"), ("rpg", r"\brpg|role.playing"),
            ("simulation", r"simulat|flight|sandbox"), ("arcade", r"arcade|invaders|asteroid|pac.?man|breakout|snake"), ("educational", r"educat|learn|kids|children|typing")]


def games_catalog():
    """EVERY game in the PC's own apt repos (Ubuntu universe+multiverse 'games'), hand-picked classics first."""
    if _GCAT["list"] and time.time() - _GCAT["at"] < 12 * 3600:
        return _GCAT["list"]
    feat = [dict(g, id=g["pkgs"][0], featured=True) for g in GAMES_FEATURED]
    seen = {p for g in feat for p in g["pkgs"][:1]}
    out = []
    try:
        dump = subprocess.run(["apt-cache", "dumpavail"], capture_output=True, text=True, timeout=180).stdout
    except Exception as e:
        LOG.warning("games catalog: apt-cache dumpavail failed: %s", e); dump = ""
    sizes = {}
    for rec in dump.split("\n\n"):
        d = {}; desc = []
        for l in rec.splitlines():
            if l.startswith((" ", "\t")):
                if "Description" in d and len(desc) < 3 and l.strip() != ".":
                    desc.append(l.strip())
                continue
            if ":" in l:
                k, v = l.split(":", 1); d[k] = v.strip()
        pk = d.get("Package")
        if not pk:
            continue
        sizes[pk] = int(d.get("Installed-Size") or 0) * 1024
        if not d.get("Section", "").endswith("games") or pk in seen or _G_SKIP.search(pk):
            continue
        short = d.get("Description", ""); low = (short + " " + " ".join(desc)).lower()
        if "transitional" in low or "dummy package" in low or not re.fullmatch(r"[a-z0-9][a-z0-9+.\-]+", pk):
            continue
        seen.add(pk)
        genre = next((gname for gname, rx in _G_GENRE if re.search(rx, low)), "game")
        needs = bool(re.search(r"(requires?|needs?|you must (own|have)).{0,60}(data|wad|original|commercial|retail|cd-?rom|licen[cs]ed|proprietary)", low))
        out.append({"id": pk, "pkgs": [pk], "title": pk, "genre": genre, "run": "", "desc": (short[:1].upper() + short[1:]) + (" — " + " ".join(desc)[:160] if desc else ""),
                    "multiverse": d.get("Section", "").startswith("multiverse"), "needs_data": needs, "featured": False})
    out.sort(key=lambda g: g["id"])
    for g in feat:
        g["size"] = sum(sizes.get(p, 0) for p in g["pkgs"])
    for g in out:
        g["size"] = sizes.get(g["id"], 0)
    _GCAT.update(list=feat + out, by={g["id"]: g for g in feat + out}, at=time.time())
    LOG.info("games catalog: %d featured + %d more from apt", len(feat), len(out))
    return _GCAT["list"]


def game_status(force=False):
    if not force and time.time() - _GSTAT["at"] < 10:
        return _GSTAT
    out = subprocess.run(["dpkg-query", "-W", "-f=${Package} ${Status}\\n"], capture_output=True, text=True).stdout
    _GSTAT["installed"] = {l.split()[0] for l in out.splitlines() if l.endswith("install ok installed")}
    _GSTAT["at"] = time.time()
    return _GSTAT


def game_have(g):
    inst = game_status()["installed"]
    return all(p in inst for p in g["pkgs"])


_RUN = {}


def game_run(g):
    """What to type to play it: the game's own program in /usr/games (or /usr/bin), read from the installed package."""
    if g.get("run"):
        return g["run"]
    if g["id"] in _RUN:
        return _RUN[g["id"]]
    try:
        files = subprocess.run(["dpkg", "-L", g["pkgs"][0]], capture_output=True, text=True, timeout=10).stdout.splitlines()
        bins = [f for f in files if re.match(r"^/usr/(games|bin)/[^/]+$", f) and os.path.isfile(f)]
        desk = [f for f in files if f.endswith(".desktop")]
        r = " · ".join(os.path.basename(b) for b in bins[:3]) or ("apps menu" if desk else "see dpkg -L " + g["pkgs"][0])
    except Exception:
        r = "apps menu"
    _RUN[g["id"]] = r
    return r


def games_view():
    cat = games_catalog(); view = {"have": [], "downloading": [], "available": []}
    for g in cat:
        card = {"gid": g["id"], "file": g["title"], "title": g["title"], "genre": g["genre"], "summary": g["desc"], "size": g.get("size", 0),
                "featured": g.get("featured"), "multiverse": g.get("multiverse"), "needs_data": g.get("needs_data"), "run": g.get("run", "")}
        if game_have(g):
            view["have"].append({**card, "run": game_run(g), "date": g["genre"]})
        elif GAMEJOB["cur"] == g["id"]:
            view["downloading"].append({**card, "game": True, "active": True, "pct": GAMEJOB["pct"], "msg": GAMEJOB["msg"]})
        elif g["id"] in GAMEJOB["queue"]:
            view["downloading"].append({**card, "queued": True, "done": 0, "total": 0})
        else:
            if g["id"] in GAME_FAIL:
                view["downloading"].append({**card, "failed": True, "why": (GAME_FAIL[g["id"]]["tail"].splitlines() or [""])[-1][:200]})
            view["available"].append(card)
    view["featured_n"] = len(GAMES_FEATURED)
    view["pack"] = {k: PACK[k] for k in ("state", "msg", "bytes", "games", "at")}
    view["pack"]["queue"] = len(GAMEJOB["queue"]) + (1 if GAMEJOB["cur"] else 0)
    view["pack"]["top"] = [" ".join(it["pkgs"]) for it in PACK["plan"] if it["tier"] == "top"][:50]
    view["pack"]["tiers"] = {t: sum(1 for it in PACK["plan"] if it["tier"] == t) for t in ("top", "next", "popular")}
    return view


# ---- 🏆 TOP PACK: Claude's 50 best picks, then the next-best, then Debian's most-installed games — until 25 GB
TOP_PICKS = [x.split() for x in "nethack-console,crawl-tiles,angband,cataclysm-dda-sdl,0ad,wesnoth,openttd openttd-opengfx,freeciv-client-gtk3 freeciv-server,supertuxkart,supertux,warzone2100,widelands,hedgewars,minetest,frozen-bubble,pingus,neverball,teeworlds,freedoom chocolate-doom,opentyrian,chromium-bsu,beneath-a-steel-sky,flight-of-the-amazon-queen,lure-of-the-temptress,drascula,bsdgames,bsdgames-nonfree,lincity-ng,simutrans,freecol,7kaa,endless-sky,extremetuxracer,armagetronad,xmoto,trigger-rally,hyperrogue,sgt-puzzles,aisleriot,gnome-chess stockfish,gnubg,enigma,rocksndiamonds,kobodeluxe,blobwars,edgar,redeclipse,dosbox-x,slashem,moria".split(",")]
NEXT_PICKS = [x.split() for x in "flightgear,ufoai,openclonk,megaglest,freeorion,scorched3d,bzflag,assaultcube,alien-arena,openarena,sauerbraten,warmux,astromenace,cdogs-sdl,powermanga,tecnoballz,neverputt,pinball,holotz-castle,hex-a-hop,atomix,mirrormagic,crack-attack,boswars,adonthell,freedink,flare-game,tuxpaint,gcompris-qt,kpat,kmahjongg,gnome-mines,gnome-sudoku,quadrapassel,brutalchess,pioneers,zaz,lbreakout2,marsshooter,unknown-horizons,frotz,pacman4console,moon-buggy,ninvaders,bastet,nsnake,greed,freesweep,robotfindskitten,ltris,dosbox".split(",")]
PACK = {"state": "idle", "msg": "", "plan": [], "bytes": 0, "games": 0, "at": None, "cap": 25e9, "min_games": 50}


def _apt_closure(pkgs):
    out = subprocess.run(["apt-get", "-s", "-o", "Debug::NoLocking=1", "install"] + pkgs, capture_output=True, text=True, timeout=120).stdout
    return set(re.findall(r"^Inst (\S+)", out, re.M)), bool(re.search(r"^Inst ", out, re.M)) or all(p in game_status()["installed"] for p in pkgs)


def pack_plan_job():
    PACK.update(state="planning", msg="reading package sizes…", plan=[])
    try:
        games_catalog()
        dump = subprocess.run(["apt-cache", "dumpavail"], capture_output=True, text=True, timeout=180).stdout
        size = {}; avail = set()
        for rec in dump.split("\n\n"):
            pm = re.search(r"^Package: (\S+)", rec, re.M); sm = re.search(r"^Installed-Size: (\d+)", rec, re.M)
            if pm:
                avail.add(pm.group(1))
                if sm:
                    size[pm.group(1)] = max(size.get(pm.group(1), 0), int(sm.group(1)) * 1024)
        cands = [(g, "top") for g in TOP_PICKS] + [(g, "next") for g in NEXT_PICKS]
        PACK["msg"] = "ranking the rest by popularity (Debian popcon)…"
        try:
            import gzip
            raw = gzip.decompress(urllib.request.urlopen(urllib.request.Request("https://popcon.debian.org/by_inst.gz", headers=UA), timeout=60).read()).decode("utf-8", "replace")
            rank = [l.split()[1] for l in raw.splitlines() if l[:1].isdigit()]
            noplay = re.compile(r"(^(mupen64plus|desmume|mednafen|fceux|mame|dolphin|pcsx|ppsspp|stella|hatari|vice|fs-uae|visualboyadvance|mgba|nestopia|zsnes|snes9x|retroarch|libretro|gnome-games|kdegames|games-))|(-server|-dedicated|-client-gtk|-launcher|-editor)$")
            gameset = {g["id"] for g in _GCAT["list"] if not g.get("needs_data") and g.get("genre") != "emulator" and not noplay.search(g["id"])}
            picked = {p for g, _ in cands for p in g}
            cands += [([p], "popular") for p in rank if p in gameset and p not in picked]
        except Exception as e:
            LOG.warning("popcon unavailable: %s — pack stops after Claude's picks", e)
        have = set(); tot = 0; plan = []
        import concurrent.futures as cf
        cands = [([p for p in pk if p in avail], tier) for pk, tier in cands]
        cands = [(pk, tier) for pk, tier in cands if pk]
        clos_cache = {}
        pool = cf.ThreadPoolExecutor(8)
        for i, (pk, tier) in enumerate(cands):
            if i % 16 == 0:                    # measure the next 16 in parallel
                batch = [c for c, _ in cands[i:i + 16] if " ".join(c) not in clos_cache]
                for c, r in zip(batch, pool.map(_apt_closure, batch)):
                    clos_cache[" ".join(c)] = r
            PACK["msg"] = f"measuring {i + 1}/{len(cands)}: {' '.join(pk)} · {gbs(tot)} so far"
            clos, ok = clos_cache[" ".join(pk)]
            if not ok:
                continue
            new = clos - have; add = sum(size.get(x, 0) for x in new)
            if len(plan) >= PACK["min_games"] and tot + add > PACK["cap"]:
                if tier == "popular":
                    break
                continue                      # a big one doesn't fit — try smaller ones after it
            have |= clos; tot += add
            plan.append({"pkgs": pk, "tier": tier, "add": add, "total": tot, "installed": not clos})
            if tier == "popular" and tot > PACK["cap"] * 0.97:
                break
        pool.shutdown(wait=False)
        free = shutil.disk_usage("/").free
        PACK.update(state="ready", plan=plan, bytes=tot, games=len(plan), at=time.time(),
                    msg=f"{len(plan)} games · {gbs(tot)} with every dependency · {gbs(free)} free on the disk")
        if free - tot < 50e9:
            PACK["msg"] += " ⚠ would leave less than 50 GB free"
        LOG.info("TOP PACK planned: %s", PACK["msg"])
    except Exception as e:
        PACK.update(state="failed", msg=f"planning failed: {e}"); LOG.error("pack plan\n%s", traceback.format_exc())


def pack_go():
    if PACK["state"] != "ready":
        return "press 📏 Plan first"
    if shutil.disk_usage("/").free - PACK["bytes"] < 30e9:
        return "not enough disk space for the pack (keeps 30 GB free)"
    games_catalog(); n = 0
    for it in PACK["plan"]:
        if it["installed"]:
            continue
        gid = it["pkgs"][0]
        if gid not in _GCAT["by"]:
            _GCAT["by"][gid] = {"id": gid, "pkgs": it["pkgs"], "title": gid, "genre": "game", "run": "", "desc": "", "size": it["add"]}
        else:
            _GCAT["by"][gid] = dict(_GCAT["by"][gid], pkgs=list(dict.fromkeys(_GCAT["by"][gid]["pkgs"] + it["pkgs"])))
        if gid not in GAMEJOB["queue"] and GAMEJOB["cur"] != gid:
            GAMEJOB["queue"].append(gid); n += 1
    PACK["state"] = "installing"
    LOG.info("TOP PACK: queued %d games", n)
    return f"🏆 TOP PACK: installing {n} games one by one ({gbs(PACK['bytes'])}) — they appear in HAVE as they finish"


def games_tick():
    if not GAMEJOB["queue"]:
        return
    gid = GAMEJOB["queue"].pop(0); games_catalog(); g = _GCAT["by"].get(gid)
    if not g:
        return
    GAMEJOB.update(cur=gid, pct=5, msg="installing " + " ".join(g["pkgs"]))
    GAME_FAIL.pop(gid, None)
    env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
    tail = collections.deque(maxlen=15); rc = 1
    for attempt in range(6):            # wait out the apt lock if something else is installing
        games_dir_init()
        p = subprocess.Popen(["apt-get", "install", "-y", "-o", "Dpkg::Options::=--force-confold", "-o", "APT::Status-Fd=1",
                              "-o", f"Dir::Cache::archives={GAMES_DIR}/debs"] + g["pkgs"],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
        for line in p.stdout:
            tail.append(line.rstrip())
            m = re.match(r"(?:dlstatus|pmstatus):[^:]*:([\d.]+):(.*)", line)
            if m:
                GAMEJOB["pct"] = round(float(m.group(1))); GAMEJOB["msg"] = m.group(2).strip()[:90]
        rc = p.wait()
        if rc == 0 or not any("lock" in l.lower() for l in tail):
            break
        GAMEJOB["msg"] = "apt is busy (another install running) — waiting…"; time.sleep(20)
    try:
        with open(GAME_LOG, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {g['title']} ({' '.join(g['pkgs'])}) -> {'OK' if rc == 0 else 'FAILED'}\n" + "\n".join(tail) + "\n\n")
        give_to_user(GAME_LOG)
    except Exception:
        pass
    if rc != 0:
        GAME_FAIL[gid] = {"msg": "install failed", "tail": "\n".join(tail)}
        LOG.error("GAME install %s failed:\n%s", gid, "\n".join(tail))
        with open(ERRLOG, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} GAMES {g['title']} install failed: {list(tail)[-1] if tail else ''}\n")
    else:
        LOG.info("GAME installed %s (%d launcher)", gid, game_launcher(g))
    GAMEJOB.update(cur=None, pct=0, msg=""); game_status(force=True)


def get_game(gid):
    games_catalog(); g = _GCAT["by"].get(gid)
    if not g:
        return "that game isn't in this PC's apt catalog"
    if game_have(g):
        return f"{g['title']} is already installed — run: {game_run(g)}"
    if gid in GAMEJOB["queue"] or GAMEJOB["cur"] == gid:
        return "already queued"
    GAMEJOB["queue"].append(gid)
    LOG.info("GAME queued %s", gid)
    return f"installing {g['title']} (from Ubuntu's repo, verified by apt)" if len(GAMEJOB["queue"]) == 1 and not GAMEJOB["cur"] else f"queued {g['title']} #{len(GAMEJOB['queue'])}"




TILE_SHORT = {'ref': 'Reference', 'build': 'Repair', 'med': 'Medical', 'surv': 'Survival', 'money': 'Money', 'books': 'Books', 'movies': 'Movies & TV', 'kids': 'Cartoons', 'maps': 'Maps', 'audio': 'Audio', 'games': 'Games', 'rescue': 'Rescue Kit'}
LIBCATS = {"cats": [], "at": None}

# ---------------------------------------------------------------- 1.2.7: Library sections. Each section names the handler (system) that shows it:
#   kiwix = the Kiwix server (ZIM libraries) · page = a MONOLITH page (Engines) · docs = file shelf + reader (PDF/text/EPUB)
#   video = file shelf + video player. Shelves can also list matching ZIM books, which open in Kiwix inside the section.
# New section types: add a row here and a handler in libOpenSec() on the page.
DOC_EXT = r"\.(pdf|epub|txt|md|html?|djvu|mobi|azw3|cbz|odt|docx?|rtf)$"
VID_EXT = r"\.(mp4|webm|mkv|m4v|mov|ogv|avi)$"
LIB_SECTIONS = [
    {"id": "kiwix", "icon": "📚", "name": "Kiwix library", "handler": "kiwix"},
    {"id": "textbooks", "icon": "📘", "name": "Text books", "handler": "docs", "folder": f"{BOOKS}/textbooks", "ext": DOC_EXT,
     "zim": r"(libretexts|openstax|wikibooks|wikiversity|khan|phet|physics\.|chemistry\.|math\.)"},
    {"id": "manuals", "icon": "📗", "name": "Manuals", "handler": "docs", "folder": f"{BOOKS}/manuals", "ext": DOC_EXT,
     "zim": r"(ifixit|appropedia|cd3wd|archlinux|devdocs|askubuntu|superuser|unix\.|lowtech|raspberrypi|arduino|mechanics|diy\.)"},
    {"id": "eng", "icon": "🔧", "name": "Engines", "handler": "page", "url": "/engines"},
    {"id": "videos", "icon": "🎞", "name": "Video tutorials", "handler": "video", "folder": f"{MEDIA}/tutorials", "ext": VID_EXT,
     "zim": r"(^ted_|crashcourse|zimit_video|youtube|tutorial)"},
    {"id": "books", "icon": "📖", "name": "Books", "handler": "docs", "folder": GUTEN, "ext": DOC_EXT, "zim": r"(gutenberg|scifi|literature)"},
]


def lib_sections():
    zims = sorted(os.path.basename(z)[:-4] for z in glob.glob(f"{SHELF}/*.zim"))
    out = []
    for s in LIB_SECTIONS:
        e = {k: s[k] for k in ("id", "icon", "name", "handler") if k in s}
        if s.get("url"):
            e["url"] = s["url"]
        if s.get("folder"):
            fd = s["folder"]
            try:
                os.makedirs(fd, exist_ok=True); give_to_user(fd)
            except Exception:
                pass
            rx = re.compile(s["ext"], re.I); files = []
            for root, _, fs in os.walk(fd):
                for f in fs:
                    if rx.search(f) and not f.endswith(".part"):
                        p = os.path.join(root, f)
                        try:
                            files.append({"f": os.path.relpath(p, fd), "size": os.path.getsize(p)})
                        except Exception:
                            pass
                if len(files) > 5000:
                    break
            files.sort(key=lambda x: x["f"].lower())
            e["folder"] = fd.replace(HOME, "~"); e["files"] = files
        if s.get("zim"):
            zr = re.compile(s["zim"], re.I)
            e["zims"] = [z for z in zims if zr.search(z)]
        e["count"] = len(e.get("files", [])) + len(e.get("zims", []))
        out.append(e)
    return {"sections": out, "kiwix": LIBRARY_URL}


# ---------------------------------------------------------------- 1.2.8: library search for AI Chat
# When someone asks MONOLITH FAST or HIGH a question, the MONOLITH filter in Open WebUI asks /libsearch first. It looks in
# Library > Engines (parsed from the embedded engines page), the Text books and Manuals shelves (text, Markdown, HTML,
# and PDFs through pdftotext when it's installed), and every Kiwix book (Kiwix's own full-text search). The best passages
# go to the model with their source names, so answers can say where they came from. All offline, nothing leaves the PC.
def _js_obj(src):
    out=[];i=0;n=len(src)
    while i<n:
        c=src[i]
        if c in '"\'':
            q=c;j=i+1;buf=[]
            while j<n and src[j]!=q:
                if src[j]=='\\': buf.append(src[j:j+2]); j+=2; continue
                buf.append(src[j]); j+=1
            s=''.join(buf)
            if q=="'": s=s.replace('\\\'',"'").replace('"','\\"')
            out.append('"'+s+'"'); i=j+1; continue
        if c=='/' and src[i+1:i+2]=='/':
            j=src.find('\n',i); i=n if j<0 else j; continue
        m=re.match(r'[A-Za-z_$][\w$]*',src[i:])
        if m:
            w=m.group(0); k=i+len(w)
            while k<n and src[k] in ' \t': k+=1
            if k<n and src[k]==':' : out.append('"'+w+'"')
            else: out.append(w)
            i+=len(w); continue
        out.append(c); i+=1
    s=''.join(out)
    s=re.sub(r',\s*([}\]])',r'\1',s)
    return json.loads(s)
def _eng_data(html):
    res={}
    for m in re.finditer(r'window\.ENGINE_DATA\.(\w+)\s*=\s*',html):
        st=m.end(); depth=0; j=st; ins=None
        while True:
            c=html[j]
            if ins:
                if c=='\\': j+=2; continue
                if c==ins: ins=None
            elif c in '"\'': ins=c
            elif c in '{[': depth+=1
            elif c in '}]':
                depth-=1
                if depth==0: break
            j+=1
        res[m.group(1)]=_js_obj(html[st:j+1])
    return res


_STOP = set("""a an and are as at be been but by can could did do does doing for from had has have how i if in into is it its
me my no not of on or our please should so tell than that the their them then there these they this to too up us was we were
what when where which who why will with would you your about any some get got give show find need want know just also like
much many more most very really okay ok hi hello hey thanks thank yes""".split())
ENG_FIELDS = [("aka", "Also known as"), ("years", "Years"), ("layout", "Layout"), ("disp", "Displacement"), ("bs", "Bore x stroke"),
              ("fuel", "Fuel system"), ("power", "Power"), ("fo", "Firing order"), ("cyl", "Cylinder numbering"), ("oil", "Oil"),
              ("cool", "Coolant"), ("ign", "Ignition"), ("lash", "Valve lash"), ("torque", "Torque specs"), ("used", "Used in"),
              ("good", "Strengths"), ("bad", "Weak points"), ("svc", "Service"), ("tips", "Tips"), ("verify", "Not verified")]
LIBIDX = {"docs": [], "df": {}, "sig": None, "at": 0, "msg": "not built yet"}
LIBIDX_LOCK = threading.Lock()
LIBTEXT_DIR = f"{STATE_DIR}/libtext"


def _toks(t):
    return [w for w in re.findall(r"[a-z0-9][a-z0-9.\-]*[a-z0-9]|[a-z0-9]", (t or "").lower()) if w not in _STOP]


def _flat(v):
    if isinstance(v, list):
        return " ".join(_flat(x) for x in v)
    if isinstance(v, dict):
        return " ".join(_flat(x) for x in v.values())
    return str(v)


def _file_text(fp):
    """Plain text of a shelf file; PDFs go through pdftotext (cached in state/libtext)."""
    ext = os.path.splitext(fp)[1].lower()
    try:
        if ext in (".txt", ".md"):
            with open(fp, errors="replace") as f:
                return f.read(4_000_000)
        if ext in (".html", ".htm"):
            with open(fp, errors="replace") as f:
                return _html_text(f.read(4_000_000))
        if ext == ".pdf" and shutil.which("pdftotext"):
            st = os.stat(fp)
            os.makedirs(LIBTEXT_DIR, exist_ok=True)
            cache = f"{LIBTEXT_DIR}/{abs(hash((fp, st.st_size, int(st.st_mtime)))) % 10**12}.txt"
            if not os.path.exists(cache):
                subprocess.run(["pdftotext", "-layout", "-l", "400", fp, cache], capture_output=True, timeout=120)
            with open(cache, errors="replace") as f:
                return f.read(4_000_000)
    except Exception as e:
        LOG.warning("library text %s: %s", fp, e)
    return ""


def _html_text(h):
    h = re.sub(r"(?is)<(script|style|nav|footer|header)[^>]*>.*?</\1>", " ", h)
    h = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h\d>|</tr>", "\n", h)
    h = re.sub(r"<[^>]+>", " ", h)
    import html as _h
    return re.sub(r"[ \t\r\f\v]+", " ", _h.unescape(h))


def libidx_build(force=False):
    """(Re)build the in-memory index when the engines page or a shelf file changed. Cheap when nothing changed."""
    shelves = [s for s in LIB_SECTIONS if s["id"] in ("textbooks", "manuals")]
    files = []
    for s in shelves:
        for root, _, fs in os.walk(s["folder"]):
            for f in fs:
                if re.search(r"\.(txt|md|html?|pdf)$", f, re.I):
                    p = os.path.join(root, f)
                    try:
                        st = os.stat(p); files.append((s, p, st.st_size, int(st.st_mtime)))
                    except Exception:
                        pass
    sig = (len(ENGINES_Z), tuple((p, z, m) for _, p, z, m in files[:3000]))
    if not force and sig == LIBIDX["sig"]:
        return
    docs = []
    try:
        data = _eng_data(zlib.decompress(base64.b64decode(ENGINES_Z)).decode("utf-8"))
        for kind, sec in data.items():
            for g in sec.get("groups", []):
                for e in g.get("entries", []):
                    lines = [f"{e.get('name', '')} ({sec.get('title', kind)}, {g.get('title', '')})"]
                    lines += [f"{lab}: {_flat(e[k])}" for k, lab in ENG_FIELDS if e.get(k)]
                    lines += [f"{k}: {_flat(v)}" for k, v in e.items() if k not in dict(ENG_FIELDS) and k not in ("name", "tags", "id")]
                    docs.append({"src": "Engines", "title": e.get("name", ""), "text": "\n".join(lines), "url": "/#eng",
                                 "extra": " ".join(e.get("tags", []))})
            for gd in sec.get("guides", []):
                docs.append({"src": "Engines", "title": f"{gd.get('title', '')} ({sec.get('title', kind)} guide)",
                             "text": gd.get("title", "") + "\n" + "\n".join(_flat(x) for x in gd.get("body", [])), "url": "/#eng", "extra": ""})
    except Exception as e:
        LOG.warning("library index: engines not readable: %s", e)
    for s, p, _, _ in files:
        t = _file_text(p)
        if not t.strip():
            continue
        name = os.path.splitext(os.path.basename(p))[0]
        paras, cur = [], ""
        for para in re.split(r"\n\s*\n", t):
            if len(cur) + len(para) > 1400 and cur:
                paras.append(cur); cur = ""
            cur += para.strip() + "\n\n"
        if cur.strip():
            paras.append(cur)
        for i, c in enumerate(paras[:4000]):
            docs.append({"src": s["name"], "title": name + (f" (part {i + 1})" if len(paras) > 1 else ""), "text": c[:2400],
                         "url": "/libfile?s=" + s["id"] + "&f=" + quote(os.path.relpath(p, s["folder"])), "extra": name})
    df = collections.Counter()
    for d in docs:
        d["tok"] = collections.Counter(_toks(d["title"] + " " + d["extra"] + " " + d["text"]))
        d["ttok"] = set(_toks(d["title"] + " " + d["extra"]))
        df.update(d["tok"].keys())
    with LIBIDX_LOCK:
        LIBIDX.update(docs=docs, df=df, sig=sig, at=time.time(), msg=f"{len(docs)} passages ({len(files)} shelf files + engines)")
    LOG.info("library index: %s", LIBIDX["msg"])


def _local_search(q, k=3):
    qt = list(dict.fromkeys(_toks(q)))
    if not qt:
        return []
    with LIBIDX_LOCK:
        docs, df = LIBIDX["docs"], LIBIDX["df"]
    N = max(1, len(docs)); import math
    idf = {t: math.log(1 + N / (1 + df.get(t, 0))) for t in qt}
    out = []
    for d in docs:
        hit = [t for t in qt if t in d["tok"]]
        if not hit:
            continue
        sc = sum(idf[t] * (1.6 * d["tok"][t] / (d["tok"][t] + 1.2)) for t in hit) + sum(idf[t] * 1.5 for t in hit if t in d["ttok"])
        rare = sum(1 for t in hit if df.get(t, 0) <= max(3, N * .05))
        if len(hit) >= 2 or (rare and len(qt) <= 2) or (len(qt) <= 2 and any(t in d["ttok"] and df.get(t, 0) <= 6 for t in hit)):
            out.append((sc * (len(hit) / len(qt)) ** .5, d))
    out.sort(key=lambda x: -x[0])
    out = [o for o in out[:k] if o[0] >= out[0][0] * .45]
    return [{"source": f"{d['src']}: {d['title']}", "title": d["title"], "section": d["src"], "url": d["url"], "text": _focus(d["text"], qt, 1500)} for _, d in out]


def _focus(text, qt, limit):
    """Keep the passage short for small models: the first line, then the lines that mention the question's words, in order."""
    lines = [l for l in text.split("\n") if l.strip()]
    if len(text) <= limit or len(lines) < 3:
        return text[:limit]
    score = [sum(1 for t in qt if t in l.lower()) for l in lines]
    keep = {0}; size = len(lines[0])
    for i in sorted(range(1, len(lines)), key=lambda i: -score[i]):
        if score[i] == 0 and size > limit * .6:
            break
        if size + len(lines[i]) > limit:
            continue
        keep.add(i); size += len(lines[i]) + 1
    return "\n".join(lines[i] for i in sorted(keep))


def _kiwix_search(q, k=2):
    base = LIBRARY_URL.rstrip("/")
    terms = list(dict.fromkeys(t for t in _toks(q) if len(t) > 2))
    if not terms:
        return []
    tries = [terms[:6]]
    if len(terms) > 2:
        tries.append(sorted(terms, key=len, reverse=True)[:2])
    if len(terms) > 1:
        tries.append(sorted(terms, key=len, reverse=True)[:1])
    for ts in tries:
        try:
            x = urllib.request.urlopen(f"{base}/search?pattern={quote(' '.join(ts))}&format=xml&pageLength={k}", timeout=3).read().decode("utf-8", "replace")
        except Exception:
            return []
        items = re.findall(r"(?s)<item>\s*<title>(.*?)</title>\s*<link>(.*?)</link>.*?<book>\s*<title>(.*?)</title>", x)
        if items:
            break
    else:
        return []
    import html as _h
    out = []
    for title, link, book in items[:k]:
        title, link, book = _h.unescape(title), _h.unescape(link), _h.unescape(book)
        try:
            page = urllib.request.urlopen(base + link, timeout=3).read(3_000_000).decode("utf-8", "replace")
            t = re.sub(r"\n\s*\n+", "\n", _html_text(page)).strip()
        except Exception:
            t = ""
        low = t.lower(); pos = min([low.find(w) for w in terms if low.find(w) >= 0] or [0])
        start = max(0, pos - 500)
        out.append({"source": f"{book}: {title}", "title": title, "section": "Kiwix library", "url": base + link, "text": t[start:start + 1200]})
    return out


def lib_search(q):
    q = (q or "")[:400]
    try:
        libidx_build()
    except Exception:
        LOG.error("library index\n%s", traceback.format_exc())
    res = _local_search(q, 3)
    if port_up(LIBRARY_URL):
        res += _kiwix_search(q, 2)
    LOG.info("LIBSEARCH %r -> %s", q[:80], [r["source"] for r in res])
    return {"q": q, "passages": res, "index": LIBIDX["msg"]}


def lib_file(sid, rel):
    s = next((s for s in LIB_SECTIONS if s["id"] == sid and s.get("folder")), None)
    if not s or not rel:
        return None
    fd = os.path.realpath(s["folder"]); fp = os.path.realpath(os.path.join(fd, rel))
    if not fp.startswith(fd + os.sep) or not re.search(s["ext"], fp, re.I) or not os.path.isfile(fp):
        return None
    return fp


def libcats_once():
    zims = [(os.path.basename(z), os.path.getsize(z)) for z in glob.glob(f"{SHELF}/*.zim")]
    out = []
    used = set()
    for c in CATS:
        e = {k: c[k] for k in ("id", "icon", "name", "target", "unit")}
        e["short"] = TILE_SHORT.get(c["id"], c["name"])
        if "rx" in c:
            rx = re.compile(c["rx"], re.I)
            mine = [(n, sz) for n, sz in zims if n not in used and rx.search(n)]
            used |= {n for n, _ in mine}
            e["items"] = [n.rsplit("_", 1)[0] for n, _ in mine]
            e["bytes"] = sum(sz for _, sz in mine); e["count"] = len(mine)
            e["folder"] = SHELF; e["open"] = "library"
            if c["id"] == "books":
                gut = glob.glob(f"{GUTEN}/**/*.txt", recursive=True)
                e["books"] = len(gut); e["bytes"] += sum(os.path.getsize(f) for f in gut)
                e["level"] = min(1, len(gut) / c["target"]) if gut else (0.15 if mine else 0)
                e["detail"] = f"{len(gut)} text books" + (f" + {len(mine)} library books" if mine else "")
                e["folder"] = GUTEN; e["grabbing"] = running("grab.sh")
            else:
                e["level"] = min(1, e["bytes"] / c["target"])
                e["detail"] = f"{len(mine)} book{'s' if len(mine) != 1 else ''}"
        elif c.get("apt"):
            allg = games_catalog(); have = [g for g in allg if game_have(g)]
            e.update(count=len(have), bytes=sum(g.get("size", 0) for g in have),
                     items=[g["title"] for g in have][:8], folder=GAMES_DIR, open="cat", level=min(1, len(have) / len(GAMES_FEATURED)),
                     detail=(f"{len(have)} installed · {len(allg) - len(have)} more free" if have else f"{len(allg)} free games — click to install")
                     + (f" · installing {len(GAMEJOB['queue']) + 1}" if GAMEJOB["cur"] else ""))
        elif c.get("kit"):
            try:
                k = kit_view()
                e.update(count=k["ready"], bytes=k["bytes"], items=[r["name"] for r in k["rows"] if r["state"] == "ready"][:8], folder=KIT_DIR, open="tab:bk",
                         level=k["ready"] / max(1, k["total"]), detail=f"{k['ready']}/{k['total']} tools ready" + (" · getting " + str(k["cur"]) if k["cur"] else ""))
            except Exception:
                e.update(count=0, bytes=0, items=[], folder=KIT_DIR, open="tab:bk", level=0, detail="kit not read yet")
        else:
            fd = c["folder"]
            try:
                os.makedirs(fd, exist_ok=True); give_to_user(fd); give_to_user(os.path.dirname(fd))
            except Exception:
                pass
            rx = re.compile(c["ext"], re.I); n = 0; b = 0; names = []
            for root, _, files in os.walk(fd):
                for f in files:
                    if rx.search(f):
                        n += 1; names.append(f)
                        try:
                            b += os.path.getsize(os.path.join(root, f))
                        except Exception:
                            pass
            e.update(count=n, bytes=b, items=names[:8], folder=fd, open="folder", level=min(1, n / c["target"]),
                     detail=f"{n} {c['unit']}" if n else "empty — drop files in " + fd.replace(HOME, "~"))
        out.append(e)
    for e in out:
        rx = next((re.compile(c["rx"], re.I) for c in CATS if c["id"] == e["id"] and "rx" in c), None)
        e["failed"] = sum(1 for x in STATE.get("errors", []) if x.get("book") and x.get("status") in ("failed", "unfinished") and rx and rx.search(x["book"])) + \
            sum(1 for k in FAILS if k.startswith(f"media:{e['id']}:")) + (len(GAME_FAIL) if e["id"] == "games" else 0)
    other = [(n, sz) for n, sz in zims if n not in used]
    LIBCATS["cats"] = out
    LIBCATS["other"] = [n for n, _ in other]
    LIBCATS["shelf"] = len(zims); LIBCATS["shelf_bytes"] = sum(sz for _, sz in zims)
    LIBCATS["at"] = time.strftime("%H:%M:%S")


# ---------------------------------------------------------------- Kiwix catalog (what's available to get)
CATALOG = {"entries": [], "at": 0, "err": None}
KNOWN_PATH = {}
OPDS = "https://library.kiwix.org/catalog/v2/entries?lang=eng&count=-1"
PD_SOURCES = {
    "movies": [["Internet Archive — Feature Films (public domain)", "https://archive.org/details/feature_films"],
               ["Internet Archive — Prelinger Archives", "https://archive.org/details/prelinger"],
               ["Public Domain Movies list (Wikipedia)", "https://en.wikipedia.org/wiki/List_of_films_in_the_public_domain_in_the_United_States"]],
    "kids": [["Internet Archive — Classic Cartoons", "https://archive.org/details/classic_cartoons"],
             ["Internet Archive — Public domain animation", "https://archive.org/details/animationandcartoons"]],
    "audio": [["LibriVox — free public-domain audiobooks", "https://librivox.org/"],
              ["Internet Archive — Old Time Radio", "https://archive.org/details/oldtimeradio"],
              ["Internet Archive — 78rpm & cylinder recordings", "https://archive.org/details/georgeblood"]],
    "maps": [["Geofabrik — Mexico (Baja) OSM extract", "https://download.geofabrik.de/north-america/mexico.html"],
             ["Geofabrik — California OSM extract", "https://download.geofabrik.de/north-america/us/california.html"],
             ["Protomaps — world basemap (.pmtiles)", "https://maps.protomaps.com/builds/"],
             ["Organic Maps — offline maps app", "https://organicmaps.app/"]],
}


def catalog_once():
    if time.time() - CATALOG["at"] < 12 * 3600 and CATALOG["entries"]:
        return
    import xml.etree.ElementTree as ET
    try:
        raw = urllib.request.urlopen(urllib.request.Request(OPDS, headers={"User-Agent": "MONOLITH-dashboard"}), timeout=240).read()
        ns = {"a": "http://www.w3.org/2005/Atom"}
        root = ET.fromstring(raw); out = []
        for e in root.findall("a:entry", ns):
            title = (e.findtext("a:title", "", ns) or "").strip()
            summ = (e.findtext("a:summary", "", ns) or "").strip()
            name = (e.findtext("a:name", "", ns) or "").strip()
            flav = (e.findtext("a:flavour", "", ns) or "").strip()
            upd = (e.findtext("a:updated", "", ns) or "")[:10]
            href, length = None, 0
            for l in e.findall("a:link", ns):
                if l.get("type") == "application/x-zim":
                    href = l.get("href"); length = int(l.get("length") or 0)
            if not href:
                continue
            m = re.search(r"download\.kiwix\.org/zim/(.+?\.zim)", href)
            if not m:
                continue
            path = m.group(1); fn = os.path.basename(path)
            out.append({"title": title, "summary": summ[:180], "name": name or fn.rsplit("_", 1)[0], "flavour": flav,
                        "file": fn, "path": path, "size": length, "updated": upd})
        CATALOG.update(entries=out, at=time.time(), err=None)
        LOG.info("kiwix catalog: %d english books", len(out))
    except Exception as ex:
        CATALOG["err"] = f"{type(ex).__name__}: {ex}"
        CATALOG["at"] = time.time() - 11.8 * 3600   # retry in ~10 min
        LOG.warning("kiwix catalog fetch failed: %s", ex)


def cat_rx(cid):
    c = next((c for c in CATS if c["id"] == cid), None)
    return re.compile(c["rx"], re.I) if c and "rx" in c else None


def category_view(cid):
    c = next((c for c in CATS if c["id"] == cid), None)
    if not c:
        return {"err": "unknown category"}
    view = {"id": cid, "name": c["name"], "icon": c["icon"], "have": [], "downloading": [], "available": [], "media": "rx" not in c}
    if c.get("apt"):
        view.update(games_view(), media=False, apt=True, catalog_n=len(games_catalog()), catalog_err=None if _GCAT["list"] else "reading apt…")
        return view
    if c.get("kit"):
        return {**view, "media": False, "kit": True}
    if "rx" in c:
        re.compile(c["rx"], re.I)
        # classify like the tiles do: a book belongs to the FIRST category that matches
        def owner(fn):
            for cc in CATS:
                if "rx" in cc and re.search(cc["rx"], fn, re.I):
                    return cc["id"]
            return None
        shelf = glob.glob(f"{SHELF}/*.zim")
        have_core = set()
        for z in shelf:
            fn = os.path.basename(z)
            if owner(fn) == cid:
                core = re.sub(r"_\d{4}-\d{2}\.zim$", "", fn)
                have_core.add(core)
                view["have"].append({"file": fn, "size": os.path.getsize(z), "date": time.strftime("%Y-%m-%d", time.localtime(os.path.getmtime(z)))})
        for it in STATE.get("items", []):
            if it.get("kind") == "library" and owner(it["name"]) == cid:
                view["downloading"].append({"file": it["name"], "done": it["done"], "total": it["total"], "rate": it.get("rate", 0), "active": it.get("active")})
        for k in LIB_QUEUE:
            fn = k.split(":", 1)[1]
            if owner(fn) == cid:
                view["downloading"].append({"file": fn, "queued": True, "done": 0, "total": 0})
        for e in STATE.get("errors", []):
            if e.get("book") and e.get("status") in ("failed", "unfinished") and owner(e["book"]) == cid \
                    and not any(d["file"] == e["book"] for d in view["downloading"]):
                view["downloading"].append({"file": e["book"], "failed": True, "key": e.get("key"),
                                            "why": (e.get("note") or "") + (" — " + e["lines"][-1][:200] if e.get("lines") else "")})
        busy = {d["file"] for d in view["downloading"]}
        for e in CATALOG["entries"]:
            if owner(e["file"]) != cid:
                continue
            core = re.sub(r"_\d{4}-\d{2}\.zim$", "", e["file"])
            if core in have_core or e["file"] in busy:
                continue
            view["available"].append(e)
        view["available"].sort(key=lambda e: e["size"])
        view["catalog_err"] = CATALOG["err"]; view["catalog_n"] = len(CATALOG["entries"])
    else:
        fd = c["folder"]; rxe = re.compile(c["ext"], re.I)
        for root, _, files in os.walk(fd):
            for f in sorted(files):
                if rxe.search(f):
                    fp = os.path.join(root, f)
                    view["have"].append({"file": os.path.relpath(fp, fd), "size": os.path.getsize(fp),
                                         "date": time.strftime("%Y-%m-%d", time.localtime(os.path.getmtime(fp)))})
        view["folder"] = fd.replace(HOME, "~"); view["sources"] = PD_SOURCES.get(cid, []); view["ext"] = c["ext"]
        with UPLOAD_LOCK:
            view["downloading"] = [{"file": name, "done": progress["done"], "total": progress["total"], "upload": True}
                                   for (cat, name), progress in UPLOADS.items() if cat == cid]
        for it in STATE.get("items", []):
            if it.get("kind") == "media" and it["key"].startswith(f"media:{cid}:"):
                view["downloading"].append({"file": it["name"], "done": it["done"], "total": it["total"], "rate": it.get("rate", 0), "active": it.get("active")})
        for k, f in FAILS.items():
            if k.startswith(f"media:{cid}:"):
                view["downloading"].append({"file": k.split(":", 2)[2], "failed": True, "key": k, "why": f.get("msg", "") + " — " + (f.get("tail", "").splitlines() or [""])[-1][:200]})
        for k in LIB_QUEUE:
            if k.startswith(f"media:{cid}:"):
                view["downloading"].append({"file": k.split(":", 2)[2], "queued": True, "done": 0, "total": 0})
        have = {h["file"] for h in view["have"]} | {d["file"] for d in view["downloading"]}
        view["available"] = [m for m in MEDIA_CAT.get(cid, []) if m["file"] not in have]
        view["catalog_n"] = len(MEDIA_CAT.get(cid, [])); view["catalog_err"] = MEDIA_CAT["err"]
    return view


def get_book(path):
    if not re.fullmatch(r"[a-z0-9_.\-]+/[A-Za-z0-9_.\-]+\.zim", path or ""):
        return "bad book path"
    fn = os.path.basename(path)
    ok, _ = head_ok(f"https://download.kiwix.org/zim/{path}.meta4")
    if not ok:
        ok, _ = head_ok(f"https://download.kiwix.org/zim/{path}")
    if not ok:
        LOG.warning("kiwix link dead: %s", path)
        return "that book's download link isn't working right now — try again later"
    KNOWN_PATH[fn] = path
    return queue_download(f"library:{fn}")


UPLOADS = {}
UPLOAD_LOCK = threading.Lock()


# ---------------------------------------------------------------- free media catalog (verified links)
MEDIA_CAT = {"movies": [], "kids": [], "maps": [], "audio": [], "at": 0, "err": None}
MEDIA_URL = {}
MEDIA_URL_FILE = f"{STATE_DIR}/media-urls.json"
try:
    MEDIA_URL.update(json.load(open(MEDIA_URL_FILE)))
except Exception:
    pass
IA_COLLECTIONS = {"movies": [("feature_films", 120), ("classic_tv", 40)],
                  "kids": [("classic_cartoons", 90), ("animationandcartoons", 90)],
                  "audio": [("librivoxaudio", 70), ("oldtimeradio", 40)]}
GEOFABRIK = [("Mexico (incl. Baja)", "north-america/mexico-latest.osm.pbf"),
             ("California", "north-america/us/california-latest.osm.pbf"),
             ("Arizona", "north-america/us/arizona-latest.osm.pbf"),
             ("Nevada", "north-america/us/nevada-latest.osm.pbf"),
             ("US West (all western states)", "north-america/us-west-latest.osm.pbf"),
             ("Central America", "central-america-latest.osm.pbf")]
OK_HOSTS = re.compile(r"^https://([a-z0-9-]+\.)*(archive\.org|geofabrik\.de)/")


def head_ok(url):
    """True + size if the link really downloads (follows redirects)."""
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, method="HEAD", headers={"User-Agent": "MONOLITH-dashboard"}), timeout=20)
        return r.status < 400, int(r.headers.get("Content-Length") or 0)
    except Exception:
        return False, 0


def ia_json(url):
    return json.loads(urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "MONOLITH-dashboard"}), timeout=40).read())


def best_video(meta):
    files = meta.get("files") or []
    vids = [f for f in files if re.search(r"\.(mp4|mkv|m4v|webm|avi|ogv)$", f.get("name", ""), re.I)]
    if not vids:
        return None
    def score(f):
        fm = (f.get("format") or "").lower(); sz = int(f.get("size") or 0)
        pref = 3 if "h.264" in fm and "ia" not in fm else 2 if f["name"].lower().endswith(".mp4") and "512kb" not in f["name"].lower() else 1
        return (pref, min(sz, 4_000_000_000))
    return max(vids, key=score)


def best_audio(meta):
    files = meta.get("files") or []
    zips = [f for f in files if re.search(r"mp3.*\.zip$|\.zip$", f.get("name", ""), re.I) and "64kb" in f.get("name", "").lower()]
    if zips:
        return max(zips, key=lambda f: int(f.get("size") or 0))
    m4b = [f for f in files if f.get("name", "").lower().endswith(".m4b")]
    if m4b:
        return max(m4b, key=lambda f: int(f.get("size") or 0))
    mp3 = [f for f in files if f.get("name", "").lower().endswith(".mp3")]
    return max(mp3, key=lambda f: int(f.get("size") or 0)) if mp3 else None


def media_catalog_once():
    if time.time() - MEDIA_CAT["at"] < 24 * 3600 and MEDIA_CAT["movies"] and MEDIA_CAT["audio"]:
        return
    err = None; offline = False
    for cid, cols in IA_COLLECTIONS.items():
        if offline:
            break
        found = []; seen = set()
        for col, rows in cols:
            try:
                q = urllib.parse.quote(f"collection:{col} AND mediatype:{'audio' if cid == 'audio' else 'movies'}")
                d = ia_json(f"https://archive.org/advancedsearch.php?q={q}&fl[]=identifier&fl[]=title&fl[]=downloads&fl[]=year&fl[]=licenseurl"
                            f"&sort[]=downloads+desc&rows={rows}&output=json")
                for doc in d["response"]["docs"]:
                    ident = doc["identifier"]
                    if ident in seen:
                        continue
                    seen.add(ident)
                    try:
                        meta = ia_json(f"https://archive.org/metadata/{ident}")
                        f = best_audio(meta) if cid == "audio" else best_video(meta)
                        if not f:
                            continue
                        url = f"https://archive.org/download/{ident}/{urllib.parse.quote(f['name'])}"
                        ok, size = head_ok(url)
                        if not ok:
                            LOG.info("media link dead, skipped: %s", url); continue
                        found.append({"title": doc.get("title", ident), "year": doc.get("year", ""), "downloads": doc.get("downloads", 0),
                                      "url": url, "file": re.sub(r"[^A-Za-z0-9._ -]", "_", os.path.basename(f["name"])), "size": size or int(f.get("size") or 0),
                                      "page": f"https://archive.org/details/{ident}", "collection": col, "verified": True,
                                      "license": doc.get("licenseurl", "")})
                    except Exception:
                        continue
            except urllib.error.URLError as e:
                if isinstance(e, urllib.error.HTTPError):
                    err = f"archive.org: {e}"; LOG.warning("archive.org search %s failed: %s", col, e); continue
                # no route to the Internet Archive: every other search would fail the same way
                err = f"archive.org: {e}"; offline = True
                LOG.warning("media catalog: the Internet Archive did not answer (%s) — keeping the saved lists, trying again later", e)
                break
            except Exception as e:
                err = f"archive.org: {e}"; LOG.warning("archive.org search %s failed: %s", col, e)
        if found:
            MEDIA_CAT[cid] = found
    maps = []
    for title, path in ([] if offline else GEOFABRIK):
        url = f"https://download.geofabrik.de/{path}"
        ok, size = head_ok(url)
        if ok:
            maps.append({"title": f"OpenStreetMap — {title}", "year": "", "url": url, "file": os.path.basename(path), "size": size,
                         "page": url.replace("-latest.osm.pbf", ".html"), "collection": "geofabrik", "verified": True,
                         "license": "ODbL (free)"})
    if maps:
        MEDIA_CAT["maps"] = maps
    MEDIA_CAT["at"] = time.time() if not err else time.time() - 23 * 3600
    MEDIA_CAT["err"] = err
    LOG.info("media catalog: %d movies, %d cartoons, %d maps (all links verified)",
             len(MEDIA_CAT["movies"]), len(MEDIA_CAT["kids"]), len(MEDIA_CAT["maps"]))


def get_media(cid, url):
    c = next((c for c in CATS if c["id"] == cid and "folder" in c), None)
    if not c or not OK_HOSTS.match(url or ""):
        return "that link isn't from a source the dashboard trusts"
    item = next((m for m in MEDIA_CAT.get(cid, []) if m["url"] == url), None)
    if not item:
        return "not in the verified list"
    ok, _ = head_ok(url)
    if not ok:
        return "that link stopped working — try another"
    key = f"media:{cid}:{item['file']}"
    with QUEUE_LOCK:
        MEDIA_URL[key] = url
        try:
            save_json(MEDIA_URL_FILE, MEDIA_URL)
        except Exception:
            LOG.exception("could not save media download URL for %s", key)
            return "could not save the download URL — check the dashboard log"
        return queue_download(key)


def start_media(key):
    _, cid, fn = key.split(":", 2)
    c = next(c for c in CATS if c["id"] == cid)
    url = MEDIA_URL.get(key)
    if not url:
        raise ValueError("missing saved media URL — select the title again in the catalog")
    os.makedirs(c["folder"], exist_ok=True)
    spawn(key, ["aria2c", "-c", "-x", "4", "-s", "4", "--file-allocation=none", "--console-log-level=warn", "--summary-interval=30",
                "-d", c["folder"], "-o", fn, url], c["folder"], as_root=True)
    return f"downloading {fn}"


# ---------------------------------------------------------------- MONOLITH neural net (brain map)
NEURAL = {"data": None, "at": 0, "err": None}
_BRAIN = {"url": None, "key": None, "at": 0}


def brain_creds():
    """Read the brain's address + key from Open WebUI's own tool settings (never sent to the browser)."""
    if _BRAIN["key"] and time.time() - _BRAIN["at"] < 3600:
        return _BRAIN["url"], _BRAIN["key"]
    try:  # MONOLITH memory (4.0+) keeps its own copy, so the brain works with any chat app, Open WebUI on or off
        c = json.load(open(os.path.join(HOME, ".config", "monolith", "memory.json")))
        if c.get("key"):
            _BRAIN.update(url=(c.get("url") or "http://localhost:8000").rstrip("/"), key=c["key"], at=time.time())
            return _BRAIN["url"], _BRAIN["key"]
    except (OSError, ValueError):
        pass
    webui = next((i["name"] for i in ADDONS.get("items", []) if i["kind"] == "docker" and "open-webui" in (i.get("version") or "") + i["name"]), "open-webui")
    code = ("import sqlite3,json;c=sqlite3.connect('/app/backend/data/webui.db');"
            "r=c.execute(\"select valves from tool where id='monolith_brain'\").fetchone();print(r[0] if r else '{}')")
    v = json.loads(sh(["docker", "exec", webui, "python3", "-c", code], 30) or "{}") or {}
    if isinstance(v, str):
        v = json.loads(v)
    _BRAIN.update(url=(v.get("supabase_url") or "http://localhost:8000").rstrip("/"), key=v.get("secret_key") or "", at=time.time())
    return _BRAIN["url"], _BRAIN["key"]


def brain_get(path):
    url, key = brain_creds()
    if not key:
        raise RuntimeError("no memory key: run  sudo monolith-memory setup  in the Terminal tab")
    req = urllib.request.Request(f"{url}/rest/v1/{path}", headers={"apikey": key, "Authorization": f"Bearer {key}"})
    return json.loads(urllib.request.urlopen(req, timeout=30).read())


def _vec(e):
    if not e:
        return None
    if isinstance(e, str):
        try:
            e = json.loads(e)
        except Exception:
            return None
    n = sum(x * x for x in e) ** .5
    return [x / n for x in e] if n else None


def neural_build():
    neur = brain_get("doctrine_neural?select=slug,title,short,long,kind,weight,tags,summary_tldr,read_count,consult_count_30d,reinforcement_count,violation_count,health_score,status,nick_priority,mandatory_at_boot,embedding,updated_at,superseded_by_slug")
    by_slug = {n["slug"]: n for n in neur}
    DEAD = ("superseded", "deprecated", "deleted")

    def current(slug, hops=0):
        n = by_slug.get(slug)
        if not n or hops > 10:
            return slug
        if (n.get("status") or "active") in DEAD and n.get("superseded_by_slug") and n["superseded_by_slug"] in by_slug:
            return current(n["superseded_by_slug"], hops + 1)
        return slug
    edges_raw = brain_get("doctrine_edges?select=from_slug,to_slug,edge_type,weight,cofire_count,note")
    need = set()
    for e in edges_raw:
        need.add(current(e["from_slug"])); need.add(current(e["to_slug"]))
    edges = edges_raw
    facts = brain_get("factoids?select=id,fact,details,about,category,importance,seen_count,confidence,status,tags,embedding,updated_at&status=neq.deleted")
    nodes, vecs = [], {}
    for n in neur:
        st = n.get("status") or "active"
        if st in DEAD and n["slug"] not in need:
            continue
        text = " ".join(x for x in (n.get("title"), n.get("short"), n.get("long")) if x)
        nid = "n:" + n["slug"]
        nodes.append({"id": nid, "slug": n["slug"], "type": "neuron", "cat": (n.get("kind") or "rule").lower(),
                      "label": n.get("title") or n["slug"], "short": n.get("short") or n.get("summary_tldr") or "", "long": (n.get("long") or "")[:1500],
                      "chars": len(text), "weight": n.get("weight") or 0, "reads": n.get("read_count") or 0, "consults": n.get("consult_count_30d") or 0,
                      "reinforced": n.get("reinforcement_count") or 0, "violations": n.get("violation_count") or 0, "health": n.get("health_score"),
                      "tags": n.get("tags") or [], "boot": n.get("mandatory_at_boot"), "priority": n.get("nick_priority"), "updated": (n.get("updated_at") or "")[:10],
                      "status": st, "old": st in DEAD})
        v = _vec(n.get("embedding"))
        if v:
            vecs[nid] = v
    for f in facts:
        text = " ".join(x for x in (f.get("fact"), f.get("details")) if x)
        nid = f"f:{f['id']}"
        nodes.append({"id": nid, "type": "fact", "cat": "fact · " + (f.get("category") or "misc"), "label": (f.get("fact") or "")[:70],
                      "short": f.get("fact") or "", "long": (f.get("details") or "")[:1500], "chars": len(text), "weight": (f.get("importance") or 3) * 15,
                      "reads": f.get("seen_count") or 0, "about": f.get("about"), "confidence": f.get("confidence"), "tags": f.get("tags") or [],
                      "updated": (f.get("updated_at") or "")[:10]})
        v = _vec(f.get("embedding"))
        if v:
            vecs[nid] = v
    ids = {n["id"] for n in nodes}
    links = []
    for e in edges:
        a, b = "n:" + current(e["from_slug"]), "n:" + current(e["to_slug"])
        if a in ids and b in ids:
            links.append({"s": a, "t": b, "type": e.get("edge_type") or "link", "w": e.get("weight") or 1, "cofire": e.get("cofire_count") or 0, "note": e.get("note") or "", "kind": "synapse"})
    # meaning links: each memory's 3 closest neighbours by embedding (cosine >= .62)
    keys = list(vecs); seen = set()
    for i, a in enumerate(keys):
        va = vecs[a]; sims = []
        for b in keys:
            if b == a:
                continue
            sims.append((sum(x * y for x, y in zip(va, vecs[b])), b))
        sims.sort(reverse=True)
        for sim, b in sims[:3]:
            if sim < .62:
                break
            k = tuple(sorted((a, b)))
            if k in seen:
                continue
            seen.add(k); links.append({"s": a, "t": b, "type": "similar", "w": round(sim, 3), "kind": "meaning"})
    cats = collections.Counter(n["cat"] for n in nodes)
    NEURAL.update(data={"nodes": nodes, "links": links, "cats": dict(cats), "built": time.strftime("%H:%M:%S"),
                        "counts": {"neurons": sum(1 for n in nodes if n["type"] == "neuron"), "facts": sum(1 for n in nodes if n["type"] == "fact"),
                                   "synapses": sum(1 for l in links if l["kind"] == "synapse"), "meaning": sum(1 for l in links if l["kind"] == "meaning")}},
                  at=time.time(), err=None)
    LOG.info("neural map built: %s", NEURAL["data"]["counts"])


def neural_view(force=False):
    if force or not NEURAL["data"] or time.time() - NEURAL["at"] > 60:
        try:
            neural_build()
        except Exception as e:
            NEURAL["err"] = f"{type(e).__name__}: {e}"; NEURAL["at"] = time.time()
            LOG.warning("neural map failed: %s", e)
    return {"data": NEURAL["data"], "err": NEURAL["err"]}


def _parse_model_json(m):
    return {"models": [m]}


# ---------------------------------------------------------------- spawn tracker (kernel process events)
SPAWN = {"events": collections.deque(maxlen=200000), "forks": collections.deque(maxlen=200000), "method": "starting", "self": collections.deque(maxlen=20000)}


def _comm(pid):
    try:
        return open(f"/proc/{pid}/comm").read().strip()
    except Exception:
        return None


def _ppid(pid):
    try:
        st = open(f"/proc/{pid}/stat").read(); return int(st[st.rfind(")") + 2:].split()[1])
    except Exception:
        return None


def spawn_watch():
    """Linux proc connector: the kernel tells us about every exec, even ones that last a millisecond."""
    import socket as S, struct as T
    try:
        sk = S.socket(S.AF_NETLINK, S.SOCK_DGRAM, 11)          # NETLINK_CONNECTOR
        sk.bind((os.getpid(), 1))                               # CN_IDX_PROC
        msg = T.pack("=IHHII", 16 + 20 + 4, 3, 0, 0, os.getpid()) + T.pack("=IIIIHH", 1, 1, 0, 0, 4, 0) + T.pack("=I", 1)
        sk.send(msg)
        SPAWN["method"] = "kernel events (exact)"
    except Exception as e:
        SPAWN["method"] = f"polling (kernel feed unavailable: {e})"
        LOG.warning("spawn tracker: proc connector unavailable (%s), falling back to polling", e)
        return spawn_poll()
    me = os.getpid()
    while True:
        try:
            data = sk.recv(65536)
        except Exception:
            time.sleep(1); continue
        off = 0
        while off + 16 <= len(data):
            ln = T.unpack_from("=I", data, off)[0]
            body = data[off + 16 + 20: off + ln]
            off += max(ln, 16)
            if len(body) < 16:
                continue
            what = T.unpack_from("=I", body, 0)[0]
            now = time.time()
            if what == 0x1 and len(body) >= 32:                 # FORK
                SPAWN["forks"].append(now)
            elif what == 0x2 and len(body) >= 24:               # EXEC
                pid = T.unpack_from("=I", body, 16)[0]
                comm = _comm(pid) or "?"
                pp = _ppid(pid); pcomm = _comm(pp) if pp else "?"
                if pp == me:
                    SPAWN["self"].append(now)
                    pcomm = "MONOLITH dashboard"
                SPAWN["events"].append((now, comm, pcomm or "?"))


def spawn_poll():
    seen = set(os.listdir("/proc"))
    while True:
        time.sleep(0.2)
        cur = set(x for x in os.listdir("/proc") if x.isdigit())
        now = time.time()
        for p in cur - seen:
            comm = _comm(p) or "?"; pp = _ppid(p); pcomm = _comm(pp) if pp else "?"
            if pp == os.getpid():
                SPAWN["self"].append(now); pcomm = "MONOLITH dashboard"
            SPAWN["events"].append((now, comm, pcomm or "?"))
        seen = cur


def spawn_summary(window=60):
    now = time.time(); cut = now - window
    ev = [e for e in list(SPAWN["events"]) if e[0] >= cut]
    forks = sum(1 for t in list(SPAWN["forks"]) if t >= cut)
    mine = sum(1 for t in list(SPAWN["self"]) if t >= cut)
    c = collections.Counter((e[1], e[2]) for e in ev)
    top = [{"comm": k[0], "parent": k[1], "per_min": round(v * 60 / window, 1)} for k, v in c.most_common(12)]
    return {"method": SPAWN["method"], "exec_s": round(len(ev) / window, 1), "fork_s": round(forks / window, 1),
            "self_s": round(mine / window, 2), "top": top, "window": window}


# ---------------------------------------------------------------- Backups tab: snapshots, snapshot-now, restore USB
MINT = {"ver": "22.3", "file": "linuxmint-22.3-cinnamon-64bit.iso",
        "mirrors": ["https://mirrors.edge.kernel.org/linuxmint/stable/22.3/", "https://mirror.csclub.uwaterloo.ca/linuxmint/stable/22.3/",
                    "https://mirrors.layeronline.com/linuxmint/stable/22.3/"]}
ISO_DIR = f"{DATA}/rescue/iso"          # v27: Mint ISO lives in the rescue kit
OLD_ISO_DIR = f"{DATA}/data/iso"
SNAPSIZE = {}
USB_WRITE_LOCK = threading.Lock()
USB_SESSION = os.urandom(8).hex()
USBJOB = {"state": "idle", "stage": "", "pct": 0, "msg": "", "log": f"{LOG_DIR}/restore-usb.log", "started": None}
SNAPJOB = {"state": "idle", "msg": ""}


def _ulog(msg):
    USBJOB["msg"] = msg
    try:
        with open(USBJOB["log"], "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}\n")
        give_to_user(USBJOB["log"])
    except Exception:
        pass
    LOG.info("RESTORE-USB %s", msg)


def _backup_mount():
    """Mount the Timeshift backup drive read-only (or reuse an existing mount). Returns (path, mounted_by_us)."""
    conf = json.load(open(TS_CONF))
    real = os.path.realpath(f"/dev/disk/by-uuid/{conf['backup_device_uuid']}")
    mp = _mount_of(real)
    if mp:
        return mp, False, real
    mp = "/run/monolith-backup-ro"; os.makedirs(mp, exist_ok=True)
    r = subprocess.run(["mount", "-o", "ro", real, mp], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError("could not mount backup drive: " + r.stderr.strip())
    return mp, True, real


def snap_size_job(name):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}|ALL", name):
        return
    SNAPSIZE[name] = {"state": "measuring"}
    mp, mine, _ = None, False, None
    try:
        mp, mine, _ = _backup_mount()
        path = os.path.join(mp, "timeshift", "snapshots") if name == "ALL" else os.path.join(mp, "timeshift", "snapshots", name)
        out = subprocess.run(["du", "-sbx", path], capture_output=True, text=True, timeout=3600).stdout.split()
        SNAPSIZE[name] = {"state": "ok", "bytes": int(out[0]) if out else 0, "at": time.time()}
    except Exception as e:
        SNAPSIZE[name] = {"state": "error", "err": str(e)}
    finally:
        if mine:
            subprocess.run(["umount", mp], capture_output=True)


def usb_devices():
    try:
        j = json.loads(sh(["lsblk", "-J", "-b", "-o", "NAME,PATH,SIZE,TYPE,TRAN,RM,MODEL,SERIAL,VENDOR,MOUNTPOINTS,UUID"]) or "{}")
    except (ValueError, OSError):
        return []
    try:
        with open(TS_CONF) as f:
            backup_uuid = json.load(f).get("backup_device_uuid")
    except FileNotFoundError:
        backup_uuid = None
    except (ValueError, OSError, AttributeError):
        return []
    out = []
    for d in j.get("blockdevices", []):
        if d.get("type") != "disk" or d["name"].startswith(("nvme", "loop", "zram", "sr")):
            continue
        if d.get("tran") != "usb" and d.get("rm") not in (True, "1", 1):
            continue
        children = d.get("children") or []
        # An active mapper, RAID or LVM stack must be closed before this is a flash target.
        if any(c.get("type") != "part" or c.get("children") for c in children):
            continue
        nodes = [d, *children]
        if backup_uuid and any(n.get("uuid") == backup_uuid for n in nodes):
            continue
        mps = [m for n in nodes for m in (n.get("mountpoints") or []) if m]
        if any(m == "/" or m == "[SWAP]" or
               any(m == path or path.startswith(m + "/") for path in (HOME, DATA, STATE_DIR, LOG_DIR)) or
               m.partition("/")[2].split("/", 1)[0] in {"boot", "etc", "usr", "var", "home", "opt", "root"}
               for m in mps):
            continue
        try:
            with open(f"/sys/class/block/{d['name']}/diskseq") as f:
                seq = int(f.read())
        except (OSError, ValueError):
            continue
        out.append({"dev": d["path"], "name": d["name"], "size": int(d.get("size") or 0),
                    "model": " ".join(x for x in ((d.get("vendor") or "").strip(), (d.get("model") or "").strip()) if x) or "USB drive",
                    "serial": (d.get("serial") or "")[-6:], "mounted": mps, "attachment": f"{USB_SESSION}-{seq}"})
    return out


def _usb_target(dev, attachment):
    """Resolve the selected attachment again before each destructive stage."""
    for disk in usb_devices():
        if disk["dev"] == dev and disk["attachment"] == attachment:
            return disk
    raise RuntimeError("the selected USB drive changed or is in use by the system; select it again")


def _prepare_usb_target(dev, attachment):
    disk = _usb_target(dev, attachment)
    for mount in sorted(set(disk["mounted"]), key=len, reverse=True):
        _run(["umount", "--", mount], "unmounting the USB drive")
    if _usb_target(dev, attachment)["mounted"]:
        raise RuntimeError("the USB drive is still mounted; close its open files and try again")


def _iso_ready():
    os.makedirs(ISO_DIR, exist_ok=True); give_to_user(ISO_DIR)
    iso = os.path.join(ISO_DIR, MINT["file"])
    sums = None; 
    for m in MINT["mirrors"]:
        try:
            txt = urllib.request.urlopen(urllib.request.Request(m + "sha256sum.txt", headers={"User-Agent": "MONOLITH"}), timeout=30).read().decode()
            for l in txt.splitlines():
                if l.strip().endswith(MINT["file"]):
                    sums = l.split()[0].lower(); break
            if sums:
                break
        except Exception as e:
            _ulog(f"mirror {m} checksum list unavailable: {e}")
    if not sums:
        raise RuntimeError("could not get Linux Mint's official checksum from any mirror")
    def sha(fp):
        import hashlib
        h = hashlib.sha256(); done = 0; tot = os.path.getsize(fp)
        with open(fp, "rb") as f:
            for chunk in iter(lambda: f.read(8 << 20), b""):
                h.update(chunk); done += len(chunk); USBJOB["pct"] = round(100 * done / tot, 1)
        return h.hexdigest()
    if os.path.exists(iso):
        USBJOB["stage"] = "checking the saved Mint ISO"
        if sha(iso) == sums:
            _ulog("Mint ISO already downloaded and verified"); return iso
        _ulog("saved ISO did not match the checksum — downloading again"); os.remove(iso)
    USBJOB["stage"] = f"downloading Linux Mint {MINT['ver']} (about 3 GB)"
    urls = [m + MINT["file"] for m in MINT["mirrors"]]
    p = subprocess.Popen(["aria2c", "-c", "-x", "8", "-s", "8", "--file-allocation=none", "--summary-interval=2", "--console-log-level=warn",
                          "-d", ISO_DIR, "-o", MINT["file"]] + urls, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    for line in p.stdout:
        m = re.search(r"\((\d+)%\)", line)
        if m:
            USBJOB["pct"] = int(m.group(1))
    if p.wait() != 0 or not os.path.exists(iso):
        raise RuntimeError("Mint ISO download failed (see restore-usb.log)")
    USBJOB["stage"] = "verifying the Mint ISO checksum"
    if sha(iso) != sums:
        os.remove(iso); raise RuntimeError("downloaded ISO failed the SHA-256 check — deleted it, nothing was written")
    give_to_user(iso); _ulog("Mint ISO verified against the official SHA-256"); return iso


def _run(cmd, stage=None, timeout=None):
    if stage:
        USBJOB["stage"] = stage
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    _ulog(f"$ {' '.join(cmd)} -> {r.returncode} {r.stderr.strip()[-300:]}")
    if r.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed: {r.stderr.strip()[-200:]}")
    return r.stdout


def make_usb_job(dev, contents, snap, attachment):
    USBJOB.update(state="running", pct=0, started=time.time(), stage="starting", msg="")
    bmp, bmine = None, False; ump = "/run/monolith-usb-restore"
    mounted_usb = False
    try:
        _ulog(f"===== restore USB on {dev}, contents={contents} {snap or ''}")
        iso = _iso_ready()
        # 1. unmount anything on the stick
        _prepare_usb_target(dev, attachment)
        # 2. write the Mint live system
        USBJOB.update(stage="writing Linux Mint to the USB stick", pct=0)
        tot = os.path.getsize(iso)
        p = subprocess.Popen(["dd", f"if={iso}", f"of={dev}", "bs=4M", "conv=fsync", "oflag=direct", "status=progress"],
                             stderr=subprocess.PIPE, text=True)
        buf = ""
        while True:
            ch = p.stderr.read(1)
            if not ch:
                break
            buf += ch
            if ch in "\r\n":
                m = re.match(r"\s*(\d+) bytes", buf)
                if m:
                    USBJOB["pct"] = round(100 * int(m.group(1)) / tot, 1)
                buf = ""
        if p.wait() != 0:
            raise RuntimeError("writing the ISO failed")
        subprocess.run(["sync"]); _ulog("Mint live system written")
        if contents in ("snap", "all"):
            # 3. add a data partition after the ISO for the snapshots
            subprocess.run(["partprobe", dev], capture_output=True); time.sleep(2)
            _usb_target(dev, attachment)
            old_parts = set(_parts(dev))
            if not old_parts:
                raise RuntimeError("the Mint partition table is unavailable")
            start = (tot // 512) + 2048 * 64          # leave ~64 MiB gap after the ISO
            start -= start % 2048
            _run(["bash", "-c", f"echo 'start={start}, type=83' | sfdisk --no-reread --force --append {dev}"], "adding the MONOLITH-RESTORE partition")
            subprocess.run(["partprobe", dev], capture_output=True); time.sleep(3)
            _usb_target(dev, attachment)
            new_parts = set(_parts(dev)) - old_parts
            if len(new_parts) != 1:
                raise RuntimeError("could not identify one new snapshot partition; formatting stopped")
            part = new_parts.pop()
            _run(["mkfs.ext4", "-F", "-L", "MONOLITH-RESTORE", part], "formatting MONOLITH-RESTORE (ext4)", 900)
            os.makedirs(ump, exist_ok=True); _run(["mount", part, ump])
            mounted_usb = True
            bmp, bmine, _ = _backup_mount()
            src = os.path.join(bmp, "timeshift", "snapshots")
            dst = os.path.join(ump, "timeshift", "snapshots"); os.makedirs(dst, exist_ok=True)
            srcs = [os.path.join(src, snap)] if contents == "snap" else [src + "/"]
            USBJOB.update(stage=f"copying {'snapshot ' + snap if contents == 'snap' else 'ALL snapshots'} to the stick", pct=0)
            cmd = ["rsync", "-aHAX", "--numeric-ids", "--info=progress2", "--no-inc-recursive"] + srcs + [dst + "/" if contents == "all" else dst]
            pr = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            buf = ""
            while True:
                ch = pr.stdout.read(1)
                if not ch:
                    break
                buf += ch
                if ch in "\r\n":
                    m = re.search(r"(\d+)%", buf)
                    if m:
                        USBJOB["pct"] = int(m.group(1))
                    buf = ""
            if pr.wait() not in (0, 24):     # 24 = some files vanished during copy (fine for snapshots)
                raise RuntimeError("copying snapshots failed (see restore-usb.log)")
            open(os.path.join(ump, "README-RESTORE.txt"), "w").write(RESTORE_TXT)
            subprocess.run(["sync"]); _ulog("snapshots copied")
        USBJOB.update(state="done", stage="finished — the stick is ready", pct=100)
        _ulog("DONE: restore USB is ready")
    except Exception as e:
        USBJOB.update(state="failed", stage="FAILED: " + str(e))
        LOG.error("RESTORE-USB failed\n%s", traceback.format_exc()); _ulog("FAILED: " + str(e))
    finally:
        if mounted_usb:
            subprocess.run(["umount", ump], capture_output=True)
        if bmine and bmp:
            subprocess.run(["umount", bmp], capture_output=True)
        subprocess.run(["sync"])


RESTORE_TXT = """MONOLITH RESTORE STICK
======================
This stick boots Linux Mint (it has Timeshift built in) and carries MONOLITH's Timeshift snapshots.

TO RESTORE MONOLITH:
1. Plug in this stick, turn MONOLITH on and press F8 (ASUS boot menu). Pick the USB stick ("UEFI: ...").
2. Choose "Start Linux Mint". Wait for the desktop.
3. Open the menu, start Timeshift (it asks for no password in the live system).
4. Wizard: choose RSYNC. For the snapshot location pick MONOLITH-RESTORE (this stick) —
   or your BACKUP drive if it is plugged in and you want a newer snapshot.
5. Pick the snapshot (newest first), press Restore.
6. Target: choose MONOLITH's NVMe system partition for "/" (the 1 TB Predator drive). Keep the bootloader option ON.
7. Let it finish, remove the stick, reboot.

Your home folder files (~) are not in system snapshots by default — they live on the NVMe and on any
other backups you make. MONOLITH's brain dumps live in ~/monolith/backups.
"""


def make_usb(dev, contents, snap, confirm, kind="mint", attachment=""):
    if USB_WRITE_LOCK.locked():
        return "a restore USB is already being made"
    devs = {d["dev"]: d for d in usb_devices()}
    d = devs.get(dev)
    if not d:
        return "that device is not an allowed USB stick (only removable USB drives, never MONOLITH's disks)"
    if attachment != d["attachment"]:
        return "the selected USB drive changed; refresh Backups and select it again"
    want = f"ERASE {d['name']}"
    if (confirm or "").strip() != want:
        return f'type exactly:  {want}'
    if contents not in ("live", "snap", "all"):
        return "bad contents"
    if contents == "snap" and not re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}", snap or ""):
        return "pick a snapshot"
    if kind == "kit" and not kit_ventoy():
        return "get Ventoy into the rescue kit first (Backups → Rescue kit → Ventoy ⬇)"
    need = kit_bytes() + 1e9 if kind == "kit" else 3.2e9
    snapbytes = 0
    if contents in ("snap", "all"):
        sz = SNAPSIZE.get(snap if contents == "snap" else "ALL", {})
        if sz.get("state") != "ok":
            return "measure the snapshot size first (press 📏)"
        need += sz["bytes"] * 1.06 + 512 * 2**20; snapbytes = sz["bytes"]
    if d["size"] < need:
        return f"stick too small: needs {gbs(need)}, it is {gbs(d['size'])}"
    if not USB_WRITE_LOCK.acquire(blocking=False):
        return "a restore USB is already being made"

    def run():
        try:
            if kind == "kit":
                make_kit_usb_job(dev, contents, snap, snapbytes, attachment)
            else:
                make_usb_job(dev, contents, snap, attachment)
        finally:
            USB_WRITE_LOCK.release()

    try:
        threading.Thread(target=run, daemon=True, name="restore_usb").start()
    except Exception:
        USB_WRITE_LOCK.release()
        raise
    label = "🧰 RESCUE KIT stick" if kind == "kit" else "restore USB"
    return f"making the {label} on {d['model']} ({gbs(d['size'])}) — watch the progress below"


def snapshot_now(comment):
    if SNAPJOB["state"] == "running" or running("timeshift --create|timeshift-gtk"):
        return "Timeshift is already busy — try again when it finishes"
    c = re.sub(r"[^A-Za-z0-9 ._,:()-]", "", comment or "")[:80] or "from the MONOLITH dashboard"

    def job():
        SNAPJOB.update(state="running", msg="creating snapshot…")
        r = subprocess.run(["timeshift", "--create", "--comments", c, "--tags", "O", "--scripted"], capture_output=True, text=True, timeout=7200)
        ok = r.returncode == 0
        SNAPJOB.update(state="done" if ok else "failed", msg=("snapshot created" if ok else "FAILED: " + (r.stderr or r.stdout).strip()[-300:]))
        (LOG.info if ok else LOG.error)("SNAPSHOT %s: %s", "ok" if ok else "FAILED", (r.stdout + r.stderr)[-1500:])
        try:
            backup_once()
        except Exception:
            pass
    threading.Thread(target=job, daemon=True, name="snapshot_now").start()
    return f'snapshot started: "{c}" — Timeshift may take a few minutes'


def backups_view():
    b = dict(NERD.get("backup") or {})
    snaps = [dict(x) for x in (TS_LAST.get("snapshots") or [])]
    for x in snaps:
        x["size"] = SNAPSIZE.get(x["name"])
    return {"backup": b, "snapshots": snaps[::-1], "all_size": SNAPSIZE.get("ALL"), "usb": usb_devices(), "usbjob": {k: USBJOB[k] for k in ("state", "stage", "pct", "msg", "started")},
            "snapjob": SNAPJOB, "mint": MINT["ver"], "iso_saved": os.path.exists(os.path.join(ISO_DIR, MINT["file"])),
            "dumps": [{"file": os.path.basename(f), "size": os.path.getsize(f), "time": os.path.getmtime(f)} for f in sorted(
                set(glob.glob(f"{BACKUPS}/**/*.sql*", recursive=True) + glob.glob(f"{BACKUPS}/**/*.gz", recursive=True) + glob.glob(f"{BACKUPS}/**/*.dump", recursive=True)),
                key=os.path.getmtime)[-12:][::-1]],
            "restore_txt": RESTORE_TXT, "kit": kit_view()}


# ---------------------------------------------------------------- RESCUE KIT: every tool needed to maintain a PC, kept offline
KIT_DIR = f"{DATA}/rescue"
KIT_LOG = f"{LOG_DIR}/rescue-kit.log"
KIT_MAN = f"{KIT_DIR}/MANIFEST.json"
UA = {"User-Agent": "MONOLITH-dashboard"}
KIT_CATALOG = [
    {"id": "mint", "icon": "🐧", "name": f"Linux Mint {MINT['ver']} Cinnamon", "group": "Live OS · restore", "est": 2.9e9,
     "why": "Live desktop with Timeshift built in. Boot it to restore MONOLITH from a snapshot."},
    {"id": "zorin", "icon": "🟦", "name": "Zorin OS (your copy)", "group": "Live OS · reinstall", "est": 0, "local": True,
     "why": "MONOLITH's own operating system. Reinstall or boot it live. Copied from your drive."},
    {"id": "ventoy", "icon": "🧰", "name": "Ventoy for Linux", "group": "Stick maker", "est": 1.6e8,
     "why": "Makes one USB stick that boots ANY ISO here from a menu. Add tools later by just copying files on."},
    {"id": "rescuezilla", "icon": "🦖", "name": "Rescuezilla", "group": "Backup · clone", "est": 1.3e9,
     "why": "Point-and-click whole-disk image backup, restore and clone (Clonezilla compatible). Also has a file recovery tool."},
    {"id": "systemrescue", "icon": "🛠", "name": "SystemRescue", "group": "Repair", "est": 1.3e9,
     "why": "The repair toolbox: GParted, TestDisk/PhotoRec (undelete), ddrescue (dying disks), fsck, chroot, GRUB repair."},
    {"id": "memtest", "icon": "🧪", "name": "Memtest86+", "group": "Hardware test", "est": 3e7,
     "why": "Tests RAM for errors. Random crashes and freezes are often bad RAM."},
    {"id": "shredos", "icon": "🔥", "name": "ShredOS (nwipe)", "group": "Secure wipe", "est": 3e8,
     "why": "Securely erases whole disks before selling or recycling. ⚠ DESTROYS DATA. Only boot it on purpose."},
    {"id": "hirens", "icon": "🪟", "name": "Hiren's BootCD PE", "group": "Windows rescue", "est": 3.2e9,
     "why": "Windows rescue desktop for fixing Windows PCs: boot repair, lost passwords, malware scans, drivers."},
    {"id": "archwiki", "icon": "📖", "name": "ArchWiki (offline)", "group": "Manual", "est": 4e7,
     "why": "The best Linux how-to manual. Readable offline in Kiwix / MONOLITH's library."},
    {"id": "debs", "icon": "📦", "name": "Offline repair packages", "group": "Install with no internet", "est": 1.2e9,
     "why": "timeshift, gparted, testdisk, smartmontools, ddrescue, nvme-cli, GRUB/EFI tools, NVIDIA driver… plus every dependency."},
    {"id": "blueprint", "icon": "🗺", "name": "MONOLITH blueprint", "group": "Rebuild recipe", "est": 5e6,
     "why": "What's installed, disk layout, boot entries, services, Docker, models and MONOLITH's scripts — to rebuild MONOLITH exactly."},
]
KIT_IDS = [c["id"] for c in KIT_CATALOG]
KIT_DEBS = ("timeshift gparted gsmartcontrol testdisk gddrescue smartmontools nvme-cli rsync ntfs-3g exfatprogs dosfstools "
            "e2fsprogs btrfs-progs xfsprogs lvm2 cryptsetup mdadm parted gdisk fdisk efibootmgr os-prober mokutil "
            "grub-efi-amd64-bin grub-efi-amd64-signed shim-signed grub-pc-bin memtester stress-ng lm-sensors hdparm pv htop "
            "iotop ncdu partclone clonezilla fsarchiver f3 foremost inxi dmidecode hwinfo usbutils pciutils p7zip-full "
            "unzip zstd aria2 curl wget tmux mc nano vim-tiny borgbackup restic").split()
KITP = {}                       # live progress per item
KIT = {"queue": [], "cur": None, "found": [], "scan_at": None, "verify": {}}


def _klog(msg, err=False):
    try:
        with open(KIT_LOG, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {'ERROR ' if err else ''}{msg}\n")
        give_to_user(KIT_LOG)
    except Exception:
        pass
    (LOG.error if err else LOG.info)("RESCUE-KIT %s", msg)


def _kit_chown():
    try:
        import pwd
        pw = pwd.getpwnam(USER)
        subprocess.run(["chown", "-R", f"{pw.pw_uid}:{pw.pw_gid}", KIT_DIR], capture_output=True, timeout=120)
    except Exception:
        pass


def kit_manifest():
    try:
        return json.load(open(KIT_MAN))
    except Exception:
        return {"items": {}, "extras": {}}


def kit_save(man):
    os.makedirs(KIT_DIR, exist_ok=True)
    man["updated"] = time.time(); man["dashboard"] = VERSION
    save_json(KIT_MAN, man, indent=1)
    try:
        kit_write_readme(man)
    except Exception:
        LOG.error("kit readme\n%s", traceback.format_exc())
    _kit_chown()


def _jget(url, timeout=30):
    return json.loads(urllib.request.urlopen(urllib.request.Request(url, headers={**UA, "Accept": "application/vnd.github+json"}), timeout=timeout).read())


def _tget(url, timeout=30):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read().decode("utf-8", "replace")


def _gh_latest(repo, pick):
    """Latest GitHub release: returns (version, asset, sha256 or None) using GitHub's own asset digest or a checksum file in the release."""
    d = _jget(f"https://api.github.com/repos/{repo}/releases/latest")
    assets = d.get("assets") or []
    a = pick(assets)
    if not a:
        raise RuntimeError(f"{repo}: no matching file in release {d.get('tag_name')}")
    sha = (a.get("digest") or "").split("sha256:")[-1].lower() if (a.get("digest") or "").startswith("sha256:") else None
    if not sha:
        for s in assets:
            if re.search(r"(?i)sha256|sums?\.txt|checksum", s["name"]):
                try:
                    for l in _tget(s["browser_download_url"]).splitlines():
                        if l.strip().endswith(a["name"]) and re.match(r"^[0-9a-fA-F]{64}", l.strip()):
                            sha = l.split()[0].lower(); break
                except Exception:
                    pass
            if sha:
                break
    return d.get("tag_name", "?").lstrip("v"), a, sha


def kit_resolve(iid):
    """Find the newest official file + official checksum. Returns dict(ver, file, urls, sha, algo, post)."""
    if iid == "mint":
        for m in MINT["mirrors"]:
            try:
                for l in _tget(m + "sha256sum.txt").splitlines():
                    if l.strip().endswith(MINT["file"]):
                        return {"ver": MINT["ver"], "file": MINT["file"], "urls": [x + MINT["file"] for x in MINT["mirrors"]],
                                "sha": l.split()[0].lower(), "algo": "sha256", "src": "Linux Mint official sha256sum.txt"}
            except Exception as e:
                _klog(f"mint mirror {m}: {e}")
        raise RuntimeError("no Linux Mint mirror answered with a checksum")
    if iid == "ventoy":
        try:
            v, a, sha = _gh_latest("ventoy/Ventoy", lambda A: next((x for x in A if re.fullmatch(r"ventoy-[\d.]+-linux\.tar\.gz", x["name"])), None))
            sf = f"https://sourceforge.net/projects/ventoy/files/v{v}/{a['name']}/download"
            return {"ver": v, "file": a["name"], "urls": [a["browser_download_url"], sf], "sha": sha, "algo": "sha256", "post": "untar", "src": "GitHub ventoy/Ventoy"}
        except Exception as e:
            _klog(f"ventoy: GitHub unavailable ({e}) — using Ventoy's official SourceForge mirror")
            rss = _tget("https://sourceforge.net/projects/ventoy/rss?path=/")
            m = re.search(r"/files/v([\d.]+)/(ventoy-[\d.]+-linux\.tar\.gz)/download", rss)
            if not m:
                raise RuntimeError("Ventoy not found on GitHub or SourceForge")
            v, f = m.groups(); sha = None
            for l in _tget(f"https://sourceforge.net/projects/ventoy/files/v{v}/sha256.txt/download").splitlines():
                if l.strip().endswith(f):
                    sha = l.split()[0].lower()
            return {"ver": v, "file": f, "urls": [f"https://sourceforge.net/projects/ventoy/files/v{v}/{f}/download"], "sha": sha, "algo": "sha256", "post": "untar",
                    "src": "Ventoy official SourceForge mirror"}
    if iid == "rescuezilla":
        def pick(A):
            isos = [x for x in A if x["name"].endswith(".iso") and "64bit" in x["name"]]
            return next((x for x in isos if "noble" in x["name"]), None) or (isos[0] if isos else None)
        v, a, sha = _gh_latest("rescuezilla/rescuezilla", pick)
        return {"ver": v, "file": a["name"], "urls": [a["browser_download_url"]], "sha": sha, "algo": "sha256", "src": "GitHub rescuezilla/rescuezilla"}
    if iid == "shredos":
        def pick(A):
            ok = [x for x in A if "x86-64" in x["name"] or "x86_64" in x["name"]]
            return next((x for x in ok if x["name"].endswith(".iso")), None) or next((x for x in ok if x["name"].endswith(".img")), None)
        v, a, sha = _gh_latest("PartialVolume/shredos.x86_64", pick)
        return {"ver": v, "file": a["name"], "urls": [a["browser_download_url"]], "sha": sha, "algo": "sha256", "src": "GitHub PartialVolume/shredos.x86_64"}
    if iid == "systemrescue":
        page = _tget("https://www.system-rescue.org/Download/")
        m = re.search(r"systemrescue-(\d+\.\d+)-amd64\.iso", page)
        if not m:
            raise RuntimeError("could not read the SystemRescue download page")
        v = m.group(1); f = f"systemrescue-{v}-amd64.iso"
        sha = _tget(f"https://www.system-rescue.org/releases/{v}/{f}.sha256").split()[0].lower()
        return {"ver": v, "file": f, "urls": [f"https://fastly-cdn.system-rescue.org/releases/{v}/{f}",
                                              f"https://sourceforge.net/projects/systemrescuecd/files/sysresccd-x86/{v}/{f}/download"],
                "sha": sha, "algo": "sha256", "src": "system-rescue.org official .sha256"}
    if iid == "memtest":
        page = _tget("https://memtest.org/")
        m = re.search(r"/download/v([\d.]+)/(mt86plus_[\d.]+_x86_64\.iso\.zip)", page)
        if not m:
            raise RuntimeError("could not read memtest.org")
        v, f = m.group(1), m.group(2); sha = None
        for l in _tget(f"https://memtest.org/download/v{v}/sha256sum.txt").splitlines():
            if l.strip().endswith("/" + f) or l.strip().endswith(" " + f):
                sha = l.split()[0].lower()
        return {"ver": v, "file": f, "urls": [f"https://memtest.org/download/v{v}/{f}"], "sha": sha, "algo": "sha256", "post": "unzip", "src": "memtest.org sha256sum.txt"}
    if iid == "hirens":
        page = _tget("https://www.hirensbootcd.org/download/")
        m = re.search(r"SHA-?256.{0,400}?([a-f0-9]{64})", page, re.S | re.I) or re.search(r"\b([a-f0-9]{64})\b", page)
        vm = re.search(r"PE x64\s*\(v([\d.]+)\)", re.sub(r"<[^>]+>", " ", page))
        v = vm.group(1) if vm else "latest"
        return {"ver": v, "file": "HBCD_PE_x64.iso", "urls": ["https://www.hirensbootcd.org/files/HBCD_PE_x64.iso"],
                "sha": m.group(1).lower() if m else None, "algo": "sha256", "src": "hirensbootcd.org download page"}
    if iid == "archwiki":
        x = urllib.request.urlopen(urllib.request.Request("https://library.kiwix.org/catalog/v2/entries?q=archlinux&lang=eng", headers=UA), timeout=30).read().decode()
        m = re.search(r'href="([^"]*archlinux_en_all_maxi_[\d-]+\.zim)\.meta4"', x)
        if not m:
            raise RuntimeError("ArchWiki not found in the Kiwix catalog")
        meta = _tget(m.group(1) + ".meta4")
        sha = re.search(r'<hash type="sha-256">([0-9a-f]{64})</hash>', meta)
        urls = [u for u in re.findall(r"<url[^>]*>([^<]+\.zim)</url>", meta)][:6] or [m.group(1)]
        f = os.path.basename(m.group(1))
        return {"ver": re.search(r"(\d{4}-\d\d)", f).group(1), "file": f, "urls": urls, "sha": sha.group(1) if sha else None, "algo": "sha256", "src": "Kiwix catalog metalink"}
    raise RuntimeError("unknown item " + iid)


def _sha(fp, iid, algo="sha256"):
    import hashlib
    h = hashlib.new(algo); done = 0; tot = max(1, os.path.getsize(fp))
    with open(fp, "rb") as f:
        for chunk in iter(lambda: f.read(8 << 20), b""):
            h.update(chunk); done += len(chunk)
            if iid in KITP:
                KITP[iid]["pct"] = round(100 * done / tot, 1)
    return h.hexdigest()


def _pyget(iid, urls, dest_dir, fname):
    """Fallback when aria2c is missing: resumable single-stream download."""
    fp = os.path.join(dest_dir, fname); part = fp + ".part"; last = None
    for url in urls:
        try:
            have = os.path.getsize(part) if os.path.exists(part) else 0
            req = urllib.request.Request(url, headers={**UA, **({"Range": f"bytes={have}-"} if have else {})})
            with urllib.request.urlopen(req, timeout=60) as r:
                if have and r.status != 206:
                    have = 0
                tot = have + int(r.headers.get("Content-Length") or 0); t0 = time.time(); got = 0
                with open(part, "ab" if have else "wb") as f:
                    for chunk in iter(lambda: r.read(1 << 20), b""):
                        f.write(chunk); got += len(chunk)
                        if tot:
                            KITP[iid]["pct"] = round(100 * (have + got) / tot, 1)
                        KITP[iid]["speed"] = gbs(got / max(0.1, time.time() - t0)) + "/s"
            os.replace(part, fp); return
        except Exception as e:
            last = e; _klog(f"{iid}: {url} failed: {e}")
    raise RuntimeError(f"download failed from every source: {last}")


def _aria(iid, urls, dest_dir, fname):
    KITP[iid].update(state="downloading", pct=0, speed="")
    if not shutil.which("aria2c"):
        return _pyget(iid, urls, dest_dir, fname)
    p = subprocess.Popen(["aria2c", "-c", "-x", "8", "-s", "8", "--file-allocation=none", "--summary-interval=1", "--console-log-level=warn",
                          "--max-tries=5", "--retry-wait=5", "-d", dest_dir, "-o", fname] + urls,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    tailbuf = collections.deque(maxlen=12)
    for line in p.stdout:
        tailbuf.append(line.rstrip())
        m = re.search(r"\((\d+)%\)", line)
        if m:
            KITP[iid]["pct"] = int(m.group(1))
        s = re.search(r"DL:([\d.]+\w+)", line)
        if s:
            KITP[iid]["speed"] = s.group(1) + "/s"
        e = re.search(r"ETA:(\w+)", line)
        if e:
            KITP[iid]["eta"] = e.group(1)
    if p.wait() != 0:
        raise RuntimeError("download failed: " + " | ".join(list(tailbuf)[-3:])[-300:])


def _free_ok(need):
    os.makedirs(KIT_DIR, exist_ok=True)
    free = shutil.disk_usage(KIT_DIR).free
    if free < need + 20e9:
        raise RuntimeError(f"not enough disk space: needs {gbs(need)} and keeps 20 GB spare, only {gbs(free)} free")


def _retire(man, iid, keep):
    """A newer version arrived: move the old file into old/ (never deleted automatically)."""
    old = man["items"].get(iid) or {}
    for f in old.get("files", []):
        p = os.path.join(KIT_DIR, f["path"])
        if os.path.exists(p) and f["path"] not in keep:
            os.makedirs(f"{KIT_DIR}/old", exist_ok=True)
            shutil.move(p, f"{KIT_DIR}/old/{os.path.basename(p)}"); _klog(f"{iid}: kept the older {os.path.basename(p)} in old/")


def kit_get(iid):
    KITP[iid] = {"state": "resolving", "pct": 0, "msg": "finding the newest official version…", "at": time.time()}
    man = kit_manifest()
    try:
        if iid == "zorin":
            return _kit_local(man, iid, None)
        if iid == "debs":
            return _kit_debs(man)
        if iid == "blueprint":
            return _kit_blueprint(man)
        r = kit_resolve(iid)
        sub = "tools" if iid == "ventoy" else "docs" if iid == "archwiki" else "iso"
        dest = f"{KIT_DIR}/{sub}"; os.makedirs(dest, exist_ok=True)
        fp = os.path.join(dest, r["file"]); rel = f"{sub}/{r['file']}"
        cur = man["items"].get(iid) or {}
        if cur.get("ver") == r["ver"] and cur.get("ok") and all(os.path.exists(os.path.join(KIT_DIR, f["path"])) for f in cur.get("files", [])):
            KITP[iid] = {"state": "ready", "pct": 100, "msg": f"already newest ({r['ver']})"}; return
        est = next(c["est"] for c in KIT_CATALOG if c["id"] == iid)
        if not os.path.exists(fp):
            _free_ok(est)
        KITP[iid]["msg"] = f"version {r['ver']} · {r['src']}"
        _klog(f"{iid}: getting {r['file']} ({r['ver']}) from {r['urls'][0]} · checksum {'official' if r['sha'] else 'NOT PUBLISHED'}")
        if not os.path.exists(fp) or os.path.exists(fp + ".aria2"):
            _aria(iid, r["urls"], dest, r["file"])
        KITP[iid].update(state="verifying", pct=0, msg="checking SHA-256…")
        got = _sha(fp, iid)
        if r["sha"] and got != r["sha"]:
            os.remove(fp)
            raise RuntimeError(f"SHA-256 did not match the official one — deleted the bad file (got {got[:12]}…, want {r['sha'][:12]}…)")
        files = [{"path": rel, "size": os.path.getsize(fp), "sha256": got, "verified": "official" if r["sha"] else "computed (no official checksum published)"}]
        if r.get("post") == "untar":
            KITP[iid].update(state="extracting", msg="unpacking Ventoy…")
            out = f"{KIT_DIR}/tools/ventoy"; os.makedirs(out, exist_ok=True)
            subprocess.run(["tar", "-xzf", fp, "-C", out], check=True, capture_output=True, timeout=600)
            exe = sorted(glob.glob(f"{out}/ventoy-{r['ver']}/Ventoy2Disk.sh")) or sorted(glob.glob(f"{out}/*/Ventoy2Disk.sh"))
            if not exe:
                raise RuntimeError("Ventoy2Disk.sh not found after unpacking")
        if r.get("post") == "unzip":
            import zipfile
            with zipfile.ZipFile(fp) as z:
                isos = [n for n in z.namelist() if n.lower().endswith(".iso")]
                if not isos:
                    raise RuntimeError("no ISO inside the zip")
                tgt = os.path.join(dest, f"memtest86plus-{r['ver']}-x86_64.iso")
                with z.open(isos[0]) as src, open(tgt, "wb") as dst:
                    shutil.copyfileobj(src, dst)
            files.append({"path": f"{sub}/{os.path.basename(tgt)}", "size": os.path.getsize(tgt), "sha256": _sha(tgt, iid), "verified": "unpacked from the verified zip"})
        _retire(man, iid, {f["path"] for f in files})
        man["items"][iid] = {"ver": r["ver"], "files": files, "src": r["src"], "url": r["urls"][0], "at": time.time(), "ok": True}
        kit_save(man)
        KITP[iid] = {"state": "ready", "pct": 100, "msg": f"{r['ver']} · {files[0]['verified']}"}
        _klog(f"{iid}: READY {r['ver']} sha256 {got}")
    except Exception as e:
        KITP[iid] = {"state": "failed", "pct": 0, "msg": str(e)[:300]}
        _klog(f"{iid} FAILED: {e}\n{traceback.format_exc()}", err=True)
        with open(ERRLOG, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} RESCUE-KIT {iid} failed: {e}\n")


def kit_scan_isos():
    """Find every ISO on this PC (Zorin included). Skips system folders and the kit itself."""
    found = []
    prune = ["/proc", "/sys", "/dev", "/run", "/snap", "/var/lib/docker", "/var/snap", "/tmp", "/usr", "/var/cache", KIT_DIR, "*/timeshift", "*/.cache", "*/node_modules"]
    roots = [("/", True), (HOME, True)] + [(m, False) for m in glob.glob("/media/*/*") + glob.glob("/mnt/*") if os.path.ismount(m)]
    for root, xdev in roots:
        cmd = ["find", root] + (["-xdev"] if xdev else []) + ["("] + sum([["-path", p, "-o"] for p in prune], [])[:-1] + [")", "-prune", "-o",
              "-type", "f", "(", "-iname", "*.iso", "-o", "-iname", "*.img", ")", "-size", "+100M", "-print"]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=600).stdout
        except Exception:
            continue
        for p in out.splitlines():
            if "/timeshift/snapshots/" in p or "/.local/share/Trash" in p:
                continue
            try:
                st = os.stat(p); found.append({"path": p, "size": st.st_size, "mtime": st.st_mtime, "zorin": "zorin" in p.lower()})
            except Exception:
                pass
    KIT["found"] = sorted({f["path"]: f for f in found}.values(), key=lambda f: (-f["zorin"], -f["mtime"]))
    KIT["scan_at"] = time.time()
    _klog(f"ISO scan: {len(found)} found ({sum(f['zorin'] for f in found)} Zorin)")


def _kit_copy(iid, src, dst):
    if os.path.exists(dst) and os.path.getsize(dst) == os.path.getsize(src):
        return
    try:
        if os.stat(src).st_dev == os.stat(os.path.dirname(dst)).st_dev:
            os.link(src, dst); return          # same drive: hard link, takes no extra space
    except Exception:
        pass
    _free_ok(os.path.getsize(src))
    tot = os.path.getsize(src); done = 0
    with open(src, "rb") as a, open(dst + ".part", "wb") as b:
        for chunk in iter(lambda: a.read(8 << 20), b""):
            b.write(chunk); done += len(chunk); KITP[iid]["pct"] = round(100 * done / tot, 1)
    os.replace(dst + ".part", dst)


def _kit_local(man, iid, path):
    if not KIT["found"]:
        KITP[iid].update(msg="looking for ISOs on your drive…"); kit_scan_isos()
    if iid == "zorin":
        cand = [f for f in KIT["found"] if f["zorin"]]
        if not cand:
            raise RuntimeError("no Zorin OS ISO found on this PC. Put one anywhere in /home and press ⟳ scan")
        src = cand[0]["path"]
    else:
        if path not in {f["path"] for f in KIT["found"]}:
            raise RuntimeError("that file is not in the scanned ISO list")
        src = path
    sub = "iso" if iid == "zorin" else "iso/local"
    os.makedirs(f"{KIT_DIR}/{sub}", exist_ok=True)
    dst = f"{KIT_DIR}/{sub}/{os.path.basename(src)}"
    KITP[iid].update(state="downloading", msg="copying from your drive (hard link if same disk)")
    _kit_copy(iid, src, dst)
    KITP[iid].update(state="verifying", pct=0, msg="computing SHA-256…")
    got = _sha(dst, iid)
    rec = {"ver": re.sub(r"(?i)\.(iso|img)$", "", os.path.basename(src)), "files": [{"path": f"{sub}/{os.path.basename(src)}", "size": os.path.getsize(dst), "sha256": got,
           "verified": "computed (your own copy — compare with the maker's published SHA-256 when online)"}], "src": src, "at": time.time(), "ok": True}
    if iid == "zorin":
        _retire(man, iid, {rec["files"][0]["path"]}); man["items"]["zorin"] = rec
    else:
        man.setdefault("extras", {})[os.path.basename(src)] = rec
    kit_save(man)
    KITP[iid] = {"state": "ready", "pct": 100, "msg": f"{os.path.basename(src)} · sha256 {got[:12]}…"}
    _klog(f"{iid}: READY copied {src} sha256 {got}")


def _kit_debs(man):
    iid = "debs"; out = f"{KIT_DIR}/debs"; os.makedirs(out, exist_ok=True)
    want = list(KIT_DEBS)
    nv = sh(["bash", "-c", "dpkg-query -W -f='${Package} ${Status}\\n' 'nvidia-driver-*' 'nvidia-utils-*' 2>/dev/null | awk '/install ok installed/{print $1}'"]).split()
    want += nv
    avail = set(sh(["bash", "-c", "apt-cache pkgnames"], timeout=60).split())
    want = [w for w in want if w in avail]
    KITP[iid].update(state="resolving", msg=f"working out dependencies for {len(want)} tools…")
    deps = subprocess.run(["apt-cache", "depends", "--recurse", "--no-recommends", "--no-suggests", "--no-conflicts", "--no-breaks",
                           "--no-replaces", "--no-enhances", "--no-pre-depends"] + want, capture_output=True, text=True, timeout=300).stdout
    pkgs = sorted({l.strip() for l in deps.splitlines() if l and not l.startswith(" ") and not l.startswith("<")} & avail | set(want))
    _free_ok(1.5e9)
    KITP[iid].update(state="downloading", pct=0, msg=f"downloading {len(pkgs)} packages…")
    done = 0; bad = []
    for i in range(0, len(pkgs), 40):
        chunk = pkgs[i:i + 40]
        r = subprocess.run(["apt-get", "download", "-q"] + chunk, cwd=out, capture_output=True, text=True, timeout=1800)
        if r.returncode != 0:
            for p in chunk:
                if subprocess.run(["apt-get", "download", "-q", p], cwd=out, capture_output=True, text=True, timeout=600).returncode != 0:
                    bad.append(p)
        done += len(chunk); KITP[iid]["pct"] = round(100 * done / len(pkgs))
    # keep only the newest .deb of each package
    seen = {}
    for f in sorted(glob.glob(f"{out}/*.deb"), key=os.path.getmtime):
        seen.setdefault(os.path.basename(f).split("_")[0], []).append(f)
    for name, fs in seen.items():
        for f in fs[:-1]:
            os.makedirs(f"{KIT_DIR}/old/debs", exist_ok=True); shutil.move(f, f"{KIT_DIR}/old/debs/{os.path.basename(f)}")
    KITP[iid].update(state="verifying", msg="building the offline package index…")
    idx = subprocess.run(["apt-ftparchive", "packages", "."], cwd=out, capture_output=True, text=True, timeout=600)
    if idx.returncode == 0:
        open(f"{out}/Packages", "w").write(idx.stdout)
    open(f"{out}/WANTED.txt", "w").write("\n".join(want) + "\n")
    open(f"{out}/install-offline.sh", "w").write(INSTALL_OFFLINE)
    os.chmod(f"{out}/install-offline.sh", 0o755)
    debs = glob.glob(f"{out}/*.deb"); tot = sum(os.path.getsize(f) for f in debs)
    ubu = (sh(["bash", "-c", ". /etc/os-release; echo $UBUNTU_CODENAME $VERSION_CODENAME"]).split() or ["?"])[0]
    man["items"]["debs"] = {"ver": f"{len(debs)} packages · Ubuntu {ubu}", "files": [{"path": "debs/", "size": tot, "sha256": "(each .deb is signed by its repo; hashes in debs/Packages)",
                                                                                       "verified": "apt repository signatures"}], "at": time.time(), "ok": True, "missing": bad, "tools": want}
    kit_save(man)
    KITP[iid] = {"state": "ready", "pct": 100, "msg": f"{len(debs)} packages ({gbs(tot)})" + (f" · {len(bad)} not available" if bad else "")}
    _klog(f"debs: READY {len(debs)} packages {gbs(tot)}; unavailable: {' '.join(bad) or 'none'}")


def _scrub(txt):
    return re.sub(r"(?i)((?:key|token|secret|passw(?:or)?d|jwt|salt|auth)[\w-]*\s*[=:]\s*['\"]?)[A-Za-z0-9+/._\-]{12,}", r"\1***REMOVED***", txt)


def _kit_blueprint(man):
    iid = "blueprint"; out = f"{KIT_DIR}/blueprint"; os.makedirs(out, exist_ok=True)
    KITP[iid].update(state="downloading", msg="recording how MONOLITH is built…")
    cmds = {
        "os-release.txt": "cat /etc/os-release; uname -a", "hardware.txt": "inxi -Fxz 2>/dev/null || lscpu; lspci -nn; lsusb",
        "disks.txt": "lsblk -o NAME,SIZE,TYPE,FSTYPE,LABEL,UUID,MOUNTPOINTS; echo; blkid; echo; cat /etc/fstab; echo; df -hT -x tmpfs -x squashfs",
        "boot.txt": "efibootmgr -v 2>&1; echo; cat /etc/default/grub; echo; ls -la /boot /boot/efi/EFI 2>&1",
        "packages-manual.txt": "apt-mark showmanual", "packages-all.txt": "dpkg --get-selections",
        "apt-sources.txt": "cat /etc/apt/sources.list /etc/apt/sources.list.d/* 2>/dev/null",
        "snaps.txt": "snap list 2>&1", "flatpaks.txt": "flatpak list --app 2>&1",
        "services-enabled.txt": "systemctl list-unit-files --state=enabled --no-pager", "user-services.txt": f"ls -la {HOME}/.config/autostart {HOME}/.config/systemd/user 2>&1",
        "docker.txt": "docker ps -a --format '{{.Names}}  {{.Image}}  {{.Status}}  {{.Ports}}' 2>&1; echo; docker images 2>&1; echo; docker volume ls 2>&1",
        "ollama-models.txt": "ollama list 2>&1 || snap run ollama list 2>&1", "gpu.txt": "nvidia-smi 2>&1; echo; nvidia-smi -q | head -40 2>&1",
        "crontabs.txt": f"echo '# root'; crontab -l 2>&1; echo '# {USER}'; crontab -u {USER} -l 2>&1",
        "timeshift.json": "cat /etc/timeshift/timeshift.json", "network.txt": "ip -br addr; echo; ss -ltnp",
    }
    for i, (f, c) in enumerate(cmds.items()):
        try:
            txt = subprocess.run(["bash", "-c", c], capture_output=True, text=True, timeout=60).stdout
        except Exception as e:
            txt = f"(failed: {e})"
        open(f"{out}/{f}", "w").write(_scrub(txt)); KITP[iid]["pct"] = round(80 * (i + 1) / len(cmds))
    for sub in ("apps", "scripts"):
        src = f"{DATA}/{sub}"
        if not os.path.isdir(src):
            continue
        for fp in glob.glob(f"{src}/**/*", recursive=True):
            if os.path.isfile(fp) and os.path.getsize(fp) < 5e6 and re.search(r"\.(py|sh|desktop|service|json|md|txt|ya?ml|conf)$", fp):
                rel = os.path.relpath(fp, f"{DATA}"); dst = f"{out}/monolith/{rel}"
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                try:
                    open(dst, "w").write(_scrub(open(fp, errors="replace").read()))
                except Exception:
                    pass
    apps_dir = os.path.join(out, "monolith", "apps")
    os.makedirs(apps_dir, exist_ok=True)
    # The running program is the reinstall source. Redacting executable syntax breaks it.
    shutil.copyfile(__file__, os.path.join(apps_dir, "monolith-dashboard.py"))
    open(f"{out}/REBUILD.txt", "w").write(REBUILD_TXT)
    tot = sum(os.path.getsize(f) for f in glob.glob(f"{out}/**/*", recursive=True) if os.path.isfile(f))
    man["items"]["blueprint"] = {"ver": time.strftime("%Y-%m-%d %H:%M"), "files": [{"path": "blueprint/", "size": tot, "sha256": "(text files)", "verified": "generated on this PC"}],
                                 "at": time.time(), "ok": True}
    kit_save(man)
    KITP[iid] = {"state": "ready", "pct": 100, "msg": f"recorded {len(cmds)} sections + MONOLITH scripts (secrets removed)"}
    _klog("blueprint: READY")


def kit_verify():
    man = kit_manifest(); res = {}
    for iid, rec in list(man["items"].items()) + [("extra:" + k, v) for k, v in man.get("extras", {}).items()]:
        for f in rec.get("files", []):
            p = os.path.join(KIT_DIR, f["path"])
            if f["path"].endswith("/"):
                res[f["path"]] = "ok" if os.path.isdir(p) else "missing"; continue
            if not os.path.exists(p):
                res[f["path"]] = "missing"; continue
            KITP.setdefault(iid, {"state": "verifying", "pct": 0, "msg": ""}).update(state="verifying", msg="re-checking SHA-256…")
            res[f["path"]] = "ok" if _sha(p, iid) == f["sha256"] else "CORRUPT"
            KITP[iid].update(state="ready" if res[f["path"]] == "ok" else "failed", pct=100 if res[f["path"]] == "ok" else 0,
                             msg="verified ✓ " + time.strftime("%H:%M") if res[f["path"]] == "ok" else f"{f['path']} is CORRUPT — press ⬇ to get it again")
    KIT["verify"] = {"at": time.time(), "res": res}
    bad = [k for k, v in res.items() if v != "ok"]
    _klog(f"verify: {len(res) - len(bad)} ok, {len(bad)} bad {bad}", err=bool(bad))


def kit_tick():
    if KIT["scan_at"] is None or time.time() - KIT["scan_at"] > 6 * 3600:
        KIT["scan_at"] = time.time(); kit_scan_isos()
    if not KIT["queue"]:
        return
    job = KIT["queue"].pop(0); KIT["cur"] = job
    try:
        if job == "verify":
            kit_verify()
        elif job == "scan":
            kit_scan_isos()
        elif job.startswith("local:"):
            KITP[job] = {"state": "resolving", "pct": 0, "msg": "", "at": time.time()}
            try:
                _kit_local(kit_manifest(), job, job[6:])
            except Exception as e:
                KITP[job] = {"state": "failed", "pct": 0, "msg": str(e)}; _klog(f"{job} FAILED: {e}", err=True)
        else:
            kit_get(job)
    finally:
        KIT["cur"] = None
    _kit_chown()


def kit_action(action, ids):
    if action == "get":
        ids = KIT_IDS if ids == ["all"] else [i for i in ids if i in KIT_IDS]
        new = [i for i in ids if i not in KIT["queue"] and i != KIT["cur"]]
        for i in new:
            KIT["queue"].append(i); KITP[i] = {"state": "queued", "pct": 0, "msg": "waiting its turn (one at a time)"}
        return f"queued {len(new)} item(s) for the rescue kit" if new else "already queued"
    if action == "add":
        p = ids[0] if ids else ""
        if p not in {f["path"] for f in KIT["found"]}:
            return "pick a file from the found list"
        KIT["queue"].append("local:" + p); KITP["local:" + p] = {"state": "queued", "pct": 0, "msg": "waiting"}
        return "adding " + os.path.basename(p)
    if action in ("verify", "scan"):
        if action not in KIT["queue"]:
            KIT["queue"].append(action)
        return "verifying every file against its SHA-256…" if action == "verify" else "scanning your drives for ISOs…"
    if action == "cancel":
        n = len(KIT["queue"]); KIT["queue"].clear()
        for k, v in KITP.items():
            if v.get("state") == "queued":
                v.update(state="idle", msg="cancelled")
        return f"cancelled {n} waiting item(s); the one running finishes"
    if action == "open":
        os.makedirs(KIT_DIR, exist_ok=True); _kit_chown(); return open_folder(KIT_DIR)
    return "unknown kit action"


def kit_isos():
    """Every bootable image in the kit (for the Ventoy stick)."""
    man = kit_manifest(); out = []
    for iid, rec in list(man["items"].items()) + list(man.get("extras", {}).items()):
        for f in rec.get("files", []):
            if re.search(r"\.(iso|img)$", f["path"], re.I) and os.path.exists(os.path.join(KIT_DIR, f["path"])):
                out.append({"id": iid, "path": os.path.join(KIT_DIR, f["path"]), "size": f["size"]})
    return out


def kit_ventoy():
    ex = sorted(glob.glob(f"{KIT_DIR}/tools/ventoy/ventoy-*/Ventoy2Disk.sh"), key=lambda p: [int(x) if x.isdigit() else 0 for x in re.findall(r"\d+", p)])
    return ex[-1] if ex else None


def kit_bytes():
    tot = 0
    for d in ("iso", "tools", "debs", "docs", "blueprint"):
        for fp in glob.glob(f"{KIT_DIR}/{d}/**/*", recursive=True):
            if os.path.isfile(fp) and not fp.endswith((".aria2", ".part")):
                tot += os.path.getsize(fp)
    return tot


def kit_view():
    man = kit_manifest(); rows = []
    for c in KIT_CATALOG:
        rec = man["items"].get(c["id"]) or {}
        live = KITP.get(c["id"]) or {}
        have = bool(rec.get("ok")) and all(os.path.exists(os.path.join(KIT_DIR, f["path"])) for f in rec.get("files", []))
        state = live.get("state") or ("ready" if have else "missing")
        if state == "idle":
            state = "ready" if have else "missing"
        rows.append({**{k: c[k] for k in ("id", "icon", "name", "group", "why", "est")}, "state": state, "pct": live.get("pct", 100 if have else 0),
                     "msg": live.get("msg") or (f"{rec['files'][0]['verified']}" if have else ""), "speed": live.get("speed", ""), "eta": live.get("eta", ""),
                     "ver": rec.get("ver"), "size": sum(f.get("size", 0) for f in rec.get("files", [])) if have else 0, "at": rec.get("at")})
    extras = [{"name": k, "size": sum(f["size"] for f in v["files"]), "src": v.get("src")} for k, v in man.get("extras", {}).items()]
    inkit = {v.get("src") for v in list(man["items"].values()) + list(man.get("extras", {}).values())}
    found = [{**f, "inkit": f["path"] in inkit, "job": KITP.get("local:" + f["path"])} for f in KIT["found"][:30]]
    try:
        free = shutil.disk_usage(KIT_DIR if os.path.isdir(KIT_DIR) else HOME).free
    except Exception:
        free = 0
    return {"dir": KIT_DIR, "rows": rows, "extras": extras, "found": found, "scan_at": KIT["scan_at"], "queue": KIT["queue"], "cur": KIT["cur"],
            "bytes": kit_bytes(), "iso_bytes": sum(x["size"] for x in kit_isos()), "ventoy": bool(kit_ventoy()), "free": free,
            "ready": sum(r["state"] == "ready" for r in rows), "total": len(rows), "verify": KIT["verify"], "updated": man.get("updated")}


INSTALL_OFFLINE = r"""#!/bin/bash
# MONOLITH rescue kit — install repair tools with NO internet.
# Usage:  sudo ./install-offline.sh            (installs every tool in WANTED.txt)
#         sudo ./install-offline.sh gparted    (installs just the ones you name)
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
PKGS="$*"; [ -z "$PKGS" ] && PKGS="$(cat "$DIR/WANTED.txt")"
if [ -f "$DIR/Packages" ]; then
  echo "deb [trusted=yes] file:$DIR ./" > /etc/apt/sources.list.d/monolith-rescue-kit.list
  apt-get update -o Dir::Etc::sourcelist=sources.list.d/monolith-rescue-kit.list -o Dir::Etc::sourceparts=- -o APT::Get::List-Cleanup=0 || true
  apt-get install -y --no-download $PKGS || apt-get install -y $PKGS
  rm -f /etc/apt/sources.list.d/monolith-rescue-kit.list
else
  apt-get install -y "$DIR"/*.deb
fi
echo "done."
"""

REBUILD_TXT = """MONOLITH BLUEPRINT — how to rebuild this PC exactly
====================================================
1. Install Zorin OS from the stick (iso/zorin*.iso) — or restore a Timeshift snapshot with Linux Mint live (faster, keeps everything).
2. Repo sources: apt-sources.txt.  Reinstall your apps:   sudo apt install $(cat packages-manual.txt)
   Offline instead:  sudo ../debs/install-offline.sh
3. Snaps: snaps.txt (sudo snap install ollama …).  Flatpaks: flatpaks.txt.
4. Docker: docker.txt lists containers (Open WebUI on --network=host port 8080, Supabase brain on 8000). Volumes hold their data —
   MONOLITH's brain dumps are in ~/monolith/backups.
5. Ollama models: ollama-models.txt (pull them again, or copy ~/monolith/models/backup).
6. MONOLITH's own code: monolith/apps and monolith/scripts (secrets were removed — re-enter keys from your password manager).
   Dashboard:  sudo python3 monolith/apps/monolith-dashboard.py --install
7. Disks and boot: disks.txt, boot.txt, timeshift.json.
"""


def kit_write_readme(man):
    lines = ["MONOLITH RESCUE KIT", "=" * 19, f"Folder: {KIT_DIR}    Updated: {time.strftime('%Y-%m-%d %H:%M')}    Made by the MONOLITH dashboard {VERSION}", "",
             "EVERYTHING NEEDED TO MAINTAIN A PC, OFFLINE. Every download was checked against the maker's official SHA-256.", "",
             "WHAT'S HERE"]
    for c in KIT_CATALOG:
        rec = man["items"].get(c["id"])
        lines.append(f"  [{'x' if rec and rec.get('ok') else ' '}] {c['name']}  ({c['group']})" + (f"  — {rec['ver']}" if rec else ""))
        lines.append(f"        {c['why']}")
        for f in (rec or {}).get("files", []):
            lines.append(f"        {f['path']}  {gbs(f['size'])}  sha256 {f['sha256']}  [{f['verified']}]")
    for k, v in man.get("extras", {}).items():
        lines.append(f"  [x] {k}  (your extra ISO, from {v.get('src')})")
    lines += ["", "MAKE A BOOT STICK (no internet needed)",
              "  Easiest: MONOLITH dashboard → Backups → 🔌 Make restore USB stick → 🧰 Full rescue kit.",
              "  By hand:  cd tools/ventoy/ventoy-*/ && sudo ./Ventoy2Disk.sh -I -s /dev/sdX   (sdX = the USB stick! check with lsblk)",
              "            then copy the .iso files from iso/ onto the stick's big 'Ventoy' partition. Boot it and pick from the menu.",
              "  GUI:      tools/ventoy/ventoy-*/VentoyGUI.x86_64",
              "  Secure Boot: first boot of a Ventoy stick shows a blue screen — choose Enroll key → from disk → ENROLL_THIS_KEY_IN_MOKMANAGER.cer, reboot.",
              "", "BOOT MONOLITH FROM USB: power on, press F8 (ASUS boot menu), pick 'UEFI: <your stick>'.", "",
              "WHICH TOOL FOR WHICH PROBLEM",
              "  Won't boot after an update ............ Linux Mint → Timeshift → restore newest snapshot (see README-RESTORE on the stick)",
              "  Deleted files / broken partitions ..... SystemRescue → testdisk / photorec   (copy recovered files to ANOTHER disk)",
              "  Disk dying (clicks, SMART errors) ..... SystemRescue → ddrescue the whole disk to a new one FIRST, then repair the copy",
              "  Clone / image a whole disk ............ Rescuezilla",
              "  Random freezes, crashes ............... Memtest86+ (let it run 2+ passes)",
              "  GRUB / EFI boot broken ................ SystemRescue or Mint live → chroot, grub-install, update-grub  (blueprint/boot.txt has the old layout)",
              "  Fix a Windows PC ...................... Hiren's BootCD PE",
              "  Selling / recycling a disk ............ ShredOS  (⚠ wipes EVERYTHING on the disks you pick)",
              "  Reinstall MONOLITH from zero .......... Zorin ISO, then blueprint/REBUILD.txt",
              "  Install repair tools with no internet . sudo debs/install-offline.sh",
              "  How do I…? ............................ docs/archlinux_*.zim in Kiwix (MONOLITH's library at localhost:8890)", "",
              "CHECK THE KIT:  sha256sum -c SHA256SUMS      (or dashboard → Backups → ✔ verify)",
              "Older versions are moved to old/ when a newer one arrives. They are never deleted automatically."]
    open(f"{KIT_DIR}/README.txt", "w").write("\n".join(lines) + "\n")
    sums = []
    for rec in list(man["items"].values()) + list(man.get("extras", {}).values()):
        for f in rec.get("files", []):
            if re.fullmatch(r"[0-9a-f]{64}", f.get("sha256", "")):
                sums.append(f"{f['sha256']}  {f['path']}")
    open(f"{KIT_DIR}/SHA256SUMS", "w").write("\n".join(sums) + "\n")


# ---- Ventoy-based offline rescue stick
def _parts(dev):
    out = sh(["lsblk", "-lnpo", "NAME,TYPE", dev]).splitlines()
    return [l.split()[0] for l in out if l.split()[1:] == ["part"]]


def _copy_snaps(part, contents, snap, ump):
    """Format `part` as MONOLITH-RESTORE and copy one/all Timeshift snapshots onto it (keeps hard links)."""
    _run(["mkfs.ext4", "-F", "-L", "MONOLITH-RESTORE", part], "formatting MONOLITH-RESTORE (ext4)", 900)
    os.makedirs(ump, exist_ok=True); _run(["mount", part, ump])
    bmp, bmine = None, False
    try:
        bmp, bmine, _ = _backup_mount()
        src = os.path.join(bmp, "timeshift", "snapshots")
        dst = os.path.join(ump, "timeshift", "snapshots"); os.makedirs(dst, exist_ok=True)
        srcs = [os.path.join(src, snap)] if contents == "snap" else [src + "/"]
        USBJOB.update(stage=f"copying {'snapshot ' + snap if contents == 'snap' else 'ALL snapshots'} to the stick", pct=0)
        _rsync_progress(["rsync", "-aHAX", "--numeric-ids", "--info=progress2", "--no-inc-recursive"] + srcs + [dst + "/" if contents == "all" else dst], ok=(0, 24))
        open(os.path.join(ump, "README-RESTORE.txt"), "w").write(RESTORE_TXT)
        subprocess.run(["sync"]); _ulog("snapshots copied")
    finally:
        subprocess.run(["umount", ump], capture_output=True)
        if bmine:
            subprocess.run(["umount", bmp], capture_output=True)


def _rsync_progress(cmd, ok=(0,)):
    pr = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    buf = ""; last = collections.deque(maxlen=6)
    while True:
        ch = pr.stdout.read(1)
        if not ch:
            break
        buf += ch
        if ch in "\r\n":
            m = re.search(r"(\d+)%", buf)
            if m:
                USBJOB["pct"] = int(m.group(1))
            elif buf.strip():
                last.append(buf.strip())
            buf = ""
    if pr.wait() not in ok:
        raise RuntimeError(f"copy failed: {' | '.join(last)[-200:]}")


def make_kit_usb_job(dev, contents, snap, snapbytes, attachment):
    USBJOB.update(state="running", pct=0, started=time.time(), stage="starting", msg="")
    kmp, ump = "/run/monolith-usb-kit", "/run/monolith-usb-restore"
    try:
        vsh = kit_ventoy()
        if not vsh:
            raise RuntimeError("Ventoy is not in the rescue kit yet — press ⬇ on Ventoy first")
        _ulog(f"===== RESCUE-KIT stick on {dev}, snapshots={contents} {snap or ''}, ventoy={vsh}")
        miss = [t for t in ("mkfs.vfat", "sfdisk", "mkfs.ext4", "rsync", "partprobe") if not shutil.which(t)]
        if miss:
            raise RuntimeError("missing tools: " + " ".join(miss) + " — run: sudo apt install dosfstools fdisk e2fsprogs rsync parted")
        _prepare_usb_target(dev, attachment)
        reserve = 0 if contents == "live" else int(snapbytes * 1.06 / 2**20) + 512
        USBJOB.update(stage="installing Ventoy on the stick (boot menu for every tool)", pct=5)
        cmd = ["bash", vsh, "-I", "-s", "-L", "MONOLITHKIT"] + (["-r", str(reserve)] if reserve else []) + [dev]
        r = subprocess.run(cmd, input="y\ny\n", capture_output=True, text=True, cwd=os.path.dirname(vsh), timeout=900)
        _ulog(f"$ {' '.join(cmd)} -> {r.returncode}\n{(r.stdout + r.stderr)[-1200:]}")
        if r.returncode != 0 or "success" not in (r.stdout + r.stderr).lower():
            raise RuntimeError("Ventoy install failed (see restore-usb.log)")
        subprocess.run(["partprobe", dev], capture_output=True); time.sleep(3)
        _usb_target(dev, attachment)
        parts = _parts(dev)
        if not parts:
            raise RuntimeError("Ventoy partition did not appear")
        os.makedirs(kmp, exist_ok=True); USBJOB["stage"] = "opening the stick"
        r = subprocess.run(["mount", "-t", "exfat", parts[0], kmp], capture_output=True, text=True)
        if r.returncode != 0 and shutil.which("mount.exfat-fuse"):
            r = subprocess.run(["mount.exfat-fuse", parts[0], kmp], capture_output=True, text=True)
        _ulog(f"mount {parts[0]} -> {r.returncode} {r.stderr.strip()[-200:]}")
        if r.returncode != 0:
            raise RuntimeError("cannot open the stick's exFAT partition — run: sudo apt install exfat-fuse exfatprogs")
        try:
            os.makedirs(f"{kmp}/ISO", exist_ok=True)
            isos = kit_isos()
            USBJOB.update(stage=f"copying {len(isos)} bootable tools + the whole kit to the stick", pct=0)
            _rsync_progress(["rsync", "-rt", "--no-perms", "--no-owner", "--no-group", "--modify-window=2", "--info=progress2"] + [x["path"] for x in isos] + [f"{kmp}/ISO/"])
            USBJOB.update(stage="copying tools, offline packages, manual and blueprint", pct=0)
            os.makedirs(f"{kmp}/MONOLITH-KIT", exist_ok=True)
            src = [p for p in (f"{KIT_DIR}/{d}" for d in ("tools", "debs", "docs", "blueprint")) if os.path.exists(p)] + \
                  [p for p in (f"{KIT_DIR}/README.txt", KIT_MAN, f"{KIT_DIR}/SHA256SUMS") if os.path.exists(p)]
            _rsync_progress(["rsync", "-rt", "--no-perms", "--no-owner", "--no-group", "--modify-window=2", "--info=progress2", "--exclude=*.aria2"] + src + [f"{kmp}/MONOLITH-KIT/"])
            man = kit_manifest(); names = {c["id"]: c["name"] for c in KIT_CATALOG}
            order = {c["id"]: i for i, c in enumerate(KIT_CATALOG)}
            alias = [{"image": "/ISO/" + os.path.basename(x["path"]),
                      "alias": ("⚠ WIPES DISKS ⚠  " if x["id"] == "shredos" else "") + f"{names.get(x['id'], 'Extra')} — {os.path.basename(x['path'])}"}
                     for x in sorted(isos, key=lambda x: order.get(x["id"], 50))]
            os.makedirs(f"{kmp}/ventoy", exist_ok=True)
            json.dump({"control": [{"VTOY_DEFAULT_SEARCH_ROOT": "/ISO"}, {"VTOY_TREE_VIEW_MENU_STYLE": "0"}], "menu_alias": alias,
                       "theme": {"display_mode": "GUI"}}, open(f"{kmp}/ventoy/ventoy.json", "w"), indent=1)
            open(f"{kmp}/README-RESTORE.txt", "w").write(RESTORE_TXT)
            subprocess.run(["sync"]); _ulog(f"kit copied: {len(isos)} ISOs + tools ({man.get('updated')})")
        finally:
            subprocess.run(["umount", kmp], capture_output=True)
        if contents in ("snap", "all"):
            _usb_target(dev, attachment)
            _run(["bash", "-c", f"echo ',,83' | sfdisk --no-reread --force --append {dev}"], "adding the MONOLITH-RESTORE partition in the reserved space")
            subprocess.run(["partprobe", dev], capture_output=True); time.sleep(3)
            new = [p for p in _parts(dev) if p not in parts]
            _usb_target(dev, attachment)
            if len(new) != 1:
                raise RuntimeError("could not identify one new snapshot partition; formatting stopped")
            _copy_snaps(new[0], contents, snap, ump)
        USBJOB.update(state="done", stage="finished — the rescue stick is ready (boot it with F8)", pct=100)
        _ulog("DONE: rescue kit stick is ready")
    except Exception as e:
        USBJOB.update(state="failed", stage="FAILED: " + str(e))
        LOG.error("RESCUE STICK failed\n%s", traceback.format_exc()); _ulog("FAILED: " + str(e))
    finally:
        subprocess.run(["sync"])



LOG_ROOTS = [LOG_DIR, KIWIX, BACKUP, GUTEN]


LOGCACHE = {}


def list_logs(hours=12):
    out = []; cutoff = time.time() - hours * 3600 if hours else 0
    for root in LOG_ROOTS:
        for f in glob.glob(f"{root}/*.log") + glob.glob(f"{root}/*.log.[0-9]"):
            try:
                st = os.stat(f)
                if st.st_mtime < cutoff:
                    continue
                ck = (st.st_mtime, st.st_size)
                c = LOGCACHE.get(f)
                if not c or c[0] != ck:
                    txt = tail(f, 400)
                    if os.path.basename(f) == "dashboard.log":
                        errs = sum(1 for l in txt.splitlines() if " ERROR " in l or " WARNING " in l)
                    else:
                        errs = sum(1 for l in txt.splitlines() if ERR.search(l) and not NOISE.search(l))
                    LOGCACHE[f] = c = (ck, errs)
                out.append({"path": f, "short": f.replace(HOME, "~"), "group": os.path.dirname(f).replace(HOME, "~"),
                            "size": st.st_size, "mtime": st.st_mtime, "errors": c[1]})
            except Exception:
                pass
    out.sort(key=lambda x: -x["mtime"])
    return out


def _allowed_log(path):
    real = os.path.realpath(path)
    ok = any(real.startswith(os.path.realpath(r) + "/") for r in LOG_ROOTS) and re.search(r"\.log(\.\d)?$", real)
    if not ok:
        LOG.warning("refused log read: %s", path)
    return real if ok else None


def read_log(path, n):
    real = _allowed_log(path)
    return ANSI.sub("", tail(real, max(10, min(n, 5000)))) if real else "(not allowed)"


PENDING_FILE = f"{STATE_DIR}/pending-books.json"


def load_pending():
    try:
        return json.load(open(PENDING_FILE))
    except Exception:
        return {}


def save_pending(p):
    try:
        save_json(PENDING_FILE, p, indent=1)
    except Exception:
        LOG.error("save pending failed\n%s", traceback.format_exc())


def clear_logs():
    """Copy every log to ~/monolith/logs/archive/<stamp>/ then empty it in place (running writers keep working)."""
    # remember books that still aren't done, so clearing logs doesn't hide them
    pend = load_pending()
    for e in STATE.get("errors", []):
        if e.get("book") and e.get("status") in ("failed", "unfinished"):
            pend[e["book"]] = {"since": time.strftime("%Y-%m-%d %H:%M"), "why": e.get("note", ""), "last_error": (e.get("lines") or [""])[-1]}
    save_pending(pend)
    stamp = time.strftime("%Y-%m-%d_%H%M%S"); arch = f"{LOG_DIR}/archive/{stamp}"
    os.makedirs(arch, exist_ok=True); n = 0; total = 0
    for root in LOG_ROOTS:
        for f in glob.glob(f"{root}/*.log") + glob.glob(f"{root}/*.log.[0-9]"):
            try:
                sub = os.path.join(arch, os.path.dirname(f).replace(HOME, "").strip("/").replace("/", "_") or "home")
                os.makedirs(sub, exist_ok=True)
                shutil.copy2(f, os.path.join(sub, os.path.basename(f)))
                total += os.path.getsize(f)
                if f.endswith(".log.1") or re.search(r"\.log\.\d$", f):
                    os.remove(f)   # rotated copies: archived, not needed live
                else:
                    os.truncate(f, 0)
                n += 1
            except Exception:
                LOG.error("clear %s failed\n%s", f, traceback.format_exc())
    for d, _, files in os.walk(f"{LOG_DIR}/archive"):
        give_to_user(d)
        for x in files:
            give_to_user(os.path.join(d, x))
    SEEN_ERR.clear(); LOGCACHE.clear()
    LOG.info("===== LOGS CLEARED: %d files (%s) archived to %s", n, gbs(total), arch)
    try:
        scan_logs_once()
    except Exception:
        pass
    return f"cleared {n} logs ({gbs(total)}) — copies saved in {arch.replace(HOME, '~')}"


def read_log_page(path, page=0, size=500):
    """Lines counted from the END: page 0 = newest `size` lines. Reads backwards in blocks, so big files are fast."""
    real = _allowed_log(path)
    if not real:
        return {"lines": ["(not allowed)"], "page": 0, "more": False}
    need = (page + 1) * size + 1
    if not os.path.exists(real):
        return {"lines": ["(this log doesn't exist yet)"], "page": 0, "more": False}
    st = os.stat(real)
    with open(real, "rb") as f:
        pos = st.st_size; buf = b""; block = 65536
        while pos > 0 and buf.count(b"\n") < need:
            r = min(block, pos); pos -= r; f.seek(pos); buf = f.read(r) + buf
    lines = buf.decode("utf-8", "replace").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    more = pos > 0 or len(lines) > (page + 1) * size
    end = len(lines) - page * size; start = max(0, end - size)
    if pos > 0 and start == 0:
        start = 1   # first line may be cut in half
    return {"lines": [ANSI.sub("", l) for l in lines[start:max(start, end)]], "page": page, "more": more and start > 0 or pos > 0,
            "size": st.st_size, "mtime": st.st_mtime}


def _publish_upload(fd, stage, name):
    """Atomically publish a complete file without replacing a concurrent arrival."""
    import ctypes
    import errno
    # Linux renameat2 also works on common removable filesystems without hard links.
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if rename:
        if rename(fd, os.fsencode(stage), fd, os.fsencode(name), 1) == 0:  # RENAME_NOREPLACE
            return
        err = ctypes.get_errno()
        if err not in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP):
            raise OSError(err, os.strerror(err))
    os.link(stage, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)


def _store_upload(stream, folder, name, size, progress):
    import errno
    import secrets

    with _desktop_dir(folder, create=True, mode=0o777) as fd:
        try:
            os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            return False
        disk = os.fstatvfs(fd)
        if size > disk.f_bavail * disk.f_frsize:
            raise OSError(errno.ENOSPC, "insufficient space on the shelf's disk")
        temp_name = ".monolith-" + secrets.token_hex(16) + ".part"
        temp_fd = os.open(temp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666, dir_fd=fd)
        try:
            with os.fdopen(temp_fd, "wb") as f:
                left = size
                while left:
                    chunk = stream.read(min(1 << 20, left))
                    if not chunk:
                        raise EOFError("upload cut off before completion")
                    f.write(chunk)
                    left -= len(chunk)
                    progress["done"] = size - left
                f.flush()
                os.fsync(f.fileno())
                _desktop_own_fd(f.fileno())
            _publish_upload(fd, temp_name, name)
            return True
        finally:
            try:
                os.unlink(temp_name, dir_fd=fd)
            except FileNotFoundError:
                pass


def _upload(self, n):
    import errno
    q = parse_qs(urlparse(self.path).query)
    cid = q.get("cat", [""])[0]; name = q.get("name", [""])[0]
    c = next((c for c in CATS if c["id"] == cid and "folder" in c), None) or \
        next((c for c in LIB_SECTIONS if c["id"] == cid and "folder" in c), None)
    if (not c or not name or re.search(r"[/\\\x00-\x1f\x7f]", name) or len(os.fsencode(name)) > 255
            or not re.search(c["ext"], name, re.I) or n <= 0):
        return self.send(json.dumps({"msg": "that file type doesn't belong in this box"}), code=400)
    key = (cid, name)
    progress = {"done": 0, "total": n}
    with UPLOAD_LOCK:
        busy = key in UPLOADS
        if not busy:
            UPLOADS[key] = progress
    if busy:
        return self.send(json.dumps({"msg": f"{name} is already uploading"}), code=409)
    added = False
    code = 200
    try:
        added = _store_upload(self.rfile, c["folder"], name, n, progress)
        msg = f"added {name} to {c['name']}" if added else f"{name} is already there"
    except FileExistsError:
        code, msg = 409, f"{name} is already there"
    except (EOFError, TimeoutError) as e:
        code, msg = 400, str(e)
    except (OSError, KeyError, ValueError) as e:
        LOG.exception("upload %r failed", name)
        code = 507 if getattr(e, "errno", None) in (errno.ENOSPC, errno.EDQUOT) else 500
        msg = f"upload failed: {e}"
    finally:
        with UPLOAD_LOCK:
            UPLOADS.pop(key, None)
    if added:
        LOG.info("UPLOAD %s -> %s (%s)", name, c["folder"], gbs(n))
        try:
            libcats_once()
        except Exception:
            LOG.exception("could not refresh shelves after upload")
    return self.send(json.dumps({"msg": msg}), code=code)


UNIT = "/etc/systemd/system/monolith-dashboard.service"
SERVICE_DIR = "/opt/monolith/dashboard"


def _install_bytes(path, data, mode):
    """Atomically install a fresh, root-owned file in a protected directory."""
    import tempfile
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=os.path.dirname(path), delete=False) as out:
            temp = out.name
            out.write(data)
            os.fchmod(out.fileno(), mode)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    finally:
        if temp and os.path.exists(temp):
            os.unlink(temp)


def _stage_service_code(src):
    me = os.path.join(SERVICE_DIR, "monolith-dashboard.py")
    previous = os.path.join(SERVICE_DIR, "monolith-dashboard.prev.py")
    # Read the complete source before rotating versions, including when rolling back.
    with open(src, "rb") as f:
        new_code = f.read()
    os.makedirs(SERVICE_DIR, mode=0o755, exist_ok=True)
    for directory in (os.path.dirname(SERVICE_DIR), SERVICE_DIR):
        st = os.lstat(directory)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
            raise PermissionError(f"Cannot install in {directory}: the service directory must be controlled by root.")
    if os.path.exists(me):
        with open(me, "rb") as f:
            installed = f.read()
        if installed != new_code:
            _install_bytes(previous, installed, 0o755)
    _install_bytes(me, new_code, 0o755)
    return me


def install():
    import sys
    if os.geteuid() != 0:
        sys.exit("Run with sudo:  sudo python3 " + os.path.abspath(__file__) + " --install")
    if not shutil.which("mpv"):
        print("Installing mpv for desktop music when all browser tabs are closed.", flush=True)
        try:
            audio_pkg = subprocess.run(["apt-get", "install", "-y", "--no-install-recommends", "mpv"])
            if audio_pkg.returncode:
                print("Desktop playback needs mpv. Install it with sudo apt install mpv. Dashboard playback is available.")
        except OSError as exc:
            print(f"Could not install mpv: {exc}. Dashboard playback is available.")
    try:
        me = _stage_service_code(os.path.abspath(__file__))
    except OSError as exc:
        sys.exit(f"Cannot install dashboard files: {exc}")
    unit = f"""[Unit]
Description=MONOLITH Dashboard (localhost:8820+)
After=network.target
[Service]
EnvironmentFile=-/etc/monolith/monolith.conf
ExecStart=/usr/bin/python3 -I {me}
Restart=always
Nice=10
# downloads started by the dashboard must keep running when the dashboard restarts
KillMode=process
[Install]
WantedBy=multi-user.target
"""
    _install_bytes(UNIT, unit.encode(), 0o644)
    for cmd in (["systemctl", "daemon-reload"], ["systemctl", "enable", SELF_UNIT], ["systemctl", "restart", SELF_UNIT]):
        try:
            subprocess.run(cmd, check=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            sys.exit(f"Install failed during {' '.join(cmd)}: {exc}")
    for _ in range(60):
        time.sleep(0.5)
        try:
            with open(PORT_FILE) as f:
                port = int(f.read().strip())
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as response:
                health = json.load(response)
            pid = int(sh(["systemctl", "show", SELF_UNIT, "--property=MainPID", "--value"]).strip())
            if pid > 0 and health == {"version": VERSION, "pid": pid}:
                print(f"\n  OK  MONOLITH Dashboard is live:  http://localhost:{port}\n  runs from: {me}\n  starts on every boot.\n")
                return
        except (OSError, ValueError):
            continue
    sys.exit(f"Dashboard did not become ready. Check: systemctl status {SELF_UNIT} --no-pager")


if __name__ == "__main__":
    import sys
    if "--install" in sys.argv:
        install(); sys.exit()
    srv = None
    for port in range(PORT, PORT + 41):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), H); break
        except OSError:
            continue
    if not srv:
        sys.exit(f"no free port in {PORT}–{PORT + 40}")
    try:
        open(PORT_FILE, "w").write(str(port))
    except Exception:
        pass
    print(f"MONOLITH Dashboard on http://localhost:{port}", flush=True)
    LOG.info("===== dashboard starting on port %s (home %s, logs %s)", port, HOME, LOG_DIR)
    try:
        restore_queue()
    except Exception:
        LOG.error("restore queue failed\n%s", traceback.format_exc())
    if os.geteuid() == 0 and os.path.exists("/etc/systemd/system/monolith-engines.service"):  # 7.4: the engines' doors
        def _engines_up():
            subprocess.run(["systemctl", "enable", "--now", "monolith-engines"], capture_output=True, timeout=60)
            time.sleep(30)  # Open WebUI may still be starting; linking needs docker, so root does it
            subprocess.run(["python3", "-I", os.path.join(PREFIX_DIR, "tools", "monolith-engines"), "link-webui"],
                           capture_output=True, timeout=300, env={**os.environ, "HOME": HOME, "MONO_DATA": DATA})
        threading.Thread(target=_engines_up, daemon=True).start()
    if os.geteuid() == 0 and os.path.exists("/etc/systemd/system/monolith-resume.timer"):  # 5.7: resume after reboots
        threading.Thread(target=lambda: subprocess.run(["systemctl", "enable", "--now", "monolith-resume.timer"],
                                                       capture_output=True, timeout=60), daemon=True).start()
    try:
        fix_owner()
    except Exception:
        LOG.error("fix_owner failed\n%s", traceback.format_exc())
    threading.Thread(target=_resolver, name="resolver", daemon=True).start()
    cmd_load_file()
    threading.Thread(target=gpu_stream, name="gpu_stream", daemon=True).start()
    threading.Thread(target=spawn_watch, name="spawn_watch", daemon=True).start()
    threading.Thread(target=lambda: (time.sleep(20), backup_once()), name="backup_first", daemon=True).start()
    try:
        os.makedirs(ISO_DIR, exist_ok=True)
        for f in glob.glob(f"{OLD_ISO_DIR}/*.iso"):
            if not os.path.exists(os.path.join(ISO_DIR, os.path.basename(f))):
                shutil.move(f, ISO_DIR); LOG.info("moved %s into the rescue kit", f)
        _kit_chown()
    except Exception:
        LOG.error("kit migrate\n%s", traceback.format_exc())
    for _f in (_art_init, games_dir_init, music_load):
        try:
            _f()
        except Exception:
            LOG.error("%s\n%s", _f.__name__, traceback.format_exc())
    threading.Thread(target=loop(kit_tick, 2), name="rescue_kit", daemon=True).start()
    threading.Thread(target=loop(games_tick, 2), name="games", daemon=True).start()
    threading.Thread(target=loop(music_tick, 600), name="music", daemon=True).start()
    threading.Thread(target=needle_warm, name="needle", daemon=True).start()
    threading.Thread(target=music_all_loop, name="music_all", daemon=True).start()
    threading.Thread(target=owui_register_loop, name="owui_register", daemon=True).start()
    threading.Thread(target=libidx_loop, name="libidx", daemon=True).start()
    for fn, every in ((sample, 1), (disk_loop, 5), (watch_jobs, 2), (scan_logs_once, 30), (graph_loop, 0.25), (addons_once, 15), (nerd_fast, 1), (libcats_once, 30), (catalog_once, 600), (media_catalog_once, 900), (nerd_procs, 3), (nerd_lat, 5), (nerd_slow, 120), (backup_once, 900), (cmd_sample, 60)):
        threading.Thread(target=loop(fn, every), name=fn.__name__, daemon=True).start()
    for f in glob.glob(f"{LOG_DIR}/*"):
        give_to_user(f)
    srv.serve_forever()
