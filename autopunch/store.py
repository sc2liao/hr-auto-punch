"""Saved accounts, per-user settings/decisions and the per-user log (all JSON/text next to the program)."""
import json
import os
import threading
from datetime import date, datetime
from typing import Dict, List, Optional

from . import paths, secure

_lock = threading.RLock()


def _read_json(path: str, default):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _write_json(path: str, data) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


# --------------------------------------------------------------------------- accounts
class Accounts:
    """users.json: {"last": "name", "users": {"name": {"remember": bool, "pw": "<DPAPI text>"}}}"""

    def __init__(self):
        self._path = os.path.join(paths.data_dir(), "users.json")

    def _load(self) -> dict:
        data = _read_json(self._path, {})
        data.setdefault("users", {})
        data.setdefault("last", "")
        return data

    def names(self) -> List[str]:
        with _lock:
            return sorted(self._load()["users"].keys(), key=str.lower)

    def last(self) -> str:
        with _lock:
            return self._load().get("last", "")

    def saved_password(self, username: str) -> Optional[str]:
        with _lock:
            entry = self._load()["users"].get(username)
        if not entry or not entry.get("remember") or not entry.get("pw"):
            return None
        try:
            return secure.unprotect(entry["pw"])
        except Exception:  # different Windows account / PC: the password must be typed again
            return None

    def remembers(self, username: str) -> bool:
        with _lock:
            entry = self._load()["users"].get(username)
        return bool(entry and entry.get("remember"))

    def save(self, username: str, password: str, remember: bool) -> None:
        with _lock:
            data = self._load()
            entry = {"remember": False, "pw": ""}
            if remember and secure.available():
                entry = {"remember": True, "pw": secure.protect(password)}
            data["users"][username] = entry
            data["last"] = username
            _write_json(self._path, data)

    def forget_password(self, username: str) -> None:
        with _lock:
            data = self._load()
            if username in data["users"]:
                data["users"][username] = {"remember": False, "pw": ""}
                _write_json(self._path, data)

    def remove(self, username: str) -> None:
        with _lock:
            data = self._load()
            data["users"].pop(username, None)
            if data.get("last") == username:
                data["last"] = ""
            _write_json(self._path, data)

    def set_last(self, username: str) -> None:
        with _lock:
            data = self._load()
            data["last"] = username
            _write_json(self._path, data)


# --------------------------------------------------------------------------- per-user state
DEFAULTS = {
    "punch_in": "09:00",
    "punch_out": "18:00",
    "notify": True,
    "paused": False,
    "scan_days": 7,  # how many days back the automatic scan (program start / sign-in) looks
    "show_pending": False,  # also list days whose correction is waiting for approval (marked "Pending")
    "settings_version": 0,  # bumped when a default changes meaning, so older state.json files get the new value once
    "list_partial": True,  # list days where only the punch-in or only the punch-out is missing (off: only days with no punch at all)
    "late_in": False,  # program started after the punch-in time: punch in anyway (True) or list it as missed (False)
    "skips": {},  # "YYYY-MM-DD" -> note (no punch needed: company event, already handled, ...)
    "done": {},  # "YYYY-MM-DD" -> {"in": "HH:MM:SS", "out": "HH:MM:SS"} what this program sent
    "notified_sig": "",
    "fail_notified": "",
}


class UserState:
    def __init__(self, username: str):
        self.username = username
        self._dir = paths.user_dir(username)
        self._path = os.path.join(self._dir, "state.json")
        self._log_path = os.path.join(self._dir, "log.txt")
        data = _read_json(self._path, {})
        self.data = {**DEFAULTS, **data}
        self.data.pop("snooze", None)  # removed feature; drop it from older files
        if int(self.data.get("settings_version") or 0) < 1:  # v1: days with one missing punch are listed by default
            self.data["list_partial"] = True
            self.data["settings_version"] = 1
            self.save()
        for key in ("skips", "done"):
            if not isinstance(self.data.get(key), dict):
                self.data[key] = {}

    # ----- persistence
    def save(self) -> None:
        with _lock:
            _write_json(self._path, self.data)

    def get(self, key: str):
        return self.data.get(key, DEFAULTS.get(key))

    def set(self, key: str, value) -> None:
        with _lock:
            self.data[key] = value
            self.save()

    # ----- skip / done helpers
    def is_skipped(self, day: date) -> bool:
        return day.isoformat() in self.data["skips"]

    def skip(self, day: date, note: str = "") -> None:
        with _lock:
            self.data["skips"][day.isoformat()] = note
            self.save()

    def unskip(self, day: date) -> None:
        with _lock:
            self.data["skips"].pop(day.isoformat(), None)
            self.save()

    def prune(self, done_from: date, skips_from: date) -> None:
        """Forget punch markers older than done_from and skip decisions older than skips_from.
        Skips for future days (an announced company event) are always kept."""
        limits = {"done": done_from.isoformat(), "skips": skips_from.isoformat()}
        with _lock:
            changed = False
            for key, limit in limits.items():
                for day in [d for d in self.data[key] if d < limit]:
                    del self.data[key][day]
                    changed = True
            if changed:
                self.save()

    def mark_done(self, day: date, kind: str) -> None:
        with _lock:
            entry = self.data["done"].setdefault(day.isoformat(), {})
            entry[kind] = datetime.now().strftime("%H:%M:%S")
            self.save()

    def done(self, day: date, kind: str) -> bool:
        return kind in self.data["done"].get(day.isoformat(), {})

    # ----- log
    def log(self, message: str, level: str = "INFO") -> None:
        line = f"{datetime.now():%Y-%m-%d %H:%M:%S} [{level}] {message}\n"
        with _lock:
            try:
                if os.path.exists(self._log_path) and os.path.getsize(self._log_path) > 512 * 1024:
                    os.replace(self._log_path, self._log_path + ".old")
                with open(self._log_path, "a", encoding="utf-8") as fh:
                    fh.write(line)
            except OSError:
                pass

    def reset_log(self) -> None:
        """Start a fresh log (called at every sign-in); older lines are not kept."""
        with _lock:
            for path in (self._log_path, self._log_path + ".old"):
                try:
                    os.remove(path)
                except OSError:
                    pass

    def tail(self, lines: int = 200) -> str:
        with _lock:
            try:
                with open(self._log_path, "r", encoding="utf-8") as fh:
                    return "".join(fh.readlines()[-lines:])
            except OSError:
                return ""
