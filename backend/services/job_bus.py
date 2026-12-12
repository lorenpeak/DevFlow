"""同进程 Job 事件广播 — SSE 订阅者与 runner 解耦"""

import asyncio
from typing import Dict, List

_subscribers: Dict[str, List[asyncio.Queue]] = {}


def subscribe(job_id: str, maxsize: int = 0) -> asyncio.Queue:
    queue: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
    _subscribers.setdefault(job_id, []).append(queue)
    return queue


def unsubscribe(job_id: str, queue: asyncio.Queue) -> None:
    queues = _subscribers.get(job_id)
    if not queues:
        return
    try:
        queues.remove(queue)
    except ValueError:
        return
    if not queues:
        _subscribers.pop(job_id, None)


async def publish(job_id: str, event: dict) -> None:
    publish_nowait(job_id, event)


def publish_nowait(job_id: str, event: dict) -> None:
    """Broadcast on the subscriber event loop. Worker threads use call_soon_threadsafe."""
    for queue in list(_subscribers.get(job_id, [])):
        # Bounded coding subscribers can recover gaps from their durable journal.
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(event)
