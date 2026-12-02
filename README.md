# VCF Backup Retention Manager

Manages retention of VMware Cloud Foundation backups stored on a Linux or
Windows server (received via SCP / SFTP / SMB). Pure Python 3.8+ standard
library; no external dependencies for the retention script itself.

Supports the following VCF backup formats out of the box:

| Component | VCF version | Type | Pattern |
|---|---|---|---|
| SDDC Manager | 5.x and 9.x | file | `sddc-manager-backup/vcf-backup-<host>-<domain>-<YYYY-MM-DD-HH-MM-SS>.tar.gz` (and matching `.sha256`) |
| NSX-T / NSX | 5.x and 9.x | directory | NSX up to 4.2.3: `cluster-node-backups/<ver>-IPv4-<uuid>-<ip>/backup-<YYYY-MM-DDTHH_MM_SS>UTC/`<br>NSX 4.2.4+ / VCF 9: `nsx-bkp/<ver>-IPv4-<uuid>-<ip>/backup-<YYYY-MM-DDTHH_MM_SS>UTC/` |
| NSX inventory summaries | 5.x and 9.x | file | NSX up to 4.2.3: `inventory-summary/<node>/inventory-<ts>UTC.json`<br>NSX 4.2.4+ / VCF 9: `nsx-inv/<node>/inv-<ts>UTC.json` |
| vCenter Server (VAMI) | 5.x and 9.x | directory | `vCenter/sn_<fqdn>/{M,S}_<version>_<YYYYMMDD>-<HHMMSS>_[<suffix>]/` |
| AVI Load Balancer | 9.x | file | `avi_backup/<host>-<uuid>/backup_<scheduler>_<YYYYMMDD>_<HHMMSS>.json` |
| NSX License Hub (SSP licensing) | 5.x and 9.x | directory | `licence-hub/ssp/licensing/<host>/<version>/<YYYY-M-D>/<uuid>/ssp_backup.tar.gz.enc` |
| Fleet Management (etcd, ops-logs, salt, salt-raas, vcd-migrator, vcf-sddc-lcm, vcfa, vsp) | 9.x | directory | `fleet/<host>/vcf/backups/<uuid>/<version>/<component>/<uuid>/<version>/<YYYY-MM-DDTHH-MM-SSZ>/` |

---

## Table of contents

1. [Quick start](#quick-start)
2. [Files in this package](#files-in-this-package)
3. [Configuration wizard](#configuration-wizard)
4. [Configuration file (JSON) reference](#configuration-file-json-reference)
5. [Built-in presets](#built-in-presets)
6. [Custom patterns](#custom-patterns)
7. [Worked example: real VCF 5.2.x deployment](#worked-example-real-vcf-52x-deployment)
8. [Installation - Linux](#installation---linux)
9. [Installation - Windows 10](#installation---windows-10)
10. [First run, scheduling, monitoring](#first-run-scheduling-monitoring)
11. [Safety](#safety)

---

## Quick start

The fastest path:

```bash
# Linux (also fine on macOS)
pip install colorama
python3 vcf_retention_wizard.py
# Choose:  3) Autodetect VCF 5.2.x  (or 4) for VCF 9.x)
# Point at your top-level backup folder, e.g. /home/backup
# Confirm what the wizard found

# Test (no deletes!)
python3 vcf_backup_retention.py -c vcf-retention-config.json --dry-run --verbose

# Schedule via cron
sudo crontab -e
# add: 15 3 * * * /usr/bin/python3 /opt/backup_retention_manager/vcf_backup_retention.py -c /opt/backup_retention_manager/vcf-retention-config.json
```

That's it. The rest of this document explains how everything works.

---

## Files in this package

| File | Purpose |
|---|---|
| `vcf_backup_retention.py` | The retention script. No external dependencies. Run it via cron / Task Scheduler. |
| `vcf_retention_wizard.py` | Interactive wizard that builds the JSON config. Requires `colorama`. |
| `config.json` | Example config covering both VCF 5.2.x and VCF 9.x |
| `config-vcf52.json` | Example for VCF 5.2.x only |
| `config-vcf9.json` | Example for VCF 9.x only |
| `README.md` | This file |

---

## Configuration wizard

`vcf_retention_wizard.py` is the recommended way to build a config.

### Requirements

```bash
pip install colorama
```

That's it. Editable default values in prompts use raw terminal mode
(`termios` on Linux/macOS, `msvcrt` on Windows) - no extra packages needed.

### Four setup modes

When the wizard starts:

```
Choose a setup mode:
  1) Simple    - guided setup using built-in VCF presets (recommended)
  2) Advanced  - full control: custom targets, regex patterns, overrides
  3) Autodetect VCF 5.2.x - point at a top folder, wizard finds instances
  4) Autodetect VCF 9.x   - point at a top folder, wizard finds instances
```

**If you already have backups landing on the server, use 3 or 4.** The
wizard scans the folder, finds your instances, identifies their components,
and proposes a complete config. You only confirm or adjust.

If you are setting up before any backup arrives, use `1` (simple). Use `2`
(advanced) only when you need non-VCF backups or custom regex.

### Editable defaults

Where a default value is offered, it is **pre-filled at the cursor** and
you can edit it freely - move the cursor anywhere within the line and
insert/delete characters at any position. No need to retype the whole
default just to change one part.

```
Where on this server do backups land? (base path): /backup█
                                                          ↑ cursor (blinking)
```

Keyboard shortcuts inside an editable prompt:

| Key | Action |
|---|---|
| ← / → | Move cursor one character left / right |
| Home / Ctrl-A | Jump to start of line |
| End / Ctrl-E | Jump to end of line |
| Ctrl-← / Ctrl-→ | Jump one word left / right (path separators count) |
| Backspace | Delete character to the left of the cursor |
| Delete | Delete character to the right of the cursor |
| Ctrl-W | Delete the previous word |
| Ctrl-U | Delete from cursor to start of line |
| Ctrl-K | Delete from cursor to end of line |
| Enter | Accept the (possibly edited) value |
| Ctrl-C | Cancel the wizard |
| Ctrl-D | Cancel (when the line is empty) |

Word boundaries include spaces, tabs, slashes, backslashes, colons, and
dots - so `Ctrl-W` on `/var/log/vcf-backup-retention.log` deletes one path
segment at a time, `Ctrl-←` jumps backward by segment, etc.

When the wizard runs without a TTY (piped input for automation), it falls
back to a `[default]: ` prompt where empty input means "accept default".

### Mode 3 / 4: Autodetect

You provide one top-level path (e.g. `/home/backup`). The wizard:

1. Scans subdirectories and identifies which ones look like VCF backup
   instances. Anything without a recognised backup is reported as
   "skipped" (typically a freshly set-up environment with no backups
   yet, or unrelated content like logs).
2. For each instance, identifies which components are present (SDDC
   Manager files, NSX backup folders, NSX inventory JSON, vCenter VAMI
   folders, VCF 9 Fleet folders).
3. Guesses VCF version per instance from the components found (Fleet
   present → VCF 9.x, otherwise → VCF 5.2.x).
4. Asks you to confirm each instance and each component, with sensible
   default retention values.

#### Example: real /home/backup after an NSX upgrade

```
Scanning /home/backup ...
  Found 7 candidate instance(s):
    b-vcf        VCF 5.2.x  (sddc_manager, nsx, nsx, nsx_inventory, nsx_inventory, vcenter)
    c-vcf        VCF 5.2.x  (sddc_manager, nsx, nsx, nsx_inventory, nsx_inventory, vcenter)
    licence-hub  VCF 5.2.x  (nsx_license_hub)
    m-vcf        ...
```

`nsx` appears twice because both `nsx-bkp/` (current) and
`cluster-node-backups/` (before the NSX upgrade) hold backups. Target
names carry the instance and the folder:

```
[b-vcf] VCF 5.2.x - NSX backups (backup-*UTC folders) [nsx-bkp]
[b-vcf] VCF 5.2.x - LEGACY NSX backups (backup-*UTC folders) [cluster-node-backups]
[b-vcf] VCF 5.2.x - NSX inventory (inventory-*/inv-*.json) [nsx-inv]
[licence-hub] VCF 5.2.x - NSX License Hub (SSP licensing)
```

Re-running autodetect with the saved config loaded reports
`[6 already in config]` per instance and adds only new folders.

#### How detection works

- **An instance** is an immediate subdirectory that contains at least
  one item (file or folder, possibly several levels deep) matching one
  of the built-in presets. Empty subdirectories or unrelated content
  are reported but skipped.
- **A component** is detected in **every** conventional subfolder that
  holds matching backups - so after an NSX upgrade both `nsx-bkp/` and
  the old `cluster-node-backups/` get a target (the old one is named
  `LEGACY ...`, keeps 7 backups, and has stale warnings off). If no
  conventional folder exists, the instance folder itself is scanned.
  Hints per component:
  - `sddc_manager`    → `sddc-manager-backup`, `sddc-manager`
  - `nsx`             → `nsx-bkp` (NSX 4.2.4+), `cluster-node-backups` (older), `nsx`, `nsx-t`
  - `nsx_inventory`   → `nsx-inv` (NSX 4.2.4+), `inventory-summary` (older)
  - `vcenter`         → `vCenter`, `vcenter`, `vc`
  - `avi_backup`      → `avi_backup`, `avi-backup`, `avi`
  - `nsx_license_hub` → the instance folder itself (e.g. `licence-hub/`)
  - `vcf9_fleet`      → `fleet`, `fleet-backups`
- Folders whose name starts with `.` or `_` (e.g. `_logs`) are ignored.
- The scanned top folder is added to `watch_roots`, so every run warns
  about data that no target covers.
- **VCF version** is guessed from the components found: presence of
  `vcf9_fleet` or `avi_backup` marks the instance as VCF 9.x, otherwise
  VCF 5.2.x. If your autodetect mode does not match the detected
  version, the wizard prints a warning before asking you to include or
  skip the instance.

### Mode 1: Simple

Guided setup with multi-instance support. Steps:

1. (Optionally) load an existing config to add more instances to it.
2. Log file path.
3. **For each instance:**
   - Pick the VCF version (5.2.x or 9.x).
   - Provide an instance label (e.g. `b-vcf`, `prod`).
   - Provide the SFTP root path (default `/home/backup/<label>`).
   - For each component: include? path? keep_days? keep_minimum?
4. "Add another instance?" — repeat as many times as needed.

### Mode 2: Advanced

Full control:

- Optionally load an existing config to add more targets to it.
- Logging settings (level, max file size, rotation count).
- Add targets one at a time:
  - **Preset target**: pick a preset, optionally override `pattern`,
    `min_age_minutes`, mix `keep_days` with `keep_count`.
  - **Custom target**: define everything by hand - `type` (file or
    directory), regex `pattern`, `timestamp_formats`, `recursive`,
    retention. For file mode, the wizard offers a catalog of common
    regex patterns (PostgreSQL dumps, ISO timestamps, date-only
    filenames, mtime fallback, etc.) to pick from or adapt.

### Re-running the wizard with an existing config

All four modes can load an existing config and append to it:

```
Start from an existing config (to add more instances to it)? [y/N]: y
Path to existing config: /opt/backup_retention_manager/vcf-retention-config.json
```

In autodetect modes, components already in the loaded config are
**deduplicated** automatically:

```
Found 4 candidate instance(s):
    b-vcf   VCF 5.2.x  (...)  [4 already in config]
    c-vcf   VCF 5.2.x  (...)  [4 already in config]
    u-vcf   VCF 5.2.x  (sddc_manager, nsx, nsx_inventory, vcenter)  [3 already in config]

  --- Instance: u-vcf ---
  Component: NSX inventory summaries (inventory-*.json)
  Detected at: /home/backup/u-vcf/inventory-summary
  Include this component? [Y/n]:
  ...
```

Only new components are added; nothing already present is duplicated.
This makes incremental setup easy - run the wizard once on day 1, run it
again later when more components arrive, and only the diff is asked
about.

### Troubleshooting

- **"Value cannot be empty."** - you pressed Enter on a prompt that
  required input (a name with no default). Type a value.
- **"'foo' is not a valid integer."** - re-enter a number.
- **Cursor stays at start, can't see default** - your terminal does
  not support raw mode (rare). The wizard falls back to `[default]: `
  prompts; press Enter to accept or type a new value.
- **Coloured output looks like garbage** (`\x1b[1;36m...`) - either
  your terminal does not render ANSI (rare on modern Windows 10+ and
  any Linux terminal) or `colorama` is not installed.
- **Wizard exits with `Cancelled by user.`** - you pressed Ctrl-C
  or Ctrl-D. No file is saved.

---

## Configuration file (JSON) reference

The retention script reads a JSON config that looks like this:

```json
{
  "log": {
    "file": "/var/log/vcf-backup-retention.log",
    "level": "INFO",
    "max_size_mb": 10,
    "backup_count": 5
  },
  "watch_roots": ["/home/backup"],
  "stale_warn_days": 3,
  "disk_warn_percent": 85,
  "backup_targets": [
    {
      "name": "[b-vcf] SDDC Manager",
      "enabled": true,
      "path": "/home/backup/b-vcf/sddc-manager-backup",
      "preset": "sddc_manager",
      "min_age_minutes": 60,
      "retention": {
        "keep_days": 30,
        "keep_minimum": 7
      }
    },
    {
      "name": "[b-vcf] NSX backups (nsx-bkp)",
      "enabled": true,
      "path": "/home/backup/b-vcf/nsx-bkp",
      "preset": "nsx",
      "retention": {
        "keep_days": 14,
        "keep_minimum": 24
      }
    }
  ]
}
```

### Top-level keys

| Key | Default | Description |
|---|---|---|
| `log.file` | `/var/log/vcf-backup-retention.log` | Log file (rotated). Keep it **off** the backup volume - when that volume is full, logging there fails too. |
| `log.level`, `log.max_size_mb`, `log.backup_count` | `INFO`, 10, 5 | Logging settings |
| `watch_roots` | none | Folders checked for data that **no target covers** (see [Checks](#checks-run-after-every-run)). Set it to your backup root, e.g. `["/home/backup"]`. |
| `watch_ignore` | none | Paths under `watch_roots` that the unmanaged-data check should ignore |
| `stale_warn_days` | `7` | Warn when the newest backup of a target is older than this many days (`0` = off). Overridable per target. |
| `disk_warn_percent` | `90` | Warn when a filesystem holding a target is filled above this percentage |

### Per-target keys

| Key | Required | Default | Description |
|---|---|---|---|
| `name` | no | path | Display name shown in the log |
| `enabled` | no | `true` | Set to `false` to skip this target without removing it from the config |
| `path` | yes | - | Root directory to scan |
| `preset` | no | - | One of `sddc_manager`, `nsx`, `nsx_inventory`, `vcenter`, `avi_backup`, `nsx_license_hub`, `vcf9_fleet`, `generic_timestamp_dir` |
| `type` | no | from preset / `directory` | `file` or `directory` (overrides preset) |
| `pattern` | no | from preset | Custom regex applied to file/dir name (overrides preset) |
| `timestamp_formats` | no | from preset | List of `strptime` formats to parse age from name |
| `timestamp_tz` | no | from preset / `local` | `utc` if the name carries a UTC time (NSX, Fleet) |
| `complete` | no | from preset | Completeness rule, see [Consistency](#consistency-guarantees) |
| `group_by` | no | none | Advanced: regex that merges several folders into one retention pool. Not used by any preset. |
| `recursive` | no | `true` | Walk into subdirectories |
| `min_age_minutes` | no | `60` | Never touch a backup whose name time **or** newest file modification is younger than this (in-flight protection) |
| `stale_warn_days` | no | top-level value | Per-target override; set `0` on legacy folders that no longer receive backups |
| `retention.keep_days` | one of two | - | Keep backups newer than X days |
| `retention.keep_count` | one of two | - | Keep the newest N **complete** backups (per pool) |
| `retention.keep_minimum` | no | `1` | Always keep the newest N **complete** backups of every pool, regardless of age |

You must set at least one of `keep_days` or `keep_count`. They can be
combined - a backup is kept if any rule says so.

`keep_minimum` and `keep_count` count **backups, not files**: an SDDC
Manager `.tar.gz` and its `.sha256` are one backup.

### Retention logic

For every retention pool (one pool = one parent folder: one NSX node
folder, one vCenter host, one Fleet component version, ...), evaluated
newest first:

1. The newest `keep_minimum` **complete** backups are always kept.
2. Backups younger than `min_age_minutes` are always kept - judged both
   by the time in the name and by the newest file modification inside
   (protects uploads in progress).
3. If `keep_count` is set, the newest `keep_count` complete backups are kept.
4. If `keep_days` is set, any backup with age <= `keep_days` is kept.
5. Anything else is deleted - always as a whole backup.

If a pool has **fewer complete backups than `keep_minimum`** while some
are incomplete, nothing in that pool is deleted and a warning is logged.

### Consistency guarantees

Restoring needs a complete backup, so the engine never leaves a
half-deleted or misleading set behind:

- **A backup is deleted as one unit.** A backup folder is removed with
  all its files (NSX `db.tar` + `fs.tar`, vCenter's 18-22 files, Fleet
  `base.tgz` + incrementals + `manifest.json`). File-based backups that
  share a timestamp in the same folder (SDDC `.tar.gz` + `.sha256`) form
  one set and are deleted together - no orphaned checksum files.
- **Pools never borrow from each other.** Every NSX node folder, every
  vCenter host, every Fleet component keeps its own newest
  `keep_minimum` backups. NSX writes each backup run (cluster + node data)
  into one node folder, and the backup role can move to another node or
  to a new folder after an upgrade (the folder name contains the NSX
  version). The old folder then keeps its newest `keep_minimum` backups
  instead of being wiped.
- **Incomplete backups never count toward the safety floor.** Each
  preset knows what a complete backup contains:

  | Preset | Complete when it contains |
  |---|---|
  | `nsx` | `db.tar` + `fs.tar` (NSX 4.2.4+) or `cluster_backup-*.tar` + `node_backup-*.tar` (older) |
  | `nsx_inventory`, `avi_backup` | the non-empty JSON file |
  | `sddc_manager` | `.tar.gz` + `.sha256` with the same timestamp |
  | `vcenter` | `backup-metadata.json` + `database_full_backup.tar.gz[.enc]` |
  | `nsx_license_hub` | `ssp_backup.tar.gz[.enc]` |
  | `vcf9_fleet` | `manifest.json` + `*.base.tgz`, or `etcd-snapshot-*.enc`, or `*.backup.tgz` (VCF 9.0) |

  On a real server, 16 NSX folders held only `db.tar` (failed or
  interrupted runs). They are logged as `INCOMPLETE` and age out normally,
  but the newest `keep_minimum` complete backups are kept in addition.
- **Zero-byte files don't count** as part of a complete backup.

### Checks run after every run

```
########## Checks ##########
  Unmanaged data under /home/backup: 1001.17 GB NOT covered by any target (never cleaned up):
       330.72 GB    14111 file(s)  /home/backup/x-vcf-t/nsx-bkp
       211.79 GB     9037 file(s)  /home/backup/x-vcf/nsx-bkp
       ...
  Filesystem of /home/backup: total 2.00 TB, used 2.00 TB (100%), free 148.00 KB  <-- above 85%
```

- **Unmanaged data** (needs `watch_roots`): any folder under the
  backup root that no enabled target covers. This catches components
  that start writing to a new folder - e.g. NSX 4.2.4 moved from
  `cluster-node-backups/` to `nsx-bkp/`, and that folder silently filled
  a 2 TB disk because no target pointed at it. Log files (`*.log`,
  `*.log.N`) are ignored.
- **Stale target**: the newest backup of a target is older than
  `stale_warn_days`. Either backups failed (e.g. disk full) or the
  component writes elsewhere now.
- **Filesystem usage** of every volume holding a target.

### `enabled: false`

To temporarily skip a target without removing it from the config:

```json
{
  "name": "VCF 5.2.x - vCenter Server (under maintenance)",
  "enabled": false,
  ...
}
```

The script logs `--- Skipping disabled target: ... ---` and adds
`Targets skipped: N` to the run summary.

---

## Built-in presets

A preset predefines `type`, `pattern`, `timestamp_formats`, and
`recursive` for a known VCF backup format. List them with:

```bash
python3 vcf_backup_retention.py --list-presets
```

### File mode vs directory mode

- **`type: "file"`** - the backup is a single file (`.tar.gz`,
  `.tgz`, `.zip`, `.json`). Pattern matches the **file name**;
  deletion calls `unlink()`.
- **`type: "directory"`** - the backup is a folder containing one or
  more files. Pattern matches the **folder name**; deletion calls
  `rmtree()` on the entire folder.

### How timestamp parsing works

For every preset and custom pattern, age is extracted from the
file/folder name as follows:

1. Apply the regex to the name.
2. If the regex contains capture groups, concatenate them in order
   (no separator) - that's the timestamp string.
3. If the regex has no capture groups, the entire matched name is
   the timestamp string.
4. Try each format in `timestamp_formats` against the string; the
   first that succeeds wins.
5. If none matches, fall back to the file's `mtime`.

This lets one regex pluck the timestamp out of a longer name (like
`vcf-backup-host-2025-04-25-03-00-00.tar.gz` - capture group 1 = the
timestamp), and lets multiple groups represent date and time
separately (like vCenter's `M_..._20260429-104119_` - groups 1+2 =
`20260429104119`).

### Preset: `sddc_manager`

- **Mode:** `file`
- **For:** SDDC Manager file-based backups (VCF 5.x and 9.x).

Files: `vcf-backup-<host>-<domain>-<YYYY-MM-DD-HH-MM-SS>.tar.gz` plus
matching `.sha256` sidecar. The two files with the same timestamp form
**one backup**: they are counted once toward `keep_minimum` and deleted
together, so no orphaned checksum or archive is left behind. A
`.tar.gz` without its `.sha256` (or the other way round) is logged as
`INCOMPLETE`.

```regex
^vcf-backup-.+-(\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2})\.(?:tar\.gz|sha256)$
```

```
/home/backup/b-vcf/sddc-manager-backup/
├── vcf-backup-b-w01-mg01-infra-pcr-cz-2026-04-29-10-53-30.tar.gz
├── vcf-backup-b-w01-mg01-infra-pcr-cz-2026-04-29-10-53-30.sha256
├── vcf-backup-b-w01-mg01-infra-pcr-cz-2026-04-29-11-00-45.tar.gz
└── vcf-backup-b-w01-mg01-infra-pcr-cz-2026-04-29-11-00-45.sha256
```

### Preset: `nsx`

- **Mode:** `directory`
- **For:** NSX-T / NSX backups (VCF 5.x and 9.x).

Folders: `backup-<YYYY-MM-DDTHH_MM_SS>UTC/` under each node UUID
directory. The preset also accepts the older `<YYYY-MM-DD-HH-MM-SS>`
format used by VCF 4.x and earlier.

**The parent folder changed with NSX 4.2.4** (also in VCF 5.2 environments
after an NSX upgrade):

- **NSX up to 4.2.3**: `cluster-node-backups/<ver>-IPv4-<uuid>-<ip>/backup-*UTC/`
  holding `cluster_backup-*.tar` + `node_backup-*.tar`
- **NSX 4.2.4+ / VCF 9**: `nsx-bkp/<ver>-IPv4-<uuid>-<ip>/backup-*UTC/`
  holding `db.tar` + `fs.tar`, plus inventory in `nsx-inv/`

> **After an NSX upgrade, add targets for `nsx-bkp/` and `nsx-inv/`.**
> On a real server the config still pointed at `cluster-node-backups/`.
> NSX's hourly backups (about 48 MB each) went to `nsx-bkp/` with no
> retention and filled a 2 TB volume in about four months. Keep the old
> folders as `LEGACY` targets (with `"stale_warn_days": 0`) so their
> last backups are retained, and set `watch_roots` so the script warns
> about any uncovered folder in future.

The node folder name contains the NSX version, so it changes with every
upgrade. Each folder is its own retention pool on purpose. The newest
`keep_minimum` complete backups of the previous version stay available
(restore needs a matching NSX version).

```regex
^(?:
   backup-(\d{4}-\d{2}-\d{2}T\d{2}_\d{2}_\d{2})UTC
 | backup-(\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2})UTC
 | (\d{4}[-_]\d{2}[-_]\d{2}[-_]\d{2}[-_]\d{2}[-_]\d{2})
)$
```

```
/home/backup/b-vcf/cluster-node-backups/
├── 4.2.3.3.0...-78141442-...-10.13.48.22/
│   ├── backup-2026-04-27T10_52_44UTC/
│   ├── backup-2026-04-28T10_52_44UTC/
│   └── backup-2026-04-29T10_52_44UTC/
└── 4.2.3.3.0...-d5bf1442-...-10.13.48.23/
    ├── backup-2026-04-27T10_52_44UTC/
    └── backup-2026-04-28T10_52_44UTC/
```

Each backup run (cluster + node data) lands in **one** node folder -
the node that currently holds the backup role. When the role moves
(e.g. after a node is replaced), new backups continue in another node
folder. Retention is applied **per node folder independently**, so no
backup stream ever loses its newest `keep_minimum` complete backups.
Each `backup-...UTC/` folder is deleted as one unit (with all its
contents); folders missing `db.tar` or `fs.tar` are logged as
`INCOMPLETE` and never count toward `keep_minimum`.

NSX backs up **hourly** by default. `keep_minimum: 24` keeps the last
day of complete backups even if new backups stop arriving.

NSX itself does **not** enforce retention on the SFTP side - this
preset is the most important one to have running.

### Preset: `nsx_inventory`

- **Mode:** `file`
- **For:** NSX inventory JSON summaries emitted alongside backups
  (VCF 5.x and 9.x).

The folder and file name differ between versions:

- **VCF 5.x**: `inventory-summary/<node-uuid>/inventory-<YYYY-MM-DDTHH_MM_SS>UTC.json`
- **VCF 9.x**: `nsx-inv/<node-uuid>/inv-<YYYY-MM-DDTHH_MM_SS>UTC.json`

The pattern matches both `inventory-` and `inv-` prefixes.

```regex
^(?:inventory|inv)-(\d{4}-\d{2}-\d{2}T\d{2}_\d{2}_\d{2})UTC\.json$
```

```
# VCF 5.x
/home/backup/b-vcf/inventory-summary/
└── 4.2.3.3.0...-78141442-.../
    └── inventory-2026-04-29T10_57_04UTC.json

# VCF 9.x
/home/backup/nc-sddc/nsx-inv/
└── 9.1.0.0100.25470757-IPv4-22293b42-.../
    └── inv-2026-06-24T14_08_05UTC.json
```

Use the same `keep_days` / `keep_minimum` as your `nsx` target so the
two stay in sync.

### Preset: `vcenter`

- **Mode:** `directory`
- **For:** vCenter Server file-based backups via VAMI (VCF 5.x and 9.x).

VCF 5.2.x layout (two-level): `<root>/sn_<fqdn>/<prefix>_<version>_<YYYYMMDD>-<HHMMSS>_[<suffix>]/`.

The first letter of the inner folder marks the trigger:

- **`M_`** — manual backup (operator-triggered from VAMI or API)
- **`S_`** — scheduled backup (VAMI schedule)

The trailing suffix is sometimes empty (older releases), sometimes a
base32-encoded blob ending with `=` padding
(e.g. `KRCVGVBAIJQWG23VOA======`) on newer vCenter releases.

The legacy flat form (`sn_<ip>M_..._<date>_<time>_<hash>=`) is also
accepted.

```regex
^(?:
   [MS]_.+?_(\d{8})-(\d{6})_[A-Za-z0-9=]*
 | sn_.+?_(\d{8})_(\d{6})_.+
)$
```

```
/home/backup/b-vcf/vCenter/
└── sn_b-w01-vc01.infra.pcr.cz/
    ├── M_8.0.3.00800_20260427-104119_                          # manual, empty suffix
    ├── M_8.0.3.00800_20260428-104119_KRCVGVBAIJQWG23VOA======  # manual, base32 suffix
    └── S_8.0.3.00800_20260429-235909_                          # scheduled
```

Both `M_` and `S_` backups for the same host are grouped together
(same `sn_<fqdn>` parent) so retention is calculated across all of
them, ordered newest-first by their timestamp.

vCenter has its own retention setting in VAMI for scheduled backups.
This preset is mostly a safety net - keep `keep_minimum` at least as
high as the VAMI setting so the two never disagree.

### Preset: `avi_backup`

- **Mode:** `file`
- **For:** AVI Load Balancer backup exports (VCF 9.x).

AVI Load Balancer writes each scheduled backup as a single JSON file
under `avi_backup/<host>-<uuid>/`. The scheduler name is embedded in
the filename.

```regex
^backup_.+_(\d{8})_(\d{6})\.json$
```

```
/home/backup/nc-sddc/avi_backup/
└── nc-w01-avlb01.dc.mocr-fb455a79-e4cc-4cb3-9a8e-1b56fbce9eae/
    ├── backup_Default-Scheduler_20260709_083833.json
    ├── backup_Default-Scheduler_20260710_083831.json
    └── backup_Default-Scheduler_20260711_083838.json
```

One group per `<host>-<uuid>` directory. Files are small JSON exports
(usually a few KB each) but they accumulate daily so retention is
useful.

### Preset: `nsx_license_hub`

- **Mode:** `directory`
- **For:** NSX License Hub / SSP licensing backups.

```
/home/backup/licence-hub/ssp/licensing/
└── x-vcf-nsx-lic01.infra.pcr.cz/
    └── 2.0.0-0.0/
        ├── 2026-9-24/<uuid>/{ssp_backup.tar.gz.enc, lh_ep_license_mapping_backup_metadata.json}
        ├── 2026-10-2/<uuid>/...
        └── 2026-11-23/<uuid>/...
```

The **date folder** (not zero-padded: `2026-9-24`, `2026-10-2`) is the
backup unit and is deleted with its UUID subfolder. The date carries no
time of day, so in-flight protection relies on file modification times.

```regex
^(\d{4}-\d{1,2}-\d{1,2})$
```

### Preset: `vcf9_fleet`

- **Mode:** `directory`
- **For:** VCF 9.x Fleet Management backups.

Covers eight Fleet components as observed on real VCF 9.1 deployments:
`etcd`, `ops-logs`, `salt`, `salt-raas`, `vcd-migrator`, `vcf-sddc-lcm`,
`vcfa`, `vsp`. Each writes its own subtree of timestamped folders.

**Layout is deep** (9 levels below the `fleet/` root):

```
fleet/<host>/vcf/backups/<uuid>/<version>/<component>/<uuid>/<version>/<timestamp>/
```

The `<timestamp>` folder we manage is named in ISO-8601-with-dashes
form, e.g. `2026-08-04T21-00-23Z`. Inside are `<ts>.base.tgz` files,
optional `<ts2>.inc.tgz` incrementals, and `manifest.json`. For `etcd`
specifically, the folder holds `.db.zst.enc` snapshot files instead of
tgz archives, but the folder naming is identical.

```regex
^(?:
   \d{4}-\d{2}-\d{2}[-T_]\d{2}[-:_]\d{2}[-:_]\d{2}(?:UTC|Z)?
 | \d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2}
 | \d{8}[-T_]\d{6}
)$
```

```
/home/backup/nc-sddc/fleet/
└── nc-sddc01.dc.mocr/
    └── vcf/backups/<uuid>/9.1.0.0.25370367/
        ├── etcd/<uuid>/9.1.0.0.25370367/
        │   ├── 2026-08-04T15-00-00Z/etcd-snapshot-...db.zst.enc
        │   ├── 2026-08-04T18-00-00Z/
        │   └── 2026-08-04T21-00-00Z/
        ├── vcfa/<uuid>/9.1.0.0100.25429499/
        │   ├── 2026-07-22T21-00-21Z/{2026-07-22T21-00-21Z.base.tgz, manifest.json}
        │   └── 2026-07-23T21-10-19Z/
        ├── vsp/<uuid>/9.1.0.0.25370367/
        │   └── ...
        └── ops-logs/<uuid>/9.1.0.0100.25435121/
            └── 2026-07-22T21-35-47Z/{<ts>.base.tgz, <ts>.inc.tgz*, manifest.json}
```

**Retention is per-component automatically** — `etcd`, `vsp`, `vcfa`,
etc. each get their own retention pool, because the parent-directory
grouping puts each component into its own group. You need only one
`vcf9_fleet` target pointing at `fleet/` to cover all 8 components.

### Preset: `generic_timestamp_dir`

- **Mode:** `directory`
- **For:** anything else with timestamp-named folders.

Useful for non-VCF application backups that follow ISO or compact
timestamp conventions, or as a quick test in `--dry-run` mode.

---

## Custom patterns

Drop the `preset` key entirely and define `type`, `pattern`, and
`timestamp_formats` directly. Two important rules for JSON:

1. **Backslashes must be doubled.** `\d` in regex becomes `\\d` in JSON.
2. **The pattern is matched against the file/dir name only**, not the
   full path. Don't use `/` separators in `pattern`.

### File mode examples

#### PostgreSQL pg_dump backups

```
/backup/postgres/
├── prod_db_20260427_030000.sql.gz
├── prod_db_20260428_030000.sql.gz
└── prod_db_20260429_030000.sql.gz
```

```json
{
  "name": "PostgreSQL prod_db dumps",
  "enabled": true,
  "path": "/backup/postgres",
  "type": "file",
  "pattern": "^prod_db_(\\d{8})_(\\d{6})\\.sql\\.gz$",
  "timestamp_formats": ["%Y%m%d%H%M%S"],
  "retention": { "keep_days": 60, "keep_minimum": 10 }
}
```

#### Application zip with ISO timestamp

```json
{
  "name": "MyApp daily zip",
  "enabled": true,
  "path": "/backup/myapp",
  "type": "file",
  "pattern": "^myapp-(\\d{4}-\\d{2}-\\d{2}T\\d{2}-\\d{2}-\\d{2})\\.zip$",
  "timestamp_formats": ["%Y-%m-%dT%H-%M-%S"],
  "retention": { "keep_count": 30, "keep_minimum": 5 }
}
```

#### Date-only filenames

```json
{
  "name": "Log archives",
  "enabled": true,
  "path": "/backup/logs",
  "type": "file",
  "pattern": "^logs-(\\d{4}-\\d{2}-\\d{2})\\.tar\\.bz2$",
  "timestamp_formats": ["%Y-%m-%d"],
  "retention": { "keep_days": 90, "keep_minimum": 30 }
}
```

#### No date in filename - use mtime

```json
{
  "name": "Random-named backups, age by mtime",
  "enabled": true,
  "path": "/backup/scripts",
  "type": "file",
  "pattern": "^backup-.+\\.tar\\.gz$",
  "timestamp_formats": [],
  "retention": { "keep_days": 30, "keep_minimum": 5 }
}
```

Empty `timestamp_formats` ensures parsing fails for every name, and
the script falls back to each file's modification time.

#### Multiple file types in one folder

If the same folder receives several types of backups, define **two
targets pointing at the same path**, each with its own pattern:

```json
[
  {
    "name": "Shared SFTP - SDDC Manager",
    "path": "/backup/sftp-shared",
    "preset": "sddc_manager",
    "retention": { "keep_days": 30, "keep_minimum": 10 }
  },
  {
    "name": "Shared SFTP - NSX exports",
    "path": "/backup/sftp-shared",
    "type": "file",
    "pattern": "^nsx-config-export-(\\d{4}-\\d{2}-\\d{2})\\.zip$",
    "timestamp_formats": ["%Y-%m-%d"],
    "retention": { "keep_days": 60, "keep_minimum": 7 }
  }
]
```

Each target sees only its own files because the patterns are mutually
exclusive.

### Directory mode examples

#### Compact-timestamp folders

```json
{
  "name": "MyService daily folder backups",
  "enabled": true,
  "path": "/backup/myservice",
  "type": "directory",
  "pattern": "^(\\d{8})-(\\d{6})$",
  "timestamp_formats": ["%Y%m%d%H%M%S"],
  "retention": { "keep_days": 14, "keep_minimum": 5 }
}
```

### Combining preset + override

Use a preset and override individual keys. Per-target keys win over
preset values.

```json
{
  "name": "SDDC Manager - sfo-vcf01 only",
  "enabled": true,
  "path": "/backup/vcf52/sddc-manager",
  "preset": "sddc_manager",
  "pattern": "^vcf-backup-sfo-vcf01-sfo-rainpole-io-(\\d{4}-\\d{2}-\\d{2}-\\d{2}-\\d{2}-\\d{2})\\.(?:tar\\.gz|sha256)$",
  "retention": { "keep_days": 30, "keep_minimum": 10 }
}
```

The preset still provides `type`, `timestamp_formats`, and `recursive`;
only `pattern` is overridden.

---

## Worked example: real VCF 5.2.x deployment

A production backup server with six VCF 5.2 instances, 2 TB backup volume.

### Symptom

```
/dev/mapper/vgbackup-lvbackup  2.0T  2.0T  148K 100% /home/backup
...
  Targets processed : 24
  Backups scanned   : 297
  Deleted           : 0
  Size before clean : 807.15 GB
```

The retention run deleted nothing, and it saw only 807 GB of a full
2 TB volume.

### Cause

After the NSX upgrade 4.2.3.3 -> 4.2.4.x, NSX stopped writing to
`cluster-node-backups/` and `inventory-summary/` and started writing to
`nsx-bkp/` and `nsx-inv/`. The config only covered the old folders:

```
/home/backup/b-vcf/
├── cluster-node-backups/   8 backups,      last 2026-07-30   <- config pointed here
├── inventory-summary/      7 files,        last 2026-07-30   <- and here
├── nsx-bkp/             2837 backups,      hourly until today (~133 GB, no retention)
├── nsx-inv/             2833 files
├── sddc-manager-backup/
└── vCenter/
```

Across six instances, about 22,000 NSX backups (~1 TB) were never
cleaned up. Once the volume hit 100%, SDDC Manager and vCenter backups
also began to fail (their newest backups are 8-9 days old).

### What the fixed script reports with the old config

```
STALE TARGET: newest backup under /home/backup/b-vcf/cluster-node-backups is 125 days old ...
Unmanaged data under /home/backup: 1001.17 GB NOT covered by any target (never cleaned up):
     330.72 GB    14111 file(s)  /home/backup/x-vcf-t/nsx-bkp
     211.79 GB     9037 file(s)  /home/backup/x-vcf/nsx-bkp
     132.90 GB     5671 file(s)  /home/backup/b-vcf/nsx-bkp
     ...
```

### Fix

Re-run the wizard in autodetect mode (or use the corrected config). Each
instance then has targets for `sddc-manager-backup`, `nsx-bkp`, `nsx-inv`,
`vCenter`, plus `LEGACY` targets for the two old NSX folders and one for
`licence-hub`. With `keep_days: 14, keep_minimum: 24` for NSX, a dry run
on a replica of the server gives:

```
  Targets processed : 37
  Backups scanned   : 43025
  Would delete      : 39341
  Incomplete found  : 16
  Size before clean : 1.75 TB
  Space to free     : 921.02 GB
  Size after clean  : 867.61 GB
```

All NSX node streams keep their newest 24 complete backups plus 14 days.
Every vCenter host keeps 7, SDDC pairs stay together, and the
`Unmanaged data` check reports `none`.

## Installation - Linux

```bash
sudo mkdir -p /opt/backup_retention_manager
sudo cp vcf_backup_retention.py vcf_retention_wizard.py \
        /opt/backup_retention_manager/
sudo chmod +x /opt/backup_retention_manager/vcf_backup_retention.py

# (optional - the wizard needs colorama, the retention script does not)
sudo pip3 install colorama

# Generate or copy the config
cd /opt/backup_retention_manager
sudo python3 vcf_retention_wizard.py
# … saves vcf-retention-config.json next to the scripts

# Make sure the log directory is writable
sudo touch /var/log/vcf-backup-retention.log
sudo chown root:root /var/log/vcf-backup-retention.log
sudo chmod 640 /var/log/vcf-backup-retention.log
```

---

## Installation - Windows 10

```powershell
# As Administrator
New-Item -ItemType Directory -Force -Path "C:\Tools\vcf-retention"
Copy-Item vcf_backup_retention.py, vcf_retention_wizard.py `
          -Destination "C:\Tools\vcf-retention\"

# colorama is needed only by the wizard
pip install colorama

cd C:\Tools\vcf-retention
python vcf_retention_wizard.py
```

Example Windows config (paths use forward slashes; `pathlib` accepts
both styles):

```json
{
  "log": {
    "file": "C:/ProgramData/vcf-retention/vcf-backup-retention.log",
    "level": "INFO"
  },
  "backup_targets": [
    {
      "name": "VCF 5.2.x - SDDC Manager",
      "enabled": true,
      "path": "D:/backup/b-vcf/sddc-manager-backup",
      "preset": "sddc_manager",
      "retention": { "keep_days": 30, "keep_minimum": 10 }
    }
  ]
}
```

---

## First run, scheduling, monitoring

### Always dry-run first

```bash
# Linux
python3 vcf_backup_retention.py -c vcf-retention-config.json --dry-run --verbose

# Windows
python vcf_backup_retention.py -c vcf-retention-config.json --dry-run --verbose
```

The output shows lines like:

```
[DRY-RUN] Would delete: /home/backup/b-vcf/sddc-manager-backup/vcf-backup-...-2026-04-15-...tar.gz
          (age: 2026-04-15 03:00:00, size: 412.3 MB, reason: older than 30 days ...)
```

Once you are happy, drop `--dry-run`.

### Linux cron

```cron
# /etc/crontab or root's crontab (sudo crontab -e)
MAILTO=admin@example.com
15 3 * * * /usr/bin/python3 /opt/backup_retention_manager/vcf_backup_retention.py -c /opt/backup_retention_manager/vcf-retention-config.json
```

The script exits with code 1 when any error occurs, 0 otherwise.
Combined with `MAILTO`, you only get e-mail when something needs your
attention.

### Windows Task Scheduler (PowerShell)

```powershell
$action = New-ScheduledTaskAction `
    -Execute "python.exe" `
    -Argument '"C:\Tools\vcf-retention\vcf_backup_retention.py" -c "C:\Tools\vcf-retention\vcf-retention-config.json"'
$trigger = New-ScheduledTaskTrigger -Daily -At 3:15am
$principal = New-ScheduledTaskPrincipal `
    -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest

Register-ScheduledTask -TaskName "VCF Backup Retention" `
    -Action $action -Trigger $trigger -Principal $principal `
    -Description "Daily retention of VCF backups"
```

### Verifying it works

```bash
tail -f /var/log/vcf-backup-retention.log
ls -l /var/log/vcf-backup-retention.log*
```

Each retention pool and each target get a summary line:

```
[INFO] === Processing target: [b-vcf] NSX backups (nsx-bkp) ===
[INFO]   Found 2837 directory(s) matching pattern
[INFO]   Group '4.2.4.1.0.25554968-IPv4-fcd41442-...-10.13.48.21': 2837 backup(s) (2833 complete), 132.88 GB, newest 2026-12-02 03:00, oldest 2026-07-30 15:00
[INFO]     INCOMPLETE: backup-2026-11-30T07_00_17UTC  (files: db.tar) - does not count toward keep_minimum/keep_count
[INFO]   Target totals: 2837 backup(s), kept 202, deleted 2635 | size before: 132.88 GB, freed: 123.46 GB, after clean: 9.41 GB
```

Use `--verbose` to see the reason for every kept backup
(`keep_minimum=24 (complete #3)`, `within keep_days=14`, `in-flight
protection`, ...).

Each run ends with the checks and an aggregated summary:

```
########## Checks ##########
  Unmanaged data under /home/backup: none - every folder is covered by a target
  Filesystem of /home/backup: total 2.00 TB, used 867.61 GB (42%), free 1.15 TB
########## Run Summary ##########
  Targets processed : 37
  Targets skipped   : 0
  Backups scanned   : 43025
  Kept              : 3684
  Deleted           : 39341
  Incomplete found  : 16
  Stale targets     : 7
  Warnings          : 7
  Errors            : 0
  ----- Capacity -----
  Size before clean : 1.75 TB
  Space freed       : 921.02 GB
  Size after clean  : 867.61 GB
########## End of Run ##########
```

To get an alert, grep the log for `WARNING` (stale target, unmanaged
data, disk above threshold, too few complete backups) and `ERROR`. The
exit code is 1 only on errors.

---

## Safety

- **`keep_minimum`** keeps the newest N **complete** backups of every
  pool, even if every backup is older than `keep_days` - see
  [Consistency guarantees](#consistency-guarantees).
- A backup is always deleted as a whole; pools never borrow backups
  from each other.
- **`min_age_minutes`** (default 60) protects backups currently being
  uploaded - judged by the name time and the newest file modification.
- **`--dry-run`** shows actions without performing them.
- **Path sanity check** - the script refuses to delete any path that:
  - resolves outside the configured `path`
  - matches a known system root (`/`, `/etc`, `/var`, `C:\`,
    `C:\Windows`, ...)
  - has fewer than 3 path components
- **`enabled: false`** lets you disable a target without removing it,
  useful while diagnosing problems.

If a deletion is refused for safety reasons, the log shows
`SAFETY REFUSED: ...` and `Errors` in the summary increments.
