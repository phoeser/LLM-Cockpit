#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Plausibilitaetspruefung nach dem woechentlichen Peec-Export (15.12.2026).

Laeuft im Workflow .github/workflows/peec-weekly-export.yml NACH den Export-Skripten
und VOR dem Commit. Jede Datei, die ihre Schwelle reisst, wird auf den Stand im Repo
zurueckgesetzt (git checkout HEAD -- <datei>): lieber der alte, gute Stand als ein
duenner neuer. Das Ergebnis steht in data/peec_weekly_status.json - das liest der
Pipeline-Waechter bzw. wer nachschaut, ohne Zugriff auf die Actions-Logs zu brauchen.

Schwellen wie im frueheren Cowork-Task, ergaenzt um Vergleiche mit dem Vorstand.
"""
import csv
import json
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

D = Path("data")


def rows(name):
    p = D / name
    if not p.exists():
        return None
    with open(p, encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh, delimiter=";"))


def jload(name):
    p = D / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def changed(name):
    r = subprocess.run(["git", "status", "--porcelain", "--", str(D / name)], capture_output=True, text=True)
    return bool(r.stdout.strip())


def old_rows(name):
    r = subprocess.run(["git", "show", f"HEAD:{D / name}"], capture_output=True)
    if r.returncode:
        return None
    text = r.stdout.decode("utf-8-sig")
    return list(csv.DictReader(text.splitlines(), delimiter=";"))


def restore(name):
    subprocess.run(["git", "checkout", "HEAD", "--", str(D / name)], check=False)


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def ergo_vis_by_channel(rs):
    c, t = defaultdict(float), defaultdict(float)
    for r in rs or []:
        if r.get("marke") == "ERGO":
            c[r["model_channel_id"]] += num(r.get("visibility_count"))
            t[r["model_channel_id"]] += num(r.get("visibility_total"))
    return {k: 100 * c[k] / t[k] for k in t if t[k]}


def main():
    checks = {}

    def check(name, ok, detail):
        checks[name] = {"ok": bool(ok), "detail": detail}

    cells = rows("peec_cells.csv")
    if cells is not None and changed("peec_cells.csv"):
        nb, nt = len({r["marke"] for r in cells}), len({r["thema"] for r in cells})
        check("peec_cells.csv", len(cells) >= 1200 and nb >= 25 and nt >= 10,
              f"{len(cells)} Zeilen, {nb} Marken, {nt} Themen (Soll >=1200/25/10)")

    pl = rows("peec_prompt_level.csv")
    if pl is not None and changed("peec_prompt_level.csv"):
        nb, npr = len({r["marke"] for r in pl}), len({r["prompt_id"] for r in pl})
        leer = sum(1 for r in pl if not r.get("prompt_text"))
        check("peec_prompt_level.csv", len(pl) >= 20000 and nb >= 25 and npr >= 300 and leer < 0.05 * len(pl),
              f"{len(pl)} Zeilen, {nb} Marken, {npr} Prompts, {leer} ohne Text")

    daily = rows("peec_history_daily.csv")
    if daily is not None and changed("peec_history_daily.csv"):
        nd = len({r["datum"] for r in daily})
        ok = len(daily) >= 20000 and nd >= 20
        det = f"{len(daily)} Zeilen, {nd} Tage (Soll >=20000/20)"
        # Rekonziliation: ERGO-Visibility je Kanal aus Tages-Panel vs. Zellen < 0,5 pp
        if cells:
            a, b = ergo_vis_by_channel(daily), ergo_vis_by_channel(cells)
            deltas = {k: round(abs(a[k] - b[k]), 2) for k in a if k in b}
            det += f"; ERGO-Visibility Tag vs. Zellen, Abweichung je Kanal (pp): {deltas}"
            if deltas and max(deltas.values()) >= 0.5:
                ok = False
        check("peec_history_daily.csv", ok, det)

    wk = rows("peec_history_weekly.csv")
    if wk is not None and changed("peec_history_weekly.csv"):
        old = old_rows("peec_history_weekly.csv") or []
        nw, now_ = len({r["woche"] for r in wk}), len({r["woche"] for r in old})
        check("peec_history_weekly.csv", len(wk) >= 0.9 * len(old) and nw >= now_,
              f"{len(wk)} Zeilen / {nw} Wochen (vorher {len(old)} / {now_})")

    fp = jload("peec_footprint.json")
    if fp is not None and changed("peec_footprint.json"):
        nb, nt = len(fp.get("brands") or []), len(fp.get("topics") or [])
        ok = nb >= 25 and nt >= 10
        det = f"{nb} Marken, {nt} Themen"
        if "peec_sov_pct_neutral" in fp:
            def m(key):
                v = [x for x in (fp[key].get("ERGO") or {}).values() if x is not None]
                return sum(v) / len(v) if v else None
            base, neu = m("peec_sov_pct"), m("peec_sov_pct_neutral")
            det += f"; ERGO-SoV Mittel {base and round(base, 1)} -> neutral {neu and round(neu, 1)}"
            if base is None or neu is None or neu >= 0.75 * base:
                ok = False
                det += " (Filter griff nicht)"
        check("peec_footprint.json", ok, det)

    ns = jload("peec_nordstern.json")
    if ns is not None and changed("peec_nordstern.json"):
        a = (ns.get("ergo") or {}).get("alle") or {}
        check("peec_nordstern.json", (a.get("n_prompts") or 0) >= 300 and "je_thema" in (ns.get("ergo") or {}),
              f"ERGO n_prompts {a.get('n_prompts')}, Nennrate {a.get('nennrate_pct')} %, "
              f"je_thema {'da' if 'je_thema' in (ns.get('ergo') or {}) else 'FEHLT'}")

    cm = jload("peec_cross_matrix.json")
    if cm is not None and changed("peec_cross_matrix.json"):
        t = cm.get("topics") or {}
        chats = sum((c or {}).get("n_chats") or 0 for v in t.values() for c in v.values())
        check("peec_cross_matrix.json", len(t) >= 10 and chats >= 1000, f"{len(t)} Themen, {chats} Chats")

    nsov = jload("peec_neutral_sov.json")
    if nsov is not None and changed("peec_neutral_sov.json"):
        check("peec_neutral_sov.json", nsov.get("complete") and len(nsov.get("brands_in_export") or []) >= 10,
              f"complete={nsov.get('complete')}, {len(nsov.get('brands_in_export') or [])} Marken")

    act = jload("peec_actions.json")
    if act is not None and changed("peec_actions.json"):
        sl, items = len(act.get("slices") or []), len(act.get("items") or [])
        check("peec_actions.json", sl >= 10 and items >= 10, f"{sl} Slices, {items} Items")

    seg = jload("peec_segments.json")
    if seg is not None and changed("peec_segments.json"):
        check("peec_segments.json", len(seg.get("segments") or []) >= 100 and len(seg.get("queries") or []) >= 100,
              f"{len(seg.get('segments') or [])} Segmente, {len(seg.get('queries') or [])} Queries")

    sh = rows("peec_segments_history.csv")
    if sh is not None and changed("peec_segments_history.csv"):
        nd = len({r["datum"] for r in sh})
        check("peec_segments_history.csv", len(sh) >= 1000 and nd >= 20, f"{len(sh)} Zeilen, {nd} Messtage")

    fr = rows("peec_fanout_rate.csv")
    if fr is not None and changed("peec_fanout_rate.csv"):
        n = sum(1 for r in fr if (r.get("fanout_rate") or "").strip())
        check("peec_fanout_rate.csv", n >= 20, f"{n} Tage mit Rate")

    mv = jload("matcher_validation.json")
    if mv is not None and changed("matcher_validation.json"):
        na = (mv.get("stichprobe") or {}).get("ausgewertet") or 0
        nv = (mv.get("gesamt") or {}).get("vergleiche") or 0
        check("matcher_validation.json", na >= 30 and nv >= 500,
              f"{na} Antworten, {nv} Vergleiche, Kappa {(mv.get('gesamt') or {}).get('kappa')}")

    for name, c in checks.items():
        if not c["ok"]:
            restore(name)
            c["zurueckgesetzt"] = True

    res = jload("peec_weekly_result.json") or {}
    status = {
        "geprueft": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "fenster": res.get("fenster"),
        "export": res.get("teile"),
        "export_fehler": res.get("fehler"),
        "pruefung": checks,
        "alle_ok": bool(checks) and all(c["ok"] for c in checks.values()) and not res.get("fehler"),
    }
    (D / "peec_weekly_status.json").write_text(json.dumps(status, ensure_ascii=False, indent=1) + "\n",
                                               encoding="utf-8")
    for name, c in checks.items():
        print(f"{'OK  ' if c['ok'] else 'FAIL'} {name}: {c['detail']}{' -> alter Stand bleibt' if not c['ok'] else ''}")
    print("alle_ok =", status["alle_ok"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
