"""Live regression check: every configured show uses the existing CGV seat page."""

from unittest.mock import patch

import watch

driver = watch.connect_chrome()
assert driver.current_url.endswith("/cnm/selectVisitorCnt"), driver.current_url
active = [t for t in watch.CFG.times if watch.show_is_future(t)]
with patch.object(watch, "choose_date", side_effect=AssertionError("Returned to the date page")):
    for start in active:
        watch.scan_show(driver, start, active[0], dry_run=True, bounce=len(active) == 1)
        assert driver.current_url.endswith("/cnm/selectVisitorCnt"), driver.current_url
print(f"PASS: {len(active)} showtime(s) checked without returning to date selection")
