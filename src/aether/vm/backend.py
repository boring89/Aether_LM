"""What the VM component needs from a virtual machine, wherever it runs (12-13).

``VirtualMachine`` (machine.py) is the Mac's own VM under Virtualization.framework; ``RemoteVirtualMachine``
(remote.py) is one under QEMU on the G16, reached by ssh; ``SelectingVM`` picks one of the two at each boot.
``VMComponent`` uses only what is listed here, so the three are interchangeable to it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Protocol, runtime_checkable


@runtime_checkable
class VMBackend(Protocol):
    host: str | None  # "local", the G16's name (user@host), or None for a selecting VM between boots
    dir: Path  # a local directory for what is kept about the VM (boot-failures.log)
    cpus: int
    memory_mb: int
    console: Iterable[str]  # the last lines of the serial console, oldest first

    def provisioned(self) -> bool:
        """Is there a disk to boot from?"""

    def alive(self) -> bool:
        """Is the VM running?"""

    def renew(self, golden) -> None:
        """Make the next boot start from a fresh copy of the golden disk (stops the VM first)."""

    def start(self, network: bool = False) -> None:
        """Boot; no network device unless asked (only provisioning asks)."""

    def stop(self, timeout: float = 30.0) -> None:
        """Shut down; does nothing if not running."""

    def wait_agent(self, timeout: float = 180.0) -> dict:
        """Wait for the guest agent's ping; VMError AGENT_TIMEOUT or STOPPED if it does not come."""

    def call(self, op: str, **params) -> Any:
        """One request to the guest agent; its value, or VMError with the agent's code."""

    def snapshot(self, name: str) -> Any:
        """Save the disk as snapshot ``name``."""

    def snapshots(self) -> list[str]:
        """The snapshot names, sorted."""

    def drop_snapshot(self, name: str) -> None:
        """Delete a snapshot (no error if missing)."""

    def restore(self, name: str) -> None:
        """Replace the disk with a snapshot, rebooting if it was running."""
