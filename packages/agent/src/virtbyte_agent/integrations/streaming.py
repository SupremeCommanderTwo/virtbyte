"""
Bounded chunk iteration over asynchronous binary readers.
"""

from collections.abc import AsyncIterator, Awaitable, Callable

__all__ = ["read_chunks"]


async def read_chunks(read: Callable[[int], Awaitable[bytes]], size: int) -> AsyncIterator[bytes]:
    """
    Yield each nonempty chunk up to the end of the stream.

    :param read: asynchronous reader function.
    :param size: maximum requested chunk size.
    :yields: The next byte chunk of the stream.
    """
    # An asynchronous stream has no known chunk count before EOF.
    # layout-while: The stream is exhausted only when the asynchronous reader returns EOF.
    while chunk := await read(size):
        yield chunk
