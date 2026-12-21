"""Tk-thread coordinator. Discovery workers publish events and never touch Tk."""
from queue import Empty, Queue
import time

from .devices import RecoveryPolicy, bind_device, reconcile_devices
from .discovery import DiscoveredDevice
from .discovery_worker import DiscoveryWorker
from .network import fingerprint


class DiscoveryController:
    def __init__(self, app, *, enabled=True, worker=None, clock=time.monotonic):
        self.app, self.enabled, self.clock = app, enabled, clock
        self.events = Queue()
        self.worker = worker or (DiscoveryWorker(app.runtime.loop, self.events) if enabled else None)
        self.generation = 0
        self.running = False
        self.report = None
        self.interfaces = []
        self.selected = None
        self.message = "Listo para buscar bombillas." if enabled else "Descubrimiento desactivado en esta sesión de prueba."
        self.policy = RecoveryPolicy()
        self.pending = None
        self.learned = {}
        self.inventory_future = None
        self.network_signature = None
        self.closed = False

    def redraw(self):
        if hasattr(self.app, "refresh_discovery_view"):
            self.app.refresh_discovery_view()

    def start(self, *, force=True):
        if self.closed or not self.enabled or self.running or (not force and not self.policy.due(self.clock())):
            return
        self.generation += 1
        self.running = True
        self.message = "Buscando bombillas…"
        self.worker.search(self.generation, tuple(self.app.config_data.bulbs), self.selected)
        self.redraw()

    def cancel(self):
        if self.worker:
            self.worker.cancel()
        self.generation += 1
        self.running = False
        self.pending = None
        self.message = "Búsqueda cancelada. Las vinculaciones existentes se conservan."
        self.policy.completed(self.clock(), False)
        self.redraw()

    def busy(self):
        app = self.app
        if app.inflight or app.waiting or app.slider_jobs:
            return True
        if getattr(app, "current_page", None) == "Settings":
            for bulb in app.config_data.bulbs:
                entries = getattr(app, "settings_bulbs", {}).get(bulb.id)
                if entries and entries[1].get().strip() != bulb.ip:
                    return True  # Don't overwrite an IP currently being edited.
        return False

    def apply(self, config):
        app = self.app
        if config == app.config_data:
            return True
        try:
            app.storage.save_config(config)
        except (OSError, ValueError) as error:
            self.message = f"No se pudieron guardar las identidades: {error}"
            app.notify(self.message, error=True)
            return False
        previous = {b.id: b for b in app.config_data.bulbs}
        app.obs_automation.invalidate_capture()
        app.config_data = config
        for bulb in config.bulbs:
            old = previous[bulb.id]
            if old == bulb:
                continue
            if old.mac != bulb.mac:
                app.obs_automation.snapshot.pop(bulb.id, None)
            if old.ip != bulb.ip:
                app.states.pop(bulb.id, None)
                app.available.pop(bulb.id, None)
                app.errors.pop(bulb.id, None)
                saved = app.obs_automation.snapshot.get(bulb.id)
                if old.mac and old.mac == bulb.mac and saved and saved[0] == old.ip:
                    app.obs_automation.snapshot[bulb.id] = (bulb.ip, saved[1])
            app.device_address_changed(bulb)
            app.request(bulb.id, "refresh")
        self.redraw()
        return True

    def bind(self, channel, device):
        if self.running or self.busy():
            self.app.notify("Esperá los ajustes en curso y guardá o descartá los cambios de IP antes de vincular.", error=True)
            return
        try:
            config = bind_device(self.app.config_data, channel, device)
            self.apply(config)
        except ValueError as error:
            self.app.notify(str(error), error=True)

    def observe_result(self, result):
        if result.error or not result.reachable or result.state is None or not result.state.mac:
            return
        bulb = next((b for b in self.app.config_data.bulbs if b.id == result.bulb_id), None)
        if bulb and bulb.mac is None and bulb.ip == result.ip:
            device = DiscoveredDevice(result.state.mac, result.ip, "lectura WiZ", "getPilot")
            self.learned[(device.mac, device.ip)] = device

    def poll(self):
        if self.closed:
            return
        while True:
            try:
                event = self.events.get_nowait()
            except Empty:
                break
            if event.kind == "interfaces":
                signature = fingerprint(event.value)
                changed = self.network_signature is not None and signature != self.network_signature
                self.interfaces, self.network_signature = event.value, signature
                if self.selected and self.selected not in {i.key for i in self.interfaces if i.usable}:
                    adapter_id = self.selected.split(":", 1)[0]
                    same_adapter = next((i for i in self.interfaces if i.usable and str(i.index) == adapter_id), None)
                    self.selected = same_adapter.key if same_adapter else None
                if changed:
                    if self.running:
                        self.cancel()
                    self.policy.network_changed()
                    self.start()
                self.redraw()
                continue
            if event.kind == "inventory_error":
                self.message = str(event.value)
                self.redraw()
                continue
            if event.generation != self.generation:
                continue
            if event.kind == "progress":
                self.message = str(event.value)
            elif event.kind == "finished":
                self.running = False
                self.report = event.value
                self.interfaces = self.report.interfaces
                self.network_signature = fingerprint(self.interfaces)
                self.message = ("Búsqueda cancelada." if self.report.cancelled else
                                f"Búsqueda terminada · {len(self.report.devices)} bombilla(s) identificada(s).")
                if not self.report.cancelled:
                    self.pending = list(self.report.devices)
                expected = {b.mac for b in self.app.config_data.bulbs if b.mac}
                found = {d.mac for d in self.report.devices}
                self.policy.completed(self.clock(), len(found) >= len(self.app.config_data.bulbs) and expected.issubset(found))
                self.app.notify(self.message, error=not bool(found) and not self.report.cancelled)
            self.redraw()
        if not self.busy() and (self.pending is not None or self.learned):
            devices = self.pending or []
            reported = {d.mac for d in devices}
            devices += [d for d in self.learned.values() if d.mac not in reported]
            self.pending, self.learned = None, {}
            config, notes = reconcile_devices(self.app.config_data, devices)
            if self.apply(config) and notes:
                self.message += " " + " ".join(notes)
                self.app.notify(self.message)
                self.redraw()

    def maintenance(self):
        if not self.enabled or self.closed:
            return
        if self.inventory_future is None or self.inventory_future.done():
            self.inventory_future = self.worker.check_interfaces()
        if not all(self.app.available.get(b.id) for b in self.app.config_data.bulbs) or self.app.errors:
            self.start(force=False)
        self.app.schedule(30_000, self.maintenance)

    def close(self):
        self.closed = True
        if self.worker:
            self.worker.cancel()
        if self.inventory_future is not None:
            self.inventory_future.cancel()
