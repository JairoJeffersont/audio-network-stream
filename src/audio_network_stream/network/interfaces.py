"""Escolha automática (ou manual) da interface de rede usada no endereço de acesso.

Critérios (em ordem de importância): interface ativa, IPv4 privado (RFC 1918),
rota padrão, tipo (Ethernet/Wi-Fi antes de outras), penalização forte para
interfaces virtuais (Docker, pontes, VPNs de laboratório etc.) e maior velocidade.
O resultado é apenas uma recomendação; o usuário pode escolher outra interface no
painel de controle.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

log = logging.getLogger("ans.network")

_VIRTUAL_PATTERNS = (
    "docker",
    "veth",
    "virbr",
    "br-",
    "vmnet",
    "vboxnet",
    "vnic",
    "virtualbox",
    "vmware",
    "hyper-v",
    "vethernet",
    "loopback",
    "dummy",
    "tun",
    "tap",
    "wg",
    "zt",
    "zerotier",
    "tailscale",
    "utun",
    "awdl",
    "llw",
    "bridge",
    "podman",
    "cni",
    "flannel",
    "kube",
)
_WIFI_PATTERNS = ("wl", "wifi", "wi-fi", "wireless", "wlan", "ath", "ra", "wlp")
_ETHERNET_PATTERNS = ("eth", "enp", "eno", "ens", "enx", "ethernet", "lan", "local area connection")


def is_private_ipv4(ip: str) -> bool:
    """True para IPv4 utilizável em LAN (privado, não loopback/link-local/multicast)."""
    try:
        addr = ipaddress.IPv4Address(ip)
    except ipaddress.AddressValueError:
        return False
    if addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        return False
    return bool(addr.is_private)


def _is_rfc1918(ip: str) -> bool:
    try:
        addr = ipaddress.IPv4Address(ip)
    except ipaddress.AddressValueError:
        return False
    return any(addr in net for net in (
        ipaddress.IPv4Network("10.0.0.0/8"),
        ipaddress.IPv4Network("172.16.0.0/12"),
        ipaddress.IPv4Network("192.168.0.0/16"),
    ))


def _is_cgnat(ip: str) -> bool:
    """True para 100.64.0.0/10 (faixa compartilhada, comum em Tailscale/VPNs)."""
    try:
        addr = ipaddress.IPv4Address(ip)
    except ipaddress.AddressValueError:
        return False
    return addr in ipaddress.IPv4Network("100.64.0.0/10")


def classify_interface(name: str, description: str = "") -> str:
    """Classifica a interface em ``wifi``, ``ethernet``, ``virtual`` ou ``other``."""
    lname = (name or "").lower()
    ldesc = (description or "").lower()
    for pattern in _VIRTUAL_PATTERNS:
        if lname.startswith(pattern) or pattern in lname:
            # VPNs de overlay (Tailscale/WireGuard) também são classificadas como
            # virtuais: recebem pontuação baixa, mas continuam disponíveis para
            # seleção manual no painel.
            return "virtual"
    if any(word in ldesc for word in ("virtual", "vmware", "virtualbox", "hyper-v", "docker", "loopback", "tap-windows", "wintun")):
        return "virtual"
    if any(lname.startswith(p) or p in lname for p in _WIFI_PATTERNS) or "wi-fi" in ldesc or "wireless" in ldesc:
        return "wifi"
    if any(lname.startswith(p) for p in _ETHERNET_PATTERNS) or "ethernet" in ldesc:
        return "ethernet"
    return "other"


def score_interface(
    name: str, ip: str, *, is_up: bool = True, speed_mbps: int = 0, default_route: bool = False, kind: str | None = None
) -> int:
    kind = kind or classify_interface(name)
    score = 0
    if not is_up:
        return -1000
    score += 10
    if kind == "virtual":
        score -= 60
    elif kind == "ethernet":
        score += 25
    elif kind == "wifi":
        score += 20
    else:
        score += 10
    if _is_rfc1918(ip):
        score += 40
    elif is_private_ipv4(ip) or _is_cgnat(ip):
        score += 10  # CGNAT (ex.: Tailscale 100.64.0.0/10)
    else:
        score += 5
    if default_route:
        score += 35
    if speed_mbps and speed_mbps > 0:
        score += min(10, int(speed_mbps) // 100)
    return score


@dataclass(frozen=True)
class InterfaceInfo:
    name: str
    ip: str
    netmask: str = ""
    is_up: bool = True
    speed_mbps: int = 0
    kind: str = "other"
    is_private: bool = False
    score: int = 0
    is_recommended: bool = False
    is_manual: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def default_route_interface(route_path: str | Path = "/proc/net/route") -> str:
    """Interface da rota padrão no Linux (via /proc/net/route). Vazio se indisponível."""
    try:
        lines = Path(route_path).read_text(encoding="ascii", errors="ignore").splitlines()[1:]
    except OSError:
        return ""
    best: tuple[int, str] | None = None
    for line in lines:
        parts = line.split()
        if len(parts) < 8:
            continue
        iface, destination, _gateway, flags, _ref, _use, metric, mask = parts[:8]
        try:
            flag_bits = int(flags, 16)
            metric_value = int(metric)
        except ValueError:
            continue
        if destination == "00000000" and mask == "00000000" and flag_bits & 0x2:
            if best is None or metric_value < best[0]:
                best = (metric_value, iface)
    return best[1] if best else ""


def list_interfaces(*, psutil_module=None, default_route: str | None = None) -> list[InterfaceInfo]:
    """Lista interfaces IPv4 utilizáveis (exclui loopback e link-local)."""
    if psutil_module is None:
        import psutil as psutil_module  # noqa: PLC0415
    try:
        addrs = psutil_module.net_if_addrs()
        stats = psutil_module.net_if_stats()
    except Exception as exc:  # noqa: BLE001
        log.warning("Não foi possível enumerar as interfaces de rede: %s", exc)
        return []
    if default_route is None:
        default_route = default_route_interface()
    items: list[InterfaceInfo] = []
    for name, addr_list in addrs.items():
        stat = stats.get(name)
        is_up = bool(getattr(stat, "isup", True)) if stat is not None else True
        speed = int(getattr(stat, "speed", 0) or 0) if stat is not None else 0
        for addr in addr_list:
            family = getattr(addr, "family", None)
            if family != socket.AF_INET:
                continue
            ip = str(getattr(addr, "address", "") or "")
            # Aceita IPv4 privado (LAN) ou público; descarta loopback, link-local,
            # multicast e 0.0.0.0.
            if not ip or not _is_public_candidate(ip):
                continue
            kind = classify_interface(name)
            score = score_interface(
                name, ip, is_up=is_up, speed_mbps=speed, default_route=(name == default_route), kind=kind
            )
            items.append(
                InterfaceInfo(
                    name=name,
                    ip=ip,
                    netmask=str(getattr(addr, "netmask", "") or ""),
                    is_up=is_up,
                    speed_mbps=speed,
                    kind=kind,
                    is_private=is_private_ipv4(ip),
                    score=score,
                    is_recommended=False,
                )
            )
            break  # um IPv4 por interface
    items.sort(key=lambda i: (-i.score, i.name.lower()))
    if items:
        top = items[0]
        items[0] = InterfaceInfo(**{**top.to_dict(), "is_recommended": True})
    return items


def _is_public_candidate(ip: str) -> bool:
    try:
        addr = ipaddress.IPv4Address(ip)
    except ipaddress.AddressValueError:
        return False
    return not (addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified)


@dataclass(frozen=True)
class NetworkSnapshot:
    interfaces: tuple[InterfaceInfo, ...]
    selected: InterfaceInfo | None
    url: str | None
    port: int
    manual: bool = False

    def to_dict(self) -> dict:
        return {
            "interfaces": [i.to_dict() for i in self.interfaces],
            "selected": self.selected.to_dict() if self.selected else None,
            "url": self.url,
            "port": self.port,
            "manual": self.manual,
        }

    @property
    def signature(self) -> tuple:
        return (
            self.selected.name if self.selected else "",
            self.selected.ip if self.selected else "",
            self.port,
            tuple((i.name, i.ip, i.is_up) for i in self.interfaces),
        )


def make_url(ip: str | None, port: int) -> str | None:
    if not ip:
        return None
    return f"http://{ip}:{port}"


def build_snapshot(interfaces: list[InterfaceInfo], preferred_name: str, port: int) -> NetworkSnapshot:
    """Seleciona a interface preferida (manual) ou a recomendada e monta a URL."""
    manual = False
    selected: InterfaceInfo | None = None
    if preferred_name:
        for item in interfaces:
            if item.name == preferred_name and item.is_up:
                manual = True
                selected = InterfaceInfo(**{**item.to_dict(), "is_manual": True})
                break
    if selected is None:
        recommended = next((i for i in interfaces if i.is_recommended), None)
        if recommended is None and interfaces:
            recommended = interfaces[0]
        selected = recommended
    snapshot = NetworkSnapshot(
        interfaces=tuple(interfaces),
        selected=selected,
        url=make_url(selected.ip if selected else None, port),
        port=port,
        manual=manual,
    )
    return snapshot


class NetworkWatcher:
    """Monitora as interfaces e o IP selecionado, notificando quando algo muda."""

    def __init__(
        self,
        port_provider: Callable[[], int],
        preferred_provider: Callable[[], str],
        on_change: Callable[[NetworkSnapshot], None],
        *,
        interval: float = 2.0,
        list_fn: Callable[..., list[InterfaceInfo]] = list_interfaces,
    ) -> None:
        self._port_provider = port_provider
        self._preferred_provider = preferred_provider
        self._on_change = on_change
        self._interval = float(interval)
        self._list_fn = list_fn
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_signature: tuple | None = None
        self._snapshot: NetworkSnapshot | None = None

    @property
    def snapshot(self) -> NetworkSnapshot | None:
        return self._snapshot

    def poll_once(self, notify: bool = True) -> NetworkSnapshot:
        port = int(self._port_provider())
        preferred = self._preferred_provider() or ""
        interfaces = self._list_fn()
        snapshot = build_snapshot(interfaces, preferred, port)
        changed = self._last_signature is None or snapshot.signature != self._last_signature
        self._last_signature = snapshot.signature
        self._snapshot = snapshot
        if changed and notify:
            try:
                self._on_change(snapshot)
            except Exception:  # noqa: BLE001
                log.exception("Erro no callback de mudança de rede")
        return snapshot

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self.poll_once()
            except Exception:  # noqa: BLE001
                log.exception("Erro inesperado no monitor de rede")

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="ans-network-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
        self._thread = None
