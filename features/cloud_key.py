"""
cloud_key.py — fetch this robot's app-pairing AES key from the Unitree cloud.

The Unitree app reads `dev.key` from `device/bind/list` and encrypts Bluetooth
Wi-Fi setup with it. That key is fixed per serial number at the robot's first
registration, so the reliable fix after a reflash is to copy it onto the robot
(see aes_key.py). This module logs in to the cloud the way the app does (or uses
a token you already have), finds the entry whose serial number matches this
robot, and returns its key.

Credentials are used for this one request and never stored or logged. Accounts
are per region (global vs China) and per app family (Go2 app vs Explorer app for
G1/R1), so "auto" tries the global region first, then China.

Stdlib only. Some cloud responses are AES-128-CFB encrypted instead of JSON; those
are decrypted with the system `openssl` binary.
"""
import hashlib
import json
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

SIGN_SECRET = "XyvkwK45hp5PHfA8"                 # app request signing (AppSign)
BODY_KEY = "df98b715d5c6ed2b25817b6f2554124a"     # AES-128-CFB response key / iv
BODY_IV = "2841ae97419c2973296a0d4bdfe19a4f"
HOSTS = {"global": "global-robot-api.unitree.com", "cn": "robot-api.unitree.com"}
APP_NAME = {"Go2": "Go2", "G1": "B2", "R1": "B2"}  # Explorer app = "B2"
OK = 100


class CloudError(Exception):
    pass


def _md5(s):
    return hashlib.md5(s.encode()).hexdigest()


def _headers(token, app_name):
    ts = str(int(time.time() * 1000))
    nonce = uuid.uuid4().hex
    return {
        "AppTimezone": "UTC", "AppVersion": "2.0.0", "AppLocale": "en_US",
        "AppTimestamp": ts, "AppNonce": nonce, "AppSign": _md5(SIGN_SECRET + ts + nonce),
        "Channel": "release", "Token": token or "", "AppName": app_name,
        "DeviceId": "Samsung|Samsung|SM-S931B|s24|14|34", "DevicePlatform": "Android",
        "DeviceModel": "SM-S931B", "SystemVersion": "34", "User-Agent": "okhttp/4.11.0",
    }


def _decode(body):
    try:
        return json.loads(body)
    except ValueError:
        pass
    try:  # AES-128-CFB body (newer app endpoints)
        p = subprocess.run(["openssl", "enc", "-d", "-aes-128-cfb", "-K", BODY_KEY, "-iv", BODY_IV],
                           input=body, capture_output=True, timeout=10)
        if p.returncode == 0:
            return json.loads(p.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    raise CloudError("could not decode the cloud's reply")


def _call(region, method, path, params=None, token="", app_name="Go2", timeout=15):
    url = f"https://{HOSTS[region]}/{path}"
    data = None
    if params and method == "GET":
        url += "?" + urllib.parse.urlencode(params)
    elif params:
        data = urllib.parse.urlencode(params).encode()
    h = _headers(token, app_name)
    if data is not None:
        h["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return _decode(r.read())
    except urllib.error.HTTPError as e:
        raise CloudError(f"cloud returned HTTP {e.code}")
    except (urllib.error.URLError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise CloudError(f"cannot reach {HOSTS[region]} ({reason}) — does the robot have internet?")


def _ok(resp, what):
    if resp.get("code") != OK:
        msg = resp.get("errorMsg") or resp.get("msg") or f"code {resp.get('code')}"
        if resp.get("code") == 1001:
            msg = "token invalid or expired"
        raise CloudError(f"{what}: {msg}")
    return resp.get("data")


def login(email, password, region, app_name):
    data = _ok(_call(region, "POST", "login/email",
                     {"email": email, "password": _md5(password)}, app_name=app_name), "login failed")
    token = (data or {}).get("accessToken")
    if not token:
        raise CloudError("login failed: no access token in the reply")
    return token


def _find_key(sn, token, region, app_name):
    devices = _ok(_call(region, "GET", "device/bind/list", token=token, app_name=app_name),
                  "device list") or []
    for d in devices:
        if (d.get("sn") or "").strip().upper() == sn.strip().upper():
            key = (d.get("key") or "").strip().lower()
            if not re.fullmatch(r"[0-9a-f]{32}", key):
                raise CloudError(f"{sn} is bound to this account but the cloud has no AES key for it yet "
                                 "(pair it once from the Unitree app)")
            return {"key": key, "alias": d.get("alias") or "", "region": region}
    return None


def fetch_key(sn, platform, region="auto", email="", password="", token=""):
    """Return {key, alias, region} for robot `sn`. Raises CloudError."""
    if not sn:
        raise CloudError("this robot's serial number is unknown")
    if not token and not (email and password):
        raise CloudError("enter your Unitree account e-mail and password, or a token")
    app_name = APP_NAME.get(platform, "Go2")
    regions = ["global", "cn"] if region == "auto" else [region]
    if any(r not in HOSTS for r in regions):
        raise CloudError("region must be auto, global or cn")
    errors = []
    for r in regions:
        try:
            tok = token or login(email, password, r, app_name)
            found = _find_key(sn, tok, r, app_name)
            if found:
                return found
            errors.append(f"{r}: {sn} is not in this account's robots")
        except CloudError as e:
            errors.append(f"{r}: {e}")
    raise CloudError("; ".join(errors))
