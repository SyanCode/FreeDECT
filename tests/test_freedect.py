"""Tests du téléphone complet, contre une passerelle simulée qui parle vraiment SIP et RTP."""
import asyncio
import socket

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from freedect import phone as phone_module
from freedect.audio import CODECS, FRAME, PCMA, frames, power, rms, tone
from freedect.config import Config
from freedect.numbers import is_telemarketing, may_dial, normalize
from freedect.phone import Client, Phone
from freedect.sim import FakeGateway
from freedect.sip import Message, SipAgent, caller_of, parse_sdp
from freedect.store import Store
from freedect.web import create_app


async def until(check, timeout=8.0):
    end = asyncio.get_running_loop().time() + timeout
    while not check():
        assert asyncio.get_running_loop().time() < end, "délai dépassé"
        await asyncio.sleep(0.02)


class Rig:
    """Téléphone + passerelle simulée + navigateur factice."""
    def __init__(self, tmp_path, **options):
        self.cfg = Config(data=tmp_path, sip_host="127.0.0.1", sip_port=0, demo=True, **options)

    async def __aenter__(self):
        self.store = Store(self.cfg.data)
        self.phone = Phone(self.cfg, self.store)
        await self.phone.start()
        self.gw = FakeGateway(self.phone.sip.port, talk=tone([440], 1500), echo=False)
        self.phone.sip.gateway_port = await self.gw.start()
        self.me = Client("moi")
        self.phone.join(self.me)
        return self

    async def __aexit__(self, *_):
        self.gw.stop()
        await self.phone.stop()

    async def speak(self, freq, ms):
        for frame in frames(tone([freq], ms)):
            self.phone.audio(self.me, frame)
            await asyncio.sleep(0.02)

    def heard(self):
        return b"".join(x for x in self.me.queue if isinstance(x, bytes))


def run(tmp_path, scenario, **options):
    async def go():
        async with Rig(tmp_path, **options) as rig:
            await scenario(rig)
    asyncio.run(go())


@pytest.mark.parametrize("codec", CODECS.values(), ids=lambda c: c.name)
def test_codec(codec):
    pcm = tone([700], 200)
    back = codec.decode(codec.encode(pcm))
    assert power(back, 700) > 0.95 and abs(rms(back) / rms(pcm) - 1) < 0.03
    assert all(codec.encode(codec.decode(bytes([b]))) in (bytes([b]), b"\xff", b"\x7f") for b in range(256))


def test_reference_values():
    # Valeurs de la recommandation G.711
    assert PCMA.encode(b"\0\0") == b"\xd5"
    assert PCMA.decode(b"\xd5\x55\xaa\x2a") == b"\x08\x00\xf8\xff\x00\x7e\x00\x82"


def test_incoming_call_two_way_audio(tmp_path):
    async def scenario(r):
        await r.gw.ring("0442123456")
        await until(lambda: r.phone.call and r.phone.call.phase == "ringing")
        assert r.phone.state(r.me)["call"]["number"] == "0442123456"
        r.phone.take(r.me)
        await until(lambda: r.gw.dialog.state == "confirmed")
        await r.speak(1000, 1600)
        assert power(bytes(r.gw.heard)[-FRAME * 60:], 1000) > 0.9
        assert power(r.heard()[FRAME * 60:FRAME * 120], 440) > 0.9
        r.phone.hangup(r.me)
        await until(lambda: r.gw.dialog.state == "ended")
        assert r.store.history()[0]["outcome"] == "answered"
    run(tmp_path, scenario)


def test_caller_gives_up(tmp_path):
    async def scenario(r):
        await r.gw.ring()
        await until(lambda: r.phone.call)
        r.gw.dialog.hangup()
        await until(lambda: not r.phone.call)
        assert r.store.history()[0]["outcome"] == "missed"
    run(tmp_path, scenario)


def test_outgoing_call(tmp_path):
    async def scenario(r):
        await r.phone.dial(r.me, "+33 4 42 00 00 00")
        assert r.phone.call.number == "0442000000"
        await until(lambda: r.phone.call.phase == "active")
        await until(lambda: power(r.heard()[-FRAME * 40:], 440) > 0.9)
        r.gw.dialog.hangup()
        await until(lambda: not r.phone.call)
        with pytest.raises(ValueError, match="bloqué"):
            await r.phone.dial(r.me, "0899000000")
    run(tmp_path, scenario)


def test_voicemail_records_message(tmp_path, monkeypatch):
    monkeypatch.setattr(phone_module, "QUIET_END", 1)
    monkeypatch.setattr(phone_module, "CHIME", b"")

    async def scenario(r):
        r.gw.talk = tone([440], 4500)
        await r.gw.ring("0612345678")
        await until(lambda: not r.phone.call and r.store.history(), 15)
        row = r.store.history()[0]
        assert row["outcome"] == "voicemail" and row["voicemail"] >= 2
        assert power(r.store.voicemail(row["id"]).read_bytes()[44:44 + FRAME * 100], 440) > 0.9
        r.store.delete_call(row["id"])
        assert not r.store.voicemail(row["id"]).exists()
    run(tmp_path, scenario, voicemail_after=1)


def test_telemarketing_goes_silently_to_voicemail(tmp_path):
    async def scenario(r):
        await r.gw.ring("0162123456")
        await asyncio.sleep(0.5)
        assert not any(isinstance(m, dict) and m.get("call") for m in r.me.queue)
        await until(lambda: r.phone.call.phase == "voicemail")
    run(tmp_path, scenario, telemarketing="silent")


def test_handover_between_devices(tmp_path):
    async def scenario(r):
        other = Client("canapé")
        r.phone.join(other)
        await r.gw.ring()
        await until(lambda: r.phone.call)
        r.phone.take(r.me)
        await until(lambda: r.gw.dialog.state == "confirmed")
        r.phone.leave(r.me)  # onglet fermé : l'appel attend
        assert r.phone.call
        r.phone.take(other)
        await until(lambda: any(isinstance(x, bytes) for x in other.queue))
        assert r.phone.state(other)["call"]["mine"]
    run(tmp_path, scenario)


def test_second_call_is_busy(tmp_path):
    async def scenario(r):
        await r.gw.ring()
        await until(lambda: r.phone.call)
        ended = []
        r.gw.sip.call("freedect", 41090, on_end=lambda _, why: ended.append(why))
        await until(lambda: ended)
        assert ended == ["occupé"] and r.phone.call
    run(tmp_path, scenario)


def test_sip_ignores_strangers(tmp_path):
    calls = []
    agent = SipAgent("192.168.1.50", 5062, calls.append)
    agent.transport = type("T", (), {"sendto": lambda *_: pytest.fail("réponse à un inconnu")})()
    agent.datagram_received(b"OPTIONS sip:x SIP/2.0\r\n\r\n", ("203.0.113.9", 5060))
    assert not calls


@pytest.mark.parametrize("junk", [b"", b"\xff" * 50, b"INVITE\r\n\r\n", b"SIP/2.0 abc\r\nVia: x\r\n\r\n",
                                  b"INVITE sip:a SIP/2.0\r\nv: a\r\nf: b\r\nt: c\r\ni: d\r\nCSeq: x INVITE\r\n\r\n"])
def test_sip_survives_junk(junk):
    async def go():
        agent = SipAgent("127.0.0.1", 5062, lambda d: pytest.fail("appel fantôme"))
        await agent.start("127.0.0.1", 0)
        agent.datagram_received(junk, ("127.0.0.1", 5062))
        agent.stop()
    asyncio.run(go())


def test_caller_id_and_sdp():
    def msg(*headers):
        base = ["Via: x", "To: <sip:a@b>", "Call-ID: 1", "CSeq: 1 INVITE", *headers]
        return Message.parse(("INVITE sip:a@b SIP/2.0\r\n" + "\r\n".join(base) + "\r\n\r\n").encode())
    assert caller_of(msg('From: "x" <sip:freebox@h>;tag=1', "P-Asserted-Identity: <sip:0612345678@h>")) == "0612345678"
    assert caller_of(msg("From: <sip:anonymous@anonymous.invalid>;tag=1")) == ""
    with pytest.raises(ValueError):
        parse_sdp("c=IN IP4 10.0.0.1\r\nm=audio 4000 RTP/AVP 18\r\n")


def test_numbers():
    assert normalize("+33 (0)4 42 00 00 00") == normalize("0033442000000") == "0442000000"
    assert is_telemarketing("0948123456") and not is_telemarketing("0442123456")
    assert may_dial("112", "off") and may_dial("0612345678", "standard") and may_dial("0800123456", "standard")
    for blocked in ("0899123456", "3265", "0044123456789", "118218", "0612345678;x"):
        assert not may_dial(blocked, "standard")


def test_web_auth(tmp_path):
    cfg = Config(password="correct horse battery", data=tmp_path, sip_host="127.0.0.1", sip_port=0)
    with TestClient(create_app(cfg), base_url="https://tel.example", follow_redirects=False) as c:
        same = {"origin": "https://tel.example"}
        assert "password" in c.get("/").text and c.get("/messages/1.wav").status_code == 401
        with pytest.raises(WebSocketDisconnect), c.websocket_connect("/ws", headers=same) as ws:
            ws.receive_text()
        assert c.post("/login", data={"password": "non"}).headers["location"] == "/?erreur=401"
        r = c.post("/login", data={"password": "correct horse battery"})
        assert all(f in r.headers["set-cookie"].lower() for f in ("httponly", "samesite=strict", "secure"))
        assert "Journal" in c.get("/").text
        cookie = {"cookie": "freedect=" + r.cookies["freedect"]}
        with c.websocket_connect("wss://tel.example/ws", headers=same | cookie) as ws:
            assert ws.receive_json()["t"] == "state"
        with pytest.raises(WebSocketDisconnect), \
                c.websocket_connect("wss://tel.example/ws", headers={"origin": "https://evil.example"} | cookie) as ws:
            ws.receive_text()
        for _ in range(5):
            c.post("/login", data={"password": "non"})
        assert c.post("/login", data={"password": "correct horse battery"}).headers["location"] == "/?erreur=429"


def test_config_refuses_unsafe_setups():
    for bad in (dict(gateway="8.8.8.8"), dict(gateway=""), dict(gateway="192.168.1.50"), dict(dial="oui")):
        with pytest.raises(SystemExit):
            Config(**{"password": "", **bad}).check()


def test_port_is_free_after_call(tmp_path):
    async def scenario(r):
        await r.gw.ring()
        await until(lambda: r.phone.call)
        port = r.phone.call.rtp.port
        r.phone.hangup(r.me)
        await until(lambda: not r.phone.call)
        await asyncio.sleep(0.05)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(("127.0.0.1", port))
    run(tmp_path, scenario)
