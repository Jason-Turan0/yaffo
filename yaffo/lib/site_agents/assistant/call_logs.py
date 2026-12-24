"""Conversation-owned call-log locations and deletion. `logs` is `DataDir.assistant_logs`."""
from pathlib import Path
import shutil


def conversation_log_dir(logs: Path, conversation_id: int) -> Path:
    return logs / str(int(conversation_id))


def delete_logs(logs: Path, conversation_id: int) -> None:
    shutil.rmtree(conversation_log_dir(logs, conversation_id), ignore_errors=True)


def delete_all_logs(logs: Path) -> None:
    shutil.rmtree(logs, ignore_errors=True)
