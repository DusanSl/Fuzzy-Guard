"""Prevodi interfejsa: jedan JSON fajl po jeziku.

JSON je jedini izvor istine. Server ga čita da bi renderovao početni HTML, pa
crawler koji ne izvršava skripte vidi isti tekst kao pregledač. Isti fajl se
servira i kao ``/prevodi/<jezik>.js`` za klijentski deo.

Funkcije za formatiranje brojeva i množine nisu u JSON-u; one žive u
``engine.js`` jer JSON ne može da nosi funkcije.
"""

import json
from pathlib import Path

PUTANJA_PREVODA = Path(__file__).parent / "prevodi"
JEZICI = ("en", "sr")

_KEŠ = {}


def _putanja(jezik: str) -> Path:
    if jezik not in JEZICI:
        raise ValueError(f"Nepoznat jezik prevoda: {jezik!r}")
    return PUTANJA_PREVODA / f"{jezik}.json"


def ucitaj_prevod(jezik: str) -> dict:
    """Vraća prevod za jezik. Keš se osvežava kada se fajl promeni."""
    putanja = _putanja(jezik)
    vreme = putanja.stat().st_mtime

    keširan = _KEŠ.get(jezik)
    if keširan and keširan[0] == vreme:
        return keširan[1]

    podaci = json.loads(putanja.read_text(encoding="utf-8"))
    _KEŠ[jezik] = (vreme, podaci)
    return podaci


def verzija_prevoda(jezik: str) -> int:
    """Vreme izmene JSON fajla, za ``?v=`` i keširanje."""
    return int(_putanja(jezik).stat().st_mtime)


def js_za_jezik(jezik: str) -> str:
    """JS fajl koji puni ``window.prevodi[jezik]``."""
    podaci = ucitaj_prevod(jezik)
    telo = json.dumps(podaci, ensure_ascii=False, indent=4)
    return (
        "window.prevodi = window.prevodi || {};\n"
        f"window.prevodi.{jezik} = {telo};\n"
    )
