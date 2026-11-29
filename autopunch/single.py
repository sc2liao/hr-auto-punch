"""Only one copy runs. A second launch just asks the first copy to show its window."""
import socket
import threading
from typing import Callable, Optional

PORT = 47653
_server: Optional[socket.socket] = None


def acquire(on_show: Callable[[], None]) -> bool:
    """True if this process is the first copy. False if another copy exists (it has been told to show itself)."""
    global _server
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        srv.bind(("127.0.0.1", PORT))  # no SO_REUSEADDR on purpose: on Windows it would allow a second bind
        srv.listen(2)
    except OSError:
        srv.close()
        try:
            with socket.create_connection(("127.0.0.1", PORT), timeout=2) as conn:
                conn.sendall(b"show")
        except OSError:
            pass
        return False
    _server = srv

    def serve() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                try:
                    if conn.recv(16).startswith(b"show"):
                        on_show()
                except OSError:
                    pass

    threading.Thread(target=serve, name="single-instance", daemon=True).start()
    return True
