"""Cross-process admission for the three sessions supported by Gander."""
import asyncio
from contextlib import asynccontextmanager
import fcntl
import hashlib
from pathlib import Path


@asynccontextmanager
async def session_slot(url, *, root, capacity=3):
    directory=Path(root)/hashlib.sha256(url.rstrip('/').encode()).hexdigest()
    directory.mkdir(parents=True,exist_ok=True)
    handles=[(directory/f'{i}.lock').open('a') for i in range(capacity)]
    acquired=None
    try:
        while acquired is None:
            for index,handle in enumerate(handles):
                try:fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError:continue
                acquired=index;break
            if acquired is None:await asyncio.sleep(.1)
        yield acquired
    finally:
        for handle in handles:handle.close()
