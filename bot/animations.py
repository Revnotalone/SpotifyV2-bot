from __future__ import annotations

import asyncio
from typing import Awaitable, Callable, TypeVar

from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.types import Message

T = TypeVar("T")


async def run_animated(
    coro: Awaitable[T],
    message: Message,
    render: Callable[[int], str],
    interval: float = 0.9,
    reply_markup=None,
) -> T:
    """Jalankan coroutine sambil memutar animasi frame pada pesan yang sama."""
    task = asyncio.create_task(coro)
    frame = 0
    try:
        while True:
            done, _pending = await asyncio.wait({task}, timeout=interval)
            if done:
                break
            frame += 1
            text = render(frame)
            try:
                await message.edit_text(
                    text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                )
            except TelegramRetryAfter as exc:
                await asyncio.sleep(min(int(exc.retry_after) + 1, 15))
            except TelegramAPIError:
                pass
        return await task
    except BaseException:
        if not task.done():
            task.cancel()
        raise
