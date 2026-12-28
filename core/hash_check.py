import hashlib
import os
from typing import Callable, Dict, Optional

CHUNK_SIZE = 4 * 1024 * 1024


def compute_hashes(
    file_path: str,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_cb: Optional[Callable[[], bool]] = None,
) -> Dict[str, str]:
    total = os.path.getsize(file_path)
    algos = {
        "MD5": hashlib.md5(),
        "SHA1": hashlib.sha1(),
        "SHA256": hashlib.sha256(),
        "SHA512": hashlib.sha512(),
    }
    done = 0

    with open(file_path, "rb") as f:
        while True:
            if cancel_cb and cancel_cb():
                raise InterruptedError("Cálculo de hash cancelado.")
            chunk = f.read(CHUNK_SIZE)
            if not chunk:
                break
            for h in algos.values():
                h.update(chunk)
            done += len(chunk)
            if progress_cb:
                progress_cb(done, total)

    return {k: v.hexdigest() for k, v in algos.items()}