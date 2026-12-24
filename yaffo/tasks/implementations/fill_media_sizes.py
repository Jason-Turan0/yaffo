from yaffo.lib.indexing.media_sizes import fill_media_sizes
from yaffo.lib.logging_config import get_logger
from yaffo.lib.task_queue import task_queue
from yaffo.lib.task_refs import FILL_MEDIA_SIZES
from yaffo.taskq import TaskContext

logger = get_logger(__name__)


@task_queue.implements(FILL_MEDIA_SIZES)
def fill_media_sizes_task(*, task: TaskContext) -> None:
    """Replay-safe: a requeued run only finds the photos still without a size."""
    with task.session_factory() as session:
        logger.info("Stored the size of %s photos", fill_media_sizes(session))
