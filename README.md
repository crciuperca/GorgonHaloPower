# Gorgon Halo Power

Configure power consumption of an AI Box.

A Linux power manager for mini-PCs with **AMD Ryzen AI Max (Strix Halo)**.
One big slider for the whole package, five ready-made scenarios and fine
tuning for CPU, GPU, NPU and fans — without editing sysfs by hand.

![Gorgon Halo Power](docs/preview.png)

Built and tested on a **GMKtec EVO-X5 Pro** with **AMD Ryzen AI Max+ PRO 495**,
Radeon 8065S, 192 GB RAM, Ubuntu 26.04 and kernel 7.0. The app detects the
hardware at runtime, so it should work on any recent Strix Halo system.

The UI, hardware detection and apply logic were exercised on this machine in
simulation mode (no privileged writes); real sysfs/SMU writes are enabled after
`sudo ./install.sh`.

## Features

- **15–130 W power slider** — writes the limit to the SMU through RyzenAdj
  (`STAPM`, `PPT FAST`, `PPT SLOW`, `Tctl`).
- **Five presets** for quick transitions:

  | Preset | Target | CPU | GPU | NPU | When |
  |---|---|---|---|---|---|
  | Remote | 25 W | 1.8 GHz, boost off | DPM low, SCLK ≤ 1000 MHz | off | remote LLM work, minimum idle power |
  | Eco | 35 W | 2.2 GHz, boost off | SCLK ≤ 1400 MHz | off | browsing, documents, long sessions |
  | Balanced | 55 W | auto | auto | on | normal use |
  | Local LLM | 90 W | auto (boost) | auto (up to 3000 MHz) | on | local inference on the iGPU |
  | Max | 120 W | auto (boost) | auto | on | heavy batches, benchmarks |

- **ACPI firmware profile** (`low-power` / `balanced` / `performance`). On the
  EVO-X5 Pro, `low-power` caps the CPU at 3.1 GHz; `balanced` and `performance`
  unlock the 5.25 GHz boost. That is why high-power presets also change the
  profile.
- **CPU**: per-policy frequency ceiling, boost on/off, EPP
  (`power` … `performance`), governor.
- **Integrated GPU**: DPM level (`auto` / `low` / `high`) and an SCLK cap via
  `pp_od_clk_voltage` (600–3000 MHz; requires the amdgpu overdrive bit).
- **NPU XDNA 2**: enable/disable through bind/unbind on `amdxdna`.
- **Fans**: hardware fan curve on boards that expose the EC interface
  (`ec_su_axb35`) with temperature thresholds, auto/curve/fixed modes and live
  RPM. On the EVO-X5 Pro, where the kernel does not expose the EC, the card
  reports the firmware mode (BIOS/P-MODE).
- **CPU undervolt** (Curve Optimizer, 0…−30) and Tctl thermal limit via RyzenAdj.
- **Live telemetry**: package power (PPT), CPU/GPU temperatures, clocks, SCLK,
  GPU load, RAM, NPU state and fan RPM where available.
- **Persistence**: the last profile is saved and reapplied on boot.
- **GNOME Shell status icon** with a **power limit slider first**, then
  **Open** and **Close**. The slider writes only the SMU power limit; CPU, GPU,
  NPU and the firmware profile stay untouched. The icon loads automatically at
  login and stays in the background.
- **CLI** (`gorgonhalopowerctl`) for scripting and a **root daemon** with a Unix
  socket.

## Install

Requires Ubuntu/Debian with GNOME, Python 3.10+, PyGObject, GTK 4 and
libadwaita. The installer also installs the GNOME Shell extension and the
optional Ayatana/GTK3 tray fallback for non-GNOME desktops.

```bash
cd ~/Documents/Code/GorgonHaloPower
sudo ./install.sh --with-ryzenadj
```

The installer:

1. copies the app to `/opt/gorgonhalopower`;
2. creates the `gorgonhalopower` group, adds the current user and authorises it
   in `/etc/gorgonhalopower/allowed_uids`;
3. installs and starts `gorgonhalopowerd.service` (root, socket at
   `/run/gorgonhalopower/control.sock`);
4. installs the menu entry, icon and GNOME Shell extension
   `gorgon-halo-power@local` (and enables it for the next login);
5. with `--with-ryzenadj`, builds [RyzenAdj](https://github.com/FlyGoat/RyzenAdj)
   from source into `/usr/local/bin/ryzenadj` (requires `apt`, `cmake`,
   `libpci-dev`).

After installation, **log out and back in** to load the GNOME Shell extension.
If the icon does not appear, run
`gnome-extensions enable gorgon-halo-power@local`.

If you do not want RyzenAdj now:

```bash
sudo ./install.sh --no-ryzenadj
```

The app still runs without it, but the watt slider cannot cap power exactly;
presets still apply the firmware profile and CPU/GPU ceilings.

### Exact watt control requirements

1. **Secure Boot disabled** in the BIOS (RyzenAdj needs MMIO access).
2. **`iomem=relaxed`** in the kernel command line if `/dev/mem` is strict:

   ```bash
   sudo sed -i 's/GRUB_CMDLINE_LINUX_DEFAULT="\(.*\)"/GRUB_CMDLINE_LINUX_DEFAULT="\1 iomem=relaxed"/' /etc/default/grub
   sudo update-grub
   sudo reboot
   ```

3. Verify everything with:

   ```bash
   gorgonhalopowerctl doctor
   ```

The doctor reports Secure Boot, lockdown, `/dev/mem`, `iomem=relaxed`,
RyzenAdj status, firmware profiles, GPU overdrive, NPU and fan control.

### GPU overdrive (for the SCLK cap)

Writing `pp_od_clk_voltage` requires bit `0x4000` in the amdgpu feature mask.
Check it:

```bash
cat /sys/module/amdgpu/parameters/ppfeaturemask
# example: 0xfff7bfff  ->  bit 0x4000 missing
```

If it is missing, add this to `GRUB_CMDLINE_LINUX_DEFAULT` in
`/etc/default/grub`:

```
amdgpu.ppfeaturemask=0xfff7ffff
```

then:

```bash
sudo update-grub
sudo reboot
```

`0xfff7ffff` is the current mask (`0xfff7bfff`) with bit `0x4000` enabled.
Do not use `0xffffffff` unless you know what you are doing: it also enables
experimental features. Without this bit **DPM low/high still works**, but the
SCLK cap is refused by the driver; Gorgon Halo Power shows the error.

Or run the helper that computes the mask and backs up GRUB:

```bash
sudo ./scripts/enable-gpu-overdrive.sh
sudo reboot
```

## Usage

Open **Gorgon Halo Power** from the applications menu or run:

```bash
gorgonhalopower
```

1. Pick a preset (Remote / Eco / Balanced / Local LLM / Max) or move the power
   slider.
2. Press **Apply**. The settings go to the daemon, which writes sysfs/SMU.
3. For fine tuning, scroll to **Processor**, **Integrated GPU**, **Fans**,
   **NPU**, **Firmware profile** and **SMU**.

“Reapply at startup” saves the current profile in
`/var/lib/gorgonhalopower/state.json`.

### Startup, status icon and persistence

- At login, the **Gorgon Halo Power GNOME Shell extension** loads automatically
  and shows the icon in the top bar. The main window does not open by itself.
- Click the icon: the first item is the **Power limit slider**, followed by
  **Open** and **Close**. The slider changes only the SMU power target; it does
  not touch CPU, GPU, NPU or the firmware profile.
- **Open** shows the window. **Close** closes the window only; the icon and the
  daemon stay in the background.
- If the icon does not appear after login:
  ```bash
  gnome-extensions enable gorgon-halo-power@local
  gnome-extensions info gorgon-halo-power@local
  ```
  On a non-GNOME desktop, use the GTK3 fallback `gorgonhalopower-tray`.
- The daemon keeps applying the saved profile at boot if “Reapply at startup”
  is enabled. Closing the window does not stop it.
- `gorgonhalopower --no-tray` starts only the window, without the fallback icon
  (debug).
- Short aliases: `gorgon-halo-power`, `gorgon-halo-powerctl`,
  `gorgon-halo-power-tray`.

### CLI

```bash
gorgonhalopowerctl status                 # status + sensors
gorgonhalopowerctl preset remote          # 25 W, CPU/GPU capped, NPU off
gorgonhalopowerctl preset local           # 90 W, boost unlocked, for local LLM
gorgonhalopowerctl apply --watts 45 --cpu-max 2600 --gpu-cap --gpu-max 1600
gorgonhalopowerctl reset                  # back to defaults
gorgonhalopowerctl doctor                 # diagnostics
gorgonhalopowerctl autostart off          # do not reapply saved profile at boot
gorgonhalopowerctl watts                  # current power limit
gorgonhalopowerctl set-watts 25           # change only the power limit
gorgonhalopowerctl close                  # close the window
```

Example automation around a local session:

```bash
gorgonhalopowerctl preset local
llama-server -m model.gguf ...
gorgonhalopowerctl preset remote
```

### Fans and fan curve

The EVO-X5 Pro has **3 fans** (2× 8030 CPU + 1× 8015 system), but the current
kernel exposes **no PWM/EC** interface for them: they are controlled by the
EC/BIOS. On this machine the **Fans** card shows “Firmware (EC/BIOS)” and points
you to the BIOS curve (if the BIOS has Smart Fan) or the P-MODE modes
(Silent/Balanced/Performance), which also change fan behaviour.

For **Sixunited AXB35-02** boards (GMKtec EVO-X2, Bosgame M5, FEVM FA-EX9,
Peladn YO1, NIMO, Corsair AI Workstation 300) there is a community driver,
[ec_su_axb35-linux](https://github.com/cmetz/ec-su_axb35-linux). If installed,
`/sys/class/ec_su_axb35` appears and Gorgon Halo Power automatically enables the
curve editor:

```bash
gorgonhalopowerctl fan
gorgonhalopowerctl fan --mode curve --points 45,55,65,75,85
gorgonhalopowerctl fan --mode fixed --level 3
gorgonhalopowerctl fan --mode auto
```

The editor uses five temperature thresholds for the 20/40/60/80/100% steps;
ramp-down is computed 5 °C below ramp-up.

**Experimental, only if you know what you are doing:** the AXB35 driver is
**not confirmed for the EVO-X5 Pro**. You can try it explicitly:

```bash
sudo ./scripts/install-axb35-ec.sh
```

The script warns, builds the module from source and loads it. Revert with
`sudo rmmod ec_su_axb35` (returns the fans to auto). If
`/sys/class/ec_su_axb35` does not appear or the RPM values look wrong, do not
insist: use the BIOS curve instead.

## How it works

The daemon runs as root and is the only component that writes hardware. The GUI
and CLI talk to it over a Unix socket using a JSON protocol; access is limited
to root and users listed in `/etc/gorgonhalopower/allowed_uids` or the
`gorgonhalopower` group (verified with `SO_PEERCRED`, not just socket
permissions).

| Layer | Interface | Used for |
|---|---|---|
| Package power | `ryzenadj --stapm-limit/--fast-limit/--slow-limit/--tctl-temp` | watt target, thermal limit |
| Firmware | `/sys/firmware/acpi/platform_profile` | platform ACPI mode, CPU ceiling |
| CPU | `cpufreq/policy*/scaling_max_freq`, `energy_performance_preference`, `scaling_governor`, `boost` | ceiling, EPP, governor |
| GPU | `power_dpm_force_performance_level`, `pp_od_clk_voltage` | DPM, SCLK cap |
| NPU | `amdxdna/{bind,unbind}` | driver on/off |
| Fans | `/sys/class/ec_su_axb35/fan*` | curve, fixed level, RPM |

Apply order matters: firmware profile first (it can change the CPU ceiling),
then CPU/GPU/NPU, then the SMU limits (because changing the firmware profile
rewrites the power limits), and fans last.

## Limitations and safety

- **SMU limits are volatile.** A reboot restores the BIOS limits. The app
  reapplies the saved profile at startup if autostart is enabled.
- **Official cTDP is 45–120 W** (some boards 130 W). Below 45 W the firmware may
  ignore or clamp the value; the slider allows 15 W for idle scenarios, but the
  real result depends on the BIOS.
- **GPU**: overdrive exposes only SCLK 600–3000 MHz, with no voltage control.
  There is no overclock above 3000 MHz through this interface;
  `ppfeaturemask` and the BIOS may refuse the write (the app reports it).
- **NPU**: the mainline kernel does not expose frequency/voltage for XDNA 2.
  You can only turn the driver off (idle savings) or on.
- **Curve Optimizer** (−30…0) can cause instability. Start with small values
  (−5, −10) and test. Reset to 0 or reboot to recover.
- **power-profiles-daemon** may rewrite `platform_profile` when the power
  source changes. On a desktop this is rare; if it happens, reapply the preset.
- **Fans** depend on EC/BIOS; direct control only when the kernel exposes the
  EC interface (for example the AXB35 driver).
- **On the EVO-X5 Pro**, a custom fan curve is not exposed by the kernel; use
  the BIOS (Smart Fan) or a compatible EC driver.

## Uninstall

```bash
sudo ./uninstall.sh          # keeps /var/lib/gorgonhalopower
sudo ./uninstall.sh --purge  # also removes saved state
```

RyzenAdj stays installed because other tools may use it.

## Development

```bash
cd ~/Documents/Code/GorgonHaloPower
PYTHONPATH=. python3 -m unittest discover -s tests -v
```

Tests use a fake sysfs (`tests/helpers.py`) and a fake RyzenAdj, so they run
without root. For a demo without real writes:

```bash
python3 -m gorgonhalopower.daemon --dry-run --socket /tmp/gorgonhalopower-demo.sock \
  --state-dir /tmp/gorgonhalopower-demo-state
GORGONHALOPOWER_SOCKET=/tmp/gorgonhalopower-demo.sock python3 -m gorgonhalopower
```

Structure:

```
GorgonHaloPower/
├── gorgonhalopower/
│   ├── backend.py      # sysfs, amdgpu, amdxdna, RyzenAdj, sensors, EC fans
│   ├── daemon.py       # root service + JSON socket + fan/state persistence
│   ├── client.py       # Unix socket client
│   ├── cli.py          # gorgonhalopowerctl
│   ├── app.py          # GTK4 / libadwaita
│   ├── model.py        # Settings, Capabilities, FanSettings, presets
│   ├── session.py      # tray lock, GUI/tray launch helpers
│   ├── tray.py         # GTK3/Ayatana status-bar icon
│   └── constants.py
├── data/               # .desktop, .service, autostart, icon
├── docs/preview.png
├── scripts/            # RyzenAdj, GPU overdrive, experimental EC driver
├── tests/
├── install.sh
└── uninstall.sh
```

## License

MIT. See [LICENSE](LICENSE).
