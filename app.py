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
import argparse, base64, hashlib, html, ipaddress, json, os, re, secrets
import shutil, socket, ssl, subprocess, sys, threading, time, urllib.request, urllib.error
from urllib.parse import urlencode
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs, quote, unquote

ROOT = Path(os.environ.get("KIRRANVR_HOME", Path(__file__).resolve().parent))
CONFIG_PATH = ROOT / "config.json"
DEMO = False
VERSION = "0.2.0"
SESSIONS = {}
RECORDERS = {}          # cam_id -> subprocess.Popen
PREVIEWS = {}           # token -> {cam, exp} ephemeral add-camera test preview (creds server-side only)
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
    return re.sub(r"(rtsp://[^:/@]+):[^@]*@", r"\1:•••@", url or "")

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
    name = ""
    for s in scopes:
        if "/name/" in s: name = unquote(s.rsplit("/name/",1)[1]).replace("_"," ")
        if "hardware/" in s and not name:
            name = unquote(s.rsplit("hardware/",1)[1]).replace("_"," ")
    return {"ip": ip, "source": "onvif", "ports": [80,554], "name": name,
            "onvif": {"xaddrs": xaddrs, "scopes": scopes}}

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
    for d in devices:
        d["suggestions"] = suggest(d)
    return {"ok":True,"cidr":", ".join(cidrs),"cidrs":cidrs,"devices":devices,
            "message":f"Scanned {', '.join(cidrs)} — found {len(devices)} possible camera(s). Pick a suggestion to add in one click."}

# ---------------------------------------------------------------- config
_DEMO_CFG = None
def load_config():
    if DEMO and _DEMO_CFG is not None:
        return json.loads(json.dumps(_DEMO_CFG))
    if CONFIG_PATH.exists():
        try: return json.loads(CONFIG_PATH.read_text())
        except Exception: pass
    return {"cameras":[], "storage_path":"/srv/kirranvr", "retention_days":14,
            "alerts":{"webhook":"","email":"","on_motion":True,"on_offline":True},
            "oidc":{"issuer":os.environ.get("KIRRANVR_OIDC_ISSUER",""),
                    "client_id":os.environ.get("KIRRANVR_OIDC_CLIENT_ID","kirranas-kirranvr"),
                    "client_secret":os.environ.get("KIRRANVR_OIDC_CLIENT_SECRET",""),
                    "ca_file":os.environ.get("KIRRANVR_OIDC_CA_FILE","")}}

def save_config(cfg):
    if DEMO:
        globals()["_DEMO_CFG"] = cfg; return
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2))
    try: os.chmod(CONFIG_PATH, 0o600)
    except OSError: pass

def public_camera(cam):
    c = dict(cam); c.pop("password", None)
    c["main_rtsp_masked"] = mask_url(cam.get("main_rtsp",""))
    c["recording"] = cam["id"] in RECORDERS and RECORDERS[cam["id"]].poll() is None
    return c

def validate_camera(data):
    name = (data.get("name") or "").strip()
    main = (data.get("main_rtsp") or "").strip()
    if not name: return None, "Camera name is required"
    if not main.startswith(("rtsp://","rtsps://")):
        return None, "Main stream must be an rtsp:// URL (use Discover for suggestions)"
    mode = data.get("record_mode","always")
    if mode not in ("always","schedule","motion","off"): mode = "always"
    try: retention = max(1, min(365, int(data.get("retention_days",14))))
    except (TypeError,ValueError): retention = 14
    hours = data.get("schedule_hours") or list(range(24))
    if isinstance(hours, str):
        hours = [int(h) for h in re.findall(r"\d+", hours) if 0 <= int(h) <= 23]
    cam = {"id": data.get("id") or secrets.token_hex(4), "name": name,
           "brand": data.get("brand","Generic RTSP"), "ip": data.get("ip",""),
           "username": data.get("username",""), "password": data.get("password",""),
           "main_rtsp": main, "sub_rtsp": (data.get("sub_rtsp") or "").strip(),
           "snapshot_url": (data.get("snapshot_url") or "").strip(),
           "record_mode": mode, "retention_days": retention,
           "schedule_hours": sorted(set(hours)) or list(range(24)),
           "detect": {"motion": bool(data.get("detect_motion", True)),
                      "person": bool(data.get("detect_person", False)),
                      "vehicle": bool(data.get("detect_vehicle", False)),
                      "zones": data.get("zones",[])},
           "enabled": data.get("enabled", True)}
    return cam, None

def camera_action(data):
    cfg = load_config(); act = data.get("action","")
    if act == "add":
        cam, err = validate_camera(data)
        if err: return {"ok":False,"error":err}
        if any(c["main_rtsp"]==cam["main_rtsp"] for c in cfg["cameras"]):
            return {"ok":False,"error":"That stream is already added"}
        cfg["cameras"].append(cam); save_config(cfg)
        return {"ok":True,"message":f"📷 {cam['name']} added","camera":public_camera(cam)}
    if act == "update":
        for i,c in enumerate(cfg["cameras"]):
            if c["id"]==data.get("id"):
                merged = {**c, **{k:v for k,v in data.items() if v not in ("",None)}}
                cam, err = validate_camera(merged)
                if err: return {"ok":False,"error":err}
                cfg["cameras"][i]=cam; save_config(cfg)
                return {"ok":True,"message":"Saved","camera":public_camera(cam)}
        return {"ok":False,"error":"Camera not found"}
    if act == "delete":
        cfg["cameras"]=[c for c in cfg["cameras"] if c["id"]!=data.get("id")]
        stop_recording(data.get("id","")); save_config(cfg)
        return {"ok":True,"message":"Camera removed (recordings kept)"}
    if act == "settings":
        if data.get("storage_path"): cfg["storage_path"]=data["storage_path"].strip()
        try: cfg["retention_days"]=max(1,min(365,int(data.get("retention_days",14))))
        except (TypeError,ValueError): pass
        cfg["alerts"].update({k:data[k] for k in ("webhook","email") if k in data})
        save_config(cfg); return {"ok":True,"message":"Settings saved"}
    return {"ok":False,"error":"Unknown action"}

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
def save_layout(order, cols=2):
    cfg=load_config(); ids=[c["id"] for c in cfg["cameras"]]
    order=[i for i in order if i in ids]+[i for i in ids if i not in order]
    cfg["layout"]={"order":order,"cols":max(1,min(4,int(cols)))}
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
        if m: out.append({"camera":r["camera"],"hour":int(m.group(1))+int(m.group(2))/60,"file":r["file"]})
    return out

# ---------------------------------------------------------------- recording
def should_record(cam, when=None):
    if not cam.get("enabled",True) or cam.get("record_mode")=="off": return False
    if cam.get("record_mode")=="schedule":
        hour = (when or time.localtime()).tm_hour
        return hour in cam.get("schedule_hours",list(range(24)))
    return True   # always + motion (motion gating is phase 2; record meanwhile)

def recording_dir(cfg, cam):
    safe = re.sub(r"[^A-Za-z0-9_-]+","-",cam["name"]).strip("-") or cam["id"]
    return Path(cfg.get("storage_path","/srv/kirranvr")) / safe

def start_recording(cam, cfg=None):
    cfg = cfg or load_config()
    if DEMO: return {"ok":True,"message":f"DEMO: recording {cam['name']} (simulated)"}
    if cam["id"] in RECORDERS and RECORDERS[cam["id"]].poll() is None:
        return {"ok":True,"message":"Already recording"}
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg: return {"ok":False,"error":"ffmpeg not installed — run the KirraNVR installer"}
    out = recording_dir(cfg,cam); out.mkdir(parents=True,exist_ok=True)
    url = cam["main_rtsp"]
    if cam.get("username") and "@" not in url.split("://",1)[1].split("/",1)[0]:
        url = url.replace("rtsp://",f"rtsp://{quote(cam['username'],safe='')}:{quote(cam.get('password',''),safe='')}@",1)
    cmd = [ffmpeg,"-hide_banner","-loglevel","warning","-rtsp_transport","tcp",
           "-i",url,"-c","copy","-f","segment","-segment_time","600",
           "-strftime","1",str(out/"%Y-%m-%d_%H-%M-%S.mp4")]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    RECORDERS[cam["id"]] = proc
    return {"ok":True,"message":f"🔴 Recording {cam['name']} to {out}"}

def stop_recording(cam_id):
    proc = RECORDERS.pop(cam_id, None)
    if proc and proc.poll() is None:
        proc.terminate()
        try: proc.wait(timeout=5)
        except subprocess.TimeoutExpired: proc.kill()
    return {"ok":True,"message":"Recording stopped"}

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

def list_recordings(cfg=None):
    cfg = cfg or load_config(); out = []
    if DEMO:
        return [{"camera":"Front Door","file":"2026-12-24_18-00-00.mp4","size_mb":182.4},
                {"camera":"Front Door","file":"2026-12-24_18-10-00.mp4","size_mb":176.1}]
    for cam in cfg["cameras"]:
        folder = recording_dir(cfg,cam)
        if folder.exists():
            for f in sorted(folder.glob("*.mp4"), reverse=True)[:50]:
                out.append({"camera":cam["name"],"file":f.name,
                            "size_mb":round(f.stat().st_size/1048576,1),
                            "path":str(f)})
    return out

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
def snapshot(cam,strict=False):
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

# ---------------------------------------------------------------- UI
PAGE = r"""<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>KirraNVR — easy cameras for KirraNAS</title><style>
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
.timeline .bar{position:absolute;top:22px;height:12px;background:#e8b64c;border-radius:6px;min-width:8px}
.timeline .now{position:absolute;top:0;bottom:0;width:2px;background:#ff5a5a}
.timeline span{position:absolute;top:3px;font-size:10px;color:#cbbcff}
.alert{display:flex;gap:10px;padding:10px;border-bottom:1px solid #33265e}
.tabpane{display:none}.tabpane.on{display:block}
</style></head><body>
<header><b>📹 KirraNVR</b><span class=tag>Auto-discover · one-click add · no subscription</span>
<nav class=tabs id=tabs>
<button data-tab=live class=on>▶ Live</button><button data-tab=add>➕ Add camera</button>
<button data-tab=playback>🎞️ Playback</button><button data-tab=alerts>🔔 Alerts</button>
<button data-tab=settings>⚙️ Settings</button></nav>
<span style=flex:1></span><span class=muted id=who></span><a href=/logout style=color:#e8b64c>Logout</a></header>
<main>
<section class="tabpane on" id=pane-live>
<div class=row><h2 style=margin:6px 0>Live view</h2><span class=muted>Drag tiles to arrange your wall</span>
<span style=flex:1></span><label>Layout</label>
<select id=cols onchange=setCols(this.value)><option value=1>1 × 1</option><option value=2 selected>2 × 2</option>
<option value=3>3 × 3</option><option value=4>4 × 4</option></select></div>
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

<section class=tabpane id=pane-playback>
<div class=card><h2 style=margin-top:0>🎞️ Playback timeline</h2>
<p class=muted>Gold bars = recordings today. Drag the time slider; recordings list below.</p>
<div class=timeline id=timeline></div>
<div class=row><span>00:00</span><input id=tlRange type=range min=0 max=24 step=0.25 value=18 style=flex:1
 oninput="tlLabel.textContent=fmtHour(this.value)"><b id=tlLabel>18:00</b>
<button class=ghost onclick=load()>↻ Refresh</button></div>
<div id=recordings class=muted>Loading…</div></div></section>

<section class=tabpane id=pane-alerts>
<div class=card><h2 style=margin-top:0>🔔 Alerts</h2><div id=alertsList class=muted>Loading…</div>
<p class=muted>Motion/person/vehicle AI arrives phase 2 (local). Offline alerts use webhook/email in Settings.</p></div></section>

<section class=tabpane id=pane-settings>
<nav class=tabs id=setTabs><button data-stab=rec class=on>Recording</button>
<button data-stab=alertcfg>Alerts</button><button data-stab=about>About</button></nav>
<div class=card id=stab-rec><h3>Recording & storage</h3>
<div class=row><label>Record to (pool/share folder)</label><input id=storage size=30>
<label>Keep recordings (days)</label><input id=retention type=range min=1 max=90 value=14
 oninput="retVal.textContent=this.value"><b id=retVal>14</b>
<button onclick=saveSettings()>Save</button></div><div id=camSettings></div></div>
<div class=card id=stab-alertcfg style=display:none><h3>Alert delivery</h3>
<div class=row><input id=webhook placeholder="Webhook URL (optional)" size=42>
<input id=email placeholder="Alert email (optional)" size=28>
<button onclick=saveSettings()>Save alerts</button></div></div>
<div class=card id=stab-about style=display:none><h3>About KirraNVR</h3>
<p class=muted>By KirraSyncAU — led by founder Rasel Mahmud, developed by Ashi and Arizrah.
Open source · No limitations · No subscription. Only record cameras you own or may monitor.
Put cameras on a separate VLAN with no internet where possible.</p></div></section>
</main><script>
const $=s=>document.querySelector(s);let cams=[],foundDevs=[];
async function api(p,d){const r=await fetch(p,{method:d?'POST':'GET',headers:{'Content-Type':'application/json'},body:d?JSON.stringify(d):undefined});return r.json()}
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function fmtHour(v){const h=Math.floor(v),m=Math.round((v-h)*60);return String(h).padStart(2,'0')+':'+String(m).padStart(2,'0')}
document.querySelectorAll('#tabs button').forEach(b=>b.onclick=()=>{
 document.querySelectorAll('#tabs button').forEach(x=>x.classList.toggle('on',x==b));
 document.querySelectorAll('.tabpane').forEach(p=>p.classList.toggle('on',p.id=='pane-'+b.dataset.tab));});
document.querySelectorAll('#setTabs button').forEach(b=>b.onclick=()=>{
 document.querySelectorAll('#setTabs button').forEach(x=>x.classList.toggle('on',x==b));
 ['rec','alertcfg','about'].forEach(t=>$('#stab-'+t).style.display=t==b.dataset.stab?'block':'none');});
function wizStep(n){document.querySelectorAll('#wizSteps .step').forEach((e,i)=>{
 e.className='step'+(i<n-1?' done':i==n-1?' on':'');});}
function setCols(v){$('#live').className='grid c'+v;saveLayout();}
async function saveLayout(){const order=[...document.querySelectorAll('#live .cam')].map(e=>e.dataset.id);
 await api('/api/layout',{order,cols:+$('#cols').value});}
function ptzHtml(id){const b=(d,t)=>`<button class=ghost title="PTZ ${d} (phase 2)" onclick="ptz('${id}','${d}')">${t}</button>`;
 return `<div class=ptz>${b('zoom-out','−')}${b('up','▲')}${b('zoom-in','+')}${b('left','◀')}${b('home','⌂')}${b('right','▶')}<span></span>${b('down','▼')}<span></span></div>`;}
async function ptz(id,d){const r=await api('/api/ptz',{id,direction:d});alert(r.message||r.error);}
async function load(){const s=await api('/api/state');cams=s.cameras;$('#who').textContent=s.user||'';
 $('#storage').value=s.storage_path;$('#retention').value=s.retention_days;$('#retVal').textContent=s.retention_days;
 $('#webhook').value=s.alerts.webhook||'';$('#email').value=s.alerts.email||'';
 const cols=(s.layout&&s.layout.cols)||2;$('#cols').value=cols;
 $('#live').className='grid c'+cols;
 $('#live').innerHTML=cams.length?cams.map(c=>`<div class="card cam" draggable=true data-id="${c.id}">
  <div class=row><b>⠿ ${esc(c.name)}</b><span class=muted>${esc(c.brand)} · ${c.recording?'🔴 recording':'⚪ not recording'}</span></div>
  <img src="/api/cameras/${c.id}/snapshot?t=${Date.now()}" alt="">
  <div class=row style="align-items:flex-start"><div class=row>
  <button class=ghost onclick="refreshSnap(this,'${c.id}')">↻ Snapshot</button>
  <a href="/api/cameras/${c.id}/live" target=_blank><button class=ghost>▶ Live</button></a>
  <button class=ghost onclick="rec('${c.id}','${c.recording?'stop':'start'}')">${c.recording?'⏹ Stop':'🔴 Record'}</button>
  <button class=danger onclick="delCam('${c.id}')">Remove</button></div>${ptzHtml(c.id)}</div></div>`).join('')
  :'<div class=card>No cameras yet — open <b>➕ Add camera</b> and press Discover. 👇</div>';
 document.querySelectorAll('#live .cam').forEach(el=>{
  el.ondragstart=()=>el.classList.add('drag');el.ondragend=()=>{el.classList.remove('drag');saveLayout();};
  el.ondragover=e=>{e.preventDefault();const drag=document.querySelector('.cam.drag');
   if(drag&&drag!=el)el.parentNode.insertBefore(drag,el);};});
 $('#camSettings').innerHTML=cams.map(c=>`<div class=card><b>${esc(c.name)}</b>
  <div class=row><label>Record</label><select id=mode-${c.id}>
   ${['always','schedule','motion','off'].map(m=>`<option ${c.record_mode==m?'selected':''}>${m}</option>`).join('')}</select>
  <label>Keep days</label><input id=ret-${c.id} type=number value=${c.retention_days} style=width:70px>
  <label><input type=checkbox id=mot-${c.id} ${c.detect.motion?'checked':''}> motion</label>
  <label><input type=checkbox id=per-${c.id} ${c.detect.person?'checked':''}> person AI</label>
  <label><input type=checkbox id=veh-${c.id} ${c.detect.vehicle?'checked':''}> vehicle AI</label>
  <button onclick="saveCam('${c.id}')">Save</button></div>
  <div class=row id=hours-${c.id}>${[...Array(24).keys()].map(h=>
   `<span class="hour ${c.schedule_hours.includes(h)?'on':''}" onclick=this.classList.toggle('on')>${h}</span>`).join('')}</div>
  <div class=muted>Schedule hours · stream: ${esc(c.main_rtsp_masked)}</div></div>`).join('');
 $('#alertsList').innerHTML=(s.alerts_log||[]).length?s.alerts_log.map(a=>
  `<div class=alert><span>${a.kind=='person'?'🚶':a.kind=='offline'?'⚠️':'👁️'}</span>
   <b>${esc(a.time)}</b><span><b>${esc(a.camera)}</b> — ${esc(a.message)}</span></div>`).join('')
  :'No alerts yet.';
 const rr=await api('/api/recordings');const recs=rr.recordings||rr,markers=rr.markers||[];
 $('#timeline').innerHTML=[0,6,12,18,24].map(h=>`<span style="left:${h/24*100}%">${fmtHour(h)}</span>`).join('')
  +markers.map(m=>`<div class=bar title="${esc(m.camera)} ${esc(m.file)}" style="left:${m.hour/24*100}%;width:3%"></div>`).join('')
  +`<div class=now style="left:${(new Date().getHours()+new Date().getMinutes()/60)/24*100}%"></div>`;
 $('#recordings').innerHTML=recs.length?recs.map(r=>`🎞️ ${esc(r.camera)} — ${esc(r.file)} (${r.size_mb} MB)`).join('<br>'):'No recordings yet.';}
function refreshSnap(btn,id){btn.closest('.cam').querySelector('img').src=`/api/cameras/${id}/snapshot?t=${Date.now()}`}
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
 const r=await api('/api/cameras',{action:'add',name:$('#nm-'+di+'-'+si).value,brand:s.brand,ip:s.ip,
  main_rtsp:s.main_rtsp,sub_rtsp:s.sub_rtsp,snapshot_url:s.snapshot_url,
  username:$('#un-'+di+'-'+si).value,password:$('#pw-'+di+'-'+si).value});
 $('#msg-'+di).textContent=r.message||r.error||'';if(r.ok){wizStep(4);load();}}
async function manualAdd(){const r=await api('/api/cameras',{action:'add',name:$('#mName').value,
 main_rtsp:$('#mUrl').value,username:$('#mUser').value,password:$('#mPass').value});
 $('#manualMsg').textContent=r.message||r.error||'';if(r.ok){wizStep(4);load();}}
async function testManual(){$('#manualMsg').textContent='Testing stream…';
 const r=await api('/api/test',{url:$('#mUrl').value,name:$('#mName').value||'Camera',username:$('#mUser').value,password:$('#mPass').value});
 showPreview($('#manualMsg'),r);}
async function delCam(id){if(confirm('Remove this camera? Recordings are kept.')){
 await api('/api/cameras',{action:'delete',id});load();}}
async function rec(id,a){const r=await api('/api/record',{id,action:a});alert(r.message||r.error);load();}
async function saveCam(id){const hours=[...document.querySelectorAll('#hours-'+id+' .hour.on')].map(e=>+e.textContent);
 const r=await api('/api/cameras',{action:'update',id,record_mode:$('#mode-'+id).value,
  retention_days:$('#ret-'+id).value,schedule_hours:hours,
  detect_motion:$('#mot-'+id).checked,detect_person:$('#per-'+id).checked,detect_vehicle:$('#veh-'+id).checked});
 alert(r.message||r.error);load();}
async function saveSettings(){const r=await api('/api/cameras',{action:'settings',
 storage_path:$('#storage').value,retention_days:$('#retention').value,
 webhook:$('#webhook').value,email:$('#email').value});alert(r.message||r.error);}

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

LOGIN = """<!doctype html><html><head><meta charset=utf-8><title>KirraNVR login</title>
<style>body{font-family:system-ui;background:#17102b;color:#fff;display:grid;place-items:center;height:100vh}
form{background:#241a45;padding:28px;border-radius:16px;text-align:center}input,button{display:block;margin:10px 0;padding:10px;width:260px;border-radius:8px}
button{background:#e8b64c;border:0;font-weight:700}.tag{color:#e8b64c}</style></head><body>
<form method=POST action=/login><h1>📹 KirraNVR</h1><p class=tag>Open source · No limitations · No subscription</p>
<p>{err}</p><input name=username placeholder=Username required>
<input name=password type=password placeholder=Password required><button>Login</button>
<p style=color:#cbbcff;font-size:13px>Use your KirraNAS / Linux account.{oidc}</p></form><script>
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

def pam_auth(username, password):
    """Host PAM login (same approach as KirraNAS/KirraDisk)."""
    try:
        import ctypes, ctypes.util
        pam = ctypes.CDLL(ctypes.util.find_library("pam") or "libpam.so.0")
    except OSError:
        return False
    class Msg(ctypes.Structure): _fields_=[("msg_style",ctypes.c_int),("msg",ctypes.c_char_p)]
    class Resp(ctypes.Structure): _fields_=[("resp",ctypes.c_char_p),("resp_retcode",ctypes.c_int)]
    class Conv(ctypes.Structure): _fields_=[("conv",ctypes.c_void_p),("appdata",ctypes.c_void_p)]
    pw = password.encode()
    def conv(num, msgs, resp, appdata):
        arr = (ctypes.POINTER(Resp)*num)()
        for i in range(num):
            r = Resp(); r.resp = ctypes.cast(ctypes.create_string_buffer(pw), ctypes.c_char_p)
            r.resp_retcode = 0; arr[i] = ctypes.pointer(r)
        resp[0] = ctypes.cast(arr, ctypes.POINTER(ctypes.POINTER(Resp)))
        return 0
    CB = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.POINTER(Msg)),
                          ctypes.POINTER(ctypes.POINTER(ctypes.POINTER(Resp))), ctypes.c_void_p)
    handle = ctypes.c_void_p(); c = Conv(ctypes.cast(CB(conv), ctypes.c_void_p), None)
    if pam.pam_start(b"kirranvr", username.encode(), ctypes.byref(c), ctypes.byref(handle)) != 0:
        return False
    ok = pam.pam_authenticate(handle, 0) == 0 and pam.pam_acct_mgmt(handle, 0) == 0
    pam.pam_end(handle, 0)
    return ok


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
        if path == "/logout":
            self.send_response(302); self.send_header("Location","/login")
            self.send_header("Set-Cookie","kirranvr=; Max-Age=0; Path=/")
            self.send_header("Content-Length","0"); self.end_headers(); return
        if path == "/login":
            oidc = ""
            if load_config().get("oidc",{}).get("issuer"):
                oidc = '<br><a href="/oidc/login" style=color:#e8b64c>Continue with KirraNAS</a>'
            return self.send_html(LOGIN.replace("{err}","").replace("{oidc}",oidc))
        if path == "/oidc/login":
            cfg = load_config()["oidc"]
            if not cfg.get("issuer"): return self.send_json({"error":"OIDC not configured"},404)
            state = secrets.token_urlsafe(16); SESSIONS["oidc:"+state] = {"state":state}
            host = self.headers.get("Host","localhost")
            url = (cfg["issuer"].rstrip("/")+"/oidc/authorize?response_type=code"
                   f"&client_id={quote(cfg['client_id'])}&scope=openid%20profile"
                   f"&redirect_uri={quote('http://'+host+'/oidc/callback',safe='')}&state={state}")
            self.send_response(302); self.send_header("Location",url)
            self.send_header("Content-Length","0"); self.end_headers(); return
        if path == "/oidc/callback":
            cfg = load_config()["oidc"]; q = parse_qs(urlparse(self.path).query)
            code, state = q.get("code",[""])[0], q.get("state",[""])[0]
            if not cfg.get("issuer") or not code or SESSIONS.pop("oidc:"+state,None) is None:
                return self.send_html(LOGIN.replace("{err}","KirraNAS sign-in failed — try again.").replace("{oidc}",""),401)
            host = self.headers.get("Host","localhost")
            try:
                info = oidc_exchange(cfg, code, "http://"+host+"/oidc/callback")
            except Exception:
                return self.send_html(LOGIN.replace("{err}","KirraNAS sign-in failed — check issuer/CA.").replace("{oidc}",""),401)
            user = info.get("preferred_username") or info.get("sub") or "kirranas-user"
            role = "admin" if "admin" in (info.get("groups") or []) else "user"
            token = secrets.token_urlsafe(32)
            SESSIONS[token] = {"username":user,"role":role,"source":"kirranas-oidc"}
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
            return self.send_json({"user":self.session().get("username"),
                "cameras":[public_camera(c) for c in cfg["cameras"]],
                "storage_path":cfg["storage_path"],"retention_days":cfg["retention_days"],
                "alerts":cfg["alerts"],"alerts_log":alerts_list(cfg),"layout":cfg.get("layout",{"order":[],"cols":2}),"brands":[p["brand"] for p in PROFILES],"version":VERSION,"demo":DEMO})
        if path == "/api/recordings":
            recs=list_recordings(cfg)
            return self.send_json({"recordings":recs,"markers":timeline_markers(recs)})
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
    def live_mjpeg(self, cam):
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
    def do_POST(self):
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length",0))
        raw = self.rfile.read(length)
        if path == "/login":
            form = {k:v[0] for k,v in parse_qs(raw.decode()).items()}
            user, pw = form.get("username",""), form.get("password","")
            ok = (DEMO and user=="demo" and pw=="demo") or (not DEMO and pam_auth(user,pw))
            if not ok:
                return self.send_html(LOGIN.replace("{err}","Login failed — check username/password.").replace("{oidc}",""),401)
            token = secrets.token_urlsafe(24)
            SESSIONS[token] = {"username":user,"role":"admin"}
            self.send_response(302); self.send_header("Location","/")
            self.send_header("Set-Cookie",f"kirranvr={token}; HttpOnly; Path=/; SameSite=Lax")
            self.send_header("Content-Length","0"); self.end_headers(); return
        if not self.session(): return self.send_json({"error":"login required"},401)
        try: data = json.loads(raw or b"{}")
        except Exception: data = {k:v[0] for k,v in parse_qs(raw.decode()).items()}
        if path == "/api/discover":
            return self.send_json(discover(data.get("cidr") or None))
        if path == "/api/test":
            return self.send_json(test_stream(data.get("url",""),data.get("username",""),data.get("password",""),data.get("sub_rtsp",""),data.get("snapshot_url",""),data.get("name","Camera")))
        if path == "/api/cameras": return self.send_json(camera_action(data))
        if path == "/api/layout": return self.send_json(save_layout(data.get("order",[]),data.get("cols",2)))
        if path == "/api/ptz": return self.send_json(ptz_action(data.get("id",""),data.get("direction","")))
        if path == "/api/alerts": return self.send_json(alerts_list())
        if path == "/api/record":
            cfg = load_config()
            cam = next((c for c in cfg["cameras"] if c["id"]==data.get("id")),None)
            if not cam: return self.send_json({"ok":False,"error":"camera not found"})
            if data.get("action")=="start": return self.send_json(start_recording(cam,cfg))
            return self.send_json(stop_recording(cam["id"]))
        return self.send_json({"error":"not found"},404)

def scheduler_loop():
    while True:
        try:
            cfg = load_config()
            for cam in cfg["cameras"]:
                running = cam["id"] in RECORDERS and RECORDERS[cam["id"]].poll() is None
                if should_record(cam) and not running and not DEMO:
                    start_recording(cam,cfg)
                elif not should_record(cam) and running:
                    stop_recording(cam["id"])
            apply_retention(cfg)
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
