import os
import stat
import uuid
from contextlib import contextmanager


@contextmanager
def atomic_output_path(path: str, mode: int = 0o600):
    """Yield a path backed by an open temp FD, then atomically rename it."""
    if os.path.islink(path):
        raise OSError("Export über symbolischen Link aus Sicherheitsgründen blockiert.")
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}.{uuid.uuid4().hex}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        original = os.fstat(fd)
        yield f"/proc/self/fd/{fd}"
        os.fsync(fd)
        current = os.lstat(tmp)
        if not stat.S_ISREG(current.st_mode) or (current.st_dev, current.st_ino) != (original.st_dev, original.st_ino):
            raise OSError("Temporärer Export wurde verändert.")
        os.close(fd)
        fd = None
        os.replace(tmp, path)
    except BaseException:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
