import asyncio
import base64
import hashlib
import json
from queue import Queue
import threading
import unittest
from unittest.mock import AsyncMock, Mock, patch

from tests.support import TestDirectory
from wiz_controller.models import AppConfig, OBSConfig
from wiz_controller.obs import OBSClient, OBSEvent, OBSProtocolError, authentication
from wiz_controller.runtime import LightingRuntime
from wiz_controller.storage import Storage


def frame(op, **data):
    return {"op": op, "d": data}


HELLO = frame(0, rpcVersion=1)
IDENTIFIED = frame(2, negotiatedRpcVersion=1)


def status(active=False, **overrides):
    data = dict(requestId="wiz-stream-status", requestType="GetStreamStatus",
                requestStatus={"result": True}, responseData={"outputActive": active})
    data.update(overrides)
    return frame(7, **data)


def event(state, event_type="StreamStateChanged"):
    return frame(5, eventType=event_type, eventData={"outputState": "OBS_WEBSOCKET_OUTPUT_" + state})


class EndSession(Exception):
    pass


class FakeSocket:
    def __init__(self, frames=()):
        self.frames = list(frames)
        self.sent = []
        self.closed = False

    async def recv(self):
        if not self.frames:
            raise EndSession()
        value = self.frames.pop(0)
        if isinstance(value, Exception):
            raise value
        return json.dumps(value)

    async def send(self, value):
        self.sent.append(json.loads(value))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True


class OBSConfigTests(unittest.TestCase):
    def test_old_config_loads_disabled_without_writing_and_new_config_roundtrips(self):
        temp = TestDirectory()
        self.addCleanup(temp.cleanup)
        store = Storage(temp.path)
        old = AppConfig().to_dict()
        old.pop("obs")
        path = temp.path / "config.json"
        path.write_text(json.dumps(old), encoding="utf-8")
        previous = path.read_bytes()
        self.assertFalse(store.load_config().obs.enabled)
        self.assertEqual(path.read_bytes(), previous)
        config = AppConfig(obs=OBSConfig(enabled=True, scene="Streaming"))
        store.save_config(config)
        self.assertEqual(store.load_config(), config)
        self.assertNotIn('"password":', path.read_text(encoding="utf-8"))

    def test_invalid_obs_settings(self):
        for values in ({"enabled": 1}, {"port": True}, {"port": 0}, {"port": 65536},
                       {"host": "ws://localhost"}, {"host": "localhost/path"},
                       {"password_env": "bad key"}, {"enabled": True}, {"scene": ""}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                OBSConfig(**values)


class OBSProtocolTests(unittest.IsolatedAsyncioTestCase):
    def client(self, **kwargs):
        self.events = Queue()
        return OBSClient(OBSConfig(enabled=True, scene="Streaming"), self.events, 7, **kwargs)

    def stream_values(self):
        values = []
        while not self.events.empty():
            item = self.events.get_nowait()
            self.assertEqual(item.generation, 7)
            if item.kind == "stream":
                values.append(item.value)
        return values

    async def test_handshake_status_and_only_stream_boundaries(self):
        client = self.client()
        ws = FakeSocket([HELLO, IDENTIFIED, status(), event("STARTING"), event("STARTED"),
                         event("RECONNECTING"), event("RECONNECTED"), event("STOPPING"),
                         event("STOPPED"), event("STARTED", "RecordStateChanged")])
        with self.assertRaises(EndSession):
            await client.session(ws)
        self.assertEqual(self.stream_values(), [False, True, False])
        self.assertEqual(ws.sent[0], frame(1, rpcVersion=1, eventSubscriptions=64))
        self.assertEqual([x["d"]["requestType"] for x in ws.sent if x["op"] == 6], ["GetStreamStatus"])

    async def test_authentication_uses_environment_challenge_and_never_sends_password(self):
        client = self.client(environ={"WIZ_OBS_PASSWORD": "test-password"})
        ws = FakeSocket([frame(0, rpcVersion=1, authentication={"salt": "salt", "challenge": "challenge"}),
                         IDENTIFIED, status(True)])
        with self.assertRaises(EndSession):
            await client.session(ws)
        secret = base64.b64encode(hashlib.sha256(b"test-passwordsalt").digest())
        expected = base64.b64encode(hashlib.sha256(secret + b"challenge").digest()).decode()
        self.assertEqual(authentication("test-password", "salt", "challenge"), expected)
        self.assertEqual(ws.sent[0]["d"]["authentication"], expected)
        self.assertNotIn("test-password", json.dumps(ws.sent))

    async def test_missing_password_and_invalid_handshake_or_status_are_errors(self):
        for frames in ([frame(0, rpcVersion=1, authentication={"salt": "s", "challenge": "c"})],
                       [frame(0, rpcVersion=0)], [HELLO, frame(2, negotiatedRpcVersion=2)],
                       [HELLO, IDENTIFIED, status(requestStatus={"result": False})],
                       [HELLO, IDENTIFIED, status("false")], [[], IDENTIFIED]):
            with self.subTest(frames=frames), self.assertRaises(OBSProtocolError):
                await self.client(environ={}).session(FakeSocket(frames))

    async def test_event_before_initial_status_wins_over_stale_status(self):
        client = self.client()
        with self.assertRaises(EndSession):
            await client.session(FakeSocket([HELLO, IDENTIFIED, event("STARTED"), status(False)]))
        self.assertEqual(self.stream_values(), [True])

    async def test_reconnect_backoff_is_bounded_and_does_not_emit_stream_stop(self):
        connector = Mock(side_effect=OSError("secret server response"))
        sleep = AsyncMock(side_effect=[None] * 7 + [asyncio.CancelledError()])
        client = self.client(connector=connector, sleep=sleep)
        with self.assertRaises(asyncio.CancelledError):
            await client.run()
        self.assertEqual([x.args[0] for x in sleep.await_args_list], [1, 2, 4, 8, 16, 30, 30, 30])
        emitted = list(self.events.queue)
        self.assertFalse(any(x.kind == "stream" for x in emitted))
        self.assertNotIn("secret server response", str(emitted))
        self.assertIsNone(connector.call_args.kwargs["proxy"])

    async def test_reconnect_reconciles_status_and_closes_previous_connection(self):
        first = FakeSocket([HELLO, IDENTIFIED, status(True)])
        second = FakeSocket([HELLO, IDENTIFIED, status(False)])
        connector = Mock(side_effect=[first, second])
        client = self.client(connector=connector, sleep=AsyncMock(side_effect=[None, asyncio.CancelledError()]))
        with self.assertRaises(asyncio.CancelledError):
            await client.run()
        self.assertEqual(self.stream_values(), [True, False])
        self.assertTrue(first.closed and second.closed)

    async def test_disabled_client_does_not_import_or_connect(self):
        connector = Mock()
        client = OBSClient(OBSConfig(), Queue(), 1, connector=connector)
        await client.run()
        connector.assert_not_called()

    async def test_missing_optional_package_is_reported_without_retry(self):
        client = self.client(connector=Mock(side_effect=ImportError()), sleep=AsyncMock())
        await client.run()
        client.sleep.assert_not_called()
        self.assertIn("requirements-obs.txt", list(self.events.queue)[-1].value)

    async def test_handshake_timeout_closes_connection(self):
        ws = FakeSocket()
        async def blocked():
            await asyncio.Event().wait()
        ws.recv = blocked
        client = self.client(connector=Mock(return_value=ws), timeout=0.01,
                             sleep=AsyncMock(side_effect=asyncio.CancelledError()))
        with self.assertRaises(asyncio.CancelledError):
            await client.run()
        self.assertTrue(ws.closed)

    async def test_cancellation_while_listening_closes_authenticated_socket(self):
        listening = asyncio.Event()
        class IdleSocket(FakeSocket):
            async def recv(self):
                if self.frames:
                    return await super().recv()
                listening.set()
                await asyncio.Event().wait()
        ws = IdleSocket([HELLO, IDENTIFIED, status(True)])
        client = self.client(connector=Mock(return_value=ws))
        task = asyncio.create_task(client.run())
        try:
            await asyncio.wait_for(listening.wait(), 1)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(ws.closed)
        self.assertEqual(self.stream_values(), [True])


class OBSRuntimeTests(unittest.TestCase):
    def test_reconfiguration_and_shutdown_cancel_and_close_socket_without_bulbs(self):
        entered, closed = threading.Event(), threading.Event()
        class Socket(FakeSocket):
            async def recv(self):
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    closed.set()
        sockets = []
        def connector(*args, **kwargs):
            ws = Socket()
            sockets.append(ws)
            return ws
        service = Mock()
        with patch("wiz_controller.obs.OBSClient", side_effect=lambda *args: OBSClient(*args, connector=connector)):
            worker = LightingRuntime(service)
            try:
                cfg = OBSConfig(enabled=True, scene="Streaming")
                worker.configure_obs(cfg, Queue(), 1).result(1)
                self.assertTrue(entered.wait(1))
                worker.configure_obs(OBSConfig(), Queue(), 2).result(1)
                self.assertTrue(closed.wait(1))
                self.assertTrue(sockets[0].closed)
                entered.clear()
                worker.configure_obs(cfg, Queue(), 3).result(1)
                self.assertTrue(entered.wait(1))
            finally:
                worker.close()
                worker.thread.join(2)
        self.assertFalse(worker.thread.is_alive())
        self.assertTrue(sockets[-1].closed)
        service.execute.assert_not_called()
