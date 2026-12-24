# Copyright (C) 2015-2024 by Vd.
# This file is part of Rocketgram, the modern Telegram bot framework.
# Rocketgram is released under the MIT License (see LICENSE).


import asyncio
import logging
import signal
from contextlib import suppress
from typing import TYPE_CHECKING, Union, Optional, Dict, List, Set

from .executor import Executor
from ..api import GetMe, GetUpdates, DeleteWebhook, UpdateType
from ..errors import RocketgramNetworkTimeoutError

if TYPE_CHECKING:
    from ..bot import Bot

logger = logging.getLogger('rocketgram.executors.updates')
FAILURE_RETRY_DELAY = 1


class UpdatesExecutor(Executor):
    __slots__ = ('_timeout', '_bots', '_allowed_updates', '_started')

    def __init__(self, request_timeout=30):
        self._timeout = request_timeout

        self._bots: Dict['Bot', Optional[asyncio.Task]] = dict()
        self._allowed_updates: Dict['Bot', Optional[List[UpdateType]]] = dict()
        self._started = False

    @property
    def bots(self) -> List['Bot']:
        return list(self._bots.keys())

    @property
    def running(self) -> bool:
        return self._started

    async def add_bot(self, bot: 'Bot', *, allowed_updates: Optional[List[UpdateType]] = None,
                      drop_pending_updates: bool = False, **kwargs):

        assert not len(kwargs), "This method does not accept additional parameters!"

        if bot in self._bots:
            raise ValueError('Bot already added.')

        if bot.name is None:
            response = await bot.send(GetMe())
            bot.name = response.result.username
            logger.info('Bot authorized as @%s', response.result.username)

        await bot.init(self)

        try:
            await bot.send(DeleteWebhook(drop_pending_updates=drop_pending_updates))
        except BaseException:
            with suppress(Exception):
                await bot.shutdown(self)
            raise

        self._bots[bot] = None
        self._allowed_updates[bot] = allowed_updates

        logger.info('Added bot @%s', bot.name)

        if drop_pending_updates:
            logger.debug('Updates dropped for @%s', bot.name)

        if self.running:
            self._start_bot(bot, allowed_updates=allowed_updates)

    async def remove_bot(self, bot: 'Bot'):
        if bot not in self._bots:
            raise ValueError('Bot was not found.')

        tasks = self._bots[bot]
        del self._bots[bot]
        del self._allowed_updates[bot]

        if tasks:
            await self._wait_tasks({tasks})

        await bot.shutdown(self)

        logger.info('Removed bot @%s', bot.name)

    async def _runner(self, bot: 'Bot', allowed_updates: Optional[List[UpdateType]] = None) -> Set[asyncio.Task]:
        offset = 0
        pending = set()
        try:
            while True:
                try:
                    resp = await bot.send(GetUpdates(offset + 1, allowed_updates=allowed_updates,
                                                     timeout=self._timeout))
                    for update in resp.result:
                        if offset < update.update_id:
                            offset = update.update_id

                        task = asyncio.create_task(bot.process(self, update))
                        pending.add(task)

                    pending = {t for t in pending if not t.done()}
                except RocketgramNetworkTimeoutError:
                    pass
                except Exception:  # noqa
                    logger.exception('Exception while processing updates')
                    await asyncio.sleep(FAILURE_RETRY_DELAY)
        except asyncio.CancelledError:
            return pending

    def _start_bot(self, bot: 'Bot', allowed_updates: Optional[List[UpdateType]] = None):
        assert bot in self._bots, 'Unknown bot!'
        assert self._bots[bot] is None, 'Bot already started!'

        if allowed_updates is None:
            allowed_updates = self._allowed_updates[bot]

        task = asyncio.create_task(self._runner(bot, allowed_updates))
        self._bots[bot] = task

    async def start(self):
        if self._started:
            return
        self._started = True

        logger.info("Starting with updates...")

        for bot in self._bots:
            self._start_bot(bot)

        logger.info("Running!")

    @staticmethod
    async def _wait_tasks(tasks: Set[asyncio.Task]):
        pending = set()
        for task in tasks:
            task.cancel()

        for task in tasks:
            try:
                p = await task
            except asyncio.CancelledError:
                continue
            pending.update(p)

        while len(pending):
            logger.info("Waiting %s tasks...", len(pending))
            _, pending = await asyncio.wait(pending, timeout=1, return_when=asyncio.FIRST_COMPLETED)

    async def stop(self):
        if not self._started:
            return

        self._started = False

        logger.info("Stopping server...")

        tasks = set()
        for bot, task in self._bots.items():
            self._bots[bot] = None
            if task:
                tasks.add(task)

        await self._wait_tasks(tasks)

        logger.info("Stopped.")

    @classmethod
    def run(cls, bots: Union['Bot', List['Bot']], *, allowed_updates: Optional[List[UpdateType]] = None,
            drop_pending_updates: bool = False, signals: tuple = (signal.SIGINT, signal.SIGTERM),
            request_timeout: int = 30, shutdown_wait: int = 10):

        executor = cls(request_timeout=request_timeout)

        def add(bot: 'Bot'):
            return executor.add_bot(bot, allowed_updates=allowed_updates, drop_pending_updates=drop_pending_updates)

        def remove(bot: 'Bot'):
            return executor.remove_bot(bot)

        logger.info('Starting updates executor...')

        cls._run(executor, add, remove, bots, signals, shutdown_wait=shutdown_wait)
