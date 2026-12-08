"""Streaming free text to a listener while the model writes (``TextTask.ainvoke(..., on_delta=...)``).

:class:`DeltaBuffer` sits between the provider's chunks and the listener:

- text is released only up to the last whitespace: redaction placeholders (``[EMAIL_1]``) never contain
  whitespace, so a placeholder split across chunks is held back until it is complete and restored whole;
- released text goes through ``restore`` (the active redactor) before the listener sees it;
- releases are coalesced to at most one per ``interval_s`` so a fast model does not flood the event stream;
  :meth:`flush` releases the rest when the response ends.
"""

from __future__ import annotations

import re
import time
from collections.abc import AsyncIterator, Callable, Sequence

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.messages.utils import message_chunk_to_message

OnDelta = Callable[[str, int], None]
"""``on_delta(text, attempt)``: ``attempt`` is the fallback index of the model writing (0 = primary); when it grows,
text of the earlier attempt is void."""

_LAST_SPACE = re.compile(r"\s(?=\S*\Z)")


class DeltaBuffer:
    def __init__(
        self,
        on_delta: OnDelta,
        attempt: int,
        restore: Callable[[str], str] = lambda text: text,
        interval_s: float = 0.1,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.on_delta = on_delta
        self.attempt = attempt
        self.restore = restore
        self.interval_s = interval_s
        self.clock = clock
        self.pending = ""
        self._last = float("-inf")

    def feed(self, text: str) -> None:
        self.pending += text
        if self.clock() - self._last < self.interval_s:
            return
        m = _LAST_SPACE.search(self.pending)
        if m is None:
            return
        ready, self.pending = self.pending[: m.end()], self.pending[m.end() :]
        self._send(ready)

    def flush(self) -> None:
        if self.pending:
            ready, self.pending = self.pending, ""
            self._send(ready)

    def _send(self, text: str) -> None:
        self._last = self.clock()
        self.on_delta(self.restore(text), self.attempt)


async def stream_message(
    model: BaseChatModel, messages: Sequence[BaseMessage], buffer: DeltaBuffer
) -> AIMessage:
    """Stream ``model``'s answer through ``buffer``; return the whole answer as one message (chunks summed, so usage
    and stop-reason metadata are there as with ``ainvoke``)."""
    total: AIMessageChunk | None = None
    chunks: AsyncIterator[AIMessageChunk] = model.astream(list(messages))
    async for chunk in chunks:
        total = chunk if total is None else total + chunk
        if text := chunk.text:
            buffer.feed(text)
    buffer.flush()
    if total is None:
        return AIMessage(content="")
    message = message_chunk_to_message(total)
    return message if isinstance(message, AIMessage) else AIMessage(content=message.text)
