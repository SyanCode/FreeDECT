"""Interopérabilité : Asterisk, un logiciel SIP indépendant, tient le rôle de la passerelle.

Le simulateur partage le code SIP de FreeDECT ; ce test-ci vérifie qu'on parle bien le
protocole de tout le monde, dans les deux sens, avec coupure, touches et annulation.
"""
import asyncio
import shutil
import subprocess

import pytest

from freedect.audio import FRAME, frames, power, tone
from freedect.config import Config
from freedect.phone import Client, Phone
from freedect.store import Store

pytestmark = pytest.mark.skipif(not shutil.which("asterisk"), reason="asterisk absent")
SIP, GW = 5871, 5872


def write_config(root):
    etc = root / "etc"
    etc.mkdir()
    for d in ("run", "log", "lib", "spool"):
        (root / d).mkdir()
    (etc / "asterisk.conf").write_text(f"""[directories]
astetcdir => {etc}
astvarlibdir => {root}/lib
astdbdir => {root}/lib
astdatadir => /usr/share/asterisk
astrundir => {root}/run
astlogdir => {root}/log
astspooldir => {root}/spool
""")
    (etc / "modules.conf").write_text("[modules]\nautoload=yes\nnoload=chan_sip.so\nnoload=res_hep.so\n")
    (etc / "logger.conf").write_text("[logfiles]\nmessages => notice,warning,error,verbose,dtmf\n")
    (etc / "rtp.conf").write_text("[general]\nrtpstart=42000\nrtpend=42100\n")
    (etc / "pjsip.conf").write_text(f"""[udp]
type=transport
protocol=udp
bind=127.0.0.1:{GW}

[freedect]
type=aor
contact=sip:freebox@127.0.0.1:{SIP}

[freedect]
type=endpoint
aors=freedect
context=ligne
disallow=all
allow=alaw
dtmf_mode=rfc4733
send_pai=yes
trust_id_outbound=yes

[freedect]
type=identify
endpoint=freedect
match=127.0.0.1
""")
    # Le correspondant : note continue à 440 Hz, et tout ce qu'il entend est enregistré
    (etc / "extensions.conf").write_text(f"""[ligne]
exten => _X.,1,Ringing()
 same => n,Wait(1)
 same => n,Answer()
 same => n,Goto(correspondant,s,1)

[correspondant]
exten => s,1,MixMonitor({root}/heard-${{UNIQUEID}}.wav,r({root}/rx.wav))
 same => n,Playtones(440)
 same => n,WaitExten(30)
exten => 5,1,Verbose(0,TOUCHE-5-RECUE)
 same => n,Goto(correspondant,s,2)
""")
    return etc / "asterisk.conf"


async def until(check, timeout=15.0):
    end = asyncio.get_running_loop().time() + timeout
    while not check():
        assert asyncio.get_running_loop().time() < end, "délai dépassé"
        await asyncio.sleep(0.05)


def test_against_asterisk(tmp_path):
    conf = write_config(tmp_path)

    def cli(command):
        return subprocess.run(["asterisk", "-C", conf, "-rx", command], capture_output=True, text=True).stdout

    async def go():
        phone = Phone(Config(data=tmp_path / "data", gateway_port=GW, sip_host="127.0.0.1", sip_port=SIP),
                      Store(tmp_path / "data"))
        await phone.start()
        me = Client("test")
        phone.join(me)
        heard = lambda: b"".join(x for x in me.queue if isinstance(x, bytes))

        async def speak(ms):
            for frame in frames(tone([1000], ms)):
                phone.audio(me, frame)
                await asyncio.sleep(0.02)

        for _ in range(100):
            if "Asterisk" in await asyncio.to_thread(cli, "core show version"):
                break
            await asyncio.sleep(0.2)
        await asyncio.to_thread(cli, "core waitfullybooted")

        # 1. Appel entrant, avec le numéro de l'appelant
        def originate():
            (tmp_path / "call").write_text("Channel: PJSIP/freedect\nCallerID: <0612345678>\nWaitTime: 20\n"
                                           "Context: correspondant\nExtension: s\nPriority: 1\n")
            (tmp_path / "spool/outgoing").mkdir(exist_ok=True)
            (tmp_path / "call").rename(tmp_path / "spool/outgoing/call")
        originate()
        await until(lambda: phone.call and phone.call.phase == "ringing")
        assert phone.call.number == "0612345678"
        phone.take(me)
        await speak(3000)
        assert power(heard()[-FRAME * 80:], 440) > 0.9, "on n'entend pas Asterisk"
        phone.digit(me, "5")
        await until(lambda: "TOUCHE-5-RECUE" in (tmp_path / "log/messages").read_text())
        phone.hangup(me)
        await until(lambda: "0 active channels" in cli("core show channels count"))
        await asyncio.sleep(0.5)
        rx = (tmp_path / "rx.wav").read_bytes()
        assert max(power(rx[i:i + FRAME * 100], 1000) for i in range(44, len(rx) - FRAME * 100, FRAME * 100)) > 0.9, \
            "Asterisk ne nous entend pas"

        # 2. Appel sortant, puis le correspondant raccroche
        me.queue.clear()
        await phone.dial(me, "0442000000")
        await until(lambda: phone.call.phase == "active")
        await until(lambda: power(heard()[-FRAME * 80:], 440) > 0.9)
        cli("channel request hangup all")
        await until(lambda: not phone.call)

        # 3. L'appelant abandonne pendant que ça sonne
        originate()
        await until(lambda: phone.call)
        cli("channel request hangup all")
        await until(lambda: not phone.call)

        # 4. On annule un appel avant que le correspondant décroche
        await phone.dial(me, "0442000000")
        await asyncio.sleep(0.4)
        phone.hangup(me)
        await until(lambda: "0 active channels" in cli("core show channels count"))
        assert [c["outcome"] for c in phone.store.history()] == ["failed", "missed", "answered", "answered"]
        await phone.stop()

    server = subprocess.Popen(["asterisk", "-C", conf, "-f"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        asyncio.run(go())
    finally:
        server.terminate()
        server.wait(10)
