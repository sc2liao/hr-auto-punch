"""Tray icon and windows. The program lives in the tray; closing a window only hides it."""
import queue
import re
import threading
import tkinter as tk
import webbrowser
from datetime import date, timedelta
from tkinter import messagebox, ttk
from typing import Callable, List, Optional

from . import __version__, autostart
from .engine import Engine, MissedDay
from .hrclient import BASE, HRClient, HRError
from .store import Accounts

try:
    import pystray
    from PIL import Image, ImageDraw
except Exception:  # tray libraries missing: the window still works
    pystray = None

TIME_RE = re.compile(r"^\d{1,2}:\d{2}$")
# manual scan periods -> number of days back from today
SCAN_PERIODS = {
    "Last week": lambda: 7,
    "Last 2 weeks": lambda: 14,
    "Last month": lambda: 31,
    "Last 3 months": lambda: 92,
    "Last 6 months": lambda: 183,
    "This year": lambda: max(14, (date.today() - date(date.today().year, 1, 1)).days),
}
# periods offered for the automatic scan (start-up / sign-in) -> days back; same labels as SCAN_PERIODS
AUTO_SCAN_CHOICES = {"Last week": 7, "Last 2 weeks": 14, "Last month": 31, "Last 3 months": 92, "Last 6 months": 183}
COLORS = {
    "ok": (46, 160, 67),
    "idle": (130, 130, 130),
    "paused": (130, 130, 130),
    "warn": (230, 150, 20),
    "error": (215, 58, 73),
}


def valid_time(text: str) -> bool:
    if not TIME_RE.match(text.strip()):
        return False
    hh, mm = text.strip().split(":")
    return 0 <= int(hh) <= 23 and 0 <= int(mm) <= 59


def make_icon(level: str, badge: bool):
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((4, 4, 60, 60), fill=COLORS.get(level, COLORS["idle"]) + (255,))
    d.ellipse((12, 12, 52, 52), fill=(255, 255, 255, 255))
    d.line((32, 32, 32, 18), fill=(40, 40, 40, 255), width=4)
    d.line((32, 32, 43, 38), fill=(40, 40, 40, 255), width=4)
    if badge:
        d.ellipse((38, 0, 64, 26), fill=(215, 58, 73, 255), outline=(255, 255, 255, 255), width=3)
    return img


# =========================================================================== dialogs
class LoginDialog(tk.Toplevel):
    def __init__(self, app: "App"):
        super().__init__(app.root)
        self.app = app
        self.title("HR Auto Punch - Sign in")
        self.resizable(False, False)
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        pad = {"padx": 10, "pady": 6}

        ttk.Label(self, text="User name").grid(row=0, column=0, sticky="w", **pad)
        self.user = tk.StringVar(value=app.accounts.last())
        self.user_box = ttk.Combobox(self, textvariable=self.user, values=app.accounts.names(), width=28)
        self.user_box.grid(row=0, column=1, **pad)
        self.user_box.bind("<<ComboboxSelected>>", self._picked)

        ttk.Label(self, text="Password").grid(row=1, column=0, sticky="w", **pad)
        self.pw = tk.StringVar()
        self.pw_entry = ttk.Entry(self, textvariable=self.pw, show="*", width=31)
        self.pw_entry.grid(row=1, column=1, **pad)

        self.remember = tk.BooleanVar(value=True)
        text = "Remember password on this PC (encrypted for this Windows account)"
        ttk.Checkbutton(self, text=text, variable=self.remember).grid(row=2, column=0, columnspan=2, sticky="w", **pad)

        self.msg = tk.StringVar()
        ttk.Label(self, textvariable=self.msg, foreground="#b00020", wraplength=330).grid(
            row=3, column=0, columnspan=2, sticky="w", **pad
        )
        self.btn = ttk.Button(self, text="Sign in", command=self._go)
        self.btn.grid(row=4, column=1, sticky="e", **pad)
        self.bind("<Return>", lambda e: self._go())
        (self.pw_entry if self.user.get() else self.user_box).focus_set()
        self.lift()

    def _picked(self, _event=None):
        self.remember.set(self.app.accounts.remembers(self.user.get()))

    def _go(self):
        name, password = self.user.get().strip(), self.pw.get()
        if not name or not password:
            self.msg.set("Enter the user name and password.")
            return
        self.btn.state(["disabled"])
        self.msg.set("Signing in...")
        remember = self.remember.get()

        def work():
            try:
                self.app.engine.sign_in(name, password, remember)
                self.app.post(self.destroy)
                self.app.post(self.app.refresh)
            except HRError as exc:
                self.app.post(self._failed, str(exc))

        threading.Thread(target=work, daemon=True).start()

    def _failed(self, text: str):
        self.msg.set(text)
        self.btn.state(["!disabled"])


class CorrectionDialog(tk.Toplevel):
    """Per-day in/out times for the missed-punch correction form. Only the missing side is editable."""

    def __init__(self, app: "App", items: List[MissedDay], on_send: Callable[[list], None]):
        super().__init__(app.root)
        self.title("Send correction forms")
        self.resizable(False, False)
        self.items = items
        self.on_send = on_send
        st = app.engine.state
        default_in, default_out = st.get("punch_in"), st.get("punch_out")
        pad = {"padx": 8, "pady": 4}
        for col, head in enumerate(("Day", "Punch in", "Punch out")):
            ttk.Label(self, text=head, font=("", 9, "bold")).grid(row=0, column=col, **pad)
        self.vars = []
        for row, m in enumerate(items, start=1):
            ttk.Label(self, text=f"{m.day:%Y-%m-%d (%a)}").grid(row=row, column=0, sticky="w", **pad)
            v_in = tk.StringVar(value=default_in if m.miss_in else "")
            v_out = tk.StringVar(value=default_out if m.miss_out else "")
            e_in = ttk.Entry(self, textvariable=v_in, width=8, state="normal" if m.miss_in else "disabled")
            e_out = ttk.Entry(self, textvariable=v_out, width=8, state="normal" if m.miss_out else "disabled")
            e_in.grid(row=row, column=1, **pad)
            e_out.grid(row=row, column=2, **pad)
            self.vars.append((v_in, v_out))
        note = "These forms go to HR for approval, like the ones you send by hand.\nOnly use times you really worked."
        ttk.Label(self, text=note, foreground="#555").grid(row=len(items) + 1, column=0, columnspan=3, **pad)
        bar = ttk.Frame(self)
        bar.grid(row=len(items) + 2, column=0, columnspan=3, sticky="e", **pad)
        ttk.Button(bar, text="Cancel", command=self.destroy).pack(side="right", padx=4)
        ttk.Button(bar, text="Send", command=self._send).pack(side="right", padx=4)
        try:
            self.grab_set()
        except tk.TclError:
            pass

    def _send(self):
        out = []
        for m, (v_in, v_out) in zip(self.items, self.vars):
            t_in = v_in.get().strip() if m.miss_in else None
            t_out = v_out.get().strip() if m.miss_out else None
            for value in (t_in, t_out):
                if value is not None and not valid_time(value):
                    messagebox.showerror("Time format", f"{m.day}: use HH:MM, for example 09:00", parent=self)
                    return
            out.append((m.day, t_in, t_out))
        self.destroy()
        self.on_send(out)


# =========================================================================== main window
class StatusWindow(tk.Toplevel):
    def __init__(self, app: "App"):
        super().__init__(app.root)
        self.app = app
        self.title(f"HR Auto Punch {__version__}")
        self.geometry("720x600")
        self.minsize(600, 520)
        self.protocol("WM_DELETE_WINDOW", app.hide_window)

        self.tabs = ttk.Notebook(self)
        self.tabs.pack(fill="both", expand=True, padx=8, pady=8)
        self._leave_loaded_for = None
        self._build_status()
        self._build_missed()
        self._build_leave()
        self._build_log()
        self._build_settings()
        self.tabs.bind("<<NotebookTabChanged>>", lambda e: self.refresh())
        self.refresh()

    def _current_tab(self) -> str:
        return self.tabs.tab(self.tabs.select(), "text")

    # ----- tabs
    def _build_status(self):
        frame = ttk.Frame(self.tabs, padding=14)
        self.tabs.add(frame, text="Status")
        self.v_user, self.v_state = tk.StringVar(), tk.StringVar()
        self.v_next, self.v_last = tk.StringVar(), tk.StringVar()
        for row, (label, var) in enumerate(
            (("User", self.v_user), ("Status", self.v_state), ("Next", self.v_next), ("Last result", self.v_last))
        ):
            ttk.Label(frame, text=label, font=("", 9, "bold")).grid(row=row, column=0, sticky="nw", pady=4)
            ttk.Label(frame, textvariable=var, wraplength=480, justify="left").grid(
                row=row, column=1, sticky="w", padx=12, pady=4
            )
        bar = ttk.Frame(frame)
        bar.grid(row=5, column=0, columnspan=2, sticky="w", pady=(18, 0))
        self.b_in = ttk.Button(bar, text="Punch in now", command=lambda: self.app.punch_now("in"))
        self.b_out = ttk.Button(bar, text="Punch out now", command=lambda: self.app.punch_now("out"))
        self.b_skip = ttk.Button(bar, text="Skip today", command=self.app.skip_today)
        self.b_pause = ttk.Button(bar, text="Pause", command=self.app.toggle_pause)
        for b in (self.b_in, self.b_out, self.b_skip, self.b_pause):
            b.pack(side="left", padx=(0, 6))
        bar2 = ttk.Frame(frame)
        bar2.grid(row=6, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Button(bar2, text="Sign in / switch user...", command=self.app.switch_user).pack(side="left", padx=(0, 6))
        ttk.Button(bar2, text="Sign out", command=self.app.sign_out).pack(side="left")

    def _build_missed(self):
        frame = ttk.Frame(self.tabs, padding=8)
        self.tabs.add(frame, text="Missed days")
        self.v_missed_hint = tk.StringVar()
        ttk.Label(frame, textvariable=self.v_missed_hint).pack(anchor="w", pady=(0, 6))
        cols = ("day", "wd", "what", "note")
        self.tree = ttk.Treeview(frame, columns=cols, show="headings", selectmode="extended", height=10)
        for col, head, width in (("day", "Date", 110), ("wd", "Day", 60), ("what", "Missing", 90), ("note", "Site note", 280)):
            self.tree.heading(col, text=head)
            self.tree.column(col, width=width, anchor="w")
        self.tree.pack(fill="both", expand=True)
        bar = ttk.Frame(frame)
        bar.pack(fill="x", pady=(8, 0))
        ttk.Button(bar, text="Select all", command=lambda: self.tree.selection_set(self.tree.get_children())).pack(side="left")
        ttk.Button(bar, text="Send correction...", command=self._send).pack(side="left", padx=6)
        ttk.Button(bar, text="Skip (no punch needed)", command=lambda: self._decide("skip", "no punch needed")).pack(side="left")
        ttk.Button(bar, text="Already handled", command=lambda: self._decide("skip", "already handled")).pack(side="left", padx=6)
        ttk.Button(bar, text="Scan now", command=self._scan_now).pack(side="right")
        self.v_period = tk.StringVar(value="Last week")
        ttk.Combobox(bar, textvariable=self.v_period, values=list(SCAN_PERIODS), state="readonly", width=14).pack(
            side="right", padx=(0, 6)
        )
        ttk.Label(bar, text="Scan period:").pack(side="right", padx=(0, 4))
        help_text = (
            "Send correction: fills the HR 'Punch record amendment' form (you confirm the times first).\n"
            "Skip: no punch needed that day (company event, etc.); the day is never punched or listed again.\n"
            "Already handled: you dealt with it outside the site; same effect as Skip, only the note differs.\n"
            "The period set in Settings is checked when the program starts or you sign in. Pick a longer period\n"
            "and press Scan now to list older days. Days you fix on the site disappear by themselves.\n"
            "Skipped days can be restored in Settings."
        )
        ttk.Label(frame, text=help_text, foreground="#555", justify="left", wraplength=640).pack(anchor="w", pady=(8, 0))

    def _build_leave(self):
        frame = ttk.Frame(self.tabs, padding=8)
        self.tabs.add(frame, text="Leave")
        top = ttk.Frame(frame)
        top.pack(fill="x")
        today = date.today()
        self.l_from = tk.StringVar(value=(today - timedelta(days=90)).isoformat())
        self.l_to = tk.StringVar(value=today.isoformat())
        ttk.Label(top, text="From").pack(side="left")
        ttk.Entry(top, textvariable=self.l_from, width=11).pack(side="left", padx=(4, 10))
        ttk.Label(top, text="To").pack(side="left")
        ttk.Entry(top, textvariable=self.l_to, width=11).pack(side="left", padx=(4, 10))
        ttk.Button(top, text="Search", command=self._leave_search).pack(side="left")
        quick = ttk.Frame(frame)
        quick.pack(fill="x", pady=(6, 6))
        ttk.Label(quick, text="Quick:").pack(side="left")
        for text, kind in (("This month", "month"), ("Last 3 months", "3m"), ("This year", "year"), ("Last year", "lastyear")):
            ttk.Button(quick, text=text, command=lambda k=kind: self._leave_quick(k)).pack(side="left", padx=(6, 0))
        self.v_leave = tk.StringVar(value="Dates use YYYY-MM-DD.")
        ttk.Label(frame, textvariable=self.v_leave).pack(anchor="w", pady=(0, 4))
        cols = ("type", "period", "length", "reason")
        self.leave_tree = ttk.Treeview(frame, columns=cols, show="headings", height=12)
        for col, head, width in (("type", "Leave type", 160), ("period", "Period", 270), ("length", "Length", 90), ("reason", "Reason / remarks", 160)):
            self.leave_tree.heading(col, text=head)
            self.leave_tree.column(col, width=width, anchor="w")
        scroll = ttk.Scrollbar(frame, command=self.leave_tree.yview)
        self.leave_tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.leave_tree.pack(fill="both", expand=True)

    def _leave_quick(self, kind: str):
        today = date.today()
        if kind == "month":
            start, end = today.replace(day=1), today
        elif kind == "3m":
            start, end = today - timedelta(days=90), today
        elif kind == "year":
            start, end = date(today.year, 1, 1), today
        else:
            start, end = date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
        self.l_from.set(start.isoformat())
        self.l_to.set(end.isoformat())
        self._leave_search()

    def _leave_search(self):
        try:
            start, end = date.fromisoformat(self.l_from.get().strip()), date.fromisoformat(self.l_to.get().strip())
        except ValueError:
            messagebox.showerror("Leave", "Use dates like 2026-01-31.", parent=self)
            return
        if end < start:
            messagebox.showerror("Leave", "'To' is before 'From'.", parent=self)
            return
        if not self.app.engine.client:
            self.v_leave.set("Sign in first.")
            return
        self.v_leave.set("Loading...")

        def work():
            try:
                items = self.app.engine.leave_records(start, end)
                self.app.post(self._leave_show, items, start, end)
            except HRError as exc:
                self.app.post(self.v_leave.set, f"Could not load: {exc}")

        threading.Thread(target=work, daemon=True).start()

    def _leave_show(self, items, start: date, end: date):
        self.leave_tree.delete(*self.leave_tree.get_children())
        for it in items:
            note = " / ".join(x for x in (it.reason, it.remarks) if x)
            self.leave_tree.insert("", "end", values=(it.leave_type, it.period, it.length, note))
        self.v_leave.set(f"{len(items)} record(s) from {start} to {end}." if items else f"No leave from {start} to {end}.")

    def _build_log(self):
        frame = ttk.Frame(self.tabs, padding=8)
        self.tabs.add(frame, text="Log")
        self.log_text = tk.Text(frame, wrap="none", height=10, state="disabled", font=("Consolas", 9))
        scroll = ttk.Scrollbar(frame, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log_text.pack(fill="both", expand=True)

    def _build_settings(self):
        frame = ttk.Frame(self.tabs, padding=10)
        self.tabs.add(frame, text="Settings")
        self._settings_loaded_for = None
        self.s_in, self.s_out = tk.StringVar(), tk.StringVar()
        self.s_notify = tk.BooleanVar()
        self.s_late = tk.BooleanVar()
        self.s_partial = tk.BooleanVar()
        self.s_pending = tk.BooleanVar()
        self.s_scan = tk.StringVar()
        self.s_auto = tk.BooleanVar(value=autostart.enabled())

        # 1. when to punch
        box = ttk.LabelFrame(frame, text="Punch schedule", padding=10)
        box.pack(fill="x", pady=(0, 8))
        ttk.Label(box, text="Punch in at").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Entry(box, textvariable=self.s_in, width=8).grid(row=0, column=1, sticky="w", padx=8)
        ttk.Label(box, text="Punch out at").grid(row=0, column=2, sticky="w", padx=(20, 0))
        ttk.Entry(box, textvariable=self.s_out, width=8).grid(row=0, column=3, sticky="w", padx=8)
        ttk.Button(box, text="Save schedule", command=self._save_schedule).grid(row=0, column=4, padx=(20, 0))
        ttk.Label(box, text="24-hour format, for example 09:00 and 18:00. The site only accepts punches from 09:00 to 18:00.",
                  foreground="#555").grid(row=1, column=0, columnspan=5, sticky="w", pady=(4, 0))
        ttk.Checkbutton(box, text="If the program starts after the punch-in time, still punch in "
                                  "(off: the day is listed under Missed days instead)",
                        variable=self.s_late, command=self._toggle_late).grid(row=2, column=0, columnspan=5, sticky="w", pady=(6, 0))

        # 1b. what the Missed days list shows
        box = ttk.LabelFrame(frame, text="Missed days list", padding=10)
        box.pack(fill="x", pady=(0, 8))
        row = ttk.Frame(box)
        row.pack(fill="x")
        ttk.Label(row, text="Check at start-up and sign-in:").pack(side="left")
        combo = ttk.Combobox(row, textvariable=self.s_scan, values=list(AUTO_SCAN_CHOICES), state="readonly", width=16)
        combo.pack(side="left", padx=8)
        combo.bind("<<ComboboxSelected>>", lambda _e: self._save_scan_days())
        ttk.Label(row, text="(also the period the Scan now box starts with)", foreground="#555").pack(side="left")
        ttk.Checkbutton(box, text="Also show days whose correction is waiting for approval (marked 'Pending')",
                        variable=self.s_pending, command=self._toggle_pending).pack(anchor="w", pady=(6, 0))
        ttk.Checkbutton(box, text="Also list days where only one punch (in or out) is missing "
                                  "(on by default; off: only days with no punch at all)",
                        variable=self.s_partial, command=self._toggle_partial).pack(anchor="w", pady=(2, 0))

        # 2. notifications and startup (applied at once)
        box = ttk.LabelFrame(frame, text="Notifications and startup", padding=10)
        box.pack(fill="x", pady=(0, 8))
        ttk.Checkbutton(box, text="Show a notification for problems and new missed days",
                        variable=self.s_notify, command=self._toggle_notify).pack(anchor="w")
        if autostart.supported():
            ttk.Checkbutton(box, text="Start with Windows (hidden in the tray)",
                            variable=self.s_auto, command=self._toggle_autostart).pack(anchor="w", pady=(4, 0))

        # 3. skipped days
        box = ttk.LabelFrame(frame, text="Skipped days (no punch, not listed as missed)", padding=10)
        box.pack(fill="both", expand=True)
        self.skip_tree = ttk.Treeview(box, columns=("day", "note"), show="headings", selectmode="extended", height=4)
        self.skip_tree.heading("day", text="Date")
        self.skip_tree.heading("note", text="Note")
        self.skip_tree.column("day", width=110, anchor="w")
        self.skip_tree.column("note", width=300, anchor="w")
        self.skip_tree.pack(side="left", fill="both", expand=True)
        ttk.Button(box, text="Restore selected", command=self._restore_skipped).pack(side="left", padx=(10, 0), anchor="n")

    # ----- actions
    def _selected_days(self) -> List[date]:
        return [date.fromisoformat(i) for i in self.tree.selection()]

    def _scan_now(self):
        days = SCAN_PERIODS[self.v_period.get()]()
        self.app.rescan(days)

    def _decide(self, kind: str, note: str = ""):
        days = self._selected_days()
        if not days:
            messagebox.showinfo("Missed days", "Select one or more days first.", parent=self)
            return
        self.app.engine.skip_days(days, note)

    def _send(self):
        days = set(self._selected_days())
        chosen = [m for m in self.app.engine.missed if m.day in days]
        items = [m for m in chosen if not m.pending]
        if not items:
            msg = ("Those days already have a correction waiting for approval." if chosen
                   else "Select one or more days first.")
            messagebox.showinfo("Missed days", msg, parent=self)
            return
        CorrectionDialog(self.app, items, self.app.send_corrections)

    def _need_user(self):
        st = self.app.engine.state
        if not st:
            messagebox.showinfo("Settings", "Sign in first.", parent=self)
        return st

    def _save_schedule(self):
        st = self._need_user()
        if not st:
            return
        for value in (self.s_in.get(), self.s_out.get()):
            if not valid_time(value):
                messagebox.showerror("Settings", "Times must look like 09:00", parent=self)
                return
        if self.s_in.get().strip().zfill(5) >= self.s_out.get().strip().zfill(5):
            messagebox.showerror("Settings", "Punch in must be earlier than punch out.", parent=self)
            return
        st.set("punch_in", self.s_in.get().strip().zfill(5))
        st.set("punch_out", self.s_out.get().strip().zfill(5))
        self.app.rescan()
        messagebox.showinfo("Settings", "Schedule saved.", parent=self)

    def _toggle_late(self):
        st = self.app.engine.state
        if st:
            st.set("late_in", bool(self.s_late.get()))
            self.app.rescan()
        else:
            self.s_late.set(False)

    def _save_scan_days(self):
        st = self.app.engine.state
        days = AUTO_SCAN_CHOICES.get(self.s_scan.get())
        if st and days:
            st.set("scan_days", days)
            self.v_period.set(self.s_scan.get())
            self.app.rescan(days)

    def _toggle_pending(self):
        st = self.app.engine.state
        if st:
            st.set("show_pending", bool(self.s_pending.get()))
            self.app.rescan()
        else:
            self.s_pending.set(False)

    def _toggle_partial(self):
        st = self.app.engine.state
        if st:
            st.set("list_partial", bool(self.s_partial.get()))
            self.app.rescan()
        else:
            self.s_partial.set(False)

    def _toggle_notify(self):
        st = self.app.engine.state
        if st:
            st.set("notify", bool(self.s_notify.get()))
        else:
            self.s_notify.set(False)

    def _toggle_autostart(self):
        try:
            autostart.set_enabled(bool(self.s_auto.get()))
        except OSError as exc:
            self.s_auto.set(autostart.enabled())
            messagebox.showerror("Settings", f"Could not change the startup setting: {exc}", parent=self)

    def _restore_skipped(self):
        days = [date.fromisoformat(i) for i in self.skip_tree.selection()]
        if not days:
            messagebox.showinfo("Settings", "Select one or more skipped days first.", parent=self)
            return
        self.app.engine.unskip_days(days)

    # ----- refresh
    def refresh(self):
        eng = self.app.engine
        st = eng.state
        self.v_user.set(eng.username or "(nobody signed in)")
        self.v_state.set(eng.status["text"])
        self.v_next.set(eng.status["next"] or "-")
        self.v_last.set(eng.status["last"] or "-")
        signed = bool(eng.client and st)
        for b in (self.b_in, self.b_out, self.b_skip, self.b_pause):
            b.state(["!disabled"] if signed or b is self.b_pause and st else ["disabled"])
        self.b_pause.configure(text="Resume" if st and st.get("paused") else "Pause")

        # missed days
        current = set(self.tree.get_children())
        wanted = {m.day.isoformat(): m for m in eng.missed}
        self.tree.tag_configure("pending", foreground="#888")
        for iid in current & set(wanted):  # a day may change from "to do" to "pending" between scans
            m = wanted[iid]
            self.tree.item(iid, values=(iid, f"{m.day:%a}", m.what, m.note), tags=("pending",) if m.pending else ())
        if current != set(wanted):
            for iid in current - set(wanted):
                self.tree.delete(iid)
            for iid in sorted(set(wanted) - current):
                m = wanted[iid]
                self.tree.insert("", "end", iid=iid, values=(iid, f"{m.day:%a}", m.what, m.note),
                                 tags=("pending",) if m.pending else ())
            ordered = sorted(self.tree.get_children())
            for index, iid in enumerate(ordered):
                self.tree.move(iid, "", index)
        n = len([m for m in eng.missed if not m.pending])
        waiting = len(eng.missed) - n
        span = f" ({eng.scan_range[0]} to {eng.scan_range[1]})" if eng.scan_range else ""
        self.v_missed_hint.set(
            (f"{n} day{'s' if n != 1 else ''} to review{span}. Pick what to do with each." if n
             else f"Nothing to review{span}.")
            + (f" {waiting} more waiting for approval." if waiting else "")
        )

        # settings (load once per user)
        if st and self._settings_loaded_for != st.username:
            self._settings_loaded_for = st.username
            self.s_in.set(st.get("punch_in"))
            self.s_out.set(st.get("punch_out"))
            self.s_notify.set(bool(st.get("notify")))
            self.s_late.set(bool(st.get("late_in")))
            self.s_partial.set(bool(st.get("list_partial")))
            self.s_pending.set(bool(st.get("show_pending")))
            days = int(st.get("scan_days") or 7)
            label = next((k for k, v in AUTO_SCAN_CHOICES.items() if v == days), "Last week")
            self.s_scan.set(label)
            self.v_period.set(label)

        # skipped days list
        skipped = dict(eng.skipped_days())
        if set(self.skip_tree.get_children()) != set(skipped):
            self.skip_tree.delete(*self.skip_tree.get_children())
            for day in sorted(skipped):
                self.skip_tree.insert("", "end", iid=day, values=(day, skipped[day]))

        # leave tab: load once per user the first time it is shown
        if self._current_tab() == "Leave" and eng.client and st and self._leave_loaded_for != st.username:
            self._leave_loaded_for = st.username
            self._leave_search()

        # log (only when its tab is shown)
        if self._current_tab() == "Log":
            text = st.tail(300) if st else ""
            self.log_text.configure(state="normal")
            self.log_text.delete("1.0", "end")
            self.log_text.insert("end", text)
            self.log_text.see("end")
            self.log_text.configure(state="disabled")


# =========================================================================== application
class App:
    def __init__(self, background: bool):
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("HR Auto Punch")
        self._queue: "queue.Queue" = queue.Queue()
        self._dirty = False
        self.window: Optional[StatusWindow] = None
        self.accounts = Accounts()
        self.engine = Engine(self.accounts, self._notify, self._changed)
        self.tray = None
        self._last_icon = None
        self._start_hidden = background

    # ----- thread hop: everything that touches tkinter runs on the main thread
    def post(self, fn: Callable, *args) -> None:
        self._queue.put((fn, args))

    def _poll(self) -> None:
        try:
            while True:
                fn, args = self._queue.get_nowait()
                try:
                    fn(*args)
                except tk.TclError:
                    pass
        except queue.Empty:
            pass
        if self._dirty:
            self._dirty = False
            self.refresh()
        self.root.after(250, self._poll)

    def _changed(self) -> None:  # called from the engine thread
        self._dirty = True

    def _notify(self, title: str, message: str) -> None:  # called from the engine thread
        if self.tray is not None:
            try:
                self.tray.notify(message, title)
                return
            except Exception:
                pass
        self.post(self.show_window)

    # ----- tray
    def _build_tray(self) -> None:
        if pystray is None:
            return
        item = pystray.MenuItem
        menu = pystray.Menu(
            item("Open status", lambda i, it: self.post(self.show_window), default=True),
            pystray.Menu.SEPARATOR,
            item("Punch in now", lambda i, it: self.post(self.punch_now, "in")),
            item("Punch out now", lambda i, it: self.post(self.punch_now, "out")),
            item("Skip today", lambda i, it: self.post(self.skip_today)),
            item(
                lambda it: "Resume" if self._paused() else "Pause",
                lambda i, it: self.post(self.toggle_pause),
            ),
            pystray.Menu.SEPARATOR,
            item("Switch user...", lambda i, it: self.post(self.switch_user)),
            item(
                "Start with Windows",
                lambda i, it: self.post(self.toggle_autostart),
                checked=lambda it: autostart.enabled(),
                visible=autostart.supported(),
            ),
            item("Exit", lambda i, it: self.post(self.quit)),
        )
        self.tray = pystray.Icon("HRAutoPunch", make_icon("idle", False), "HR Auto Punch", menu)
        self.tray.run_detached()

    def _paused(self) -> bool:
        st = self.engine.state
        return bool(st and st.get("paused"))

    def _update_tray(self) -> None:
        if self.tray is None:
            return
        eng = self.engine
        level = eng.status["level"]
        badge = bool(eng.missed)
        key = (level, badge)
        if key != self._last_icon:
            self._last_icon = key
            self.tray.icon = make_icon(level, badge)
        lines = [f"HR Auto Punch - {eng.username or 'signed out'}", eng.status["text"]]
        if eng.status["next"]:
            lines.append(eng.status["next"])
        if eng.missed:
            lines.append(f"{len(eng.missed)} day(s) to review")
        self.tray.title = "\n".join(lines)[:127]

    # ----- windows
    def refresh(self) -> None:
        self._update_tray()
        if self.window is not None:
            try:
                self.window.refresh()
            except tk.TclError:
                self.window = None

    def show_window(self) -> None:
        if self.window is None or not self.window.winfo_exists():
            self.window = StatusWindow(self)
        self.window.deiconify()
        self.window.lift()
        self.window.focus_force()

    def hide_window(self) -> None:
        if self.window is not None:
            if self.tray is not None:
                self.window.withdraw()
            else:
                self.window.iconify()  # no tray library: keep the window reachable in the taskbar

    # ----- user actions
    def switch_user(self) -> None:
        if self.engine.client or self.engine.state:
            self.engine.sign_out(forget_password=False)
        LoginDialog(self)

    def sign_out(self) -> None:
        if messagebox.askyesno("Sign out", "Sign out and forget the saved password for this user?", parent=self.window):
            self.engine.sign_out(forget_password=True)
            self.refresh()

    def toggle_pause(self) -> None:
        self.engine.set_paused(not self._paused())

    def skip_today(self) -> None:
        if self.engine.state:
            self.engine.skip_today()
            self._tray_message("Today will not be punched.")

    def toggle_autostart(self) -> None:
        try:
            autostart.set_enabled(not autostart.enabled())
        except OSError as exc:
            messagebox.showerror("Start with Windows", str(exc))

    def rescan(self, days: Optional[int] = None) -> None:
        """Manual scan. Without a period it repeats the last one."""
        window = days or self.engine.scan_days
        threading.Thread(target=lambda: self.engine.scan(window, automatic=False), daemon=True).start()

    def punch_now(self, kind: str) -> None:
        if not self.engine.client:
            self.switch_user()
            return

        def work():
            try:
                msg = self.engine.punch_now(kind)
            except HRError as exc:
                msg = f"Failed: {exc}"
            self.post(self._tray_message, msg)
            self.post(self._info_if_window, "Punch", msg)

        threading.Thread(target=work, daemon=True).start()

    def send_corrections(self, items: list) -> None:
        def work():
            results = self.engine.submit_corrections(items)
            self.post(self._corrections_done, results)

        threading.Thread(target=work, daemon=True).start()

    def _corrections_done(self, results) -> None:
        lines = [f"{d}: {'OK' if ok else 'FAILED'} - {msg}" for d, ok, msg in results]
        failed = [d for d, ok, _ in results if not ok]
        parent = self.window if self.window is not None else None
        messagebox.showinfo("Correction forms", "\n".join(lines) or "Nothing sent.", parent=parent)
        if failed and messagebox.askyesno(
            "Open in browser", "Open the first failed day's form in your browser to finish it by hand?", parent=parent
        ):
            webbrowser.open(BASE + HRClient.correction_url(failed[0]))

    def _tray_message(self, text: str) -> None:
        if self.tray is not None:
            try:
                self.tray.notify(text, "HR Auto Punch")
            except Exception:
                pass

    def _info_if_window(self, title: str, text: str) -> None:
        if self.window is not None and self.window.winfo_viewable():
            messagebox.showinfo(title, text, parent=self.window)

    # ----- run / quit
    def quit(self) -> None:
        self.engine.stop()
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:
                pass
        self.root.quit()

    def run(self) -> None:
        self._build_tray()
        self.engine.start()
        started = self.engine.auto_sign_in()
        self.root.after(250, self._poll)
        if not started:
            # first launch or no remembered password: show the window and ask for the sign-in
            self.root.after(300, self.show_window)
            self.root.after(400, lambda: LoginDialog(self))
        elif not self._start_hidden or pystray is None:
            self.root.after(300, self.show_window)
        self.root.mainloop()
        try:
            self.root.destroy()
        except tk.TclError:
            pass
