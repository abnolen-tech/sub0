"""GTC Spring 2027 Blackboard .ics & Allied Universal Flex-Shift Conflict Engine.

Wave 5 Phase W5-8 (Epics 43-48). Pure Python stdlib (zero tzdata dependency on Windows).
Features:
  - RFC 5545 .ics parser with line unfolding, RRULE, RDATE, EXDATE, X-WR-TIMEZONE
  - Built-in America/New_York DST tzinfo fallback (2nd Sun Mar -> 1st Sun Nov)
  - GTC Spring 2027 course schedule (CPT-209-W18, CPT-127-W42, ENG-101-W01, SOC-101-W04)
  - Hard forbid_working_ahead=True enforcement on async courses
  - Allied Universal FedEx flex-shift validator (4-6 hr target, <8 hr cap, Fri-Thu pay week,
    5-min Mercury clock-in/out grace window, prep/commute/rest buffers)
  - Conflict-free Claim-A-Shift window generator & pay-week summary
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from typing import Any, Iterable, Sequence

MERCURY_CLOCK_GRACE_MINUTES = 5
FEDEX_TARGET_MIN_HOURS = 4.0
FEDEX_TARGET_MAX_HOURS = 6.0
FEDEX_HARD_CAP_HOURS = 8.0
DEFAULT_PRE_BUFFER_MIN = 45
DEFAULT_POST_BUFFER_MIN = 30
DEFAULT_MIN_REST_HOURS = 8.0

_WEEKDAY_MAP: dict[str, int] = {
    "MO": 0,
    "TU": 1,
    "WE": 2,
    "TH": 3,
    "FR": 4,
    "SA": 5,
    "SU": 6,
}


class WorkAheadBlockedError(ValueError):
    """Raised when scheduling attempts to work ahead in a forbid_working_ahead course."""


def _nth_weekday_of_month(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    delta = (weekday - first.weekday()) % 7
    return first + timedelta(days=delta + 7 * (n - 1))


class _UsEasternTz(tzinfo):
    """Pure-stdlib US Eastern tzinfo (EST UTC-5 / EDT UTC-4) for Windows hosts without tzdata."""

    def _dst_bounds_local(self, year: int) -> tuple[datetime, datetime]:
        # 2nd Sunday of March at 02:00 local -> 1st Sunday of November at 02:00 local
        start = datetime.combine(_nth_weekday_of_month(year, 3, 6, 2), time(2, 0))
        end = datetime.combine(_nth_weekday_of_month(year, 11, 6, 1), time(2, 0))
        return start, end

    def dst(self, dt: datetime | None) -> timedelta:
        if dt is None:
            return timedelta(0)
        naive = dt.replace(tzinfo=None)
        start, end = self._dst_bounds_local(naive.year)
        if start <= naive < end:
            return timedelta(hours=1)
        return timedelta(0)

    def utcoffset(self, dt: datetime | None) -> timedelta:
        return timedelta(hours=-5) + self.dst(dt)

    def tzname(self, dt: datetime | None) -> str:
        return "EDT" if self.dst(dt) else "EST"

    def fromutc(self, dt: datetime) -> datetime:
        # Compare in UTC against exact transition instants:
        # Mar transition: 02:00 EST == 07:00 UTC
        # Nov transition: 02:00 EDT == 06:00 UTC
        naive_utc = dt.replace(tzinfo=None)
        start_local, end_local = self._dst_bounds_local(naive_utc.year)
        start_utc = start_local + timedelta(hours=5)
        end_utc = end_local + timedelta(hours=4)
        offset = timedelta(hours=-4) if start_utc <= naive_utc < end_utc else timedelta(hours=-5)
        return (naive_utc + offset).replace(tzinfo=self)


def get_eastern_tz() -> tzinfo:
    """Return ZoneInfo('America/New_York') when tzdata exists, else pure-stdlib Eastern tz."""
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo("America/New_York")
    except Exception:
        return _UsEasternTz()


EASTERN_TZ: tzinfo = get_eastern_tz()


def _resolve_tz(tzid: str | None, fallback_tz: tzinfo = EASTERN_TZ) -> tzinfo:
    if not tzid:
        return fallback_tz
    cleaned = tzid.strip().strip('"')
    if cleaned.upper() in {"UTC", "Z", "ETC/UTC", "GMT"}:
        return timezone.utc
    if cleaned in {"America/New_York", "US/Eastern", "Eastern Standard Time"}:
        return EASTERN_TZ
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(cleaned)
    except Exception:
        return fallback_tz


def unfold_ics_lines(raw_text: str) -> list[str]:
    """Unfold RFC 5545 folded lines (CRLF/LF followed by single space or tab)."""
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    unfolded: list[str] = []
    for line in normalized.split("\n"):
        if line.startswith((" ", "\t")) and unfolded:
            unfolded[-1] += line[1:]
        elif line != "":
            unfolded.append(line)
    return unfolded


def _parse_ics_prop(line: str) -> tuple[str, dict[str, str], str]:
    if ":" not in line:
        return line.upper(), {}, ""
    left, value = line.split(":", 1)
    parts = left.split(";")
    name = parts[0].strip().upper()
    params: dict[str, str] = {}
    for raw_param in parts[1:]:
        if "=" in raw_param:
            k, v = raw_param.split("=", 1)
            params[k.strip().upper()] = v.strip().strip('"')
    return name, params, value


def _parse_ics_datetime(value: str, params: dict[str, str], default_tz: tzinfo) -> tuple[datetime, bool]:
    """Parse RFC 5545 DATE or DATE-TIME value into timezone-aware Eastern datetime."""
    val = value.strip()
    is_date = params.get("VALUE", "").upper() == "DATE" or (len(val) == 8 and val.isdigit())
    if is_date:
        d = datetime.strptime(val[:8], "%Y%m%d").date()
        return datetime.combine(d, time(0, 0), tzinfo=default_tz), True
    if val.endswith("Z"):
        dt_utc = datetime.strptime(val[:-1], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
        return dt_utc.astimezone(EASTERN_TZ), False
    if len(val) == 15 and "T" in val:
        dt_local = datetime.strptime(val, "%Y%m%dT%H%M%S")
    else:
        dt_local = datetime.strptime(val[:13], "%Y%m%dT%H%M")
    src_tz = _resolve_tz(params.get("TZID"), default_tz)
    return dt_local.replace(tzinfo=src_tz).astimezone(EASTERN_TZ), False


def _parse_duration(dur_str: str) -> timedelta:
    m = re.match(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$", dur_str.strip())
    if not m:
        return timedelta(hours=1)
    days = int(m.group(1) or 0)
    hours = int(m.group(2) or 0)
    minutes = int(m.group(3) or 0)
    seconds = int(m.group(4) or 0)
    return timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)


def _parse_rrule(rrule_str: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for token in rrule_str.split(";"):
        if "=" not in token:
            continue
        k, v = token.split("=", 1)
        out[k.strip().upper()] = v.strip().upper()
    return out


@dataclass(frozen=True)
class CalendarOccurrence:
    """Expanded timezone-aware calendar event occurrence in America/New_York."""

    uid: str
    summary: str
    start: datetime
    end: datetime
    course_code: str | None = None
    all_day: bool = False
    source: str = "ics"


@dataclass(frozen=True)
class CourseSpec:
    """GTC Spring 2027 course schedule & academic guardrail definition."""

    code: str
    title: str
    modality: str  # "sync_online" | "async_online"
    weekday: int | None  # 0=Mon .. 6=Sun, None for async
    start_time: time | None
    end_time: time | None
    forbid_working_ahead: bool = False
    term_start: date = date(2027, 1, 11)
    term_end: date = date(2027, 5, 3)


GTC_SPRING_2027_COURSES: tuple[CourseSpec, ...] = (
    CourseSpec(
        code="CPT-209-W18",
        title="Computer Systems Management (CompTIA A+ V15)",
        modality="sync_online",
        weekday=0,  # Monday 7:00 PM - 8:55 PM ET
        start_time=time(19, 0),
        end_time=time(20, 55),
        forbid_working_ahead=False,
    ),
    CourseSpec(
        code="CPT-127-W42",
        title="Python Programming",
        modality="sync_online",
        weekday=3,  # Thursday 9:35 AM - 11:30 AM ET
        start_time=time(9, 35),
        end_time=time(11, 30),
        forbid_working_ahead=False,
    ),
    CourseSpec(
        code="ENG-101-W01",
        title="English Composition I",
        modality="async_online",
        weekday=None,
        start_time=None,
        end_time=None,
        forbid_working_ahead=True,
    ),
    CourseSpec(
        code="SOC-101-W04",
        title="Introduction to Sociology",
        modality="async_online",
        weekday=None,
        start_time=None,
        end_time=None,
        forbid_working_ahead=True,
    ),
)

_COURSE_BY_CODE: dict[str, CourseSpec] = {c.code: c for c in GTC_SPRING_2027_COURSES}


def assert_no_work_ahead(
    course_code: str,
    *,
    module_release_date: date,
    planned_work_date: date,
) -> None:
    """Enforce hard forbid_working_ahead=True policy on async courses (ENG-101-W01, SOC-101-W04)."""
    spec = _COURSE_BY_CODE.get(course_code)
    if spec is not None and spec.forbid_working_ahead and planned_work_date < module_release_date:
        raise WorkAheadBlockedError(
            f"{course_code} has forbid_working_ahead=True; cannot schedule module releasing "
            f"{module_release_date.isoformat()} on {planned_work_date.isoformat()}."
        )


def expand_gtc_courses_in_range(
    window_start: date,
    window_end: date,
    *,
    courses: Sequence[CourseSpec] = GTC_SPRING_2027_COURSES,
) -> list[CalendarOccurrence]:
    """Expand synchronous GTC Spring 2027 lectures within [window_start, window_end]."""
    out: list[CalendarOccurrence] = []
    cur = window_start
    while cur <= window_end:
        for spec in courses:
            if spec.weekday is None or spec.start_time is None or spec.end_time is None:
                continue
            if not (spec.term_start <= cur <= spec.term_end):
                continue
            if cur.weekday() == spec.weekday:
                st = datetime.combine(cur, spec.start_time, tzinfo=EASTERN_TZ)
                en = datetime.combine(cur, spec.end_time, tzinfo=EASTERN_TZ)
                out.append(
                    CalendarOccurrence(
                        uid=f"gtc-{spec.code}-{cur.isoformat()}",
                        summary=f"{spec.code} {spec.title}",
                        start=st,
                        end=en,
                        course_code=spec.code,
                        source="gtc_catalog",
                    )
                )
        cur += timedelta(days=1)
    out.sort(key=lambda o: (o.start, o.uid))
    return out


def parse_ics_events(
    ics_text: str,
    *,
    range_start: date | None = None,
    range_end: date | None = None,
) -> list[CalendarOccurrence]:
    """Parse RFC 5545 .ics calendar expanding RRULE, RDATE, EXDATE in America/New_York."""
    lines = unfold_ics_lines(ics_text)
    cal_tz: tzinfo = EASTERN_TZ
    raw_events: list[list[tuple[str, dict[str, str], str]]] = []
    cur_event: list[tuple[str, dict[str, str], str]] | None = None

    for line in lines:
        name, params, value = _parse_ics_prop(line)
        if name == "BEGIN" and value.upper() == "VEVENT":
            cur_event = []
            continue
        if name == "END" and value.upper() == "VEVENT":
            if cur_event is not None:
                raw_events.append(cur_event)
            cur_event = None
            continue
        if cur_event is None:
            if name == "X-WR-TIMEZONE":
                cal_tz = _resolve_tz(value, EASTERN_TZ)
        else:
            cur_event.append((name, params, value))

    occurrences: list[CalendarOccurrence] = []
    for idx, props in enumerate(raw_events):
        uid = f"event-{idx}"
        summary = "Untitled Event"
        dtstart: datetime | None = None
        dtend: datetime | None = None
        all_day = False
        duration: timedelta | None = None
        rrule: dict[str, Any] | None = None
        rdates: list[datetime] = []
        exdates: set[datetime] = set()

        for name, params, value in props:
            if name == "UID":
                uid = value.strip()
            elif name == "SUMMARY":
                summary = value.replace("\\,", ",").replace("\\;", ";").strip()
            elif name == "DTSTART":
                dtstart, all_day = _parse_ics_datetime(value, params, cal_tz)
            elif name == "DTEND":
                dtend, _ = _parse_ics_datetime(value, params, cal_tz)
            elif name == "DURATION":
                duration = _parse_duration(value)
            elif name == "RRULE":
                rrule = _parse_rrule(value)
            elif name == "RDATE":
                for item in value.split(","):
                    if item.strip():
                        rd, _ = _parse_ics_datetime(item.strip(), params, cal_tz)
                        rdates.append(rd)
            elif name == "EXDATE":
                for item in value.split(","):
                    if item.strip():
                        ex, _ = _parse_ics_datetime(item.strip(), params, cal_tz)
                        exdates.add(ex)

        if dtstart is None:
            continue
        if dtend is not None:
            span = dtend - dtstart
        elif duration is not None:
            span = duration
        else:
            span = timedelta(days=1) if all_day else timedelta(hours=1)

        eff_start = range_start or dtstart.date()
        eff_end = range_end or (dtstart.date() + timedelta(days=140))

        starts: list[datetime] = []
        if rrule is None:
            starts.append(dtstart)
        else:
            freq = rrule.get("FREQ", "")
            interval = max(1, int(rrule.get("INTERVAL", "1")))
            count_limit = int(rrule["COUNT"]) if "COUNT" in rrule else None
            until_dt: datetime | None = None
            if "UNTIL" in rrule:
                until_dt, _ = _parse_ics_datetime(rrule["UNTIL"], {}, cal_tz)
                if len(rrule["UNTIL"]) == 8:
                    until_dt = until_dt.replace(hour=23, minute=59, second=59)

            byday_raw = [d.strip() for d in rrule.get("BYDAY", "").split(",") if d.strip()]
            bydays = [_WEEKDAY_MAP[d[-2:]] for d in byday_raw if d[-2:] in _WEEKDAY_MAP]
            emitted = 0
            local_time = dtstart.timetz().replace(tzinfo=None)

            if freq == "DAILY":
                cur_d = dtstart.date()
                while cur_d <= eff_end:
                    cand = datetime.combine(cur_d, local_time, tzinfo=EASTERN_TZ)
                    if until_dt is not None and cand > until_dt:
                        break
                    if count_limit is not None and emitted >= count_limit:
                        break
                    starts.append(cand)
                    emitted += 1
                    cur_d += timedelta(days=interval)
            elif freq == "WEEKLY":
                target_days = sorted(set(bydays)) if bydays else [dtstart.weekday()]
                week_monday = dtstart.date() - timedelta(days=dtstart.weekday())
                while week_monday <= eff_end + timedelta(days=6):
                    stop = False
                    for wd in target_days:
                        cand_d = week_monday + timedelta(days=wd)
                        if cand_d < dtstart.date():
                            continue
                        cand = datetime.combine(cand_d, local_time, tzinfo=EASTERN_TZ)
                        if until_dt is not None and cand > until_dt:
                            stop = True
                            break
                        if count_limit is not None and emitted >= count_limit:
                            stop = True
                            break
                        starts.append(cand)
                        emitted += 1
                    if stop:
                        break
                    week_monday += timedelta(weeks=interval)
            else:
                starts.append(dtstart)

        starts.extend(rdates)
        exdate_keys = {e.astimezone(timezone.utc).replace(second=0, microsecond=0) for e in exdates}
        seen_keys: set[datetime] = set()
        code_match = re.search(r"\b([A-Z]{3}-\d{3}-W\d{2})\b", summary)
        course_code = code_match.group(1) if code_match else None

        for st in sorted(starts):
            norm_key = st.astimezone(timezone.utc).replace(second=0, microsecond=0)
            if norm_key in exdate_keys or norm_key in seen_keys:
                continue
            seen_keys.add(norm_key)
            if st.date() < eff_start or st.date() > eff_end:
                continue
            occurrences.append(
                CalendarOccurrence(
                    uid=f"{uid}@{st.strftime('%Y%m%dT%H%M')}",
                    summary=summary,
                    start=st,
                    end=st + span,
                    course_code=course_code,
                    all_day=all_day,
                    source="ics",
                )
            )

    occurrences.sort(key=lambda o: (o.start, o.uid))
    return occurrences


@dataclass(frozen=True)
class FlexShift:
    """Allied Universal FedEx flex-shift record."""

    shift_id: str
    start: datetime
    end: datetime
    site: str = "FedEx Ground Hub"
    actual_clock_in: datetime | None = None
    actual_clock_out: datetime | None = None

    @property
    def duration_hours(self) -> float:
        return round((self.end - self.start).total_seconds() / 3600.0, 2)


def pay_week_bounds(dt: datetime | date) -> tuple[date, date]:
    """Return (Friday start, Thursday end) of the Allied Universal pay week containing `dt`."""
    d = dt.date() if isinstance(dt, datetime) else dt
    days_since_fri = (d.weekday() - 4) % 7
    week_start = d - timedelta(days=days_since_fri)
    week_end = week_start + timedelta(days=6)
    return week_start, week_end


def validate_mercury_clock_window(
    scheduled_start: datetime,
    actual_clock_in: datetime | None,
    scheduled_end: datetime,
    actual_clock_out: datetime | None,
    *,
    grace_minutes: int = MERCURY_CLOCK_GRACE_MINUTES,
) -> dict[str, Any]:
    """Verify clock-in/out timestamps fall inside the +/- 5-minute Mercury portal window."""
    issues: list[str] = []
    in_delta_min: float | None = None
    out_delta_min: float | None = None

    if actual_clock_in is not None:
        in_delta_min = round((actual_clock_in - scheduled_start).total_seconds() / 60.0, 2)
        if abs(in_delta_min) > grace_minutes:
            issues.append(
                f"Clock-in offset {in_delta_min:+.1f} min exceeds +/-{grace_minutes} min Mercury window."
            )
    if actual_clock_out is not None:
        out_delta_min = round((actual_clock_out - scheduled_end).total_seconds() / 60.0, 2)
        if abs(out_delta_min) > grace_minutes:
            issues.append(
                f"Clock-out offset {out_delta_min:+.1f} min exceeds +/-{grace_minutes} min Mercury window."
            )

    return {
        "ok": len(issues) == 0,
        "grace_minutes": grace_minutes,
        "clock_in_delta_min": in_delta_min,
        "clock_out_delta_min": out_delta_min,
        "issues": issues,
    }


def _intervals_overlap(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    return a_start < b_end and b_start < a_end


def evaluate_shift_candidate(
    candidate: FlexShift,
    *,
    course_events: Sequence[CalendarOccurrence],
    existing_shifts: Sequence[FlexShift] = (),
    pre_buffer_min: int = DEFAULT_PRE_BUFFER_MIN,
    post_buffer_min: int = DEFAULT_POST_BUFFER_MIN,
    min_rest_hours: float = DEFAULT_MIN_REST_HOURS,
    max_shift_hours: float = FEDEX_HARD_CAP_HOURS,
) -> dict[str, Any]:
    """Evaluate a candidate FedEx flex shift against courses, caps, buffers, and rest rules."""
    conflicts: list[dict[str, str]] = []
    dur_h = candidate.duration_hours
    if dur_h <= 0:
        conflicts.append({"code": "INVALID_DURATION", "detail": "Shift end must be after start."})
    if dur_h >= max_shift_hours:
        conflicts.append(
            {
                "code": "EXCEEDS_8H_CAP",
                "detail": f"Shift {dur_h:.2f}h violates strict <{max_shift_hours:.1f}h cap.",
            }
        )

    buffered_start = candidate.start - timedelta(minutes=pre_buffer_min)
    buffered_end = candidate.end + timedelta(minutes=post_buffer_min)

    for ev in course_events:
        if ev.all_day:
            continue
        if _intervals_overlap(candidate.start, candidate.end, ev.start, ev.end):
            conflicts.append(
                {
                    "code": "COURSE_OVERLAP",
                    "detail": f"Overlaps {ev.summary} ({ev.start.strftime('%a %H:%M')}-{ev.end.strftime('%H:%M')}).",
                }
            )
        elif _intervals_overlap(buffered_start, buffered_end, ev.start, ev.end):
            conflicts.append(
                {
                    "code": "BUFFER_VIOLATION",
                    "detail": (
                        f"Violates {pre_buffer_min}m/{post_buffer_min}m buffer around {ev.summary}."
                    ),
                }
            )

    min_rest = timedelta(hours=min_rest_hours)
    for other in existing_shifts:
        if other.shift_id == candidate.shift_id:
            continue
        if _intervals_overlap(candidate.start, candidate.end, other.start, other.end):
            conflicts.append(
                {"code": "SHIFT_OVERLAP", "detail": f"Overlaps existing shift {other.shift_id}."}
            )
        else:
            gap_before = (candidate.start - other.end) if candidate.start >= other.end else None
            gap_after = (other.start - candidate.end) if other.start >= candidate.end else None
            if (gap_before is not None and gap_before < min_rest) or (
                gap_after is not None and gap_after < min_rest
            ):
                conflicts.append(
                    {
                        "code": "BELOW_MIN_REST",
                        "detail": f"Less than {min_rest_hours:.1f}h rest from shift {other.shift_id}.",
                    }
                )

    mercury = validate_mercury_clock_window(
        candidate.start,
        candidate.actual_clock_in,
        candidate.end,
        candidate.actual_clock_out,
    )
    if not mercury["ok"]:
        for issue in mercury["issues"]:
            conflicts.append({"code": "MERCURY_CLOCK_VIOLATION", "detail": issue})

    in_target_band = FEDEX_TARGET_MIN_HOURS <= dur_h <= FEDEX_TARGET_MAX_HOURS
    pw_start, pw_end = pay_week_bounds(candidate.start)
    return {
        "shift_id": candidate.shift_id,
        "duration_hours": dur_h,
        "in_target_band": in_target_band,
        "pay_week_start": pw_start.isoformat(),
        "pay_week_end": pw_end.isoformat(),
        "mercury_window": mercury,
        "conflict_free": len(conflicts) == 0,
        "conflicts": conflicts,
    }


def find_conflict_free_windows(
    day: date,
    *,
    course_events: Sequence[CalendarOccurrence],
    existing_shifts: Sequence[FlexShift] = (),
    slot_hours: float = 5.0,
    day_start_hour: int = 6,
    day_end_hour: int = 23,
    step_minutes: int = 30,
    pre_buffer_min: int = DEFAULT_PRE_BUFFER_MIN,
    post_buffer_min: int = DEFAULT_POST_BUFFER_MIN,
    min_rest_hours: float = DEFAULT_MIN_REST_HOURS,
) -> list[dict[str, Any]]:
    """Enumerate conflict-free Claim-A-Shift candidate windows on a given date."""
    if not (0 < slot_hours < FEDEX_HARD_CAP_HOURS):
        raise ValueError(f"slot_hours must be > 0 and < {FEDEX_HARD_CAP_HOURS}.")
    start_dt = datetime.combine(day, time(day_start_hour, 0), tzinfo=EASTERN_TZ)
    limit_dt = datetime.combine(day, time(day_end_hour, 0), tzinfo=EASTERN_TZ)
    dur = timedelta(hours=slot_hours)
    step = timedelta(minutes=max(15, int(step_minutes)))
    windows: list[dict[str, Any]] = []
    cur = start_dt
    idx = 0
    while cur + dur <= limit_dt:
        idx += 1
        cand = FlexShift(shift_id=f"cand-{day.isoformat()}-{idx}", start=cur, end=cur + dur)
        ev = evaluate_shift_candidate(
            cand,
            course_events=course_events,
            existing_shifts=existing_shifts,
            pre_buffer_min=pre_buffer_min,
            post_buffer_min=post_buffer_min,
            min_rest_hours=min_rest_hours,
        )
        if ev["conflict_free"]:
            windows.append(
                {
                    "start": cur.isoformat(),
                    "end": (cur + dur).isoformat(),
                    "duration_hours": slot_hours,
                    "in_target_band": ev["in_target_band"],
                    "pay_week_start": ev["pay_week_start"],
                }
            )
        cur += step
    return windows


def summarize_pay_week(
    reference_date: date,
    *,
    shifts: Iterable[FlexShift],
    course_events: Sequence[CalendarOccurrence] = (),
    hourly_rate_usd: float | None = None,
) -> dict[str, Any]:
    """Summarize Allied Universal Fri-to-Thu pay week hours, conflicts, and course load."""
    pw_start, pw_end = pay_week_bounds(reference_date)
    week_shifts = [s for s in shifts if pw_start <= s.start.date() <= pw_end]
    week_courses = [e for e in course_events if pw_start <= e.start.date() <= pw_end and not e.all_day]
    total_hours = round(sum(s.duration_hours for s in week_shifts), 2)
    cap_violations = [s.shift_id for s in week_shifts if s.duration_hours >= FEDEX_HARD_CAP_HOURS]
    mercury_flags = [
        s.shift_id
        for s in week_shifts
        if not validate_mercury_clock_window(
            s.start, s.actual_clock_in, s.end, s.actual_clock_out
        )["ok"]
    ]
    out: dict[str, Any] = {
        "pay_week_start": pw_start.isoformat(),
        "pay_week_end": pw_end.isoformat(),
        "shift_count": len(week_shifts),
        "total_shift_hours": total_hours,
        "course_session_count": len(week_courses),
        "cap_violations": cap_violations,
        "mercury_flags": mercury_flags,
        "async_forbid_work_ahead_courses": [
            c.code for c in GTC_SPRING_2027_COURSES if c.forbid_working_ahead
        ],
    }
    if hourly_rate_usd is not None:
        out["estimated_gross_usd"] = round(total_hours * float(hourly_rate_usd), 2)
    return out
