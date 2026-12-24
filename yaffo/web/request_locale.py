"""Which language a page is shown in. Separate from `yaffo.lib.i18n`, which every process
loads, because it reads the current request."""
from __future__ import annotations

from flask import has_request_context, request

from yaffo.lib.db import db
from yaffo.lib.i18n import DEFAULT_LOCALE, SUPPORTED_LOCALES, get_saved_locale, normalize_locale


def select_locale() -> str:
    """The saved language, else the browser's, else English."""
    saved = get_saved_locale(db.session)
    if saved:
        return saved
    # A lazy_gettext string (e.g. a built-in theme/automation label) can resolve in an
    # app context with no request — Accept-Language only applies when a request exists.
    if has_request_context():
        accepted = request.accept_languages.best_match(list(SUPPORTED_LOCALES))
        return normalize_locale(accepted) or DEFAULT_LOCALE
    return DEFAULT_LOCALE
