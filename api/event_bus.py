"""In-memory per-thread SSE event bus with history replay for late subscribers."""

import asyncio
from collections import defaultdict
from collections.abc import AsyncIterator

from shared.schemas.orchestrator import AgentStreamEvent


class RunEventBus:
    """Broadcasts AgentStreamEvent payloads to live SSE subscribers."""

    def __init__(self) -> None:
        self._history: dict[str, list[AgentStreamEvent]] = defaultdict(list)
        self._subscribers: dict[str, list[asyncio.Queue[AgentStreamEvent]]] = defaultdict(list)
        self._completed_threads: set[str] = set()

    async def publish(self, event: AgentStreamEvent) -> None:
        """Append event to thread history and notify all active SSE queues."""
        if event.event_type == "run_completed":
            if event.thread_id in self._completed_threads:
                return
            self._completed_threads.add(event.thread_id)
        self._history[event.thread_id].append(event)
        for queue in list(self._subscribers.get(event.thread_id, [])):
            await queue.put(event)

    async def subscribe(
        self,
        thread_id: str,
        *,
        stop_on_terminal: bool = True,
    ) -> AsyncIterator[AgentStreamEvent]:
        """Replay buffered events and stream subsequent live events for thread_id."""
        queue: asyncio.Queue[AgentStreamEvent] = asyncio.Queue()
        self._subscribers[thread_id].append(queue)
        try:
            sent_count = 0
            for past_event in list(self._history.get(thread_id, [])):
                sent_count += 1
                yield past_event
                if stop_on_terminal and past_event.event_type in (
                    "hitl_interrupt",
                    "run_completed",
                    "run_error",
                ):
                    return

            # Drain any events published while yielding history before listening live
            while True:
                history = self._history.get(thread_id, [])
                if sent_count < len(history):
                    next_event = history[sent_count]
                    sent_count += 1
                    yield next_event
                    if stop_on_terminal and next_event.event_type in (
                        "hitl_interrupt",
                        "run_completed",
                        "run_error",
                    ):
                        return
                    continue

                live_event = await queue.get()
                sent_count = max(sent_count, len(self._history.get(thread_id, [])))
                yield live_event
                if stop_on_terminal and live_event.event_type in (
                    "hitl_interrupt",
                    "run_completed",
                    "run_error",
                ):
                    return
        finally:
            subs = self._subscribers.get(thread_id)
            if subs and queue in subs:
                subs.remove(queue)
