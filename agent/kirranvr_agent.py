#!/usr/bin/env python3
"""KirraNVR Desktop Agent — KirraSyncAU's own unique integration.

Detects this computer's webcam (and any connected camera) and, only
after the user confirms on this desktop, adds it to KirraNVR as a
normal camera: live view, snapshot and recording to the NAS.

Privacy rules baked in:
  * Nothing streams without a KirraNVR token (created in KirraNVR
    Sources -> Desktop Agents; KirraNAS does not mint these tokens),
    explicit user confirmation, and the camera enabled in KirraNVR.
  * Pause/Stop stops capture immediately and tells KirraNVR to drop
    the last frame. A clear CAMERA LIVE indicator shows while streaming.
  * The token is sent in an Authorization header, never in a URL, and
    is never printed/logged.
  * TLS is verified by default. A self-signed KirraNVR certificate is
    only accepted with the explicit --insecure flag / GUI checkbox,
    with a warning.

Capture: OpenCV if installed, otherwise ffmpeg (DirectShow on Windows,
AVFoundation on macOS, V4L2 on Linux). Stdlib otherwise.

Credit: concept, idea and project management — Rasel Mahmud (founder);
developed by Ashi and Arizrah, KirraSyncAU team.
Copyright contact: KirraSyncAU@gmail.com. MIT licence (see repo).
"""
import argparse, json, os, platform, re, shutil, socket, ssl, subprocess
import sys, threading, time, urllib.error, urllib.request, uuid
from pathlib import Path

AGENT_VERSION = "0.3.7"
# Streaming profiles (Rasel: slow streaming fix). Resize BEFORE encode,
# latest-frame-only, keep-alive connection. Balanced is default.
STREAM_PROFILES={
 "low":      {"label":"Low — 640×360 · 15 fps · quality 55 (grid / slow network)",
              "width":640,"height":360,"fps":15,"quality":55},
 "balanced": {"label":"Balanced — 854×480 · 15 fps · quality 65 (default)",
              "width":854,"height":480,"fps":15,"quality":65},
 "high":     {"label":"High — 1280×720 · 15 fps · quality 75",
              "width":1280,"height":720,"fps":15,"quality":75},
 "original": {"label":"Original — camera size · 15 fps · quality 80",
              "width":0,"height":0,"fps":15,"quality":80},
}
PROFILE_ORDER=["low","balanced","high","original"]
def stream_profile(cfg):
    name=str((cfg or {}).get("stream_profile") or "balanced").lower()
    if name not in STREAM_PROFILES: name="balanced"
    return name, STREAM_PROFILES[name]
def degrade_profile(current, avg_send_s, interval_s):
    """Auto-degrade one step when sends can't keep up; recover is
    handled by caller after a sustained good period."""
    if avg_send_s > interval_s*1.5:
        i=PROFILE_ORDER.index(current)
        if i>0: return PROFILE_ORDER[i-1]
    return current
MIC_SAMPLE_RATE=16000
MIC_CHUNK_BYTES=3200  # 0.1s s16le mono 16kHz
CONFIG_NAME = "kirranvr-agent.json"
PAUSE_NAME = "kirranvr-agent-paused.json"
STATUS_NAME = "kirranvr-agent-status.json"

# --- Silent Windows subprocesses (Rasel 30 Dec: ffmpeg black console
# popping on desktop). The agent exe is windowed (console=False), so
# every console child (ffmpeg capture/mic/preview/detect, schtasks)
# MUST use CREATE_NO_WINDOW + SW_HIDE or Windows flashes a black
# console window. stderr goes to the ProgramData log, never a window.
CREATE_NO_WINDOW = 0x08000000
def silent_kwargs():
    """subprocess kwargs that guarantee no console window on Windows.
    No-op elsewhere. stdin DEVNULL so children never wait on a console."""
    if platform.system() != "Windows":
        return {}
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0  # SW_HIDE
    return {"creationflags": CREATE_NO_WINDOW, "startupinfo": si,
            "stdin": subprocess.DEVNULL}
def agent_log_file(name="kirranvr-agent-ffmpeg.log"):
    """Append-mode log in the data dir (ProgramData on Windows),
    size-capped by truncation; falls back to DEVNULL."""
    try:
        d = data_dir_for(); d.mkdir(parents=True, exist_ok=True)
        f = d / name
        if f.exists() and f.stat().st_size > 2_000_000:
            f.write_bytes(f.read_bytes()[-500_000:])
        return open(f, "ab")
    except Exception:
        return subprocess.DEVNULL

def default_config_path():
    """Windows installed agent: config/token/state/logs live in
    C:\\ProgramData\\KirraNVRAgent (writable; Program Files is not).
    Elsewhere: ~/.kirranvr-agent.json."""
    if platform.system() == "Windows":
        base = os.environ.get("ProgramData") or r"C:\ProgramData"
        return Path(base) / "KirraNVRAgent" / CONFIG_NAME
    return Path.home() / ".kirranvr-agent.json"

DEFAULT_CONFIG = default_config_path()

def resolve_config_path(path=None):
    return Path(path) if path else default_config_path()

def data_dir_for(config_path=None):
    return resolve_config_path(config_path).parent

def pause_file_path(config_path=None):
    return data_dir_for(config_path) / PAUSE_NAME

def status_file_path(config_path=None):
    return data_dir_for(config_path) / STATUS_NAME

def is_paused_file(config_path=None):
    return pause_file_path(config_path).exists()

def set_paused_file(paused, config_path=None):
    pf = pause_file_path(config_path)
    if paused:
        pf.parent.mkdir(parents=True, exist_ok=True)
        pf.write_text(json.dumps(
            {"paused": True, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}))
    else:
        try: pf.unlink()
        except OSError: pass
    return pf

def server_host(server):
    m = re.match(r"^[a-z]+://([^/]+)", server or "", re.I)
    return m.group(1) if m else (server or "")

def write_status_file(cfg, device, state, config_path=None, detail=""):
    """Tray status: state/camera/server host only - NEVER the token."""
    sf = status_file_path(config_path)
    data = {"state": state, "version": AGENT_VERSION,
            "camera": (cfg or {}).get("name") or (device or {}).get("name", ""),
            "device_id": (device or {}).get("device_id", ""),
            "server_host": server_host((cfg or {}).get("server", "")),
            "server": (cfg or {}).get("server", ""),
            "microphone_enabled": bool((cfg or {}).get("record_microphone")),
            "microphone_muted": bool((cfg or {}).get("microphone_muted")),
            "microphone_name": (cfg or {}).get("microphone_name",""),
            "mic_live": bool(state=="live" and (cfg or {}).get("record_microphone")
                             and not (cfg or {}).get("microphone_muted")),
            "updated": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "detail": detail}
    try:
        sf.parent.mkdir(parents=True, exist_ok=True)
        sf.write_text(json.dumps(data, indent=2))
    except OSError:
        pass
    return data

def find_ffmpeg():
    """ffmpeg beside the installed exe first (bundled by the BuildKit),
    then beside this script, then PATH."""
    here = []
    try: here.append(Path(sys.executable).resolve().parent)
    except Exception: pass
    try: here.append(Path(__file__).resolve().parent)
    except Exception: pass
    for d in here:
        for name in ("ffmpeg.exe", "ffmpeg"):
            cand = d / name
            try:
                if cand.exists() and cand.stat().st_size > 0:
                    return str(cand)
            except OSError:
                pass
    return shutil.which("ffmpeg")

def device_from_id(device_id, name=""):
    """Rebuild a device dict from a stored device_id (scheduled-task
    runs, where re-detecting may race camera-in-use)."""
    did = device_id or ""
    if did.startswith("dshow:"):
        n = did[6:]; return {"device_id": did, "name": name or n,
                              "kind": "dshow", "index": 0}
    if did.startswith("opencv:"):
        try: i = int(did[7:])
        except ValueError: i = 0
        return {"device_id": did, "name": name or f"Camera {i}",
                "kind": "opencv", "index": i}
    if did.startswith("v4l2:"):
        path = did[5:]
        return {"device_id": did, "name": name or path, "kind": "v4l2",
                "index": int(re.search(r"(\d+)$", path).group(1))
                if re.search(r"(\d+)$", path) else 0, "path": path}
    if did.startswith("avfoundation:"):
        parts = did.split(":", 2)
        return {"device_id": did, "name": name or (parts[2] if len(parts) > 2 else did),
                "kind": "avfoundation",
                "index": int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0}
    return None

_SINGLETON = None
def acquire_single_instance(config_path=None):
    """One headless agent per config. Windows named mutex (same pattern
    as the tray); lock file elsewhere. Returns True if we are the one."""
    global _SINGLETON
    if platform.system() == "Windows":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.CreateMutexW(None, False,
                                           "KirraNVRAgentRun")
            if not handle or kernel32.GetLastError() == 183:  # exists
                return False
            _SINGLETON = handle
            return True
        except Exception:
            return True
    lock = data_dir_for(config_path) / "kirranvr-agent.lock"
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        if lock.exists():
            try:
                pid = int(lock.read_text().strip())
                os.kill(pid, 0)
                return False
            except (ValueError, ProcessLookupError, PermissionError):
                pass
        lock.write_text(str(os.getpid()))
        _SINGLETON = lock
        return True
    except OSError:
        return True

# ------------------------------------------------------------ device lists
def parse_dshow_devices(text):
    """ffmpeg -list_devices true -f dshow -i dummy (Windows).
    Returns [{'device_id','name','kind'}] for video devices."""
    devices, in_video = [], False
    for line in (text or "").splitlines():
        low = line.lower()
        if "directshow video devices" in low:
            in_video = True; continue
        if "directshow audio devices" in low:
            in_video = False; continue
        if "alternative name" in low:
            continue
        m = re.search(r'"([^"]+)"', line)
        if m and (in_video or "(video)" in low):
            name = m.group(1).strip()
            if name and not any(d["name"] == name for d in devices):
                devices.append({"device_id": f"dshow:{name}", "name": name,
                                "kind": "dshow", "index": len(devices)})
    return devices

def parse_avfoundation_devices(text):
    """ffmpeg -list_devices true -f avfoundation -i '' (macOS)."""
    devices, in_video = [], False
    for line in (text or "").splitlines():
        low = line.lower()
        if "avfoundation video devices" in low:
            in_video = True; continue
        if "avfoundation audio devices" in low:
            in_video = False; continue
        m = re.search(r"\[(\d+)\]\s+(.+?)\s*$", line)
        if m and in_video:
            idx, name = int(m.group(1)), m.group(2).strip()
            devices.append({"device_id": f"avfoundation:{idx}:{name}",
                            "name": name, "kind": "avfoundation", "index": idx})
    return devices

def parse_v4l2_devices(text):
    """v4l2-ctl --list-devices (Linux): name line, then /dev/videoN lines."""
    devices, current = [], ""
    for line in (text or "").splitlines():
        if line and not line[0].isspace() and line.rstrip().endswith(":"):
            current = line.rstrip()[:-1].strip()
            current = re.sub(r"\s*\(.*\)\s*$", "", current)
            continue
        m = re.search(r"(/dev/video\d+)", line)
        if m:
            path = m.group(1)
            if any(d["device_id"] == f"v4l2:{path}" for d in devices):
                continue
            devices.append({"device_id": f"v4l2:{path}",
                            "name": current or path, "kind": "v4l2",
                            "index": int(path.rsplit("video", 1)[1]),
                            "path": path})
    return devices

def _run_capture(cmd, timeout=15):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **silent_kwargs())
        return (r.stdout or "") + (r.stderr or "")
    except Exception:
        return ""

def detect_cameras():
    """Detect built-in + connected cameras on this desktop."""
    system = platform.system()
    ffmpeg = find_ffmpeg()
    devices = []
    if system == "Windows" and ffmpeg:
        devices = parse_dshow_devices(_run_capture(
            [ffmpeg, "-hide_banner", "-list_devices", "true",
             "-f", "dshow", "-i", "dummy"]))
    elif system == "Darwin" and ffmpeg:
        devices = parse_avfoundation_devices(_run_capture(
            [ffmpeg, "-hide_banner", "-list_devices", "true",
             "-f", "avfoundation", "-i", ""]))
        if not devices:
            out = _run_capture(["system_profiler", "SPCameraDataType"])
            for m in re.finditer(r"^    (.+):\s*$", out, re.M):
                name = m.group(1).strip()
                devices.append({"device_id": f"avfoundation:{len(devices)}:{name}",
                                "name": name, "kind": "avfoundation",
                                "index": len(devices)})
    elif system == "Linux":
        if shutil.which("v4l2-ctl"):
            devices = parse_v4l2_devices(_run_capture(["v4l2-ctl", "--list-devices"]))
        if not devices:
            for path in sorted(Path("/dev").glob("video*")):
                if re.fullmatch(r"video\d+", path.name):
                    devices.append({"device_id": f"v4l2:{path}",
                                    "name": f"Camera {path.name}", "kind": "v4l2",
                                    "index": int(path.name[5:]), "path": str(path)})
    if not devices:
        # OpenCV probing fallback (also covers Windows MediaFoundation
        # cameras that DirectShow listing misses on some builds).
        try:
            import cv2  # optional
            for i in range(6):
                cap = cv2.VideoCapture(i)
                ok = cap.isOpened()
                cap.release()
                if ok:
                    devices.append({"device_id": f"opencv:{i}",
                                    "name": f"Camera {i}", "kind": "opencv",
                                    "index": i})
        except Exception:
            pass
    return devices

def parse_dshow_audio_devices(text):
    devices, in_audio = [], False
    for line in (text or "").splitlines():
        low=line.lower()
        if "directshow audio devices" in low: in_audio=True; continue
        if "directshow video devices" in low: in_audio=False; continue
        if "alternative name" in low: continue
        m=re.search(r'"([^"]+)"',line)
        if m and (in_audio or "(audio)" in low):
            name=m.group(1).strip()
            if name and not any(d["name"]==name for d in devices):
                devices.append({"device_id":f"mic-dshow:{name}","name":name,
                                "kind":"mic-dshow","index":len(devices)})
    return devices

def parse_avfoundation_audio_devices(text):
    devices, in_audio = [], False
    for line in (text or "").splitlines():
        low=line.lower()
        if "avfoundation audio devices" in low: in_audio=True; continue
        if "avfoundation video devices" in low: in_audio=False; continue
        m=re.search(r"\[(\d+)\]\s+(.+?)\s*$",line)
        if m and in_audio:
            idx,name=int(m.group(1)),m.group(2).strip()
            devices.append({"device_id":f"mic-avfoundation:{idx}:{name}",
                            "name":name,"kind":"mic-avfoundation","index":idx})
    return devices

def parse_pactl_sources(text):
    devices=[]
    for line in (text or "").splitlines():
        parts=line.split("\t") if "\t" in line else line.split()
        if len(parts)>=2 and not parts[1].endswith(".monitor"):
            name=parts[1]
            devices.append({"device_id":f"mic-pulse:{name}","name":name,
                            "kind":"mic-pulse","index":len(devices)})
    return devices

def detect_microphones():
    """Microphones on this desktop. Listing only — nothing is opened
    or recorded until Record microphone is ticked (default OFF)."""
    system=platform.system(); ffmpeg=find_ffmpeg(); devices=[]
    if system=="Windows" and ffmpeg:
        devices=parse_dshow_audio_devices(_run_capture(
            [ffmpeg,"-hide_banner","-list_devices","true","-f","dshow","-i","dummy"]))
    elif system=="Darwin" and ffmpeg:
        devices=parse_avfoundation_audio_devices(_run_capture(
            [ffmpeg,"-hide_banner","-list_devices","true","-f","avfoundation","-i",""]))
    elif system=="Linux":
        if shutil.which("pactl"):
            devices=parse_pactl_sources(_run_capture(["pactl","list","sources","short"]))
        if not devices:
            devices=[{"device_id":"mic-pulse:default","name":"Default microphone (PulseAudio)",
                      "kind":"mic-pulse","index":0},
                     {"device_id":"mic-alsa:default","name":"Default microphone (ALSA)",
                      "kind":"mic-alsa","index":1}]
    return devices

def microphone_from_id(device_id,name=""):
    did=device_id or ""
    for prefix,kind in (("mic-dshow:","mic-dshow"),("mic-pulse:","mic-pulse"),
                        ("mic-alsa:","mic-alsa")):
        if did.startswith(prefix):
            n=did[len(prefix):]
            return {"device_id":did,"name":name or n,"kind":kind,"index":0}
    if did.startswith("mic-avfoundation:"):
        parts=did.split(":",2)
        return {"device_id":did,"name":name or (parts[2] if len(parts)>2 else did),
                "kind":"mic-avfoundation",
                "index":int(parts[1]) if len(parts)>1 and parts[1].isdigit() else 0}
    return None

def ffmpeg_microphone_cmd(mic):
    """Mic -> raw s16le mono 16kHz PCM on stdout (server muxes AAC).
    Only ever run when record_microphone is ON and not muted/paused."""
    ffmpeg=find_ffmpeg() or "ffmpeg"; kind=(mic or {}).get("kind","")
    if kind=="mic-dshow": src=["-f","dshow","-i",f"audio={mic['name']}"]
    elif kind=="mic-avfoundation": src=["-f","avfoundation","-i",f":{mic.get('index',0)}"]
    elif kind=="mic-pulse": src=["-f","pulse","-i",mic["name"] if mic["name"]!="default" else "default"]
    elif kind=="mic-alsa": src=["-f","alsa","-i",mic["name"]]
    else: return None
    return [ffmpeg,"-hide_banner","-loglevel","error"]+src+[
        "-vn","-ac","1","-ar",str(MIC_SAMPLE_RATE),"-f","s16le","-"]

# ------------------------------------------------------------------- config
def load_agent_config(path=None):
    path = resolve_config_path(path)
    cfg = {}
    if path.exists():
        try:
            cfg = json.loads(path.read_text())
        except Exception:
            cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}
    cfg.setdefault("agent_id", uuid.uuid4().hex[:16])
    cfg.setdefault("server", ""); cfg.setdefault("token", "")
    cfg.setdefault("device_id", ""); cfg.setdefault("name", "")
    cfg.setdefault("location", ""); cfg.setdefault("record", True)
    cfg.setdefault("fps", 5); cfg.setdefault("insecure", False)
    cfg.setdefault("confirmed", False)
    # Microphone is OPT-IN, default OFF: never opened unless ticked.
    cfg.setdefault("record_microphone", False)
    cfg.setdefault("microphone_id", ""); cfg.setdefault("microphone_name", "")
    cfg.setdefault("microphone_muted", False)
    cfg.setdefault("stream_profile", "balanced")
    cfg.setdefault("record_profile", "high")  # recording separate from live stream
    return cfg

def save_agent_config(cfg, path=None):
    path = resolve_config_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, indent=2))
    try:
        os.chmod(path, 0o600)   # holds the token: owner-only where possible
    except OSError:
        pass
    return path

# ------------------------------------------------------------------- client
class KirraClient:
    def __init__(self, server, token, insecure=False):
        self.server = (server or "").rstrip("/")
        self.token = token or ""
        self.insecure = bool(insecure)
        if self.insecure:
            print("⚠️ WARNING: TLS certificate verification is OFF "
                  "(self-signed accepted). Only use this on your own "
                  "trusted network / Tailscale.", file=sys.stderr)
    def _context(self):
        if self.server.startswith("https://") and self.insecure:
            return ssl._create_unverified_context()
        return None
    def _request(self, path, body=None, raw=None, headers=None):
        url = self.server + path
        data = raw if raw is not None else (
            json.dumps(body or {}).encode() if body is not None else None)
        req = urllib.request.Request(url, data=data, method="POST")
        req.add_header("Authorization", "Bearer " + self.token)
        req.add_header("Content-Type",
                       (headers or {}).get("Content-Type",
                           "image/jpeg" if raw is not None else "application/json"))
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=15,
                                        context=self._context()) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except Exception:
                return e.code, {"ok": False, "error": f"HTTP {e.code}"}
    def register(self, cfg, device, confirmed):
        return self._request("/api/agent/register", {
            "agent_id": cfg["agent_id"], "hostname": socket.gethostname(),
            "os": f"{platform.system()} {platform.release()}",
            "agent_version": AGENT_VERSION, "confirmed": bool(confirmed),
            "cameras": [{"device_id": device["device_id"],
                         "name": cfg.get("name") or device["name"],
                         "location": cfg.get("location", ""),
                         "record": bool(cfg.get("record", True)),
                         "microphone": {
                             "enabled": bool(cfg.get("record_microphone")),
                             "muted": bool(cfg.get("microphone_muted")),
                             "name": cfg.get("microphone_name",""),
                             "device_id": cfg.get("microphone_id","")},
                         "stream_profile": stream_profile(cfg)[0],
                         "record_profile": cfg.get("record_profile","high")}]})
    def pair(self, code, label=""):
        # Collect token: no Authorization token yet; pairing code is
        # the credential (one-time, 10 min, hashed server-side).
        url = self.server + "/api/agent/pair"
        data = json.dumps({"code": code, "label": label,
                           "hostname": socket.gethostname(),
                           "os": f"{platform.system()} {platform.release()}",
                           "agent_version": AGENT_VERSION}).encode()
        req = urllib.request.Request(url, data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=15,
                                        context=self._context()) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except Exception:
                return e.code, {"ok": False, "error": f"HTTP {e.code}"}
    def heartbeat(self, cfg, devices=None):
        cams=[{"device_id": d["device_id"], "name": d.get("name","")}
              for d in (devices or [])]
        return self._request("/api/agent/heartbeat", {
            "agent_id": cfg["agent_id"], "hostname": socket.gethostname(),
            "os": f"{platform.system()} {platform.release()}",
            "agent_version": AGENT_VERSION,
            "confirmed": bool(cfg.get("confirmed")),
            "cameras": cams})
    def set_state(self, device_id, state):
        return self._request("/api/agent/state",
                             {"device_id": device_id, "state": state})
    def _keepalive(self, path, raw, headers):
        """Persistent HTTP/1.1 connection (keep-alive) for frames/audio:
        no TCP+TLS handshake per frame. Reconnects once on failure."""
        import http.client, urllib.parse
        if not hasattr(self,"_ka_lock"):
            self._ka_lock=threading.Lock(); self._ka=None
        with self._ka_lock:
            for attempt in (1,2):
                try:
                    if self._ka is None:
                        u=urllib.parse.urlparse(self.server)
                        cls=(http.client.HTTPSConnection if u.scheme=="https"
                             else http.client.HTTPConnection)
                        kw={"timeout":15}
                        if u.scheme=="https" and self.insecure:
                            kw["context"]=ssl._create_unverified_context()
                        self._ka=cls(u.hostname,u.port or (443 if u.scheme=="https" else 80),**kw)
                        self._ka_prefix=u.path.rstrip("/")
                    hdrs={"Authorization":"Bearer "+self.token,
                          "Connection":"keep-alive",**headers}
                    self._ka.request("POST",self._ka_prefix+path,body=raw,headers=hdrs)
                    resp=self._ka.getresponse(); data=resp.read()
                    try: return resp.status,json.loads(data or b"{}")
                    except Exception: return resp.status,{"ok":resp.status==200}
                except Exception:
                    try:
                        if self._ka: self._ka.close()
                    except Exception: pass
                    self._ka=None
                    if attempt==2: raise
    def send_frame(self, device_id, jpeg, profile="balanced"):
        return self._keepalive("/api/agent/frame", jpeg, {
            "X-Kirra-Device-Id": device_id, "Content-Type":"image/jpeg",
            "X-Kirra-Frame-Ts": str(time.time()),
            "X-Kirra-Stream-Profile": profile})
    def send_audio(self, device_id, pcm, seq=0):
        return self._keepalive("/api/agent/audio", pcm, {
            "X-Kirra-Device-Id": device_id,
            "Content-Type": "audio/L16; rate=16000; channels=1",
            "X-Kirra-Audio-Seq": str(seq),
            "X-Kirra-Audio-Ts": str(time.time())})

# ------------------------------------------------------------------ capture
def ffmpeg_capture_cmd(device, fps=15, profile=None):
    prof=profile or STREAM_PROFILES["balanced"]
    fps=int(prof.get("fps",fps))
    ffmpeg = find_ffmpeg() or "ffmpeg"
    kind = device.get("kind", "")
    if kind == "dshow":
        src = ["-f", "dshow", "-i", f"video={device['name']}"]
    elif kind == "avfoundation":
        src = ["-f", "avfoundation", "-framerate", str(fps),
               "-i", str(device.get("index", 0))]
    elif kind == "v4l2":
        src = ["-f", "v4l2", "-framerate", str(fps),
               "-i", device.get("path") or f"/dev/video{device.get('index', 0)}"]
    else:
        return None
    w,h=prof.get("width",0),prof.get("height",0)
    scale=(f",scale='min({w},iw)':'min({h},ih)':force_original_aspect_ratio=decrease"
           if w else "")
    q=max(2,min(31,round((100-int(prof.get("quality",65)))/3)))
    return [ffmpeg, "-hide_banner", "-loglevel", "error"] + src + [
        "-an", "-vf", f"fps={fps}{scale}",
        "-pix_fmt", "yuvj420p", "-c:v", "mjpeg", "-q:v", str(q), "-f", "mjpeg", "-"]

def iter_jpeg_frames(stream, chunk_size=65536):
    """Yield complete JPEG frames from an MJPEG byte stream."""
    buf = b""
    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            return
        buf += chunk
        while True:
            start = buf.find(b"\xff\xd8")
            if start < 0:
                buf = b""; break
            end = buf.find(b"\xff\xd9", start + 2)
            if end < 0:
                buf = buf[start:]; break
            yield buf[start:end + 2]
            buf = buf[end + 2:]

class AgentRunner:
    """Stream one confirmed camera to KirraNVR with reconnect/backoff,
    heartbeat, and instant pause/stop. `status` callback receives
    plain-English state for the GUI/console privacy indicator."""
    def __init__(self, cfg, device, status=None, config_path=None):
        self.cfg = cfg; self.device = device
        self.config_path = resolve_config_path(config_path)
        self.status = status or (lambda msg: print(msg))
        self.client = KirraClient(cfg["server"], cfg["token"],
                                  cfg.get("insecure", False))
        self._stop = threading.Event(); self._paused = threading.Event()
        self._proc = None; self.thread = None
        self._mic_proc = None; self._mic_thread = None
        self._muted = threading.Event()
        if cfg.get("microphone_muted"): self._muted.set()
        self.active_profile=stream_profile(cfg)[0]
        self.stats={"fps":0,"kbps":0,"latency_ms":0,"profile":self.active_profile}
    @property
    def paused(self):
        return self._paused.is_set() or is_paused_file(self.config_path)
    def _status_file(self, state, detail=""):
        write_status_file(self.cfg, self.device, state,
                          self.config_path, detail)
    @property
    def mic_live(self):
        return bool(self.cfg.get("record_microphone")) and not self._muted.is_set() \
            and not self.paused and not self._stop.is_set()
    def set_muted(self, muted):
        self.cfg["microphone_muted"]=bool(muted)
        if muted:
            self._muted.set(); self._kill_mic()
            self.status("🔇 Microphone MUTED — mic is NOT recording.")
        else:
            self._muted.clear()
            if self.cfg.get("record_microphone"):
                self.status("🎙 MIC LIVE — microphone recording to KirraNVR.")
        self._status_file("paused" if self.paused else "live")
    def _kill_mic(self):
        if self._mic_proc and self._mic_proc.poll() is None:
            self._mic_proc.terminate()
    def _mic_run(self):
        """Stream mic PCM chunks only while opt-in ON, unmuted,
        unpaused. Mute/pause/stop kills ffmpeg = mic closed at once."""
        seq=0
        while not self._stop.is_set():
            if not self.mic_live:
                self._kill_mic(); self._stop.wait(0.4); continue
            mic=microphone_from_id(self.cfg.get("microphone_id",""),
                                   self.cfg.get("microphone_name",""))
            cmd=ffmpeg_microphone_cmd(mic) if mic else None
            if not cmd:
                self.status("⚠️ Record microphone is ON but no microphone "
                            "is picked — Detect and pick one in Configure.")
                self._stop.wait(5); continue
            try:
                self._mic_proc=subprocess.Popen(cmd,stdout=subprocess.PIPE,
                                                stderr=agent_log_file(),
                                                **silent_kwargs())
                self.status("🎙 MIC LIVE — microphone recording to KirraNVR "
                            "(mute/pause any time).")
                self._status_file("live")
                while self.mic_live:
                    chunk=self._mic_proc.stdout.read(MIC_CHUNK_BYTES)
                    if not chunk: break
                    seq+=1
                    code,r=self.client.send_audio(self.device["device_id"],chunk,seq)
                    if code in (401,403,404,409): break
            except Exception as ex:
                if self.mic_live:
                    self.status(f"⚠️ Microphone problem ({ex}). Retrying…")
            finally:
                self._kill_mic()
            self._stop.wait(2)
    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        self._mic_thread = threading.Thread(target=self._mic_run, daemon=True)
        self._mic_thread.start(); return self
    def pause(self):
        self._paused.set(); set_paused_file(True, self.config_path)
        self._kill_capture(); self._kill_mic(); self._status_file("paused")
        try:
            self.client.set_state(self.device["device_id"], "paused")
        except Exception:
            pass
        self.status("⏸ PAUSED — camera is NOT streaming (privacy).")
    def resume(self):
        self._paused.clear(); set_paused_file(False, self.config_path)
        try:
            self.client.set_state(self.device["device_id"], "live")
        except Exception:
            pass
        self.status("● CAMERA LIVE — streaming to KirraNVR.")
    def stop(self):
        self._stop.set(); self._kill_capture(); self._kill_mic()
        self._status_file("stopped")
        try:
            self.client.set_state(self.device["device_id"], "stopped")
        except Exception:
            pass
        self.status("⏹ STOPPED — camera is not streaming.")
    def _kill_capture(self):
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
    def _frames(self):
        """Yield JPEG frames via OpenCV if available, else ffmpeg.
        Resize BEFORE JPEG encode, per active streaming profile."""
        prof=STREAM_PROFILES[self.active_profile]
        try:
            import cv2  # optional, preferred on Windows
            cap = cv2.VideoCapture(self.device.get("index", 0))
            if cap.isOpened():
                fps = int(prof["fps"])
                while not self._stop.is_set() and not self.paused:
                    ok, frame = cap.read()
                    if not ok:
                        break
                    if prof["width"]:
                        h,w=frame.shape[:2]
                        s=min(prof["width"]/w,prof["height"]/h,1.0)
                        if s<1.0:
                            frame=cv2.resize(frame,(int(w*s),int(h*s)))
                    ok, buf = cv2.imencode(
                        ".jpg", frame,
                        [cv2.IMWRITE_JPEG_QUALITY, int(prof["quality"])])
                    if ok:
                        yield buf.tobytes()
                    time.sleep(1.0 / fps)
                cap.release(); return
        except ImportError:
            pass
        cmd = ffmpeg_capture_cmd(self.device, int(prof["fps"]), prof)
        if not cmd:
            raise RuntimeError("No capture method: install ffmpeg or "
                               "opencv-python (pip install opencv-python).")
        self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                      stderr=agent_log_file(),
                                      **silent_kwargs())
        try:
            for jpeg in iter_jpeg_frames(self._proc.stdout):
                if self._stop.is_set() or self.paused:
                    break
                yield jpeg
        finally:
            self._kill_capture()
    def _run(self):
        backoff = 2
        pause_announced = False
        while not self._stop.is_set():
            if self.paused:
                if not pause_announced:
                    pause_announced = True
                    self._kill_capture(); self._status_file("paused")
                    try:
                        self.client.set_state(
                            self.device["device_id"], "paused")
                    except Exception:
                        pass
                    self.status("⏸ PAUSED — camera is NOT streaming "
                                "(privacy).")
                time.sleep(0.5); continue
            pause_announced = False
            try:
                code, r = self.client.register(self.cfg, self.device,
                                               confirmed=True)
                if code != 200 or not r.get("ok"):
                    self.status(f"⚠️ KirraNVR refused registration: "
                                f"{r.get('error') or code}. Retrying…")
                    raise RuntimeError("register failed")
                self._status_file("live")
                self.status("● CAMERA LIVE — streaming to KirraNVR. "
                            "Pause/Stop any time for privacy."
                            + (" 🎙 MIC LIVE." if self.mic_live else
                               " 🔇 Microphone off/muted."))
                backoff = 2
                last_hb = 0; last_status = 0
                # Latest-frame-only mailbox: capture thread overwrites
                # one slot; sender always sends newest, stale skipped.
                mailbox={"jpeg":None,"ts":0}; mailbox_lock=threading.Lock()
                capture_done=threading.Event()
                def _capture():
                    try:
                        for jpeg in self._frames():
                            if self._stop.is_set() or self.paused: break
                            with mailbox_lock:
                                mailbox["jpeg"]=jpeg; mailbox["ts"]=time.time()
                    except Exception:
                        pass
                    finally:
                        capture_done.set()
                threading.Thread(target=_capture,daemon=True).start()
                prof=STREAM_PROFILES[self.active_profile]
                interval=1.0/int(prof["fps"]); sent=0; sent_bytes=0
                window_start=time.time(); send_times=[]; good_since=None
                last_sent_ts=0
                while not self._stop.is_set() and not self.paused:
                    with mailbox_lock:
                        jpeg,fts=mailbox["jpeg"],mailbox["ts"]
                    if not jpeg or fts==last_sent_ts:
                        if capture_done.is_set() and not jpeg: break
                        time.sleep(0.005); continue
                    if time.time()-fts>interval*2:
                        last_sent_ts=fts; continue  # stale: skip
                    last_sent_ts=fts
                    t0=time.time()
                    code, r = self.client.send_frame(
                        self.device["device_id"], jpeg, self.active_profile)
                    dt=time.time()-t0; send_times.append(dt)
                    sent+=1; sent_bytes+=len(jpeg)
                    if code in (401, 403, 404, 409):
                        self.status(f"⚠️ {r.get('error') or code} — "
                                    "check the token / camera enabled "
                                    "in KirraNVR.")
                        break
                    now=time.time()
                    if now-window_start>=5:
                        avg=sum(send_times)/max(1,len(send_times))
                        self.stats={"fps":round(sent/(now-window_start),1),
                            "kbps":round(sent_bytes*8/(now-window_start)/1000),
                            "latency_ms":round(avg*1000),
                            "profile":self.active_profile}
                        self._status_file("live",detail=(
                            f"{self.active_profile} {self.stats['fps']}fps "
                            f"{self.stats['kbps']}kbps {self.stats['latency_ms']}ms"))
                        lower=degrade_profile(self.active_profile,avg,interval)
                        if lower!=self.active_profile:
                            self.status(f"🐢 Network slow — auto-degrading "
                                        f"{self.active_profile} → {lower} "
                                        f"({self.stats['kbps']} kbps).")
                            self.active_profile=lower; self._kill_capture()
                            break  # restart capture at lower profile
                        if avg<interval*0.6 and self.active_profile!=stream_profile(self.cfg)[0]:
                            if good_since and now-good_since>30:
                                i=PROFILE_ORDER.index(self.active_profile)
                                self.active_profile=PROFILE_ORDER[i+1]
                                self.status(f"🚀 Network recovered — profile "
                                            f"back up to {self.active_profile}.")
                                self._kill_capture(); break
                            good_since=good_since or now
                        else:
                            good_since=None
                        sent=0; sent_bytes=0; send_times=[]; window_start=now
                    if now - last_status > 5:
                        last_status = now; self._status_file("live")
                    if now - last_hb > 30:
                        last_hb = now; self.client.heartbeat(self.cfg)
                    pace=interval-(time.time()-t0)
                    if pace>0: time.sleep(pace)
            except Exception as ex:
                if not self._stop.is_set() and not self._paused.is_set():
                    self.status(f"⚠️ Connection problem ({ex}). "
                                f"Reconnecting in {backoff}s…")
            if self._stop.is_set():
                break
            self._stop.wait(backoff)
            backoff = min(60, backoff * 2)


# -------------------------------------- discovery identity / preview
# Identity is PUBLIC (hostname, random agent_id, version, OS, camera
# names/count) so KirraNVR scan can identify this desktop. It never
# contains the token/password, and identity alone never adds a camera:
# pairing code/token proves ownership, admin approves in KirraNVR,
# and the desktop user confirms here before streaming.
IDENTITY_PORT = 8772
def agent_identity(cfg, devices=None, status=""):
    cams=[str(d.get("name") or "")[:80] for d in (devices or [])]
    if not cams and cfg.get("name"):
        cams=[str(cfg["name"])[:80]]
    return {"app": "kirranvr-agent", "hostname": socket.gethostname(),
            "agent_id": cfg.get("agent_id",""), "version": AGENT_VERSION,
            "os": f"{platform.system()} {platform.release()}",
            "cameras": cams, "camera_count": len(cams),
            "status": status or ("paired" if cfg.get("token") else "unpaired"),
            "identity_port": IDENTITY_PORT}
def _dns_encode(name):
    out=b""
    for part in name.rstrip(".").split("."):
        b=part.encode(); out+=bytes([len(b)])+b
    return out+b"\x00"
def mdns_response_packet(cfg, devices=None, status=""):
    """PTR/SRV/TXT/A answer for _kirranvr-agent._tcp.local."""
    ident=agent_identity(cfg,devices,status)
    host=re.sub(r"[^A-Za-z0-9-]","-",ident["hostname"]) or "desktop"
    instance=f"{host}._kirranvr-agent._tcp.local"
    target=f"{host}.local"
    txt=b"".join(bytes([len(x)])+x.encode() for x in [
        f"agent_id={ident['agent_id']}", f"hostname={ident['hostname']}",
        f"version={ident['version']}", f"os={ident['os']}",
        "cameras="+",".join(ident["cameras"])])
    def rr(name,rtype,rdata):
        return (_dns_encode(name)+rtype.to_bytes(2,"big")
                +b"\x80\x01"+(120).to_bytes(4,"big")
                +len(rdata).to_bytes(2,"big")+rdata)
    answers=[rr("_kirranvr-agent._tcp.local",12,_dns_encode(instance)),
             rr(instance,33,(0).to_bytes(2,"big")+(0).to_bytes(2,"big")
                +IDENTITY_PORT.to_bytes(2,"big")+_dns_encode(target)),
             rr(instance,16,txt)]
    try:
        ip=socket.gethostbyname(socket.gethostname())
        answers.append(rr(target,1,socket.inet_aton(ip)))
    except Exception:
        pass
    return (b"\x00\x00\x84\x00\x00\x00"
            +len(answers).to_bytes(2,"big")+b"\x00\x00\x00\x00"
            +b"".join(answers))
def start_discovery(cfg, devices_fn=None, status_fn=None):
    """mDNS advertiser + public identity HTTP on 8772 (daemon threads).
    Best-effort: failure never blocks streaming/configure."""
    def identity():
        devs=[]
        try: devs=devices_fn() if devices_fn else []
        except Exception: devs=[]
        return agent_identity(cfg,devs,status_fn() if status_fn else "")
    def mdns_loop():
        try:
            sock=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
            sock.bind(("",5353))
            sock.setsockopt(socket.IPPROTO_IP,socket.IP_ADD_MEMBERSHIP,
                socket.inet_aton("224.0.0.251")+socket.inet_aton("0.0.0.0"))
        except Exception:
            return
        while True:
            try:
                buf,addr=sock.recvfrom(65535)
                if b"_kirranvr-agent" in buf:
                    devs=[]
                    try: devs=devices_fn() if devices_fn else []
                    except Exception: pass
                    sock.sendto(mdns_response_packet(
                        cfg,devs,status_fn() if status_fn else ""),
                        ("224.0.0.251",5353))
            except Exception:
                time.sleep(1)
    threading.Thread(target=mdns_loop,daemon=True).start()
    try:
        from http.server import BaseHTTPRequestHandler as _H
        from http.server import ThreadingHTTPServer as _S
        class IdentityHandler(_H):
            def log_message(self,*a): pass
            def do_GET(self):
                if self.path.split("?")[0] not in ("/agent/status","/healthz"):
                    self.send_response(404); self.end_headers(); return
                body=json.dumps(identity()).encode()
                self.send_response(200)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(body)))
                self.end_headers(); self.wfile.write(body)
        server=_S(("0.0.0.0",IDENTITY_PORT),IdentityHandler)
        threading.Thread(target=server.serve_forever,daemon=True).start()
    except Exception:
        pass
    return True
def jpeg_dimensions(jpeg):
    i=2
    while i+9<len(jpeg):
        if jpeg[i]!=0xFF: i+=1; continue
        marker=jpeg[i+1]
        if marker in (0xC0,0xC1,0xC2):
            h=int.from_bytes(jpeg[i+5:i+7],"big")
            w=int.from_bytes(jpeg[i+7:i+9],"big")
            return w,h
        if marker in (0xD8,0xD9) or 0xD0<=marker<=0xD7:
            i+=2; continue
        ln=int.from_bytes(jpeg[i+2:i+4],"big"); i+=2+ln
    return 0,0
def capture_preview(device, fps=5):
    """One test frame (JPEG bytes) so the user can SEE the camera
    works before confirming/adding it. Local preview only."""
    try:
        import cv2
        cap=cv2.VideoCapture(device.get("index",0))
        try:
            for _ in range(10):
                ok,frame=cap.read()
                if ok:
                    ok,buf=cv2.imencode(".jpg",frame,
                        [cv2.IMWRITE_JPEG_QUALITY,80])
                    if ok: return buf.tobytes()
        finally:
            cap.release()
    except ImportError:
        pass
    cmd=ffmpeg_capture_cmd(device,fps)
    if not cmd:
        raise RuntimeError("No capture method: install ffmpeg or opencv-python.")
    cmd=cmd[:-1]+["-frames:v","1","-f","mjpeg","-"]
    proc=subprocess.run(cmd,capture_output=True,timeout=15,**silent_kwargs())
    for jpeg in iter_jpeg_frames(__import__("io").BytesIO(proc.stdout)):
        return jpeg
    raise RuntimeError("Camera gave no frame — in use by another app, "
                       "or permission denied. Close other camera apps "
                       "and try Preview again.")

# ------------------------------------------------- loopback web config UI
# Like the KirraBackup app (Rasel 30 Dec): Configure opens a local web
# page in the browser for easy setup. Loopback ONLY (127.0.0.1:8771,
# never 0.0.0.0), one-time local code in the opened URL exchanged for
# an HttpOnly SameSite cookie, CSRF token on every POST, Host header
# must be loopback, token never rendered back (masked, replace-only).
import html as _html
import secrets as _secrets
import webbrowser as _webbrowser
from collections import deque as _deque
from http.server import BaseHTTPRequestHandler as _BHRH
from http.server import ThreadingHTTPServer as _THS
from urllib.parse import parse_qs as _parse_qs, urlparse as _urlparse

LOOPBACK_HOST = "127.0.0.1"
LOOPBACK_PORT = 8771
LOCAL_CODE_NAME = "kirranvr-agent-local-code.txt"

def loopback_url(code=""):
    u = f"http://{LOOPBACK_HOST}:{LOOPBACK_PORT}/"
    return u + (f"?code={code}" if code else "")

def _local_code_path(config_path=None):
    return data_dir_for(config_path) / LOCAL_CODE_NAME

def _write_local_code(code, config_path=None):
    p = _local_code_path(config_path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(code)
        os.chmod(p, 0o600)
    except OSError:
        pass
    return p

def _read_local_code(config_path=None):
    try:
        return _local_code_path(config_path).read_text().strip()
    except OSError:
        return ""

class AgentWebUI:
    """State + actions for the loopback config page. One process owns
    the runner; tray/task Configure just opens this page."""
    def __init__(self, config_path=None):
        self.config_path = resolve_config_path(config_path)
        self.cfg = load_agent_config(self.config_path)
        self.runner = None
        self.devices = []; self.microphones = []
        self.log = _deque(maxlen=80)
        self.local_code = _secrets.token_urlsafe(24)
        self.sessions = {}   # sid -> csrf
        _write_local_code(self.local_code, self.config_path)
    def say(self, msg):
        self.log.append(f"{time.strftime('%H:%M:%S')} {msg}")
    def status(self):
        if self.runner and self.runner.thread and self.runner.thread.is_alive():
            return "paused" if self.runner.paused else "live"
        if is_paused_file(self.config_path):
            return "paused"
        if not self.cfg.get("server") or not self.cfg.get("token"):
            return "not-configured"
        return "stopped"
    def status_label(self):
        if self.status()=="live" and self.runner and self.runner.mic_live:
            return "● CAMERA LIVE · 🎙 MIC LIVE — streaming to KirraNVR"
        if self.status()=="live" and self.cfg.get("record_microphone"):
            return "● CAMERA LIVE · 🔇 MIC MUTED — streaming to KirraNVR"
        return {"live": "● CAMERA LIVE — streaming to KirraNVR",
                "paused": "⏸ Paused — camera is NOT streaming (privacy)",
                "stopped": "⏹ Stopped — camera is not streaming",
                "not-configured": "⚪ Not configured yet"}[self.status()]
    def exchange_code(self, code):
        """One-time local code -> session id; code rotates so the URL
        in browser history cannot be reused."""
        if not code or not _secrets.compare_digest(code, self.local_code):
            return None
        sid = _secrets.token_urlsafe(24)
        self.sessions[sid] = _secrets.token_urlsafe(24)
        self.local_code = _secrets.token_urlsafe(24)
        _write_local_code(self.local_code, self.config_path)
        return sid
    def csrf_for(self, sid):
        return self.sessions.get(sid, "")
    def check_csrf(self, sid, csrf):
        expect = self.sessions.get(sid, "")
        return bool(expect and csrf
                    and _secrets.compare_digest(expect, csrf))
    # -- actions (form dict -> (ok, message)) -------------------------
    def _save_common(self, form):
        for k in ("server", "name", "location"):
            if form.get(k) is not None:
                self.cfg[k] = form[k].strip()
        self.cfg["record"] = form.get("record") == "1"
        self.cfg["insecure"] = form.get("insecure") == "1"
        if form.get("stream_profile") in STREAM_PROFILES:
            self.cfg["stream_profile"]=form["stream_profile"]
        if form.get("record_profile") in STREAM_PROFILES:
            self.cfg["record_profile"]=form["record_profile"]
        if "record_microphone" in form or "microphone_id" in form:
            self.cfg["record_microphone"] = form.get("record_microphone") == "1"
            mid=(form.get("microphone_id") or "").strip()
            if mid:
                self.cfg["microphone_id"]=mid
                mic=next((m for m in self.microphones
                          if m["device_id"]==mid),None) or microphone_from_id(mid)
                self.cfg["microphone_name"]=(mic or {}).get("name","")
    def act_pair(self, form):
        self._save_common(form)
        server = self.cfg.get("server", "").rstrip("/")
        code = (form.get("pairing_code") or "").strip()
        if not server or not code:
            return False, "Enter the KirraNVR address and the pairing code."
        client = KirraClient(server, "", self.cfg.get("insecure", False))
        try:
            status, r = client.pair(code, form.get("label")
                                    or socket.gethostname())
        except Exception as ex:
            return False, f"Could not reach KirraNVR at {server}: {ex}"
        if status != 200 or not r.get("ok") or not r.get("token"):
            return False, (r.get("error") or
                           "Pairing failed — create a new code in "
                           "KirraNVR Sources → 💻 Desktop Agents.")
        self.cfg["token"] = r["token"]   # saved, never displayed
        save_agent_config(self.cfg, self.config_path)
        if r.get("kind") == "reconnect":
            self.say("Reconnected — existing token collected and saved.")
            return True, ("🔁 Reconnected — this desktop's existing "
                          "token collected and saved. Its camera and "
                          "recordings are preserved (no duplicate). "
                          "Now Detect cameras and confirm.")
        self.say("Paired with KirraNVR — token collected and saved.")
        return True, ("✅ Paired — token collected and saved on this "
                      "desktop. Now Detect cameras and confirm.")
    def act_paste(self, form):
        self._save_common(form)
        token = (form.get("token") or "").strip()
        if token:
            self.cfg["token"] = token
        if not self.cfg.get("server") or not self.cfg.get("token"):
            return False, "Enter the KirraNVR address and paste the token."
        save_agent_config(self.cfg, self.config_path)
        self.say("KirraNVR address + token saved.")
        return True, "✅ Saved. Test connection, then Detect cameras."
    def act_test(self, form):
        self._save_common(form)
        if (form.get("token") or "").strip():
            self.cfg["token"] = form["token"].strip()
        if not self.cfg.get("server") or not self.cfg.get("token"):
            return False, "Not configured — pair or paste a token first."
        client = KirraClient(self.cfg["server"], self.cfg["token"],
                             self.cfg.get("insecure", False))
        try:
            status, r = client.heartbeat(self.cfg)
        except Exception as ex:
            return False, f"Could not reach KirraNVR: {ex}"
        if status == 200 and r.get("ok"):
            return True, (f"✅ Connected to KirraNVR "
                          f"{r.get('server_version', '')} — token accepted.")
        return False, (f"⚠️ KirraNVR refused: {r.get('error') or status}. "
                       "Check address/token (revoked or replaced?).")
    def act_detect(self, form):
        self._save_common(form)
        save_agent_config(self.cfg, self.config_path)
        self.devices = detect_cameras()
        self.microphones = detect_microphones()
        if self.devices and self.cfg.get("server") and self.cfg.get("token"):
            try:
                KirraClient(self.cfg["server"],self.cfg["token"],
                    self.cfg.get("insecure",False)).heartbeat(
                        self.cfg,self.devices)
            except Exception:
                pass  # pending list is best-effort; preview still works
        if self.devices:
            return True, (f"Found {len(self.devices)} camera(s) and "
                          f"{len(self.microphones)} microphone(s) — pick "
                          "a camera and confirm. Microphone stays OFF "
                          "unless you tick Record microphone.")
        return False, ("No camera found. Check it is plugged in / not "
                       "used by another app, then Detect again.")
    def act_confirm_start(self, form):
        self._save_common(form)
        if form.get("confirmed") != "1":
            return False, ("Tick the confirmation box first — nothing "
                           "streams without your confirmation.")
        device_id = form.get("device_id") or self.cfg.get("device_id", "")
        device = next((d for d in self.devices
                       if d["device_id"] == device_id), None)
        if not device:
            device = device_from_id(device_id, self.cfg.get("name", ""))
        if not device:
            return False, "Detect and pick a camera first."
        if not self.cfg.get("server") or not self.cfg.get("token"):
            return False, "Pair or paste a token first."
        if self.cfg.get("record_microphone") and not self.cfg.get("microphone_id"):
            return False, ("Record microphone is ticked but no microphone "
                           "is picked — Detect, pick a microphone, or "
                           "untick Record microphone (default OFF).")
        self.cfg["device_id"] = device["device_id"]
        self.cfg["confirmed"] = True
        if not self.cfg.get("name"):
            self.cfg["name"] = device["name"]
        save_agent_config(self.cfg, self.config_path)
        set_paused_file(False, self.config_path)
        if self.runner:
            self.runner.stop()
        self.runner = AgentRunner(self.cfg, device, status=self.say,
                                  config_path=self.config_path).start()
        return True, "● Starting — camera will appear in KirraNVR Live view."
    def act_pause(self, form):
        if self.runner:
            self.runner.pause()
        else:
            set_paused_file(True, self.config_path)
            write_status_file(self.cfg,
                              device_from_id(self.cfg.get("device_id", "")),
                              "paused", self.config_path)
        self.say("⏸ Paused — camera is NOT streaming (privacy).")
        return True, "⏸ Paused — camera is NOT streaming (privacy)."
    def act_resume(self, form):
        if self.runner and self.runner.thread.is_alive():
            self.runner.resume()
            return True, "● Resumed — streaming to KirraNVR."
        return self.act_confirm_start({**form, "confirmed": "1"})
    def act_mute(self, form):
        self.cfg["microphone_muted"]=True; save_agent_config(self.cfg,self.config_path)
        if self.runner: self.runner.set_muted(True)
        self.say("🔇 Microphone MUTED — mic is NOT recording.")
        return True, "🔇 Microphone muted — mic is NOT recording."
    def act_unmute(self, form):
        if not self.cfg.get("record_microphone"):
            return False, ("Microphone recording is OFF (default). Tick "
                           "🎙 Record microphone, pick a mic, then Confirm.")
        self.cfg["microphone_muted"]=False; save_agent_config(self.cfg,self.config_path)
        if self.runner: self.runner.set_muted(False)
        self.say("🎙 MIC LIVE — microphone recording to KirraNVR.")
        return True, "🎙 MIC LIVE — microphone recording to KirraNVR."
    def act_stop(self, form):
        if self.runner:
            self.runner.stop(); self.runner = None
        self.say("⏹ Stopped — camera is not streaming.")
        return True, "⏹ Stopped — camera is not streaming."
    def dispatch(self, action, form):
        fn = {"pair": self.act_pair, "paste": self.act_paste,
              "test": self.act_test, "detect": self.act_detect,
              "confirm_start": self.act_confirm_start,
              "pause": self.act_pause, "resume": self.act_resume,
              "mute": self.act_mute, "unmute": self.act_unmute,
              "stop": self.act_stop}.get(action)
        if not fn:
            return False, "Unknown action."
        return fn(form)
    # -- page ----------------------------------------------------------
    def render(self, csrf, message="", ok=True):
        e = _html.escape
        cfg = self.cfg
        server = e(cfg.get("server", ""))
        token_saved = bool(cfg.get("token"))
        devices = "".join(
            f'<label class=dev><input type=radio name=device_id '
            f'value="{e(d["device_id"])}"'
            f'{" checked" if d["device_id"] == cfg.get("device_id") else ""}> '
            f'{e(d["name"])} <span class=muted>({e(d["kind"])})</span></label>'
            for d in self.devices) or \
            '<p class=muted>No cameras listed yet — press Detect cameras.</p>'
        mics = "".join(
            f'<label class=dev><input type=radio name=microphone_id '
            f'value="{e(m["device_id"])}"'
            f'{" checked" if m["device_id"] == cfg.get("microphone_id") else ""}> '
            f'🎙 {e(m["name"])}</label>'
            for m in self.microphones) or \
            '<p class=muted>No microphones listed yet — press Detect cameras (also finds microphones).</p>'
        log = e("\n".join(self.log)) or "No activity yet."
        msg = (f'<div class="msg {"ok" if ok else "err"}">{e(message)}</div>'
               if message else "")
        checked = lambda v: " checked" if v else ""
        return f"""<!doctype html><html lang=en><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>KirraNVR Desktop Agent — Configure</title><link rel="icon" type="image/svg+xml" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 96 96'><rect width='96' height='96' rx='20' fill='%23241a4d'/><rect x='14' y='30' width='48' height='36' rx='8' fill='%23f5c542'/><path d='M62 42l20-10v32L62 54z' fill='%23f5c542'/><circle cx='38' cy='48' r='10' fill='%23241a4d'/><circle cx='38' cy='48' r='4' fill='%23fff'/></svg>"><style>
body{{font-family:system-ui,sans-serif;background:#17112e;color:#f2eefc;margin:0;padding:16px}}
main{{max-width:760px;margin:auto}} .card{{background:#241a45;border:1px solid #45357a;border-radius:14px;padding:16px;margin:12px 0}}
h1{{font-size:24px}} label{{display:block;margin:10px 0 4px}} input[type=text],input[type=password],input[type=url],select{{width:100%;box-sizing:border-box;padding:10px;border-radius:8px;border:1px solid #6656a3;background:#120d24;color:#fff}}
button{{background:#e8b64c;color:#241a45;border:0;border-radius:9px;padding:10px 14px;font-weight:700;cursor:pointer;margin:6px 6px 6px 0}}
button.ghost{{background:transparent;color:#e8b64c;border:1px solid #e8b64c}}
.muted{{color:#c9bfe8}} .msg{{padding:12px;border-radius:10px;margin:12px 0}}
.msg.ok{{background:#14351f}} .msg.err{{background:#4a1620}} .dev{{display:block;padding:8px}}
pre{{white-space:pre-wrap;background:#120d24;padding:12px;border-radius:10px;max-height:220px;overflow:auto}}
a{{color:#e8b64c}} .status{{font-size:19px;font-weight:800}}</style></head><body><main>
<h1>💻 KirraNVR Desktop Agent</h1>
<p class=status>{e(self.status_label())}</p>
<p class=muted>● CAMERA LIVE = streaming · ⏸ Paused · ⏹ Stopped · ⚪ Not configured</p>
<p class=muted>Configure this desktop's webcam for KirraNVR. This page is
<b>loopback only</b> (127.0.0.1) — it is not reachable from your network.
Nothing streams until you confirm below; Pause/Stop = privacy, instantly.</p>
{msg}
<form method=post>
<input type=hidden name=csrf value="{e(csrf)}">
<div class=card><h2>1 · KirraNVR address</h2>
<label>KirraNVR address (from Sources → 💻 Desktop Agents → Agent URL)</label>
<input type=url name=server id=server value="{server}" placeholder="https://your-nas:8448">
<label><input type=checkbox name=insecure value=1{checked(cfg.get("insecure"))}>
 Accept self-signed certificate (own network / Tailscale only — warning)</label></div>
<div class=card><h2>2 · Collect token with pairing code (easiest)</h2>
<p class=muted>New computer: in KirraNVR <b>Settings → 💻 Desktop Agent →
Pair new desktop</b>. Same PC again after delete-data / Windows reinstall:
on that desktop's card press <b>🔁 Reconnect this PC</b> instead — it
collects that desktop's existing token, so its camera and recordings are
preserved (no duplicate). Type the one-time code here; the agent collects
and saves the token automatically — it is never displayed.</p>
<p class=muted>Connection lost? Nothing to do — the agent auto-reconnects.
Uninstalled with data kept (default)? Reinstall and it resumes by itself.</p>
<label>Desktop label</label>
<input type=text name=label value="{e(socket.gethostname())}">
<label>Pairing code (XXXX-XXXX)</label>
<input type=text name=pairing_code placeholder="XXXX-XXXX" autocomplete=off>
<button name=action value=pair>🔗 Collect token (pair / reconnect)</button></div>
<div class=card><h2>…or Paste this desktop's token</h2>
<p class=muted>{"✅ Token saved •••• (paste a new one only to replace it)." if token_saved else "No token saved yet."}
<a href="#" id=tokenPageLink target=_blank rel=noopener>Open KirraNVR token page</a>
(Sources → 💻 Desktop Agents: Show existing / Copy).</p>
<label>Agent token</label>
<input type=password name=token id=token autocomplete=off placeholder="{"token saved ••••" if token_saved else "Paste token"}">
<button type=button class=ghost onclick="token.type=token.type=='password'?'text':'password'">👁 Show/hide</button>
<button name=action value=paste>💾 Save address + token</button>
<button name=action value=test class=ghost>🔍 Test connection</button></div>
<div class=card><h2>3 · Camera</h2>
<button name=action value=detect>🔍 Detect cameras</button>
{devices}
<div><b>📷 Live preview — check the camera works before adding</b>
<p class=muted>Preview is local to this page only; nothing is sent to
KirraNVR until you confirm below. Pick a camera, press Preview, check
the picture, then tick I confirm.</p>
<img id=previewImg alt="camera preview" style="max-width:100%;border-radius:10px;background:#000;display:none">
<p class=muted id=previewMsg></p>
<button type=button onclick=previewCam()>👁 Preview selected camera</button>
<button type=button class=ghost onclick=stopPreview()>⏸ Pause preview</button></div>
<label>Camera name in KirraNVR</label>
<input type=text name=name value="{e(cfg.get("name", ""))}">
<label>Location / room</label>
<input type=text name=location value="{e(cfg.get("location", ""))}">
<label><input type=checkbox name=record value=1{checked(cfg.get("record", True))}>
 Record this camera in KirraNVR</label>
<div class=card><b>📶 Streaming profile</b>
<p class=muted>Smaller = faster/smoother. Resize happens before encoding,
only the latest frame is sent (stale frames skipped), connection stays
open (keep-alive), and the agent auto-degrades if the network is slow.
Stats (resolution/fps/kbps/latency) show in KirraNVR Live.</p>
<label>Live stream profile</label>
<select name=stream_profile style="width:100%;padding:10px;border-radius:8px">
{''.join(f'<option value="{k}"{" selected" if stream_profile(cfg)[0]==k else ""}>{e(v["label"])}</option>' for k,v in STREAM_PROFILES.items())}
</select>
<label>Recording profile (separate from live stream)</label>
<select name=record_profile style="width:100%;padding:10px;border-radius:8px">
{''.join(f'<option value="{k}"{" selected" if cfg.get("record_profile","high")==k else ""}>{e(v["label"])}</option>' for k,v in STREAM_PROFILES.items())}
</select>
<p class=muted>Recording uses its own profile/fps in KirraNVR; pick High
for clearer recordings while live stays Balanced. Changes apply on
Confirm &amp; add camera / restart.</p></div>
<div class=card><b>🎙 Microphone (opt-in, default OFF)</b>
<p class=muted>Privacy: the microphone is <b>never opened</b> unless you
tick Record microphone below. When on, <b>🎙 MIC LIVE</b> shows here, in
the tray and in KirraNVR; sound is recorded with the video (AAC) and
can be listened to live in KirraNVR. Mute/Pause/Stop closes the mic
instantly. Check local recording laws / tell people in the room.</p>
{mics}
<label><input type=checkbox name=record_microphone value=1{checked(cfg.get("record_microphone"))}>
 <b>🎙 Record microphone</b> with this camera (default OFF)</label>
<p class=muted>{"🎙 MIC LIVE" if (self.runner and self.runner.mic_live) else "🔇 MIC MUTED" if cfg.get("record_microphone") and cfg.get("microphone_muted") else "🔇 Microphone off"}</p>
<button name=action value=mute class=ghost>🔇 Mute microphone</button>
<button name=action value=unmute class=ghost>🎙 Unmute microphone</button></div>
<label><input type=checkbox name=confirmed value=1>
 <b>I confirm</b> — add this camera to KirraNVR and start streaming</label>
<button name=action value=confirm_start>▶ Confirm &amp; add camera</button>
<button name=action value=pause class=ghost>⏸ Pause</button>
<button name=action value=resume class=ghost>▶ Resume</button>
<button name=action value=stop class=ghost>⏹ Stop</button></div>
</form>
<div class=card><h2>Status / logs</h2><pre>{log}</pre>
<p class=muted>Agent {AGENT_VERSION} · KirraSyncAU ·
<a href="https://github.com/KirraSyncAU/KirraNVR" target=_blank rel=noopener>GitHub</a></p></div>
<details class=card><summary><b>❓ Help → ⭐ About</b></summary>
<p>KirraNVR Desktop Agent {AGENT_VERSION}<br>KirraSyncAU<br>
Concept, idea and project management — <b>Rasel Mahmud</b> (founder)<br>
Developed by <b>Ashi</b> and <b>Arizrah</b>, KirraSyncAU team.</p>
<p class=muted>GitHub: <a href="https://github.com/KirraSyncAU/KirraNVR">github.com/KirraSyncAU/KirraNVR</a> ·
<a href="https://github.com/KirraSyncAU">KirraSyncAU</a> ·
<a href="https://github.com/KirraSyncAU/KirraNVR/releases">Releases</a> ·
<a href="https://github.com/KirraSyncAU/KirraNVR/issues">Report an issue</a><br>
MIT licence. Copyright contact: KirraSyncAU@gmail.com.<br>
Troubleshooting: webcam in use by another app? Close it, Detect again.
Pairing/reconnect code expired? Create a new one in KirraNVR (10 min, single use). Same PC again: use Reconnect this PC on that desktop's card, not Pair new desktop — no duplicate camera.</p></details>
<script>
function upd(){{var s=document.getElementById('server').value.replace(/\\/+$/,'');
 document.getElementById('tokenPageLink').href=(s?s+'/#desktop-agent':'#');}}
document.getElementById('server').addEventListener('input',upd);upd();
var previewTimer=null;
function previewCam(){{var sel=document.querySelector('input[name=device_id]:checked');
 var img=document.getElementById('previewImg'),msg=document.getElementById('previewMsg');
 if(!sel){{msg.textContent='Detect cameras and pick one first.';return;}}
 img.style.display='block';msg.textContent='Loading preview…';
 function tick(){{img.src='/preview.jpg?device_id='+encodeURIComponent(sel.value)+'&t='+Date.now();
  img.onload=function(){{msg.textContent='✅ Preview live · '+img.naturalWidth+'×'+img.naturalHeight+' · updates every 2s. Looks right? Tick I confirm below.';}};
  img.onerror=function(){{msg.textContent='⚠️ No frame — camera in use by another app or permission denied. Close other camera apps, Detect again, Preview again.';}};}}
 tick();clearInterval(previewTimer);previewTimer=setInterval(tick,2000);}}
function stopPreview(){{clearInterval(previewTimer);
 document.getElementById('previewMsg').textContent='⏸ Preview paused.';}}
</script></main></body></html>"""

def _host_is_loopback(host):
    h = (host or "").strip().lower()
    return h in ("127.0.0.1", "localhost", "[::1]") or \
        h.startswith("127.0.0.1:") or h.startswith("localhost:")

def make_web_server(ui, port=LOOPBACK_PORT):
    class Handler(_BHRH):
        def log_message(self, *a):
            pass
        def _send(self, body, code=200, ctype="text/html; charset=utf-8",
                  headers=None):
            data = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers(); self.wfile.write(data)
        def _sid(self):
            m = re.search(r"kirranvr_agent=([A-Za-z0-9_-]+)",
                          self.headers.get("Cookie", ""))
            return m.group(1) if m and m.group(1) in ui.sessions else ""
        def do_GET(self):
            if not _host_is_loopback(self.headers.get("Host", "")):
                return self._send("Loopback only.", 403, "text/plain")
            parsed = _urlparse(self.path)
            if parsed.path == "/healthz":
                return self._send(json.dumps(
                    {"ok": True, "app": "kirranvr-agent",
                     "version": AGENT_VERSION, "status": ui.status()}),
                    ctype="application/json")
            if parsed.path == "/preview.jpg":
                sid = self._sid()
                if not sid:
                    return self._send("Local session required.",403,"text/plain")
                did=_parse_qs(parsed.query).get("device_id",[""])[0]
                device=next((d for d in ui.devices
                             if d["device_id"]==did),None) or \
                    device_from_id(did,ui.cfg.get("name",""))
                if not device:
                    return self._send("Detect and pick a camera first.",404,"text/plain")
                try:
                    jpeg=capture_preview(device,int(ui.cfg.get("fps",5)))
                except Exception as ex:
                    return self._send(str(ex),502,"text/plain")
                w,h=jpeg_dimensions(jpeg)
                return self._send(jpeg,ctype="image/jpeg",headers={
                    "X-Resolution":f"{w}x{h}"})
            if parsed.path != "/":
                return self._send("Not found.", 404, "text/plain")
            code = _parse_qs(parsed.query).get("code", [""])[0]
            if code:
                sid = ui.exchange_code(code)
                if not sid:
                    return self._send(
                        "Local code invalid or already used. Open "
                        "Configure again from the tray / Start Menu.",
                        403, "text/plain")
                return self._send("", 302, headers={
                    "Location": "/",
                    "Set-Cookie": f"kirranvr_agent={sid}; HttpOnly; "
                                  "Path=/; SameSite=Strict"})
            sid = self._sid()
            if not sid:
                return self._send(
                    "Open Configure from the KirraNVR Agent tray / "
                    "Start Menu (it supplies the one-time local code).",
                    403, "text/plain")
            return self._send(ui.render(ui.csrf_for(sid)))
        def do_POST(self):
            if not _host_is_loopback(self.headers.get("Host", "")):
                return self._send("Loopback only.", 403, "text/plain")
            origin = self.headers.get("Origin", "")
            if origin and not _host_is_loopback(
                    _urlparse(origin).netloc):
                return self._send("Bad origin.", 403, "text/plain")
            sid = self._sid()
            if not sid:
                return self._send("Local session required.", 403,
                                  "text/plain")
            try:
                length = min(int(self.headers.get("Content-Length", 0)),
                             65536)
            except ValueError:
                length = 0
            form = {k: v[0] for k, v in _parse_qs(
                self.rfile.read(length).decode("utf-8", "replace")).items()}
            if not ui.check_csrf(sid, form.get("csrf", "")):
                return self._send("CSRF check failed — reload the page.",
                                  403, "text/plain")
            ok, message = ui.dispatch(form.get("action", ""), form)
            return self._send(ui.render(ui.csrf_for(sid), message, ok))
    return _THS((LOOPBACK_HOST, port), Handler)

def _loopback_health(port=LOOPBACK_PORT):
    try:
        with urllib.request.urlopen(
                f"http://{LOOPBACK_HOST}:{port}/healthz", timeout=2) as r:
            data = json.loads(r.read() or b"{}")
            return data if data.get("app") == "kirranvr-agent" else None
    except Exception:
        return None

def open_configure_web(config_path=None, port=LOOPBACK_PORT):
    """Tray/Start Menu Configure: open the loopback page in the
    browser. If the headless agent already serves it, just open it;
    otherwise serve it here (and stream if already confirmed)."""
    if _loopback_health(port):
        code = _read_local_code(config_path)
        url = loopback_url(code) if port == LOOPBACK_PORT else \
            f"http://{LOOPBACK_HOST}:{port}/?code={code}"
        print(f"KirraNVR Agent configure page: {url.split('?')[0]}")
        _webbrowser.open(url)
        return 0
    ui = AgentWebUI(config_path)
    start_discovery(ui.cfg,lambda: ui.devices,ui.status)
    try:
        server = make_web_server(ui, port)
    except OSError as ex:
        print(f"⚠️ http://{LOOPBACK_HOST}:{port}/ is already used by "
              f"another app ({ex}). Close it, or use the desktop GUI "
              "(--gui) instead.")
        return 1
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _maybe_start_runner(ui)
    url = f"http://{LOOPBACK_HOST}:{port}/?code={ui.local_code}"
    print(f"KirraNVR Agent configure page: http://{LOOPBACK_HOST}:{port}/ "
          "(loopback only; Ctrl+C stops)")
    _webbrowser.open(url)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        if ui.runner:
            ui.runner.stop()
        server.shutdown()
    return 0

def _maybe_start_runner(ui):
    cfg = ui.cfg
    if not (cfg.get("server") and cfg.get("token")
            and cfg.get("confirmed") and cfg.get("device_id")):
        ui.say("Not configured/confirmed yet — nothing streams.")
        return False
    device = device_from_id(cfg["device_id"], cfg.get("name", ""))
    if not device:
        return False
    ui.runner = AgentRunner(cfg, device, status=ui.say,
                            config_path=ui.config_path).start()
    return True

def serve_headless_with_web(config_path=None, port=LOOPBACK_PORT):
    """Scheduled-task / --run mode: loopback config UI always
    available; streaming only if configured + confirmed."""
    ui = AgentWebUI(config_path)
    start_discovery(ui.cfg,lambda: ui.devices,ui.status)
    try:
        server = make_web_server(ui, port)
    except OSError:
        # Another agent copy already serves the page; just stream.
        server = None
    if server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print(f"Configure page: http://{LOOPBACK_HOST}:{port}/ "
              "(loopback only, tray → Configure)")
    if not _maybe_start_runner(ui):
        print("Not configured yet — open Configure (tray / Start Menu), "
              "collect/paste a token and confirm a camera. "
              "Nothing streams until then.")
        write_status_file(ui.cfg, None, "stopped", ui.config_path,
                          "not configured")
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        if ui.runner:
            ui.runner.stop()
        if server:
            server.shutdown()
    return 0


# ---------------------------------------------------------------------- GUI
def run_gui(cfg, config_path=None):
    import tkinter as tk
    from tkinter import messagebox, ttk
    root = tk.Tk(); root.title("KirraNVR Desktop Agent")
    root.geometry("560x620")
    state = {"runner": None, "devices": []}
    tk.Label(root, text="💻 KirraNVR Desktop Agent",
             font=("TkDefaultFont", 15, "bold")).pack(pady=(12, 2))
    tk.Label(root, text="Your webcam in KirraNVR — only after you confirm. "
                        "Pause/Stop = privacy, instantly.",
             wraplength=520).pack()
    indicator = tk.Label(root, text="⚪ Not streaming",
                         font=("TkDefaultFont", 12, "bold"))
    indicator.pack(pady=8)
    form = tk.Frame(root); form.pack(fill="x", padx=16)
    fields = {}
    for label, key, show in (("KirraNVR address", "server", ""),
                             ("Agent token (from KirraNVR Settings)", "token", "•"),
                             ("Camera name in KirraNVR", "name", ""),
                             ("Location / room", "location", "")):
        tk.Label(form, text=label).pack(anchor="w")
        e = tk.Entry(form, show=show); e.insert(0, cfg.get(key, ""))
        e.pack(fill="x", pady=(0, 6)); fields[key] = e
    record_var = tk.BooleanVar(value=bool(cfg.get("record", True)))
    insecure_var = tk.BooleanVar(value=bool(cfg.get("insecure", False)))
    tk.Checkbutton(form, text="Record this camera in KirraNVR",
                   variable=record_var).pack(anchor="w")
    tk.Checkbutton(form, text="Accept self-signed certificate (own network only — warning)",
                   variable=insecure_var).pack(anchor="w")
    tk.Label(root, text="Detected cameras:").pack(anchor="w", padx=16)
    listbox = tk.Listbox(root, height=5); listbox.pack(fill="x", padx=16)
    log = tk.Text(root, height=8, state="disabled")
    log.pack(fill="both", expand=True, padx=16, pady=8)
    def say(msg):
        indicator.config(text=("● CAMERA LIVE — streaming" if "LIVE" in msg
                               else "⏸ Paused — not streaming" if "PAUSED" in msg
                               else "⏹ Stopped — not streaming" if "STOPPED" in msg
                               else indicator.cget("text")))
        log.config(state="normal"); log.insert("end", msg + "\n")
        log.see("end"); log.config(state="disabled")
    def detect():
        state["devices"] = detect_cameras(); listbox.delete(0, "end")
        for d in state["devices"]:
            listbox.insert("end", f"{d['name']}  ({d['kind']})")
        if state["devices"]:
            listbox.selection_set(0)
            say(f"Found {len(state['devices'])} camera(s).")
        else:
            say("No camera found. Check it is plugged in / not used by "
                "another app, install ffmpeg, then Detect again.")
    def chosen():
        sel = listbox.curselection()
        return state["devices"][sel[0]] if sel and state["devices"] else None
    def start():
        dev = chosen()
        if not dev:
            messagebox.showwarning("KirraNVR", "Detect and pick a camera first.")
            return
        for k, e in fields.items():
            cfg[k] = e.get().strip()
        cfg["record"] = record_var.get(); cfg["insecure"] = insecure_var.get()
        if not cfg["server"] or not cfg["token"]:
            messagebox.showwarning(
                "KirraNVR", "Enter the KirraNVR address and the token "
                            "created in KirraNVR Sources → 💻 Desktop Agents.")
            return
        if not messagebox.askyesno(
                "Confirm camera",
                f"Add '{dev['name']}' to KirraNVR at {cfg['server']} and "
                f"start streaming{' + recording' if cfg['record'] else ''}?\n\n"
                "You can Pause/Stop here any time for privacy."):
            say("Cancelled — nothing streamed."); return
        cfg["device_id"] = dev["device_id"]; cfg["confirmed"] = True
        save_agent_config(cfg, config_path)
        if state["runner"]:
            state["runner"].stop()
        state["runner"] = AgentRunner(cfg, dev, status=lambda m: root.after(0, say, m), config_path=config_path).start()
    def pause_resume():
        r = state["runner"]
        if not r:
            return
        r.resume() if r.paused else r.pause()
    def stop():
        if state["runner"]:
            state["runner"].stop(); state["runner"] = None
    def about():
        messagebox.showinfo(
            "About KirraNVR Desktop Agent",
            f"KirraNVR Desktop Agent {AGENT_VERSION}\n"
            "KirraSyncAU\n\n"
            "Concept, idea and project management - Rasel Mahmud "
            "(founder)\nDeveloped by Ashi and Arizrah, KirraSyncAU "
            "team.\n\n"
            "GitHub: github.com/KirraSyncAU/KirraNVR\n"
            "Releases: github.com/KirraSyncAU/KirraNVR/releases\n"
            "MIT licence - Copyright contact: KirraSyncAU@gmail.com")
    btns = tk.Frame(root); btns.pack(pady=6)
    for text, fn in (("🔍 Detect cameras", detect), ("▶ Start / confirm", start),
                     ("⏸ Pause / Resume", pause_resume), ("⏹ Stop", stop),
                     ("⭐ About", about)):
        tk.Button(btns, text=text, command=fn).pack(side="left", padx=4)
    tk.Label(root, text=f"Agent {AGENT_VERSION} · KirraSyncAU · "
                        "Concept/project management: Rasel Mahmud",
             fg="#666").pack(pady=4)
    # Optional tray icon (pystray). Graceful fallback: window stays.
    try:
        import pystray
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (64, 64), (36, 26, 69))
        ImageDraw.Draw(img).ellipse((14, 14, 50, 50), fill=(232, 182, 76))
        icon = pystray.Icon("KirraNVR Agent", img, "KirraNVR Desktop Agent",
                            menu=pystray.Menu(
                                pystray.MenuItem("Open", lambda: root.after(0, root.deiconify)),
                                pystray.MenuItem("Pause/Resume", lambda: root.after(0, pause_resume)),
                                pystray.MenuItem("Stop", lambda: root.after(0, stop))))
        threading.Thread(target=icon.run, daemon=True).start()
        say("Tray icon active (right-click it for Pause/Stop).")
    except Exception:
        say("No tray icon (optional pystray not installed) — use this window.")
    detect()
    root.mainloop()

# ---------------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(
        description="KirraNVR Desktop Agent — add this computer's webcam "
                    "to KirraNVR (only after you confirm).")
    ap.add_argument("--list", action="store_true", help="list detected cameras and exit")
    ap.add_argument("--gui", action="store_true", help="open the desktop GUI")
    ap.add_argument("--run", action="store_true", help="stream the chosen camera (CLI)")
    ap.add_argument("--server", default="", help="KirraNVR address, e.g. https://nas:8448")
    ap.add_argument("--token", default="", help="token created in KirraNVR Sources → 💻 Desktop Agents")
    ap.add_argument("--device", default="", help="device_id from --list (default: first camera)")
    ap.add_argument("--name", default="", help="camera name in KirraNVR")
    ap.add_argument("--location", default="", help="location/room")
    ap.add_argument("--record", action="store_true", help="record in KirraNVR")
    ap.add_argument("--no-record", action="store_true", help="live view only, no recording")
    ap.add_argument("--fps", type=int, default=5)
    ap.add_argument("--insecure", action="store_true",
                    help="accept self-signed TLS certificate (own network only)")
    ap.add_argument("--yes", action="store_true",
                    help="explicit confirmation to add/stream this camera")
    ap.add_argument("--config", default="",
                    help="config file path (Windows default: "
                         "C:\\ProgramData\\KirraNVRAgent\\kirranvr-agent.json)")
    ap.add_argument("--version", action="store_true",
                    help="print agent version and exit")
    ap.add_argument("--status", action="store_true",
                    help="print tray status file (no token) and exit")
    ap.add_argument("--pause", action="store_true",
                    help="pause camera via pause file (privacy) and exit")
    ap.add_argument("--resume", action="store_true",
                    help="clear the pause file and exit")
    ap.add_argument("--install-task", action="store_true",
                    help="register Windows logon task 'KirraNVR Agent' "
                         "(installer use) and exit")
    ap.add_argument("--remove-task", action="store_true",
                    help="remove the Windows logon task and exit")
    ap.add_argument("--configure", action="store_true",
                    help="open the loopback browser configure page "
                         "(http://127.0.0.1:8771/); with --server/"
                         "--token it saves them and exits (installer)")
    ap.add_argument("--web", action="store_true",
                    help="serve the loopback configure page and open it")
    args = ap.parse_args(argv)
    if args.version:
        print(f"KirraNVR Desktop Agent {AGENT_VERSION}")
        return 0
    cfg = load_agent_config(args.config or None)
    if args.pause:
        set_paused_file(True, args.config or None)
        write_status_file(cfg, device_from_id(cfg.get("device_id", "")),
                          "paused", args.config or None)
        print("Paused - camera is NOT streaming (privacy).")
        return 0
    if args.resume:
        set_paused_file(False, args.config or None)
        print("Resumed - agent may stream again if configured+confirmed.")
        return 0
    if args.status:
        sf = status_file_path(args.config or None)
        if sf.exists():
            print(sf.read_text())
        else:
            print(json.dumps({"state": "stopped",
                              "version": AGENT_VERSION,
                              "server_host": server_host(cfg.get("server", "")),
                              "camera": cfg.get("name", "")}, indent=2))
        return 0
    if args.list:
        devices = detect_cameras()
        if not devices:
            print("No camera found. Check the webcam is connected, not in "
                  "use by another app, and ffmpeg is installed.")
            return 1
        for d in devices:
            print(f"{d['device_id']}\t{d['name']} ({d['kind']})")
        return 0
    for key in ("server", "token", "name", "location"):
        if getattr(args, key):
            cfg[key] = getattr(args, key)
    if args.record:
        cfg["record"] = True
    if args.no_record:
        cfg["record"] = False
    cfg["fps"] = max(1, min(15, args.fps))
    if args.insecure:
        cfg["insecure"] = True
    if args.install_task or args.remove_task:
        if platform.system() != "Windows":
            print("Scheduled task is Windows-only."); return 1
        if args.remove_task:
            subprocess.run(["schtasks.exe", "/End", "/TN", "KirraNVR Agent"],
                           capture_output=True, **silent_kwargs())
            r = subprocess.run(["schtasks.exe", "/Delete", "/TN",
                                "KirraNVR Agent", "/F"], capture_output=True,
                               text=True, **silent_kwargs())
            print("KirraNVR Agent logon task removed.")
            return 0
        exe = sys.executable
        if getattr(sys, "frozen", False):
            tr = (f'"{exe}" --run --config '
                  f'"{resolve_config_path(args.config or None)}"')
        else:
            tr = (f'"{exe}" "{Path(__file__).resolve()}" --run --config '
                  f'"{resolve_config_path(args.config or None)}"')
        # /IT = interactive logon session (webcam needs the user session,
        # not SYSTEM session 0). Only streams if configured+confirmed.
        r = subprocess.run(["schtasks.exe", "/Create", "/TN",
                            "KirraNVR Agent", "/SC", "ONLOGON", "/IT",
                            "/RL", "LIMITED", "/F", "/TR", tr],
                           capture_output=True, text=True, **silent_kwargs())
        if r.returncode == 0:
            # Hide the task in Task Scheduler (no desktop presence);
            # agent exe is windowed and children are CREATE_NO_WINDOW.
            subprocess.run(["powershell.exe","-NoProfile","-WindowStyle",
                            "Hidden","-Command",
                            "Set-ScheduledTask -TaskName 'KirraNVR Agent' "
                            "-Settings (New-ScheduledTaskSettingsSet -Hidden)"],
                           capture_output=True, **silent_kwargs())
        print((r.stdout or r.stderr or "").strip())
        return r.returncode
    if args.web or (args.configure and not (args.server or args.token)):
        return open_configure_web(args.config or None)
    if args.configure:
        save_agent_config(cfg, args.config or None)
        print("Saved KirraNVR address/token to "
              f"{resolve_config_path(args.config or None)}. "
              "Open Configure / Detect cameras and confirm the camera "
              "before anything streams.")
        return 0
    if args.gui:
        try:
            run_gui(cfg, args.config or None); return 0
        except Exception as ex:
            print(f"GUI unavailable ({ex}). Opening browser configure page.")
            return open_configure_web(args.config or None)
    if not args.run:
        return open_configure_web(args.config or None)
    if args.device:
        cfg["device_id"] = args.device
    if args.yes:
        cfg["confirmed"] = True
        save_agent_config(cfg, args.config or None)
    if not cfg["server"] or not cfg["token"] or not cfg.get("confirmed"):
        # Headless/task mode still serves the loopback configure page
        # so tray Configure works; nothing streams until confirmed.
        return serve_headless_with_web(args.config or None)
    if not acquire_single_instance(args.config or None):
        # Already running (it serves the loopback page): open Configure.
        print("KirraNVR Agent is already running - opening Configure.")
        return open_configure_web(args.config or None)
    print("● CAMERA LIVE if confirmed — Ctrl+C stops (privacy).")
    return serve_headless_with_web(args.config or None)

if __name__ == "__main__":
    sys.exit(main())
