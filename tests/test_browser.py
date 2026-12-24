"""Preuve de bout en bout : un vrai Chromium décroche, et le son passe dans les deux sens.

Micro factice du navigateur : 1000 Hz. Correspondant simulé : 440 Hz. Chaque côté doit
entendre la note de l'autre.
"""
import asyncio
import os
import wave

import pytest

from freedect.audio import FRAME, RATE, power, tone
from freedect.config import Config
from freedect.web import create_app

pytest.importorskip("playwright")
if not os.environ.get("FREEDECT_BROWSER_TESTS"):
    pytest.skip("FREEDECT_BROWSER_TESTS=1 pour lancer Chromium", allow_module_level=True)

PEAK = """async () => {
  const s = window.__scope; if (!s) return 0;
  const d = new Float32Array(s.frequencyBinCount); s.getFloatFrequencyData(d);
  return d.indexOf(Math.max(...d)) * s.context.sampleRate / s.fftSize;
}"""
SPY = """const make = AudioContext.prototype.createAnalyser;
AudioContext.prototype.createAnalyser = function () { return (window.__scope = make.call(this)); };"""


def test_real_browser_call(tmp_path):
    import uvicorn
    from playwright.async_api import async_playwright

    mic = tmp_path / "mic.wav"
    with wave.open(str(mic), "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", ""))
        w.writeframes(tone([1000], 10000))

    async def go():
        cfg = Config(data=tmp_path / "data", sip_host="127.0.0.1", sip_port=0, demo=True, port=8791)
        app = create_app(cfg)
        server = uvicorn.Server(uvicorn.Config(app, port=cfg.port, log_level="warning"))
        task = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.05)
        gw = app.state.gateway
        gw.talk, gw.echo = tone([440], 12000), False
        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(args=[
                    "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                    f"--use-file-for-fake-audio-capture={mic}", "--autoplay-policy=no-user-gesture-required",
                    "--disable-features=WebRtcAecDump"])
                page = await browser.new_page(viewport={"width": 1000, "height": 760}, device_scale_factor=2)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on("console", lambda m: m.type == "error" and errors.append(m.text))
                await page.add_init_script(SPY)
                await page.goto(f"http://localhost:{cfg.port}")
                await page.click("#simulate")
                await page.wait_for_selector("text=Appel entrant")
                assert await page.inner_text("#who") == "04 42 00 00 00"
                shots = os.environ.get("FREEDECT_SHOTS")
                if shots:
                    await page.wait_for_timeout(400)
                    await page.screenshot(path=f"{shots}/ringing.png")
                await page.click("text=Décrocher")
                await page.wait_for_selector("text=En ligne")
                await page.wait_for_timeout(3000)
                if shots:
                    await page.screenshot(path=f"{shots}/active.png")

                peak = await page.evaluate(PEAK)
                line = bytes(gw.heard)[-FRAME * 2 * 50:]
                print(f"\nnavigateur : pic à {peak:.0f} Hz ; ligne : {power(line, 1000):.0%} de l'énergie à 1000 Hz")
                assert abs(peak - 440) < 30, "le navigateur n'entend pas le correspondant"
                assert power(line, 1000) > 0.8, "le correspondant n'entend pas le micro"
                assert app.state.phone.call.rtp.lost == 0

                await page.click("text=Couper le micro")
                await page.wait_for_timeout(700)
                assert power(bytes(gw.heard)[-FRAME * 2 * 20:], 1000) < 0.01
                await page.click("text=Raccrocher")
                await page.wait_for_selector("#history li")
                assert not errors, errors
                await browser.close()
        finally:
            server.should_exit = True
            await task

    asyncio.run(go())
