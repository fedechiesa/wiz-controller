from dataclasses import replace
from queue import Queue
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
import asyncio

from tests.support import TestDirectory
from wiz_controller.devices import RecoveryPolicy, bind_device, reconcile_devices
from wiz_controller.discovery import DiscoveredDevice, DiscoveryReport
from wiz_controller.discovery_controller import DiscoveryController
from wiz_controller.discovery_worker import DiscoveryEvent, DiscoveryWorker
from wiz_controller.models import AppConfig, BulbConfig, OBSConfig
from wiz_controller.network import NetworkInterface
from wiz_controller.obs_automation import OBSAutomation
from wiz_controller.runtime import LightingRuntime, Result
from wiz_controller.lighting import BulbState
from wiz_controller.storage import Storage

MAC1, MAC2 = "9877d5000001", "9877d5000002"


def device(mac=MAC1, ip="192.0.2.4"):
    return DiscoveredDevice(mac, ip, "Ethernet", "getPilot")


def known_config():
    return AppConfig(bulbs=[BulbConfig("bulb1", "Mi escritorio", "192.0.2.2", MAC1),
                            BulbConfig("bulb2", "Mi fondo", "192.0.2.3", MAC2)],
                     startup_scene="Gaming", hotkeys_enabled=True,
                     obs=OBSConfig(enabled=True, scene="Streaming"))


class DeviceTests(unittest.TestCase):
    def test_change_ip_keeps_name_channel_settings_and_obs(self):
        config = known_config()
        updated, _ = reconcile_devices(config, [device(), device(MAC2, "192.0.2.5")])
        self.assertEqual([b.ip for b in updated.bulbs], ["192.0.2.4", "192.0.2.5"])
        self.assertEqual([b.name for b in updated.bulbs], ["Mi escritorio", "Mi fondo"])
        self.assertEqual(updated.obs, config.obs)
        self.assertEqual(updated.hotkeys, config.hotkeys)
        self.assertEqual(updated.startup_scene, config.startup_scene)

    def test_atomic_ip_swap_between_known_bulbs(self):
        updated, _ = reconcile_devices(known_config(), [device(MAC1, "192.0.2.3"), device(MAC2, "192.0.2.2")])
        self.assertEqual([b.ip for b in updated.bulbs], ["192.0.2.3", "192.0.2.2"])

    def test_offline_device_retains_identity_and_settings(self):
        config = known_config()
        self.assertEqual(reconcile_devices(config, [])[0], config)
        updated, _ = reconcile_devices(config, [device()])
        self.assertEqual(updated.bulbs[1], config.bulbs[1])

    def test_old_manual_ip_only_learns_if_same_address_replies(self):
        config = AppConfig(bulbs=[BulbConfig("bulb1", "A", "192.0.2.2"), BulbConfig("bulb2", "B", "192.0.2.3")])
        updated, _ = reconcile_devices(config, [device(MAC1, "192.0.2.2")])
        self.assertEqual(updated.bulbs[0].mac, MAC1)
        self.assertIsNone(updated.bulbs[1].mac)
        unchanged, notes = reconcile_devices(config, [device(MAC1, "192.0.2.5"), device(MAC2, "192.0.2.6")])
        self.assertEqual(unchanged, config, "Don't guess old channel ownership on a new network")
        self.assertTrue(notes)

    def test_default_installation_autobinds_up_to_two_without_duplicates(self):
        updated, _ = reconcile_devices(AppConfig(), [device(MAC2, "192.0.2.5"), device(), device()])
        self.assertEqual([b.mac for b in updated.bulbs], [MAC1, MAC2])
        config = AppConfig()
        unchanged, _ = reconcile_devices(config, [device(), device(MAC2, "192.0.2.5"), device("9877d5000003", "192.0.2.6")])
        self.assertEqual(unchanged, config, "Too many unassigned candidates need selection")

    def test_mac_or_ip_conflicts_never_replace_configuration(self):
        config = known_config()
        for found in ([device(), device(MAC1, "192.0.2.5")], [device(), device(MAC2, "192.0.2.4")],
                      [device(MAC1, "192.0.2.3")]):
            with self.subTest(found=found):
                self.assertEqual(reconcile_devices(config, found)[0], config)

    def test_binding_is_explicit_and_duplicate_identity_is_rejected(self):
        config = bind_device(AppConfig(), "bulb1", device())
        self.assertEqual(config.bulbs[0].name, "Luz 1")
        with self.assertRaises(ValueError):
            bind_device(config, "bulb2", device())

    def test_mac_normalization_and_duplicate_validation(self):
        self.assertEqual(BulbConfig("bulb1", "A", "192.0.2.2", "98:77:D5:00:00:01").mac, MAC1)
        for mac in ("bad", "ffffffffffff", "000000000000", "9977d5000001", 123):
            with self.subTest(mac=mac), self.assertRaises(ValueError):
                BulbConfig("bulb1", "A", "192.0.2.2", mac)
        with self.assertRaises(ValueError):
            AppConfig(bulbs=[BulbConfig("bulb1", "A", "192.0.2.2", MAC1), BulbConfig("bulb2", "B", "192.0.2.3", MAC1)])

    def test_old_configs_migrate_without_rewrite_and_new_ids_persist(self):
        temp = TestDirectory()
        self.addCleanup(temp.cleanup)
        store = Storage(temp.path)
        original = AppConfig().to_dict()
        for bulb in original["bulbs"]:
            bulb.pop("mac")
        store._write("config.json", original)
        content = (temp.path / "config.json").read_bytes()
        self.assertTrue(all(b.mac is None for b in store.load_config().bulbs))
        self.assertEqual((temp.path / "config.json").read_bytes(), content)
        store.save_config(known_config())
        self.assertEqual(store.load_config(), known_config())
        backup = temp.path / "config.before-device-identity.json"
        self.assertTrue(backup.exists())
        original_backup = backup.read_bytes()
        store.save_config(known_config())
        self.assertEqual(backup.read_bytes(), original_backup)

    def test_recovery_backoff_and_immediate_network_change(self):
        policy = RecoveryPolicy()
        self.assertTrue(policy.due(0))
        policy.completed(0, False)
        self.assertFalse(policy.due(59))
        self.assertTrue(policy.due(60))
        policy.completed(60, False)
        self.assertEqual(policy.next_due, 180)
        for now in range(200, 1000, 100):
            policy.completed(now, False)
        self.assertEqual(policy.delay, 300)
        policy.completed(1000, True)
        self.assertEqual(policy.next_due, 1060)
        policy.network_changed()
        self.assertTrue(policy.due(1000))
        self.assertEqual(policy.delay, 60)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = TestDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = SimpleNamespace(config_data=known_config(), storage=Storage(self.temp.path),
                                   inflight={}, waiting={}, slider_jobs={}, states={}, available={}, errors={},
                                   current_page="Dashboard", notify=Mock(), request=Mock(),
                                   device_address_changed=Mock(), refresh_discovery_view=Mock(), schedule=Mock())
        self.app.obs_automation = OBSAutomation(self.app)
        self.worker = Mock()
        self.controller = DiscoveryController(self.app, worker=self.worker, clock=lambda: 0)

    def finish(self, devices):
        self.controller.events.put(DiscoveryEvent(self.controller.generation, "finished", DiscoveryReport(devices=devices)))
        self.controller.poll()

    def test_finished_search_persists_only_identity_updates_and_refreshes(self):
        self.controller.start()
        self.finish([device(), device(MAC2, "192.0.2.5")])
        self.assertFalse(self.controller.running)
        self.assertEqual(self.app.storage.load_config(), self.app.config_data)
        self.assertEqual(self.app.request.call_count, 2)
        self.assertTrue(all(call.args[1] == "refresh" for call in self.app.request.call_args_list))

    def test_defers_update_until_light_operation_finishes(self):
        self.controller.start()
        self.app.inflight["bulb1"] = (1, "192.0.2.2")
        self.finish([device()])
        self.assertEqual(self.app.config_data.bulbs[0].ip, "192.0.2.2")
        self.app.inflight.clear()
        self.controller.poll()
        self.assertEqual(self.app.config_data.bulbs[0].ip, "192.0.2.4")

    def test_stale_generation_and_cancelled_search_do_not_persist(self):
        self.controller.start()
        generation = self.controller.generation
        self.controller.cancel()
        self.controller.events.put(DiscoveryEvent(generation, "finished", DiscoveryReport(devices=[device()])))
        self.controller.poll()
        self.assertFalse(self.controller.running)
        self.assertEqual(self.app.config_data, known_config())
        self.assertFalse((self.temp.path / "config.json").exists())

    def test_discovery_runs_once_and_shutdown_cancels(self):
        self.controller.start()
        self.controller.start()
        self.worker.search.assert_called_once()
        self.controller.close()
        self.worker.cancel.assert_called()
        self.controller.start()
        self.worker.search.assert_called_once()

    def test_interface_change_triggers_new_search(self):
        first = NetworkInterface(1, "Ethernet", "192.0.2.1", 24)
        self.controller.events.put(DiscoveryEvent(0, "interfaces", [first]))
        self.controller.poll()
        self.worker.search.assert_not_called()
        self.controller.selected = first.key
        self.controller.events.put(DiscoveryEvent(0, "interfaces", [replace(first, address="198.51.100.1")]))
        self.controller.poll()
        self.worker.search.assert_called_once()
        self.assertEqual(self.controller.selected, "1:198.51.100.1/24")

    def test_failed_storage_does_not_replace_active_configuration(self):
        self.app.storage.protected.add("config.json")
        self.finish([device()])
        self.assertEqual(self.app.config_data, known_config())
        self.app.notify.assert_called()

    def test_obs_snapshot_follows_same_mac_but_not_replacement_device(self):
        auto = self.app.obs_automation
        auto.phase, auto.streaming = "active", True
        setting = object()
        auto.snapshot["bulb1"] = ("192.0.2.2", setting)
        self.finish([device()])
        self.assertEqual(auto.snapshot["bulb1"], ("192.0.2.4", setting))
        self.controller.bind("bulb1", device("9877d5000003", "192.0.2.6"))
        self.assertNotIn("bulb1", auto.snapshot)

    def test_good_readback_can_learn_legacy_identity_without_broadcast(self):
        self.app.config_data = AppConfig(bulbs=[BulbConfig("bulb1", "A", "192.0.2.2"), BulbConfig("bulb2", "B", "192.0.2.3")])
        self.controller.observe_result(Result("bulb1", "192.0.2.2", 1, "refresh", BulbState(True, 70, None, 4000, mac=MAC1), reachable=True))
        self.controller.poll()
        self.assertEqual(self.app.config_data.bulbs[0].mac, MAC1)


class WorkerTests(unittest.TestCase):
    def test_unexpected_worker_error_finishes_search_instead_of_leaving_ui_busy(self):
        class Service:
            async def search(self, *args, **kwargs):
                raise RuntimeError("unexpected transport failure")
        runtime = LightingRuntime(Mock())
        events = Queue()
        worker = DiscoveryWorker(runtime.loop, events, Service())
        try:
            worker.search(7, ()).result(1)
            event = events.get(timeout=1)
            self.assertEqual(event.kind, "finished")
            self.assertEqual(event.generation, 7)
            self.assertIn("unexpected transport failure", event.value.errors[0])
        finally:
            runtime.close()
            runtime.thread.join(2)

    def test_close_cancels_search_and_drains_cleanup(self):
        started, cleaned = threading.Event(), threading.Event()
        class Service:
            last_report = DiscoveryReport()
            async def search(self, *args, **kwargs):
                started.set()
                try:
                    await asyncio.sleep(60)
                finally:
                    self.last_report.cancelled = True
                    cleaned.set()
        runtime = LightingRuntime(Mock())
        worker = DiscoveryWorker(runtime.loop, Queue(), Service())
        try:
            worker.search(1, ())
            self.assertTrue(started.wait(1))
            worker.cancel()
            self.assertTrue(cleaned.wait(1))
        finally:
            runtime.close()
            runtime.thread.join(2)
        self.assertFalse(runtime.thread.is_alive())
