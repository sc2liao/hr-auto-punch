# AGENTS.md - guide for AI models working on this repo

Read this first. It tells you what the project is, how to set up the environment, how to run and build it,
and what you can and cannot verify from where you are running.

## 1. What this is

HR Auto Punch: a portable **Windows** tray program (Python + tkinter + pystray) for the Cohu FemasHR
attendance site `https://femascloud.com/cohu`. It punches in/out on workdays and helps send "Punch record
amendment" forms for missed days. Owner: Denny (Cohu software developer). Keep the project small: no big
test suite or framework unless asked.

## 2. Layout

| Path | Role |
|---|---|
| `main.py` | Entry point. `--background` starts hidden in the tray. Writes `data/crash.log` on a crash. |
| `autopunch/hrclient.py` | All HTTP to the site, stdlib only (`urllib`, `html.parser`, `re`). Login, punch, attendance table, pending forms, calendar, correction form. |
| `autopunch/engine.py` | Background thread: schedule, "already punched" check, missed-day scan, user decisions. No tkinter. |
| `autopunch/store.py` | `Accounts` (users.json) and `UserState` (per-user state.json + log.txt). |
| `autopunch/secure.py` | Windows DPAPI via `ctypes` for remembered passwords. Windows only. |
| `autopunch/autostart.py` | "Start with Windows" via the HKCU Run registry key. Windows only (guarded import). |
| `autopunch/single.py` | Single instance via a localhost socket (port 47653). |
| `autopunch/paths.py` | `data/` lives next to the program (or next to the .exe when frozen). |
| `autopunch/ui.py` | tkinter windows + pystray tray icon. All tkinter calls run on the main thread via `App.post()`. |
| `run.bat`, `build.bat` | Windows helpers (CRLF line endings, keep them CRLF). |
| `find_python.bat` | Called by both: finds a working Python 3.9+ with tkinter (py launcher, PATH, standard install folders; rejects the Microsoft Store placeholder) and sets `PYEXE`. |
| `ci/build.yml` | GitHub Actions workflow. Belongs in `.github/workflows/` (that folder is write-protected for remote tools, so it sits in `ci/`). |

Data written at runtime goes to `data/` (git-ignored: accounts, DPAPI-encrypted passwords, logs).

## 3. Environment setup (Windows, the real target)

Requirements: Windows 10/11, **Python 3.9 or newer** from python.org (the installer's "tcl/tk and IDLE"
option must stay ticked, because `tkinter` comes with it), packages from `requirements.txt`
(`pystray`, `Pillow`). The HTTP code needs nothing else.

```bat
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

`run.bat` does exactly this on first run and then starts `pythonw.exe main.py`.

Gotcha: right after installing Python, a double-clicked `.bat` may not see it until the user signs out and in
(Explorer keeps the old PATH). `find_python.bat` also searches `%LOCALAPPDATA%\Programs\Python\Python3*`
to cover that. `winget install -e --id Python.Python.3.12 --scope user` is the no-admin install.

Check the install:

```bat
py -3 --version
py -3 -c "import tkinter, sys; print('tk ok', sys.version)"
.venv\Scripts\python.exe -c "import pystray, PIL; print('tray libs ok')"
```

## 4. Run, build, package

- Run from source: `run.bat`, or `.venv\Scripts\python.exe main.py` (console visible, good for debugging).
- Portable build: `build.bat`. It creates `.venv`, installs `requirements.txt` + `pyinstaller`, runs
  `pyinstaller --noconfirm --clean --windowed --name HRAutoPunch --hidden-import pystray._win32 main.py`
  and zips `dist\HRAutoPunch` to `dist\HRAutoPunch-portable.zip`. Use `--onedir` (the default above), not
  `--onefile`: it starts faster and the program must find its `data/` folder next to the exe.
- A Windows `.exe` cannot be built on Linux or macOS. Only build on Windows (or the GitHub Actions workflow).

## 5. What you can check without Windows

On Linux/CI (no tkinter, no Windows APIs):

```bash
python3 -m py_compile main.py autopunch/*.py        # syntax of everything, including ui.py
```

`hrclient.py`, `engine.py`, `store.py`, `paths.py` import and run anywhere. Test the logic with a fake client
(a small class with `attendance()`, `pending_amendments()`, `is_workday()`, `punch()`), as done when the
project was written: missed-day scan, skip rules, no double punch, one notification per new set of missed days.
`ui.py`, `secure.py`, `autostart.py`, `single.py` and the packaging need a real Windows desktop to test.

## 6. Facts about the HR site (verified by reading the pages, Nov 2026)

- Sessions expire quickly. The client always keeps the credentials in memory and logs in again on demand.
- Login: `POST /cohu/Accounts/login` with `data[Account][username]`, `data[Account][passwd]`, `data[remember]=0`.
  A response that still contains `data[Account][passwd]` or whose URL contains `accounts/login` means failure.
- Punch: `POST /cohu/Users/clock_listing` (send `X-Requested-With: XMLHttpRequest`) with
  `_method=POST`, `data[ClockRecord][user_id]`, `data[AttRecord][user_id]`, `data[ClockRecord][shift_id]`,
  `data[ClockRecord][period]`, `data[ClockRecord][clock_type]` (`S` = in, `E` = out), empty latitude/longitude.
  shift/period/type come from `input.clock_enabled[data-shift|data-period|data-type]` on `/cohu/Users/main`.
  No location check was seen. The site only accepts punches between 09:00 and 18:00.
- Attendance table: `GET /cohu/AttRecords/personal`, table `#data_list` (about two months by default; a longer range
  is a search form posting to `/cohu/att_records` with `data[AttRecord][started|ended][year|month|day]`, **unverified live**). The first cell has
  `title="YYYY-MM-DD"`. Cells: 0 date, 1 shift, 2 status, 3 punch-in, 4 punch-out, 5 leave/trip/correction text,
  6 overtime, 7 irregular text. Weekends still show shift "正常班", so workdays come from the calendar.
  A pending correction shows `Attendance Correction(09:00,18:00)-Apply` in cell 5.
- Pending forms: `GET /cohu/WfInstances/form_trail`; punch amendments show `申覆日期:YYYY-MM-DD(...)`
  and status `Pending`.
  **The scan does not use this list.** It once hid unrelated days (a new correction showed up as another date, so
  two missed days vanished after one was sent). A pending correction is read from the day's own attendance row
  instead: `Attendance Correction(09:00,18:00) -Applying`; `DayRecord.correction_sides()` reads which times it covers,
  so a pending punch-in correction does not hide a missing punch-out. While a correction is pending the site blanks the
  On/Off cells (`Attendance Correction(09:00,No)`: `No` = that side has no correction), so `state.done` (punches this program
  made and confirmed) is used as well. Settings (per user, `state.json`): `scan_days` (automatic scan, default 7),
  `show_pending` (list pending days, marked `Pending`), `list_partial` (days with only one punch missing; default on),
  `late_in` (punch in even when started late).
- Attendance table paging: 20 days per page, newest first; older pages are `GET /cohu/AttRecords/personal_listing/page:N`
  (ajax; `共N頁` gives N). `HRClient.attendance(start, end)` walks them, with the date search as a fallback. **Paging unverified live.**
- Leave records: `GET /cohu/LeaveRecords/personal` holds a search form posting to `/cohu/leave_records` with
  `data[LeaveRecord][start_date|end_date][year|month|day]` (month/day zero-padded) and `utp_*` checkboxes (leave types).
  Result columns: Department, Employee Number, Name, Leave Type, Deputy, Duration, days, Evidence, Reason, Remarks.
  `HRClient.leave_records()` ticks every `utp_*` box; **this live search was not verified against the site when written**.
- Calendar: `GET /cohu/Users/calendar_listing/YYYY-MM-15` returns a month; day links are
  `.../calendar_listing/YYYY-MM-DD` with a label (e.g. 休息日, 例假日, holiday names) for non-workdays.
- Correction form: `GET /cohu/LeaveRecords/form_attapply_apply/wfProcessId:14/start_date:D/end_date:D/from:AttRecords.personal`.
  Form fields: `data[AttapplyRecord][reason]` (preset text `忘刷卡`), `[date]`, `[user_id]`,
  `[clockA_1][hour]` (zero-padded, `09`) / `[clockA_1][min]` (no padding, `0`), `[clockB_1]...` for punch-out.
  The form button is `data[preview]=Preview`; a final confirm page follows.
  **The final confirm step has never been exercised.** `submit_correction()` finds that button generically and
  `engine.submit_corrections()` verifies the result in `form_trail`. Treat it as unverified.

Debugging page-layout problems: when a form cannot be found, `HRClient._not_found()` saves the fetched page to
`data/debug/<name>.html` (git-ignored) and lists the forms it saw in the error text. Ask the owner for that file or read it
from their PC. `parse_forms()` cuts each `<form>` out and parses it alone because `html.parser` can stop early on odd markup;
`find_form()` finds forms by field name rather than by action text.

## 7. Rules when changing things

- **Never punch or submit a form against the real site while testing** unless the owner explicitly says so.
  It changes real HR records. Read-only GETs are fine, but you need a signed-in session, and you must never
  type the owner's password.
- Do not commit anything from `data/`, passwords, or session cookies.
- Keep notifications quiet: success is silent; notify once per distinct problem (see `engine._notify_missed_once`
  and the `fail_notified` marker).
- Anything that touches tkinter from a background thread must go through `App.post()`.
- Keep `hrclient.py` dependency-free (stdlib only) so the exe stays small.
- Keep `.bat` files CRLF. Do not try to delete files in the owner's connected folder; if git leaves `.lock`
  files, rename them (`mv .git/HEAD.lock .git/stale-HEAD-lock`).
- Commit with a clear message. Version is in `autopunch/__init__.py`; tag releases `vX.Y.Z`.

## 8. Known gaps

- UI/tray code is written but was not run on Windows when this file was written.
- Correction final-confirm step unverified (see section 6).
- Calendar parsing falls back to Monday-Friday if the page layout is not recognised.
- The PC clock is assumed to be Taiwan time.
