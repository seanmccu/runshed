"""Sleep on a Mac: the service hears that the Mac is about to sleep and clears its heartbeat first, so with the
fallback on, jobs queued meanwhile go to GitHub's runners instead of waiting for it to wake. While a VM runs, it keeps
the Mac from sleeping when idle (a closed lid still sleeps it). Both go through IOKit, the system's own power API,
with ctypes.

Elsewhere nothing happens: a Windows PC's service has no such notice here.
"""

from __future__ import annotations

import ctypes
import sys
import threading
from collections.abc import Callable
from typing import Protocol

# IOKit's power messages (IOKit/IOMessage.h)
CAN_SLEEP = 0xE0000270      # kIOMessageCanSystemSleep: idle sleep asks first; it may be refused, not here
WILL_SLEEP = 0xE0000280     # kIOMessageSystemWillSleep: sleep is coming; answer within 30 seconds
HAS_POWERED_ON = 0xE0000300  # kIOMessageSystemHasPoweredOn: awake again


class Power(Protocol):
    def watch(self, on_sleep: Callable[[], None], on_wake: Callable[[], None]) -> None:
        """Calls on_sleep before the computer sleeps (sleep waits for it) and on_wake after it wakes."""
        ...

    def keep_awake(self, awake: bool) -> None:
        """While awake, the computer doesn't sleep when idle."""
        ...


class NoPower:
    def watch(self, on_sleep: Callable[[], None], on_wake: Callable[[], None]) -> None:
        pass

    def keep_awake(self, awake: bool) -> None:
        pass


def handle(message: int, on_sleep: Callable[[], None], on_wake: Callable[[], None],
           allow: Callable[[], None]) -> None:
    """What the service does with one of IOKit's power messages. allow tells the system it may go on sleeping:
    always, even when on_sleep fails, or sleep would wait 30 seconds."""
    if message == WILL_SLEEP:
        try:
            on_sleep()
        finally:
            allow()
    elif message == CAN_SLEEP:
        allow()
    elif message == HAS_POWERED_ON:
        on_wake()


def for_platform(platform: str = sys.platform) -> Power:
    return MacPower() if platform == "darwin" else NoPower()


class MacPower:  # pragma: no cover (IOKit: checked on a Mac, not in CI)
    _ASSERTION = b"PreventUserIdleSystemSleep"

    def __init__(self) -> None:
        self._iokit = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
        self._cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        self._cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        self._cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        self._lock = threading.Lock()
        self._assertion: int | None = None
        self._callback: object = None   # kept, or ctypes frees it while IOKit still calls it

    def _cfstring(self, text: bytes) -> int:
        return int(self._cf.CFStringCreateWithCString(None, text, 0x08000100))  # kCFStringEncodingUTF8

    def watch(self, on_sleep: Callable[[], None], on_wake: Callable[[], None]) -> None:
        ready = threading.Event()
        failed: list[str] = []

        def loop() -> None:
            iokit, cf = self._iokit, self._cf
            callback_type = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                             ctypes.c_void_p)
            iokit.IORegisterForSystemPower.restype = ctypes.c_uint32
            iokit.IORegisterForSystemPower.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
                                                       callback_type, ctypes.POINTER(ctypes.c_uint32)]
            iokit.IONotificationPortGetRunLoopSource.restype = ctypes.c_void_p
            iokit.IONotificationPortGetRunLoopSource.argtypes = [ctypes.c_void_p]
            iokit.IOAllowPowerChange.argtypes = [ctypes.c_uint32, ctypes.c_long]
            cf.CFRunLoopGetCurrent.restype = ctypes.c_void_p
            cf.CFRunLoopAddSource.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
            port = ctypes.c_void_p()
            notifier = ctypes.c_uint32()
            root = ctypes.c_uint32(0)

            def on_message(refcon: int, service: int, message: int, argument: int | None) -> None:
                handle(message, on_sleep, on_wake, lambda: iokit.IOAllowPowerChange(root, argument or 0))

            self._callback = callback = callback_type(on_message)
            root.value = iokit.IORegisterForSystemPower(None, ctypes.byref(port), callback, ctypes.byref(notifier))
            if not root.value:
                failed.append("IORegisterForSystemPower failed")
                ready.set()
                return
            modes = ctypes.c_void_p.in_dll(cf, "kCFRunLoopCommonModes")
            cf.CFRunLoopAddSource(cf.CFRunLoopGetCurrent(), iokit.IONotificationPortGetRunLoopSource(port), modes)
            ready.set()
            cf.CFRunLoopRun()

        threading.Thread(target=loop, name="sleep-watch", daemon=True).start()
        ready.wait(10)
        if failed:
            raise OSError(failed[0])

    def keep_awake(self, awake: bool) -> None:
        with self._lock:
            if awake and self._assertion is None:
                self._iokit.IOPMAssertionCreateWithName.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                                                                    ctypes.POINTER(ctypes.c_uint32)]
                found = ctypes.c_uint32()
                if self._iokit.IOPMAssertionCreateWithName(self._cfstring(self._ASSERTION), 255,
                                                           self._cfstring(b"runshed: a CI job runs in a VM"),
                                                           ctypes.byref(found)) == 0:
                    self._assertion = found.value
            elif not awake and self._assertion is not None:
                self._iokit.IOPMAssertionRelease.argtypes = [ctypes.c_uint32]
                self._iokit.IOPMAssertionRelease(self._assertion)
                self._assertion = None
