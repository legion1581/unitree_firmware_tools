"""
bkstore.py — an on-device backup store on p8 (userdata).

Ready-made partition images live in p8:/backup_partitions/ and the normal web
server (:8080) hands them out. The store contains the loader + p1..p6, plus
p7_rootfs.img.gz written by the shutdown pivot. p8 is only the storage medium;
it is never included in its own backup set.

Installation prepares p8 once and never deletes anything. If p8 has no ext4
filesystem, one is created across the whole partition. If it is ext4 and
already holds MARKER or a backup store (also a pre-MARKER v2.1 one), it is left
as it is. Otherwise its filesystem is grown to fill the partition and an empty
store + MARKER are created next to the existing (factory) files. Only the
explicit Danger Zone wipe deletes p8 contents; it recreates MARKER and an empty
store afterwards.

Apart from installation and the explicit wipe, partitions being imaged are only
read; writes are limited to files in the p8 backup store and a one-time grow.
"""
import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager

from features import flash, partitions

BKDIR = flash.BK_SUBDIR            # "backup_partitions" (shared with the pivot)
P7_FILE = flash.P7_BK_FILE         # "p7_rootfs.img.gz" (written by the pivot)
LEGACY_P8_FILE = "p8_original.img.gz"
DONE = ".done"
MANIFEST = "manifest.json"
MARKER = ".unitree_firmware_tools_initialized"
CHUNK = 1 << 20

# For the UI's "please wait" countdown on a p7 backup: the pivot is offline the
# whole time, so the estimate is reboot overhead + the dump itself. The dump
# time is dominated by gzip (single-threaded), so the best predictor is simply
# how long it took last time; before that, scale p7's used bytes by a
# conservative rate. OVERHEAD covers the two reboots + the service coming back.
P7_OVERHEAD_SECS = 140
P7_DEFAULT_RATE = 28 << 20

_LOCK = threading.Lock()


@contextmanager
def _exclusive():
    if not _LOCK.acquire(blocking=False):
        raise IOError("a backup-store operation is already running")
    flash._P8_BUSY = True
    try:
        yield
    finally:
        flash._P8_BUSY = False
        _LOCK.release()


def _run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def _command_error(r):
    return (r.stderr or r.stdout).strip()


# ---- one-time p8 preparation + explicit wipe --------------------------------
def _mount_p8(dev, mode):
    os.makedirs(flash.STAGE_MP, exist_ok=True)
    r = _run(["mount", "-t", "ext4", "-o", mode, dev, flash.STAGE_MP])
    if r.returncode != 0:
        raise IOError(f"could not mount {dev} {mode}: {_command_error(r)}")
    mp = flash._mountpoint_of(dev)
    if mp != flash.STAGE_MP:
        raise IOError(f"could not verify the {dev} mount at {flash.STAGE_MP}")
    return mp


def _grow_p8(dev, sb, part_bytes, log, check=False):
    if check:
        r = _run(["e2fsck", "-fy", dev])
        if r.returncode > 2:
            raise IOError(f"e2fsck failed on {dev}: {_command_error(r)}")
    if sb["fs_size"] > part_bytes:
        raise IOError(f"filesystem on {dev} is larger than its partition")
    if sb["fs_size"] == part_bytes:
        log("p8 filesystem already fills the partition; no grow needed")
        return None
    log(f"growing p8 filesystem {sb['fs_size'] // (1 << 20)} → "
        f"{part_bytes // (1 << 20)} MiB")
    r = _run(["resize2fs", dev])
    if r.returncode != 0:
        raise IOError(f"could not grow {dev}: {_command_error(r)}")
    return [sb["fs_size"], part_bytes]


def _clear_p8(mp, dev):
    if not os.path.ismount(mp) or flash._mountpoint_of(dev) != mp:
        raise IOError(f"refusing to clear {mp}: {dev} is not mounted there")
    for entry in os.scandir(mp):
        path = os.path.join(mp, entry.name)
        if entry.is_dir(follow_symlinks=False):
            shutil.rmtree(path)
        else:
            os.unlink(path)


def _new_store(mp):
    os.makedirs(os.path.join(mp, BKDIR), exist_ok=True)
    with open(os.path.join(mp, MARKER), "w") as f:
        json.dump({"version": 1, "created": time.strftime("%Y-%m-%d %H:%M:%S %z"),
                   "backup_dir": BKDIR}, f, indent=2)
    _run(["sync"])


def _has_backups(mp):
    """True if p8 already holds an installation marker or any backup-store file
    (e.g. a v2.1 store that predates MARKER)."""
    if os.path.isfile(os.path.join(mp, MARKER)):
        return True
    store = os.path.join(mp, BKDIR)
    try:
        return any(True for _ in os.scandir(store))
    except OSError:
        return False


def _mkfs_p8(dev, log):
    log(f"{dev} has no ext4 filesystem; creating one across the whole partition.")
    r = _run(["mkfs.ext4", "-F", "-L", "uni-backup", dev])
    if r.returncode != 0:
        raise IOError(f"could not create ext4 on {dev}: {_command_error(r)}")


def initialize(log=print):
    """Prepare p8 once, never deleting anything:
      - no ext4          -> mkfs.ext4 (fills the partition), empty store + MARKER
      - ext4 with MARKER or an existing backup store -> leave it as it is
        (only MARKER is added if missing)
      - ext4, no backups -> e2fsck + grow to the full partition, empty store +
        MARKER; existing files (factory images) are kept
    """
    with _exclusive():
        dev = flash._stage_dev()
        if not dev:
            log('No "userdata" (p8) partition; p8 preparation skipped.')
            return False
        part_bytes = partitions._partitions()["userdata"]["size"]
        # Look first without disturbing an existing mount: the common case
        # (already initialized) must not unmount p8 from wherever it lives.
        mounted = flash._mountpoint_of(dev)
        if mounted and os.path.isfile(os.path.join(mounted, MARKER)):
            log(f"p8 installation marker found; preserving {dev} and all backups.")
            return False
        flash._umount_p8_fully()
        sb = partitions._ext4_super(dev)

        if sb:
            mp = _mount_p8(dev, "ro")
            try:
                present = _has_backups(mp)
                marked = os.path.isfile(os.path.join(mp, MARKER))
            finally:
                flash._umount_p8_fully()
            if present:
                if marked:
                    log(f"p8 installation marker found; preserving {dev} and all backups.")
                    return False
                mp = _mount_p8(dev, "rw")
                try:
                    _new_store(mp)
                finally:
                    flash._umount_p8_fully()
                log(f"existing backup store on {dev}; added installation marker, nothing else touched.")
                return False
            log(f"Preparing {dev}: growing its filesystem and creating the backup store "
                f"(existing files are kept).")
            _grow_p8(dev, sb, part_bytes, log, check=True)
        else:
            _mkfs_p8(dev, log)

        mp = _mount_p8(dev, "rw")
        try:
            _new_store(mp)
        finally:
            flash._umount_p8_fully()
        log(f"p8 ready: {BKDIR}/ store and installation marker created.")
        return False


def wipe(log=print):
    """Explicit Danger Zone action: erase p8 and recreate an empty store."""
    with _exclusive():
        armed = flash.armed()
        if armed.get("armed"):
            raise IOError(f"a p7 {armed.get('mode') or 'operation'} is armed; disarm it before wiping p8")
        dev = flash._stage_dev()
        if not dev:
            raise ValueError('no "userdata" (p8) partition on this device')
        part_bytes = partitions._partitions()["userdata"]["size"]
        flash._umount_p8_fully()
        sb = partitions._ext4_super(dev)
        log(f"Wiping {dev} as requested: every file and partition backup on p8 will be deleted.")
        if sb:
            _grow_p8(dev, sb, part_bytes, log, check=True)
        else:
            _mkfs_p8(dev, log)
        mp = _mount_p8(dev, "rw")
        try:
            _clear_p8(mp, dev)
            _new_store(mp)
        finally:
            flash._umount_p8_fully()
        log(f"p8 wiped: empty {BKDIR}/ store and installation marker created.")
        return False


# ---- the store's canonical contents -----------------------------------------
def _spec():
    """Ordered [(filename, meta)] for everything build() produces (not p7)."""
    out = []
    for name, _label, desc, crucial, method in partitions.AREAS:
        out.append((f"{name}.img.gz",
                    {"area": name, "desc": desc, "crucial": crucial, "method": method}))
    return out


# ---- md5 / gzip helpers -----------------------------------------------------
def _md5_file(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(CHUNK), b""):
            h.update(b)
    return h.hexdigest()


def _raw_gz(area, path):
    """Dump a raw area gzipped to path. Returns (gz_bytes, md5_of_gz_file)."""
    import gzip
    with open(path, "wb") as fh, gzip.GzipFile(fileobj=fh, mode="wb", mtime=0) as g:
        left = area["size"]
        with open(area["dev"], "rb") as src:
            src.seek(area["offset"])
            while left > 0:
                chunk = src.read(min(CHUNK, left))
                if not chunk:
                    raise IOError(f"short read on {area['dev']}")
                g.write(chunk)
                left -= len(chunk)
    return os.path.getsize(path), _md5_file(path)


# ---- build ------------------------------------------------------------------
def is_built():
    """True if a completed store exists on p8 (cheap; mounts p8 ro)."""
    dev = flash._stage_dev()
    if not dev or flash._P8_BUSY:
        return False
    try:
        mp = flash._ensure_stage(rw=False)
    except (ValueError, IOError):
        return False
    return os.path.isfile(os.path.join(mp, BKDIR, DONE))


def _read_manifest(store):
    try:
        with open(os.path.join(store, MANIFEST)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def build(log=print, robot_info=None):
    """Capture the loader + p1..p6 into p8:/backup_partitions."""
    with _exclusive():
        return _build_locked(log, robot_info)


def _build_locked(log, robot_info):
    dev = flash._stage_dev()
    if not dev:
        raise ValueError('no "userdata" (p8) partition on this device')
    part_bytes = partitions._partitions()["userdata"]["size"]
    log(f"backup store: p8 = {dev} ({part_bytes // (1 << 20)} MiB partition)")

    flash._umount_p8_fully()
    sb = partitions._ext4_super(dev)
    if not sb:
        raise IOError(f"{dev} is not initialized with a readable ext4 filesystem")
    mp = _mount_p8(dev, "rw")
    try:
        grew = _grow_p8(dev, sb, part_bytes, log)
        store = os.path.join(mp, BKDIR)
        os.makedirs(store, exist_ok=True)
        try:
            os.remove(os.path.join(store, DONE))
        except OSError:
            pass
        try:
            os.remove(os.path.join(store, LEGACY_P8_FILE))
        except OSError:
            pass

        files = {}
        for a in partitions.areas():
            if a["method"] != "raw":
                continue
            fn = f"{a['name']}.img.gz"
            if not a["found"]:
                log(f"  skip {a['name']}: {a['error']}")
                continue
            log(f"imaging {a['name']} ({a['size'] // (1 << 20) or 1} MiB) from {a['dev']}")
            sz, md5 = _raw_gz(a, os.path.join(store, fn))
            files[fn] = {"area": a["name"], "desc": a["desc"], "crucial": a["crucial"],
                         "method": "raw", "bytes": sz, "md5": md5,
                         "source": a["dev"], "part_bytes": a["size"]}

        man = {"created": time.strftime("%Y-%m-%d %H:%M:%S %z"),
               "robot": robot_info or {}, "grew_p8": grew, "files": files}
        with open(os.path.join(store, MANIFEST), "w") as f:
            json.dump(man, f, indent=2)
        open(os.path.join(store, DONE), "w").close()
        _run(["sync"])
        free, total = flash._fs_free(mp)
        log(f"backup store complete: {len(files)} images in p8:/{BKDIR} "
            f"({free // (1 << 20)} MiB free of {total // (1 << 20)} MiB)")
        return False
    finally:
        flash._umount_p8_fully()


def build_one(area_name, log=print, robot_info=None):
    """Re-image one loader/p1..p6 area into an already-built store."""
    with _exclusive():
        return _build_one_locked(area_name, log, robot_info)


def _build_one_locked(area_name, log, robot_info):
    dev = flash._stage_dev()
    if not dev:
        raise ValueError('no "userdata" (p8) partition on this device')
    fn = f"{area_name}.img.gz"
    if fn not in dict(_spec()):
        raise ValueError(f"cannot re-image {area_name!r} here (p7 uses the reboot backup)")
    a = partitions.area(area_name)

    flash._umount_p8_fully()
    mp = _mount_p8(dev, "rw")
    try:
        store = os.path.join(mp, BKDIR)
        if not os.path.isfile(os.path.join(store, DONE)):
            raise IOError("no backup set on p8 yet — build the full set first")
        dest = os.path.join(store, fn)
        log(f"imaging {a['name']} ({a['size'] // (1 << 20) or 1} MiB) from {a['dev']}")
        sz, md5 = _raw_gz(a, dest)
        meta = {"area": a["name"], "desc": a["desc"], "crucial": a["crucial"],
                "method": "raw", "bytes": sz, "md5": md5,
                "source": a["dev"], "part_bytes": a["size"]}
        man = _read_manifest(store)
        man.setdefault("files", {})[fn] = meta
        man["updated"] = time.strftime("%Y-%m-%d %H:%M:%S %z")
        if robot_info and not man.get("robot"):
            man["robot"] = robot_info
        with open(os.path.join(store, MANIFEST), "w") as f:
            json.dump(man, f, indent=2)
        _run(["sync"])
        log(f"re-imaged {area_name}: {meta['bytes'] // (1 << 20) or 1} MiB gz")
        return False
    finally:
        flash._umount_p8_fully()


# ---- listing + serving ------------------------------------------------------
def listing():
    """What the Backup tab shows. Mounts p8 ro and leaves it mounted (cheap)."""
    out = {"built": False, "busy": flash._P8_BUSY, "dir": BKDIR, "error": None,
           "created": None, "grew_p8": None, "fs_free": 0, "fs_total": 0,
           "files": [], "p7": None}
    dev = flash._stage_dev()
    if not dev:
        out["error"] = 'no "userdata" (p8) partition on this device'
        return out
    if flash._P8_BUSY:
        return out
    try:
        mp = flash._ensure_stage(rw=False)
    except (ValueError, IOError) as e:
        out["error"] = str(e)
        return out
    store = os.path.join(mp, BKDIR)
    man = _read_manifest(store)
    mfiles = man.get("files", {})
    out["built"] = os.path.isfile(os.path.join(store, DONE))
    out["created"] = man.get("created")
    out["grew_p8"] = man.get("grew_p8")
    out["fs_free"], out["fs_total"] = flash._fs_free(mp)

    dev_by_area = {}
    try:
        for a in partitions.areas():
            if a.get("found") and a.get("dev"):
                dev_by_area[a["name"]] = os.path.basename(a["dev"])
    except Exception:
        pass

    def _dev(area, fn):
        d = dev_by_area.get(area) or os.path.basename(mfiles.get(fn, {}).get("source", "") or "")
        return d or None

    def entry(fn, meta):
        path = os.path.join(store, fn)
        present = os.path.isfile(path)
        return {"file": fn, "area": meta.get("area"), "desc": meta.get("desc"),
                "crucial": bool(meta.get("crucial")), "method": meta.get("method"),
                "dev": _dev(meta.get("area"), fn),
                "present": present,
                "bytes": os.path.getsize(path) if present else 0,
                "mtime": int(os.path.getmtime(path)) if present else None,
                "md5": mfiles.get(fn, {}).get("md5")}

    for fn, meta in _spec():
        out["files"].append(entry(fn, meta))
    p7 = entry(P7_FILE, {"area": "rootfs", "desc": "root filesystem (ext4)",
                         "crucial": True, "method": "ext4gz"})
    try:
        p7["dev"] = os.path.basename(flash.target().get("dev") or "") or None
    except Exception:
        p7["dev"] = None
    p7["armed"] = flash.armed()
    p7.update(_p7_estimate(store))
    out["p7"] = p7
    return out


def _p7_estimate(store):
    """Estimate the offline p7 backup duration from history or used bytes."""
    used = None
    try:
        tgt = flash.target()
        mp = tgt.get("mounted_at") or "/"
        st = os.statvfs(mp)
        used = (st.f_blocks - st.f_bfree) * st.f_frsize
    except OSError:
        pass
    last = None
    try:
        with open(os.path.join(store, ".p7dump")) as f:
            d = dict(l.split("=", 1) for l in f.read().splitlines() if "=" in l)
        last = int(d.get("secs"))
    except (OSError, ValueError, TypeError):
        pass
    base = last if last else (used / P7_DEFAULT_RATE if used else None)
    est = int(P7_OVERHEAD_SECS + base) if base else None
    return {"used_bytes": used, "last_dump_secs": last, "est_secs": est}


def _allowed_files():
    return {fn for fn, _ in _spec()} | {P7_FILE}


def file_info(name):
    """(absolute path, size) for an allowed store file, or None."""
    if name not in _allowed_files() or flash._P8_BUSY:
        return None
    try:
        mp = flash._ensure_stage(rw=False)
    except (ValueError, IOError):
        return None
    path = os.path.join(mp, BKDIR, name)
    if not os.path.isfile(path):
        return None
    return path, os.path.getsize(path)


def stream_file(path, out):
    """Copy a store file to the writable out (p8 must already be mounted)."""
    with open(path, "rb") as f:
        shutil.copyfileobj(f, out, CHUNK)


def present_files():
    """[(name, path, size)] for every store file that exists right now."""
    out = []
    dev = flash._stage_dev()
    if not dev or flash._P8_BUSY:
        return out
    try:
        mp = flash._ensure_stage(rw=False)
    except (ValueError, IOError):
        return out
    store = os.path.join(mp, BKDIR)
    for name in [fn for fn, _ in _spec()] + [P7_FILE]:
        path = os.path.join(store, name)
        if os.path.isfile(path):
            out.append((name, path, os.path.getsize(path)))
    return out
