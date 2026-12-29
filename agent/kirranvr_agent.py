#!/usr/bin/env python3
"""KirraNVR Desktop Agent — KirraSyncAU's own unique integration.

Detects this computer's webcam (and any connected camera) and, only
after the user confirms on this desktop, adds it to KirraNVR as a
normal camera: live view, snapshot and recording to the NAS.

Privacy rules baked in:
  * Nothing streams without a KirraNVR token (created in KirraNVR
    Settings -> Desktop Agent; KirraNAS does not mint these tokens),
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

AGENT_VERSION = "0.3.0"
CONFIG_NAME = "kirranvr-agent.json"
PAUSE_NAME = "kirranvr-agent-paused.json"
STATUS_NAME = "kirranvr-agent-status.json"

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
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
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
                       "image/jpeg" if raw is not None else "application/json")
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
                         "record": bool(cfg.get("record", True))}]})
    def heartbeat(self, cfg):
        return self._request("/api/agent/heartbeat", {
            "agent_id": cfg["agent_id"], "hostname": socket.gethostname(),
            "os": f"{platform.system()} {platform.release()}",
            "agent_version": AGENT_VERSION})
    def set_state(self, device_id, state):
        return self._request("/api/agent/state",
                             {"device_id": device_id, "state": state})
    def send_frame(self, device_id, jpeg):
        return self._request("/api/agent/frame", raw=jpeg,
                             headers={"X-Kirra-Device-Id": device_id})

# ------------------------------------------------------------------ capture
def ffmpeg_capture_cmd(device, fps=5):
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
    return [ffmpeg, "-hide_banner", "-loglevel", "error"] + src + [
        "-an", "-vf", f"fps={fps},scale='min(1280,iw)':-2",
        "-pix_fmt", "yuvj420p", "-c:v", "mjpeg", "-q:v", "6", "-f", "mjpeg", "-"]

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
    @property
    def paused(self):
        return self._paused.is_set() or is_paused_file(self.config_path)
    def _status_file(self, state, detail=""):
        write_status_file(self.cfg, self.device, state,
                          self.config_path, detail)
    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start(); return self
    def pause(self):
        self._paused.set(); set_paused_file(True, self.config_path)
        self._kill_capture(); self._status_file("paused")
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
        self._stop.set(); self._kill_capture()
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
        """Yield JPEG frames via OpenCV if available, else ffmpeg."""
        try:
            import cv2  # optional, preferred on Windows
            cap = cv2.VideoCapture(self.device.get("index", 0))
            if cap.isOpened():
                fps = max(1, int(self.cfg.get("fps", 5)))
                while not self._stop.is_set() and not self.paused:
                    ok, frame = cap.read()
                    if not ok:
                        break
                    ok, buf = cv2.imencode(
                        ".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
                    if ok:
                        yield buf.tobytes()
                    time.sleep(1.0 / fps)
                cap.release(); return
        except ImportError:
            pass
        cmd = ffmpeg_capture_cmd(self.device, int(self.cfg.get("fps", 5)))
        if not cmd:
            raise RuntimeError("No capture method: install ffmpeg or "
                               "opencv-python (pip install opencv-python).")
        self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL)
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
                            "Pause/Stop any time for privacy.")
                backoff = 2
                last_hb = 0; last_status = 0
                for jpeg in self._frames():
                    if self._stop.is_set() or self.paused:
                        break
                    code, r = self.client.send_frame(
                        self.device["device_id"], jpeg)
                    if time.time() - last_status > 5:
                        last_status = time.time()
                        self._status_file("live")
                    if code in (401, 403, 404, 409):
                        self.status(f"⚠️ {r.get('error') or code} — "
                                    "check the token / camera enabled "
                                    "in KirraNVR.")
                        break
                    if time.time() - last_hb > 30:
                        last_hb = time.time()
                        self.client.heartbeat(self.cfg)
            except Exception as ex:
                if not self._stop.is_set() and not self._paused.is_set():
                    self.status(f"⚠️ Connection problem ({ex}). "
                                f"Reconnecting in {backoff}s…")
            if self._stop.is_set():
                break
            self._stop.wait(backoff)
            backoff = min(60, backoff * 2)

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
                            "created in KirraNVR Settings → Desktop Agent.")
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
    ap.add_argument("--token", default="", help="token created in KirraNVR Settings → Desktop Agent")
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
                    help="save server/token to config and exit "
                         "(installer use; camera still needs GUI confirm)")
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
                           capture_output=True)
            r = subprocess.run(["schtasks.exe", "/Delete", "/TN",
                                "KirraNVR Agent", "/F"], capture_output=True,
                               text=True)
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
                           capture_output=True, text=True)
        print((r.stdout or r.stderr or "").strip())
        return r.returncode
    if args.configure:
        save_agent_config(cfg, args.config or None)
        print("Saved KirraNVR address/token to "
              f"{resolve_config_path(args.config or None)}. "
              "Open Configure / Detect cameras and confirm the camera "
              "before anything streams.")
        return 0
    if args.gui or not args.run:
        try:
            run_gui(cfg, args.config or None); return 0
        except Exception as ex:
            print(f"GUI unavailable ({ex}). Use --list then --run --yes.")
            return 1
    if not cfg["server"] or not cfg["token"]:
        print("Not configured yet - open Configure / Detect cameras, "
              "enter the KirraNVR address + token and confirm a camera. "
              "Nothing streams until then.")
        write_status_file(cfg, None, "stopped", args.config or None,
                          "not configured")
        return 0
    devices = detect_cameras()
    wanted = args.device or cfg.get("device_id", "")
    device = next((d for d in devices if d["device_id"] == wanted), None)
    if not device and wanted:
        device = device_from_id(wanted, cfg.get("name", ""))
    if not device and devices and not wanted:
        device = devices[0]
    if not device:
        print("Camera not found — run --list first."); return 1
    if not acquire_single_instance(args.config or None):
        print("KirraNVR Agent is already running - second copy exits.")
        return 0
    if cfg.get("confirmed") and cfg.get("device_id") == device["device_id"]:
        args.yes = True   # confirmed earlier on this desktop (task run)
    if not args.yes and not sys.stdin.isatty():
        print("Camera not confirmed on this desktop yet - open "
              "Configure / Detect cameras and confirm. Nothing streams.")
        return 0
    if not args.yes:
        answer = input(f"Add '{device['name']}' to KirraNVR at {cfg['server']} "
                       f"and start streaming{' + recording' if cfg['record'] else ''}? "
                       "[y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            print("Cancelled — nothing streamed."); return 0
    cfg["device_id"] = device["device_id"]; cfg["confirmed"] = True
    save_agent_config(cfg, args.config or None)
    runner = AgentRunner(cfg, device, config_path=args.config or None).start()
    print("● CAMERA LIVE — Ctrl+C stops (privacy).")
    try:
        while runner.thread.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        runner.stop()
    return 0

if __name__ == "__main__":
    sys.exit(main())
