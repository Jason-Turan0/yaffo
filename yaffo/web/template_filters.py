from datetime import date, datetime, timezone
from enum import Enum
from numbers import Number
from typing import Union

from babel.dates import format_date as babel_format_date
from babel.dates import format_datetime as babel_format_datetime
from babel.dates import format_time as babel_format_time
from babel.numbers import format_decimal as babel_format_decimal
from babel.numbers import format_percent as babel_format_percent
from flask import has_app_context
from flask_babel import get_locale

from yaffo.lib.common import is_browser_playable_video
from yaffo.lib.i18n import DEFAULT_LOCALE
from yaffo.web.routes.utilities.index_failures import index_failure_message
from yaffo.web.routes.utilities.run_history import job_details, job_progress_text, problem_text, run_status


class DateFormat(Enum):
    DATE = "date"
    DATETIME = "datetime"
    TIME = "time"


DateValue = Union[date, datetime, str, None]
NumericValue = Union[Number, str, None]


def _locale() -> str:
    return str(get_locale()) if has_app_context() else DEFAULT_LOCALE


def _parse_datetime(value: DateValue) -> datetime | str | None:
    if not isinstance(value, str):
        return value
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return value


def format_date(
    value: DateValue,
    format_type: DateFormat = DateFormat.DATETIME,
    utc: bool = False,
) -> str:
    """Format camera-local values as-is and UTC application timestamps locally."""
    parsed = _parse_datetime(value)
    if parsed is None:
        return ""
    if isinstance(parsed, date) and not isinstance(parsed, datetime):
        return babel_format_date(parsed, format="medium", locale=_locale())
    if not isinstance(parsed, datetime):
        return str(parsed)

    display_value = parsed
    if utc:
        aware = parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
        display_value = aware.astimezone()

    if format_type is DateFormat.DATE:
        return babel_format_date(display_value.date(), format="medium", locale=_locale())
    if format_type is DateFormat.TIME:
        return babel_format_time(display_value, format="short", locale=_locale())
    return babel_format_datetime(display_value, format="medium", locale=_locale())


def utc_iso(value: DateValue) -> str:
    """Serialize a UTC application timestamp with an explicit offset for browser display."""
    parsed = _parse_datetime(value)
    if not isinstance(parsed, datetime):
        return ""
    aware = parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    return aware.isoformat()


def format_integer(value: NumericValue) -> str:
    if value is None:
        return ""
    return babel_format_decimal(
        value,
        format="#,##0",
        locale=_locale(),
        decimal_quantization=True,
    )


def format_decimal(value: NumericValue, digits: int = 2) -> str:
    if value is None:
        return ""
    safe_digits = max(0, int(digits))
    pattern = "#,##0" if safe_digits == 0 else f"#,##0.{('#' * safe_digits)}"
    return babel_format_decimal(
        value,
        format=pattern,
        locale=_locale(),
        decimal_quantization=True,
    )


def format_percent(value: NumericValue, digits: int = 0) -> str:
    if value is None:
        return ""
    safe_digits = max(0, int(digits))
    pattern = "#,##0%" if safe_digits == 0 else f"#,##0.{('0' * safe_digits)}%"
    return babel_format_percent(
        value,
        format=pattern,
        locale=_locale(),
        decimal_quantization=True,
    )


def format_coordinate(value: NumericValue, digits: int = 6) -> str:
    if value is None:
        return ""
    return f"{format_decimal(value, digits)}°"


def format_duration(seconds: Union[int, float, None]) -> str:
    """Format elapsed video time as M:SS or H:MM:SS."""
    if seconds is None:
        return ""
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{format_integer(hours)}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


# Query-string keys that address the page rather than narrow its contents: they
# must never light the "N filters applied" badge on a narrow-screen Filters
# button. Everything else in the URL got there from the filter form.
_NON_FILTER_QUERY_KEYS = frozenset({
    "page",
    "page-size",
    "view",
    "sort",
    "edit",
    "scope",
    "label",
    "media_dir_id",
    "device_id",
    "csrf_token",
})


def applied_filter_count(args) -> int:
    """How many distinct filters the current URL applies, for pages with their
    own filters (Faces, a person's faces). The gallery-panel pages count by
    filter control instead (filters.layout.applied_count).

    Shared by every page that renders `_sidebar.html`, so the badge means the
    same thing everywhere without each route computing its own tally. A
    multi-valued key (two people, three labels) counts once — the badge answers
    "how many filters are narrowing this view", not "how many values".

    `*-match-type` keys are modifiers on another filter (any/all), so they only
    count when the filter they modify is itself set, which it always is when
    they matter — hence they are skipped outright.
    """
    keys = set()
    for key in args.keys():
        if key in _NON_FILTER_QUERY_KEYS or key.endswith("-match-type"):
            continue
        if any(value.strip() for value in args.getlist(key) if isinstance(value, str)):
            keys.add(key)
    return len(keys)


def init_template_filters(app) -> None:
    app.add_template_global(run_status, "run_status")
    app.add_template_global(job_progress_text, "job_progress_text")
    app.add_template_global(problem_text, "problem_text")
    app.add_template_global(job_details, "job_details")
    app.add_template_global(index_failure_message, "index_failure_message")
    app.add_template_filter(format_duration, "format_duration")
    app.add_template_filter(format_integer, "format_integer")
    app.add_template_filter(format_decimal, "format_decimal")
    app.add_template_filter(format_percent, "format_percent")
    app.add_template_filter(format_coordinate, "format_coordinate")
    app.add_template_filter(utc_iso, "utc_iso")

    @app.template_filter("format_date")
    def format_date_filter(
        value: DateValue,
        format_type: str = "datetime",
        utc: bool = False,
    ) -> str:
        format_map = {
            "date": DateFormat.DATE,
            "datetime": DateFormat.DATETIME,
            "time": DateFormat.TIME,
        }
        fmt = format_map.get(format_type.lower(), DateFormat.DATETIME)
        return format_date(value, fmt, utc=utc)

    app.jinja_env.globals["DateFormat"] = DateFormat
    app.jinja_env.globals["is_browser_playable_video"] = is_browser_playable_video
    app.jinja_env.globals["applied_filter_count"] = applied_filter_count
