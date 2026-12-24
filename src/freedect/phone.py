"""Le téléphone : une ligne, plusieurs navigateurs, un répondeur."""
import asyncio
import logging
import time
from collections import deque

from .audio import CODECS, SILENCE, frames, read_wav, rms, tone
from .config import Config
from .numbers import is_telemarketing, may_dial, normalize
from .rtp import RtpStream
from .sip import Dialog, SipAgent
from .store import Store

log = logging.getLogger("freedect")
RECLAIM = 12        # secondes pour revenir après une coupure du navigateur
MAX_MESSAGE = 120
QUIET_END = 6       # silence qui termine un message vocal
QUIET_LEVEL = 120
DIAL_TIMEOUT = 90
DEAD_LINE = 60      # plus aucun paquet de la passerelle : l'appel est perdu
BEEP = tone([880], 350)
CHIME = b"".join(tone([f], 260, 0.2) for f in (523, 659, 784)) + SILENCE * 15


class Client:
    """Un navigateur connecté. La file bornée évite qu'un onglet lent bloque les autres."""
    def __init__(self, label: str):
        self.label = label
        self.queue: deque = deque(maxlen=400)
        self.ready = asyncio.Event()

    def push(self, item) -> None:
        self.queue.append(item)
        self.ready.set()

    async def next(self):
        while not self.queue:
            self.ready.clear()
            await self.ready.wait()
        return self.queue.popleft()


class Call:
    def __init__(self, dialog: Dialog | None, outgoing: bool, number: str, rtp: RtpStream):
        self.dialog, self.outgoing, self.number, self.rtp = dialog, outgoing, number, rtp
        self.owner: Client | None = None
        self.phase = "dialing" if outgoing else "ringing"
        self.answered = 0.0
        self.telemarketing = is_telemarketing(number)
        self.message = bytearray()
        self.recording = False
        self.tasks: set[asyncio.Task] = set()

    def spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task


class Phone:
    def __init__(self, cfg: Config, store: Store):
        self.cfg, self.store = cfg, store
        self.sip = SipAgent(cfg.gateway, cfg.gateway_port, self._incoming)
        self.clients: set[Client] = set()
        self.call: Call | None = None
        self._opening = False
        self._tasks: set[asyncio.Task] = set()

    async def start(self) -> None:
        await self.sip.start(self.cfg.sip_host, self.cfg.sip_port)
        log.info("SIP en écoute sur %s:%d, passerelle %s", self.sip.ip, self.sip.port, self.cfg.gateway)

    async def stop(self) -> None:
        if self.call:
            self.call.dialog.hangup()
            await asyncio.sleep(0.05)
        self.sip.stop()

    # -- état envoyé aux navigateurs
    @property
    def online(self) -> bool:
        seen = self.sip.last_seen
        return self.cfg.demo or bool(seen and asyncio.get_running_loop().time() - seen < 900)

    def state(self, client: Client) -> dict:
        c = self.call
        call = c and {
            "phase": c.phase, "outgoing": c.outgoing, "number": c.number, "name": self.store.name(c.number),
            "telemarketing": c.telemarketing, "mine": c.owner is client, "on": c.owner.label if c.owner else "",
            "seconds": int(time.time() - c.answered) if c.answered else 0,
            "lost": c.rtp.lost,
        }
        return {"t": "state", "online": self.online, "demo": self.cfg.demo, "dial": self.cfg.dial, "call": call}

    def refresh(self) -> None:
        for client in self.clients:
            client.push(self.state(client))

    def send_history(self, *clients: Client) -> None:
        history = {"t": "history", "calls": self.store.history()}
        for client in clients or self.clients:
            client.push(history)

    def join(self, client: Client) -> None:
        self.clients.add(client)
        client.push(self.state(client))
        self.send_history(client)

    def leave(self, client: Client) -> None:
        self.clients.discard(client)
        c = self.call
        if c and c.owner is client:
            c.owner = None
            c.rtp.flush()
            if c.phase == "dialing":
                c.dialog.hangup()
            else:
                c.spawn(self._abandoned(c))
            self.refresh()

    async def _abandoned(self, c: Call) -> None:
        await asyncio.sleep(RECLAIM)
        if not c.owner:
            c.dialog.hangup("navigateur déconnecté")

    # -- ligne -> téléphone
    def _incoming(self, d: Dialog) -> None:
        if self.call or self._opening:
            d.reject(486)
            return
        self._opening = True
        task = asyncio.create_task(self._ring(d))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _ring(self, d: Dialog) -> None:
        try:
            c = await self._new_call(d, False, normalize(d.number))
        except OSError as e:
            log.error("appel refusé : %s", e)
            return d.reject(480)
        finally:
            self._opening = False
        d.on_end = lambda _, reason: self._ended(c, reason)
        d.on_progress = lambda _: self._set_media(c)
        if d.state == "ended":  # raccroché pendant l'ouverture
            return self._ended(c, "l'appelant a raccroché")
        d.ring()
        log.info("appel entrant : %s", c.number or "masqué")
        silent = c.telemarketing and self.cfg.telemarketing == "silent"
        if self.cfg.voicemail_after or silent:
            c.spawn(self._voicemail(c, 1 if silent else self.cfg.voicemail_after))
        if not silent:
            self.refresh()

    async def _new_call(self, d: Dialog | None, outgoing: bool, number: str) -> Call:
        rtp = await RtpStream.open(lambda pcm: self._heard(pcm), self.cfg.sip_host, self.cfg.rtp_ports)
        self.call = Call(d, outgoing, number, rtp)
        return self.call

    def _set_media(self, c: Call) -> None:
        if m := c.dialog.media:
            c.rtp.codec, c.rtp.dtmf_payload, c.rtp.remote = CODECS[m.codec], m.dtmf, (m.host, m.port)
            c.rtp.start()

    def _heard(self, pcm: bytes) -> None:
        c = self.call
        if not c:
            return
        if c.owner:
            c.owner.push(pcm)
        elif c.recording:
            c.message += pcm

    def _pick_up(self, c: Call) -> None:
        self._set_media(c)
        c.dialog.answer(c.rtp.port)
        c.answered = time.time()
        c.spawn(self._watch(c))

    async def _watch(self, c: Call) -> None:
        loop = asyncio.get_running_loop()
        c.rtp.last_rx = loop.time()
        while loop.time() - c.rtp.last_rx < DEAD_LINE:
            await asyncio.sleep(5)
        c.dialog.hangup("plus de son venant de la ligne")

    async def _voicemail(self, c: Call, delay: float) -> None:
        await asyncio.sleep(delay)
        if c.phase != "ringing":
            return
        c.phase = "voicemail"
        self._pick_up(c)
        self.refresh()
        await asyncio.sleep(0.8)
        greeting = self.store.folder / "annonce.wav"
        try:
            pcm = read_wav(greeting) if greeting.exists() else CHIME
        except (ValueError, OSError, EOFError) as e:
            log.warning("annonce ignorée : %s", e)
            pcm = CHIME
        loop = asyncio.get_running_loop()
        due = loop.time()
        for frame in frames(pcm + BEEP):
            if c.owner:
                return
            c.rtp.send(frame)
            due += 0.02
            await asyncio.sleep(max(0, due - loop.time()))
        c.recording = True
        quiet = 0
        for _ in range(MAX_MESSAGE):
            size = len(c.message)
            await asyncio.sleep(1)
            if c.owner:
                return
            quiet = quiet + 1 if rms(bytes(c.message[size:])) < QUIET_LEVEL else 0
            if quiet >= QUIET_END:
                break
        c.dialog.hangup("message terminé")

    def _ended(self, c: Call, reason: str) -> None:
        if self.call is not c:
            return
        self.call = None
        for task in c.tasks:
            if task is not asyncio.current_task():
                task.cancel()
        c.rtp.close()
        message = bytes(c.message)
        if rms(message) < QUIET_LEVEL:
            message = b""
        if c.phase == "voicemail":
            outcome = "voicemail" if message else "missed"
        else:
            outcome = "answered" if c.answered else "failed" if c.outgoing else "missed"
            message = b""
        seconds = int(time.time() - c.answered) if c.answered else 0
        self.store.add_call(c.outgoing, c.number, seconds, outcome, message)
        log.info("appel terminé : %s (reçus %d, perdus %d)", reason, c.rtp.received, c.rtp.lost)
        for client in self.clients:
            client.push({"t": "end", "reason": reason, "mine": c.owner is client})
        self.refresh()
        self.send_history()

    # -- navigateurs -> téléphone
    def audio(self, client: Client, pcm: bytes) -> None:
        c = self.call
        if c and c.owner is client and c.phase == "active" and len(pcm) == len(SILENCE):
            c.rtp.send(pcm)

    def take(self, client: Client) -> None:
        """Décroche, reprend un appel en cours sur un autre appareil, ou interrompt le répondeur."""
        c = self.call
        if not c or c.phase == "dialing" or c.owner is client:
            return
        c.owner = client
        c.rtp.flush()
        ringing, c.phase, c.recording = c.phase == "ringing", "active", False
        if ringing:
            self._pick_up(c)
        self.refresh()

    async def dial(self, client: Client, number: str) -> None:
        number = normalize(number)
        if self.call or self._opening:
            raise ValueError("La ligne est déjà occupée.")
        if not may_dial(number, self.cfg.dial):
            raise ValueError("Ce numéro est bloqué par la configuration (FREEDECT_DIAL).")
        self._opening = True
        try:
            c = await self._new_call(None, True, number)
            c.owner = client
            c.dialog = self.sip.call(number, c.rtp.port, on_progress=lambda _: self._set_media(c),
                                     on_answer=lambda _: self._answered(c), on_end=lambda _, r: self._ended(c, r))
        finally:
            self._opening = False
        c.spawn(self._give_up(c))
        if client not in self.clients:
            c.dialog.hangup()
        self.refresh()

    async def _give_up(self, c: Call) -> None:
        await asyncio.sleep(DIAL_TIMEOUT)
        if c.phase == "dialing":
            c.dialog.hangup("pas de réponse")

    def _answered(self, c: Call) -> None:
        self._set_media(c)
        c.phase, c.answered = "active", time.time()
        c.spawn(self._watch(c))
        self.refresh()

    def hangup(self, client: Client) -> None:
        if self.call and (self.call.owner in (client, None)):
            self.call.dialog.hangup()

    def digit(self, client: Client, d: str) -> None:
        if self.call and self.call.owner is client and self.call.phase == "active":
            self.call.rtp.digit(d)
