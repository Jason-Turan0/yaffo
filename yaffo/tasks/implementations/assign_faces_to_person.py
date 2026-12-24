from sqlalchemy.orm import Session

from yaffo.lib.db.models import FACE_STATUS_PROCESSING, FACE_STATUS_UNASSIGNED, Face
from yaffo.lib.faces.assignment import assign_faces_to_person_now
from yaffo.lib.logging_config import get_logger
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import ASSIGN_FACES_TO_PERSON
from yaffo.taskq import TaskContext

logger = get_logger(__name__, 'background_tasks')


@task_queue.implements(ASSIGN_FACES_TO_PERSON)
def assign_faces_to_person(person_id: int, face_ids: list[int], *, task: TaskContext) -> None:
    """Background task to assign faces to a person.

    The assign route marks the faces PROCESSING before queueing this. If the task
    fails, those faces go back to UNASSIGNED -- otherwise they sit in PROCESSING
    forever, hidden from the Unassigned Faces screen -- and the exception is re-raised
    so the queue records the task as failed rather than done."""
    logger.debug(f"Starting assign_faces_to_person_task for person {person_id} with {len(face_ids)} faces")
    with task.session_factory() as session:
        try:
            assigned_count = assign_faces_to_person_now(session, person_id, face_ids)
            logger.debug(
                f"Finished assign_faces_to_person_task for person {person_id} "
                f"with {assigned_count} faces"
            )
        except Exception as e:
            logger.error("Failed to assign faces to person", exc_info=e)
            session.rollback()
            _release_processing_faces(session, face_ids)
            raise


def _release_processing_faces(session: Session, face_ids: list[int]) -> None:
    """Put faces this task left PROCESSING back to UNASSIGNED. Faces already ASSIGNED
    (the failure came after the commit) are left alone. Best-effort: a failure here
    is logged, never allowed to replace the original error."""
    try:
        session.query(Face).filter(
            Face.id.in_(face_ids), Face.status == FACE_STATUS_PROCESSING
        ).update({Face.status: FACE_STATUS_UNASSIGNED}, synchronize_session=False)
        session.commit()
    except Exception as e:
        session.rollback()
        logger.error("Failed to release PROCESSING faces after a failed assignment", exc_info=e)
