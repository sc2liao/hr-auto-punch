"""Scheduler and decisions: when to punch, what to skip, which days are missing."""
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta
from typing import Callable, List, Optional, Tuple

from .hrclient import HRClient, HRError, LoginError, SessionExpired
from .store import Accounts, UserState

TICK_SECONDS = 10
SCAN_DAYS_BACK = 7  # default for the automatic scan (a setting); older days are neither listed nor stored
RETRY_SCAN_SECONDS = 10 * 60  # after a failed scan (for example offline)
CORRECTION_REASON = "忘刷卡"  # the one reason the site offers for a missed punch
SKIP_KEEP_DAYS = 400  # skip decisions are tiny, keep them about a year so long manual scans stay correct
GRACE = timedelta(minutes=5)  # each automatic punch is tried for a few minutes after its time, never later


@dataclass
class MissedDay:
    day: date
    miss_in: bool
    miss_out: bool
    note: str = ""
    pending: bool = False  # a correction for these times is already waiting for approval (miss_* = what it covers)

    @property
    def what(self) -> str:
        if self.pending:
            return "Pending: in + out" if self.miss_in and self.miss_out else ("Pending: in" if self.miss_in else "Pending: out")
        if self.miss_in and self.miss_out:
            return "Punch in + out"
        return "Punch in" if self.miss_in else "Punch out"


def _parse_hhmm(text: str, fallback: str) -> dtime:
    try:
        hh, mm = text.split(":")
        return dtime(int(hh), int(mm))
    except (ValueError, AttributeError):
        hh, mm = fallback.split(":")
        return dtime(int(hh), int(mm))


class Engine:
    """Runs in the background. The UI only reads `status` / `missed` and calls the action methods."""

    def __init__(
        self,
        accounts: Accounts,
        on_event: Callable[[str, str], None],
        on_change: Callable[[], None],
    ):
        self.accounts = accounts
        self._on_event = on_event  # (title, message): a notification that needs the user's attention
        self._on_change = on_change
        self.client: Optional[HRClient] = None
        self.state: Optional[UserState] = None
        self.username = ""
        self.needs_login = False
        self.status = {"level": "idle", "text": "Signed out", "last": "", "next": ""}
        self.missed: List[MissedDay] = []
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        # when to read the HR site and rebuild the missed-day list (it is never saved, only rebuilt)
        self._force_scan = True
        self._retry_after = 0.0
        self.scan_days = SCAN_DAYS_BACK  # window of the last scan (the automatic one is one week)
        self.scan_range = None  # (first day, last day) of the last scan
        self._closed_seen = set()  # (iso day, kind) whose punch window was already seen closing
        self._fail = {}  # (iso day, kind) -> (count, next_try_epoch)

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="engine", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as exc:  # never let the thread die
                self._log(f"Unexpected error: {exc!r}", "ERROR")
            self._stop.wait(TICK_SECONDS)

    # ------------------------------------------------------------------ small helpers
    def _log(self, message: str, level: str = "INFO") -> None:
        if self.state:
            self.state.log(message, level)

    def _set(self, level: str, text: str) -> None:
        self.status["level"] = level
        self.status["text"] = text
        self._on_change()

    def _last(self, text: str) -> None:
        self.status["last"] = f"{datetime.now():%m-%d %H:%M}  {text}"

    def _times(self) -> Tuple[dtime, dtime]:
        return (
            _parse_hhmm(self.state.get("punch_in"), "09:00"),
            _parse_hhmm(self.state.get("punch_out"), "18:00"),
        )

    def _auth_failed(self) -> None:
        self.client = None
        self.needs_login = True
        self._log("Login failed or session could not be renewed", "ERROR")
        self._set("error", "Sign-in needed")
        if self.state and self.state.get("notify"):
            self._on_event("HR Auto Punch", "Sign-in failed. Open the status window and sign in again.")

    # ------------------------------------------------------------------ sign in / out
    def sign_in(self, username: str, password: str, remember: bool) -> None:
        client = HRClient()
        client.login(username, password)  # raises LoginError / HRError
        self.accounts.save(username, password, remember)
        with self._lock:
            self.client = client
            self.username = username
            self.state = UserState(username)
            self.state.reset_log()  # the log only covers the current sign-in
            self.needs_login = False
            self._fail.clear()
            self._force_scan = True
            self.scan_days = self._auto_days()
        self._log(f"Signed in as {username}")
        self._set("ok", "Signed in")

    def auto_sign_in(self) -> bool:
        """Sign in the last user when a password is remembered. Returns True if a sign-in was started."""
        name = self.accounts.last()
        if not name:
            return False
        password = self.accounts.saved_password(name)
        if not password:
            return False

        def work():
            try:
                self.sign_in(name, password, True)
            except HRError as exc:
                self.username = name
                self.state = UserState(name)
                self._log(f"Automatic sign-in failed: {exc}", "ERROR")
                self.needs_login = True
                self._set("error", "Sign-in needed")

        threading.Thread(target=work, daemon=True).start()
        return True

    def sign_out(self, forget_password: bool) -> None:
        with self._lock:
            name = self.username
            if self.client:
                self.client.logout()
            self.client = None
            self.needs_login = False
            self.missed = []
            if forget_password and name:
                self.accounts.forget_password(name)
            self._log("Signed out")
            self.state = None
            self.username = ""
        self.status.update({"level": "idle", "text": "Signed out", "next": ""})
        self._on_change()

    # ------------------------------------------------------------------ the tick
    def _tick(self) -> None:
        if not self.client or not self.state:
            return
        if self.state.get("paused"):
            self.status["next"] = ""
            self._set("paused", "Paused")
            return
        now = datetime.now()
        if self._scan_due(now):
            self.scan(self.scan_days, automatic=True)
        self._auto_punch(now)
        self._refresh_next(now)

    def _auto_punch(self, now: datetime) -> None:
        st = self.state
        today = now.date()
        if st.is_skipped(today) or not self._site_workday(today):
            return
        t_in, t_out = self._times()
        cur = now.time()
        # Punch times must stay at the set times: if the program is late, nothing is punched and
        # the day is listed under Missed days so a correction (09:00 / 18:00) can be sent.
        windows = tuple((k, t, self._window_end(k, t)) for k, t in (("in", t_in), ("out", t_out)))
        for kind, start, end in windows:
            if cur >= end and (today.isoformat(), kind) not in self._closed_seen:
                self._closed_seen.add((today.isoformat(), kind))
                if not st.done(today, kind):
                    self._scan_soon()  # the chance is over: refresh the Missed days list
            if cur < start or cur >= end or st.done(today, kind):
                continue
            count, retry_at = self._fail.get((today.isoformat(), kind), (0, 0.0))
            if time.time() < retry_at:
                continue
            self._do_punch(today, kind, manual=False)

    def _site_workday(self, day: date) -> bool:
        try:
            return self.client.is_workday(day)
        except SessionExpired:
            self._auth_failed()
            return False
        except HRError:
            return day.weekday() < 5

    # ------------------------------------------------------------------ punching
    def _do_punch(self, day: date, kind: str, manual: bool) -> str:
        st = self.state
        key = (day.isoformat(), kind)
        try:
            with self._lock:
                try:
                    rec = self.client.attendance().get(day)
                except (LoginError, SessionExpired):
                    raise
                except HRError as exc:  # the check is a safety net only: do not let it block the punch
                    rec = None
                    self._log(f"Could not read the attendance page before punching ({exc}); punching anyway", "WARN")
                if rec and not manual:
                    have = rec.clock_in if kind == "in" else rec.clock_out
                    if have:
                        st.mark_done(day, kind)
                        msg = f"Punch {kind}: already recorded on the HR site ({have}), skipped"
                        self._log(msg)
                        self._last(msg)
                        self._on_change()
                        return msg
                    if rec.has_leave:
                        st.mark_done(day, kind)
                        msg = f"Punch {kind}: leave/trip recorded for today, skipped"
                        self._log(msg)
                        self._last(msg)
                        self._on_change()
                        return msg
                self.client.punch(kind)
                time.sleep(2)
                try:
                    rec = self.client.attendance().get(day)
                except (LoginError, SessionExpired):
                    raise
                except HRError as exc:
                    rec = None
                    self._log(f"Punch {kind} sent, but the attendance page could not be read to confirm it ({exc})", "WARN")
                    st.mark_done(day, kind)
                    self._fail.pop(key, None)
                    self._scan_soon()
                    return f"Punch {kind} sent (not confirmed)"
            confirmed = rec and (rec.clock_in if kind == "in" else rec.clock_out)
            if not confirmed:
                raise HRError("Punch was sent but is not visible on the attendance page yet")
            st.mark_done(day, kind)
            self._fail.pop(key, None)
            msg = f"Punched {kind} OK ({confirmed})"
            self._log(msg)
            self._last(msg)
            self._set("ok", "Signed in")
            self._scan_soon()
            return msg
        except (LoginError, SessionExpired):
            self._auth_failed()
            raise
        except HRError as exc:
            count = self._fail.get(key, (0, 0.0))[0] + 1
            self._fail[key] = (count, time.time() + min(60 * count, 600))
            msg = f"Punch {kind} failed (try {count}): {exc}"
            self._log(msg, "WARN")
            self._last(msg)
            self._set("warn", f"Punch {kind} failed, will retry")
            marker = f"{day.isoformat()}-{kind}"
            if count >= 3 and st.get("fail_notified") != marker and st.get("notify"):
                st.set("fail_notified", marker)
                self._on_event("HR Auto Punch", f"Punch {kind} keeps failing. Open the status window for details.")
            if manual:
                raise
            return msg

    def punch_now(self, kind: str) -> str:
        if not self.client or not self.state:
            raise HRError("Sign in first")
        return self._do_punch(date.today(), kind, manual=True)

    # ------------------------------------------------------------------ scan for missed days
    def _scan_soon(self) -> None:
        self._force_scan = True

    def _window_end(self, kind: str, t: dtime) -> dtime:
        """Time after which the automatic punch is no longer tried: its time + grace.
        With the 'punch in late' setting the punch-in stays possible until the punch-out time."""
        if kind == "in" and self.state.get("late_in"):
            return self._times()[1]
        return (datetime.combine(date.today(), t) + GRACE).time()

    def _scan_due(self, now: datetime) -> bool:
        """The automatic scan runs when the program starts or you sign in, and after our own punches/corrections."""
        return self._force_scan and time.time() >= self._retry_after

    def _auto_days(self) -> int:
        """Days back covered by the automatic scan (setting 'scan_days', one week by default)."""
        try:
            days = int(self.state.get("scan_days")) if self.state else SCAN_DAYS_BACK
        except (TypeError, ValueError):
            days = SCAN_DAYS_BACK
        return min(max(days, 1), 366)

    def scan(self, days_back: Optional[int] = None, automatic: bool = False) -> List[MissedDay]:
        """Read the HR site and rebuild the list of workdays that still need a punch. Nothing is saved."""
        if not self.client or not self.state:
            return []
        st = self.state
        if days_back is None:
            days_back = self._auto_days()
        self._force_scan = False
        try:
            with self._lock:
                now = datetime.now()
                today = now.date()
                oldest = today - timedelta(days=days_back)
                recs = self.client.attendance(oldest, today)
                t_in, t_out = self._times()
                in_end, out_end = self._window_end("in", t_in), self._window_end("out", t_out)
                missed: List[MissedDay] = []
                left_out = []  # days with an empty punch cell that were not listed, and why (for the log)
                if today not in recs:
                    left_out.append(f"{today}: not on the attendance page")
                for day in sorted(recs):
                    rec = recs[day]
                    if day > today or day < oldest:
                        continue
                    raw_missing = not rec.clock_in or not rec.clock_out
                    reason = ""
                    # a correction waiting for approval is read from the day's own row; it says which times it
                    # covers, so a pending punch-in correction does not hide a missing punch-out (and vice versa)
                    cov_in = cov_out = False
                    if st.is_skipped(day):
                        reason = "skipped"
                    elif rec.pending_correction:
                        cov_in, cov_out = rec.correction_sides()
                    elif rec.has_leave:
                        reason = f"leave/trip text '{rec.leave_text[:30]}'"
                    if not reason and not self.client.is_workday(day):
                        reason = "not a workday"
                    if reason:
                        if raw_missing:
                            left_out.append(f"{day}: {reason}")
                        continue
                    # While a correction is pending the site blanks the On/Off cells, so a punch this program made
                    # itself (and confirmed on the page at the time) still counts.
                    done_in, done_out = st.done(day, "in"), st.done(day, "out")
                    miss_in = not rec.clock_in and not cov_in and not done_in
                    miss_out = not rec.clock_out and not cov_out and not done_out
                    has_punch = bool(rec.clock_in or rec.clock_out or cov_in or cov_out or done_in or done_out)
                    if day == today:  # today counts as missed only once the automatic punch chance is over
                        miss_in = miss_in and now.time() >= in_end
                        miss_out = miss_out and now.time() >= out_end
                    if (miss_in or miss_out) and has_punch and not st.get("list_partial"):
                        left_out.append(f"{day}: only one punch missing (in='{rec.clock_in}' out='{rec.clock_out}' "
                                        f"text='{rec.leave_text[:40]}'), not listed")
                        miss_in = miss_out = False
                    if not (miss_in or miss_out) and (cov_in or cov_out) and st.get("show_pending"):
                        missed.append(MissedDay(day, cov_in, cov_out, f"correction waiting for approval ({rec.leave_text[:40]})", True))
                        continue
                    if miss_in or miss_out:
                        note = rec.irregular
                        if cov_in or cov_out:
                            sides = " and ".join(n for n, c in (("in", cov_in), ("out", cov_out)) if c)
                            note = f"correction pending for {sides}"
                        missed.append(MissedDay(day, miss_in, miss_out, note))
                        left_out.append(
                            f"LISTED {day}: in='{rec.clock_in}' out='{rec.clock_out}' "
                            f"text='{rec.leave_text[:50]}' status='{rec.irregular}'"
                        )
                    elif raw_missing and (cov_in or cov_out or not has_punch):
                        why = "correction pending" if (cov_in or cov_out) else "punch time not over yet"
                        left_out.append(f"{day}: {why} ('{rec.leave_text[:50]}')")
                today_rec = recs.get(today)
                if today_rec is not None:
                    left_out.append(f"today on site: in='{today_rec.clock_in}' out='{today_rec.clock_out}'")
        except (LoginError, SessionExpired):
            self._auth_failed()
            return []
        except HRError as exc:
            self._log(f"Scan failed: {exc}", "WARN")
            if automatic:  # offline at start-up: try again in a few minutes
                self._force_scan = True
                self._retry_after = time.time() + RETRY_SCAN_SECONDS
            return self.missed
        self._retry_after = 0.0
        self.scan_days = days_back
        self.scan_range = (oldest, today)
        # keep the saved data small: punch markers only for the automatic window, skips for about a year
        st.prune(today - timedelta(days=max(self._auto_days(), 7)), today - timedelta(days=SKIP_KEEP_DAYS))
        self.missed = missed
        self._log(f"Scan {oldest} to {today}: {len(missed)} day(s) need review"
                  + (f" ({'; '.join(left_out)})" if left_out else ""))
        if automatic and days_back <= self._auto_days():
            self._notify_missed_once()
        self._on_change()
        return missed

    def _notify_missed_once(self) -> None:
        st = self.state
        todo = [m for m in self.missed if not m.pending]  # days already waiting for approval need no notice
        signature = ",".join(f"{m.day}:{m.what}" for m in todo)
        if not todo:
            if st.get("notified_sig"):
                st.set("notified_sig", "")
            return
        if signature != st.get("notified_sig"):
            st.set("notified_sig", signature)
            if st.get("notify"):
                n = len(todo)
                self._on_event("HR Auto Punch", f"{n} day{'s' if n != 1 else ''} with missing punches need review.")

    # ------------------------------------------------------------------ user decisions
    def skip_days(self, days: List[date], note: str = "no punch needed") -> None:
        for day in days:
            self.state.skip(day, note)
            self._log(f"Skipped {day} ({note})")
        self.missed = [m for m in self.missed if m.day not in days]
        self._scan_soon()
        self._on_change()

    def skip_today(self) -> None:
        if self.state:
            self.skip_days([date.today()], "skipped today")

    def unskip_days(self, days: List[date]) -> None:
        """Undo 'skip' / 'already handled': the days are punched / listed again."""
        for day in days:
            self.state.unskip(day)
            self._log(f"Restored {day} (no longer skipped)")
        self._scan_soon()
        self._on_change()

    def skipped_days(self) -> List[Tuple[str, str]]:
        if not self.state:
            return []
        return sorted(self.state.get("skips").items())

    def leave_records(self, start: date, end: date):
        if not self.client:
            raise HRError("Sign in first")
        try:
            with self._lock:
                return self.client.leave_records(start, end)
        except (LoginError, SessionExpired):
            self._auth_failed()
            raise

    def set_paused(self, paused: bool) -> None:
        if self.state:
            self.state.set("paused", paused)
            self._log("Paused" if paused else "Resumed")
            if not paused:
                self._set("ok", "Signed in")
            self._on_change()

    def submit_corrections(self, items: List[Tuple[date, Optional[str], Optional[str]]]):
        """items: (day, 'HH:MM' or None for in, 'HH:MM' or None for out). Returns [(day, ok, message)]."""
        results = []
        reason = CORRECTION_REASON
        for day, t_in, t_out in items:
            try:
                with self._lock:
                    self.client.submit_correction(day, t_in, t_out, reason)
                    row = self.client.attendance().get(day)
                ok = True
                if row is not None and row.pending_correction:
                    msg = "Sent, waiting for approval"
                else:
                    msg = "Sent, but the attendance page does not show it yet: please check on the HR site"
                self._log(f"Correction {day} in={t_in} out={t_out}: {msg}")
            except (LoginError, SessionExpired):
                self._auth_failed()
                results.append((day, False, "Sign-in needed"))
                break
            except HRError as exc:
                ok, msg = False, str(exc)
                self._log(f"Correction {day} failed: {msg}", "ERROR")
            results.append((day, ok, msg))
        self._scan_soon()
        return results

    # ------------------------------------------------------------------ status text
    def _refresh_next(self, now: datetime) -> None:
        st = self.state
        today = now.date()
        t_in, t_out = self._times()
        text = ""
        if st.is_skipped(today):
            text = "Today is skipped"
        elif now.weekday() < 5 and not st.done(today, "in") and now.time() < t_in:
            text = f"Punch in at {t_in:%H:%M} today"
        elif now.weekday() < 5 and not st.done(today, "out") and now.time() < t_out:
            text = f"Punch out at {t_out:%H:%M} today"
        else:
            day = today + timedelta(days=1)
            for _ in range(10):
                if day.weekday() < 5 and not st.is_skipped(day):
                    break
                day += timedelta(days=1)
            text = f"Punch in at {t_in:%H:%M} on {day:%a %m-%d}"
        self.status["next"] = text
        self._on_change()
