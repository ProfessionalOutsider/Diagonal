import os
import uuid
from contextlib import contextmanager


@contextmanager
def atomic_output_path(path: str, mode: int = 0o600):
    if os.path.islink(path):
        raise OSError("Export über symbolischen Link aus Sicherheitsgründen blockiert.")
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}.{uuid.uuid4().hex}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    os.close(fd)
    try:
        yield tmp
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
