"""Read-only obs-websocket v5 adapter. Runs on the existing asyncio worker."""
import asyncio
import base64
from dataclasses import dataclass
import hashlib
import json
import os


@dataclass(frozen=True)
class OBSEvent:
    generation: int
    kind: str
    value: bool | str


class OBSProtocolError(Exception):
    pass


def authentication(password, salt, challenge):
    def digest(value):
        return base64.b64encode(hashlib.sha256(value.encode("utf-8")).digest()).decode("ascii")
    return digest(digest(password + salt) + challenge)


def websocket_connect(*args, **kwargs):
    # Disabled installations don't import or need the optional dependency.
    from websockets.asyncio.client import connect
    return connect(*args, **kwargs)


class OBSClient:
    def __init__(self, config, events, generation, *, connector=websocket_connect,
                 environ=None, timeout=5, sleep=asyncio.sleep):
        self.config, self.events, self.generation = config, events, generation
        self.connector, self.timeout, self.sleep = connector, timeout, sleep
        self.environ = os.environ if environ is None else environ

    def emit(self, kind, value):
        self.events.put(OBSEvent(self.generation, kind, value))

    async def receive(self, ws, timeout=None):
        raw = await asyncio.wait_for(ws.recv(), timeout) if timeout else await ws.recv()
        message = json.loads(raw)
        if not isinstance(message, dict) or not isinstance(message.get("d"), dict):
            raise OBSProtocolError()
        return message

    async def session(self, ws):
        hello = await self.receive(ws, self.timeout)
        if hello.get("op") != 0 or hello["d"].get("rpcVersion", 0) < 1:
            raise OBSProtocolError()
        identify = {"rpcVersion": 1, "eventSubscriptions": 1 << 6}
        auth = hello["d"].get("authentication")
        if auth is not None:
            password = self.environ.get(self.config.password_env)
            if password is None:
                raise OBSProtocolError("password_missing")
            identify["authentication"] = authentication(password, auth["salt"], auth["challenge"])
        await ws.send(json.dumps({"op": 1, "d": identify}))
        identified = await self.receive(ws, self.timeout)
        if identified.get("op") != 2 or identified["d"].get("negotiatedRpcVersion") != 1:
            raise OBSProtocolError()
        await ws.send(json.dumps({"op": 6, "d": {
            "requestType": "GetStreamStatus", "requestId": "wiz-stream-status"}}))
        # Events may arrive before the status response. The latest event wins,
        # preventing an older snapshot response from overwriting that event.
        latest_event = None
        async with asyncio.timeout(self.timeout):
            while True:
                message = await self.receive(ws)
                active = self.stream_event(message)
                if active is not None:
                    latest_event = active
                data = message["d"]
                if message.get("op") == 7 and data.get("requestId") == "wiz-stream-status":
                    if data.get("requestType") != "GetStreamStatus" or data.get("requestStatus", {}).get("result") is not True:
                        raise OBSProtocolError()
                    active = data.get("responseData", {}).get("outputActive")
                    if type(active) is not bool:
                        raise OBSProtocolError()
                    self.emit("status", "OBS conectado.")
                    self.emit("stream", active if latest_event is None else latest_event)
                    break
        while True:
            active = self.stream_event(await self.receive(ws))
            if active is not None:
                self.emit("stream", active)

    @staticmethod
    def stream_event(message):
        data = message["d"]
        if message.get("op") == 5 and data.get("eventType") == "StreamStateChanged":
            state = data.get("eventData", {}).get("outputState")
            if state == "OBS_WEBSOCKET_OUTPUT_STARTED":
                return True
            if state == "OBS_WEBSOCKET_OUTPUT_STOPPED":
                return False
        # STARTING/STOPPING and OBS's own streaming reconnect aren't boundaries.
        return None

    async def run(self):
        if not self.config.enabled:
            return
        delay = 1
        while True:
            self.emit("status", "Conectando con OBS…")
            try:
                async with self.connector(
                    f"ws://{self.config.host}:{self.config.port}", proxy=None,
                    open_timeout=self.timeout, close_timeout=1,
                    ping_interval=20, ping_timeout=10, max_size=64 * 1024,
                ) as ws:
                    await self.session(ws)
            except asyncio.CancelledError:
                raise
            except ImportError:
                self.emit("error", "OBS requiere instalar requirements-obs.txt. Las luces siguen disponibles.")
                return
            except Exception as error:
                # Never expose server text, password, auth hashes or raw frames.
                reason = ("Falta la variable de contraseña OBS." if isinstance(error, OBSProtocolError)
                          and error.args == ("password_missing",) else
                          "OBS desconectado: revisá servidor, puerto, contraseña y protocolo v5.")
                self.emit("error", f"{reason} Reintento en {delay} s.")
            await self.sleep(delay)
            delay = min(delay * 2, 30)
