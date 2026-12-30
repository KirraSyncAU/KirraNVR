#!/usr/bin/env python3
"""KirraNVR — easy, graphical NVR for KirraNAS and any Linux server.

Clean-room original implementation by KirraSyncAU. Feature *ideas* were
studied from iSpy/Agent DVR (proprietary, subscription for remote/AI),
Frigate (MIT code, trademark reserved) and OpenNVR (AGPL-3.0) — no code,
branding or assets from any of them are used here; they are credited as
reference/inspiration only. See docs/DESIGN.md.

Phase 1: auto-discovery (ONVIF WS-Discovery, mDNS, RTSP/HTTP subnet scan)
with brand/model/stream suggestions and one-click add, live view grid
(snapshot + MJPEG proxy via ffmpeg), recording to pool/share with schedule
+ retention, alerts config. Motion/AI detection is roadmap (phase 2).

Stdlib only. ffmpeg used for snapshot/stream/record when available.
"""
import argparse, base64, hashlib, hmac, html, ipaddress, json, os, re, secrets
import shutil, socket, ssl, subprocess, sys, threading, time, urllib.request, urllib.error
from urllib.parse import urlencode
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs, quote, unquote

ROOT = Path(os.environ.get("KIRRANVR_HOME", Path(__file__).resolve().parent))
CONFIG_PATH = ROOT / "config.json"
DEMO = False
VERSION = "0.3.15"
BUILD = os.environ.get("KIRRANVR_BUILD", "")  # commit/build id if set by installer
# Windows Desktop Agent installers — EXE and MSI ONLY (Rasel 30 Dec:
# no build-kit download from the app, for agent or server; the kit
# stays in agent/ in the repo for developers). The ready installers are
# large (~145-155 MB) so they are NOT in git: an admin places them in a
# downloads folder on this server and KirraNVR serves them from
# Sources -> Desktop Agents (admin-only, hash verified, Range/resume).
AGENT_DOWNLOADS = [
 {"kind":"exe","label":"Setup EXE (recommended)","version":"0.3.7",
  "filename":"KirraNVRAgent-Setup-0.3.7.exe","size":144779265,
  "sha256":"8d24045473342fcdc6ebcdc8dd368ff7a347c2ed9a558c15652105ea27d323b9",
  "download_path":"/api/agent/download/exe",
  "content_type":"application/vnd.microsoft.portable-executable"},
 {"kind":"msi","label":"MSI (for managed / silent deployment)","version":"0.3.7",
  "filename":"KirraNVRAgent-0.3.7.msi","size":155279360,
  "sha256":"98fecf4d28fde3ab30ffe49617472aed33f436ce345e8166aac697c4d3ba1aef",
  "download_path":"/api/agent/download/msi",
  "content_type":"application/x-msi"},
]
_AGENT_DL_HASH_CACHE = {}   # (path,size,mtime) -> sha256
def agent_download_dirs():
    """Folders searched for the hosted EXE/MSI, in order."""
    dirs = []
    env = os.environ.get("KIRRANVR_DOWNLOADS_DIR","").strip()
    if env: dirs.append(Path(env))
    dirs += [ROOT / "downloads", Path("/srv/kirranvr/downloads"),
             Path(__file__).resolve().parent / "downloads"]
    out = []
    for d in dirs:
        if d not in out: out.append(d)
    return out
def agent_download_entry(kind):
    for e in AGENT_DOWNLOADS:
        if e["kind"] == kind: return e
    return None
def agent_download_file(entry):
    """Hosted installer Path for entry, or None if not placed yet."""
    for d in agent_download_dirs():
        f = d / entry["filename"]
        try:
            if f.is_file(): return f
        except OSError: pass
    return None
def agent_download_sha256(path):
    st = path.stat(); key = (str(path), st.st_size, int(st.st_mtime))
    if key not in _AGENT_DL_HASH_CACHE:
        h = hashlib.sha256()
        with open(path,"rb") as fh:
            for chunk in iter(lambda: fh.read(1024*1024), b""): h.update(chunk)
        _AGENT_DL_HASH_CACHE.clear(); _AGENT_DL_HASH_CACHE[key] = h.hexdigest()
    return _AGENT_DL_HASH_CACHE[key]
def agent_downloads_info():
    out = []
    for e in AGENT_DOWNLOADS:
        f = agent_download_file(e)
        out.append({**e, "hosted": f is not None,
            "source": ("hosted on this KirraNVR ("+str(f.parent)+")") if f
                      else "not hosted on this KirraNVR yet"})
    return {"version": AGENT_DOWNLOADS[0]["version"], "files": out,
            "place_in": [str(d) for d in agent_download_dirs()]}
SESSIONS = {}
RECORDERS = {}          # cam_id -> subprocess.Popen
REC_HEALTH = {}         # cam_id -> {state,since,last_error,restarts,codec}
REC_BACKOFF = {}        # cam_id -> {next_try,delay} failed-recorder retry gate
PREVIEWS = {}           # token -> {cam, exp} ephemeral add-camera test preview (creds server-side only)
DESKTOP_FRAMES = {}     # cam_id -> {jpeg,ts,state} latest Desktop Agent frame (memory only)
DESKTOP_AUDIO = {}      # cam_id -> {chunks:[(seq,ts,pcm)],ts,seq} mic PCM ring (memory only, opt-in)
MIC_SAMPLE_RATE=16000; MIC_BYTES_PER_SEC=32000; AGENT_AUDIO_MAX=65536
AGENT_LIVE = {}         # token_id -> {last_seen,hostname,os,agent_version,cameras}
AGENT_FRAME_TIMES = {}  # token_id -> [timestamps] frame rate limiting
REVEAL_ATTEMPTS = {}    # key -> [timestamps] token reveal rate limiting
PAIR_ATTEMPTS = {}      # ip -> [timestamps] pairing redeem rate limiting
LOCK = threading.Lock()

# ---------------------------------------------------------------- profiles
# RTSP path templates per brand: {ch} channel (1-based), {stream} 1=main 2=sub.
# Compiled from public vendor documentation conventions; generic ONVIF first.
PROFILES = [
 {"brand":"ONVIF (generic)","match":["onvif"],"ports":[80,554],"confidence":70,
  "main":"rtsp://{host}:554/stream1","sub":"rtsp://{host}:554/stream2",
  "snapshot":"http://{host}/snapshot.jpg",
  "note":"Ask the camera via ONVIF for its exact stream URI after adding credentials."},
 {"brand":"Hikvision","match":["hikvision","hik"],"ports":[554,8000,80],"confidence":90,
  "main":"rtsp://{host}:554/Streaming/Channels/{ch}01",
  "sub":"rtsp://{host}:554/Streaming/Channels/{ch}02",
  "snapshot":"http://{host}/ISAPI/Streaming/channels/{ch}01/picture",
  "note":"Enable RTSP/ONVIF in camera web UI; use a dedicated viewer user."},
 {"brand":"Dahua / Amcrest","match":["dahua","amcrest"],"ports":[554,37777,80],"confidence":90,
  "main":"rtsp://{host}:554/cam/realmonitor?channel={ch}&subtype=0",
  "sub":"rtsp://{host}:554/cam/realmonitor?channel={ch}&subtype=1",
  "snapshot":"http://{host}/cgi-bin/snapshot.cgi?channel={ch}",
  "note":"Amcrest uses the same Dahua-style paths."},
 {"brand":"Reolink","match":["reolink"],"ports":[554,80,443],"confidence":90,
  "main":"rtsp://{host}:554/h264Preview_{ch:02d}_main",
  "sub":"rtsp://{host}:554/h264Preview_{ch:02d}_sub",
  "snapshot":"http://{host}/cgi-bin/api.cgi?cmd=Snap&channel=0",
  "note":"Enable RTSP in Reolink app > Settings > Network > Advanced > Port settings."},
 {"brand":"Axis","match":["axis"],"ports":[554,80],"confidence":90,
  "main":"rtsp://{host}:554/axis-media/media.amp",
  "sub":"rtsp://{host}:554/axis-media/media.amp?resolution=640x480",
  "snapshot":"http://{host}/axis-cgi/jpg/image.cgi",
  "note":"ONVIF Profile S/T supported on most models."},
 {"brand":"TP-Link Tapo / VIGI","match":["tapo","tp-link","tplink","vigi"],"ports":[554,2020,80],"confidence":85,
  "main":"rtsp://{host}:554/stream1","sub":"rtsp://{host}:554/stream2",
  "snapshot":"",
  "note":"Create a camera account in the Tapo app (Advanced > Camera Account) first."},
 {"brand":"UniFi Protect","match":["ubiquiti","unifi","ubnt"],"ports":[554,7447,443],"confidence":80,
  "main":"rtsp://{host}:554/s0","sub":"rtsp://{host}:554/s1","snapshot":"",
  "note":"Enable RTSP in UniFi Protect per camera; copy the RTSPS/RTSP link it shows."},
 {"brand":"Foscam","match":["foscam"],"ports":[554,88,80],"confidence":85,
  "main":"rtsp://{host}:554/videoMain","sub":"rtsp://{host}:554/videoSub",
  "snapshot":"http://{host}/cgi-bin/CGIProxy.fcgi?cmd=snapPicture2",
  "note":""},
 {"brand":"Generic RTSP","match":[],"ports":[554,8554],"confidence":40,
  "main":"rtsp://{host}:554/stream1","sub":"rtsp://{host}:554/stream2",
  "snapshot":"http://{host}/snapshot.jpg",
  "note":"Try /stream1, /live, /h264, /cam/realmonitor if this fails — wizard tests each."},
]
COMMON_RTSP_PATHS = ["/stream1","/stream2","/live","/h264","/videoMain",
  "/Streaming/Channels/101","/cam/realmonitor?channel=1&subtype=0",
  "/h264Preview_01_main","/axis-media/media.amp","/unicast/c1/s0/live"]
RTSP_PORTS = [554,8554,10554,5544,7070,7447,2020]
CAMERA_PORTS = RTSP_PORTS + [80,443,8000,8080,8081,8899,37777,34567,88,6036,8800]

def profile_for(text):
    t = (text or "").lower()
    for p in PROFILES[1:]:   # specific brands before generic ONVIF
        if any(m in t for m in p["match"]):
            return p
    if "onvif" in t:
        return PROFILES[0]
    return None

def rtsp_url(template, host, username="", password="", channel=1):
    url = template.format(host=host, ch=channel)
    if username:
        cred = quote(username, safe="")
        if password: cred += ":" + quote(password, safe="")
        url = url.replace("rtsp://", f"rtsp://{cred}@", 1)
    return url

def mask_url(url):
    return re.sub(r"((?:rtsp|rtsps|http|https)://[^:/@]+):[^@]*@", r"\1:•••@", url or "")

def strip_url_creds(url):
    """URL safe to show in UI/API: userinfo removed entirely (the camera
    username is a separate field; the password is never returned)."""
    return re.sub(r"^((?:rtsp|rtsps|http|https)://)[^/@]*@", r"\1", url or "")

def url_host_port(url):
    m=re.match(r"^[a-z]+://(?:[^@/]+@)?(\[[0-9A-Fa-f:]+\]|[^:/\s]+)(?::(\d+))?", url or "", re.I)
    if not m: return "", None
    return m.group(1), (int(m.group(2)) if m.group(2) else None)

def rewrite_url_host_port(url, host, port=None):
    """Replace host (and port when given) in a stream/snapshot URL,
    preserving scheme, path and query. Credentials are stripped — they
    live in the camera username/password fields."""
    if not url or not host: return url or ""
    url=strip_url_creds(url)
    def _sub(m):
        scheme, oldport, rest = m.group(1), m.group(3), m.group(4) or ""
        use_port = port if port else (int(oldport) if oldport else None)
        return scheme+host+(f":{use_port}" if use_port else "")+rest
    return re.sub(r"^([a-z]+://)(\[[0-9A-Fa-f:]+\]|[^:/\s]+)(?::(\d+))?(/.*)?$",
                  _sub, url, count=1, flags=re.I)

# ------------------------------------------------------- other-brand NVRs
# Rasel 26 Dec 2026: a Dahua NVR at his parents' house should be viewable
# and recordable in KirraNVR, in its own section. Each channel of the
# other NVR becomes an ordinary KirraNVR camera (live grid, recording,
# retention, playback all reuse the existing machinery). A device QR /
# serial alone cannot stream video — the NVR must be reachable from
# KirraNAS (same LAN, VPN/Tailscale, or a forwarded RTSP port) with
# RTSP enabled; no vendor cloud/P2P bypass is attempted.
NVR_PROFILES = [
 {"id":"dahua","brand":"Dahua / Amcrest NVR",
  "main":"rtsp://{host}:554/cam/realmonitor?channel={ch}&subtype=0",
  "sub":"rtsp://{host}:554/cam/realmonitor?channel={ch}&subtype=1",
  "snapshot":"http://{host}/cgi-bin/snapshot.cgi?channel={ch}",
  "note":"Dahua/Amcrest: enable RTSP on the NVR; use its local admin/viewer user. The QR/serial identifies the box for the vendor app — KirraNVR still needs a reachable host (LAN, VPN/Tailscale, or forwarded RTSP 554)."},
 {"id":"hikvision","brand":"Hikvision NVR",
  "main":"rtsp://{host}:554/Streaming/Channels/{ch}01",
  "sub":"rtsp://{host}:554/Streaming/Channels/{ch}02",
  "snapshot":"http://{host}/ISAPI/Streaming/channels/{ch}01/picture",
  "note":"Hikvision: enable RTSP/ONVIF on the NVR; channel 1 main is …/101, sub is …/102."},
 {"id":"reolink","brand":"Reolink NVR",
  "main":"rtsp://{host}:554/h264Preview_{ch:02d}_main",
  "sub":"rtsp://{host}:554/h264Preview_{ch:02d}_sub",
  "snapshot":"",
  "note":"Reolink: enable RTSP in the NVR network/port settings first."},
 {"id":"uniview","brand":"Uniview NVR",
  "main":"rtsp://{host}:554/unicast/c{ch}/s0/live",
  "sub":"rtsp://{host}:554/unicast/c{ch}/s1/live",
  "snapshot":"",
  "note":"Uniview channel streams: /unicast/c<channel>/s0/live (main), s1 (sub)."},
 {"id":"generic","brand":"Generic ONVIF / RTSP NVR",
  "main":"rtsp://{host}:554/stream{ch}",
  "sub":"rtsp://{host}:554/stream{ch}",
  "snapshot":"",
  "note":"Generic: if /stream<channel> fails, paste your NVR's channel URL pattern with {ch} for the channel number."},
]
def nvr_profile(pid):
    return next((p for p in NVR_PROFILES if p["id"]==pid), NVR_PROFILES[0])

def _nvr_url(template, host, port, channel):
    url = template.format(host=host, ch=channel)
    if port and int(port) != 554:
        url = url.replace(":554/", f":{int(port)}/", 1)
    return url

def validate_nvr(data):
    """Validate an other-brand NVR device dict -> (device, error)."""
    name = (data.get("name") or "").strip()[:60]
    host = (data.get("host") or "").strip()
    # Accept a pasted rtsp://host:port/... or http://host/ by extracting host.
    m = re.match(r"^[a-z]+://(?:[^@/]+@)?([^:/\s]+)(?::(\d+))?", host, re.I)
    if m:
        host = m.group(1)
        if m.group(2) and not data.get("port"): data = {**data, "port": m.group(2)}
    if not name: return None, "Give the NVR a name, e.g. Parents house"
    if not host or not re.fullmatch(r"[A-Za-z0-9._\-]+|\[[0-9A-Fa-f:]+\]", host):
        return None, ("Host must be the NVR's IP or DDNS name reachable from "
                      "KirraNAS (no spaces). A QR/serial alone cannot stream — "
                      "use LAN, VPN/Tailscale, or a forwarded RTSP port.")
    try: port = int(data.get("port") or 554)
    except (TypeError, ValueError): port = 554
    if not 1 <= port <= 65535: return None, "RTSP port must be 1-65535 (usually 554)"
    try: web_port = int(data.get("web_port") or 80)
    except (TypeError, ValueError): web_port = 80
    if not 1 <= web_port <= 65535: return None, "Web port must be 1-65535 (usually 80)"
    try: channels = int(data.get("channels") or 4)
    except (TypeError, ValueError): channels = 4
    if not 1 <= channels <= 64: return None, "Channels must be 1-64"
    prof = nvr_profile((data.get("brand_id") or "dahua").strip())
    template = (data.get("template") or "").strip()
    if template and ("{ch}" not in template or not template.startswith(("rtsp://","rtsps://"))):
        return None, "Custom channel URL must be rtsp://… with {ch} for the channel number"
    device = {"id": data.get("id") or secrets.token_hex(4), "name": name,
              "brand_id": prof["id"], "brand": prof["brand"], "host": host,
              "port": port, "web_port": web_port, "channels": channels,
              "username": (data.get("username") or "").strip(),
              "password": data.get("password") or "",
              # Serial from the device QR/label: stored only in the private
              # config (0600), shown masked, never published.
              "serial": (data.get("serial") or "").strip()[:64],
              "template": template}
    return device, None

def nvr_channel_camera(device, channel, record_mode="always",
                       retention_days=14, record_quality="original"):
    prof = nvr_profile(device["brand_id"])
    main_t = device.get("template") or prof["main"]
    snap = ""
    if prof["snapshot"]:
        snap = prof["snapshot"].format(host=device["host"], ch=channel)
        if device.get("web_port") and int(device["web_port"]) != 80:
            snap = snap.replace(f"http://{device['host']}/",
                                f"http://{device['host']}:{int(device['web_port'])}/", 1)
    return {"name": f"{device['name']} ch {channel}", "brand": device["brand"],
            "ip": device["host"], "username": device.get("username",""),
            "password": device.get("password",""),
            "main_rtsp": _nvr_url(main_t, device["host"], device["port"], channel),
            "sub_rtsp": _nvr_url(prof["sub"], device["host"], device["port"], channel),
            "snapshot_url": snap, "record_mode": record_mode,
            "retention_days": retention_days, "record_quality": record_quality,
            "source_nvr": device["id"], "nvr_name": device["name"],
            "channel": channel}

def public_nvr(device, cfg=None):
    cfg = cfg or load_config()
    chans = [c for c in cfg.get("cameras",[]) if c.get("source_nvr")==device["id"]]
    serial = device.get("serial","")
    return {"id": device["id"], "name": device["name"], "brand": device["brand"],
            "brand_id": device["brand_id"], "host": device["host"],
            "port": device["port"], "web_port": device.get("web_port",80),
            "channels": device["channels"], "username": device.get("username",""),
            "serial_masked": ("••••"+serial[-4:]) if len(serial) > 4 else ("••••" if serial else ""),
            "note": nvr_profile(device["brand_id"])["note"],
            "channel_cameras": [{"id": c["id"], "name": c["name"],
                                 "channel": c.get("channel"),
                                 "recording": c["id"] in RECORDERS and RECORDERS[c["id"]].poll() is None}
                                for c in sorted(chans, key=lambda c: c.get("channel") or 0)]}

def nvr_action(data):
    act = data.get("action","")
    if act == "test":
        device, err = validate_nvr(data)
        if err: return {"ok":False,"error":err}
        cam = nvr_channel_camera(device, 1)
        if not DEMO and not _tcp_open(device["host"], device["port"], 2.5):
            return {"ok":False,"error":(
                f"Cannot reach {device['host']}:{device['port']} from KirraNAS. "
                "The QR/serial alone cannot stream video — the NVR must be "
                "reachable here: same LAN, VPN/Tailscale to that house, or "
                "RTSP port 554 forwarded on its router (prefer VPN). "
                "Also enable RTSP on the NVR itself.")}
        r = test_stream(cam["main_rtsp"], cam["username"], cam["password"],
                        cam["sub_rtsp"], cam["snapshot_url"], cam["name"])
        if r.get("ok"):
            r["message"] = (f"✅ {device['name']} channel 1 works — "
                            f"{device['channels']} channel(s) will be added.")
        return r
    cfg = load_config()
    if act == "add":
        device, err = validate_nvr(data)
        if err: return {"ok":False,"error":err}
        if any(d["host"]==device["host"] and d["brand_id"]==device["brand_id"]
               for d in cfg.get("nvrs",[])):
            return {"ok":False,"error":"That NVR (same host + brand) is already added"}
        mode = data.get("record_mode","always")
        if mode not in ("always","schedule","off"): mode = "always"
        try: retention = max(1, min(365, int(data.get("retention_days",
                                                        cfg.get("retention_days",14)))))
        except (TypeError,ValueError): retention = 14
        existing = {c["main_rtsp"] for c in cfg["cameras"]}
        added = []
        for ch in range(1, device["channels"]+1):
            raw = nvr_channel_camera(device, ch, mode, retention,
                                     data.get("record_quality","original"))
            if raw["main_rtsp"] in existing: continue
            cam, err = validate_camera(raw)
            if err: return {"ok":False,"error":err}
            cfg["cameras"].append(cam); added.append(cam)
        cfg.setdefault("nvrs",[]).append(device); save_config(cfg)
        return {"ok":True,
                "message":(f"🗄️ {device['name']} ({device['brand']}) added — "
                           f"{len(added)} channel camera(s) now in Live, "
                           f"{'recording' if mode!='off' else 'view only (recording off)'}."),
                "nvr": public_nvr(device, cfg),
                "cameras": [public_camera(c) for c in added]}
    if act == "record_all":
        device = next((d for d in cfg.get("nvrs",[]) if d["id"]==data.get("id")), None)
        if not device: return {"ok":False,"error":"NVR not found"}
        mode = data.get("record_mode","always")
        if mode not in ("always","off"): mode = "always"
        n = 0
        for c in cfg["cameras"]:
            if c.get("source_nvr")==device["id"]:
                c["record_mode"] = mode; n += 1
                if mode=="off": stop_recording(c["id"])
        save_config(cfg)
        return {"ok":True,"message":f"{device['name']}: recording {'on' if mode=='always' else 'off'} for {n} channel(s)."}
    if act == "refresh":
        return refresh_nvr(data.get("id",""),
                           (data.get("apply_host") or "").strip())
    if act == "delete":
        device = next((d for d in cfg.get("nvrs",[]) if d["id"]==data.get("id")), None)
        if not device: return {"ok":False,"error":"NVR not found"}
        for c in [c for c in cfg["cameras"] if c.get("source_nvr")==device["id"]]:
            stop_recording(c["id"])
        cfg["cameras"] = [c for c in cfg["cameras"]
                          if c.get("source_nvr")!=device["id"]]
        cfg["nvrs"] = [d for d in cfg.get("nvrs",[]) if d["id"]!=device["id"]]
        save_config(cfg)
        return {"ok":True,"message":f"{device['name']} removed (recordings kept)"}
    return {"ok":False,"error":"Unknown action"}

def suggest(found):
    """Rank adding suggestions for a discovered device dict.

    found: {ip, hostname, ports:[], banner, title, onvif:{scopes, xaddrs},
            mdns:[services]} -> list of suggestion dicts, best first.
    """
    ip = found.get("ip","")
    hay = " ".join(str(found.get(k,"")) for k in
                   ("hostname","banner","title","server")).lower()
    scopes = " ".join(found.get("onvif",{}).get("scopes",[])).lower()
    hay += " " + scopes
    ports = set(found.get("ports",[]))
    out = []
    brand = profile_for(hay)
    candidates = []
    if brand: candidates.append((brand, brand["confidence"]+5, "brand identified"))
    if found.get("onvif"):
        candidates.append((PROFILES[0], 88, "ONVIF WS-Discovery reply"))
    if 37777 in ports:
        candidates.append((PROFILES[2], 82, "port 37777 open (Dahua-style)"))
    if 8000 in ports:
        candidates.append((PROFILES[1], 80, "port 8000 open (Hikvision-style)"))
    if 2020 in ports or 8800 in ports:
        candidates.append((PROFILES[5], 80, "ONVIF/Tapo ports 2020/8800 open (Tapo-style)"))
    rtsp_port = found.get("rtsp_port") or next((x for x in RTSP_PORTS if x in ports), None)
    if rtsp_port:
        candidates.append((PROFILES[-1], 65, f"RTSP port {rtsp_port} open"))
    seen = set()
    for prof, conf, why in sorted(candidates, key=lambda c:-c[1]):
        if prof["brand"] in seen: continue
        seen.add(prof["brand"])
        out.append({"brand": prof["brand"], "confidence": min(conf,99), "why": why,
                    "name_suggestion": found.get("name") or
                        f"{prof['brand'].split(' ')[0]} {ip.rsplit('.',1)[-1]}",
                    "ip": ip,
                    "main_rtsp": rtsp_url(prof["main"], ip).replace(":554/", f":{rtsp_port}/") if rtsp_port and rtsp_port != 554 else rtsp_url(prof["main"], ip),
                    "sub_rtsp": rtsp_url(prof["sub"], ip).replace(":554/", f":{rtsp_port}/") if rtsp_port and rtsp_port != 554 else rtsp_url(prof["sub"], ip),
                    "snapshot_url": prof["snapshot"].format(host=ip, ch=1) if prof["snapshot"] else "",
                    "note": prof["note"],
                    "needs_credentials": True})
    return out

# ---------------------------------------------------------------- discovery
def parse_ws_discovery(xml_text, src_ip=""):
    """Parse one WS-Discovery ProbeMatch into a device dict (or None)."""
    if "ProbeMatch" not in xml_text and "ProbeMatches" not in xml_text:
        return None
    def grab(tag):
        m = re.search(rf"<[^>]*{tag}[^>]*>([^<]+)</", xml_text)
        return m.group(1).strip() if m else ""
    xaddrs = grab("XAddrs").split()
    scopes = grab("Scopes").split()
    ip = src_ip
    if xaddrs:
        m = re.search(r"https?://([^:/]+)", xaddrs[0])
        if m: ip = m.group(1)
    name = ""; hardware = ""
    for s in scopes:
        if "/name/" in s: name = unquote(s.rsplit("/name/",1)[1]).replace("_"," ")
        if "hardware/" in s:
            hardware = unquote(s.rsplit("hardware/",1)[1]).replace("_"," ")
            if not name: name = hardware
    # EndpointReference Address (urn:uuid:...) is stable per camera even
    # when its IP changes — a strong identity for IP-change recovery.
    endpoint = grab("Address")
    uuid = endpoint.rsplit("uuid:",1)[1].strip().lower() if "uuid:" in endpoint else ""
    return {"ip": ip, "source": "onvif", "ports": [80,554], "name": name,
            "onvif": {"xaddrs": xaddrs, "scopes": scopes, "uuid": uuid,
                      "hardware": hardware}}

WS_PROBE = """<?xml version="1.0" encoding="UTF-8"?>
<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope"
 xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing"
 xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"
 xmlns:dn="http://www.onvif.org/ver10/network/wsdl">
<e:Header><w:MessageID>uuid:{mid}</w:MessageID>
<w:To e:mustUnderstand="true">urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>
<w:Action e:mustUnderstand="true">http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action></e:Header>
<e:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></e:Body></e:Envelope>"""

def discover_onvif(timeout=3.0):
    found = {}
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.settimeout(timeout)
        probe = WS_PROBE.format(mid=secrets.token_hex(16)).encode()
        sock.sendto(probe, ("239.255.255.250", 3702))
        end = time.time() + timeout
        while time.time() < end:
            try:
                data, addr = sock.recvfrom(65535)
            except socket.timeout:
                break
            dev = parse_ws_discovery(data.decode("utf-8","ignore"), addr[0])
            if dev and dev["ip"]: found[dev["ip"]] = dev
        sock.close()
    except OSError:
        pass
    return list(found.values())

def discover_mdns(timeout=2.5):
    """Best-effort mDNS browse via avahi-browse if present."""
    out = []
    exe = shutil.which("avahi-browse")
    if not exe: return out
    try:
        r = subprocess.run([exe,"-rtp","_rtsp._tcp"],capture_output=True,text=True,timeout=timeout+2)
        r2 = subprocess.run([exe,"-rtp","_onvif._tcp"],capture_output=True,text=True,timeout=timeout+2)
        for line in (r.stdout+r2.stdout).splitlines():
            parts = line.split(";")
            if len(parts) >= 8 and parts[0] == "=":
                out.append({"ip": parts[7], "source":"mdns", "name": parts[3],
                            "hostname": parts[6], "ports":[int(parts[8]) if parts[8].isdigit() else 554]})
    except (OSError, subprocess.TimeoutExpired):
        pass
    return out

def _tcp_open(ip, port, timeout=1.2):
    # Cross-VLAN cameras can be slow to answer; retry key ports once.
    for attempt in range(2 if port in (554,2020,8800) else 1):
        try:
            with socket.create_connection((ip,port),timeout=timeout):
                return True
        except OSError:
            pass
    return False

def _http_banner(ip, port):
    try:
        req = urllib.request.Request(f"http://{ip}:{port}/", headers={"User-Agent":"KirraNVR"})
        with urllib.request.urlopen(req, timeout=1.2) as resp:
            body = resp.read(4096).decode("utf-8","ignore")
            title = re.search(r"<title>([^<]+)</title>", body, re.I)
            return {"server": resp.headers.get("Server",""),
                    "title": title.group(1).strip() if title else "",
                    "banner": body[:200]}
    except Exception:
        return {}

def _rtsp_options(ip, port=554):
    try:
        with socket.create_connection((ip,port),timeout=2.5) as s:
            s.sendall(f"OPTIONS rtsp://{ip}:{port}/stream1 RTSP/1.0\r\nCSeq: 1\r\nUser-Agent: KirraNVR\r\n\r\n".encode())
            data = s.recv(1024).decode("utf-8","ignore")
            return "RTSP" in data, data.splitlines()[0] if data else ""
    except OSError:
        return False, ""

def parse_cidrs(text):
    """Accept one/many subnets: comma/space/semicolon separated, bare IP
    (=/32) or 192.168.22 (=192.168.22.0/24). Returns (cidrs, error)."""
    if isinstance(text, (list, tuple)): text = ",".join(str(x) for x in text)
    parts = [x.strip() for x in re.split(r"[,;\s]+", str(text or "")) if x.strip()]
    out, total = [], 0
    for part in parts:
        cand = part
        if "/" not in cand:
            octets = cand.split(".")
            if len(octets) == 3 and all(o.isdigit() for o in octets): cand += ".0/24"
            elif len(octets) == 4 and all(o.isdigit() for o in octets): cand += "/32"
        try: net = ipaddress.ip_network(cand, strict=False)
        except ValueError: return [], f"Invalid network '{part}' — use e.g. 192.168.22.0/24"
        if net.num_addresses > 1024:
            return [], f"Network {part} too large — scan /22 or smaller (max 1024 addresses)"
        total += net.num_addresses
        if total > 2048: return [], "Too many addresses — max 2048 per scan"
        if str(net) not in out: out.append(str(net))
    return out, ""

def scan_subnet(cidr, max_hosts=1024):
    try:
        net = ipaddress.ip_network(cidr, strict=False)
    except ValueError:
        return {"ok":False,"error":f"Invalid network {cidr}"}
    hosts = [str(h) for h in net.hosts()][:max_hosts]
    def check(ip):
        ports = [p for p in CAMERA_PORTS if _tcp_open(ip,p)]
        if not ports: return None
        rtsp_hits = [(p,)+_rtsp_options(ip,p) for p in RTSP_PORTS if p in ports]
        rtsp_ok = [h for h in rtsp_hits if h[1]]
        known = {37777,34567,8000,8899,6036,2020,7447,8800} & set(ports)
        if 443 in ports and 2020 in ports: known.add(2020)  # Tapo-style
        if not rtsp_ok and not known: return None
        dev = {"ip":ip,"source":"scan","ports":ports,"name":""}
        for p in (80,8080,88):
            if p in ports:
                dev.update(_http_banner(ip,p)); break
        dev["rtsp_responds"] = bool(rtsp_ok)
        dev["rtsp_port"] = rtsp_ok[0][0] if rtsp_ok else next((p for p in RTSP_PORTS if p in ports), 554)
        dev["rtsp_banner"] = rtsp_ok[0][2] if rtsp_ok else ""
        try: dev["hostname"] = socket.gethostbyaddr(ip)[0]
        except OSError: dev["hostname"] = ""
        return dev
    with ThreadPoolExecutor(max_workers=48) as ex:
        results = [r for r in ex.map(check, hosts) if r]
    return {"ok":True,"devices":results}

def lan_cidr():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8",80)); ip = s.getsockname()[0]; s.close()
        return str(ipaddress.ip_network(ip+"/24", strict=False))
    except OSError:
        return "192.168.1.0/24"

DEMO_DEVICES = [
 {"ip":"192.168.11.141","source":"onvif","ports":[80,554,8000],"name":"Front Door",
  "hostname":"hikvision-cam","title":"Hikvision Web",
  "onvif":{"xaddrs":["http://192.168.11.141/onvif/device_service"],
           "scopes":["onvif://www.onvif.org/name/Front_Door",
                     "onvif://www.onvif.org/hardware/Hikvision_DS-2CD"]}},
 {"ip":"192.168.11.142","source":"scan","ports":[554,80],"name":"",
  "hostname":"reolink-rlc","title":"Reolink","rtsp_responds":True},
 {"ip":"192.168.11.143","source":"mdns","ports":[554,2020],"name":"Tapo C210",
  "hostname":"tapo-cam.local","title":""},
]

def discover(cidr=None):
    cidrs, err = parse_cidrs(cidr)
    if err: return {"ok":False,"error":err,"devices":[]}
    if not cidrs: cidrs = [lan_cidr()]
    if DEMO:
        devices = [dict(d) for d in DEMO_DEVICES]
    else:
        merged = {}
        for dev in discover_onvif() + discover_mdns():
            merged.setdefault(dev["ip"], dev).update({k:v for k,v in dev.items() if v})
        scanned = []
        for one in cidrs:
            scanned += scan_subnet(one).get("devices",[])
        for dev in scanned:
            if dev["ip"] in merged:
                merged[dev["ip"]].update({k:v for k,v in dev.items() if v})
                merged[dev["ip"]]["source"] += "+scan"
            else:
                merged[dev["ip"]] = dev
        devices = list(merged.values())
    if not DEMO:
        def _enrich(d):
            onvif = d.get("onvif") or {}
            ident = {"manufacturer":"", "model": onvif.get("hardware",""),
                     "serial":"", "firmware":"", "hardware_id":"",
                     "mac": arp_mac(d["ip"]), "onvif_uuid": onvif.get("uuid","")}
            if onvif.get("xaddrs"):
                info = onvif_device_info(d["ip"], xaddrs=onvif["xaddrs"], timeout=1.5)
                if info:
                    for k in ("manufacturer","model","serial","firmware","hardware_id"):
                        if info.get(k): ident[k] = info[k]
            d["identity"] = ident
        with ThreadPoolExecutor(max_workers=8) as ex:
            list(ex.map(_enrich, devices))
    for d in devices:
        d["suggestions"] = suggest(d)
    return {"ok":True,"cidr":", ".join(cidrs),"cidrs":cidrs,"devices":devices,
            "message":f"Scanned {', '.join(cidrs)} — found {len(devices)} possible camera(s). Pick a suggestion to add in one click."}

# ------------------------------------------------- camera identity / refresh
# Rasel 25 Dec 2026: live view needs a refresh button; if a camera loses
# connection or its IP changes, scan, recognise the SAME camera, apply
# the new IP and bring it back online. Identity comes from ONVIF
# GetDeviceInformation (manufacturer/model/serial/firmware/hardware id),
# the WS-Discovery endpoint UUID, and the MAC address (ARP table).
# Auto-apply only on a unique STRONG match (serial, MAC or ONVIF UUID);
# make/model alone is never enough — several identical cameras would
# otherwise steal each other's recordings. Without a stored strong
# identity the user confirms the candidate first (then identity is
# stored, so the next IP change is automatic).
IDENTITY_KEYS = ("manufacturer","model","serial","firmware","hardware_id",
                 "mac","onvif_uuid")
def parse_device_information(xml_text):
    """Parse ONVIF GetDeviceInformation response (any namespace prefix)."""
    if not xml_text or "GetDeviceInformationResponse" not in xml_text:
        return None
    def grab(tag):
        m = re.search(rf"<[^>]*{tag}[^>]*>([^<]*)</", xml_text)
        return html.unescape(m.group(1)).strip() if m else ""
    info = {"manufacturer": grab("Manufacturer"), "model": grab("Model"),
            "firmware": grab("FirmwareVersion"), "serial": grab("SerialNumber"),
            "hardware_id": grab("HardwareId")}
    return info if any(info.values()) else None

def _ws_security(username, password):
    if not username: return ""
    nonce = secrets.token_bytes(16)
    created = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    digest = base64.b64encode(hashlib.sha1(
        nonce + created.encode() + (password or "").encode()).digest()).decode()
    return ("<Security xmlns=\"http://docs.oasis-open.org/wss/2004/01/"
      "oasis-200401-wss-wssecurity-secext-1.0.xsd\"><UsernameToken>"
      f"<Username>{html.escape(username)}</Username>"
      "<Password Type=\"http://docs.oasis-open.org/wss/2004/01/"
      "oasis-200401-wss-username-token-profile-1.0#PasswordDigest\">"
      f"{digest}</Password>"
      "<Nonce EncodingType=\"http://docs.oasis-open.org/wss/2004/01/"
      "oasis-200401-wss-soap-message-security-1.0#Base64Binary\">"
      f"{base64.b64encode(nonce).decode()}</Nonce>"
      f"<Created xmlns=\"http://docs.oasis-open.org/wss/2004/01/"
      f"oasis-200401-wss-wssecurity-utility-1.0.xsd\">{created}</Created>"
      "</UsernameToken></Security>")

def onvif_device_info(ip, username="", password="", xaddrs=None, timeout=2.5):
    """Ask a camera who it is via ONVIF. Returns identity dict or None.
    Tries the discovered service address first, then common ONVIF ports
    (80, Tapo 2020, 8899, 8080); with WS-Security digest when we have
    credentials, plain otherwise (many cameras answer unauthenticated)."""
    urls = list(xaddrs or [])
    for port in (80, 2020, 8899, 8080):
        u = f"http://{ip}:{port}/onvif/device_service" if port != 80 \
            else f"http://{ip}/onvif/device_service"
        if u not in urls: urls.append(u)
    body_tpl = ('<?xml version="1.0" encoding="UTF-8"?>'
      '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">'
      '<s:Header>{sec}</s:Header><s:Body>'
      '<GetDeviceInformation xmlns="http://www.onvif.org/ver10/device/wsdl"/>'
      '</s:Body></s:Envelope>')
    for url in urls:
        hostport = urlparse(url)
        if hostport.hostname != ip: continue
        if not _tcp_open(ip, hostport.port or 80, timeout=0.8): continue
        for sec in ([_ws_security(username, password), ""] if username else [""]):
            try:
                req = urllib.request.Request(url, data=body_tpl.format(sec=sec).encode(),
                    headers={"Content-Type": "application/soap+xml; charset=utf-8"})
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    info = parse_device_information(
                        resp.read(65536).decode("utf-8", "ignore"))
                if info:
                    info["onvif_url"] = url; return info
            except Exception:
                continue
    return None

def arp_mac(ip):
    """MAC for a LAN IP from the ARP/neighbour table (nudges ARP first)."""
    try:
        u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        u.sendto(b"\x00", (ip, 9)); u.close(); time.sleep(0.15)
    except OSError: pass
    mac = ""
    try:
        for line in Path("/proc/net/arp").read_text().splitlines()[1:]:
            f = line.split()
            if len(f) >= 4 and f[0] == ip: mac = f[3].lower()
    except OSError: pass
    if not mac or mac == "00:00:00:00:00:00":
        try:
            r = subprocess.run(["ip","neigh","show",ip], capture_output=True,
                               text=True, timeout=3)
            m = re.search(r"lladdr ([0-9a-f:]{17})", r.stdout or "")
            mac = m.group(1).lower() if m else ""
        except Exception: mac = ""
    return "" if mac == "00:00:00:00:00:00" else mac

def camera_ip(cam):
    if cam.get("ip"): return cam["ip"]
    m = re.search(r"://(?:[^@/]+@)?([^:/]+)", cam.get("main_rtsp",""))
    return m.group(1) if m else ""

def fetch_identity(ip, username="", password="", xaddrs=None, uuid="", hardware=""):
    info = onvif_device_info(ip, username, password, xaddrs) or {}
    ident = {k: info.get(k,"") for k in IDENTITY_KEYS}
    ident["mac"] = arp_mac(ip)
    ident["onvif_uuid"] = (uuid or "").lower()
    if not ident["model"] and hardware: ident["model"] = hardware
    ident["source"] = "onvif" if info else ("arp" if ident["mac"] else "")
    ident["checked_at"] = time.strftime("%Y-%m-%d %H:%M")
    return ident

def identity_match(stored, found):
    """(strong, score, reasons). Strong = serial/MAC/ONVIF-UUID equal."""
    stored, found = stored or {}, found or {}
    reasons, score = [], 0
    for key, label in (("serial","serial number"),("mac","MAC address"),
                       ("onvif_uuid","ONVIF UUID")):
        a, b = str(stored.get(key,"")).strip().lower(), str(found.get(key,"")).strip().lower()
        if a and b and a == b:
            reasons.append(label); score += 100
    for key in ("manufacturer","model"):
        a, b = str(stored.get(key,"")).strip().lower(), str(found.get(key,"")).strip().lower()
        if a and b and (a in b or b in a): score += 20; reasons.append(key)
    return score >= 100, score, reasons

def replace_url_host(url, old, new):
    if not url or not old or old == new: return url
    return re.sub(r"(://(?:[^@/]+@)?)" + re.escape(old) + r"(?=[:/]|$)",
                  r"\g<1>" + new, url, count=1)

def probe_camera(cam, ip=None):
    """Online? RTSP answer or ONVIF identity at the camera's IP."""
    ip = ip or camera_ip(cam)
    if not ip: return {"online": False, "ip": ip, "identity": None}
    port_m = re.search(r"://(?:[^@/]+@)?[^:/]+:(\d+)", cam.get("main_rtsp",""))
    rtsp_port = int(port_m.group(1)) if port_m else 554
    rtsp_ok, _ = _rtsp_options(ip, rtsp_port) if _tcp_open(ip, rtsp_port, 1.0) else (False,"")
    # Never echo the stored UUID back as "found" — identity must come
    # from the device actually answering at this IP (DHCP impostor check).
    ident = fetch_identity(ip, cam.get("username",""), cam.get("password",""))
    return {"online": bool(rtsp_ok or ident.get("serial") or ident.get("model")),
            "rtsp": rtsp_ok, "ip": ip, "identity": ident}

def _apply_new_ip(cfg, cam, new_ip, ident):
    old = camera_ip(cam)
    for key in ("main_rtsp","sub_rtsp","snapshot_url"):
        cam[key] = replace_url_host(cam.get(key,""), old, new_ip)
    cam["ip"] = new_ip
    merged = dict(cam.get("identity") or {})
    for k, v in (ident or {}).items():
        if v: merged[k] = v
    cam["identity"] = merged
    save_config(cfg)
    was = cam["id"] in RECORDERS and RECORDERS[cam["id"]].poll() is None
    note = ""
    if was and not DEMO:
        stop_recording(cam["id"])
        r = start_recording(cam, cfg, force=True)
        note = " Recording restarted." if r.get("ok") else " ⚠️ " + r.get("error","recording restart failed")
    return old, note

def refresh_camera(cam_id, apply_ip=""):
    """Refresh one camera: probe current IP; if lost (or a different
    camera now sits on the old IP), scan for the same identity and
    apply the new IP. apply_ip = user-confirmed candidate."""
    cfg = load_config()
    cam = next((c for c in cfg["cameras"] if c["id"] == cam_id), None)
    if not cam: return {"ok": False, "error": "Camera not found"}
    if DEMO:
        return {"ok": True, "online": True, "ip": camera_ip(cam),
                "message": f"✅ {cam['name']} is online at {camera_ip(cam)} (demo)",
                "camera": public_camera(cam)}
    old_ip = camera_ip(cam)
    if cam.get("source_nvr"):
        # Channel of another brand's NVR (often remote/DDNS): probe only,
        # never scan the LAN or rewrite its host.
        probe = probe_camera(cam)
        if probe["online"]:
            return {"ok": True, "online": True, "ip": old_ip,
                    "message": f"✅ {cam['name']} is online via {cam.get('nvr_name','its NVR')} ({old_ip})",
                    "camera": public_camera(cam)}
        return {"ok": False, "online": False,
                "error": (f"⚠️ {cam['name']} not answering via {cam.get('nvr_name','its NVR')} "
                          f"at {old_ip}. Check that NVR is on, RTSP is enabled, and "
                          "the VPN/port-forward to that house is up.")}
    if apply_ip:
        probe = probe_camera(cam, apply_ip)
        if not probe["online"]:
            return {"ok": False, "error": f"No camera answering at {apply_ip} — scan again."}
        old, note = _apply_new_ip(cfg, cam, apply_ip, probe["identity"])
        return {"ok": True, "online": True, "ip": apply_ip, "moved_from": old,
                "message": f"✅ {cam['name']} moved {old} → {apply_ip} and is back online.{note}",
                "camera": public_camera(cam)}
    probe = probe_camera(cam)
    stored = cam.get("identity") or {}
    found_here = probe["identity"] or {}
    # A different camera may have taken the old IP (DHCP reuse).
    impostor = bool(probe["online"] and any(
        stored.get(k) and found_here.get(k)
        and str(stored[k]).lower() != str(found_here[k]).lower()
        for k in ("serial","mac","onvif_uuid")))
    if probe["online"] and not impostor:
        merged = dict(stored)
        for k, v in found_here.items():
            if v: merged[k] = v
        cam["identity"] = merged; cam["ip"] = old_ip; save_config(cfg)
        who = " ".join(x for x in (merged.get("manufacturer"), merged.get("model")) if x)
        return {"ok": True, "online": True, "ip": old_ip,
                "message": f"✅ {cam['name']} is online at {old_ip}" + (f" ({who})" if who else ""),
                "camera": public_camera(cam)}
    # Lost: scan. Stage 1 ONVIF/mDNS (UUID identity, fast), stage 2 the
    # camera's old network + this LAN (serial/MAC identity).
    used = {camera_ip(c) for c in cfg["cameras"] if c["id"] != cam_id}
    candidates = {}
    def consider(dev):
        ip = dev.get("ip","")
        if not ip or ip == old_ip or ip in used or ip in candidates: return
        onvif = dev.get("onvif") or {}
        ident = fetch_identity(ip, cam.get("username",""), cam.get("password",""),
                               xaddrs=onvif.get("xaddrs"), uuid=onvif.get("uuid",""),
                               hardware=onvif.get("hardware",""))
        strong, score, reasons = identity_match(stored, ident)
        candidates[ip] = {"ip": ip, "identity": ident, "strong": strong,
                          "score": score, "reasons": reasons,
                          "name": dev.get("name","")}
    for dev in discover_onvif() + discover_mdns():
        consider(dev)
    if not any(c["strong"] for c in candidates.values()):
        cidrs = []
        for base in (old_ip, lan_cidr().split("/")[0]):
            try:
                net = str(ipaddress.ip_network(base + "/24", strict=False))
                if net not in cidrs: cidrs.append(net)
            except ValueError: pass
        extra, _err = parse_cidrs(cfg.get("scan_networks") or "")
        for net in extra:
            if net not in cidrs: cidrs.append(net)
        for net in cidrs:
            for dev in scan_subnet(net).get("devices", []):
                consider(dev)
    strong = [c for c in candidates.values() if c["strong"]]
    if len(strong) == 1:
        hit = strong[0]
        old, note = _apply_new_ip(cfg, cam, hit["ip"], hit["identity"])
        return {"ok": True, "online": True, "ip": hit["ip"], "moved_from": old,
                "message": (f"✅ {cam['name']} found at new IP {hit['ip']} "
                            f"(matched by {' + '.join(hit['reasons'])}) — "
                            f"updated from {old} and back online.{note}"),
                "camera": public_camera(cam)}
    if len(strong) > 1:
        return {"ok": False, "online": False,
                "error": "More than one camera matches this identity — not guessing. "
                         "Check for a duplicate/cloned camera, then refresh again.",
                "candidates": [_public_candidate(c) for c in strong]}
    # No strong identity stored/matched: offer likely candidates for the
    # user to confirm (same make/model first), never auto-apply.
    likely = sorted(candidates.values(), key=lambda c: -c["score"])
    likely = [c for c in likely if c["identity"].get("serial") or c["identity"].get("model")
              or c["score"] > 0][:6]
    why = ("a different camera is now on the old IP" if impostor
           else f"no answer at {old_ip}")
    if likely:
        return {"ok": False, "online": False, "needs_confirmation": True,
                "error": (f"⚠️ {cam['name']} lost ({why}). Found {len(likely)} possible "
                          "camera(s) — confirm which one is it and KirraNVR will "
                          "remember its serial/MAC so next time is automatic."),
                "candidates": [_public_candidate(c) for c in likely]}
    return {"ok": False, "online": False,
            "error": (f"⚠️ {cam['name']} lost ({why}) and no matching camera was found "
                      "on the scanned networks. Check power/cable/Wi-Fi, or add its "
                      "new network under Add camera and refresh again.")}

def _public_candidate(c):
    ident = c["identity"]
    return {"ip": c["ip"], "manufacturer": ident.get("manufacturer",""),
            "model": ident.get("model",""), "serial": ident.get("serial",""),
            "mac": ident.get("mac",""), "reasons": c["reasons"]}

def refresh_cameras(data):
    if data.get("id"):
        return refresh_camera(data["id"], (data.get("apply_ip") or "").strip())
    cfg = load_config(); results = []
    for cam in cfg["cameras"]:
        results.append({"id": cam["id"], "name": cam["name"],
                        **refresh_camera(cam["id"])})
    online = sum(1 for r in results if r.get("online"))
    return {"ok": True, "results": results,
            "message": f"Refreshed {len(results)} camera(s): {online} online."}

def _nvr_stored_identity(device):
    ident = dict(device.get("identity") or {})
    if device.get("serial") and not ident.get("serial"):
        ident["serial"] = device["serial"]
    return ident

def _apply_nvr_host(cfg, device, new_host, ident):
    old = device["host"]
    device["host"] = new_host
    merged = dict(device.get("identity") or {})
    for k, v in (ident or {}).items():
        if v: merged[k] = v
    device["identity"] = merged
    restarted = 0
    for c in cfg["cameras"]:
        if c.get("source_nvr") != device["id"]: continue
        for key in ("main_rtsp","sub_rtsp","snapshot_url"):
            c[key] = replace_url_host(c.get(key,""), old, new_host)
        c["ip"] = new_host
        if c["id"] in RECORDERS and RECORDERS[c["id"]].poll() is None and not DEMO:
            stop_recording(c["id"])
            if start_recording(c, cfg, force=True).get("ok"): restarted += 1
    save_config(cfg)
    return old, restarted

def refresh_nvr(device_id, apply_host=""):
    """Other-brand NVR (Dahua etc.) DHCP recovery: probe its host; if it
    moved, scan its old network + LAN + scan networks and re-point the
    device and every channel camera. Auto-apply only on a unique strong
    identity match (serial/MAC/ONVIF UUID); otherwise candidates are
    offered for confirmation. A DDNS hostname needs no scan — DNS
    follows the box — so it is probe-only."""
    cfg = load_config()
    device = next((d for d in cfg.get("nvrs",[]) if d["id"]==device_id), None)
    if not device: return {"ok":False,"error":"NVR not found"}
    host = device["host"]
    if DEMO:
        return {"ok":True,"online":True,"host":host,
                "message":f"✅ {device['name']} is online at {host} (demo)"}
    stored = _nvr_stored_identity(device)
    def probe(h):
        tcp = _tcp_open(h, device["port"], 1.5)
        ident = fetch_identity(h, device.get("username",""),
                               device.get("password","")) if tcp else {}
        return tcp, ident
    if apply_host:
        tcp, ident = probe(apply_host)
        if not tcp:
            return {"ok":False,"error":f"No NVR answering on RTSP port "
                    f"{device['port']} at {apply_host} — scan again."}
        old, n = _apply_nvr_host(cfg, device, apply_host, ident)
        return {"ok":True,"online":True,"host":apply_host,"moved_from":old,
                "message":(f"✅ {device['name']} moved {old} → {apply_host}; "
                           f"all channel cameras updated"
                           + (f", {n} recorder(s) restarted." if n else ".")),
                "nvr": public_nvr(device, cfg)}
    tcp, ident = probe(host)
    impostor = bool(tcp and any(stored.get(k) and ident.get(k)
        and str(stored[k]).lower() != str(ident[k]).lower()
        for k in ("serial","mac","onvif_uuid")))
    if tcp and not impostor:
        merged = dict(device.get("identity") or {})
        for k, v in ident.items():
            if v: merged[k] = v
        device["identity"] = merged; save_config(cfg)
        return {"ok":True,"online":True,"host":host,
                "message":f"✅ {device['name']} is online at {host}:{device['port']}",
                "nvr": public_nvr(device, cfg)}
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return {"ok":False,"online":False,"error":(
            f"⚠️ {device['name']} not answering at {host}:{device['port']}. "
            "That is a hostname/DDNS name, so there is no IP to scan for — "
            "check the box is on, RTSP is enabled, and the VPN/DDNS/"
            "port-forward to that house is up.")}
    used = {camera_ip(c) for c in cfg["cameras"]
            if c.get("source_nvr") != device["id"]}
    used |= {d["host"] for d in cfg.get("nvrs",[]) if d["id"] != device["id"]}
    candidates = {}
    def consider(ip, onvif=None):
        if not ip or ip == host or ip in used or ip in candidates: return
        if not _tcp_open(ip, device["port"], 0.8): return
        onvif = onvif or {}
        ident = fetch_identity(ip, device.get("username",""),
                               device.get("password",""),
                               xaddrs=onvif.get("xaddrs"),
                               uuid=onvif.get("uuid",""),
                               hardware=onvif.get("hardware",""))
        strong, score, reasons = identity_match(stored, ident)
        candidates[ip] = {"ip":ip,"identity":ident,"strong":strong,
                          "score":score,"reasons":reasons}
    for dev in discover_onvif() + discover_mdns():
        consider(dev.get("ip",""), dev.get("onvif"))
    if not any(c["strong"] for c in candidates.values()):
        cidrs = []
        for base in (host, lan_cidr().split("/")[0]):
            try:
                net = str(ipaddress.ip_network(base + "/24", strict=False))
                if net not in cidrs: cidrs.append(net)
            except ValueError: pass
        extra, _err = parse_cidrs(cfg.get("scan_networks") or "")
        for net in extra:
            if net not in cidrs: cidrs.append(net)
        for net in cidrs:
            for dev in scan_subnet(net).get("devices", []):
                consider(dev.get("ip",""), dev.get("onvif"))
    strong = [c for c in candidates.values() if c["strong"]]
    if len(strong) == 1:
        hit = strong[0]
        old, n = _apply_nvr_host(cfg, device, hit["ip"], hit["identity"])
        return {"ok":True,"online":True,"host":hit["ip"],"moved_from":old,
                "message":(f"✅ {device['name']} found at new IP {hit['ip']} "
                           f"(matched by {' + '.join(hit['reasons'])}) — "
                           f"updated from {old}, all channels back online"
                           + (f", {n} recorder(s) restarted." if n else ".")),
                "nvr": public_nvr(device, cfg)}
    if len(strong) > 1:
        return {"ok":False,"online":False,
                "error":"More than one device matches this NVR's identity — "
                        "not guessing. Check for a duplicate/cloned box, "
                        "then refresh again.",
                "candidates":[_public_candidate(c) for c in strong]}
    likely = sorted(candidates.values(), key=lambda c: -c["score"])[:6]
    why = ("a different device is now on the old IP" if impostor
           else f"no answer at {host}")
    if likely:
        return {"ok":False,"online":False,"needs_confirmation":True,
                "error":(f"⚠️ {device['name']} lost ({why}). Found "
                         f"{len(likely)} possible device(s) answering on "
                         f"RTSP port {device['port']} — confirm which one "
                         "is it and KirraNVR will remember its serial/MAC "
                         "so next time is automatic."),
                "candidates":[_public_candidate(c) for c in likely]}
    return {"ok":False,"online":False,"error":(
        f"⚠️ {device['name']} lost ({why}) and no matching device was "
        "found on the scanned networks. Check power/cable and that RTSP "
        "is enabled; if it moved to another network, add that network "
        "under Add camera scan networks and refresh again. A DHCP "
        "reservation for the NVR on its router stops this happening.")}

# ---------------------------------------------------------------- recording quality
RECORD_QUALITIES = {
 "original": {"label":"Original copy (best quality)",
   "estimate":"~15–25 GB/day per 1080p camera",
   "help":"Camera stream copied as-is, no recompression, almost no CPU. Best evidence quality, biggest files. Default."},
 "h265": {"label":"H.265 compressed (save space)",
   "estimate":"~6–14 GB/day per camera",
   "help":"Re-encoded to H.265 at full resolution (CRF 28, max 1.5 Mbps). Much smaller, near-original detail. Uses NAS CPU; some older browsers/players cannot play H.265."},
 "web720": {"label":"Web 720p (smallest, plays everywhere)",
   "estimate":"~3–7 GB/day per camera",
   "help":"Re-encoded to 720p H.264 (CRF 26, max 0.8 Mbps) — web-embed quality, smallest files, plays in every browser. Less detail for faces/plates. Uses some NAS CPU."},
}
def record_quality(cam):
    q=(cam or {}).get("record_quality","original")
    return q if q in RECORD_QUALITIES else "original"
def quality_info(cam):
    q=record_quality(cam); return {"id":q, **RECORD_QUALITIES[q]}

# ---------------------------------------------------------------- config
_DEMO_CFG = None
def _env_oidc():
    return {"issuer":os.environ.get("KIRRANVR_OIDC_ISSUER",""),
            "client_id":os.environ.get("KIRRANVR_OIDC_CLIENT_ID",""),
            "client_secret":os.environ.get("KIRRANVR_OIDC_CLIENT_SECRET",""),
            "ca_file":os.environ.get("KIRRANVR_OIDC_CA_FILE","")}

def load_config():
    if DEMO and _DEMO_CFG is not None:
        return json.loads(json.dumps(_DEMO_CFG))
    cfg=None
    if CONFIG_PATH.exists():
        try: cfg=json.loads(CONFIG_PATH.read_text())
        except Exception: cfg=None
    if not isinstance(cfg,dict):
        cfg={"cameras":[], "nvrs":[], "storage_path":"/srv/kirranvr", "retention_days":14,
             "alerts":{"webhook":"","email":"","on_motion":True,"on_offline":True},
             "oidc":{}, "users":{}, "setup_done":False}
    # KirraNAS-managed OIDC settings come from the environment and must
    # ALWAYS win over the copy persisted in config.json. Rasel 25 Dec
    # 2026: NAS IP changed .174 -> .12, KirraNAS repaired the compose
    # env and recreated the container, but config.json still held the
    # old issuer, so "Continue with KirraNAS" bounced to the dead old
    # address forever. Env is the source of truth when set.
    oidc=dict(cfg.get("oidc") or {})
    for k,v in _env_oidc().items():
        if v: oidc[k]=v
    oidc.setdefault("client_id","kirranas-kirranvr")
    cfg["oidc"]=oidc
    if not isinstance(cfg.get("users"),dict): cfg["users"]={}
    if not isinstance(cfg.get("sso_users"),dict): cfg["sso_users"]={}
    cfg.setdefault("setup_done",False)
    cfg.setdefault("cameras",[])
    if not isinstance(cfg.get("nvrs"),list): cfg["nvrs"]=[]
    if not isinstance(cfg.get("agent_tokens"),list): cfg["agent_tokens"]=[]
    if not isinstance(cfg.get("agent_pairing"),list): cfg["agent_pairing"]=[]
    if not isinstance(cfg.get("audit"),list): cfg["audit"]=[]
    return cfg

def audit_log(cfg, action, detail=None):
    """Capped audit trail. Callers pass field NAMES only — never
    credential/token values."""
    entry={"time":time.strftime("%Y-%m-%d %H:%M:%S"),"action":action}
    if detail: entry.update(detail)
    cfg.setdefault("audit",[]).append(entry)
    cfg["audit"]=cfg["audit"][-200:]
    return entry

# ---------------------------------------------------------- first-run setup
# Rasel 25 Dec 2026: someone who does not use KirraNAS login must be able
# to create their own KirraNVR user from the login screen / right after
# installation — an app setup wizard, not a hidden config edit.
# Choices: Continue with KirraNAS (SSO, when configured — skips wizard),
# create a KirraNVR admin account (own login, pbkdf2-hashed), or sign in
# with a Linux account (PAM). Security: creating the first own admin
# without signing in is only allowed on a fresh install (no cameras, no
# users, setup not done); on an existing install you must first sign in
# with KirraNAS/Linux, so a stranger on the LAN cannot claim admin.
def hash_password(pw, salt=None):
    salt=salt or secrets.token_hex(16)
    digest=hashlib.pbkdf2_hmac("sha256",pw.encode(),bytes.fromhex(salt),200_000).hex()
    return {"salt":salt,"hash":digest}
def check_password(pw, rec):
    try: return hmac.compare_digest(hash_password(pw,rec["salt"])["hash"],rec["hash"])
    except Exception: return False
# --- Password health (Rasel, 30 Dec 2026; SOP: docs/MENU-NAVIGATION-SOP.md) ---
# Wherever a password is SET or CHANGED (setup wizard create admin,
# Settings -> Users create/reset password) the same
# rules apply: live local strength meter in the browser, very weak
# passwords blocked client + server with a plain reason, Fair warned but
# allowed. Checking is LOCAL ONLY: the password is never sent anywhere
# for checking, never logged and never stored in plaintext.
COMMON_PASSWORDS = frozenset("""password passwd passw0rd p@ssw0rd letmein welcome admin administrator root kirranas kirranvr kirra camera qwerty qwertyuiop asdfgh asdfghjkl zxcvbn 123456 1234567 12345678 123456789 1234567890 111111 123123 654321 abc123 abcdef abcdefgh iloveyou monkey dragon football baseball sunshine master shadow superman batman trustno1 starwars pokemon naruto lol123 qazwsx computer michelle jessica pepper freedom whatever nicole samantha charlie thomas jordan michael hunter ranger buster soccer hockey killer george crazy pepper123 ginger marlboro diamond golden silver copper bronze ironman avengers chelsea arsenal liverpool manchester australia sydney melbourne brisbane perth adelaide canberra tasmania aussie kangaroo changeme default secret secret123 nas123 server backup family home123 test123 demo123 guest user123 login123 pass123 p@ssword password1 password123 admin123 root123 welcome1 welcome123 hello123 flower purple orange banana apple123 summer winter autumn spring coffee chocolate cheese chicken monkey123 dragon123 shadow123 superman1 batman123 princess angel angels nicole1 jessica1 anthony justin andrew joshua daniel matthew aaaaaa aaaaaaaa abcabc qwe123 qweasd 1q2w3e 1q2w3e4r zxcvbnm asdf1234 qwer1234 iloveyou1 sunshine1 football1 baseball1 dragon1 monkey1 shadow1 master1 killer1 samsung iphone google microsoft windows linux ubuntu debian synology qnap truenas freenas openmediavault casaos unraid proxmox vmware citrix netgear tplink dlink""".split())
def _is_common_password(pw):
    low = (pw or "").casefold()
    table = str.maketrans({"@":"a","0":"o","$":"s","1":"i","!":"i","3":"e","7":"t"})
    # Strip the digit/symbol tail BEFORE leet too: W3lcome2026 must
    # reduce to welcome (leet first turns the year's 0 into o).
    core = re.sub(r"[\d\W_]+$", "", low)
    for cand in (low, low.translate(table), core, core.translate(table)):
        base = re.sub(r"[\d\W_]+$", "", cand)
        if cand in COMMON_PASSWORDS or (len(base) >= 4 and base in COMMON_PASSWORDS):
            return True
    return False
def _has_sequence(pw, run=4):
    low = (pw or "").casefold()
    for row in ("abcdefghijklmnopqrstuvwxyz", "0123456789",
                "qwertyuiop", "asdfghjkl", "zxcvbnm"):
        for i in range(len(row) - run + 1):
            seg = row[i:i+run]
            if seg in low or seg[::-1] in low:
                return True
    return False
def password_health(pw, username=""):
    """Local strength score 0-100 + label + plain issues. Mirror of the
    browser meter (kirraPwHealth in PASSWORD_HEALTH_JS) — keep in sync."""
    pw = pw or ""; user = (username or "").strip().casefold()
    if not pw:
        return {"score": 0, "label": "Weak", "issues": ["Enter a password."]}
    classes = sum(bool(re.search(pat, pw)) for pat in
                  (r"[a-z]", r"[A-Z]", r"\d", r"[^A-Za-z0-9]"))
    score = min(50.0, len(pw) * 2.5) + 10 * classes
    if len(pw) >= 14 and " " in pw: score += 5  # passphrase
    issues = []
    if len(pw) < 8: issues.append("Too short — at least 8 characters (14+ recommended).")
    elif len(pw) < 14: issues.append("Longer is stronger — 14+ characters recommended.")
    if classes < 3 and len(pw) < 14:
        issues.append("Mix character types (lowercase, UPPERCASE, numbers, symbols) "
                      "or use a longer passphrase.")
    common = _is_common_password(pw)
    if common:
        score -= 60; issues.append("This is a common/weak password attackers try first.")
    if user and pw.casefold() == user:
        score -= 60; issues.append("Password must not be the same as the username.")
    elif user and len(user) >= 3 and user in pw.casefold():
        score -= 25; issues.append("Avoid using the username inside the password.")
    if len(set(pw)) == 1:
        score -= 60; issues.append("All the same character is not a password.")
    elif re.search(r"(.)\1{2,}", pw) or re.match(r"^(.{2,4})\1+$", pw):
        score -= 15; issues.append("Avoid repeated characters or patterns.")
    if _has_sequence(pw):
        score -= 20; issues.append("Avoid sequences like abcd, 1234 or qwerty.")
    if common or (user and pw.casefold() == user) or len(set(pw)) == 1:
        score = min(score, 20)
    if len(pw) < 8: score = min(score, 30)
    score = max(0, min(100, int(score + 0.5)))  # Math.round parity
    label = ("Weak" if score < 35 else "Fair" if score < 55
             else "Strong" if score < 75 else "Excellent")
    return {"score": score, "label": label, "issues": issues}
def _password_error(pw, required=False, username=""):
    """Plain reason a new password is blocked, or None (Fair+ allowed)."""
    if not pw:
        return "Password required." if required else None
    if any(c in pw for c in "\n\r\0"):
        return "Password must not contain line breaks."
    if username and pw.casefold() == username.strip().casefold():
        return "Password must not be the same as the username."
    if len(pw) < 8:
        return ("Password must be at least 8 characters "
                "(a long passphrase of 14+ is recommended)")
    if len(set(pw)) == 1:
        return "Password is all the same character — choose a longer passphrase instead"
    if _is_common_password(pw):
        return ("Password is a common/weak password attackers try first — "
                "choose a unique passphrase (14+ characters recommended)")
    health = password_health(pw, username)
    if health["label"] == "Weak":
        why = health["issues"][0] if health["issues"] else "too easy to guess"
        return f"Password is too weak: {why}"
    return None
PASSWORD_HEALTH_JS = r"""
/* Password health standard (Rasel, 30 Dec 2026) — shared by every
   Kirra app. Local only: the password never leaves this page for
   checking. Mirror of password_health() in app.py — keep in sync. */
(function(){
 if(window.__kirraPwHealth)return;window.__kirraPwHealth=1;
 var COMMON=new Set(['password','passwd','passw0rd','p@ssw0rd','letmein','welcome','admin','administrator','root','kirranas','kirranvr','kirra','camera','qwerty','qwertyuiop','asdfgh','asdfghjkl','zxcvbn','123456','1234567','12345678','123456789','1234567890','111111','123123','654321','abc123','abcdef','abcdefgh','iloveyou','monkey','dragon','football','baseball','sunshine','master','shadow','superman','batman','trustno1','starwars','pokemon','naruto','lol123','qazwsx','computer','michelle','jessica','pepper','freedom','whatever','nicole','samantha','charlie','thomas','jordan','michael','hunter','ranger','buster','soccer','hockey','killer','george','crazy','pepper123','ginger','marlboro','diamond','golden','silver','copper','bronze','ironman','avengers','chelsea','arsenal','liverpool','manchester','australia','sydney','melbourne','brisbane','perth','adelaide','canberra','tasmania','aussie','kangaroo','changeme','default','secret','secret123','nas123','server','backup','family','home123','test123','demo123','guest','user123','login123','pass123','p@ssword','password1','password123','admin123','root123','welcome1','welcome123','hello123','flower','purple','orange','banana','apple123','summer','winter','autumn','spring','coffee','chocolate','cheese','chicken','monkey123','dragon123','shadow123','superman1','batman123','princess','angel','angels','nicole1','jessica1','anthony','justin','andrew','joshua','daniel','matthew','aaaaaa','aaaaaaaa','abcabc','qwe123','qweasd','1q2w3e','1q2w3e4r','zxcvbnm','asdf1234','qwer1234','iloveyou1','sunshine1','football1','baseball1','dragon1','monkey1','shadow1','master1','killer1','samsung','iphone','google','microsoft','windows','linux','ubuntu','debian','synology','qnap','truenas','freenas','openmediavault','casaos','unraid','proxmox','vmware','citrix','netgear','tplink','dlink']);
 var TIPS=['Use a long passphrase — 14+ characters recommended (e.g. three or four random words).',
  'Make it unique — never reuse a password from another account or site.',
  'Turn on MFA / passkey where offered (Essential Eight).',
  'Store it in a password manager, not in notes or chat.',
  'Never share your password with anyone — admins never need it.'];
 function isCommon(pw){var low=pw.toLowerCase();
  function leet(x){return x.replace(/@/g,'a').replace(/0/g,'o').replace(/\$/g,'s').replace(/1/g,'i').replace(/!/g,'i').replace(/3/g,'e').replace(/7/g,'t');}
  var core=low.replace(/[\d\W_]+$/,'');
  return [low,leet(low),core,leet(core)].some(function(c){var base=c.replace(/[\d\W_]+$/,'');
   return COMMON.has(c)||(base.length>=4&&COMMON.has(base));});}
 function hasSeq(pw){var low=pw.toLowerCase();
  return ['abcdefghijklmnopqrstuvwxyz','0123456789','qwertyuiop','asdfghjkl','zxcvbnm'].some(function(row){
   for(var i=0;i+4<=row.length;i++){var seg=row.slice(i,i+4);
    if(low.indexOf(seg)>=0||low.indexOf(seg.split('').reverse().join(''))>=0)return true;}return false;});}
 window.kirraPwHealth=function(pw,username){
  pw=pw||'';var user=(username||'').trim().toLowerCase();
  if(!pw)return{score:0,label:'Weak',issues:['Enter a password.']};
  var classes=[/[a-z]/,/[A-Z]/,/\d/,/[^A-Za-z0-9]/].filter(function(r){return r.test(pw);}).length;
  var score=Math.min(50,pw.length*2.5)+10*classes;
  if(pw.length>=14&&pw.indexOf(' ')>=0)score+=5;
  var issues=[];
  if(pw.length<8)issues.push('Too short — at least 8 characters (14+ recommended).');
  else if(pw.length<14)issues.push('Longer is stronger — 14+ characters recommended.');
  if(classes<3&&pw.length<14)issues.push('Mix character types (lowercase, UPPERCASE, numbers, symbols) or use a longer passphrase.');
  var common=isCommon(pw);
  if(common){score-=60;issues.push('This is a common/weak password attackers try first.');}
  if(user&&pw.toLowerCase()===user){score-=60;issues.push('Password must not be the same as the username.');}
  else if(user.length>=3&&pw.toLowerCase().indexOf(user)>=0){score-=25;issues.push('Avoid using the username inside the password.');}
  var allSame=pw.split('').every(function(c){return c===pw[0];});
  if(allSame){score-=60;issues.push('All the same character is not a password.');}
  else if(/(.)\1{2,}/.test(pw)||/^(.{2,4})\1+$/.test(pw)){score-=15;issues.push('Avoid repeated characters or patterns.');}
  if(hasSeq(pw)){score-=20;issues.push('Avoid sequences like abcd, 1234 or qwerty.');}
  if(common||allSame||(user&&pw.toLowerCase()===user))score=Math.min(score,20);
  if(pw.length<8)score=Math.min(score,30);
  score=Math.max(0,Math.min(100,Math.round(score)));
  return{score:score,label:score<35?'Weak':score<55?'Fair':score<75?'Strong':'Excellent',issues:issues};};
 window.kirraPwHealthError=function(pw,username){
  if(!pw)return'Password required.';
  if(username&&pw.toLowerCase()===username.trim().toLowerCase())return'Password must not be the same as the username.';
  if(pw.length<8)return'Password must be at least 8 characters (a long passphrase of 14+ is recommended).';
  if(pw.split('').every(function(c){return c===pw[0];}))return'Password is all the same character — choose a longer passphrase instead.';
  if(isCommon(pw))return'Password is a common/weak password attackers try first — choose a unique passphrase (14+ characters recommended).';
  var h=window.kirraPwHealth(pw,username);
  if(h.label==='Weak')return'Password is too weak: '+(h.issues[0]||'too easy to guess');
  return'';};
 var css='.kpw{flex:1 1 100%;margin:6px 0 10px;font-size:12.5px;line-height:1.45;text-align:left}'
  +'.kpw-track{height:8px;border-radius:99px;background:rgba(127,127,127,.25);overflow:hidden}'
  +'.kpw-fill{height:100%;width:0;border-radius:99px;transition:width .15s}'
  +'.kpw-Weak{background:#ef476f}.kpw-Fair{background:#e8b64c}.kpw-Strong{background:#2ec4b6}.kpw-Excellent{background:#2ee66b}'
  +'.kpw-label{font-weight:700;margin-top:4px}.kpw ul{margin:4px 0 0;padding-left:18px;opacity:.85}'
  +'.kpw details{margin-top:4px;opacity:.9}.kpw summary{cursor:pointer}'
  +'.kpw-confirm{flex:1 1 100%;font-size:12.5px;margin:4px 0 10px;text-align:left}'
  +'.kpw-ok{color:#2ee66b}.kpw-bad{color:#ff8fa3}';
 var st=document.createElement('style');st.id='kirra-pw-health-css';st.textContent=css;
 (document.head||document.documentElement).appendChild(st);
 function usernameFor(input){
  if(input.dataset.pwUsername)return input.dataset.pwUsername;
  if(input.dataset.pwUsernameField){var f=document.getElementById(input.dataset.pwUsernameField);
   if(f)return f.value;}
  var form=input.closest('form')||document;
  var u=form.querySelector('[data-pw-user],input[name=username],input[name=name],#liAdmin');
  if(u&&u.value)return u.value;
  var dis=form.querySelector('input[disabled]');
  return dis?dis.value:'';}
 function anchor(input){var w=input.parentNode;
  return (w&&w.tagName==='SPAN')?w:input;}
 function render(input,box){
  var pw=input.value;
  if(!pw){box.style.display='none';input.setCustomValidity('');return;}
  box.style.display='block';
  var h=window.kirraPwHealth(pw,usernameFor(input));
  var err=window.kirraPwHealthError(pw,usernameFor(input));
  var note=err?'⛔ '+err:(h.label==='Fair'?'⚠️ Fair — allowed, but a longer passphrase is much safer.':'');
  box.innerHTML='<div class=kpw-track role=meter aria-label="Password strength" aria-valuemin=0 aria-valuemax=100 aria-valuenow='+h.score+'>'
   +'<div class="kpw-fill kpw-'+h.label+'" style="width:'+h.score+'%"></div></div>'
   +'<div class=kpw-label>Password strength: '+h.label+' ('+h.score+'/100) · '+pw.length+' characters</div>'
   +(note?'<div>'+note.replace(/</g,'&lt;')+'</div>':'')
   +(h.issues.length?'<ul>'+h.issues.map(function(i){return'<li>'+i.replace(/</g,'&lt;')+'</li>';}).join('')+'</ul>':'')
   +'<details><summary>🛡️ Essential Eight password tips</summary><ul>'
   +TIPS.map(function(t){return'<li>'+t+'</li>';}).join('')+'</ul></details>';
  input.setCustomValidity(err||'');}
 function renderConfirm(input,box){
  var main=document.getElementById(input.dataset.pwConfirmFor||'')
   ||(input.form?input.form.querySelector('[data-pw-health]'):null);
  if(!input.value){box.style.display='none';input.setCustomValidity('');return;}
  box.style.display='block';
  var ok=main&&input.value===main.value;
  box.className='kpw-confirm '+(ok?'kpw-ok':'kpw-bad');
  box.textContent=ok?'✓ Passwords match':'✗ Passwords do not match yet';
  input.setCustomValidity(ok?'':'Passwords do not match');}
 function attach(root){
  (root||document).querySelectorAll(
   'input[data-pw-health],input[autocomplete="new-password"]:not([data-pw-confirm-for])'
  ).forEach(function(input){
   if(input.dataset.pwHealthAttached)return;input.dataset.pwHealthAttached=1;
   var box=document.createElement('div');box.className='kpw';box.setAttribute('aria-live','polite');
   anchor(input).insertAdjacentElement('afterend',box);
   var upd=function(){render(input,box);
    document.querySelectorAll('input[data-pw-confirm-for]').forEach(function(c){
     if(c._kpwBox)renderConfirm(c,c._kpwBox);});};
   input.addEventListener('input',upd);input.addEventListener('change',upd);
   var form=input.closest('form');
   if(form)form.querySelectorAll('input[name=username],input[name=name]').forEach(function(u){
    u.addEventListener('input',upd);});
   if(input.dataset.pwUsernameField){var uf=document.getElementById(input.dataset.pwUsernameField);
    if(uf)uf.addEventListener('input',upd);}
   if(form){var act=form.querySelector('select[name=action]');
    if(act)act.addEventListener('change',function(){
     if(act.value!=='user-password')input.setCustomValidity('');else upd();});}
   var liAdmin=document.getElementById('liAdmin');
   if(liAdmin)liAdmin.addEventListener('input',upd);
   upd();});
  (root||document).querySelectorAll('input[data-pw-confirm-for]').forEach(function(input){
   if(input.dataset.pwHealthAttached)return;input.dataset.pwHealthAttached=1;
   var box=document.createElement('div');box.className='kpw-confirm';box.setAttribute('aria-live','polite');
   input._kpwBox=box;anchor(input).insertAdjacentElement('afterend',box);
   input.addEventListener('input',function(){renderConfirm(input,box);});
   renderConfirm(input,box);});}
 window.kirraPwHealthAttach=attach;
 /* Block very weak passwords on submit (capture, before form handlers);
    Fair is warned in the meter but allowed. */
 document.addEventListener('submit',function(e){
  var form=e.target;if(!form.querySelectorAll)return;
  var bad=null,msg='';
  form.querySelectorAll('input[data-pw-health]').forEach(function(input){
   if(bad)return;
   var act=form.querySelector('select[name=action]');
   var required=input.required||(act&&act.value==='user-password');
   if(!input.value&&!required)return;
   var err=window.kirraPwHealthError(input.value,usernameFor(input));
   if(err){bad=input;msg=err;}});
  if(!bad)form.querySelectorAll('input[data-pw-confirm-for]').forEach(function(input){
   if(bad)return;var main=document.getElementById(input.dataset.pwConfirmFor||'')
    ||form.querySelector('[data-pw-health]');
   if(main&&(input.value||main.value)&&input.value!==main.value){
    bad=input;msg='Passwords do not match.';}});
  if(bad){e.preventDefault();e.stopPropagation();
   var box=anchor(bad).nextElementSibling;
   if(box&&box.classList.contains('kpw')){box.style.display='block';
    if(!bad.value)box.innerHTML='<div class=kpw-label>⛔ '+msg+'</div>';}
   bad.focus();bad.reportValidity&&bad.reportValidity();}
 },true);
 new MutationObserver(function(){attach();}).observe(document.documentElement,{childList:true,subtree:true});
 if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',function(){attach();});
 attach();
})();
"""
# ---------------------------------------------------------- user management
# Rasel 30 Dec 2026: KirraNVR has its own user management (admin /
# operator / viewer own-login users). When installed/accessed via
# KirraNAS SSO/Gatekeeper/OIDC, the KirraNAS user applies automatically:
# identity + role + per-app ACL (KirraNAS enforces ACL deny at OIDC
# authorize before a code is issued; a deny claim is also honoured here).
# SSO users are listed as KirraNAS-managed — password/role are changed in
# KirraNAS, never locally. Own users keep working when SSO is not used.
# Usernames case-insensitive (canonical lower-case), passwords
# case-sensitive — same rule as KirraNAS.
ROLES=("admin","operator","viewer")
_ROLE_RANK={"viewer":1,"operator":2,"admin":3}
def canonical_username(u):
    return (u or "").strip().lower()
def normalise_role(r):
    r=(r or "").strip().lower()
    return {"user":"viewer"}.get(r,r if r in ROLES else "viewer")
def session_role(session):
    return normalise_role((session or {}).get("role","viewer"))
def can(session, level):
    return _ROLE_RANK[session_role(session)]>=_ROLE_RANK[level]
def _find_own_user(cfg, username):
    """(canonical_key, record) case-insensitively, or (None,None)."""
    want=canonical_username(username)
    for k,v in (cfg.get("users") or {}).items():
        if canonical_username(k)==want: return k,v
    return None,None
def own_user_auth(cfg, username, password):
    _k,rec=_find_own_user(cfg,username)
    if rec and not rec.get("disabled") and check_password(password,rec):
        return normalise_role(rec.get("role","admin"))
    return None
def sso_role_from_claims(info):
    """KirraNAS OIDC userinfo -> KirraNVR role, or None if ACL-denied."""
    for k in ("kirranas_app_acl","app_acl","app_access","kirranas_acl"):
        if str(info.get(k) or "").strip().lower() in ("deny","denied","block","blocked"):
            return None
    groups=[str(g).lower() for g in (info.get("groups") or [])]
    role=str(info.get("role") or "").lower()
    if "admin" in groups or "admins" in groups or role=="admin": return "admin"
    if "operator" in groups or "operators" in groups or role=="operator": return "operator"
    return "viewer"
def record_sso_user(cfg, username, role, groups=None):
    key=canonical_username(username)
    cfg.setdefault("sso_users",{})[key]={
        "username":key,"role":normalise_role(role),"source":"kirranas",
        "groups":sorted({str(g) for g in (groups or [])}),
        "last_seen":time.strftime("%Y-%m-%d %H:%M:%S")}
    return cfg["sso_users"][key]
# User source labelling standard (Rasel 30 Dec 2026, all Kirra apps):
# every user row says where the account lives — "kirranas-sso"
# (KirraNAS SSO: identity/password/role/ACL managed in KirraNAS, never
# editable here), "app-only" (this app's own login: editable here) or
# "host-pam" (host Linux/PAM account: managed on the host, not here).
# Same username may appear once per source; that is the point — an
# admin must be able to tell an SSO user from an app-only user.
USER_SOURCES={
 "kirranas-sso":{"label":"KirraNAS SSO","managed_by":"KirraNAS",
   "editable":False,"note":"Managed in KirraNAS — password, role and "
   "per-app access are changed in KirraNAS, not here."},
 "app-only":{"label":"App-only","managed_by":"KirraNVR","editable":True,
   "note":"KirraNVR-only login — role, password and status are managed here."},
 "host-pam":{"label":"Host-PAM","managed_by":"Host (Linux/PAM)",
   "editable":False,"note":"Host Linux account — password and access are "
   "managed on the host, not here."}}
def _sourced(row, source):
    info=USER_SOURCES[source]
    return {**row,"source":source,"source_label":info["label"],
            "managed_by":info["managed_by"],"editable":info["editable"],
            "source_note":info["note"]}
def record_pam_user(cfg, username):
    key=canonical_username(username)
    cfg.setdefault("pam_users",{})[key]={
        "username":key,"role":"admin","source":"host-pam",
        "last_seen":time.strftime("%Y-%m-%d %H:%M:%S")}
    return cfg["pam_users"][key]
def public_users(cfg, source_filter=None):
    own=[_sourced({"username":canonical_username(k),
          "display_name":v.get("display_name",""),
          "role":normalise_role(v.get("role","admin")),
          "disabled":bool(v.get("disabled"))},"app-only")
         for k,v in sorted((cfg.get("users") or {}).items())]
    sso=[_sourced({"username":canonical_username(k),
          "display_name":v.get("display_name",""),
          "role":normalise_role(v.get("role","viewer")),"disabled":False,
          "groups":v.get("groups",[]),"last_seen":v.get("last_seen","")},
          "kirranas-sso")
         for k,v in sorted((cfg.get("sso_users") or {}).items())]
    pam=[_sourced({"username":canonical_username(k),
          "display_name":v.get("display_name",""),
          "role":normalise_role(v.get("role","admin")),"disabled":False,
          "last_seen":v.get("last_seen","")},"host-pam")
         for k,v in sorted((cfg.get("pam_users") or {}).items())]
    users=own+sso+pam
    if source_filter in USER_SOURCES:
        users=[u for u in users if u["source"]==source_filter]
    return users
def user_source_counts(cfg):
    counts={k:0 for k in USER_SOURCES}
    for u in public_users(cfg): counts[u["source"]]+=1
    return counts
def _admin_count(cfg, exclude=""):
    return sum(1 for k,v in (cfg.get("users") or {}).items()
               if normalise_role(v.get("role","admin"))=="admin"
               and not v.get("disabled") and canonical_username(k)!=exclude)
def user_action(data, session=None):
    """Admin-only user management. SSO users are KirraNAS-managed."""
    if not can(session,"admin"):
        return {"ok":False,"error":"Admin only — user management needs an admin account."}
    cfg=load_config(); act=(data.get("action") or "").strip()
    actor=canonical_username((session or {}).get("username",""))
    if act=="scan":
        found=scan_agents(cfg,manual_ip=data.get("ip",""))
        return {"ok":True,"agents":found,
                "message":(f"Found {len(found)} Desktop Agent(s). "
                           "Identity (hostname/IP/agent id) is public; "
                           "pairing code/token proves ownership — "
                           "nothing is added until you approve here "
                           "and confirm on that desktop.")
                if found else
                "No Desktop Agents found yet. Start the agent on the desktop, check it is on this network, or enter its IP and Probe. Paired agents appear here after they check in."}
    if act=="probe":
        one=probe_agent_ip(data.get("ip",""))
        if not one:
            return {"ok":False,"error":"No KirraNVR Agent answered on that IP (identity port 8772). Check the agent is running and on this network; older agents need the updated agent installer for scan identity."}
        status,pub=_agent_pairing_status(cfg,one)
        one["status"]=status
        return {"ok":True,"agents":[one],
                "message":f"Agent found: {one['hostname']} ({one['ip']}) — {status}."}
    if act=="approve_camera":
        return approve_agent_camera(cfg,data.get("id",""),
                                    data.get("device_id",""))
    if act=="enable_camera":
        cam=next((c for c in cfg["cameras"] if c["id"]==data.get("camera_id")),None)
        if not cam: return {"ok":False,"error":"Camera not found"}
        cam["enabled"]=True; save_config(cfg)
        return {"ok":True,"message":f"Camera '{cam['name']}' enabled."}
    if act=="list":
        src=(data.get("source") or "").strip()
        return {"ok":True,"users":public_users(cfg,src or None),
                "source_counts":user_source_counts(cfg),
                "sources":{k:{"label":v["label"],"managed_by":v["managed_by"],
                              "editable":v["editable"],"note":v["note"]}
                           for k,v in USER_SOURCES.items()}}
    username=canonical_username(data.get("username"))
    if not re.fullmatch(r"[a-z0-9._-]{2,32}",username or ""):
        return {"ok":False,"error":"Username: 2-32 letters, numbers, . _ or -"}
    key,rec=_find_own_user(cfg,username)
    is_sso=username in {canonical_username(k) for k in (cfg.get("sso_users") or {})}
    if act=="create":
        if rec or is_sso:
            where="App-only (KirraNVR)" if rec else "KirraNAS SSO"
            return {"ok":False,"error":f"That username already exists as a {where} user (usernames are case-insensitive)."}
        pw=data.get("password") or ""
        err=_password_error(pw,required=True,username=username)
        if err: return {"ok":False,"error":err}
        if data.get("confirm") is not None and data.get("confirm")!=pw:
            return {"ok":False,"error":"Passwords do not match — type the same password twice."}
        role=normalise_role(data.get("role"))
        cfg.setdefault("users",{})[username]={**hash_password(pw),"role":role,
            "display_name":(data.get("display_name") or "")[:60],"disabled":False,
            "created":time.strftime("%Y-%m-%d %H:%M:%S")}
        audit_log(cfg,"user_create",{"username":username,"role":role,"source":"app-only","by":actor})
        save_config(cfg)
        fair=" (Fair password — a longer passphrase is much safer.)" \
            if password_health(pw,username)["label"]=="Fair" else ""
        return {"ok":True,"message":f"User {username} created ({role}).{fair}","users":public_users(cfg)}
    if not rec:
        is_pam=username in {canonical_username(k)
                            for k in (cfg.get("pam_users") or {})}
        if is_sso or is_pam:
            src="kirranas-sso" if is_sso else "host-pam"
            audit_log(cfg,"user_edit_denied_source",
                      {"username":username,"source":src,"action_tried":act,
                       "by":actor}); save_config(cfg)
            return {"ok":False,"error":f"{username} is a "
                    f"{USER_SOURCES[src]['label']} user — "
                    f"{USER_SOURCES[src]['note']}"}
        return {"ok":False,"error":"User not found."}
    if act=="update":
        role=normalise_role(data.get("role") or rec.get("role"))
        disabled=bool(data.get("disabled")) if "disabled" in data else bool(rec.get("disabled"))
        if username==actor and (disabled or role!="admin"):
            return {"ok":False,"error":"You cannot disable or demote your own admin account."}
        if normalise_role(rec.get("role"))=="admin" and (disabled or role!="admin") \
                and _admin_count(cfg,exclude=username)==0:
            return {"ok":False,"error":"Last admin — create another admin first."}
        rec["role"]=role; rec["disabled"]=disabled
        if "display_name" in data: rec["display_name"]=(data.get("display_name") or "")[:60]
        cfg["users"][key]=rec
        audit_log(cfg,"user_update",{"username":username,"role":role,
                                     "disabled":disabled,"source":"app-only","by":actor})
        save_config(cfg)
        return {"ok":True,"message":f"User {username} updated.","users":public_users(cfg)}
    if act=="reset_password":
        pw=data.get("password") or ""
        err=_password_error(pw,required=True,username=username)
        if err: return {"ok":False,"error":err}
        if data.get("confirm") is not None and data.get("confirm")!=pw:
            return {"ok":False,"error":"Passwords do not match — type the same password twice."}
        rec.update(hash_password(pw)); cfg["users"][key]=rec
        audit_log(cfg,"user_password_reset",{"username":username,"source":"app-only","by":actor})
        save_config(cfg)
        fair=" (Fair password — a longer passphrase is much safer.)" \
            if password_health(pw,username)["label"]=="Fair" else ""
        return {"ok":True,"message":f"Password reset for {username}.{fair}","users":public_users(cfg)}
    if act=="delete":
        if username==actor:
            return {"ok":False,"error":"You cannot delete your own account."}
        if normalise_role(rec.get("role"))=="admin" and _admin_count(cfg,exclude=username)==0:
            return {"ok":False,"error":"Last admin — create another admin first."}
        del cfg["users"][key]
        audit_log(cfg,"user_delete",{"username":username,"by":actor})
        save_config(cfg)
        return {"ok":True,"message":f"User {username} deleted.","users":public_users(cfg)}
    return {"ok":False,"error":"Unknown user action."}
def setup_state(cfg):
    """{needs_setup, fresh, sso} — needs_setup until an own admin exists
    or setup was completed/skipped via KirraNAS SSO or Linux sign-in."""
    users=cfg.get("users") or {}
    fresh=not users and not cfg.get("cameras") and not cfg.get("setup_done")
    return {"needs_setup": not users and not cfg.get("setup_done"),
            "fresh": fresh,
            "sso": bool((cfg.get("oidc") or {}).get("issuer"))}
def create_own_admin(cfg, username, password, confirm):
    username=canonical_username(username)
    if not re.fullmatch(r"[a-z0-9._-]{2,32}",username):
        return {"ok":False,"error":"Username: 2-32 letters, numbers, . _ or -"}
    if password!=confirm:
        return {"ok":False,"error":"Passwords do not match — type the same password twice."}
    err=_password_error(password or "",required=True,username=username)
    if err: return {"ok":False,"error":err}
    if _find_own_user(cfg,username)[1] or username in {
            canonical_username(k) for k in (cfg.get("sso_users") or {})}:
        return {"ok":False,"error":"That username already exists — sign in instead."}
    cfg.setdefault("users",{})[username]={**hash_password(password),"role":"admin",
        "disabled":False,"created":time.strftime("%Y-%m-%d %H:%M:%S")}
    audit_log(cfg,"user_create",{"username":username,"role":"admin","by":"setup"})
    cfg["setup_done"]=True
    save_config(cfg)
    return {"ok":True,"username":username}
def mark_setup_done(cfg):
    if not cfg.get("setup_done"):
        cfg["setup_done"]=True; save_config(cfg)

def public_base(headers):
    """Browser-visible base URL of this app. Behind the KirraNAS HTTPS
    proxy the backend sees Host: 127.0.0.1:8770, so the OIDC
    redirect_uri must be built from X-Forwarded-Proto/Host — otherwise
    it becomes http://127.0.0.1:8770/oidc/callback, which points at
    the user's own computer (Rasel 25 Dec 2026)."""
    proto=(headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    host=(headers.get("X-Forwarded-Host") or "").split(",")[0].strip()
    if proto not in ("http","https"): proto="http"
    if not host or not re.fullmatch(r"[A-Za-z0-9._\-]+(:\d+)?|\[[0-9A-Fa-f:]+\](:\d+)?",host):
        host=headers.get("Host","localhost")
        if proto=="https" and not headers.get("X-Forwarded-Host"):
            proto="http"
    return f"{proto}://{host}"

def save_config(cfg):
    if DEMO:
        globals()["_DEMO_CFG"] = cfg; return
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2))
    try: os.chmod(CONFIG_PATH, 0o600)
    except OSError: pass

def public_camera(cam):
    c = dict(cam)
    for k in ("password","token","token_hash","agent_token","agent_token_id"):
        c.pop(k, None)
    # Stream URLs shown in UI/API never carry credentials.
    for k in ("main_rtsp","sub_rtsp","snapshot_url"):
        if c.get(k): c[k]=strip_url_creds(c[k])
    c["main_rtsp_masked"] = mask_url(cam.get("main_rtsp",""))
    c.setdefault("source_type","desktop_agent" if cam.get("agent_device_id") else
                 ("other_nvr" if cam.get("source_nvr") else "rtsp"))
    c.setdefault("location",""); c.setdefault("enabled",True)
    host,port=url_host_port(cam.get("main_rtsp",""))
    c.setdefault("host",cam.get("ip") or host)
    c.setdefault("rtsp_port",port or 554)
    if c["source_type"]=="desktop_agent":
        fr=DESKTOP_FRAMES.get(cam["id"],{})
        age=(time.time()-fr["ts"]) if fr.get("ts") else None
        c["desktop_state"]=("paused" if fr.get("state")=="paused" else
                            "live" if age is not None and age<15 else
                            "stale" if age is not None else "offline")
        c["desktop_last_frame_age_s"]=round(age,1) if age is not None else None
        au=DESKTOP_AUDIO.get(cam["id"],{})
        c["microphone_enabled"]=bool(cam.get("microphone_enabled"))
        c["microphone_muted"]=bool(cam.get("microphone_muted"))
        c["microphone_name"]=cam.get("microphone_name","")
        _st=fr.get("stats") or {}
        c["stream_profile"]=cam.get("stream_profile","balanced")
        c["record_profile"]=cam.get("record_profile","high")
        c["stream_stats"]=_st
        c["mic_live"]=bool(c["microphone_enabled"] and not c["microphone_muted"]
                           and au.get("ts") and time.time()-au["ts"]<5
                           and c["desktop_state"]=="live")
    c["recording"] = cam["id"] in RECORDERS and RECORDERS[cam["id"]].poll() is None
    c["record_health"] = record_health(cam)
    c["record_quality"] = record_quality(cam); c["quality"] = quality_info(cam)
    c["ip"] = camera_ip(cam)
    c["identity"] = {k: (cam.get("identity") or {}).get(k,"") for k in IDENTITY_KEYS}
    return c

def record_health(cam):
    h = dict(REC_HEALTH.get(cam["id"], {}))
    running = cam["id"] in RECORDERS and RECORDERS[cam["id"]].poll() is None
    if running: h.setdefault("state","recording")
    elif h.get("state")=="recording": h["state"]="error"
    h.setdefault("state","idle"); h.setdefault("last_error",""); h.setdefault("restarts",0)
    return h

def validate_camera(data):
    name = (data.get("name") or "").strip()[:80]
    main = strip_url_creds((data.get("main_rtsp") or "").strip())
    source_type = data.get("source_type") or ("desktop_agent" if data.get("agent_device_id") else
                  ("other_nvr" if data.get("source_nvr") else "rtsp"))
    if source_type not in ("rtsp","other_nvr","desktop_agent"): source_type="rtsp"
    if not name: return None, "Camera name is required"
    if source_type=="desktop_agent":
        if not main: main=f"desktop://{data.get('agent_id','agent')}/{data.get('agent_device_id','device')}"
        if not main.startswith("desktop://"):
            return None, "Desktop Agent camera stream must be a desktop:// source"
    elif not main.startswith(("rtsp://","rtsps://")):
        return None, "Main stream must be an rtsp:// URL (use Discover for suggestions)"
    for label,key,schemes in (("Sub stream","sub_rtsp",("rtsp://","rtsps://")),
                              ("Snapshot URL","snapshot_url",("http://","https://"))):
        v=(data.get(key) or "").strip()
        if v and not v.startswith(schemes):
            return None, f"{label} must start with {' or '.join(schemes)} (or be blank)"
    host=(data.get("host") or data.get("ip") or "").strip()
    # Accept a pasted URL in the host box by extracting its host.
    if "://" in host:
        host,_p=url_host_port(host)
    if host and not re.fullmatch(r"[A-Za-z0-9._\-]+|\[[0-9A-Fa-f:]+\]",host):
        return None, "Host/IP must be an IP address or hostname (no spaces)"
    url_host,url_port=url_host_port(main)
    if not host: host=url_host
    try: rtsp_port=int(data.get("rtsp_port") or url_port or 554)
    except (TypeError,ValueError): return None, "RTSP port must be a number (usually 554)"
    if not 1<=rtsp_port<=65535: return None, "RTSP port must be 1-65535 (usually 554)"
    try: onvif_port=int(data.get("onvif_port") or 80)
    except (TypeError,ValueError): return None, "ONVIF port must be a number (usually 80)"
    if not 1<=onvif_port<=65535: return None, "ONVIF port must be 1-65535 (usually 80)"
    mode = data.get("record_mode","always")
    if mode not in ("always","schedule","motion","off"): mode = "always"
    quality = data.get("record_quality","original")
    if quality not in RECORD_QUALITIES: quality = "original"
    try: retention = max(1, min(365, int(data.get("retention_days",14))))
    except (TypeError,ValueError): retention = 14
    hours = data.get("schedule_hours") or list(range(24))
    if isinstance(hours, str):
        hours = [int(h) for h in re.findall(r"\d+", hours) if 0 <= int(h) <= 23]
    enabled=data.get("enabled",True)
    if isinstance(enabled,str): enabled=enabled.lower() not in ("0","false","no","off","")
    onvif_enabled=data.get("onvif_enabled",True)
    if isinstance(onvif_enabled,str): onvif_enabled=onvif_enabled.lower() not in ("0","false","no","off","")
    cam = {"id": data.get("id") or secrets.token_hex(4), "name": name,
           "brand": (data.get("brand") or "Generic RTSP")[:60],
           "ip": host, "host": host, "rtsp_port": rtsp_port,
           "username": (data.get("username") or "")[:80],
           "password": data.get("password",""),
           "main_rtsp": main,
           "sub_rtsp": strip_url_creds((data.get("sub_rtsp") or "").strip()),
           "snapshot_url": strip_url_creds((data.get("snapshot_url") or "").strip()),
           "location": (data.get("location") or "")[:80],
           "onvif_enabled": bool(onvif_enabled), "onvif_port": onvif_port,
           "onvif_xaddr": (data.get("onvif_xaddr") or "")[:200],
           "record_mode": mode, "record_quality": quality, "retention_days": retention,
           "schedule_hours": sorted(set(hours)) or list(range(24)),
           "detect": {"motion": bool(data.get("detect_motion", (data.get("detect") or {}).get("motion", True))),
                      "person": bool(data.get("detect_person", (data.get("detect") or {}).get("person", False))),
                      "vehicle": bool(data.get("detect_vehicle", (data.get("detect") or {}).get("vehicle", False))),
                      "zones": data.get("zones",(data.get("detect") or {}).get("zones",[]))},
           "identity": data.get("identity") if isinstance(data.get("identity"), dict) else {},
           "source_type": source_type,
           "source_nvr": data.get("source_nvr",""), "nvr_name": data.get("nvr_name",""),
           "channel": data.get("channel") if isinstance(data.get("channel"), int) else None,
           "agent_id": data.get("agent_id",""),
           "agent_device_id": data.get("agent_device_id",""),
           "agent_device_name": data.get("agent_device_name",""),
           "agent_confirmed": bool(data.get("agent_confirmed",False)),
           "agent_token_id": data.get("agent_token_id",""),
           "record_dir": data.get("record_dir",""),
           "enabled": bool(enabled)}
    return cam, None

def camera_action(data):
    cfg = load_config(); act = data.get("action","")
    if act == "add":
        cam, err = validate_camera(data)
        if err: return {"ok":False,"error":err}
        if cam["source_type"]!="desktop_agent" and any(
                c.get("main_rtsp")==cam["main_rtsp"] for c in cfg["cameras"]):
            return {"ok":False,"error":"That stream is already added"}
        if not DEMO and cam["source_type"]=="rtsp" and not any(
                (cam.get("identity") or {}).get(k) for k in IDENTITY_KEYS):
            try:
                cam["identity"] = fetch_identity(camera_ip(cam),
                    cam.get("username",""), cam.get("password",""))
            except Exception: pass
        cfg["cameras"].append(cam)
        audit_log(cfg,"camera_add",{"camera_id":cam["id"],"camera_name":cam["name"]})
        save_config(cfg)
        who = " ".join(x for x in ((cam.get("identity") or {}).get("manufacturer"),
                                   (cam.get("identity") or {}).get("model")) if x)
        return {"ok":True,"message":f"📷 {cam['name']} added" + (f" ({who})" if who else ""),
                "camera":public_camera(cam)}
    if act == "update":
        for i,c in enumerate(cfg["cameras"]):
            if c["id"]!=data.get("id"): continue
            if data.get("edit"):
                # Full edit form: fields present win (blank clears optional
                # fields), except password — blank keeps the existing one.
                merged=dict(c)
                for k,v in data.items():
                    if k in ("action","edit","id"): continue
                    if k=="password" and not v: continue
                    merged[k]=v
                # Host/port change rewrites stream/snapshot URLs that still
                # point at the old host, preserving their paths. A full URL
                # the user typed with a different host is kept as typed.
                old_host=c.get("host") or c.get("ip") or url_host_port(c.get("main_rtsp",""))[0]
                new_host=(merged.get("host") or merged.get("ip") or old_host).strip()
                if "://" in new_host: new_host=url_host_port(new_host)[0]
                try: new_port=int(merged.get("rtsp_port") or url_host_port(c.get("main_rtsp",""))[1] or 554)
                except (TypeError,ValueError): new_port=None
                old_port=c.get("rtsp_port") or url_host_port(c.get("main_rtsp",""))[1] or 554
                if new_host and (new_host!=old_host or (new_port and new_port!=old_port)):
                    for key in ("main_rtsp","sub_rtsp","snapshot_url"):
                        u=(merged.get(key) or "").strip()
                        if u and url_host_port(u)[0]==old_host:
                            merged[key]=rewrite_url_host_port(
                                u,new_host,new_port if key!="snapshot_url" else None)
                merged["host"]=new_host; merged["ip"]=new_host
                # Identity/source/recordings survive an edit, always.
                for k in ("id","identity","source_nvr","nvr_name","channel",
                          "source_type","agent_id","agent_device_id",
                          "agent_device_name","agent_confirmed"):
                    if c.get(k) not in (None,""): merged[k]=c[k]
                if not merged.get("record_dir"):
                    merged["record_dir"]=re.sub(r"[^A-Za-z0-9_-]+","-",c["name"]).strip("-") or c["id"]
            else:
                merged = {**c, **{k:v for k,v in data.items() if v not in ("",None)}}
                if not merged.get("record_dir") and merged.get("name")!=c.get("name"):
                    merged["record_dir"]=re.sub(r"[^A-Za-z0-9_-]+","-",c["name"]).strip("-") or c["id"]
            cam, err = validate_camera(merged)
            if err: return {"ok":False,"error":err}
            cam["id"]=c["id"]
            if cam["source_type"]!="desktop_agent" and any(
                    o["id"]!=c["id"] and o.get("main_rtsp")==cam["main_rtsp"]
                    for o in cfg["cameras"]):
                return {"ok":False,"error":"That stream is already added as another camera"}
            watch=("name","brand","host","rtsp_port","username","password",
                   "main_rtsp","sub_rtsp","snapshot_url","location",
                   "onvif_enabled","onvif_port","onvif_xaddr","enabled",
                   "record_mode","record_quality","retention_days")
            changed_fields=[k for k in watch if c.get(k)!=cam.get(k)]
            was = c["id"] in RECORDERS and RECORDERS[c["id"]].poll() is None
            stream_changed=any(k in changed_fields for k in
                ("main_rtsp","sub_rtsp","username","password","record_quality","host","rtsp_port"))
            cfg["cameras"][i]=cam
            audit_log(cfg,"camera_update",{"camera_id":cam["id"],
                "camera_name":cam["name"],"fields":changed_fields})
            save_config(cfg)
            note=""
            if not DEMO:
                if not cam.get("enabled",True) or cam.get("record_mode")=="off":
                    if was: stop_recording(cam["id"]); note=" Recording stopped (camera disabled/off)."
                elif was and stream_changed:
                    stop_recording(cam["id"]); r=start_recording(cam,cfg,force=True)
                    note=" Recording restarted with the new settings." if r.get("ok") else " ⚠️ "+r.get("error","restart failed")
                elif not was and should_record(cam) and (
                        "enabled" in changed_fields or "record_mode" in changed_fields):
                    r=start_recording(cam,cfg,force=True)
                    note=" Recording resumed." if r.get("ok") else " ⚠️ "+r.get("error","could not resume recording")
            return {"ok":True,"message":"Saved."+note,"camera":public_camera(cam),
                    "changed_fields":changed_fields}
        return {"ok":False,"error":"Camera not found"}
    if act == "delete":
        gone=[c for c in cfg["cameras"] if c["id"]==data.get("id")]
        cfg["cameras"]=[c for c in cfg["cameras"] if c["id"]!=data.get("id")]
        stop_recording(data.get("id",""))
        DESKTOP_FRAMES.pop(data.get("id",""),None)
        if gone: audit_log(cfg,"camera_delete",{"camera_id":gone[0]["id"],
                                               "camera_name":gone[0]["name"]})
        save_config(cfg)
        return {"ok":True,"message":"Camera removed (recordings kept)"}
    if act == "settings":
        if data.get("storage_path"): cfg["storage_path"]=data["storage_path"].strip()
        try: cfg["retention_days"]=max(1,min(365,int(data.get("retention_days",14))))
        except (TypeError,ValueError): pass
        applied=0
        if data.get("apply_retention_all") in (True,"1",1):
            for c in cfg["cameras"]:
                c["retention_days"]=cfg["retention_days"]; applied+=1
        cfg["alerts"].update({k:data[k] for k in ("webhook","email") if k in data})
        if any(k in data for k in ("storage_guard_enabled","min_free_gb","warn_free_gb","max_recordings_gb")):
            g=storage_guard_cfg(cfg)
            if "storage_guard_enabled" in data:
                g["enabled"]=data["storage_guard_enabled"] not in (False,"0",0,"off")
            for k in ("min_free_gb","warn_free_gb","max_recordings_gb"):
                if k in data:
                    try: g[k]=max(0.0,float(data[k]))
                    except (TypeError,ValueError): pass
            cfg["storage_guard"]=g
        save_config(cfg)
        guard_result=apply_storage_guard(cfg)
        msg="Settings saved."
        if guard_result["deleted"] or guard_result["state"]=="critical":
            msg+=" "+guard_result["message"]
        if applied: msg+=f" Keep {cfg['retention_days']} days applied to {applied} camera(s)."
        return {"ok":True,"message":msg}
    if act == "destination_test":
        return destination_test(data.get("path",""))
    if act == "destination_switch":
        return destination_switch(cfg, data.get("path",""))
    if act == "rclone_test":
        return rclone_test(cfg, data.get("remote",""), data.get("path",""))
    if act == "rclone_connect":
        return rclone_connect(cfg, data)
    if act == "rclone_sync":
        r=rclone_sync_now(cfg); return {"ok":r["ok"],"message":r["message"],"rclone":rclone_status(cfg)}
    if act == "rclone_remotes":
        _RCLONE_CACHE["t"]=0
        return {"ok":True,"message":"","rclone":rclone_status(cfg)}
    if act == "rclone_remote_test_form":
        return rclone_remote_test_form(cfg, data)
    if act == "rclone_remote_add":
        return rclone_remote_add(cfg, data)
    if act == "rclone_remote_delete":
        return rclone_remote_delete(cfg, data.get("name",""))
    if act == "rclone_remote_browse":
        return rclone_remote_browse(cfg, data.get("path",""))
    if act == "rclone_use_destination":
        return rclone_use_destination(cfg, data)
    if act == "storage_cleanup":
        r=apply_storage_guard(cfg)
        return {"ok":True,"message":r["message"],"storage":storage_status(cfg)}
    return {"ok":False,"error":"Unknown action"}

# ------------------------------------------------------- Desktop Agent
# KirraNVR's own unique integration (Rasel 30 Dec 2026): a small agent on
# a desktop/laptop detects its webcam (and any connected camera) and,
# after the user confirms on that desktop, adds it to KirraNVR as a
# normal camera. KirraNVR generates its OWN agent tokens — KirraNAS does
# not mint them. Token panel follows the Kirra token-panel standard
# (KirraWatch structure, always visible): Agent URL + settings details,
# unique token per desktop (never shared), Show existing
# (admin password / SSO typed confirmation, auto-hide 60s in UI),
# Copy/Hide, Generate NEW (replaces existing). New/rotated tokens are
# encrypted at rest (encrypt-then-MAC, server secret in config 0600)
# so Show existing can work; the SHA-256 hash is still what
# authenticates. Legacy hash-only tokens cannot be shown. Plain tokens
# appear ONLY in create/rotate/reveal/pair responses — never in state,
# logs, audit or public_camera. Pairing codes let a desktop COLLECT
# its token: one-time XXXX-XXXX, 10 min, hashed at rest.
AGENT_TOKEN_PREFIX="knvr_agent_"
AGENT_FRAME_MAX=2*1024*1024
AGENT_FRAME_RATE=20          # max frames/second per token
PAIR_CODE_TTL=600
PAIR_ALPHABET="ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
def _token_hash(token):
    return hashlib.sha256((token or "").encode()).hexdigest()
def _token_secret(cfg,create=False):
    s=cfg.get("agent_token_secret") or ""
    if not s and create:
        s=secrets.token_hex(32); cfg["agent_token_secret"]=s
    return s
def _enc_keys(secret):
    raw=bytes.fromhex(secret)
    return (hmac.new(raw,b"kirranvr-token-enc",hashlib.sha256).digest(),
            hmac.new(raw,b"kirranvr-token-mac",hashlib.sha256).digest())
def encrypt_token(cfg,plain):
    enc_key,mac_key=_enc_keys(_token_secret(cfg,create=True))
    nonce=secrets.token_bytes(16); data=plain.encode(); stream=b""; ctr=0
    while len(stream)<len(data):
        stream+=hmac.new(enc_key,nonce+ctr.to_bytes(4,"big"),
                         hashlib.sha256).digest(); ctr+=1
    cipher=bytes(a^b for a,b in zip(data,stream))
    tag=hmac.new(mac_key,nonce+cipher,hashlib.sha256).digest()
    b=lambda x: base64.urlsafe_b64encode(x).decode()
    return f"v1:{b(nonce)}:{b(cipher)}:{b(tag)}"
def decrypt_token(cfg,blob):
    try:
        ver,n,c,tag=(blob or "").split(":")
        if ver!="v1": return None
        nonce=base64.urlsafe_b64decode(n); cipher=base64.urlsafe_b64decode(c)
        given=base64.urlsafe_b64decode(tag)
        secret=_token_secret(cfg)
        if not secret: return None
        enc_key,mac_key=_enc_keys(secret)
        expect=hmac.new(mac_key,nonce+cipher,hashlib.sha256).digest()
        if not hmac.compare_digest(expect,given): return None
        stream=b""; ctr=0
        while len(stream)<len(cipher):
            stream+=hmac.new(enc_key,nonce+ctr.to_bytes(4,"big"),
                             hashlib.sha256).digest(); ctr+=1
        return bytes(a^b for a,b in zip(cipher,stream)).decode()
    except Exception:
        return None
def _new_plain_token(cfg,rec):
    plain=AGENT_TOKEN_PREFIX+secrets.token_urlsafe(32)
    rec["hash"]=_token_hash(plain); rec["token_enc"]=encrypt_token(cfg,plain)
    return plain
def create_agent_token(cfg,label=""):
    label=(label or "Desktop").strip()[:60] or "Desktop"
    rec={"id":secrets.token_hex(6),"label":label,"hash":"",
         "created":time.strftime("%Y-%m-%d %H:%M:%S"),"last_seen":"",
         "hostname":"","os":"","agent_version":"","cameras":[]}
    plain=_new_plain_token(cfg,rec)
    cfg.setdefault("agent_tokens",[]).append(rec)
    audit_log(cfg,"agent_token_create",{"token_id":rec["id"],"label":label})
    return rec,plain
def public_agent_token(rec,cfg=None):
    live=AGENT_LIVE.get(rec["id"],{})
    detail=[]
    if cfg:
        for c in cfg.get("cameras",[]):
            if c.get("source_type")=="desktop_agent" and c.get("agent_token_id")==rec["id"]:
                fr=DESKTOP_FRAMES.get(c["id"],{})
                detail.append({"id":c["id"],"name":c["name"],
                    "device_id":c.get("agent_device_id",""),
                    "device_name":c.get("agent_device_name",""),
                    "enabled":bool(c.get("enabled",True)),
                    "microphone_enabled":bool(c.get("microphone_enabled")),
                    "microphone_muted":bool(c.get("microphone_muted")),
                    "microphone_name":c.get("microphone_name",""),
                    "mic_live":bool(c.get("microphone_enabled") and not c.get("microphone_muted")
                        and DESKTOP_AUDIO.get(c["id"],{}).get("ts")
                        and time.time()-DESKTOP_AUDIO[c["id"]]["ts"]<5),
                    "state":fr.get("state") or ("live" if fr.get("ts") and time.time()-fr["ts"]<15 else "offline")})
    cams=[c["name"] for c in detail]
    pending=[dict(x) for x in rec.get("pending_cameras",[])
             if x.get("device_id") not in {c["device_id"] for c in detail}]
    last=live.get("last_seen") or rec.get("last_seen","")
    status=("connected" if live.get("ts") and time.time()-live["ts"]<180
            else "seen" if last else "never connected")
    if pending:
        nxt="Agent found a camera waiting for approval — press Approve / Add camera below (streaming still needs Confirm on that desktop)."
    elif detail and not any(c["enabled"] for c in detail):
        nxt="Camera is added but disabled — press Enable camera below."
    elif detail:
        nxt="Camera added. If Live view is blank, open the agent on that desktop (tray → Configure), Detect cameras, tick I confirm, then Confirm & add camera."
    elif status=="connected":
        nxt="Agent is connected but no camera is added yet. On that desktop: tray → Configure → Detect cameras → tick I confirm → Confirm & add camera. It will then appear here and in Live view."
    elif last:
        nxt="Agent was seen before but is not connected now. Start the KirraNVR Agent on that desktop, then Search / scan again."
    else:
        nxt="Not connected yet. Pair this desktop (collect token) or paste its token in the agent, then Detect cameras and confirm on that desktop."
    return {"id":rec["id"],"label":rec.get("label",""),"created":rec.get("created",""),
            "last_seen":last,"last_used":last,"status":status,
            "pairing_status":"pending" if pending else "paired",
            "agent_id":live.get("agent_id") or rec.get("agent_id",""),
            "agent_id_short":(live.get("agent_id") or rec.get("agent_id",""))[:8],
            "ip":live.get("ip") or rec.get("ip",""),
            "hostname":live.get("hostname") or rec.get("hostname",""),
            "os":live.get("os") or rec.get("os",""),
            "agent_version":live.get("agent_version") or rec.get("agent_version",""),
            "cameras":cams or rec.get("cameras",[]),
            "cameras_detail":detail,"pending_cameras":pending,
            "next_step":nxt,
            "can_show":bool(rec.get("token_enc")),
            "token_masked":AGENT_TOKEN_PREFIX+"••••••••"}
def authenticate_agent(cfg,token):
    if not token or not token.startswith(AGENT_TOKEN_PREFIX): return None
    digest=_token_hash(token)
    for rec in cfg.get("agent_tokens",[]):
        if hmac.compare_digest(rec.get("hash",""),digest): return rec
    return None
def _lan_ip():
    try:
        s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
        s.connect(("8.8.8.8",80)); ip=s.getsockname()[0]; s.close(); return ip
    except Exception:
        try: return socket.gethostbyname(socket.gethostname())
        except Exception: return ""
def reveal_mode(cfg,session):
    """password = own-admin/PAM password exists to re-enter;
    sso-confirm = SSO-only session, typed confirmation instead."""
    if cfg.get("users"): return "password"
    if session and session.get("source")=="kirranas-oidc": return "sso-confirm"
    if DEMO: return "password"
    return "password"   # Linux/PAM session: re-enter host password
def agent_panel_info(cfg,base_url="",session=None):
    base=(base_url or "").rstrip("/")
    port=""
    m=re.match(r"^[a-z]+://[^/:]+(?::(\d+))?",base)
    if m: port=m.group(1) or ("443" if base.startswith("https") else "80")
    toks=[public_agent_token(r,cfg) for r in cfg.get("agent_tokens",[])]
    last_used=max([t["last_used"] for t in toks if t["last_used"]],default="")
    status=("connected" if any(t["status"]=="connected" for t in toks)
            else "waiting for agent" if toks else "no tokens yet")
    return {"agent_url":base,"agent_endpoint":base+"/api/agent",
            "pair_endpoint":base+"/api/agent/pair",
            "hostname":socket.gethostname(),"lan_ip":_lan_ip(),
            "port":port,"token_count":len(toks),"last_used":last_used,
            "status":status,"agent_downloads":agent_downloads_info(),
            "reveal_mode":reveal_mode(cfg,session),
            "warning":"Each desktop gets its own token. Pair/create a token for each computer; do not copy another desktop's token. Same PC again after delete-data/Windows reinstall: use Reconnect this PC (preferred) or reveal/reuse its existing token — camera and recordings are preserved, no duplicate. Generate NEW only if the token is compromised; it replaces only that desktop's token, other desktops are unaffected."}
def verify_admin_reveal(cfg,session,password):
    """Re-entry check before showing a token. Own admin password, or
    PAM host password for Linux sessions, or (SSO-only, no local
    password exists) typed SHOW TOKEN confirmation in an admin
    session — stated plainly in the panel."""
    password=password or ""
    users=cfg.get("users") or {}
    if DEMO and not users: return password=="demo"
    if users:
        uname=(session or {}).get("username","")
        if _find_own_user(cfg,uname)[1]: return bool(own_user_auth(cfg,uname,password))
        return any(own_user_auth(cfg,u,password) for u in users)
    if session and session.get("source")=="kirranas-oidc":
        return (session.get("role")=="admin"
                and password.strip().upper()=="SHOW TOKEN")
    uname=(session or {}).get("username","")
    return bool(uname and password and pam_auth(uname,password))
def _rate_limited(store,key,limit,window,now=None):
    now=now or time.time()
    hits=[x for x in store.get(key,[]) if now-x<window]
    store[key]=hits
    if len(hits)>=limit: return True
    hits.append(now); return False
def create_pairing_code(cfg,label="",now=None,token_id="",kind="pair"):
    """One-time code. kind=pair creates a NEW desktop token on redeem;
    kind=reconnect is bound to an existing token record (same PC after
    delete-data / Windows reinstall) and returns that desktop's token,
    so its camera/recordings are preserved — never a duplicate."""
    now=now or time.time()
    raw="".join(secrets.choice(PAIR_ALPHABET) for _ in range(8))
    code=f"{raw[:4]}-{raw[4:]}"
    camera_ids=[]
    if kind=="reconnect" and token_id:
        camera_ids=[c["id"] for c in cfg.get("cameras",[])
                    if c.get("source_type")=="desktop_agent"
                    and c.get("agent_token_id")==token_id]
    rec={"id":secrets.token_hex(6),"code_hash":_token_hash(raw),
         "label":(label or "").strip()[:60],"created_ts":now,
         "expires_ts":now+PAIR_CODE_TTL,"used":False,
         "kind":kind,"token_id":token_id,"camera_ids":camera_ids}
    cfg.setdefault("agent_pairing",[]).append(rec)
    cfg["agent_pairing"]=[r for r in cfg["agent_pairing"]
                          if not r.get("used") and r["expires_ts"]>now-3600][-20:]
    audit_log(cfg,"agent_reconnect_create" if kind=="reconnect"
              else "agent_pair_create",
              {"pair_id":rec["id"],"label":rec["label"],
               "token_id":token_id})
    return rec,code
def agent_pair(data,client_ip="",base_url="",now=None):
    """Desktop collects its token with a one-time pairing code."""
    now=now or time.time()
    generic={"ok":False,"error":"Pairing code invalid, expired or "
                                "already used — create a new code in "
                                "KirraNVR Sources → 💻 Desktop Agents."}
    if _rate_limited(PAIR_ATTEMPTS,client_ip or "?",10,600,now):
        return {"ok":False,"error":"Too many pairing attempts — wait "
                                    "a few minutes and try again."},429
    cfg=load_config()
    raw=re.sub(r"[^A-Za-z0-9]","",(data.get("code") or "")).upper()
    digest=_token_hash(raw) if raw else ""
    rec=next((r for r in cfg.get("agent_pairing",[])
              if hmac.compare_digest(r.get("code_hash",""),digest)),None)
    if not rec or rec.get("used") or rec.get("expires_ts",0)<now:
        audit_log(cfg,"agent_pair_fail",{"label":(data.get("label") or "")[:60]})
        save_config(cfg)
        return generic,403
    rec["used"]=True; rec["used_ts"]=now
    if rec.get("kind")=="reconnect":
        # Same PC reconnecting: return THAT desktop's existing token
        # (decrypted). Legacy hash-only token cannot be shown, so
        # rotate that same record — cameras keep token_id, no duplicate.
        tok=next((r for r in cfg.get("agent_tokens",[])
                  if r["id"]==rec.get("token_id")),None)
        if not tok:
            audit_log(cfg,"agent_reconnect_fail",{"pair_id":rec["id"]})
            save_config(cfg)
            return generic,403
        plain=decrypt_token(cfg,tok.get("token_enc","")) \
            if tok.get("token_enc") else None
        rotated=False
        if not plain:
            plain=_new_plain_token(cfg,tok); rotated=True
            tok["rotated"]=time.strftime("%Y-%m-%d %H:%M:%S")
        bound=list(rec.get("camera_ids") or
                   [c["id"] for c in cfg.get("cameras",[])
                    if c.get("agent_token_id")==tok["id"]])
        tok["reconnect_bound_camera_ids"]=bound
        tok["hostname"]=(data.get("hostname") or tok.get("hostname",""))[:80]
        tok["os"]=(data.get("os") or tok.get("os",""))[:80]
        tok["agent_version"]=(data.get("agent_version")
                              or tok.get("agent_version",""))[:30]
        audit_log(cfg,"agent_reconnect_redeem",
                  {"pair_id":rec["id"],"token_id":tok["id"],
                   "label":tok.get("label",""),"rotated":rotated})
        save_config(cfg)
        return {"ok":True,"kind":"reconnect","rotated":rotated,
                "message":"Reconnected — this desktop's existing token "
                          "collected and saved. Its camera and "
                          "recordings are preserved (no duplicate).",
                "token":plain,"label":tok.get("label",""),
                "server":(base_url or "").rstrip("/"),
                "server_version":VERSION},200
    label=((data.get("label") or data.get("hostname") or rec.get("label")
            or "Desktop").strip()[:60] or "Desktop")
    tok,plain=create_agent_token(cfg,label)
    tok["hostname"]=(data.get("hostname") or "")[:80]
    tok["os"]=(data.get("os") or "")[:80]
    tok["agent_version"]=(data.get("agent_version") or "")[:30]
    audit_log(cfg,"agent_pair_redeem",{"pair_id":rec["id"],
                                       "token_id":tok["id"],"label":label})
    save_config(cfg)
    return {"ok":True,"kind":"pair",
            "message":"Paired — token collected and saved "
                                 "on this desktop.",
            "token":plain,"label":label,
            "server":(base_url or "").rstrip("/"),
            "server_version":VERSION},200

# ------------------------------------------- agent discovery / scan
# Identity (Rasel 30 Dec): an agent advertises mDNS
# _kirranvr-agent._tcp with TXT hostname, agent_id (random id, NOT a
# token), version, OS, camera names/count. Scan shows hostname / IP /
# agent_id short / camera / status unpaired|pending|paired. Ownership
# is proven only by pairing code/token (NVR stores token HASH per
# desktop); agent_id+hostname+IP identify reconnects. Token/password
# are NEVER broadcast. Manual IP probe reads public identity only
# from the agent's http://<ip>:8772/agent/status.
AGENT_IDENTITY_PORT=8772
def _dns_name(buf,off):
    labels=[]; jumped=False; end=off
    while off<len(buf):
        ln=buf[off]
        if ln==0:
            if not jumped: end=off+1
            break
        if ln&0xC0==0xC0:
            ptr=((ln&0x3F)<<8)|buf[off+1]
            if not jumped: end=off+2
            jumped=True; off=ptr; continue
        labels.append(buf[off+1:off+1+ln].decode(errors="replace"))
        off+=1+ln
    return ".".join(labels),end
def _dns_encode_name(name):
    out=b""
    for part in name.rstrip(".").split("."):
        b=part.encode(); out+=bytes([len(b)])+b
    return out+b"\x00"
def parse_mdns_response(buf,src_ip=""):
    """Parse PTR/SRV/TXT/A records into agent identity dicts."""
    try:
        qd,an,ns,ar=[int.from_bytes(buf[i:i+2],"big") for i in (4,6,8,10)]
    except Exception:
        return []
    off=12
    try:
        for _ in range(qd):
            _,off=_dns_name(buf,off); off+=4
        records=[]
        for _ in range(an+ns+ar):
            name,off=_dns_name(buf,off)
            if off+10>len(buf): break
            rtype=int.from_bytes(buf[off:off+2],"big")
            rdlen=int.from_bytes(buf[off+8:off+10],"big"); off+=10
            rdata=buf[off:off+rdlen]
            records.append((name,rtype,rdata,off)); off+=rdlen
    except Exception:
        return []
    agents={}
    def entry(key):
        return agents.setdefault(key,{"hostname":"","ip":src_ip,"agent_id":"",
            "agent_version":"","os":"","cameras":[],"source":"mdns"})
    for name,rtype,rdata,roff in records:
        if rtype==12:  # PTR -> instance
            inst,_=_dns_name(buf,roff); entry(inst)
        elif rtype==33 and len(rdata)>=6:  # SRV
            target,_=_dns_name(buf,roff+6)
            e=entry(name); e["hostname"]=target.replace(".local","")
            e["port"]=int.from_bytes(rdata[4:6],"big")
        elif rtype==16:  # TXT
            e=entry(name); i=0
            while i<len(rdata):
                ln=rdata[i]; txt=rdata[i+1:i+1+ln].decode(errors="replace"); i+=1+ln
                if "=" in txt:
                    k,v=txt.split("=",1)
                    if k=="agent_id": e["agent_id"]=v[:80]
                    elif k=="hostname": e["hostname"]=v[:80]
                    elif k=="version": e["agent_version"]=v[:30]
                    elif k=="os": e["os"]=v[:80]
                    elif k=="cameras": e["cameras"]=[c for c in v.split(",") if c][:16]
        elif rtype==1 and len(rdata)==4:  # A
            ip=".".join(str(b) for b in rdata)
            for e in agents.values():
                if e.get("hostname") and name.startswith(e["hostname"]):
                    e["ip"]=ip
            if not agents: entry(name)["ip"]=ip
    out=[]
    for e in agents.values():
        if e.get("agent_id") or e.get("hostname"):
            e["agent_id_short"]=(e.get("agent_id") or "")[:8]
            out.append(e)
    return out
def mdns_scan_agents(timeout=2.5):
    """Query _kirranvr-agent._tcp.local; [] when mDNS unavailable."""
    found={}
    try:
        sock=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        sock.settimeout(0.4)
        q=(b"\x00\x00\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00"
           +_dns_encode_name("_kirranvr-agent._tcp.local")
           +b"\x00\x0c\x80\x01")
        sock.sendto(q,("224.0.0.251",5353))
        end=time.time()+timeout
        while time.time()<end:
            try:
                buf,addr=sock.recvfrom(65535)
            except socket.timeout:
                continue
            for e in parse_mdns_response(buf,addr[0]):
                found[e.get("agent_id") or e.get("ip") or e.get("hostname")]=e
        sock.close()
    except Exception:
        return []
    return list(found.values())
def probe_agent_ip(ip,timeout=1.2):
    """Manual IP probe: public identity only, no token/password."""
    ip=str(ip or "").strip()
    try:
        ipaddress.ip_address(ip)
    except Exception:
        return None
    try:
        with urllib.request.urlopen(
                f"http://{ip}:{AGENT_IDENTITY_PORT}/agent/status",
                timeout=timeout) as r:
            data=json.loads(r.read(65536) or b"{}")
    except Exception:
        return None
    if data.get("app")!="kirranvr-agent": return None
    return {"hostname":str(data.get("hostname") or "")[:80],"ip":ip,
            "agent_id":str(data.get("agent_id") or "")[:80],
            "agent_id_short":str(data.get("agent_id") or "")[:8],
            "agent_version":str(data.get("version") or "")[:30],
            "os":str(data.get("os") or "")[:80],
            "cameras":[str(c)[:80] for c in (data.get("cameras") or [])][:16],
            "camera_count":int(data.get("camera_count") or len(data.get("cameras") or [])),
            "status_hint":str(data.get("status") or "")[:30],
            "source":"manual-probe"}
def _agent_pairing_status(cfg,found):
    for rec in cfg.get("agent_tokens",[]):
        pub=public_agent_token(rec,cfg)
        if found.get("agent_id") and pub.get("agent_id")==found["agent_id"]:
            return "pending" if pub["pending_cameras"] else "paired",pub
        if found.get("ip") and pub.get("ip")==found["ip"] and \
                found.get("hostname") and pub.get("hostname")==found["hostname"]:
            return "pending" if pub["pending_cameras"] else "paired",pub
    return "unpaired",None
def scan_agents(cfg,manual_ip="",probe_fn=None,mdns_fn=None):
    """Known (paired/pending) + mDNS-discovered + LAN identity probe.
    LAN probe only touches the agent identity port 8772 on the local
    /24 and reads public identity — never credentials."""
    results={}; 
    for rec in cfg.get("agent_tokens",[]):
        pub=public_agent_token(rec,cfg)
        key=pub.get("agent_id") or ("token:"+rec["id"])
        results[key]={"hostname":pub["hostname"] or pub["label"],
            "ip":pub["ip"],"agent_id":pub["agent_id"],
            "agent_id_short":pub["agent_id_short"],
            "agent_version":pub["agent_version"],"os":pub["os"],
            "cameras":pub["cameras"]+[c["name"] for c in pub["pending_cameras"]],
            "status":pub["pairing_status"],"connection":pub["status"],
            "last_seen":pub["last_seen"],"next_step":pub["next_step"],
            "token_id":rec["id"],"source":"known"}
    discovered=list((mdns_fn or mdns_scan_agents)())
    if manual_ip:
        one=(probe_fn or probe_agent_ip)(manual_ip)
        if one: discovered.append(one)
    else:
        # LAN /24 identity-port probe (concurrent, short timeout).
        lan=_lan_ip(); hosts=[]
        try:
            net=ipaddress.ip_network(lan+"/24",strict=False)
            hosts=[str(h) for h in net.hosts() if str(h)!=lan]
        except Exception:
            hosts=[]
        probe=probe_fn or probe_agent_ip
        if hosts:
            with ThreadPoolExecutor(max_workers=32) as ex:
                for one in ex.map(lambda h: probe(h,0.35),hosts):
                    if one: discovered.append(one)
    for found in discovered:
        status,pub=_agent_pairing_status(cfg,found)
        found=dict(found); found["status"]=status
        found.setdefault("connection","discovered")
        found["next_step"]=(
            "Unpaired agent found. Pair it: Pair new desktop above, then enter the code in that agent (tray → Configure). Identity alone never adds a camera."
            if status=="unpaired" else
            (pub or {}).get("next_step",""))
        if pub: found["token_id"]=pub["id"]
        key=found.get("agent_id") or found.get("ip") or found.get("hostname")
        if key in results:
            results[key].update({k:v for k,v in found.items() if v})
            results[key]["source"]="known+discovered"
        else:
            results[key]=found
    return sorted(results.values(),
                  key=lambda x:(x.get("status")!="pending",
                                x.get("hostname") or x.get("ip") or ""))
def approve_agent_camera(cfg,token_id,device_id):
    """Admin approves a pending desktop camera in KirraNVR. Creates /
    enables the camera listing; frames still need desktop confirmation."""
    rec=next((r for r in cfg.get("agent_tokens",[]) if r["id"]==token_id),None)
    if not rec: return {"ok":False,"error":"Desktop not found"}
    pend=next((c for c in rec.get("pending_cameras",[])
               if c.get("device_id")==device_id),None)
    existing=_agent_camera(cfg,rec,device_id)
    if existing:
        existing["enabled"]=True; existing["approved_in_nvr"]=True
        rec["pending_cameras"]=[c for c in rec.get("pending_cameras",[])
                                if c.get("device_id")!=device_id]
        audit_log(cfg,"agent_camera_approve",{"camera_id":existing["id"],
            "camera_name":existing["name"],"token_id":rec["id"]})
        save_config(cfg)
        return {"ok":True,"camera":public_camera(existing),
                "message":f"Camera '{existing['name']}' approved and enabled. On that desktop press Confirm & add camera to start streaming."}
    if not pend:
        return {"ok":False,"error":"No pending camera with that device — ask the agent to Detect cameras, then scan again."}
    hostname=rec.get("hostname") or rec.get("label") or "Desktop"
    cam,err=validate_camera({
        "name":pend.get("name") or f"{hostname} webcam",
        "brand":"Desktop webcam","host":hostname,
        "location":pend.get("location",""),
        "source_type":"desktop_agent","agent_id":rec.get("agent_id") or rec["id"],
        "agent_device_id":device_id,
        "agent_device_name":pend.get("name",""),
        "agent_confirmed":False,"approved_in_nvr":True,
        "record_mode":"off","retention_days":cfg.get("retention_days",14),
        "enabled":True})
    if err: return {"ok":False,"error":err}
    cam["agent_token_id"]=rec["id"]; cam["approved_in_nvr"]=True
    cfg["cameras"].append(cam)
    rec["pending_cameras"]=[c for c in rec.get("pending_cameras",[])
                            if c.get("device_id")!=device_id]
    rec["cameras"]=[c["name"] for c in cfg["cameras"]
                    if c.get("agent_token_id")==rec["id"]]
    audit_log(cfg,"agent_camera_approve",{"camera_id":cam["id"],
        "camera_name":cam["name"],"token_id":rec["id"]})
    save_config(cfg)
    return {"ok":True,"camera":public_camera(cam),
            "message":f"Camera '{cam['name']}' added to KirraNVR. On that desktop: tray → Configure → Detect cameras → tick I confirm → Confirm & add camera, then it streams to Live view."}
def agent_token_action(data,session=None,client_ip="",base_url=""):
    cfg=load_config(); act=data.get("action","")
    if act=="create":
        rec,plain=create_agent_token(cfg,data.get("label",""))
        save_config(cfg)
        return {"ok":True,"message":"Desktop Agent token created — copy it now, or use Show existing later with your admin password.",
                "token":plain,"agent_token":public_agent_token(rec,cfg)}
    if act=="pair_create":
        rec,code=create_pairing_code(cfg,data.get("label",""))
        save_config(cfg)
        return {"ok":True,"kind":"pair",
                "message":"Pairing code created — enter it in "
                                     "the Desktop Agent within 10 minutes.",
                "pairing_code":code,"expires_in_s":PAIR_CODE_TTL,
                "agent_url":(base_url or "").rstrip("/")}
    if act=="reconnect_create":
        tok=next((r for r in cfg.get("agent_tokens",[])
                  if r["id"]==data.get("id")),None)
        if not tok: return {"ok":False,"error":"Token not found"}
        rec,code=create_pairing_code(cfg,tok.get("label",""),
                                      token_id=tok["id"],kind="reconnect")
        save_config(cfg)
        return {"ok":True,"kind":"reconnect","label":tok.get("label",""),
                "message":f"Reconnect code for {tok.get('label','this PC')} "
                          "created — enter it in the Desktop Agent "
                          "Collect token box within 10 minutes. The "
                          "agent collects this desktop's existing "
                          "token; its camera and recordings are "
                          "preserved (no duplicate).",
                "pairing_code":code,"expires_in_s":PAIR_CODE_TTL,
                "agent_url":(base_url or "").rstrip("/")}
    if act=="reveal":
        key=f"{(session or {}).get('username','?')}|{client_ip}"
        if _rate_limited(REVEAL_ATTEMPTS,key,5,300):
            return {"ok":False,"error":"Too many reveal attempts — wait "
                                        "a few minutes."}
        rec=next((r for r in cfg.get("agent_tokens",[])
                  if r["id"]==data.get("id")),None)
        if not rec: return {"ok":False,"error":"Token not found"}
        if not verify_admin_reveal(cfg,session,data.get("password","")):
            audit_log(cfg,"agent_token_reveal_fail",{"token_id":rec["id"]})
            save_config(cfg)
            mode=reveal_mode(cfg,session)
            return {"ok":False,"error":("Type SHOW TOKEN to confirm "
                    "(KirraNAS SSO sign-in has no local password)."
                    if mode=="sso-confirm" else
                    "Admin password incorrect — token not shown.")}
        if not rec.get("token_enc"):
            return {"ok":False,"error":"This token was created before "
                    "Show existing existed and cannot be shown — use "
                    "Generate NEW (replaces existing) and update that "
                    "desktop."}
        plain=decrypt_token(cfg,rec["token_enc"])
        if not plain:
            return {"ok":False,"error":"Token cannot be decrypted — "
                                        "Generate NEW instead."}
        audit_log(cfg,"agent_token_reveal",{"token_id":rec["id"],
                                            "label":rec.get("label","")})
        save_config(cfg)
        return {"ok":True,"token":plain,"auto_hide_s":60,
                "message":"Token shown — it hides again in 60 seconds."}
    if act=="rotate":
        rec=next((r for r in cfg.get("agent_tokens",[])
                  if r["id"]==data.get("id")),None)
        if not rec: return {"ok":False,"error":"Token not found"}
        plain=_new_plain_token(cfg,rec)
        rec["rotated"]=time.strftime("%Y-%m-%d %H:%M:%S")
        audit_log(cfg,"agent_token_rotate",{"token_id":rec["id"],
                                            "label":rec.get("label","")})
        save_config(cfg)
        return {"ok":True,"token":plain,
                "message":"NEW token generated — the old token no "
                          "longer works. Update that desktop now.",
                "agent_token":public_agent_token(rec,cfg)}
    if act=="revoke":
        rec=next((r for r in cfg.get("agent_tokens",[]) if r["id"]==data.get("id")),None)
        if not rec: return {"ok":False,"error":"Token not found"}
        cfg["agent_tokens"]=[r for r in cfg["agent_tokens"] if r["id"]!=rec["id"]]
        AGENT_LIVE.pop(rec["id"],None)
        audit_log(cfg,"agent_token_revoke",{"token_id":rec["id"],"label":rec.get("label","")})
        save_config(cfg)
        return {"ok":True,"message":"Token revoked — that desktop can no longer connect."}
    if act=="list":
        return {"ok":True,"agent_tokens":[public_agent_token(r,cfg)
                                          for r in cfg.get("agent_tokens",[])],
                "agent_panel":agent_panel_info(cfg,base_url,session)}
    return {"ok":False,"error":"Unknown action"}
def _pending_from_devices(devices):
    out=[]
    for dev in (devices or [])[:16]:
        if not isinstance(dev,dict): continue
        did=str(dev.get("device_id") or dev.get("name") or "")[:120]
        if did: out.append({"device_id":did,
            "name":str(dev.get("name") or "Desktop webcam")[:80],
            "location":str(dev.get("location") or "")[:80]})
    return out
def _agent_touch(cfg,rec,data,save=False,client_ip=""):
    now=time.strftime("%Y-%m-%d %H:%M:%S")
    live=AGENT_LIVE.setdefault(rec["id"],{})
    live.update(ts=time.time(),last_seen=now,hostname=(data.get("hostname") or live.get("hostname",""))[:80],
                os=(data.get("os") or live.get("os",""))[:80],
                agent_id=str(data.get("agent_id") or live.get("agent_id",""))[:80],
                ip=str(client_ip or data.get("ip") or live.get("ip",""))[:45],
                agent_version=(data.get("agent_version") or live.get("agent_version",""))[:30])
    if save or rec.get("last_seen","")[:13]!=now[:13]:
        rec.update(last_seen=now,hostname=live["hostname"],os=live["os"],
                   agent_id=live["agent_id"],ip=live["ip"],
                   agent_version=live["agent_version"])
        save_config(cfg)
def _find_desktop_camera(cfg,rec,agent_id,device_id,dev,hostname):
    """Reconnect identity matching, in order. Returns (cam, how,
    conflict_cam). Same PC must never duplicate its camera:
    (a) this desktop's token + device, (b) same agent install + device
    (token pasted/rotated on same install), (c) cameras bound to this
    token by a Reconnect-this-PC code (device id may have changed
    format after reinstall; match by bound id + device name/hostname),
    (d) same hostname + device under another token: if that token was
    revoked, reassign preserving id/recordings; if still active it is
    a conflict — never silently duplicate or hijack another desktop."""
    cams=[c for c in cfg.get("cameras",[])
          if c.get("source_type")=="desktop_agent"]
    for c in cams:  # (a)
        if c.get("agent_token_id")==rec["id"] and \
                c.get("agent_device_id")==device_id:
            return c,"token+device",None
    for c in cams:  # (b)
        if agent_id and c.get("agent_id")==agent_id and \
                c.get("agent_device_id")==device_id:
            return c,"agent+device",None
    bound=set(rec.get("reconnect_bound_camera_ids") or [])
    if bound:  # (c)
        dev_name=str(dev.get("name") or "").strip().lower()
        for c in cams:
            if c["id"] not in bound: continue
            if c.get("agent_device_id")==device_id or \
                    (dev_name and dev_name in (
                        str(c.get("agent_device_name") or "").lower(),
                        str(c.get("name") or "").lower())) or \
                    (hostname and hostname.lower() in (
                        str(c.get("host") or "").lower(),
                        str(c.get("ip") or "").lower())):
                return c,"reconnect-bound",None
    if hostname:  # (d)
        for c in cams:
            if c.get("agent_device_id")!=device_id: continue
            if hostname.lower() not in (str(c.get("host") or "").lower(),
                                        str(c.get("ip") or "").lower()):
                continue
            old_id=c.get("agent_token_id") or ""
            old=next((r for r in cfg.get("agent_tokens",[])
                      if r["id"]==old_id),None)
            if old is None:
                return c,"revoked-reassign",None
            if old["id"]!=rec["id"]:
                return None,"conflict",c
    return None,"",None
def agent_register(rec,data,client_ip=""):
    """Register/heartbeat from a Desktop Agent. Cameras are only created
    when the desktop user confirmed (confirmed=true from the agent GUI /
    explicit CLI flag). Idempotent by token/agent/bound-reconnect
    identity + device — a fresh install on the same PC (new agent_id)
    reuses the same camera id/recordings, never a duplicate."""
    cfg=load_config()
    rec=next((r for r in cfg.get("agent_tokens",[]) if r["id"]==rec["id"]),None)
    if not rec: return {"ok":False,"error":"Token revoked"},401
    _agent_touch(cfg,rec,data,save=True,client_ip=client_ip)
    agent_id=(data.get("agent_id") or rec["id"])[:80]
    hostname=str(data.get("hostname") or "")[:80]
    devices=data.get("cameras") or []
    if devices and not data.get("confirmed"):
        # Identity is proven by the token; remember the detected camera
        # as PENDING so the admin can see/approve it in KirraNVR instead
        # of it silently vanishing. No frames stream until the desktop
        # user also confirms there.
        rec["pending_cameras"]=_pending_from_devices(devices)
        rec["agent_id"]=agent_id
        audit_log(cfg,"agent_camera_pending",{"token_id":rec["id"],
            "cameras":[c["name"] for c in rec["pending_cameras"]]})
        save_config(cfg)
        return {"ok":False,"error":"confirmation_required",
                "message":"Camera is pending in KirraNVR Sources → 💻 Desktop Agents. Approve it there, and Confirm on this desktop before streaming.",
                "pending_cameras":rec["pending_cameras"]},403
    # Pre-check every device first: a conflict creates/updates nothing.
    plan=[]
    for dev in devices[:16]:
        device_id=str(dev.get("device_id") or dev.get("name") or "")[:120]
        if not device_id: continue
        existing,how,conflict=_find_desktop_camera(
            cfg,rec,agent_id,device_id,dev,hostname)
        if conflict is not None:
            old=next((r for r in cfg.get("agent_tokens",[])
                      if r["id"]==conflict.get("agent_token_id")),{})
            audit_log(cfg,"agent_camera_conflict",
                      {"camera_id":conflict["id"],
                       "camera_name":conflict.get("name",""),
                       "token_id":rec["id"]})
            save_config(cfg)
            return {"ok":False,"error":"desktop_conflict",
                    "message":f"This PC/camera already belongs to desktop "
                              f"'{old.get('label','another desktop')}' in "
                              f"KirraNVR (camera '{conflict.get('name','')}'). "
                              "Do not pair it as a new desktop — use "
                              "Sources → 💻 Desktop Agents → Reconnect this "
                              "PC on that desktop's card, or revoke its "
                              "old token first if this is a replacement PC. "
                              "Nothing was duplicated."},409
        plan.append((dev,device_id,existing,how))
    out=[]
    for dev,device_id,existing,how in plan:
        record=bool(dev.get("record",data.get("record",False)))
        if existing:
            changed=(existing.get("agent_id")!=agent_id or
                     existing.get("agent_token_id")!=rec["id"] or
                     existing.get("agent_device_id")!=device_id)
            # Preserve id/name/recordings/layout/record settings; only
            # identity fields move to the (re)installed agent.
            existing["agent_id"]=agent_id
            existing["agent_token_id"]=rec["id"]
            existing["agent_device_id"]=device_id
            existing["agent_confirmed"]=True
            existing["main_rtsp"]=f"desktop://{agent_id}/{device_id}"
            if hostname:
                existing["host"]=hostname; existing["ip"]=hostname
            if dev.get("name"):
                existing["agent_device_name"]=str(dev["name"])[:80]
            if dev.get("location"):
                existing["location"]=str(dev["location"])[:80]
            _mic=dev.get("microphone") or {}
            existing["microphone_enabled"]=bool(_mic.get("enabled"))
            existing["microphone_muted"]=bool(_mic.get("muted"))
            existing["microphone_name"]=str(_mic.get("name") or "")[:80]
            if dev.get("stream_profile") in ("low","balanced","high","original"):
                existing["stream_profile"]=dev["stream_profile"]
            if dev.get("record_profile") in ("low","balanced","high","original"):
                existing["record_profile"]=dev["record_profile"]
            bound=list(rec.get("reconnect_bound_camera_ids") or [])
            if existing["id"] in bound:
                bound.remove(existing["id"])
                rec["reconnect_bound_camera_ids"]=bound
            if changed:
                audit_log(cfg,"agent_camera_reconnect",
                          {"camera_id":existing["id"],
                           "camera_name":existing.get("name",""),
                           "token_id":rec["id"],"match":how})
            out.append(public_camera(existing)); continue
        cam,err=validate_camera({
            "name":dev.get("name") or f"{hostname or 'Desktop'} webcam",
            "brand":"Desktop webcam","host":hostname,
            "location":dev.get("location") or data.get("location",""),
            "source_type":"desktop_agent","agent_id":agent_id,
            "agent_device_id":device_id,
            "agent_device_name":str(dev.get("name") or "")[:80],
            "agent_confirmed":True,
            "record_mode":"always" if record else "off",
            "retention_days":cfg.get("retention_days",14),"enabled":True})
        if err: continue
        cam["agent_token_id"]=rec["id"]
        _mic=dev.get("microphone") or {}
        cam["microphone_enabled"]=bool(_mic.get("enabled"))
        cam["microphone_muted"]=bool(_mic.get("muted"))
        cam["microphone_name"]=str(_mic.get("name") or "")[:80]
        cam["stream_profile"]=dev.get("stream_profile") if dev.get("stream_profile") in ("low","balanced","high","original") else "balanced"
        cam["record_profile"]=dev.get("record_profile") if dev.get("record_profile") in ("low","balanced","high","original") else "high"
        cfg["cameras"].append(cam)
        audit_log(cfg,"agent_camera_register",{"camera_id":cam["id"],
            "camera_name":cam["name"],"token_id":rec["id"]})
        out.append(public_camera(cam))
    done={c.get("device_id") for c in out}
    rec["pending_cameras"]=[c for c in rec.get("pending_cameras",[])
                            if c.get("device_id") not in done]
    for r in cfg.get("agent_tokens",[]):
        r["cameras"]=[c["name"] for c in cfg["cameras"]
                      if c.get("agent_token_id")==r["id"]]
    save_config(cfg)
    for _c in cfg["cameras"]:
        _r=RECORDERS.get(_c["id"])
        if isinstance(_r,DesktopRecorder) and _r.poll() is None and \
                bool(getattr(_r,"audio_enabled",False)) != bool(_c.get("microphone_enabled")):
            stop_recording(_c["id"]); start_recording(_c,cfg)
    return {"ok":True,"message":"Desktop Agent connected.","cameras":out,
            "server_version":VERSION},200
def agent_heartbeat(rec,data,client_ip=""):
    cfg=load_config()
    rec=next((r for r in cfg.get("agent_tokens",[]) if r["id"]==rec["id"]),None)
    if not rec: return {"ok":False,"error":"Token revoked"},401
    _agent_touch(cfg,rec,data,client_ip=client_ip)
    if data.get("cameras") and not data.get("confirmed"):
        pend=_pending_from_devices(data.get("cameras"))
        known={c.get("agent_device_id") for c in cfg["cameras"]
               if c.get("agent_token_id")==rec["id"]}
        rec["pending_cameras"]=[c for c in pend if c["device_id"] not in known]
        if data.get("agent_id"): rec["agent_id"]=str(data["agent_id"])[:80]
        save_config(cfg)
    cams=[{"id":c["id"],"name":c["name"],"device_id":c.get("agent_device_id",""),
           "enabled":c.get("enabled",True),"record_mode":c.get("record_mode","off")}
          for c in cfg["cameras"] if c.get("agent_token_id")==rec["id"]]
    return {"ok":True,"cameras":cams,"server_version":VERSION},200
def _agent_camera(cfg,rec,device_id):
    return next((c for c in cfg["cameras"]
                 if c.get("source_type")=="desktop_agent"
                 and c.get("agent_token_id")==rec["id"]
                 and c.get("agent_device_id")==device_id),None)
def agent_set_state(rec,data):
    cfg=load_config(); cam=_agent_camera(cfg,rec,str(data.get("device_id") or ""))
    if not cam: return {"ok":False,"error":"Desktop camera not registered"},404
    state=data.get("state") if data.get("state") in ("live","paused","stopped") else "live"
    fr=DESKTOP_FRAMES.setdefault(cam["id"],{})
    fr["state"]=state
    if state in ("paused","stopped"):
        fr.pop("jpeg",None)   # privacy: drop the last frame immediately
        DESKTOP_AUDIO.pop(cam["id"],None)  # and any buffered mic audio
        if cam["id"] in RECORDERS: stop_recording(cam["id"])
    return {"ok":True,"state":state},200
def _jpeg_size(jpeg):
    i=2
    while i+9<len(jpeg):
        if jpeg[i]!=0xFF: i+=1; continue
        marker=jpeg[i+1]
        if marker in (0xC0,0xC1,0xC2):
            h=(jpeg[i+5]<<8)+jpeg[i+6]; w=(jpeg[i+7]<<8)+jpeg[i+8]
            return w,h
        if marker in (0xD8,0x01) or 0xD0<=marker<=0xD7: i+=2; continue
        ln=(jpeg[i+2]<<8)+jpeg[i+3]; i+=2+ln
    return 0,0
def agent_ingest_frame(rec,device_id,jpeg,frame_ts=0,profile=""):
    if not jpeg or len(jpeg)>AGENT_FRAME_MAX:
        return {"ok":False,"error":"Frame too large (max 2 MB)"},413
    if jpeg[:2]!=b"\xff\xd8" or jpeg[-2:]!=b"\xff\xd9":
        return {"ok":False,"error":"Frame must be a JPEG image"},400
    now=time.time()
    times=[t for t in AGENT_FRAME_TIMES.get(rec["id"],[]) if now-t<1.0]
    if len(times)>=AGENT_FRAME_RATE:
        AGENT_FRAME_TIMES[rec["id"]]=times
        return {"ok":False,"error":"Frame rate limit — slow down"},429
    times.append(now); AGENT_FRAME_TIMES[rec["id"]]=times
    cfg=load_config(); cam=_agent_camera(cfg,rec,device_id)
    if not cam: return {"ok":False,"error":"Desktop camera not registered — register first"},404
    if not cam.get("enabled",True):
        return {"ok":False,"error":"Camera is disabled in KirraNVR"},403
    fr=DESKTOP_FRAMES.setdefault(cam["id"],{})
    if fr.get("state") in ("paused","stopped"):
        return {"ok":False,"error":"Camera is paused on the desktop"},409
    fr.update(jpeg=jpeg,ts=now,state="live")
    win=[x for x in fr.get("win",[]) if now-x[0]<5]
    win.append((now,len(jpeg))); fr["win"]=win
    w,h=_jpeg_size(jpeg)
    fr["stats"]={"width":w,"height":h,
        "resolution":f"{w}×{h}" if w else "",
        "fps":round(len(win)/max(1.0,min(5.0,now-win[0][0]+0.001)),1) if len(win)>1 else 0,
        "kbps":round(sum(x[1] for x in win)*8/max(1.0,min(5.0,now-win[0][0]+0.001))/1000),
        "latency_ms":round(max(0.0,(now-frame_ts))*1000) if frame_ts else 0,
        "profile":profile or cam.get("stream_profile","balanced")}
    return {"ok":True,"camera_id":cam["id"]},200

def agent_ingest_audio(rec,device_id,pcm,seq=0):
    """Opt-in mic PCM (s16le 16kHz mono) from Desktop Agent. Server
    enforces the desktop's opt-in: rejected unless microphone_enabled
    in config, unmuted, camera enabled and not paused."""
    if not pcm or len(pcm)>AGENT_AUDIO_MAX or len(pcm)%2:
        return {"ok":False,"error":"Audio chunk must be s16le PCM, max 64 KB"},413
    cfg=load_config(); cam=_agent_camera(cfg,rec,device_id)
    if not cam: return {"ok":False,"error":"Desktop camera not registered — register first"},404
    if not cam.get("enabled",True):
        return {"ok":False,"error":"Camera is disabled in KirraNVR"},403
    if not cam.get("microphone_enabled"):
        return {"ok":False,"error":"Microphone recording is OFF for this desktop (opt-in, default OFF)"},403
    if cam.get("microphone_muted"):
        return {"ok":False,"error":"Microphone is muted on the desktop"},409
    fr=DESKTOP_FRAMES.get(cam["id"],{})
    if fr.get("state") in ("paused","stopped"):
        return {"ok":False,"error":"Camera is paused on the desktop"},409
    now=time.time()
    au=DESKTOP_AUDIO.setdefault(cam["id"],{"chunks":[],"ts":0,"seq":0})
    au["seq"]=int(seq or au["seq"]+1); au["ts"]=now
    au["chunks"].append((au["seq"],now,pcm))
    au["chunks"]=[c for c in au["chunks"] if now-c[1]<60][-600:]
    return {"ok":True,"camera_id":cam["id"],"mic_live":True},200

def wav_stream_header(rate=MIC_SAMPLE_RATE):
    import struct as _s
    return (b"RIFF"+_s.pack("<I",0x7fffffff)+b"WAVEfmt "+_s.pack("<IHHIIHH",16,1,1,rate,rate*2,2,16)
            +b"data"+_s.pack("<I",0x7fffffff))

def make_preview(url, username="", password="", sub_rtsp="", snapshot_url="", name="Camera"):
    now=time.time()
    for k in [k for k,v in PREVIEWS.items() if v["exp"]<now]: PREVIEWS.pop(k,None)
    token=secrets.token_urlsafe(24)
    PREVIEWS[token]={"exp":now+300,"cam":{"name":name or "Camera","main_rtsp":url,
      "sub_rtsp":sub_rtsp or "","snapshot_url":snapshot_url or "",
      "username":username or "","password":password or ""}}
    return f"/api/preview/{token}/live"
def preview_cam(token):
    rec=PREVIEWS.get(token)
    if not rec or rec["exp"]<time.time():
        PREVIEWS.pop(token,None); return None
    return rec["cam"]
def test_stream(url, username="", password="", sub_rtsp="", snapshot_url="", name="Camera"):
    """Probe an RTSP URL: OPTIONS + ffmpeg frame grab if available."""
    if (url or "").startswith("desktop://"):
        return {"ok":True,"message":"💻 Desktop Agent camera — live frames come from the agent on that computer (pause/stop there for privacy)."}
    if DEMO:
        return {"ok":True,"message":"DEMO: stream looks good (simulated)","codec":"h264","resolution":"1920x1080","preview_url":(pv:=make_preview(url,username,password,sub_rtsp,snapshot_url,name)),"preview_snapshot_url":pv.replace("/live","/snapshot")}
    full = url
    if username and "@" not in url.split("://",1)[1].split("/",1)[0]:
        full = rtsp_url(url.replace("{host}",""), "", username, password) if False else \
               url.replace("rtsp://", f"rtsp://{quote(username,safe='')}:{quote(password,safe='')}@",1)
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        try:
            r = subprocess.run([ffprobe,"-v","error","-rtsp_transport","tcp",
                "-show_entries","stream=codec_name,width,height","-of","json",full],
                capture_output=True,text=True,timeout=12)
            info = json.loads(r.stdout or "{}")
            streams = info.get("streams",[])
            if streams:
                s = streams[0]
                return {"ok":True,"message":"✅ Stream works — live preview below","codec":s.get("codec_name"),
                        "resolution":f"{s.get('width')}x{s.get('height')}",
                        "preview_url":(pv:=make_preview(url,username,password,sub_rtsp,snapshot_url,name)),"preview_snapshot_url":pv.replace("/live","/snapshot")}
            err=r.stderr or ""
            if "401" in err: return {"ok":False,"error":"Camera rejected the username/password (401). Use the camera-account credentials (Tapo app → Advanced → Camera Account), not your Tapo/cloud login."}
            return {"ok":False,"error":"No video stream found. Check credentials/path. "+
                    (r.stderr.strip()[-200:] if r.stderr else "")}
        except Exception as ex:
            return {"ok":False,"error":f"Probe failed: {ex}"}
    m = re.match(r"rtsp://([^:/@]+)(?::(\d+))?", url)
    if m:
        ok, line = _rtsp_options(m.group(1), int(m.group(2) or 554))
        out={"ok":ok,"message":(line or "RTSP port answered")+" — live preview below" if ok else "No RTSP answer"}
        if ok:
            pv=make_preview(url,username,password,sub_rtsp,snapshot_url,name); out["preview_url"]=pv; out["preview_snapshot_url"]=pv.replace("/live","/snapshot")
        return out
    return {"ok":False,"error":"Invalid RTSP URL"}


# ---------------------------------------------------------------- UX state
def demo_alerts():
    return [{"time":"18:42","camera":"Front Door","kind":"person","message":"Person detected (demo)"},
            {"time":"17:15","camera":"Driveway","kind":"motion","message":"Motion detected (demo)"},
            {"time":"09:03","camera":"Backyard","kind":"offline","message":"Camera offline 2 min (demo)"}]
def alerts_list(cfg=None):
    cfg=cfg or load_config()
    if DEMO: return demo_alerts()
    return cfg.get("alerts_log",[])
def save_layout(order, cols=2, rows=0):
    cfg=load_config(); ids=[c["id"] for c in cfg["cameras"]]
    order=[i for i in order if i in ids]+[i for i in ids if i not in order]
    try: cols=int(cols)
    except (TypeError,ValueError): cols=2
    try: rows=int(rows)
    except (TypeError,ValueError): rows=0
    # cols x rows wall (e.g. 6x4, 8x4, custom). rows=0 = all cameras,
    # rows flow; rows>0 = that many rows per page with paging.
    cfg["layout"]={"order":order,"cols":max(1,min(12,cols)),
                   "rows":max(0,min(12,rows))}
    cfg["cameras"].sort(key=lambda c: order.index(c["id"]))
    save_config(cfg); return {"ok":True,"layout":cfg["layout"]}
def ptz_action(cam_id, direction):
    if direction not in ("up","down","left","right","zoom-in","zoom-out","home","preset"):
        return {"ok":False,"error":"Unknown PTZ direction"}
    return {"ok":True,"placeholder":True,
      "message":f"PTZ {direction}: ONVIF PTZ control arrives phase 2 — controls shown so layout is ready."}
def timeline_markers(recordings):
    out=[]
    for r in recordings:
        m=re.search(r"_(\d{2})-(\d{2})", r.get("file",""))
        if m: out.append({"camera":r["camera"],"camera_id":r.get("camera_id",""),
            "hour":int(m.group(1))+int(m.group(2))/60,"file":r["file"],"url":r.get("url","")})
    return out

# ---------------------------------------------------------------- recording
def should_record(cam, when=None):
    if not cam.get("enabled",True) or cam.get("record_mode")=="off": return False
    if cam.get("record_mode")=="schedule":
        hour = (when or time.localtime()).tm_hour
        return hour in cam.get("schedule_hours",list(range(24)))
    return True   # always + motion (motion gating is phase 2; record meanwhile)

def recording_dir(cfg, cam):
    # record_dir is pinned at add/first-edit so renaming a camera never
    # orphans its recordings/history.
    safe = re.sub(r"[^A-Za-z0-9_-]+","-",
                  cam.get("record_dir") or cam["name"]).strip("-") or cam["id"]
    return Path(cfg.get("storage_path","/srv/kirranvr")) / safe

def _redact(text):
    return re.sub(r"rtsp://[^@\s]*@", "rtsp://***@", text or "")

def probe_codecs(url):
    """(video_codec, audio_codec, error) via ffprobe — decides MP4-safe audio handling.
    Tapo/Dahua audio is often pcm_alaw, which MP4 cannot copy (ffmpeg exits
    instantly, leaving 0-byte segments); such audio is transcoded to AAC."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe: return None, None, ""
    try:
        r = subprocess.run([ffprobe,"-v","error","-rtsp_transport","tcp","-timeout","8000000",
            "-show_entries","stream=codec_type,codec_name","-of","json",url],
            capture_output=True,text=True,timeout=15)
        streams = json.loads(r.stdout or "{}").get("streams",[])
        v = next((x["codec_name"] for x in streams if x.get("codec_type")=="video"), None)
        a = next((x["codec_name"] for x in streams if x.get("codec_type")=="audio"), None)
        if v: return v, a, ""
        err = _redact(r.stderr or "")
        if "401" in err: return None, None, "Camera rejected the username/password (401) — use the camera-account credentials."
        return None, None, "No video stream answered. " + err.strip()[-200:]
    except Exception as ex:
        return None, None, f"Stream probe failed: {ex}"

def record_cmd(ffmpeg, url, out, audio_codec, quality="original"):
    if quality not in RECORD_QUALITIES: quality = "original"
    if audio_codec in ("aac","mp3") and quality=="original":
        audio = ["-map","0:a:0?","-c:a","copy"]
    elif audio_codec: audio = ["-map","0:a:0?","-c:a","aac","-b:a","64k"]
    else: audio = ["-an"]
    if quality=="h265":
        video = ["-c:v","libx265","-preset","veryfast","-crf","28",
                 "-maxrate","1500k","-bufsize","3000k","-pix_fmt","yuv420p",
                 "-tag:v","hvc1","-force_key_frames","expr:gte(t,n_forced*10)"]
    elif quality=="web720":
        video = ["-vf","scale=-2:'min(720,ih)'","-c:v","libx264","-preset","veryfast",
                 "-profile:v","high","-crf","26","-maxrate","800k","-bufsize","1600k",
                 "-pix_fmt","yuv420p","-force_key_frames","expr:gte(t,n_forced*10)"]
    else:
        video = ["-c:v","copy"]
    return [ffmpeg,"-hide_banner","-loglevel","error","-rtsp_transport","tcp",
        "-timeout","10000000","-i",url,"-map","0:v:0"] + audio + video + [
        "-f","segment","-segment_time","600","-segment_format","mp4",
        "-segment_format_options","movflags=+frag_keyframe+empty_moov+default_base_moof",
        "-reset_timestamps","1","-strftime","1",str(out/"%Y-%m-%d_%H-%M-%S.mp4")]
def encoder_available(ffmpeg, encoder):
    try:
        r=subprocess.run([ffmpeg,"-hide_banner","-encoders"],capture_output=True,text=True,timeout=10)
        return encoder in (r.stdout or "")
    except Exception: return False

def _rec_fail(cam, error):
    now = time.time()
    b = REC_BACKOFF.get(cam["id"], {"delay":60})
    delay = min(900, b.get("delay",60)*2) if cam["id"] in REC_BACKOFF else 60
    REC_BACKOFF[cam["id"]] = {"next_try":now+delay, "delay":delay}
    h = REC_HEALTH.setdefault(cam["id"], {"restarts":0})
    h.update(state="error", last_error=error, since=now, retry_in_s=delay)
    h["restarts"] = h.get("restarts",0)+1
    return {"ok":False,"error":error}

def desktop_record_cmd(ffmpeg,out,fps=5,audio=False,audio_fd=3):
    """MJPEG frames piped from the Desktop Agent frame buffer into the
    same 10-minute MP4 segment machinery as RTSP cameras. With opt-in
    microphone: PCM pipe -> AAC 64k synced (silence-filled on gaps)."""
    cmd=[ffmpeg,"-hide_banner","-loglevel","error","-f","image2pipe",
        "-c:v","mjpeg","-framerate",str(fps),"-i","-"]
    if audio:
        cmd+=["-f","s16le","-ar",str(MIC_SAMPLE_RATE),"-ac","1",
              "-i",f"pipe:{audio_fd}",
              "-filter_complex",
              "[0:v]scale='min(1280,iw)':-2,format=yuv420p[v];"
              "[1:a]aresample=async=1:first_pts=0[a]",
              "-map","[v]","-map","[a]",
              "-c:a","aac","-b:a","64k","-ar","16000"]
        return cmd+[
        "-c:v","libx264","-preset","veryfast","-crf","26","-maxrate","1500k",
        "-bufsize","3000k","-g",str(fps*10),
        "-f","segment","-segment_time","600","-segment_format","mp4",
        "-segment_format_options","movflags=+frag_keyframe+empty_moov+default_base_moof",
        "-reset_timestamps","1","-strftime","1",str(out/"%Y-%m-%d_%H-%M-%S.mp4")]
    cmd+=["-an"]
    return cmd+["-vf","scale='min(1280,iw)':-2,format=yuv420p",
        "-c:v","libx264","-preset","veryfast","-crf","26","-maxrate","1500k",
        "-bufsize","3000k","-g",str(fps*10),
        "-f","segment","-segment_time","600","-segment_format","mp4",
        "-segment_format_options","movflags=+frag_keyframe+empty_moov+default_base_moof",
        "-reset_timestamps","1","-strftime","1",str(out/"%Y-%m-%d_%H-%M-%S.mp4")]
def _desktop_frame_for_recording(cam_id,now=None):
    fr=DESKTOP_FRAMES.get(cam_id,{})
    if fr.get("state") in ("paused","stopped") or not fr.get("jpeg"): return None
    if (now or time.time())-fr.get("ts",0)>15: return None
    return fr["jpeg"]
class DesktopRecorder:
    """Feeds latest agent frames to ffmpeg at a steady fps. Paused/stale
    frames are never written; privacy pause stops feeding at once."""
    def __init__(self,cam,proc,fps=5,audio_fd=None):
        self.cam=cam; self.proc=proc; self.fps=fps; self._stop=False
        self.audio_enabled=audio_fd is not None; self.audio_fd=audio_fd
        self.thread=threading.Thread(target=self._feed,daemon=True)
        self.audio_thread=threading.Thread(target=self._feed_audio,daemon=True)
    def start(self):
        self.thread.start()
        if self.audio_enabled: self.audio_thread.start()
        return self
    def _feed_audio(self):
        """Write mic PCM in arrival order; silence-fill gaps/mute so
        AAC stays in sync with video. Starts at recorder start."""
        start=time.time(); written=0; last_seq=0
        # skip audio buffered before this recorder started
        au=DESKTOP_AUDIO.get(self.cam["id"],{})
        last_seq=au.get("seq",0)
        fd=self.audio_fd
        try:
            while not self._stop and self.proc.poll() is None:
                au=DESKTOP_AUDIO.get(self.cam["id"],{})
                fresh=[c for c in au.get("chunks",[]) if c[0]>last_seq]
                for seq,ts,pcm in fresh:
                    if self._stop: break
                    os.write(fd,pcm); written+=len(pcm); last_seq=seq
                expect=int((time.time()-start)*MIC_BYTES_PER_SEC)//2*2
                if not self._stop and expect-written>9600:  # >0.3s: silence
                    fill=min(expect-written,32000)
                    os.write(fd,b"\x00"*fill); written+=fill
                time.sleep(0.05)
        except (OSError,TypeError):
            pass
    def poll(self): return self.proc.poll()
    def _feed(self):
        interval=1.0/self.fps
        while not self._stop and self.proc.poll() is None:
            jpeg=_desktop_frame_for_recording(self.cam["id"])
            if jpeg:
                try:
                    self.proc.stdin.write(jpeg); self.proc.stdin.flush()
                except (BrokenPipeError,OSError): break
            time.sleep(interval)
    def terminate(self):
        self._stop=True
        try:
            if self.proc.stdin: self.proc.stdin.close()
        except OSError: pass
        if self.audio_fd is not None:
            try: os.close(self.audio_fd)
            except OSError: pass
            self.audio_fd=None
        if self.proc.poll() is None: self.proc.terminate()
    def wait(self,timeout=None): return self.proc.wait(timeout=timeout)
    def kill(self):
        self._stop=True; self.proc.kill()

def start_recording(cam, cfg=None, force=False):
    cfg = cfg or load_config()
    if DEMO: return {"ok":True,"message":f"DEMO: recording {cam['name']} (simulated)"}
    if cam["id"] in RECORDERS and RECORDERS[cam["id"]].poll() is None:
        return {"ok":True,"message":"Already recording"}
    if not force and REC_BACKOFF.get(cam["id"],{}).get("next_try",0) > time.time():
        return {"ok":False,"error":REC_HEALTH.get(cam["id"],{}).get("last_error","Recorder backing off after failure")}
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg: return _rec_fail(cam,"ffmpeg not installed — run the KirraNVR installer")
    out = recording_dir(cfg,cam); out.mkdir(parents=True,exist_ok=True)
    cleanup_empty_recordings(cfg)
    if cam.get("source_type")=="desktop_agent":
        if not cam.get("agent_confirmed"):
            return _rec_fail(cam,"Desktop camera not confirmed on the desktop yet")
        if not encoder_available(ffmpeg,"libx264"):
            return _rec_fail(cam,"ffmpeg on this NAS has no libx264 encoder for Desktop Agent recording")
        log_path=out/".ffmpeg.log"
        logf=open(log_path,"ab")
        _audio=bool(cam.get("microphone_enabled"))
        _r=_w=None
        if _audio: _r,_w=os.pipe()
        proc=subprocess.Popen(desktop_record_cmd(ffmpeg,out,audio=_audio,audio_fd=_r or 3),
                              stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=logf,
                              pass_fds=(_r,) if _audio else ())
        if _audio: os.close(_r)
        _rfps={"low":5,"balanced":10,"high":15,"original":15}.get(cam.get("record_profile","high"),10)
        RECORDERS[cam["id"]]=DesktopRecorder(cam,proc,fps=_rfps,audio_fd=_w).start()
        REC_BACKOFF.pop(cam["id"],None)
        REC_HEALTH[cam["id"]]={"state":"recording","since":time.time(),"last_error":"",
            "restarts":REC_HEALTH.get(cam["id"],{}).get("restarts",0),
            "quality":"desktop","codec":"desktop webcam H.264 (agent frames)"+(" + 🎙 AAC microphone" if cam.get("microphone_enabled") else "")}
        return {"ok":True,"message":f"Recording {cam['name']} to {out} (Desktop Agent frames)"}
    url = _cam_rtsp(cam, cam["main_rtsp"])
    vcodec, acodec, err = probe_codecs(url)
    if err: return _rec_fail(cam, err)
    quality = record_quality(cam)
    enc = {"h265":"libx265","web720":"libx264"}.get(quality)
    if enc and not encoder_available(ffmpeg, enc):
        return _rec_fail(cam, f"ffmpeg on this NAS has no {enc} encoder for {RECORD_QUALITIES[quality]['label']} — choose Original copy or install full ffmpeg.")
    log_path = out/".ffmpeg.log"
    try:
        if log_path.exists() and log_path.stat().st_size > 1048576: log_path.unlink()
    except OSError: pass
    logf = open(log_path,"ab")
    proc = subprocess.Popen(record_cmd(ffmpeg,url,out,acodec,quality),
                            stdout=subprocess.DEVNULL, stderr=logf)
    RECORDERS[cam["id"]] = proc
    REC_BACKOFF.pop(cam["id"],None)
    REC_HEALTH[cam["id"]] = {"state":"recording","since":time.time(),"last_error":"",
        "restarts":REC_HEALTH.get(cam["id"],{}).get("restarts",0),
        "quality":quality,
        "codec":(f"{vcodec or 'video'} copy" if quality=="original" else RECORD_QUALITIES[quality]["label"]) + (f" + {acodec}->aac" if acodec and acodec not in ("aac","mp3") else f" + {acodec}" if acodec else "")}
    def watch():
        rc = proc.wait()
        if RECORDERS.get(cam["id"]) is proc: RECORDERS.pop(cam["id"],None)
        try: logf.close()
        except Exception: pass
        if rc not in (0,-15):
            tail = ""
            try: tail = _redact(log_path.read_text(errors="replace"))[-300:].strip()
            except OSError: pass
            _rec_fail(cam, f"Recorder stopped (ffmpeg exit {rc}). {tail}")
            cleanup_empty_recordings(cfg)
    threading.Thread(target=watch,daemon=True).start()
    return {"ok":True,"message":f"Recording {cam['name']} to {out}"}

def stop_recording(cam_id):
    proc = RECORDERS.pop(cam_id, None)
    REC_BACKOFF.pop(cam_id,None)
    if cam_id in REC_HEALTH: REC_HEALTH[cam_id].update(state="idle",last_error="")
    if proc and proc.poll() is None:
        proc.terminate()
        try: proc.wait(timeout=5)
        except subprocess.TimeoutExpired: proc.kill()
    return {"ok":True,"message":"Recording stopped"}

def cleanup_empty_recordings(cfg=None, min_age_s=120):
    """Delete 0-byte / header-only segments left by failed recorders."""
    cfg = cfg or load_config(); removed = 0; now = time.time()
    if DEMO: return 0
    for cam in cfg["cameras"]:
        folder = recording_dir(cfg,cam)
        if not folder.exists(): continue
        for f in folder.glob("*.mp4"):
            try:
                st = f.stat()
                if st.st_size < 1024 and now - st.st_mtime > min_age_s:
                    f.unlink(); removed += 1
            except OSError: pass
    return removed

def apply_retention(cfg=None, now=None):
    cfg = cfg or load_config(); now = now or time.time()
    removed = 0
    for cam in cfg["cameras"]:
        cutoff = now - cam.get("retention_days",cfg.get("retention_days",14))*86400
        folder = recording_dir(cfg,cam)
        if DEMO or not folder.exists(): continue
        for f in folder.glob("*.mp4"):
            if f.stat().st_mtime < cutoff:
                f.unlink(); removed += 1
    return removed

def deployment_mode(cfg=None):
    """KirraNAS app vs standalone (Rasel 30 Dec): in KirraNAS the HDD
    figures are the NAS host/pool/share the recordings live on, never
    a container overlay. Standalone shows the local disk; a plain
    container fallback is labelled as container filesystem, never
    presented as a physical HDD."""
    cfg = cfg or load_config()
    oidc = cfg.get("oidc") or {}
    in_kirranas = bool(os.environ.get("KIRRANVR_OIDC_ISSUER") or
                       os.environ.get("KIRRANAS_HOST") or
                       oidc.get("issuer") or cfg.get("kirranas_integrated"))
    in_container = Path("/.dockerenv").exists() or os.environ.get("container")
    path = str(cfg.get("storage_path","/srv/kirranvr"))
    if in_kirranas:
        return {"mode":"kirranas","label":"KirraNAS app",
                "hdd_label":f"NAS host / pool / share ({path})",
                "note":"HDD figures are the KirraNAS host pool/share your recordings live on — not a container disk."}
    if in_container:
        return {"mode":"container","label":"Standalone (container)",
                "hdd_label":f"Container filesystem ({path}) — not a physical HDD",
                "note":"Running in a container without KirraNAS integration: figures are the container filesystem. Mount a pool/share folder as the recording destination for true HDD figures."}
    return {"mode":"standalone","label":"Standalone",
            "hdd_label":f"Local disk ({path})",
            "note":"HDD figures are this host's local disk holding the recordings."}

# ------------------------------------------------- storage loop guard
# Rasel 30 Dec 2026: recordings must loop like a real NVR — never fill
# the disk. Configurable minimum free space + maximum recordings size;
# oldest finished segments are deleted first, the segment currently
# being written is NEVER touched. Every cleanup/alert is logged and
# shown in Settings -> Recording and Alerts.
STORAGE_GUARD_DEFAULTS = {"enabled":True, "min_free_gb":5.0,
                          "warn_free_gb":15.0,  # yellow banner below this
                          "max_recordings_gb":0.0}  # 0 = no size cap

def storage_guard_cfg(cfg=None):
    cfg = cfg or load_config()
    raw = cfg.get("storage_guard") if isinstance(cfg.get("storage_guard"),dict) else {}
    def _gb(key, hi):
        try: return max(0.0, min(hi, float(raw.get(key, STORAGE_GUARD_DEFAULTS[key]))))
        except (TypeError,ValueError): return STORAGE_GUARD_DEFAULTS[key]
    return {"enabled": raw.get("enabled", True) not in (False,"0",0,"off"),
            "min_free_gb": _gb("min_free_gb", 100000.0),
            "warn_free_gb": _gb("warn_free_gb", 100000.0),
            "max_recordings_gb": _gb("max_recordings_gb", 1000000.0)}

def _recording_segments_uncached(cfg, now=None):
    """All recording segments oldest-first with current ones flagged.
    Current = newest segment of a running recorder, or anything written
    in the last 2 minutes. Summary exports are never segments."""
    now = now or time.time()
    base = Path(cfg.get("storage_path","/srv/kirranvr"))
    current = set()
    for cam in cfg.get("cameras",[]):
        proc = RECORDERS.get(cam.get("id"))
        if proc is not None and proc.poll() is None:
            folder = recording_dir(cfg,cam)
            if folder.exists():
                segs = sorted(folder.glob("*.mp4"),
                              key=lambda f: f.stat().st_mtime if f.exists() else 0)
                if segs: current.add(str(segs[-1]))
    out = []
    if base.exists():
        for f in base.rglob("*.mp4"):
            if ".summaries" in f.parts: continue
            try: st = f.stat()
            except OSError: continue
            out.append({"path":f, "size":st.st_size, "mtime":st.st_mtime,
                        "current": str(f) in current or now-st.st_mtime < 120})
    out.sort(key=lambda s:(s["mtime"], str(s["path"])))
    return out

def _recording_segments(cfg, now=None):
    """Cached 45s: rglob+stat over a big share must never block System."""
    now = now or time.time(); key = str(cfg.get("storage_path","/srv/kirranvr"))
    if _SEGMENTS_CACHE["key"]==key and now-_SEGMENTS_CACHE["t"]<45:
        return list(_SEGMENTS_CACHE["data"])
    data=_recording_segments_uncached(cfg,now)
    _SEGMENTS_CACHE.update(t=now,key=key,data=list(data)); return data

def storage_status(cfg=None, now=None):
    cfg = cfg or load_config(); now = now or time.time()
    guard = storage_guard_cfg(cfg)
    base = Path(cfg.get("storage_path","/srv/kirranvr"))
    probe = base
    while not probe.exists() and probe.parent != probe: probe = probe.parent
    try:
        du = shutil.disk_usage(probe)
        total, free = du.total, du.free
    except OSError:
        total = free = 0
    segs = [] if DEMO else _recording_segments(cfg, now)
    rec_bytes = sum(s["size"] for s in segs)
    min_free = int(guard["min_free_gb"]*1024**3)
    max_rec = int(guard["max_recordings_gb"]*1024**3)
    over_free = bool(guard["enabled"] and min_free and free < min_free)
    over_size = bool(guard["enabled"] and max_rec and rec_bytes > max_rec)
    deletable = [s for s in segs if not s["current"]]
    if not guard["enabled"]: state, msg = "off", "Storage loop guard is OFF — recordings can fill the disk."
    elif (over_free or over_size) and not deletable:
        state = "critical"
        msg = "⚠️ Storage limit reached but no finished segment can be deleted yet (current recording is protected). Free space or raise the limit."
    elif over_free or over_size:
        state = "warning"
        msg = "⚠️ Storage limit reached — oldest recordings will be deleted first (loop recording)."
    elif min_free and free < min_free*2:
        state, msg = "warning", "Storage is getting low — loop guard will delete oldest recordings before the disk fills."
    else:
        state, msg = "ok", "✅ Storage healthy — loop guard on, oldest recordings delete first if limits are reached."
    # Estimated days: recordings growth rate from oldest segment span.
    daily = 0; est_days = None
    if segs and rec_bytes:
        span_days = max(1.0, (now-segs[0]["mtime"])/86400)
        daily = int(rec_bytes/span_days)
        if daily: est_days = round(free/daily, 1)
    retention = cfg.get("retention_days",14)
    warn_free = int(guard["warn_free_gb"]*1024**3)
    if state == "critical" or over_free or over_size: level = "red"
    elif state == "warning" or (warn_free and free < warn_free) or \
            (est_days is not None and est_days < retention): level = "yellow"
    else: level = "green"
    if level == "yellow" and state == "ok":
        msg = "🟡 HDD space is getting low — loop guard will delete oldest recordings before the disk fills."
    return {"guard":guard, "deployment":deployment_mode(cfg), "level":level, "retention_days":retention,
            "daily_recordings_bytes":daily, "est_days_left":est_days,
            "path":str(base), "disk_total_bytes":total,
            "disk_free_bytes":free, "disk_used_bytes":max(0,total-free),
            "recordings_bytes":rec_bytes, "segments":len(segs),
            "deletable_segments":len(deletable),
            "oldest_segment": (time.strftime("%Y-%m-%d %H:%M:%S",
                time.localtime(segs[0]["mtime"])) if segs else ""),
            "state":state, "message":msg,
            "last_cleanup": cfg.get("storage_guard_last") or {}}

def apply_storage_guard(cfg=None, now=None, free_bytes=None, persist=True):
    """Loop-recording cleanup. Deletes oldest finished segments until
    both limits are satisfied; never deletes a current segment.
    free_bytes is injectable for tests. Returns a result dict and
    logs an alert/audit entry when it deletes or cannot recover."""
    cfg = cfg or load_config(); now = now or time.time()
    guard = storage_guard_cfg(cfg)
    result = {"ok":True, "deleted":0, "freed_bytes":0, "state":"ok",
              "message":"Storage within limits."}
    if DEMO or not guard["enabled"]:
        result["state"] = "off" if not guard["enabled"] else "ok"
        return result
    base = Path(cfg.get("storage_path","/srv/kirranvr"))
    if free_bytes is None:
        probe = base
        while not probe.exists() and probe.parent != probe: probe = probe.parent
        try: free_bytes = shutil.disk_usage(probe).free
        except OSError: free_bytes = 0
    segs = _recording_segments(cfg, now)
    rec_bytes = sum(s["size"] for s in segs)
    min_free = int(guard["min_free_gb"]*1024**3)
    max_rec = int(guard["max_recordings_gb"]*1024**3)
    def _over():
        return bool((min_free and free_bytes < min_free) or
                    (max_rec and rec_bytes > max_rec))
    if not _over(): return result
    for seg in segs:  # oldest first
        if not _over(): break
        if seg["current"]: continue  # never the segment being written
        try: seg["path"].unlink()
        except OSError: continue
        free_bytes += seg["size"]; rec_bytes -= seg["size"]
        result["deleted"] += 1; result["freed_bytes"] += seg["size"]
    still_over = _over()
    result["state"] = "critical" if still_over else "warning"
    freed_gb = result["freed_bytes"]/1024**3
    if result["deleted"]:
        result["message"] = (f"♻️ Storage loop guard deleted {result['deleted']} oldest "
                             f"recording segment(s), freed {freed_gb:.2f} GB. "
                             + ("Still over the limit — free space or raise it in Settings."
                                if still_over else "Back within limits."))
    else:
        result["message"] = ("⚠️ Storage limit reached but no finished segment could be "
                             "deleted (current recording protected). Free space or "
                             "raise the limit in Settings → Recording.")
    # Alert + audit, throttled for the cannot-recover case so the
    # 60-second scheduler does not spam the Alerts list.
    last = cfg.get("storage_guard_last") or {}
    if result["deleted"] or now - float(last.get("alert_at",0) or 0) > 3600:
        entry = {"time":time.strftime("%Y-%m-%d %H:%M", time.localtime(now)),
                 "camera":"Storage", "kind":"storage",
                 "message":result["message"]}
        log = cfg.get("alerts_log") if isinstance(cfg.get("alerts_log"),list) else []
        cfg["alerts_log"] = (log + [entry])[-100:]
        audit_log(cfg, "storage_guard_cleanup",
                  {"deleted":result["deleted"], "freed_bytes":result["freed_bytes"],
                   "state":result["state"]})
        cfg["storage_guard_last"] = {"at":time.strftime("%Y-%m-%d %H:%M:%S",
                                        time.localtime(now)),
            "deleted":result["deleted"], "freed_bytes":result["freed_bytes"],
            "state":result["state"], "message":result["message"],
            "alert_at":now}
        if persist: save_config(cfg)
    return result

def list_recordings(cfg=None, camera_id="", date=""):
    cfg = cfg or load_config(); out = []
    if DEMO:
        today = time.strftime("%Y-%m-%d")
        return [{"camera":"Front Door","camera_id":"demo","file":f"{today}_18-00-00.mp4",
                 "date":today,"time":"18:00:00","size_mb":182.4,"size_bytes":191260262,
                 "url":f"/api/recordings/demo/{today}_18-00-00.mp4"},
                {"camera":"Front Door","camera_id":"demo","file":f"{today}_18-10-00.mp4",
                 "date":today,"time":"18:10:00","size_mb":176.1,"size_bytes":184549376,
                 "url":f"/api/recordings/demo/{today}_18-10-00.mp4"}]
    cleanup_empty_recordings(cfg)
    for cam in cfg["cameras"]:
        if camera_id and cam["id"] != camera_id: continue
        folders=[recording_dir(cfg,cam)]+[Path(prev)/recording_dir(cfg,cam).name
            for prev in (cfg.get("previous_storage_paths") or [])]
        seen=set()
        for folder in folders:
         if not folder.exists(): continue
         for f in sorted(folder.glob("*.mp4"), reverse=True):
            if f.name in seen: continue
            m = re.match(r"(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})-(\d{2})\.mp4$", f.name)
            if date and m and m.group(1) != date: continue
            try: size = f.stat().st_size
            except OSError: continue
            if size < 1024: continue
            seen.add(f.name)
            out.append({"camera":cam["name"],"camera_id":cam["id"],"file":f.name,
                        "date":m.group(1) if m else "","time":f"{m.group(2)}:{m.group(3)}:{m.group(4)}" if m else "",
                        "size_mb":round(size/1048576,1),"size_bytes":size,
                        "url":f"/api/recordings/{cam['id']}/{f.name}"})
    out.sort(key=lambda r:(r["date"],r["time"]), reverse=True)
    return out[:500]

def recording_file(cfg, camera_id, filename):
    """Resolve a recording for playback; None if unsafe/missing/empty."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.mp4", filename or "") or ".." in filename:
        return None
    for cam in cfg["cameras"]:
        if cam["id"] == camera_id:
            folders=[recording_dir(cfg,cam)]+[Path(prev)/recording_dir(cfg,cam).name
                for prev in (cfg.get("previous_storage_paths") or [])]
            for folder in folders:
                f = folder/filename
                if f.is_file() and f.stat().st_size >= 1024: return f
            return None
    return None

# ------------------------------------------------- full-day + quick summary
SUMMARY_SPEEDS = (60, 300, 900)   # 24h -> ~24 min / ~5 min / ~1.6 min
SUMMARY_JOBS = {}                 # job_id -> {state,pct,message,url,download,...}

def _rec_start_s(r):
    t = r.get("time","")
    try: return int(t[0:2])*3600 + int(t[3:5])*60 + int(t[6:8])
    except Exception: return None

def day_coverage(recordings):
    """Coverage of one camera/day from segment start times (10-min segments).
    Gaps = wall-clock holes between segments; full-day play skips them."""
    recs = sorted([r for r in recordings if _rec_start_s(r) is not None],
                  key=_rec_start_s)
    if not recs:
        return {"segments":0,"recorded_minutes":0,"first":"","last":"","gaps":[]}
    recorded = 0; gaps = []
    for i, r in enumerate(recs):
        start = _rec_start_s(r)
        nxt = _rec_start_s(recs[i+1]) if i+1 < len(recs) else None
        dur = min(600, nxt-start) if nxt is not None else 600
        recorded += max(0, dur)
        if nxt is not None and nxt-(start+600) > 120:
            gaps.append({"from":f"{(start+600)//3600:02d}:{(start+600)%3600//60:02d}",
                         "to":recs[i+1]["time"][:5],
                         "minutes":round((nxt-(start+600))/60)})
    return {"segments":len(recs),"recorded_minutes":round(recorded/60),
            "first":recs[0]["time"][:5],"last":recs[-1]["time"][:5],"gaps":gaps}

def summary_path(cfg, camera_id, date, speed):
    return (Path(cfg.get("storage_path","/srv/kirranvr")) / ".summaries" /
            camera_id / f"{date}-{speed}x.mp4")

def summary_cmd(ffmpeg, list_file, out, speed):
    """Timelapse: keyframe-only decode (fast on a NAS), timestamps compressed
    by `speed`, 25 fps out, max 720p, no audio. Gaps between segments are
    removed — the summary covers recorded time."""
    return [ffmpeg,"-hide_banner","-loglevel","error","-y",
        "-skip_frame","nokey","-f","concat","-safe","0","-i",str(list_file),
        "-an","-vf",f"setpts=PTS/{speed},fps=25,scale='min(1280,iw)':-2,format=yuv420p",
        "-c:v","libx264","-preset","veryfast","-crf","26","-maxrate","1500k",
        "-bufsize","3000k","-movflags","+faststart",
        "-progress","pipe:1","-nostats",str(out)]

def _summary_segments(cfg, camera_id, date):
    cam = next((c for c in cfg["cameras"] if c["id"]==camera_id), None)
    if not cam: return None, []
    folder = recording_dir(cfg, cam); segs = []
    if folder.exists():
        for f in sorted(folder.glob(f"{date}_*.mp4")):
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.mp4", f.name) \
               and f.stat().st_size >= 1024:
                segs.append(f)
    return cam, segs

def generate_day_summary(cfg, camera_id, date, speed, progress=None):
    """Build (or reuse cached) day-summary timelapse. Returns result dict."""
    if speed not in SUMMARY_SPEEDS: speed = 300
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date or ""):
        return {"ok":False,"error":"Pick a date first."}
    if DEMO:
        return {"ok":True,"cached":True,"url":f"/api/recordings/demo/{date}_18-00-00.mp4",
                "download":f"/api/recordings/demo/{date}_18-00-00.mp4?download=1",
                "message":"DEMO summary (sample clip)"}
    cam, segs = _summary_segments(cfg, camera_id, date)
    if not cam: return {"ok":False,"error":"Pick one camera for the summary (not All cameras)."}
    if not segs:
        return {"ok":False,"error":f"No recordings for {cam['name']} on {date} yet — nothing to summarise."}
    out = summary_path(cfg, camera_id, date, speed)
    newest = max(f.stat().st_mtime for f in segs)
    url = f"/api/summary/file/{camera_id}/{out.name}"
    if out.is_file() and out.stat().st_size >= 1024 and out.stat().st_mtime >= newest:
        return {"ok":True,"cached":True,"url":url,"download":url+"?download=1",
                "size_mb":round(out.stat().st_size/1048576,1),
                "message":f"⚡ {speed}× summary ready (already made)"}
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg: return {"ok":False,"error":"ffmpeg not installed — run the KirraNVR installer."}
    if not encoder_available(ffmpeg, "libx264"):
        return {"ok":False,"error":"ffmpeg on this NAS has no libx264 encoder for summaries."}
    out.parent.mkdir(parents=True, exist_ok=True)
    list_file = out.with_suffix(".txt"); tmp = out.with_name(out.stem+".tmp.mp4")
    list_file.write_text("".join(
        "file '%s'\n" % str(f).replace("'","'\\''") for f in segs))
    expected_s = max(1.0, len(segs)*600/speed)
    try:
        proc = subprocess.Popen(summary_cmd(ffmpeg, list_file, tmp, speed),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for line in proc.stdout:
            m = re.match(r"out_time_ms=(\d+)", line.strip())
            if m and progress:
                progress(min(99, int(int(m.group(1))/1e6/expected_s*100)))
        err = proc.stderr.read() if proc.stderr else ""
        if proc.wait() != 0 or not tmp.is_file() or tmp.stat().st_size < 1024:
            tmp.unlink(missing_ok=True)
            return {"ok":False,"error":"Summary failed: "+_redact(err).strip()[-300:]}
        tmp.replace(out)
    finally:
        list_file.unlink(missing_ok=True)
    if progress: progress(100)
    return {"ok":True,"cached":False,"url":url,"download":url+"?download=1",
            "size_mb":round(out.stat().st_size/1048576,1),"segments":len(segs),
            "message":f"⚡ {speed}× summary ready — {len(segs)} segments, "
                      f"about {max(1,round(len(segs)*10*60/speed/60))} min"}

def start_day_summary(data):
    cfg = load_config()
    camera_id = data.get("camera",""); date = data.get("date","")
    try: speed = int(data.get("speed",300))
    except Exception: speed = 300
    if speed not in SUMMARY_SPEEDS: speed = 300
    job_id = secrets.token_urlsafe(8)
    job = {"state":"running","pct":0,"message":f"Making {speed}× day summary…"}
    SUMMARY_JOBS[job_id] = job
    def run():
        try:
            r = generate_day_summary(cfg, camera_id, date, speed,
                    progress=lambda p: job.update(pct=p))
        except Exception as ex:
            r = {"ok":False,"error":f"Summary failed: {ex}"}
        job.update(state="done" if r.get("ok") else "error", pct=100 if r.get("ok") else job["pct"],
                   message=r.get("message") or r.get("error",""), url=r.get("url",""),
                   download=r.get("download",""), size_mb=r.get("size_mb"))
    threading.Thread(target=run, daemon=True).start()
    return {"ok":True,"job":job_id}

def summary_file(cfg, camera_id, filename):
    if not re.fullmatch(r"[\w-]+", camera_id or ""): return None
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}-(60|300|900)x\.mp4", filename or ""):
        return None
    f = Path(cfg.get("storage_path","/srv/kirranvr"))/".summaries"/camera_id/filename
    return f if f.is_file() and f.stat().st_size >= 1024 else None

_demo_mp4 = None
def demo_recording_bytes():
    global _demo_mp4
    if _demo_mp4: return _demo_mp4
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        try:
            r = subprocess.run([ffmpeg,"-hide_banner","-loglevel","error","-f","lavfi",
                "-i","testsrc2=size=640x360:rate=15","-t","10","-c:v","libx264","-pix_fmt","yuv420p",
                "-movflags","+frag_keyframe+empty_moov","-f","mp4","-"],
                capture_output=True,timeout=30)
            if r.returncode==0 and len(r.stdout)>1024: _demo_mp4=r.stdout; return _demo_mp4
        except Exception: pass
    return None

def demo_svg(name, w=640, h=360):
    t = time.strftime("%H:%M:%S")
    hue = int(hashlib.md5(name.encode()).hexdigest()[:2],16)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}">'
      f'<rect width="100%" height="100%" fill="hsl({hue},45%,22%)"/>'
      f'<circle cx="{w//2}" cy="{h//2-20}" r="46" fill="none" stroke="#e8b64c" stroke-width="5"/>'
      f'<text x="50%" y="{h//2+52}" fill="#fff" font-family="sans-serif" font-size="24" '
      f'text-anchor="middle">{html.escape(name)} (demo)</text>'
      f'<text x="50%" y="{h-18}" fill="#ffd" font-family="monospace" font-size="16" '
      f'text-anchor="middle">{t}</text></svg>').encode()

def _cam_rtsp(cam,url):
    if cam.get("username") and "://" in url and "@" not in url.split("://",1)[1].split("/",1)[0]:
        url=url.replace("rtsp://",f"rtsp://{quote(cam['username'],safe='')}:{quote(cam.get('password',''),safe='')}@",1)
    return url
def _ffmpeg_frame(ffmpeg,url,timeout=8):
    """One JPEG frame from RTSP (TCP). Works for H.264/H.265 by re-encoding to MJPEG."""
    try:
        r=subprocess.run([ffmpeg,"-hide_banner","-loglevel","error","-rtsp_transport","tcp",
            "-i",url,"-an","-vf","scale=960:-2","-frames:v","1","-pix_fmt","yuvj420p",
            "-c:v","mjpeg","-f","image2","-"],capture_output=True,timeout=timeout)
        if r.returncode==0 and r.stdout[:2]==b"\xff\xd8": return r.stdout
    except Exception: pass
    return None
def _desktop_placeholder(cam,state):
    label={"paused":"⏸ Paused on the desktop (privacy)",
           "stopped":"⏹ Stopped on the desktop",
           "stale":"⚠️ Desktop Agent frame is stale",
           "offline":"💻 Desktop Agent offline — start the agent on that computer"}.get(state,state)
    svg=(f'<svg xmlns="http://www.w3.org/2000/svg" width="640" height="360">'
      f'<rect width="100%" height="100%" fill="#241a45"/>'
      f'<text x="50%" y="46%" fill="#fff" font-family="sans-serif" font-size="23" text-anchor="middle">{html.escape(cam["name"])}</text>'
      f'<text x="50%" y="57%" fill="#ffd" font-family="sans-serif" font-size="16" text-anchor="middle">{html.escape(label)}</text></svg>').encode()
    return svg,"image/svg+xml"
def snapshot(cam,strict=False):
    if cam and cam.get("source_type")=="desktop_agent" and not DEMO:
        fr=DESKTOP_FRAMES.get(cam["id"],{})
        if fr.get("state") in ("paused","stopped"):
            return (None,None) if strict else _desktop_placeholder(cam,fr["state"])
        jpeg=_desktop_frame_for_recording(cam["id"])
        if jpeg: return jpeg,"image/jpeg"
        if strict: return None,None
        return _desktop_placeholder(cam,"stale" if fr.get("jpeg") else "offline")
    if DEMO or not cam: return demo_svg(cam["name"] if cam else "Camera"), "image/svg+xml"
    ffmpeg=shutil.which("ffmpeg")
    urls=[]
    for u in (cam.get("sub_rtsp"),cam.get("main_rtsp")):
        if u and u not in urls: urls.append(u)
    if ffmpeg:
        for u in urls:  # sub first (lighter), main as fallback — Tapo stream2 can refuse
            body=_ffmpeg_frame(ffmpeg,_cam_rtsp(cam,u))
            if body: return body,"image/jpeg"
    if cam.get("snapshot_url"):
        try:
            req=urllib.request.Request(cam["snapshot_url"])
            if cam.get("username"):
                token=base64.b64encode(f"{cam['username']}:{cam.get('password','')}".encode()).decode()
                req.add_header("Authorization","Basic "+token)
            with urllib.request.urlopen(req,timeout=6) as resp:
                body=resp.read()
                if body[:2]==b"\xff\xd8": return body,"image/jpeg"
        except Exception: pass
    if strict: return None,None
    svg=(f'<svg xmlns="http://www.w3.org/2000/svg" width="640" height="360">'
      f'<rect width="100%" height="100%" fill="#3a1430"/>'
      f'<text x="50%" y="46%" fill="#fff" font-family="sans-serif" font-size="24" text-anchor="middle">Preview unavailable</text>'
      f'<text x="50%" y="56%" fill="#ffd" font-family="sans-serif" font-size="16" text-anchor="middle">Check camera account username/password, then Test again</text></svg>').encode()
    return svg,"image/svg+xml"

# Browser icon (Rasel 30 Dec: tab showed the generic globe). Embedded so the
# single-file install (app.py only) serves it too; same artwork as
# assets/icon.svg. Cache-busted with ?v=VERSION in every page head.
ICON_SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96"><rect width="96" height="96" rx="20" fill="#241a4d"/><rect x="14" y="30" width="48" height="36" rx="8" fill="#f5c542"/><path d="M62 42l20-10v32L62 54z" fill="#f5c542"/><circle cx="38" cy="48" r="10" fill="#241a4d"/><circle cx="38" cy="48" r="4" fill="#fff"/></svg>'
_ICON_B64 = {
 "favicon.ico": (
  "AAABAAMAEBAAAAAAIABUAgAANgAAACAgAAAAACAACAUAAIoCAAAwMAAAAAAgAIIHAACSBwAAiVBORw0KGgoAAAANSUhEUgAAABAA"
  "AAAQCAYAAAAf8/9hAAACG0lEQVR4nKWTu2tUURDGf9+5595dE+NGm7BpFAwECwOChY2iWImJYiVaLII2IoSoqZW0UeIfIGhlY2ET"
  "HxgsxBQptLLRRrQSDMZks8lmH/eesbh5mFflwHCKc745H7+ZEcDh3sE7jmjUCD2AVnOnMMCE+xXIHn77+XJCfeWhEefiR0aKme2i"
  "2xySEJ4Q2rfVVx6cl1zJCCbJ7fbv5tIWhJNZqHqkbsNwktIMwg4mogicwCw/kVwIBlK3B0xCK03o7oIkMdJ0zSr4CKpLop3CngIs"
  "1SHLRGeHYYb5yKFaXVw43ebezRZk0LUXktixXA+0Upj9I27cL/L1h+PEQEb/ocDke08cIw+QZTB4KqNcDmQN8WzSePOhwej1IseO"
  "GD09gUtnU6IIhq81mfnoeT4VU0gMt2Z1pQkWi7fTKU+mBjhzeYyRB50sVI16TQxfbXG30qTgYHE51wBso56zEUnisaB1+muCLe3A"
  "Q063owhqGedOxszOfebV009MjBbYXxIuNsYfF0hi41alxb7OXLNeIIrg9XTE8aMplhpXzovKxSL1RmBuAX7PR7x45/ny3TE14+k/"
  "GCgmlrvt6x0KEmo04UDJSJIcKpbbjjxUF0WznbexVofwbxsBmeWXi8vCauSbYPlpls9C7KGdQkcBkBFCjsZjtiC5UrBgPpIj2mWU"
  "bQMytjHKDjQmeUnO2erDbbmlnuSc5AUaE/zfOv8FioH6YlmweDQAAAAASUVORK5CYIKJUE5HDQoaCgAAAA1JSERSAAAAIAAAACAI"
  "BgAAAHN6evQAAATPSURBVHicxZddiFVVFMd/a5+PufN9ncGSCUFJQ5CMitCGmhenIsKPAgmkmIT0pdAe0kip0UQqCbRCIyIKS0IM"
  "hpynzJd88AMJUgK/xpTQqcGZdNSZ+3XOXj3sc+84M3emMWZsPZzL2ffs8/+v/9rrv/cRAGg3sMXe37Ss2QjrVLUF9F5AmJxQkB4R"
  "OWyVjy90/3CkiCmwwoP98Zympe2CbBIxgdXYzZnUEIx4qNqCotu6ug9sgRWeAMxpWvKO76Xei+KsgloQw+RlX4zSu30vJVGcfber"
  "u3OrzL1v6UKUo4paYCqAyxDBCmIQHjeqbBDxJJF8qsETDEXEE1U2GEVbrMaayH6XQozVWBVt8QUaQe9G5sMYgCLQ6DOO7HKHtPTO"
  "G0f8cqPGgLVQiCb+JiMQ+BDbMZCSZEaSHEXACAwMQkUIjfX6726QrJ5sTui7LtRUjZ7he5AvuKSCYDiJYQSMgVuDQsujERtX55me"
  "VlSHamR1aLIxblxxv5GF7w/67NwbEvguY2MgiqD3mtB0j1JdqfzVK/jekM2VCIhAPg8zZ1h2bczSkFayWcEk6LGFygqFELCQGxQ0"
  "UaxI4o01eXr+FvZ0htRUKdf6hXSd0raswNq2PJ99G/JlR0BDWonjEQSMQCYnPDwvoiGt9N9wTIumXFOlnL3oceaST2Pa8tj8CMFJ"
  "KwJRDH4Gnnwk5pO9UF8DrywvsGp5nnmzLKSGnh1WnpH1KmZkjHtYFapSyqffhez4JuRqb4ZUKuCp5oAd6zOka53MXlKSMIBVywus"
  "fSnPA7MtcV643i/UiZbtqrJdUKq5hepq5dBRn827Q6bVw8qVT3DuzCU6fuph+rQUO9/KUCgIxkAmIyx6MKZ1UYSNhZv9ghjwPEql"
  "nBCBYmiywg8erSCTGeD9D9aw5vUXuXjhMs8tXsfPJ3L09Boa6pRCNLTwbg4IIg4YXBnHignZr1VAIQgCAIIwQMQtwv9gPsNiXAVE"
  "3AbaujDPVx3VfLhtDyd/Pcfp3y7w+x+DrHreMGO6ZWDAlQDHk9oaJSoImSyl8bGi7N/FpIyBwUHh6eYCb79aYDBj+eLzQ5z45QrP"
  "tnhsWp0lX3ByWwupSuXYKY/1H6W4fFWoTSsVgeuQsZQapUCxp60dYp/NCm+25XimOeL0xZDGtKX5oZxzuLx7rmjBuTzs2hfw4xGf"
  "F1oLtC0pMHumhSAp5VgErEKqQjl51uPGDaG+VslknbQKZLLCgrkxC+bHJSOKY+f/CoQCpgqOnfKYVgfZPOzeF7L/YMALiyNeezlH"
  "RThaCZnTtKQ0VLTi1kURm1bnaKhX5/WJMqqCTe6N0aFxAWuFjkM+278OnSeI84Z8AfpvCbOaLJUpuNwjjrSWIQCuX29lhOpKpXHE"
  "XlAuFAeWzUFPn6EqNdxwikRyeadyON5mVCxFTZXz6j+vTvxAYARqqxU7YjtWTWzaH7q/Pcq2obXuhWEwYfzSvLFivC4oLvzhE0qX"
  "KQ01Cn0gelfgbgMGUYU+I8hh447l4wg46fjWiCcOW9iu7lieMJt6dBBUYxVhuzl/5cBxRdt9L5XsXVPyYZgAawzgeylP0fbzVw4c"
  "N7DC6+ru3BrFuc2CiYwE3p0fyCcSIkYCTzBRFOc2d3V3bi19nP6fn+f/APaYH3GF0N4KAAAAAElFTkSuQmCCiVBORw0KGgoAAAAN"
  "SUhEUgAAADAAAAAwCAYAAABXAvmHAAAHSUlEQVR4nNWaW4hV1xnHf9/ae5+7Ol7G8dZa1PggJU4LrZimUJs2jUlMgzKamlBLmrRQ"
  "8CVKLG2DSGhp8BJoaSEvtuYCiaLYTGibhyYNktKQUqwBCzoSknbq6NFxnDm3OXvv9fVhneOM4zkzzgV1/rBn4LDX2v//d1vf2msL"
  "16HDgyPxwoUPZ7LiPwZ2E/BF0PmA4dbCglwE/gnmaFGj18+ff6tU51i/SYb+7xbYY5cvenSzEXYLsgoUVYuit5h7nZQgYgBB0dNW"
  "2XPuf8cPw24DexRQceQ7DByJVyx+dJ8nZodVi2pka9PIMKG3GgqqjoVvjBhitfu7uo/vrHnCSt0lKxZv2O9J8pnYDkagBuRWh8wY"
  "UAtiPZP0Yx080NXduQM6PAG4a/GGjSKJo7GthgI+t8/iY0EVIs8kAtXqprPdncfk7rYnsiWv76SIv1w10jvP8iOhVsQX1ehcJm5p"
  "NyWvf7ORYMX0IA8gRjVSI8GKkte/2YBuqSXK7Sk1E0MtuXWLAW1XtTI9rF+HGMdZ2w1Ia63O36mJ2wjiOEur4davsFMJM53JA67m"
  "3xRkigJMp7hUjCnA1BqJKAI7yYeLQFB7orWTm6uOUQUYA5VBCCNhXoslEUy81goQRpC/YvA8JZMaW4RnnMdGM1xTAcZAsQR3LVWe"
  "2VZh9UpLwnMCxhtNirN+NYZ/nzO8+EqCj8565DLaUEQ9M/uLgmeUTLq5WFmxaMMN+oyB8iAsX6K8vrdM23xLtSRNyeu1P+6GZvcI"
  "kEgrfX3C1l1pPuryyKSGRNSJF0qCKtz7hYhtj4T88mCST88LycSNOdS0CoWRsGPbIG3zLX2XhTByeRCOuCpVqIaOoAJh6H4beV99"
  "bN8VoWWWsuvJ6rX13xh3FUrCQFG4pz3md8+XeX1vmfvXxqg2LyI3hJCIe1DrbMvqlc7yQdB4Amth5gxFYyHf56w2r0XxfKVQFFcA"
  "RiDwoVIWVi2LWdJmyfcKg1XBKtzTHvH0ppD71sT4nlKuCMVyMxM3EQDOTYkAfK/5QFXIZZU/nfA59GbAx90eqrB0YczjD4V8e11E"
  "udI87AIfqpHQXxDWfTni+xtD7lsT4ftQLAolKyQCl8jjFlAn2AzWQjar7DuU4IWDSZJJgy8RCpy/nODdD33+dabKz344SKUkNwSq"
  "AFEsrPl8zPM/Cnng3gjPc8TLFUd6LOJjCmiG2EIup7x9wueFg0nmtkCpVCSbyyEi9F8dYP6cNL96LcGqZZaOb4UMDAhezZsibo5U"
  "Uvn1jyv4gVIsuhDyDHjjLHHjbiVEwMbw+zcDUkmhXCzzjfvX8sd3f8Of3/stGzauo1Aok8sIL3cGDFalYcNiBAarMFAQRG7e4pMS"
  "oOpit7fP8HG3hycx2RlZfr5vO0s/t5Aln2njF/u2M3febISIT3sMFy+5WG4UkpMhPiEBw4U4PooxBj8Yynbf9zCeoV75J9t+jIVx"
  "CZBaTzSnRfnsgpgYn/6rA+z5yUvkL16h9/JV9vz0JS72XAIJWNQa0zZXqUbNy/Bke6JxJ7FV8H3liYcj/vqhz/w5af5w9B3+duIk"
  "xggXei4xY2aanrzy+IMhqbS6JB5hKlXIphUxUCg6dRNp7sc9xDOu3D3ytZDtW6tcuAwmyNDbWyB/qR8vyNKTF57aGPLY+ohi4Xry"
  "Wqs25UHY+WKK9/7hk8spuaxOyCNNPTBa/y8ClYrw3A8GWbXM8nJnwH96DAosao3Y+mDE1vUh1bDxeMUtku984PPaWwHrvxrx1MYq"
  "X2mPQYd6IW+UhXRUAfV2Ih7DGuWK0PGAW3V7LgkotM1TkimlWJBRDRHFkE65TvPt933+8nePr6+JeXqTE6Lq5h/LIzeEUL1U5nsN"
  "p88ZEmkljGrNml5/AfT3C2EIC+YqC1qVKHK/OfYjxuCKQCqlnPnE8N8ewfdgZlZJJZ2Q7zyb5nvPpXn/pE8mq+Qyo+9BGodQzX37"
  "X0nwpbtjZreoawkavOb1PHd/3VueGcX1CtlZSqks7D2UxKogotfGzsopqnWP+HxzbcR3N4R40ry1abgfgKH2dvXKmGefrLJqmcX3"
  "FZlgXVecyDOfGPYdSvLBKY8Z2cYbGs+4atdfEFJJ552oSSluKqAuolQBVWFRqx1aUSewJavn1fm8waqSHWWXNVKItePYDwyHtZBJ"
  "Aarke2Vi5OuoiUgl1fVTN1Eu4+EnFE0w5kJWf1AQ3AzLsTG8AEwFbnolnur3OVOFaf9mzgBT9IrptsAa0Ly4zLxDg6Qh1HHWvAE5"
  "KWLUHaJNF6h1nOWkAXnjNh+lTgTiOMsbJhPPPGw17BLxZXp4wR3yWQ27MvHMw+bUhVeLIrJLxBNFYu7sXFBFYhFPRGTXqQuvFg10"
  "eGe7O49ZrR7wTTIA4jvTE2qB2DfJwGr1wNnuzmP1g+5p/alB7fXBEQu7TVf38Z2RtVuA00YCY8Q3MmVnM+OHIGLEN0YCA5yOrN3i"
  "yO82jrP72GMYpt/nNv8HfxB5w3D7LbsAAAAASUVORK5CYII="
 ),
 "favicon-32.png": (
  "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAAE7ElEQVR42r2Xa4hVVRTHf2vvfc7ce+femTszTcIklKUlhEFEZZYM"
  "aSaVPRCsDxVhJFFRfSmGMlKTQCVQiSSKCMqMKNDIgqxAv2gviJ720DSwqRydmsaZ+zjn7NWHc6/TjOPY0DgbDhzOY63/+u+1/msv"
  "AYAVBlb58zpunmOEh1W1E7QdMEzM8iA9IrLLKxv3d7+9u+5TYImFN5PpHYtWCHa5iAm8JoAysUswYlH1kZI8va97+ypYYi18p9M7"
  "Fj3pbHaV18goiQekdk3k0ppt62z26mL+XO3t37ZTZky54TKs/VhRX6N8oh2fAATwghiSZLZRK10iVmqUn27nNR+KiBW10uVU6fQk"
  "gBgmbYnxmqBKpxGRtkmMfgQL0ubG/ErGnWXjXqMCMAa8hyj+74aMQOBI83yMYEaCdKMZGhgUGkKlrVlPrQaaZk+5Ihz9S8jndCTX"
  "WAvVKA0qCIaDcCMjPzYodF4S89iyKu1FRXUoObwO/WxM+lxrTmIPb+1wbHgtJHBpxMZAHEPvn8JZZyqNWeW3I0LghuzY1sIFK+sU"
  "VSOYeqayZU2Js6d6nIHGDGQzEIbQ2qQ0tShNeSU0kGlI32cykM/ClVcmHD5s+PxbS0MIf/4t5LJw28KYjU+U6Tli+ORrSy47BMD9"
  "m/pyRbh4ZkxLUenrE5yFuijnc8oPByzfH3S0FT2XXhgjpKBFIE7AlWDuxTEbNgc052HpLRFLb64yc5qHhqFvx8wBqUmSMbV7hVxG"
  "efb1kPWvhvT0lMhkAxbMCVj/aIliIaXZ1rYkCODuWyIeuqPK+dM8SVX4q09oKuqoVeVOUqTpnntobFQ+3ONYuSmktVm4/c65/Lj3"
  "IFs/+J32lgwbukpEkWAMlErC7FkJ18yO8YnQ3yeISZPQyDjK8N91LQZ27GmgNDhA17p7uef+W/nlQDfXzXuQXZ9V+OOIobVJieKh"
  "xOsfEERSx5Bu40nLdzwC44IUbxA4RARF/3fXdqcUTIX5l1d5aWuONatf4csvfmLvN/v5+eAgdy82TGn3DAykW1BvdYW8EkdCqczx"
  "5+NioB6UNTA4IFw7J2L5PTGDpYQXnv+ATz8/xPWdluXLykRRSrf3kMkqn3xlefSZDId6hEJRCcO0Qk4m024051JLQFuDVy4Lj9xV"
  "YeGcmO8OhJxRTLjiogrOQbWaRlmX4EoVnnsj4P3djsXXRNx1U8S0qR6C0UEcB+AVMg3Klz9Y/u4XmgtKqSxYk4IaLAuzZiTMujAB"
  "D5VBIUlS/VcgFDA5+PgrS0sTlKuw6Y2QN3cELJ4f8cCdVcLwRBAyveNGHSnFC2bHPL6skvaCYVIsw6VYht7HKmz90LHu5RBr04qw"
  "JhWfvmPCOR2ebAMcOjxciocBqCvisZKQzypttV5wyuYuUKrAH0cNucxwwakDqVRTlsOxmlF9K/I5JUmgu0fG1Y4LjYr3J5ZwnIBz"
  "/7Ed1xXQSIp2XId/P/7Dihvr6Drho8FozKnq0VqaTYK7YccYVPWoEWGXEQvpXDBZ/r0RS+o70bWqiU4iC7XoE5VE19regZ9+bS3M"
  "UGez87zGNSbktIxmddvOZozXaOW+39/dYmGJ7e3ftrOYPxfBXmXEOUVPw4wgYsQZIPZaXb2ve/tTx4dTWGF6+1/c2VKY+ZGIFoAz"
  "gNwEsuBBDiO85+G+/d3vbE7H803+H68qGRbAqa/TAAAAAElFTkSuQmCC"
 ),
 "favicon-16.png": (
  "iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAACK0lEQVR42o2Tv0uVYRTHP9/nfd57r5pda5HrUqAUDQlBQ5OES4OK"
  "NNogQS0RRYproK2G/gFBTS1Bk1KUDZGDQU0tRSBulQX+unq7P973OQ3v1RKTOnA4w3N+Pd/v9wigu2tw3BFNGKETUNP/ZgaYcKuB"
  "9P7yl/kZ9ZSG7jgXzxoJZsb/mCSEJ4TGmHpKg+uSKxrBJLnD5u5vbUE4mYVNj9RhGE5SkkL4yxJRBE5glkUkF4KB1OEBk9DPGnS0"
  "Qy5nJMnuquAj2NwWjQRa8rBdgTQVba2GGeYjh8oVMXyxwd0bdUih/QjkYsdOJaWeiO9r4vpkgU8rjgu9KadPBuZee+IYeYA0hYG+"
  "lFIpJa06Hs8Zz99UmbhW4NwZo7MzcLk/wUdw62qNpXeeJy9j8jnD7a5arYHFjheLCY8WeukfucfYdBsbm0alLG5fqTM+WiPvYGsn"
  "qwE4gLqFrGMujghBe+jrEGV4yNBtKYDqxqW+mNW1D8w/fM/MRJ5jReFiY/pBnjg2bo7WOdqW1ew1iCJ4thhx/myCJcbIgBgdLlCp"
  "BtY24Md6xNNXno8rjoUlz6kTgULOCAbq6RoKEqrW4HjRyOfYT6OHjS1Ra2Q0lisQ/qQRkFn2uLUjrNy8BMuiWaaF2EMjgdY8ICOE"
  "bIbHbENyxWDBfCRHdIiUm38OBthvKTvQlOQlOWfNxAN+4Jick7xAU9Ha9ue3He3dZeF6wdp2c/5xzt8CyeTy1/nZXytr+r9tEyNo"
  "AAAAAElFTkSuQmCC"
 ),
 "apple-touch-icon.png": (
  "iVBORw0KGgoAAAANSUhEUgAAALQAAAC0CAYAAAA9zQYyAAAchElEQVR42u2de3Rc1ZWnv33OrSo9LMvGBtsy4SFsQ0LCy8QkDbEI"
  "JqSJY/MaQYfp1QMM0AmkO5POpLtDJ228cIcJ5N29wqQHMEkHGsZJeA/DI2mbDnF4OGAgDGBQYtyWDNjWWypV3XP2/HGrLOGXJFsq"
  "laTzW0vLyyWVVPfe7+77O/vss48wqmq0yb9r3IAXzbzZy48TMSd6iReh8j5jTL1XXytIPagCQtB4kIKIok1GTLv3vgnRLUajZ1T9"
  "xje2PfAq4AfhYUQlowdy/4c+ru78GbHomaj/JPARVRZYYzPFP6+FY1b1AZFxKBFTgMns4tx51yfC68BvEPNopLL21eb7duyLkTIF"
  "+r0fcv7s5YvVyudQPduYaKYgeHUFcL1P7vDi5xAJkXk8R2rV915PY0QMRiyK4n28HZEnxOktm7Y98ORogT1CAK0wsLJ4QDK/bvkl"
  "Cl8UkUUiFvUxineKqKAmwDt5IFfECyqCsWIiVB2q+ozAdzY1P3BPkRlYIbDSlwHQ/XfY/Lrlf6LIl4wxp6KK11gVvCAmABwAV9Qn"
  "oTsSRPDePyfotzY1P3D3SEXrg4BsRcEwrfRHz1q6KIqiVSL2E6oe1dgVbIQJ1zFoL2x7QEUiK2JQdY/HcfzV37/98DMDuSoh0P13"
  "0jFzlq0UMdcZYyLn804CyEHDAFtBrUlZ732s6r/+ZsuDKw4mWsuBwjz/8KVz8fZ2Y1LnOJ8D1IHYcJGCDgBsB2KtSeN9/jGMu2LT"
  "fzy89UCgHlYkbaAhgjVu/pylH1MfPScmOif2uTgx9gHmoAN2vhbQ2OdiMdE56qPn5s9Z+jFY4xLmRiFCL2RhagMb8vV1yy6zYm4H"
  "xKuPBaJwQYJGMDUSGzERoE79FU3ND95RZG8o7x9SVG2gIVrP+rh+1rLLIhutVnUKXiVE5aCRjtVgCnMUWIkuqK2av/mV7rW/baAh"
  "2sxmP4T3D4pzBOvi+rpll0USrfYaO/pzyUFBoxWrFcQbiWys8eVNzQ/eUWTxgD10I412N5h9gDmoRLFaQI3X2EcSra6vW3YZrIsb"
  "d9WDDDtCJyPM+jnnnh6ZzK+8Ol+Y1AkpuaBSRmoPghFrYt93RlPLI0/tL/sh+4nc/oiZF8xJp+MXBHOo4jTAHDRWUAtWFP9uLhed"
  "9Nb2e1uKjA7Fcgg0GFhh0qn4X4ykDlOcDzAHjaH9MIrzRlKHpVPxvySziQ17Lacwe/HNBtbF8+o2fM3a9BKn+TjkmIPKAGrrNB9b"
  "m14yr27D1wp+2gxiORJvcmTdeSelhGdQbwrQh0FgUFl4D8AjxueVRZub739hdz9t3hudE6gjdd8zmJQm5a0B5qCyCdOKYjCpSN33"
  "oNE27styNNAQrWGNmze758LIZhY7zbswcRJUdkQn1sNFNrN43uyeC9fsNj2+C9jNXEYD2M6azJ0ichj4kNUIKlOoUUnWMh73oa45"
  "t67jTA/rdECEbrSw0m+dW3uBsekTkgmUEJ2DyneA6DX2xqZP2Dq39oKkdjqZcCkA/QEFRL3/SiEyB98cVO5QC3hNmEUKDCP9M4Kf"
  "PsOaaJ2q22OwGBRUpvIiFufjhqaWh34FjdY07hodmr8UMUb3MvsSFFSOUvAixhjMX0KSpROA+uln10pF5e9FZHqwHEHjCGkFI6ra"
  "qtneo5tan2g3ACaT+URko+mKdwHmoPHkoxXvIhtNN5nMJ/q9sjGfBKMgGk5S0DiDWsFowjCYZFCop6k6SZrABAWNI5xRo+oE9DRo"
  "tGb+7PwCkPleHcFuBI1H21Fgd/782fkFRnELRWxFoflHADpo/AVp1IvYCsUtNCqcIAnHwT8HjVepIKhwgkGoD+cjaILE6nqD6rxQ"
  "Jho03lHWpNnpPAPUEIAOGv8+GqDGiJj6pAF5yHAEjVueRdUjYupNofN6UNBEGBtqWC8YNKFCdZgZDJpQCkAHBaCDggLQQUEB6KCg"
  "AHRQADooKAAdFBSADgoKQAcFBaCDAtBBQQHooKAAdFBQADooKAAdNKlUdhvPC0mVtpFkLY0qk3YJQnFRnGpx9+ugcQO0kQTkOIbe"
  "biEXgzUQRTppO4bk4oToTEqprABT2NY9LJorY6AFsBa6eyGbE2ZMU075QMyJ8z1HzfW8b3bSE3WyRWlV2LTF8Idm4flXLK/+wdDd"
  "K0ypUjIpiF2At+yALkac7W3CCQs8F5yV449Pjzl6rmIzhdbrk/hR+/GPJv9me4SX3zDcvzbioXURW98xHFKrIVrvLUDOq1s2Jqck"
  "stCThVQEf/GZHFdckKemVomzQl+u3zOKTE7HIfTDai1UZBSTgc2bDd/+cZp7HktRU6W7gkK5ypqkhb7X0jxkSw60AikLbV3CkbM9"
  "/3hdlg+f5OjpEGKXnIDQIWRPeZ9AUVkBqYxy14MprvteBjGQTpUf1LbQIKOjW0inlIoMyY7xo/3UL/WBFmE++VjH3d/s5cMfdLTv"
  "FLQQtQPM+7ZnkYW+HHS2C5cuz3PHDVmqK5LXjCkfkI1JQO7qFc75o5gfXNdHTZXiSrA/hCn1RenJwpGzPbd8LctRczztHUIqCs1B"
  "hpMNshbaW4Uzz4i5+UvZXRF8LINBEeT2bqG7F85aFHPnjb386Ou9nHFKTOxKc41LNigUSU56FME/XZflyLp+mIMO4EkXQfsO4dwl"
  "MV9pybHiBxmmTU2iYMmtBUlENgaWLIq56qI8H1voMCjZHqGjW0p2s0WlPPDtbcJXr8px6kmJzQgwHzzUnTuEqxtzrNtgWftsxNRq"
  "xflSg6yctSjmqotyLF7oEVG6ugWvQkU6+dmSJRtK9Zjs7oUTFziuuDBHT2eAeSSffM4Lf3N5jqdfsqMO80CQraEAcp7FC2NEoKtb"
  "UJLvjcUWVCXBSkwyaXL+WTE1U5WONiEKO4mP2Lgk2wsfOtZx+kmOx9dH1E4Z+Si994i8O8iljcZjBnQcw4xa5dzTY/JZwYYR4IhK"
  "NQH7vI/HPPbraORBVmjvEqwdGJHdLmtRDiCXDGhjkrt34SmOo+Z6sn0SWkSOwjnO9wkfPt4xa4ansyd5Ah7MLOKuiNwlGAtLTtu3"
  "tSgnjT7QArkYTpjvsBlwvQS7MQo+OpeHukOV+sOVZ182pKsUpwcBctFanFae1mLMgC4e/FFzfVnXZWhhelYLO53LbsdQfN1IeU7+"
  "eA9RCo6Y7Vm/0R4kyIm1uPKiPA3jBOTSAa2QssoRs5Nio3KCoVhnbAxJeimtyVSTA3VJ7lQVJOp/PZcTcjnK7uIqgFWOmJMMCId6"
  "nosgt+83a1H+IJd0UKiUV7ljEeR0GjKVSi4rNG0VNr4W0dRs2NIivFPIk8cOjqpTZs3wHH9M8jX3MA8WeroF55KZu3LRUM/z7um3"
  "JeMc5JICXfR55SDnIJWC6qnKtrcNP/tZisfWR7y22dDe2V8gNbA24t+eLdwAKTh0uueEBZ5lZ8YsWxxTVa10d8muTEM5+OkhReQu"
  "IbI67iPymAFdLtFrao2ys024ZU2aux5O8YdmQyYNFWmldorushnFlV9Kv6f2heqxx9dHPPbriNt/7vivF+Y5/6wYUejOlu+Ad3dr"
  "0Z+1KM/0WwB6EIsBMHWa8stfR1x/S4ZX3jTUVCszp2lSr+sZ0mREZKF2SlLc+/KbhmtWVXDfL2NWXtPHMUd5OtulrCzIwIhsre7D"
  "Wsi4B3nSAF3MTlRklG/eluG7P0lhBA49JCnkGa63V2VXOqyqAqZUKk/8JuLF1y03fiHL0jNjOjvGHupiYX3ikXXCRuRJBXQR5qpK"
  "5W+/m+GHP01z2CEJjXE8MqkyD0yfqnT2wJXXV/Ldv8lyydI8nW1jA7WR/jJOVd1vrcVE1ISP0JkK5W+/W8GtP08xe6bi4pFf0hW7"
  "ZMAYWeWvbqpAgIvPzZc+Ugv09kF3r/DHp+e54vxCGecEjsiTBmjnoKZW+eHdaf75pylmzdARicr7i9bGQGWF8uVvZzh6rufU4x1d"
  "PaWJhkYgzsGH5nvu/kYPn/54DH7iR+Q9zsNEPCjvobpa2fCS5cbb0sycXpoaYe8p1FAIX/52BR3dSS67FCuzjYG+XmFZQ8ynz4zp"
  "6hQ6C7N+dhLVzky4Q9XCxc3mhOtvyZCP+7swDempLYKxhiiyRJHFRhYzjASz81BdpfzuTcN3fpymokpLtoBVCpajs2vygTxhgfYO"
  "qqYoD6+NePoly9RqhhydrbU45+hs72b79ja2v9vGzu3tdHf3IgJ2iIS4OEnt3fVIik1NlsrKJONQqkGhncTVjBPOQ0cWurqEW+9N"
  "kUkPLTpKYXqtdWc7Mw+bzkf+6AROWngsmXSKna0dbHj6FV5+6U36sr1Mra3GDXKHKMnayZ3twu33pbjxi1m0VyBUGQaghzUQ9DCl"
  "Rnl4bYqNr1mm1QzunUUE7z192RxXX3MRV197Ee87cvYeP/f8hlf55o0/5hePPs206TWDQu091FQpD66LuOZiw6yZSj4f2jQEyzFM"
  "Ay3A4+sLoVAG95yqSi6X559u/Qo33HQt7ztyNt4rLnbEscM5hyqcvPA47vzp1/ncFy5m584O7CD5ONUklffuTuFXz1vSGQ0dRAPQ"
  "w3zcRNDVKbz4uiGdHnwgKGLo6uzlOz/4MuddeCZxPka9Yoxgi4NCa5OFqM7jnGfFqj/nsiuX07qznWiQwo3in3/mZQsCGqJzAHrI"
  "g0EP6bTy+luGt1oMmdT+I6K1hvb2Li5o/DgXXbyEfD4mSkWIkX3+fNJbRFmx6s+Zt+AIenv7dvnvfX2mTFrZ+Jqhs92QsqG5YgB6"
  "6G4Da2FHm9DbJ4OWcqoqUWS58nMXoKpDSs0ZY/DeUz2lkkv/7Fy6u3oHzXxYC60dQmfv5M4+BKCHC7QmR7NpsyV2SfpqfwPBbDbP"
  "0fVzef8Hji7AOjQ/IJLUSJyx+CSqqiv2OzhMVutAW6ewZZshldIQoQPQw5BAT9/gj3VjhFwux1H1dVRWVaCq+7UOu79XRDjy6DoO"
  "mVFLHMf7fa8I5OOkoWLIcASgh39Aw4DGHMQSkyLYQ4vqAeYA9IEG6SGAk/jniG0t28nn4iGDWXwvwNvbdtLR0Y21dtdr+3lwhO6q"
  "AegDANnDgiM9qWj/U83eK5WVaTa99hZvbW5JXhvi/Lgv/OJnn/4d7a2d+03diUDeJfXSR8zx5PMSInUAehgDQw+H1PohVbgZY+jq"
  "7OHuOx9FRHBDmPVQ1cJWEco9dz1GpiK9C/B9yXmYUgU1VZSk4i8APYG8c1+fsOAIpe5QT26QaWbnPLXTpnDb/7yPjc+/TioVkc/H"
  "+4U5n4+xkeW2H97H+n/fyJQpVfj93AhGoC8nHH+MY9o0JR8HLx2AHobliGOYPl15f72nbwiPd2OSOo4rLl3Ba//vD6RSEarJtHdx"
  "ZjD5cogI6XSKn/3vX7Dy735YqOdwg34m72Hh8R4xIWUXgB6u5QCMVT6+KMbFg2c8vFcqKtK8+04rFy//a352zxMA2MhirRnwZeno"
  "6OamVXfwxc/dTCaTGtoN5mBqtfKxUxwuJ2WzD8pE1oSqtiuu2jjno0mn03dbB18x4pynsrqCjo5u/uLq/8Ed/+sBFp+1kFNOfT+Z"
  "TIqdOzt4+tcvsfYXz/HG629RO20KIINmNoyB9k7h3NNjjq139PYEoAPQw7UdQC4Hs2Z5/nRpnhv+OcPM6YOvJfTOk0pFpDMpnv/t"
  "a/xm/UukomQnI/WKc56q6gqmH1JbsBmDewdVSEXK1f8pH3xzAPrgonS2W/jMp/L85OEU7+wU0qnBsx6qijqlurqSmpoqfKF9kkji"
  "H3zBSw/ppFrY2SEsW5zntBNjurtLF52LG1xO1ptoQk6s5PNw6Azluitz9GaHt+LZe08cO7zzeF8YFMZuUIsx8O/35WHmNOW6q3LE"
  "cenIUoWqTFKHHbvJWdk3IV2dtUld9PlL8vzZ8jzvtJZukyIj0NUjXP/ZPuqP8GSzpWniqAqpNDz3iuGtbcLUQ3RX99TJBPaEHaaI"
  "QDYr/P1n+/jYyY4dbaMLtRSsxvY24dpLcjSem6ers3SNZpyHdKXyf5+KOPvqKr59W5rt7cLUaZML7AkNdBxDJgV3rOrloye6XT2f"
  "R9pfGpPs9PXOTuGaS3KsuKaP7q4xyGooVFUmjRlvXp3h09dWcvOtmUkF9oROJBkDfX1QXQmrb+jl3DNi3m1NejmPROQUkmVf2T7o"
  "7Bb++3/JsfLaPrq7x25EVmx2M3Oa0tYp3Lw6PanAnvCZUWsTqKsq4EersvzdVX14D20d/c1YhhuxRRJovML2VmHWDOXW67N85bP9"
  "MI9llkE1ATaKYEYB7JsKYH/z1gw7BoDtJhjYkyLVb0xiP3qz8N8uy7HmW7188vSY3myymsQVuvZbW+jeL/01zFLo5ln8vjHJjlM7"
  "2hP7ctVFee7/fi+fakg6jhpTPimzgWDPnKa0dgrfWJ1m6ecrufnWxGPXTLCIPWk6+Bch62wTTjrW8aNVvfzq+Yg77k/x9IuWd9sE"
  "9Qm0kdX3WJJ8DM4Jzif7ax8+y3P2R/Jcfl7MvKMduV4pi57Qg4GdKoDd1iHctDrDvz6S4jPnxvznpXnq5nhyPUI2d2BPrUkHdLnc"
  "/dZCT29ytc44OeaMk2M2NxteeM3w7MuWpq2Gt3cIrR3J5pWxS/b/mzFN+eAxnoUfcJywwDFzpuL6hM72gnWx5QPvUCN2W0fisROw"
  "c/zp0pg54xzskgEdldGzoJh9KPZMrjtUOfLwmPOWJC1oO7qE3mwCqvdJn7qKCk1aeXnoyyYgi6HsovJQzvMeHruDXRH70nPzXLo0"
  "HrcRe9QxE5Ic6fZWKbt1SEWwc/mkW2lxqjsVQWZq/85BzhXgL/zfSPmBLCQ32/ZWGfK6yr1F7G+sznDX/0nzmU/lx6UVGfVBYVJG"
  "Kby5JWlWWI4DD5H3Dvq8JoPI2PVvXWEGDBrL8aKKgI+T8zzcfb73ALuTAem+8TVBM+pAqyYprld/b9F4eKuyxzLaDcxylLuSyr6k"
  "yc5bLYZ0Wg+ofe/e0n3JBE0VN++W7itXsEcdaK9QmVF++6rh7e1Dq3wLGj6ImQpl4+uGLW8f/DneE2y4aXWapZ+vKvsJmpJE6HQa"
  "mt8xrH02Il0RunCOxjlWgYefjIhjGbGhyp4em7KfeTSlOuHGwM9/EeHCQtERfwKm07C12fDE0xHVVSO/n8zerUh5gl0SoL1P1tb9"
  "+/MRD/wyxZTa0d2RalIB7SBTrXz/X9O8W1jMMJqBaX9g72hnzME2pYwkmZRy421ptjYbqipDn4qDVRzD1OnK409G3P1IiqlTkt1x"
  "S/HE3VutyNJr9/TYpa4VKRnQqlCRgS1vG/7qpgy5wmaVAeqDgLlGefUNy19/J4MxWnIrt2e6r78Iqgh2ZQHsUkFtD6k59vpSnoDq"
  "Snj5Dcvb24VzzoiJjJCLCSuihwlzzRSl+V3DlX9fyeYWw5Qx7szkCyW5UyqTnWzXPhvx0JMperuFuYcp9/1blCyHG+UJKZlXt6zk"
  "TieyyQ5RS06L+cfrssyYpnR2JjOJoSn4PoJBwS8bC9U1ygu/s1x9fQUt24XqKkpiNYYMVeE6ZnPQ3SMcPtvTl5OStBQeE6CLULd1"
  "CvOO8Nzw+T7OXJTUUfT0JuWcyORevVx8ohUf1akIKqqVXFa48+GIG2/L0JeDykz52rZi6W0uR8nKascMaEgeUb3ZpDTzgrPzXHxO"
  "nlOP91RWKXjwTiZ1NiSdKhRECezYKTy5wfKTh9I8ucFSW6PYQvFUuUukdB56TIGG/qnwti4hnVI+OM9zxsmOk451HD5LmTVjck7E"
  "KLBlm7DlbcMzL1l+/YLlzS2GKIIphe2Ww4xrGQI9MFqrh54s9OWTXhrVlcrUKcnFm3TWQ5NmNX25pMqvskKpSBe8dMgM7dvKlssH"
  "KQ5qqiqSzd/RxBu2dRTM9CSMRpl0UgdDoYtpSHGOI6AHpn8YMGKPosl7cVTBBVsxvoHe20UNChrymCycgqAAdFBQADooKAAdFBSA"
  "DgpABwUFoIOCAtBBQQHooKAAdFAAOigoAB0UFIAOCgpABwUFoIMmG9Ch4jhookhNaJ0YNHEkYlR9k4ghrA0JGseBWUUMqr7JAJ2F"
  "HToC0EHjlugCw50GkTckAB00zoEWBETeMChN4XwETZA43WREeVGT4BwGh0HjdjSoKKK8aAS7QdVlQUIKL2i8+mej6rKC3WA2bUu9"
  "DrrJiCVkOoLGIc9aYHfTpm2p1w2scSBPi1hVJDSbChpn4Vm8iFWQp2GNS6a+vX8UvCSbgwUFjSukBbwkDBdqOXxf3+Oxi1sFY4Pt"
  "CBpPdkMwNnZxq+/rexzANNJom1qfaBfkCWMiFHHhRAWNE7vhjIkQ5Imm1ifaG2m0Zk3hmx7/fVXvJVTgBY0TCRhV7z3++wBrEsux"
  "xsEK09Ty0FPexxuNsQKEwWFQucsbY8X7eGNTy0NPwQrTPyjkFQFUjLkx2SQi+Oig8vfPYCRhFi0wXLQXSZSeu7X9Xu9yLxqJDGjw"
  "0kHlCrMzEhnvci/O3dp+bzE6DwAaGlhr1rEuRnWViJUQooPKdzAIIlZQXbWOdXEDa80AX92vRhrtGuCYOb2/tCa12GneCWLDKQwq"
  "H5jVWUlZ5/NPvtlSeVYjsKYQnd8ToYujRFjjYrFf8Ph8KCsNKjeeBcHj87HYL8Aat2a3H9gtRbfGNdJoNzff/wLq/sGatNX3bOET"
  "FDSmVsNZk7ao+4fNzfe/0EijZUB03sNy9L/WYOFMP2/Obx8zJrXEa84RrEfQmA8E09b7/C/eaDnlHFhrYJ3b3UHsq3bDAP6ImRfM"
  "SafjFwRzqOK0UGIaFFRqmL1gRfHv5nLRSW9tv7elyCj7txy75KHRvrX93hav8YUiUtz9Mky4BJUcZhBERLzGFyYwN1r2Mfm3n4ib"
  "+OmmlkeeitVdnuSmhTDpElRCmBUEI5GJ1V3e1PLIU3vzzUOxHAPUEMG6uL5u2WWRRKu9xi708wgqEczeSGRjjS9van7wjiKL+3vX"
  "EDzxuriBhqip+cE74ji+3EhkQTTYj6BRthlqJLJxnMDcMASYAYaUudjMZr+QhalXutf+trZm/mYj5nwRYxSNQ3Ve0IiiDLERa0UE"
  "p+6Kpm0P3rGQhan1rI+H8v4hw7iBDflipMbHDapssyYVKcSEyZegkfEYsTWpSJVt+LihGJk3sCE/1F9yAD44MeXzD186F29vNyZ1"
  "jvM5kmKmkKsOOiCWHYi1Jo33+ccw7opN//HwVgYZAI4Q0P1QAxwzZ9lKEXOdMSZyPu+S/F7IVwcNzSsrqDUp672PVf3X32x5cMXu"
  "jJUAaEhK9gBW+qNnLV0URdEqEfsJVY9q7AhgB+130IeKRDZpsugej+P4q79/++FnBnJ1IL95BFJv/XfS/Lrlf6LIl4wxp6KK11gV"
  "vCRghzTfpPfI6gWMkUgQwXv/nKDf2tT8wN0HE5VHGOhitF6phcGhzK9bfonCF0VkkYhFfYzinSIq/TnsAPiET1ioKuIFFcFYMRGq"
  "DlV9RuA7m5ofuKfIDKyQA43KowD0ntEaYP7s5YvVyudQPduYaKYgeHWoesD7AdkRCZCPf3jfez2NETEYsSiK9/F2RJ4Qp7ds2vbA"
  "k/tipsyA3vuHPK7u/Bmx6Jmo/yTwEVUWWGMzxT+vhWl5DXM141JSGCrJriyw4rzrE+F14DeIeTRSWftq8307RgvkUQZ64IeG3T64"
  "mTd7+XEi5kQv8SJU3meMqffqawWpL9zpIVKPm8gsomiTEdPuvW9CdIvR6BlVv/GNbQ+8ynuKiPbKw4jq/wPLPHrk6HuZyQAAAABJ"
  "RU5ErkJggg=="
 ),
}
FAVICON_PATHS = {
 "/favicon.ico": ("favicon.ico", "image/x-icon"),
 "/favicon.svg": (None, "image/svg+xml"),
 "/favicon-32.png": ("favicon-32.png", "image/png"),
 "/favicon-16.png": ("favicon-16.png", "image/png"),
 "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
 "/apple-touch-icon-precomposed.png": ("apple-touch-icon.png", "image/png"),
}
def favicon_links():
    v = VERSION
    return (f'<link rel="icon" href="/favicon.ico?v={v}" sizes="16x16 32x32 48x48">'
            f'<link rel="icon" type="image/svg+xml" href="/favicon.svg?v={v}">'
            f'<link rel="icon" type="image/png" sizes="32x32" href="/favicon-32.png?v={v}">'
            f'<link rel="icon" type="image/png" sizes="16x16" href="/favicon-16.png?v={v}">'
            f'<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png?v={v}">'
            '<meta name="theme-color" content="#241a4d">')
def favicon_bytes(path):
    name, _ctype = FAVICON_PATHS[path]
    if name is None:
        return ICON_SVG.encode()
    return base64.b64decode(_ICON_B64[name])


# ---------------------------------------------------------------- UI
PAGE = r"""<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>KirraNVR — easy cameras for KirraNAS</title>__FAVICON__<style>
body{font-family:system-ui;background:#17102b;color:#f3efff;margin:0}
header{background:#241a45;padding:12px 18px;display:flex;gap:12px;align-items:center;flex-wrap:wrap;position:sticky;top:0;z-index:5}
header b{font-size:22px}.tag{color:#e8b64c;font-size:13px}
nav.tabs{display:flex;gap:6px;flex-wrap:wrap}nav.tabs button{background:#33265e;color:#fff}
nav.tabs button.on{background:#e8b64c;color:#17102b}
main{padding:16px;max-width:1280px;margin:auto}
button{background:#e8b64c;border:0;padding:9px 14px;border-radius:9px;font-weight:700;cursor:pointer}
button.ghost{background:#33265e;color:#fff}button.danger{background:#b33;color:#fff}
input,select{background:#241a45;color:#fff;border:1px solid #4a3a7d;border-radius:8px;padding:9px;margin:4px}
.card{background:#241a45;border-radius:14px;padding:16px;margin:12px 0}
.grid{display:grid;gap:12px}.grid.c1{grid-template-columns:1fr}.grid.c2{grid-template-columns:repeat(2,1fr)}
.grid.c3{grid-template-columns:repeat(3,1fr)}.grid.c4{grid-template-columns:repeat(4,1fr)}
.grid.c5{grid-template-columns:repeat(5,1fr)}.grid.c6{grid-template-columns:repeat(6,1fr)}
.grid.c8{grid-template-columns:repeat(8,1fr)}
.grid.c5 .cam,.grid.c6 .cam,.grid.c8 .cam{padding:8px;margin:0}
.grid.c6 .cam,.grid.c8 .cam{font-size:12px}.grid.c6 .muted,.grid.c8 .muted{font-size:11px}
.grid.c6 .ptz,.grid.c8 .ptz,.grid.compact .ptz{display:none}
.grid.compact .cam{padding:8px;margin:0;font-size:12px}.grid.compact .muted{font-size:11px}.grid.compact button{padding:6px 8px;font-size:12px}
.grid.c5 button,.grid.c6 button,.grid.c8 button{padding:6px 8px;font-size:12px}
.preview{position:relative}.preview img{display:block}
.preview .refreshIcon{position:absolute;top:8px;right:8px;width:38px;height:38px;border-radius:50%;
 padding:0;font-size:20px;line-height:1;background:rgba(23,16,43,.82);color:#e8b64c;
 border:1px solid #e8b64c;box-shadow:0 2px 10px rgba(0,0,0,.5);z-index:2}
.preview .refreshIcon:hover{background:#e8b64c;color:#17102b}
.preview .reconnect{position:absolute;left:50%;top:62%;transform:translate(-50%,-50%);z-index:2;
 background:#e8b64c;color:#17102b;box-shadow:0 4px 16px rgba(0,0,0,.55);white-space:nowrap}
.offlineBadge{color:#ff9a9a;font-weight:700}
@media(max-width:1100px){.grid.c6,.grid.c8{grid-template-columns:repeat(4,1fr)!important}}
@media(max-width:760px){.grid{grid-template-columns:1fr!important}}
.cam{cursor:grab}.cam.drag{opacity:.45;outline:2px dashed #e8b64c}.cam img,.thumb{width:100%;border-radius:10px;background:#000;aspect-ratio:16/9;object-fit:cover}
.muted{color:#cbbcff;font-size:13px}.conf{color:#7ee787;font-weight:700}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}label{font-size:13px;color:#cbbcff}
.hour{padding:5px 8px;border-radius:7px;background:#33265e;cursor:pointer;font-size:12px}
.hour.on{background:#e8b64c;color:#17102b;font-weight:700}
.steps{display:flex;gap:6px;flex-wrap:wrap;margin:10px 0}.step{padding:7px 12px;border-radius:999px;background:#33265e;font-size:13px}
.step.on{background:#e8b64c;color:#17102b;font-weight:700}.step.done{background:#2e7d4f;color:#fff}
.ptz{display:grid;grid-template-columns:repeat(3,42px);gap:4px}.ptz button{padding:7px 0}
.timeline{position:relative;height:54px;background:#120b26;border-radius:10px;margin:10px 0;overflow:hidden}
.timeline .bar{position:absolute;top:22px;height:12px;background:#e8b64c;border-radius:6px;min-width:8px;cursor:pointer}
.timeline .bar:hover{background:#ffd97a}.timeline .bar.playing{background:#7ee787;outline:2px solid #fff}
#player{width:100%;max-height:62vh;background:#000;border-radius:12px}
.recbtn{display:block;width:100%;text-align:left;margin:4px 0;background:#33265e;color:#fff;font-weight:400}
.recbtn.playing{background:#2e7d4f}.health-err{color:#ff9a9a;font-size:13px}
.timeline .now{position:absolute;top:0;bottom:0;width:2px;background:#ff5a5a}
.timeline .playhead{position:absolute;top:0;bottom:0;width:3px;background:#7ee787;box-shadow:0 0 6px #7ee787;display:none}
.sumbar{height:12px;background:#241a45;border-radius:7px;overflow:hidden;display:none;margin:6px 0}
.sumbar div{height:100%;width:0;background:#e8b64c;transition:width .5s}
.timeline span{position:absolute;top:3px;font-size:10px;color:#cbbcff}
.alert{display:flex;gap:10px;padding:10px;border-bottom:1px solid #33265e}
.tabpane{display:none}.tabpane.on{display:block}
#toasts{position:fixed;right:16px;bottom:16px;z-index:200;display:flex;flex-direction:column;gap:8px;max-width:min(92vw,420px)}
.toast{background:#2e7d4f;color:#fff;padding:12px 16px;border-radius:12px;box-shadow:0 8px 28px rgba(0,0,0,.45);
 font-weight:600;display:flex;gap:10px;align-items:flex-start;animation:toastIn .18s ease-out}
.toast.err{background:#a83232}.toast.info{background:#33265e}
.toast button{background:transparent;color:#fff;padding:0 2px;font-size:15px;line-height:1}
@keyframes toastIn{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
.dlgOverlay{position:fixed;inset:0;background:rgba(10,6,24,.66);z-index:210;display:grid;place-items:center;padding:16px}
.dlg{background:#241a45;border:1px solid #4a3a7d;border-radius:16px;padding:20px;max-width:440px;width:100%;
 box-shadow:0 16px 48px rgba(0,0,0,.55)} .dlg p{margin:0 0 16px;line-height:1.45}
.dlg .row{justify-content:flex-end}
.dlg.wide{max-width:780px;max-height:92vh;overflow:auto;text-align:left}
.editGrid{display:grid;grid-template-columns:1fr 1fr;gap:4px 14px}
.editGrid label{display:block}.editGrid input,.editGrid select{width:calc(100% - 26px)}
@media(max-width:640px){.editGrid{grid-template-columns:1fr}}
.badge{display:inline-block;background:#33265e;border:1px solid #4a3a7d;border-radius:999px;padding:1px 9px;font-size:12px}
.badge.off{background:#5a2030}.badge.live{background:#1e4d33}.badge.pause{background:#5a4a1e}
.badge.src-sso{background:#1e3a5f;border-color:#2f5b8f}.badge.src-app{background:#1e4d33;border-color:#2f7d52}.badge.src-pam{background:#5a4a1e;border-color:#8f752f}
.hddBanner{border-radius:12px;padding:10px 14px;margin:10px 0;font-size:14px;display:flex;gap:10px;flex-wrap:wrap;align-items:center}
.hddBanner.green{background:#173d28;border:1px solid #2e7d4f}
.hddBanner.yellow{background:#4a3d14;border:1px solid #e8b64c}
.hddBanner.red{background:#571f2b;border:1px solid #ff6b81;font-weight:600}
.cloudWrap{display:grid;grid-template-columns:250px 1fr;gap:14px;align-items:start;margin-top:8px}
.cloudLeft{display:flex;flex-direction:column;gap:6px}
.cloudLeft>button{text-align:left;background:#33265e;color:#fff;font-weight:600}
.cloudLeft>button.on{background:#b79cff;color:#17102b}
.leftsec{font-size:12px;letter-spacing:.04em;color:#cbbcff;margin:12px 0 2px;text-transform:uppercase}
.treeparent{background:#1d1438;border:1px solid #4a3a7d;border-radius:10px;padding:6px}
.treerow{display:flex;gap:4px;align-items:stretch}
.treetoggle{padding:4px 8px;background:#33265e;color:#fff}
.leftitem{flex:1;text-align:left;background:#33265e;color:#fff;font-weight:600;padding:7px 9px}
.leftitem small{display:block;font-weight:400;color:#cbbcff;font-size:11px}
.treeacts{display:flex;gap:4px;flex-wrap:wrap;margin:5px 0 2px}
.treeacts button{padding:4px 7px;font-size:11px;background:#33265e;color:#fff}
.treechildren{margin-left:16px;display:flex;flex-direction:column;gap:5px;margin-top:5px}
.cloudRight{background:#1d1438;border:1px solid #4a3a7d;border-radius:12px;padding:14px;min-width:0}
.cloudRight input,.cloudRight select{width:calc(100% - 26px);box-sizing:border-box}
#remotefields>span{display:flex!important;width:calc(100% - 8px);margin:4px;box-sizing:border-box}
#remotefields>span input{flex:1;width:auto!important;margin:0;box-sizing:border-box}
.cloudRight .pathrow{display:grid;grid-template-columns:1fr 240px;gap:8px}
.cloudRight .pathrow input,.cloudRight .pathrow select{width:100%}
@media(max-width:820px){.cloudWrap{grid-template-columns:1fr}.cloudRight .pathrow{grid-template-columns:1fr}}
.tokenOnce{word-break:break-all;background:#120b26;border:1px dashed #e8b64c;border-radius:10px;padding:10px;font-family:monospace}
</style></head><body>
<header><b>📹 KirraNVR</b><button class=ghost id=verChip style="padding:4px 10px;font-size:12px" title="Help → About" onclick="openHelp('about')">KirraNVR 0.3.15</button><span class=tag>Auto-discover · one-click add · no subscription</span>
<nav class=tabs id=tabs>
<button data-tab=live class=on>▶ Live</button><button data-tab=add>➕ Add camera</button>
<button data-tab=sources>📡 Sources</button>
<button data-tab=playback>🎞️ Playback</button><button data-tab=alerts>🔔 Alerts</button>
<button data-tab=system onclick=loadSystem()>🖥️ System</button><button data-tab=settings>⚙️ Settings</button><button data-tab=help>❓ Help</button></nav>
<span style=flex:1></span><span class=muted id=who></span><a href=/logout style=color:#e8b64c>Logout</a></header>
<main>
<div id=hddBanner></div>
<section class="tabpane on" id=pane-live>
<div class=row><h2 style=margin:6px 0>Live view</h2><span class=muted>Drag tiles to arrange your wall</span>
<span style=flex:1></span><button class=ghost onclick=refreshAll(this)>↻ Refresh all</button><label>Layout</label>
<select id=cols onchange=setLayoutPreset(this.value)><option value="1x1">1 × 1</option><option value="2x2" selected>2 × 2</option>
<option value="3x3">3 × 3</option><option value="4x4">4 × 4</option><option value="5x5">5 × 5</option>
<option value="6x4">6 × 4</option><option value="6x6">6 × 6</option><option value="8x4">8 × 4</option>
<option value="8x8">8 × 8</option><option value="custom">Custom…</option></select>
<span id=customGrid style=display:none><input id=gridCols type=number min=1 max=12 value=4 style=width:56px title="Columns"> ×
<input id=gridRows type=number min=0 max=12 value=3 style=width:56px title="Rows per page (0 = all)">
<button class=ghost onclick=applyCustomGrid()>Apply</button></span></div>
<div class=row id=gridPager style=display:none><button class=ghost onclick=gridPage(-1)>‹ Prev</button>
<span class=muted id=gridPageInfo></span><button class=ghost onclick=gridPage(1)>Next ›</button></div>
<div class="grid c2" id=live></div></section>

<section class=tabpane id=pane-add>
<div class=card><h2 style=margin-top:0>➕ Add a camera — the easy way</h2>
<div class=steps id=wizSteps><span class="step on">1 · Discover</span><span class=step>2 · Choose camera</span>
<span class=step>3 · Username & test</span><span class=step>4 · Done 🎉</span></div>
<div class=row><input id=cidr placeholder="Networks e.g. 192.168.11.0/24, 192.168.22.0/24" size=38 title="One or more camera networks, comma separated. Blank = this network.">
<button onclick=discover()>🔍 Discover cameras</button>
<input id=brandSearch placeholder="Search brand e.g. Hikvision, Reolink, Tapo…" size=34 oninput=renderFound()>
<span id=discMsg class=muted></span></div>
<div id=found></div>
<details><summary>Manual add (paste an RTSP URL)</summary>
<div class=row><input id=mName placeholder="Name e.g. Driveway" size=18>
<input id=mUrl placeholder="rtsp://192.168.1.50:554/stream1" size=42>
<input id=mUser placeholder=Username size=14><input id=mPass type=password placeholder=Password size=14>
<button onclick=manualAdd()>Add</button><button class=ghost onclick=testManual()>Test stream</button></div>
<div id=manualMsg class=muted></div></details></div></section>

<section class=tabpane id=pane-sources>
<nav class=tabs id=sourceTabs><button data-srctab=nvrs class=on>🗄️ Other NVRs</button>
<button data-srctab=agents>💻 Desktop Agents</button></nav>
<div id=srctab-nvrs>
<div class=card><h2 style=margin-top:0>🗄️ Other NVRs — Dahua, Hikvision &amp; more</h2>
<p class=muted>Already have an NVR from another brand (e.g. a Dahua at your parents' house)?
Add it here once: every channel becomes a KirraNVR camera you can <b>view live, record and
play back</b> alongside your direct cameras. Nothing is changed on that NVR.</p>
<p class=muted>📱 <b>About the QR code:</b> the QR/serial on the label identifies the box for the
vendor's phone app — it cannot stream video by itself, and KirraNVR does not use the vendor
cloud. The NVR must be <b>reachable from KirraNAS</b>: same network, a VPN/Tailscale link to
that house (recommended), or its RTSP port (554) forwarded on that router. Enable RTSP on
the NVR and use its local username/password. You may note the serial below for your own
records — it is stored privately on this NAS and shown masked.</p>
<div class=row><label>Brand</label><select id=nvrBrand onchange=nvrNote()></select>
<label>Name</label><input id=nvrName placeholder="e.g. Parents house" size=18>
<label>Host / IP / DDNS</label><input id=nvrHost placeholder="192.168.1.108 or name.ddns.net" size=24></div>
<div class=row><label>RTSP port</label><input id=nvrPort type=number value=554 style=width:80px>
<label>Web port</label><input id=nvrWebPort type=number value=80 style=width:80px>
<label>Channels</label><input id=nvrChannels type=number value=4 min=1 max=64 style=width:70px>
<label>Username</label><input id=nvrUser placeholder="admin" size=14>
<label>Password</label><input id=nvrPass type=password size=14></div>
<div class=row><label>Serial (optional, from QR/label)</label><input id=nvrSerial size=20 autocomplete=off>
<label>Record channels</label><select id=nvrRecord>
<option value=always>🔴 Record always</option><option value=off>👁️ View only</option></select>
<button class=ghost onclick=testNvr(this)>🔍 Test connection</button>
<button onclick=addNvr(this)>➕ Add this NVR</button></div>
<details><summary class=muted>Advanced: custom channel URL pattern</summary>
<div class=row><input id=nvrTemplate size=52 placeholder="rtsp://{host}:554/cam/realmonitor?channel={ch}&amp;subtype=0">
<span class=muted>{ch} = channel number. Leave blank for the brand default.</span></div></details>
<div class=muted id=nvrBrandNote></div><div id=nvrMsg class=muted></div></div>
<div id=nvrList></div></div>
<div class=card id=srctab-agents style=display:none><span id=desktop-agent></span><h3>💻 Desktop Agent — your computer's webcam in KirraNVR</h3>
<p class=muted>KirraNVR's own integration: install the small <b>KirraNVR Desktop Agent</b> on a
Windows/Mac/Linux computer and its webcam (or any connected camera) becomes a KirraNVR camera —
live view, snapshot and recording to your NAS. Nothing streams until you <b>confirm on that
desktop</b>, and Pause/Stop there stops it instantly (privacy). Tokens are generated here in
KirraNVR (KirraNAS does not mint them) and stored encrypted; revoke any time.
Configure the agent in its browser page:
<b>http://127.0.0.1:8771/</b> on that desktop (tray → Configure opens it).</p>
<div class=card style="margin:8px 0"><b>⬇️ Download Windows agent (EXE / MSI 0.3.7)</b>
<p class=muted>Get the ready-made agent installer for a Windows PC straight
from this KirraNVR — no GitHub trip, nothing to build. Download the
<b>Setup EXE</b> (recommended) or the <b>MSI</b> (managed/silent deployment),
run it on that Windows computer, keep the tray/agent ticks. Upgrading keeps
the saved config/token (no re-pair).</p>
<div class=row><a href="/api/agent/download/exe" download><button>⬇️ Download Windows agent — KirraNVRAgent-Setup-0.3.7.exe</button></a>
<span class=muted>Version <b>0.3.7</b> · 144,779,265 bytes (~138 MB) · <span id=agentExeSource>hosted on this KirraNVR</span></span></div>
<div class=row><label>EXE SHA256</label><input id=agentExeSha readonly size=66
value="8d24045473342fcdc6ebcdc8dd368ff7a347c2ed9a558c15652105ea27d323b9">
<button class=ghost onclick=copyTextEl('agentExeSha','SHA256 copied')>📋 Copy</button></div>
<div class=row><a href="/api/agent/download/msi" download><button class=ghost>⬇️ Download MSI — KirraNVRAgent-0.3.7.msi</button></a>
<span class=muted>Version <b>0.3.7</b> · 155,279,360 bytes (~148 MB) · <span id=agentMsiSource>hosted on this KirraNVR</span></span></div>
<div class=row><label>MSI SHA256</label><input id=agentMsiSha readonly size=66
value="98fecf4d28fde3ab30ffe49617472aed33f436ce345e8166aac697c4d3ba1aef">
<button class=ghost onclick=copyTextEl('agentMsiSha','SHA256 copied')>📋 Copy</button></div>
<p class=muted id=agentDownloadHostNote style=display:none></p>
<p class=muted>Check it on Windows (PowerShell):
<code>Get-FileHash .\KirraNVRAgent-Setup-0.3.7.exe -Algorithm SHA256</code>
(or the .msi) — it must match the SHA256 above before you install.</p>
<p class=muted><b>Steps:</b> 1) Download the EXE (or MSI) on the Windows PC.
2) Run the installer, keep the tray/agent ticks.
3) Tray → <b>Configure</b> opens <b>http://127.0.0.1:8771/</b> on that PC.
4) Below, press <b>🔗 Pair new desktop</b> and type the one-time code in the
agent page (it collects its token automatically) — or Create token and paste it.
5) In the agent page: <b>Detect cameras</b>, pick the webcam, check the
<b>live preview</b>, then Confirm — approve it here if it shows as pending,
and it appears in Live view. Pause/Stop on that PC stops streaming instantly.</p></div>
<div class=card style="margin:8px 0"><b>🔑 Agent connection</b>
<div class=row><label>Agent URL</label><input id=agentUrl readonly size=42>
<button class=ghost onclick=copyTextEl('agentUrl','Agent URL copied')>📋 Copy</button></div>
<div id=agentPanelDetails class=muted>Loading…</div>
<p class=muted id=agentPanelWarning></p>
<div class=row><label>Desktop label</label><input id=agentLabel placeholder="e.g. Study PC" size=22>
<button onclick=pairDesktop()>🔗 Pair new desktop (collect token)</button>
<button class=ghost onclick=createAgentToken()>➕ Create token</button></div>
<p class=muted><b>Easiest:</b> Pair new desktop → type the one-time code in the agent's
browser page — it collects and saves its token automatically (code expires in 10 minutes,
single use). Or create a token and paste it into the agent.</p>
<div id=agentPairOnce></div><div id=agentTokenOnce></div></div>
<div class=card style="margin:8px 0"><b>🔍 Desktop Agents on this network</b>
<p class=muted>How an agent is identified: it advertises <b>mDNS
_kirranvr-agent._tcp</b> with hostname, agent id (random id, <b>not</b> a
token), version, OS and camera names. Scan shows hostname / IP / agent id /
camera / status (<b>unpaired · pending · paired</b>). Identity alone never
adds a camera — the <b>pairing code/token proves ownership</b> (KirraNVR
stores only the token hash per desktop), you <b>approve here</b>, and the
desktop user <b>confirms there</b> before anything streams. Token/password
are never broadcast.</p>
<div class=row><button onclick=scanAgents()>🔍 Search / scan network for agents</button>
<input id=agentProbeIp placeholder="Desktop IP e.g. 192.168.11.50" size=24>
<button class=ghost onclick=probeAgent()>Probe IP</button>
<span class=muted id=agentScanMsg></span></div>
<div id=agentScanResults class=muted>Paired/pending agents are listed below. Press Search / scan to also find unpaired agents on this network.</div></div>
<div id=agentTokenList class=muted>Loading…</div>
<p class=muted>Steps: 1) Pair (collect token) or create + paste a token. 2) On that computer
open the agent page <b>http://127.0.0.1:8771/</b> (tray → Configure), enter the KirraNVR
address above + pairing code/token. 3) Detect cameras, pick one, confirm — it appears in
Live view. Use HTTPS / Tailscale for the KirraNVR address where possible; the agent warns
before accepting a self-signed certificate.</p>
<p class=muted><b>Same PC again?</b> <b>Connection lost</b> (network/NAS restart): nothing to
do — the agent auto-reconnects with its saved token. <b>Uninstalled, kept data</b> (default):
reinstall and it resumes with the same token and camera. <b>Deleted data / Windows
reinstalled:</b> on that desktop's card below press <b>🔁 Reconnect this PC</b> and enter
the code in the agent's Collect token box (preferred — same camera and recordings, no
duplicate), or Show existing + paste its token. <b>Generate NEW</b> only if the token is
compromised.</p></div>
</section>

<section class=tabpane id=pane-playback>
<div class=card><h2 style=margin-top:0>🎞️ Playback</h2>
<div class=row><label>Camera</label><select id=pbCam onchange=loadPlayback()><option value="">All cameras</option></select>
<label>Date</label><input id=pbDate type=date onchange=loadPlayback()>
<button class=ghost onclick=loadPlayback()>↻ Refresh</button>
<span id=pbMsg class=muted></span></div>
<div class=row style="margin:8px 0"><button onclick=pbFullDay()>▶ Play full day</button>
<span class=muted>Continuous play across every segment (gaps skipped). Or</span>
<label>⚡ Quick summary</label><select id=sumSpeed>
<option value=60>60× — full day in ~24 min</option>
<option value=300 selected>300× — full day in ~5 min</option>
<option value=900>900× — full day in ~1½ min</option></select>
<button onclick=makeSummary()>⚡ Make summary</button>
<a id=sumDl href=# download style=display:none><button class=ghost>⬇ Export summary</button></a>
<span id=sumMsg class=muted></span></div>
<div class=sumbar id=sumBar><div id=sumBarFill></div></div>
<div id=pbCoverage class=muted></div>
<video id=player controls preload=metadata playsinline></video>
<div class=row style="margin-top:8px"><button class=ghost onclick=pbStep(-1)>⏮ Previous</button>
<button onclick=pbToggle()>▶ / ⏸</button><button class=ghost onclick=pbStep(1)>Next ⏭</button>
<label>Speed</label><select id=pbSpeed onchange="player.playbackRate=+this.value">
<option>0.5</option><option selected>1</option><option>2</option><option>4</option><option>8</option><option>16</option></select>
<a id=pbDl href=# download><button class=ghost>⬇ Download</button></a>
<b id=nowPlaying>Pick a recording below, click a gold bar, or ▶ Play full day.</b> <b id=pbClock style=color:#7ee787></b></div>
<p class=muted>Gold bars = recordings on the chosen date (green line = where you are in the day). Click a bar or drag the time slider to jump. Quick summary = timelapse of the whole recorded day in a few minutes, exportable as MP4. Motion-only highlights arrive with AI detection (phase 2).</p>
<div class=timeline id=timeline></div>
<div class=row><span>00:00</span><input id=tlRange type=range min=0 max=24 step=0.05 value=18 style=flex:1
 oninput="tlLabel.textContent=fmtHour(this.value)" onchange=pbSeekHour(this.value)><b id=tlLabel>18:00</b></div>
<div id=recordings class=muted>Loading…</div></div></section>

<section class=tabpane id=pane-alerts>
<div class=card><h2 style=margin-top:0>🔔 Alerts</h2><div id=alertsList class=muted>Loading…</div>
<p class=muted>Motion/person/vehicle AI arrives phase 2 (local). Offline alerts use webhook/email in Settings.</p></div></section>

<section class=tabpane id=pane-system>
<div class=card><h2 style=margin-top:0>🖥️ System</h2><div id=sysInfo class=muted>Loading…</div>
<div class=row><canvas id=sysCpu width=320 height=90></canvas><canvas id=sysMem width=320 height=90></canvas><canvas id=sysDisk width=320 height=90></canvas></div>
<p class=muted>Graphs: CPU % · Memory % · Free GB (sampled every minute, last 3 hours).</p>
<div id=sysWarnings></div><button class=ghost onclick=loadSystem()>↻ Refresh</button></div></section>

<section class=tabpane id=pane-settings>
<nav class=tabs id=setTabs><button data-stab=rec class=on>Recording</button>
<button data-stab=users>👥 Users</button>
<button onclick="openSources('agents')">💻 Desktop Agents ↗</button>
<button data-stab=alertcfg>Alerts</button></nav>
<div class=card id=stab-rec><h3>Recording & storage</h3>
<div class=row><label>Record to (pool/share folder)</label><input id=storage size=30>
<button class=ghost onclick=browseStorage()>📁 Browse</button></div>
<div id=browseBox></div>
<div class=row><label>Default keep days (new cameras)</label><input id=retention type=range min=1 max=90 value=14
 oninput="retVal.textContent=this.value"><b id=retVal>14</b>
<button onclick=saveSettings()>Save</button>
<button class=ghost onclick=saveSettings(true)>Apply keep-days to all cameras</button></div>
<div id=storageStatus class=muted>Loading storage…</div>
<div class=row><label><input type=checkbox id=guardEnabled checked> ♻️ Storage loop guard</label>
<label>Keep at least free (GB, red)</label><input id=minFreeGb type=number min=0 step=0.5 value=5 style=width:80px>
<label>Warn below free (GB, yellow)</label><input id=warnFreeGb type=number min=0 step=0.5 value=15 style=width:80px>
<label>Max recordings (GB, 0 = no cap)</label><input id=maxRecGb type=number min=0 step=1 value=0 style=width:90px>
<button onclick=saveSettings()>Save storage limits</button>
<button class=ghost onclick=storageCleanupNow()>♻️ Clean up oldest now</button></div>
<p class=muted>Loop recording: when free space falls below your minimum <b>or</b> recordings pass your maximum, the <b>oldest finished segments are deleted first</b> — the segment currently recording is never touched. Every cleanup is logged in <b>🔔 Alerts</b>. Keep-days retention below still applies as well.</p>
<p class=muted>Each camera below has its own <b>Keep days</b>, which overrides the default above — moving the slider alone does not change existing cameras. Per-camera <b>Quality</b> (Original / H.265 / Web 720p) is on each camera card; the same settings in the KirraNAS KirraNVR module sync here automatically.</p>
<h4>📁 Recording destination</h4>
<div class=row><label>Destination folder</label><input id=destPath size=36 placeholder="/srv/pool/kirranvr or /mnt/share/kirranvr">
<button class=ghost onclick=destTest()>🧪 Test destination</button>
<button onclick=destSwitch()>✅ Switch destination</button></div>
<p class=muted>Local pool folder, a mounted network share (SMB/NFS mounted under /mnt), or an rclone mountpoint. <b>Test</b> checks writable + free space first. Switching <b>preserves old recordings</b> where they are — they stay playable — and restarts recorders onto the new folder.</p>
<div id=destMsg class=muted></div>
<h4>☁️ Cloud &amp; Shares — rclone remotes</h4>
<div class=cloudWrap>
<aside class=cloudLeft>
<button class=on onclick="document.getElementById('cloudRemotesCard').scrollIntoView({behavior:'smooth'})">Cloud remotes</button>
<button onclick="document.getElementById('destPath').scrollIntoView({behavior:'smooth'});document.getElementById('destPath').focus()">Connect a share</button>
<button onclick="document.getElementById('destPath').scrollIntoView({behavior:'smooth'})">Recording destination</button>
<button onclick="document.getElementById('rcMode').scrollIntoView({behavior:'smooth'})">Sync / Mount</button>
<div id=connectedRemotesLeft><div class=leftsec>☁ Connected remotes (0)</div><p class=muted>None yet — add one on the right; it appears here, expand it to see its shares.</p></div>
</aside>
<div class=cloudRight id=cloudRemotesCard>
<h3 style="margin-top:0">☁️ KirraNVR Cloud &amp; Shares</h3>
<p class=muted>Powered by <b>rclone</b> — record/sync to local folders, NAS shares and 70+ cloud storages (Google Drive, OneDrive, S3, Backblaze, WebDAV, SFTP and more). Same Cloud &amp; Shares experience as KirraBackup &amp; Sync.</p>
<div id=rcloneInfo class=muted>Loading…</div>
<h3>Cloud remotes <button class=ghost onclick="refreshRemotes()">↻ Refresh remotes</button></h3>
<div class=muted><b>Saved remotes</b> — each with 🔌 Test / 📁 Browse / ⚙ Configure / ✏ Edit / 🗑 Delete:</div>
<div id=remotesList class=muted>No cloud remotes yet — add one below, then press ↻ Refresh remotes.</div>
<div class=pathrow><input id=remotename placeholder="Remote name e.g. ip3 or gdrive" autocomplete=off>
<select id=remotetype onchange="remoteForm()"><option value=smb>smb — Windows/NAS share</option><option value=sftp>sftp</option><option value=webdav>webdav</option><option value=drive>drive — Google Drive</option><option value=onedrive>onedrive</option><option value=s3>s3</option><option value=b2>b2 — Backblaze</option><option value=dropbox>dropbox</option><option value=box>box</option><option value=pcloud>pcloud</option></select></div>
<div id=remotefields></div>
<p><button onclick="testRemoteForm()">1️⃣ 🔌 Test connection</button>
<button onclick="addRemote()">2️⃣ ＋ Add remote</button></p>
<div id=remotemsg class=muted></div><div id=remoteshares></div>
<div id=remoteBrowseBox></div>
<p class=muted>Pick the type first — the connection details for that type appear above (SMB: server/username/password; SFTP: host/port/user/password-or-key; WebDAV: URL/user/password; S3/B2: keys; Drive/OneDrive/Dropbox/Box/pCloud: browser sign-in). <b>Test connection</b> checks the details before saving. After a successful connection the <b>share/folder names list here</b> — 📁 Browse a share to select a folder (fills the recording destination below). Saved remotes appear in the left panel. Credentials stay in rclone's own config file (0600, passwords obscured/masked — never shown back, logged or stored in KirraNVR config).</p>
<h4>Recording destination on this remote</h4>
<div class=row><label><input type=checkbox id=rcEnabled> Connect rclone</label>
<label>Remote</label><select id=rcRemote style="width:auto"></select>
<label>Remote folder</label><input id=rcPath size=18 value=kirranvr style="width:auto">
<label>Mode</label><select id=rcMode style="width:auto"><option value=sync>Sync (local cache fallback)</option><option value=mount>Mount</option></select>
<label>Mountpoint</label><input id=rcMount size=22 value=/mnt/kirranvr-rclone style="width:auto"></div>
<div class=row><button class=ghost onclick="rcloneTestSelected()">🧪 Test remote</button>
<button onclick="rcloneConnect()">☁️ Connect / save</button>
<button class=ghost onclick="rcloneSync()">↻ Sync now</button></div>
<p class=muted><b>Sync</b> copies recordings in the background; if the remote is down, recording continues to the local cache and sync retries — nothing is lost. <b>Mount</b> makes the remote a folder you can pick as the destination above. ⚙ Configure on a share/folder selects it as the recording destination.</p>
</div></div>
<div id=camSettings></div></div>
<div class=card id=stab-users style=display:none><h3>👥 Users &amp; roles</h3>
<p class=muted><b>Admin</b> manages cameras, settings, tokens and users. <b>Operator</b> can watch,
play back, PTZ, start/stop recording and make summaries. <b>Viewer</b> is read-only (live + playback).
Usernames are case-insensitive, passwords case-sensitive. People who sign in with <b>KirraNAS SSO</b>
appear as <b>KirraNAS-managed</b> — their KirraNAS identity, role and per-app ACL apply automatically;
change their password/role/access in KirraNAS, not here. Own KirraNVR users below keep working when
SSO is not used. Every row is labelled by <b>Source</b>: <span class="badge src-sso">KirraNAS SSO</span>
managed in KirraNAS (not editable here), <span class="badge src-app">App-only</span> KirraNVR-only login
(editable here), <span class="badge src-pam">Host-PAM</span> host Linux account (managed on the host).</p>
<div class=row><label>Show source</label><select id=userSourceFilter onchange="renderUsers()">
<option value="">All sources</option><option value="kirranas-sso">KirraNAS SSO</option>
<option value="app-only">App-only</option><option value="host-pam">Host-PAM</option></select>
<span id=userSourceCounts class=muted></span></div>
<div id=userList class=muted>Loading…</div>
<h4>Add KirraNVR user</h4>
<div class=row><input id=nuName placeholder="Username" size=16>
<input id=nuDisplay placeholder="Display name (optional)" size=20>
<select id=nuRole><option value=viewer>Viewer (read-only)</option>
<option value=operator>Operator</option><option value=admin>Admin</option></select>
<input id=nuPass type=password placeholder="New password (14+ passphrase best)" size=24
 autocomplete=new-password data-pw-health data-pw-username-field=nuName>
<input id=nuPass2 type=password placeholder="Confirm new password" size=20
 autocomplete=new-password data-pw-confirm-for=nuPass>
<button onclick=createUser()>➕ Create user</button></div>
<p class=muted>🛡️ Essential Eight password tips: use a long unique passphrase
(14+ characters), never reuse or share it, store it in a password manager, and
turn on MFA / a passkey wherever offered. Strength is checked on this device
only — never sent anywhere for checking, logged, or stored in plain text.
Very weak passwords are blocked; Fair is warned but allowed.</p></div>
<div class=card id=stab-alertcfg style=display:none><h3>Alert delivery</h3>
<div class=row><input id=webhook placeholder="Webhook URL (optional)" size=42>
<input id=email placeholder="Alert email (optional)" size=28>
<button onclick=saveSettings()>Save alerts</button></div></div>
</section>

<section class=tabpane id=pane-help>
<nav class=tabs id=helpTabs><button data-htab=start class=on>Getting started</button>
<button data-htab=guide>User guide</button><button data-htab=trouble>Troubleshooting</button>
<button data-htab=about>⭐ About</button></nav>
<div class=card id=htab-start><h3>Getting started</h3>
<p><b>🖥️ System tab:</b> host, version, uptime, CPU/memory/disk graphs, recording status and warnings. In KirraNAS the HDD figures are labelled as the NAS host/pool/share; standalone shows the local disk; a plain container is labelled container filesystem, never a physical HDD.</p>
<p><b>☁️ Cloud &amp; Shares:</b> Settings → Recording → Cloud remotes (same experience as KirraBackup &amp; Sync): pick type (SMB/SFTP/WebDAV/S3/B2/Drive/OneDrive/Dropbox/Box/pCloud), enter details, 1️⃣ Test connection, 2️⃣ Add remote — connected remotes and their shares stay in the left panel with Test/Browse/Configure/Edit/Delete. 📁 Browse a share and ⚙ Configure selects that folder as the recording destination (Sync = local cache fallback, recording never stops if the remote is down; Mount = record straight to the mountpoint). Credentials stay in rclone's config file (0600, masked).</p>
<p><b>🟢🟡🔴 HDD banner:</b> green = healthy, yellow = space getting low (Dismiss hides it for today), red = limit reached and stays until fixed. It shows total/used/free, recordings size, estimated days left and keep-days. Change thresholds in <b>⚙️ Settings → Recording</b>: minimum free GB (red, loop guard deletes oldest first), warn-below GB (yellow) and maximum recordings GB (0 = no cap). The segment currently recording is never deleted; cleanups appear in <b>🔔 Alerts</b>.</p>
<p class=muted>1) <b>➕ Add camera → 🔍 Discover</b> finds cameras on your network (add other
subnets like 192.168.22.0/24 if needed). 2) Pick a suggestion, enter the camera username/password
(Tapo: create a <b>Camera Account</b> in the Tapo app first), <b>Test</b> shows the live feed, then Add.
3) Watch and arrange the <b>▶ Live</b> wall; recording, retention and quality are in <b>⚙️ Settings</b>.
4) Your desktop webcam can join too: Sources → 💻 Desktop Agents → Pair new desktop, type the
code in the agent's browser page (http://127.0.0.1:8771/ on that computer) and confirm there.</p></div>
<div class=card id=htab-guide style=display:none><h3>User guide</h3>
<p class=muted><b>Live:</b> drag tiles, layouts 1×1–8×8 + 6×4/8×4/custom, ↻ refresh finds a camera
that moved IP. <b>Edit:</b> every tile/card has Edit — name, host/IP, port, credentials, streams,
ONVIF, room, enabled; recordings survive edits. <b>📡 Sources → Other NVRs:</b> Dahua/Hikvision/Reolink/Uniview
channels become normal cameras (the box must be reachable — LAN or VPN/Tailscale).
<b>Playback:</b> timeline, full-day play, quick-summary timelapse + MP4 export.
<b>📡 Sources → 💻 Desktop Agents:</b> Pair/collect token or paste existing token in the agent browser page
(http://127.0.0.1:8771/), confirm on the desktop, Pause = instant privacy.
Full guide: <a href="https://github.com/KirraSyncAU/KirraNVR#readme" target=_blank rel=noopener style=color:#e8b64c>github.com/KirraSyncAU/KirraNVR</a>.</p></div>
<div class=card id=htab-trouble style=display:none><h3>Troubleshooting</h3>
<p class=muted><b>Camera offline / moved IP:</b> press ↻ on its tile — KirraNVR re-identifies it by
serial/MAC/UUID. <b>Tapo won't add:</b> create a Camera Account (Tapo app → Advanced) and use those
credentials, not your Tapo login. <b>Other-brand NVR unreachable:</b> a QR/serial alone cannot stream —
it must be reachable from KirraNAS (LAN, VPN/Tailscale recommended, or forwarded RTSP).
<b>Desktop Agent not detected:</b> check the webcam isn't in use by another app; tray → Configure (opens http://127.0.0.1:8771/); Detect cameras there; log at C:\ProgramData\KirraNVRAgent\kirranvr-agent-tray.log on Windows.
<b>Desktop Agent connection lost:</b> nothing to do — it auto-reconnects with its saved token.
<b>Agent uninstalled:</b> if you kept data (default), reinstall and it resumes same token/camera.
<b>Deleted data / Windows reinstalled:</b> Sources → 💻 Desktop Agents → that desktop's
<b>🔁 Reconnect this PC</b> code into the agent Collect token box (same camera/recordings,
no duplicate), or Show existing + paste. Generate NEW only if the token is compromised.
<b>Already belongs to desktop:</b> you paired that PC as new — use Reconnect this PC
instead, or revoke the old token first for a replacement PC.
<b>Still stuck:</b> Help → ⭐ About → Copy system info, then Report an issue (no passwords/tokens
are copied).</p></div>
<div class=card id=htab-about style=display:none>
<div class=row><span style="font-size:44px">📹</span><div>
<h3 style="margin:0">KirraNVR <span id=aboutVer>0.3.15</span></h3>
<p class=muted style="margin:2px 0">Auto-discover cameras, one-click add, record to your NAS.
Open source · No limitations · No subscription.</p>
<p class=muted style="margin:2px 0" id=aboutBuild></p></div></div>
<p><b>KirraSyncAU</b><br>
Concept, idea and project management — <b>Rasel Mahmud</b> (founder)<br>
Developed by <b>Ashi</b> and <b>Arizrah</b>, KirraSyncAU team.</p>
<p class=muted>
GitHub: <a href="https://github.com/KirraSyncAU/KirraNVR" target=_blank rel=noopener style=color:#e8b64c>github.com/KirraSyncAU/KirraNVR</a> ·
Organisation: <a href="https://github.com/KirraSyncAU" target=_blank rel=noopener style=color:#e8b64c>github.com/KirraSyncAU</a><br>
<a href="https://github.com/KirraSyncAU/KirraNVR/releases" target=_blank rel=noopener style=color:#e8b64c>Releases / check for updates</a> ·
<a href="https://github.com/KirraSyncAU/KirraNVR/issues" target=_blank rel=noopener style=color:#e8b64c>Report an issue</a></p>
<p><b>What's new in 0.3.15</b></p><ul>
<li>⬇️ <b>Download Windows agent is now the ready EXE / MSI only</b> (agent 0.3.7, version + size + SHA256 shown, admin-only download with resume) — no kit to build on the Windows PC. If the installer is not hosted on this server yet, the card says so plainly and tells the admin where to place the files.</li></ul>
<p><b>What's new in 0.3.14</b></p><ul>
<li>🖥️ <b>System tab loads instantly</b> from cache with an Updating timestamp, then refreshes in the background.</li></ul>
<p><b>What's new in 0.3.13</b></p><ul>
<li>🎥 <b>Browser tab icon:</b> KirraNVR camera icon (favicon + Apple touch icon) on main, login and setup pages — no more generic globe. Hard-refresh once if cached.</li></ul>
<p><b>What's new in 0.3.12</b></p><ul>
<li>🖥️ <b>System tab:</b> host/version/uptime, CPU/memory/disk graphs, camera/recorder status and warnings in one place.</li>
<li>📁 <b>Recording destination picker:</b> local folder, mounted network share or rclone mount — Test before switching; old recordings are preserved and stay playable.</li>
<li>☁️ <b>Cloud &amp; Shares:</b> KirraBackup-style rclone GUI — left Connected Remotes panel, type form, Test/Add, Browse/Configure recording destination, mount or background sync with local cache fallback. Credentials in rclone config (0600, masked).</li></ul>
<p><b>What's new in 0.3.8</b></p><ul>
<li>♻️ <b>Storage loop guard + HDD banner:</b> green/yellow/red banner shows disk total/used/free, recordings size, estimated days left and keep-days retention. Yellow can be dismissed, red stays until fixed. Set minimum free GB, yellow-warning GB and maximum recordings GB in Settings → Recording — oldest finished segments delete first, the current recording is never touched, every cleanup is logged in Alerts.</li></ul>
<p><b>What's new in 0.3.7</b></p>
<ul class=muted>
<li>⬇️ Download Windows agent in Sources → 💻 Desktop Agents — ready Setup EXE / MSI (version + SHA256 shown)</li>
<li>🛠️ Desktop Agent 0.3.7 — Inno installer compile fix (upgrade/token preserved)</li>
<li>📡 Sources menu — Other NVRs + 💻 Desktop Agents in one place; desktop cameras stay normal in Live/Playback with 💻 badge</li>
<li>⬆️ Desktop Agent installer detects installed version and upgrades in place (config/token kept, no re-pair)</li>
<li>✏️ Edit camera on every tile/card (host/port rewrite, password kept, test preview, recordings preserved)</li>
<li>💻 Desktop Agent — your webcam in KirraNVR (pair/collect token, loopback browser config, tray, pause privacy; Windows EXE+MSI installer)</li>
<li>❓ Help → ⭐ About (Kirra standard)</li>
</ul>
<p class=muted>Full history: <a href="https://github.com/KirraSyncAU/KirraNVR/blob/main/CHANGELOG.md" target=_blank rel=noopener style=color:#e8b64c>CHANGELOG</a>.
MIT licence. Copyright contact: KirraSyncAU@gmail.com.<br>
Only record cameras you own or may monitor. Put cameras on a separate
VLAN with no internet where possible.</p>
<div class=row><button onclick=copySysInfo()>📋 Copy system info</button>
<span class=muted>Version, OS/browser only — no tokens, passwords or camera credentials.</span></div>
</div></section>
</main>
<footer style="text-align:center;padding:14px"><button class=ghost style="padding:4px 10px;font-size:12px" onclick="openHelp('about')">KirraNVR <span id=footVer>0.3.15</span> · KirraSyncAU</button></footer><script>
const $=s=>document.querySelector(s);let cams=[],foundDevs=[],nvrs=[],nvrBrands=[],brands=[],agentTokens=[],agentPanel={},revealTimers={};
async function api(p,d,timeoutMs){const ctl=timeoutMs?new AbortController():null;const t=ctl?setTimeout(()=>ctl.abort(),timeoutMs):null;try{const r=await fetch(p,{method:d?'POST':'GET',headers:{'Content-Type':'application/json'},body:d?JSON.stringify(d):undefined,signal:ctl?ctl.signal:undefined});return await r.json()}finally{if(t)clearTimeout(t)}}
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
/* In-app status: floating toast + dialog — never browser alert/confirm/prompt popups. */
function toast(msg,kind){let box=document.getElementById('toasts');
 if(!box){box=document.createElement('div');box.id='toasts';box.setAttribute('aria-live','polite');document.body.appendChild(box);}
 const t=document.createElement('div');t.className='toast'+(kind=='err'?' err':kind=='info'?' info':'');
 t.setAttribute('role',kind=='err'?'alert':'status');
 const s=document.createElement('span');s.style.flex='1';
 s.textContent=(kind=='err'?'❌ ':kind=='info'?'ℹ️ ':'✅ ')+(msg||'Done.');
 const x=document.createElement('button');x.textContent='✕';x.title='Dismiss';
 x.onclick=()=>t.remove();t.append(s,x);box.appendChild(t);
 setTimeout(()=>{t.style.opacity='0';t.style.transition='opacity .3s';setTimeout(()=>t.remove(),320);},
  kind=='err'?9000:4500);}
function notify(r){if(r&&r.ok!==false&&!r.error)toast(r.message||'Done.');
 else toast((r&&(r.error||r.message))||'Something went wrong.','err');}
function confirmDlg(msg,okLabel){return new Promise(res=>{
 const ov=document.createElement('div');ov.className='dlgOverlay';
 ov.innerHTML='<div class=dlg role=alertdialog aria-modal=true aria-label="Please confirm"><p></p>'+
  '<div class=row><button class=ghost data-a=no>Cancel</button>'+
  '<button class=danger data-a=yes></button></div></div>';
 ov.querySelector('p').textContent=msg;
 ov.querySelector('[data-a=yes]').textContent=okLabel||'Yes, continue';
 const done=v=>{document.removeEventListener('keydown',key);ov.remove();res(v);};
 const key=e=>{if(e.key=='Escape')done(false);};
 document.addEventListener('keydown',key);
 ov.onclick=e=>{if(e.target==ov)done(false);};
 ov.querySelector('[data-a=no]').onclick=()=>done(false);
 ov.querySelector('[data-a=yes]').onclick=()=>done(true);
 document.body.appendChild(ov);ov.querySelector('[data-a=no]').focus();});}
function promptDlg(msg,value){return new Promise(res=>{
 const ov=document.createElement('div');ov.className='dlgOverlay';
 ov.innerHTML='<div class=dlg role=dialog aria-modal=true><p></p>'+
  '<input style="width:calc(100% - 22px);margin:0 0 14px">'+
  '<div class=row><button class=ghost data-a=no>Cancel</button><button data-a=yes>OK</button></div></div>';
 ov.querySelector('p').textContent=msg;const inp=ov.querySelector('input');inp.value=value||'';
 const done=v=>{document.removeEventListener('keydown',key);ov.remove();res(v);};
 const key=e=>{if(e.key=='Escape')done(null);if(e.key=='Enter')done(inp.value);};
 document.addEventListener('keydown',key);
 ov.onclick=e=>{if(e.target==ov)done(null);};
 ov.querySelector('[data-a=no]').onclick=()=>done(null);
 ov.querySelector('[data-a=yes]').onclick=()=>done(inp.value);
 document.body.appendChild(ov);inp.focus();inp.select();});}
function fmtHour(v){const h=Math.floor(v),m=Math.round((v-h)*60);return String(h).padStart(2,'0')+':'+String(m).padStart(2,'0')}
document.querySelectorAll('#tabs button').forEach(b=>b.onclick=()=>{
 document.querySelectorAll('#tabs button').forEach(x=>x.classList.toggle('on',x==b));
 document.querySelectorAll('.tabpane').forEach(p=>p.classList.toggle('on',p.id=='pane-'+b.dataset.tab));});
document.querySelectorAll('#setTabs button').forEach(b=>b.onclick=()=>{
 document.querySelectorAll('#setTabs button').forEach(x=>x.classList.toggle('on',x==b));
 ['rec','users','alertcfg'].forEach(t=>$('#stab-'+t).style.display=t==b.dataset.stab?'block':'none');});
/* Help -> About is the Kirra standard (no separate About tab). */
let appVersion='0.3.15',appBuild='';
function openHelp(which){which=which||'start';
 document.querySelectorAll('#tabs button').forEach(x=>x.classList.toggle('on',x.dataset.tab=='help'));
 document.querySelectorAll('.tabpane').forEach(p=>p.classList.toggle('on',p.id=='pane-help'));
 document.querySelectorAll('#helpTabs button').forEach(x=>x.classList.toggle('on',x.dataset.htab==which));
 ['start','guide','trouble','about'].forEach(t=>$('#htab-'+t).style.display=t==which?'block':'none');}
document.querySelectorAll('#helpTabs button').forEach(b=>b.onclick=()=>openHelp(b.dataset.htab));
function openSources(which){which=which||'nvrs';
 document.querySelectorAll('#tabs button').forEach(x=>x.classList.toggle('on',x.dataset.tab=='sources'));
 document.querySelectorAll('.tabpane').forEach(p=>p.classList.toggle('on',p.id=='pane-sources'));
 document.querySelectorAll('#sourceTabs button').forEach(x=>x.classList.toggle('on',x.dataset.srctab==which));
 ['nvrs','agents'].forEach(x=>$('#srctab-'+x).style.display=x==which?'block':'none');}
document.querySelectorAll('#sourceTabs button').forEach(b=>b.onclick=()=>openSources(b.dataset.srctab));
function openAgentPanel(){openSources('agents');
 const el=document.getElementById('desktop-agent');if(el)el.scrollIntoView();}
if(location.hash=='#desktop-agent'||location.hash=='#settings-agent')setTimeout(openAgentPanel,300);
async function copySysInfo(){
 const info=['KirraNVR '+appVersion+(appBuild?' (build '+appBuild+')':''),
  'OS/browser: '+navigator.userAgent,
  'Platform: '+(navigator.platform||''),'Language: '+navigator.language,
  'Screen: '+screen.width+'x'+screen.height,
  'Timezone: '+Intl.DateTimeFormat().resolvedOptions().timeZone].join('\n');
 try{await navigator.clipboard.writeText(info);toast('System info copied — paste it into your issue report.');}
 catch(e){toast(info,'info');}}
function wizStep(n){document.querySelectorAll('#wizSteps .step').forEach((e,i)=>{
 e.className='step'+(i<n-1?' done':i==n-1?' on':'');});}
let gridCols=2,gridRows=0,gridPageNo=0;
function gridPerPage(){return gridRows>0?gridCols*gridRows:0;}
function applyGrid(){const el=$('#live');el.className='grid'+(gridCols>=5?' compact':'');
 el.style.gridTemplateColumns='repeat('+gridCols+',1fr)';
 const per=gridPerPage(),pages=per?Math.max(1,Math.ceil(cams.length/per)):1;
 if(gridPageNo>=pages)gridPageNo=pages-1;if(gridPageNo<0)gridPageNo=0;
 $('#gridPager').style.display=pages>1?'flex':'none';
 $('#gridPageInfo').textContent='Page '+(gridPageNo+1)+' of '+pages+' · '+per+' cameras per page ('+gridCols+' × '+gridRows+')';}
function setLayoutPreset(v){if(v=='custom'){$('#customGrid').style.display='inline';
  $('#gridCols').value=gridCols;$('#gridRows').value=gridRows;return;}
 $('#customGrid').style.display='none';const[a,b]=v.split('x').map(Number);
 gridCols=a;gridRows=b;gridPageNo=0;applyGrid();renderLive();saveLayout();}
function applyCustomGrid(){gridCols=Math.max(1,Math.min(12,+$('#gridCols').value||2));
 gridRows=Math.max(0,Math.min(12,+$('#gridRows').value||0));gridPageNo=0;
 applyGrid();renderLive();saveLayout();}
function gridPage(d){gridPageNo+=d;applyGrid();renderLive();}
async function saveLayout(){const pageIds=[...document.querySelectorAll('#live .cam')].map(e=>e.dataset.id);
 const per=gridPerPage();let order=cams.map(c=>c.id);
 if(per&&pageIds.length){const start=gridPageNo*per;
  order=order.slice(0,start).concat(pageIds,order.slice(start+pageIds.length));}
 else if(pageIds.length)order=pageIds;
 await api('/api/layout',{order,cols:gridCols,rows:gridRows});}
function ptzHtml(id){const b=(d,t)=>`<button class=ghost title="PTZ ${d} (phase 2)" onclick="ptz('${id}','${d}')">${t}</button>`;
 return `<div class=ptz>${b('zoom-out','−')}${b('up','▲')}${b('zoom-in','+')}${b('left','◀')}${b('home','⌂')}${b('right','▶')}<span></span>${b('down','▼')}<span></span></div>`;}
async function ptz(id,d){const r=await api('/api/ptz',{id,direction:d});notify(r);}
const QUALITIES={original:{label:'Original copy (best quality)',estimate:'~15–25 GB/day per 1080p camera',help:'Camera stream copied as-is, no recompression, almost no CPU. Best evidence quality, biggest files. Default.'},h265:{label:'H.265 compressed (save space)',estimate:'~6–14 GB/day per camera',help:'Full resolution H.265 (CRF 28, max 1.5 Mbps). Much smaller, near-original detail. Uses NAS CPU; some older browsers/players cannot play H.265.'},web720:{label:'Web 720p (smallest, plays everywhere)',estimate:'~3–7 GB/day per camera',help:'720p H.264 (CRF 26, max 0.8 Mbps), web-embed quality, smallest files, plays in every browser. Less detail for faces/plates.'}};
function qualHelp(id){const el=document.getElementById('qualhelp-'+id),sel=document.getElementById('qual-'+id);
 if(el&&sel){const v=QUALITIES[sel.value];el.textContent='🎞️ '+v.label+': '+v.help+' Storage estimate: '+v.estimate+' (≈'+Math.round(parseFloat(v.estimate.split('–')[1])*14)+' GB for 14 days, one camera, always recording).';}}
function nvrForm(){return {brand_id:$('#nvrBrand').value,name:$('#nvrName').value,
 host:$('#nvrHost').value,port:$('#nvrPort').value,web_port:$('#nvrWebPort').value,
 channels:$('#nvrChannels').value,username:$('#nvrUser').value,password:$('#nvrPass').value,
 serial:$('#nvrSerial').value,template:$('#nvrTemplate').value,
 record_mode:$('#nvrRecord').value};}
function nvrNote(){const b=nvrBrands.find(x=>x.id==$('#nvrBrand').value);
 $('#nvrBrandNote').textContent=b?('ℹ️ '+b.note):'';}
async function testNvr(btn){btn.disabled=true;btn.textContent='🔍 Testing…';
 $('#nvrMsg').textContent='Contacting the NVR and checking channel 1…';
 const r=await api('/api/nvrs',{action:'test',...nvrForm()});
 btn.disabled=false;btn.textContent='🔍 Test connection';showPreview($('#nvrMsg'),r);}
async function addNvr(btn){btn.disabled=true;btn.textContent='➕ Adding…';
 const r=await api('/api/nvrs',{action:'add',...nvrForm()});
 btn.disabled=false;btn.textContent='➕ Add this NVR';notify(r);
 if(r.ok){$('#nvrPass').value='';$('#nvrSerial').value='';load();}}
async function delNvr(id,name){if(await confirmDlg('Remove '+name+' and its channel cameras? Recordings are kept.','Remove NVR')){
 const r=await api('/api/nvrs',{action:'delete',id});notify(r);load();}}
async function nvrRecord(id,mode){const r=await api('/api/nvrs',{action:'record_all',id,record_mode:mode});notify(r);load();}
async function refreshNvr(btn,id){const msg=document.getElementById('nvrmsg-'+id);
 btn.disabled=true;btn.textContent='↻ Checking…';
 if(msg)msg.textContent='Checking this NVR — if its IP changed (DHCP), scanning for the same serial/MAC…';
 const r=await api('/api/nvrs',{action:'refresh',id});
 btn.disabled=false;btn.textContent='↻ Refresh / find new IP';
 if(r.ok){toast(r.message);load();return;}
 toast(r.error||'NVR not found','err');
 if(msg&&r.candidates&&r.candidates.length){
  msg.innerHTML='Is one of these your NVR?<br>'+r.candidates.map(x=>
   `<span class=row><b>${esc(x.ip)}</b><span>${esc([x.manufacturer,x.model].filter(Boolean).join(' '))}${x.serial?' · S/N '+esc(x.serial):''}${x.mac?' · MAC '+esc(x.mac):''}</span>`+
   `<button class=ghost onclick="applyNvrHost(this,'${id}','${esc(x.ip)}')">✅ This is it — use ${esc(x.ip)}</button></span>`).join('');}
 else if(msg)msg.textContent=r.error||'';}
async function applyNvrHost(btn,id,host){btn.disabled=true;btn.textContent='Applying…';
 const r=await api('/api/nvrs',{action:'refresh',id,apply_host:host});notify(r);if(r.ok)load();}
function renderNvrs(){
 const sel=$('#nvrBrand'),cur=sel.value;
 sel.innerHTML=nvrBrands.map(b=>`<option value="${b.id}">${esc(b.brand)}</option>`).join('');
 if([...sel.options].some(o=>o.value==cur))sel.value=cur;nvrNote();
 $('#nvrList').innerHTML=nvrs.length?nvrs.map(d=>`<div class=card>
  <div class=row><b>🗄️ ${esc(d.name)}</b><span class=muted>${esc(d.brand)} · ${esc(d.host)}:${d.port}
  · ${d.channels} channel(s)${d.serial_masked?' · S/N '+esc(d.serial_masked):''}</span>
  <span style=flex:1></span>
  <button class=ghost onclick="refreshNvr(this,'${d.id}')">↻ Refresh / find new IP</button>
  <button class=ghost onclick="nvrRecord('${d.id}','always')">🔴 Record all</button>
  <button class=ghost onclick="nvrRecord('${d.id}','off')">👁️ View only</button>
  <button class=danger onclick="delNvr('${d.id}','${esc(d.name)}')">Remove</button></div>
  <div class=muted>${esc(d.note)}</div><div class=muted id=nvrmsg-${d.id}></div>
  <div class="grid c4" style="margin-top:10px">${d.channel_cameras.map(c=>`<div>
   <img class=thumb src="/api/cameras/${c.id}/snapshot?t=${Date.now()}" alt="">
   <div class=row><b>${esc(c.name)}</b><span class=muted>${c.recording?'🔴 recording':'⚪ not recording'}</span>
   <a href="/api/cameras/${c.id}/live" target=_blank><button class=ghost>▶ Live</button></a></div></div>`).join('')
   ||'<p class=muted>No channel cameras (removed individually?). Remove and re-add this NVR to restore them.</p>'}</div></div>`).join('')
  :'<div class=card class=muted>No other NVRs yet — add your Dahua/Hikvision above. 👆</div>';}
function renderLive(){
 const per=gridPerPage();const shown=per?cams.slice(gridPageNo*per,(gridPageNo+1)*per):cams;
 $('#live').innerHTML=shown.length?shown.map(c=>{const off=c.record_health&&c.record_health.state=='error';
  return `<div class="card cam" draggable=true data-id="${c.id}">
  <div class=row><b>⠿ ${esc(c.name)}</b><span class=muted>${c.source_nvr?'🗄️ '+esc(c.nvr_name)+' · ':''}${esc(c.brand)}${c.location?' · 📍 '+esc(c.location):''} · ${c.recording?'🔴 recording':'⚪ not recording'} · ${esc((c.quality||{}).label||'Original copy')}${c.record_health&&c.record_health.codec?' · '+esc(c.record_health.codec):''}</span>
  ${c.enabled===false?'<span class="badge off">⏸ Disabled</span>':''}
  ${c.source_type=='desktop_agent'?`<span class="badge ${c.desktop_state=='live'?'live':c.desktop_state=='paused'?'pause':'off'}">💻 Desktop Agent · ${esc(c.desktop_state||'offline')}</span>`:''}
  ${c.source_type=='desktop_agent'&&c.stream_stats&&c.stream_stats.resolution?`<span class="badge off">📶 ${esc(c.stream_profile||'balanced')} · ${esc(c.stream_stats.resolution)} · ${c.stream_stats.fps} fps · ${c.stream_stats.kbps} kbps · ${c.stream_stats.latency_ms} ms</span>`:''}
  ${c.microphone_enabled?`<span class="badge ${c.mic_live?'live':'pause'}">${c.mic_live?'🎙 MIC LIVE':c.microphone_muted?'🔇 MIC MUTED':'🎙 Mic on (waiting)'}${c.microphone_name?' · '+esc(c.microphone_name):''}</span>`:''}</div>
  ${c.microphone_enabled?`<div class=row><span class=muted>🎙 Live listen (microphone opt-in on that desktop):</span><audio controls preload=none src="/api/cameras/${c.id}/audio.wav"></audio></div>`:''}
  <div class=muted>${identLine(c)}</div><div class=muted id=cammsg-${c.id}></div>
  ${c.record_health&&c.record_health.state=='error'?`<div class=health-err>⚠️ Recording problem: ${esc(c.record_health.last_error)}${c.record_health.retry_in_s?' (retrying automatically)':''}</div>`:''}
  <div class=preview><img src="/api/cameras/${c.id}/snapshot?t=${Date.now()}" alt=""
   onerror="this.closest('.preview').classList.add('offline')">
  <button class=refreshIcon title="Refresh camera — reconnect / find its new IP"
   aria-label="Refresh ${esc(c.name)}" onclick="refreshCam(this,'${c.id}')">↻</button>
  ${off?`<button class=reconnect onclick="refreshCam(this,'${c.id}')">↻ Refresh / reconnect</button>`:''}
  </div>${off?'<div class=offlineBadge>🔴 Disconnected — press ↻ Refresh / reconnect</div>':''}
  <div class=row style="align-items:flex-start"><div class=row>
  <button class=ghost onclick="refreshCam(this,'${c.id}')">↻ Refresh</button>
  <button class=ghost onclick="refreshSnap(this,'${c.id}')">↻ Snapshot</button>
  <a href="/api/cameras/${c.id}/live" target=_blank><button class=ghost>▶ Live</button></a>
  <button class=ghost onclick="rec('${c.id}','${c.recording?'stop':'start'}')">${c.recording?'⏹ Stop':'🔴 Record'}</button>
  <button class=ghost onclick="openEdit('${c.id}')">✏️ Edit</button>
  <button class=danger onclick="delCam('${c.id}')">Remove</button></div>${ptzHtml(c.id)}</div></div>`}).join('')
  :'<div class=card>No cameras yet — open <b>➕ Add camera</b> and press Discover. 👇</div>';
 document.querySelectorAll('#live .cam').forEach(el=>{
  el.ondragstart=()=>el.classList.add('drag');el.ondragend=()=>{el.classList.remove('drag');saveLayout();};
  el.ondragover=e=>{e.preventDefault();const drag=document.querySelector('.cam.drag');
   if(drag&&drag!=el)el.parentNode.insertBefore(drag,el);};});
}
let myRole='viewer';
let allUsers=[];
function sourceBadge(u){const cls=u.source=='kirranas-sso'?'src-sso':u.source=='host-pam'?'src-pam':'src-app';
 return '<span class="badge '+cls+'" title="'+esc(u.source_note||'')+'">'+esc(u.source_label||u.source)+'</span>';}
function renderUsers(users){const el=$('#userList');if(!el)return;
 if(users)allUsers=users;
 if(myRole!='admin'){el.innerHTML='<p class=muted>User management is admin-only. You are signed in as '+esc(myRole)+'.</p>';return;}
 const f=($('#userSourceFilter')||{}).value||'';
 const counts={};allUsers.forEach(u=>counts[u.source]=(counts[u.source]||0)+1);
 const cEl=$('#userSourceCounts');
 if(cEl)cEl.textContent='KirraNAS SSO: '+(counts['kirranas-sso']||0)+' · App-only: '+(counts['app-only']||0)+' · Host-PAM: '+(counts['host-pam']||0);
 const shown=allUsers.filter(u=>!f||u.source==f);
 el.innerHTML='<table style="width:100%"><tr><th align=left>Username</th><th align=left>Role</th><th align=left>Source</th><th align=left>Status</th><th></th></tr>'+
 (shown.length?shown.map(u=>'<tr><td><b>'+esc(u.username)+'</b>'+(u.display_name?' ('+esc(u.display_name)+')':'')+'</td><td>'+esc(u.role)+'</td><td>'+sourceBadge(u)+'<div class=muted>'+esc(u.source_note||'')+(u.last_seen?' Last seen '+esc(u.last_seen)+'.':'')+'</div></td><td>'+(u.disabled?'⛔ Disabled':'✅ Active')+'</td><td>'+
 (u.editable?'<select id="ur-'+esc(u.username)+'">'+['viewer','operator','admin'].map(r=>'<option value='+r+(r==u.role?' selected':'')+'>'+r+'</option>').join('')+'</select> <button class=ghost onclick="updateUser(\''+esc(u.username)+'\')">Save role</button> <button class=ghost onclick="toggleUser(\''+esc(u.username)+'\','+(!u.disabled)+')">'+(u.disabled?'Enable':'Disable')+'</button> <button class=ghost onclick="resetUserPass(\''+esc(u.username)+'\')">Reset password</button> <button class=ghost onclick="deleteUser(\''+esc(u.username)+'\')">Delete</button>'
 :'<span class=muted>Managed in '+esc(u.managed_by)+'</span>')+'</td></tr>').join('')
 :'<tr><td colspan=5 class=muted>No users with this source yet.</td></tr>')+'</table>';}
async function userAct(body){const r=await api('/api/users',body);notify(r);if(r.users)renderUsers(r.users);return r;}
async function createUser(){const pw=$('#nuPass').value;
 const err=window.kirraPwHealthError?kirraPwHealthError(pw,$('#nuName').value):'';
 if(err){toast(err,'err');$('#nuPass').focus();return;}
 if(pw!==$('#nuPass2').value){toast('Passwords do not match — type the same password twice.','err');$('#nuPass2').focus();return;}
 const r=await userAct({action:'create',username:$('#nuName').value,display_name:$('#nuDisplay').value,role:$('#nuRole').value,password:pw,confirm:$('#nuPass2').value});
 if(r.ok){$('#nuName').value='';$('#nuDisplay').value='';$('#nuPass').value='';$('#nuPass2').value='';
  $('#nuPass').dispatchEvent(new Event('input'));$('#nuPass2').dispatchEvent(new Event('input'));}}
async function updateUser(u){await userAct({action:'update',username:u,role:$('#ur-'+u).value});}
async function toggleUser(u,dis){await userAct({action:'update',username:u,disabled:dis});}
function resetUserPass(u){const ov=document.createElement('div');ov.className='dlgOverlay';
 ov.innerHTML='<div class=dlg role=dialog aria-modal=true aria-label="Reset password"><p></p>'
 +'<input id=resetPw type=password placeholder="New password (14+ passphrase best)" autocomplete=new-password data-pw-health>'
 +'<input id=resetPw2 type=password placeholder="Confirm new password" autocomplete=new-password data-pw-confirm-for=resetPw>'
 +'<p class=muted>🛡️ Essential Eight: long unique passphrase (14+), never reuse or share, password manager, MFA / passkey where offered. Checked on this device only.</p>'
 +'<div class=row><button class=ghost data-a=no>Cancel</button><button data-a=yes>Reset password</button></div></div>';
 ov.querySelector('p').textContent='New password for '+u;
 const pwEl=ov.querySelector('#resetPw');pwEl.dataset.pwUsername=u;
 const close=()=>{document.removeEventListener('keydown',key);ov.remove();};
 const key=e=>{if(e.key=='Escape')close();};
 document.addEventListener('keydown',key);
 ov.onclick=e=>{if(e.target==ov)close();};
 ov.querySelector('[data-a=no]').onclick=close;
 ov.querySelector('[data-a=yes]').onclick=async()=>{
  const pw=pwEl.value,cf=ov.querySelector('#resetPw2').value;
  const err=window.kirraPwHealthError?kirraPwHealthError(pw,u):'';
  if(err){toast(err,'err');pwEl.focus();return;}
  if(pw!==cf){toast('Passwords do not match — type the same password twice.','err');ov.querySelector('#resetPw2').focus();return;}
  const r=await userAct({action:'reset_password',username:u,password:pw,confirm:cf});
  if(r.ok)close();};
 document.body.appendChild(ov);pwEyes(ov);
 if(window.kirraPwHealthAttach)kirraPwHealthAttach(ov);
 pwEl.focus();}
async function deleteUser(u){if(await confirmDlg('Delete KirraNVR user '+u+'? Recordings and cameras are not affected.'))await userAct({action:'delete',username:u});}
async function load(){const s=await api('/api/state');window._lastState=s;myRole=s.role||'viewer';renderUsers(s.users||[]);if(!window._remoteFormInit){window._remoteFormInit=1;remoteForm();}cams=s.cameras;nvrs=s.nvrs||[];nvrBrands=s.nvr_brands||[];
 brands=s.brands||[];agentTokens=s.agent_tokens||[];agentPanel=s.agent_panel||{};renderAgentPanel();renderAgentTokens();
 $('#who').textContent=s.user||'';renderNvrs();
 appVersion=s.version||appVersion;appBuild=s.build||'';
 $('#verChip').textContent='KirraNVR '+appVersion;$('#footVer').textContent=appVersion;
 $('#aboutVer').textContent=appVersion;
 $('#aboutBuild').textContent=appBuild?('Build '+appBuild):'';
 $('#storage').value=s.storage_path;$('#retention').value=s.retention_days;$('#retVal').textContent=s.retention_days;renderStorage(s.storage_status);if(!$('#destPath').value)$('#destPath').value=s.storage_path;if(s.role==='admin')api('/api/system').then(r=>{if(r.ok)renderRclone(r.rclone);});
 $('#webhook').value=s.alerts.webhook||'';$('#email').value=s.alerts.email||'';
 gridCols=(s.layout&&s.layout.cols)||2;gridRows=(s.layout&&s.layout.rows)||0;
 const preset=gridCols+'x'+gridRows;
 if([...$('#cols').options].some(o=>o.value==preset)){$('#cols').value=preset;$('#customGrid').style.display='none';}
 else{$('#cols').value='custom';$('#customGrid').style.display='inline';
  $('#gridCols').value=gridCols;$('#gridRows').value=gridRows;}
 applyGrid();renderLive();
 $('#camSettings').innerHTML=cams.map(c=>`<div class=card><b>${esc(c.name)}</b>
  <div class=row><label>Record</label><select id=mode-${c.id}>
   ${['always','schedule','motion','off'].map(m=>`<option ${c.record_mode==m?'selected':''}>${m}</option>`).join('')}</select>
  <label>Quality</label><select id=qual-${c.id} onchange="qualHelp('${c.id}')">
   ${Object.entries(QUALITIES).map(([k,v])=>`<option value=${k} ${(c.record_quality||'original')==k?'selected':''}>${v.label} — ${v.estimate}</option>`).join('')}</select>
  <label>Keep days</label><input id=ret-${c.id} type=number value=${c.retention_days} style=width:70px>
  <label><input type=checkbox id=mot-${c.id} ${c.detect.motion?'checked':''}> motion</label>
  <label><input type=checkbox id=per-${c.id} ${c.detect.person?'checked':''}> person AI</label>
  <label><input type=checkbox id=veh-${c.id} ${c.detect.vehicle?'checked':''}> vehicle AI</label>
  <button onclick="saveCam('${c.id}')">Save</button>
  <button class=ghost onclick="openEdit('${c.id}')">✏️ Edit camera</button>
  ${c.enabled===false?'<span class="badge off">⏸ Disabled</span>':''}
  ${c.source_type=='desktop_agent'?'<span class=badge>💻 Desktop Agent</span>':''}
  ${c.location?'<span class=muted>📍 '+esc(c.location)+'</span>':''}</div>
  <div class=row id=hours-${c.id}>${[...Array(24).keys()].map(h=>
   `<span class="hour ${c.schedule_hours.includes(h)?'on':''}" onclick=this.classList.toggle('on')>${h}</span>`).join('')}</div>
  <div class=muted id=qualhelp-${c.id}></div>
  <div class=muted>Schedule hours · stream: ${esc(c.main_rtsp_masked)} · changing quality restarts recording. Estimates vary with motion/scene.</div></div>`).join('');
 cams.forEach(c=>qualHelp(c.id));
 $('#alertsList').innerHTML=(s.alerts_log||[]).length?s.alerts_log.map(a=>
  `<div class=alert><span>${a.kind=='person'?'🚶':a.kind=='offline'?'⚠️':'👁️'}</span>
   <b>${esc(a.time)}</b><span><b>${esc(a.camera)}</b> — ${esc(a.message)}</span></div>`).join('')
  :'No alerts yet.';
 const sel=$('#pbCam'),cur=sel.value;
 sel.innerHTML='<option value="">All cameras</option>'+cams.map(c=>`<option value="${c.id}">${esc(c.name)}</option>`).join('');
 sel.value=[...sel.options].some(o=>o.value==cur)?cur:'';
 if(!$('#pbDate').value)$('#pbDate').value=new Date().toISOString().slice(0,10);
 loadPlayback();}
let pbRecs=[],pbIdx=-1;
async function loadPlayback(){const cam=$('#pbCam').value,date=$('#pbDate').value;
 $('#pbMsg').textContent='Loading recordings…';
 const rr=await api(`/api/recordings?camera=${encodeURIComponent(cam)}&date=${encodeURIComponent(date)}`);
 pbRecs=(rr.recordings||[]).slice().reverse();  // chronological for prev/next
 const markers=rr.markers||[];
 $('#timeline').innerHTML=[0,6,12,18,24].map(h=>`<span style="left:${h/24*100}%">${fmtHour(h)}</span>`).join('')
  +markers.map(m=>{const i=pbRecs.findIndex(r=>r.file==m.file&&r.camera_id==m.camera_id);
   return `<div class="bar${i==pbIdx?' playing':''}" title="${esc(m.camera)} ${esc(m.file)} — click to play" onclick=pbPlay(${i}) style="left:${m.hour/24*100}%;width:0.7%"></div>`}).join('')
  +(date==new Date().toISOString().slice(0,10)?`<div class=now style="left:${(new Date().getHours()+new Date().getMinutes()/60)/24*100}%"></div>`:'');
 $('#recordings').innerHTML=pbRecs.length?pbRecs.map((r,i)=>
  `<button class="recbtn${i==pbIdx?' playing':''}" onclick=pbPlay(${i})>${i==pbIdx?'▶':'🎞️'} ${esc(r.camera)} — ${esc(r.date)} ${esc(r.time)} (${r.size_mb} MB)</button>`).join('')
  :'No recordings for this camera/date yet. Recordings appear here once the camera has recorded (10-minute segments).';
 $('#pbMsg').textContent=pbRecs.length?pbRecs.length+' recording(s)':'';
 const cov=rr.coverage||{};
 $('#pbCoverage').textContent=pbRecs.length?('📅 '+date+': '+cov.segments+' segments · about '+
  Math.floor(cov.recorded_minutes/60)+'h '+String(cov.recorded_minutes%60).padStart(2,'0')+
  'm recorded ('+cov.first+'–'+cov.last+')'+(cov.gaps&&cov.gaps.length?
  ' · gaps skipped in full-day play: '+cov.gaps.map(g=>g.from+'–'+g.to).join(', '):' · no gaps')):'';}
function pbPlay(i,offset){if(i<0||i>=pbRecs.length)return;pbIdx=i;const r=pbRecs[i],v=$('#player');
 v.src=r.url;v.playbackRate=+$('#pbSpeed').value;
 $('#nowPlaying').textContent='▶ '+r.camera+' — '+r.date+' '+r.time+' ('+r.size_mb+' MB)';
 $('#pbDl').href=r.url+'?download=1';
 const h=+r.time.slice(0,2)+ +r.time.slice(3,5)/60;$('#tlRange').value=h;$('#tlLabel').textContent=fmtHour(h);
 v.onloadedmetadata=()=>{if(offset&&offset<v.duration)v.currentTime=offset;v.play().catch(()=>{});};
 v.onerror=()=>{$('#nowPlaying').textContent='⚠️ Could not play '+r.file+' — file may still be recording; try Refresh.';};
 loadPlaybackMarks();}
function loadPlaybackMarks(){document.querySelectorAll('#recordings .recbtn').forEach((e,i)=>{
 e.classList.toggle('playing',i==pbIdx);});}
let pbDayMode=false;
function pbFullDay(){if(!pbRecs.length){$('#nowPlaying').textContent='No recordings for this camera/date yet.';return;}
 pbDayMode=true;pbPlay(0);
 $('#nowPlaying').textContent='▶ Full day — playing continuously from '+pbRecs[0].time.slice(0,5)+' (gaps skipped)';}
function pbStep(d){pbPlay(pbIdx+d);}
async function makeSummary(){const cam=$('#pbCam').value,date=$('#pbDate').value,speed=+$('#sumSpeed').value;
 if(!cam){$('#sumMsg').textContent='Pick one camera above first (not All cameras).';return;}
 $('#sumMsg').textContent='Making '+speed+'× summary…';$('#sumBar').style.display='block';
 $('#sumBarFill').style.width='2%';$('#sumDl').style.display='none';
 const r=await api('/api/summary',{camera:cam,date,speed});
 if(!r.ok||!r.job){$('#sumMsg').textContent='⚠️ '+(r.error||'Could not start summary');return;}
 const poll=async()=>{const j=await api('/api/summary/status?job='+encodeURIComponent(r.job));
  if(!j.ok){$('#sumMsg').textContent='⚠️ '+(j.error||'Summary job lost');$('#sumBar').style.display='none';return;}
  $('#sumBarFill').style.width=(j.pct||0)+'%';
  $('#sumMsg').textContent=j.message+(j.state=='running'?' '+(j.pct||0)+'%':'');
  if(j.state=='running'){setTimeout(poll,800);return;}
  $('#sumBar').style.display='none';
  if(j.state=='done'&&j.url){const v=$('#player');pbDayMode=false;pbIdx=-1;
   v.src=j.url;v.playbackRate=1;$('#pbSpeed').value='1';
   $('#nowPlaying').textContent='⚡ '+j.message+(j.size_mb?' ('+j.size_mb+' MB)':'');
   $('#pbClock').textContent='';
   $('#sumDl').href=j.download||j.url;$('#sumDl').style.display='';
   v.play().catch(()=>{});loadPlaybackMarks();}};
 poll();}
function pbToggle(){const v=$('#player');if(!v.src&&pbRecs.length){pbPlay(pbRecs.length-1);return;}
 v.paused?v.play():v.pause();}
function pbSeekHour(v){const hour=+v;let best=-1;
 pbRecs.forEach((r,i)=>{const h=+r.time.slice(0,2)+ +r.time.slice(3,5)/60+ +r.time.slice(6,8)/3600;
  if(h<=hour)best=i;});
 if(best<0){$('#nowPlaying').textContent='No recording at or before '+fmtHour(hour)+' — pick a gold bar.';return;}
 const r=pbRecs[best],start=+r.time.slice(0,2)*3600+ +r.time.slice(3,5)*60+ +r.time.slice(6,8);
 pbPlay(best,Math.max(0,hour*3600-start));}
document.addEventListener('DOMContentLoaded',()=>{const v=$('#player');if(!v)return;
 v.onended=()=>{if(pbIdx+1<pbRecs.length){const cur=pbRecs[pbIdx],nxt=pbRecs[pbIdx+1];
   const cs=+cur.time.slice(0,2)*3600+ +cur.time.slice(3,5)*60+ +cur.time.slice(6,8);
   const ns=+nxt.time.slice(0,2)*3600+ +nxt.time.slice(3,5)*60+ +nxt.time.slice(6,8);
   pbPlay(pbIdx+1);
   if(ns-(cs+600)>120)$('#nowPlaying').textContent='⏭ Skipped gap — now '+nxt.camera+' '+nxt.time.slice(0,5);
  }else{$('#nowPlaying').textContent='⏹ End of recordings for this date.';pbDayMode=false;}};
 v.ontimeupdate=()=>{const r=pbRecs[pbIdx];if(!r)return;
  const start=+r.time.slice(0,2)*3600+ +r.time.slice(3,5)*60+ +r.time.slice(6,8);
  const t=start+(v.currentTime||0);
  $('#pbClock').textContent='🕐 '+String(Math.floor(t/3600)%24).padStart(2,'0')+':'+
   String(Math.floor(t/60)%60).padStart(2,'0')+':'+String(Math.floor(t)%60).padStart(2,'0');
  let ph=document.querySelector('#timeline .playhead');
  if(!ph){ph=document.createElement('div');ph.className='playhead';$('#timeline').appendChild(ph);}
  ph.style.display='block';ph.style.left=(t/86400*100)+'%';};});
function refreshSnap(btn,id){btn.closest('.cam').querySelector('img').src=`/api/cameras/${id}/snapshot?t=${Date.now()}`}
function identLine(c){const i=c.identity||{};const who=[i.manufacturer,i.model].filter(Boolean).join(' ');
 const bits=[c.ip?'📍 '+c.ip:'',who?'🏷️ '+who:'',i.serial?'S/N '+i.serial:'',
  i.mac?'MAC '+i.mac:'',i.firmware?'fw '+i.firmware:''].filter(Boolean);
 return bits.length?esc(bits.join(' · ')):'📍 '+esc(c.ip||'')+' · press ↻ Refresh to learn make/model/serial';}
async function refreshCam(btn,id){const msg=document.getElementById('cammsg-'+id);
 const orig=btn?btn.textContent:'';
 if(btn){btn.disabled=true;btn.textContent=orig.trim()=='↻'?'…':'↻ Checking…';}
 if(msg)msg.textContent='Checking camera — if it moved, scanning for the same serial/MAC…';
 const r=await api('/api/cameras/refresh',{id});
 if(btn){btn.disabled=false;btn.textContent=orig||'↻ Refresh';}
 if(r.ok){toast(r.message);load();return;}
 toast(r.error||'Camera not found','err');
 if(msg&&r.candidates&&r.candidates.length){
  msg.innerHTML='Is one of these your camera?<br>'+r.candidates.map(x=>
   `<span class=row><b>${esc(x.ip)}</b><span>${esc([x.manufacturer,x.model].filter(Boolean).join(' '))}${x.serial?' · S/N '+esc(x.serial):''}${x.mac?' · MAC '+esc(x.mac):''}</span>`+
   `<button class=ghost onclick="applyIp(this,'${id}','${esc(x.ip)}')">✅ This is it — use ${esc(x.ip)}</button></span>`).join('');}
 else if(msg)msg.textContent=r.error||'';}
async function applyIp(btn,id,ip){btn.disabled=true;btn.textContent='Applying…';
 const r=await api('/api/cameras/refresh',{id,apply_ip:ip});notify(r);if(r.ok)load();}
async function refreshAll(btn){btn.disabled=true;btn.textContent='↻ Refreshing…';
 const r=await api('/api/cameras/refresh',{});
 btn.disabled=false;btn.textContent='↻ Refresh all';
 (r.results||[]).forEach(x=>{if(!x.ok)toast(x.name+': '+(x.error||'offline'),'err');});
 toast(r.message||'Refreshed');load();}
async function discover(){wizStep(1);$('#discMsg').textContent='Searching ONVIF + mDNS + network…';
 const r=await api('/api/discover',{cidr:$('#cidr').value});foundDevs=r.devices||[];
 $('#discMsg').textContent=r.message||r.error||'';wizStep(foundDevs.length?2:1);renderFound();}
function renderFound(){const q=($('#brandSearch').value||'').toLowerCase();
 $('#found').innerHTML=foundDevs.map((d,di)=>{
  const sugg=d.suggestions.map((s,si)=>({s,si})).filter(({s})=>!q||s.brand.toLowerCase().includes(q));
  if(q&&!sugg.length)return '';
  return `<div class=card><div class=row style="align-items:flex-start">
   <img class=thumb style="width:220px" src="/api/thumb?name=${encodeURIComponent(d.name||d.hostname||d.ip)}" alt="Camera preview">
   <div style=flex:1><b>📷 ${esc(d.name||d.hostname||d.ip)}</b>
   <span class=muted>${esc(d.ip)} · found via ${esc(d.source)} · ports ${d.ports.join(', ')}</span>
   ${d.identity&&(d.identity.manufacturer||d.identity.model||d.identity.serial)?`<div class=muted>🏷️ ${esc([d.identity.manufacturer,d.identity.model].filter(Boolean).join(' '))}${d.identity.serial?' · S/N '+esc(d.identity.serial):''}${d.identity.mac?' · MAC '+esc(d.identity.mac):''}</div>`:''}
   ${sugg.map(({s,si})=>`<div class=row style="margin-top:8px">
    <span class=conf>${s.confidence}%</span><b>${esc(s.brand)}</b><span class=muted>${esc(s.why)}</span>
    <input id=nm-${di}-${si} value="${esc(s.name_suggestion)}" size=16>
    <input id=un-${di}-${si} placeholder=Username size=14 onfocus=wizStep(3)>
    <input id=pw-${di}-${si} type=password placeholder=Password size=14>
    <button onclick="addSugg(${di},${si})">➕ Add this camera</button>
    <button class=ghost onclick="testSugg(${di},${si})">Test</button></div>
    <div class=muted>${esc(s.main_rtsp)}${s.note?' · '+esc(s.note):''}</div>`).join('')}
   <div id=msg-${di} class=muted></div></div></div></div>`;}).join('')
  ||'<p class=muted>No cameras match. Clear brand search, check same network, or use manual add.</p>';}
function showPreview(el,r){if(el._pvTimer)clearInterval(el._pvTimer);el.innerHTML='';const d=document.createElement('div');d.textContent=r.message||r.error||'';el.appendChild(d);
 if(r.ok&&(r.preview_snapshot_url||r.preview_url)){const snap=r.preview_snapshot_url||r.preview_url.replace(/\/live$/,'/snapshot');
  const img=document.createElement('img');img.alt='Live camera preview';
  img.style.cssText='width:100%;max-width:640px;aspect-ratio:16/9;object-fit:cover;border-radius:10px;background:#241a45;margin-top:8px';
  const note=document.createElement('div');note.textContent='Loading live preview…';el.appendChild(img);el.appendChild(note);
  let fails=0;const load=()=>{img.src=snap+'?t='+Date.now();};
  img.onload=()=>{fails=0;note.textContent='Live preview (refreshes every 2s)';};
  img.onerror=()=>{fails++;note.textContent='⚠️ Preview unavailable — camera did not return a frame. Check camera-account username/password, then Test again.'+(fails<3?' Retrying…':'');
   if(fails>=3&&el._pvTimer){clearInterval(el._pvTimer);el._pvTimer=null;}};
  load();el._pvTimer=setInterval(load,2000);}}
async function testSugg(di,si){wizStep(3);const s=foundDevs[di].suggestions[si];
 $('#msg-'+di).textContent='Testing stream…';
 const r=await api('/api/test',{url:s.main_rtsp,sub_rtsp:s.sub_rtsp,snapshot_url:s.snapshot_url,name:s.name_suggestion,username:$('#un-'+di+'-'+si).value,password:$('#pw-'+di+'-'+si).value});
 showPreview($('#msg-'+di),r);}
async function addSugg(di,si){const s=foundDevs[di].suggestions[si];
 const r=await api('/api/cameras',{action:'add',name:$('#nm-'+di+'-'+si).value,brand:s.brand,ip:s.ip,identity:foundDevs[di].identity||{},
  main_rtsp:s.main_rtsp,sub_rtsp:s.sub_rtsp,snapshot_url:s.snapshot_url,
  username:$('#un-'+di+'-'+si).value,password:$('#pw-'+di+'-'+si).value});
 $('#msg-'+di).textContent=r.message||r.error||'';if(r.ok){wizStep(4);load();}}
async function manualAdd(){const r=await api('/api/cameras',{action:'add',name:$('#mName').value,
 main_rtsp:$('#mUrl').value,username:$('#mUser').value,password:$('#mPass').value});
 $('#manualMsg').textContent=r.message||r.error||'';if(r.ok){wizStep(4);load();}}
async function testManual(){$('#manualMsg').textContent='Testing stream…';
 const r=await api('/api/test',{url:$('#mUrl').value,name:$('#mName').value||'Camera',username:$('#mUser').value,password:$('#mPass').value});
 showPreview($('#manualMsg'),r);}
function rewriteUrlHost(u,oldHost,newHost,newPort){try{const x=new URL(u);
 if(x.hostname!=oldHost)return u;x.hostname=newHost;if(newPort)x.port=newPort;
 x.username='';x.password='';return x.toString();}catch(e){return u;}}
let editTestFailed=false,editSaveAnyway=false;
function openEdit(id){const c=cams.find(x=>x.id==id);if(!c)return;
 editTestFailed=false;editSaveAnyway=false;
 const desktop=c.source_type=='desktop_agent';
 const ov=document.createElement('div');ov.className='dlgOverlay';ov.id='editOverlay';
 const brandOpts=[...new Set([...(brands||[]),c.brand,'Desktop webcam'])].map(b=>
  `<option ${b==c.brand?'selected':''}>${esc(b)}</option>`).join('');
 ov.innerHTML=`<div class="dlg wide" role=dialog aria-modal=true aria-label="Edit camera">
 <h3 style=margin-top:0>✏️ Edit camera — ${esc(c.name)}</h3>
 <p class=muted>Recordings, history, layout and camera identity are kept. Changing
 host/port rewrites the stream URLs below (paths preserved) — or type full URLs yourself.
 Password: leave blank to keep the current one; it is never shown.</p>
 <div class=editGrid>
 <label>Name<input id=eName value="${esc(c.name)}"></label>
 <label>Brand<select id=eBrand>${brandOpts}</select></label>
 <label>Host / IP<input id=eHost value="${esc(c.host||c.ip||'')}" ${desktop?'disabled':''}></label>
 <label>RTSP port<input id=ePort type=number min=1 max=65535 value="${c.rtsp_port||554}" ${desktop?'disabled':''}></label>
 <label>Username<input id=eUser value="${esc(c.username||'')}" autocomplete=off></label>
 <label>Password (blank = keep current)<input id=ePass type=password placeholder="•••••••• (unchanged)" autocomplete=off data-camera-password></label>
 <label>Location / room<input id=eLoc value="${esc(c.location||'')}" placeholder="e.g. Front door, Study"></label>
 <label>Enabled<select id=eEnabled><option value=1 ${c.enabled!==false?'selected':''}>✅ Enabled</option>
 <option value=0 ${c.enabled===false?'selected':''}>⏸ Disabled (no live/record)</option></select></label>
 </div>
 <label style=display:block>Main stream URL<input id=eMain style="width:calc(100% - 26px)" value="${esc(c.main_rtsp||'')}" ${desktop?'disabled':''}></label>
 <label style=display:block>Sub stream URL (optional)<input id=eSub style="width:calc(100% - 26px)" value="${esc(c.sub_rtsp||'')}" ${desktop?'disabled':''}></label>
 <label style=display:block>Snapshot URL (optional)<input id=eSnap style="width:calc(100% - 26px)" value="${esc(c.snapshot_url||'')}" ${desktop?'disabled':''}></label>
 <div class=editGrid>
 <label>ONVIF<select id=eOnvif><option value=1 ${c.onvif_enabled!==false?'selected':''}>Enabled</option>
 <option value=0 ${c.onvif_enabled===false?'selected':''}>Disabled</option></select></label>
 <label>ONVIF port<input id=eOnvifPort type=number min=1 max=65535 value="${c.onvif_port||80}"></label>
 <label>ONVIF address (xaddr, optional)<input id=eOnvifX value="${esc(c.onvif_xaddr||'')}" placeholder="http://host/onvif/device_service"></label>
 <label>Record mode<select id=eMode>${['always','schedule','motion','off'].map(m=>`<option ${c.record_mode==m?'selected':''}>${m}</option>`).join('')}</select></label>
 <label>Quality<select id=eQual>${Object.entries(QUALITIES).map(([k,v])=>`<option value=${k} ${(c.record_quality||'original')==k?'selected':''}>${v.label}</option>`).join('')}</select></label>
 <label>Keep days<input id=eRet type=number min=1 max=365 value="${c.retention_days||14}"></label>
 </div>
 ${desktop?'<p class=muted>💻 Desktop Agent camera: stream comes from the agent on that computer; pause/stop there for privacy. Host/stream fields are managed by the agent.</p>':''}
 <div id=eMsg class=muted></div>
 <div class=row style="justify-content:flex-end;margin-top:12px">
 <button class=ghost data-a=cancel>Cancel</button>
 <button class=ghost data-a=test>🔍 Test connection</button>
 <button data-a=save>💾 Save changes</button></div></div>`;
 document.body.appendChild(ov);pwEyes(ov);
 const oldHost=c.host||c.ip||'';
 const hostPortChanged=()=>{const nh=ov.querySelector('#eHost').value.trim(),
   np=ov.querySelector('#ePort').value;
  ['#eMain','#eSub'].forEach(sel=>{const el=ov.querySelector(sel);
   el.value=rewriteUrlHost(el.value,oldHost,nh,np);});
  const sn=ov.querySelector('#eSnap');
  sn.value=rewriteUrlHost(sn.value,oldHost,nh,'');};
 ov.querySelector('#eHost').addEventListener('change',hostPortChanged);
 ov.querySelector('#ePort').addEventListener('change',hostPortChanged);
 const close=()=>{document.removeEventListener('keydown',key);ov.remove();};
 const key=e=>{if(e.key=='Escape')close();};
 document.addEventListener('keydown',key);
 ov.onclick=e=>{if(e.target==ov)close();};
 ov.querySelector('[data-a=cancel]').onclick=close;
 const form=()=>({action:'update',edit:true,id:c.id,
  name:ov.querySelector('#eName').value,brand:ov.querySelector('#eBrand').value,
  host:ov.querySelector('#eHost').value,ip:ov.querySelector('#eHost').value,
  rtsp_port:ov.querySelector('#ePort').value,
  username:ov.querySelector('#eUser').value,password:ov.querySelector('#ePass').value,
  location:ov.querySelector('#eLoc').value,
  enabled:ov.querySelector('#eEnabled').value=='1',
  main_rtsp:ov.querySelector('#eMain').value,sub_rtsp:ov.querySelector('#eSub').value,
  snapshot_url:ov.querySelector('#eSnap').value,
  onvif_enabled:ov.querySelector('#eOnvif').value=='1',
  onvif_port:ov.querySelector('#eOnvifPort').value,
  onvif_xaddr:ov.querySelector('#eOnvifX').value,
  record_mode:ov.querySelector('#eMode').value,
  record_quality:ov.querySelector('#eQual').value,
  retention_days:ov.querySelector('#eRet').value,
  schedule_hours:c.schedule_hours,detect:c.detect});
 ov.querySelector('[data-a=test]').onclick=async ev=>{const f=form(),msg=ov.querySelector('#eMsg');
  ev.target.disabled=true;ev.target.textContent='🔍 Testing…';msg.textContent='Testing stream…';
  const r=await api('/api/test',{url:f.main_rtsp,sub_rtsp:f.sub_rtsp,
   snapshot_url:f.snapshot_url,name:f.name,username:f.username,
   password:f.password||''});
  ev.target.disabled=false;ev.target.textContent='🔍 Test connection';
  editTestFailed=!r.ok;editSaveAnyway=false;
  ov.querySelector('[data-a=save]').textContent='💾 Save changes';
  showPreview(msg,r);
  if(!r.ok&&!f.password){const d=document.createElement('div');
   d.textContent='Note: test used a blank password (the saved password is never shown). Type the camera password above to test with it, or Save anyway to keep the saved password.';
   msg.appendChild(d);}};
 ov.querySelector('[data-a=save]').onclick=async ev=>{
  if(editTestFailed&&!editSaveAnyway){editSaveAnyway=true;
   ev.target.textContent='⚠️ Test failed — Save anyway';
   ov.querySelector('#eMsg').textContent='⚠️ The test did not pass. Check host/credentials, or press Save anyway if you are sure (e.g. camera is offline right now).';
   return;}
  ev.target.disabled=true;ev.target.textContent='💾 Saving…';
  const r=await api('/api/cameras',form());
  ev.target.disabled=false;ev.target.textContent='💾 Save changes';
  notify(r);if(r.ok){close();load();}};
 ov.querySelector('#eName').focus();}
function copyTextEl(id,msg){const el=document.getElementById(id);
 const v=el.value!==undefined?el.value:el.textContent;
 navigator.clipboard.writeText(v).then(()=>toast(msg||'Copied'))
 .catch(()=>toast('Select the text and copy manually','info'));}
function renderAgentPanel(){const p=agentPanel||{};
 const url=document.getElementById('agentUrl');if(url)url.value=p.agent_url||location.origin;
 const dl=(p.agent_downloads||{}).files||[];
 dl.forEach(f=>{const el=document.getElementById(f.kind==='exe'?'agentExeSource':'agentMsiSource');
  if(el)el.textContent=f.source||el.textContent;});
 const hn=document.getElementById('agentDownloadHostNote');
 if(hn){const missing=dl.filter(f=>!f.hosted);
  if(missing.length){hn.style.display='';
   hn.textContent='⚠️ Not hosted on this KirraNVR yet: '+missing.map(f=>f.filename).join(', ')
    +'. Admin: place the file(s) in '+(((p.agent_downloads||{}).place_in||[])[0]||'the downloads folder beside KirraNVR')
    +' on this server (or /srv/kirranvr/downloads), then reload this page — the download buttons will work. SHA256 above must match the placed file.';}
  else hn.style.display='none';}
 const d=document.getElementById('agentPanelDetails');if(!d)return;
 const rows=[['Hostname',p.hostname],['LAN IP',p.lan_ip],['Port',p.port],
  ['Agent endpoint',p.agent_endpoint],['Tokens',p.token_count],
  ['Last used',p.last_used||'never'],['Status',p.status]];
 d.innerHTML='<table>'+rows.map(r=>`<tr><td><b>${esc(r[0])}</b></td><td>${esc(r[1]??'')}</td></tr>`).join('')+'</table>';
 const w=document.getElementById('agentPanelWarning');
 if(w)w.textContent='⚠️ '+(p.warning||'Each desktop gets its own token. Pair/create a token for each computer; do not copy another desktop’s token. Reinstalling same desktop: reveal/reuse its existing token.');}
function renderAgentTokens(){const el=document.getElementById('agentTokenList');if(!el)return;
 const sso=(agentPanel||{}).reveal_mode=='sso-confirm';
 el.innerHTML=agentTokens.length?agentTokens.map(t=>`<div class=card style="margin:8px 0">
  <div class=row><b>💻 ${esc(t.label)}</b><span class=muted>created ${esc(t.created)}
  ${t.hostname?' · '+esc(t.hostname):''}${t.os?' · '+esc(t.os):''}
  ${t.agent_version?' · agent '+esc(t.agent_version):''}
  · ${esc(t.status||'')} · last used ${esc(t.last_used||'never')}
  ${t.cameras&&t.cameras.length?' · cameras: '+esc(t.cameras.join(', ')):''}</span></div>
  <p class=muted>🪪 ${esc(t.hostname||t.label)}${t.ip?' · '+esc(t.ip):''}${t.agent_id_short?' · agent '+esc(t.agent_id_short):''} · <b>${esc(t.pairing_status||'paired')}</b> · ${esc(t.status||'')} · last seen ${esc(t.last_seen||'never')}<br>➡️ ${esc(t.next_step||'')}</p>
  ${(t.pending_cameras||[]).map(pc=>`<div class=card style="margin:6px 0"><b>⏳ Pending camera: ${esc(pc.name)}</b>
   <span class=muted>device ${esc(pc.device_id)} — approve here, then Confirm on that desktop to stream. Preview appears once the agent sends a test/live frame; check the live preview on the desktop (tray → Configure) before confirming.</span>
   <div class=row><button onclick="approveAgentCamera('${t.id}','${esc(pc.device_id)}')">✅ Approve / Add camera</button></div></div>`).join('')}
  ${(t.cameras_detail||[]).map(c=>`<div class=row><span>📷 <b>${esc(c.name)}</b> <span class=muted>${esc(c.device_name||c.device_id)} · ${c.enabled?'enabled':'disabled'} · ${esc(c.state)}</span></span>
   <img src="/api/cameras/${c.id}/snapshot?t=${Date.now()}" alt="camera preview" style="width:160px;border-radius:8px;background:#000" onerror="this.style.display='none'">
   ${c.enabled?'':`<button onclick="enableAgentCamera('${c.id}')">Enable camera</button>`}
   <button class=ghost onclick="this.previousElementSibling.src='/api/cameras/${c.id}/snapshot?t='+Date.now()">↻ Test frame</button></div>`).join('')}
  <div class=row><input id=tok-${t.id} readonly size=42 value="••••••••••••••••" aria-label="Agent token hidden">
  <input id=tokpw-${t.id} type=password size=24 placeholder="${sso?'Type SHOW TOKEN':'Admin password'}">
  <button class=ghost onclick="togglePw('tokpw-${t.id}')">👁</button>
  <button onclick="revealAgentToken('${t.id}')">Show existing</button>
  <button class=ghost onclick="copyTextEl('tok-${t.id}','Token copied')">📋 Copy</button>
  <button class=ghost onclick="hideAgentToken('${t.id}')">Hide</button></div>
  ${t.can_show?'':'<p class=muted>Legacy token: cannot show — Generate NEW below and update that desktop.</p>'}
  ${sso?'<p class=muted>KirraNAS SSO sign-in has no local password: type SHOW TOKEN to reveal (audited).</p>':''}
  <div class=row><button onclick="reconnectDesktop('${t.id}')">🔁 Reconnect this PC</button>
  <span class=muted>Same PC after delete-data / Windows reinstall: one-time code, collects this desktop's existing token — camera + recordings preserved, no duplicate.</span></div>
  <div class=row><button class=ghost onclick="rotateAgentToken('${t.id}')">Generate NEW (replaces existing)</button>
  <span class=muted>Warning: agents using the old token stop until updated.</span>
  <span style=flex:1></span><button class=danger onclick="revokeAgentToken('${t.id}')">Revoke</button></div></div>`).join('')
 :'<p>No Desktop Agent tokens yet — Pair new desktop above (easiest), or Create token for each computer.</p>';}
async function scanAgents(){const m=document.getElementById('agentScanMsg');
 m.textContent='Scanning network (mDNS + agent identity port)…';
 const r=await api('/api/agent-tokens',{action:'scan'});
 m.textContent='';notify(r);renderScanAgents(r.agents||[]);load();}
async function probeAgent(){const ip=document.getElementById('agentProbeIp').value.trim();
 if(!ip){toast('Enter the desktop IP first','info');return;}
 const r=await api('/api/agent-tokens',{action:'probe',ip});
 notify(r);if(r.ok)renderScanAgents(r.agents||[]);}
function renderScanAgents(list){const el=document.getElementById('agentScanResults');
 if(!list.length){el.innerHTML='<p>No Desktop Agents found yet. Start the agent on the desktop, check same network, or Probe its IP. Older agents: update with the latest agent installer above, then Detect + Confirm there.</p>';return;}
 el.innerHTML='<table><tr><th>Hostname</th><th>IP</th><th>Agent id</th><th>Camera</th><th>Status</th><th>Next step</th></tr>'+
  list.map(a=>`<tr><td><b>${esc(a.hostname||'—')}</b>${a.os?'<br><span class=muted>'+esc(a.os)+' · agent '+esc(a.agent_version||'')+'</span>':''}</td>
  <td>${esc(a.ip||'—')}</td><td>${esc(a.agent_id_short||(a.agent_id||'').slice(0,8)||'—')}</td>
  <td>${esc((a.cameras||[]).join(', ')||'—')}</td>
  <td><b>${esc(a.status||'unpaired')}</b>${a.connection?'<br><span class=muted>'+esc(a.connection)+(a.last_seen?' · '+esc(a.last_seen):'')+'</span>':''}</td>
  <td>${esc(a.next_step||'')}</td></tr>`).join('')+'</table>';}
async function approveAgentCamera(id,deviceId){const r=await api('/api/agent-tokens',
 {action:'approve_camera',id,device_id:deviceId});notify(r);load();}
async function enableAgentCamera(cameraId){const r=await api('/api/agent-tokens',
 {action:'enable_camera',camera_id:cameraId});notify(r);load();}
function togglePw(id){const e=document.getElementById(id);e.type=e.type=='password'?'text':'password';}
function hideAgentToken(id){const e=document.getElementById('tok-'+id);
 if(e)e.value='••••••••••••••••';clearTimeout(revealTimers[id]);}
async function revealAgentToken(id){const pw=document.getElementById('tokpw-'+id).value;
 const r=await api('/api/agent-tokens',{action:'reveal',id,password:pw});
 if(!r.ok){notify(r);return;}
 const e=document.getElementById('tok-'+id);e.value=r.token;
 document.getElementById('tokpw-'+id).value='';
 clearTimeout(revealTimers[id]);
 revealTimers[id]=setTimeout(()=>hideAgentToken(id),(r.auto_hide_s||60)*1000);
 toast(r.message||'Token shown — hides in 60 seconds.');}
async function rotateAgentToken(id){if(await confirmDlg(
 'Generate a NEW token replacing this one? Agents using the old token will stop until you update that desktop.','Generate NEW token')){
 const r=await api('/api/agent-tokens',{action:'rotate',id});
 if(!r.ok){notify(r);return;}
 showTokenOnce(r.token,r.message);load();}}
function showTokenOnce(token,msg){$('#agentTokenOnce').innerHTML=`<div class=card><b>🔑 Token:</b>
  <div class=tokenOnce id=agentTokenPlain></div>
  <div class=row><button class=ghost onclick="copyTextEl('agentTokenPlain','Token copied')">📋 Copy token</button>
  <span class=muted>${esc(msg||'')} Anyone with this token can add that desktop's camera — keep it private. You can Show existing later with your admin password.</span></div></div>`;
 $('#agentTokenPlain').textContent=token;}
async function createAgentToken(){const r=await api('/api/agent-tokens',
 {action:'create',label:$('#agentLabel').value});
 if(!r.ok){notify(r);return;}
 showTokenOnce(r.token,r.message);toast(r.message);load();}
function showPairCode(r,reconnect){
 $('#agentPairOnce').innerHTML=`<div class=card><b>${reconnect?'🔁 Reconnect code for '+esc(r.label||'this PC'):'🔗 Pairing code'} (expires in 10 minutes, single use):</b>
  <div class=tokenOnce id=agentPairCode style="font-size:28px;letter-spacing:2px"></div>
  <div class=row><button class=ghost onclick="copyTextEl('agentPairCode','Code copied')">📋 Copy code</button>
  <span class=muted>On that desktop open the agent page <b>http://127.0.0.1:8771/</b>,
  enter KirraNVR address <b>${esc(r.agent_url||'')}</b> + this code in <b>Collect token</b> — the agent collects
  and saves ${reconnect?"this desktop's existing token; its camera and recordings are preserved (no duplicate)":"its token automatically"}. The token itself is never displayed there.</span></div></div>`;
 $('#agentPairCode').textContent=r.pairing_code;toast(r.message);}
async function pairDesktop(){const r=await api('/api/agent-tokens',
 {action:'pair_create',label:$('#agentLabel').value});
 if(!r.ok){notify(r);return;}
 showPairCode(r,false);}
async function reconnectDesktop(id){const r=await api('/api/agent-tokens',
 {action:'reconnect_create',id});
 if(!r.ok){notify(r);return;}
 showPairCode(r,true);window.scrollTo({top:0,behavior:'smooth'});}
async function revokeAgentToken(id){if(await confirmDlg(
 'Revoke this Desktop Agent token? That computer will no longer be able to connect or stream.','Revoke token')){
 const r=await api('/api/agent-tokens',{action:'revoke',id});notify(r);load();}}
async function delCam(id){if(await confirmDlg('Remove this camera? Recordings are kept.','Remove camera')){
 const r=await api('/api/cameras',{action:'delete',id});notify(r);load();}}
async function rec(id,a){const r=await api('/api/record',{id,action:a});notify(r);load();}
async function saveCam(id){const hours=[...document.querySelectorAll('#hours-'+id+' .hour.on')].map(e=>+e.textContent);
 const r=await api('/api/cameras',{action:'update',id,record_mode:$('#mode-'+id).value,
  retention_days:$('#ret-'+id).value,record_quality:$('#qual-'+id).value,schedule_hours:hours,
  detect_motion:$('#mot-'+id).checked,detect_person:$('#per-'+id).checked,detect_vehicle:$('#veh-'+id).checked});
 notify(r);load();}
function fmtGb(b){return (b/1073741824).toFixed(b>=10737418240?0:1)+' GB';}
function renderStorage(st){const el=$('#storageStatus');if(!el||!st)return;
 $('#guardEnabled').checked=!!st.guard.enabled;$('#minFreeGb').value=st.guard.min_free_gb;
 $('#maxRecGb').value=st.guard.max_recordings_gb;$('#warnFreeGb').value=st.guard.warn_free_gb;renderHddBanner(st);
 const last=st.last_cleanup&&st.last_cleanup.at?(' Last cleanup '+esc(st.last_cleanup.at)+': '+esc(st.last_cleanup.message||'')):'';
 el.innerHTML='<b>'+esc(st.message)+'</b><br>💽 Disk free <b>'+fmtGb(st.disk_free_bytes)+'</b> of '+fmtGb(st.disk_total_bytes)
  +' · 🎞️ Recordings <b>'+fmtGb(st.recordings_bytes)+'</b> in '+st.segments+' segment(s)'
  +(st.oldest_segment?' · oldest '+esc(st.oldest_segment):'')+esc(last);}
function renderHddBanner(st){const el=$('#hddBanner');if(!el||!st)return;
 const lvl=st.level||'green';
 const key='kirranvr-hdd-dismissed-'+new Date().toISOString().slice(0,10)+'-'+lvl;
 if(lvl==='yellow'&&localStorage.getItem(key)){el.innerHTML='';return;}
 const est=st.est_days_left==null?'—':(st.est_days_left>=365?'365+':st.est_days_left);
 const icon=lvl==='red'?'🔴':lvl==='yellow'?'🟡':'🟢';const hddLbl=(st.deployment&&st.deployment.hdd_label)||'HDD';
 el.innerHTML='<div class="hddBanner '+lvl+'"><span>'+icon+' <b>'+esc(hddLbl)+'</b> '+fmtGb(st.disk_used_bytes)+' used / '
  +fmtGb(st.disk_total_bytes)+' total · <b>'+fmtGb(st.disk_free_bytes)+' free</b> · 🎞️ Recordings '
  +fmtGb(st.recordings_bytes)+' · 📅 Est. <b>'+est+' days</b> left at current rate · Keep '
  +st.retention_days+' days</span><span style=flex:1></span>'
  +(lvl==='yellow'?'<button class=ghost onclick="dismissHddBanner()">Dismiss</button>':'')
  +(lvl!=='green'?'<button class=ghost onclick="document.querySelector(\'[data-tab=settings]\').click()">Storage settings</button>':'')
  +'</div>';}
function dismissHddBanner(){const key='kirranvr-hdd-dismissed-'+new Date().toISOString().slice(0,10)+'-yellow';
 localStorage.setItem(key,'1');$('#hddBanner').innerHTML='';}
async function storageCleanupNow(){const r=await api('/api/cameras',{action:'storage_cleanup'});
 notify(r);if(r.storage)renderStorage(r.storage);load();}
function drawGraph(id,vals,label,color){const c=document.getElementById(id);if(!c)return;
 const x=c.getContext('2d');x.clearRect(0,0,c.width,c.height);
 x.fillStyle='#cbbcff';x.font='12px sans-serif';x.fillText(label,6,14);
 if(vals.length<2){x.fillText('collecting…',6,34);return;}
 const mx=Math.max(...vals,1),mn=Math.min(...vals,0);
 x.strokeStyle=color;x.lineWidth=2;x.beginPath();
 vals.forEach((v,i)=>{const px=6+i*(c.width-12)/(vals.length-1);
  const py=c.height-8-((v-mn)/(mx-mn||1))*(c.height-34);
  i?x.lineTo(px,py):x.moveTo(px,py);});x.stroke();
 x.fillText('now '+vals[vals.length-1]+' · max '+mx,6,c.height-0+0);}
async function loadSystem(){const el=$('#sysInfo');const ls=window._lastState||{};const st0=ls.storage_status;
 if(st0&&!window._sysLoaded)el.innerHTML='<b>KirraNVR '+esc(ls.version||appVersion)+'</b> · 💽 '+esc((st0.deployment||{}).hdd_label||'HDD')+': <b>'+fmtGb(st0.disk_free_bytes)+' free</b> / '+fmtGb(st0.disk_total_bytes)+' · 🎞️ Recordings '+fmtGb(st0.recordings_bytes)+' · Keep '+st0.retention_days+' days<br><span class=muted>Updating system details…</span>';
 let r;try{r=await api('/api/system',null,5000);}catch(e){el.innerHTML='⚠️ System details timed out or could not load. Basic storage above is still correct. <button class=ghost onclick=loadSystem()>↻ Retry</button>';return;}
 if(!r.ok){el.innerHTML=esc(r.error||'Admin only.')+' <button class=ghost onclick=loadSystem()>↻ Retry</button>';return;}
 window._sysLoaded=1;
 const st=r.storage,dep=r.deployment||{};
 el.innerHTML='<span class=muted>Updated '+new Date((r.updated_at||Date.now()/1000)*1000).toLocaleTimeString()+(r.updating?' · Updating…':'')+'</span><br>' + '<b>'+esc(dep.label||'')+'</b> · '+esc(dep.hdd_label||'')+'<br><span class=muted>'+esc(dep.note||'')+'</span>'
 +'<br>KirraNVR <b>'+esc(r.version)+'</b>'+(r.build?' build '+esc(r.build):'')+' · Host <b>'+esc(r.hostname)+'</b> ('+esc((r.ips||[]).join(', '))+') · '+esc(r.platform)+' · Python '+esc(r.python)
 +'<br>Uptime '+Math.floor(r.uptime_s/3600)+'h '+Math.floor(r.uptime_s%3600/60)+'m · CPU load '+r.load1+' on '+r.cpus+' cores ('+r.sample.cpu_pct+'%) · Memory '+fmtGb(r.mem_total_bytes-r.mem_available_bytes)+' / '+fmtGb(r.mem_total_bytes)
 +'<br>💽 '+esc(dep.hdd_label||'HDD')+': '+fmtGb(st.disk_used_bytes)+' used / '+fmtGb(st.disk_total_bytes)+' · <b>'+fmtGb(st.disk_free_bytes)+' free</b> · 🎞️ Recordings '+fmtGb(st.recordings_bytes)+' · Est. '+(st.est_days_left==null?'—':st.est_days_left)+' days · Keep '+st.retention_days+' days'
 +'<br>📹 Cameras '+r.cameras+' · 🔴 Recording '+r.recording+' · ffmpeg: '+esc(r.ffmpeg||'not installed')
 +'<br>📁 Destination <b>'+esc(r.destination)+'</b>'+((r.previous_destinations||[]).length?' · previous (preserved): '+esc(r.previous_destinations.join(', ')):'')
 +'<br>☁️ rclone: '+(r.rclone.installed?esc(r.rclone.state)+' '+esc(r.rclone.message||'')+(r.rclone.last_sync?' · last sync '+esc(r.rclone.last_sync):''):'not installed');
 $('#sysWarnings').innerHTML=(r.warnings||[]).length?r.warnings.map(w=>'<div class="hddBanner red">'+esc(w)+'</div>').join(''):'<div class="hddBanner green">✅ No warnings.</div>';
 const h=r.history||[];
 drawGraph('sysCpu',h.map(x=>x.cpu_pct),'CPU %','#7ee787');
 drawGraph('sysMem',h.map(x=>x.mem_pct),'Memory %','#e8b64c');
 drawGraph('sysDisk',h.map(x=>x.free_gb),'Free GB','#6cb6ff');
 renderRclone(r.rclone);$('#destPath').value=r.destination;}
let REMOTES=[],REMOTE_SHARES=[],treeOpen={};
const REMOTE_FIELDS={
smb:[['host','Server IP/host e.g. 192.0.2.10','text'],['user','Username','text'],['pass','Password','password'],['domain','Domain (optional)','text']],
sftp:[['host','Server IP/host','text'],['port','Port (22)','text'],['user','Username','text'],['pass','Password','password'],['key_file','Key file path (optional)','text']],
webdav:[['url','URL https://…','text'],['user','Username','text'],['pass','Password','password'],['vendor','Vendor: other / nextcloud / owncloud','text']],
s3:[['provider','Provider: AWS / Minio / …','text'],['access_key_id','Access key ID','text'],['secret_access_key','Secret access key','password'],['region','Region e.g. ap-southeast-2','text'],['endpoint','Endpoint (optional)','text']],
b2:[['account','Account ID / key ID','text'],['key','Application key','password']],
drive:[],onedrive:[],dropbox:[],box:[],pcloud:[]};
function remoteForm(){const t=$('#remotetype').value,f=REMOTE_FIELDS[t]||[];
 $('#remotefields').innerHTML=f.length?f.map(([k,ph,ty])=>ty==='password'
  ?'<input id="rf_'+k+'" type="password" placeholder="'+esc(ph)+'" autocomplete="off">'
  :'<input id="rf_'+k+'" placeholder="'+esc(ph)+'" autocomplete="off">').join('')
  :'<p class="muted">☁ '+esc(t)+' signs in in your browser — no password typed here. Press 2️⃣ ＋ Add remote for the sign-in steps, finish sign-in, then ↻ Refresh + 🔌 Test to list its folders.</p>';
 pwEyes($('#remotefields'));}
function remoteData(){const t=$('#remotetype').value,d={};
 (REMOTE_FIELDS[t]||[]).forEach(([k])=>{const i=document.getElementById('rf_'+k);if(i&&i.value)d[k]=i.value});
 return{name:$('#remotename').value.trim(),type:t,details:d}}
function clearRemoteSecrets(){document.querySelectorAll('#remotefields input[type=password]').forEach(i=>i.value='');}
function light(st){return st==='connected'?'🟢':st==='failed'?'🔴':'⚪';}
function remoteTree(){const map=new Map();
 const get=n=>{if(!map.has(n))map.set(n,{name:n,type:'',shares:[],status:''});return map.get(n)};
 REMOTES.forEach(x=>{const n=typeof x==='string'?x:x.name;if(!n)return;const t=get(n);if(x.type)t.type=x.type;});
 REMOTE_SHARES.forEach(x=>{const n=x.remote||String(x.path||'').split(':')[0];if(!n)return;
  const t=get(n);if(x.type&&!t.type)t.type=x.type;
  if(!t.shares.some(y=>y.path===x.path))t.shares.push({name:x.name||x.path,path:x.path,status:x.status||''});});
 map.forEach(t=>{t.status=t.shares.some(x=>x.status==='connected')?'connected':t.shares.some(x=>x.status==='failed')?'failed':''});
 return [...map.values()].sort((a,b)=>a.name.localeCompare(b.name));}
function treeActs(name,type,path){const p=path||(name+':');
 return '<div class="treeacts">'
 +'<button title="Test connection + list shares" onclick="testRemote(\''+esc(name)+'\')">🔌 Test</button>'
 +'<button title="Browse" onclick="browseRemote(\''+esc(p)+'\')">📁 Browse</button>'
 +'<button title="Configure recording destination" onclick="configureRemoteDest(\''+esc(p)+'\')">⚙ Configure</button>'
 +'<button title="Edit remote" onclick="editRemote(\''+esc(name)+'\',\''+esc(type||'')+'\')">✏ Edit</button>'
 +'<button title="Delete remote (no files deleted)" onclick="deleteRemote(\''+esc(name)+'\')">🗑 Delete</button></div>';}
function toggleTree(name){treeOpen[name]=!(treeOpen[name]!==false);renderConnectedLeft();}
function remoteTreeHtml(){const tree=remoteTree();
 if(!tree.length)return '<p class="muted">None yet — Cloud remotes → Test → ＋ Add remote; it appears here, expand it to see its shares.</p>';
 return tree.map(t=>{const open=treeOpen[t.name]!==false;
  const kids=t.shares.length?t.shares.map(x=>
   '<div><button type="button" class="leftitem" onclick="browseRemote(\''+esc(x.path)+'\')">'+light(x.status)+' 🌐 <b>'+esc(x.name||x.path)+'</b><small>'+esc(x.path)+(x.status?' · '+esc(x.status):'')+'</small></button>'
   +treeActs(t.name,t.type,x.path)+'</div>').join('')
   :'<p class="muted">No shares listed yet — 🔌 Test to list them.</p>';
  return '<div class="treeparent"><div class="treerow">'
   +'<button type="button" class="treetoggle" title="'+(open?'Minimise':'Maximise')+' '+esc(t.name)+' shares" aria-expanded="'+open+'" onclick="toggleTree(\''+esc(t.name)+'\')">'+(open?'▾':'▸')+'</button>'
   +'<button type="button" class="leftitem" onclick="browseRemote(\''+esc(t.name)+':\')">'+light(t.status)+' ☁ <b>'+esc(t.name)+':</b>'+(t.type?' <span class="muted">('+esc(t.type)+')</span>':'')
   +'<small>'+t.shares.length+' share(s)'+(t.status?' · '+esc(t.status):'')+' · '+(open?'minimise ▾':'maximise ▸')+'</small></button></div>'
   +treeActs(t.name,t.type,t.name+':')
   +(open?'<div class="treechildren">'+kids+'</div>':'')+'</div>'}).join('');}
function renderConnectedLeft(){const el=$('#connectedRemotesLeft');if(!el)return;
 el.innerHTML='<div class="leftsec">☁ Connected remotes ('+remoteTree().length+')</div>'+remoteTreeHtml();}
function renderRemotesList(){const el=$('#remotesList');if(!el)return;
 el.innerHTML=REMOTES.length?REMOTES.map(x=>{const n=typeof x==='string'?x:x.name,t=typeof x==='string'?'':(x.type||'');
  return '<div>☁ <b>'+esc(n)+':</b>'+(t?' <span class="muted">('+esc(t)+')</span>':'')+' — use as <code>'+esc(n)+':path</code>'
  +(x.source==='remembered'?' <span class="muted">('+(x.shares||0)+' share(s) remembered — 🔌 Test to reconnect, ✏ Edit to re-enter details)</span>':'')
  +treeActs(n,t,n+':')+'</div>'}).join('')
  :'No cloud remotes yet — pick a type below, enter its connection details, Test, then Add remote.';}
function renderRclone(rc){if(!rc)return;
 REMOTES=rc.remotes||[];REMOTE_SHARES=rc.remote_shares||[];
 const el=$('#rcloneInfo');
 el.innerHTML=rc.installed?('rclone installed · state <b>'+esc(rc.state)+'</b> '+esc(rc.message||'')+(rc.last_sync?' · last sync '+esc(rc.last_sync):''))
  :esc(rc.install_hint);
 const names=REMOTES.map(x=>typeof x==='string'?x:x.name);
 const sel=$('#rcRemote');const cur=(rc.config||{}).remote||'';
 sel.innerHTML=names.map(x=>'<option'+(x===cur?' selected':'')+'>'+esc(x)+'</option>').join('')
  +(cur&&!names.includes(cur)?'<option selected>'+esc(cur)+'</option>':'');
 $('#rcEnabled').checked=!!(rc.config||{}).enabled;$('#rcPath').value=(rc.config||{}).path||'kirranvr';
 $('#rcMode').value=(rc.config||{}).mode||'sync';$('#rcMount').value=(rc.config||{}).mountpoint||'/mnt/kirranvr-rclone';
 renderRemotesList();renderConnectedLeft();}
async function refreshRemotes(){$('#remotemsg').textContent='🟡 Refreshing remotes…';
 const r=await api('/api/cameras',{action:'rclone_remotes'});
 if(r.rclone)renderRclone(r.rclone);
 $('#remotemsg').textContent=r.message||'';}
function renderRemoteShares(r){const sh=r.shares||[];
 $('#remoteshares').innerHTML=sh.length?'<p><b>Shares / folders on this remote</b> — 📁 Browse to select a folder (fills the recording destination):</p>'
  +sh.map(x=>'<div>🌐 <b>'+esc(x.name)+'</b> <code>'+esc(x.path)+'</code> '
   +'<button class="ghost" onclick="browseRemote(\''+esc(x.path)+'\')">📁 Browse</button> '
   +'<button class="ghost" onclick="configureRemoteDest(\''+esc(x.path)+'\')">⚙ Configure recording</button></div>').join(''):'';}
async function testRemoteForm(){$('#remotemsg').textContent='🟡 Testing connection…';
 const r=await api('/api/cameras',{action:'rclone_remote_test_form',...remoteData()});
 $('#remotemsg').innerHTML=esc(r.message||r.error||'');renderRemoteShares(r);if(r.rclone)renderRclone(r.rclone);}
async function testRemote(name){$('#remotename').value=name;$('#remotemsg').textContent='🟡 Testing '+name+': …';
 const r=await api('/api/cameras',{action:'rclone_remote_test_form',name});
 $('#remotemsg').innerHTML=esc(r.message||r.error||'');renderRemoteShares(r);if(r.rclone)renderRclone(r.rclone);}
async function addRemote(){$('#remotemsg').textContent='🟡 Adding remote…';
 const r=await api('/api/cameras',{action:'rclone_remote_add',...remoteData()});
 clearRemoteSecrets();
 $('#remotemsg').innerHTML=esc(r.message||r.error||'');renderRemoteShares(r);if(r.rclone)renderRclone(r.rclone);}
function editRemote(name,type){$('#remotename').value=name;
 if(type&&REMOTE_FIELDS[type])$('#remotetype').value=type;remoteForm();
 $('#cloudRemotesCard').scrollIntoView({behavior:'smooth'});
 $('#remotemsg').innerHTML='✏ Editing remote <b>'+esc(name)+':</b> — enter the new connection details, 1️⃣ Test, then 2️⃣ ＋ Add remote to save the edit (same name updates it). Passwords are never shown back.';}
async function deleteRemote(name){if(!await confirmDlg('Delete rclone remote “'+name+':” and its left-panel shares? No files are deleted.','Delete remote'))return;
 const r=await api('/api/cameras',{action:'rclone_remote_delete',name});
 $('#remotemsg').innerHTML=esc(r.message||r.error||'');if(r.rclone)renderRclone(r.rclone);}
async function browseRemote(path){const box=$('#remoteBrowseBox');
 box.innerHTML='<div class="card">🟡 Loading '+esc(path)+' …</div>';
 const r=await api('/api/cameras',{action:'rclone_remote_browse',path});
 if(!r.ok){box.innerHTML='<div class="card">⚠️ '+esc(r.error||'Browse failed')+'</div>';return;}
 box.innerHTML='<div class="card"><b>📁 Browse '+esc(r.path)+'</b>'
  +'<div class="row"><button onclick="configureRemoteDest(\''+esc(r.path)+'\')">✅ Use this folder as recording destination</button>'
  +(r.parent?'<button class="ghost" onclick="browseRemote(\''+esc(r.parent)+'\')">⬆ Up</button>':'')
  +'<button class="ghost" onclick="document.getElementById(\'remoteBrowseBox\').innerHTML=\'\'">Cancel</button></div>'
  +(r.entries||[]).map(e=>'<div class="row"><button class="ghost" style="text-align:left" onclick="browseRemote(\''+esc(e.path)+'\')">📁 '+esc(e.name)+' ›</button>'
    +'<button class="ghost" onclick="configureRemoteDest(\''+esc(e.path)+'\')">⚙ Configure recording</button></div>').join('')
  +((r.entries||[]).length?'':'<p class="muted">No sub-folders here — use ✅ above.</p>')+'</div>';
 box.scrollIntoView({behavior:'smooth'});}
async function configureRemoteDest(path){const i=path.indexOf(':');if(i<0)return;
 const remote=path.slice(0,i),folder=path.slice(i+1).replace(/^\/+/,'');
 $('#rcRemote').value=remote;$('#rcPath').value=folder||'kirranvr';$('#rcEnabled').checked=true;
 if(!await confirmDlg('Record/sync to '+path+' ? Mode: '+$('#rcMode').value+'. Sync keeps local cache fallback; Mount records straight to the mountpoint. Old recordings are preserved.','Use as recording destination'))return;
 const r=await api('/api/cameras',{action:'rclone_use_destination',remote,path:folder,
  mode:$('#rcMode').value,mountpoint:$('#rcMount').value});
 notify(r);$('#remotemsg').innerHTML=esc(r.message||r.error||'');
 if(r.rclone)renderRclone(r.rclone);if(r.ok)load();}
async function destTest(){const r=await api('/api/cameras',{action:'destination_test',path:$('#destPath').value});
 $('#destMsg').textContent=r.message||r.error||'';notify(r);}
async function destSwitch(){if(!await confirmDlg('Switch recording destination to '+$('#destPath').value+'? Old recordings are preserved and stay playable.','Switch destination'))return;
 const r=await api('/api/cameras',{action:'destination_switch',path:$('#destPath').value});
 $('#destMsg').textContent=r.message||r.error||'';notify(r);if(r.ok){$('#storage').value=$('#destPath').value;load();}}
async function rcloneTestSelected(){const r=await api('/api/cameras',{action:'rclone_test',remote:$('#rcRemote').value,path:$('#rcPath').value});
 notify(r);$('#remotemsg').innerHTML=esc(r.message||r.error||'');renderRemoteShares(r);if(r.rclone)renderRclone(r.rclone);}
async function rcloneConnect(){const r=await api('/api/cameras',{action:'rclone_connect',
 enabled:$('#rcEnabled').checked?'1':'0',remote:$('#rcRemote').value,path:$('#rcPath').value,
 mode:$('#rcMode').value,mountpoint:$('#rcMount').value});notify(r);if(r.rclone)renderRclone(r.rclone);}
async function rcloneSync(){const r=await api('/api/cameras',{action:'rclone_sync'});notify(r);if(r.rclone)renderRclone(r.rclone);}
async function saveSettings(applyAll){const r=await api('/api/cameras',{action:'settings',
 storage_path:$('#storage').value,retention_days:$('#retention').value,
 storage_guard_enabled:$('#guardEnabled').checked?'1':'0',
 min_free_gb:$('#minFreeGb').value,warn_free_gb:$('#warnFreeGb').value,max_recordings_gb:$('#maxRecGb').value,
 apply_retention_all:applyAll?'1':'0',
 webhook:$('#webhook').value,email:$('#email').value});notify(r);load();}
async function browseStorage(path){const r=await api('/api/browse?path='+encodeURIComponent(path||''));
 const box=$('#browseBox');
 if(!r.ok){box.innerHTML='<div class=card>⚠️ '+esc(r.error)+'</div>';return;}
 box.innerHTML='<div class=card><b>📁 Choose recording folder</b> <span class=muted>'+esc(r.message||r.path)+'</span>'+
  (r.path?'<div class=row><button onclick="pickStorage(\''+esc(r.path)+'\')">✅ Record to '+esc(r.path)+'/kirranvr</button>'+
   (r.parent!==undefined?'<button class=ghost onclick="browseStorage(\''+esc(r.parent)+'\')">⬆ Up</button>':'')+
   '<button class=ghost onclick="document.getElementById(\'browseBox\').innerHTML=\'\'">Cancel</button></div>':'')+
  r.dirs.map(d=>'<div class=row><button class=ghost style="text-align:left" onclick="browseStorage(\''+esc(d)+'\')">📁 '+esc(d)+' ›</button></div>').join('')+
  (r.path&&!r.dirs.length?'<p class=muted>No sub-folders here — use ✅ above.</p>':'')+'</div>';}
function pickStorage(p){$('#storage').value=p.replace(/\/+$/,'')+'/kirranvr';
 $('#browseBox').innerHTML='';toast('Recordings will go to '+$('#storage').value+' — press Save','info');}

__PWHEALTH_JS__
function pwEyes(root){(root||document).querySelectorAll('input[type=password]:not([data-eye])').forEach(i=>{
 i.dataset.eye=1;const w=document.createElement('span');
 w.style.cssText='position:relative;display:inline-flex;flex:'+(i.style.flex||'0 1 auto');
 i.parentNode.insertBefore(w,i);w.appendChild(i);i.style.paddingRight='38px';i.style.width='100%';
 const b=document.createElement('button');b.type='button';b.textContent='👁';b.title='Show/hide password';
 b.setAttribute('aria-label','Show/hide password');
 b.style.cssText='position:absolute;right:4px;top:50%;transform:translateY(-50%);margin:0;padding:2px 6px;background:transparent;border:0;cursor:pointer;font-size:15px';
 b.onclick=()=>{i.type=i.type=='password'?'text':'password';b.textContent=i.type=='password'?'👁':'🙈';i.focus();};
 w.appendChild(b);});}
new MutationObserver(()=>pwEyes()).observe(document.body,{childList:true,subtree:true});
document.addEventListener('DOMContentLoaded',()=>pwEyes());pwEyes();

load();setInterval(()=>{document.querySelectorAll('.cam img').forEach(i=>{i.src=i.src.split('?')[0]+'?t='+Date.now()})},15000);
</script></body></html>
"""

PAGE=PAGE.replace("__PWHEALTH_JS__",PASSWORD_HEALTH_JS).replace("__FAVICON__",favicon_links())

LOGIN = """<!doctype html><html><head><meta charset=utf-8><title>KirraNVR login</title>__FAVICON__
<style>body{font-family:system-ui;background:#17102b;color:#fff;display:grid;place-items:center;height:100vh}
form{background:#241a45;padding:28px;border-radius:16px;text-align:center}input,button{display:block;margin:10px 0;padding:10px;width:260px;border-radius:8px}
button{background:#e8b64c;border:0;font-weight:700}.tag{color:#e8b64c}</style></head><body>
<form method=POST action=/login><h1>📹 KirraNVR</h1><p class=tag>Open source · No limitations · No subscription</p>
<p>{err}</p><input name=username placeholder=Username required>
<input name=password type=password placeholder=Password required><button>Login</button>
<p style=color:#cbbcff;font-size:13px>Use your KirraNAS / Linux account, or your KirraNVR account.{oidc}{setup}</p></form><script>
function pwEyes(root){(root||document).querySelectorAll('input[type=password]:not([data-eye])').forEach(i=>{
 i.dataset.eye=1;const w=document.createElement('span');
 w.style.cssText='position:relative;display:inline-flex;flex:'+(i.style.flex||'0 1 auto');
 i.parentNode.insertBefore(w,i);w.appendChild(i);i.style.paddingRight='38px';i.style.width='100%';
 const b=document.createElement('button');b.type='button';b.textContent='👁';b.title='Show/hide password';
 b.setAttribute('aria-label','Show/hide password');
 b.style.cssText='position:absolute;right:4px;top:50%;transform:translateY(-50%);margin:0;padding:2px 6px;background:transparent;border:0;cursor:pointer;font-size:15px';
 b.onclick=()=>{i.type=i.type=='password'?'text':'password';b.textContent=i.type=='password'?'👁':'🙈';i.focus();};
 w.appendChild(b);});}
new MutationObserver(()=>pwEyes()).observe(document.body,{childList:true,subtree:true});
document.addEventListener('DOMContentLoaded',()=>pwEyes());pwEyes();
</script></body></html>"""

SETUP = """<!doctype html><html><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>KirraNVR setup wizard</title>__FAVICON__
<style>body{font-family:system-ui;background:#17102b;color:#fff;display:grid;place-items:center;min-height:100vh;margin:0;padding:16px;box-sizing:border-box}
.card{background:#241a45;padding:28px;border-radius:16px;max-width:440px;width:100%;box-sizing:border-box}
input,button{display:block;margin:10px 0;padding:11px;width:100%;border-radius:8px;box-sizing:border-box}
button{background:#e8b64c;border:0;font-weight:700;cursor:pointer}.tag{color:#e8b64c}
.choice{border:1px solid #4a3a7a;border-radius:12px;padding:14px;margin:12px 0}
.choice h3{margin:0 0 6px}.muted{color:#cbbcff;font-size:13px}a{color:#e8b64c}
.err{color:#ff9d9d}</style></head><body><div class=card>
<h1>📹 KirraNVR setup wizard</h1><p class=tag>First time here? Choose how you will sign in.</p>
<p class=err>{err}</p>{choices}
<div class=choice><h3>👤 Create my KirraNVR admin account</h3>
<p class=muted>Your own KirraNVR username/password — no KirraNAS or Linux account needed. This is the app admin; keep the password safe.</p>
<form method=POST action=/setup><input name=username placeholder="Choose a username" required autocomplete=username>
<input id=setupPw name=password type=password placeholder="New password (14+ passphrase best)" required autocomplete=new-password data-pw-health>
<input name=confirm type=password placeholder="Confirm new password" required autocomplete=new-password data-pw-confirm-for=setupPw>
<p class=muted>🛡️ Essential Eight password tips: use a long unique passphrase
(14+ characters), never reuse or share it, store it in a password manager, and
turn on MFA / a passkey wherever offered. Strength is checked on this device
only — never sent anywhere for checking, logged, or stored in plain text.
Very weak passwords are blocked; Fair is warned but allowed.</p>
<button>Create admin &amp; open KirraNVR</button></form></div>
<p class=muted>{note}</p></div><script>
function pwEyes(root){(root||document).querySelectorAll('input[type=password]:not([data-eye])').forEach(i=>{
 i.dataset.eye=1;const w=document.createElement('span');
 w.style.cssText='position:relative;display:block';
 i.parentNode.insertBefore(w,i);w.appendChild(i);i.style.paddingRight='38px';
 const b=document.createElement('button');b.type='button';b.textContent='👁';b.title='Show/hide password';
 b.setAttribute('aria-label','Show/hide password');
 b.style.cssText='position:absolute;right:4px;top:50%;transform:translateY(-50%);margin:0;padding:2px 6px;width:auto;background:transparent;border:0;cursor:pointer;font-size:15px';
 b.onclick=()=>{i.type=i.type=='password'?'text':'password';b.textContent=i.type=='password'?'👁':'🙈';i.focus();};
 w.appendChild(b);});}
pwEyes();
__PWHEALTH_JS__
</script></body></html>"""

def login_page(err=""):
    cfg=load_config(); st=setup_state(cfg)
    oidc=('<br><a href="/oidc/login" style=color:#e8b64c>Continue with KirraNAS</a>'
          if st["sso"] else "")
    setup=('<br>First time? <a href="/setup" style=color:#e8b64c>Run the setup wizard</a>'
           ' — create your own KirraNVR account, no KirraNAS login needed.'
           if st["fresh"] else
           '<br>Want your own KirraNVR account? Sign in above first, then open '
           '<a href="/setup" style=color:#e8b64c>/setup</a>.'
           if st["needs_setup"] else "")
    return LOGIN.replace("__FAVICON__",favicon_links()).replace("{err}",err).replace("{oidc}",oidc).replace("{setup}",setup)

def setup_page(err=""):
    cfg=load_config(); st=setup_state(cfg)
    choices=""
    if st["sso"]:
        choices+=('<div class=choice><h3>🏠 Continue with KirraNAS</h3>'
          '<p class=muted>Recommended on KirraNAS: one login for everything, '
          'NAS folders visible. Skips this wizard — no separate account.</p>'
          '<a href="/oidc/login">Continue with KirraNAS →</a></div>')
    choices+=('<div class=choice><h3>🐧 Use my Linux account</h3>'
      '<p class=muted>Sign in with a Linux username/password on this machine '
      '(standalone installs). <a href="/login">Go to login →</a></p></div>')
    note=("You can also create a KirraNVR account later: sign in first, then open /setup."
          if not st["fresh"] else
          "After setup you land in KirraNVR to discover and add cameras.")
    return SETUP.replace("__FAVICON__",favicon_links()).replace("{err}",err).replace("{choices}",choices).replace("{note}",note).replace("__PWHEALTH_JS__",PASSWORD_HEALTH_JS)

def pam_auth(username, password):
    """Host PAM login (same approach as KirraNAS/KirraDisk).
    Conversation replies must be malloc'd (calloc/strdup): PAM frees
    them — Python-owned buffers crash the process (free(): invalid
    pointer) on a failed login."""
    try:
        import ctypes, ctypes.util
        pam = ctypes.CDLL(ctypes.util.find_library("pam") or "libpam.so.0")
        libc = ctypes.CDLL("libc.so.6")
        libc.calloc.restype = ctypes.c_void_p
        libc.strdup.restype = ctypes.c_void_p
    except OSError:
        return False
    class Msg(ctypes.Structure): _fields_=[("msg_style",ctypes.c_int),("msg",ctypes.c_char_p)]
    class Resp(ctypes.Structure): _fields_=[("resp",ctypes.c_char_p),("resp_retcode",ctypes.c_int)]
    class Conv(ctypes.Structure): _fields_=[("conv",ctypes.c_void_p),("appdata",ctypes.c_void_p)]
    pw = password.encode()
    def conv(num, msgs, resp, appdata):
        raw = libc.calloc(num, ctypes.sizeof(Resp))
        if not raw: return 19
        arr = ctypes.cast(raw, ctypes.POINTER(Resp))
        for i in range(num):
            arr[i].resp = ctypes.cast(
                libc.strdup(pw if msgs[i].contents.msg_style == 1 else b""),
                ctypes.c_char_p)
            arr[i].resp_retcode = 0
        resp[0] = arr
        return 0
    CB = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.POINTER(Msg)),
                          ctypes.POINTER(ctypes.POINTER(Resp)), ctypes.c_void_p)
    cb = CB(conv)  # keep alive for the whole PAM call
    handle = ctypes.c_void_p(); c = Conv(ctypes.cast(cb, ctypes.c_void_p), None)
    if pam.pam_start(b"kirranvr", username.encode(), ctypes.byref(c), ctypes.byref(handle)) != 0:
        return False
    try:
        return pam.pam_authenticate(handle, 0) == 0 and pam.pam_acct_mgmt(handle, 0) == 0
    finally:
        pam.pam_end(handle, 0)


def oidc_exchange(cfg, code, redirect_uri):
    """Exchange auth code at KirraNAS, return userinfo dict or raise."""
    ctx = ssl.create_default_context(cafile=cfg["ca_file"]) if cfg.get("ca_file") else None
    data = urlencode({"grant_type":"authorization_code","code":code,
        "redirect_uri":redirect_uri,"client_id":cfg["client_id"],
        "client_secret":cfg.get("client_secret","")}).encode()
    req = urllib.request.Request(cfg["issuer"].rstrip("/")+"/oidc/token", data=data,
        headers={"Content-Type":"application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=15, context=ctx) as r:
        tok = json.loads(r.read())
    req = urllib.request.Request(cfg["issuer"].rstrip("/")+"/oidc/userinfo",
        headers={"Authorization":"Bearer "+tok["access_token"]})
    with urllib.request.urlopen(req, timeout=15, context=ctx) as r:
        return json.loads(r.read())

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def session(self):
        cookie = self.headers.get("Cookie","")
        m = re.search(r"kirranvr=([A-Za-z0-9_-]+)", cookie)
        return SESSIONS.get(m.group(1)) if m else None
    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(body))); self.end_headers(); self.wfile.write(body)
    def send_html(self, text, code=200):
        body = text.encode()
        self.send_response(code); self.send_header("Content-Type","text/html; charset=utf-8")
        self.send_header("Content-Length",str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        path = urlparse(self.path).path
        if path in FAVICON_PATHS:
            body = favicon_bytes(path)
            self.send_response(200)
            self.send_header("Content-Type", FAVICON_PATHS[path][1])
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers(); self.wfile.write(body); return
        if path == "/logout":
            self.send_response(302); self.send_header("Location","/login")
            self.send_header("Set-Cookie","kirranvr=; Max-Age=0; Path=/")
            self.send_header("Content-Length","0"); self.end_headers(); return
        if path == "/login":
            # Fresh install: land on the setup wizard first (Rasel 25 Dec:
            # setup option right after installation / from login screen).
            if setup_state(load_config())["fresh"] and not DEMO:
                self.send_response(302); self.send_header("Location","/setup")
                self.send_header("Content-Length","0"); self.end_headers(); return
            return self.send_html(login_page())
        if path == "/setup":
            cfg=load_config(); st=setup_state(cfg)
            if not st["needs_setup"] and not self.session():
                self.send_response(302); self.send_header("Location","/login")
                self.send_header("Content-Length","0"); self.end_headers(); return
            if not st["fresh"] and not self.session():
                return self.send_html(login_page(
                    "This KirraNVR already has cameras/settings. Sign in with "
                    "KirraNAS or your Linux account first, then open /setup to "
                    "create a KirraNVR account."),401)
            return self.send_html(setup_page())
        if path == "/oidc/login":
            cfg = load_config()["oidc"]
            if not cfg.get("issuer"): return self.send_json({"error":"OIDC not configured"},404)
            state = secrets.token_urlsafe(16); SESSIONS["oidc:"+state] = {"state":state}
            url = (cfg["issuer"].rstrip("/")+"/oidc/authorize?response_type=code"
                   f"&client_id={quote(cfg['client_id'])}&scope=openid%20profile"
                   f"&redirect_uri={quote(public_base(self.headers)+'/oidc/callback',safe='')}&state={state}")
            self.send_response(302); self.send_header("Location",url)
            self.send_header("Content-Length","0"); self.end_headers(); return
        if path == "/oidc/callback":
            cfg = load_config()["oidc"]; q = parse_qs(urlparse(self.path).query)
            code, state = q.get("code",[""])[0], q.get("state",[""])[0]
            if not cfg.get("issuer") or not code or SESSIONS.pop("oidc:"+state,None) is None:
                return self.send_html(login_page("KirraNAS sign-in failed — try again."),401)
            try:
                info = oidc_exchange(cfg, code, public_base(self.headers)+"/oidc/callback")
            except Exception:
                return self.send_html(login_page("KirraNAS sign-in failed — check issuer/CA."),401)
            user = canonical_username(info.get("preferred_username") or info.get("sub") or "kirranas-user")
            role = sso_role_from_claims(info)
            if role is None:
                return self.send_html(login_page(
                    "Your KirraNAS account is not allowed to use KirraNVR "
                    "(per-app ACL). Ask your KirraNAS admin to allow it."),403)
            cfg_all=load_config()
            record_sso_user(cfg_all,user,role,info.get("groups") or [])
            audit_log(cfg_all,"sso_login",{"username":user,"role":role})
            save_config(cfg_all)
            token = secrets.token_urlsafe(32)
            SESSIONS[token] = {"username":user,"role":role,"source":"kirranas-oidc"}
            mark_setup_done(load_config())  # SSO chosen: wizard skipped
            self.send_response(302); self.send_header("Location","/")
            self.send_header("Set-Cookie",f"kirranvr={token}; HttpOnly; Path=/; SameSite=Lax")
            self.send_header("Content-Length","0"); self.end_headers(); return
        if not self.session():
            if path.startswith("/api/"): return self.send_json({"error":"login required"},401)
            self.send_response(302); self.send_header("Location","/login")
            self.send_header("Content-Length","0"); self.end_headers(); return
        cfg = load_config()
        if path == "/": return self.send_html(PAGE)
        if path == "/api/state":
            _admin=can(self.session(),"admin")
            return self.send_json({"user":self.session().get("username"),
                "role":session_role(self.session()),
                "source":self.session().get("source",""),
                "users":public_users(cfg) if _admin else [],
                "cameras":[public_camera(c) for c in cfg["cameras"]],
                "storage_path":cfg["storage_path"],"retention_days":cfg["retention_days"],"storage_status":storage_status(cfg),
                "setup":setup_state(cfg),"alerts":cfg["alerts"],"alerts_log":alerts_list(cfg),"layout":cfg.get("layout",{"order":[],"cols":2,"rows":0}),"brands":[p["brand"] for p in PROFILES],
                "nvrs":[public_nvr(d,cfg) for d in cfg.get("nvrs",[])],
                "nvr_brands":[{"id":p["id"],"brand":p["brand"],"note":p["note"]} for p in NVR_PROFILES],
                "agent_tokens":[public_agent_token(r,cfg) for r in cfg.get("agent_tokens",[])] if _admin else [],
                "agent_panel":agent_panel_info(cfg,public_base(self.headers),self.session()) if _admin else {},
                "audit":(cfg.get("audit") or [])[-30:] if _admin else [],
                "version":VERSION,"build":BUILD,"demo":DEMO})
        adm = re.match(r"/api/agent/download/(exe|msi)$", path)
        if adm or path.startswith("/api/agent/download"):
            # Admin only, like the token panel it sits in. EXE/MSI only —
            # any other agent download (incl. the old kit path) is 404.
            if not adm:
                return self.send_json({"ok":False,"error":
                    "Not found. Windows agent downloads are the Setup EXE "
                    "(/api/agent/download/exe) and MSI "
                    "(/api/agent/download/msi) only."},404)
            if not can(self.session(),"admin"):
                return self.send_json({"ok":False,"error":"Admin only."},403)
            entry = agent_download_entry(adm.group(1))
            f = agent_download_file(entry)
            if f is None:
                return self.send_json({"ok":False,"error":
                    entry["filename"]+" is not hosted on this KirraNVR yet. "
                    "Admin: place it in "+str(agent_download_dirs()[0])+
                    " on this server (or /srv/kirranvr/downloads), check its "
                    "SHA256 is "+entry["sha256"]+", then try again.",
                    "filename":entry["filename"],"version":entry["version"],
                    "size":entry["size"],"sha256":entry["sha256"],
                    "place_in":[str(d) for d in agent_download_dirs()]},404)
            try:
                size = f.stat().st_size; digest = agent_download_sha256(f)
            except OSError:
                return self.send_json({"ok":False,"error":
                    "Hosted "+entry["filename"]+" could not be read on this "
                    "server — check the file and its permissions."},500)
            if digest != entry["sha256"] or size != entry["size"]:
                return self.send_json({"ok":False,"error":
                    "Hosted "+entry["filename"]+" does not match its "
                    "published size/SHA256 — not serving it. Replace it "
                    "with the correct agent "+entry["version"]+" installer."},500)
            start, end, status = 0, size-1, 200
            rng = self.headers.get("Range","").strip()
            m = re.match(r"bytes=(\d*)-(\d*)$", rng)
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    if m.group(2): end = min(int(m.group(2)), size-1)
                else:
                    start = max(0, size-int(m.group(2)))
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range",f"bytes */{size}")
                    self.send_header("Content-Length","0"); self.end_headers(); return
                status = 206
            audit_log(cfg,"agent_download",
                      {"kind":entry["kind"],"version":entry["version"],
                       "filename":entry["filename"],
                       "username":self.session().get("username","")})
            save_config(cfg)
            self.send_response(status)
            self.send_header("Content-Type",entry["content_type"])
            self.send_header("Content-Disposition",
                'attachment; filename="'+entry["filename"]+'"')
            self.send_header("Content-Length",str(end-start+1))
            self.send_header("Accept-Ranges","bytes")
            if status == 206:
                self.send_header("Content-Range",f"bytes {start}-{end}/{size}")
            self.send_header("X-Checksum-SHA256",digest)
            self.send_header("Cache-Control","no-store")
            self.end_headers()
            try:
                with open(f,"rb") as fh:
                    fh.seek(start); left = end-start+1
                    while left > 0:
                        chunk = fh.read(min(1024*256, left))
                        if not chunk: break
                        self.wfile.write(chunk); left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            return
        if path == "/api/browse":
            if not can(self.session(),"admin"):
                return self.send_json({"ok":False,"error":"Admin only."},403)
            q=parse_qs(urlparse(self.path).query)
            return self.send_json(browse_dirs(q.get("path",[""])[0]))
        if path == "/api/system":
            if not can(self.session(),"admin"):
                return self.send_json({"ok":False,"error":"Admin only."},403)
            return self.send_json({"ok":True,**system_info(cfg)})
        if path == "/api/recordings":
            q=parse_qs(urlparse(self.path).query)
            recs=list_recordings(cfg,q.get("camera",[""])[0],q.get("date",[""])[0])
            return self.send_json({"recordings":recs,"markers":timeline_markers(recs),
                "coverage":day_coverage(recs),
                "cameras":[{"id":c["id"],"name":c["name"]} for c in cfg["cameras"]]})
        if path == "/api/summary/status":
            q=parse_qs(urlparse(self.path).query)
            job=SUMMARY_JOBS.get(q.get("job",[""])[0])
            if not job: return self.send_json({"ok":False,"error":"Summary job not found — press Make summary again."},404)
            return self.send_json({"ok":True,**job})
        sm = re.match(r"/api/summary/file/([\w-]+)/([A-Za-z0-9_.-]+\.mp4)$", path)
        if sm:
            f = summary_file(cfg, sm.group(1), sm.group(2))
            if not f: return self.send_json({"error":"summary not found"},404)
            with open(f,"rb") as fh: return self._send_range(fh, f.stat().st_size, sm.group(2))
        rm = re.match(r"/api/recordings/([\w-]+)/([A-Za-z0-9_.-]+\.mp4)$", path)
        if rm:
            return self.serve_recording(cfg, rm.group(1), rm.group(2))
        if path == "/api/thumb":
            name=parse_qs(urlparse(self.path).query).get("name",["Camera"])[0][:40]
            body=demo_svg(name,320,180)
            self.send_response(200); self.send_header("Content-Type","image/svg+xml")
            self.send_header("Content-Length",str(len(body))); self.end_headers(); self.wfile.write(body); return
        pm = re.match(r"/api/preview/([\w-]+)/(snapshot|live)$", path)
        if pm:
            cam = preview_cam(pm.group(1))
            if not cam: return self.send_json({"error":"preview expired — press Test again"},404)
            if pm.group(2) == "snapshot":
                body, ctype = snapshot(cam,strict=True)
                if not body: return self.send_json({"error":"Preview unavailable — camera did not return a frame. Check camera-account username/password."},502)
                self.send_response(200); self.send_header("Content-Type",ctype)
                self.send_header("Cache-Control","no-store")
                self.send_header("Content-Length",str(len(body))); self.end_headers()
                self.wfile.write(body); return
            return self.live_mjpeg(cam)
        m = re.match(r"/api/cameras/([\w-]+)/audio\.wav$", path)
        if m:
            cam = next((c for c in cfg["cameras"] if c["id"]==m.group(1)), None)
            if not cam: return self.send_json({"error":"camera not found"},404)
            if not cam.get("microphone_enabled"):
                return self.send_json({"error":"Microphone recording is OFF for this desktop (opt-in, default OFF)"},403)
            self.send_response(200)
            self.send_header("Content-Type","audio/wav")
            self.send_header("Cache-Control","no-store"); self.end_headers()
            try:
                self.wfile.write(wav_stream_header()); self.wfile.flush()
                last=DESKTOP_AUDIO.get(cam["id"],{}).get("seq",0)
                for _ in range(1200):  # ~2 min; browser reopens
                    au=DESKTOP_AUDIO.get(cam["id"],{})
                    fresh=[c for c in au.get("chunks",[]) if c[0]>last]
                    for seq,ts,pcm in fresh:
                        self.wfile.write(pcm); last=seq
                    if fresh: self.wfile.flush()
                    time.sleep(0.1)
            except (BrokenPipeError,ConnectionResetError): pass
            return
        m = re.match(r"/api/cameras/([\w-]+)/(snapshot|live)$", path)
        if m:
            cam = next((c for c in cfg["cameras"] if c["id"]==m.group(1)), None)
            if not cam: return self.send_json({"error":"camera not found"},404)
            if m.group(2) == "snapshot":
                body, ctype = snapshot(cam)
                self.send_response(200); self.send_header("Content-Type",ctype)
                self.send_header("Cache-Control","no-store")
                self.send_header("Content-Length",str(len(body))); self.end_headers()
                self.wfile.write(body); return
            return self.live_mjpeg(cam)
        return self.send_json({"error":"not found"},404)
    def serve_recording(self, cfg, camera_id, filename):
        if DEMO and camera_id=="demo":
            body = demo_recording_bytes()
            if not body: return self.send_json({"error":"demo clip unavailable (ffmpeg missing)"},404)
            return self._send_range(body, len(body), filename)
        f = recording_file(cfg, camera_id, filename)
        if not f: return self.send_json({"error":"recording not found"},404)
        with open(f,"rb") as fh: return self._send_range(fh, f.stat().st_size, filename)
    def _send_range(self, src, size, filename):
        rng = self.headers.get("Range","")
        m = re.match(r"bytes=(\d*)-(\d*)$", rng or "")
        start, end, code = 0, size-1, 200
        if m and (m.group(1) or m.group(2)):
            if m.group(1): start = int(m.group(1))
            if m.group(2): end = min(int(m.group(2)), size-1)
            if start > end or start >= size:
                self.send_response(416); self.send_header("Content-Range",f"bytes */{size}")
                self.send_header("Content-Length","0"); self.end_headers(); return
            code = 206
        length = end-start+1
        self.send_response(code)
        self.send_header("Content-Type","video/mp4")
        self.send_header("Accept-Ranges","bytes")
        self.send_header("Content-Length",str(length))
        if code==206: self.send_header("Content-Range",f"bytes {start}-{end}/{size}")
        if "download" in (urlparse(self.path).query or ""):
            self.send_header("Content-Disposition",f'attachment; filename="{filename}"')
        self.end_headers()
        try:
            if isinstance(src,(bytes,bytearray)):
                self.wfile.write(src[start:end+1]); return
            src.seek(start); left=length
            while left>0:
                chunk=src.read(min(262144,left))
                if not chunk: break
                self.wfile.write(chunk); left-=len(chunk)
        except (BrokenPipeError,ConnectionResetError): pass
    def live_mjpeg(self, cam):
        if cam.get("source_type")=="desktop_agent" and not DEMO:
            self.send_response(200)
            self.send_header("Content-Type","multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control","no-store, no-cache, must-revalidate")
            self.send_header("X-Accel-Buffering","no")
            self.send_header("Connection","keep-alive"); self.end_headers()
            try:
                last_ts=0
                for _ in range(1800):  # latest-frame only, no buffering
                    fr=DESKTOP_FRAMES.get(cam["id"],{})
                    if fr.get("jpeg") and fr.get("ts")!=last_ts:
                        last_ts=fr["ts"]
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                            +str(len(fr["jpeg"])).encode()+b"\r\n\r\n"+fr["jpeg"]+b"\r\n")
                        self.wfile.flush()
                    time.sleep(0.02)
            except (BrokenPipeError,ConnectionResetError): pass
            return
        if not DEMO:
            body,_=snapshot(cam,strict=True)
            if not body: return self.send_json({"error":"Preview unavailable — camera did not return a frame. Check camera-account username/password."},502)
        self.send_response(200)
        self.send_header("Content-Type","multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control","no-store"); self.end_headers()
        ffmpeg = shutil.which("ffmpeg")
        if DEMO or not ffmpeg:
            try:
                for _ in range(30):
                    body,_ = snapshot(cam)
                    self.wfile.write(b"--frame\r\nContent-Type: image/svg+xml\r\n\r\n"+body+b"\r\n")
                    time.sleep(1)
            except (BrokenPipeError,ConnectionResetError): pass
            return
        url = cam.get("sub_rtsp") or cam["main_rtsp"]
        if cam.get("username") and "@" not in url.split("://",1)[1].split("/",1)[0]:
            url = url.replace("rtsp://",f"rtsp://{quote(cam['username'],safe='')}:{quote(cam.get('password',''),safe='')}@",1)
        proc = subprocess.Popen([ffmpeg,"-hide_banner","-loglevel","error","-rtsp_transport","tcp",
            "-i",url,"-an","-vf","fps=5,scale=960:-2","-pix_fmt","yuvj420p","-c:v","mjpeg","-f","mpjpeg","-q:v","6","-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            while True:
                chunk = proc.stdout.read(65536)
                if not chunk: break
                self.wfile.write(chunk)
        except (BrokenPipeError,ConnectionResetError): pass
        finally: proc.terminate()
    def _agent_auth(self):
        token=""
        auth=self.headers.get("Authorization","")
        if auth.lower().startswith("bearer "): token=auth[7:].strip()
        if not token: token=(self.headers.get("X-Kirra-Token") or "").strip()
        return authenticate_agent(load_config(),token)
    def do_POST(self):
        path = urlparse(self.path).path
        try: length = int(self.headers.get("Content-Length",0))
        except ValueError: length=0
        if length>AGENT_FRAME_MAX+65536:
            return self.send_json({"ok":False,"error":"Request too large"},413)
        raw = self.rfile.read(length) if length>0 else b""
        if path=="/api/agent/pair":
            try: data=json.loads(raw or b"{}")
            except Exception: return self.send_json({"ok":False,"error":"JSON body required"},400)
            result,code=agent_pair(data,self.client_address[0],
                                   public_base(self.headers))
            return self.send_json(result,code)
        if path.startswith("/api/agent/"):
            rec=self._agent_auth()
            if not rec: return self.send_json({"ok":False,"error":"Invalid or revoked Desktop Agent token"},401)
            if path=="/api/agent/audio":
                device_id=(self.headers.get("X-Kirra-Device-Id") or "")
                try: seq=int(self.headers.get("X-Kirra-Audio-Seq") or 0)
                except ValueError: seq=0
                result,code=agent_ingest_audio(rec,device_id,raw,seq)
                return self.send_json(result,code)
            if path=="/api/agent/frame":
                device_id=(self.headers.get("X-Kirra-Device-Id") or
                           parse_qs(urlparse(self.path).query).get("device_id",[""])[0])
                try: _fts=float(self.headers.get("X-Kirra-Frame-Ts") or 0)
                except ValueError: _fts=0
                result,code=agent_ingest_frame(rec,device_id,raw,_fts,
                    self.headers.get("X-Kirra-Stream-Profile") or "")
                return self.send_json(result,code)
            try: data=json.loads(raw or b"{}")
            except Exception: return self.send_json({"ok":False,"error":"JSON body required"},400)
            fn={"/api/agent/register":agent_register,
                 "/api/agent/heartbeat":agent_heartbeat,
                 "/api/agent/state":agent_set_state}.get(path)
            if not fn: return self.send_json({"ok":False,"error":"not found"},404)
            result,code=fn(rec,data,self.client_address[0]) if fn in (agent_register,agent_heartbeat) else fn(rec,data)
            return self.send_json(result,code)
        if path == "/setup":
            cfg=load_config(); st=setup_state(cfg)
            if not st["needs_setup"] and not self.session():
                return self.send_html(login_page("Setup is already done — please sign in."),409)
            if not st["fresh"] and not self.session():
                return self.send_html(login_page(
                    "Sign in with KirraNAS or your Linux account first, then "
                    "open /setup to create a KirraNVR account."),401)
            form = {k:v[0] for k,v in parse_qs(raw.decode()).items()}
            r = create_own_admin(cfg, form.get("username",""),
                                 form.get("password",""), form.get("confirm",""))
            if not r["ok"]:
                return self.send_html(setup_page(r["error"]),400)
            token = secrets.token_urlsafe(24)
            SESSIONS[token] = {"username":r["username"],"role":"admin","source":"kirranvr-setup"}
            self.send_response(302); self.send_header("Location","/")
            self.send_header("Set-Cookie",f"kirranvr={token}; HttpOnly; Path=/; SameSite=Lax")
            self.send_header("Content-Length","0"); self.end_headers(); return
        if path == "/login":
            form = {k:v[0] for k,v in parse_qs(raw.decode()).items()}
            user, pw = canonical_username(form.get("username","")), form.get("password","")
            cfg = load_config()
            role = own_user_auth(cfg,user,pw)
            ok = (DEMO and user=="demo" and pw=="demo") or bool(role) or \
                 (not DEMO and not _find_own_user(cfg,user)[1]
                  and pam_auth(user,pw))
            if not ok:
                return self.send_html(login_page("Login failed — check username/password."),401)
            if not role:
                record_pam_user(cfg,user); save_config(cfg)
                mark_setup_done(cfg)  # Linux sign-in chosen
            token = secrets.token_urlsafe(24)
            SESSIONS[token] = {"username":user,"role":role or "admin",
                              "source":"kirranvr" if role else "linux"}
            self.send_response(302); self.send_header("Location","/")
            self.send_header("Set-Cookie",f"kirranvr={token}; HttpOnly; Path=/; SameSite=Lax")
            self.send_header("Content-Length","0"); self.end_headers(); return
        if not self.session(): return self.send_json({"error":"login required"},401)
        try: data = json.loads(raw or b"{}")
        except Exception: data = {k:v[0] for k,v in parse_qs(raw.decode()).items()}
        _need={ "/api/users":"admin","/api/discover":"admin","/api/test":"admin",
            "/api/cameras":"admin","/api/agent-tokens":"admin","/api/nvrs":"admin",
            "/api/cameras/refresh":"operator","/api/layout":"operator",
            "/api/ptz":"operator","/api/summary":"operator",
            "/api/record":"operator"}.get(path)
        if _need and not can(self.session(),_need):
            return self.send_json({"ok":False,"error":
                f"{_need.capitalize()} role required — you are signed in as "
                f"{session_role(self.session())} (viewer is read-only)."},403)
        if path == "/api/users": return self.send_json(user_action(data,self.session()))
        if path == "/api/discover":
            return self.send_json(discover(data.get("cidr") or None))
        if path == "/api/test":
            return self.send_json(test_stream(data.get("url",""),data.get("username",""),data.get("password",""),data.get("sub_rtsp",""),data.get("snapshot_url",""),data.get("name","Camera")))
        if path == "/api/cameras": return self.send_json(camera_action(data))
        if path == "/api/agent-tokens": return self.send_json(agent_token_action(data,self.session(),self.client_address[0],public_base(self.headers)))
        if path == "/api/nvrs": return self.send_json(nvr_action(data))
        if path == "/api/cameras/refresh": return self.send_json(refresh_cameras(data))
        if path == "/api/layout": return self.send_json(save_layout(data.get("order",[]),data.get("cols",2),data.get("rows",0)))
        if path == "/api/ptz": return self.send_json(ptz_action(data.get("id",""),data.get("direction","")))
        if path == "/api/summary": return self.send_json(start_day_summary(data))
        if path == "/api/alerts": return self.send_json(alerts_list())
        if path == "/api/record":
            cfg = load_config()
            cam = next((c for c in cfg["cameras"] if c["id"]==data.get("id")),None)
            if not cam: return self.send_json({"ok":False,"error":"camera not found"})
            if data.get("action")=="start":
                if not cam.get("enabled",True):
                    return self.send_json({"ok":False,"error":"Camera is disabled — enable it in Edit camera first"})
                return self.send_json(start_recording(cam,cfg,force=True))
            return self.send_json(stop_recording(cam["id"]))
        return self.send_json({"error":"not found"},404)

# ------------------------------------------- System tab + destinations
# Rasel 30 Dec 2026: System info/status/graphs/warnings; recording
# destination picker (local / network share / rclone remote) with test
# + switch preserving old recordings; rclone mount or sync with local
# cache fallback. rclone credentials stay in rclone's own config —
# KirraNVR only uses remote NAMES, never sees secrets.
_STARTED = time.time()
_SYS_HISTORY = []          # [{t,cpu,mem_pct,free_gb,rec_gb}]
_RCLONE_PROC = {"proc":None, "state":"off", "message":"", "last_sync":""}
_RCLONE_CACHE = {"t":0,"remotes":[]}
_FFMPEG_CACHE = {"t":0,"version":""}
_IPS_CACHE = {"t":0,"ips":[]}
_SYSTEM_CACHE = {"t":0,"data":None,"refreshing":False}
_SEGMENTS_CACHE = {"t":0,"key":"","data":[]}
_REMOTE_TYPES_CACHE = {"t":0,"data":{}}

def _mem_info():
    total = avail = 0
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"): total = int(line.split()[1])*1024
            if line.startswith("MemAvailable:"): avail = int(line.split()[1])*1024
    except Exception: pass
    return total, avail

def system_sample(cfg=None, st=None):
    cfg = cfg or load_config()
    try: load1 = os.getloadavg()[0]
    except Exception: load1 = 0.0
    cpus = os.cpu_count() or 1
    total, avail = _mem_info()
    st = st or storage_status(cfg)
    sample = {"t":int(time.time()), "cpu_pct":round(min(100,load1/cpus*100),1),
              "mem_pct":round((total-avail)/total*100,1) if total else 0,
              "free_gb":round(st["disk_free_bytes"]/1024**3,2),
              "rec_gb":round(st["recordings_bytes"]/1024**3,2)}
    if not _SYS_HISTORY or sample["t"]-_SYS_HISTORY[-1]["t"] >= 50:
        _SYS_HISTORY.append(sample); del _SYS_HISTORY[:-180]
    return sample

def rclone_cfg(cfg=None):
    cfg = cfg or load_config()
    raw = cfg.get("rclone") if isinstance(cfg.get("rclone"),dict) else {}
    return {"enabled":bool(raw.get("enabled")), "remote":str(raw.get("remote",""))[:80],
            "path":str(raw.get("path","kirranvr"))[:200],
            "mode":raw.get("mode") if raw.get("mode") in ("mount","sync") else "sync",
            "mountpoint":str(raw.get("mountpoint","/mnt/kirranvr-rclone"))[:200],
            "cache_dir":str(raw.get("cache_dir",""))[:200]}

# --- rclone remotes: type-specific connection details, test, share list ---
# Adapted from KirraBackup & Sync Cloud & Shares (same KirraSyncAU code,
# Rasel 30 Dec 2026: "use same code, adapt only NVR destination binding").
# Credentials live ONLY in rclone's own config file (0600, obscured);
# KirraNVR config/audit/API never carry secret values.
REMOTE_TYPES = {
 "smb":    [("host","Server IP/host",1),("user","Username",0),("pass","Password",0),("domain","Domain (optional)",0)],
 "sftp":   [("host","Server IP/host",1),("port","Port (22)",0),("user","Username",1),("pass","Password",0),("key_file","Key file path (optional)",0)],
 "webdav": [("url","URL https://…",1),("user","Username",0),("pass","Password",0),("vendor","Vendor (other/nextcloud/owncloud)",0)],
 "s3":     [("provider","Provider (AWS/Minio/…)",0),("access_key_id","Access key ID",1),("secret_access_key","Secret access key",1),("region","Region",0),("endpoint","Endpoint (optional)",0)],
 "b2":     [("account","Account ID / key ID",1),("key","Application key",1)],
 "drive":  [("client_id","Client ID (optional)",0),("client_secret","Client secret (optional)",0)],
 "onedrive":[("client_id","Client ID (optional)",0),("client_secret","Client secret (optional)",0)],
 "dropbox":[("client_id","Client ID (optional)",0),("client_secret","Client secret (optional)",0)],
 "box":    [("client_id","Client ID (optional)",0),("client_secret","Client secret (optional)",0)],
 "pcloud": [("client_id","Client ID (optional)",0),("client_secret","Client secret (optional)",0)],
}
OAUTH_TYPES = {"drive","onedrive","dropbox","box","pcloud"}
OBSCURE_KEYS = {"pass","secret_access_key","key","client_secret"}

def _rclone_run(args, timeout=25):
    exe = shutil.which("rclone")
    return subprocess.run([exe]+args, capture_output=True, text=True, timeout=timeout)

def _secure_rclone_config():
    """rclone config holds obscured credentials: keep it 0600."""
    exe = shutil.which("rclone")
    if not exe: return ""
    try:
        out = _rclone_run(["config","file"], timeout=10)
        lines = [l.strip() for l in (out.stdout or "").splitlines() if l.strip()]
        path = lines[-1] if lines else ""
        if path and Path(path).is_file():
            try: os.chmod(path, 0o600)
            except OSError: pass
        return path
    except Exception:
        return ""

def _rclone_remote_names():
    if not shutil.which("rclone"): return []
    try:
        out = _rclone_run(["listremotes"], timeout=10)
        return [x.rstrip(":") for x in out.stdout.splitlines() if x.strip()]
    except Exception:
        return []

def _remote_types():
    if time.time()-_REMOTE_TYPES_CACHE["t"]<60: return dict(_REMOTE_TYPES_CACHE["data"])
    if not shutil.which("rclone"): return {}
    try:
        out = _rclone_run(["config","dump"], timeout=2)
        dump = json.loads(out.stdout or "{}")
        data={k: (v or {}).get("type","") for k,v in dump.items()}
        _REMOTE_TYPES_CACHE.update(t=time.time(),data=data); return data
    except Exception:
        return dict(_REMOTE_TYPES_CACHE["data"])

def _remote_pairs(typ, details):
    spec = REMOTE_TYPES.get(typ)
    if spec is None: return None, f"Unknown remote type {typ}."
    details = details or {}; pairs = []
    for key, label, required in spec:
        val = str(details.get(key,"") or "").strip()
        if required and not val:
            return None, f"{typ.upper()} needs: {label}. Fill the connection details for the selected type, then Test connection."
        if val: pairs.append((key, val))
    if typ == "webdav" and not any(k=="vendor" for k,_ in pairs):
        pairs.append(("vendor","other"))
    if typ == "s3" and not any(k=="provider" for k,_ in pairs):
        pairs.append(("provider","AWS"))
    return pairs, ""

def _obscure(val):
    out = _rclone_run(["obscure", val], timeout=10)
    return out.stdout.strip() if out.returncode==0 and out.stdout.strip() else val

def _config_create(name, typ, pairs, update=False):
    args = []
    for k,v in pairs:
        args += [k, _obscure(v) if k in OBSCURE_KEYS else v]
    cmd = ["config","update" if update else "create",name] + ([] if update else [typ]) + args + ["--non-interactive"]
    out = _rclone_run(cmd, timeout=30)
    _secure_rclone_config()
    return out

def _list_remote(name):
    """Test a configured remote and list top-level shares/folders.
    For SMB the top level IS the share list."""
    if not shutil.which("rclone"): return False, "rclone not found on this host.", []
    try:
        out = _rclone_run(["lsjson", name+":", "--dirs-only", "--max-depth","1"], timeout=25)
    except Exception as e:
        return False, f"Remote {name}: did not answer — {e}", []
    if out.returncode != 0:
        err = (out.stderr or out.stdout or "").strip().splitlines()
        return False, f"🔴 Connection failed for {name}: — check host/username/password. " + (err[-1][:200] if err else ""), []
    try: items = json.loads(out.stdout or "[]")
    except Exception: items = []
    shares = [{"name":i["Name"],"path":f"{name}:{i['Name']}"} for i in items if i.get("IsDir")][:200]
    what = "share(s)" if _remote_types().get(name)=="smb" else "folder(s)"
    return True, f"🟢 Connected to {name}: — {len(shares)} {what} visible. Pick one with 📁 Browse to select a folder.", shares

def _test_remote_details(name, typ, details):
    """Test BEFORE saving via a throwaway temp remote, then delete it."""
    if not shutil.which("rclone"):
        return False, "rclone not found on this host — install rclone first.", []
    if typ in OAUTH_TYPES:
        return False, f"{typ} signs in in the browser (OAuth) — press ＋ Add remote for sign-in steps, then ↻ Refresh + 🔌 Test to list folders.", []
    pairs, err = _remote_pairs(typ, details)
    if err: return False, err, []
    if not pairs:
        if name and name in _rclone_remote_names(): return _list_remote(name)
        return False, "Enter the connection details for the selected type first, then Test connection.", []
    tmp = "kirra-test-" + secrets.token_hex(4)
    try:
        out = _config_create(tmp, typ, pairs)
        if out.returncode != 0:
            return False, "rclone rejected the details: " + (out.stderr or "").strip()[:200], []
        ok, msg, shares = _list_remote(tmp)
        shares = [{"name":sh["name"],"path":f"{name or tmp}:{sh['name']}"} for sh in shares]
        msg = msg.replace(tmp+":", (name or "remote")+":")
        if ok: msg += " Test only — press ＋ Add remote to save it."
        return ok, msg, shares
    finally:
        try: _rclone_run(["config","delete",tmp], timeout=15)
        except Exception: pass
        _secure_rclone_config()

def _saved_remotes(configured, types, remote_shares):
    remotes = [{"name":n,"type":types.get(n,""),"source":"rclone"} for n in configured]
    seen = {r["name"] for r in remotes}
    for sh in remote_shares or []:
        n = sh.get("remote")
        if n and n not in seen:
            seen.add(n)
            remotes.append({"name":n,"type":sh.get("type",""),"source":"remembered",
                            "shares":sum(1 for x in remote_shares if x.get("remote")==n)})
    return remotes

def _remember_remote_shares(cfg, name, typ, shares, ok=True):
    """Persist connected shares for the left panel (no secrets)."""
    if not name: return
    items = [{"remote":name,"type":typ or "","name":sh.get("name") or name,
              "path":sh.get("path") or f"{name}:",
              "status":"connected" if ok else "failed",
              "last_seen":time.strftime("%Y-%m-%d %H:%M:%S")}
             for sh in (shares or [])]
    if not items:
        items = [{"remote":name,"type":typ or "","name":name,"path":name+":",
                  "status":"connected" if ok else "failed",
                  "last_seen":time.strftime("%Y-%m-%d %H:%M:%S")}]
    kept = [x for x in cfg.get("remote_shares",[]) if x.get("remote") != name]
    cfg["remote_shares"] = kept + items
    save_config(cfg)

def _clean_remote_name(name):
    return re.sub(r"[^A-Za-z0-9_-]","",str(name or ""))[:80]

def rclone_remote_test_form(cfg, data):
    name = _clean_remote_name(data.get("name",""))
    typ = data.get("type",""); details = data.get("details") or {}
    if any(str(v).strip() for v in details.values()):
        ok, msg, shares = _test_remote_details(name, typ, details)
    elif name in _rclone_remote_names():
        ok, msg, shares = _list_remote(name)
    else:
        ok, msg, shares = _test_remote_details(name, typ, details)
    if ok and name in _rclone_remote_names():
        _remember_remote_shares(cfg, name, _remote_types().get(name, typ), shares)
    _RCLONE_CACHE["t"] = 0; _REMOTE_TYPES_CACHE["t"]=0
    return {"ok":ok,"message":msg,"shares":shares,"rclone":rclone_status(cfg)}

def rclone_remote_add(cfg, data):
    name = _clean_remote_name(data.get("name","")); typ = data.get("type","drive")
    details = data.get("details") or {}
    if not name:
        return {"ok":False,"shares":[],"message":"Enter a remote name e.g. ip3 or gdrive.","rclone":rclone_status(cfg)}
    if typ not in REMOTE_TYPES:
        return {"ok":False,"shares":[],"message":f"Unknown remote type {typ}.","rclone":rclone_status(cfg)}
    if not shutil.which("rclone"):
        return {"ok":False,"shares":[],"message":"rclone not found on this host — install rclone first, then add the remote.","rclone":rclone_status(cfg)}
    existing = _remote_types()
    has_details = any(str(v).strip() for v in details.values())
    if name in existing and not has_details:
        ok, msg, shares = _list_remote(name)
        _remember_remote_shares(cfg, name, existing.get(name) or typ, shares, ok)
        _RCLONE_CACHE["t"] = 0; _REMOTE_TYPES_CACHE["t"]=0
        return {"ok":ok,"shares":shares,"rclone":rclone_status(cfg),
                "message":f"Remote {name}: ({existing.get(name) or typ}) already configured — visible in the left panel. " + msg}
    if typ in OAUTH_TYPES and not has_details:
        return {"ok":False,"shares":[],"rclone":rclone_status(cfg),
                "message":f"{typ} needs browser sign-in (OAuth), which a headless NVR cannot do for you. On the KirraNVR host run: rclone config create {name} {typ} — finish sign-in, then press ↻ Refresh remotes and 🔌 Test; its folders will list here with 📁 Browse."}
    pairs, err = _remote_pairs(typ, details)
    if err:
        return {"ok":False,"shares":[],"message":err,"rclone":rclone_status(cfg)}
    if name in existing and existing.get(name) and existing[name] != typ:
        try: _rclone_run(["config","delete",name], timeout=15)
        except Exception: pass
        existing.pop(name, None)
    out = _config_create(name, typ, pairs, update=name in existing)
    if out.returncode != 0:
        return {"ok":False,"shares":[],"rclone":rclone_status(cfg),
                "message":"rclone could not save the remote: " + (out.stderr or "").strip()[:200]}
    ok, msg, shares = _list_remote(name)
    _remember_remote_shares(cfg, name, typ, shares, ok)
    audit_log(cfg, "rclone_remote_" + ("update" if name in existing else "add"),
              {"remote":name,"type":typ})  # details/secrets never logged
    save_config(cfg); _RCLONE_CACHE["t"] = 0; _REMOTE_TYPES_CACHE["t"]=0
    return {"ok":ok,"shares":shares,"rclone":rclone_status(cfg),
            "message":(f"🟢 Remote {name}: saved. " if ok else f"Remote {name}: saved but test failed. ") + msg}

def rclone_remote_delete(cfg, name):
    name = _clean_remote_name(name)
    if not name:
        return {"ok":False,"message":"Pick a remote to delete.","rclone":rclone_status(cfg)}
    if shutil.which("rclone") and name in _rclone_remote_names():
        try: _rclone_run(["config","delete",name], timeout=15)
        except Exception: pass
        _secure_rclone_config()
    cfg["remote_shares"] = [x for x in cfg.get("remote_shares",[]) if x.get("remote") != name]
    rc = rclone_cfg(cfg)
    if rc["remote"] == name:
        _rclone_stop()
        cfg["rclone"] = {**rc,"enabled":False,"remote":""}
    audit_log(cfg,"rclone_remote_delete",{"remote":name}); save_config(cfg)
    _RCLONE_CACHE["t"] = 0; _REMOTE_TYPES_CACHE["t"]=0
    return {"ok":True,"rclone":rclone_status(cfg),
            "message":f"Remote {name}: deleted. No files were deleted."}

def rclone_remote_browse(cfg, path):
    path = str(path or "").strip()
    m = re.match(r"^([A-Za-z0-9_-]+):(.*)$", path)
    if not m or m.group(1) not in _rclone_remote_names():
        return {"ok":False,"error":"Pick a saved remote first (left panel 📁 Browse)."}
    name, rest = m.group(1), m.group(2).strip("/")
    full = f"{name}:{rest}" if rest else f"{name}:"
    try:
        out = _rclone_run(["lsjson", full, "--dirs-only", "--max-depth","1"], timeout=25)
    except Exception as e:
        return {"ok":False,"error":f"rclone browse failed: {e}"}
    if out.returncode != 0:
        return {"ok":False,"error":"rclone could not list " + full + ": " + ((out.stderr or "").strip()[:200] or "check the remote sign-in")}
    try: items = json.loads(out.stdout or "[]")
    except Exception: items = []
    base = full if full.endswith(":") else full + "/"
    entries = [{"name":i["Name"],"path":base+i["Name"]} for i in items if i.get("IsDir")][:500]
    parent = f"{name}:" + rest.rsplit("/",1)[0] if "/" in rest else (f"{name}:" if rest else "")
    return {"ok":True,"path":full,"parent":parent,"entries":entries}

def rclone_use_destination(cfg, data):
    """NVR destination binding for a browsed remote folder: sync mode
    records locally (cache fallback) and copies to remote:path; mount
    mode mounts it and switches the recording destination there."""
    remote = _clean_remote_name(data.get("remote",""))
    folder = str(data.get("path","") or "").strip("/")
    return rclone_connect(cfg, {"enabled":"1","remote":remote,
        "path":folder or "kirranvr","mode":data.get("mode","sync"),
        "mountpoint":data.get("mountpoint","/mnt/kirranvr-rclone")})


def rclone_status(cfg=None):
    cfg = cfg or load_config(); rc = rclone_cfg(cfg)
    exe = shutil.which("rclone")
    remotes = list(_RCLONE_CACHE["remotes"])
    if exe and time.time()-_RCLONE_CACHE["t"] > 60:
        try:
            out = subprocess.run([exe,"listremotes"],capture_output=True,
                                 text=True,timeout=2)
            remotes = [r.rstrip(":") for r in out.stdout.splitlines() if r.strip()]
            _RCLONE_CACHE.update(t=time.time(),remotes=remotes)
        except Exception: _RCLONE_CACHE["t"]=time.time()
    proc = _RCLONE_PROC.get("proc")
    mounted = bool(proc and proc.poll() is None)
    detailed = _saved_remotes(remotes, _remote_types() if exe else {},
                              cfg.get("remote_shares",[]))
    return {"installed":bool(exe), "remotes":detailed, "remote_names":remotes,
            "remote_shares":cfg.get("remote_shares",[]), "config":rc,
            "state":"mounted" if mounted else _RCLONE_PROC.get("state","off"),
            "message":_RCLONE_PROC.get("message",""),
            "last_sync":_RCLONE_PROC.get("last_sync",""),
            "install_hint":"" if exe else
              "rclone is not installed on this host. Install it (apt install rclone / rclone.org), then add your cloud/share in Settings → Recording → Cloud remotes. Credentials stay in rclone config (0600)."}

def rclone_test(cfg=None, remote="", path=""):
    cfg = cfg or load_config(); rc = rclone_cfg(cfg)
    remote = (remote or rc["remote"]).strip().rstrip(":")
    path = (path if path != "" else rc["path"]).strip("/")
    exe = shutil.which("rclone")
    if not exe: return {"ok":False,"error":"rclone is not installed on this host — see install hint."}
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", remote or ""):
        return {"ok":False,"error":"Pick an rclone remote first (run `rclone config` on the host to create one)."}
    t0 = time.time()
    try:
        out = subprocess.run([exe,"lsd",f"{remote}:{path}","--max-depth","1"],
                             capture_output=True,text=True,timeout=30)
    except subprocess.TimeoutExpired:
        return {"ok":False,"error":f"rclone remote {remote}: timed out — check network/credentials in `rclone config`."}
    if out.returncode != 0:
        return {"ok":False,"error":f"Cannot reach {remote}:{path} — {(out.stderr or out.stdout).strip()[:200]}",
                "message":f"🔴 Cannot reach {remote}:{path} — check host/username/password.","shares":[]}
    ok, msg, shares = _list_remote(remote)
    if ok: _remember_remote_shares(cfg, remote, _remote_types().get(remote,""), shares)
    return {"ok":True,"message":f"✅ rclone {remote}:{path} reachable in {time.time()-t0:.1f}s. " + msg,
            "shares":shares,"rclone":rclone_status(cfg),
            "folders":len([l for l in out.stdout.splitlines() if l.strip()])}

def rclone_connect(cfg, data):
    """Save rclone settings and start mount or sync. Local recordings
    are the cache: if the remote is down, recording continues locally
    and sync retries — nothing is lost."""
    rc = {"enabled":data.get("enabled") not in (False,"0",0,"off"),
          "remote":str(data.get("remote","")).strip().rstrip(":")[:80],
          "path":str(data.get("path","kirranvr")).strip("/")[:200],
          "mode":data.get("mode") if data.get("mode") in ("mount","sync") else "sync",
          "mountpoint":str(data.get("mountpoint","/mnt/kirranvr-rclone"))[:200],
          "cache_dir":str(data.get("cache_dir","")).strip()[:200]}
    cfg["rclone"] = rc; save_config(cfg)
    audit_log(cfg,"rclone_connect",{"remote":rc["remote"],"mode":rc["mode"],
                                    "enabled":rc["enabled"]}); save_config(cfg)
    if not rc["enabled"]:
        _rclone_stop(); return {"ok":True,"message":"rclone disconnected. Recordings stay on the local destination.",
                                "rclone":rclone_status(cfg)}
    test = rclone_test(cfg, rc["remote"], rc["path"])
    if not test["ok"]:
        _RCLONE_PROC.update(state="error",message=test["error"])
        return {"ok":False,"error":test["error"]+" Settings saved — recording continues to the local cache and will sync when the remote is back.",
                "rclone":rclone_status(cfg)}
    if rc["mode"] == "mount":
        r = _rclone_mount(cfg, rc)
        if r.get("ok"):
            sw = destination_switch(cfg, rc["mountpoint"])
            if sw.get("ok"): r["message"] += " " + sw["message"]
            else: r["message"] += " ⚠️ Mounted, but destination switch failed: " + sw.get("error","")
        return {**r, "rclone":rclone_status(cfg)}
    r = rclone_sync_now(cfg)
    return {"ok":True,"message":"✅ rclone sync connected. "+r["message"],
            "rclone":rclone_status(cfg)}

def _rclone_stop():
    proc = _RCLONE_PROC.get("proc")
    if proc and proc.poll() is None: proc.terminate()
    _RCLONE_PROC.update(proc=None,state="off",message="")

def _rclone_mount(cfg, rc):
    exe = shutil.which("rclone"); mp = Path(rc["mountpoint"])
    cache = rc["cache_dir"] or str(Path(cfg.get("storage_path","/srv/kirranvr"))/".rclone-cache")
    try: mp.mkdir(parents=True,exist_ok=True); Path(cache).mkdir(parents=True,exist_ok=True)
    except OSError as ex:
        return {"ok":False,"error":f"Cannot create mountpoint/cache: {ex}"}
    _rclone_stop()
    proc = subprocess.Popen([exe,"mount",f"{rc['remote']}:{rc['path']}",str(mp),
        "--vfs-cache-mode","full","--cache-dir",cache,"--dir-cache-time","10s"],
        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    _RCLONE_PROC.update(proc=proc,state="mounted",
        message=f"Mounted {rc['remote']}:{rc['path']} at {mp} (local cache {cache}).")
    return {"ok":True,"message":"✅ "+_RCLONE_PROC["message"]+
            " Pick that mountpoint as the recording destination to record straight to it."}

def rclone_sync_now(cfg=None):
    cfg = cfg or load_config(); rc = rclone_cfg(cfg)
    if not rc["enabled"] or rc["mode"] != "sync":
        return {"ok":True,"message":"rclone sync off."}
    exe = shutil.which("rclone")
    if not exe:
        _RCLONE_PROC.update(state="error",message="rclone not installed — recordings safe in local cache.")
        return {"ok":False,"message":_RCLONE_PROC["message"]}
    src = cfg.get("storage_path","/srv/kirranvr")
    def run():
        try:
            out = subprocess.run([exe,"copy",src,f"{rc['remote']}:{rc['path']}",
                                  "--exclude",".rclone-cache/**","--exclude",".summaries/**"],
                                 capture_output=True,text=True,timeout=3600)
            if out.returncode == 0:
                _RCLONE_PROC.update(state="synced",message="Recordings synced to rclone remote.",
                    last_sync=time.strftime("%Y-%m-%d %H:%M:%S"))
            else:
                _RCLONE_PROC.update(state="error",
                    message="rclone sync failed — recordings safe in local cache, will retry. "+
                            (out.stderr or "")[:160])
        except Exception as ex:
            _RCLONE_PROC.update(state="error",
                message=f"rclone sync error ({ex}) — recordings safe in local cache, will retry.")
    threading.Thread(target=run,daemon=True).start()
    _RCLONE_PROC.update(state="syncing",message="Syncing recordings to rclone remote…")
    return {"ok":True,"message":"Sync started in background; local cache keeps recording either way."}

def destination_test(path):
    """Test a recording destination folder (local, mounted SMB/NFS
    share, or rclone mountpoint): exists/creatable, writable, free."""
    path = (path or "").strip()
    if not path: return {"ok":False,"error":"Enter or pick a destination folder first."}
    if path.startswith("//") or path.startswith("\\\\"):
        return {"ok":False,"error":"That is a network share address — mount it first (KirraNAS Shares / fstab to /mnt/…), then pick the mounted folder here. Or use rclone below."}
    p = Path(path); t0 = time.time()
    try:
        p.mkdir(parents=True,exist_ok=True)
        probe = p/".kirranvr-write-test"
        probe.write_bytes(b"kirranvr"); probe.unlink()
        du = shutil.disk_usage(p)
    except OSError as ex:
        return {"ok":False,"error":f"Cannot write to {path}: {ex.strerror or ex}. Check the share is mounted and permissions allow this user."}
    return {"ok":True,"path":str(p),"free_bytes":du.free,"total_bytes":du.total,
            "message":f"✅ {path} writable, {du.free/1024**3:.1f} GB free, test took {(time.time()-t0)*1000:.0f} ms."}

def destination_switch(cfg, path):
    """Switch recording destination. Old recordings are preserved in
    place and stay playable (previous paths are searched too);
    recorders restart onto the new folder."""
    test = destination_test(path)
    if not test["ok"]: return test
    old = cfg.get("storage_path","/srv/kirranvr")
    new = test["path"]
    if new == old: return {"ok":True,"message":f"Already recording to {new}.","storage":storage_status(cfg)}
    prev = cfg.get("previous_storage_paths") or []
    if old not in prev: prev.append(old)
    cfg["previous_storage_paths"] = prev[-5:]
    cfg["storage_path"] = new
    audit_log(cfg,"destination_switch",{"from":old,"to":new}); save_config(cfg)
    restarted = 0
    for cam in cfg["cameras"]:
        if cam["id"] in RECORDERS and RECORDERS[cam["id"]].poll() is None:
            stop_recording(cam["id"]); start_recording(cam,cfg,force=True); restarted += 1
    return {"ok":True,"storage":storage_status(cfg),
            "message":f"✅ Recording destination switched to {new}. {restarted} recorder(s) restarted. Old recordings preserved at {old} and still playable."}

def _system_info_uncached(cfg=None):
    cfg = cfg or load_config()
    st = storage_status(cfg); sample = system_sample(cfg, st)
    total, avail = _mem_info()
    ffmpeg = shutil.which("ffmpeg"); ffver = ""
    if ffmpeg:
        ffver = _FFMPEG_CACHE["version"]
        if time.time()-_FFMPEG_CACHE["t"] > 300:
            try:
                out = subprocess.run([ffmpeg,"-version"],capture_output=True,text=True,timeout=2)
                ffver = (out.stdout.splitlines() or [""])[0][:80]
            except Exception: ffver = "installed"
            _FFMPEG_CACHE.update(t=time.time(),version=ffver)
    cams = cfg.get("cameras",[])
    recording = [c for c in cams if c["id"] in RECORDERS and RECORDERS[c["id"]].poll() is None]
    errors = [{"camera":c["name"],"error":REC_HEALTH.get(c["id"],{}).get("last_error","")}
              for c in cams if REC_HEALTH.get(c["id"],{}).get("state")=="error"]
    warnings = []
    if st["level"] != "green": warnings.append(st["message"])
    if not ffmpeg: warnings.append("⚠️ ffmpeg not installed — recording/streaming unavailable.")
    for e in errors: warnings.append(f"⚠️ {e['camera']}: {e['error']}")
    rc = rclone_status(cfg)
    if rc["config"]["enabled"] and rc["state"] == "error":
        warnings.append("⚠️ rclone: "+rc["message"])
    dest_path = Path(cfg.get("storage_path","/srv/kirranvr"))
    if not DEMO and not dest_path.is_dir():
        warnings.append("⚠️ Recording destination folder does not exist yet: "+str(dest_path)+" — use Settings → Test/Switch to create/check it.")
    ips = list(_IPS_CACHE["ips"])
    if time.time()-_IPS_CACHE["t"] > 300:
        _IPS_CACHE["t"]=time.time()
        try:
            ips = sorted({i[4][0] for i in socket.getaddrinfo(socket.gethostname(),None)
                          if ":" not in i[4][0]})
            _IPS_CACHE["ips"]=ips
        except Exception: pass
    return {"version":VERSION,"build":BUILD,"deployment":deployment_mode(cfg),"hostname":socket.gethostname(),
            "platform":sys.platform,"python":sys.version.split()[0],
            "uptime_s":int(time.time()-_STARTED),"cpus":os.cpu_count() or 1,
            "load1":round(os.getloadavg()[0],2) if hasattr(os,"getloadavg") else 0,
            "mem_total_bytes":total,"mem_available_bytes":avail,
            "sample":sample,"history":list(_SYS_HISTORY),
            "storage":st,"destination":cfg.get("storage_path","/srv/kirranvr"),
            "previous_destinations":cfg.get("previous_storage_paths") or [],
            "cameras":len(cams),"recording":len(recording),
            "recorder_errors":errors,"ffmpeg":ffver or ("installed" if ffmpeg else ""),
            "ips":ips,"rclone":rc,"warnings":warnings,
            "alerts":alerts_list(cfg)[-10:]}

def system_info(cfg=None, force=False):
    """Instant: serve 45s cache; stale data returns immediately while a
    background thread refreshes (no rclone/du/share scan on request)."""
    now=time.time(); data=_SYSTEM_CACHE["data"]
    if data is not None and not force:
        if now-_SYSTEM_CACHE["t"]>=45 and not _SYSTEM_CACHE["refreshing"]:
            _SYSTEM_CACHE["refreshing"]=True
            def _refresh():
                try:
                    fresh=_system_info_uncached(cfg)
                    _SYSTEM_CACHE.update(t=time.time(),data=fresh)
                except Exception: pass
                finally: _SYSTEM_CACHE["refreshing"]=False
            threading.Thread(target=_refresh,daemon=True).start()
        return {**data,"cached":True,"updated_at":_SYSTEM_CACHE["t"],
                "updating":bool(_SYSTEM_CACHE["refreshing"])}
    fresh=_system_info_uncached(cfg)
    _SYSTEM_CACHE.update(t=time.time(),data=fresh,refreshing=False)
    return {**fresh,"cached":False,"updated_at":_SYSTEM_CACHE["t"],"updating":False}

BROWSE_ROOTS=("/srv","/mnt","/home")
def browse_dirs(path=""):
    """Folder picker for Record-to: list sub-folders under pools/mounts/
    homes only (the bundle mounts those). Never outside the roots."""
    roots=[r for r in BROWSE_ROOTS if Path(r).is_dir()]
    if DEMO: roots=["/srv","/mnt","/home"]
    if not path:
        return {"ok":True,"path":"","parent":"","dirs":roots,
                "message":"Pools (/srv), mounts & shares (/mnt), home folders (/home)"}
    p=Path(path)
    try: rp=p.resolve()
    except Exception: return {"ok":False,"error":"Bad folder path"}
    if not any(str(rp)==r or str(rp).startswith(r+"/") for r in BROWSE_ROOTS):
        return {"ok":False,"error":"Pick a folder under /srv (pools), /mnt (mounts) or /home"}
    if not DEMO and not rp.is_dir():
        return {"ok":False,"error":f"{path} is not a folder on this NAS"}
    dirs=[]
    if not DEMO:
        try:
            dirs=sorted(str(x) for x in rp.iterdir()
                        if x.is_dir() and not x.name.startswith("."))
        except OSError as ex:
            return {"ok":False,"error":f"Cannot read {path}: {ex.strerror or ex}"}
    parent=str(rp.parent)
    if not any(parent==r or parent.startswith(r+"/") for r in BROWSE_ROOTS):
        parent=""
    return {"ok":True,"path":str(rp),"parent":parent,"dirs":dirs}

def recorder_quality_changed(cam):
    """True when a running recorder's quality no longer matches config —
    e.g. quality was changed in the KirraNAS module, which syncs the
    bundle config file; the scheduler then restarts that camera."""
    h=REC_HEALTH.get(cam["id"],{})
    return bool(h.get("quality")) and h["quality"]!=record_quality(cam)

_AUTO_REFRESH = {}
def _auto_recover(cam):
    try:
        r = refresh_camera(cam["id"])
        if r.get("moved_from"):
            print(f"KirraNVR: {cam['name']} recovered at {r['ip']} (was {r['moved_from']})")
    except Exception:
        pass

def _auto_recover_nvr(device):
    try:
        r = refresh_nvr(device["id"])
        if r.get("moved_from"):
            print(f"KirraNVR: {device['name']} recovered at {r['host']} (was {r['moved_from']})")
    except Exception:
        pass

_IDENTITY_LEARN = {}
def _learn_identity(cam):
    """Learn serial/MAC/UUID while the camera is reachable, so a later
    DHCP move can be recognised automatically. Cameras added before
    identity existed (or when ONVIF was off) otherwise have nothing
    strong to match against."""
    try:
        ip = camera_ip(cam)
        if not ip: return
        ident = fetch_identity(ip, cam.get("username",""), cam.get("password",""))
        if not (ident.get("serial") or ident.get("mac") or ident.get("model")):
            return
        cfg = load_config()
        cur = next((c for c in cfg["cameras"] if c["id"] == cam["id"]), None)
        if not cur or camera_ip(cur) != ip: return  # moved meanwhile
        merged = dict(cur.get("identity") or {})
        changed = False
        for k, v in ident.items():
            if v and merged.get(k) != v:
                # Never overwrite a stored strong identity with a
                # different one — that would be a different camera.
                if k in ("serial","mac","onvif_uuid") and merged.get(k):
                    continue
                merged[k] = v; changed = True
        if changed:
            cur["identity"] = merged; save_config(cfg)
    except Exception:
        pass

_AUTO_PROBE = {}
def _auto_probe(cam):
    """View-only cameras have no failing recorder to trigger recovery,
    so probe them occasionally; if lost and a strong identity is
    stored, run the same scan-and-reconnect as a manual Refresh."""
    try:
        probe = probe_camera(cam)
        stored = cam.get("identity") or {}
        found = probe["identity"] or {}
        impostor = bool(probe["online"] and any(
            stored.get(k) and found.get(k)
            and str(stored[k]).lower() != str(found[k]).lower()
            for k in ("serial","mac","onvif_uuid")))
        if probe["online"] and not impostor:
            _learn_identity(cam); return
        if any(stored.get(k) for k in ("serial","mac","onvif_uuid")):
            _auto_recover(cam)
    except Exception:
        pass

def scheduler_loop():
    while True:
        try:
            cfg = load_config()
            for cam in cfg["cameras"]:
                running = cam["id"] in RECORDERS and RECORDERS[cam["id"]].poll() is None
                if running and should_record(cam) and recorder_quality_changed(cam) and not DEMO:
                    stop_recording(cam["id"]); start_recording(cam,cfg,force=True)
                elif should_record(cam) and not running and not DEMO:
                    start_recording(cam,cfg)
                elif not should_record(cam) and running:
                    stop_recording(cam["id"])
                # Lost camera (recorder failing): scan for its identity
                # at a new IP at most every 10 minutes, in its own thread.
                if (not DEMO and not cam.get("source_nvr")
                        and cam.get("source_type")!="desktop_agent"
                        and cam.get("enabled", True) and should_record(cam)
                        and record_health(cam).get("state") == "error"
                        and time.time() - _AUTO_REFRESH.get(cam["id"], 0) > 600):
                    _AUTO_REFRESH[cam["id"]] = time.time()
                    threading.Thread(target=_auto_recover, args=(dict(cam),),
                                     daemon=True).start()
                # Learn identity while reachable (hourly until a serial
                # or UUID is stored; MAC alone only matches on-subnet).
                if (not DEMO and not cam.get("source_nvr")
                        and cam.get("source_type")!="desktop_agent"
                        and cam.get("enabled", True)
                        and not ((cam.get("identity") or {}).get("serial")
                                 or (cam.get("identity") or {}).get("onvif_uuid"))
                        and time.time() - _IDENTITY_LEARN.get(cam["id"], 0) > 3600):
                    _IDENTITY_LEARN[cam["id"]] = time.time()
                    threading.Thread(target=_learn_identity, args=(dict(cam),),
                                     daemon=True).start()
                # View-only camera: probe every 10 minutes so a DHCP
                # move is still found and reconnected automatically.
                if (not DEMO and not cam.get("source_nvr")
                        and cam.get("source_type")!="desktop_agent"
                        and cam.get("enabled", True) and not should_record(cam)
                        and time.time() - _AUTO_PROBE.get(cam["id"], 0) > 600):
                    _AUTO_PROBE[cam["id"]] = time.time()
                    threading.Thread(target=_auto_probe, args=(dict(cam),),
                                     daemon=True).start()
            # Other-brand NVR whose channels are failing: same DHCP
            # scan-and-reconnect for the whole box, every 10 minutes.
            if not DEMO:
                for device in cfg.get("nvrs", []):
                    chans = [c for c in cfg["cameras"]
                             if c.get("source_nvr") == device["id"]
                             and should_record(c)]
                    if (chans and all(record_health(c).get("state") == "error"
                                      for c in chans)
                            and time.time() - _AUTO_REFRESH.get(device["id"], 0) > 600):
                        _AUTO_REFRESH[device["id"]] = time.time()
                        threading.Thread(target=_auto_recover_nvr,
                                         args=(dict(device),),
                                         daemon=True).start()
            apply_retention(cfg); cleanup_empty_recordings(cfg); apply_storage_guard(cfg)
            system_sample(cfg)
            if int(time.time()) % 3600 < 60: rclone_sync_now(cfg)
        except Exception:
            pass
        time.sleep(60)

def main():
    global DEMO
    ap = argparse.ArgumentParser(description="KirraNVR")
    ap.add_argument("--port",type=int,default=8770); ap.add_argument("--demo",action="store_true")
    ap.add_argument("--host",default="0.0.0.0")
    args = ap.parse_args(); DEMO = args.demo
    if DEMO:
        cfg = load_config()
        if not cfg["cameras"]:
            for d in DEMO_DEVICES[:2]:
                s = suggest(d)[0]
                cam,_ = validate_camera({"name":s["name_suggestion"],"brand":s["brand"],
                    "ip":s["ip"],"main_rtsp":s["main_rtsp"],"sub_rtsp":s["sub_rtsp"],"snapshot_url":s["snapshot_url"]})
                cfg["cameras"].append(cam)
            globals()["_DEMO_CFG"] = cfg
    threading.Thread(target=scheduler_loop,daemon=True).start()
    print(f"KirraNVR {VERSION} on http://{args.host}:{args.port}/ {'DEMO demo/demo' if DEMO else ''}")
    ThreadingHTTPServer((args.host,args.port),Handler).serve_forever()

if __name__ == "__main__":
    main()
