"""Descoberta de rede local: interfaces, escolha do IP adequado e detecção de mudanças."""

from .interfaces import (
    InterfaceInfo,
    NetworkSnapshot,
    NetworkWatcher,
    build_snapshot,
    classify_interface,
    default_route_interface,
    is_private_ipv4,
    list_interfaces,
)

__all__ = [
    "InterfaceInfo",
    "NetworkSnapshot",
    "NetworkWatcher",
    "build_snapshot",
    "classify_interface",
    "default_route_interface",
    "is_private_ipv4",
    "list_interfaces",
]
