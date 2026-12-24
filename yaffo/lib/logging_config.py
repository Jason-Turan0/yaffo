"""Where log lines go. Modules only ask for a logger; each process chooses its file, once,
by calling `configure_logging` from its entry point. Until then nothing is opened, so tests
and scripts write no log files."""
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from yaffo.lib.common import ROOT_DIR
from yaffo.lib.config import get as get_config, get_int as get_config_int

LOG_FORMAT = '%(asctime)s - %(process)d - %(name)s - %(filename)s:%(lineno)d - %(levelname)s - %(message)s'
DATE_FORMAT = '%Y-%m-%d %H:%M:%S'

WEB_LOG_FILE = ROOT_DIR / "yaffo.log"
BACKGROUND_TASKS_LOG_FILE = ROOT_DIR / "background_tasks.log"  # the task host and its workers
WATCHER_LOG_FILE = ROOT_DIR / "watcher.log"
LOG_FILES = (WEB_LOG_FILE, BACKGROUND_TASKS_LOG_FILE, WATCHER_LOG_FILE)

_APP_LOGGER = "yaffo"  # the parent of every module's logger


def get_logger(name: str) -> logging.Logger:
    """The logger for a module; pass `__name__`. A module run with `python -m` is named
    `__main__`, so it is given a name under `yaffo` to reach the same handlers."""
    return logging.getLogger(f"{_APP_LOGGER}.__main__" if name == "__main__" else name)


def configure_logging(log_file: Path) -> None:
    """Send this process's log lines to `log_file` and the console.

    The level, file size and number of old files come from config.toml ([logging]).
    Calling it again replaces the earlier setup.
    """
    # An unknown level name falls back to INFO.
    level = getattr(logging, str(get_config("logging", "level", "INFO")).upper(), logging.INFO)
    formatter = logging.Formatter(LOG_FORMAT, DATE_FORMAT)
    logger = logging.getLogger(_APP_LOGGER)
    for old in list(logger.handlers):
        logger.removeHandler(old)
        old.close()
    for handler in (
        RotatingFileHandler(
            log_file,
            maxBytes=get_config_int("logging", "max_file_mb", 5) * 1024 * 1024,
            backupCount=get_config_int("logging", "backup_count", 3, minimum=0),
        ),
        logging.StreamHandler(sys.stdout),
    ):
        handler.setLevel(level)
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
