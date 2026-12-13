"""Talks to the FemasHR site (https://femascloud.com/cohu) using only the standard library.

Everything here mirrors what the website's own pages do in the browser:
  * login            POST /Accounts/login
  * punch            POST /Users/clock_listing        (shift / period / type from the button)
  * attendance list  GET  /AttRecords/personal
  * pending forms    GET  /WfInstances/form_trail
  * correction form  GET/POST /LeaveRecords/form_attapply_apply/...  (preview, then send)
"""
import html
import http.cookiejar
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime
from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple

from . import paths

BASE = "https://femascloud.com/cohu"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) HRAutoPunch/0.1"
TIMEOUT = 60
LEAVE_PERIOD_RE = re.compile(r"\d{4}-\d{2}-\d{2}[^~]*~[^~]*\d{4}-\d{2}-\d{2}")


class HRError(Exception):
    pass


class LoginError(HRError):
    pass


class SessionExpired(HRError):
    pass


# --------------------------------------------------------------------------- html helpers
def _text(fragment: str) -> str:
    fragment = re.sub(r"<script[\s\S]*?</script>", " ", fragment, flags=re.I)
    fragment = re.sub(r"<style[\s\S]*?</style>", " ", fragment, flags=re.I)
    fragment = re.sub(r"<[^>]+>", " ", fragment)
    fragment = html.unescape(fragment).replace("\xa0", " ")
    return re.sub(r"\s+", " ", fragment).strip()


class _FormParser(HTMLParser):
    """Collects every <form> with its inputs, textareas and selects."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms: List[dict] = []
        self._form: Optional[dict] = None
        self._textarea: Optional[dict] = None
        self._select: Optional[dict] = None

    def handle_starttag(self, tag, attrs):
        a = {k: (v if v is not None else "") for k, v in attrs}
        if tag == "form":
            self._form = {
                "action": a.get("action", ""),
                "method": (a.get("method") or "get").lower(),
                "id": a.get("id", ""),
                "inputs": [],
            }
            self.forms.append(self._form)
            return
        if self._form is None:
            return
        if tag == "input":
            self._form["inputs"].append(
                {
                    "name": a.get("name"),
                    "type": (a.get("type") or "text").lower(),
                    "value": a.get("value", ""),
                    "checked": "checked" in a,
                }
            )
        elif tag == "textarea":
            self._textarea = {"name": a.get("name"), "type": "textarea", "value": "", "checked": False}
            self._form["inputs"].append(self._textarea)
        elif tag == "select":
            self._select = {
                "name": a.get("name"), "type": "select", "value": "", "checked": False,
                "_seen": False, "_first": None,
            }
            self._form["inputs"].append(self._select)
        elif tag == "option" and self._select is not None:
            value = a.get("value", "")
            if self._select["_first"] is None:
                self._select["_first"] = value
            if "selected" in a:
                self._select["value"] = value
                self._select["_seen"] = True

    def handle_data(self, data):
        if self._textarea is not None:
            self._textarea["value"] += data

    def handle_endtag(self, tag):
        if tag == "form":
            self._form = None
        elif tag == "textarea":
            self._textarea = None
        elif tag == "select":
            if self._select is not None and not self._select["_seen"]:
                self._select["value"] = self._select["_first"] or ""
            self._select = None


def parse_forms(page: str) -> List[dict]:
    """All forms on a page. Each <form> is cut out and parsed on its own, so odd markup elsewhere on the page
    (which can make html.parser stop early) cannot hide a form."""
    page = re.sub(r"<!--[\s\S]*?-->", "", page)
    page = re.sub(r"<script\b[\s\S]*?</script\s*>", "", page, flags=re.I)
    page = re.sub(r"<style\b[\s\S]*?</style\s*>", "", page, flags=re.I)
    forms: List[dict] = []
    for m in re.finditer(r"<form\b", page, re.I):
        start = m.start()
        close = re.search(r"</form\s*>", page[start:], re.I)
        nxt = re.search(r"<form\b", page[start + 5:], re.I)
        end = start + close.end() if close else len(page)
        if nxt and (not close or start + 5 + nxt.start() < start + close.start()):
            end = start + 5 + nxt.start()  # a form that is never closed ends where the next one begins
        parser = _FormParser()
        try:
            parser.feed(page[start:end])
            parser.close()
        except Exception:  # keep whatever was read before the problem
            pass
        forms.extend(parser.forms)
    return forms


def find_form(forms: List[dict], field_part: str, action_re: str = "") -> Optional[dict]:
    """The form that has a field whose name contains field_part (more reliable than the action text)."""
    for f in forms:
        if any(field_part in (i.get("name") or "") for i in f["inputs"]):
            return f
    if action_re:
        for f in forms:
            if re.search(action_re, f["action"], re.I):
                return f
    return None


def build_payload(form: dict, overrides: Dict[str, str], submit: Optional[Tuple[str, str]] = None):
    """Browser-like form encoding: honours checked boxes, repeated hidden+checkbox pairs, overrides."""
    pairs: List[Tuple[str, str]] = []
    done_override = set()
    for item in form["inputs"]:
        name = item.get("name")
        if not name or item["type"] in ("submit", "button", "image", "file", "reset"):
            continue
        if item["type"] in ("checkbox", "radio") and not item["checked"]:
            continue
        if name in overrides:
            if name not in done_override:
                pairs.append((name, overrides[name]))
                done_override.add(name)
            continue
        pairs.append((name, item["value"]))
    for name, value in overrides.items():
        if name not in done_override:
            pairs.append((name, value))
    if submit:
        pairs.append(submit)
    return pairs


# --------------------------------------------------------------------------- data classes
@dataclass
class DayRecord:
    day: date
    shift: str = ""
    clock_in: str = ""
    clock_out: str = ""
    leave_text: str = ""
    irregular: str = ""

    @property
    def pending_correction(self) -> bool:
        low = self.leave_text.lower()
        return "correction" in low and ("-apply" in low or "applying" in low)

    def correction_sides(self) -> Tuple[bool, bool]:
        """(punch-in covered, punch-out covered) by a correction waiting for approval, read from the row text
        'Attendance Correction(09:00,18:00) -Applying'. If the times cannot be read, both count as covered."""
        m = re.search(r"Correction\s*\(([^,)]*),([^)]*)\)", self.leave_text, flags=re.I)
        if not m:
            return True, True
        has_time = lambda t: bool(re.search(r"\d{1,2}:\d{2}", t))
        return has_time(m.group(1)), has_time(m.group(2))

    @property
    def has_leave(self) -> bool:
        rest = re.sub(r"Attendance Correction\s*\([^)]*\)(\s*-?\s*Appl\w*)?", "", self.leave_text, flags=re.I)
        return bool(rest.strip())


@dataclass
class LeaveItem:
    leave_type: str
    period: str  # e.g. "2026-09-21(Mon) 09:00 ~ 2026-09-23(Wed) 18:00"
    length: str  # e.g. "3.0Day0Hours"
    reason: str = ""
    remarks: str = ""

    @property
    def first_day(self) -> str:
        m = re.search(r"\d{4}-\d{2}-\d{2}", self.period)
        return m.group(0) if m else ""


@dataclass
class HomeInfo:
    user_id: str = ""
    buttons: List[dict] = field(default_factory=list)  # {"shift","period","type","label"}
    server_time: Optional[datetime] = None


# --------------------------------------------------------------------------- client
class HRClient:
    def __init__(self):
        self._jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._jar))
        self._opener.addheaders = [
            ("User-Agent", UA),
            ("Accept", "*/*"),
            ("Accept-Language", "en-US,en;q=0.8"),
            ("Referer", BASE + "/Users/main"),
        ]
        self._cred: Optional[Tuple[str, str]] = None
        self._calendar_cache: Dict[str, Optional[Dict[date, str]]] = {}

    # ----- low level
    def _request(self, path: str, data=None, ajax: bool = False) -> Tuple[str, str]:
        if path.startswith("http"):
            url = path
        elif path.startswith("/cohu/"):  # a link or form action taken from a page already has the /cohu prefix
            url = "https://femascloud.com" + path
        else:
            url = BASE + path
        body = urllib.parse.urlencode(data).encode("utf-8") if data is not None else None
        req = urllib.request.Request(url, data=body)
        if ajax:
            req.add_header("X-Requested-With", "XMLHttpRequest")
        if body is not None:
            req.add_header("Content-Type", "application/x-www-form-urlencoded; charset=UTF-8")
        attempts = 2 if data is None else 1  # reading a page twice is harmless; sending a form twice is not
        for attempt in range(attempts):
            try:
                with self._opener.open(req, timeout=TIMEOUT) as resp:
                    return resp.geturl(), resp.read().decode("utf-8", errors="replace")
            except urllib.error.HTTPError as exc:
                raise HRError(f"HTTP {exc.code} for {url}") from exc
            except (urllib.error.URLError, OSError) as exc:
                if attempt + 1 >= attempts:
                    raise HRError(f"Network error: {exc}") from exc
        raise HRError("Network error")

    @staticmethod
    def _not_found(what: str, label: str, body: str, forms: List[dict], hint: str = "") -> HRError:
        """Explain a missing form and save the page to data/debug so the layout can be checked."""
        saved = ""
        try:
            folder = os.path.join(paths.data_dir(), "debug")
            os.makedirs(folder, exist_ok=True)
            target = os.path.join(folder, f"{label}.html")
            with open(target, "w", encoding="utf-8") as fh:
                fh.write(body)
            saved = f" The page was saved to {target}"
        except OSError:
            pass
        seen = ", ".join(f"{f['action'] or '(no action)'} [{len(f['inputs'])} fields]" for f in forms) or "none"
        title = re.search(r"<title[^>]*>([\s\S]*?)</title>", body, re.I)
        info = f"page title '{_text(title.group(1))[:50] if title else ''}', {len(body)} characters"
        return HRError(f"The {what} was not found ({info}{', ' + hint if hint else ''}). Forms seen: {seen}.{saved}")

    @staticmethod
    def _is_login_page(url: str, body: str) -> bool:
        return "accounts/login" in url.lower() or "data[Account][passwd]" in body

    def _fetch(self, path: str, data=None, ajax: bool = False) -> str:
        """Fetch a page; if the session expired, log in again once and retry."""
        url, body = self._request(path, data, ajax)
        if self._is_login_page(url, body):
            if not self._cred:
                raise SessionExpired("Not signed in")
            self.login(*self._cred)
            url, body = self._request(path, data, ajax)
            if self._is_login_page(url, body):
                raise SessionExpired("Session expired and re-login failed")
        return body

    # ----- login
    def login(self, username: str, password: str) -> None:
        self._request("/accounts/login")  # collects the first cookie
        url, body = self._request(
            "/Accounts/login",
            [
                ("data[Account][username]", username),
                ("data[Account][passwd]", password),
                ("data[remember]", "0"),
            ],
        )
        if self._is_login_page(url, body):
            raise LoginError("Login failed: check the username and password")
        self._cred = (username, password)
        self._calendar_cache.clear()

    def logout(self) -> None:
        try:
            self._request("/accounts/logout")
        except HRError:
            pass
        self._cred = None
        self._jar.clear()

    # ----- home page / punch
    def home(self) -> HomeInfo:
        body = self._fetch("/Users/main")
        info = HomeInfo()
        m = re.search(r'name="data\[ClockRecord\]\[user_id\]"[^>]*value="(\d+)"', body)
        if m:
            info.user_id = m.group(1)
        for tag in re.findall(r"<input[^>]*clock_enabled[^>]*>", body):
            shift = re.search(r'data-shift="([^"]*)"', tag)
            period = re.search(r'data-period="([^"]*)"', tag)
            ctype = re.search(r'data-type="([^"]*)"', tag)
            label = re.search(r'value="([^"]*)"', tag)
            if shift and period and ctype:
                info.buttons.append(
                    {
                        "shift": shift.group(1),
                        "period": period.group(1),
                        "type": ctype.group(1),
                        "label": label.group(1) if label else "",
                    }
                )
        m = re.search(r"timeServer\s*=\s*moment\('([^']+)'\)", body)
        if m:
            try:
                info.server_time = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
            except ValueError:
                pass
        return info

    def punch(self, kind: str) -> str:
        """kind is 'in' or 'out'. Returns a short human message. Raises HRError if no button is available."""
        want = "S" if kind == "in" else "E"
        info = self.home()
        candidates = [b for b in info.buttons if b["type"] == want]
        if not candidates:
            raise HRError(f"The punch-{kind} button is not available right now")
        button = sorted(candidates, key=lambda b: b["period"])[0]
        self._fetch(
            "/Users/clock_listing",
            [
                ("_method", "POST"),
                ("data[ClockRecord][user_id]", info.user_id),
                ("data[AttRecord][user_id]", info.user_id),
                ("data[ClockRecord][shift_id]", button["shift"]),
                ("data[ClockRecord][period]", button["period"]),
                ("data[ClockRecord][clock_type]", button["type"]),
                ("data[ClockRecord][latitude]", ""),
                ("data[ClockRecord][longitude]", ""),
            ],
            ajax=True,
        )
        return f"Sent {button['label'] or 'punch ' + kind}"

    # ----- attendance
    @staticmethod
    def _parse_attendance(body: str) -> Dict[date, DayRecord]:
        """Rows are recognised by their dated first cell, wherever the table sits."""
        records: Dict[date, DayRecord] = {}
        for row in re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", body):
            m = re.search(r'<td[^>]*\btitle=["\']?(\d{4}-\d{2}-\d{2})', row)
            if not m:
                continue
            cells = [_text(c) for c in re.findall(r"<td[^>]*>([\s\S]*?)</td>", row)]
            if len(cells) < 8:
                continue
            day = datetime.strptime(m.group(1), "%Y-%m-%d").date()
            records[day] = DayRecord(
                day=day,
                shift=cells[1],
                clock_in=cells[3],
                clock_out=cells[4],
                leave_text=cells[5],
                irregular=cells[7],
            )
        return records

    def attendance(self, start: Optional[date] = None, end: Optional[date] = None) -> Dict[date, DayRecord]:
        """Attendance rows. The site shows 20 days per page (newest first). Without dates: page 1 only.
        With a start date: further pages (the page's own 'next page' list) are read until that day is covered;
        if that fails, the page's date search is used instead."""
        body = self._fetch("/AttRecords/personal")
        records = self._parse_attendance(body)
        if not records:
            dated = len(re.findall(r'title=["\']?\d{4}-\d{2}-\d{2}', body))
            raise self._not_found(
                "attendance table", "attendance_page", body, parse_forms(body),
                f"data_list {'present' if 'data_list' in body else 'missing'}, {dated} dated cells",
            )
        if not start or min(records) <= start:
            return records
        total = re.search(r"共\s*(\d+)\s*頁", body)
        last_page = min(int(total.group(1)) if total else 1, 30)
        try:
            page = 2
            while min(records) > start and page <= last_page:
                more = self._parse_attendance(self._fetch(f"/AttRecords/personal_listing/page:{page}", ajax=True))
                if not more:
                    break
                records.update(more)
                page += 1
            if min(records) <= start or page > last_page:
                return records
        except HRError:
            pass
        # fall back to the page's own date search
        all_forms = parse_forms(body)
        form = find_form(all_forms, "[AttRecord][started]", r"/att_records/?$")
        if form is None:
            return records  # best effort: what the pages gave
        overrides = {}
        for prefix, day in (("started", start), ("ended", end or date.today())):
            overrides[f"data[AttRecord][{prefix}][year]"] = str(day.year)
            overrides[f"data[AttRecord][{prefix}][month]"] = f"{day.month:02d}"
            overrides[f"data[AttRecord][{prefix}][day]"] = f"{day.day:02d}"
        found = self._parse_attendance(self._fetch(form["action"], build_payload(form, overrides)))
        records.update(found)
        return records

    def pending_amendments(self) -> Dict[date, str]:
        """Dates that already have a punch-amendment form waiting for approval."""
        body = self._fetch("/WfInstances/form_trail")
        result: Dict[date, str] = {}
        for row in re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", body):
            text = _text(row)
            # the amended day is labelled 申覆日期; fall back to the first "date(weekday)" in the row
            m = re.search(r"申覆日期\s*[:：]\s*(\d{4}-\d{2}-\d{2})(?:\(([^)]*)\))?", text) or re.search(
                r"(\d{4}-\d{2}-\d{2})\(([^)]*)\)", text
            )
            if m and "Pending" in text and "Punch record amendment" in text:
                result[datetime.strptime(m.group(1), "%Y-%m-%d").date()] = m.group(2) or ""
        return result

    # ----- leave records for a period
    def leave_records(self, start: date, end: date) -> List[LeaveItem]:
        """The same list as the site's 'Leave records' page, for any period."""
        page = self._fetch("/LeaveRecords/personal")
        all_forms = parse_forms(page)
        form = find_form(all_forms, "[LeaveRecord][start_date]", r"/leave_records/?$")
        if form is None:
            raise self._not_found("leave search form", "leave_page", page, all_forms)
        overrides = {}
        for prefix, day in (("start_date", start), ("end_date", end)):
            overrides[f"data[LeaveRecord][{prefix}][year]"] = str(day.year)
            overrides[f"data[LeaveRecord][{prefix}][month]"] = f"{day.month:02d}"
            overrides[f"data[LeaveRecord][{prefix}][day]"] = f"{day.day:02d}"
        for item in form["inputs"]:  # tick every leave type so nothing is filtered out
            name = item.get("name") or ""
            if item["type"] == "checkbox" and name.startswith("data[LeaveRecord][utp_"):
                overrides[name] = item["value"] or "1"
        body = self._fetch(form["action"], build_payload(form, overrides))
        items = self._parse_leave_table(body)
        if not items:  # keep the page so an odd layout can be checked (data/debug is git-ignored)
            try:
                folder = os.path.join(paths.data_dir(), "debug")
                os.makedirs(folder, exist_ok=True)
                with open(os.path.join(folder, "leave_result.html"), "w", encoding="utf-8") as fh:
                    fh.write(body)
            except OSError:
                pass
        return items

    @staticmethod
    def _parse_leave_table(body: str) -> List[LeaveItem]:
        """Rows of the leave list. Columns (checked live Nov 2026): Department, Employee Number, Name,
        Leave Type, From, To, days, Evidence, Reason, Remarks. Found by header text, not position."""
        items: List[LeaveItem] = []
        headers: List[str] = []
        date_re = re.compile(r"\d{4}-\d{2}-\d{2}")
        for row in re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", body):
            cells = [_text(c) for c in re.findall(r"<t[dh][^>]*>([\s\S]*?)</t[dh]>", row)]
            if any(c.startswith("Leave Type") for c in cells) and any(c.startswith("From") for c in cells):
                headers = cells
                continue
            if not headers or len(cells) != len(headers):
                continue

            def col(name):
                for i, h in enumerate(headers):
                    if h.startswith(name):
                        return i
                return -1

            def at(name):
                i = col(name)
                return cells[i] if 0 <= i < len(cells) else ""

            leave_type, start, end = at("Leave Type"), at("From"), at("To")
            # other tables on the page (quotas, pagers) must not be listed as leave
            if not leave_type or not date_re.search(start):
                continue
            items.append(
                LeaveItem(
                    leave_type=leave_type,
                    period=f"{start} ~ {end}",
                    length=at("days"),
                    reason=at("Reason"),
                    remarks=at("Remarks"),
                )
            )
        items.sort(key=lambda x: x.first_day, reverse=True)
        return items

    # ----- calendar (rest days / holidays)
    def special_days(self, year: int, month: int) -> Optional[Dict[date, str]]:
        """Days that are not normal workdays in that month (label from the site). None if unknown."""
        key = f"{year}-{month:02d}"
        if key in self._calendar_cache:
            return self._calendar_cache[key]
        body = self._fetch(f"/Users/calendar_listing/{key}-15", ajax=True)
        found: Dict[date, str] = {}
        seen = set()
        for d_str, inner in re.findall(
            r'<a\b[^>]*href="[^"]*calendar_listing/(\d{4}-\d{2}-\d{2})"[^>]*>([\s\S]*?)</a>', body
        ):
            if not d_str.startswith(key):
                continue
            label = _text(inner)
            seen.add(d_str)
            if label and not label.isdigit() and label.lower() != "today":
                found[datetime.strptime(d_str, "%Y-%m-%d").date()] = label
        if len(seen) < 20:
            self._calendar_cache[key] = None  # could not understand the page: Mon-Fri fallback
            return None
        self._calendar_cache[key] = found
        return found

    def is_workday(self, day: date) -> bool:
        if day.weekday() >= 5:
            label = None
            try:
                label = (self.special_days(day.year, day.month) or {}).get(day)
            except HRError:
                pass
            return bool(label and ("補班" in label or "上班" in label))
        try:
            special = self.special_days(day.year, day.month)
        except HRError:
            special = None
        if special and day in special:
            label = special[day]
            return "補班" in label or "上班" in label
        return True

    # ----- correction form
    @staticmethod
    def correction_url(day: date) -> str:
        d = day.isoformat()
        return f"/LeaveRecords/form_attapply_apply/wfProcessId:14/start_date:{d}/end_date:{d}/from:AttRecords.personal"

    def submit_correction(self, day: date, clock_in: Optional[str], clock_out: Optional[str], reason: str) -> str:
        """Fill and send the punch-record amendment form for one day.

        clock_in / clock_out are 'HH:MM' strings, or None to leave that side alone.
        The site shows a preview first; the final send is found on the preview page.
        Raises HRError when something unexpected happens (the caller then offers to open the form in a browser).
        """
        page = self._fetch(self.correction_url(day))
        all_forms = parse_forms(page)
        form = find_form(all_forms, "[AttapplyRecord][reason]", "form_attapply_apply")
        if form is None:
            raise self._not_found("correction form", "correction_page", page, all_forms)
        overrides = {
            "data[AttapplyRecord][reason]": reason,
            "data[AttapplyRecord][date]": day.isoformat(),
        }
        for prefix, value in (("clockA_1", clock_in), ("clockB_1", clock_out)):
            if value:
                hh, mm = value.split(":")
                overrides[f"data[AttapplyRecord][{prefix}][hour]"] = f"{int(hh):02d}"
                overrides[f"data[AttapplyRecord][{prefix}][min]"] = str(int(mm))
        action = form["action"] or self.correction_url(day)
        preview = self._fetch(
            action, build_payload(form, overrides, submit=("data[preview]", "Preview"))
        )
        # The preview page holds the final form. Pick its confirm button.
        skip = re.compile(r"back|cancel|return|modify|edit|preview|上一步|返回|取消|修改|預覽", re.I)
        for f in parse_forms(preview):
            for item in f["inputs"]:
                if item["type"] == "submit" and item.get("name") and not skip.search(
                    (item.get("value") or "") + " " + (item.get("name") or "")
                ):
                    self._fetch(
                        f["action"] or action,
                        build_payload(f, {}, submit=(item["name"], item["value"])),
                    )
                    return "Correction sent"
        raise HRError("Could not find the final send button on the preview page")
