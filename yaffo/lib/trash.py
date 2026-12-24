"""Moving a file to the system Trash. Code that does is handed the function, so a test can't
put real files in the Trash."""
from collections.abc import Callable
from pathlib import Path

import send2trash

Trash = Callable[[Path], None]


def move_to_trash(path: Path) -> None:
    """Raises OSError when the file can't be moved there."""
    send2trash.send2trash(str(path))


def no_trash(path: Path) -> None:
    """For a call that is not expected to delete anything, such as a preview."""
    raise RuntimeError(f"nothing here may move {path} to the Trash")
