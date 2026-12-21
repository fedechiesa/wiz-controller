"""Run discovery and adapter checks on the existing asyncio loop; queue results."""
import asyncio
from dataclasses import dataclass

from .discovery import DiscoveryReport, DiscoveryService


@dataclass(frozen=True)
class DiscoveryEvent:
    generation: int
    kind: str
    value: object


class DiscoveryWorker:
    def __init__(self, loop, events, service=None):
        self.loop, self.events = loop, events
        self.service = service or DiscoveryService()
        self.future = None
        self.lock = None

    def emit(self, generation, kind, value):
        self.events.put(DiscoveryEvent(generation, kind, value))

    def search(self, generation, bulbs, selected=None):
        if self.future is not None and not self.future.done():
            return self.future
        self.future = asyncio.run_coroutine_threadsafe(self._search(generation, bulbs, selected), self.loop)
        return self.future

    async def _search(self, generation, bulbs, selected):
        if self.lock is None:
            self.lock = asyncio.Lock()
        async with self.lock:
            try:
                report = await self.service.search(bulbs, selected=selected,
                                                   progress=lambda value: self.emit(generation, "progress", value))
            except asyncio.CancelledError:
                report = self.service.last_report or DiscoveryReport(cancelled=True)
                self.emit(generation, "finished", report)
                raise
            except Exception as error:
                report = DiscoveryReport(errors=[f"Trabajador de descubrimiento: {type(error).__name__}: {error}"])
            self.emit(generation, "finished", report)

    def check_interfaces(self):
        return asyncio.run_coroutine_threadsafe(self._check_interfaces(), self.loop)

    async def _check_interfaces(self):
        try:
            self.emit(0, "interfaces", await self.service.interfaces())
        except Exception as error:
            self.emit(0, "inventory_error", f"No se pudieron actualizar las interfaces: {error}")

    def cancel(self):
        if self.future is not None:
            self.future.cancel()
