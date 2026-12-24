import argparse
import logging
import tempfile
from pathlib import Path

from .config import Config
from .web import create_app


def main() -> None:
    p = argparse.ArgumentParser(prog="freedect", description="La ligne fixe de la Freebox dans le navigateur")
    p.add_argument("command", choices=["serve", "demo"],
                   help="serve : avec la passerelle ; demo : ligne simulée, sans matériel")
    demo = p.parse_args().command == "demo"
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    cfg = Config.from_env(demo)
    with tempfile.TemporaryDirectory() as tmp:
        if demo:
            cfg.data = Path(tmp)
            print(f"\n  Démo : ouvre http://localhost:{cfg.port} et clique sur « Simuler un appel »\n", flush=True)
        uvicorn.run(create_app(cfg), host=cfg.host, port=cfg.port, log_level="warning", ws_max_size=65536)
