"""
toggles.py — two robot-wide switches, changed in Settings → Robot (Status shows their state).

internet  UI label "STA-T", after the app's remote connection mode (next to STA-L = same
          Wi-Fi and AP = robot hotspot). The robot's link to the Unitree cloud ("remote connection"). File
          /unitree/etc/remote_connection/RemoteConnectionEnabled holds ON or OFF;
          btgatt-server creates it as OFF on first boot and the app's Bluetooth
          setup can change it. robot_state only connects to the cloud MQTT broker
          when it is ON ("remote host is disbled" otherwise), and the WebRTC client
          refuses remote (non-LAN) offers. With it OFF the app shows the robot as
          offline. robot_state watches the file (inotify): on a change it exits,
          master_service restarts it and it (dis)connects within seconds, so a plain
          write is enough (verified). The app does the same through the rm_con API
          (webrtc_bridge writes this file, enable_status 2=ON / 1=OFF). Values are
          written exactly as btgatt-server does: b"ON" / b"OFF".

ota       The Unitree update agent (master_service service ota_box, binary ota_boxed),
          the same switch as the app's "OTA" toggle. The app sends robot_state
          SERVER_STATE_SWITCH {"name":"ota_box","switch":1|0}, which starts/stops the
          service through master_service; here that is done directly with mscli.
          ON = running (updates can be installed from the app), OFF = stopped. Like
          the app's switch it is runtime only: robot_state stops ota_box at every
          boot except the very first one after a flash.

Both are hidden (available=False) on firmware that lacks the file/binary.
"""
import os
import stat
import subprocess

REMOTE_FILE = "unitree/etc/remote_connection/RemoteConnectionEnabled"
OTA_DAEMON = "unitree/ota/engine/ota_boxed"
OTA_SERVICE = "unitree/etc/master_service/service/ota_box"
MSCLI = "/unitree/sbin/mscli"


def _p(root, rel):
    return os.path.join(root or "/", rel)


def _real(root):
    return (root or "/") == "/"


def _run(args, timeout=60):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return r.returncode
    except (OSError, subprocess.TimeoutExpired):
        return 1


def internet(root="/"):
    p = _p(root, REMOTE_FILE)
    out = {"available": os.path.isdir(os.path.dirname(p)), "on": None}
    try:
        with open(p, "rb") as f:
            out["on"] = f.read(8).rstrip(b"\0\r\n ").upper() == b"ON"
    except OSError:
        if out["available"]:
            out["on"] = False          # btgatt-server's default when the file is missing
    return out


def set_internet(on, root="/", log=print):
    st = internet(root)
    if not st["available"]:
        raise ValueError("this firmware has no remote-connection setting")
    p = _p(root, REMOTE_FILE)
    # write IN PLACE (truncate + write), like btgatt-server / `printf > file`: robot_state
    # watches this inode with inotify; a temp-file rename would swap the inode and the
    # change could go unnoticed until the next boot.
    with open(p, "wb") as f:
        f.write(b"ON" if on else b"OFF")
    try:
        os.chmod(p, 0o664)
    except OSError:
        pass
    log(f"remote connection (Unitree cloud) set {'ON' if on else 'OFF'}; robot_state picks it up by itself")
    return internet(root)


def _ota_running():
    want = "/" + OTA_DAEMON
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                if f.read().split(b"\0")[0].decode(errors="replace") == want:
                    return True
        except OSError:
            continue
    return False


def ota(root="/"):
    if not (os.path.isfile(_p(root, OTA_DAEMON)) and os.path.isfile(_p(root, OTA_SERVICE))):
        return {"available": False, "on": None}
    return {"available": True, "on": _ota_running() if _real(root) else False}


def set_ota(on, root="/", log=print):
    st = ota(root)
    if not st["available"]:
        raise ValueError("this firmware has no OTA agent (ota_box)")
    if not _real(root):
        return st
    p = _p(root, OTA_DAEMON)
    if on and not os.stat(p).st_mode & stat.S_IXUSR:
        # the init script skips a non-executable daemon (`test -x`); repair it first
        os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        log("restored the execute bit on ota_boxed")
    rc = _run([MSCLI, "startservice" if on else "stopservice", "ota_box"])
    log(f"{'started' if on else 'stopped'} ota_box (mscli rc={rc})")
    import time
    for _ in range(15):                      # let the daemon come up / go away
        if _ota_running() == on:
            break
        time.sleep(0.2)
    return ota(root)


def status(root="/"):
    return {"internet": internet(root), "ota": ota(root)}
