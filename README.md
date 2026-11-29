# Unitree Firmware Tools

![version](https://img.shields.io/badge/version-2.1.37-blue)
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
| **R1** | 1.4.2 |
| **G1** | 1.4.0, 1.4.5, 1.4.9, 1.5.3, 1.5.4, 1.5.6 |
| **Go2** | 1.1.1, 1.1.2, 1.1.3, 1.1.4, 1.1.6, 1.1.7, 1.1.11, 1.1.14, 1.1.15 |

AIR and PRO editions. EDU robots already have secondary development, so the tool shows it as on
and leaves them alone. A firmware that isn't listed is often still supported: the tool fingerprints
the robot's service binaries and picks the matching package when Unitree re-shipped the same files.
If nothing matches, it refuses rather than guesses.

## Features

- **Secondary development on/off** — one switch. Detects your exact model, edition and firmware,
  downloads the matching md5-verified package, backs up every original, installs and re-verifies.
  Off restores the backup; a power-cycle finishes the change.
- **Live checks** — DDS security, the edition the firmware thinks it is, whether low-level commands
  must be encrypted, and a live `rt/lowcmd`-on-the-wire sample.
- **Guardian failsafe** — keeps SSH and root login alive across OTA updates, and brings WiFi back
  if the Unitree stack fails to boot. On by default, switchable in Settings.
- **Backup & Flash** (Go2, R1) — image the loader and p1–p7 into a store on p8 and download them at
  full LAN speed, then reflash the rootfs (p7) from a `.img.gz`. The write happens at shutdown with
  the root unmounted; **dry-run by default**, and a real write needs a typed confirmation — back up first.
  Release images named `go2_…_vN_<md5[:8]>.img.gz` are checked on upload: the family must match the robot
  and the md5 must match the name, otherwise the image isn't staged.
  When it's done a Go2 switches itself off at the battery, its LED blinking purple (flash) or cyan
  (backup) meanwhile; other robots reboot.
- **⚠️ Lay the robot down first** — a p7 backup or a flash reboots the robot and releases the motors.
  The tool makes you confirm the dog is down (or a humanoid is on its hoist) before it starts.
- **AES / pairing key** (Overview → Robot) — view and set the Bluetooth/app-pairing key. A reflash
  makes the robot generate a new random key, so paste your cloud key back, or hit **Sync with cloud**
  to pull it from your Unitree account (one-time login, never saved).
- **STA-T & OTA switches** (Overview → Robot) — *STA-T* is the robot's link to the Unitree cloud
  (the app shows it online/offline); *Allow Unitree OTA updates* runs or stops Unitree's update
  agent. Both start off after a flash.
- **Services & Console** — start/stop any Unitree service, and a root shell in the browser.
- **Sensor MCU flash** (Go2 1.1.1+) — flash the sensor MCU firmware.
- **Offline install** — `./start.sh --cli --package <dir|zip>`.
- **Bake a pairing key into an image** (Go2, on your Linux PC) — `tools/bake_aes_key.sh <rootfs.img[.gz]> <32-hex key>`
  writes a new image with the robot's cloud AES key inside, so a stock `no_aes_key` image keeps working with the app.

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
