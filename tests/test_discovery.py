import asyncio
from dataclasses import replace
import json
import time
import unittest

from wiz_controller.discovery import (DeviceRegistry, DiscoveredDevice, DiscoveryReport,
                                      DiscoveryService, parse_response)
from wiz_controller.models import BulbConfig
from wiz_controller.network import NetworkInterface, select_interfaces


LAN = NetworkInterface(1, "Ethernet", "192.0.2.1", 29, gateway=True)
VIRTUAL = NetworkInterface(2, "vEthernet (WSL)", "198.51.100.1", 29, metric=5000)
MAC1, MAC2 = "9877d5000001", "9877d5000002"


def response(mac=MAC1, method="getPilot", **fields):
    result = {"mac": mac, "state": True} if method == "getPilot" else {"mac": mac, "moduleName": "ESP_LIGHT"}
    result.update(fields)
    return json.dumps({"method": method, "result": result}).encode()


class FakeTransport:
    def __init__(self, protocol, script):
        self.protocol, self.script = protocol, script
        self.calls = []
        self.closed = False
        self.active, self.peak = set(), 0

    def sendto(self, data, target):
        assert not self.closed
        message = json.loads(data)
        assert message["method"] in {"getPilot", "getSystemConfig"}
        assert message["params"] == {} and target[1] == 38899
        self.calls.append((message["method"], target[0]))
        for payload, peer in self.script(message["method"], target[0], self.protocol.interface):
            asyncio.get_running_loop().call_soon(self.protocol.datagram_received, payload, peer)

    def close(self):
        self.closed = True


class FakeEndpoints:
    def __init__(self, script=lambda method, target, interface: []):
        self.script = script
        self.transports = []

    async def __call__(self, protocol_factory, **kwargs):
        protocol = protocol_factory()
        assert kwargs["local_addr"] == (protocol.interface.address, 0)
        assert kwargs["allow_broadcast"] is True
        transport = FakeTransport(protocol, self.script)
        self.transports.append(transport)
        return transport, protocol


class InterfaceAndProtocolTests(unittest.TestCase):
    def test_physical_route_is_prioritized_but_virtual_is_available(self):
        loopback = NetworkInterface(3, "loopback", "127.0.0.1", 8)
        apipa = NetworkInterface(4, "pending DHCP", "169.254.1.2", 16)
        down = replace(LAN, index=5, up=False)
        self.assertEqual(select_interfaces([VIRTUAL, loopback, apipa, down, LAN]), [LAN, VIRTUAL])
        self.assertEqual(select_interfaces([LAN, VIRTUAL], VIRTUAL.key), [VIRTUAL])
        self.assertEqual(str(LAN.network.netmask), "255.255.255.248")
        self.assertEqual(str(LAN.network.broadcast_address), "192.0.2.7")

    def test_validate_method_state_source_and_mac(self):
        valid = parse_response(response(), ("192.0.2.2", 38899), LAN)
        self.assertEqual(valid.mac, MAC1)
        self.assertEqual(parse_response(response("98:77:D5:00:00:01"), ("192.0.2.2", 38899), LAN).mac, MAC1)
        invalid = [b"bad json", b"[]", b"null", b"{}", response("ffffffffffff"), response("not-a-mac"),
                   response("9977d5000001"), response(state="true"), response(method="registration"),
                   json.dumps({"method": "getPilot", "error": {}, "result": {"mac": MAC1, "state": True}}).encode(),
                   response() * 1000]
        for data in invalid:
            with self.subTest(data=data[:60]):
                self.assertIsNone(parse_response(data, ("192.0.2.2", 38899), LAN))
        for peer in (("192.0.2.2", 1234), ("198.51.100.2", 38899), (LAN.address, 38899), ("192.0.2.7", 38899)):
            self.assertIsNone(parse_response(response(), peer, LAN))

    def test_dedup_and_ambiguous_identities(self):
        report = DiscoveryReport()
        registry = DeviceRegistry(report)
        first = DiscoveredDevice(MAC1, "192.0.2.2", LAN.key, "getPilot")
        registry.add(first)
        registry.add(first)
        self.assertEqual(report.devices, [first])
        registry.add(replace(first, ip="192.0.2.3"))
        self.assertFalse(report.devices)
        self.assertIn("varias IP", report.conflicts[0])
        report = DiscoveryReport()
        registry = DeviceRegistry(report)
        registry.add(first)
        registry.add(replace(first, mac=MAC2))
        self.assertFalse(report.devices)
        self.assertIn("varias MAC", report.conflicts[0])


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    def service(self, interfaces=(LAN,), script=None, **kwargs):
        self.endpoints = FakeEndpoints(script or (lambda *args: []))
        return DiscoveryService(lambda: list(interfaces), endpoint_factory=self.endpoints,
                                broadcast_wait=0.002, timeout=0.002, retries=1,
                                packets_per_second=1_000_000, **kwargs)

    async def test_broadcast_success_uses_correct_interface_and_no_mutations(self):
        def reply(method, target, interface):
            if target == str(interface.network.broadcast_address):
                return [(response(MAC1, method), ("192.0.2.2", 38899)),
                        (response(MAC2, method), ("192.0.2.3", 38899))]
            return []
        report = await self.service([VIRTUAL, LAN], reply).search()
        self.assertEqual(len(report.devices), 2)
        self.assertEqual(report.used, [LAN.key])
        self.assertTrue(all(t.closed for t in self.endpoints.transports))
        self.assertEqual(len(self.endpoints.transports), 1)
        self.assertEqual(report.invalid, 0)
        self.assertGreater(report.received, 0)

    async def test_unicast_fallback_discovers_when_broadcast_is_blocked(self):
        def reply(method, target, interface):
            if target == "192.0.2.5":
                return [(response(MAC1, method), (target, 38899))]
            return []
        report = await self.service(script=reply).search()
        self.assertEqual([d.ip for d in report.devices], ["192.0.2.5"])
        self.assertGreater(report.timeouts, 0)
        self.assertTrue(any(target == "192.0.2.5" for _, target in self.endpoints.transports[0].calls))

    async def test_virtual_is_tried_if_physical_finds_nothing(self):
        def reply(method, target, interface):
            if interface == VIRTUAL and target == str(VIRTUAL.network.broadcast_address):
                return [(response(MAC1, method), ("198.51.100.2", 38899)),
                        (response(MAC2, method), ("198.51.100.3", 38899))]
            return []
        report = await self.service([VIRTUAL, LAN], reply).search()
        self.assertEqual(report.used, [LAN.key, VIRTUAL.key])
        self.assertEqual(len(report.devices), 2)

    async def test_explicit_virtual_selection_is_respected(self):
        report = await self.service([LAN, VIRTUAL]).search(selected=VIRTUAL.key)
        self.assertEqual(report.used, [VIRTUAL.key])

    async def test_known_ip_is_probed_before_broadcast(self):
        known = [BulbConfig("bulb1", "Keep my name", "192.0.2.3", MAC1)]
        await self.service().search(known)
        self.assertEqual(self.endpoints.transports[0].calls[0], ("getPilot", "192.0.2.3"))

    async def test_explicit_tunnel_can_query_known_routed_ip_without_scanning_remote_subnet(self):
        tunnel = replace(VIRTUAL, prefix=32)
        def reply(method, target, interface):
            return [(response(MAC1, method), (target, 38899))] if target == "192.0.2.4" else []
        known = [BulbConfig("bulb1", "Remote known", "192.0.2.4", MAC1)]
        report = await self.service([tunnel], reply).search(known, selected=tunnel.key)
        self.assertEqual([d.ip for d in report.devices], ["192.0.2.4"])
        self.assertTrue(all(ip == "192.0.2.4" for _, ip in self.endpoints.transports[0].calls))

    async def test_large_subnet_is_not_silently_partially_scanned(self):
        report = await self.service([replace(LAN, prefix=16)]).search()
        self.assertEqual(len(self.endpoints.transports[0].calls), 4)
        self.assertTrue(any("unicast completo omitido" in note for note in report.notes))

    async def test_no_devices_and_no_interfaces_are_honest_diagnostics(self):
        report = await self.service().search()
        self.assertFalse(report.devices)
        self.assertGreater(report.sent, 0)
        self.assertEqual(report.received, 0)
        self.assertIn("HIPÓTESIS", report.text())
        self.assertIn("no demuestra", report.text())
        report = await self.service([]).search()
        self.assertFalse(report.sent)
        self.assertTrue(report.errors)

    async def test_invalid_datagrams_are_counted_not_identified(self):
        report = await self.service(script=lambda *args: [(b"invalid", ("192.0.2.2", 38899))]).search()
        self.assertGreater(report.invalid, 0)
        self.assertFalse(report.devices)

    async def test_cancel_closes_transport_without_light_commands(self):
        service = self.service()
        service.broadcast_wait = 60
        task = asyncio.create_task(service.search())
        for _ in range(100):
            if self.endpoints.transports:
                break
            await asyncio.sleep(0.001)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(self.endpoints.transports[0].closed)
        self.assertTrue(service.last_report.cancelled)

    async def test_total_deadline_returns_partial_report_and_closes_transport(self):
        service = self.service(deadline=0.02)
        service.broadcast_wait = 60
        report = await service.search()
        self.assertFalse(report.cancelled)
        self.assertTrue(any("límite total" in error for error in report.errors))
        self.assertTrue(self.endpoints.transports[0].closed)

    async def test_adapter_inventory_failure_does_not_crash(self):
        def failed():
            raise OSError("inventory unavailable")
        service = self.service()
        service.interface_provider = failed
        report = await service.search()
        self.assertTrue(any("inventory unavailable" in error for error in report.errors))

    async def test_unicast_concurrency_is_bounded(self):
        active, peak = set(), [0]
        interface = replace(LAN, prefix=27)
        def reply(method, target, adapter):
            if method == "getPilot" and target not in {str(adapter.network.broadcast_address), "255.255.255.255"}:
                active.add(target)
                peak[0] = max(peak[0], len(active))
                asyncio.get_running_loop().call_later(0.004, active.discard, target)
            return []
        service = self.service([interface], reply, concurrency=3)
        service.timeout = 0.008
        await service.search()
        self.assertEqual(peak[0], 3)

    async def test_global_packet_rate_is_limited(self):
        times = []
        endpoints = FakeEndpoints(lambda *args: times.append(time.monotonic()) or [])
        service = DiscoveryService(lambda: [LAN], endpoint_factory=endpoints, retries=1,
                                   broadcast_wait=0, max_hosts=0, packets_per_second=100)
        await service.search()
        self.assertEqual(len(times), 4)
        self.assertTrue(all(b - a >= 0.008 for a, b in zip(times, times[1:])))

    async def test_socket_bind_failure_is_reported_and_other_adapter_is_tried(self):
        service = self.service([LAN, VIRTUAL])
        good_factory = self.endpoints
        async def endpoint(factory, **kwargs):
            if kwargs["local_addr"][0] == LAN.address:
                raise OSError("bind failed")
            return await good_factory(factory, **kwargs)
        service.endpoint_factory = endpoint
        report = await service.search()
        self.assertIn(VIRTUAL.key, report.used)
        self.assertTrue(any("bind failed" in error for error in report.errors))
