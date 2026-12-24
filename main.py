"""Point d'entrée ASGI pour les hébergeurs qui lancent « uvicorn main:app » (Mas, par exemple)."""
from freedect.config import Config
from freedect.web import create_app

app = create_app(Config.from_env())
