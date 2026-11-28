"""
netstat.py — live Wi-Fi and internet status for the header readout.

wifi():     what the radio is actually doing, not just what WIFI_MODE says.
            STA: connected SSID / signal / IP from `iw dev wlan0 link`.
            AP:  whether hostapd is really running on the AP interface, and
                 how many clients are associated.
internet(): reachability, probed in a background thread and cached, so the
            status poll never blocks on a slow or dead network.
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
DNS_NAME = "www.unitree.com"
MAX_AGE = 30          # seconds before a cached internet result is re-probed

_lock = threading.Lock()
_net = {"result": None, "at": 0.0, "busy": False}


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


def wifi(root=""):
    st = network.status(root)
    mode = st.get("mode") or "UNSET"
    out = {"mode": mode, "state": "off", "ssid": "", "signal_dbm": None,
           "ip": "", "clients": None, "iface": None}
    if mode == "STA":
        out["iface"] = STA_IFACE
        rc, link = _run(["iw", "dev", STA_IFACE, "link"])
        if rc == 0 and "Connected to" in link:
            m = re.search(r"SSID:\s*(.+)", link)
            s = re.search(r"signal:\s*(-?\d+)\s*dBm", link)
            out.update(state="connected", ssid=m.group(1).strip() if m else "",
                       signal_dbm=int(s.group(1)) if s else None, ip=_ipv4(STA_IFACE))
        else:
            out.update(state="disconnected", ssid=st.get("sta_ssid") or "")
    elif mode == "AP":
        iface = _ap_iface(root)
        out.update(iface=iface, ssid=st.get("ap_ssid") or "")
        running = _run(["pgrep", "-x", "hostapd"])[0] == 0
        rc, info = _run(["iw", "dev", iface, "info"])
        is_ap = rc == 0 and re.search(r"type\s+AP", info) is not None
        if running and is_ap:
            rc, sta = _run(["iw", "dev", iface, "station", "dump"])
            out.update(state="ap", ip=_ipv4(iface),
                       clients=len(re.findall(r"^Station ", sta, re.M)) if rc == 0 else None)
        else:
            out["state"] = "ap_down"
    return out


def _default_route():
    rc, out = _run(["ip", "-4", "route", "show", "default"])
    m = re.search(r"dev\s+(\S+)", out) if rc == 0 else None
    return m.group(1) if m else ""


def _probe():
    res = {"online": False, "latency_ms": None, "via": _default_route(), "dns": None}
    if res["via"]:
        for host, port in PROBES:
            t0 = time.monotonic()
            try:
                with socket.create_connection((host, port), timeout=1.5):
                    res.update(online=True, latency_ms=round((time.monotonic() - t0) * 1000))
                    break
            except OSError:
                continue
        try:
            socket.getaddrinfo(DNS_NAME, 443)
            res["dns"] = True
        except OSError:
            res["dns"] = False
    with _lock:
        _net.update(result=res, at=time.time(), busy=False)


def internet():
    """Last known reachability; starts a re-probe in the background when stale.
    {online, latency_ms, via, dns, age} — online is None until the first probe ends."""
    with _lock:
        stale = time.time() - _net["at"] > MAX_AGE
        if stale and not _net["busy"]:
            _net["busy"] = True
            threading.Thread(target=_probe, daemon=True).start()
        res = dict(_net["result"] or {"online": None, "latency_ms": None, "via": "", "dns": None})
        res["age"] = round(time.time() - _net["at"]) if _net["at"] else None
    return res
