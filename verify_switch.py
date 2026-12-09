"""Live regression check: both shows use the existing CGV seat page."""

from unittest.mock import patch

import watch

driver = watch.connect_chrome()
assert driver.current_url.endswith("/cnm/selectVisitorCnt"), driver.current_url
with patch.object(watch, "choose_date", side_effect=AssertionError("Returned to the date page")):
    for day, start in watch.SHOWS:
        watch.scan_show(driver, day, start, dry_run=True)
        assert driver.current_url.endswith("/cnm/selectVisitorCnt"), driver.current_url
print("PASS: both showtimes checked without returning to date selection")
