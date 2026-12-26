"""Behavioral tests for Wave 5 Phase W5-8: GTC Spring 2027 .ics & FedEx Shift Conflict Engine."""

from __future__ import annotations

from datetime import date, datetime, time, timezone

import pytest

from sub0.schedule_conflict_engine import (
    EASTERN_TZ,
    FlexShift,
    GTC_SPRING_2027_COURSES,
    WorkAheadBlockedError,
    assert_no_work_ahead,
    evaluate_shift_candidate,
    expand_gtc_courses_in_range,
    find_conflict_free_windows,
    parse_ics_events,
    pay_week_bounds,
    summarize_pay_week,
    unfold_ics_lines,
    validate_mercury_clock_window,
)


def test_gtc_spring_2027_courses_and_forbid_work_ahead() -> None:
    by_code = {c.code: c for c in GTC_SPRING_2027_COURSES}
    assert set(by_code) == {"CPT-209-W18", "CPT-127-W42", "ENG-101-W01", "SOC-101-W04"}

    assert by_code["CPT-209-W18"].weekday == 0
    assert by_code["CPT-209-W18"].start_time == time(19, 0)
    assert by_code["CPT-209-W18"].end_time == time(20, 55)

    assert by_code["CPT-127-W42"].weekday == 3
    assert by_code["CPT-127-W42"].start_time == time(9, 35)
    assert by_code["CPT-127-W42"].end_time == time(11, 30)

    assert by_code["ENG-101-W01"].forbid_working_ahead is True
    assert by_code["SOC-101-W04"].forbid_working_ahead is True

    with pytest.raises(WorkAheadBlockedError):
        assert_no_work_ahead(
            "ENG-101-W01",
            module_release_date=date(2027, 2, 15),
            planned_work_date=date(2027, 2, 10),
        )
    with pytest.raises(WorkAheadBlockedError):
        assert_no_work_ahead(
            "SOC-101-W04",
            module_release_date=date(2027, 3, 1),
            planned_work_date=date(2027, 2, 28),
        )
    # Same day or later is permitted.
    assert_no_work_ahead(
        "ENG-101-W01",
        module_release_date=date(2027, 2, 15),
        planned_work_date=date(2027, 2, 15),
    )


def test_unfold_ics_lines_rfc5545() -> None:
    raw = "BEGIN:VEVENT\r\nSUMMARY:CPT-209-W18 Computer\r\n  Systems Management\r\nEND:VEVENT\r\n"
    unfolded = unfold_ics_lines(raw)
    assert unfolded == [
        "BEGIN:VEVENT",
        "SUMMARY:CPT-209-W18 Computer Systems Management",
        "END:VEVENT",
    ]


def test_parse_ics_rrule_rdate_exdate_and_dst_transition() -> None:
    # Spans US DST spring-forward on 2027-03-14.
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "X-WR-TIMEZONE:America/New_York",
            "BEGIN:VEVENT",
            "UID:cpt209-spring2027",
            "SUMMARY:CPT-209-W18 Lecture",
            "DTSTART;TZID=America/New_York:20270308T190000",
            "DTEND;TZID=America/New_York:20270308T205500",
            "RRULE:FREQ=WEEKLY;BYDAY=MO;COUNT=3",
            "EXDATE;TZID=America/New_York:20270315T190000",
            "RDATE;TZID=America/New_York:20270324T190000",
            "END:VEVENT",
            "END:VCALENDAR",
        ]
    )
    events = parse_ics_events(ics, range_start=date(2027, 3, 1), range_end=date(2027, 3, 31))
    dates = [e.start.date().isoformat() for e in events]
    assert dates == ["2027-03-08", "2027-03-22", "2027-03-24"]
    assert all(e.course_code == "CPT-209-W18" for e in events)
    # 2027-03-08 is EST (UTC-5), 2027-03-22 is EDT (UTC-4)
    assert events[0].start.utcoffset().total_seconds() == -5 * 3600
    assert events[1].start.utcoffset().total_seconds() == -4 * 3600


def test_parse_ics_utc_and_fall_back_dst() -> None:
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "BEGIN:VEVENT",
            "UID:utc-ev-1",
            "SUMMARY:UTC Sync Session",
            "DTSTART:20271108T000000Z",  # 2027-11-07 19:00 EST (after fall-back)
            "DURATION:PT1H30M",
            "END:VEVENT",
            "END:VCALENDAR",
        ]
    )
    events = parse_ics_events(ics)
    assert len(events) == 1
    assert events[0].start.date() == date(2027, 11, 7)
    assert events[0].start.hour == 19
    assert events[0].start.utcoffset().total_seconds() == -5 * 3600
    assert (events[0].end - events[0].start).total_seconds() == 5400


@pytest.mark.parametrize(
    ("d", "exp_start", "exp_end"),
    [
        (date(2027, 1, 14), date(2027, 1, 8), date(2027, 1, 14)),  # Thu -> end of prev Fri-Thu week
        (date(2027, 1, 15), date(2027, 1, 15), date(2027, 1, 21)),  # Fri -> start of new week
        (date(2027, 1, 18), date(2027, 1, 15), date(2027, 1, 21)),  # Mon
    ],
)
def test_pay_week_bounds_friday_to_thursday(d: date, exp_start: date, exp_end: date) -> None:
    start, end = pay_week_bounds(d)
    assert start == exp_start
    assert end == exp_end


def test_mercury_clock_window_5_min_grace() -> None:
    s_in = datetime(2027, 1, 18, 12, 0, tzinfo=EASTERN_TZ)
    s_out = datetime(2027, 1, 18, 17, 0, tzinfo=EASTERN_TZ)

    ok = validate_mercury_clock_window(
        s_in,
        datetime(2027, 1, 18, 11, 55, tzinfo=EASTERN_TZ),
        s_out,
        datetime(2027, 1, 18, 17, 5, tzinfo=EASTERN_TZ),
    )
    assert ok["ok"] is True

    bad = validate_mercury_clock_window(
        s_in,
        datetime(2027, 1, 18, 11, 54, tzinfo=EASTERN_TZ),
        s_out,
        datetime(2027, 1, 18, 17, 6, tzinfo=EASTERN_TZ),
    )
    assert bad["ok"] is False
    assert len(bad["issues"]) == 2


def test_evaluate_shift_detects_overlap_buffer_cap_and_rest() -> None:
    courses = expand_gtc_courses_in_range(date(2027, 1, 18), date(2027, 1, 22))
    # Monday CPT-209-W18 is 19:00-20:55

    overlap = evaluate_shift_candidate(
        FlexShift(
            "s-overlap",
            datetime(2027, 1, 18, 17, 0, tzinfo=EASTERN_TZ),
            datetime(2027, 1, 18, 22, 0, tzinfo=EASTERN_TZ),
        ),
        course_events=courses,
    )
    assert overlap["conflict_free"] is False
    assert any(c["code"] == "COURSE_OVERLAP" for c in overlap["conflicts"])

    buf = evaluate_shift_candidate(
        FlexShift(
            "s-buf",
            datetime(2027, 1, 18, 14, 0, tzinfo=EASTERN_TZ),
            datetime(2027, 1, 18, 18, 45, tzinfo=EASTERN_TZ),
        ),
        course_events=courses,
        pre_buffer_min=45,
        post_buffer_min=30,
    )
    assert any(c["code"] == "BUFFER_VIOLATION" for c in buf["conflicts"])

    cap = evaluate_shift_candidate(
        FlexShift(
            "s-8h",
            datetime(2027, 1, 19, 8, 0, tzinfo=EASTERN_TZ),
            datetime(2027, 1, 19, 16, 0, tzinfo=EASTERN_TZ),
        ),
        course_events=courses,
    )
    assert any(c["code"] == "EXCEEDS_8H_CAP" for c in cap["conflicts"])

    existing = [
        FlexShift(
            "s-prev",
            datetime(2027, 1, 19, 18, 0, tzinfo=EASTERN_TZ),
            datetime(2027, 1, 19, 23, 0, tzinfo=EASTERN_TZ),
        )
    ]
    rest = evaluate_shift_candidate(
        FlexShift(
            "s-next",
            datetime(2027, 1, 20, 5, 0, tzinfo=EASTERN_TZ),
            datetime(2027, 1, 20, 10, 0, tzinfo=EASTERN_TZ),
        ),
        course_events=courses,
        existing_shifts=existing,
    )
    assert any(c["code"] == "BELOW_MIN_REST" for c in rest["conflicts"])


def test_find_conflict_free_windows_respects_thursday_lecture() -> None:
    courses = expand_gtc_courses_in_range(date(2027, 1, 21), date(2027, 1, 21))
    windows = find_conflict_free_windows(date(2027, 1, 21), course_events=courses, slot_hours=5.0)
    assert len(windows) > 0
    # Thu CPT-127-W42 is 09:35-11:30; with 45m/30m buffer, no window should cross 09:05..12:15.
    for w in windows:
        ws = datetime.fromisoformat(w["start"])
        we = datetime.fromisoformat(w["end"])
        assert we <= datetime(2027, 1, 21, 9, 5, tzinfo=EASTERN_TZ) or ws >= datetime(
            2027, 1, 21, 12, 15, tzinfo=EASTERN_TZ
        )
        assert w["in_target_band"] is True


def test_summarize_pay_week_aggregates_hours_and_flags() -> None:
    courses = expand_gtc_courses_in_range(date(2027, 1, 15), date(2027, 1, 21))
    shifts = [
        FlexShift(
            "s1",
            datetime(2027, 1, 16, 10, 0, tzinfo=EASTERN_TZ),
            datetime(2027, 1, 16, 15, 0, tzinfo=EASTERN_TZ),
        ),
        FlexShift(
            "s2",
            datetime(2027, 1, 18, 12, 0, tzinfo=EASTERN_TZ),
            datetime(2027, 1, 18, 17, 0, tzinfo=EASTERN_TZ),
            actual_clock_in=datetime(2027, 1, 18, 12, 8, tzinfo=EASTERN_TZ),
        ),
        # Outside pay week (next Friday)
        FlexShift(
            "s-outside",
            datetime(2027, 1, 22, 10, 0, tzinfo=EASTERN_TZ),
            datetime(2027, 1, 22, 15, 0, tzinfo=EASTERN_TZ),
        ),
    ]
    summary = summarize_pay_week(date(2027, 1, 18), shifts=shifts, course_events=courses, hourly_rate_usd=18.0)
    assert summary["pay_week_start"] == "2027-01-15"
    assert summary["pay_week_end"] == "2027-01-21"
    assert summary["shift_count"] == 2
    assert summary["total_shift_hours"] == 10.0
    assert summary["course_session_count"] == 2
    assert summary["mercury_flags"] == ["s2"]
    assert summary["estimated_gross_usd"] == 180.0
    assert set(summary["async_forbid_work_ahead_courses"]) == {"ENG-101-W01", "SOC-101-W04"}


def test_parse_ics_daily_rrule_and_all_day_event() -> None:
    ics = "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "BEGIN:VEVENT",
            "UID:daily-study",
            "SUMMARY:Daily Python Drill",
            "DTSTART;VALUE=DATE:20270201",
            "RRULE:FREQ=DAILY;COUNT=3",
            "END:VEVENT",
            "END:VCALENDAR",
        ]
    )
    events = parse_ics_events(ics)
    assert len(events) == 3
    assert all(e.all_day for e in events)
    assert [e.start.date().isoformat() for e in events] == ["2027-02-01", "2027-02-02", "2027-02-03"]
