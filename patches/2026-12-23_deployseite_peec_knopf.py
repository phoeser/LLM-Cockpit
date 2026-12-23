#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Patch 23.12.2026: Knopf "Peec-Wochenexport" auf der Auto-Deploy-Seite.

Der Wochenexport laeuft seit 23.12. als Workflow (.github/workflows/
peec-weekly-export.yml). Faellt ein Montag aus, soll er sich von der
Deploy-Seite nachholen lassen, ohne GitHub-Oberflaeche.

Anker genau einmal, Ergebnis gueltiges Python, idempotent.
"""
import py_compile
import sys
from pathlib import Path

ZIEL = Path("scripts/build_auto_deploy.py")
ANKER = '    ("peec-daily-sources.yml", "Peec-Quellen", "~3 Min"),\n'
MARKER = '"peec-weekly-export.yml"'
NEU = ANKER + (
    '    # 23.12.2026: Wochenexport laeuft jetzt als Workflow (montags 06:00 UTC).\n'
    '    # Knopf zum Nachholen ausgefallener Montage ohne GitHub-Oberflaeche.\n'
    '    ("peec-weekly-export.yml", "Peec-Wochenexport", "~30-60 Min"),\n'
)


def main():
    text = ZIEL.read_text(encoding="utf-8")
    if MARKER in text:
        print("Knopf Peec-Wochenexport ist bereits eingetragen - nichts zu tun.")
        return 0
    n = text.count(ANKER)
    if n != 1:
        print(f"ABBRUCH: Anker {n}-mal gefunden (erwartet genau 1).")
        return 1
    ZIEL.write_text(text.replace(ANKER, NEU, 1), encoding="utf-8")
    try:
        py_compile.compile(str(ZIEL), doraise=True)
    except py_compile.PyCompileError as ex:
        ZIEL.write_text(text, encoding="utf-8")
        print(f"ABBRUCH: kein gueltiges Python, Datei zurueckgesetzt: {ex}")
        return 1
    print("Knopf Peec-Wochenexport eingetragen.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
