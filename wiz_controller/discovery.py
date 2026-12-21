"""Read-only WiZ UDP discovery, explicitly bound to each IPv4 adapter."""
import asyncio
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from ipaddress import IPv4Address
import json
import time

from .models import normalize_mac
from .network import enumerate_interfaces, select_interfaces

PORT = 38899
METHODS = ("getPilot", "getSystemConfig")


@dataclass(frozen=True)
class DiscoveredDevice:
    mac: str
    ip: str
    interface: str
    method: str
    module: str = ""


def parse_response(data, peer, interface, allowed_sources=()):
    """No identity from errors, arbitrary UDP services or malformed MACs."""
    try:
        ip, port = peer
        address = IPv4Address(ip)
        if (port != PORT or (address not in interface.network and ip not in allowed_sources) or ip == interface.address
                or address.is_multicast or address.is_unspecified
                or (interface.prefix < 31 and address in {interface.network.network_address, interface.network.broadcast_address})):
            return None
        if len(data) > 8192:
            return None
        message = json.loads(data)
        if not isinstance(message, dict) or "error" in message:
            return None
        method, result = message.get("method"), message.get("result")
        if method not in METHODS or not isinstance(result, dict):
            return None
        if method == "getPilot" and type(result.get("state")) is not bool:
            return None
        if method == "getSystemConfig" and not any(isinstance(result.get(key), str) and result[key]
                                                    for key in ("moduleName", "fwVersion")):
            return None
        return DiscoveredDevice(normalize_mac(result.get("mac")), ip, interface.key, method,
                                str(result.get("moduleName", ""))[:100])
    except (ValueError, TypeError, UnicodeError):
        return None


@dataclass
class DiscoveryReport:
    started: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    interfaces: list = field(default_factory=list)
    used: list[str] = field(default_factory=list)
    broadcasts: list[str] = field(default_factory=list)
    devices: list[DiscoveredDevice] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    sent: int = 0
    received: int = 0
    invalid: int = 0
    timeouts: int = 0
    cancelled: bool = False
    elapsed: float = 0

    def to_dict(self):
        result = asdict(self)
        result["interfaces"] = [{**asdict(item), "subnet": str(item.network),
                                 "netmask": str(item.network.netmask),
                                 "broadcast": str(item.network.broadcast_address), "virtual": item.virtual}
                                for item in self.interfaces]
        return result

    def text(self):
        lines = ["WiZ Controller · diagnóstico de descubrimiento", f"Fecha UTC: {self.started}",
                 "HECHOS OBSERVADOS", f"Duración: {self.elapsed:.1f} s · Cancelado: {self.cancelled}"]
        for item in self.interfaces:
            lines.append(f"Interfaz: {item.name} · {item.address}/{item.prefix} · máscara {item.network.netmask} · "
                         f"broadcast {item.network.broadcast_address} · activa={item.up} · virtual={item.virtual} · "
                         f"gateway={item.gateway} · métrica={item.metric} · usada={item.key in self.used}")
        lines += ["Broadcasts enviados: " + (", ".join(self.broadcasts) or "ninguno"),
                  f"Consultas UDP enviadas: {self.sent} · datagramas recibidos: {self.received} · inválidos: {self.invalid}",
                  f"Ventanas de espera sin respuesta válida: {self.timeouts}",
                  f"Dispositivos identificados sin conflicto: {len(self.devices)}"]
        lines += [f"WiZ: {d.ip} · MAC {d.mac} · interfaz {d.interface} · {d.method} · {d.module}" for d in self.devices]
        lines += ["Conflicto: " + note for note in self.conflicts]
        lines += ["Error: " + note for note in self.errors]
        lines += ["Nota: " + note for note in self.notes]
        if not self.devices:
            lines += ["HIPÓTESIS (no demostradas por esta prueba)",
                      "Firewall, aislamiento WiFi/mesh/invitados/VLAN, control local deshabilitado o bombillas sin conexión.",
                      "Que el celular controle las luces o que funcione ping/ARP no demuestra acceso a WiZ por UDP 38899.",
                      "No se modificaron firewall, router ni ajustes de Windows."]
        return "\n".join(lines)


class DeviceRegistry:
    def __init__(self, report):
        self.report = report
        self.observations = {}
        self.replies = {}

    def add(self, device):
        key = (device.interface, device.ip)
        self.replies[key] = self.replies.get(key, 0) + 1
        previous = self.observations.get((device.mac, device.ip))
        self.observations[(device.mac, device.ip)] = (replace(previous, module=previous.module or device.module)
                                                     if previous else device)
        by_mac, by_ip = {}, {}
        for item in self.observations.values():
            by_mac.setdefault(item.mac, set()).add(item.ip)
            by_ip.setdefault(item.ip, set()).add(item.mac)
        conflicts = [f"MAC {mac} respondió desde varias IP: {', '.join(sorted(ips))}" for mac, ips in by_mac.items() if len(ips) > 1]
        conflicts += [f"IP {ip} informó varias MAC" for ip, macs in by_ip.items() if len(macs) > 1]
        self.report.conflicts = sorted(conflicts)
        self.report.devices = sorted((d for d in self.observations.values()
                                      if len(by_mac[d.mac]) == 1 and len(by_ip[d.ip]) == 1), key=lambda d: d.mac)


class DiscoveryProtocol(asyncio.DatagramProtocol):
    def __init__(self, interface, report, registry, allowed_sources=()):
        self.interface, self.report, self.registry = interface, report, registry
        self.allowed_sources = allowed_sources

    def datagram_received(self, data, peer):
        self.report.received += 1
        device = parse_response(data, peer, self.interface, self.allowed_sources)
        if device is None:
            self.report.invalid += 1
        else:
            self.registry.add(device)

    def error_received(self, error):
        message = f"{self.interface.name}: UDP {type(error).__name__}: {error}"
        if message not in self.report.errors and len(self.report.errors) < 20:
            self.report.errors.append(message)


class DiscoveryService:
    def __init__(self, interface_provider=enumerate_interfaces, *, endpoint_factory=None,
                 broadcast_wait=0.8, timeout=0.35, retries=2, concurrency=12,
                 packets_per_second=60, max_hosts=512, max_interfaces=8, deadline=45):
        self.interface_provider = interface_provider
        self.endpoint_factory = endpoint_factory
        self.broadcast_wait, self.timeout, self.retries = broadcast_wait, timeout, retries
        self.concurrency, self.packet_interval = concurrency, 1 / packets_per_second
        self.max_hosts, self.max_interfaces = max_hosts, max_interfaces
        self.deadline = deadline
        self.last_report = None

    async def interfaces(self):
        return await asyncio.to_thread(self.interface_provider)

    async def search(self, known=(), *, selected=None, progress=lambda message: None):
        try:
            async with asyncio.timeout(self.deadline):
                return await self._search(known, selected=selected, progress=progress)
        except TimeoutError:
            report = self.last_report
            report.cancelled = False
            report.errors.append(f"Se alcanzó el límite total de búsqueda ({self.deadline} s); el resultado puede ser parcial.")
            return report

    async def _search(self, known, *, selected, progress):
        report = self.last_report = DiscoveryReport()
        registry = DeviceRegistry(report)
        started = time.monotonic()
        send_lock = asyncio.Lock()
        last_send = 0.0

        async def send(transport, ip, method):
            nonlocal last_send
            async with send_lock:
                await asyncio.sleep(max(0, last_send + self.packet_interval - time.monotonic()))
                try:
                    transport.sendto(json.dumps({"method": method, "params": {}}).encode(), (ip, PORT))
                    report.sent += 1
                except OSError as error:
                    message = f"Envío {ip}: {error}"
                    if message not in report.errors and len(report.errors) < 20:
                        report.errors.append(message)
                last_send = time.monotonic()

        def enough():
            macs = {bulb.mac for bulb in known if bulb.mac}
            found = {device.mac for device in report.devices}
            return macs.issubset(found) and len(found) >= max(2, len(macs))

        async def query(transport, interface, targets, wait):
            broadcast = any(ip in {str(interface.network.broadcast_address), "255.255.255.255"} for ip in targets)
            def replies():
                return sum(count for (key, ip), count in registry.replies.items()
                           if key == interface.key and (broadcast or ip in targets))
            before = replies()
            for ip in targets:
                for method in METHODS:
                    await send(transport, ip, method)
            await asyncio.sleep(wait)
            if replies() == before:
                report.timeouts += 1

        try:
            report.interfaces = await self.interfaces()
            candidates = select_interfaces(report.interfaces, selected)
            if len(candidates) > self.max_interfaces:
                report.notes.append(f"Se limita la búsqueda a {self.max_interfaces} interfaces; elegí una interfaz para probar las restantes.")
            if not candidates:
                report.errors.append("No hay una interfaz IPv4 activa utilizable para esta selección.")
            for interface in candidates[:self.max_interfaces]:
                report.used.append(interface.key)
                progress(f"Buscando en {interface.name} · {interface.address}/{interface.prefix}…")
                transport = None
                try:
                    factory = self.endpoint_factory or asyncio.get_running_loop().create_datagram_endpoint
                    routed = {bulb.ip for bulb in known} if selected == interface.key else set()
                    transport, _ = await factory(lambda: DiscoveryProtocol(interface, report, registry, routed),
                                                 local_addr=(interface.address, 0), allow_broadcast=True,
                                                 family=2)
                    ips = []
                    for bulb in known:
                        address = IPv4Address(bulb.ip)
                        if (address in interface.network or bulb.ip in routed) and bulb.ip != interface.address:
                            ips.append(bulb.ip)
                    if ips:
                        await query(transport, interface, sorted(set(ips)), self.timeout)
                    if interface.prefix < 31:
                        broadcasts = [str(interface.network.broadcast_address), "255.255.255.255"]
                        for _ in range(self.retries):
                            report.broadcasts.extend(f"{interface.name}: {ip}" for ip in broadcasts
                                                     if f"{interface.name}: {ip}" not in report.broadcasts)
                            await query(transport, interface, broadcasts, self.broadcast_wait)
                            if enough():
                                break
                    if not enough():
                        count = interface.network.num_addresses - (2 if interface.prefix < 31 else 0)
                        if count > self.max_hosts:
                            report.notes.append(f"{interface.network}: unicast completo omitido ({count} hosts; límite {self.max_hosts}). Usá una IP manual.")
                        else:
                            progress(f"Sin suficientes respuestas por broadcast. Probando unicast en {interface.network}…")
                            hosts = [str(ip) for ip in interface.network.hosts() if str(ip) != interface.address]
                            semaphore = asyncio.Semaphore(self.concurrency)

                            async def probe(ip):
                                async with semaphore:
                                    await query(transport, interface, [ip], self.timeout)

                            # At most max_hosts coroutines; no /16 task explosion.
                            for _ in range(self.retries):
                                missing = [ip for ip in hosts if not any(d.ip == ip for d in report.devices)]
                                await asyncio.gather(*(probe(ip) for ip in missing))
                                if enough():
                                    break
                    if enough():
                        report.notes.append("Se encontraron las identidades esperadas; las interfaces de menor prioridad no fueron necesarias.")
                        break
                except OSError as error:
                    report.errors.append(f"{interface.name}: {type(error).__name__}: {error}")
                finally:
                    if transport is not None:
                        transport.close()
            return report
        except asyncio.CancelledError:
            report.cancelled = True
            raise
        except Exception as error:
            report.errors.append(f"Descubrimiento: {type(error).__name__}: {error}")
            return report
        finally:
            report.elapsed = time.monotonic() - started
