from __future__ import annotations

import pytest

from runshed import _power


def test_sleep_waits_for_the_heartbeat_to_go_and_is_always_allowed() -> None:
    said: list[str] = []
    _power.handle(_power.WILL_SLEEP, lambda: said.append("sleep"), lambda: said.append("wake"),
                  lambda: said.append("allow"))
    assert said == ["sleep", "allow"]

    def broken() -> None:
        raise OSError("no network")

    said.clear()
    with pytest.raises(OSError):
        _power.handle(_power.WILL_SLEEP, broken, lambda: None, lambda: said.append("allow"))
    assert said == ["allow"]


def test_idle_sleep_is_allowed_and_waking_is_told() -> None:
    said: list[str] = []
    for message in (_power.CAN_SLEEP, _power.HAS_POWERED_ON, 0xE0000320):
        _power.handle(message, lambda: said.append("sleep"), lambda: said.append("wake"), lambda: said.append("allow"))
    assert said == ["allow", "wake"]


def test_elsewhere_nothing_happens() -> None:
    power = _power.for_platform("win32")
    assert isinstance(power, _power.NoPower)
    power.watch(lambda: None, lambda: None)
    power.keep_awake(True)
