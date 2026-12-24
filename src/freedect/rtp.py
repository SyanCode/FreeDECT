"""Transport audio RTP (RFC 3550) et touches DTMF (RFC 4733)."""
import asyncio
import secrets
import struct
from collections import deque
from typing import Callable

from .audio import FRAME, PCMA, SILENCE, Codec

DTMF = "0123456789*#ABCD"
MAX_QUEUE = 6  # 120 ms de micro en attente au plus : au-delà, on jette le plus vieux
MAX_GAP = 5


class RtpStream(asyncio.DatagramProtocol):
    def __init__(self, on_audio: Callable[[bytes], None]):
        self.on_audio = on_audio
        self.codec: Codec = PCMA
        self.dtmf_payload = 101
        self.remote: tuple[str, int] | None = None
        self.received = self.sent = self.lost = 0
        self.last_rx = asyncio.get_running_loop().time()
        self._queue: deque[bytes] = deque()
        self._digits: deque[str] = deque()
        self._seq, self._ts = secrets.randbelow(1 << 16), secrets.randbelow(1 << 32)
        self._ssrc, self._expected = secrets.randbits(32), None
        self._rx_ssrc = None
        self._mark, self._task, self.transport = True, None, None

    @classmethod
    async def open(cls, on_audio, host: str = "0.0.0.0", ports: tuple[int, int] = (40000, 40100)) -> "RtpStream":
        loop = asyncio.get_running_loop()
        for port in range(ports[0], ports[1], 2):
            try:
                _, self = await loop.create_datagram_endpoint(lambda: cls(on_audio), local_addr=(host, port))
                return self
            except OSError:
                continue
        raise OSError(f"aucun port RTP libre entre {ports[0]} et {ports[1]}")

    def connection_made(self, transport) -> None:
        self.transport = transport

    @property
    def port(self) -> int:
        return self.transport.get_extra_info("sockname")[1]

    def start(self) -> None:
        if not self._task:
            self._task = asyncio.create_task(self._pace())

    def close(self) -> None:
        if self._task:
            self._task.cancel()
        self.transport.close()

    def send(self, pcm: bytes) -> None:
        self._queue.append(pcm)
        while len(self._queue) > MAX_QUEUE:
            self._queue.popleft()

    def flush(self) -> None:
        self._queue.clear()

    def digit(self, d: str) -> None:
        if d in DTMF:
            self._digits.append(d)

    def _packet(self, payload: int, body: bytes, ts: int, mark: bool = False) -> None:
        if self.remote:
            head = struct.pack("!BBHII", 0x80, payload | (0x80 if mark else 0), self._seq, ts, self._ssrc)
            self.transport.sendto(head + body, self.remote)
            self.sent += 1
        self._seq = (self._seq + 1) & 0xFFFF

    async def _pace(self) -> None:
        """Une trame toutes les 20 ms, sur une horloge absolue : aucun décalage ne s'accumule."""
        loop = asyncio.get_running_loop()
        due, digit, step = loop.time(), "", 0
        while True:
            if not digit and self._digits:
                digit, step = self._digits.popleft(), 0
                start = self._ts
            if digit:
                step += 1
                # 100 ms de touche, 3 paquets de fin, puis 60 ms de pause
                if step <= 8:
                    end = step > 5
                    body = struct.pack("!BBH", DTMF.index(digit), 10 | (0x80 if end else 0), min(step, 5) * FRAME)
                    self._packet(self.dtmf_payload, body, start, step == 1)
                elif step >= 11:
                    digit = ""
                self._queue.clear()
                self._mark = True
            else:
                pcm = self._queue.popleft() if self._queue else SILENCE
                self._packet(self.codec.payload, self.codec.encode(pcm), self._ts, self._mark)
                self._mark = False
            self._ts = (self._ts + FRAME) & 0xFFFFFFFF
            due += 0.02
            if (wait := due - loop.time()) < -0.2:
                due, wait = loop.time(), 0  # machine figée : on repart au lieu de rattraper en rafale
            await asyncio.sleep(max(0, wait))

    def datagram_received(self, data: bytes, addr) -> None:
        if not self.remote or addr[0] != self.remote[0] or len(data) < 12 or data[0] >> 6 != 2:
            return
        if data[1] & 0x7F != self.codec.payload:
            return
        seq, _, ssrc = struct.unpack("!HII", data[2:12])
        start = 12 + 4 * (data[0] & 15)
        if data[0] & 0x10 and len(data) >= start + 4:
            start += 4 + 4 * struct.unpack("!H", data[start + 2:start + 4])[0]
        body = data[start:len(data) - data[-1]] if data[0] & 0x20 else data[start:]
        if not body:
            return
        if ssrc != self._rx_ssrc:
            self._rx_ssrc, self._expected = ssrc, seq
        gap = (seq - self._expected) & 0xFFFF
        if gap >= 0x8000:  # doublon ou paquet en retard
            return
        self.received += 1
        self.lost += gap if gap < 1000 else 0
        self._expected = (seq + 1) & 0xFFFF
        self.last_rx = asyncio.get_running_loop().time()
        pcm = self.codec.decode(body)
        if 0 < gap <= MAX_GAP:
            pcm = bytes(len(pcm)) * gap + pcm  # garde le rythme malgré la perte
        self.on_audio(pcm)
