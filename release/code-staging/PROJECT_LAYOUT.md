# Project layout

SuperAgent / MPOPLAY AUTO WD — one codebase, several **flows** (websites) that
share the same phones, the same bank modules and the same configuration.

```
MPOPLAY AUTO WD
│
├─ ENTRY POINTS (python) ────────────────────────────────────────────────┐
│  Mpobot.py            main app + Mystic flow (MPOPLAY)   → /           │
│  MasterDashboard.py   Master (PC farm)                    → :7070     │
│  markisa_server.py    Markisa flow                        → /markisa  │
│  macan_server.py      MACAN flow                          → /macan    │
│  qqdewa_server.py     QQDEWA flow                         → /qqdewa   │
│  sepuh_server.py      SEPUHPLAY flow                        → /sepuh    │
│  wd_agent.py          Shared multi-site WD Agent (Mystic/MACAN/Markisa/NNGaming/Tonga/Nekat/Persik)                      │
│  sheet_logger.py      ONE Google-Sheet writer used by every flow       │
│  updater.py           updater (checks / installs releases)             │
│  auth.py              login, roles, audit log                         │
│  remote_config.py     remote settings sync                             │
│  node_identity.py     node id / hostname                               │
│  migrate_csv_to_sqlite.py   one-off CSV → SQLite migration            │
│
├─ WEB PANELS (html) ───────────────────────────────────────────────────┐
│  index.html               MPOPLAY panel      /mystic                   │
│  markisa.html             Markisa panel      /markisa                  │
│  macan.html               MACAN panel        /macan                    │
│  qqdewa.html              QQDEWA panel       /qqdewa                   │
│  sepuh.html               SEPUHPLAY panel    /sepuh                    │
│  flow_selector_public.html  the flow picker  /flow-selector            │
│  master_dashboard.html    Master dashboard                            │
│
├─ LOGOS ───────────────────────────────────────────────────────────────┐
│  octopus_logo.png  MPOPLAY   macan.png  MACAN tiger                    │
│  markisa.png       Markisa lion   qqdewa.png  QQDEWA                    │
│  sepuh.png         SEPUHPLAY    flow.png    SuperAgent                  │
│  MPO.ico / MPOMaster.ico / superagentv2.ico   (exe icons)             │
│
├─ SHARED CONFIG — do NOT delete, every flow reads these ───────────────┐
│  phone_ips.json      devices: IP + name + per-bank name/pin/password   │
│  sheet_config.json   Google Sheet: url, token, fees, column map       │
│  bank_methods.txt    which banks the bot pays (MPay / Manual)          │
│  bank_aliases.txt    fixes mis-spelled bank names from the site       │
│  device_locks.json   runtime device locks (shared phones)              │
│  checker_config.json checker device / settings                        │
│  agent_settings.json Mystic + Teams links                             │
│  version.json        app version                                       │
│
├─ PER-FLOW DATA (created automatically, safe to delete when empty) ─────┐
│  macan_data/   markisa_data/   qqdewa_data/   sepuh_data/   wd_agent_data/             │
│  master_data/  auth_data/     logs/                                  │
│  screenshots/  archive/  backup/                                       │
│
├─ CODE ────────────────────────────────────────────────────────────────┐
│  banks/          the bank modules (BCA, BNI, BRI, Mandiri, DNM)         │
│  core/           config, database, device manager, name matcher        │
│  utils/          file helpers                                         │
│  tools/          adb.exe (required!), scrcpy, cloudflared             │
│
└─ BUILD / PUBLISH (outputs — regenerated, safe to delete) ─────────────┐
   build-v2.ps1          build the node exe      → build/, dist/         │
                         → dist\node\SuperAgent\SuperAgent.exe            │
                         (all 5 flows + login + flow selector in ONE app) │
   build-master-v2.ps1   build the master exe    → build/, dist/         │
                         → dist\master\Master\Master.exe                  │
   publish-update.ps1    make the release zips   → release/               │
   cleanup.ps1           delete everything in that group again            │
   superagentv2.spec / superagentv1.spec   PyInstaller specs           │
```

**Two programs, five sites:** `SuperAgent.exe` serves every flow
(MPOPLAY `/`, Markisa `/markisa`, MACAN `/macan`, QQDEWA `/qqdewa`,
SEPUHPLAY `/sepuh`) on one port — the flow selector picks between them.
`Master.exe` is the separate PC-farm dashboard.

## Rules of thumb

| Folder | Can I delete it? |
|---|---|
| `build/`, `dist/`, `release/` | **Yes** — recreated by the build/publish scripts |
| `__pycache__/` | **Yes** — recreated automatically |
| `*_data/`, `logs/`, `screenshots/`, `archive/` | Yes, when the app is stopped (runtime data) |
| `banks/`, `core/`, `utils/`, `tools/` | **No** — the app needs them |
| `phone_ips.json`, `sheet_config.json`, `bank_methods.txt`, `bank_aliases.txt` | **No** — shared by every flow |

## Shared in one place

* **Devices** – `phone_ips.json` (IP + name + bank toggles + credentials).
  Rename a phone in *any* flow → it shows up in all of them.
* **Google Sheet** – `sheet_config.json` (one Apps Script, one column map).
* **Bank modules** – `banks/` is imported by every flow.

## After building

```powershell
.\cleanup.ps1      # removes build\, dist\, release\ and the caches again
```
