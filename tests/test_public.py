from __future__ import annotations

import socket

import pytest
from fakes import FakeHttp, reply

from runshed._errors import NotRunning, RunshedError
from runshed._http import Response
from runshed._public import TARGET, addresses, answering, missing

TRACE = r"^https://1\.1\.1\.1/cdn-cgi/trace$"
CHECKIP = r"^https://checkip\.amazonaws\.com/$"


def http(trace: Response, checkip: Response) -> FakeHttp:
    return FakeHttp().on("GET", TRACE, trace).on("GET", CHECKIP, checkip)


def test_the_address_both_services_give() -> None:
    fake = http(reply(200, b"fl=1\nh=1.1.1.1\nip=93.184.215.14\nts=1\n"), reply(200, b"93.184.215.14\n"))
    assert addresses(fake) == ("93.184.215.14",)
    assert all(headers["Accept"] == "text/plain" for _, _, _, headers in fake.requests)


def test_every_address_given_is_blocked() -> None:
    fake = http(reply(200, b"ip=93.184.215.14\n"), reply(200, b"93.184.215.99\n"))
    assert addresses(fake) == ("93.184.215.14", "93.184.215.99")


def test_one_service_is_enough() -> None:
    def down(method: str, url: str, json: object) -> Response:
        raise NotRunning(f"{url} did not answer")

    fake = FakeHttp().on("GET", TRACE, down).on("GET", CHECKIP, reply(200, b"93.184.215.14"))
    assert addresses(fake) == ("93.184.215.14",)


@pytest.mark.parametrize("trace, checkip", [
    (reply(503), reply(503)),
    (reply(200, b"ip=2606:4700::1\n"), reply(200, b"<html>no</html>")),
    (reply(200, b"ip=192.168.1.20\n"), reply(200, b"100.64.0.7\n")),   # not public: already blocked, and odd
])
def test_no_public_address_is_an_error(trace: Response, checkip: Response) -> None:
    with pytest.raises(RunshedError, match="can't find this computer's public address"):
        addresses(http(trace, checkip))


def test_missing_fails() -> None:
    with pytest.raises(RunshedError, match="no way to look up"):
        missing()


def test_answering_lists_the_ports_that_connect() -> None:
    tried: list[tuple[str, int, float]] = []

    def connect(address: str, port: int, timeout: float) -> bool:
        tried.append((address, port, timeout))
        return port in (22, 443)

    found = answering(["93.184.215.14"], [22, 80, 443], connect=connect, timeout=1)
    assert found == ["93.184.215.14:22", "93.184.215.14:443"]
    assert sorted(tried) == [("93.184.215.14", 22, 1), ("93.184.215.14", 80, 1), ("93.184.215.14", 443, 1)]
    assert all(TARGET.fullmatch(target) for target in found)
    assert answering([], connect=connect) == []


def test_answering_connects_for_real() -> None:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        assert answering(["127.0.0.1"], [port]) == [f"127.0.0.1:{port}"]
    assert answering(["127.0.0.1"], [port], timeout=1) == []
