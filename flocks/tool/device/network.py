"""Extension point for network access by registered device instances."""

from __future__ import annotations

from dataclasses import dataclass
from threading import Lock
from typing import TYPE_CHECKING, Any, Mapping, Protocol

if TYPE_CHECKING:
    from flocks.tool.device.models import DeviceTestResult
    from flocks.tool.registry import ToolHandler


@dataclass(frozen=True, slots=True)
class DeviceProbe:
    device_id: str
    connector: str
    enabled: bool
    saved_url: str
    requested_url: str
    verify_ssl: bool
    has_draft: bool


class DeviceNetworkAccess(Protocol):
    async def probe(self, device: DeviceProbe) -> DeviceTestResult: ...

    def read_handler(
        self, connector: str, tool: str, arguments: Mapping[str, Any]
    ) -> ToolHandler | None: ...


_access: DeviceNetworkAccess | None = None
_registration = Lock()


def register(access: DeviceNetworkAccess) -> None:
    global _access
    with _registration:
        if _access is not None and _access is not access:
            raise RuntimeError("The registered device network policy cannot be replaced")
        _access = access


def current() -> DeviceNetworkAccess | None:
    return _access
