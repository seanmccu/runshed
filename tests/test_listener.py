import socket

from runshed._listener import HostListener


def test_the_listener_keeps_who_connected_until_taken() -> None:
    with HostListener(everywhere=False) as listener:
        assert listener.take() == []
        with socket.create_connection(("127.0.0.1", listener.port), timeout=5):
            pass
        for _ in range(50):
            reached = listener.take()
            if reached:
                break
            socket.socket().close()
            import time
            time.sleep(0.05)
        assert reached == ["127.0.0.1"]
        assert listener.take() == []
    with HostListener() as listener:   # on the network too, except on Windows
        assert listener.port > 0


def test_the_listener_can_tell_a_connection_that_sends_from_one_that_doesnt() -> None:
    import time
    with HostListener(everywhere=False, read_seconds=0.5) as listener:
        socket.create_connection(("127.0.0.1", listener.port), timeout=5).close()
        with socket.create_connection(("127.0.0.1", listener.port), timeout=5) as connection:
            connection.sendall(b"x")
        time.sleep(1.5)
        assert listener.take() == ["127.0.0.1", "127.0.0.1"]
        assert listener.sent() == ["127.0.0.1"]
        assert listener.sent() == []
