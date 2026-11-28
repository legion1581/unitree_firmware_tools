# Unitree Firmware Tools

![version](https://img.shields.io/badge/version-2.1.23-blue)
![Go2](https://img.shields.io/badge/Go2-1.1.1--1.1.15-brightgreen)
![G1](https://img.shields.io/badge/G1-1.4.0--1.5.6-brightgreen)
![R1](https://img.shields.io/badge/R1-1.4.2-brightgreen)
![secondary development](https://img.shields.io/badge/secondary%20development-unlock-orange)

Unitree's **AIR** and **PRO** robots ship with **secondary development locked**: you can't send
low-level commands or drive the robot from the SDK. **This tool unlocks it.** It runs on the robot,
flips secondary development on with one switch, keeps backups so you can always go back, and
installs a **guardian** failsafe so you never get locked out.

![Unitree Firmware Tools — secondary development on](docs/img/hero.png)

> ⚠️ **Root access is required first.** This tool configures a robot that is **already
> jailbroken (root)**; it does *not* jailbreak the robot for you. For the jailbreak guide, see the
> **RoboLegion Discord** → [robolegion.com](https://robolegion.com).

## ⚠️ Disclaimer

Modifying robot firmware carries risk. **Use this only on a robot you personally own**, entirely
**at your own risk**. The author accepts **no responsibility for any damage, injury, or loss**
resulting from its use.

## Supported robots

| Robot | Firmware versions |
|---|---|
| **R1** | 1.4.2 (and 1.4.2.x) |
| **G1** | 1.4.0, 1.4.5, 1.4.9, 1.5.3, 1.5.4, 1.5.6 (and their .x point releases) |
| **Go2** | 1.1.1, 1.1.2, 1.1.3, 1.1.4, 1.1.6, 1.1.7, 1.1.11, 1.1.14, 1.1.15 (and their .x point releases) |

AIR and PRO editions. EDU robots already have secondary development, so the tool shows it as on
and leaves them alone. A firmware that isn't listed is often still supported: the tool fingerprints
the robot's service binaries and picks the matching package when Unitree re-shipped the same files.
Point releases (a fourth number, e.g. R1 1.4.2.11 or Go2 1.1.15.1) use the package of their base
version (1.4.2, 1.1.15) even when a few binaries changed: those are backed up before patching, and
the backup records the firmware so switching off puts that release's own files back.
If nothing matches, it refuses rather than guesses.

## Features

- **Secondary development on/off** with one switch. The tool reads the robot's real model, edition
  and firmware, downloads the matching md5-verified package, stops the stack the same way an OTA
  does, backs up every original, installs and re-verifies. Off restores the backup (or the factory
  files). A power-cycle finishes either change.
- **Live checks**: DDS security, the edition the firmware believes it is, whether low-level commands
  must be encrypted, and a live sample of `rt/lowcmd` on the wire.
- **Guardian failsafe**: keeps SSH alive, keeps root login working across OTA updates, and brings
  WiFi back if the Unitree stack fails to boot. Installed on first run, switchable in Settings.
- **Services**: start and stop any Unitree service.
- **Backup** (Go2, R1): a one-time **build** images the loader and p1–p6 into a store on
  p8 (`backup_partitions/`), then the web UI hands each `.img.gz` out for download — so you
  download at full LAN speed from the normal server, with no networking in the pivot. p8 is
  only the storage medium and is **not included in its own backup**. `spl`/`uboot`/`uni`/`boot`
  are flagged **critical** (the minimum to recover a damaged board); `spl` is the raw loader
  area before p1, and `uni` holds the robot's identity. The small images are raw `dd` + `gzip`.
  **p7 (rootfs)** is the running root, so imaging it needs a reboot: the Backup tab's p7 button
  arms the same shutdown pivot as Flash, which writes `p7_rootfs.img.gz` with `e2image` + `gzip`
  (used blocks only); it appears for download when the robot is back. On first run the build
  starts automatically in the background. The store lives on the robot — **download the images
  to your computer**, or grab them all with *Download all (.zip)*.
- **p8 initialization and wipe**: on installation p8 is prepared once, and **nothing on it is
  deleted**. If it has no ext4 filesystem, one is created across the whole partition. If it
  already holds a backup store (or the `.unitree_firmware_tools_initialized` marker), it is left
  as it is. Otherwise its filesystem is grown to fill the partition and the empty backup store is
  created next to the existing factory files. The Backup tab's **Danger Zone** has a separately
  confirmed *Wipe p8 partition* action; it permanently deletes every file and all on-robot backup
  images, then recreates the marker and empty store. Download everything you need first.
- **Flash** (Go2, same tab): reflash the root filesystem (p7) from a compressed rootfs image.
  The `.img.gz` is staged as a file on p8 (the factory `linux-rootfs.img` can be deleted to
  make room; nothing else on p8 is touched), verified (ext4 + fits p7), then written **at
  shutdown**: a busybox handler in `/run/initramfs` is armed and the robot reboots, systemd
  pivots into it with the root unmounted, and it `zcat`s the image onto p7 before rebooting
  into the new system — p7 is never written while mounted. **Dry-run by default** (decompresses
  and measures, writes nothing); a real write needs a typed confirmation. A failed real write
  means recovering the board over USB (Rockchip maskrom) from the p8 backup, so back up first.
- **Lie the robot down first**: a p7 backup and a flash (dry run included) reboot the robot and
  release the motors, so a standing robot would drop. Both ask you to confirm the dog is lying
  down (or a humanoid is on its hoist) before they start, and the API refuses them without that
  confirmation. There is no automatic crouch: the OTA zero-position move was found unsafe.
- **AES key** (shown on Status → Robot, changed in Settings → Robot): shows the Bluetooth / app-pairing key
  (`/unitree/etc/key/aes_key.bin`) and lets you set it. The Unitree app encrypts Bluetooth Wi-Fi
  setup with the key Unitree's cloud stores for the serial number (`dev.key`), which is fixed at the
  robot's first registration and never changes, even after unbind and rebind. A reflash makes the
  robot generate a new random key, so paste the cloud key back here, or press **Sync with cloud**:
  the robot signs in with your Unitree account (or a token), finds its own serial number in the
  account and writes that key. It needs internet; the login is used once and never saved. The old
  key is kept as a `.bak-<timestamp>` file, and the app's local connection service
  (`webrtc_signal_server`, which loads the key only at start) is restarted so the app sees the
  robot again. Firmware without a key file (e.g. Go2 1.1.11) shows "not found" and offers neither
  action.
- **STA-T and OTA switches** (Settings → Robot; Status shows their state). *STA-T* is the robot's
  link to the Unitree cloud (`/unitree/etc/remote_connection/RemoteConnectionEnabled`), named after
  the app's remote connection mode (next to STA-L, same Wi-Fi, and AP, the robot's hotspot). When
  it's off, robot_state never connects and the app lists the robot as offline, even on the same
  Wi-Fi. After a flash it starts off, so switch it on if you use the app. *Allow Unitree OTA
  updates* starts or stops Unitree's update agent (`ota_box`), exactly like the app's OTA switch.
  While it's off, the app can't install an update over secondary development or a custom image.
  Like the app's switch it resets to off at every reboot (the robot does that itself).
- **Main MCU update** (Go2 firmware 1.1.1+): flash the motor / power-controller firmware.
- **Console**: a root shell in the browser.
- **Offline install** from a local package: `./start.sh --cli --package <dir|zip>`.

## Run

Install on the robot (you're root after the jailbreak):

```bash
mkdir -p /unitree/dev && cd /unitree/dev
git clone -b v2 https://github.com/legion1581/unitree_firmware_tools.git
cd unitree_firmware_tools && pip install -r requirements.txt
./start.sh
```

Or push it from your PC with `ROBOT=root@192.168.123.161 ./deploy.sh --run`.

`./start.sh` auto-detects the robot, installs the web UI as a service that starts at boot, and
prints its address:

```
    http://192.168.123.161:8080/        # open this on any device on the same network
```

Log in with the password **`robolegion`** and change it under **Settings**. Forgot it?
`./start.sh --reset-password` on the robot. Other options:

```bash
./start.sh --port 8080              # pick the port
./start.sh --platform G1            # force the platform instead of auto-detect
./start.sh --cli                    # terminal menu instead of the web UI
```

## Before an official firmware update

**Restore first.** Switch secondary development **off** before running an OTA update: patched
binaries can make the update fail. Update, then switch it back on. The guardian keeps your root
password and SSH working across the update, and brings WiFi up if the stack doesn't come back.

## G1 / R1: wired connection required

On the **G1** and **R1** the SDK/DDS traffic only works over **Ethernet**, not WiFi. The robot is
reachable at **192.168.123.161** from the wired PC. The R1 has no spare jack: add one with a small
**JST → RJ45 adapter** on the empty Lidar port, see **[docs/R1_ETHERNET.md](docs/R1_ETHERNET.md)**.

### Thanks
To the RoboLegion community! Visit [robolegion.com](https://robolegion.com) for info and support.

### Support
If you like this project, consider buying me a coffee:

<a href="https://www.buymeacoffee.com/legion1581" target="_blank"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me A Coffee" style="height: 60px !important;width: 217px !important;" ></a>
