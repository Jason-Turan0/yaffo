from pathlib import Path

from sqlalchemy.orm import Session

from yaffo.lib.db.models import ApplicationSettings

SHARED_DOWNLOAD_DIR_SETTING = "shared_download_dir"
SHOW_PAGES_BAR_SETTING = "show_pages_bar"


def get_show_pages_bar(session: Session) -> bool:
    setting = session.query(ApplicationSettings).filter_by(name=SHOW_PAGES_BAR_SETTING).first()
    return setting is not None and setting.value == "true"


def set_show_pages_bar(session: Session, visible: bool) -> None:
    setting = session.query(ApplicationSettings).filter_by(name=SHOW_PAGES_BAR_SETTING).first()
    value = "true" if visible else "false"
    if setting is None:
        session.add(ApplicationSettings(name=SHOW_PAGES_BAR_SETTING, type="string", value=value))
    else:
        setting.value = value
    session.commit()


def get_thumbnail_dir(session: Session) -> Path | None:
    setting = session.query(ApplicationSettings).filter_by(name="thumbnail_dir").first()
    if setting and setting.value:
        return Path(setting.value)
    return None


def get_shared_download_dir(session: Session) -> Path | None:
    setting = session.query(ApplicationSettings).filter_by(name=SHARED_DOWNLOAD_DIR_SETTING).first()
    if setting and setting.value:
        return Path(setting.value)
    return None


def set_shared_download_dir(session: Session, directory: Path) -> None:
    setting = session.query(ApplicationSettings).filter_by(name=SHARED_DOWNLOAD_DIR_SETTING).first()
    value = str(directory)
    if setting is None:
        session.add(ApplicationSettings(name=SHARED_DOWNLOAD_DIR_SETTING, type="string", value=value))
    else:
        setting.value = value
    session.commit()
