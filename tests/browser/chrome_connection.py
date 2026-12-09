"""Small loopback WebSocket transport for the Chrome acceptance runner."""

from base64 import b64encode
from hashlib import sha1
from os import urandom
from socket import SHUT_RDWR, create_connection
from struct import pack, unpack
from threading import Lock
from urllib.parse import urlsplit


class ChromeConnection:
    def __init__(self, url):
        self.target = urlsplit(url)
        if self.target.scheme != "ws" or self.target.hostname != "127.0.0.1":
            raise ValueError("Chrome DevTools must use a loopback WebSocket.")

    def __enter__(self):
        self.socket = create_connection((self.target.hostname, self.target.port), timeout=10)
        self.stream = self.socket.makefile("rb")
        self.lock = Lock()
        try:
            self.handshake()
            self.socket.settimeout(None)
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            self.socket.shutdown(SHUT_RDWR)
        except OSError:
            pass
        self.stream.close()
        self.socket.close()

    def handshake(self):
        key = b64encode(urandom(16)).decode("ascii")
        request = (
            f"GET {self.target.path} HTTP/1.1\r\nHost: {self.target.netloc}\r\n"
            "Connection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Version: 13\r\n"
            f"Sec-WebSocket-Key: {key}\r\n\r\n"
        )
        self.socket.sendall(request.encode("ascii"))
        status = self.stream.readline().split()
        headers = {}
        while line := self.stream.readline().strip():
            name, value = line.split(b":", 1)
            headers[name.lower()] = value.strip()
        expected = b64encode(sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest())
        if status[1:2] != [b"101"] or headers.get(b"sec-websocket-accept") != expected:
            raise ConnectionError("Chrome DevTools did not accept the WebSocket connection.")

    def send_frame(self, opcode, data):
        mask = urandom(4)
        size = len(data)
        if size < 126:
            encoded_length = bytes([0x80 | size])
        elif size <= 65535:
            encoded_length = b"\xfe" + pack("!H", size)
        else:
            encoded_length = b"\xff" + pack("!Q", size)
        payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(data))
        with self.lock:
            self.socket.sendall(bytes([0x80 | opcode]) + encoded_length + mask + payload)

    def send(self, message):
        self.send_frame(1, message.encode("utf-8"))

    def messages(self):
        fragments = []
        while header := self.stream.read(2):
            first, second = header
            opcode = first & 0x0F
            size = second & 0x7F
            if size == 126:
                size, = unpack("!H", self.stream.read(2))
            elif size == 127:
                size, = unpack("!Q", self.stream.read(8))
            if second & 0x80 or size > 16 * 1024 * 1024:
                raise ConnectionError("Invalid Chrome DevTools frame.")
            data = self.stream.read(size)
            if opcode == 8:
                break
            if opcode == 9:
                self.send_frame(10, data)
                continue
            if opcode not in {0, 1}:
                continue
            fragments.append(data)
            if first & 0x80:
                yield b"".join(fragments).decode("utf-8")
                fragments.clear()
