"""Short reads and writes that tasks make in a session of their own, apart from the one
their work is using: chiefly the status checks that tell a running task it was cancelled.
Pass the task's `task.session_factory`."""
from collections.abc import Callable
from pathlib import Path

from sqlalchemy.orm import Session

from yaffo.lib.app_settings import get_thumbnail_dir
from yaffo.lib.db.models import (
    ApplicationSettings, AssistantConversation, Automation, Job, JOB_STATUS_CANCELLED,
    PageVersion, PAGE_VERSION_STATUS_CANCELLED,
)
from yaffo.lib.db.repositories.job_repository import mark_job_stopped
from yaffo.lib.faces.face_analysis import DetectionSettings, load_detection_settings
from yaffo.lib.themes import _setting_name, _theme_from_json

SessionMaker = Callable[[], Session]


def get_job_status(session_factory: SessionMaker, job_id: str) -> str:
    """Get the current status of a job."""
    with session_factory() as session:
        job = session.query(Job).filter_by(id=job_id).first()
        return job.status if job is not None else JOB_STATUS_CANCELLED


def record_job_stopped(session_factory: SessionMaker, job_id: str) -> None:
    """Mark a job's work as ended, for a task that returns early because its job
    was cancelled before it started (see job_repository.mark_job_stopped)."""
    with session_factory() as session:
        mark_job_stopped(session, job_id)
        session.commit()


def get_current_detection_settings(session_factory: SessionMaker) -> DetectionSettings:
    """The saved face-detection settings, for a task to pass to the indexers."""
    with session_factory() as session:
        return load_detection_settings(session)


def get_current_thumbnail_dir(session_factory: SessionMaker) -> Path | None:
    """The saved thumbnail folder."""
    with session_factory() as session:
        return get_thumbnail_dir(session)


def get_version_status(session_factory: SessionMaker, version_id: int) -> str:
    """Current generation status of a page version -- the cancel signal the
    generate_page task polls between agent iterations. A missing version (deleted on
    cancel) reads as CANCELLED so the run stops."""
    with session_factory() as session:
        row = session.query(PageVersion.status).filter_by(id=version_id).first()
        return row[0] if row is not None else PAGE_VERSION_STATUS_CANCELLED


def get_automation_status(session_factory: SessionMaker, slug: str) -> str | None:
    """Current generation status of an automation -- the cancel signal the
    generate_automation task polls between agent iterations. A missing automation
    (deleted mid-run) reads as None so the run stops."""
    with session_factory() as session:
        row = session.query(Automation.status).filter_by(slug=slug).first()
        return row[0] if row is not None else None


def get_assistant_status(session_factory: SessionMaker, conversation_id: int) -> str | None:
    """Current status of an assistant conversation -- the cancel signal the
    assistant run polls between agent iterations. A deleted conversation reads as
    None so the run stops."""
    with session_factory() as session:
        row = session.query(AssistantConversation.status).filter_by(id=conversation_id).first()
        return row[0] if row is not None else None


def get_theme_status(session_factory: SessionMaker, slug: str) -> str:
    """Current generation status of a theme -- the cancel signal the
    generate_theme task polls between agent iterations. A missing theme (deleted on
    cancel) reads as CANCELLED so the run stops."""
    with session_factory() as session:
        row = (
            session.query(ApplicationSettings)
            .filter_by(name=_setting_name(slug))
            .first()
        )
        if row is not None:
            return _theme_from_json(row.value).status
        else:
            return PAGE_VERSION_STATUS_CANCELLED
