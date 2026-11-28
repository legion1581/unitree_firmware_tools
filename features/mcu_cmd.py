"""
mcu_cmd.py — Go2 SoC -> MCU commands: switch the robot off at the battery, and
drive the status RGB LED. GO2 ONLY: G1 and R1 MCUs use different frames, so
callers must check the platform first (flash.arm(..., mcu=True) only on a Go2). Both ride the same 84-byte command frame on
/dev/GBUNICH7 that basic_service normally sends.

Status LED (MCU 0x08006384, verified on a Go2 by eye): command byte 3 = mode,
byte 4 = effect (1 = breathing for modes 13..18). Modes 13 red, 14 yellow,
15 blue, 16 green, 17 cyan, 18 purple, 19 off. The MCU keeps the last mode when
frames stop, so a blink is just alternating colour / off frames.

Battery off:

`poweroff` on the Go2 only halts the SoC: the battery keeps the rest of the robot
powered. A real power-off is a BMS "off" command, which the SoC hands to the MCU on
/dev/GBUNICH7 and the MCU relays to the battery over its BMS UART. basic_service
does this itself (sendDatabmsoff) for the power-button path and for charger over-
temperature; we reproduce its frames byte for byte so the flash pivot can switch
the robot off when basic_service is long gone.

Wire format (verified against captured basic_service frames, and live on a Go2):
  SoC -> MCU command, 84 bytes, raw 3 Mbaud:
    [0..1] FE FD   [3] 02 (status-LED mode, as in every normal frame)
    [0x10] A5      bms_off_request (basic_service's own trigger byte)
    [0x3B] A5      arms a BMS command fragment
    [0x3C]         total BMS command length    [0x3D] fragment index
    [0x3E..0x4E]   17-byte fragment            [0x50..0x53] CRC over 20 words
  BMS off = the battery type's command table with [4] = A5 and its own CRC:
    MPS (status header FE EF 03 ..): FE EF 02 18 A5 00*15 + crc(5 words), 24 B, 2 fragments
    TI  (status header FE EF 02 ..): FE EF 01 0C A5 00 00 00 + crc(2 words), 12 B, 1 fragment
  CRC = basic_service crc32_core: init FFFFFFFF, poly 04C11DB7, MSB-first over
  little-endian 32-bit words, no final XOR.

The battery type comes from the battery's own status messages, which the MCU
relays unsolicited (~2 Hz) in bytes 0x6A..0x73 of each 152-byte sensor frame.
"""
import os
import select
import struct
import termios
import time

DEV = "/dev/GBUNICH7"
POLY, MASK = 0x04C11DB7, 0xFFFFFFFF
SENSOR_LEN, SENSOR_WORDS = 152, 37
RELAY = slice(0x6A, 0x74)
TYPES = {3: "MPS", 2: "TI"}          # status-header id -> battery type


def crc32_core(buf, nwords):
    c = 0xFFFFFFFF
    for i in range(nwords):
        w = struct.unpack_from("<I", buf, i * 4)[0]
        m = 0x80000000
        for _ in range(32):
            c = ((c << 1) ^ POLY) & MASK if c & 0x80000000 else (c << 1) & MASK
            if w & m:
                c ^= POLY
            m >>= 1
    return c & MASK


def off_command(kind):
    """The BMS-side off command for battery type `kind` ("MPS" or "TI")."""
    if kind == "TI":
        t = bytearray(b"\xFE\xEF\x01\x0C" + bytes(8))
        t[4] = 0xA5
        struct.pack_into("<I", t, 8, crc32_core(t, 2))
    elif kind == "MPS":
        t = bytearray(b"\xFE\xEF\x02\x18" + bytes(20))
        t[4] = 0xA5
        struct.pack_into("<I", t, 20, crc32_core(t, 5))
    else:
        raise ValueError(f"unknown battery type {kind!r}")
    return bytes(t)


def off_frames(kind):
    """The 84-byte SoC->MCU frames that carry the off command, one per fragment
    (send them in order, one frame per write, repeatedly)."""
    cmd = off_command(kind)
    frames = []
    for idx in range((len(cmd) + 16) // 17):
        f = bytearray(84)
        f[0], f[1], f[3] = 0xFE, 0xFD, 0x02
        f[0x10] = 0xA5
        f[0x3B], f[0x3C], f[0x3D] = 0xA5, len(cmd), idx
        frag = cmd[idx * 17: idx * 17 + 17]
        f[0x3E:0x3E + len(frag)] = frag
        struct.pack_into("<I", f, 0x50, crc32_core(f, 20))
        frames.append(bytes(f))
    return frames


def _port_users(dev=DEV):
    """Names of processes that have `dev` open (normally just basic_service)."""
    users = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            for fd in os.listdir(f"/proc/{pid}/fd"):
                if os.readlink(f"/proc/{pid}/fd/{fd}") == dev:
                    with open(f"/proc/{pid}/comm") as f:
                        users.append(f.read().strip())
                    break
        except OSError:
            continue
    return users


def detect(dev=DEV, secs=3.0):
    """Battery type ("MPS"/"TI") from the battery's own status headers, or None.

    While basic_service runs it owns the port and has configured it: we read
    alongside without touching termios (we take some of its frames for a few
    seconds, harmless right before a reboot). Otherwise we configure it ourselves.
    """
    if not os.path.exists(dev):
        return None
    shared = bool(_port_users(dev))            # checked before we open it ourselves
    fd = os.open(dev, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        if not shared:
            a = termios.tcgetattr(fd)
            a[0] = a[1] = a[3] = 0
            a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            a[4] = a[5] = termios.B3000000
            termios.tcsetattr(fd, termios.TCSANOW, a)
        buf, end = bytearray(), time.time() + secs
        while time.time() < end:
            r, _, _ = select.select([fd], [], [], 0.2)
            if r:
                try:
                    buf += os.read(fd, 8192)
                except BlockingIOError:
                    pass
    finally:
        os.close(fd)
    relay, i = bytearray(), 0
    while i + SENSOR_LEN <= len(buf):
        if buf[i] == 0xFE and buf[i + 1] == 0xFD and crc32_core(buf[i:i + SENSOR_LEN], SENSOR_WORDS) \
                == struct.unpack_from("<I", buf, i + SENSOR_LEN - 4)[0]:
            relay += buf[i + RELAY.start:i + RELAY.stop]
            i += SENSOR_LEN
        else:
            i += 1
    seen = {relay[j + 2] for j in range(len(relay) - 3) if relay[j] == 0xFE and relay[j + 1] == 0xEF}
    kinds = {TYPES[t] for t in seen if t in TYPES}
    return kinds.pop() if len(kinds) == 1 else None


LED_MODES = {"red": 13, "yellow": 14, "blue": 15, "green": 16, "cyan": 17, "purple": 18, "off": 19}


def led_frame(color, breathing=False):
    """An 84-byte command frame that sets the status LED to `color`."""
    f = bytearray(84)
    f[0], f[1] = 0xFE, 0xFD
    f[3] = LED_MODES[color]
    f[4] = 1 if breathing and 13 <= f[3] <= 18 else 0
    struct.pack_into("<I", f, 0x50, crc32_core(f, 20))
    return bytes(f)


def write_led(dirpath, color):
    """Drop dirpath/on.bin (colour) + off.bin for the shutdown pivot's blinker."""
    os.makedirs(dirpath, exist_ok=True)
    for name, c in (("on.bin", color), ("off.bin", "off")):
        with open(os.path.join(dirpath, name), "wb") as fh:
            fh.write(led_frame(c))


def write_frames(dirpath, kind):
    """Drop the off frames as dirpath/0.bin, 1.bin, ... for the shutdown pivot."""
    os.makedirs(dirpath, exist_ok=True)
    for n, f in enumerate(off_frames(kind)):
        with open(os.path.join(dirpath, f"{n}.bin"), "wb") as fh:
            fh.write(f)
