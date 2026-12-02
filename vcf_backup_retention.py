#!/usr/bin/env python3
"""
VCF Backup Retention Manager
============================
Manages retention of VMware Cloud Foundation backups (SDDC Manager, NSX,
vCenter, AVI, NSX License Hub, VCF 9 Fleet components) stored on a Linux
or Windows server via SCP/SFTP/SMB.

Cross-platform: works on Linux and Windows 10+. Pure Python 3.8+, no
external dependencies (uses only the standard library).

Usage:
    python3 vcf_backup_retention.py -c config.json
    python3 vcf_backup_retention.py -c config.json --dry-run
    python3 vcf_backup_retention.py -c config.json --dry-run --verbose
    python3 vcf_backup_retention.py --list-presets

Cron (Linux):
    15 3 * * * root /usr/bin/flock -n /var/lock/vcf-retention.lock \\
        /usr/bin/python3 /opt/backup_retention_manager/vcf_backup_retention.py \\
        -c /opt/backup_retention_manager/vcf-retention-config.json
"""

import argparse
import json
import logging
import logging.handlers
import os
import platform
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ----------------------------------------------------------------------------
# Presets for known VCF / VMware backup formats
# ----------------------------------------------------------------------------
# Each preset defines:
#   type:               "directory" or "file" - what one backup item is
#   pattern:            regex applied to the file/directory NAME (not full path).
#                       Capture groups are concatenated and parsed as the
#                       timestamp; without groups the whole name is parsed.
#   timestamp_formats:  strptime formats tried in order
#   timestamp_tz:       "utc" if the timestamp in the name is UTC (converted
#                       to local time before age calculation), else "local"
#   complete:           list of alternatives; each alternative is a list of
#                       regexes that must ALL match at least one file name in
#                       the backup (searched recursively inside a backup
#                       directory, or among the files of a file set). A backup
#                       matching no alternative is INCOMPLETE (failed or still
#                       uploading).
#   recursive:          descend into subdirectories (default True)
#
# Consistency rules enforced by the engine:
#   * A backup is always deleted as a whole: a backup directory with all its
#     files, or a file set (files of the same group sharing one timestamp,
#     e.g. SDDC Manager .tar.gz + .sha256).
#   * Retention pools are per parent directory (per NSX node folder, per
#     vCenter host, per Fleet component/version, ...). One pool never
#     "borrows" backups from another, so every backup stream keeps its own
#     newest keep_minimum backups.
#   * keep_minimum and keep_count count only COMPLETE backups. An incomplete
#     backup never satisfies the safety floor.
#   * If a pool has fewer complete backups than keep_minimum, nothing in it is
#     deleted (the completeness rule may not fit a new format - never risk it).
#
# Optional target key "group_by": regex applied (re.search) to the parent path
# relative to the target path; its capture groups form the pool key. Use only
# if you deliberately want to merge several folders into one pool.
# ----------------------------------------------------------------------------

PRESETS = {
    # NSX / NSX-T node + cluster backups (one folder per backup).
    #   VCF 5.2 / NSX 4.2.3:   cluster-node-backups/<ver>-IPv4-<uuid>-<ip>/backup-<ts>UTC/
    #   NSX 4.2.4+ / VCF 9:    nsx-bkp/<ver>-IPv4-<uuid>-<ip>/backup-<ts>UTC/
    #   Legacy (VCF 4.x):      .../<uuid>/2025-04-25-03-00-00/
    "nsx": {
        # Complete = new format (db.tar + fs.tar) or old format (cluster + node tar)
        "complete": [[r"^db\.tar$", r"^fs\.tar$"],
                     [r"^cluster_backup-.*\.tar$", r"^node_backup-.*\.tar$"]],
        "type": "directory",
        "pattern": (
            r"^(?:"
            r"backup-(\d{4}-\d{2}-\d{2}T\d{2}_\d{2}_\d{2})UTC"
            r"|backup-(\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2})UTC"
            r"|(\d{4}[-_]\d{2}[-_]\d{2}[-_]\d{2}[-_]\d{2}[-_]\d{2})"
            r")$"
        ),
        "timestamp_formats": [
            "%Y-%m-%dT%H_%M_%S",
            "%Y-%m-%dT%H-%M-%S",
            "%Y-%m-%d-%H-%M-%S",
            "%Y_%m_%d_%H_%M_%S",
        ],
        "timestamp_tz": "utc",
        "recursive": True,
    },

    # NSX inventory summaries (one JSON file per backup).
    #   VCF 5.2 / NSX 4.2.3:  inventory-summary/<node>/inventory-<ts>UTC.json
    #   NSX 4.2.4+ / VCF 9:   nsx-inv/<node>/inv-<ts>UTC.json
    "nsx_inventory": {
        "complete": [[r"\.json$"]],
        "type": "file",
        "pattern": r"^(?:inventory|inv)-(\d{4}-\d{2}-\d{2}T\d{2}_\d{2}_\d{2})UTC\.json$",
        "timestamp_formats": ["%Y-%m-%dT%H_%M_%S"],
        "timestamp_tz": "utc",
        "recursive": True,
    },

    # SDDC Manager: vcf-backup-<host>-<domain>-<YYYY-MM-DD-HH-MM-SS>.tar.gz
    # plus the .sha256 sidecar. Both files form one backup set.
    "sddc_manager": {
        "complete": [[r"\.tar\.gz$", r"\.sha256$"]],
        "type": "file",
        "pattern": r"^vcf-backup-.+-(\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2})\.(?:tar\.gz|sha256)$",
        "timestamp_formats": ["%Y-%m-%d-%H-%M-%S"],
        "recursive": True,
    },

    # vCenter Server file-based backup (VAMI):
    #   vCenter/sn_<fqdn>/{M,S}_<version>_<YYYYMMDD>-<HHMMSS>_[<suffix>]/
    #   M_ = manual, S_ = scheduled; suffix may be empty or base32 with '='.
    # Legacy flat form: sn_<ip>M_<version>_<YYYYMMDD>_<HHMMSS>_<base64>=
    "vcenter": {
        "complete": [[r"^backup-metadata\.json$", r"^database_full_backup\.tar\.gz(\.enc)?$"]],
        "type": "directory",
        "pattern": (
            r"^(?:"
            r"[MS]_.+?_(\d{8})-(\d{6})_[A-Za-z0-9=]*"
            r"|sn_.+?_(\d{8})_(\d{6})_.+"
            r")$"
        ),
        "timestamp_formats": ["%Y%m%d%H%M%S"],
        "recursive": True,
    },

    # AVI Load Balancer: avi_backup/<host>-<uuid>/backup_<sched>_<YYYYMMDD>_<HHMMSS>.json
    "avi_backup": {
        "complete": [[r"\.json$"]],
        "type": "file",
        "pattern": r"^backup_.+_(\d{8})_(\d{6})\.json$",
        "timestamp_formats": ["%Y%m%d%H%M%S"],
        "recursive": True,
    },

    # NSX License Hub / SSP licensing backups:
    #   licence-hub/ssp/licensing/<host>/<version>/<YYYY-M-D>/<uuid>/ssp_backup.tar.gz.enc
    # The date folder is NOT zero-padded (2026-9-24, 2026-10-2). The date
    # folder is the backup unit. One retention pool per host (version is
    # ignored so pools survive upgrades).
    "nsx_license_hub": {
        "complete": [[r"^ssp_backup\.tar\.gz(\.enc)?$"]],
        "type": "directory",
        "pattern": r"^(\d{4}-\d{1,2}-\d{1,2})$",
        "timestamp_formats": ["%Y-%m-%d"],
        "recursive": True,
    },

    # VCF 9 Fleet Management:
    #   fleet/<host>/vcf/backups/<uuid>/<ver>/<component>/<uuid>/<ver>/<YYYY-MM-DDTHH-MM-SSZ>/
    # Components: etcd, ops-logs, salt, salt-raas, vcd-migrator,
    # vcf-sddc-lcm, vcfa, vsp. One retention pool per host + component
    # (version folders are ignored so pools survive upgrades).
    "vcf9_fleet": {
        # VCF 9.1: <ts>.base.tgz + manifest.json | etcd: snapshot .enc
        # VCF 9.0 (e.g. Identity Broker): <ts>.backup.tgz without manifest
        "complete": [[r"^manifest\.json$", r"\.base\.tgz$"],
                     [r"^etcd-snapshot-.*\.enc$"],
                     [r"\.backup\.tgz$"]],
        "type": "directory",
        "pattern": (
            r"^(?:"
            r"\d{4}-\d{2}-\d{2}[-T_]\d{2}[-:_]\d{2}[-:_]\d{2}(?:UTC|Z)?"
            r"|\d{8}[-T_]\d{6}"
            r")$"
        ),
        "timestamp_formats": [
            "%Y-%m-%dT%H-%M-%SZ",
            "%Y-%m-%dT%H-%M-%S",
            "%Y-%m-%d-%H-%M-%S",
            "%Y-%m-%dT%H:%M:%SZ",
            "%Y-%m-%dT%H:%M:%S",
            "%Y-%m-%dT%H_%M_%S",
            "%Y-%m-%d_%H-%M-%S",
            "%Y%m%d-%H%M%S",
            "%Y%m%dT%H%M%S",
            "%Y%m%d_%H%M%S",
        ],
        "timestamp_tz": "utc",
        "recursive": True,
    },

    # Generic catch-all for any timestamped directory.
    "generic_timestamp_dir": {
        "type": "directory",
        "pattern": (
            r"^(?:"
            r"\d{4}-\d{2}-\d{2}[-T_]\d{2}[-:_]\d{2}[-:_]\d{2}(?:UTC|Z)?"
            r"|\d{8}[-T_]\d{6}"
            r")$"
        ),
        "timestamp_formats": [
            "%Y-%m-%d-%H-%M-%S",
            "%Y-%m-%dT%H-%M-%S",
            "%Y-%m-%dT%H-%M-%SZ",
            "%Y-%m-%dT%H:%M:%S",
            "%Y-%m-%dT%H:%M:%SZ",
            "%Y-%m-%dT%H_%M_%S",
            "%Y-%m-%dT%H_%M_%SUTC",
            "%Y%m%d-%H%M%S",
            "%Y%m%dT%H%M%S",
            "%Y%m%d_%H%M%S",
        ],
        "recursive": True,
    },
}

# Keys that a target may override on top of its preset.
_OVERRIDABLE = ("type", "pattern", "timestamp_formats", "timestamp_tz",
                "group_by", "complete", "recursive")

# ----------------------------------------------------------------------------
# Forbidden roots: refuse to delete anything sitting directly at these paths
# ----------------------------------------------------------------------------

_LINUX_FORBIDDEN = {
    "/", "/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/lib64",
    "/media", "/mnt", "/opt", "/proc", "/root", "/run", "/sbin",
    "/srv", "/sys", "/tmp", "/usr", "/var",
}
_WINDOWS_FORBIDDEN = {
    "C:\\", "C:\\Windows", "C:\\Program Files", "C:\\Program Files (x86)",
    "C:\\Users", "C:\\ProgramData",
    "D:\\", "E:\\", "F:\\",
}


_LOG_FILE_RE = re.compile(r"\.log(\.\d+)?$")


def _is_windows() -> bool:
    return os.name == "nt"


def _fmt_size(num_bytes) -> str:
    """Format a byte count as a human-readable string."""
    n = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if abs(n) < 1024.0:
            if unit == "B":
                return f"{int(n)} {unit}"
            return f"{n:.2f} {unit}"
        n /= 1024.0
    return f"{n:.2f} EB"


def _forbidden_roots():
    return _WINDOWS_FORBIDDEN if _is_windows() else _LINUX_FORBIDDEN


def _default_log_path() -> str:
    if _is_windows():
        base = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
        return str(Path(base) / "vcf-retention" / "vcf-backup-retention.log")
    return "/var/log/vcf-backup-retention.log"


def _utc_to_local_naive(dt: datetime) -> datetime:
    """Interpret a naive datetime as UTC and return it as naive local time."""
    return dt.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)


def _walk(path: Path, is_file: bool):
    """Return (total_size_bytes, newest_mtime_epoch, {file_name: size})
    for a file or a whole directory tree."""
    names = {}
    try:
        if is_file:
            st = path.stat()
            return st.st_size, st.st_mtime, {path.name: st.st_size}
        total = 0
        newest = path.stat().st_mtime
        for dirpath, dirnames, filenames in os.walk(path):
            for fn in filenames:
                try:
                    st = os.lstat(os.path.join(dirpath, fn))
                except OSError:
                    continue
                total += st.st_size
                names[fn] = names.get(fn, 0) + st.st_size
                if st.st_mtime > newest:
                    newest = st.st_mtime
        return total, newest, names
    except OSError:
        return 0, 0.0, names


class BackupSet:
    """One logical backup: one directory, or several files sharing a timestamp."""
    __slots__ = ("items", "age", "label", "size", "mtime", "parsed", "names", "complete")

    def __init__(self, label, age, parsed):
        self.items = []
        self.label = label
        self.age = age          # naive local datetime
        self.parsed = parsed    # True if age came from the name, False = mtime
        self.size = 0
        self.mtime = 0.0
        self.names = {}
        self.complete = True


# ----------------------------------------------------------------------------

class BackupRetentionManager:
    def __init__(self, config_path: str, dry_run: bool = False, verbose: bool = False):
        self.config_path = config_path
        self.dry_run = dry_run
        self.verbose = verbose
        self.config = self._load_config(config_path)
        self.logger = self._setup_logging()
        self.now = datetime.now()
        self.stats = {
            "targets": 0, "skipped": 0, "scanned": 0, "kept": 0,
            "deleted": 0, "errors": 0, "warnings": 0, "stale_targets": 0, "incomplete": 0,
            "bytes_total": 0, "bytes_freed": 0,
        }
        self._tstats = self._new_tstats()

    @staticmethod
    def _new_tstats():
        return {"scanned": 0, "kept": 0, "deleted": 0,
                "bytes_total": 0, "bytes_freed": 0}

    # --- bootstrap ----------------------------------------------------------

    def _load_config(self, path: str) -> dict:
        try:
            with open(path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except FileNotFoundError:
            sys.stderr.write(f"ERROR: Configuration file not found: {path}\n")
            sys.exit(2)
        except json.JSONDecodeError as e:
            sys.stderr.write(
                f"ERROR: Invalid JSON in {path} "
                f"(line {e.lineno}, column {e.colno}): {e.msg}\n"
            )
            sys.exit(2)
        if not isinstance(cfg, dict) or "backup_targets" not in cfg:
            sys.stderr.write("ERROR: Config must be a JSON object with a 'backup_targets' key.\n")
            sys.exit(2)
        return cfg

    def _setup_logging(self) -> logging.Logger:
        log_cfg = self.config.get("log", {}) or {}
        log_file = log_cfg.get("file") or _default_log_path()
        level_name = "DEBUG" if self.verbose else str(log_cfg.get("level", "INFO")).upper()
        log_level = getattr(logging, level_name, logging.INFO)
        max_bytes = int(log_cfg.get("max_size_mb", 10)) * 1024 * 1024
        backup_count = int(log_cfg.get("backup_count", 5))

        logger = logging.getLogger("vcf_backup_retention")
        logger.setLevel(log_level)
        for h in list(logger.handlers):
            logger.removeHandler(h)
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s",
                                datefmt="%Y-%m-%d %H:%M:%S")
        try:
            Path(log_file).parent.mkdir(parents=True, exist_ok=True)
            fh = logging.handlers.RotatingFileHandler(
                log_file, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8")
            fh.setFormatter(fmt)
            logger.addHandler(fh)
            self._log_file = str(Path(log_file).resolve())
        except (PermissionError, OSError) as e:
            sys.stderr.write(f"WARN: Cannot write to log file {log_file}: {e}. "
                             f"Falling back to stdout only.\n")
            self._log_file = None
        ch = logging.StreamHandler(sys.stdout)
        ch.setFormatter(fmt)
        logger.addHandler(ch)
        return logger

    def _warn(self, msg: str):
        self.stats["warnings"] += 1
        self.logger.warning(msg)

    # --- helpers ------------------------------------------------------------

    @staticmethod
    def _resolve_target_settings(target: dict) -> dict:
        merged: dict = {}
        preset_name = target.get("preset")
        if preset_name:
            preset = PRESETS.get(preset_name)
            if preset is None:
                raise ValueError(f"Unknown preset '{preset_name}'. "
                                 f"Available presets: {sorted(PRESETS.keys())}")
            merged.update(preset)
        for key in _OVERRIDABLE:
            if key in target:
                merged[key] = target[key]
        merged.setdefault("type", "directory")
        merged.setdefault("pattern", PRESETS["generic_timestamp_dir"]["pattern"])
        merged.setdefault("timestamp_formats", PRESETS["generic_timestamp_dir"]["timestamp_formats"])
        merged.setdefault("timestamp_tz", "local")
        merged.setdefault("group_by", None)
        merged.setdefault("complete", None)
        merged.setdefault("recursive", True)
        return merged

    @staticmethod
    def _timestamp_key(name: str, regex):
        """Return the timestamp string extracted from a name (or None)."""
        m = regex.match(name)
        if not m:
            return None
        if m.groups():
            return "".join(g for g in m.groups() if g is not None)
        return name

    @staticmethod
    def _parse_ts(ts_str, formats, tz):
        if ts_str is None:
            return None
        for fmt in formats:
            try:
                dt = datetime.strptime(ts_str, fmt)
            except ValueError:
                continue
            return _utc_to_local_naive(dt) if tz == "utc" else dt
        return None

    def _is_path_safe(self, path: Path, root: Path) -> bool:
        try:
            real_path = path.resolve(strict=False)
            real_root = root.resolve(strict=False)
        except Exception:
            return False
        if real_path == real_root:
            return False
        try:
            real_path.relative_to(real_root)
        except ValueError:
            return False
        if str(real_path) in _forbidden_roots():
            return False
        if len(real_path.parts) < 3:
            return False
        return True

    def _find_items(self, root: Path, regex, item_type: str, recursive: bool):
        """Find files or directories whose NAME matches the regex.

        In directory mode we do not descend into a matched directory: a
        matched directory is one backup, its contents are not backups."""
        want_file = (item_type == "file")
        results = []

        def onerror(err):
            self.logger.debug(f"  Cannot access {getattr(err, 'filename', '?')}: {err}")

        if not recursive:
            try:
                for item in root.iterdir():
                    if regex.match(item.name) and (item.is_file() if want_file else item.is_dir()):
                        results.append(item)
            except OSError as e:
                self.logger.error(f"  Cannot list {root}: {e}")
            return results

        for dirpath, dirnames, filenames in os.walk(root, onerror=onerror):
            dp = Path(dirpath)
            if want_file:
                for fn in filenames:
                    if regex.match(fn):
                        results.append(dp / fn)
            else:
                keep_walking = []
                for dn in dirnames:
                    if regex.match(dn) and not os.path.islink(os.path.join(dirpath, dn)):
                        results.append(dp / dn)
                    else:
                        keep_walking.append(dn)
                dirnames[:] = keep_walking
        return results

    def _group_key(self, parent: Path, root: Path, group_re):
        try:
            rel = parent.relative_to(root).as_posix()
        except ValueError:
            rel = parent.as_posix()
        if rel in ("", "."):
            rel = ""
        if group_re is not None:
            m = group_re.search(rel)
            if m:
                parts = [g for g in m.groups() if g] or [m.group(0)]
                return "/".join(parts)
        return rel or "<root>"

    # --- core logic ---------------------------------------------------------

    def process_target(self, target: dict):
        name = target.get("name", target.get("path", "?"))
        if not target.get("enabled", True):
            self.logger.info(f"--- Skipping disabled target: {name} ---")
            self.stats["skipped"] += 1
            return

        self._tstats = self._new_tstats()

        path_str = target.get("path")
        if not path_str:
            self.logger.error(f"Target '{name}' has no 'path' set - skipping.")
            self.stats["errors"] += 1
            return
        try:
            s = self._resolve_target_settings(target)
        except ValueError as e:
            self.logger.error(f"Target '{name}': {e}")
            self.stats["errors"] += 1
            return

        path = Path(path_str)
        item_type = s["type"]
        retention = target.get("retention", {}) or {}
        keep_days = retention.get("keep_days")
        keep_count = retention.get("keep_count")
        keep_minimum = int(retention.get("keep_minimum", 1))
        min_age_minutes = int(target.get("min_age_minutes", 60))
        stale_days = target.get("stale_warn_days",
                                self.config.get("stale_warn_days", 7))

        self.logger.info(f"=== Processing target: {name} ===")
        self.logger.info(f"  Path:           {path}")
        self.logger.info(f"  Type:           {item_type}   (preset: {target.get('preset', '-')})")
        self.logger.debug(f"  Pattern:        {s['pattern']}")
        self.logger.debug(f"  Group by:       {s['group_by'] or 'parent directory'}")
        self.logger.info(f"  Retention:      keep_days={keep_days}, keep_count={keep_count}, "
                         f"keep_minimum={keep_minimum}, min_age_minutes={min_age_minutes}")

        if keep_days is None and keep_count is None:
            self._warn("  Neither 'keep_days' nor 'keep_count' set - nothing will be deleted.")
            return
        if not path.exists():
            self._warn(f"  Path does not exist (yet?): {path} - skipped.")
            return
        if not path.is_dir():
            self.logger.error(f"  Path is not a directory: {path}")
            self.stats["errors"] += 1
            return
        try:
            regex = re.compile(s["pattern"])
            group_re = re.compile(s["group_by"]) if s["group_by"] else None
        except re.error as e:
            self.logger.error(f"  Invalid regex: {e}")
            self.stats["errors"] += 1
            return

        self.stats["targets"] += 1
        items = self._find_items(path, regex, item_type, bool(s["recursive"]))
        self.logger.info(f"  Found {len(items)} {item_type}(s) matching pattern")
        if not items:
            self._warn(f"  No backups found in {path} - check that backups still land here.")
            return

        # Build backup sets, grouped into retention pools.
        is_file = (item_type == "file")
        groups: dict = {}
        for it in items:
            gkey = self._group_key(it.parent, path, group_re)
            ts_str = self._timestamp_key(it.name, regex)
            age = self._parse_ts(ts_str, s["timestamp_formats"], s["timestamp_tz"])
            parsed = age is not None
            # Files with the same timestamp in the same folder = one set
            # (e.g. .tar.gz + .sha256). Directories are always their own set.
            if is_file and parsed:
                skey = (str(it.parent), ts_str)
                label = ts_str
            else:
                skey = (str(it),)
                label = it.name
            if not parsed:
                try:
                    age = datetime.fromtimestamp(it.stat().st_mtime)
                except OSError:
                    age = self.now
            pool = groups.setdefault(gkey, {})
            bset = pool.get(skey)
            if bset is None:
                bset = BackupSet(label, age, parsed)
                pool[skey] = bset
            bset.items.append(it)
            if is_file and len(bset.items) > 1:
                bset.label = f"{ts_str} ({len(bset.items)} files)"

        newest_overall = None
        for gkey in sorted(groups):
            newest = self._apply_retention(gkey, path, list(groups[gkey].values()), is_file,
                                           keep_days, keep_count, keep_minimum,
                                           min_age_minutes, s["complete"])
            if newest_overall is None or newest > newest_overall:
                newest_overall = newest

        # Target-level staleness: no new backup anywhere under this path.
        if stale_days and newest_overall is not None:
            age_days = (self.now - newest_overall).total_seconds() / 86400
            if age_days > float(stale_days):
                self.stats["stale_targets"] += 1
                self._warn(
                    f"  STALE TARGET: newest backup under {path} is {age_days:.0f} days old "
                    f"(> stale_warn_days={stale_days}). Backups no longer land here - check "
                    f"whether the component now writes to a different folder."
                )

        ts = self._tstats
        freed_label = "to free" if self.dry_run else "freed"
        self.logger.info(
            f"  Target totals: {ts['scanned']} backup(s), kept {ts['kept']}, "
            f"{'would delete' if self.dry_run else 'deleted'} {ts['deleted']} | "
            f"size before: {_fmt_size(ts['bytes_total'])}, "
            f"{freed_label}: {_fmt_size(ts['bytes_freed'])}, "
            f"after clean: {_fmt_size(ts['bytes_total'] - ts['bytes_freed'])}"
        )

    @staticmethod
    def _is_complete(bset, rules) -> bool:
        if not bset.names or bset.size <= 0:
            return False
        if not rules:
            return True
        names = [n for n, sz in bset.names.items() if sz > 0]
        for alternative in rules:
            if all(any(re.search(rx, n) for n in names) for rx in alternative):
                return True
        return False

    def _apply_retention(self, gkey, root, sets, is_file, keep_days, keep_count,
                         keep_minimum, min_age_minutes, complete_rules):
        """Apply retention to one pool. Returns the newest backup datetime."""
        for bset in sets:
            for it in bset.items:
                sz, mt, names = _walk(it, is_file)
                bset.size += sz
                bset.mtime = max(bset.mtime, mt)
                for k, v in names.items():
                    bset.names[k] = bset.names.get(k, 0) + v
            bset.complete = self._is_complete(bset, complete_rules)
        sets.sort(key=lambda b: b.age, reverse=True)

        n = len(sets)
        n_complete = sum(1 for b in sets if b.complete)
        self.stats["scanned"] += n
        self._tstats["scanned"] += n
        group_bytes = sum(b.size for b in sets)
        self.stats["bytes_total"] += group_bytes
        self._tstats["bytes_total"] += group_bytes

        newest, oldest = sets[0].age, sets[-1].age
        inactive_days = (self.now - newest).total_seconds() / 86400
        self.logger.info(
            f"  Group '{gkey}': {n} backup(s) ({n_complete} complete), {_fmt_size(group_bytes)}, "
            f"newest {newest:%Y-%m-%d %H:%M}, oldest {oldest:%Y-%m-%d %H:%M}"
            + (f"  [inactive {inactive_days:.0f} d]" if inactive_days >= 2 else "")
        )
        for b in sets:
            if not b.complete:
                self.stats["incomplete"] += 1
                self.logger.info(f"    INCOMPLETE: {b.label}  (files: {', '.join(sorted(b.names)) or 'none'}) "
                                 f"- does not count toward keep_minimum/keep_count")

        # Safety: if the completeness rule finds fewer complete backups than
        # the safety floor, do not delete anything in this pool.
        if n_complete < keep_minimum:
            if n_complete < n:
                self._warn(f"    Only {n_complete} complete backup(s) in group '{gkey}' "
                           f"(keep_minimum={keep_minimum}) - nothing deleted in this group.")
            else:
                self.logger.debug(f"    {n} backup(s) <= keep_minimum={keep_minimum} - all kept.")
            self.stats["kept"] += n
            self._tstats["kept"] += n
            return newest

        min_age_threshold = self.now - timedelta(minutes=min_age_minutes)
        cutoff = self.now - timedelta(days=keep_days) if keep_days is not None else None

        complete_rank = 0   # how many complete backups are newer than or equal to this one
        for idx, b in enumerate(sets):
            pos = idx + 1
            if b.complete:
                complete_rank += 1
            keep_reason = None
            if b.complete and complete_rank <= keep_minimum:
                keep_reason = f"keep_minimum={keep_minimum} (complete #{complete_rank})"
            elif (b.age > min_age_threshold or
                  datetime.fromtimestamp(b.mtime) > min_age_threshold):
                keep_reason = f"younger than {min_age_minutes} min (in-flight protection)"
            elif b.complete and keep_count is not None and complete_rank <= keep_count:
                keep_reason = f"keep_count={keep_count} (complete #{complete_rank})"
            elif cutoff is not None and b.age >= cutoff:
                keep_reason = f"within keep_days={keep_days}"

            if keep_reason:
                self.logger.debug(f"    KEEP   [{pos}] {b.label}  ({keep_reason})")
                self.stats["kept"] += 1
                self._tstats["kept"] += 1
                continue

            if cutoff is not None:
                reason = f"older than {keep_days} days"
            else:
                reason = f"beyond keep_count={keep_count}"
            if not b.complete:
                reason += ", incomplete"
            self._delete_set(b, root, is_file, reason)
        return newest

    def _delete_set(self, b: BackupSet, root: Path, is_file: bool, reason: str):
        for it in b.items:
            if not self._is_path_safe(it, root):
                self.logger.error(f"    SAFETY REFUSED: {it} - failed sanity check")
                self.stats["errors"] += 1
                return

        verb = "[DRY-RUN] Would delete" if self.dry_run else "DELETED"
        ok = True
        if not self.dry_run:
            for it in b.items:
                try:
                    if is_file:
                        it.unlink()
                    else:
                        shutil.rmtree(it)
                except FileNotFoundError:
                    pass
                except Exception as e:
                    self.logger.error(f"    Failed to delete {it}: {e}")
                    self.stats["errors"] += 1
                    ok = False
        if not ok:
            return
        for it in b.items:
            self.logger.info(f"    {verb}: {it}")
        self.logger.info(f"      (age: {b.age:%Y-%m-%d %H:%M}, size: {_fmt_size(b.size)}, reason: {reason})")
        self.stats["deleted"] += 1
        self.stats["bytes_freed"] += b.size
        self._tstats["deleted"] += 1
        self._tstats["bytes_freed"] += b.size

    # --- reports ------------------------------------------------------------

    def _report_filesystems(self):
        """Log usage of every filesystem holding a target path."""
        seen = {}
        paths = [Path(t["path"]) for t in self.config.get("backup_targets", [])
                 if t.get("enabled", True) and t.get("path")]
        paths += [Path(p) for p in self.config.get("watch_roots", []) or []]
        for p in paths:
            probe = p
            while not probe.exists() and probe != probe.parent:
                probe = probe.parent
            try:
                dev = probe.stat().st_dev
            except OSError:
                continue
            if dev in seen:
                continue
            seen[dev] = probe
        warn_pct = float(self.config.get("disk_warn_percent", 90))
        for probe in seen.values():
            try:
                du = shutil.disk_usage(probe)
            except OSError:
                continue
            pct = du.used / du.total * 100 if du.total else 0
            line = (f"  Filesystem of {probe}: total {_fmt_size(du.total)}, "
                    f"used {_fmt_size(du.used)} ({pct:.0f}%), free {_fmt_size(du.free)}")
            if pct >= warn_pct:
                self._warn(line + f"  <-- above {warn_pct:.0f}%")
            else:
                self.logger.info(line)

    def _report_unmanaged(self):
        """Report data under watch_roots that no enabled target covers.

        This is what catches the situation where a component starts writing
        to a new folder (e.g. NSX moving from cluster-node-backups/ to
        nsx-bkp/ after an upgrade) and the new folder silently fills the disk.
        """
        roots = self.config.get("watch_roots") or []
        if not roots:
            return
        covered = set()
        for t in self.config.get("backup_targets", []):
            if t.get("enabled", True) and t.get("path"):
                covered.add(os.path.realpath(t["path"]))
        ignore = set(os.path.realpath(p) for p in (self.config.get("watch_ignore") or []))

        def is_covered(p: str) -> bool:
            if p in covered or p in ignore:
                return True
            return any(p.startswith(c + os.sep) for c in covered | ignore)

        for root in roots:
            root_real = os.path.realpath(root)
            if not os.path.isdir(root_real):
                continue
            buckets = {}
            for dirpath, dirnames, filenames in os.walk(root_real):
                if is_covered(dirpath):
                    dirnames[:] = []
                    continue
                dirnames[:] = [d for d in dirnames if not is_covered(os.path.join(dirpath, d))]
                for fn in filenames:
                    if _LOG_FILE_RE.search(fn):
                        continue   # log files (ours or older copies) are not backups
                    fp = os.path.join(dirpath, fn)
                    if fp in ignore:
                        continue
                    try:
                        size = os.lstat(fp).st_size
                    except OSError:
                        continue
                    rel = os.path.relpath(fp, root_real).split(os.sep)
                    bucket = "/".join(rel[:2]) if len(rel) > 2 else (rel[0] if len(rel) == 2 else "(top-level files)")
                    b = buckets.setdefault(bucket, [0, 0])
                    b[0] += 1
                    b[1] += size
            if not buckets:
                self.logger.info(f"  Unmanaged data under {root}: none - every folder is covered by a target")
                continue
            total = sum(v[1] for v in buckets.values())
            self._warn(f"  Unmanaged data under {root}: {_fmt_size(total)} NOT covered by any target "
                       f"(never cleaned up):")
            for bucket, (cnt, size) in sorted(buckets.items(), key=lambda kv: -kv[1][1]):
                self.logger.warning(f"    {_fmt_size(size):>10}  {cnt:7d} file(s)  {os.path.join(root, bucket)}")

    # --- entry point --------------------------------------------------------

    def run(self) -> int:
        mode = "DRY-RUN" if self.dry_run else "LIVE"
        self.logger.info("########################################################")
        self.logger.info(f"  VCF Backup Retention - start ({mode})")
        self.logger.info(f"  Config:   {self.config_path}")
        self.logger.info(f"  Hostname: {platform.node()}")
        self.logger.info(f"  System:   {platform.system()} {platform.release()}")
        self.logger.info(f"  Python:   {platform.python_version()}")
        self.logger.info("########################################################")

        targets = self.config.get("backup_targets", []) or []
        if not targets:
            self._warn("No 'backup_targets' defined in configuration.")
        for target in targets:
            try:
                self.process_target(target)
            except Exception as e:
                self.logger.exception(f"Unhandled error processing target {target.get('name', '?')}: {e}")
                self.stats["errors"] += 1

        self.logger.info("########## Checks ##########")
        try:
            self._report_unmanaged()
        except Exception as e:
            self.logger.exception(f"Unmanaged-data check failed: {e}")
        self._report_filesystems()

        st = self.stats
        freed_label = "Space to free" if self.dry_run else "Space freed"
        self.logger.info("########## Run Summary ##########")
        self.logger.info(f"  Targets processed : {st['targets']}")
        self.logger.info(f"  Targets skipped   : {st['skipped']}")
        self.logger.info(f"  Backups scanned   : {st['scanned']}")
        self.logger.info(f"  Kept              : {st['kept']}")
        self.logger.info(f"  {'Would delete' if self.dry_run else 'Deleted':17s} : {st['deleted']}")
        self.logger.info(f"  Incomplete found  : {st['incomplete']}")
        self.logger.info(f"  Stale targets     : {st['stale_targets']}")
        self.logger.info(f"  Warnings          : {st['warnings']}")
        self.logger.info(f"  Errors            : {st['errors']}")
        self.logger.info("  ----- Capacity -----")
        self.logger.info(f"  Size before clean : {_fmt_size(st['bytes_total'])}")
        self.logger.info(f"  {freed_label:17s} : {_fmt_size(st['bytes_freed'])}")
        self.logger.info(f"  Size after clean  : {_fmt_size(st['bytes_total'] - st['bytes_freed'])}")
        self.logger.info("########## End of Run ##########")
        return 0 if st["errors"] == 0 else 1


# ----------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="VCF Backup Retention Manager - retention for SDDC Manager, NSX, "
                    "vCenter, AVI, NSX License Hub and VCF 9 Fleet backups.")
    parser.add_argument("-c", "--config", help="Path to JSON configuration file")
    parser.add_argument("-n", "--dry-run", action="store_true",
                        help="Show what would be deleted without deleting anything")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="DEBUG logging (per-backup KEEP decisions)")
    parser.add_argument("--list-presets", action="store_true", help="List presets and exit")
    args = parser.parse_args()

    if args.list_presets:
        print("Available presets:")
        for name, p in sorted(PRESETS.items()):
            print(f"  - {name:22s} type={p['type']:9s} tz={p.get('timestamp_tz', 'local'):5s} "
                  f"group_by={'yes' if p.get('group_by') else 'parent'}")
            print(f"      pattern: {p['pattern']}")
        sys.exit(0)
    if not args.config:
        parser.error("the following arguments are required: -c/--config")

    sys.exit(BackupRetentionManager(args.config, args.dry_run, args.verbose).run())


if __name__ == "__main__":
    main()
