#!/usr/bin/env python3
"""
shellycool.py — CoolAutomation × Shelly Script Manager
Double-click to run. Opens browser automatically.

Requirements (run once):
    py -m pip install requests zeroconf
"""

import json, os, sys, time, socket, threading, webbrowser, traceback, csv, io
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse

try:
    import requests
except ImportError:
    input("ERROR: 'requests' not installed.\nRun: py -m pip install requests\nPress Enter to exit.")
    sys.exit(1)

try:
    from zeroconf import Zeroconf, ServiceBrowser, ServiceStateChange
except ImportError:
    input("ERROR: 'zeroconf' not installed.\nRun: py -m pip install zeroconf\nPress Enter to exit.")
    sys.exit(1)

import tkinter as tk
from tkinter import filedialog

# =============================================================================
# Paths
# =============================================================================
BASE_DIR    = os.path.dirname(os.path.abspath(__file__))
RECENT_PATH = os.path.join(BASE_DIR, "shellycool_recent.json")

# =============================================================================
# Site file
# =============================================================================
EMPTY_SITE = {
    "site_name":   "",
    "address":     "",
    "coolmasters": [],
    "assignments": []
}

CSV_TEMPLATE = (
    "shelly_mac,coolmaster_mac,uid,input_id,debounce_open_min,debounce_close_min,restore_on_close,restore_setpoint,notes\n"
    "A085E3B1EAE0,283B9611214A,L1.100,0,5,5,true,,Unit 1A window\n"
    "CCBA97C2E7D0,283B9611214A,L1.101,0,5,5,true,,Unit 1B window\n"
    "B4E62D001122,283B9611214A,L1.102,0,5,5,true,72,Unit 1C window - restore to 72F\n"
    "D4E62D334455,283B9611214A,L7.100,1,5,5,true,,Unit 2A window - Plus Add-on input\n"
)

README_TEXT = """\
ShellyCool — Mapping Template Instructions
==========================================

Fill out mapping_template.csv in Excel and import it using the Import CSV button
in the Assign tab. One row per window sensor.

COLUMN REFERENCE
----------------
shelly_mac
    MAC address of the Shelly device.
    Any format accepted: A085E3B1EAE0 or A0:85:E3:B1:EA:E0 or A0-85-E3-B1-EA-E0

coolmaster_mac
    MAC address / Serial number of the CoolMaster unit.
    Found on the unit label. Format: 283B9611214A (no dashes or colons)

uid
    CoolMaster zone ID. Examples: L1.100, L1.101, L7.100
    Get the full zone list from the Setup tab in ShellyCool.

input_id
    0 = SW terminal  — mains-referenced dry contact (standard wiring for Mini Gen4)
    1 = Plus Add-on  — low-voltage dry contact (requires full-size Gen4 + Plus Add-on)
    When in doubt, use 0.

debounce_open_min
    Minutes to wait after window OPENS before turning the HVAC zone OFF.
    Minimum 1 minute. Default 5 minutes.
    Prevents false triggers from briefly opened windows.

debounce_close_min
    Minutes to wait after window CLOSES before turning the HVAC zone back ON.
    Minimum 1 minute. Default 5 minutes.

restore_on_close
    true  = turn zone back ON automatically when window closes (recommended)
    false = leave zone OFF until someone manually turns it on

restore_setpoint
    Optional. Temperature setpoint to restore when zone turns back on.
    Use the same unit (°F or °C) that your CoolMaster is configured for.
    ShellyCool detects the unit automatically when you click Load Zones —
    it is shown next to the zone count on the Site tab.
    Leave blank to skip setpoint restore.
    Example (Fahrenheit): 72
    Example (Celsius):    22

notes
    Free text. Use for unit number, apartment, floor, or any location info.
    Example: Unit 4B bedroom window

WIRING NOTES
------------
Shelly 1 Mini Gen4 (input_id 0):
    L  -> one side of NC window contact
    SW -> other side of NC window contact
    Window CLOSED = contact closed = SW sees L = input TRUE
    Window OPEN   = contact open   = SW floating = input FALSE

Shelly 1 Gen4 + Plus Add-on (input_id 1):
    GND    -> one side of low-voltage NC contact
    ADD_IN -> other side of contact
    Use this when mains-rated wiring is not practical.

TIPS
----
- MAC addresses are case-insensitive and any separator format is fine
- Duplicate shelly_mac rows update the existing assignment rather than adding a new one
- Save the file as CSV (not xlsx) before importing
- If Excel asks about format on save, choose "Keep Current Format" or "CSV"
"""

_site      = None
_site_path = None

def get_site():
    return _site or dict(EMPTY_SITE)

def set_site(data, path):
    global _site, _site_path
    _site      = data
    _site_path = path

def save_site():
    if _site and _site_path:
        with open(_site_path, "w") as f:
            json.dump(_site, f, indent=2)

# =============================================================================
# Recent files
# =============================================================================
def load_recent():
    try:
        with open(RECENT_PATH) as f:
            return json.load(f)
    except Exception:
        return []

def add_recent(path, site_name):
    recent = [r for r in load_recent() if r["path"] != path]
    recent.insert(0, {"path": path, "name": site_name or path})
    with open(RECENT_PATH, "w") as f:
        json.dump(recent[:5], f, indent=2)

# =============================================================================
# Native file dialogs
# =============================================================================
def browse_open():
    root = tk.Tk()
    root.withdraw()
    root.wm_attributes("-topmost", True)
    path = filedialog.askopenfilename(
        title="Open Site File",
        filetypes=[("Site files", "*.json"), ("All files", "*.*")],
    )
    root.destroy()
    return path or ""

def browse_save():
    root = tk.Tk()
    root.withdraw()
    root.wm_attributes("-topmost", True)
    path = filedialog.asksaveasfilename(
        title="Save Site File As",
        defaultextension=".json",
        filetypes=[("Site files", "*.json"), ("All files", "*.*")],
    )
    root.destroy()
    return path or ""

# =============================================================================
# Script template — [[tokens]] avoids collision with JS curly braces
# =============================================================================
SCRIPT_TEMPLATE = r"""let CONFIG = {
  cm_host:            "[[cm_host]]",
  cm_sn:              "[[cm_sn]]",
  cm_port:            [[cm_port]],
  uid:                "[[uid]]",
  input_id:           [[input_id]],
  debounce_open_ms:   [[debounce_open_ms]],
  debounce_close_ms:  [[debounce_close_ms]],
  nc_wiring:          [[nc_wiring]],
  restore_on_close:   [[restore_on_close]],
  restore_setpoint:   [[restore_setpoint]],
};

let state = {
  window_open:        false,
  zone_off_by_script: false,
  timer_id:           -1,
  initialized:        false,
};

function replaceAll(str, find, rep) {
  let result = "";
  for (let i = 0; i < str.length; i++) {
    if (str[i] === find) { result += rep; } else { result += str[i]; }
  }
  return result;
}

function cmUrl(command) {
  let encoded = replaceAll(replaceAll(command, " ", "&"), ".", "_");
  return "http://" + CONFIG.cm_host + ":" + CONFIG.cm_port +
         "/v1.0/device/" + CONFIG.cm_sn + "/raw?command=" + encoded;
}

function cmSend(command, desc) {
  let url = cmUrl(command);
  print("CM send: " + desc + " -> " + url);
  Shelly.call("HTTP.GET", { url: url, timeout: 5 }, function(res, err) {
    if (err || !res || res.code !== 200) {
      print("CM ERROR [" + desc + "]: " + JSON.stringify(err));
    } else {
      print("CM OK [" + desc + "]: " + res.body);
    }
  });
}

function cancelTimer() {
  if (state.timer_id !== -1) {
    Timer.clear(state.timer_id);
    state.timer_id = -1;
  }
}

function onOpenDebounceComplete() {
  state.timer_id = -1;
  print("Window confirmed open - turning off zone " + CONFIG.uid);
  cmSend("off " + CONFIG.uid, "zone off");
  state.zone_off_by_script = true;
}

function onCloseDebounceComplete() {
  state.timer_id = -1;
  if (!state.zone_off_by_script) { return; }
  if (!CONFIG.restore_on_close) { return; }
  print("Window confirmed closed - restoring zone " + CONFIG.uid);
  cmSend("on " + CONFIG.uid, "zone on");
  state.zone_off_by_script = false;
  if (CONFIG.restore_setpoint !== null) {
    cmSend("temp " + CONFIG.uid + " " + CONFIG.restore_setpoint, "setpoint restore");
  }
}

function handleInputChange(input_state) {
  let window_open = CONFIG.nc_wiring ? !input_state : input_state;
  if (!state.initialized) {
    state.window_open = window_open;
    state.initialized = true;
    print("Startup: window " + (window_open ? "OPEN" : "CLOSED"));
    return;
  }
  if (window_open === state.window_open) { return; }
  state.window_open = window_open;
  cancelTimer();
  if (window_open) {
    state.timer_id = Timer.set(CONFIG.debounce_open_ms, false, onOpenDebounceComplete);
  } else {
    state.timer_id = Timer.set(CONFIG.debounce_close_ms, false, onCloseDebounceComplete);
  }
}

Shelly.call("Input.GetStatus", { id: CONFIG.input_id }, function(res, err) {
  if (err || !res) {
    print("ERROR reading input: " + JSON.stringify(err));
  } else {
    handleInputChange(res.state);
  }
  Shelly.addStatusHandler(function(event) {
    if (event.component === "input:" + CONFIG.input_id) {
      handleInputChange(event.delta.state);
    }
  });
  print("window_contact.js running uid=" + CONFIG.uid + " input=" + CONFIG.input_id);
});
"""

def render_script(assignment):
    site    = get_site()
    cm_ip   = ""
    cm_port = 10103
    for cm in site.get("coolmasters", []):
        if normalize_mac(cm["mac"]) == normalize_mac(assignment.get("coolmaster_mac", "")):
            cm_ip   = cm.get("ip", "")
            cm_port = cm.get("port", 10103)
            break

    setpoint     = assignment.get("restore_setpoint")
    setpoint_str = "null" if setpoint is None else str(setpoint)

    code = SCRIPT_TEMPLATE
    code = code.replace("[[cm_host]]",           cm_ip)
    code = code.replace("[[cm_sn]]",             assignment.get("coolmaster_mac", ""))
    code = code.replace("[[cm_port]]",           str(cm_port))
    code = code.replace("[[uid]]",               assignment.get("uid", ""))
    code = code.replace("[[input_id]]",          str(assignment.get("input_id", 0)))
    code = code.replace("[[debounce_open_ms]]",  str(assignment.get("debounce_open_ms", 300000)))
    code = code.replace("[[debounce_close_ms]]", str(assignment.get("debounce_close_ms", 300000)))
    code = code.replace("[[nc_wiring]]",         "true" if assignment.get("nc_wiring", True) else "false")
    code = code.replace("[[restore_on_close]]",  "true" if assignment.get("restore_on_close", True) else "false")
    code = code.replace("[[restore_setpoint]]",  setpoint_str)
    return code

# =============================================================================
# CoolMaster
# =============================================================================
def cm_get_zones(ip, mac, port=10103):
    url = f"http://{ip}:{port}/v1.0/device/{mac}/raw?command=ls2"
    r   = requests.get(url, timeout=5)
    r.raise_for_status()
    zones = []
    unit  = "F"  # default
    for line in r.json().get("data", []):
        parts = line.split()
        if len(parts) >= 6:
            if parts[2] and parts[2][-1].upper() == "C":
                unit = "C"
            zones.append({
                "uid": parts[0], "on": parts[1] == "ON",
                "setpoint": parts[2], "roomtemp": parts[3],
                "fan": parts[4], "mode": parts[5],
            })
    return zones, unit

# =============================================================================
# Shelly
# =============================================================================
def shelly_get_info(ip):
    r = requests.get(f"http://{ip}/rpc/Shelly.GetDeviceInfo", timeout=3)
    r.raise_for_status()
    return r.json()

def shelly_configure(ip, input_id, name):
    """Push initial configuration to a Shelly device before script deploy."""
    log = []
    # Use notes as name, fall back to "Window Switch"
    label = name.strip() if name and name.strip() else "Window Switch"

    # 1. Set input type to switch, named
    r = requests.post(f"http://{ip}/rpc/Input.SetConfig",
                     json={"id": input_id, "config": {
                         "type":   "switch",
                         "invert": False,
                         "name":   label
                     }}, timeout=5)
    log.append(f"Input.SetConfig: {r.json()}")

    # 2. Set switch output to detached + restore last state
    r = requests.post(f"http://{ip}/rpc/Switch.SetConfig",
                     json={"id": 0, "config": {
                         "in_mode":       "detached",
                         "initial_state": "restore_last"
                     }}, timeout=5)
    log.append(f"Switch.SetConfig: {r.json()}")

    return log

def shelly_deploy(ip, script_code):
    log = []
    r   = requests.post(f"http://{ip}/rpc/Script.List", json={}, timeout=5)
    for s in r.json().get("scripts", []):
        if s.get("name") == "window_contact":
            requests.post(f"http://{ip}/rpc/Script.Stop",   json={"id": s["id"]}, timeout=5)
            requests.post(f"http://{ip}/rpc/Script.Delete", json={"id": s["id"]}, timeout=5)
            log.append(f"Deleted existing script id={s['id']}")

    r         = requests.post(f"http://{ip}/rpc/Script.Create", json={"name": "window_contact"}, timeout=5)
    script_id = r.json()["id"]
    log.append(f"Created script id={script_id}")

    chunk_size = 1024
    for i in range(0, len(script_code), chunk_size):
        requests.post(f"http://{ip}/rpc/Script.PutCode",
                     json={"id": script_id, "code": script_code[i:i+chunk_size], "append": i > 0},
                     timeout=5)
    log.append(f"Pushed {len(script_code)} bytes")

    requests.post(f"http://{ip}/rpc/Script.SetConfig",
                 json={"id": script_id, "config": {"enable": True}}, timeout=5)
    requests.post(f"http://{ip}/rpc/Script.Start", json={"id": script_id}, timeout=5)
    log.append("Started")

    time.sleep(1)
    running = requests.post(f"http://{ip}/rpc/Script.GetStatus",
                            json={"id": script_id}, timeout=5).json().get("running", False)
    log.append(f"Status: {'RUNNING' if running else 'NOT RUNNING'}")
    return {"success": running, "log": log}

def shelly_get_status(ip):
    try:
        for s in requests.post(f"http://{ip}/rpc/Script.List", json={}, timeout=3).json().get("scripts", []):
            if s.get("name") == "window_contact":
                return requests.post(f"http://{ip}/rpc/Script.GetStatus",
                                    json={"id": s["id"]}, timeout=3).json()
        return {"running": False, "error": "script not found"}
    except Exception as e:
        return {"running": False, "error": str(e)}

# =============================================================================
# mDNS
# =============================================================================
def discover_shellys(timeout=8):
    found = {}
    lock  = threading.Lock()

    def on_change(zeroconf, service_type, name, state_change):
        if state_change is ServiceStateChange.Added:
            info = zeroconf.get_service_info(service_type, name)
            if info and info.addresses:
                ip = socket.inet_ntoa(info.addresses[0])
                with lock:
                    found[ip] = ip

    zc = Zeroconf()
    ServiceBrowser(zc, "_http._tcp.local.", handlers=[on_change])
    time.sleep(timeout)
    zc.close()

    results = []
    for ip in found:
        try:
            info = shelly_get_info(ip)
            if "id" in info or "mac" in info:
                mac = normalize_mac(info.get("mac", ""))
                results.append({
                    "ip": ip, "mac": mac,
                    "model":    info.get("model", info.get("app", "")),
                    "firmware": info.get("ver", ""),
                    "name":     info.get("name", ""),
                })
        except Exception:
            pass

    site = get_site()
    for a in site.get("assignments", []):
        for d in results:
            if d["mac"] == normalize_mac(a.get("shelly_mac", "")):
                a["shelly_ip"] = d["ip"]
    save_site()
    return results

def refresh_ips(timeout=8):
    """Flush all shelly_ip values then rediscover. Returns {devices, matched, unmatched}."""
    site = get_site()
    # Flush all IPs
    for a in site.get("assignments", []):
        a["shelly_ip"] = ""
    save_site()
    # Rediscover
    results = discover_shellys(timeout=timeout)
    site    = get_site()
    assign_macs = {normalize_mac(a.get("shelly_mac","")) for a in site.get("assignments",[])}
    matched   = sum(1 for a in site.get("assignments",[]) if a.get("shelly_ip"))
    unmatched = len(site.get("assignments",[])) - matched
    return {"devices": results, "matched": matched, "unmatched": unmatched}

# =============================================================================
# Helpers
# =============================================================================
def normalize_mac(mac):
    return mac.upper().replace(":", "").replace("-", "").strip()

# =============================================================================
# CSV import
# =============================================================================
REQUIRED = {"shelly_mac", "coolmaster_mac", "uid"}

def import_csv(csv_text):
    site    = get_site()
    cm_macs = {normalize_mac(cm["mac"]) for cm in site.get("coolmasters", [])}
    assigns = list(site.get("assignments", []))
    log     = []
    ok = err = warn = 0

    try:
        reader = csv.DictReader(io.StringIO(csv_text))
    except Exception as e:
        return assigns, [f"ERROR: Cannot parse CSV — {e}"]

    if not reader.fieldnames:
        return assigns, ["ERROR: CSV has no header row"]

    for row_num, raw in enumerate(reader, start=2):
        row = {k.strip().lower(): (v or "").strip() for k, v in raw.items() if k}

        # Skip comment rows — any row where the first value starts with #
        first_val = next((v for v in row.values() if v), "")
        if first_val.startswith("#"):
            continue

        # Skip entirely blank rows
        if not any(row.values()):
            continue

        missing = REQUIRED - set(row.keys())
        if missing:
            log.append(f"Row {row_num}: SKIP — missing columns: {', '.join(missing)}")
            err += 1
            continue

        smac = normalize_mac(row.get("shelly_mac", ""))
        cmac = normalize_mac(row.get("coolmaster_mac", ""))
        uid  = row.get("uid", "").strip()

        if not smac:
            log.append(f"Row {row_num}: SKIP — shelly_mac empty"); err += 1; continue
        if not cmac:
            log.append(f"Row {row_num}: SKIP — coolmaster_mac empty"); err += 1; continue
        if not uid:
            log.append(f"Row {row_num}: SKIP — uid empty"); err += 1; continue

        if cmac not in cm_macs:
            log.append(f"Row {row_num}: WARN — CoolMaster {cmac} not in site, added with blank IP")
            site["coolmasters"].append({
                "mac": cmac, "ip": "", "port": 10103,
                "name": f"CoolMaster ({cmac})"
            })
            cm_macs.add(cmac)
            warn += 1

        def safe_int(val, default):
            try: return int(val)
            except: return default

        def safe_float(val):
            try: return float(val)
            except: return None

        input_id = safe_int(row.get("input_id", "0"), 0)

        # Accept _min columns (new) or _ms columns (legacy) — minimum 1 minute
        if "debounce_open_min" in row:
            deb_open = max(1, safe_int(row.get("debounce_open_min", "5"), 5)) * 60000
        else:
            deb_open = max(60000, safe_int(row.get("debounce_open_ms", "300000"), 300000))

        if "debounce_close_min" in row:
            deb_close = max(1, safe_int(row.get("debounce_close_min", "5"), 5)) * 60000
        else:
            deb_close = max(60000, safe_int(row.get("debounce_close_ms", "300000"), 300000))

        restore  = row.get("restore_on_close", "true").lower() not in ("false", "0", "no")
        setpoint = safe_float(row.get("restore_setpoint", ""))
        notes    = row.get("notes", "")

        entry = {
            "shelly_mac": smac, "shelly_ip": "",
            "coolmaster_mac": cmac, "uid": uid,
            "input_id": input_id,
            "debounce_open_ms": deb_open,
            "debounce_close_ms": deb_close,
            "restore_on_close": restore,
            "restore_setpoint": setpoint,
            "notes": notes, "nc_wiring": True,
        }

        existing = next((a for a in assigns if normalize_mac(a.get("shelly_mac","")) == smac), None)
        if existing:
            existing.update(entry)
            log.append(f"Row {row_num}: UPDATED {smac} → {uid}")
        else:
            assigns.append(entry)
            log.append(f"Row {row_num}: OK {smac} → {uid}")
            ok += 1

    log.insert(0, f"Import complete — {ok} added, {warn} warnings, {err} errors")
    site["assignments"] = assigns
    return assigns, log

# =============================================================================
# HTTP handler
# =============================================================================
class Handler(BaseHTTPRequestHandler):

    def log_message(self, format, *args):
        pass

    def send_json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", len(body))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def send_html(self, html):
        body = html.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", len(body))
        self.end_headers()
        self.wfile.write(body)

    def send_csv(self, text, filename):
        body = text.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/csv")
        self.send_header("Content-Length", len(body))
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def read_bytes(self):
        length = int(self.headers.get("Content-Length", 0))
        return self.rfile.read(length) if length else b""

    def read_json(self):
        return json.loads(self.read_bytes())

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path

        if path in ("/", "/index.html"):
            self.send_html(HTML); return

        if path == "/api/site":
            self.send_json({"site": get_site(), "path": _site_path or ""}); return

        if path == "/api/recent":
            self.send_json({"recent": load_recent()}); return

        if path == "/api/browse":
            try:
                self.send_json({"path": browse_open()})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        if path == "/api/browse/save":
            try:
                self.send_json({"path": browse_save()})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        if path == "/api/csv_template":
            self.send_csv(CSV_TEMPLATE, "mapping_template.csv"); return

        if path == "/api/shelly/discover":
            try:
                self.send_json({"devices": discover_shellys(timeout=8)})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        if path == "/api/shelly/refresh":
            try:
                self.send_json(refresh_ips(timeout=8))
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        if path == "/api/readme":
            body = README_TEXT.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", len(body))
            self.send_header("Content-Disposition", 'attachment; filename="mapping_instructions.txt"')
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/export/csv":
            try:
                site = get_site()
                lines = [
                    "shelly_mac,coolmaster_mac,uid,input_id,debounce_open_min,"
                    "debounce_close_min,restore_on_close,restore_setpoint,notes\n"
                ]
                for a in site.get("assignments", []):
                    lines.append(
                        f"{a.get('shelly_mac','')},"
                        f"{a.get('coolmaster_mac','')},"
                        f"{a.get('uid','')},"
                        f"{a.get('input_id',0)},"
                        f"{a.get('debounce_open_ms',300000)//60000},"
                        f"{a.get('debounce_close_ms',300000)//60000},"
                        f"{'true' if a.get('restore_on_close',True) else 'false'},"
                        f"{a.get('restore_setpoint','') if a.get('restore_setpoint') is not None else ''},"
                        f"{a.get('notes','')}\n"
                    )
                self.send_csv("".join(lines), f"{site.get('site_name','export').replace(' ','_')}_assignments.csv")
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return
        
        self.send_response(404); self.end_headers()

    def do_POST(self):
        path = urlparse(self.path).path

        if path == "/api/site/new":
            try:
                body = self.read_json()
                site = dict(EMPTY_SITE)
                site["site_name"] = body.get("site_name", "")
                site["address"]   = body.get("address", "")
                sp = body.get("path", "")
                if not sp:
                    self.send_json({"error": "No path provided"}); return
                with open(sp, "w") as f:
                    json.dump(site, f, indent=2)
                set_site(site, sp)
                add_recent(sp, site["site_name"])
                self.send_json({"ok": True, "site": site, "path": sp})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        if path == "/api/site/open":
            try:
                body = self.read_json()
                sp   = body.get("path", "")
                if not os.path.exists(sp):
                    self.send_json({"error": f"File not found: {sp}"}); return
                with open(sp) as f:
                    site = json.load(f)
                set_site(site, sp)
                add_recent(sp, site.get("site_name", sp))
                self.send_json({"ok": True, "site": site, "path": sp})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        if path == "/api/site/save":
            try:
                body = self.read_json()
                site = get_site()
                for k in ("site_name", "address", "coolmasters", "assignments"):
                    if k in body:
                        site[k] = body[k]
                save_site()
                self.send_json({"ok": True})
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        if path == "/api/coolmaster/zones":
            try:
                body  = self.read_json()
                zones, unit = cm_get_zones(body["ip"], body["mac"], body.get("port", 10103))
                self.send_json({"zones": zones, "unit": unit})
            except Exception as e:
                self.send_json({"error": str(e)})
            return

        if path == "/api/import/csv":
            try:
                text         = self.read_bytes().decode("utf-8-sig")
                assigns, log = import_csv(text)
                save_site()
                self.send_json({"ok": True, "assignments": assigns, "log": log})
            except Exception as e:
                self.send_json({"error": str(e), "log": [traceback.format_exc()]}, 500)
            return

        if path == "/api/shelly/deploy":
            try:
                body       = self.read_json()
                assignment = body["assignment"]
                configure  = body.get("configure", False)
                ip         = assignment.get("shelly_ip", "")
                if not ip:
                    self.send_json({"success": False, "log": ["No IP — run Discover first"]}); return
                log = []
                if configure:
                    cfg_log = shelly_configure(
                        ip,
                        assignment.get("input_id", 0),
                        assignment.get("notes", "")
                    )
                    log.extend(cfg_log)
                result = shelly_deploy(ip, render_script(assignment))
                result["log"] = log + result.get("log", [])
                self.send_json(result)
            except Exception as e:
                self.send_json({"error": str(e), "log": [traceback.format_exc()]}, 500)
            return

        if path == "/api/shelly/status":
            try:
                self.send_json(shelly_get_status(self.read_json()["ip"]))
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        self.send_response(404); self.end_headers()

# =============================================================================
# HTML
# =============================================================================
HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>ShellyCool</title>
<style>
* { box-sizing: border-box; margin: 0; padding: 0; }
body { font-family: 'Segoe UI', sans-serif; font-size: 14px; background: #f0f0f0; color: #222; }
#header { background:#fff; border-bottom:1px solid #ccc; padding:8px 16px;
          display:flex; align-items:center; gap:16px; flex-wrap:wrap; }
#header h1 { font-size:16px; font-weight:700; color:#0078d7; white-space:nowrap; }
#site-sub { font-size:11px; color:#999; font-family:monospace; }
#tabs { display:flex; background:#e8e8e8; border-bottom:1px solid #ccc; }
.tab { padding:8px 20px; cursor:pointer; border-right:1px solid #ccc; font-size:13px; user-select:none; }
.tab:hover { background:#ddd; }
.tab.active { background:#fff; border-bottom:2px solid #0078d7; font-weight:600; color:#0078d7; }
.panel { display:none; padding:16px; }
.panel.active { display:block; }
.sh { font-weight:600; font-size:13px; margin-bottom:8px; padding-bottom:4px; border-bottom:1px solid #ccc; }
.card { background:#fff; border:1px solid #ccc; padding:12px; margin-bottom:12px; }
.fr { display:flex; align-items:center; gap:8px; margin-bottom:8px; flex-wrap:wrap; }
.fr label { width:110px; text-align:right; font-size:13px; color:#444; flex-shrink:0; }
.fr input, .fr select { padding:4px 6px; border:1px solid #aaa; font-size:13px; font-family:inherit; }
.fr input.w { width:300px; }
button { padding:5px 14px; border:1px solid #aaa; background:#e1e1e1;
         cursor:pointer; font-size:13px; font-family:inherit; }
button:hover { background:#d0d0d0; }
button.p { background:#0078d7; color:#fff; border-color:#005fa3; }
button.p:hover { background:#005fa3; }
button:disabled { opacity:.5; cursor:default; }
.br { display:flex; gap:6px; margin-bottom:10px; flex-wrap:wrap; align-items:center; }
table { width:100%; border-collapse:collapse; font-size:13px; background:#fff; }
th { background:#e8e8e8; text-align:left; padding:5px 8px; border:1px solid #ccc; font-weight:600; }
td { padding:4px 8px; border:1px solid #e0e0e0; vertical-align:middle; }
tr:hover td { background:#f5f5f5; }
.b { display:inline-block; padding:2px 8px; font-size:11px; font-weight:600; border-radius:3px; }
.ok   { background:#d4edda; color:#155724; }
.err  { background:#f8d7da; color:#721c24; }
.warn { background:#fff3cd; color:#856404; }
.info { background:#d1ecf1; color:#0c5460; }
.none { background:#e9ecef; color:#495057; }
.logbox { background:#fff; border:1px solid #ccc; padding:8px; font-family:Consolas,monospace;
          font-size:12px; height:180px; overflow-y:auto; white-space:pre-wrap; }
.lok  { color:#155724; } .lerr { color:#721c24; }
.lwarn { color:#856404; } .linfo { color:#0c5460; }
.hint { font-size:12px; color:#666; margin-top:4px; }
.recent-item { display:flex; align-items:baseline; gap:8px; padding:4px 0;
               border-bottom:1px solid #f0f0f0; }
.recent-item:last-child { border-bottom:none; }
.recent-name { font-size:13px; color:#0078d7; cursor:pointer; white-space:nowrap; }
.recent-name:hover { text-decoration:underline; }
.recent-path { font-size:11px; color:#999; font-family:monospace;
               overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
#drop { display:none; position:fixed; inset:0; background:rgba(0,120,215,.15);
        border:3px dashed #0078d7; z-index:999; pointer-events:none;
        align-items:center; justify-content:center; font-size:20px; color:#0078d7; }
</style>
</head>
<body>
<div id="drop">Drop CSV to import</div>

<div id="header">
  <h1>ShellyCool</h1>
  <div>
    <div id="site-info" style="font-size:13px;color:#555">No site open</div>
    <div id="site-sub"></div>
  </div>
</div>

<div id="tabs">
  <div class="tab active" onclick="showTab('site')">Site</div>
  <div class="tab" onclick="showTab('devices')">Devices</div>
  <div class="tab" onclick="showTab('assign')">Assign</div>
  <div class="tab" onclick="showTab('deploy')">Deploy</div>
</div>

<!-- ================================================================ SITE -->
<div id="tab-site" class="panel active">
  <div class="card">
    <div class="sh">Site File</div>
    <div class="br">
      <button class="p" onclick="openSite()">Open Site...</button>
      <button onclick="newSite()">New Site...</button>
      <button onclick="saveSite()">Save</button>
    </div>
    <div class="hint">One .json file per building. Stores all CoolMasters and device assignments.</div>
    <div style="margin-top:12px">
      <div style="font-size:12px;font-weight:600;color:#444;margin-bottom:6px">
        Recent Sites
        <button id="recent-toggle" onclick="toggleRecent()"
                style="margin-left:8px;font-size:11px;padding:1px 8px">Hide</button>
      </div>
      <div id="recent-list"><span style="color:#999;font-size:12px">No recent files</span></div>
    </div>
  </div>
  <div id="site-details" style="display:none">
    <div class="card">
      <div class="sh">Site Details</div>
      <div class="fr"><label>Site Name:</label><input id="sname" class="w" oninput="siteEdited()"></div>
      <div class="fr"><label>Address:</label><input id="saddr" class="w" oninput="siteEdited()"></div>
    </div>
    <div class="card">
      <div class="sh">CoolMasters</div>
      <div class="br"><button onclick="addCM()">Add CoolMaster</button></div>
      <table>
        <thead><tr>
          <th>Name</th><th>MAC / Serial</th><th>IP</th><th>Port</th><th>Zones</th><th></th>
        </tr></thead>
        <tbody id="cm-body"></tbody>
      </table>
    </div>
  </div>
  <div id="no-site" style="color:#999;font-style:italic;padding:24px;text-align:center">
    No site open. Click "Open Site..." or "New Site..." to get started.
  </div>
</div>

<!-- ============================================================== DEVICES -->
<div id="tab-devices" class="panel">
  <div class="card">
    <div class="sh">Discover Shelly Devices (mDNS)</div>
    <div class="br">
      <button class="p" onclick="discoverShellys()">Scan (~8 seconds)</button>
      <button onclick="refreshIPs()">Refresh IP Addresses</button>
      <span id="disc-status" style="font-size:13px;color:#555"></span>
    </div>
    <p class="hint" style="margin-bottom:8px">
      <b>Scan</b> finds Shellys on this subnet and updates their IPs in the site file.
      <b>Refresh IP Addresses</b> clears all stored IPs and rescans — use when moving to a new subnet or after DHCP changes.
    </p>
    <table>
      <thead><tr>
        <th>IP</th><th>MAC</th><th>Model</th><th>Firmware</th>
        <th>Status</th><th>Script</th><th></th>
      </tr></thead>
      <tbody id="dev-body">
        <tr><td colspan="7" style="color:#888">Click Scan to start</td></tr>
      </tbody>
    </table>
  </div>
</div>

<!-- =============================================================== ASSIGN -->
<div id="tab-assign" class="panel">
  <div class="card">
    <div class="sh">Import from CSV</div>
    <div class="br">
      <button onclick="document.getElementById('csv-in').click()">Import CSV...</button>
      <input id="csv-in" type="file" accept=".csv" style="display:none" onchange="importCSV(this)">
      <button onclick="exportCSV()">Export CSV</button>
      <span style="color:#ccc;margin:0 4px">|</span>
      <button onclick="dlTemplate()">Download Template</button>
      <button onclick="dlReadme()">Download Instructions</button>
    </div>
    <p class="hint">
      Debounce times are in <strong>minutes</strong> (minimum 1, default 5).
      Input ID: 0 = SW terminal (mains), 1 = Plus Add-on (low voltage).
      You can also drag and drop a CSV anywhere on the page.
    </p>
    <div id="imp-log" class="logbox" style="margin-top:8px;display:none"></div>
  </div>
  <div class="card">
    <div class="sh">
      Assignments
      <span id="acount" style="font-weight:400;font-size:12px;color:#666"></span>
    </div>
    <div class="br">
      <button onclick="addAssign()">Add Row</button>
      <button onclick="saveSite()">Save</button>
    </div>
    <div style="overflow-x:auto">
      <table>
        <thead><tr>
          <th>Shelly MAC</th><th>IP</th><th>Presence</th><th>CoolMaster</th><th>Zone</th>
          <th>Input</th><th>Deb Open</th><th>Deb Close</th>
          <th>Restore</th><th>Setpoint °F/°C</th><th>Notes</th><th></th>
        </tr></thead>
        <tbody id="assign-body"></tbody>
      </table>
    </div>
  </div>
</div>

<!-- =============================================================== DEPLOY -->
<div id="tab-deploy" class="panel">
  <div class="card">
    <div class="sh">Deploy Scripts</div>
    <div class="br">
      <button class="p" onclick="deployAll()">Deploy All</button>
      <button onclick="checkAll()">Check All Status</button>
      <span style="margin-left:12px;font-size:13px">
        <input type="checkbox" id="chk-configure" checked style="margin-right:4px">
        <label for="chk-configure">Send initial device configuration with script</label>
      </span>
    </div>
    <p class="hint" style="margin-bottom:8px">
      When checked, sets input to Switch mode and names it from the Notes field before deploying the script.
    </p>
    <table>
      <thead><tr>
        <th>MAC</th><th>IP</th><th>Zone</th><th>Notes</th><th>Status</th><th></th>
      </tr></thead>
      <tbody id="dep-body"></tbody>
    </table>
  </div>
  <div class="card">
    <div class="sh">Log</div>
    <div id="log-box" class="logbox"></div>
  </div>
</div>

<script>
let site = null, devices = [];

const DEBOUNCE_OPTIONS = [
  [60000,  '1 min'],
  [120000, '2 min'],
  [300000, '5 min'],
  [600000, '10 min'],
  [900000, '15 min'],
];

async function init() {
  const r = await get('/api/site');
  if (r.path) { site = r.site; renderAll(); }
  loadRecent();
  setupDrop();
}

function showTab(n) {
  document.querySelectorAll('.tab').forEach(t =>
    t.classList.toggle('active', t.textContent.trim().toLowerCase() === n));
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  document.getElementById('tab-' + n).classList.add('active');
}

async function get(path) { return (await fetch(path)).json(); }
async function post(path, body) {
  return (await fetch(path, {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify(body)
  })).json();
}
async function postRaw(path, data) {
  return (await fetch(path, {
    method:'POST', headers:{'Content-Type':'text/plain'}, body: data
  })).json();
}

function renderAll() {
  updateHeader();
  renderSiteTab();
  renderAssignments();
  renderDeployTable();
  // Clear stale import log
  const impLog = document.getElementById('imp-log');
  if (impLog) { impLog.innerHTML = ''; impLog.style.display = 'none'; }
  // Clear deploy log
  const logBox = document.getElementById('log-box');
  if (logBox) logBox.innerHTML = '';
}

function updateHeader() {
  if (!site) return;
  document.getElementById('site-info').textContent = site.site_name || 'Unnamed Site';
  document.getElementById('site-sub').textContent  = site.address   || '';
}

// ── Site ──────────────────────────────────────────────────────────
async function openSite() {
  const br = await get('/api/browse');
  if (!br.path) return;
  const r = await post('/api/site/open', {path: br.path});
  if (r.error) { alert('Error: ' + r.error); return; }
  location.reload();
}

async function newSite() {
  const name = prompt('Site name:'); if (!name) return;
  const addr = prompt('Address (optional):') || '';
  const br   = await get('/api/browse/save');
  if (!br.path) return;
  const r = await post('/api/site/new', {site_name: name, address: addr, path: br.path});
  if (r.error) { alert('Error: ' + r.error); return; }
  location.reload();
}

async function openRecent(path) {
  const r = await post('/api/site/open', {path});
  if (r.error) { alert('Error: ' + r.error); return; }
  location.reload();
}

async function loadRecent() {
  const r   = await get('/api/recent');
  const div = document.getElementById('recent-list');
  if (!r.recent || !r.recent.length) {
    div.innerHTML = '<span style="color:#999;font-size:12px">No recent files</span>';
    return;
  }
  div.innerHTML = r.recent.map(f => {
    const sp = f.path.replace(/\\/g,'\\\\').replace(/'/g,"\\'");
    return `<div class="recent-item">
      <span class="recent-name" onclick="openRecent('${sp}')">${esc(f.name)}</span>
      <span class="recent-path">${esc(f.path)}</span>
    </div>`;
  }).join('');
}

function toggleRecent() {
  const div = document.getElementById('recent-list');
  const btn = document.getElementById('recent-toggle');
  const hidden = div.style.display === 'none';
  div.style.display = hidden ? '' : 'none';
  btn.textContent   = hidden ? 'Hide' : 'Show';
}

function siteEdited() {
  if (!site) return;
  site.site_name = document.getElementById('sname').value;
  site.address   = document.getElementById('saddr').value;
  updateHeader();
}

async function saveSite() {
  if (!site) { alert('No site open.'); return; }
  const r = await post('/api/site/save', site);
  if (r.error) { alert('Save error: ' + r.error); return; }
  log('Site saved.', 'ok');
}

function renderSiteTab() {
  const has = !!site;
  document.getElementById('no-site').style.display      = has ? 'none' : '';
  document.getElementById('site-details').style.display = has ? ''     : 'none';
  if (!site) return;
  document.getElementById('sname').value = site.site_name || '';
  document.getElementById('saddr').value = site.address   || '';
  renderCMs();
}

// ── CoolMasters ───────────────────────────────────────────────────
function renderCMs() {
  const tb = document.getElementById('cm-body');
  tb.innerHTML = '';
  (site.coolmasters || []).forEach((cm, i) => {
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td><input value="${esc(cm.name)}" style="width:130px"
          onchange="site.coolmasters[${i}].name=this.value"></td>
      <td><input value="${esc(cm.mac)}" style="width:145px;font-family:monospace"
          onchange="site.coolmasters[${i}].mac=this.value.toUpperCase().replace(/[:\\-]/g,'')"></td>
      <td><input value="${esc(cm.ip)}" style="width:130px"
          onchange="site.coolmasters[${i}].ip=this.value"></td>
      <td><input value="${cm.port||10103}" style="width:55px"
          onchange="site.coolmasters[${i}].port=parseInt(this.value)"></td>
      <td colspan="5">
        <button onclick="loadZones(${i})">Load Zones</button>
        <button id="cmz-toggle-${i}" style="display:none;margin-left:6px" onclick="toggleZones(${i})">Hide</button>
        <span id="cmz${i}" style="font-size:12px;color:#555;margin-left:6px"></span>
        <div id="zones-${i}"></div>
      </td>
      <td><button onclick="removeCM(${i})">Remove</button></td>`;
    tb.appendChild(tr);
  });
}

function addCM() {
  site.coolmasters = site.coolmasters || [];
  site.coolmasters.push({name:'', mac:'', ip:'', port:10103});
  renderCMs();
}

function removeCM(i) {
  const cm = site.coolmasters[i];
  const affected = (site.assignments||[]).filter(a =>
    (a.coolmaster_mac||'').toUpperCase() === (cm.mac||'').toUpperCase()
  ).length;
  const msg = affected > 0
    ? `Remove CoolMaster "${cm.name || cm.mac}"?\n\nThis will also delete ${affected} assignment(s) linked to this CoolMaster.`
    : `Remove CoolMaster "${cm.name || cm.mac}"?`;
  if (!confirm(msg)) return;
  // Remove linked assignments
  site.assignments = (site.assignments||[]).filter(a =>
    (a.coolmaster_mac||'').toUpperCase() !== (cm.mac||'').toUpperCase()
  );
  site.coolmasters.splice(i, 1);
  renderCMs();
  renderAssignments();
  renderDeployTable();
}

async function loadZones(i) {
  const cm = site.coolmasters[i];
  if (!cm.ip) { alert('Enter an IP for this CoolMaster first.'); return; }
  document.getElementById('cmz'+i).textContent = 'Loading...';
  const r = await post('/api/coolmaster/zones', {ip:cm.ip, mac:cm.mac, port:cm.port||10103});
  if (r.error) {
    const isConnErr = r.error.includes('Connection') || r.error.includes('refused') || r.error.includes('retries') || r.error.includes('WinError') || r.error.includes('NewConnectionError') || r.error.includes('10061');
    const msg = isConnErr
      ? 'Cannot reach CoolMaster. If REST API is not enabled, connect via Telnet on port 10102 and run these two commands: (1) rest enable  (2) boot 2'
      : 'Error: ' + r.error;
    document.getElementById('cmz'+i).textContent = msg;
    return;
  }
  cm._zones = r.zones;
  cm._unit  = r.unit || 'F';
  document.getElementById('cmz'+i).textContent = r.zones.length + ' zones  |  °' + cm._unit;
  renderZones(i);
  renderAssignments();
}

function renderZones(i) {
  const cm  = site.coolmasters[i];
  const div = document.getElementById('zones-' + i);
  if (!div || !cm._zones || !cm._zones.length) return;
  const unit = cm._unit || 'F';
  div.innerHTML = `
    <table style="margin-top:8px">
      <thead><tr>
        <th>UID</th><th>State</th>
        <th>Setpoint °${unit}</th><th>Room Temp °${unit}</th>
        <th>Fan</th><th>Mode</th>
      </tr></thead>
      <tbody>
        ${cm._zones.map(z => `<tr>
          <td><b>${z.uid}</b></td>
          <td><span class="b ${z.on?'ok':'warn'}">${z.on?'ON':'OFF'}</span></td>
          <td>${z.setpoint}</td>
          <td>${z.roomtemp}</td>
          <td>${z.fan}</td>
          <td>${z.mode}</td>
        </tr>`).join('')}
      </tbody>
    </table>`;
    document.getElementById('cmz-toggle-' + i).style.display = '';
}

function toggleZones(i) {
  const div = document.getElementById('zones-' + i);
  const btn = document.getElementById('cmz-toggle-' + i);
  const hidden = div.style.display === 'none';
  div.style.display = hidden ? '' : 'none';
  btn.textContent   = hidden ? 'Hide' : 'Show';
}

function zonesFor(cmMac) {
  const cm = (site.coolmasters||[]).find(c =>
    c.mac.toUpperCase().replace(/[:\-]/g,'') === (cmMac||'').toUpperCase().replace(/[:\-]/g,''));
  return cm && cm._zones ? cm._zones : [];
}

// ── Devices ───────────────────────────────────────────────────────
async function discoverShellys() {
  const st = document.getElementById('disc-status');
  const tb = document.getElementById('dev-body');
  st.textContent = 'Scanning...';
  tb.innerHTML   = '<tr><td colspan="7">Scanning...</td></tr>';
  const r = await get('/api/shelly/discover');
  devices = r.devices || [];
  st.textContent = `Found ${devices.length} device(s)`;
  renderDevicesTable();
  renderAssignments();
}

async function refreshIPs() {
  const st = document.getElementById('disc-status');
  const tb = document.getElementById('dev-body');
  st.textContent = 'Flushing IPs and rescanning...';
  tb.innerHTML   = '<tr><td colspan="7">Refreshing...</td></tr>';
  const r = await get('/api/shelly/refresh');
  devices = r.devices || [];
  st.textContent = `Refresh complete — ${r.matched} matched, ${r.unmatched} not found`;
  // Update site assignments with new IPs
  if (site) {
    const r2 = await get('/api/site');
    if (r2.site) {
      site.assignments = r2.site.assignments;
    }
  }
  renderDevicesTable();
  renderAssignments();
  renderDeployTable();
}

function renderDevicesTable() {
  const tb = document.getElementById('dev-body');
  tb.innerHTML = '';
  if (!devices.length) {
    tb.innerHTML = '<tr><td colspan="7" style="color:#888">No devices found</td></tr>'; return;
  }
  const siteMacs    = new Set((site?.assignments||[]).map(a=>(a.shelly_mac||'').toUpperCase()));
  const assignedIPs = {};
  (site?.assignments||[]).forEach(a => {
    if (a.shelly_ip) assignedIPs[a.shelly_mac.toUpperCase()] = a.shelly_ip;
  });

  devices.forEach(d => {
    const assigned = siteMacs.has(d.mac.toUpperCase());
    // Three states: assigned+online, online but not assigned
    const statusBadge = assigned
      ? '<span class="b ok">Assigned \u2713</span>'
      : '<span class="b warn">Not in site</span>';
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td><a href="http://${d.ip}" target="_blank" style="color:#0078d7">${d.ip}</a></td>
      <td style="font-family:monospace">${d.mac}</td>
      <td>${d.model}</td>
      <td>${d.firmware}</td>
      <td>${statusBadge}</td>
      <td id="ds${d.mac}"><span class="b info">Unknown</span></td>
      <td><button onclick="chkDev('${d.ip}','${d.mac}')">Check</button></td>`;
    tb.appendChild(tr);
  });

  // Show assignments that were NOT found in this scan
  (site?.assignments||[]).forEach(a => {
    if (!a.shelly_mac) return;
    const found = devices.find(d => d.mac.toUpperCase() === a.shelly_mac.toUpperCase());
    if (!found) {
      const tr = document.createElement('tr');
      tr.style.opacity = '0.6';
      tr.innerHTML = `
        <td>${a.shelly_ip ? `<a href="http://${a.shelly_ip}" target="_blank" style="color:#aaa">${a.shelly_ip}</a>` : '<span style="color:#999">—</span>'}</td>
        <td style="font-family:monospace;color:#999">${a.shelly_mac}</td>
        <td style="color:#999">—</td>
        <td style="color:#999">—</td>
        <td><span class="b err">Offline</span></td>
        <td><span class="b none">—</span></td>
        <td></td>`;
      tb.appendChild(tr);
    }
  });
}

async function chkDev(ip, mac) {
  const c = document.getElementById('ds'+mac);
  if (c) c.innerHTML = '<span class="b info">Checking...</span>';
  const r = await post('/api/shelly/status', {ip});
  if (c) c.innerHTML = r.running
    ? '<span class="b ok">Running</span>'
    : '<span class="b err">Not Running</span>';
}

// ── Assignments ───────────────────────────────────────────────────
function renderAssignments() {
  if (!site) return;
  const tb   = document.getElementById('assign-body');
  tb.innerHTML = '';
  const list = site.assignments || [];
  document.getElementById('acount').textContent = `(${list.length})`;

  list.forEach((a, i) => {
    const ip     = resolveIp(a.shelly_mac);
    const online = devices.find(d => d.mac.toUpperCase() === (a.shelly_mac||'').toUpperCase());
    const presence = !a.shelly_mac ? '<span class="b none">—</span>'
                   : online        ? '<span class="b ok">Online</span>'
                   : ip            ? '<span class="b warn">Offline</span>'
                   :                 '<span class="b none">Unknown</span>';
    const cmOpts = (site.coolmasters||[]).map(cm =>
      `<option value="${cm.mac}" ${cm.mac===a.coolmaster_mac?'selected':''}>${esc(cm.name||cm.mac)}</option>`
    ).join('');
    const zlist  = zonesFor(a.coolmaster_mac);
    const zoneEl = zlist.length
      ? `<select style="width:90px" onchange="ua(${i},'uid',this.value)">
           <option value="">--</option>
           ${zlist.map(z=>`<option value="${z.uid}" ${z.uid===a.uid?'selected':''}>${z.uid}</option>`).join('')}
         </select>`
      : `<input value="${esc(a.uid)}" style="width:90px" placeholder="L1.100"
             onchange="ua(${i},'uid',this.value)">`;

    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td style="font-family:monospace;font-size:12px">
        <input value="${esc(a.shelly_mac)}" style="width:130px;font-family:monospace;font-size:12px"
               onchange="ua(${i},'shelly_mac',this.value.toUpperCase().replace(/[:\\-]/g,''))">
      </td>
      <td style="font-size:12px;color:#555">${ip}</td>
      <td>${presence}</td>
      <td>
        <select style="width:120px"
            onchange="ua(${i},'coolmaster_mac',this.value);renderAssignments()">
          <option value="">--</option>${cmOpts}
        </select>
      </td>
      <td>${zoneEl}</td>
      <td>
        <select style="width:80px" onchange="ua(${i},'input_id',parseInt(this.value))"
                title="0 = SW terminal (mains-referenced)\n1 = Plus Add-on (low voltage)">
          <option value="0" ${a.input_id===0?'selected':''}>0 SW</option>
          <option value="1" ${a.input_id===1?'selected':''}>1 Addon</option>
        </select>
      </td>
      <td>${dbSel(i,'debounce_open_ms',a.debounce_open_ms)}</td>
      <td>${dbSel(i,'debounce_close_ms',a.debounce_close_ms)}</td>
      <td style="text-align:center">
        <input type="checkbox" ${a.restore_on_close?'checked':''}
               onchange="ua(${i},'restore_on_close',this.checked)">
      </td>
      <td>
        <input type="number" value="${a.restore_setpoint??''}" placeholder="none"
               style="width:60px"
               onchange="ua(${i},'restore_setpoint',this.value===''?null:parseFloat(this.value))">
      </td>
      <td>
        <input value="${esc(a.notes)}" style="width:110px"
               onchange="ua(${i},'notes',this.value)">
      </td>
      <td><button onclick="rmAssign(${i})">✕</button></td>`;
    tb.appendChild(tr);
  });
}

function dbSel(i, f, val) {
  const opts = DEBOUNCE_OPTIONS
    .map(([v,t]) => `<option value="${v}" ${val===v?'selected':''}>${t}</option>`)
    .join('');
  return `<select style="width:80px" onchange="ua(${i},'${f}',parseInt(this.value))">${opts}</select>`;
}

function resolveIp(mac) {
  if (!mac) return '';
  const d = devices.find(d => d.mac.toUpperCase() === mac.toUpperCase());
  if (d) return d.ip;
  const a = (site?.assignments||[]).find(a => (a.shelly_mac||'').toUpperCase() === mac.toUpperCase());
  return a?.shelly_ip || '';
}

function ua(i, k, v) { if (site?.assignments[i]) site.assignments[i][k] = v; }

function addAssign() {
  if (!site) { alert('Open a site first.'); return; }
  site.assignments = site.assignments || [];
  site.assignments.push({
    shelly_mac:'', shelly_ip:'',
    coolmaster_mac: site.coolmasters[0]?.mac || '',
    uid:'', input_id:0,
    debounce_open_ms:300000, debounce_close_ms:300000,
    restore_on_close:true, restore_setpoint:null,
    notes:'', nc_wiring:true,
  });
  renderAssignments();
}

function rmAssign(i) { site.assignments.splice(i,1); renderAssignments(); renderDeployTable(); }

// ── CSV ───────────────────────────────────────────────────────────
async function importCSV(input) {
  const file = input.files[0]; if (!file) return;
  if (!site) { alert('Open a site first.'); return; }
  const r = await postRaw('/api/import/csv', await file.arrayBuffer());
  showImportLog(r.log || []);
  if (r.ok) { site.assignments = r.assignments; renderAssignments(); renderDeployTable(); }
  input.value = '';
}

function showImportLog(lines) {
  const div = document.getElementById('imp-log');
  div.style.display = '';
  div.innerHTML = '';
  lines.forEach((l, idx) => {
    const d = document.createElement('div');
    d.className = idx===0 ? 'linfo'
                : l.includes('ERROR')||l.includes('SKIP') ? 'lerr'
                : l.includes('WARN') ? 'lwarn' : 'lok';
    d.textContent = l;
    div.appendChild(d);
  });
  div.scrollTop = 0;
}

function dlTemplate() {
  const a = document.createElement('a');
  a.href = '/api/csv_template'; a.download = 'mapping_template.csv'; a.click();
}

function exportCSV() {
  if (!site || !(site.assignments||[]).length) {
    alert('No assignments to export.'); return;
  }
  const a = document.createElement('a');
  a.href = '/api/export/csv'; a.click();
}

function dlReadme() {
  const a = document.createElement('a');
  a.href = '/api/readme'; a.download = 'mapping_instructions.txt'; a.click();
}

// ── Deploy ────────────────────────────────────────────────────────
function renderDeployTable() {
  const tb = document.getElementById('dep-body');
  tb.innerHTML = '';
  if (!site) return;
  (site.assignments||[]).forEach((a, i) => {
    const ip = resolveIp(a.shelly_mac) || a.shelly_ip || '—';
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td style="font-family:monospace;font-size:12px">${a.shelly_mac||'—'}</td>
      <td>${ip}</td>
      <td>${a.uid||'—'}</td>
      <td style="font-size:12px;color:#555">${a.notes||''}</td>
      <td id="ds${i}"><span class="b none">Not deployed</span></td>
      <td><button onclick="deploySingle(${i})">Deploy</button></td>`;
    tb.appendChild(tr);
  });
}

async function deploySingle(i) {
  if (!site) return;
  const a  = site.assignments[i];
  const ip = resolveIp(a.shelly_mac) || a.shelly_ip || '';
  if (!ip)    { setStat(i,'err','No IP');   log(`${a.shelly_mac}: No IP — Discover first`,'err'); return; }
  if (!a.uid) { setStat(i,'err','No Zone'); log(`${a.shelly_mac}: No zone assigned`,'err');        return; }
  setStat(i,'info','Deploying...');
  log(`Deploying → ${ip} (${a.shelly_mac}) zone ${a.uid}...`,'info');
  const configure = document.getElementById('chk-configure')?.checked || false;
  const r = await post('/api/shelly/deploy', {assignment: Object.assign({},a,{shelly_ip:ip}), configure});
  (r.log||[]).forEach(l => log('  '+l,'info'));
  if (r.success) { setStat(i,'ok','Running'); log(`SUCCESS: ${ip} zone ${a.uid}`,'ok'); }
  else           { setStat(i,'err','Failed'); log(`FAILED: ${ip} — ${r.error||'unknown'}`,'err'); }
}

async function deployAll() {
  renderDeployTable();
  for (let i=0; i<(site?.assignments||[]).length; i++) await deploySingle(i);
}

async function checkAll() {
  if (!site) return;
  for (let i=0; i<site.assignments.length; i++) {
    const a  = site.assignments[i];
    const ip = resolveIp(a.shelly_mac) || a.shelly_ip || '';
    if (!ip) { setStat(i,'warn','No IP'); continue; }
    setStat(i,'info','Checking...');
    const r = await post('/api/shelly/status', {ip});
    setStat(i, r.running?'ok':'err', r.running?'Running':'Not Running');
  }
}

function setStat(i, cls, txt) {
  const c = document.getElementById('ds'+i);
  if (c) c.innerHTML = `<span class="b ${cls}">${txt}</span>`;
}

// ── Log ───────────────────────────────────────────────────────────
function log(text, cls) {
  const box  = document.getElementById('log-box');
  const line = document.createElement('div');
  line.className  = 'l'+(cls||'info');
  line.textContent = new Date().toLocaleTimeString()+'  '+text;
  box.appendChild(line);
  box.scrollTop = box.scrollHeight;
}

// ── Drag-drop CSV ─────────────────────────────────────────────────
function setupDrop() {
  const ov = document.getElementById('drop');
  document.addEventListener('dragover', e => { e.preventDefault(); ov.style.display='flex'; });
  document.addEventListener('dragleave', e => { if (!e.relatedTarget) ov.style.display='none'; });
  document.addEventListener('drop', async e => {
    e.preventDefault(); ov.style.display='none';
    const f = e.dataTransfer.files[0];
    if (!f || !f.name.endsWith('.csv')) return;
    if (!site) { alert('Open a site first.'); return; }
    showTab('assign');
    const r = await postRaw('/api/import/csv', await f.arrayBuffer());
    showImportLog(r.log||[]);
    if (r.ok) { site.assignments=r.assignments; renderAssignments(); renderDeployTable(); }
  });
}

function esc(s) {
  return (s||'').replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/</g,'&lt;');
}

init();
</script>
</body>
</html>"""

# =============================================================================
# Main
# =============================================================================
PORT = 7779

def main():
    server = HTTPServer(("127.0.0.1", PORT), Handler)
    print(f"ShellyCool running at http://127.0.0.1:{PORT}")
    print("Press Ctrl+C to stop.\n")
    threading.Timer(0.8, lambda: webbrowser.open(f"http://127.0.0.1:{PORT}")).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")

if __name__ == "__main__":
    main()
