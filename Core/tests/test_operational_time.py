from datetime import datetime, timezone

from ahsan_os.operational_time import active_timezone, operational_date_for


def test_karachi_boundary():
    # 00:30 UTC is 05:30 in Karachi, so it belongs to the prior operational day.
    moment = datetime(2026, 9, 29, 0, 30, tzinfo=timezone.utc)
    assert operational_date_for(moment, "Asia/Karachi", 6).isoformat() == "2026-09-28"


def test_london_boundary_and_history_is_explicit():
    moment = datetime(2026, 10, 20, 4, 30, tzinfo=timezone.utc)
    assert operational_date_for(moment, "Europe/London", 6).isoformat() == "2026-10-19"
    assert active_timezone("Asia/Karachi", "Europe/London", datetime(2026, 10, 20).date(), moment) == "Europe/London"
    assert active_timezone("Asia/Karachi", "Europe/London", datetime(2026, 10, 19).date(), moment) == "Asia/Karachi"
