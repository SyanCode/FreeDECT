"""Configuration, lue uniquement dans l'environnement."""
import ipaddress
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Config:
    gateway: str = "127.0.0.1"
    gateway_port: int = 5062
    password: str = ""
    dial: str = "standard"
    telemarketing: str = "ring"
    voicemail_after: int = 25
    data: Path = Path("data")
    host: str = "127.0.0.1"
    port: int = 8790
    sip_host: str = "0.0.0.0"
    sip_port: int = 5060
    rtp_ports: tuple[int, int] = (40000, 40100)
    demo: bool = False

    @classmethod
    def from_env(cls, demo: bool = False) -> "Config":
        env = os.environ.get
        demo = demo or env("FREEDECT_DEMO") == "1"
        low, _, high = env("FREEDECT_RTP_PORTS", "40000-40100").partition("-")
        cfg = cls(
            gateway="127.0.0.1" if demo else env("FREEDECT_GATEWAY", ""),
            gateway_port=int(env("FREEDECT_GATEWAY_PORT", "5062")),
            password=env("FREEDECT_PASSWORD", ""),
            dial=env("FREEDECT_DIAL", "standard"),
            telemarketing=env("FREEDECT_TELEMARKETING", "ring"),
            voicemail_after=int(env("FREEDECT_VOICEMAIL_AFTER", "25")),
            data=Path(env("FREEDECT_DATA", "~/.local/share/freedect")).expanduser(),
            host=env("FREEDECT_HOST") or env("HOST") or "127.0.0.1",
            port=int(env("FREEDECT_PORT") or env("PORT") or 8790),
            sip_host="127.0.0.1" if demo else env("FREEDECT_SIP_HOST", "0.0.0.0"),
            sip_port=0 if demo else int(env("FREEDECT_SIP_PORT", "5060")),
            rtp_ports=(int(low), int(high)),
            demo=demo,
        )
        cfg.check()
        return cfg

    def check(self) -> None:
        if self.dial not in ("off", "standard", "all"):
            raise SystemExit("FREEDECT_DIAL doit valoir off, standard ou all")
        if self.telemarketing not in ("ring", "silent"):
            raise SystemExit("FREEDECT_TELEMARKETING doit valoir ring ou silent")
        try:
            private = ipaddress.ip_address(self.gateway).is_private
        except ValueError:
            raise SystemExit("FREEDECT_GATEWAY : donne l'adresse IP locale de la passerelle (ex. 192.168.1.50), "
                             "ou lance « freedect demo » pour essayer sans matériel") from None
        if not private:
            raise SystemExit("FREEDECT_GATEWAY doit être une adresse du réseau local")
        if len(self.password) < 12 and not (self.demo and self.host == "127.0.0.1" and not self.password):
            raise SystemExit("FREEDECT_PASSWORD est requis (12 caractères minimum)")
