"""file_sync_task records its run on the Job named by its queue id, so a retry after a
crash finds the same Job."""
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from yaffo.tasks.implementations.file_sync import file_sync_task
from yaffo.lib.db import db
from yaffo.lib.db.models import ApplicationSettings, Job, JOB_STATUS_FAILED
from yaffo.lib.indexing.file_sync import FILE_SYNC_JOB
from yaffo.taskq import TaskContext

pytestmark = pytest.mark.unit


def test_a_run_and_its_retry_share_the_job_named_by_the_queue_id(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    db.metadata.create_all(engine)
    sessions = sessionmaker(engine)
    with sessions() as session:
        session.add(ApplicationSettings(name="thumbnail_dir", type="string", value=str(tmp_path / "thumbs")))
        session.commit()
    task = TaskContext("queue-id", sessions)

    file_sync_task(None, [str(tmp_path / "not-connected")], task=task)
    file_sync_task(None, [str(tmp_path / "not-connected")], task=task)

    with sessions() as session:
        job = session.query(Job).one()
        assert (job.id, job.name, job.status) == ("queue-id", FILE_SYNC_JOB, JOB_STATUS_FAILED)
        assert "not-connected" in job.error  # the scope argument was used
    engine.dispose()
