"""Serveur web : page, connexion, WebSocket."""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from starlette.applications import Starlette
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocketDisconnect

from .config import Config
from .phone import Client, Phone
from .sim import FakeGateway
from .store import Store

log = logging.getLogger("freedect")
STATIC = Path(__file__).with_name("static")
SESSION = 30 * 86400
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "microphone=(self), camera=()", "Cache-Control": "no-cache",
}


class Auth:
    """Mot de passe unique, cookie signé. Changer le mot de passe invalide les sessions."""
    def __init__(self, password: str, folder: Path):
        self.password, self.fails, self.blocked_until = password, 0, 0.0
        path = folder / "secret"
        if not path.exists():
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                f.write(os.urandom(32))
        self.key = hmac.new(path.read_bytes(), password.encode(), hashlib.sha256).digest()

    def _sign(self, expires: str) -> str:
        return hmac.new(self.key, expires.encode(), hashlib.sha256).hexdigest()

    def issue(self) -> str:
        expires = str(int(time.time()) + SESSION)
        return f"{expires}.{self._sign(expires)}"

    def valid(self, conn) -> bool:
        if not self.password:  # démo locale
            return True
        expires, _, sig = conn.cookies.get("freedect", "").partition(".")
        ok = hmac.compare_digest(sig.encode(), self._sign(expires).encode())
        return ok and expires.isdigit() and int(expires) > time.time()

    def login(self, attempt: str) -> int:
        """200, 401 (refusé) ou 429 (bloqué 5 minutes après 5 échecs)."""
        if time.monotonic() < self.blocked_until:
            return 429
        if hmac.compare_digest(attempt.encode(), self.password.encode()):
            self.fails = 0
            return 200
        self.fails += 1
        if self.fails >= 5:
            self.fails, self.blocked_until = 0, time.monotonic() + 300
        return 401


def create_app(cfg: Config) -> Starlette:
    store = Store(cfg.data)
    auth = Auth(cfg.password, cfg.data)
    phone = Phone(cfg, store)

    @asynccontextmanager
    async def lifespan(app):
        await phone.start()
        if cfg.demo:
            app.state.gateway = FakeGateway(phone.sip.port)
            phone.sip.gateway_port = await app.state.gateway.start()
        try:
            yield
        finally:
            if cfg.demo:
                app.state.gateway.stop()
            await phone.stop()
            store.db.close()

    async def index(request):
        page = "index.html" if auth.valid(request) else "login.html"
        return FileResponse(STATIC / page, headers=HEADERS)

    async def login(request):
        async with request.form(max_files=0, max_fields=2) as form:
            status = auth.login(str(form.get("password", ""))[:500])
        if status != 200:
            return RedirectResponse(f"/?erreur={status}", 303)
        response = RedirectResponse("/", 303)
        https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
        response.set_cookie("freedect", auth.issue(), max_age=SESSION, httponly=True, samesite="strict", secure=https)
        return response

    async def logout(request):
        response = RedirectResponse("/", 303)
        response.delete_cookie("freedect")
        return response

    async def message(request):
        if not auth.valid(request):
            return Response(status_code=401)
        path = store.voicemail(request.path_params["id"])
        return FileResponse(path, media_type="audio/wav", headers=HEADERS) if path.exists() else Response(status_code=404)

    async def health(request):
        return JSONResponse({"ok": True})

    async def socket(ws):
        # Même origine exigée : une autre page ouverte dans le navigateur ne peut pas piloter la ligne.
        if not auth.valid(ws) or urlparse(ws.headers.get("origin", "")).netloc != ws.headers.get("host"):
            return await ws.close(1008)
        await ws.accept()
        client = Client(ws.query_params.get("nom", "")[:40] or "un autre appareil")
        phone.join(client)

        async def pump():
            while True:
                item = await client.next()
                if isinstance(item, dict):
                    await ws.send_text(json.dumps(item))
                else:
                    await ws.send_bytes(item)

        sender = asyncio.create_task(pump())
        try:
            while True:
                event = await ws.receive()
                if event["type"] == "websocket.disconnect":
                    break
                if event.get("bytes"):
                    phone.audio(client, event["bytes"])
                elif event.get("text"):
                    try:
                        await command(client, json.loads(event["text"]))
                    except (ValueError, KeyError, TypeError, AttributeError) as e:
                        client.push({"t": "error", "text": str(e) if type(e) is ValueError else "Commande invalide."})
        except WebSocketDisconnect:
            pass
        finally:
            sender.cancel()
            phone.leave(client)

    async def command(client: Client, m: dict) -> None:
        match m["t"]:
            case "take":
                phone.take(client)
            case "hangup":
                phone.hangup(client)
            case "dial":
                await phone.dial(client, str(m["number"]))
            case "digit":
                phone.digit(client, str(m["digit"]))
            case "name":
                store.set_name(str(m["number"]), str(m["name"]).strip())
                phone.refresh()
                phone.send_history()
            case "delete":
                store.delete_call(int(m["id"]))
                phone.send_history()
            case "simulate" if cfg.demo and not phone.call:
                await app.state.gateway.ring(str(m.get("number", "0442000000")))

    app = Starlette(lifespan=lifespan, routes=[
        Route("/", index), Route("/login", login, methods=["POST"]), Route("/logout", logout, methods=["POST"]),
        Route("/health", health), Route("/messages/{id:int}.wav", message), WebSocketRoute("/ws", socket),
        Mount("/static", StaticFiles(directory=STATIC)),
    ])
    app.state.phone = phone
    return app
