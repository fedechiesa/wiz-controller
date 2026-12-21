"""Tk-thread streaming automation using the existing request/result port."""
from .models import LightSetting


class OBSAutomation:
    def __init__(self, app):
        self.app = app
        self.streaming = False
        self.phase = "idle"
        self.snapshot = {}
        self.pending = {}

    def reset(self):
        self.streaming = False
        self.phase = "idle"
        self.snapshot.clear()
        self.pending.clear()

    def set_streaming(self, active):
        if active == self.streaming:
            return
        self.streaming = active
        if active and self.phase == "idle":
            self.phase = "waiting"
        elif not active and self.phase == "waiting":
            self.phase = "idle"
        elif not active and self.phase == "active":
            self.phase = "restoring"

    def invalidate_capture(self):
        if self.phase == "capturing":
            self.snapshot.clear()
            self.pending.clear()
            self.phase = "waiting" if self.streaming else "idle"

    def on_result(self, result):
        if self.phase != "capturing" or self.pending.get(result.bulb_id) != (result.token, result.ip):
            return
        self.pending.pop(result.bulb_id)
        if result.error or not result.reachable or result.state is None:
            return
        try:
            state = result.state
            # Off can be restored even if the device omits its color/brightness.
            if not state.power:
                setting = LightSetting(power=False)
            else:
                if state.brightness is None or state.brightness < 5:
                    raise ValueError("Unsupported brightness")
                setting = state.as_setting()
            self.snapshot[result.bulb_id] = (result.ip, setting)
        except ValueError:
            pass

    def tick(self):
        app = self.app
        busy = app.inflight or app.waiting or app.slider_jobs
        if app.closing or app.runtime is None:
            return
        if self.phase == "waiting" and not busy:
            if app.config_data.obs.scene not in app.all_scenes():
                self.phase = "idle"
                app.notify("La escena WiZ asociada a OBS no existe. Revisá Integraciones.", error=True)
                return
            self.snapshot.clear()
            self.phase = "capturing"
            app.request_all("refresh")
            self.pending = dict(app.inflight)
        elif self.phase == "capturing" and not self.pending and not busy:
            if self.streaming:
                self.phase = "active"
                missing = {b.id for b in app.config_data.bulbs} - self.snapshot.keys()
                app.apply_scene(app.config_data.obs.scene)
                if missing:
                    app.notify("OBS: no se podrá restaurar el estado de: " + ", ".join(sorted(missing)), error=True)
            else:
                self.snapshot.clear()
                self.phase = "idle"
        elif self.phase == "restoring" and not busy:
            app.active_scene = None
            snapshot, self.snapshot = self.snapshot, {}
            self.phase = "waiting" if self.streaming else "idle"
            for bulb in app.config_data.bulbs:
                saved = snapshot.get(bulb.id)
                if saved and saved[0] == bulb.ip:
                    app.request(bulb.id, "scene", setting=saved[1])
                elif saved:
                    app.notify(f"OBS: {bulb.name} cambió de IP; se omite la restauración.", error=True)
