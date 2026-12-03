# Gorgon Halo Power

Configure power consumption of AI Box.

Controlul puterii pentru mini-PC-uri cu **AMD Ryzen AI Max (Strix Halo)** pe Linux.
Un slider mare pentru consum, cinci scenarii pregătite și reglaje fine pentru CPU,
GPU și NPU — fără să editezi sysfs de mână.

![Interfața Gorgon Halo Power](docs/preview.png)

Testat pe **GMKtec EVO-X5 Pro** cu **AMD Ryzen AI Max+ PRO 495**, Radeon 8065S,
192 GB RAM, Ubuntu 26.04 și kernel 7.0. Aplicația detectează hardware-ul la runtime,
deci merge pe orice sistem Strix Halo cu kernel recent.

Interfața, detectarea hardware și logica de aplicare au fost rulate pe această
mașină în modul simulare (fără scrieri privilegiate); scrierile reale în
sysfs/SMU se activează după `sudo ./install.sh`.

## Ce face

- **Slider de putere 15–130 W** — scrie limita în SMU prin RyzenAdj
  (`STAPM`, `PPT FAST`, `PPT SLOW`, `Tctl`), exact ca un tool de TDP.
- **Cinci presetări** pentru tranziții rapide:

  | Preset | Țintă | CPU | GPU | NPU | Când |
  |---|---|---|---|---|---|
  | Remote | 25 W | 1.8 GHz, boost off | DPM low, SCLK ≤ 1000 MHz | oprit | lucrezi cu un LLM remote, mașina poate sta la consum minim |
  | Eco | 35 W | 2.2 GHz, boost off | SCLK ≤ 1400 MHz | oprit | navigare, documente, sesiuni lungi |
  | Echilibrat | 55 W | auto | auto | pornit | utilizare normală |
  | LLM local | 90 W | auto (boost) | auto (până la 3000 MHz) | pornit | inferență locală pe iGPU |
  | Maxim | 120 W | auto (boost) | auto | pornit | batch-uri grele, benchmark |

- **Profil firmware ACPI** (`low-power` / `balanced` / `performance`). Pe EVO-X5 Pro
  profilul `low-power` limitează CPU-ul la 3.1 GHz; `balanced` și `performance`
  deblochează boost-ul de 5.25 GHz. De aceea presetările de putere mare schimbă
  și profilul.
- **CPU**: plafon de frecvență per policy, boost on/off, EPP
  (`power` … `performance`), guvernator.
- **GPU integrat**: nivel DPM (`auto` / `low` / `high`) și plafon SCLK prin
  `pp_od_clk_voltage` (600–3000 MHz; plafonul cere bitul de overdrive din
  `amdgpu.ppfeaturemask`).
- **NPU XDNA 2**: pornire/oprire prin bind/unbind pe driverul `amdxdna`.
- **Ventilatoare**: curbă hardware pe plăci cu driver EC (`ec_su_axb35`),
  cu praguri de temperatură, mod auto/curbă/fix și RPM live. Pe EVO-X5 Pro,
  unde kernelul nu expune EC-ul, cardul arată modul firmware (BIOS/P-MODE).
- **Undervolt CPU** (Curve Optimizer, 0…−30) și limită termică Tctl prin RyzenAdj.
- **Telemetrie live**: putere pachet (PPT), temperaturi CPU/GPU, frecvențe,
  SCLK, încărcare GPU, RAM, stare NPU.
- **Persistență**: ultimul profil este salvat și reaplicat automat la boot.
- **Iconiță în bara de sus** (Ubuntu AppIndicators) cu meniul **Open / Stop**:
  Open deschide fereastra, Stop închide fereastra și iconița. Pornește automat
  la login și rămâne în fundal.
- **CLI** (`gorgonhalopowerctl`) pentru scripting și **daemon root** cu socket Unix.

## Instalare

Necesită Ubuntu/Debian cu GNOME, Python 3.10+, PyGObject, GTK 4, libadwaita
și `gir1.2-ayatanaappindicator3-0.1` pentru iconița din bara de sus
(instalarea o face automat).

```bash
cd ~/Documents/Code/GorgonHaloPower
sudo ./install.sh --with-ryzenadj
```

Installer-ul:

1. copiază aplicația în `/opt/gorgonhalopower`;
2. creează grupul `gorgonhalopower`, adaugă utilizatorul curent și îl autorizează
   în `/etc/gorgonhalopower/allowed_uids`;
3. instalează și pornește `gorgonhalopowerd.service` (root, cu socket în
   `/run/gorgonhalopower/control.sock`);
4. instalează intrarea din meniu, iconița și autostart-ul pentru tray
   (`~/.config/autostart/ro.solitarium.GorgonHaloPower.desktop`);
5. cu `--with-ryzenadj` compilează [RyzenAdj](https://github.com/FlyGoat/RyzenAdj)
   din sursă în `/usr/local/bin/ryzenadj` (necesită `apt`, `cmake`, `libpci-dev`).

După instalare, rulează o dată `gorgonhalopower` pentru a porni iconița în
sesiunea curentă; la următorul login pornește singură.

Dacă nu vrei să instalezi RyzenAdj acum:

```bash
sudo ./install.sh --no-ryzenadj
```

Aplicația pornește și fără el, dar slider-ul de wați nu poate limita exact
consumul; presetările încă aplică profilul firmware și plafoanele CPU/GPU.

### Cerințe pentru control exact în wați

1. **Secure Boot dezactivat** în BIOS (RyzenAdj are nevoie de acces MMIO).
2. **`iomem=relaxed`** în kernel cmdline dacă `/dev/mem` este strict:

   ```bash
   sudo sed -i 's/GRUB_CMDLINE_LINUX_DEFAULT="\(.*\)"/GRUB_CMDLINE_LINUX_DEFAULT="\1 iomem=relaxed"/' /etc/default/grub
   sudo update-grub
   sudo reboot
   ```

3. Verifică totul cu:

   ```bash
   gorgonhalopowerctl doctor
   ```

Doctorul raportează Secure Boot, lockdown, `/dev/mem`, `iomem=relaxed`,
starea RyzenAdj, profilurile firmware, overdrive-ul GPU și NPU.

### Overdrive GPU (pentru plafonul SCLK)

Pentru a putea scrie în `pp_od_clk_voltage`, kernelul are nevoie de bitul
`0x4000` în masca amdgpu. Verifică:

```bash
cat /sys/module/amdgpu/parameters/ppfeaturemask
# exemplu: 0xfff7bfff  ->  fără 0x4000
```

Dacă lipsește, adaugă în `/etc/default/grub` (în `GRUB_CMDLINE_LINUX_DEFAULT`):

```
amdgpu.ppfeaturemask=0xfff7ffff
```

apoi:

```bash
sudo update-grub
sudo reboot
```

Valoarea `0xfff7ffff` este masca ta actuală (`0xfff7bfff`) cu bitul `0x4000`
activat. Nu folosi `0xffffffff` decât dacă știi ce faci: activează și funcții
experimentale. Fără acest bit, **DPM low/high funcționează**, dar plafonul
SCLK este refuzat de driver; Gorgon Halo Power îți arată eroarea.

Sau rulează scriptul care calculează masca și face backup la GRUB:

```bash
sudo ./scripts/enable-gpu-overdrive.sh
sudo reboot
```

## Utilizare

Deschide **Gorgon Halo Power** din meniul de aplicații sau rulează:

```bash
gorgonhalopower
```

1. Alege o presetare (Remote / Eco / Echilibrat / LLM local / Maxim) sau mișcă
   slider-ul de putere.
2. Apasă **Aplică**. Setările ajung în daemon, care scrie în sysfs/SMU.
3. Pentru reglaje fine, derulează la cardurile **Procesor**, **GPU integrat**,
   **NPU**, **Profil firmware** și **SMU**.

„Reaplică la pornire” salvează profilul curent în `/var/lib/gorgonhalopower/state.json`.

### Startup, tray și persistență

- La login, `gorgonhalopower-tray` pornește automat și afișează iconița în bara
  de sus. Fereastra principală nu se deschide singură.
- Iconița folosește extensia **Ubuntu AppIndicators** (activă implicit pe
  Ubuntu). Dacă nu apare, verifică:
  `gnome-extensions enable ubuntu-appindicators@ubuntu.com`.
- Click pe iconiță → **Open** (deschide fereastra) sau **Stop** (închide
  fereastra și iconița).
- **Stop nu oprește daemonul**: setările rămân active, iar serviciul le
  reaplică la următorul boot dacă „Reaplică la pornire” este activ. Pentru a
  readuce iconița, rulează din nou `gorgonhalopower` sau deloghează-te/reloghează-te.
- Pentru a opri definitiv pornirea automată a iconiței:
  `rm ~/.config/autostart/ro.solitarium.GorgonHaloPower.desktop`.
- `gorgonhalopower --no-tray` pornește doar fereastra, fără iconiță (debug).
- Autostart-ul iconiței este separat de „Reaplică la pornire” al daemonului:
  primul pornește tray-ul la login, al doilea reaplică limitele de putere salvate.
- Comenzile au și aliasuri scurte: `gorgon-halo-power`,
  `gorgon-halo-powerctl`, `gorgon-halo-power-tray`.

### CLI

```bash
gorgonhalopowerctl status                 # stare + senzori
gorgonhalopowerctl preset remote          # 25 W, CPU/GPU limitate, NPU oprit
gorgonhalopowerctl preset local           # 90 W, boost deblocat, pentru LLM local
gorgonhalopowerctl apply --watts 45 --cpu-max 2600 --gpu-cap --gpu-max 1600
gorgonhalopowerctl reset                  # revine la valorile de bază
gorgonhalopowerctl doctor                 # diagnostic
gorgonhalopowerctl autostart off          # nu reaplica profilul salvat la boot
```

Exemplu de automatizare înainte/după o sesiune locală:

```bash
gorgonhalopowerctl preset local
llama-server -m model.gguf ...
gorgonhalopowerctl preset remote
```

### Ventilatoare și fan curve

EVO-X5 Pro are **3 ventilatoare** (2× 8030 CPU + 1× 8015 sistem), dar
kernelul actual **nu expune niciun PWM/EC** pentru ele: sunt conduse de
EC/BIOS. Pe această mașină, cardul **Ventilatoare** din aplicație afișează
„Firmware (EC/BIOS)” și îți spune să folosești curba din BIOS (dacă există
opțiunea Smart Fan) sau modurile P-MODE (Silent/Balanced/Performance), care
schimbă și comportamentul ventilatoarelor.

Pentru plăcile **Sixunited AXB35-02** (GMKtec EVO-X2, Bosgame M5, FEVM FA-EX9,
Peladn YO1, NIMO, Corsair AI Workstation 300) există driverul comunitar
[ec_su_axb35-linux](https://github.com/cmetz/ec-su_axb35-linux). Dacă îl
instalezi, apare `/sys/class/ec_su_axb35` și Gorgon Halo Power activează
automat editorul de curbă:

```bash
gorgonhalopowerctl fan
gorgonhalopowerctl fan --mode curve --points 45,55,65,75,85
gorgonhalopowerctl fan --mode fixed --level 3
gorgonhalopowerctl fan --mode auto
```

Editorul folosește 5 praguri de temperatură pentru treptele 20/40/60/80/100%;
rampdown-ul se calculează cu 5 °C sub rampup.

**Experimental, doar dacă știi ce faci:** driverul AXB35 **nu este confirmat
pentru EVO-X5 Pro**. Îl poți încerca explicit:

```bash
sudo ./scripts/install-axb35-ec.sh
```

Scriptul avertizează, compilează modulul din sursă și îl încarcă. Revenire:
`sudo rmmod ec_su_axb35` (readuce ventilatoarele în auto). Dacă nu apare
`/sys/class/ec_su_axb35` sau valorile RPM sunt aiurea, nu insista: folosește
curba din BIOS.

## Cum funcționează

Daemonul rulează ca root și este singurul care scrie în hardware. GUI-ul și CLI-ul
vorbesc cu el printr-un socket Unix cu protocol JSON; accesul este limitat la
root și la utilizatorii din `/etc/gorgonhalopower/allowed_uids` sau grupul `gorgonhalopower`
(verificat cu `SO_PEERCRED`, nu doar prin permisiunile fișierului socket).

| Strat | Interfață | Folosit pentru |
|---|---|---|
| Putere pachet | `ryzenadj --stapm-limit/--fast-limit/--slow-limit/--tctl-temp` | ținta în wați, limita termică |
| Firmware | `/sys/firmware/acpi/platform_profile` | modul ACPI al platformei, plafonul CPU |
| CPU | `cpufreq/policy*/scaling_max_freq`, `energy_performance_preference`, `scaling_governor`, `boost` | plafon, EPP, guvernator |
| GPU | `power_dpm_force_performance_level`, `pp_od_clk_voltage` | DPM, plafon SCLK |
| NPU | `amdxdna/{bind,unbind}` | pornire/oprire driver |

Ordinea de aplicare este importantă: mai întâi profilul firmware (care poate
schimba plafonul CPU), apoi CPU/GPU/NPU, iar la final limitele SMU (pentru că
schimbarea profilului firmware rescrie limitele de putere).

## Limitări și siguranță

- **Limitele SMU sunt volatile.** Un reboot readuce limitele BIOS-ului. Aplicația
  reaplică profilul salvat la pornire dacă autostart-ul este activ.
- **cTDP oficial 45–120 W** (unele plăci 130 W). Sub 45 W firmware-ul poate
  ignora sau limita valoarea; slider-ul permite 15 W pentru scenarii de repaus,
  dar rezultatul real depinde de BIOS.
- **GPU**: overdrive-ul expune doar SCLK 600–3000 MHz, fără tensiune. Nu există
  overclock peste 3000 MHz prin această interfață; `ppfeaturemask` și BIOS-ul
  pot refuza scrierea (aplicația raportează eroarea).
- **NPU**: kernelul mainline nu expune frecvență/voltaj pentru XDNA 2. Poți doar
  să oprești driverul (economie la repaus) sau să-l pornești.
- **Curve Optimizer** (−30…0) poate cauza instabilitate. Începe cu valori mici
  (−5, −10) și testează. Resetarea la 0 sau reboot-ul revine la normal.
- **power-profiles-daemon** poate rescrie `platform_profile` când se schimbă
  sursa de alimentare. Pe desktop nu apare des; dacă se întâmplă, reaplică
  presetul.
- **Ventilatoarele** depind de EC/BIOS; control direct doar când kernelul
  expune interfața EC (de exemplu driverul AXB35).
- **Pe EVO-X5 Pro**, curba custom de ventilatoare nu este expusă de kernel;
  este nevoie de BIOS (Smart Fan) sau de un driver EC compatibil.

## Dezinstalare

```bash
sudo ./uninstall.sh          # păstrează /var/lib/gorgonhalopower
sudo ./uninstall.sh --purge  # șterge și starea salvată
```

RyzenAdj rămâne instalat, pentru că poate fi folosit și de alte utilitare.

## Dezvoltare

```bash
cd ~/Documents/Code/GorgonHaloPower
PYTHONPATH=. python3 -m unittest discover -s tests -v
```

Testele folosesc un sysfs fals (`tests/helpers.py`) și un RyzenAdj fals, deci
pot rula fără root. Pentru o demonstrație fără scrieri reale:

```bash
python3 -m gorgonhalopower.daemon --dry-run --socket /tmp/gorgonhalopower-demo.sock \
  --state-dir /tmp/gorgonhalopower-demo-state
GORGONHALOPOWER_SOCKET=/tmp/gorgonhalopower-demo.sock python3 -m gorgonhalopower
```

Structura:

```
gorgonhalopower/
├── gorgonhalopower/
│   ├── backend.py     # sysfs, amdgpu, amdxdna, RyzenAdj, senzori
│   ├── daemon.py      # serviciu root + socket JSON
│   ├── client.py      # client Unix socket
│   ├── cli.py         # gorgonhalopowerctl
│   ├── app.py         # GTK4 / libadwaita
│   ├── model.py       # Settings, Capabilities, presetări
│   ├── session.py     # lock pentru tray, lansare GUI/tray
│   ├── tray.py        # iconița GTK3/Ayatana din bara de sus
│   └── constants.py
├── data/              # .desktop, .service, autostart, iconiță
├── scripts/           # build RyzenAdj, overdrive GPU, driver EC experimental
├── tests/
└── install.sh
```

## Licență

MIT. Vezi [LICENSE](LICENSE).
