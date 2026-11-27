"""
partitions.py — read-only dumps of the flash partitions, for backup.

Each backup area is found by its GPT name (never by number); a name that is not
on this device is reported as missing. The loader area precedes p1 on the disk
that holds U-Boot. p7 is backed up separately by the shutdown pivot, and p8 is
only the backup storage medium, so neither is an area here.

  raw     a straight byte copy of the area (dd-equivalent):
            spl       Rockchip loader area in front of the first partition
                      (GPT + idbloader/SPL) — read from the raw eMMC
            uboot     U-Boot                         (crucial)
            misc      boot-control block (BCB)
            uni       identity / secure blob         (crucial)
            boot      kernel + device tree           (crucial)
            recovery  recovery image
            backup    vendor backup area

spl/uboot/uni/boot are flagged crucial: the minimum set needed to recover a
board whose flash was damaged.
"""
import hashlib
import os
import subprocess
import time
import zipfile

SYS_BLOCK = "/sys/class/block"
CHUNK = 1 << 20
SPL_MAX = 16 << 20        # the loader area is 8 MiB on RK3588 boards; never read past 16 MiB

# name, label (None = loader area), desc, crucial, method
AREAS = (
    ("spl",      None,       "loader area (GPT + idbloader/SPL)", True,  "raw"),
    ("uboot",    "uboot",    "U-Boot FIT (U-Boot + TF-A)",        True,  "raw"),
    ("misc",     "misc",     "boot-control block (BCB)",          False, "raw"),
    ("uni",      "uni",      "identity / secure blob",            True,  "raw"),
    ("boot",     "boot",     "kernel + device tree",              True,  "raw"),
    ("recovery", "recovery", "recovery OS (kernel + initramfs)",  False, "raw"),
    ("backup",   "backup",   "vendor reserved",                   False, "raw"),
)


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def _partitions():
    """{partname: {"dev", "disk", "start", "size"}} for every named partition."""
    out = {}
    try:
        names = os.listdir(SYS_BLOCK)
    except OSError:
        return out
    for n in names:
        base = os.path.join(SYS_BLOCK, n)
        if not os.path.isfile(os.path.join(base, "partition")):
            continue
        ue = dict(l.split("=", 1) for l in _read(os.path.join(base, "uevent")).splitlines() if "=" in l)
        label = ue.get("PARTNAME")
        if not label:
            continue
        disk = os.path.basename(os.path.dirname(os.path.realpath(base)))
        out[label] = {"dev": "/dev/" + n, "disk": disk,
                      "start": int(_read(os.path.join(base, "start")) or 0),
                      "size": int(_read(os.path.join(base, "size")) or 0) * 512}
    return out


def areas():
    """Return every backup area and whether its source partition was found."""
    parts = _partitions()
    uboot = parts.get("uboot")
    out = []
    for name, label, desc, crucial, method in AREAS:
        a = {"name": name, "label": label, "desc": desc, "crucial": crucial,
             "method": method, "found": False, "dev": None, "offset": 0,
             "size": 0, "error": None}
        if label:
            p = parts.get(label)
            if p:
                a.update(found=True, dev=p["dev"], size=p["size"])
            else:
                a["error"] = f'no partition named "{label}" on this device'
        else:
            disk = uboot["disk"] if uboot else None
            starts = [p["start"] for p in parts.values() if p["disk"] == disk]
            if not disk:
                a["error"] = 'no partition named "uboot", so the loader area can\'t be located'
            elif not starts or min(starts) * 512 > SPL_MAX:
                a["error"] = f"unexpected layout on /dev/{disk}"
            else:
                a.update(found=True, dev="/dev/" + disk, size=min(starts) * 512)
        out.append(a)
    return out


def area(name):
    a = next((x for x in areas() if x["name"] == name), None)
    if not a:
        raise ValueError(f"unknown area: {name}")
    if not a["found"]:
        raise ValueError(a["error"])
    return a


def stream(a, out):
    """Copy an area to the writable out; returns its md5."""
    h = hashlib.md5()
    left = a["size"]
    with open(a["dev"], "rb") as f:
        f.seek(a["offset"])
        while left > 0:
            chunk = f.read(min(CHUNK, left))
            if not chunk:
                raise IOError(f"short read on {a['dev']}")
            h.update(chunk)
            out.write(chunk)
            left -= len(chunk)
    return h.hexdigest()


def write_zip(names, out, header_lines=()):
    """Stream raw partition images as a zip, with sizes and md5s in a manifest."""
    lines = list(header_lines) + [f"created   {time.strftime('%Y-%m-%d %H:%M:%S %z')}", ""]
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        for a in areas():
            if a["name"] not in names:
                continue
            if not a["found"]:
                lines.append(f"{a['name']:9s} MISSING  {a['error']}")
                continue
            info = zipfile.ZipInfo(f"{a['name']}.img", time.localtime()[:6])
            info.compress_type = zipfile.ZIP_DEFLATED
            with z.open(info, "w", force_zip64=True) as w:
                md5 = stream(a, w)
            lines.append(f"{a['name']:9s} {a['size']:>12d} B  md5 {md5}  from {a['dev']}")
        z.writestr("manifest.txt", "\n".join(lines) + "\n")


def _ext4_super(dev):
    """Read-only ext4 superblock facts via dumpe2fs -h; {} if not ext4."""
    try:
        p = subprocess.run(["dumpe2fs", "-h", dev],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return {}
    if p.returncode != 0:
        return {}
    d = {}
    for line in p.stdout.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            d[k.strip()] = v.strip()
    try:
        bs, bc, fb = (int(d["Block size"]), int(d["Block count"]), int(d["Free blocks"]))
    except (KeyError, ValueError):
        return {}
    if not bs or not bc:
        return {}
    return {"block_size": bs, "block_count": bc, "free_blocks": fb,
            "fs_size": bc * bs, "fs_free": fb * bs, "fs_used": (bc - fb) * bs,
            "clean": d.get("Filesystem state", "") == "clean"}
