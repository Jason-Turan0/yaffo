"""Reads and writes application settings: one ApplicationSettings row per setting,
holding text. A package declares each of its settings as a `Setting` next to the rules
for its value, so this module knows about none of them.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Generic, TypeVar

from sqlalchemy.orm import Session

from yaffo.lib.db.models import ApplicationSettings
from yaffo.lib.logging_config import get_logger

logger = get_logger(__name__)

T = TypeVar("T")


@dataclass(frozen=True)
class Setting(Generic[T]):
    """`parse` raises ValueError for text it can't read; the setting then has its
    default. Use an immutable `default`, because every reader shares it."""
    name: str
    type: str
    default: T
    parse: Callable[[str], T]
    serialize: Callable[[T], str]


def _row(session: Session, setting: Setting[T]) -> ApplicationSettings | None:
    return session.query(ApplicationSettings).filter_by(name=setting.name).first()


def get(session: Session, setting: Setting[T]) -> T:
    row = _row(session, setting)
    if row is None or row.value is None:
        return setting.default
    try:
        return setting.parse(row.value)
    except ValueError:
        logger.warning("Ignoring unreadable setting %s", setting.name)
        return setting.default


def save(session: Session, setting: Setting[T], value: T) -> None:
    """Store `value` and commit."""
    text = setting.serialize(value)
    row = _row(session, setting)
    if row is None:
        session.add(ApplicationSettings(name=setting.name, type=setting.type, value=text))
    else:
        row.value = text
    session.commit()


def clear(session: Session, setting: Setting[T]) -> None:
    """Forget the saved value, so the setting has its default again, and commit."""
    session.query(ApplicationSettings).filter_by(name=setting.name).delete()
    session.commit()
