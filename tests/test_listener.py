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
