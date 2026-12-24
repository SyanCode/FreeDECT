"""Fausse passerelle : joue le HT813, la ligne et le correspondant, en vrai SIP et vrai RTP."""
import asyncio

from .audio import CODECS, frames, tone
from .rtp import RtpStream
from .sip import SipAgent

MELODY = b"".join(tone([f], ms, 0.22) for f, ms in ((392, 180), (523, 180), (659, 180), (784, 360), (659, 180), (784, 500)))


class FakeGateway:
    """Le correspondant joue une mélodie, puis renvoie en écho tout ce que tu dis."""
    def __init__(self, sip_port: int, talk: bytes = MELODY, echo: bool = True):
        self.sip = SipAgent("127.0.0.1", sip_port, self._called)
        self.talk, self.echo = talk, echo
        self.rtp: RtpStream | None = None
        self.dialog = None
        self.heard = bytearray()
        self._task = None

    async def start(self) -> int:
        await self.sip.start("127.0.0.1", 0)
        return self.sip.port

    def _audio(self, pcm: bytes) -> None:
        self.heard += pcm
        if self.echo and self._task and self._task.done():
            self.rtp.send(pcm)

    async def _open(self) -> None:
        self.rtp = await RtpStream.open(self._audio, "127.0.0.1", (41000, 41100))
        self.heard.clear()

    async def ring(self, number: str = "0442000000") -> None:
        """Un appel arrive sur la ligne."""
        await self._open()
        self.dialog = self.sip.call(number="freedect", rtp_port=self.rtp.port, caller=number,
                                    on_answer=self._connected, on_end=self._closed)

    def _called(self, d) -> None:
        self._pending = asyncio.create_task(self._answer(d))

    async def _answer(self, d) -> None:
        self.dialog = d
        await self._open()
        d.on_end = self._closed
        d.ring()
        await asyncio.sleep(2)
        if d.state == "early":
            d.answer(self.rtp.port)
            self._connected(d)

    def _connected(self, d) -> None:
        self.rtp.codec, self.rtp.remote = CODECS[d.media.codec], (d.media.host, d.media.port)
        self.rtp.start()
        self._task = asyncio.create_task(self._speak())

    async def _speak(self) -> None:
        await asyncio.sleep(0.4)
        loop = asyncio.get_running_loop()
        due = loop.time()
        for frame in frames(self.talk):
            self.rtp.send(frame)
            due += 0.02
            await asyncio.sleep(max(0, due - loop.time()))

    def _closed(self, d, reason: str) -> None:
        if self._task:
            self._task.cancel()
        self._task = None
        self.rtp.close()

    def stop(self) -> None:
        if self.dialog and self.dialog.state != "ended":
            self._closed(self.dialog, "")
        self.sip.stop()
