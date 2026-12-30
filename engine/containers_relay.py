"""A socket in front of docker.sock that can cut one connection of a client and leave the others open."""
from pathlib import Path
import shutil
import socket
import tempfile
import threading


class Relay:
    def __init__(self, to):
        """`self.path`: where clients connect to. `to`: where that leads."""
        self.path = Path(tempfile.mkdtemp(prefix="relay-", dir="/tmp")) / "s"
        self.to, self.ends = to, []
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(str(self.path))
        self.server.listen(50)
        threading.Thread(target=self.accept, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.server.close()
        for client, engine, _ in self.ends:
            client.close()
            engine.close()
        shutil.rmtree(self.path.parent)

    def accept(self):
        while True:
            try:
                client = self.server.accept()[0]
            except OSError:
                return
            engine = socket.socket(socket.AF_UNIX)
            engine.connect(self.to)
            # What it begins with.
            self.ends.append((client, engine, first := bytearray()))
            threading.Thread(target=self.carry, args=(client, engine, first), daemon=True).start()
            threading.Thread(target=self.carry, args=(engine, client, None), daemon=True).start()

    def carry(self, here, there, first):
        try:
            while data := here.recv(65536):
                if first is not None and len(first) < 100:
                    first.extend(data[:100])
                there.sendall(data)
        except OSError:
            pass

    def cut(self, begin):
        """For the engine these connections have ended. The client does not hear of that. Answers how many there were."""
        mine = [engine for _, engine, first in self.ends if first.startswith(begin)]
        for engine in mine:
            engine.shutdown(socket.SHUT_RDWR)
        return len(mine)
