"""
aes_key.py — the Bluetooth / app-pairing AES-128 key (Go2 network_manager 2.x).

btgatt-server keeps a 16-byte raw key in /unitree/etc/key/aes_key.bin and
generates a random one at first boot when the file is missing. The Unitree app
encrypts the Bluetooth Wi-Fi setup with the key the CLOUD stores for the robot's
serial number (`dev.key` in `device/bind/list`). That cloud key is fixed at the
robot's first registration and cannot be changed (unbind + rebind keeps it), so
after a reflash the robot must be given the cloud key back, or app pairing fails
with "decrypt failed" in the btgatt-server log.

Two programs read it: btgatt-server (Bluetooth Wi-Fi setup) re-reads it on every
request, but xfkTon (service webrtc_signal_server, the app's local WebRTC
connection) loads it once at start, so it is restarted after a change, otherwise
the app keeps failing ("robot offline") until the next reboot. Older firmware
(e.g. Go2 1.1.11, network_manager < 2.0) has no key file at all; nothing is
written there. The previous key is always kept as a timestamped backup.
"""
import os
import re
import subprocess
import time

REL_PATH = "unitree/etc/key/aes_key.bin"
KEY_LEN = 16
MSCLI = "/unitree/sbin/mscli"
# services that cache the key in memory and must reload it after a change
RELOAD_SERVICES = ("webrtc_signal_server",)


def _path(root="/"):
    return os.path.join(root or "/", REL_PATH)


def normalize(text):
    """'6D:56 c3-c9…' -> '6d56c3c9…' (32 lowercase hex chars) or raise ValueError."""
    s = re.sub(r"[\s:\-]", "", (text or "").strip().lower())
    if s.startswith("0x"):
        s = s[2:]
    if re.search(r"[^0-9a-f]", s):
        raise ValueError("the key may only contain hex characters 0-9 and a-f")
    if len(s) != KEY_LEN * 2:
        raise ValueError(f"the key must be exactly {KEY_LEN * 2} hex characters "
                         f"({KEY_LEN} bytes), got {len(s)}")
    if s == "0" * (KEY_LEN * 2):
        raise ValueError("an all-zero key is not valid")
    return s


PENDING_SECS = 240        # btgatt-server makes the key ~1 min after boot on a fresh flash


def _uptime():
    try:
        with open("/proc/uptime") as f:
            return float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def read(root="/"):
    """{path, present, pending, hex, error} for the key file. pending = no file
    yet but the robot only just booted: btgatt-server generates it shortly after
    boot on a fresh flash, so it is not (yet) a firmware without a key."""
    p = _path(root)
    out = {"path": "/" + REL_PATH, "present": False, "pending": False, "hex": None, "error": None}
    try:
        with open(p, "rb") as f:
            data = f.read(KEY_LEN + 1)
    except FileNotFoundError:
        up = _uptime()
        out["pending"] = bool(root in ("", "/") and up is not None and up < PENDING_SECS)
        return out
    except OSError as e:
        out["error"] = f"cannot read: {e.strerror or e}"
        return out
    out["present"] = True
    if len(data) != KEY_LEN:
        out["error"] = f"unexpected size {len(data)} bytes (expected {KEY_LEN})"
    out["hex"] = data[:KEY_LEN].hex()
    return out


def write(text, root="/", log=print):
    """Install a new key: validate, back up the current file, write atomically.
    Returns {hex, previous, backup}."""
    new = normalize(text)
    p = _path(root)
    d = os.path.dirname(p)
    cur = read(root)
    if not cur["present"] and cur["pending"]:
        raise ValueError("the robot hasn't generated its pairing key yet (it does that within a "
                         "minute or two of booting after a flash); try again shortly")
    if not cur["present"]:
        raise ValueError(f"this firmware has no AES key file (/{REL_PATH}); "
                         "its app pairing does not use one, so nothing was written")
    backup = None
    if cur["present"]:
        if cur["hex"] == new and not cur["error"]:
            log("the robot already has this key; nothing changed")
            return {"hex": new, "previous": cur["hex"], "backup": None, "unchanged": True}
        backup = f"{p}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        with open(p, "rb") as src, open(backup, "wb") as dst:
            dst.write(src.read())
        log(f"previous key {cur['hex']} saved as {os.path.basename(backup)}")
    tmp = p + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o664)
    try:
        os.write(fd, bytes.fromhex(new))
        os.fchmod(fd, 0o664)                 # stock btgatt-server file mode
        if os.geteuid() == 0:
            os.fchown(fd, 0, 0)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, p)
    dfd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)
    log(f"AES key set to {new}")
    reloaded = reload_consumers(root, log)
    return {"hex": new, "previous": cur["hex"], "reloaded": reloaded,
            "backup": os.path.basename(backup) if backup else None, "unchanged": False}


def reload_consumers(root="/", log=print):
    """Restart the services that cache the key (real robot only)."""
    done = []
    if (root or "/") != "/" or not os.path.exists(MSCLI):
        return done
    for name in RELOAD_SERVICES:
        if not os.path.exists(f"/unitree/etc/master_service/service/{name}"):
            continue
        try:
            r = subprocess.run([MSCLI, "restartservice", name], capture_output=True, text=True, timeout=60)
            ok = r.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        log(f"{'restarted' if ok else 'could not restart'} {name} so the app connection uses the new key")
        if ok:
            done.append(name)
    return done
