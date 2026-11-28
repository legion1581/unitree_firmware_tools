"""
netstat.py — live Wi-Fi and internet status for the header readout.

wifi():     what the radios are actually doing, not just what WIFI_MODE says.
            The Go2 can run both at once: a client link on wlan0 (STA) and its
            own hotspot on the AP interface (hostapd). The STA link is checked
            whatever the mode file says, because it is the robot's uplink; the
            AP is reported alongside it (`ap`) so the UI can mention both.
internet(): reachability, probed in a background thread and cached, so the
            status poll never blocks on a slow or dead network. The cache is
            dropped as soon as the default route changes (e.g. AP -> STA), and
            internet(force=True) re-probes now for the header's "re-check".
"""
import os
import re
import socket
import subprocess
import threading
import time

from features import network

STA_IFACE = "wlan0"
# Several well-known resolvers so one blocked/unreachable host (e.g. in CN)
# doesn't read as "offline". TCP connect only: works without ICMP.
PROBES = (("1.1.1.1", 443), ("8.8.8.8", 53), ("223.5.5.5", 53), ("114.114.114.114", 53))
PROBE_TIMEOUT = 1.5   # per host; hosts are tried in parallel, so this bounds the probe
DNS_NAME = "www.unitree.com"
DNS_TIMEOUT = 2.0
MAX_AGE = 15          # seconds before a cached internet result is re-probed
FORCE_WAIT = 4.0      # how long a forced check waits for the probe to finish

_lock = threading.Lock()
_net = {"result": None, "at": 0.0, "busy": False, "done": None}


def _run(args, timeout=3):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""


def _ipv4(iface):
    rc, out = _run(["ip", "-4", "-o", "addr", "show", iface])
    m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", out) if rc == 0 else None
    return m.group(1) if m else ""


def _ap_iface(root=""):
    """The interface hostapd serves (ap_connect's runtime conf, then the system conf)."""
    d = network._nmdir(root)
    paths = ([os.path.join(d, "ap_connect", "runtime", "hostapd.conf")] if d else []) \
        + [root + network.HOSTAPD_CONF]
    for p in paths:
        try:
            for line in open(p):
                if line.startswith("interface="):
                    return line.split("=", 1)[1].strip()
        except OSError:
            continue
    return "wlan1"


def _sta_link():
    """wlan0's client link: {ssid, signal_dbm, ip} when connected, else None."""
    rc, link = _run(["iw", "dev", STA_IFACE, "link"])
    if rc != 0 or "Connected to" not in link:
        return None
    m = re.search(r"SSID:\s*(.+)", link)
    s = re.search(r"signal:\s*(-?\d+)\s*dBm", link)
    return {"ssid": m.group(1).strip() if m else "",
            "signal_dbm": int(s.group(1)) if s else None, "ip": _ipv4(STA_IFACE)}


def _ap_live(iface, fallback_ssid=""):
    """The hotspot: {iface, ssid, clients, ip} when hostapd really serves it, else None."""
    if _run(["pgrep", "-x", "hostapd"])[0] != 0:
        return None
    rc, info = _run(["iw", "dev", iface, "info"])
    if rc != 0 or not re.search(r"type\s+AP", info):
        return None
    m = re.search(r"^\s*ssid\s+(.+)$", info, re.M)   # the SSID on air, not the conf file
    rc, sta = _run(["iw", "dev", iface, "station", "dump"])
    return {"iface": iface, "ssid": m.group(1).strip() if m else fallback_ssid,
            "clients": len(re.findall(r"^Station ", sta, re.M)) if rc == 0 else None,
            "ip": _ipv4(iface)}


def wifi(root=""):
    st = network.status(root)
    mode = st.get("mode") or "UNSET"
    out = {"mode": mode, "state": "off", "ssid": "", "signal_dbm": None,
           "ip": "", "clients": None, "iface": None, "ap": None}
    sta = _sta_link()
    ap_iface = _ap_iface(root)
    ap = _ap_live(ap_iface, st.get("ap_ssid") or "")
    if sta:                                   # connected client link = the uplink
        out.update(state="connected", iface=STA_IFACE, **sta)
        out["ap"] = ap                        # hotspot still up next to it?
    elif mode == "STA":
        out.update(state="disconnected", iface=STA_IFACE, ssid=st.get("sta_ssid") or "")
        out["ap"] = ap
    elif ap:
        out.update(state="ap", iface=ap["iface"], ssid=ap["ssid"],
                   clients=ap["clients"], ip=ap["ip"])
    elif mode == "AP":
        out.update(state="ap_down", iface=ap_iface, ssid=st.get("ap_ssid") or "")
    return out


def _default_route():
    rc, out = _run(["ip", "-4", "route", "show", "default"])
    m = re.search(r"dev\s+(\S+)", out) if rc == 0 else None
    return m.group(1) if m else ""


def _tcp_any():
    """Connect to every probe host at once; the first answer wins. -> latency ms or None."""
    hit = {"ms": None}
    first = threading.Event()

    def one(host, port):
        t0 = time.monotonic()
        try:
            with socket.create_connection((host, port), timeout=PROBE_TIMEOUT):
                ms = round((time.monotonic() - t0) * 1000)
                with _lock:
                    if hit["ms"] is None:
                        hit["ms"] = ms
                first.set()
        except OSError:
            pass

    ts = [threading.Thread(target=one, args=p, daemon=True) for p in PROBES]
    for t in ts:
        t.start()
    deadline = time.monotonic() + PROBE_TIMEOUT + 0.3
    while not first.is_set() and time.monotonic() < deadline and any(t.is_alive() for t in ts):
        first.wait(0.05)
    return hit["ms"]


def _dns_ok():
    """getaddrinfo has no timeout and can hang on a dead resolver: bound it with a thread."""
    res = {"ok": False}

    def look():
        try:
            socket.getaddrinfo(DNS_NAME, 443)
            res["ok"] = True
        except OSError:
            pass

    t = threading.Thread(target=look, daemon=True)
    t.start()
    t.join(DNS_TIMEOUT)
    return res["ok"]


def _probe(done):
    res = {"online": False, "latency_ms": None, "via": _default_route(), "dns": None}
    try:
        if res["via"]:
            ms = _tcp_any()
            if ms is not None:
                res.update(online=True, latency_ms=ms)
            res["dns"] = _dns_ok()
    finally:
        with _lock:
            _net.update(result=res, at=time.time(), busy=False)
        done.set()


def internet(force=False):
    """Reachability {online, latency_ms, via, dns, age}; online is None while unknown.

    Re-probes in the background when the result is older than MAX_AGE, when the
    default route changed since it was taken (so switching AP -> STA reads
    "checking" at once instead of a stale "offline"), or when force=True — then
    it also waits (up to FORCE_WAIT) for the probe and returns the fresh result.
    """
    via_now = _default_route()
    with _lock:
        cached = _net["result"]
        moved = cached is not None and cached.get("via") != via_now
        stale = moved or time.time() - _net["at"] > MAX_AGE
        if (stale or force) and not _net["busy"]:
            _net["busy"] = True
            _net["done"] = threading.Event()
            threading.Thread(target=_probe, args=(_net["done"],), daemon=True).start()
        done = _net["done"]
    if force and done is not None:
        done.wait(FORCE_WAIT)
    with _lock:
        cached = _net["result"]
        if cached is None or cached.get("via") != via_now:
            # nothing yet, or taken on a different route: don't show a stale verdict
            res = {"online": None, "latency_ms": None, "via": via_now, "dns": None}
        else:
            res = dict(cached)
        res["age"] = round(time.time() - _net["at"]) if _net["at"] else None
        res["checking"] = bool(_net["busy"])
    return res
