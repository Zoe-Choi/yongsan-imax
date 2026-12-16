"""Watch CGV showtimes for free target seats and stop at the payment screen.

What to watch (cinema, movie, date, times, seats) comes from config.toml;
edit it directly or run configure.py.

Run in a visible Chrome window. The user logs in; this script never handles
credentials or payment details. Stop the background process with stop.py.
"""

import argparse
import random
import re
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

if sys.version_info < (3, 15):
    raise SystemExit(f"Python 3.15+ required (running {sys.version.split()[0]})")

from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    NoSuchElementException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait


ROOT = Path(__file__).parent
PROFILE = ROOT / "chrome-profile"
CONFIG_FILE = ROOT / "config.toml"
IS_WINDOWS = sys.platform == "win32"
KST = ZoneInfo("Asia/Seoul")
LAST_REPORT: dict[str, tuple[str, float]] = {}


class ConfigError(RuntimeError):
    """The configured cinema/movie/time cannot be found; retrying will not help."""


# ---------------------------------------------------------------- config

def parse_rows(spec: str) -> set[str]:
    """'F-J' -> {F,G,H,I,J}; 'F,G,K' -> {F,G,K}."""
    rows: set[str] = set()
    for part in spec.replace(" ", "").upper().split(","):
        if not part:
            continue
        if re.fullmatch(r"[A-Z]-[A-Z]", part):
            a, b = sorted((part[0], part[2]))
            rows.update(chr(c) for c in range(ord(a), ord(b) + 1))
        elif re.fullmatch(r"[A-Z]", part):
            rows.add(part)
        else:
            raise ValueError(f"seats.rows: cannot read {part!r} (use e.g. 'F-J' or 'F,G,H')")
    if not rows:
        raise ValueError("seats.rows is empty")
    return rows


def parse_numbers(spec: str) -> tuple[int, int]:
    m = re.fullmatch(r"\s*(\d+)\s*-\s*(\d+)\s*", str(spec))
    if not m:
        raise ValueError(f"seats.numbers: cannot read {spec!r} (use e.g. '16-29')")
    lo, hi = sorted((int(m.group(1)), int(m.group(2))))
    return lo, hi


@dataclass(frozen=True)
class Config:
    site_no: str
    cinema: str
    screen: str
    showtime_filter: str
    movie: str
    movie_format: str
    show_date: date
    times: list[str]
    rows: set[str]
    numbers: tuple[int, int]
    extra: tuple[tuple[frozenset[str], tuple[int, int]], ...]
    preferred_rows: list[str]
    center: float
    interval: tuple[float, float]

    @property
    def booking_url(self) -> str:
        return f"https://cgv.co.kr/cnm/movieBook/cinema?siteNo={self.site_no}"

    @property
    def page_texts(self) -> tuple[str, ...]:
        """Texts that must all be on the seat page for the right show."""
        title = f"{self.movie}({self.movie_format})" if self.movie_format else self.movie
        texts = [title, self.show_date.strftime("%Y.%m.%d"), self.cinema]
        if self.screen:
            texts.append(self.screen)
        return tuple(texts)


def load_config(path: Path = CONFIG_FILE) -> Config:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    cinema, movie, show, seats, timing = (
        raw.get(k, {}) for k in ("cinema", "movie", "show", "seats", "timing")
    )
    times = [str(t).strip() for t in show.get("times", [])]
    for t in times:
        if not re.fullmatch(r"\d{2}:\d{2}", t):
            raise ValueError(f"show.times: {t!r} must look like 13:10")
    if not times:
        raise ValueError("show.times is empty")
    numbers = parse_numbers(seats.get("numbers", "1-40"))
    center = str(seats.get("center", "")).strip()
    interval = (float(timing.get("interval_min", 0.5)), float(timing.get("interval_max", 1.2)))
    cfg = Config(
        site_no=str(cinema["site_no"]).strip(),
        cinema=str(cinema["name"]).strip(),
        screen=str(cinema.get("screen", "")).strip(),
        showtime_filter=str(cinema.get("showtime_filter", "")).strip(),
        movie=str(movie["title"]).strip(),
        movie_format=str(movie.get("format", "")).strip(),
        show_date=date.fromisoformat(str(show["date"]).strip()),
        times=sorted(dict.fromkeys(times)),
        rows=parse_rows(str(seats.get("rows", "A-Z"))),
        numbers=numbers,
        extra=tuple(
            (frozenset(parse_rows(str(z["rows"]))), parse_numbers(z["numbers"]))
            for z in seats.get("extra", [])
        ),
        preferred_rows=[str(r).strip().upper() for r in seats.get("preferred_rows", []) if str(r).strip()],
        center=float(center) if center else (numbers[0] + numbers[1]) / 2,
        interval=(min(interval), max(interval)),
    )
    if not cfg.site_no.isdigit():
        raise ValueError(f"cinema.site_no must be digits like '0013', got {cfg.site_no!r}")
    return cfg


CFG = load_config()


# ---------------------------------------------------------------- browser

def find_chrome() -> Path:
    if not IS_WINDOWS:
        return Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    import os

    for base in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), os.environ.get("LOCALAPPDATA")):
        if base and (path := Path(base) / "Google/Chrome/Application/chrome.exe").exists():
            return path
    raise RuntimeError("chrome.exe not found")


CHROME = find_chrome()
DETACH = (
    {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
    if IS_WINDOWS
    else {"start_new_session": True}
)


def log(message: str) -> None:
    print(f"[{datetime.now(KST):%Y-%m-%d %H:%M:%S}] {message}", flush=True)


def connect_chrome() -> webdriver.Chrome:
    """Use an independently running Chrome so script restarts keep the login."""
    port_file = PROFILE / "DevToolsActivePort"
    port = None
    if port_file.exists():
        try:
            candidate = int(port_file.read_text().splitlines()[0])
            with urllib.request.urlopen(f"http://127.0.0.1:{candidate}/json/version", timeout=1):
                port = candidate
        except (OSError, ValueError, IndexError, urllib.error.URLError):
            pass
    if port is None:
        PROFILE.mkdir(parents=True, exist_ok=True)
        port_file.unlink(missing_ok=True)
        subprocess.Popen(
            [str(CHROME), "--remote-debugging-port=0", f"--user-data-dir={PROFILE}", "--start-maximized", "--no-first-run"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **DETACH,
        )
        for _ in range(100):
            if port_file.exists():
                try:
                    port = int(port_file.read_text().splitlines()[0])
                    break
                except (ValueError, IndexError):
                    pass
            time.sleep(0.1)
    if port is None:
        raise RuntimeError("Could not start a debuggable Chrome window")
    options = Options()
    options.debugger_address = f"127.0.0.1:{port}"
    driver = webdriver.Chrome(options=options)
    block_location_prompt(driver)
    return driver


def block_location_prompt(driver: webdriver.Chrome) -> None:
    """CGV asks for location (nearby cinemas) on every visit; answer 'block'
    for it up front so the prompt never appears. Not needed for booking."""
    for origin in ("https://cgv.co.kr", "https://www.cgv.co.kr", "https://m.cgv.co.kr"):
        try:
            driver.execute_cdp_cmd(
                "Browser.setPermission",
                {"permission": {"name": "geolocation"}, "setting": "denied", "origin": origin},
            )
        except WebDriverException as exc:
            log(f"Could not block location prompt for {origin}: {str(exc).splitlines()[0]}")


TELEGRAM_FILE = ROOT / "telegram.toml"


def telegram_settings() -> tuple[str, str] | None:
    """(bot_token, chat_id) from telegram.toml. If chat_id is empty, take it
    from the latest message sent to the bot and save it."""
    if not TELEGRAM_FILE.exists():
        return None
    raw = tomllib.loads(TELEGRAM_FILE.read_text(encoding="utf-8"))
    token, chat_id = str(raw.get("bot_token", "")).strip(), str(raw.get("chat_id", "")).strip()
    if not token:
        return None
    if not chat_id:
        import json

        with urllib.request.urlopen(
            f"https://api.telegram.org/bot{token}/getUpdates", timeout=10, context=_tls()
        ) as resp:
            updates = json.load(resp).get("result", [])
        chats = [
            (u.get("message") or u.get("edited_message") or {}).get("chat", {}).get("id")
            for u in updates
        ]
        chats = [c for c in chats if c is not None]
        if not chats:
            return None
        chat_id = str(chats[-1])
        TELEGRAM_FILE.write_text(
            TELEGRAM_FILE.read_text(encoding="utf-8").replace('chat_id = ""', f'chat_id = "{chat_id}"'),
            encoding="utf-8",
        )
    return token, chat_id


def _tls():
    import ssl

    # The office network re-signs HTTPS with its own CA; Python's strict X.509
    # mode rejects that CA. The chain is still verified against the OS store.
    ctx = ssl.create_default_context()
    ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return ctx


def send_telegram(message: str) -> bool:
    import json
    import urllib.parse

    try:
        settings = telegram_settings()
        if settings is None:
            log("Telegram: not configured (telegram.toml / chat_id missing)")
            return False
        token, chat_id = settings
        data = urllib.parse.urlencode({"chat_id": chat_id, "text": message}).encode()
        with urllib.request.urlopen(
            f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=10, context=_tls()
        ) as resp:
            ok = json.load(resp).get("ok", False)
        if not ok:
            log("Telegram: send failed")
        return ok
    except (OSError, ValueError, urllib.error.URLError) as exc:
        log(f"Telegram: send failed ({type(exc).__name__})")
        return False


def notify(message: str) -> None:
    log(message)
    import threading

    # Non-daemon so the message still goes out if the watcher exits right after.
    threading.Thread(target=send_telegram, args=(f"[CGV 좌석] {message}",), daemon=False).start()
    if IS_WINDOWS:
        import ctypes
        import threading
        import winsound

        def alert():
            for _ in range(3):
                winsound.Beep(1500, 300)
            # MB_TOPMOST | MB_SETFOREGROUND | MB_ICONEXCLAMATION
            ctypes.windll.user32.MessageBoxW(None, message, "CGV 좌석", 0x40000 | 0x10000 | 0x30)

        threading.Thread(target=alert, daemon=True).start()
        return
    try:
        subprocess.run(
            ["osascript", "-e", f'display notification "{message}" with title "CGV 좌석"'],
            timeout=5,
            check=False,
            capture_output=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass
    print("\a", end="", flush=True)


def click(driver: webdriver.Chrome, element) -> None:
    try:
        element.click()
    except ElementClickInterceptedException:
        # The site's fixed overlay sometimes intercepts Selenium's pointer.
        # Only use this on a visible and enabled control identified by the DOM.
        if not element.is_displayed() or not element.is_enabled():
            raise
        driver.execute_script("arguments[0].click()", element)


def wait_for(driver: webdriver.Chrome, condition, seconds: int = 15):
    return WebDriverWait(driver, seconds, poll_frequency=0.05).until(condition)


def body_text(driver: webdriver.Chrome) -> str:
    return driver.find_element(By.TAG_NAME, "body").text


def is_blocked(driver: webdriver.Chrome) -> bool:
    body = body_text(driver)
    return "비정상적으로 CGV에 접속" in body or "이용이 제한되었어요" in body


LOGGED_IN_JS = """
return [...document.querySelectorAll('a,button')].some(e => e.textContent.trim() === '로그아웃');
"""


def is_logged_in(driver: webdriver.Chrome, seconds: float = 5) -> bool:
    """The 로그아웃 button exists in the DOM when logged in, but the header is
    often collapsed, so check the DOM rather than the visible text."""
    try:
        wait_for(driver, lambda d: d.execute_script(LOGGED_IN_JS), seconds=seconds)
        return True
    except TimeoutException:
        return False


def wait_for_login(driver: webdriver.Chrome) -> None:
    driver.get(CFG.booking_url)
    if is_logged_in(driver):
        return
    log("Please log in to CGV in this Chrome window. Waiting for login...")
    while True:
        try:
            if is_logged_in(driver, seconds=0.5):
                log("CGV login detected")
                return
        except WebDriverException:
            pass
        time.sleep(2)


# ---------------------------------------------------------------- navigation

def choose_date(driver: webdriver.Chrome) -> None:
    driver.get(CFG.booking_url)
    if not is_logged_in(driver):
        notify("CGV login expired. Log in again in the open Chrome window.")
        wait_for_login(driver)
        driver.get(CFG.booking_url)
    # The date strip shows "19" for this month but "02" or "1.1" (month.day on
    # the 1st) for next month's days, so accept every form.
    d = CFG.show_date
    labels = {str(d.day), f"{d.day:02d}", f"{d.month}.{d.day}"}
    selector = (
        "//button[.//span[contains(@class,'dayScroll_number') and ("
        + " or ".join(f"normalize-space()='{x}'" for x in sorted(labels))
        + ")]][not(@disabled)]"
    )
    candidates = wait_for(driver, lambda d: d.find_elements(By.XPATH, selector), seconds=25)
    if is_blocked(driver):
        raise RuntimeError("CGV access restriction appeared; stopping")
    click(driver, candidates[0])
    try:
        wait_for(driver, lambda d: CFG.movie in body_text(d))
    except TimeoutException:
        raise ConfigError(
            f"'{CFG.movie}' not listed at {CFG.cinema} on {CFG.show_date}; check config.toml"
        ) from None


# On the cinema page every movie's showtimes are listed. For the requested
# start time, pick the enabled button whose closest enclosing block mentions
# the configured movie title (that block is the movie's own section).
FIND_SHOWTIME_JS = r"""
const [start, movie, filter] = arguments;
let best = null, bestDepth = Infinity;
for (const s of document.querySelectorAll("span[class*='screenInfo_start']")) {
  if (s.textContent.trim() !== start) continue;
  const b = s.closest('button');
  if (!b || b.getAttribute('aria-disabled') !== 'false') continue;
  if (filter && !b.textContent.includes(filter)) continue;
  let el = b, depth = 0;
  while (el && !(el.textContent || '').includes(movie)) { el = el.parentElement; depth++; }
  if (el && depth < bestDepth) { best = b; bestDepth = depth; }
}
return best;
"""


def open_show(driver: webdriver.Chrome, start: str) -> None:
    try:
        button = wait_for(
            driver,
            lambda d: d.execute_script(FIND_SHOWTIME_JS, start, CFG.movie, CFG.showtime_filter),
        )
    except TimeoutException:
        raise ConfigError(f"{CFG.movie} {start} show is unavailable (check times / showtime_filter)") from None
    click(driver, button)
    wait_for(driver, lambda d: "/cnm/selectVisitorCnt" in d.current_url)
    wait_for(driver, lambda d: d.find_elements(By.CSS_SELECTOR, "button[class*='seatMap_seatNumber']"))


def on_right_page(driver: webdriver.Chrome) -> bool:
    if "/cnm/selectVisitorCnt" not in driver.current_url:
        return False
    body = body_text(driver)
    return all(value in body for value in CFG.page_texts)


def check_context(driver: webdriver.Chrome, start: str) -> None:
    body = body_text(driver)
    missing = [value for value in CFG.page_texts if value not in body]
    if missing:
        raise RuntimeError(f"Unexpected movie, cinema or date (missing {missing}): {body[:350]!r}")
    button = driver.find_element(By.CSS_SELECTOR, f"button[aria-label^='상영 시간 {start}부터']")
    if button.get_attribute("aria-pressed") != "true":
        raise RuntimeError(f"Unexpected active showtime; expected {start}")


def ensure_seat_page(driver: webdriver.Chrome, opener: str) -> None:
    if on_right_page(driver):
        return
    choose_date(driver)
    open_show(driver, opener)


def switch_show(driver: webdriver.Chrome, start: str) -> bool:
    """Return True when the showtime was actually switched."""
    selector = f"button[aria-label^='상영 시간 {start}부터']"
    button = driver.find_element(By.CSS_SELECTOR, selector)
    if button.get_attribute("aria-pressed") != "true":
        # The showtime strip is usable while the detailed seat map is open.
        driver.execute_script("arguments[0].click()", button)
        wait_for(
            driver,
            lambda d: d.find_element(By.CSS_SELECTOR, selector).get_attribute("aria-pressed") == "true",
        )
        return True
    return False


# With a single show left there is nothing to alternate with, and the seat
# map only reloads on a showtime switch. Briefly select any other enabled
# showtime so that switching back reloads the target's seats.
BOUNCE_JS = r"""
const start = arguments[0];
const other = [...document.querySelectorAll('button[aria-label^="상영 시간"]')].find(b =>
  !b.getAttribute('aria-label').startsWith('상영 시간 ' + start + '부터')
  && b.getAttribute('aria-pressed') !== 'true'
  && b.getAttribute('aria-disabled') !== 'true' && !b.disabled);
if (!other) return null;
other.click();
return other.getAttribute('aria-label');
"""


def bounce_away(driver: webdriver.Chrome, start: str) -> None:
    label = driver.execute_script(BOUNCE_JS, start)
    if label is None:
        # No other showtime to borrow: reload the page instead. ensure_seat_page
        # will reopen the show if the reload loses the booking state.
        driver.refresh()
        return
    selector = f'button[aria-label="{label}"]'
    wait_for(
        driver,
        lambda d: d.find_element(By.CSS_SELECTOR, selector).get_attribute("aria-pressed") == "true",
        seconds=5,
    )


# A showtime switch always resets the count, so click 일반 1명 blindly in a
# single round trip without reading its state first.
CLICK_ADULT_ONE_JS = """
const g = [...document.querySelectorAll("[role='group'][class*='numberChoice_NumberWrap']")]
  .find(g => g.textContent.includes('일반') && g.getClientRects().length);
const b = g && g.querySelector("button[aria-label='1 선택']");
if (!b) return false;
b.click();
return true;
"""


def choose_adult_one(driver: webdriver.Chrome) -> None:
    groups = driver.find_elements(By.CSS_SELECTOR, "[role='group'][class*='numberChoice_NumberWrap']")
    adults = [g for g in groups if "일반" in g.text and g.is_displayed()]
    if not adults:
        raise RuntimeError("Adult ticket selector missing")
    button = adults[0].find_element(By.CSS_SELECTOR, "button[aria-label='1 선택']")
    if button.get_attribute("aria-pressed") != "true":
        click(driver, button)


# ---------------------------------------------------------------- seats

SEAT_RE = re.compile(r"^([A-Z])(\d{1,3})$")


def is_target(label: str) -> bool:
    m = SEAT_RE.fullmatch(label)
    if not m:
        return False
    row, number = m.group(1), int(m.group(2))
    zones = ((CFG.rows, CFG.numbers), *CFG.extra)
    return any(row in rows and lo <= number <= hi for rows, (lo, hi) in zones)


def mini_snapshot(driver: webdriver.Chrome, start: str) -> dict | None:
    """Return the mini map's free seats only when it matches the active show,
    plus every showtime's remaining-seat count from the showtime strip."""
    data = driver.execute_script(
        """
        const strip = [...document.querySelectorAll('button[aria-label^="상영 시간"]')];
        const active = strip.find(e => e.getAttribute('aria-pressed') === 'true');
        const label = active?.getAttribute('aria-label') || '';
        const match = label.match(/(\\d+)석 남음/);
        const free = [...document.querySelectorAll('[class*="seatMainMap_seatNumber"]')]
          .filter(e => !String(e.className).includes('seatDisabled'))
          .map(e => e.textContent.trim());
        const counts = strip.map(b => {
          const l = b.getAttribute('aria-label');
          const t = l.match(/상영 시간 (\\d+:\\d+)부터/), n = l.match(/(\\d+)석 남음/);
          return t && n ? [t[1], Number(n[1])] : null;
        }).filter(Boolean);
        return {label, remaining: match ? Number(match[1]) : null, free, counts};
        """
    )
    if not data["label"].startswith(f"상영 시간 {start}부터"):
        return None
    data["consistent"] = data["remaining"] is not None and len(data["free"]) == data["remaining"]
    data["targets"] = [label for label in data["free"] if is_target(label)]
    return data


# The strip's "N석 남음" usually equals the mini map's free seats, which
# proves the map belongs to the active show. But while someone is mid-payment
# their seats are held: the map shows them taken and the count does not, for
# minutes. Requiring equality then blinds the watcher exactly when seats are
# moving. So also accept a map that stays unchanged for STABLE_SECONDS.
STABLE_SECONDS = 0.4


# Faster and exact: read the seat-data response the page itself requests on
# every showtime switch (no extra request). Its URL carries the show's
# sequence number (scnSseq), so it can never be mixed up with another show,
# and each seat says whether it is on sale (seatSaleYn). The mini map, by
# contrast, may still show the previous show for a moment after a switch.
SEAT_HOOK_JS = r"""
if (!window.__seatHooked) {
  window.__seatHooked = true;
  window.__seatSeq = 0;
  window.__seatResp = null;
  const take = (url, text) => {
    try {
      const sseq = (String(url).match(/scnSseq=(\d+)/) || [])[1];
      const items = JSON.parse(text).data.items;
      const free = [];
      for (const it of items) for (const s of it.seats)
        if (s.seatSaleYn === 'Y') free.push(s.seatRowNm + s.seatNo);
      window.__seatResp = {seq: ++window.__seatSeq, sseq, free};
    } catch (e) {}
  };
  const of = window.fetch;
  window.fetch = function (input) {
    const p = of.apply(this, arguments);
    const url = String(input && input.url || input);
    if (url.includes('searchIfSeatData'))
      p.then(r => r.ok && r.clone().text().then(t => take(url, t))).catch(() => {});
    return p;
  };
  const oo = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (m, url) {
    if (String(url).includes('searchIfSeatData'))
      this.addEventListener('load', () => { if (this.status === 200) take(url, this.responseText); });
    return oo.apply(this, arguments);
  };
}
return window.__seatSeq;
"""

STRIP_COUNTS_JS = r"""
return [...document.querySelectorAll('button[aria-label^="상영 시간"]')].map(b => {
  const l = b.getAttribute('aria-label');
  const t = l.match(/상영 시간 (\d+:\d+)부터/), n = l.match(/(\d+)석 남음/);
  return t && n ? [t[1], Number(n[1])] : null;
}).filter(Boolean);
"""

# showtime -> scnSseq, learned from the first response after switching to it.
SHOW_SSEQ: dict[str, str] = {}


def seat_seq(driver: webdriver.Chrome) -> int:
    """Install the response hook (once per page) and return its counter."""
    return driver.execute_script(SEAT_HOOK_JS)


def api_target_seats(driver: webdriver.Chrome, start: str, after: int, learn: bool) -> tuple[list[str], dict] | None:
    """Free seats from the first seat-data response for START that arrived
    after counter AFTER. None if none came (caller falls back to the map)."""
    known = SHOW_SSEQ.get(start)
    if known is None and not learn:
        return None

    def ready(d):
        r = d.execute_script("return window.__seatResp")
        if not r or r["seq"] <= after:
            return False
        if known is not None and r["sseq"] != known:
            return False
        if known is None and r["sseq"] in SHOW_SSEQ.values():
            return False  # belongs to another configured show
        return r

    try:
        r = wait_for(driver, ready, seconds=3)
    except TimeoutException:
        return None
    if known is None:
        SHOW_SSEQ[start] = r["sseq"]
        log(f"{start}: seat data is scnSseq={r['sseq']}")
    counts = driver.execute_script(STRIP_COUNTS_JS)
    snap = {"free": r["free"], "counts": counts, "consistent": True,
            "targets": [s for s in r["free"] if is_target(s)], "source": "api"}
    return snap["targets"], snap


def white_target_seats(driver: webdriver.Chrome, start: str) -> tuple[list[str], dict]:
    first_seen: dict[str, object] = {}

    def ready(d):
        snap = mini_snapshot(d, start)
        if snap is None:
            return False
        if snap["consistent"]:
            return {"snap": snap}
        key = tuple(sorted(snap["free"]))
        if first_seen.get("key") != key:
            first_seen.update(key=key, at=time.monotonic())
            return False
        if time.monotonic() - first_seen["at"] >= STABLE_SECONDS:
            return {"snap": snap}
        return False

    snap = wait_for(driver, ready, seconds=3)["snap"]
    return snap["targets"], snap


# ---------------------------------------------------------------- history

# Every free seat seen per showtime, and every showtime's remaining count,
# so cancellations (seats appearing) and sales (seats disappearing) can be
# reviewed later. Written to watch.log and seat_history.csv.
HISTORY_FILE = ROOT / "seat_history.csv"
SEEN_FREE: dict[str, set[str]] = {}
SEEN_COUNTS: dict[str, int] = {}


def history_row(show: str, event: str, detail: str) -> None:
    new = not HISTORY_FILE.exists()
    with HISTORY_FILE.open("a", encoding="utf-8-sig" if new else "utf-8") as f:
        if new:
            f.write("time,date,show,event,detail\n")
        f.write(f"{datetime.now(KST):%Y-%m-%d %H:%M:%S},{CFG.show_date},{show},{event},{detail}\n")


def record_history(start: str, snap: dict) -> None:
    free = set(snap["free"])
    previous = SEEN_FREE.get(start)
    SEEN_FREE[start] = free
    tag = f"{CFG.show_date:%m/%d} {start}"
    if previous is None:
        log(f"{tag}: free seats now ({len(free)}): {' '.join(sorted(free, key=seat_key)) or 'none'}")
        history_row(start, "snapshot", " ".join(sorted(free, key=seat_key)))
    else:
        opened, taken = sorted(free - previous, key=seat_key), sorted(previous - free, key=seat_key)
        if opened or taken:
            change = " ".join([f"+{x}" for x in opened] + [f"-{x}" for x in taken])
            log(f"{tag}: seats {change} (left {len(free)})")
            for x in opened:
                history_row(start, "opened", x)
            for x in taken:
                history_row(start, "taken", x)
    changes = []
    for time_, count in snap["counts"]:
        before = SEEN_COUNTS.get(time_)
        SEEN_COUNTS[time_] = count
        if before is None:
            history_row(time_, "count_start", str(count))
        elif before != count:
            changes.append(f"{time_} {before}->{count}")
            history_row(time_, "count", f"{before}->{count}")
    if changes:
        log(f"{CFG.show_date:%m/%d} remaining counts changed: {', '.join(changes)}")


def seat_key(label: str) -> tuple[str, int]:
    m = SEAT_RE.fullmatch(label)
    return (m.group(1), int(m.group(2))) if m else (label, 0)


def seat_rank(label: str) -> tuple[int, int, float, int]:
    """Lower is better: seats in the main number range (centre block) before
    seats only covered by seats.extra; then preferred rows first (in their
    listed order as the final tie-break), then closest to the centre number.
    Outside the preferred rows, rows nearer to them win."""
    row, number = label[0], int(label[1:])
    side = 0 if CFG.numbers[0] <= number <= CFG.numbers[1] else 1
    pref = CFG.preferred_rows
    if not pref or row in pref:
        row_tier = 0
    else:
        row_tier = min(abs(ord(row) - ord(p)) for p in pref)
    order = pref.index(row) if row in pref else len(pref)
    return (side, row_tier, abs(number - CFG.center), order)


def show_is_future(start: str) -> bool:
    d = CFG.show_date
    start_at = datetime(d.year, d.month, d.day, int(start[:2]), int(start[3:]), tzinfo=KST)
    return datetime.now(KST) < start_at


# ---------------------------------------------------------------- grab

# Runs the entire grab sequence inside the page, so there is no WebDriver
# round trip between clicks. Each step fires the moment its button appears
# (MutationObserver), with a 5 ms timer as a fallback.
FAST_GRAB_JS = r"""
const seat = arguments[0], done = arguments[arguments.length - 1];
const t0 = performance.now(), log = [];
// After READY_API answers, wait READY_EXTRA_MS more as a safety margin.
const READY_API = 'searchSiteByPosiStoNo', READY_MAX_MS = 2500, READY_EXTRA_MS = 300;
// The watcher polls on one page for hours; Chrome's resource-timing buffer
// stops at 250 entries, so READY_API would never be seen. Empty it first.
performance.clearResourceTimings();
performance.setResourceTimingBufferSize(1000);
// The seat hold (HOLD_API) can be refused (HTTP 422, e.g. someone else held
// the seat first). The flow then stalls and the payment page loads broken, so
// check it and stop. Record its response body (fetch and XHR) for the log.
const HOLD_API = 'seatTemp/seatTempPrmp';
window.__holdResp = null;
if (!window.__holdHookV2) {
  window.__holdHookV2 = true;
  // Shape of the hold request for diagnosing rejections such as -401
  // "필수값누락": header names with value lengths, and body fields that are
  // empty. Never the values themselves (they include login tokens).
  const bodyShape = b => {
    try {
      const o = JSON.parse(String(b));
      const flat = (x, pre) => Object.entries(x || {}).flatMap(([k, v]) =>
        v && typeof v === 'object' ? flat(v, pre + k + '.') : [[pre + k, v === null || v === '' ? 'EMPTY' : String(v).length]]);
      return flat(o, '');
    } catch (e) { return 'non-JSON body, length ' + String(b || '').length; }
  };
  window.__holdReq = null;
  const of = window.fetch;
  window.fetch = function (input, init) {
    const p = of.apply(this, arguments);
    const url = String(input && input.url || input);
    if (url.includes(HOLD_API)) {
      try {
        const h = new Headers(init && init.headers || (input && input.headers) || {});
        window.__holdReq = {via: 'fetch', headers: [...h].map(([k, v]) => [k, v.length]), body: bodyShape(init && init.body)};
      } catch (e) {}
      p.then(r => r.clone().text().then(t => {
        window.__holdResp = {status: r.status, body: t.slice(0, 500)};
      })).catch(() => {});
    }
    return p;
  };
  const oo = XMLHttpRequest.prototype.open, osh = XMLHttpRequest.prototype.setRequestHeader,
    os = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (m, url) {
    this.__isHold = String(url).includes(HOLD_API);
    this.__hdrs = [];
    if (this.__isHold) this.addEventListener('loadend', () => {
      window.__holdResp = {status: this.status, body: String(this.responseText || '').slice(0, 500)};
    });
    return oo.apply(this, arguments);
  };
  XMLHttpRequest.prototype.setRequestHeader = function (k, v) {
    if (this.__isHold) this.__hdrs.push([k, String(v).length]);
    return osh.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function (b) {
    if (this.__isHold) window.__holdReq = {via: 'xhr', headers: this.__hdrs, body: bodyShape(b)};
    return os.apply(this, arguments);
  };
}
const norm = e => (e.textContent || '').replace(/\s+/g, ' ').trim();
const usable = b => b && !b.disabled && b.getAttribute('aria-disabled') !== 'true'
  && b.getClientRects().length > 0 && getComputedStyle(b).visibility !== 'hidden';
const buttons = () => [...document.querySelectorAll('button')].filter(usable);
const waitFor = (find, ms) => new Promise((resolve, reject) => {
  let finished = false, timer;
  const obs = new MutationObserver(check);
  function check() {
    if (finished) return;
    let r = null; try { r = find(); } catch (e) {}
    if (r) { finished = true; obs.disconnect(); clearTimeout(timer); resolve(r); }
    else if (performance.now() - start > ms) { finished = true; obs.disconnect(); reject(new Error('timeout')); }
    else timer = setTimeout(check, 5);
  }
  const start = performance.now();
  obs.observe(document.documentElement, {subtree: true, childList: true, attributes: true, characterData: true});
  check();
});
const step = async (name, find, ms) => {
  let el;
  try { el = await waitFor(find, ms); } catch (e) { throw {stage: name}; }
  el.click();
  log.push(name + '@' + Math.round(performance.now() - t0) + 'ms');
  return el;
};
(async () => {
  // 일반 1명
  const group = [...document.querySelectorAll("[role='group'][class*='numberChoice_NumberWrap']")]
    .find(g => g.textContent.includes('일반') && g.getClientRects().length);
  const one = group && group.querySelector("button[aria-label='1 선택']");
  if (!one) throw {stage: 'adult'};
  if (one.getAttribute('aria-pressed') !== 'true') {
    one.click();
    await waitFor(() => one.getAttribute('aria-pressed') === 'true', 1500).catch(() => {});
  }
  await step('open', () => {
    const b = document.querySelector("[class*='cnms01520_seatSelectWrap'] button");
    return usable(b) && b;
  }, 1500);
  await step('seat', () => buttons().find(b => String(b.className).includes('seatMap_seatNumber')
    && [...b.querySelectorAll('span')].some(s => s.textContent.trim() === seat)), 2000);
  await step('선택완료', () => buttons().find(b => norm(b) === '선택완료'), 5000);
  const price = await step('결제하기(금액)', () => buttons().find(b => norm(b).includes('결제하기') && norm(b).includes('원')), 8000);
  // Clicking the confirm button immediately opens /mpy/main before the order's
  // product info is loaded; the payment page then requests the payment-method
  // list without bzplcTypCds/prdtypCds, gets HTTP 400 and shows
  // "결제 수단을 불러올 수 없습니다". The price click starts a chain of API
  // calls; wait until READY_API has answered (fallback: READY_MAX_MS).
  const tPrice = performance.now();
  const hold = await waitFor(() => window.__holdResp || performance.getEntriesByType('resource').find(e =>
    e.name.includes(HOLD_API) && e.startTime >= tPrice - 50 && e.responseEnd > 0), READY_MAX_MS).catch(() => null);
  const holdStatus = hold && (hold.status !== undefined ? hold.status : hold.responseStatus);
  log.push('hold:' + (hold ? holdStatus : 'none') + '@' + Math.round(performance.now() - t0) + 'ms');
  if (hold && holdStatus && holdStatus !== 200) {
    await new Promise(r => setTimeout(r, 100));  // let the body arrive for the log
    const r = window.__holdResp || {};
    throw {stage: 'hold', status: holdStatus, body: r.body, req: window.__holdReq};
  }
  await waitFor(() => performance.getEntriesByType('resource').some(e =>
    e.name.includes(READY_API) && e.startTime >= tPrice - 50 && e.responseEnd > 0), READY_MAX_MS)
    .then(() => log.push('ready@' + Math.round(performance.now() - t0) + 'ms'),
          () => log.push('ready-timeout@' + Math.round(performance.now() - t0) + 'ms'));
  await new Promise(r => setTimeout(r, READY_EXTRA_MS));
  // For failure reports: API calls the price click started (lost after navigation).
  const apis = performance.getEntriesByType('resource')
    .filter(e => e.name.includes('/api/') && e.startTime >= tPrice - 50)
    .map(e => [Math.round(e.startTime - tPrice), Math.round(e.responseEnd - tPrice), e.responseStatus, e.name.slice(0, 200)]);
  await step('결제하기(확인)', () => buttons().find(b => b !== price && norm(b) === '결제하기'), 8000);
  return {ok: true, log, apis, pageAgeS: Math.round(t0 / 1000), req: window.__holdReq};
})().then(done, e => done({ok: false, stage: e && e.stage || String(e), status: e && e.status, body: e && e.body,
  req: e && e.req, log}));
"""


def select_and_advance(driver: webdriver.Chrome, tag: str, seat: str) -> bool:
    # Context and seat colour were verified by scan_show a moment ago.
    driver.set_script_timeout(30)
    result = driver.execute_async_script(FAST_GRAB_JS, seat)
    log(f"{tag} {seat}: { {k: v for k, v in result.items() if k not in ('apis', 'req')} }")
    if not result["ok"]:
        if result["stage"] == "seat":
            log(f"{tag} {seat}: seat disappeared in detail map; continuing watch")
            return False
        if result["stage"] == "hold":
            import json

            try:
                reason = json.loads(result.get("body") or "{}").get("statusMessage") or "이유 없음"
            except ValueError:
                reason = "응답 해석 실패"
            reason = reason.replace("<br />", " ")
            notify(f"{tag} {seat}: CGV가 좌석 선점을 거절했어요 (HTTP {result.get('status')}: {reason}). 계속 감시합니다.")
            log(f"{tag} {seat}: hold response: {result.get('body')}")
            log(f"{tag} {seat}: hold request shape (names/lengths only): {result.get('req')}")
            driver.get(CFG.booking_url)  # drop the half-open booking; next scan reopens the show
            return False
        raise RuntimeError(f"Fast grab stopped at step {result['stage']}")
    wait_for(driver, lambda d: "/mpy/main" in d.current_url, seconds=10)
    notify(f"{tag} {seat} 좌석 잡음! 결제 화면 열림. 몇 분 안에 Chrome에서 바로 결제하세요.")
    check_payment_page(driver, tag, seat, result)
    return True


FAILURES_DIR = ROOT / "failures"
PAYMD_ERROR_TEXT = "결제 수단을 불러올 수 없"

PAYMENT_STATE_JS = r"""
const e = performance.getEntriesByType('resource').find(e => e.name.includes('searchGroupedPaymdList'));
return {
  paymd: e ? [e.responseStatus, e.name] : null,
  error: (document.body.innerText || '').includes(arguments[0]),
};
"""

PAYMENT_DUMP_JS = r"""
return performance.getEntriesByType('resource')
  .filter(e => e.initiatorType === 'fetch' || e.initiatorType === 'xmlhttprequest')
  .map(e => [Math.round(e.startTime), Math.round(e.responseEnd), e.responseStatus, e.name]);
"""


def check_payment_page(driver: webdriver.Chrome, tag: str, seat: str, grab: dict) -> None:
    """Watch the payment page for ~10 s. If the payment-method list failed to
    load, save what is needed to find out why under failures/<time>/."""
    import json

    state = None
    deadline = time.monotonic() + 10
    try:
        while time.monotonic() < deadline:
            state = driver.execute_script(PAYMENT_STATE_JS, PAYMD_ERROR_TEXT)
            if state["error"] or state["paymd"]:
                break
            time.sleep(0.25)
        ok = bool(state and state["paymd"] and state["paymd"][0] == 200 and not state["error"])
        if ok:
            log(f"{tag} {seat}: payment methods loaded")
            return
        time.sleep(1)  # let the error state settle before capturing
        folder = FAILURES_DIR / datetime.now(KST).strftime("%Y%m%d-%H%M%S")
        folder.mkdir(parents=True, exist_ok=True)
        driver.save_screenshot(str(folder / "screen.png"))
        (folder / "body.txt").write_text(body_text(driver), encoding="utf-8")
        report = {
            "show": tag,
            "seat": seat,
            "seat_page_age_s": grab.get("pageAgeS"),
            "grab_log": grab.get("log"),
            "payment_state": state,
            "payment_url": driver.current_url,
            "seat_page_apis_after_price_click": grab.get("apis"),
            "payment_page_apis": driver.execute_script(PAYMENT_DUMP_JS),
            "local_storage_keys": driver.execute_script("return Object.keys(localStorage)"),
            "session_storage_keys": driver.execute_script("return Object.keys(sessionStorage)"),
        }
        (folder / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        notify(f"{tag} {seat}: 결제수단을 못 불러왔어요. 진단 자료 저장: {folder}")
    except WebDriverException as exc:
        log(f"{tag} {seat}: payment page check failed ({type(exc).__name__})")


def scan_show(driver: webdriver.Chrome, start: str, opener: str, dry_run: bool, bounce: bool = False) -> str | None:
    """None: keep watching. 'held': seat held on the payment screen.
    'manual': the grab stopped half-way; the user must take over."""
    tag = f"{CFG.show_date:%m/%d} {start}"
    ensure_seat_page(driver, opener)
    if bounce:
        before = seat_seq(driver)
        bounce_away(driver, start)
        ensure_seat_page(driver, opener)
        # Let the other show's seat data arrive first, so the next response
        # after switching back is this show's own.
        try:
            wait_for(driver, lambda d: d.execute_script("return window.__seatSeq || 0") > before, seconds=2)
        except TimeoutException:
            pass
    after = seat_seq(driver)
    switched = switch_show(driver, start)
    check_context(driver, start)
    if not dry_run:
        # Pre-select 일반 1명 while watching, so the grab script finds it
        # already pressed and goes straight to the seat map.
        try:
            if switched:
                if not driver.execute_script(CLICK_ADULT_ONE_JS):
                    raise RuntimeError("Adult ticket selector missing")
            else:
                # Same show as before: a blind click could toggle an existing
                # selection, so check first.
                choose_adult_one(driver)
        except (RuntimeError, NoSuchElementException, WebDriverException) as exc:
            log(f"{tag}: could not pre-select 일반 1명 ({type(exc).__name__}); grab will retry")
    # Without a switch no new seat data is requested.
    api = api_target_seats(driver, start, after, learn=True) if switched else None
    if api is None:
        targets, snap = white_target_seats(driver, start)
        snap["source"] = "map"
    else:
        targets, snap = api
    seats = sorted(set(targets), key=seat_rank)
    report = ", ".join(seats) if seats else "none"
    previous, at = LAST_REPORT.get(start, ("", 0.0))
    if dry_run or report != previous or time.monotonic() - at > 30:
        log(f"{tag}: white target seats {report}")
        LAST_REPORT[start] = (report, time.monotonic())
    if not (seats and not dry_run):
        record_history(start, snap)
    if seats and not dry_run:
        seat = seats[0]
        try:
            # Grab first; bookkeeping only after the clicks.
            grabbed = select_and_advance(driver, tag, seat)
            record_history(start, snap)
            return "held" if grabbed else None
        except (RuntimeError, TimeoutException, NoSuchElementException, WebDriverException) as exc:
            notify(
                f"{tag} {seat}: automation stopped at this seat. "
                f"Check Chrome and finish manually. ({type(exc).__name__})"
            )
            return "manual"
    return None


# Words on the page that mean the booking went through.
PAID_WORDS = ("예매완료", "예매 완료", "예매가 완료", "결제완료", "결제 완료", "결제가 완료")
LAPSE_SECONDS = 3


def wait_for_checkout(driver: webdriver.Chrome) -> bool:
    """Wait on the payment screen. True: booking looks complete or Chrome was
    closed, so stop. False: the hold lapsed unpaid (the tab left the /mpy/
    payment pages without a completion message), so resume watching."""
    log("Checkout is open. Waiting for manual payment; watching resumes if the hold lapses.")
    left_at = None
    while True:
        try:
            if not driver.window_handles:
                return True
            url = driver.current_url
            host = urllib.parse.urlsplit(url).hostname or ""
            if "/mpy/" in url or not host.endswith("cgv.co.kr"):
                # Still paying, or on a card/PG page outside CGV: keep waiting.
                left_at = None
            else:
                body = body_text(driver)
                if any(w in body for w in PAID_WORDS):
                    notify("결제 완료된 것 같아요. 감시를 종료합니다.")
                    return True
                left_at = left_at or time.monotonic()
                if time.monotonic() - left_at >= LAPSE_SECONDS:
                    notify("결제 없이 선점이 풀렸어요. 감시를 다시 시작합니다.")
                    return False
        except WebDriverException:
            try:
                if not driver.window_handles:
                    return True
            except WebDriverException:
                return True
        time.sleep(1)


def describe() -> str:
    pref = "/".join(CFG.preferred_rows) or "-"
    return (
        f"{CFG.cinema} {CFG.screen} (siteNo {CFG.site_no}) | {CFG.movie}"
        f"{f' ({CFG.movie_format})' if CFG.movie_format else ''} | {CFG.show_date} {', '.join(CFG.times)} | "
        f"rows {''.join(sorted(CFG.rows))} seats {CFG.numbers[0]}-{CFG.numbers[1]} "
        + "".join(f"+ rows {''.join(sorted(r))} seats {lo}-{hi} " for r, (lo, hi) in CFG.extra)
        + f"(prefer {pref}, centre {CFG.center:g}) | interval {CFG.interval[0]:g}-{CFG.interval[1]:g}s"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true", help="Check each show once without selecting a seat")
    args = parser.parse_args()

    log(f"Watching: {describe()}")
    driver = connect_chrome()
    log("Chrome opened. CGV login will be checked in this separate profile.")
    try:
        wait_for_login(driver)
        while True:
            active = [t for t in CFG.times if show_is_future(t)]
            if not active:
                log("All requested shows have started. Stopping.")
                return 0
            single = len(active) == 1
            for start in active:
                started = time.monotonic()
                try:
                    outcome = scan_show(driver, start, active[0], args.once, bounce=single)
                    if outcome == "held":
                        if wait_for_checkout(driver):
                            return 0
                        break  # hold lapsed: start a fresh round of watching
                    if outcome == "manual":
                        log("Grab stopped half-way. Keeping Chrome available for manual completion.")
                        while driver.window_handles:
                            time.sleep(1)
                        return 0
                except ConfigError as exc:
                    notify(f"{exc}. Monitoring stopped; fix config.toml and restart.")
                    return 3
                except RuntimeError as exc:
                    log(str(exc))
                    if "access restriction" in str(exc):
                        notify("CGV blocked the browser. Monitoring stopped.")
                        return 2
                except (TimeoutException, NoSuchElementException, WebDriverException) as exc:
                    log(f"Screen changed or failed to load: {type(exc).__name__}: {str(exc).splitlines()[0]}")
                if not args.once:
                    time.sleep(max(0, random.uniform(*CFG.interval) - (time.monotonic() - started)))
            if args.once:
                return 0
    except KeyboardInterrupt:
        log("Stopped by user")
        return 130


if __name__ == "__main__":
    sys.exit(main())
