"""Agent SIP minimal en UDP (RFC 3261), pour une seule passerelle du réseau local.

Tout paquet qui ne vient pas de l'adresse de la passerelle est ignoré : ce n'est pas un
serveur SIP ouvert, et il ne doit jamais être exposé à internet.
"""
import asyncio
import logging
import re
import secrets
import socket
from dataclasses import dataclass, field
from typing import Callable

from .audio import CODECS

log = logging.getLogger("freedect.sip")
T1, T2, TIMEOUT = 0.5, 4.0, 32.0
COMPACT = {"i": "call-id", "m": "contact", "l": "content-length", "f": "from", "t": "to", "v": "via",
           "c": "content-type", "k": "supported"}
REASONS = {100: "Trying", 180: "Ringing", 200: "OK", 405: "Method Not Allowed", 480: "Temporarily Unavailable",
           481: "Call/Transaction Does Not Exist", 486: "Busy Here", 487: "Request Terminated",
           488: "Not Acceptable Here", 603: "Decline"}
ALLOW = "INVITE, ACK, CANCEL, BYE, OPTIONS, REGISTER"


@dataclass
class Message:
    start: str
    headers: list[tuple[str, str]]
    body: str = ""

    @classmethod
    def parse(cls, data: bytes) -> "Message":
        head, _, body = data.decode("utf-8", "replace").partition("\r\n\r\n")
        lines = re.sub(r"\r\n[ \t]+", " ", head).split("\r\n")
        headers = []
        for line in lines[1:]:
            name, sep, value = line.partition(":")
            if not sep:
                raise ValueError("en-tête invalide")
            name = name.strip().lower()
            headers.append((COMPACT.get(name, name), value.strip()))
        msg = cls(lines[0], headers, body)
        if not all(msg.get(h) for h in ("via", "from", "to", "call-id", "cseq")):
            raise ValueError("en-tête obligatoire absent")
        msg.cseq  # valide le format
        msg.status if msg.is_response else msg.method
        return msg

    def get(self, name: str, default: str = "") -> str:
        return next((v for n, v in self.headers if n == name), default)

    def all(self, name: str) -> list[str]:
        return [v for n, v in self.headers if n == name]

    @property
    def is_response(self) -> bool:
        return self.start.startswith("SIP/2.0 ")

    @property
    def status(self) -> int:
        return int(self.start.split(" ")[1])

    @property
    def method(self) -> str:
        method, _, version = self.start.split(" ")
        if version != "SIP/2.0":
            raise ValueError("version SIP inconnue")
        return method

    @property
    def cseq(self) -> tuple[int, str]:
        n, method = self.get("cseq").split()
        return int(n), method


def uri_of(value: str) -> str:
    m = re.search(r"<([^>]+)>", value)
    return m[1] if m else value.split(";")[0].strip()


def tag_of(value: str) -> str:
    m = re.search(r";\s*tag=([^;\s]+)", value.rpartition(">")[2] if ">" in value else value)
    return m[1] if m else ""


def user_of(value: str) -> str:
    m = re.match(r"(?:sips?|tel):([^@;]+)", uri_of(value))
    return m[1] if m else ""


def caller_of(msg: Message) -> str:
    """Numéro présenté, ou "" s'il est masqué."""
    for name in ("p-asserted-identity", "p-preferred-identity", "from"):
        number = re.sub(r"[ .()-]", "", user_of(msg.get(name)))
        if re.fullmatch(r"\+?\d{2,20}", number):
            return number
    return ""


@dataclass
class Media:
    host: str
    port: int
    codec: int
    dtmf: int


def parse_sdp(body: str) -> Media:
    host, port, payloads, dtmf = "", 0, [], 101
    for line in body.splitlines():
        if line.startswith("c=IN IP4 "):
            host = line[9:].split("/")[0].strip()
        elif line.startswith("m=audio "):
            parts = line.split()
            port, payloads = int(parts[1]), [int(p) for p in parts[3:] if p.isdigit()]
        elif m := re.match(r"a=rtpmap:(\d+) telephone-event/8000", line, re.I):
            dtmf = int(m[1])
    codec = next((p for p in payloads if p in CODECS), None)
    if codec is None or not host or not port:
        raise ValueError("aucun codec commun (G.711 attendu)")
    return Media(host, port, codec, dtmf)


def build_sdp(ip: str, port: int, codecs: list[int], dtmf: int) -> str:
    sid = secrets.randbelow(1 << 31)
    return "\r\n".join([
        "v=0", f"o=freedect {sid} {sid} IN IP4 {ip}", "s=FreeDECT", f"c=IN IP4 {ip}", "t=0 0",
        f"m=audio {port} RTP/AVP {' '.join(map(str, codecs))} {dtmf}",
        *(f"a=rtpmap:{c} {CODECS[c].name}/8000" for c in codecs),
        f"a=rtpmap:{dtmf} telephone-event/8000", f"a=fmtp:{dtmf} 0-15", "a=ptime:20", "a=sendrecv", ""])


@dataclass
class Dialog:
    """Un appel. `state` : early -> confirmed -> ended."""
    sip: "SipAgent"
    call_id: str
    outgoing: bool
    local: str
    remote: str
    target: str
    addr: tuple[str, int]
    number: str = ""
    invite: Message | None = None
    media: Media | None = None
    cseq: int = 1
    remote_cseq: int = 0
    state: str = "early"
    branch: str = ""
    on_progress: Callable[["Dialog"], None] = lambda d: None
    on_answer: Callable[["Dialog"], None] = lambda d: None
    on_end: Callable[["Dialog", str], None] = lambda d, reason: None
    _last: str = ""
    _sdp: str = ""
    _seen: bool = False
    _cancelled: bool = False
    _timers: dict[str, asyncio.Task] = field(default_factory=dict)

    # -- envoi avec retransmission
    def _repeat(self, name: str, text: str, on_timeout=None) -> None:
        async def loop():
            wait, total = T1, 0.0
            while total < TIMEOUT:
                await asyncio.sleep(wait)
                total, wait = total + wait, min(wait * 2, T2)
                self.sip.send(text, self.addr)
            if on_timeout:
                on_timeout()
        self._stop(name)
        self.sip.send(text, self.addr)
        self._timers[name] = asyncio.create_task(loop())

    def _stop(self, name: str) -> None:
        if task := self._timers.pop(name, None):
            if task is not asyncio.current_task():
                task.cancel()

    def _request(self, method: str, cseq: int, branch: str = "", body: str = "", to: str = "") -> str:
        ip = self.sip.ip
        lines = [f"{method} {self.target} SIP/2.0",
                 f"Via: SIP/2.0/UDP {ip}:{self.sip.port};rport;branch={branch or new_branch()}",
                 "Max-Forwards: 70", f"From: {self.local}", f"To: {to or self.remote}", f"Call-ID: {self.call_id}",
                 f"CSeq: {cseq} {method}", f"Contact: <sip:freedect@{ip}:{self.sip.port}>", "User-Agent: FreeDECT"]
        return assemble(lines, body)

    def _reply(self, status: int, body: str = "") -> str:
        self._last = self.sip.reply(self.invite, status, tag_of(self.local), body)
        return self._last

    # -- actions
    def ring(self) -> None:
        self.sip.send(self._reply(180), self.addr)

    def answer(self, rtp_port: int) -> None:
        self._sdp = build_sdp(self.sip.ip, rtp_port, [self.media.codec], self.media.dtmf)
        self.state = "confirmed"
        self._repeat("answer", self._reply(200, self._sdp), lambda: self.hangup("sans réponse de la passerelle"))

    def reject(self, status: int = 486) -> None:
        if self.state == "early":
            self._repeat("final", self._reply(status), None)
            self._end("rejeté")

    def hangup(self, reason: str = "raccroché") -> None:
        if self.state == "ended":
            return
        if self.state == "early" and not self.outgoing:
            return self.reject()
        if self.state == "early":
            self._cancelled = True
            if self._seen:
                self.sip.send(self._request("CANCEL", 1, self.branch), self.addr)
        else:
            self.cseq += 1
            self._repeat("bye", self._request("BYE", self.cseq))
        self._end(reason)

    def _end(self, reason: str) -> None:
        if self.state == "ended":
            return
        self.state = "ended"
        for name in ("answer", *(() if self._cancelled else ("invite",))):
            self._stop(name)
        self.on_end(self, reason)
        self.sip.forget_later(self)

    # -- réception
    def on_request(self, msg: Message) -> None:
        n, method = msg.cseq
        if method == "ACK":
            self._stop("answer")
            self._stop("final")
            return
        if method == "INVITE":
            if self.invite and n == self.invite.cseq[0]:
                if self._last:  # retransmission
                    self.sip.send(self._last, self.addr)
                return
            if self.state != "confirmed" or n <= self.remote_cseq:
                return self.sip.send(self.sip.reply(msg, 481), self.addr)
            self.remote_cseq = n  # re-INVITE : même média de notre côté
            if msg.body:
                try:
                    new = parse_sdp(msg.body)
                    if new.codec != self.media.codec:
                        raise ValueError("changement de codec")
                    self.media = new
                except ValueError:
                    return self.sip.send(self.sip.reply(msg, 488), self.addr)
            self.on_progress(self)
            return self.sip.send(self.sip.reply(msg, 200, body=self._sdp), self.addr)
        if method == "CANCEL":
            self.sip.send(self.sip.reply(msg, 200, tag_of(self.local)), self.addr)
            if self.state == "early" and not self.outgoing:
                self._repeat("final", self._reply(487))
                self._end("l'appelant a raccroché")
        elif method == "BYE":
            self.sip.send(self.sip.reply(msg, 200), self.addr)
            self._end("le correspondant a raccroché")

    def on_response(self, msg: Message) -> None:
        (n, method), status = msg.cseq, msg.status
        if method == "BYE" and status >= 200:
            return self._stop("bye")
        if method != "INVITE" or not self.outgoing or n != 1:
            return
        self._stop("invite")
        self._seen = True
        if status >= 200:
            if status < 300:
                self.remote = msg.get("to")
                self.target = uri_of(msg.get("contact") or self.remote)
                ack = self._request("ACK", 1)
            else:
                ack = self._request("ACK", 1, self.branch, to=msg.get("to"))
            self.sip.send(ack, self.addr)
        if self._cancelled:
            if status < 200:
                self.sip.send(self._request("CANCEL", 1, self.branch), self.addr)
            elif status < 300:  # décroché pendant l'annulation
                self._cancelled = False
                self.cseq += 1
                self._repeat("bye", self._request("BYE", self.cseq))
            return
        if self.state != "early":
            return
        if status >= 300:
            return self._end({486: "occupé", 600: "occupé", 404: "numéro inconnu"}.get(status, f"échec ({status})"))
        if msg.body:
            try:
                self.media = parse_sdp(msg.body)
            except ValueError as e:
                log.warning("SDP refusé : %s", e)
        if status < 200:
            return self.on_progress(self)
        self.state = "confirmed"
        if not self.media:
            return self.hangup("aucun codec commun")
        self.on_answer(self)


def new_branch() -> str:
    return "z9hG4bK" + secrets.token_hex(8)


def assemble(lines: list[str], body: str = "") -> str:
    if body:
        lines = [*lines, "Content-Type: application/sdp"]
    return "\r\n".join([*lines, f"Content-Length: {len(body.encode())}", "", body])


def local_ip(towards: str) -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((towards, 9))
        return s.getsockname()[0]


class SipAgent(asyncio.DatagramProtocol):
    def __init__(self, gateway: str, gateway_port: int, on_call: Callable[[Dialog], None]):
        self.gateway, self.gateway_port, self.on_call = gateway, gateway_port, on_call
        self.dialogs: dict[str, Dialog] = {}
        self.last_seen = 0.0
        self.ip, self.port, self.transport = "", 0, None

    async def start(self, host: str = "0.0.0.0", port: int = 5060) -> None:
        self.ip = local_ip(self.gateway)
        await asyncio.get_running_loop().create_datagram_endpoint(lambda: self, local_addr=(host, port))

    def connection_made(self, transport) -> None:
        self.transport = transport
        self.port = transport.get_extra_info("sockname")[1]

    def stop(self) -> None:
        for d in list(self.dialogs.values()):
            for name in list(d._timers):
                d._stop(name)
        self.transport.close()

    def send(self, text: str, addr) -> None:
        if not self.transport.is_closing():
            self.transport.sendto(text.encode(), addr)

    def reply(self, msg: Message, status: int, tag: str = "", body: str = "", extra=()) -> str:
        to = msg.get("to")
        if status > 100 and not tag_of(to):
            to += f";tag={tag or secrets.token_hex(6)}"
        lines = [f"SIP/2.0 {status} {REASONS[status]}", *(f"Via: {v}" for v in msg.all("via")),
                 *(f"Record-Route: {v}" for v in msg.all("record-route")),
                 f"From: {msg.get('from')}", f"To: {to}", f"Call-ID: {msg.get('call-id')}",
                 f"CSeq: {msg.get('cseq')}", f"Contact: <sip:freedect@{self.ip}:{self.port}>", f"Allow: {ALLOW}",
                 "Server: FreeDECT", *extra]
        return assemble(lines, body)

    def forget_later(self, d: Dialog) -> None:
        def forget():
            self.dialogs.pop(d.call_id, None)
            for name in list(d._timers):
                d._stop(name)
        asyncio.get_running_loop().call_later(TIMEOUT, forget)

    def call(self, number: str, rtp_port: int, caller: str = "freedect", **callbacks) -> Dialog:
        host = self.gateway if self.gateway_port == 5060 else f"{self.gateway}:{self.gateway_port}"
        uri = f"sip:{number}@{host}"
        d = Dialog(self, f"{secrets.token_hex(12)}@{self.ip}", True,
                   f"<sip:{caller}@{self.ip}>;tag={secrets.token_hex(6)}", f"<{uri}>", uri,
                   (self.gateway, self.gateway_port), number, branch=new_branch(), **callbacks)
        d._sdp = build_sdp(self.ip, rtp_port, [8, 0], 101)
        self.dialogs[d.call_id] = d
        d._repeat("invite", d._request("INVITE", 1, d.branch, d._sdp), lambda: d._end("la passerelle ne répond pas"))
        return d

    def datagram_received(self, data: bytes, addr) -> None:
        if addr[0] != self.gateway or not data.strip():
            return
        try:
            msg = Message.parse(data)
            self._handle(msg, addr)
        except (ValueError, IndexError) as e:
            log.warning("message SIP ignoré : %s", e)

    def _handle(self, msg: Message, addr) -> None:
        self.last_seen = asyncio.get_running_loop().time()
        d = self.dialogs.get(msg.get("call-id"))
        if msg.is_response:
            if d:
                d.on_response(msg)
            return
        if d:
            return d.on_request(msg)
        if msg.method == "REGISTER":
            extra = [f"Contact: {msg.get('contact')}", "Expires: 300"] if msg.get("contact") else []
            return self.send(self.reply(msg, 200, extra=extra), addr)
        if msg.method == "OPTIONS":
            return self.send(self.reply(msg, 200), addr)
        if msg.method == "INVITE" and not tag_of(msg.get("to")):
            return self._incoming(msg, addr)
        if msg.method != "ACK":
            self.send(self.reply(msg, 481 if msg.method in ("BYE", "CANCEL", "INVITE") else 405), addr)

    def _incoming(self, msg: Message, addr) -> None:
        try:
            media = parse_sdp(msg.body)
        except ValueError as e:
            log.warning("appel refusé : %s", e)
            return self.send(self.reply(msg, 488), addr)
        self.send(self.reply(msg, 100), addr)
        d = Dialog(self, msg.get("call-id"), False, f"{msg.get('to')};tag={secrets.token_hex(6)}", msg.get("from"),
                   uri_of(msg.get("contact") or msg.get("from")), addr, caller_of(msg), msg, media,
                   remote_cseq=msg.cseq[0])
        self.dialogs[d.call_id] = d
        self.on_call(d)
