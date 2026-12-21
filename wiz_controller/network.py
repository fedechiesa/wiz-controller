"""IPv4 adapter inventory. Windows IP Helper API; no shell or network changes."""
import ctypes as C
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Interface
import socket
import sys


@dataclass(frozen=True)
class NetworkInterface:
    index: int
    name: str
    address: str
    prefix: int
    description: str = ""
    up: bool = True
    gateway: bool = False
    metric: int = 0
    kind: int = 6

    @property
    def network(self):
        return IPv4Interface(f"{self.address}/{self.prefix}").network

    @property
    def virtual(self):
        text = (self.name + " " + self.description).casefold()
        return self.kind in {24, 131} or any(word in text for word in (
            "wsl", "docker", "hyper-v", "vethernet", "virtual", "vpn", "tap-", "tun", "wireguard"))

    @property
    def usable(self):
        ip = IPv4Address(self.address)
        return self.up and not (ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast)

    @property
    def key(self):
        return f"{self.index}:{self.address}/{self.prefix}"

    @property
    def priority(self):
        return (self.virtual, not self.gateway, self.kind not in {6, 71}, self.metric, self.index, self.address)


def select_interfaces(interfaces, selected=None):
    return sorted((item for item in interfaces if item.usable and (not selected or item.key == selected)),
                  key=lambda item: item.priority)


def fingerprint(interfaces):
    return tuple(sorted((i.key, i.up, i.gateway, i.metric) for i in interfaces))


# Fixed-width types mirror the Windows SDK, including the leading 8-byte unions.
U32, U64, P = C.c_uint32, C.c_uint64, C.c_void_p


class SocketAddress(C.Structure):
    _fields_ = [("pointer", P), ("length", C.c_int)]


class Unicast(C.Structure):
    pass


Unicast._fields_ = [("length", U32), ("flags", U32), ("next", C.POINTER(Unicast)),
                    ("address", SocketAddress), ("origin", U32), ("suffix", U32),
                    ("dad", U32), ("valid", U32), ("preferred", U32), ("lease", U32),
                    ("prefix", C.c_uint8)]


class Adapter(C.Structure):
    pass


Adapter._fields_ = [
    ("length", U32), ("index", U32), ("next", C.POINTER(Adapter)), ("adapter_name", C.c_char_p),
    ("unicast", C.POINTER(Unicast)), ("anycast", P), ("multicast", P), ("dns_server", P),
    ("dns_suffix", C.c_wchar_p), ("description", C.c_wchar_p), ("name", C.c_wchar_p),
    ("mac", C.c_ubyte * 8), ("mac_length", U32), ("flags", U32), ("mtu", U32),
    ("kind", U32), ("status", U32), ("ipv6_index", U32), ("zones", U32 * 16),
    ("prefixes", P), ("tx_speed", U64), ("rx_speed", U64), ("wins", P), ("gateways", P),
    ("metric", U32), ("ipv6_metric", U32),
]


def enumerate_interfaces():
    if sys.platform != "win32":
        raise OSError("La detección de interfaces requiere Windows; usá --interface IPv4/prefijo en el diagnóstico.")
    function = C.WinDLL("iphlpapi").GetAdaptersAddresses
    function.argtypes = [U32, U32, P, P, C.POINTER(U32)]
    function.restype = U32
    size = U32(15 * 1024)
    for _ in range(3):
        buffer = C.create_string_buffer(size.value)
        error = function(socket.AF_INET, 0x80 | 0x02 | 0x04 | 0x08, None, buffer, C.byref(size))
        if error != 111:  # ERROR_BUFFER_OVERFLOW; retry if an adapter changed.
            break
    if error == 232:  # ERROR_NO_DATA
        return []
    if error:
        raise OSError(error, "No se pudieron enumerar las interfaces IPv4 de Windows.")
    result = []
    current = C.cast(buffer, C.POINTER(Adapter))
    while current:
        adapter = current.contents
        address = adapter.unicast
        while address:
            entry = address.contents
            if entry.address.pointer and entry.address.length >= 8 and entry.prefix <= 32:
                raw = C.string_at(entry.address.pointer, entry.address.length)
                if int.from_bytes(raw[:2], "little") == socket.AF_INET and entry.dad == 4:
                    result.append(NetworkInterface(
                        adapter.index, adapter.name or "Adaptador", socket.inet_ntoa(raw[4:8]), entry.prefix,
                        adapter.description or "", adapter.status == 1, bool(adapter.gateways),
                        adapter.metric, adapter.kind))
            address = entry.next
        current = adapter.next
    return sorted(result, key=lambda item: item.priority)
