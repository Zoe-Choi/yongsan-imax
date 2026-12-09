"""Watch two CGV Dune IMAX shows and stop at the payment screen.

Run in a visible Chrome window. The user logs in; this script never handles
credentials or payment details. Stop the background process with stop.py.
"""

import argparse
import random
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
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
IS_WINDOWS = sys.platform == "win32"


def find_chrome() -> Path:
    if not IS_WINDOWS:
        return Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    import os

    for base in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), os.environ.get("LOCALAPPDATA")):
        if base and (path := Path(base) / "Google/Chrome/Application/chrome.exe").exists():
            return path
    raise RuntimeError("chrome.exe not found")


CHROME = find_chrome()
BOOKING_URL = "https://cgv.co.kr/cnm/movieBook/cinema?siteNo=0013"
KST = ZoneInfo("Asia/Seoul")
SHOWS = [(19, "10:05"), (19, "13:10")]
SEAT_RE = re.compile(r"^([F-J])(\d{1,2})$")
# Each showtime switch waits a random 0.5~1.2 s (not a fixed interval).
SWITCH_INTERVAL_RANGE = (0.5, 1.2)
LAST_REPORT: dict[str, tuple[str, float]] = {}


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
    return webdriver.Chrome(options=options)


DETACH = (
    {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
    if IS_WINDOWS
    else {"start_new_session": True}
)


def notify(message: str) -> None:
    log(message)
    if IS_WINDOWS:
        import ctypes
        import threading
        import winsound

        def alert():
            for _ in range(3):
                winsound.Beep(1500, 300)
            # MB_TOPMOST | MB_SETFOREGROUND | MB_ICONEXCLAMATION
            ctypes.windll.user32.MessageBoxW(None, message, "CGV 듄 좌석", 0x40000 | 0x10000 | 0x30)

        threading.Thread(target=alert, daemon=True).start()
        return
    try:
        subprocess.run(
            ["osascript", "-e", f'display notification "{message}" with title "CGV 듄 좌석"'],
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


def is_blocked(driver: webdriver.Chrome) -> bool:
    body = driver.find_element(By.TAG_NAME, "body").text
    return "비정상적으로 CGV에 접속" in body or "이용이 제한되었어요" in body


def wait_for_login(driver: webdriver.Chrome) -> None:
    driver.get(BOOKING_URL)
    if "로그아웃" in driver.find_element(By.TAG_NAME, "body").text:
        return
    log("Please log in to CGV in this Chrome window. Waiting for login...")
    while True:
        try:
            if "로그아웃" in driver.find_element(By.TAG_NAME, "body").text:
                log("CGV login detected")
                return
        except WebDriverException:
            pass
        time.sleep(2)


def choose_date(driver: webdriver.Chrome, day: int) -> None:
    driver.get(BOOKING_URL)
    if "로그아웃" not in driver.find_element(By.TAG_NAME, "body").text:
        notify("CGV login expired. Log in again in the open Chrome window.")
        wait_for_login(driver)
        driver.get(BOOKING_URL)
    selector = (
        f"//button[.//span[contains(@class,'dayScroll_number') "
        f"and normalize-space()='{day}']]"
    )
    candidates = wait_for(driver, lambda d: d.find_elements(By.XPATH, selector), seconds=25)
    if is_blocked(driver):
        raise RuntimeError("CGV access restriction appeared; stopping")
    click(driver, candidates[0])
    wait_for(driver, lambda d: "듄-파트 3" in d.find_element(By.TAG_NAME, "body").text)


def open_show(driver: webdriver.Chrome, start: str) -> None:
    buttons = wait_for(
        driver,
        lambda d: d.find_elements(
            By.XPATH,
            f"//span[contains(@class,'screenInfo_start') and normalize-space()='{start}']/ancestor::button[1]",
        ),
    )
    # The Yongsan IMAX has 624 seats. Require this as well as the movie/date
    # verification below to avoid selecting a standard or 4DX screening.
    candidates = [b for b in buttons if "624석" in b.text and b.get_attribute("aria-disabled") == "false"]
    if not candidates:
        raise RuntimeError(f"{start} IMAX show is unavailable")
    click(driver, candidates[0])
    wait_for(driver, lambda d: "/cnm/selectVisitorCnt" in d.current_url)
    wait_for(driver, lambda d: d.find_elements(By.CSS_SELECTOR, "button[class*='seatMap_seatNumber']"))


def check_context(driver: webdriver.Chrome, day: int, start: str) -> None:
    body = driver.find_element(By.TAG_NAME, "body").text
    required = ("듄-파트 3(IMAX LASER 2D)", f"2026.12.{day:02d}", "용산아이파크몰 IMAX관")
    if any(value not in body for value in required):
        raise RuntimeError(f"Unexpected movie, cinema or date for Dec {day}: {body[:350]!r}")
    button = driver.find_element(By.CSS_SELECTOR, f"button[aria-label^='상영 시간 {start}부터']")
    if button.get_attribute("aria-pressed") != "true":
        raise RuntimeError(f"Unexpected active showtime; expected {start}")


def ensure_seat_page(driver: webdriver.Chrome, day: int) -> None:
    if "/cnm/selectVisitorCnt" in driver.current_url:
        body = driver.find_element(By.TAG_NAME, "body").text
        if all(
            value in body
            for value in ("듄-파트 3(IMAX LASER 2D)", f"2026.12.{day:02d}", "용산아이파크몰 IMAX관")
        ):
            return
    choose_date(driver, day)
    open_show(driver, SHOWS[0][1])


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


def mini_snapshot(driver: webdriver.Chrome, start: str) -> list[str] | None:
    """Return white target seats only when the mini map matches the active show."""
    data = driver.execute_script(
        """
        const active = [...document.querySelectorAll('button[aria-label^="상영 시간"]')]
          .find(e => e.getAttribute('aria-pressed') === 'true');
        const label = active?.getAttribute('aria-label') || '';
        const match = label.match(/(\\d+)석 남음/);
        const free = [...document.querySelectorAll('[class*="seatMainMap_seatNumber"]')]
          .filter(e => !String(e.className).includes('seatDisabled'))
          .map(e => e.textContent.trim());
        return {label, remaining: match ? Number(match[1]) : null, free};
        """
    )
    if not data["label"].startswith(f"상영 시간 {start}부터"):
        return None
    if data["remaining"] is None or len(data["free"]) != data["remaining"]:
        return None
    return [
        label
        for label in data["free"]
        if (match := SEAT_RE.fullmatch(label)) and 16 <= int(match.group(2)) <= 29
    ]


def white_target_seats(driver: webdriver.Chrome, start: str) -> list[str]:
    def ready(d):
        seats = mini_snapshot(d, start)
        return {"seats": seats} if seats is not None else False

    return wait_for(driver, ready, seconds=3)["seats"]


def seat_rank(label: str) -> tuple[int, float, int]:
    """Lower is better: G/H rows first, then closest to the centre (22.5),
    then H before G. Outside G~H, nearer rows win (F/I before J)."""
    row, number = label[0], int(label[1:])
    if row in "GH":
        row_tier = 0
    else:
        row_tier = min(abs(ord(row) - ord("G")), abs(ord(row) - ord("H")))
    return (row_tier, abs(number - 22.5), 0 if row == "H" else 1)


def show_is_future(day: int, start: str) -> bool:
    now = datetime.now(KST)
    start_at = datetime(2026, 12, day, int(start[:2]), int(start[3:]), tzinfo=KST)
    return now < start_at


# Runs the entire grab sequence inside the page, so there is no WebDriver
# round trip between clicks. Each step fires the moment its button appears
# (MutationObserver), with a 5 ms timer as a fallback.
FAST_GRAB_JS = r"""
const seat = arguments[0], done = arguments[arguments.length - 1];
const t0 = performance.now(), log = [];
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
  await step('결제하기(확인)', () => buttons().find(b => b !== price && norm(b) === '결제하기'), 8000);
  return {ok: true, log};
})().then(done, e => done({ok: false, stage: e && e.stage || String(e), log}));
"""


def select_and_advance(driver: webdriver.Chrome, day: int, start: str, seat: str) -> bool:
    # Context and seat colour were verified by scan_show a moment ago.
    driver.set_script_timeout(30)
    result = driver.execute_async_script(FAST_GRAB_JS, seat)
    log(f"Dec {day} {start} {seat}: {result}")
    if not result["ok"]:
        if result["stage"] == "seat":
            log(f"Dec {day} {start} {seat}: seat disappeared in detail map; continuing watch")
            return False
        raise RuntimeError(f"Fast grab stopped at step {result['stage']}")
    wait_for(driver, lambda d: "/mpy/main" in d.current_url, seconds=10)
    notify(f"Dec {day} {start} {seat}: seat held on payment screen. Pay manually in Chrome now.")
    return True


def select_and_advance_slow(driver: webdriver.Chrome, day: int, start: str, seat: str) -> bool:
    """Original step-by-step Selenium version, kept for reference."""
    check_context(driver, day, start)
    choose_adult_one(driver)
    if seat not in white_target_seats(driver, start):
        log(f"Dec {day} {start} {seat}: seat disappeared before opening detail map")
        return False

    open_button = driver.find_element(By.CSS_SELECTOR, "[class*='cnms01520_seatSelectWrap'] button")
    driver.execute_script("arguments[0].click()", open_button)
    selector = f"//button[contains(@class,'seatMap_seatNumber')][.//span[normalize-space()='{seat}']]"
    try:
        buttons = wait_for(
            driver,
            lambda d: [b for b in d.find_elements(By.XPATH, selector) if b.is_enabled() and b.is_displayed()],
            seconds=2,
        )
    except TimeoutException:
        log(f"Dec {day} {start} {seat}: seat disappeared in detail map; continuing watch")
        return False
    driver.execute_script("arguments[0].click()", buttons[0])
    log(f"Selected 2026-12-{day} {start} {seat}")

    complete_buttons = wait_for(
        driver,
        lambda d: [b for b in d.find_elements(By.XPATH, "//button[normalize-space()='선택완료']") if b.is_displayed() and b.is_enabled()],
        seconds=5,
    )
    driver.execute_script("arguments[0].click()", complete_buttons[0])
    log(f"Clicked 선택완료 for {seat}")
    price_buttons = wait_for(
        driver,
        lambda d: [
            b
            for b in d.find_elements(By.XPATH, "//button[contains(normalize-space(.),'결제하기')]")
            if b.is_displayed() and b.is_enabled() and "원" in b.text
        ],
        seconds=8,
    )
    driver.execute_script("arguments[0].click()", price_buttons[0])
    confirm_buttons = wait_for(
        driver,
        lambda d: [
            b
            for b in d.find_elements(By.XPATH, "//button[normalize-space()='결제하기']")
            if b.is_displayed() and b.is_enabled()
        ],
        seconds=8,
    )
    driver.execute_script("arguments[0].click()", confirm_buttons[0])
    wait_for(driver, lambda d: "/mpy/main" in d.current_url, seconds=10)
    notify(f"Dec {day} {start} {seat}: seat held on payment screen. Pay manually in Chrome now.")
    return True


def scan_show(driver: webdriver.Chrome, day: int, start: str, dry_run: bool) -> bool:
    ensure_seat_page(driver, day)
    switched = switch_show(driver, start)
    check_context(driver, day, start)
    if not dry_run:
        # Pre-select 일반 1명 while watching, so the grab script finds it
        # already pressed and goes straight to the seat map.
        try:
            if switched:
                ok = driver.execute_script(CLICK_ADULT_ONE_JS)
                if not ok:
                    raise RuntimeError("Adult ticket selector missing")
            else:
                # Same show as before (e.g. only one show left): a blind click
                # could toggle an existing selection, so check first.
                choose_adult_one(driver)
        except (RuntimeError, NoSuchElementException, WebDriverException) as exc:
            log(f"Dec {day} {start}: could not pre-select 일반 1명 ({type(exc).__name__}); grab will retry")
    seats = sorted(set(white_target_seats(driver, start)), key=seat_rank)
    report = ", ".join(seats) if seats else "none"
    key = f"{day} {start}"
    previous, at = LAST_REPORT.get(key, ("", 0.0))
    if dry_run or report != previous or time.monotonic() - at > 30:
        log(f"Dec {day} {start}: white target seats {report}")
        LAST_REPORT[key] = (report, time.monotonic())
    if seats and not dry_run:
        seat = seats[0]
        try:
            return select_and_advance(driver, day, start, seat)
        except (RuntimeError, TimeoutException, NoSuchElementException, WebDriverException) as exc:
            notify(
                f"Dec {day} {start} {seat}: automation stopped at this seat. "
                f"Check Chrome and finish manually. ({type(exc).__name__})"
            )
            return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true", help="Check two shows once without selecting a seat")
    args = parser.parse_args()

    driver = connect_chrome()
    log("Chrome opened. CGV login will be checked in this separate profile.")
    try:
        wait_for_login(driver)
        while True:
            if not any(show_is_future(day, start) for day, start in SHOWS):
                log("All requested shows have started. Stopping.")
                return 0
            for day, start in SHOWS:
                if not show_is_future(day, start):
                    continue
                started = time.monotonic()
                try:
                    if scan_show(driver, day, start, args.once):
                        log("Checkout is open. Keeping Chrome available for manual payment.")
                        while driver.window_handles:
                            time.sleep(1)
                        return 0
                except RuntimeError as exc:
                    log(str(exc))
                    if "access restriction" in str(exc):
                        notify("CGV blocked the browser. Monitoring stopped.")
                        return 2
                except (TimeoutException, NoSuchElementException, WebDriverException) as exc:
                    log(f"Screen changed or failed to load: {type(exc).__name__}: {str(exc).splitlines()[0]}")
                if not args.once:
                    time.sleep(max(0, random.uniform(*SWITCH_INTERVAL_RANGE) - (time.monotonic() - started)))
            if args.once:
                return 0
    except KeyboardInterrupt:
        log("Stopped by user")
        return 130
    finally:
        # On success, leave the checkout tab visible for the user's payment.
        # The browser stays open when Chrome's profile is reused later.
        pass


if __name__ == "__main__":
    sys.exit(main())
