# Copyright (C) 2015-2024 by Vd.
# This file is part of Rocketgram, the modern Telegram bot framework.
# Rocketgram is released under the MIT License (see LICENSE).


import asyncio
import logging
import signal
from contextlib import suppress
from typing import TYPE_CHECKING, Callable, Union, List, Optional

from ..api import Request, UpdateType

if TYPE_CHECKING:
    from ..bot import Bot

logger = logging.getLogger('rocketgram.executors.executor')


class Executor:
    __slots__ = ()

    @property
    def bots(self) -> List['Bot']:
        raise NotImplementedError

    @property
    def running(self) -> bool:
        raise NotImplementedError

    def can_process_webhook_request(self, request: Request) -> bool:
        return False

    async def add_bot(self, bot: 'Bot', *, allowed_updates: Optional[List[UpdateType]] = None,
                      drop_pending_updates: bool = False, **kwargs):
        raise NotImplementedError

    async def remove_bot(self, bot: 'Bot'):
        raise NotImplementedError

    async def start(self):
        raise NotImplementedError

    async def stop(self):
        raise NotImplementedError

    @staticmethod
    def _run(executor: 'Executor', add: Callable, remove: Callable, bots: Union['Bot', List['Bot']],
             signals: tuple = (signal.SIGINT, signal.SIGTERM), shutdown_wait: int = 10):

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        if not isinstance(bots, (list, tuple)):
            bots = (bots,)

        async def run():
            await executor.start()
            for bot in bots:
                await add(bot)

        async def stop():
            await executor.stop()
            for bot in executor.bots:
                await remove(bot)

        loop.run_until_complete(run())

        for s in signals:
            try:
                loop.add_signal_handler(s, loop.stop)
            except NotImplementedError:
                signal.signal(s, lambda sig, frame: loop.stop())

        loop.run_forever()

        with suppress(NotImplementedError):
            for s in signals:
                loop.remove_signal_handler(s)

        logger.info('Shutting down...')

        try:
            loop.run_until_complete(asyncio.wait_for(stop(), shutdown_wait))
        except asyncio.TimeoutError:
            logger.error('Executor shutdown timed out after %s seconds.', shutdown_wait)

        pending = asyncio.all_tasks(loop)
        waits = asyncio.wait_for(
            asyncio.shield(asyncio.gather(*pending, return_exceptions=True)),
            shutdown_wait,
        )

        with suppress(asyncio.TimeoutError):
            loop.run_until_complete(waits)

        pending = asyncio.all_tasks(loop)
        for t in pending:
            if not t.done():
                logger.error('Cancelled pending task during shutdown: %s', t)
                t.cancel()

        with suppress(asyncio.CancelledError):
            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))

        logger.info('Bye!')

        asyncio.set_event_loop(None)
        loop.close()
