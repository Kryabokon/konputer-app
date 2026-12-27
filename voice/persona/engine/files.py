"""Writing a small state file safely: one writer at a time, and never half a file."""
import contextlib
import os
import tempfile
from pathlib import Path


@contextlib.contextmanager
def locked(path):
    """One writer at a time, where the system has flock. Makes the folder if needed."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    try:
        import fcntl
    except ImportError:
        yield
        return
    with open(f"{path}.lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def write(path, text):
    """Replace the file in one step."""
    path = Path(path)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    except BaseException:
        os.unlink(temp)
        raise
