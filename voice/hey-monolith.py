#!/usr/bin/env python3
"""
HEY MONOLITH 0.1.6 - offline voice assistant for the MONOLITH homelab.

  Say "Hey MONOLITH, put on some jazz"  -> Needle (through MONOLITH) carries out the command.
  Say "play next song" to advance MONOLITH's player. With strict wake enabled, say "Hey MONOLITH, play next song".
  Say "Hey MONOLITH, why is the sky blue" -> not a command, so MONOLITH FAST (Ollama) answers.
  Answers use a local Kokoro voice and appear on http://localhost:8870 (plus a desktop notification).

How it listens (all on the CPU, the GPU stays with Ollama):
  mic (PipeWire/PulseAudio or ALSA)
   -> cancel speaker playback when an output monitor is available
   -> collect sound above the room's noise floor and check passive recordings for speech
   -> Whistle speech-to-text on that one phrase (Cactus engine, 17 MB, same install as Needle)
   -> while waiting for a wake phrase, check the transcript for "Hey MONOLITH", "MONOLITH" or a configured name
   -> MONOLITH POST /needle (source=chat): Needle carries it out, or says "not a command"
   -> otherwise the MONOLITH brain answers (OpenAI-compatible, default http://127.0.0.1:18080)

Installed by install.sh (voice is optional: ./install.sh --voice)
Teach it your voice:   python3 ~/monolith/apps/voice/hey-monolith.py --train-wake
Train a custom name:   python3 ~/monolith/apps/voice/hey-monolith.py --train-wake "Hey Atlas"
Choose additional names: add them to "wake_words" in ~/monolith/state/voice/config.json and restart the service.
Check a transcript without using the microphone:   python3 hey-monolith.py --check-wake "Okay MONOLITH, next song"
Hear the installed voice:   python3 ~/monolith/apps/voice/hey-monolith.py --test-voice
Other:   python3 hey-monolith.py --test-mic | --say "next song" | --status | --uninstall
Safe to run --install again: it updates in place.
"""
import array
import collections
import hashlib
import http.client
import http.server
import contextlib
import functools
import select
import json
import logging
import logging.handlers
import math
import os
import pwd
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave

VERSION = "0.1.6"
NAME = "hey-monolith"
PORT = int(os.environ.get("HEY_MONOLITH_PORT", "8870"))

# ---------------------------------------------------------------- where things live (always your home, even under sudo)
def _owner():
    u = os.environ.get("SUDO_USER") if os.geteuid() == 0 else None
    try:
        return pwd.getpwnam(u or pwd.getpwuid(os.getuid()).pw_name)
    except KeyError:
        return pwd.getpwuid(os.getuid())


OWNER = _owner()
HOME = OWNER.pw_dir
DATA = os.environ.get("MONO_DATA", f"{HOME}/monolith")
MONOLITH = os.environ.get("MONOLITH", f"{DATA}")
APP_DIR = f"{DATA}/apps/voice"
APP = f"{APP_DIR}/hey-monolith.py"
VENV = f"{APP_DIR}/venv"
VPY = f"{VENV}/bin/python"
VOICES = f"{DATA}/models/voice"
NEEDLE_DIR = os.environ.get("MONO_NEEDLE", f"{DATA}/models/needle")
STATE = f"{DATA}/state/voice"
CONF_FILE = f"{STATE}/config.json"
FAST_FILE = f"{STATE}/monolith-fast.json"
HISTORY = f"{STATE}/history.jsonl"
LOG_FILE = f"{STATE}/hey-monolith.log"
UNIT_DIR = f"{HOME}/.config/systemd/user"
UNIT = f"{UNIT_DIR}/{NAME}.service"
OLLAMA = os.environ.get("OLLAMA_HOST_URL", "http://127.0.0.1:11434")
WHISTLE_SHA = "b6e02f048568ac5d01a2042556c658061e699acbc0aa2a1439f52f3d461dffeb"
WHISTLE_URL = "https://huggingface.co/Cactus-Compute/whistle/resolve/88cb00eeb8928ddbcd410b491584f938ba030b07/whistle.cact"
PIN = {"cactus-compute": "4.2.6", "piper-tts": "1.8.0"}
VAD_WHEEL = "webrtcvad-wheels==2.0.14"
KOKORO_WHEEL = "kokoro-onnx==0.6.1"
KOKORO_RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
KOKORO_MODEL = "kokoro-v1.0.int8.onnx"
KOKORO_VOICES = "voices-v1.0.bin"
KOKORO_FILES = {
    KOKORO_MODEL: "6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb",
    KOKORO_VOICES: "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
}
PIPER_STOCK = "en_US-lessac-medium"

DEFAULTS = {
    "wake_needs_hey": False,      # False: "MONOLITH, next song" works too. True: only "hey/ok/hi MONOLITH ..."
    "speak": True,                # answers out loud. The screen always shows them.
    "tts_engine": "auto",         # auto upgrades the original voice to Kokoro; "piper" forces the named Piper voice
    "voice": PIPER_STOCK,         # a custom Piper voice continues to take precedence in auto mode
    "speech_speed": 1.0,          # >1 faster
    "notify": True,               # desktop notification with the answer
    "duck": True,                 # turn the browser's music down while listening and talking
    "duck_to": 0.25,
    "follow_up_s": 6,             # after MONOLITH FAST answers, a follow-up needs no wake word for this long (0 = off)
    "awake_s": 7,                 # after a bare "Hey MONOLITH", how long it waits for the command
    "max_phrase_s": 12,
    "vad_min": 0.006,             # quietest speech level that counts (0..1 RMS). Raise it if it wakes on fan noise.
    "threads": 2,                 # CPU threads for Whistle
    "mic": "",                    # PulseAudio source name, "" = default mic
    "playback_sink": "",          # speaker sink if MONOLITH uses a nondefault output; "" follows the desktop
    "fast_model": "",             # override: an Ollama tag. "" = read "MONOLITH FAST" from Open WebUI
    "fast_name": "MONOLITH FAST",
    "answer_words": 70,           # spoken answers are trimmed to about this many words (screen gets all)
    "wake_words": [],             # optional additional names or phrases to listen for (keywords only help transcription)
    "wake_variants": [],          # how Whistle hears YOUR "Hey MONOLITH" (filled by --train-wake), e.g. "they want"
    "keywords": ["MONOLITH", "Hey MONOLITH", "MONOLITH", "Needle", "Kiwix", "synthwave", "Ollama", "VRAM"],
}

LOG = logging.getLogger(NAME)


def load_conf():
    c = dict(DEFAULTS)
    try:
        with open(CONF_FILE) as f:
            c.update({k: v for k, v in json.load(f).items() if k in DEFAULTS})
    except Exception:
        pass
    return c


CONF = load_conf()


# ---------------------------------------------------------------- status shown on the page and in /status
STATUS = {"version": VERSION, "state": "starting", "msg": "starting", "heard": "", "reply": "", "kind": "",
          "at": 0, "muted": False, "level": 0.0, "floor": 0.0, "stt_ms": None, "llm_ms": None, "model": "",
          "mic": "", "echo_reference": "", "echo_status": "Starting audio capture", "tts": "", "log": collections.deque(maxlen=40), "started": time.time()}


def status(state=None, msg=None, **kw):
    if state:
        STATUS["state"] = state
    if msg is not None:
        STATUS["msg"] = msg
    STATUS.update(kw)


def remember(kind, heard, reply, **extra):
    STATUS.update(heard=heard, reply=reply, kind=kind, at=time.time())
    row = {"t": time.strftime("%H:%M:%S"), "kind": kind, "heard": heard, "reply": reply, **extra}
    STATUS["log"].appendleft(row)
    try:
        with open(HISTORY, "a") as f:
            f.write(json.dumps({"date": time.strftime("%Y-%m-%d"), **row}) + "\n")
    except Exception:
        pass


# ---------------------------------------------------------------- the wake word
_CLEAR_GREETINGS = {"hey", "hi", "hello", "ok", "okay", "yo"}
_HEY = _CLEAR_GREETINGS | {"hay", "a", "eh", "oi", "hej", "high"}
_WAKE_NAMES = {"monolith", "orneth", "ornyth", "ornit", "ornate", "ornette", "ornish", "arnith", "aurnith", "monolithe"}
_AMBIGUOUS_NAMES = {"ornate", "ornette", "ornish"}
_WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)*", re.UNICODE)


def _norm_words(text):
    return [m.group().casefold().replace("’", "'") for m in _WORD.finditer(text)]


def _is_quick_skip(text):
    # Whistle can render "song" as "sung" or "swung". Only accept the entire transport phrase.
    words = " ".join(_norm_words(text))
    return bool(re.fullmatch(r"play (?:the )?(?:next|nezxt) (?:song|track|sung|swung)", words))


def _wake_strings(value):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (tuple, list)):
        return []
    return [entry.strip() for entry in value if isinstance(entry, str) and entry.strip()]


def _greeting_end(words, start):
    if words[start:start + 2] in (["o", "k"], ["oh", "kay"]):
        return start + 2
    if start < len(words) and words[start] in _HEY:
        return start + 1
    return start


def wake_split(text, needs_hey=None):
    """Return None for no wake, an empty string for just the wake, or the original command text."""
    if needs_hey is None:
        needs_hey = CONF["wake_needs_hey"]
    tokens = list(_WORD.finditer(text))
    words = [m.group().casefold().replace("’", "'") for m in tokens]
    if not words:
        return None
    # Whistle can write a greeting and name as one word. Split only a known
    # greeting + a complete name, without consuming characters from the command.
    glued = any(words[0] == greeting + name for greeting in _CLEAR_GREETINGS
                for name in _WAKE_NAMES)
    best = 1 if glued else 0
    names = []
    for alias in _wake_strings(CONF.get("wake_words")) + _wake_strings(CONF.get("wake_variants")):
        parts = _norm_words(alias)
        if parts:
            names.append(parts)

    start = 0
    clear_greetings = True
    for _ in range(3):     # also accept repeated greetings, e.g. "okay, Hey MONOLITH"
        after_greeting = _greeting_end(words, start)
        for name in names:
            greeting = _greeting_end(name, 0)
            if greeting == len(name):
                continue
            # A saved "Hey Atlas" can also be addressed as "Okay Atlas". Keep the
            # greeting requirement on aliases learned with a greeting.
            candidate = name[greeting:] if start else name
            end = start + len(candidate)
            if words[start:end] == candidate and (not needs_hey or start or greeting):
                best = max(best, end)
        if start or not needs_hey:
            for count in range(1, min(3, len(words) - start) + 1):
                spelling = "".join(words[start:start + count])
                # Misheard greetings like "high" need a faithful name. Common words
                # like "ornate" need an explicit greeting even in bare-name mode.
                if not clear_greetings and spelling != "monolith":
                    continue
                if spelling in _AMBIGUOUS_NAMES and not start:
                    continue
                if spelling in _WAKE_NAMES:
                    best = max(best, start + count)
        if after_greeting == start:
            break
        clear_greetings = clear_greetings and (after_greeting - start == 2 or words[start] in _CLEAR_GREETINGS)
        start = after_greeting
    if not best:
        return None
    rest = text[tokens[best - 1].end():]
    rest = re.sub(r"^[\s,.;:!?…\-–—，。！？]+", "", rest)
    return re.sub(r"(?i)^(?:to|uh|um|erm|please)\b[\s,]*", "", rest).strip()


# ---------------------------------------------------------------- the mic
FRAME = 480            # 30 ms at 16 kHz
RATE = 16000


def _have(cmd):
    return shutil.which(cmd) is not None


def _pactl(*args):
    if not _have("pactl"):
        return ""
    try:
        r = subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=2,
                           env={**os.environ, "LC_ALL": "C"})
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _pulse_defaults():
    info = dict(line.split(": ", 1) for line in _pactl("info").splitlines() if ": " in line)
    return info.get("Default Source", ""), info.get("Default Sink", "")


def _capture_devices(defaults):
    default_mic, default_sink = defaults
    sink = str(CONF.get("playback_sink") or default_sink)
    desired = str(CONF.get("mic") or "")
    if desired == "@DEFAULT_SOURCE@":
        desired = ""
    src = desired or default_mic
    listing = _pactl("list", "sources") if default_mic or sink else ""
    sources, monitors, hardware = {}, {}, []
    for entry in re.split(r"(?m)^Source #", listing)[1:]:
        idx = entry.splitlines()[0].strip()
        fields = {}
        for line in entry.splitlines()[1:]:
            key, sep, value = line.strip().partition(":")
            if sep and key in ("Name", "Monitor of Sink", "Flags"):
                fields[key] = value.strip()
        name = fields.get("Name", "")
        if not name:
            continue
        sources[idx] = name
        master = fields.get("Monitor of Sink", "")
        if (master and master.lower() not in ("n/a", "(null)", "no")) or name.endswith(".monitor"):
            monitors[name] = master
        elif "HARDWARE" in fields.get("Flags", "").split():
            hardware.append(name)
    src = sources.get(src, src)
    if (not src and sources) or src.endswith(".monitor") or src in monitors or src in ("@DEFAULT_MONITOR@", "@DEFAULT_SINK@"):
        # A desktop configured to record its own output must not use that output as the voice mic.
        choices = hardware + [name for name in sources.values() if name not in monitors]
        src = default_mic if default_mic in choices else next(iter(choices), None)
    monitor = next((name for name, master in monitors.items() if master == sink), "")
    if not monitor and sink + ".monitor" in monitors:
        monitor = sink + ".monitor"
    return src, monitor


@functools.lru_cache(maxsize=None)
def _gst_plugin(element):
    if not _have("gst-inspect-1.0"):
        return False
    try:
        return subprocess.run(["gst-inspect-1.0", "--exists", element], timeout=5,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _echo_command(mic, reference):
    # Both live sources share one pipeline clock. The speaker monitor feeds only the far-end
    # probe. Only the echo-cancelled microphone is written to our PCM stream.
    def source(name):
        return ["pulsesrc", "device=" + json.dumps(name), "client-name=HeyMONOLITH",
                "provide-clock=false", "buffer-time=80000", "latency-time=10000", "!",
                "audioconvert", "!", "audioresample", "!"]
    # Keep independent stereo channels for the far-end reference.
    pcm = "audio/x-raw,format=S16LE,layout=interleaved,rate=16000"
    return (["gst-launch-1.0", "-q"] + source(reference) +
            [pcm, "!", "webrtcechoprobe", "name=monolith_reference", "!", "fakesink",
             "sync=false", "async=false"] + source(mic) +
            # Allow reference samples to reach the probe before processing the same interval from the mic.
            [pcm + ",channels=1", "!", "queue", "min-threshold-time=30000000", "max-size-time=160000000",
             "max-size-buffers=0", "max-size-bytes=0", "!", "webrtcdsp", "probe=monolith_reference",
             "echo-cancel=true", "gain-control=false", "!", "fdsink", "fd=1", "sync=false", "async=false"])


def mic_command(allow_echo=True, defaults=None):
    defaults = _pulse_defaults() if defaults is None else defaults
    src, monitor = _capture_devices(defaults)
    STATUS.update(mic=src or "default mic", echo_reference="", echo_status="Starting audio capture")
    if src is None:
        STATUS["mic"] = "No microphone"
        STATUS["echo_status"] = "Only a speaker monitor is available"
        return None, STATUS["echo_status"]
    if allow_echo and src and monitor and _have("gst-launch-1.0") and _gst_plugin("pulsesrc") and _gst_plugin("webrtcdsp"):
        STATUS.update(echo_reference=monitor, echo_status="Starting WebRTC echo cancellation")
        return _echo_command(src, monitor), "WebRTC"
    if not allow_echo:
        why = "echo canceller could not start"
    elif not monitor:
        why = "no playback monitor available"
    else:
        why = "GStreamer echo cancellation unavailable"
    STATUS["echo_status"] = "Raw microphone · " + why
    if _have("parec") and (any(defaults) or not (_have("pw-record") or _have("arecord"))):
        c = ["parec", "--rate=16000", "--channels=1", "--format=s16le", "--latency-msec=60", "--client-name=Hey MONOLITH"]
        return c + ([f"--device={src}"] if src else []), "parec"
    if _have("pw-record"):
        return ["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", "--raw"] + (["--target", src] if src else []) + ["-"], "pw-record"
    if _have("arecord"):
        return ["arecord", "-q", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "raw"], "arecord"
    return None, "No microphone recorder available"


@contextlib.contextmanager
def _open_mic(watch=False):
    defaults = _pulse_defaults() if watch else None
    cmd, kind = mic_command(defaults=defaults)
    if not cmd:
        raise RuntimeError(kind)
    process = None
    stop = threading.Event()
    retry_echo = False
    try:
        if kind == "WebRTC":
            try:
                process = subprocess.Popen(cmd, stdout=subprocess.PIPE)
                if not select.select([process.stdout], [], [], 3)[0] or not process.stdout.peek(1):
                    raise OSError("echo capture produced no audio")
                STATUS["echo_status"] = "WebRTC echo cancellation active"
            except OSError as exc:
                LOG.warning("WebRTC capture unavailable: %s", exc)
                if process:
                    process.kill()
                    process.communicate()
                    process = None
                retry_echo = True
                cmd, kind = mic_command(allow_echo=False)
                if not cmd:
                    raise RuntimeError(kind)
        if process is None:
            process = subprocess.Popen(cmd, stdout=subprocess.PIPE)
        LOG.info("capture: %s, %s, reference=%s", STATUS["mic"], STATUS["echo_status"],
                 STATUS["echo_reference"] or "none")
        if watch and _have("pactl"):
            def watch_route():
                began = time.monotonic()
                while not stop.wait(5):
                    if _pulse_defaults() != defaults or (retry_echo and time.monotonic() - began >= 60):
                        # Reopen both streams together when headphones, speakers or the mic change.
                        if not stop.is_set():
                            process.terminate()
                        return
            threading.Thread(target=watch_route, daemon=True, name="audio-route").start()
        yield process.stdout
    finally:
        stop.set()
        if process:
            process.kill()
            process.communicate()


def frame_rms(b):
    a = array.array("h")
    a.frombytes(b)
    if not a:
        return 0.0
    return math.sqrt(sum(v * v for v in a) / len(a)) / 32768.0


class Segmenter:
    """Collect audio when its level rises above the recent noise floor. Whistle transcribes each segment."""

    def __init__(self):
        self.pre = collections.deque(maxlen=10)          # 300 ms kept from before the speech started
        self.recent = collections.deque(maxlen=150)      # 4.5 s of levels for the floor
        self.floor, self.active, self.buf, self.loud, self.quiet, self.n = 0.002, False, bytearray(), 0, 0, 0
        self.voiced = 0

    def reset_phrase(self):
        """Discard all pre-roll and partial speech across a capture interruption."""
        self.pre.clear()
        self.active = False
        self.buf.clear()
        self.loud = self.quiet = self.voiced = 0

    def feed(self, frame, rms=None):
        rms = frame_rms(frame) if rms is None else rms
        self.n += 1
        self.recent.append(rms)
        if self.n % 10 == 0:
            s = sorted(self.recent)
            self.floor = max(0.0008, s[len(s) // 5])
        thr = max(CONF["vad_min"], self.floor * 3.0)
        STATUS["floor"] = round(thr, 4)
        if not self.active:
            self.pre.append(frame)
            self.loud = self.loud + 1 if rms > thr else 0
            if self.loud >= 3:
                self.active, self.quiet, self.voiced = True, 0, 3
                self.buf = bytearray(b"".join(self.pre))
            return None
        self.buf += frame
        self.quiet = self.quiet + 1 if rms < thr * 0.7 else 0
        self.voiced += rms > thr
        if self.quiet >= 24 or len(self.buf) >= CONF["max_phrase_s"] * RATE * 2:     # 0.72 s of quiet ends it
            out, self.active, self.buf, self.loud = bytes(self.buf), False, bytearray(), 0
            self.pre.clear()
            return out if self.voiced >= 8 else None                    # under 0.24 s of voice: a click or a knock
        return None


# ---------------------------------------------------------------- ears: Whistle
class Ears:
    def __init__(self):
        self.model, self.err = None, None
        try:
            from webrtcvad import Vad
            self.vad = Vad
            STATUS["speech_gate"] = "WebRTC VAD"
        except (ImportError, OSError):
            self.vad = None
            STATUS["speech_gate"] = "energy only"
            LOG.warning("WebRTC speech detector unavailable; using the microphone energy gate")

    def has_speech(self, pcm):
        """Require at least 150 ms of likely speech within a 240 ms window."""
        if self.vad is None:
            return True
        # Reset the detector for discontinuous segments. Short pauses between syllables are fine.
        detector = self.vad(2)
        voiced = collections.deque(maxlen=8)
        frame_bytes = 2 * FRAME
        for i in range(0, len(pcm) - frame_bytes + 1, frame_bytes):
            voiced.append(detector.is_speech(pcm[i:i + frame_bytes], RATE))
            if sum(voiced) >= 5:
                return True
        return False

    def ready(self):
        if self.model:
            return True
        w = f"{NEEDLE_DIR}/whistle.cact"
        lib = f"{NEEDLE_DIR}/libcactus.so"
        if not os.path.exists(w) or not os.path.exists(lib):
            self.err = f"waiting for {w.replace(HOME, '~')} and libcactus.so"
            return False
        os.environ.update(CACTUS_LIB_PATH=lib, CACTUS_WHISTLE_WEIGHTS=w, CACTUS_NEEDLE_WEIGHTS=f"{NEEDLE_DIR}/needle3.cact",
                          CACTUS_TELEMETRY="0", DO_NOT_TRACK="1", HF_HUB_OFFLINE="1")
        try:
            import cactus
            cactus.set_threads(int(CONF["threads"]))
            t = time.time()
            self.model = cactus.Whistle(weights=w)
            LOG.info("Whistle loaded in %.2f s", time.time() - t)
            self.err = None
            return True
        except Exception as e:
            self.err = f"Whistle failed to load: {type(e).__name__}: {e}"
            LOG.error(self.err)
            return False

    def hear(self, pcm):
        a = array.array("h")
        a.frombytes(pcm)
        f = array.array("f", (v / 32768.0 for v in a))
        t = time.time()
        hints = list(dict.fromkeys(_wake_strings(CONF.get("keywords")) + _wake_strings(CONF.get("wake_words"))
                                   + ["play next song", "next song", "next track"]))
        r = self.model.transcribe(f, language="en", keywords=hints)
        ms = round((time.time() - t) * 1000)
        STATUS["stt_ms"] = ms
        text = (r.get("text") or "").strip()
        LOG.info("heard %.1f s in %d ms: %r", len(a) / RATE, ms, text)
        return text


# ---------------------------------------------------------------- mouth: local neural speech, chimes, ducking
def _player():
    for p in (["paplay", "--client-name=Hey MONOLITH"], ["pw-play"], ["aplay", "-q"]):
        if _have(p[0]):
            return p
    return None


def _runtime_dir():
    d = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/{NAME}-{os.getuid()}"
    os.makedirs(d, exist_ok=True)
    return d


def play_pcm(pcm16, rate):
    p = _player()
    if not p:
        return
    path = f"{_runtime_dir()}/{NAME}-{threading.get_ident()}.wav"
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(pcm16)
    try:
        subprocess.run(p + [path], timeout=120, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        LOG.warning("play failed: %s", e)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def tone(notes, rate=22050, vol=0.22):
    out = array.array("h")
    for f, d in notes:
        n = int(rate * d)
        for i in range(n):
            env = min(1.0, i / (rate * 0.01), (n - i) / (rate * 0.04))
            out.append(int(32767 * vol * env * math.sin(2 * math.pi * f * i / rate)))
    return out.tobytes()


CHIMES = {"wake": [(660, 0.08), (990, 0.12)], "think": [(520, 0.07)], "error": [(330, 0.15), (247, 0.2)],
          "sleep": [(880, 0.07), (587, 0.1)]}


class Duck:
    """Turns other apps (the MONOLITH tab playing music) down through PulseAudio/PipeWire, and back up after."""

    def __init__(self):
        self.saved = {}
        self.lock = threading.Lock()

    def down(self):
        if not CONF["duck"] or not _have("pactl"):
            return
        with self.lock:
            if self.saved:
                return
            try:
                items = json.loads(subprocess.run(["pactl", "-f", "json", "list", "sink-inputs"], capture_output=True,
                                                  text=True, timeout=5).stdout or "[]")
            except Exception:
                return
            for it in items:
                props = it.get("properties") or {}
                if "monolith" in (props.get("application.name", "") + props.get("media.name", "")).lower():
                    continue
                try:
                    vol = int(str(next(iter((it.get("volume") or {}).values()))["value_percent"]).rstrip("%"))
                except Exception:
                    continue
                if vol <= 5:
                    continue
                self.saved[it["index"]] = vol
                subprocess.run(["pactl", "set-sink-input-volume", str(it["index"]), f"{max(5, int(vol * CONF['duck_to']))}%"],
                               capture_output=True, timeout=5)

    def up(self):
        with self.lock:
            for idx, vol in self.saved.items():
                subprocess.run(["pactl", "set-sink-input-volume", str(idx), f"{vol}%"], capture_output=True, timeout=5)
            self.saved = {}


def use_kokoro():
    return CONF.get("tts_engine", "auto") == "auto" and CONF["voice"] == PIPER_STOCK


def load_kokoro():
    import onnxruntime as ort
    from kokoro_onnx import Kokoro
    options = ort.SessionOptions()
    options.intra_op_num_threads = min(os.cpu_count() or 1, 4)
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(os.path.join(VOICES, KOKORO_MODEL), sess_options=options,
                                   providers=["CPUExecutionProvider"])
    return Kokoro.from_session(session, os.path.join(VOICES, KOKORO_VOICES))


class Mouth:
    def __init__(self):
        self.voice, self.kind, self.speaking_until = None, "", 0.0
        self.kokoro = None
        self.lock = threading.Lock()

    def setup(self):
        if use_kokoro():
            try:
                self.kokoro = load_kokoro()
                self.kind = "Kokoro · Heart (US English)"
                STATUS["tts"] = self.kind
                LOG.info("voice: %s", self.kind)
                return
            except Exception as e:
                LOG.warning("Kokoro unavailable, checking local fallback: %s", e)
        self.setup_fallback()

    def setup_fallback(self):
        self.voice = self.kokoro = None
        onnx = f"{VOICES}/{CONF['voice']}.onnx"
        if os.path.exists(onnx):
            try:
                from piper import PiperVoice
                self.voice, self.kind = PiperVoice.load(onnx), "piper " + CONF["voice"]
            except Exception as e:
                LOG.warning("Piper failed (%s), falling back", e)
        if not self.voice:
            self.kind = "espeak-ng" if _have("espeak-ng") else "spd-say" if _have("spd-say") else "none (screen only)"
        STATUS["tts"] = self.kind + (" (fallback)" if use_kokoro() or not self.voice else "")
        LOG.info("voice: %s", STATUS["tts"])

    def busy(self):
        return time.time() < self.speaking_until

    def chime(self, name):
        with self.lock:
            self.speaking_until = time.time() + 2
            play_pcm(tone(CHIMES[name]), 22050)
            self.speaking_until = time.time() + 0.25

    def render_voice(self, text):
        """Render a spoken reply as mono signed 16-bit PCM at the model's native rate."""
        speed = max(0.5, min(2.0, float(CONF["speech_speed"])))
        if self.kokoro is not None:
            import numpy as np
            audio, rate = self.kokoro.create(text, voice="af_heart", speed=speed, lang="en-us")
            # Preserve the model's dynamics and guard the integer conversion from overload.
            pcm = np.rint(np.clip(audio, -1.0, 1.0) * 32767).astype("<i2")
            return pcm.tobytes(), rate
        from piper import SynthesisConfig
        sc = SynthesisConfig(length_scale=1.0 / speed)
        chunks = self.voice.synthesize(text, syn_config=sc)
        return b"".join(ch.audio_int16_bytes for ch in chunks), self.voice.config.sample_rate

    def say(self, text):
        text = speakable(text)
        if not text or not CONF["speak"]:
            return
        with self.lock:
            self.speaking_until = time.time() + 120          # the mic ignores everything while MONOLITH talks
            status("speaking", "speaking")
            try:
                if self.kokoro is not None or self.voice is not None:
                    try:
                        pcm, rate = self.render_voice(text)
                    except Exception:
                        if self.kokoro is None:
                            raise
                        LOG.exception("Kokoro synthesis failed, switching to local fallback")
                        self.setup_fallback()
                    else:
                        play_pcm(pcm, rate)
                        return
                    if self.voice is not None:
                        play_pcm(*self.render_voice(text))
                        return
                if self.kind == "espeak-ng":
                    subprocess.run(["espeak-ng", "-s", "165", text], timeout=120, capture_output=True)
                elif self.kind == "spd-say":
                    subprocess.run(["spd-say", "-w", text], timeout=120, capture_output=True)
            except Exception as e:
                LOG.warning("speech failed: %s", e)
            finally:
                self.speaking_until = time.time() + 0.35


def speakable(text):
    t = re.sub(r"```.*?```", " I've put the code on screen. ", text or "", flags=re.S)
    t = re.sub(r"<think>.*?</think>", " ", t, flags=re.S)
    t = re.sub(r"\s*\(open MONOLITH in the browser to hear/see it\)", ". Open MONOLITH in the browser for that.", t)
    t = re.sub(r"[*_#`>|]+", " ", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"https?://\S+", "a link on screen", t)
    t = t.replace("·", ".").replace("…", ".")
    t = re.sub(r"[\U0001F000-\U0001FFFF☀-➿]", "", t)
    words = t.split()
    if len(words) > CONF["answer_words"]:
        cut = " ".join(words[:CONF["answer_words"]])
        m = re.search(r"^(.*[.!?])\s", cut + " ")
        t = (m.group(1) if m and len(m.group(1)) > 40 else cut) + " The rest is on screen."
    return re.sub(r"\s+", " ", t).strip()


def notify(title, body):
    if CONF["notify"] and _have("notify-send"):
        try:
            subprocess.Popen(["notify-send", "-a", "Hey MONOLITH", "-i", "audio-input-microphone", title, body[:400]],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass


# ---------------------------------------------------------------- brains: MONOLITH's Needle, then MONOLITH FAST
_MONO_PORT = [8820]


def _monolith_port():
    """Find this installation before sending a transcript or a playback action to it."""
    ports = [_MONO_PORT[0]]
    try:
        with open("/run/monolith-dashboard.port") as f:
            actual = int(f.read(8))
        if 0 < actual < 65536:
            ports.insert(0, actual)
    except (OSError, ValueError):
        pass
    for p in dict.fromkeys([*ports, *range(8820, 8861)]):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{p}/health", timeout=0.25) as reply:
                health = json.loads(reply.read(2048))
            if isinstance(health, dict) and str(health.get("version", "")).startswith("MONOLITH ") and health.get("pid"):
                _MONO_PORT[0] = p
                return p
        except (ValueError, OSError, http.client.HTTPException):
            pass
    return None


def _monolith_post(port, path, body, timeout):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "X-Mono": "1"})
    with urllib.request.urlopen(req, timeout=timeout) as reply:
        return json.load(reply)


def monolith_needle(text, wake_at=0):
    port = _monolith_port()
    if not port:
        return None
    body = {"text": text, "source": "chat"}
    if wake_at:
        body["wake_at"] = wake_at
    try:
        return _monolith_post(port, "/needle", body, 30)
    except (ValueError, OSError, http.client.HTTPException) as exc:
        # The player may already have acted. Retrying a delivered skip could skip two songs.
        LOG.warning("Dashboard command response unavailable: %s", exc)
        return {"handled": True, "msg": "I couldn't confirm the dashboard's response."}


OWUI_QUERY = r'''
import json, sqlite3
c = sqlite3.connect("/app/backend/data/webui.db")
rows = {r[0]: {"id": r[0], "base": r[1], "name": r[2], "params": r[3]} for r in c.execute("select id, base_model_id, name, params from model")}
print(json.dumps(list(rows.values())))
'''


def _docker(args, timeout=30):
    for pre in ([], ["sudo", "-n"]):
        try:
            p = subprocess.run(pre + ["docker"] + args, capture_output=True, text=True, timeout=timeout)
            if p.returncode == 0:
                return p.stdout
        except Exception:
            pass
    return None


def read_owui_fast(name):
    """Find 'MONOLITH FAST' in Open WebUI's own database: its real Ollama model, system prompt and settings."""
    out = _docker(["ps", "--format", "{{.Names}} {{.Image}}"], 15)
    if not out:
        return None
    box = next((l.split()[0] for l in out.splitlines() if "open-webui" in l), None)
    if not box:
        return None
    out = _docker(["exec", box, "python3", "-c", OWUI_QUERY], 30)
    try:
        rows = json.loads(out.strip().splitlines()[-1])
    except Exception:
        return None
    by_id = {r["id"]: r for r in rows}
    want = name.lower().replace(" ", "")
    hit = next((r for r in rows if (r["name"] or "").lower().replace(" ", "") == want), None) or \
        next((r for r in rows if "fast" in (r["name"] or "").lower()), None)
    if not hit:
        return None
    system, opts, cur, seen = "", {}, hit, set()
    while cur and cur["id"] not in seen:                   # a preset can be built on another preset
        seen.add(cur["id"])
        try:
            p = json.loads(cur["params"] or "{}") or {}
        except Exception:
            p = {}
        system = system or p.get("system") or ""
        for k in ("temperature", "top_p", "top_k", "min_p", "num_ctx", "repeat_penalty", "num_predict", "seed"):
            if k in p and k not in opts and p[k] is not None:
                opts[k] = p[k]
        if not cur.get("base") or cur["base"] not in by_id:
            break
        cur = by_id[cur["base"]]
    model = cur.get("base") or cur["id"]
    return {"name": hit["name"], "model": model, "system": system, "options": opts, "read": time.strftime("%Y-%m-%d %H:%M")}


def _ollama(path, body=None, timeout=10):
    req = urllib.request.Request(OLLAMA + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=timeout))


BRAIN = os.environ.get("MONOLITH_BRAIN_URL", "http://127.0.0.1:18080").rstrip("/")


def fast_config():
    """The model the MONOLITH brain is serving right now (any OpenAI-compatible server)."""
    try:
        with urllib.request.urlopen(f"{BRAIN}/v1/models", timeout=5) as r:
            d = json.load(r).get("data") or []
        model = d[0]["id"] if d else "monolith"
    except Exception:
        STATUS["model"] = ""
        return None
    STATUS["model"] = model
    return {"name": "MONOLITH", "model": model, "system": "", "options": {}}


VOICE_NOTE = ("You are MONOLITH, answering out loud through a speaker from the 'Hey MONOLITH' voice assistant on the "
              "user's own computer. Reply in plain spoken English: one to three short sentences, no lists, tables, "
              "markdown, emoji or code unless the user asks for them. The full text is also shown on screen.")


def ask_fast(text, history):
    cfg = fast_config()
    if not cfg:
        return None, "The MONOLITH brain is not answering. Is it running? Try: monolith status"
    msgs = [{"role": "system", "content": VOICE_NOTE}] + history[-6:] + [{"role": "user", "content": text}]
    body = {"model": cfg["model"], "messages": msgs, "stream": False, "max_tokens": 400,
            "chat_template_kwargs": {"enable_thinking": False}}
    t = time.time()
    req = urllib.request.Request(f"{BRAIN}/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=240) as r:
        msg = json.load(r)["choices"][0]["message"]
    STATUS["llm_ms"] = round((time.time() - t) * 1000)
    ans = re.sub(r"<think>.*?</think>", "", msg.get("content") or "", flags=re.S).strip()
    return cfg, ans or "I don't have an answer for that."


# ---------------------------------------------------------------- the assistant
class Assistant:
    def __init__(self):
        self.q = queue.Queue(maxsize=8)
        self.ears, self.mouth, self.duck = Ears(), Mouth(), Duck()
        self.awake_until, self.follow_until, self.history, self.hist_at = 0.0, 0.0, [], 0.0
        self.busy_until = 0.0           # passive speech from before the last completed action is stale
        self.phrase_started = None     # first voiced frame; the trailing silence and Whistle can take time
        self.ptt_buf = None
        self.ptt_lock = threading.Lock()
        self.ptt_wake_at = 0
        self.wake_lock = threading.Lock()
        self.music_wake = threading.Event()
        self.wake_at = 0               # latest accepted activation, published to every dashboard tab
        self.session_wake_at = 0       # the worker's current turn, including a possible follow-up

    def publish_wake(self, enqueue=False):
        """Publish one ordered activation ID, even if two wakes land in the same millisecond."""
        with self.wake_lock:
            stamp = max(time.time_ns() // 1_000_000, self.wake_at + 1)
            if enqueue:
                try:
                    self.q.put_nowait(("wake", time.monotonic(), stamp))
                except queue.Full:
                    return 0
            self.wake_at = stamp
            self.music_wake.set()
            return stamp

    def native_wake_loop(self):
        """Pause an independently playing MONOLITH audio session even with every tab closed."""
        while True:
            self.music_wake.wait()
            self.music_wake.clear()
            stamp = self.wake_at
            port = _monolith_port()
            if port:
                try:
                    _monolith_post(port, "/music/voice-wake", {"wake_at": stamp}, 2)
                except (OSError, ValueError, http.client.HTTPException) as exc:
                    LOG.debug("Desktop player wake unavailable: %s", exc)

    def ptt(self, down):
        """Hold-to-talk from the mic button: everything between down and up is one phrase for MONOLITH."""
        if down:
            with self.ptt_lock:
                if self.ptt_buf is not None:
                    return True
                self.ptt_buf = bytearray()
                self.ptt_wake_at = self.publish_wake()
            self.duck.down()
            status("hearing", "listening while you hold the button")
            return True
        with self.ptt_lock:
            buf, self.ptt_buf = self.ptt_buf, None
            stamp, self.ptt_wake_at = self.ptt_wake_at, 0
        if buf is None:
            return False
        if len(buf) < RATE * 2 * 0.3:                 # a quick tap: treat it like "Hey MONOLITH" (listen for the next phrase)
            _put(("wake", time.monotonic(), stamp)); return True
        _put(("ptt", bytes(buf), time.monotonic(), stamp))
        return True

    # -- mic thread
    def mic_loop(self):
        backoff = 1
        while True:
            try:
                with _open_mic(watch=True) as stream:
                    seg = Segmenter()
                    self.phrase_started = None
                    suspended = False
                    t0 = time.time()
                    while True:
                        b = stream.read(FRAME * 2)
                        if not b or len(b) < FRAME * 2:
                            break
                        rms = frame_rms(b)
                        LEVEL.append(rms)                       # the mic bar shows the input even when muted
                        STATUS["level"] = round(max(LEVEL), 4)
                        with self.ptt_lock:
                            held = self.ptt_buf is not None
                            if held and len(self.ptt_buf) < 30 * RATE * 2:
                                self.ptt_buf.extend(b)
                        if held or STATUS["muted"] or self.mouth.busy():
                            if not suspended:
                                seg.reset_phrase()
                                self.phrase_started = None
                            suspended = True
                            continue
                        suspended = False
                        now = time.monotonic()
                        out = seg.feed(b, rms)
                        if seg.active and self.phrase_started is None:
                            self.phrase_started = now - 3 * FRAME / RATE
                        if out:
                            try:
                                self.q.put_nowait(("audio", out, self.phrase_started))
                            except queue.Full:
                                pass
                        if not seg.active:
                            self.phrase_started = None
                self.phrase_started = None
                LOG.info("Microphone stream ended; reopening the audio route")
                status("waiting", "reconnecting microphone")
                backoff = 1 if time.time() - t0 > 60 else min(30, backoff * 2)
            except Exception as e:
                self.phrase_started = None
                LOG.error("mic: %s", e); status("error", f"mic: {e}")
                backoff = min(30, backoff * 2)
            time.sleep(backoff)

    # -- worker thread
    def work_loop(self):
        while not self.ears.ready():
            status("waiting", self.ears.err)
            time.sleep(20)
        self.idle()
        while True:
            try:
                item = self.q.get(timeout=0.5)
            except queue.Empty:
                # A request spoken before the deadline may still be in the microphone buffer.
                stamp = self.phrase_started
                if stamp is None:
                    stamp = time.monotonic()
                if self.awake_until and stamp > self.awake_until:
                    self.awake_until = 0
                    self.duck.up(); self.idle()
                if self.follow_until and stamp > self.follow_until:
                    self.follow_until = 0; self.idle()
                continue
            try:
                self.handle_item(item)
            except Exception as e:
                LOG.exception("handling failed")
                remember("error", "", f"Something broke: {e}")
                self.mouth.chime("error")
            finally:
                if not self.awake_until:
                    self.duck.up()
                self.idle()

    def idle(self):
        if STATUS["muted"]:
            status("muted", "mic muted")
        elif self.awake_until:
            status("awake", "listening for your command")
        elif self.follow_until:
            status("listening", "say a follow-up, or Hey MONOLITH")
        else:
            status("listening", "say \"Hey MONOLITH\"")

    def wake(self):
        """Push to talk, or a bare 'Hey MONOLITH'."""
        self.duck.down()
        self.mouth.chime("wake")
        self.follow_until = 0
        self.awake_until = time.monotonic() + CONF["awake_s"]
        self.idle()

    def handle_item(self, item):
        kind = item[0]
        if kind == "wake":
            self.busy_until = max(self.busy_until, item[1] if len(item) > 1 else time.monotonic())
            self.session_wake_at = item[2] if len(item) > 2 else self.publish_wake()
            return self.wake()
        if kind == "text":
            self.session_wake_at = 0
            return self.act(item[1], typed=True)
        if kind == "ptt":
            status("hearing", "transcribing")
            text = self.ears.hear(item[1])
            if not text or not re.search(r"[A-Za-z]", text):
                remember("ptt", "", "didn't catch anything"); return self.mouth.chime("error")
            self.session_wake_at = item[3] if len(item) > 3 else self.publish_wake()
            rest = wake_split(text)
            if rest == "":
                self.busy_until = max(self.busy_until, item[2])
                return self.wake()
            return self.act(text if rest is None else rest)
        pcm, started = item[1], item[2]
        if STATUS["muted"] or started < self.busy_until:
            return
        if not self.ears.has_speech(pcm):
            LOG.debug("ignored microphone segment without speech")
            return
        status("hearing", "transcribing")
        text = self.ears.hear(pcm)
        if STATUS["muted"] or not text or not re.search(r"[A-Za-z]", text):
            return
        rest = wake_split(text)
        if rest is None:
            if self.awake_until and started <= self.awake_until:
                return self.act(text)
            if self.follow_until and started <= self.follow_until:
                self.follow_until = 0
                return self.act(text, follow=True)
            # This full transport command is also a hands-free shortcut. A lone "next",
            # a lyric containing the phrase, or a user who enabled strict wake still needs a wake.
            if not CONF["wake_needs_hey"] and _is_quick_skip(text):
                self.session_wake_at = self.publish_wake()
                return self.act("play next song")
            LOG.debug("ignored (no wake word): %r", text)
            return
        self.session_wake_at = self.publish_wake()
        if not rest:
            return self.wake()
        self.duck.down()
        self.mouth.chime("wake")
        self.act(rest)

    def act(self, text, typed=False, follow=False):
        self.awake_until = self.follow_until = 0
        if not typed and _is_quick_skip(text):
            text = "play next song"
        try:
            return self._answer(text, typed, follow)
        finally:
            self.busy_until = time.monotonic()

    def _answer(self, text, typed, follow):
        text = text.strip().strip(".").strip()
        if not text:
            return
        if re.fullmatch(r"(?i)(never ?mind|cancel|nothing|forget it|go to sleep|stop listening|that'?s all|thanks?( you)?)\W*", text):
            self.awake_until = self.follow_until = 0
            remember("cancel", text, "Okay.")
            return self.mouth.chime("sleep")
        status("thinking", f"“{text}”")
        STATUS["heard"] = text
        r = monolith_needle(text, self.session_wake_at)
        if r is None and _is_quick_skip(text):
            r = {"handled": True, "msg": "I couldn't reach MONOLITH to skip the song."}
        if r and r.get("handled"):
            msg = r.get("msg") or "done"
            remember("command", text, msg, calls=r.get("calls"), conf=r.get("conf"))
            notify("🪡 " + text, msg)
            self.mouth.say(msg)
            return
        if time.time() - self.hist_at > 120:
            self.history = []
        self.mouth.chime("think")
        status("thinking", "asking MONOLITH FAST")
        try:
            cfg, ans = ask_fast(text, self.history)
        except Exception as e:
            LOG.error("MONOLITH FAST failed: %s", e)
            cfg, ans = None, f"MONOLITH FAST didn't answer ({type(e).__name__}). Is Ollama running?"
        note = "" if r is not None else " (MONOLITH wasn't reachable, so commands are off)"
        remember("answer", text, ans + note, model=(cfg or {}).get("model"))
        self.history += [{"role": "user", "content": text}, {"role": "assistant", "content": ans}]
        self.hist_at = time.time()
        notify("🤖 " + text, ans)
        self.mouth.say(ans)
        if CONF["follow_up_s"] and cfg:
            self.follow_until = time.monotonic() + CONF["follow_up_s"]

    def start(self):
        self.mouth.setup()
        threading.Thread(target=self.native_wake_loop, daemon=True, name="music-wake").start()
        threading.Thread(target=self.mic_loop, daemon=True, name="mic").start()
        threading.Thread(target=self.work_loop, daemon=True, name="work").start()
        threading.Thread(target=fast_config, daemon=True).start()


ASSIST = None


# ---------------------------------------------------------------- the page on :8870 (and /status for MONOLITH)
ALLOWED_HOSTS = {"localhost", "127.0.0.1", "::1", socket.gethostname().lower()}
PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Hey MONOLITH · MONOLITH</title><style>
:root{color-scheme:dark;--bg:#080c0e;--panel:#101719;--screen:#0b1416;--line:#304044;--ink:#e0e9e9;--dim:#a0b0b2;--acc:#68e7dc;--guide:#eab86a;--alert:#ff8884;--mono:'IBM Plex Mono',ui-monospace,'DejaVu Sans Mono',monospace}
:root[data-theme=amber]{--acc:#ffc06e;--guide:#d99c77}:root[data-theme=synthwave]{--acc:#f39ada}:root[data-theme=phosphor]{--acc:#99e88d}:root[data-theme=ember]{--acc:#ff996b}:root[data-theme=ghost]{--acc:#d1d8df}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 'Barlow',system-ui,sans-serif}
main{max-width:880px;margin:auto;padding:clamp(20px,5vw,58px) clamp(16px,4vw,40px)}header,.scope-head,.keys{display:flex;align-items:center;justify-content:space-between;gap:12px}
header{border-bottom:2px solid var(--line);padding:0 0 12px;margin-bottom:22px}.wordmark,h1,h2,.state,.cmd,.key,dt,time{font-family:var(--mono)}.wordmark{color:var(--acc);font-weight:bold;letter-spacing:.13em;font-size:13px}#ver{color:var(--dim);font:12px var(--mono)}
h1{font-size:clamp(32px,7vw,60px);letter-spacing:-.07em;line-height:1.03;margin:0 0 18px}h2{margin:0;font-size:13px;letter-spacing:.035em;font-weight:600}
.console{background:var(--panel);border:1px solid var(--line);border-top:2px solid var(--acc);padding:clamp(12px,3vw,23px)}
.scope-head{margin-bottom:12px}.state{color:var(--acc);font-size:12px;font-weight:700}.state::before{content:'';display:inline-block;width:7px;height:7px;background:currentColor;margin-right:7px}.state[data-phase=error],.state[data-phase=off]{color:var(--alert)}.state[data-phase=muted]{color:var(--dim)}
.screen{border:1px solid var(--line);background:var(--screen);position:relative}canvas{display:block;width:100%;height:clamp(100px,17vw,142px)}
.keys{padding:7px 9px;color:var(--dim);font:11px var(--mono);flex-wrap:wrap}.legend{display:inline-flex;gap:14px}.key i{display:inline-block;width:11px;vertical-align:middle;margin-right:4px;border-top:2px solid var(--acc)}.key .gate{border-color:var(--guide);border-top-style:dashed}.key .wake{width:2px;height:9px;border:0;background:var(--ink)}
#msg{margin:.8em 0 0;overflow-wrap:anywhere}.routes{display:grid;grid-template-columns:repeat(auto-fit,minmax(175px,1fr));gap:.7em 1em;padding:12px 0 0;border-top:1px solid var(--line);margin:12px 0 0}
dt{font-size:11px;color:var(--dim);margin-bottom:3px}dd{margin:0;overflow-wrap:anywhere;font-size:13px}form{display:flex;gap:8px;margin:12px 0 22px;flex-wrap:wrap}
details{margin-top:12px;color:var(--dim);font-size:13px}summary{width:fit-content;cursor:pointer}details dd{color:var(--ink)}
button,input{border:1px solid var(--line);background:var(--panel);color:var(--ink);padding:9px 13px;min-height:42px;font:inherit;border-radius:2px}button{cursor:pointer}button:hover,button:focus-visible,input:focus-visible{border-color:var(--acc);outline:1px solid var(--acc)}#pt{background:var(--acc);color:#071315;font-weight:700;touch-action:none;user-select:none}
input{flex:1;min-width:135px}article{padding:12px 0;border-bottom:1px solid var(--line)}.meta,.empty{color:var(--dim);font-size:12px}.meta{display:flex;gap:12px}.cmd{color:var(--acc);font-size:14px;margin:5px 0}.a{white-space:pre-wrap;overflow-wrap:anywhere}
@media(max-width:480px){.routes{grid-template-columns:1fr 1fr}input{order:3;flex-basis:100%}main{padding-inline:12px}}
</style></head><body><main><header><span class="wordmark">MONOLITH</span><span id="ver"></span></header>
<h1>Hey MONOLITH</h1>
<section class="console" aria-label="Voice receiver"><div class="scope-head"><h2>MIC INPUT</h2><span id="phase" class="state" role="status">CONNECTING</span></div>
<div class="screen"><canvas id="scope" role="img" aria-label="Eight seconds of live microphone level, detection threshold and confirmed wake marks"></canvas>
<div class="keys"><span class="legend"><span class="key"><i></i>Level</span><span class="key"><i class="gate"></i>Gate</span><span class="key"><i class="wake"></i>Wake</span></span><span>8 seconds</span></div></div>
<p id="msg"></p><dl class="routes"><div><dt>Microphone</dt><dd id="mic">—</dd></div><div><dt>Speaker echo</dt><dd id="echo">—</dd></div><div><dt>Speech filter</dt><dd id="vad">—</dd></div></dl>
<details><summary>Voice and timing</summary><dl class="routes"><div><dt>Speech output</dt><dd id="tts">—</dd></div><div><dt>Answer model</dt><dd id="model">—</dd></div><div><dt>Last transcription</dt><dd id="stt">—</dd></div><div><dt>Last answer</dt><dd id="llm">—</dd></div></dl></details></section>
<form id="controls"><button type="button" id="pt" title="Hold to talk or tap to wake">Hold to talk</button><button type="button" id="mu">Mute</button>
<input id="tx" aria-label="Type a command or question" placeholder="Type a command or question"></form>
<h2>ACTIVITY</h2><div id="log"><p class="empty">No activity yet.</p></div></main><script>
'use strict';
const E=id=>document.getElementById(id);
const theme=document.cookie.match(/(?:^|;\s*)mono-theme=([a-z]+)/);if(theme)document.documentElement.dataset.theme=theme[1];
const canvas=E('scope'),ctx=canvas.getContext('2d'),samples=[];let lastWake=null,lastDraw=0,lastEvent=0;
const reduce=window.matchMedia('(prefers-reduced-motion: reduce)');
function drawScope(){
 const box=canvas.getBoundingClientRect(),w=Math.round(box.width),h=Math.round(box.height),d=Math.min(devicePixelRatio||1,2);
 if(!w||!h||!ctx)return;
 if(canvas.width!==Math.round(w*d)||canvas.height!==Math.round(h*d)){canvas.width=Math.round(w*d);canvas.height=Math.round(h*d)}
 ctx.setTransform(d,0,0,d,0,0);ctx.clearRect(0,0,w,h);
 const css=getComputedStyle(document.documentElement),color=k=>css.getPropertyValue(k).trim();
 const now=performance.now(),x=s=>w-(now-s.t)*w/8000,y=v=>h-7-(h-16)*Math.max(0,Math.min(1,v));
 ctx.lineWidth=1;ctx.strokeStyle=color('--line');ctx.globalAlpha=.55;ctx.beginPath();
 for(let i=1;i<8;i++){ctx.moveTo(w*i/8,0);ctx.lineTo(w*i/8,h)}for(let i=1;i<4;i++){ctx.moveTo(0,h*i/4);ctx.lineTo(w,h*i/4)}ctx.stroke();ctx.globalAlpha=1;
 for(const [field,tint,dash] of [['gate','--guide',[4,4]],['bar','--acc',[]]]){
  ctx.strokeStyle=color(tint);ctx.lineWidth=field==='bar'?2:1;ctx.setLineDash(dash);ctx.beginPath();
  let prev=null;for(const s of samples){if(!prev||s.t-prev.t>1250)ctx.moveTo(x(s),y(s[field]));else ctx.lineTo(x(s),y(s[field]));prev=s}ctx.stroke()
 }
 ctx.setLineDash([]);ctx.fillStyle=color('--ink');for(const s of samples)if(s.wake){ctx.fillRect(x(s),2,1,h-5);ctx.fillRect(x(s)-2,2,5,3)}
}
function sample(v){
 const t=performance.now(),wake=Number.isSafeInteger(v.wake_at)&&lastWake!==null&&v.wake_at>lastWake;
 if(Number.isSafeInteger(v.wake_at))lastWake=Math.max(lastWake||0,v.wake_at);
 samples.push({t,bar:v.bar||0,gate:v.gate||0,wake});while(samples.length&&samples[0].t<t-8000)samples.shift();
 if(!document.hidden&&(wake||t-lastDraw>(reduce.matches?400:60))){lastDraw=t;drawScope()}
}
function setText(id,text){const el=E(id);if(el.textContent!==text)el.textContent=text}
const states={listening:'LISTENING',hearing:'CHECKING INPUT',awake:'AWAKE',thinking:'THINKING',speaking:'SPEAKING',waiting:'WAITING',muted:'MUTED',error:'ERROR',starting:'STARTING'};
function phase(state,muted){const p=E('phase');p.dataset.phase=muted?'muted':state;setText('phase',muted?'MUTED':states[state]||'OFFLINE')}
window.addEventListener('resize',drawScope);
if(window.EventSource){
 const es=new EventSource('/events');es.onmessage=e=>{try{const v=JSON.parse(e.data);lastEvent=performance.now();sample(v);phase(v.ptt?'awake':v.state,v.muted)}catch(_){}};
 es.onerror=()=>{lastEvent=0;lastWake=null}
}
async function post(u,b){const r=await fetch(u,{method:'POST',headers:{'X-Mono':'1','Content-Type':'application/json'},body:JSON.stringify(b||{}),keepalive:true});if(!r.ok)throw Error('Request failed');return r.json()}
let held=null,requests=Promise.resolve();
function hold(key){if(held!==null)return;held=key;requests=requests.then(()=>post('/ptt',{down:true})).catch(()=>setText('msg','Push-to-talk unavailable'))}
function release(key){if(held===null||held!==key)return;held=null;requests=requests.then(()=>post('/ptt',{down:false})).catch(()=>setText('msg','Release could not be confirmed'))}
const pt=E('pt');pt.onpointerdown=e=>{if(e.button===0&&e.isPrimary){e.preventDefault();pt.setPointerCapture(e.pointerId);hold(e.pointerId)}};
pt.onpointerup=pt.onpointercancel=pt.onlostpointercapture=e=>release(e.pointerId);
pt.onkeydown=e=>{if(e.key===' '||e.key==='Enter'){e.preventDefault();if(!e.repeat)hold(e.key)}};
pt.onkeyup=e=>{if(e.key===' '||e.key==='Enter'){e.preventDefault();release(e.key)}};
pt.onblur=()=>release(held);window.addEventListener('blur',()=>release(held));window.addEventListener('pagehide',()=>release(held));
document.addEventListener('visibilitychange',()=>{if(document.hidden)release(held);else drawScope()});
E('mu').onclick=()=>post('/mute').then(tick).catch(()=>setText('msg','Mute control unavailable'));
E('controls').onsubmit=e=>{e.preventDefault();const input=E('tx'),text=input.value.trim();if(text)post('/text',{text}).then(()=>{if(input.value.trim()===text)input.value='';tick()}).catch(()=>setText('msg','Command could not be sent'))};
let lastLog='',polling=false;
function renderLog(rows){const signature=JSON.stringify(rows);if(signature===lastLog)return;lastLog=signature;
 const log=E('log');log.replaceChildren();
 if(!rows.length){const p=document.createElement('p');p.className='empty';p.textContent='No activity yet.';log.append(p);return}
 for(const row of rows){const a=document.createElement('article');for(const [cl,txt] of [['meta',row.t+'  /  '+({command:'Needle command',answer:'MONOLITH FAST'}[row.kind]||row.kind)],['cmd',row.heard],['a',row.reply]]){if(!txt)continue;const n=document.createElement('div');n.className=cl;n.textContent=txt;a.append(n)}log.append(a)}
}
async function tick(){if(polling)return;polling=true;try{
 const r=await fetch('/status',{cache:'no-store'});if(!r.ok)throw Error();const s=await r.json();
 if(!lastEvent||performance.now()-lastEvent>1600){const sc=v=>Math.min(1,Math.sqrt((v||0)/.2));sample({bar:sc(s.level),gate:sc(s.floor),wake_at:s.wake_at});phase(s.state,s.muted)}
 setText('msg',s.msg||'');setText('mic',s.mic||'Waiting for microphone');setText('ver','v'+s.version);
 setText('echo',s.echo_status||'Waiting for audio');E('echo').title=s.echo_reference||'';
 setText('tts',s.tts||'—');setText('model',s.model||'—');setText('stt',s.stt_ms==null?'—':s.stt_ms+' ms');setText('llm',s.llm_ms==null?'—':(s.llm_ms/1000).toFixed(1)+' s');
 setText('vad',s.speech_gate||'Initializing');setText('mu',s.muted?'Unmute':'Mute');renderLog(s.log||[]);
 }catch(_){phase('off',false);setText('msg','Voice service unavailable');lastWake=null;samples.length=0;drawScope()}finally{polling=false}}
setInterval(tick,900);tick();
</script></body></html>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _host_ok(self):
        h = (self.headers.get("Host") or "").strip().lower()
        h = h[1:h.index("]")] if h.startswith("[") and "]" in h else h.rsplit(":", 1)[0] if ":" in h else h
        if h in ALLOWED_HOSTS:
            return True
        self._send({"msg": "forbidden host"}, 403)
        return False

    def _cors(self):
        o = self.headers.get("Origin") or ""
        m = re.match(r"^https?://([^/:]+|\[[^\]]+\])(:\d+)?$", o)
        if m and m.group(1).strip("[]").lower() in ALLOWED_HOSTS:
            self.send_header("Access-Control-Allow-Origin", o)
            self.send_header("Access-Control-Allow-Headers", "X-Mono, Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Vary", "Origin")

    def _send(self, body, code=200, ctype="application/json"):
        data = (body if isinstance(body, str) else json.dumps(body, default=list)).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        self.send_response(204); self._cors(); self.end_headers()

    def do_GET(self):
        if not self._host_ok():
            return
        if self.path.startswith("/level"):          # tiny, for a 10-20 Hz mic bar
            return self._send(level_view())
        if self.path.startswith("/events"):         # or one stream instead of polling: level ~15 times a second
            return self._events()
        if self.path.startswith("/status"):
            s = dict(STATUS); s["log"] = list(STATUS["log"])[:12]
            s["wake_at"] = ASSIST.wake_at if ASSIST else 0
            return self._send(s)
        if self.path in ("/", "/index.html"):
            return self._send(PAGE, ctype="text/html")
        self._send({"msg": "not found"}, 404)

    def _events(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        try:
            while True:
                self.wfile.write(b"data: " + json.dumps(level_view()).encode() + b"\n\n")
                self.wfile.flush()
                time.sleep(1 / 15)
        except Exception:
            return

    def do_POST(self):
        if not self._host_ok():
            return
        if self.headers.get("X-Mono") != "1":                 # forces a CORS preflight: other websites can't drive it
            return self._send({"msg": "forbidden"}, 403)
        try:
            b = json.loads(self.rfile.read(min(8192, int(self.headers.get("Content-Length", 0) or 0))) or b"{}")
        except Exception:
            b = {}
        if self.path == "/ptt":
            return self._send({"ok": ASSIST.ptt(bool(b.get("down")))})
        if self.path == "/wake":
            accepted = bool(ASSIST.publish_wake(enqueue=True))
            return self._send({"ok": accepted}, 200 if accepted else 503)
        if self.path == "/mute":
            STATUS["muted"] = (not STATUS["muted"]) if "on" not in b else bool(b["on"])
            ASSIST.idle(); return self._send({"muted": STATUS["muted"]})
        if self.path == "/reload-wake":
            try:
                with open(CONF_FILE) as f:
                    saved = json.load(f)
                settings = {k: saved.get(k, []) for k in ("wake_variants", "wake_words")}
            except (OSError, ValueError, AttributeError, KeyError):
                return self._send({"ok": False, "msg": "could not read wake settings"}, 500)
            CONF.update(settings)
            return self._send({"ok": True})
        if self.path == "/text":
            t = str(b.get("text", "")).strip()[:500]
            if t:
                _put(("text", t))
            return self._send({"ok": bool(t)})
        self._send({"msg": "not found"}, 404)


LEVEL = collections.deque([0.0] * 3, maxlen=3)       # peak of the last ~90 ms, so the bar doesn't flicker


def level_view():
    lv, thr = STATUS["level"], STATUS["floor"] or 0.006
    bar = lambda v: round(min(1.0, math.sqrt(max(0.0, v) / 0.2)), 3)    # same scale as the :8870 page
    return {"level": lv, "bar": bar(lv), "gate": bar(thr), "speech": lv > thr, "state": STATUS["state"],
            "muted": STATUS["muted"], "ptt": ASSIST.ptt_buf is not None if ASSIST else False,
            "wake_at": ASSIST.wake_at if ASSIST else 0,
            "heard": STATUS["heard"], "reply": STATUS["reply"], "kind": STATUS["kind"], "at": STATUS["at"]}


def _put(item):
    try:
        ASSIST.q.put_nowait(item)
    except queue.Full:
        pass


def save_json(path, obj):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(obj, f, indent=2)
        os.replace(tmp, path)
        return True
    except Exception as e:
        LOG.warning("save %s: %s", path, e)
        return False


def setup_logging():
    os.makedirs(STATE, exist_ok=True)
    LOG.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    for h in (logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=2), logging.StreamHandler()):
        h.setFormatter(fmt); LOG.addHandler(h)


def run():
    global ASSIST
    setup_logging()
    if not os.path.exists(CONF_FILE):
        save_json(CONF_FILE, DEFAULTS)
    LOG.info("Hey MONOLITH %s starting (page http://localhost:%d)", VERSION, PORT)
    ASSIST = Assistant()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    srv.daemon_threads = True
    ASSIST.start()
    srv.serve_forever()


# ---------------------------------------------------------------- command line helpers
def in_venv_or_reexec():
    try:
        import cactus  # noqa: F401
        return
    except ImportError:
        pass
    # A venv's bin/python is a symlink to /usr/bin/python3, so compare the venv folder, not the interpreter file.
    if os.path.exists(VPY) and os.path.realpath(sys.prefix) != os.path.realpath(VENV) and not os.environ.get("HEY_MONOLITH_REEXEC"):
        os.environ["HEY_MONOLITH_REEXEC"] = "1"
        os.execv(VPY, [VPY, "-I", os.path.abspath(__file__)] + sys.argv[1:])
    sys.exit("Hey MONOLITH is not installed yet. Run:  cd ~/Downloads && sudo python3 hey-monolith.py --install")


def test_mic(seconds=5):
    in_venv_or_reexec()
    setup_logging()
    with _open_mic() as stream:
        print(f"Recording {seconds} s from {STATUS['mic']}. {STATUS['echo_status']}")
        if STATUS["echo_reference"]:
            print("  Playback reference:", STATUS["echo_reference"])
        print("  Say: Hey MONOLITH, put on some jazz")
        pcm, peak, levels = bytearray(), 0.0, []
        for _ in range(round(seconds * RATE / FRAME)):
            b = stream.read(FRAME * 2)
            if not b:
                break
            pcm += b
            r = frame_rms(b); levels.append(r); peak = max(peak, r)
    levels.sort()
    quiet = levels[len(levels) // 5] if levels else 0
    print(f"  room noise {quiet:.4f}, loudest {peak:.4f} (speech must beat {max(CONF['vad_min'], quiet * 3):.4f})")
    if peak < 0.003:
        print("  The mic is silent. Pick the right input in Settings > Sound, or set \"mic\" in", CONF_FILE.replace(HOME, "~"))
    e = Ears()
    if not e.ready():
        sys.exit("  " + str(e.err))
    speech = e.has_speech(bytes(pcm))
    print(f"  Passive speech check ({STATUS.get('speech_gate', 'unknown')}): {'passed' if speech else 'rejected'}")
    text = e.hear(bytes(pcm))
    print(f"  Whistle heard ({STATUS['stt_ms']} ms): {text!r}")
    rest = wake_split(text)
    if rest is None and not CONF["wake_needs_hey"] and _is_quick_skip(text):
        print("  Matched the standalone next-song shortcut.")
    else:
        print("  wake word:", "YES, command = %r" % rest if rest is not None else "not heard")


def _record(seconds):
    pcm = bytearray()
    with _open_mic() as stream:
        for _ in range(round(seconds * RATE / FRAME)):
            chunk = stream.read(FRAME * 2)
            if not chunk:
                break
            pcm += chunk
    return bytes(pcm)


def _service(path, body=None):
    try:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=data,
                                     headers={"Content-Type": "application/json", "X-Mono": "1"})
        with urllib.request.urlopen(req, timeout=3) as response:
            return json.load(response)
    except Exception:
        return None


def _training_prefix(text, tail):
    words = _norm_words(text)
    if tail:
        suffix = _norm_words(tail)
        if words[-len(suffix):] != suffix:
            return ""
        words = words[:-len(suffix)]
    return " ".join(words) if 1 <= len(words) <= 4 else ""


def _save_wake_variants(conf, variants, service):
    conf["wake_variants"] = variants
    if not save_json(CONF_FILE, conf):
        sys.exit(f"Could not save wake words to {CONF_FILE}")
    CONF.update(conf)
    if service is None:
        print("  The service will read these settings when it starts.")
    elif (_service("/reload-wake", {}) or {}).get("ok"):
        print("  Wake settings are active.")
    elif service.get("version") == "0.1.2" and (_service("/level") or {}).get("muted") is False:
        result = subprocess.run(["systemctl", "--user", "restart", NAME], capture_output=True)
        print("  Voice service restarted." if result.returncode == 0 else "  Apply settings with: systemctl --user restart hey-monolith")
    else:
        print("  The running service did not reload. Apply the saved settings with: systemctl --user restart hey-monolith")


def train_wake(arg=""):
    """Learn repeated transcriptions of a deliberate wake phrase."""
    service = _service("/status")
    if arg == "reset":
        _save_wake_variants(load_conf(), [], service)
        print("Learned wake variants cleared.")
        return
    phrase = arg.strip() or "Hey MONOLITH"
    words = _norm_words(phrase)
    if not 1 <= len(words) <= 4:
        sys.exit("Choose a wake phrase of one to four words.")
    greeting = _greeting_end(words, 0)
    if not any(w not in _HEY for w in words) or greeting == len(words):
        sys.exit("Include a name in the wake phrase.")
    if CONF["wake_needs_hey"] and not greeting:
        sys.exit("Greeting required by wake_needs_hey. Try a phrase such as \"Hey Atlas\".")
    in_venv_or_reexec()
    command, reason = mic_command()
    if not command:
        sys.exit(reason)
    e = Ears()
    if not e.ready():
        sys.exit(str(e.err))
    mute_for_training = service is not None and service.get("muted") is False
    if mute_for_training and not (_service("/mute", {"on": True}) or {}).get("muted"):
        sys.exit("Could not mute the running assistant for the recordings. Try training again.")
    found = collections.Counter()
    understood = 0
    takes = [None] * 5 + ["what time is it"] * 3
    common = {"yes", "no", "the", "and", "i", "you", "so", "what", "thank you", "thanks"}
    print(f"\nTeaching the wake phrase {phrase!r}. Speak from where you usually sit.\n")
    previous_names = CONF.get("wake_words")
    if arg:
        # Use the explicitly named target as a Whistle hint from the first take.
        CONF["wake_words"] = _wake_strings(previous_names) + [phrase]
    try:
        for i, tail in enumerate(takes, 1):
            say = f"{phrase}, {tail}" if tail else phrase
            input(f'  {i}/{len(takes)}  press Enter, then say: "{say}" ')
            text = e.hear(_record(3.5 if tail else 2.5))
            prefix = _training_prefix(text, tail)
            if not prefix:
                note = "unclear sample; skipped"
            elif wake_split(prefix) == "":
                understood += 1
                note = "already recognized"
            elif len(prefix) < 3 or prefix in common or all(w in _HEY for w in prefix.split()):
                note = "too common to use as a wake phrase"
            elif CONF["wake_needs_hey"] and not _greeting_end(prefix.split(), 0):
                note = "greeting missing; say the greeting clearly on the next take"
            else:
                found[prefix] += 1
                note = f"heard {prefix!r} in {found[prefix]} sample(s)"
            print(f"        heard: {text!r} ({note})")
    finally:
        CONF["wake_words"] = previous_names
        if mute_for_training and (_service("/mute", {"on": False}) or {}).get("muted") is not False:
            print("  Could not restore the microphone. Check the mute button.")
    c = load_conf()
    have = _wake_strings(c.get("wake_variants"))
    existing = {" ".join(_norm_words(v)) for v in have}
    new = [v for v, count in found.most_common() if count >= 2 and v not in existing]
    names = _wake_strings(c.get("wake_words"))
    add_name = bool(arg) and words not in [_norm_words(name) for name in names]
    if add_name:
        c["wake_words"] = names + [phrase]
    if add_name or new:
        _save_wake_variants(c, have + new, service)
        if add_name:
            print("  Saved wake phrase:", repr(phrase))
        if new:
            print("  Learned variants:", ", ".join(repr(v) for v in new))
    elif understood == len(takes):
        print("  Every recording was already recognized.")
    else:
        print("  No new variant appeared clearly in two recordings. Your saved wake phrases are unchanged.")
    print("  To clear learned variants: python3 ~/monolith/apps/voice/hey-monolith.py --train-wake reset")


def cli_say(text):
    """Send text through the running service (or report what it would do)."""
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}/text", data=json.dumps({"text": text}).encode(),
                                     headers={"Content-Type": "application/json", "X-Mono": "1"})
        urllib.request.urlopen(req, timeout=5).read()
        print("sent. Watch http://localhost:%d" % PORT)
    except Exception as e:
        print("Hey MONOLITH isn't running:", e)


def cli_status():
    try:
        s = json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/status", timeout=3))
        keys = ("version", "state", "msg", "mic", "echo_status", "echo_reference",
                "speech_gate", "tts", "model", "stt_ms", "heard", "reply")
        print(json.dumps({k: s[k] for k in keys if k in s}, indent=2))
    except Exception as e:
        print("Hey MONOLITH isn't running:", e)
        print("  journalctl --user -u hey-monolith -n 30")


# ---------------------------------------------------------------- install
def _uid():
    return OWNER.pw_uid


def as_user(cmd, **kw):
    """Run a command as you (not root), with his user session, so systemctl --user and the mic work."""
    env = dict(os.environ, HOME=HOME, USER=OWNER.pw_name, LOGNAME=OWNER.pw_name,
               XDG_RUNTIME_DIR=f"/run/user/{_uid()}", DBUS_SESSION_BUS_ADDRESS=f"unix:path=/run/user/{_uid()}/bus")
    env.pop("SUDO_USER", None)
    if os.geteuid() == 0 and _uid() != 0:
        cmd = ["runuser", "-u", OWNER.pw_name, "--"] + cmd
    return subprocess.run(cmd, env=env, **kw)


def own(path):
    if os.geteuid() == 0 and _uid() != 0:
        subprocess.run(["chown", "-R", f"{OWNER.pw_uid}:{OWNER.pw_gid}", path], capture_output=True)


def mkdirs_owned(path):
    """mkdir -p, and every folder it creates belongs to you (sudo must not leave root-owned folders in his home)."""
    made, p = [], os.path.abspath(path)
    while not os.path.exists(p):
        made.append(p); p = os.path.dirname(p)
    for d in reversed(made):
        os.mkdir(d)
        own(d)


def say_step(ok, msg):
    print(f"  {'OK ' if ok else '!! '} {msg}")


def fetch(url, dest, sha=None):
    tmp = dest + ".part"
    with urllib.request.urlopen(url, timeout=60) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)
    if sha and hashlib.sha256(open(tmp, "rb").read()).hexdigest() != sha:
        os.remove(tmp)
        raise RuntimeError("checksum mismatch")
    os.replace(tmp, dest)


def _file_digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def prepare_kokoro():
    """Install verified assets as the desktop user and check the voice before selecting it."""
    for name, digest in KOKORO_FILES.items():
        dest = os.path.join(VOICES, name)
        if os.path.isfile(dest) and _file_digest(dest) == digest:
            continue
        with tempfile.NamedTemporaryFile(dir=VOICES, prefix=".kokoro-", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            with urllib.request.urlopen(f"{KOKORO_RELEASE}/{name}", timeout=120) as response, open(tmp_path, "wb") as f:
                shutil.copyfileobj(response, f, 1 << 20)
            if _file_digest(tmp_path) != digest:
                raise ValueError(f"Checksum mismatch for {name}")
            os.replace(tmp_path, dest)
        finally:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
    audio, rate = load_kokoro().create("Ready.", voice="af_heart", lang="en-us")
    if not len(audio) or not rate:
        raise RuntimeError("Kokoro produced no audio")


def install_voice():
    if use_kokoro():
        print("  .. preparing Kokoro Heart for offline CPU speech (121 MB on first install)")
        p = as_user([VPY, "-m", "pip", "install", "-q", "--disable-pip-version-check", KOKORO_WHEEL],
                    capture_output=True, text=True)
        if p.returncode == 0:
            p = as_user([VPY, "-I", APP, "--prepare-kokoro"], capture_output=True, text=True)
        if p.returncode == 0:
            say_step(True, "Kokoro Heart ready; offline speech test passed")
            return
        say_step(False, "Kokoro unavailable; preparing the local Piper fallback: " + p.stderr[-350:])
    v = CONF["voice"]
    onnx = f"{VOICES}/{v}.onnx"
    if os.path.isfile(onnx) and os.path.isfile(onnx + ".json"):
        say_step(True, f"Piper voice {v} present")
        return
    p = as_user([VPY, "-m", "piper.download_voices", v, "--data-dir", VOICES], capture_output=True, text=True)
    ready = p.returncode == 0 and os.path.isfile(onnx) and os.path.isfile(onnx + ".json")
    say_step(ready, f"Piper voice {v} ready" if ready else "Piper voice unavailable: " + p.stderr[-250:])


def install():
    print(f"\nHEY MONOLITH {VERSION} install for {OWNER.pw_name} ({HOME})\n")
    if os.geteuid() == 0 and _uid() == 0:
        sys.exit("Run it with sudo from your own account (not a root shell), so it installs for you:  "
                 "cd ~/Downloads && sudo python3 hey-monolith.py --install")
    # 1) system bits (only with sudo, only what's missing)
    need = [pkg for tool, pkg in (("parec", "pulseaudio-utils"), ("pactl", "pulseaudio-utils"), ("notify-send", "libnotify-bin"))
            if not _have(tool)]
    if not _have("gst-launch-1.0") or not _have("gst-inspect-1.0"):
        need.append("gstreamer1.0-tools")
    if not _gst_plugin("pulsesrc"):
        need.append("gstreamer1.0-pulseaudio")
    if not _gst_plugin("webrtcdsp"):
        need.append("gstreamer1.0-plugins-bad")
    try:
        import ensurepip  # noqa: F401
    except ImportError:
        need.append(f"python3.{sys.version_info.minor}-venv")
    need = sorted(set(need))
    if need:
        if os.geteuid() == 0:
            p = subprocess.run(["apt-get", "install", "-y"] + need, capture_output=True, text=True)
            if p.returncode:                       # stale package lists: refresh once and retry
                subprocess.run(["apt-get", "update"], capture_output=True)
                p = subprocess.run(["apt-get", "install", "-y"] + need, capture_output=True, text=True)
            say_step(p.returncode == 0, "installed " + " ".join(need) if p.returncode == 0 else "apt failed: " + p.stderr[-200:])
        else:
            say_step(False, "missing " + " ".join(need) + ": run again with sudo to add them")
    # 2) files
    for d in (APP_DIR, VOICES, STATE, UNIT_DIR):
        mkdirs_owned(d)
    me = os.path.abspath(__file__)
    if os.path.realpath(me) != os.path.realpath(APP):
        shutil.copy2(me, APP)
    say_step(True, f"app at {APP.replace(HOME, '~')}")
    if not os.path.exists(CONF_FILE):
        save_json(CONF_FILE, DEFAULTS)
    else:      # keep your settings, add any new keys
        c = load_conf(); save_json(CONF_FILE, c)
    for d in (APP_DIR, STATE, VOICES):
        own(d)
    # 3) venv with cactus (Whistle) and piper (voice)
    if not os.path.exists(VPY):
        p = as_user([sys.executable, "-m", "venv", VENV], capture_output=True, text=True)
        if p.returncode:
            sys.exit("could not make the venv: " + p.stderr[-300:] + "\n  fix:  sudo apt install python3-venv  then run this again")
    chk = as_user([VPY, "-c", "import importlib.metadata as m, json; print(json.dumps({p: m.version(p) for p in %r}))" % list(PIN)],
                  capture_output=True, text=True)
    try:
        have = json.loads(chk.stdout)
    except Exception:
        have = {}
    if have != PIN:
        print("  .. installing the speech engine and voice (one time, about 240 MB on disk)")
        p = as_user([VPY, "-m", "pip", "install", "-q", "--disable-pip-version-check"] + [f"{k}=={v}" for k, v in PIN.items()],
                    capture_output=True, text=True)
        say_step(p.returncode == 0, "cactus-compute + piper-tts installed" if p.returncode == 0 else "pip failed:\n" + p.stderr[-800:])
        if p.returncode:
            sys.exit(1)
    else:
        say_step(True, "cactus-compute + piper-tts already installed")
    # Older/offline installations retain energy-based capture if the optional wheel is unavailable.
    p = as_user([VPY, "-m", "pip", "install", "-q", "--disable-pip-version-check", VAD_WHEEL],
                capture_output=True, text=True)
    say_step(p.returncode == 0, "WebRTC speech detector installed" if p.returncode == 0 else
             "WebRTC speech detector unavailable; using the microphone energy gate: " + p.stderr[-250:])
    # 4) Whistle weights (from the Needle folder)
    w = f"{NEEDLE_DIR}/whistle.cact"
    if not os.path.exists(f"{NEEDLE_DIR}/libcactus.so"):
        say_step(False, f"Needle engine missing at {NEEDLE_DIR.replace(HOME, '~')} (libcactus.so). Install Needle first.")
    if not os.path.exists(w) or hashlib.sha256(open(w, "rb").read()).hexdigest() != WHISTLE_SHA:
        try:
            print("  .. fetching whistle.cact (17 MB)")
            fetch(WHISTLE_URL, w, WHISTLE_SHA); own(w)
            say_step(True, "whistle.cact downloaded and checked")
        except Exception as e:
            say_step(False, f"whistle.cact not ready ({e}); it waits for {w.replace(HOME, '~')}")
    else:
        say_step(True, "whistle.cact present, checksum OK")
    # 5) Offline speech output; custom Piper voices remain selected on upgrade.
    install_voice()
    # 6) MONOLITH FAST
    cfg = read_owui_fast(CONF["fast_name"])
    if cfg:
        save_json(FAST_FILE, cfg); own(FAST_FILE)
        say_step(True, f"MONOLITH FAST = {cfg['model']} (system prompt {len(cfg['system'])} chars, from Open WebUI)")
    else:
        say_step(False, "couldn't read MONOLITH FAST from Open WebUI now (needs sudo/docker). It will guess the smallest MONOLITH model.")
    # 7) the user service
    unit = f"""[Unit]
Description=Hey MONOLITH voice assistant (wake word, Needle commands, MONOLITH FAST answers)
After=pipewire.service pipewire-pulse.service pulseaudio.service

[Service]
ExecStart={VPY} -I {APP} --run
Restart=always
RestartSec=5
Nice=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target
"""
    open(UNIT, "w").write(unit); own(UNIT)
    if not os.path.isdir(f"/run/user/{_uid()}"):
        say_step(False, "you're not logged in to the desktop right now. After you log in run:  systemctl --user enable --now hey-monolith")
        return
    as_user(["systemctl", "--user", "daemon-reload"], capture_output=True)
    p = as_user(["systemctl", "--user", "enable", NAME], capture_output=True, text=True)
    say_step(p.returncode == 0, "service hey-monolith enabled (starts when you log in)" if p.returncode == 0 else p.stderr[-200:])
    restarted = as_user(["systemctl", "--user", "restart", NAME], capture_output=True, text=True)
    if restarted.returncode:
        sys.exit("Could not restart Hey MONOLITH: " + restarted.stderr[-300:])
    s = None
    for _ in range(40):
        time.sleep(0.5)
        try:
            s = json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/status", timeout=2))
            mode = s.get("echo_status", "")
            if s.get("version") == VERSION and s.get("state") != "starting" and mode and not mode.startswith("Starting"):
                break
        except Exception:
            s = None
    if s and s.get("version") == VERSION:
        print(f"\n  OK  Hey MONOLITH is live: http://localhost:{PORT}   ({s['msg']}; mic {s['mic']}; voice {s['tts']})")
        print("      Audio:", s.get("echo_status") or "waiting for microphone", "·", s.get("speech_gate") or "initializing speech detector")
        print("      Say: \"Hey MONOLITH, put on some jazz\"  or  \"Hey MONOLITH, why do diesels not need spark plugs?\"\n")
    else:
        print("\n  !!  it didn't answer yet. Look:  journalctl --user -u hey-monolith -n 40\n")


def uninstall():
    as_user(["systemctl", "--user", "disable", "--now", NAME], capture_output=True)
    try:
        os.remove(UNIT)
    except OSError:
        pass
    as_user(["systemctl", "--user", "daemon-reload"], capture_output=True)
    print(f"Hey MONOLITH stopped and removed from startup. Files left in {APP_DIR.replace(HOME, '~')} and {STATE.replace(HOME, '~')}.")


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a or a[0] in ("-h", "--help"):
        print(__doc__)
    elif a[0] == "--install":
        install()
    elif a[0] == "--prepare-kokoro":
        prepare_kokoro()
    elif a[0] == "--test-voice":
        in_venv_or_reexec()
        mouth = Mouth()
        mouth.setup()
        print("Voice:", STATUS["tts"], flush=True)
        CONF["speak"] = True
        mouth.say("Here's the next track. Enjoy the music.")
    elif a[0] == "--uninstall":
        uninstall()
    elif a[0] == "--run":
        in_venv_or_reexec(); run()
    elif a[0] == "--train-wake":
        train_wake(" ".join(a[1:]))
    elif a[0] == "--check-wake":
        if len(a) < 2:
            sys.exit('Usage: python3 hey-monolith.py --check-wake "Hey MONOLITH, next song"')
        transcript = " ".join(a[1:])
        command = wake_split(transcript)
        if command is None and not CONF["wake_needs_hey"] and _is_quick_skip(transcript):
            print("Standalone shortcut matched. Command: play next song")
        else:
            print("No wake phrase matched." if command is None else
                  ("Wake phrase only." if not command else f"Wake phrase matched. Command: {command}"))
    elif a[0] == "--test-mic":
        try:
            test_mic(int(a[1]) if len(a) > 1 else 5)
        except (OSError, RuntimeError) as exc:
            sys.exit(f"Microphone test could not record: {exc}")
    elif a[0] == "--say":
        cli_say(" ".join(a[1:]))
    elif a[0] == "--status":
        cli_status()
    else:
        print(__doc__)
