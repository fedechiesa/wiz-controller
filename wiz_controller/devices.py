"""Identity reconciliation and recovery policy, without network, Tk or disk I/O."""
from dataclasses import replace


def reconcile_devices(config, devices):
    # Discovery has already discarded ambiguous IP/MAC pairs. Defend this port too.
    by_mac, by_ip = {}, {}
    for device in devices:
        by_mac.setdefault(device.mac, set()).add(device.ip)
        by_ip.setdefault(device.ip, set()).add(device.mac)
    safe = [d for d in devices if len(by_mac[d.mac]) == len(by_ip[d.ip]) == 1]
    identities = {d.mac: d for d in safe}
    addresses = {d.ip: d for d in safe}
    used = {bulb.mac for bulb in config.bulbs if bulb.mac}
    result, notes = [], []
    unbound = [d for d in identities.values() if d.mac not in used]
    placeholders = [b for b in config.bulbs if b.mac is None and b.ip in {"192.0.2.10", "192.0.2.11"}]
    initial = iter(sorted(unbound, key=lambda d: d.mac) if len(unbound) <= len(placeholders) else [])
    for bulb in config.bulbs:
        device = identities.get(bulb.mac) if bulb.mac else addresses.get(bulb.ip)
        if device and device.mac in used and bulb.mac != device.mac:
            device = None
        if device is None and bulb in placeholders:
            device = next(initial, None)
            while device and device.mac in used:
                device = next(initial, None)
        if device:
            used.add(device.mac)
            result.append(replace(bulb, ip=device.ip, mac=device.mac))
        else:
            result.append(bulb)
    # A partial move onto another channel's stale IP is not an atomic safe update.
    if len({b.ip for b in result}) != len(result) or len({b.mac for b in result if b.mac}) != sum(bool(b.mac) for b in result):
        return config, ["Una actualización de identidad/IP entra en conflicto con otro canal; no se modificó la configuración."]
    updated = replace(config, bulbs=result)
    unresolved = [d for d in safe if d.mac not in {b.mac for b in result}]
    if unresolved:
        notes.append("Hay bombillas nuevas sin vincular. Elegí su canal en Settings → Buscar bombillas.")
    return updated, notes


def bind_device(config, channel, device):
    if any(b.id != channel and (b.mac == device.mac or b.ip == device.ip) for b in config.bulbs):
        raise ValueError("Esa bombilla o dirección ya está vinculada al otro canal.")
    return replace(config, bulbs=[replace(b, ip=device.ip, mac=device.mac) if b.id == channel else b
                                  for b in config.bulbs])


class RecoveryPolicy:
    def __init__(self, minimum=60, maximum=300):
        self.minimum, self.maximum = minimum, maximum
        self.delay, self.next_due = minimum, 0

    def completed(self, now, recovered):
        self.next_due = now + (self.minimum if recovered else self.delay)
        self.delay = self.minimum if recovered else min(self.delay * 2, self.maximum)

    def due(self, now):
        return now >= self.next_due

    def network_changed(self):
        self.delay, self.next_due = self.minimum, 0
