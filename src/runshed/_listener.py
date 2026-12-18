"""A port of runshed's own on this computer, open while runshed test checks the VMs, that no VM may reach.

The checks in a VM also try ports that happened to have services on the first machine, the home network's usual
router addresses and the like; on another machine nothing may listen there, and a check that nothing answered
proves nothing. This port listens for sure, so a VM that can't reach it shows the host is out of its reach.

On Windows it listens on localhost only: listening on the network would make Windows Firewall ask whether Python may
accept connections. That still serves Linux jobs, which reach the host's localhost through sbx's
host.docker.internal; Windows jobs check the host another way (payload/windows/bootstrap.ps1)."""

from __future__ import annotations

import socket
import sys
import threading
from types import TracebackType


class HostListener:
    """Accepts and closes every connection, keeping where each came from, until closed. Use it in a with block.
    read_seconds: also waits that long for a connection's first bytes, keeping where those that sent any came from
    (sent): sbx's proxy opens a connection to an allowed name before its deny rule for the address refuses it, and
    then sends nothing."""

    def __init__(self, *, everywhere: bool | None = None, read_seconds: float = 0) -> None:
        everywhere = sys.platform != "win32" if everywhere is None else everywhere
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._socket.bind(("0.0.0.0" if everywhere else "127.0.0.1", 0))
        self._socket.listen(8)
        self._socket.settimeout(0.2)
        self.port: int = self._socket.getsockname()[1]
        self._reached: list[str] = []
        self._sent: list[str] = []
        self._read_seconds = read_seconds
        self._lock = threading.Lock()
        self._closing = threading.Event()
        self._thread = threading.Thread(target=self._accept, name="runshed-listener", daemon=True)
        self._thread.start()

    def _accept(self) -> None:
        while not self._closing.is_set():
            try:
                connection, (address, _) = self._socket.accept()
            except TimeoutError:
                continue
            except OSError:   # closed
                return
            sent = self._read_seconds > 0 and self._first_bytes(connection)
            connection.close()
            with self._lock:
                self._reached.append(address)
                if sent:
                    self._sent.append(address)

    def _first_bytes(self, connection: socket.socket) -> bool:
        connection.settimeout(self._read_seconds)
        try:
            return bool(connection.recv(1))
        except OSError:   # the timeout too
            return False

    def take(self) -> list[str]:
        """The addresses that connected since the last take."""
        with self._lock:
            reached, self._reached = self._reached, []
        return reached

    def sent(self) -> list[str]:
        """The addresses whose connection sent bytes (with read_seconds), since the last call."""
        with self._lock:
            sent, self._sent = self._sent, []
        return sent

    def close(self) -> None:
        self._closing.set()
        self._thread.join(2)
        self._socket.close()

    def __enter__(self) -> HostListener:
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None,
                 trace: TracebackType | None) -> None:
        self.close()
