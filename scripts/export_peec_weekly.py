#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Woechentlicher Peec-Export (Schritte a-h des frueheren Cowork-Tasks "Peec weekly export").

WARUM ES DIESES SKRIPT GIBT (15.12.2026)
Bis 07.12.2026 lief der Wochenexport als Cowork-Task auf Pauls Rechner. Der Task
war an einen bestimmten Rechner gebunden und wurde am 14.12. pausiert, weil dieser
Rechner nicht mehr erreichbar war (Wechsel auf ein neues Geraet). Die Schritte a-h
existierten bis dahin NICHT als Skript - der Task hat die Dateien jede Woche frei
nach Prosa-Anleitung zusammengebaut. Dieses Skript bildet sie fest nach, damit der
Export in GitHub Actions laufen kann (.github/workflows/peec-weekly-export.yml,
Secret PEEC_TOKEN wie beim taeglichen Quellen-Export).

Die Formate wurden gegen den Bestand vom 07.12.2026 geprueft, nicht nur gelesen:
  - peec_footprint.json: peec_visibility_pct / peec_sov_pct sind Peecs eigene Werte
    aus get_brand_report mit dimensions=topic_id (ueber alle Kanaele). Die Visibility
    laesst sich aus peec_cells.csv exakt nachrechnen; die SoV weicht bei eigener
    Rechnung in Einzelzellen um 0,1 Punkte ab, deshalb Peecs Wert.
  - peec_nordstern.json je_kanal: aus peec_prompt_level.csv exakt reproduziert
    (Nenner = Prompt-Zeilen mit Daten, Nennung = mention_count>0, positiv =
    zusaetzlich sentiment>=60 bei sentiment_count>0).

Ausgaben (in --out, Standard data/):
  a) peec_cells.csv            Marke x Thema x Kanal, 30-Tage-Fenster
  b) peec_history_weekly.csv   Marke x Thema x Kanal x Woche ab 2026-04-01
  c/d) peec_footprint.json     Footprint/Visibility/SoV je Marke x Thema, plus neutrale Felder
  e) peec_prompt_level.csv     Marke x Prompt x Kanal, ALLE Marken
  f) peec_nordstern.json       Nenn-/Empfehlungsrate ERGO und Allianz (je_thema/vorwoche
                               ergaenzt danach scripts/build_nordstern.py)
  g) peec_cross_matrix.json    Erwaehnt/zitiert je Thema x Kanal fuer ERGO und Allianz
  h) peec_history_daily.csv    Marke x Thema x Kanal x Tag, 30-Tage-Fenster

Jeder Teil wird einzeln versucht. Scheitert einer, bleiben die anderen erhalten und
der Fehler steht in <out>/peec_weekly_result.json. Nie wird eine Datei mit einem
leeren Ergebnis geschrieben. Die Plausibilitaetspruefung vor dem Commit macht der
Workflow (scripts/check_peec_weekly.py).

Aufruf:  PEEC_TOKEN=<pat> python3 scripts/export_peec_weekly.py [--out data] [--only cells,footprint]
"""
import argparse
import csv
import json
import math
import os
import sys
import time
import traceback
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

MCP_URL = "https://api.peec.ai/mcp"
PROJECT_ID = os.environ.get("PEEC_PROJECT_ID", "or_9e1c1c57-28de-4714-bfc0-363bfa6a0757")  # ERGO Germany
PANEL_START = "2026-04-01"
PAGE = 1000  # Peec: "expected number to be <=1000 at limit"
MAX_PAGES = 400

CHANNELS = {
    "openai-0": "ChatGPT",
    "google-0": "AI Overview",
    "google-1": "AI Mode",
    "google-2": "Gemini",
    "perplexity-0": "Perplexity",
}
ENGINE_TYP = {"openai-0": "ui_mixed", "google-0": "grounded", "google-1": "grounded",
              "google-2": "grounded", "perplexity-0": "grounded"}

CELL_COLS = ["visibility", "share_of_voice", "mention_count", "sentiment", "position",
             "visibility_count", "visibility_total", "sentiment_sum", "sentiment_count",
             "position_sum", "position_count", "brand_id", "topic_id", "model_channel_id"]
PROMPT_COLS = ["zeitraum", "marke", "prompt_id", "prompt_text", "topic", "engine", "engine_typ",
               "visibility", "mention_count", "sentiment", "sentiment_count", "position",
               "position_count", "brand_id", "model_channel_id"]

ERGO_HOSTS = ("ergo.de",)
ALLIANZ_HOSTS = ("allianz.de", "allianzdeutschland.de", "allianzdirect.de")

LOG = []


def log(msg):
    line = f"[peec_weekly] {msg}"
    print(line, flush=True)
    LOG.append(line)


# --------------------------------------------------------------------------- MCP
_session = {}
_seq = [0]


def _parse_body(body, want):
    """JSON oder SSE. Bei SSE NUR die Antwort mit der eigenen id nehmen (Replays!)."""
    body = body.strip()
    if not body:
        return None
    if body.startswith("{"):
        return json.loads(body)
    found = None
    for event in body.replace("\r\n", "\n").split("\n\n"):
        data = "\n".join(l[5:].lstrip() for l in event.split("\n") if l.startswith("data:"))
        if not data:
            continue
        try:
            obj = json.loads(data)
        except json.JSONDecodeError:
            continue
        if want is None or obj.get("id") == want:
            found = obj
    return found


def _rpc(method, params=None, want_id=True):
    token = os.environ.get("PEEC_TOKEN", "")
    if not token:
        sys.exit("FEHLER: PEEC_TOKEN nicht gesetzt.")
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json",
               "Accept": "application/json, text/event-stream"}
    if _session.get("id"):
        headers["Mcp-Session-Id"] = _session["id"]
    msg = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        msg["params"] = params
    want = None
    if want_id:
        _seq[0] += 1
        msg["id"] = want = _seq[0]
    req = urllib.request.Request(MCP_URL, json.dumps(msg).encode("utf-8"), headers=headers)
    with urllib.request.urlopen(req, timeout=300) as r:
        sid = r.headers.get("Mcp-Session-Id")
        if sid:
            _session["id"] = sid
        body = r.read().decode("utf-8")
    return _parse_body(body, want)


def _connect():
    _session.clear()
    _rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                        "clientInfo": {"name": "llm-cockpit-weekly", "version": "1.0"}})
    _rpc("notifications/initialized", {}, want_id=False)


def call(tool, args, tries=5):
    last = None
    for i in range(tries):
        try:
            r = _rpc("tools/call", {"name": tool, "arguments": args})
            res = (r or {}).get("result") or {}
            content = res.get("content") or []
            text = content[0].get("text", "") if content else ""
            if res.get("isError"):
                raise RuntimeError(f"{tool}: Peec-Fehler: {text[:300]}")
            if not text:
                raise RuntimeError(f"{tool}: leere Antwort ({str(r)[:200]})")
            return json.loads(text)
        except RuntimeError as ex:
            # Inhaltliche Fehler (falsches Argument) nicht endlos wiederholen.
            if "Peec-Fehler" in str(ex):
                raise
            last = ex
        except (urllib.error.URLError, json.JSONDecodeError, TimeoutError, ConnectionError, OSError) as ex:
            last = ex
        wait = 5 * (i + 1)
        log(f"{tool}: Versuch {i + 1} fehlgeschlagen ({str(last)[:120]}) - neue Sitzung in {wait}s")
        time.sleep(wait)
        try:
            _connect()
        except Exception as ex:  # noqa: BLE001
            log(f"Neuverbindung fehlgeschlagen: {str(ex)[:120]}")
    raise RuntimeError(f"{tool}: nach {tries} Versuchen gescheitert: {last}")


def tab(d):
    if isinstance(d, list):
        return d
    cols = d.get("columns", [])
    return [dict(zip(cols, row)) for row in d.get("rows", [])]


_seen_cols = {}


def paged(tool, args, label):
    rows = []
    for p in range(MAX_PAGES):
        a = dict(args)
        a["limit"] = PAGE
        if p:
            a["offset"] = p * PAGE
        batch = tab(call(tool, a))
        # Schutz: Ignoriert Peec offset, kaeme dieselbe Seite immer wieder.
        if p and batch and rows and batch[0] == rows[-PAGE]:
            raise RuntimeError(f"{label}: offset wird ignoriert (Seite {p + 1} = Seite 1) - Abbruch")
        art = label.split(" ")[0]
        if batch and art not in _seen_cols:
            _seen_cols[art] = sorted(batch[0].keys())
            log(f"{label}: Spalten {_seen_cols[art]}")
        rows.extend(batch)
        if len(batch) < PAGE:
            break
    else:
        log(f"WARNUNG {label}: {MAX_PAGES} Seiten erreicht - Ergebnis evtl. abgeschnitten")
    log(f"{label}: {len(rows)} Zeilen")
    return rows


def flt(field, values):
    return {"field": field, "operator": "in", "values": list(values)}


# --------------------------------------------------------------------------- Hilfen
def pick(d, *names):
    for n in names:
        if d.get(n) not in (None, ""):
            return d.get(n)
    return None


def fmt(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, float):
        if math.isnan(v):
            return ""
        if v == int(v) and abs(v) < 1e15:
            return str(int(v))
        return repr(v)
    return str(v)


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def write_csv(path, header, rows):
    if not rows:
        raise RuntimeError(f"{path.name}: keine Zeilen - Datei wird NICHT geschrieben")
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh, delimiter=";", lineterminator="\r\n")
        w.writerow(header)
        for r in rows:
            w.writerow([fmt(x) for x in r])
    log(f"{path.name}: {len(rows)} Zeilen geschrieben")


def write_json(path, obj, indent=2):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=indent) + "\n", encoding="utf-8")
    log(f"{path.name}: geschrieben ({path.stat().st_size // 1024} KB)")


class Meta:
    def __init__(self, S, E):
        self.S, self.E = S, E
        self.zeitraum = f"{S}_{E}"
        brands = tab(call("list_brands", {"project_id": PROJECT_ID, "limit": 200}))
        self.brand = {b["id"]: b.get("name") for b in brands}
        self.brand_by_name = {v: k for k, v in self.brand.items()}
        topics = tab(call("list_topics", {"project_id": PROJECT_ID, "limit": 200}))
        self.topic = {t["id"]: t.get("name") for t in topics}
        tags = tab(call("list_tags", {"project_id": PROJECT_ID, "limit": 200}))
        self.nonbranded = next((t["id"] for t in tags
                                if t.get("group") == "branding" and t.get("name") == "non-branded"), None)
        self.prompt = {}
        for archived in (False, True):
            a = {"project_id": PROJECT_ID}
            if archived:
                a["is_archived"] = True
            try:
                for p in paged("list_prompts", a, "list_prompts" + (" (archiviert)" if archived else "")):
                    pid = p.get("id")
                    if not pid or pid in self.prompt:
                        continue
                    text = pick(p, "text", "prompt", "prompt_text", "content", "message")
                    if isinstance(text, list):
                        text = " ".join(str(x.get("content", x)) if isinstance(x, dict) else str(x) for x in text)
                    if isinstance(text, dict):
                        text = text.get("content") or text.get("text")
                    tid = pick(p, "topic_id")
                    if not tid and isinstance(p.get("topic"), dict):
                        tid = p["topic"].get("id")
                    self.prompt[pid] = {"text": text or "", "topic_id": tid}
            except Exception as ex:  # noqa: BLE001
                log(f"list_prompts{' archiviert' if archived else ''}: {str(ex)[:160]}")
        log(f"Stammdaten: {len(self.brand)} Marken, {len(self.topic)} Themen, {len(self.prompt)} Prompts, "
            f"non-branded-Tag {'gefunden' if self.nonbranded else 'FEHLT'}")

    def bname(self, r):
        return pick(r, "brand_name") or self.brand.get(r.get("brand_id")) or r.get("brand_id")

    def tname(self, r):
        return pick(r, "topic_name") or self.topic.get(r.get("topic_id")) or ""


def cell_row(first, meta, r):
    ch = r.get("model_channel_id") or ""
    return [first, meta.bname(r), meta.tname(r), CHANNELS.get(ch, pick(r, "model_channel_name") or ch),
            ENGINE_TYP.get(ch, "")] + [r.get(c) for c in CELL_COLS]


HEADER_CELLS = ["zeitraum", "marke", "thema", "engine", "engine_typ"] + CELL_COLS


def brand_report(meta, dims, label, start=None, extra_filters=None, per_channel=False):
    base = {"project_id": PROJECT_ID, "start_date": start or meta.S, "end_date": meta.E,
            "dimensions": dims}
    if not per_channel:
        a = dict(base)
        if extra_filters:
            a["filters"] = list(extra_filters)
        return paged("get_brand_report", a, label)
    rows = []
    for ch in CHANNELS:
        a = dict(base)
        a["filters"] = list(extra_filters or []) + [flt("model_channel_id", [ch])]
        rows.extend(paged("get_brand_report", a, f"{label} [{ch}]"))
    return rows


def sort_key(meta):
    order = list(CHANNELS)
    return lambda r: (meta.bname(r) or "", meta.tname(r),
                      order.index(r.get("model_channel_id")) if r.get("model_channel_id") in order else 9)


# --------------------------------------------------------------------------- a) Zellen
def part_cells(meta, out, ctx):
    rows = brand_report(meta, ["topic_id", "model_channel_id"], "Zellen 30 Tage")
    rows = [r for r in rows if r.get("topic_id")]
    rows.sort(key=sort_key(meta))
    write_csv(out / "peec_cells.csv", HEADER_CELLS, [cell_row(meta.zeitraum, meta, r) for r in rows])
    ctx["cells"] = rows
    return {"zeilen": len(rows), "marken": len({meta.bname(r) for r in rows}),
            "themen": len({meta.tname(r) for r in rows})}


# --------------------------------------------------------------------------- b) Wochen-Panel
def part_weekly(meta, out, ctx):
    rows = brand_report(meta, ["topic_id", "model_channel_id", "week"], "Wochen-Panel",
                        start=PANEL_START, per_channel=True)
    def wk(r):
        return str(pick(r, "week", "week_start", "date") or "")[:10]
    rows = [r for r in rows if wk(r)]
    rows.sort(key=lambda r: (wk(r),) + sort_key(meta)(r))
    hdr = ["woche"] + HEADER_CELLS[1:]
    write_csv(out / "peec_history_weekly.csv", hdr, [cell_row(wk(r), meta, r) for r in rows])
    return {"zeilen": len(rows), "wochen": len({wk(r) for r in rows})}


# --------------------------------------------------------------------------- h) Tages-Panel
def part_daily(meta, out, ctx):
    rows = brand_report(meta, ["date", "topic_id", "model_channel_id"], "Tages-Panel", per_channel=True)
    def dt(r):
        return str(pick(r, "date") or "")[:10]
    rows = [r for r in rows if dt(r)]
    rows.sort(key=lambda r: (dt(r),) + sort_key(meta)(r))
    hdr = ["datum"] + HEADER_CELLS[1:]
    write_csv(out / "peec_history_daily.csv", hdr, [cell_row(dt(r), meta, r) for r in rows])
    ctx["daily"] = rows
    return {"zeilen": len(rows), "tage": len({dt(r) for r in rows})}


# --------------------------------------------------------------------------- c/d) Footprint
def _pct(x):
    x = num(x)
    if x is None:
        return None
    return 0 if x == 0 else round(100 * x, 1)


def _vis_sov(rows, meta):
    """Aus Zellen aggregiert (Rueckfall). Visibility identisch mit Peecs Wert, SoV
    weicht in Einzelfaellen um 0,1 Punkte ab (Peec rechnet die SoV selbst)."""
    vc, vt, mc, tot = defaultdict(float), defaultdict(float), defaultdict(float), defaultdict(float)
    for r in rows:
        k = (meta.bname(r), meta.tname(r))
        vc[k] += num(r.get("visibility_count")) or 0
        vt[k] += num(r.get("visibility_total")) or 0
        m = num(r.get("mention_count")) or 0
        mc[k] += m
        tot[k[1]] += m
    def pct(a, b):
        if not b:
            return None
        return 0 if a == 0 else round(100 * a / b, 1)
    vis = {k: pct(vc[k], vt[k]) for k in vt}
    sov = {k: pct(mc[k], tot[k[1]]) for k in vt}
    return vis, sov


def _vis_sov_peec(meta, extra, cells_fallback):
    """Visibility und SoV je Marke x Thema direkt von Peec (dimensions=topic_id,
    ueber alle Kanaele). So war es im Bestand vom 07.12.2026 - nachgerechnet."""
    try:
        rows = brand_report(meta, ["topic_id"], "Marke-x-Thema" + (" neutral" if extra else ""),
                            extra_filters=extra)
        rows = [r for r in rows if r.get("topic_id")]
        if not rows:
            raise RuntimeError("leer")
        vis = {(meta.bname(r), meta.tname(r)): _pct(r.get("visibility")) for r in rows}
        sov = {(meta.bname(r), meta.tname(r)): _pct(r.get("share_of_voice")) for r in rows}
        return vis, sov, "peec"
    except Exception as ex:  # noqa: BLE001
        log(f"Marke-x-Thema direkt nicht abrufbar ({str(ex)[:120]}) - aus Zellen aggregiert")
        vis, sov = _vis_sov(cells_fallback, meta)
        return vis, sov, "aggregiert"


def _footprint(meta, extra):
    fp, raw = {}, []
    for tid, tname in sorted(meta.topic.items(), key=lambda x: x[1] or ""):
        a = {"project_id": PROJECT_ID, "start_date": meta.S, "end_date": meta.E,
             "filters": [flt("topic_id", [tid])] + list(extra or []),
             "order_by": [{"field": "citation_count", "direction": "desc"}]}
        urls = paged("get_url_report", a, f"URLs {tname}{' neutral' if extra else ''}")
        total = sum(num(u.get("citation_count")) or 0 for u in urls)
        per = defaultdict(float)
        for u in urls:
            c = num(u.get("citation_count")) or 0
            for b in set(u.get("mentioned_brand_ids") or []):
                per[b] += c
        for bid, bn in meta.brand.items():
            share = (per.get(bid, 0) / total) if total else None
            fp[(bn, tname)] = None if share is None else round(100 * share, 1)
            raw.append([bn, tname, None if share is None else round(share, 4), per.get(bid, 0), total, bid])
    return fp, raw


def _nested(d, brands, topics):
    return {b: {t: d.get((b, t)) for t in topics} for b in brands}


def _pearson(xs, ys):
    pts = [(x, y) for x, y in zip(xs, ys) if x is not None and y is not None]
    if len(pts) < 3:
        return None, len(pts)
    mx = sum(p[0] for p in pts) / len(pts)
    my = sum(p[1] for p in pts) / len(pts)
    sxy = sum((x - mx) * (y - my) for x, y in pts)
    sx = math.sqrt(sum((x - mx) ** 2 for x, _ in pts))
    sy = math.sqrt(sum((y - my) ** 2 for _, y in pts))
    return (round(sxy / (sx * sy), 2) if sx and sy else None), len(pts)


def part_footprint(meta, out, ctx):
    cells = ctx.get("cells")
    if not cells:
        raise RuntimeError("Footprint braucht die Zellen aus Teil a")
    fp, raw = _footprint(meta, None)
    vis, sov, quelle = _vis_sov_peec(meta, None, cells)
    topics = sorted({t for (_, t) in fp})
    brand_names = sorted({b for (b, _) in fp})
    def mean_fp(b):
        v = [fp[(b, t)] for t in topics if fp.get((b, t)) is not None]
        return sum(v) / len(v) if v else -1
    brands = sorted(brand_names, key=lambda b: -mean_fp(b))
    keys = [(b, t) for b in brands for t in topics]
    r, n = _pearson([fp.get(k) for k in keys], [vis.get(k) for k in keys])
    engines = sorted({c.get("model_channel_id") for c in cells if (num(c.get("visibility_total")) or 0) > 0})
    n_prompts = len({p for p in ctx.get("prompt_ids", set())}) or len(meta.prompt)
    heute = datetime.now(timezone.utc).strftime("%d.%m.%Y")
    obj = {
        "as_of": meta.E,
        "window": f"{meta.S}..{meta.E}",
        "source": (f"Peec AI URL-Reports (ERGO Germany, {n_prompts} Prompts, {len(engines)} aktive Engines); "
                   "Footprint = zitatgewichteter Anteil der Quellen-URLs mit Markenerwaehnung je Thema. "
                   "Berechnung: 13_PEEC_INTEGRATION_ANLEITUNG.md Schritt 6. "
                   f"Woechentlicher Export ({heute}, GitHub Actions)."),
        "validation_note": (f"Footprint vs. Peec-Visibility ueber {n} Zellen: r={r} (Pearson)."
                            if r is not None else "Footprint vs. Peec-Visibility: zu wenige Zellen fuer r."),
        "topics": topics,
        "brands": brands,
        "footprint_pct": _nested(fp, brands, topics),
        "peec_visibility_pct": _nested(vis, brands, topics),
        "peec_sov_pct": _nested(sov, brands, topics),
    }
    write_csv(out / "peec_footprint_url_marke_thema.csv",
              ["marke", "thema", "cite_share_footprint", "zitate_mit_markenerwaehnung",
               "zitate_gesamt_thema", "brand_id"], raw)
    info = {"marken": len(brands), "themen": len(topics), "pearson_r": r, "vis_sov_quelle": quelle}

    # d-neutral: gleiche Rechnung mit dem Peec-System-Tag "non-branded".
    if meta.nonbranded:
        try:
            nb = [flt("tag_id", [meta.nonbranded])]
            fpn, _ = _footprint(meta, nb)
            celln = brand_report(meta, ["topic_id", "model_channel_id"], "Zellen neutral", extra_filters=nb)
            visn, sovn, _ = _vis_sov_peec(meta, nb, [c for c in celln if c.get("topic_id")])
            ergo_base = [sov.get(("ERGO", t)) for t in topics if sov.get(("ERGO", t)) is not None]
            ergo_neu = [sovn.get(("ERGO", t)) for t in topics if sovn.get(("ERGO", t)) is not None]
            mb = sum(ergo_base) / len(ergo_base) if ergo_base else None
            mn = sum(ergo_neu) / len(ergo_neu) if ergo_neu else None
            info["ergo_sov_mittel"] = {"baseline": mb and round(mb, 1), "neutral": mn and round(mn, 1)}
            if mb is None or mn is None or mn >= 0.75 * mb:
                log(f"Neutral: Filter griff offenbar nicht (ERGO-SoV Mittel {mb} -> {mn}) - neutrale Felder NICHT geschrieben")
                info["neutral"] = "verworfen"
            else:
                # Zahl neutraler Prompts: Prompts mit Daten fuer ERGO im neutralen Filter.
                pr = paged("get_brand_report", {"project_id": PROJECT_ID, "start_date": meta.S,
                                                "end_date": meta.E, "dimensions": ["prompt_id"],
                                                "filters": nb + [flt("brand_id", [meta.brand_by_name.get("ERGO")])]},
                           "Prompts neutral")
                n_neu = len({p.get("prompt_id") for p in pr if p.get("prompt_id")})
                obj["footprint_pct_neutral"] = _nested(fpn, brands, topics)
                obj["peec_visibility_pct_neutral"] = _nested(visn, brands, topics)
                obj["peec_sov_pct_neutral"] = _nested(sovn, brands, topics)
                obj["neutral_meta"] = {
                    "as_of": meta.E, "non_branded_tag_id": meta.nonbranded,
                    "n_prompts_neutral": n_neu, "n_prompts_branded": max(n_prompts - n_neu, 0),
                    "note": ("Neutrale Sicht: Peec-System-Tag 'non-branded' als filters-Eintrag auf "
                             "get_url_report und get_brand_report. Schliesst markierte (markennennende) "
                             "Prompts aus. Ein Top-Level-Parameter exclude_tag_ids wirkt NICHT."),
                }
                info["neutral"] = "geschrieben"
        except Exception as ex:  # noqa: BLE001
            log(f"Neutral: Fehler {str(ex)[:200]} - neutrale Felder NICHT geschrieben")
            info["neutral"] = f"Fehler: {str(ex)[:120]}"
    else:
        info["neutral"] = "Tag non-branded nicht gefunden"
    write_json(out / "peec_footprint.json", obj)
    return info


# --------------------------------------------------------------------------- e/f) Prompt-Ebene + Nordstern
def part_prompts(meta, out, ctx):
    rows = brand_report(meta, ["prompt_id", "model_channel_id"], "Prompt-Ebene")
    rows = [r for r in rows if r.get("prompt_id")]
    order = list(CHANNELS)
    rows.sort(key=lambda r: (meta.bname(r) or "", meta.topic.get(meta.prompt.get(r["prompt_id"], {}).get("topic_id")) or "",
                             r.get("prompt_id"),
                             order.index(r.get("model_channel_id")) if r.get("model_channel_id") in order else 9))
    lines = []
    fehlt_text = 0
    for r in rows:
        p = meta.prompt.get(r["prompt_id"], {})
        text = p.get("text") or pick(r, "prompt_text", "prompt") or ""
        if not text:
            fehlt_text += 1
        topic = meta.topic.get(p.get("topic_id")) or meta.tname(r)
        ch = r.get("model_channel_id") or ""
        lines.append([meta.zeitraum, meta.bname(r), r["prompt_id"], " ".join(str(text).split()), topic,
                      CHANNELS.get(ch, ch), ENGINE_TYP.get(ch, ""), r.get("visibility"),
                      r.get("mention_count"), r.get("sentiment"), r.get("sentiment_count"),
                      r.get("position"), r.get("position_count"), r.get("brand_id"), ch])
    if fehlt_text:
        log(f"WARNUNG Prompt-Ebene: {fehlt_text} Zeilen ohne Prompt-Text")
    write_csv(out / "peec_prompt_level.csv", PROMPT_COLS, lines)
    ctx["prompt_ids"] = {r["prompt_id"] for r in rows}
    ctx["prompt_lines"] = lines
    return {"zeilen": len(lines), "marken": len({l[1] for l in lines}),
            "prompts": len(ctx["prompt_ids"]), "ohne_text": fehlt_text}


def _agg(lines, keyname):
    n = gen = pos = 0
    for l in lines:
        n += 1
        mc = num(l[8]) or 0
        if mc > 0:
            gen += 1
            s, sc = num(l[9]), num(l[10])
            if sc and sc > 0 and s is not None and s >= 60:
                pos += 1
    gk, pk = ("n_ergo_genannt", "n_ergo_positiv") if keyname == "kanal" else ("n_genannt", "n_positiv")
    if n == 0:
        return {"n_prompts": 0, gk: None, pk: None, "empfehlungsrate_light_pct": None,
                "nennrate_pct": None, "keine_daten": True}
    return {"n_prompts": n, gk: gen, pk: pos, "empfehlungsrate_light_pct": round(100 * pos / n, 1),
            "nennrate_pct": round(100 * gen / n, 1), "keine_daten": False}


def part_nordstern(meta, out, ctx):
    lines = ctx.get("prompt_lines")
    if not lines:
        raise RuntimeError("Nordstern braucht die Prompt-Ebene aus Teil e")
    def side(marke):
        mine = [l for l in lines if l[1] == marke]
        return {
            "je_kanal": {ch: _agg([l for l in mine if l[14] == ch], "kanal") for ch in CHANNELS},
            "grounded": _agg([l for l in mine if l[6] == "grounded"], "typ"),
            "ui_mixed": _agg([l for l in mine if l[6] == "ui_mixed"], "typ"),
            "alle": _agg(mine, "typ"),
        }
    obj = {
        "as_of": meta.E,
        "window": f"{meta.S}..{meta.E}",
        "methode": ("Naeherung: Nennung + Sentiment>=60; KEINE echte Empfehlungs-Klassifikation — die braucht "
                    "NLP auf get_chat-Volltexten. Nenner = alle Prompts mit Daten im Kanal; Zaehler_Nennrate = "
                    "Prompts mit Marken-Nennung (mention_count>0); Zaehler_Empfehlungsrate = davon mit "
                    "Marken-Sentiment>=60 (nur gewertet wo sentiment_count>0)."),
        "engine_typ_zuordnung": dict(ENGINE_TYP),
        "ergo": side("ERGO"),
        "allianz_benchmark": side("Allianz"),
    }
    write_json(out / "peec_nordstern.json", obj)
    a = obj["ergo"]["alle"]
    return {"ergo_nennrate": a.get("nennrate_pct"), "ergo_empfehlungsrate": a.get("empfehlungsrate_light_pct")}


# --------------------------------------------------------------------------- g) Kreuz-Matrix
def _host_match(url, hosts):
    h = (urlparse(url or "").hostname or "").lower()
    return any(h == x or h.endswith("." + x) for x in hosts)


def part_cross(meta, out, ctx):
    ergo_id = meta.brand_by_name.get("ERGO")
    allianz_id = meta.brand_by_name.get("Allianz")
    chan_of = {}
    topics = {}
    need_chat_map = False
    for tid, tname in sorted(meta.topic.items(), key=lambda x: x[1] or ""):
        a = {"project_id": PROJECT_ID, "start_date": meta.S, "end_date": meta.E,
             "dimensions": ["chat_id", "model_channel_id"], "filters": [flt("topic_id", [tid])]}
        rows = paged("get_url_report", a, f"Kreuz {tname}")
        chats = {}
        for r in rows:
            cid = r.get("chat_id")
            if not cid:
                continue
            c = chats.setdefault(cid, {"ch": r.get("model_channel_id"), "e_m": False, "e_c": False,
                                       "a_m": False, "a_c": False})
            if r.get("model_channel_id"):
                c["ch"] = r.get("model_channel_id")
            ids = set(r.get("mentioned_brand_ids") or [])
            c["e_m"] |= ergo_id in ids
            c["a_m"] |= allianz_id in ids
            c["e_c"] |= _host_match(r.get("url"), ERGO_HOSTS)
            c["a_c"] |= _host_match(r.get("url"), ALLIANZ_HOSTS)
        if any(not c["ch"] for c in chats.values()):
            need_chat_map = True
        topics[tname] = chats
    if need_chat_map:
        for r in paged("list_chats", {"project_id": PROJECT_ID, "start_date": meta.S, "end_date": meta.E},
                       "list_chats"):
            chan_of[r.get("id")] = pick(r, "model_channel_id", "model_channel")
    result = {}
    for tname, chats in topics.items():
        per = {}
        for ch in CHANNELS:
            cs = [c for cid, c in chats.items() if (c["ch"] or chan_of.get(cid)) == ch]
            if not cs:
                per[ch] = {"n_chats": 0, "ergo": None, "allianz": None, "keine_daten": True}
                continue
            def z(m, k):
                return {"erwaehnt": sum(1 for c in cs if c[m]), "zitiert": sum(1 for c in cs if c[k]),
                        "beides": sum(1 for c in cs if c[m] and c[k]),
                        "keins": sum(1 for c in cs if not c[m] and not c[k])}
            per[ch] = {"n_chats": len(cs), "ergo": z("e_m", "e_c"), "allianz": z("a_m", "a_c")}
        result[tname] = per
    obj = {
        "as_of": meta.E,
        "window": f"{meta.S}..{meta.E}",
        "methode": ("get_url_report dimensions=['chat_id','model_channel_id'] je Topic (zitierte Quellen-URLs je "
                    "Antwort). Je Topic x Kanal Zaehlung ueber die Chats, die mindestens eine zitierte URL haben. "
                    "ergo_erwaehnt = Chat mit ERGO in mentioned_brand_ids mindestens einer zitierten URL; "
                    "ergo_zitiert = Chat mit mindestens einer URL auf ergo.de (inkl. Subdomains); beides = "
                    "erwaehnt UND zitiert; keins = weder noch. Allianz analog (allianz.de/allianzdeutschland.de/"
                    "allianzdirect.de)."),
        "grenzen": [
            "n_chats zaehlt nur Antworten MIT mindestens einer zitierten Quelle; Antworten ohne Web-Quellen "
            "(bei ChatGPT haeufig) erscheinen hier nicht.",
            "ergo_erwaehnt basiert auf mentioned_brand_ids der zitierten URLs, nicht auf dem Antwort-Volltext; "
            "eine Marke, die genannt aber in keiner zitierten Quelle steht, wird hier nicht als erwaehnt gezaehlt.",
            "Kanaele ohne Daten im Fenster (derzeit Perplexity) -> keine_daten=true, NICHT 0.",
        ],
        "kanaele": dict(CHANNELS),
        "topics": result,
    }
    write_json(out / "peec_cross_matrix.json", obj)
    return {"themen": len(result), "chats": sum(len(c) for c in topics.values())}


# --------------------------------------------------------------------------- main
PARTS = [("cells", part_cells), ("prompts", part_prompts), ("nordstern", part_nordstern),
         ("footprint", part_footprint), ("cross", part_cross), ("daily", part_daily),
         ("weekly", part_weekly)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data")
    ap.add_argument("--only", default="", help="Kommagetrennte Teile: " + ",".join(p for p, _ in PARTS))
    ap.add_argument("--end", default="", help="Fensterende JJJJ-MM-TT (Standard: gestern, UTC)")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    end = (datetime.fromisoformat(args.end).date() if args.end
           else datetime.now(timezone.utc).date() - timedelta(days=1))
    S, E = (end - timedelta(days=29)).isoformat(), end.isoformat()
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    log(f"Fenster {S} .. {E}, Projekt {PROJECT_ID}, Ausgabe {out}")
    t0 = time.time()
    result = {"gestartet": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
              "fenster": {"start": S, "end": E}, "teile": {}}
    try:
        _connect()
        meta = Meta(S, E)
    except Exception as ex:  # noqa: BLE001
        result["fehler"] = f"Stammdaten: {str(ex)[:300]}"
        log(result["fehler"])
        write_json(out / "peec_weekly_result.json", result)
        Path(out / "peec_weekly_log.txt").write_text("\n".join(LOG) + "\n", encoding="utf-8")
        return 1
    ctx = {}
    for name, fn in PARTS:
        if only and name not in only:
            continue
        t = time.time()
        try:
            info = fn(meta, out, ctx)
            result["teile"][name] = {"ok": True, "sekunden": round(time.time() - t), **(info or {})}
        except Exception as ex:  # noqa: BLE001
            log(f"TEIL {name} GESCHEITERT: {str(ex)[:300]}")
            log(traceback.format_exc()[-800:])
            result["teile"][name] = {"ok": False, "fehler": str(ex)[:300], "sekunden": round(time.time() - t)}
    result["dauer_min"] = round((time.time() - t0) / 60, 1)
    result["spalten"] = _seen_cols
    write_json(out / "peec_weekly_result.json", result)
    Path(out / "peec_weekly_log.txt").write_text("\n".join(LOG) + "\n", encoding="utf-8")
    return 0 if all(v.get("ok") for v in result["teile"].values()) else 2


if __name__ == "__main__":
    raise SystemExit(main())
