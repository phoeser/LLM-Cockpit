#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Patch 23.12.2026: Strukturbruch 14.06.2026 in STRUCTURAL_BREAKS nachtragen.

Befund der Qualitaetspruefung vom 23.12.2026 (Freigabe Paul, 23.12.):
In data/sov_history.jsonl waechst die Markenzahl am 14.06.2026 von 5 auf 7 -
Signal Iduna und Cosmos Direkt erscheinen dort erstmals. SoV ist ein Anteil,
der Nenner aendert sich an diesem Tag. Derselbe Mechanismus wie beim
registrierten Bruch 21.07. (7 -> 25 Marken), aber bisher nicht eingetragen.

Regeln wie bei allen Patch-Skripten (siehe .github/workflows/apply-patch.yml):
Anker genau einmal finden, Ergebnis muss gueltiges Python sein, idempotent.
"""
import py_compile
import sys
from pathlib import Path

ZIEL = Path("scripts/correlation_impact.py")
ANKER = "STRUCTURAL_BREAKS = [\n"
MARKER = '"date": "2026-06-14"'

NEU = '''STRUCTURAL_BREAKS = [
    {
        # 23.12.2026 nachgetragen (Qualitaetspruefung, Freigabe Paul 23.12.).
        "brand": "*",
        "date": "2026-06-14",
        "grund": ("Markenerweiterung des eigenen Crawls von 5 auf 7 Marken: Signal Iduna und "
                  "Cosmos Direkt erscheinen in data/sov_history.jsonl erstmals am 14.06.2026 "
                  "(13.06.: 5 Marken, 14.06.: 7). Share of Voice ist ein ANTEIL an allen "
                  "gezaehlten Nennungen - waechst der Nenner, faellt der Wert jeder Marke, ohne "
                  "dass sich real etwas geaendert haette. Ein Intervall ueber diesem Datum misst "
                  "die Umstellung, nicht Wirkung. Gleicher Mechanismus wie der Bruch vom 21.07."),
        "nachrechenbar": None,
        "warum_nicht": ("Ungeprueft (Stand 23.12.2026): Ob die Laeufe vor dem 14.06. Nennungen "
                        "fuer Signal Iduna und Cosmos Direkt enthalten und eine durchgehende Reihe "
                        "erlauben, ist nicht untersucht. Bis dahin wie die uebrigen Brueche "
                        "behandelt: Intervalle ueber das Datum fallen aus dem Treibermodell."),
    },
'''


def main():
    text = ZIEL.read_text(encoding="utf-8")
    if MARKER in text:
        print("Bruch 2026-06-14 ist bereits eingetragen - nichts zu tun.")
        return 0
    n = text.count(ANKER)
    if n != 1:
        print(f"ABBRUCH: Anker {ANKER!r} {n}-mal gefunden (erwartet genau 1).")
        return 1
    neu = text.replace(ANKER, NEU, 1)
    ZIEL.write_text(neu, encoding="utf-8")
    try:
        py_compile.compile(str(ZIEL), doraise=True)
    except py_compile.PyCompileError as ex:
        ZIEL.write_text(text, encoding="utf-8")
        print(f"ABBRUCH: Ergebnis ist kein gueltiges Python, Datei zurueckgesetzt: {ex}")
        return 1
    print("Bruch 2026-06-14 eingetragen.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
