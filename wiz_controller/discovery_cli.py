"""Standalone read-only diagnostic; never starts Tk, OBS or lighting commands."""
import argparse
import asyncio
import json
from ipaddress import IPv4Interface
from pathlib import Path

from .discovery import DiscoveryService
from .models import BulbConfig
from .network import NetworkInterface, enumerate_interfaces


def main(argv=None):
    parser = argparse.ArgumentParser(description="Buscar WiZ por UDP 38899 sin cambiar su iluminación.")
    parser.add_argument("--interface", action="append", default=[], metavar="IPv4/PREFIJO",
                        help="Usar solo estas direcciones locales (incluye virtuales si se eligen explícitamente)")
    parser.add_argument("--ip", action="append", default=[], help="IP manual conocida, hasta dos")
    parser.add_argument("--output", type=Path, help="Guardar diagnóstico JSON; incluye IP y MAC privadas")
    args = parser.parse_args(argv)
    if len(args.ip) > 2:
        parser.error("Se admiten hasta dos IP manuales.")
    try:
        known = [BulbConfig(f"bulb{index + 1}", f"Luz {index + 1}", ip) for index, ip in enumerate(args.ip)]
        override = []
        for index, value in enumerate(args.interface):
            address = IPv4Interface(value)
            override.append(NetworkInterface(index, "Interfaz explícita", str(address.ip), address.network.prefixlen))
    except ValueError as error:
        parser.error(str(error))
    service = DiscoveryService(interface_provider=(lambda: override) if override else enumerate_interfaces)
    try:
        report = asyncio.run(service.search(known, selected=override[0].key if len(override) == 1 else None))
    except KeyboardInterrupt:
        print("Búsqueda cancelada. No se cambió la iluminación ni la configuración.")
        return 130
    print(report.text())
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if report.devices else 1


if __name__ == "__main__":
    raise SystemExit(main())
