"""Builders the entry points share. Importing this module creates no engine or session;
each process calls the builders from its own `build()` in `yaffo/entrypoints/`."""
import logging
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

# Importing yaffo.lib.db also registers the SQLite settings (WAL, busy_timeout, synchronous)
# that every engine in the process gets on connect.
from yaffo.lib.db import log_slow_queries


def create_app_engine(db_path: Path, logger: logging.Logger) -> Engine:
    """An engine on the app database. Its slow queries, if [database] slow_query_ms is
    set, go to `logger`."""
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        pool_pre_ping=True,
    )
    log_slow_queries(engine, logger)
    return engine


def create_session_factory(db_path: Path, logger: logging.Logger) -> sessionmaker[Session]:
    """A session factory with its own engine on the app database."""
    return sessionmaker(create_app_engine(db_path, logger))
