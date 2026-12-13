# HR Auto Punch

A small portable Windows tray program for the Cohu FemasHR punch system
(`https://femascloud.com/cohu`). It punches in and out for you on workdays and helps you
send the "Punch record amendment" form for days you missed.

## What it does

- **Auto punch** at 09:00 and 18:00 on workdays while the program is running. Each punch is tried for 5 minutes
  after its time and never later: if the PC starts late, nothing is punched and the day shows up under
  Missed days, where you can send a correction with the 09:00 / 18:00 times. (Punch in now stays available by hand; Settings has a switch to punch in late instead.)
- **Before every punch it reads your attendance record.** If you already punched from your phone or
  another PC, or the day has leave or a business trip, it skips.
- **Workdays** come from the site's own calendar (rest days, public holidays, make-up days). Saturday and
  Sunday are never punched unless the site marks a make-up workday. If the calendar cannot be read, it
  falls back to Monday-Friday.
- **Missed days:** when the program starts or you sign in, it checks the last week (changeable in Settings) for workdays with no punch,
  no leave and no correction form (holidays and rest days are left out). To list older days, pick a longer period
  (up to this year) on the *Missed days* tab and press *Scan now*; that scan does not send a notification.
  The list is never saved: it is rebuilt from the HR site each time, so only your skip decisions are stored
  (about a year of them; punch markers only for one week).
  For each day you choose: *Send correction*, *Skip (no punch needed)*, or *Already handled*. Nothing is sent until you confirm the times.
- **Leave tab:** shows your leave records for any period (type dates or use the quick buttons), read from the
  site's *Leave records* page.
- **Settings** are split into sections: punch schedule, notifications and startup, and the list of
  skipped days (where *Skip* / *Already handled* can be undone with *Restore*).
- **Quiet:** a successful punch shows nothing. You get one notification when something needs you
  (sign-in failed, punching keeps failing, new missed days). The tray icon shows a red dot while days wait.
- **Several users:** sign in with your own HR account. *Switch user* changes who is active; each user has
  their own skipped days, settings and log. *Sign out* forgets that user's saved password.

## Tray behaviour

The program starts hidden in the tray (Windows may put the icon under the `^` arrow; drag it out to keep it
visible). Left-click opens the status window. Closing the window only hides it. Right-click for the menu:
Open status, Punch in/out now, Skip today, Pause/Resume, Switch user, Start with Windows, Exit.
Only **Exit** really closes the program.

## Run it

**From source** (needs Python 3.9+ from python.org): double-click `run.bat`.
First run installs two small libraries (`pystray`, `Pillow`) into a local `.venv`.

**Portable .exe:** double-click `build.bat`. It creates
`dist\HRAutoPunch\HRAutoPunch.exe` and `dist\HRAutoPunch-portable.zip`. Unzip the zip anywhere and run
`HRAutoPunch.exe`. If you put the project on GitHub, move `ci/build.yml` to `.github/workflows/build.yml`; it builds the same
zip (run it from the Actions tab, or push a tag such as `v0.1.0` to attach it to a release).

## Files and privacy

Everything is stored in a `data` folder next to the program:
`users.json` (names, and the password only if "Remember" is ticked), `users/<name>/state.json`, `log.txt`.
Saved passwords are encrypted with Windows DPAPI: only the same Windows account on the same PC can read them.
A copied folder will ask for the password again. Delete the `data` folder to reset everything.

## Notes and limits

- Times use the PC clock; it should be set to Taiwan time like the HR site.
- If the HR site changes its pages, punching or scanning can fail. The log (`Log` tab) says what happened,
  and failures notify you once instead of repeating.
- The correction form is sent in two steps (the site shows a preview first). If the program cannot finish
  it, it offers to open the form in your browser.
- Using an automatic punch tool may be covered by company attendance rules. Check with HR before relying on it,
  and use only times you really worked for corrections.
