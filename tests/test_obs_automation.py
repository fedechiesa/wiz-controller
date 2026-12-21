from dataclasses import replace
import unittest
from unittest.mock import Mock, patch

from wiz_controller.lighting import BulbState
from wiz_controller.models import AppConfig, OBSConfig, Scene, builtin_scenes
from wiz_controller.obs import OBSEvent
from wiz_controller.obs_automation import OBSAutomation
from wiz_controller.runtime import Result
from wiz_controller.ui import WizController


class AppPort:
    """UI's request port without Tk, sockets, persistent settings or desktop APIs."""
    def __init__(self):
        self.config_data = AppConfig(obs=OBSConfig(enabled=True, scene="Streaming"))
        self.closing = False
        self.runtime = Mock()
        self.inflight, self.waiting, self.slider_jobs = {}, {}, {}
        self.calls = []
        self.sequence = 0
        self.active_scene = None
        self._startup_scene_pending = None
        self.notify = Mock()
        self.obs_automation = OBSAutomation(self)
        self.scenes = builtin_scenes()

    def all_scenes(self):
        return self.scenes

    def request(self, key, action, **kwargs):
        if action != "refresh":
            self.obs_automation.invalidate_capture()
        self.sequence += 1
        bulb = next(b for b in self.config_data.bulbs if b.id == key)
        self.inflight[key] = (self.sequence, bulb.ip)
        self.calls.append((key, action, kwargs))

    def request_all(self, action):
        for bulb in self.config_data.bulbs:
            self.request(bulb.id, action)

    def apply_scene(self, name):
        self.active_scene = name
        for key, setting in self.scenes[name].lights.items():
            self.request(key, "scene", setting=setting)


class OBSAutomationTests(unittest.TestCase):
    def setUp(self):
        self.app = AppPort()
        self.auto = self.app.obs_automation

    def start(self):
        self.auto.set_streaming(True)
        self.auto.tick()

    def result(self, key, state=None, error=None):
        token, ip = self.app.inflight.pop(key)
        self.auto.on_result(Result(key, ip, token, "refresh", state, error, error is None))

    def capture(self):
        self.result("bulb1", BulbState(True, 47, (120, 0, 255), None, 73))
        self.result("bulb2", BulbState(True, 65, None, 3200))
        self.auto.tick()

    def test_fresh_capture_scene_and_restore_exact_native_rgbw_and_kelvin(self):
        self.start()
        self.assertEqual([x[1] for x in self.app.calls], ["refresh", "refresh"])
        self.capture()
        snapshot = dict(self.auto.snapshot)
        self.assertEqual(self.app.active_scene, "Streaming")
        self.assertEqual(len(self.app.calls), 4)
        self.auto.set_streaming(False)
        self.auto.tick()
        self.assertEqual(len(self.app.calls), 4, "Must wait for scene commands to finish")
        self.app.inflight.clear()
        self.auto.tick()
        self.assertEqual([x[2]["setting"] for x in self.app.calls[-2:]],
                         [snapshot["bulb1"][1], snapshot["bulb2"][1]])
        self.assertEqual(self.app.calls[-2][2]["setting"].warm_white, 73)
        self.assertEqual(self.app.calls[-1][2]["setting"].kelvin, 3200)
        self.assertFalse(self.auto.snapshot)

    def test_duplicate_start_and_reconnected_active_status_keep_original_snapshot(self):
        self.start()
        self.capture()
        previous = dict(self.auto.snapshot)
        for _ in range(3):
            self.auto.set_streaming(True)
            self.auto.tick()
        self.assertEqual(self.auto.snapshot, previous)
        self.assertEqual(len(self.app.calls), 4)

    def test_failed_or_unrepresentable_state_is_not_restored_from_cache(self):
        for state, error in ((None, "timeout"), (BulbState(True, None, None, None), None),
                             (BulbState(True, 1, None, 2700), None)):
            with self.subTest(state=state, error=error):
                self.setUp()
                self.start()
                self.result("bulb1", state, error)
                self.result("bulb2", BulbState(False, None, None, None))
                self.auto.tick()
                self.assertNotIn("bulb1", self.auto.snapshot)
                self.app.notify.assert_called()
                self.app.inflight.clear()
                self.auto.set_streaming(False)
                self.auto.tick()
                self.assertEqual(len(self.app.calls), 5)
                self.assertEqual(self.app.calls[-1][0], "bulb2")
                self.assertFalse(self.app.calls[-1][2]["setting"].power)

    def test_stop_during_capture_never_applies_scene(self):
        self.start()
        self.auto.set_streaming(False)
        self.capture()
        self.assertEqual(len(self.app.calls), 2)
        self.assertEqual(self.auto.phase, "idle")

    def test_wait_for_existing_operations_and_stop_before_capture(self):
        self.app.waiting["bulb1"] = ("color", {})
        self.start()
        self.assertFalse(self.app.calls)
        self.auto.set_streaming(False)
        self.app.waiting.clear()
        self.auto.tick()
        self.assertFalse(self.app.calls)

    def test_manual_change_during_capture_requires_new_snapshot(self):
        self.start()
        self.result("bulb1", BulbState(True, 40, None, 2700))
        self.app.request("bulb1", "off")
        self.assertEqual(self.auto.phase, "waiting")
        self.assertFalse(self.auto.snapshot)
        self.app.inflight.clear()
        self.auto.tick()
        self.assertEqual([x[1] for x in self.app.calls[-2:]], ["refresh", "refresh"])

    def test_stale_capture_result_is_ignored(self):
        self.start()
        token, ip = self.app.inflight["bulb1"]
        self.auto.on_result(Result("bulb1", ip, token - 1, "refresh", BulbState(True, 50, None, 4000), reachable=True))
        self.assertIn("bulb1", self.auto.pending)
        self.assertFalse(self.auto.snapshot)

    def test_changed_ip_does_not_restore_old_device_state(self):
        self.start()
        self.capture()
        bulbs = self.app.config_data.bulbs
        self.app.config_data = replace(self.app.config_data, bulbs=[replace(bulbs[0], ip="192.0.2.20"), bulbs[1]])
        self.app.inflight.clear()
        self.auto.set_streaming(False)
        self.auto.tick()
        self.assertEqual(len(self.app.calls), 5)
        self.assertEqual(self.app.calls[-1][0], "bulb2")

    def test_rapid_stop_start_restores_before_new_snapshot(self):
        self.start()
        self.capture()
        self.auto.set_streaming(False)
        self.auto.set_streaming(True)
        self.app.inflight.clear()
        self.auto.tick()
        self.assertEqual(self.auto.phase, "waiting")
        self.assertEqual([x[1] for x in self.app.calls[-2:]], ["scene", "scene"])
        self.auto.tick()
        self.assertEqual(len(self.app.calls), 6)
        self.app.inflight.clear()
        self.auto.tick()
        self.assertEqual([x[1] for x in self.app.calls[-2:]], ["refresh", "refresh"])

    def test_reset_or_shutdown_does_not_write_lights(self):
        self.start()
        self.capture()
        self.auto.reset()
        self.app.inflight.clear()
        self.auto.tick()
        self.assertEqual(len(self.app.calls), 4)
        self.app.closing = True
        self.start()
        self.assertEqual(len(self.app.calls), 4)

    def test_missing_scene_never_reads_or_writes_lights(self):
        self.app.scenes.clear()
        self.start()
        self.assertFalse(self.app.calls)
        self.app.notify.assert_called()


class OBSUIWiringTests(unittest.TestCase):
    def test_general_settings_preserve_obs_without_restarting_connection(self):
        app = AppPort()
        original = app.config_data.obs
        app.settings_bulbs = {b.id: [Mock(get=Mock(return_value=b.name)), Mock(get=Mock(return_value=b.ip))]
                              for b in app.config_data.bulbs}
        for attr, value in (("startup_choice", "Sin escena"), ("accent_choice", "Cian"),
                            ("palette_choice", "Medianoche"), ("scale_choice", "110%"),
                            ("tray_var", True), ("close_to_tray_var", True),
                            ("hotkeys_var", False), ("autostart_var", False)):
            setattr(app, attr, Mock(get=Mock(return_value=value)))
        app.hotkey_entries = {key: Mock(get=Mock(return_value=value)) for key, value in app.config_data.hotkeys.items()}
        app.autostart_original = False
        app.storage, app.cancel_sliders, app.configure_obs = Mock(), Mock(), Mock()
        app.futures, app.active_requests, app.states, app.available, app.errors = {}, {}, {}, {}, {}
        app.desktop_errors = []
        app.desktop = Mock()
        app.winfo_children = Mock(return_value=[])
        app._apply_appearance, app._build_shell, app.show_page, app.refresh_all = Mock(), Mock(), Mock(), Mock()
        with patch("wiz_controller.ui.WindowsAutostart.set_enabled") as autostart:
            WizController.save_settings(app)
        autostart.assert_not_called()
        self.assertEqual(app.config_data.obs, original)
        self.assertEqual(app.config_data.accent, "Cian")
        app.configure_obs.assert_not_called()

    def test_scene_rename_preserves_reference_and_referenced_deletion_is_blocked(self):
        app = AppPort()
        scene = Scene("Personal", builtin_scenes()["Gaming"].lights)
        app.scenes[scene.name] = scene
        app.custom_scenes = {scene.name: scene}
        app.config_data = replace(app.config_data, obs=OBSConfig(True, scene="Personal"), startup_scene="Personal")
        app.storage, app.show_page = Mock(), Mock()
        WizController.save_scene(app, Scene("Nueva", scene.lights), original="Personal")
        self.assertEqual(app.config_data.obs.scene, "Nueva")
        self.assertEqual(app.config_data.startup_scene, "Nueva")
        with patch("wiz_controller.ui.messagebox.askyesno", side_effect=AssertionError("No native dialog")):
            WizController.delete_scene(app, "Nueva")
        self.assertIn("Nueva", app.custom_scenes)

    def test_configure_in_network_disabled_session_cannot_start_obs(self):
        from queue import Queue
        app = AppPort()
        app.obs_generation = 0
        app.obs_events = Queue()
        app.network_enabled = False
        WizController.configure_obs(app)
        app.runtime.configure_obs.assert_not_called()

    def test_generation_disabled_network_and_close_filter_events(self):
        app = AppPort()
        app.obs_generation, app.network_enabled = 3, True
        app.current_page = "Dashboard"
        app.obs_message = "initial"
        WizController.handle_obs_event(app, OBSEvent(2, "stream", True))
        self.assertFalse(app.obs_automation.streaming)
        app.network_enabled = False
        WizController.handle_obs_event(app, OBSEvent(3, "stream", True))
        self.assertFalse(app.obs_automation.streaming)
        app.network_enabled = True
        WizController.handle_obs_event(app, OBSEvent(3, "stream", True))
        self.assertTrue(app.obs_automation.streaming)
        snapshot = app.obs_automation.phase
        WizController.handle_obs_event(app, OBSEvent(3, "error", "OBS disconnected"))
        self.assertEqual(app.obs_automation.phase, snapshot)
        app.closing = True
        WizController.handle_obs_event(app, OBSEvent(3, "stream", False))
        self.assertTrue(app.obs_automation.streaming)
        app.closing = False
        app.config_data = replace(app.config_data, obs=OBSConfig())
        WizController.handle_obs_event(app, OBSEvent(3, "stream", False))
        self.assertTrue(app.obs_automation.streaming)

    def test_save_obs_only_updates_obs_and_does_not_reconfigure_desktop(self):
        app = AppPort()
        app.config_data = replace(app.config_data, accent="Cian", hotkeys_enabled=True)
        previous = app.config_data
        app.obs_enabled_var = Mock(get=Mock(return_value=True))
        app.obs_entries = {key: Mock(get=Mock(return_value=value)) for key, value in
                           (("host", "localhost"), ("port", "4456"), ("password_env", "TEST_OBS_PASSWORD"))}
        app.obs_scene_choice = Mock(get=Mock(return_value="Gaming"))
        app.storage, app.configure_obs, app.obs_status = Mock(), Mock(), Mock()
        app.obs_message = "status"
        WizController.save_obs_settings(app)
        self.assertEqual(app.config_data, replace(previous, obs=OBSConfig(True, "localhost", 4456, "Gaming", "TEST_OBS_PASSWORD")))
        app.configure_obs.assert_called_once()
        app.runtime.assert_not_called()

    def test_ui_poll_uses_existing_runtime_for_capture_scene_and_restore(self):
        from queue import Queue
        app = AppPort()
        app.instance, app.desktop = None, None
        app.runtime.results = Queue()
        app.futures, app.active_requests, app.available, app.states, app.errors = {}, {}, {}, {}, {}
        app.integration_requests, app.obs_events = Queue(), Queue()
        app._toggle_pending = app._background_requested = False
        app.obs_generation, app.network_enabled, app.current_page = 1, True, "Dashboard"
        app.update_indicators, app.schedule = Mock(), Mock()
        app.poll_results = lambda: WizController.poll_results(app)
        app.handle_obs_event = lambda event: WizController.handle_obs_event(app, event)
        app.obs_events.put(OBSEvent(1, "stream", True))
        WizController.poll_results(app)
        self.assertEqual(len(app.calls), 2)
        for key, (token, ip) in list(app.inflight.items()):
            app.runtime.results.put(Result(key, ip, token, "refresh", BulbState(True, 55, None, 4000), reachable=True))
        WizController.poll_results(app)
        self.assertEqual(len(app.calls), 4)
        app.obs_events.put(OBSEvent(1, "stream", False))
        for key, (token, ip) in list(app.inflight.items()):
            app.runtime.results.put(Result(key, ip, token, "scene", BulbState(True, 80, (255, 45, 140), None), reachable=True))
        WizController.poll_results(app)
        self.assertEqual(len(app.calls), 6)
        self.assertEqual([x[2]["setting"].kelvin for x in app.calls[-2:]], [4000, 4000])
