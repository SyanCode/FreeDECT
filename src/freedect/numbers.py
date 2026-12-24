"""Numéros français : normalisation, filtre anti-démarchage, règles de composition."""
import re

# Préfixes réservés par l'Arcep aux plateformes de démarchage depuis le 1er janvier 2023
TELEMARKETING = ("0162", "0163", "0270", "0271", "0377", "0378", "0424", "0425", "0568", "0569", "0948", "0949",
                 "09475", "09476", "09477", "09478", "09479")
EMERGENCY = {"15", "17", "18", "112", "114", "115", "119", "191", "196", "3114"}
# Fixes, mobiles, box et numéros verts. Les 089, 32xx, etc. et l'international restent bloqués.
STANDARD = re.compile(r"0[1-79]\d{8}|080[0-5]\d{6}|116\d{3}|3[01]\d{2}")


def normalize(number: str) -> str:
    n = re.sub(r"[^\d+*#]", "", number)
    return re.sub(r"^(?:\+|00)33\(?0?(?=[1-9]\d{8}$)", "0", n)


def is_telemarketing(number: str) -> bool:
    return len(number) == 10 and number.startswith(TELEMARKETING)


def may_dial(number: str, policy: str) -> bool:
    if number in EMERGENCY:
        return True
    if policy == "all":
        return bool(re.fullmatch(r"\+?[\d*#]{2,20}", number))
    return policy == "standard" and bool(STANDARD.fullmatch(number))
