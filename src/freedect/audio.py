"""Audio 8 kHz : codecs G.711, tonalités, détection de fréquence, fichiers WAV."""
import math
import wave
from array import array
from pathlib import Path

RATE = 8000
FRAME = 160  # échantillons par trame de 20 ms
SILENCE = bytes(FRAME * 2)


def _alaw_decode(b: int) -> int:
    b ^= 0x55
    seg, val = (b >> 4) & 7, ((b & 15) << 4) + 8
    if seg:
        val = (val + 0x100) << (seg - 1)
    return val if b & 0x80 else -val


def _ulaw_decode(b: int) -> int:
    b = ~b & 0xFF
    val = ((((b & 15) << 3) + 0x84) << ((b >> 4) & 7)) - 0x84
    return -val if b & 0x80 else val


def _encoder(decode_table: list[int]) -> bytes:
    """Table 16 bits -> code le plus proche, construite à partir du décodeur."""
    levels = sorted((v, c) for c, v in enumerate(decode_table))
    out, i = bytearray(65536), 0
    for s in range(-32768, 32768):
        while i + 1 < len(levels) and abs(levels[i + 1][0] - s) <= abs(levels[i][0] - s):
            i += 1
        out[s & 0xFFFF] = levels[i][1]
    return bytes(out)


class Codec:
    def __init__(self, name: str, payload: int, decoder):
        self.name, self.payload = name, payload
        self._dec = [decoder(b) for b in range(256)]
        self._enc = _encoder(self._dec)

    def decode(self, data: bytes) -> bytes:
        dec = self._dec
        return array("h", [dec[b] for b in data]).tobytes()

    def encode(self, pcm: bytes) -> bytes:
        enc = self._enc
        return bytes([enc[s] for s in memoryview(pcm).cast("H")])


PCMA = Codec("PCMA", 8, _alaw_decode)
PCMU = Codec("PCMU", 0, _ulaw_decode)
CODECS = {c.payload: c for c in (PCMA, PCMU)}


def tone(freqs, ms: int, level: float = 0.25) -> bytes:
    n = RATE * ms // 1000
    fade = min(80, n // 2) or 1  # évite les clics
    return array("h", [
        int(32767 * level / len(freqs) * min(1, i / fade, (n - i) / fade)
            * sum(math.sin(2 * math.pi * f * i / RATE) for f in freqs))
        for i in range(n)]).tobytes()


def power(pcm: bytes, freq: float) -> float:
    """Part de l'énergie portée par `freq` (algorithme de Goertzel), entre 0 et 1."""
    x = memoryview(pcm).cast("h")
    total = sum(s * s for s in x)
    if not total:
        return 0.0
    k, a, b = 2 * math.cos(2 * math.pi * freq / RATE), 0.0, 0.0
    for s in x:
        a, b = s + k * a - b, a
    return 2 * (a * a + b * b - k * a * b) / (len(x) * total)


def rms(pcm: bytes) -> float:
    x = memoryview(pcm).cast("h")
    return math.sqrt(sum(s * s for s in x) / len(x)) if len(x) else 0.0


def frames(pcm: bytes):
    size = FRAME * 2
    for i in range(0, len(pcm), size):
        yield pcm[i:i + size].ljust(size, b"\0")


def read_wav(path: Path) -> bytes:
    with wave.open(str(path), "rb") as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, RATE):
            raise ValueError(f"{path} doit être un WAV mono 16 bits à 8000 Hz")
        return w.readframes(w.getnframes())


def write_wav(path: Path, pcm: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", ""))
        w.writeframes(pcm)
