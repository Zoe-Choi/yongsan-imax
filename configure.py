"""Interactively edit config.toml (cinema, movie, date, times, seats).

Press Enter to keep the value shown in [brackets].
"""

import json
import re
import sys
import tomllib
from datetime import date
from pathlib import Path

ROOT = Path(__file__).parent
CONFIG_FILE = ROOT / "config.toml"


def ask(prompt: str, current: str, check=None, hint: str = "") -> str:
    if hint:
        print(f"  ({hint})")
    while True:
        value = input(f"{prompt} [{current}]: ").strip()
        if not value:
            value = current
        if value == "-":
            value = ""
        error = check(value) if check else None
        if not error:
            return value
        print(f"  !! {error}")


def check_site(v):
    return None if v.isdigit() else "숫자만 입력 (예: 0013)"


def check_date(v):
    try:
        d = date.fromisoformat(v)
    except ValueError:
        return "YYYY-MM-DD 형식 (예: 2026-12-19)"
    return "오늘 이후 날짜여야 합니다" if d < date.today() else None


def split_times(v):
    return [t.strip() for t in re.split(r"[,\s]+", v) if t.strip()]


def check_times(v):
    times = split_times(v)
    if not times:
        return "시간을 하나 이상 입력"
    bad = [t for t in times if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t)]
    return f"HH:MM 형식이 아님: {bad}" if bad else None


def check_rows(v):
    ok = all(re.fullmatch(r"[A-Za-z](-[A-Za-z])?", p) for p in v.replace(" ", "").split(",") if p)
    return None if v and ok else "예: F-J 또는 F,G,H"


def check_numbers(v):
    return None if re.fullmatch(r"\s*\d+\s*-\s*\d+\s*", v) else "예: 16-29"


def check_pref(v):
    rows = [r.strip() for r in v.split(",") if r.strip()]
    return None if all(re.fullmatch(r"[A-Za-z]", r) for r in rows) else "예: H,G (비우려면 -)"


def check_center(v):
    if not v:
        return None
    try:
        float(v)
    except ValueError:
        return "숫자 (예: 22.5) 또는 - (범위 중간값 사용)"
    return None


def check_float(v):
    try:
        return None if float(v) >= 0 else "0 이상"
    except ValueError:
        return "숫자"


def q(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def main() -> int:
    cur = tomllib.loads(CONFIG_FILE.read_text(encoding="utf-8")) if CONFIG_FILE.exists() else {}
    c, m, s, st, t = (cur.get(k, {}) for k in ("cinema", "movie", "show", "seats", "timing"))

    print("CGV 좌석 감시 설정  (Enter = 그대로, '-' = 비우기)\n")
    print("[영화관]")
    site_no = ask("극장 코드 siteNo", c.get("site_no", "0013"), check_site,
                  "cgv.co.kr 예매 화면에서 극장을 고른 뒤 주소창의 siteNo=값. 용산아이파크몰 = 0013")
    name = ask("극장 이름", c.get("name", ""), lambda v: None if v else "필수",
               "좌석 화면에 보이는 이름 그대로, 예: 용산아이파크몰")
    screen = ask("상영관 이름", c.get("screen", ""), hint="예: IMAX관, 4DX관. 확인 안 하려면 -")
    showtime_filter = ask("상영시간 버튼 구분 글자", c.get("showtime_filter", ""),
                          hint="같은 시간대 다른 상영관과 구분할 글자, 예: 용산 IMAX는 624석. 없으면 -")

    print("\n[영화]")
    title = ask("영화 제목", m.get("title", ""), lambda v: None if v else "필수",
                "극장 예매 화면에 보이는 제목 그대로, 예: 듄-파트 3")
    fmt = ask("상영 형식", m.get("format", ""),
              hint="좌석 화면 제목 괄호 안 글자, 예: IMAX LASER 2D. 확인 안 하려면 -")

    print("\n[날짜 / 시간]")
    show_date = ask("날짜", s.get("date", ""), check_date, "예: 2026-12-19")
    times = split_times(ask("시간 (여러 개는 쉼표)", ", ".join(s.get("times", [])), check_times,
                            "예: 10:05, 13:10"))

    print("\n[좌석]")
    rows = ask("감시할 열", st.get("rows", "F-J"), check_rows).upper()
    numbers = ask("감시할 번호 범위", st.get("numbers", "16-29"), check_numbers)
    pref = ask("우선 열 (앞이 우선)", ",".join(st.get("preferred_rows", [])), check_pref, "예: H,G")
    pref_rows = [r.strip().upper() for r in pref.split(",") if r.strip()]
    center = ask("가운데 기준 번호", str(st.get("center", "")), check_center, "비우면(-) 번호 범위 중간값")

    print("\n[간격]")
    imin = float(ask("회차 전환 최소 대기(초)", str(t.get("interval_min", 0.5)), check_float))
    imax = float(ask("회차 전환 최대 대기(초)", str(t.get("interval_max", 1.2)), check_float))
    imin, imax = min(imin, imax), max(imin, imax)

    # Keep [[seats.extra]] zones (not asked here) when rewriting the file.
    extra = "".join(
        f'\n[[seats.extra]]\nrows = {q(str(z["rows"]))}\nnumbers = {q(str(z["numbers"]))}\n'
        for z in st.get("extra", [])
    )

    text = f"""# CGV 좌석 감시 설정. configure.bat 으로 다시 바꿀 수 있습니다.
# 바꾼 뒤에는 stop.bat -> start.bat 으로 다시 시작해야 적용됩니다.

[cinema]
site_no = {q(site_no)}
name = {q(name)}
screen = {q(screen)}
showtime_filter = {q(showtime_filter)}

[movie]
title = {q(title)}
format = {q(fmt)}

[show]
date = {q(show_date)}
times = [{", ".join(q(x) for x in times)}]

[seats]
rows = {q(rows)}
numbers = {q(numbers)}
preferred_rows = [{", ".join(q(x) for x in pref_rows)}]
center = {q(center)}
{extra}
[timing]
interval_min = {imin:g}
interval_max = {imax:g}
"""
    tomllib.loads(text)  # sanity check before overwriting
    CONFIG_FILE.write_text(text, encoding="utf-8")
    print(f"\n저장했습니다: {CONFIG_FILE}")
    print("감시 중이었다면 stop.bat -> start.bat 으로 다시 시작하세요.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print("\n취소했습니다. config.toml 은 바뀌지 않았습니다.")
        sys.exit(1)
