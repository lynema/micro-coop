"""Copy files to and from the board over Wi-Fi (WebREPL, port 8266). Needs only Python 3 on the PC.

  python3 tools/board_wifi.py upload [--reset] FILE...      FILE... go to the board under their own names
  python3 tools/board_wifi.py backup DIR FILE...            the board's FILE... are saved in DIR
                                                            (DIR ending in / gets a dated folder inside it)

Env: BOARD_HOST (default 192.168.6.151), WEBREPL_PASSWORD (asked for when not set).
Not tested against a real board yet: try it on a file you can lose first.
"""
import base64, getpass, os, socket, struct, sys, time

HOST = os.environ.get("BOARD_HOST", "192.168.6.151")
PORT = 8266
TEXT, BIN = 1, 2


class WS:
    def __init__(self, host, port):
        self.s = socket.create_connection((host, port), timeout=15)
        self.buf = b""  # binary bytes received but not yet read
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall(("GET / HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (host, port, key)).encode())
        head = b""
        while not head.endswith(b"\r\n\r\n"):
            head += self._recv(1)
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise IOError("board did not accept the WebSocket: " + head.decode(errors="replace"))

    def _recv(self, n):
        data = b""
        while len(data) < n:
            chunk = self.s.recv(n - len(data))
            if not chunk:
                raise IOError("connection closed by the board")
            data += chunk
        return data

    def send(self, data, opcode=BIN):
        mask = os.urandom(4)
        n = len(data)
        head = bytes([0x80 | opcode]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n))
        self.s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def frame(self):
        """Next frame as (opcode, payload)."""
        b0, b1 = self._recv(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack(">H", self._recv(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", self._recv(8))[0]
        return b0 & 0x0F, self._recv(n)

    def binary(self, n):
        """Exactly n bytes of binary data. Text frames (the board's console output) are skipped."""
        while len(self.buf) < n:
            op, payload = self.frame()
            if op == BIN:
                self.buf += payload
        data, self.buf = self.buf[:n], self.buf[n:]  # a frame can hold more than was asked for
        return data


def connect(password):
    ws = WS(HOST, PORT)
    text = b""
    while not text.endswith(b"Password: "):
        op, payload = ws.frame()
        if op == TEXT:
            text += payload
    ws.send(password.encode() + b"\r", TEXT)
    text = b""
    while b">>> " not in text:
        op, payload = ws.frame()
        if op == TEXT:
            text += payload
        if b"denied" in text:
            raise IOError("wrong WebREPL password")
    return ws


def status(ws):
    sig, code = struct.unpack("<2sH", ws.binary(4))
    if sig != b"WB":
        raise IOError("unexpected reply from the board")
    return code


def request(ws, kind, size, name):
    name = name.encode()
    rec = struct.pack("<2sBBQLH64s", b"WA", kind, 0, 0, size, len(name), name)
    ws.send(rec[:10])
    ws.send(rec[10:])
    return status(ws)


def put(ws, path):
    data = open(path, "rb").read()
    name = os.path.basename(path)
    if request(ws, 1, len(data), name) != 0:
        raise IOError("the board refused " + name)
    for i in range(0, len(data), 1024):
        ws.send(data[i:i + 1024])
    if status(ws) != 0:
        raise IOError("the board could not write " + name)
    print("uploaded %s (%d bytes)" % (name, len(data)))


def get(ws, name, folder):
    if request(ws, 2, 0, name) != 0:
        print("not on the board: " + name)
        return
    data = b""
    while True:
        ws.send(b"\0")
        size = struct.unpack("<H", ws.binary(2))[0]
        if size == 0:
            break
        data += ws.binary(size)
    status(ws)
    with open(os.path.join(folder, os.path.basename(name)), "wb") as f:
        f.write(data)
    print("saved %s (%d bytes)" % (name, len(data)))


def main(argv):
    reset = "--reset" in argv
    args = [a for a in argv if a != "--reset"]
    if len(args) < 2 or args[0] not in ("upload", "backup"):
        print(__doc__)
        return 2
    password = os.environ.get("WEBREPL_PASSWORD") or getpass.getpass("WebREPL password: ")
    ws = connect(password)
    if args[0] == "upload":
        for path in args[1:]:
            put(ws, path)
        if reset:
            ws.send(b"\x03\x03import machine; machine.reset()\r\n", TEXT)
            print("board restarting")
    else:
        folder = args[1]
        if folder.endswith("/"):  # a dated folder inside it, like 2026-12-06_1524
            folder += time.strftime("%Y-%m-%d_%H%M")
        os.makedirs(folder, exist_ok=True)
        missed = []
        for name in args[2:]:
            try:
                get(ws, name, folder)
            except (IOError, struct.error):
                # the board drops the connection when a file is missing: note it and log in again
                print("not saved (missing on the board?): " + name)
                missed.append(name)
                ws = connect(password)
        if missed:
            print("not saved: " + ", ".join(missed))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
