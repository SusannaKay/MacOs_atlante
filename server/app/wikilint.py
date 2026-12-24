"""Controllo di salute della wiki (il «lint» del pattern di Karpathy).

Non corregge niente da solo: scrive un resoconto in wiki/salute.md e una riga in log.md quando
cambia qualcosa. Le correzioni le fai tu (o le fa la wiki stessa quando riscrive una pagina).

Controlli fatti dal motore, senza LLM (ogni 6 ore e dopo ogni controllo dell'LLM):
  - pagine con fonti cambiate dopo che la pagina è stata scritta, o fonti sparite dall'archivio
  - link rotti dentro le pagine della wiki
  - pagine orfane: nessuna nota o pagina le linka (l'indice non conta)
  - argomenti che ricorrono nelle fonti di tante pagine ma non hanno una pagina
  - pagine con punti «Da verificare» ancora aperti

Controllo fatto dall'LLM sul Mac, una coppia alla volta:
  1. /api/wiki/lint/next  due pagine collegate (fonti in comune o link tra loro) non ancora confrontate
                          dall'ultima volta che sono cambiate
  2. l'LLM cerca affermazioni che si contraddicono
  3. /api/wiki/lint/pair  salva il risultato e aggiorna il resoconto
"""
import collections
import json
import logging
import os
import threading
import time

import yaml
from fastapi import APIRouter, Depends
from pydantic import BaseModel

from . import db
from .ai import get_con
from .config import VAULT_ROOT
from .wiki import (HOOKS, jl, log, now_local, one_line, page_rel, save_note, touchable)

router = APIRouter()
logger = logging.getLogger("atlante.wiki")

REPORT = "wiki/salute.md"
EVERY = 6 * 3600          # controlli del motore: ogni 6 ore
MIN_GAP = 600             # e al massimo ogni 10 minuti dopo i controlli dell'LLM
MISSING_MIN_PAGES = 3     # un argomento senza pagina conta se ricorre nelle fonti di almeno 3 pagine
MAX_TEXT = 3500           # caratteri di ogni pagina passati all'LLM
NOT_SOURCES = ("n:index.md", "n:log.md", "n:" + REPORT)  # link che non salvano una pagina dall'essere orfana

STATE = {"at": 0.0}
LOCK = threading.Lock()


def live_pages(con):
    return {r["entity"]: dict(r) for r in con.execute(
        "SELECT entity, slug, title, sintesi, dettagli, verificare, related, updated FROM wiki_pages "
        "WHERE locked=0 AND title<>'' AND slug IS NOT NULL")}


def page_link(p):
    return "[[%s|%s]]" % (p["slug"], p["title"].replace("|", " ").replace("]", " "))


# ---------------------------------------------------------------- controlli del motore

def check_sources(con, pages):
    """Pagine da aggiornare: fonti cambiate dopo la pagina, o sparite dall'archivio."""
    out = []
    for e, p in pages.items():
        rows = con.execute("SELECT ws.id, i.mtime, i.name FROM wiki_sources ws LEFT JOIN items i ON i.id=ws.id "
                           "WHERE ws.entity=?", (e,)).fetchall()
        gone = [r["id"] for r in rows if r["mtime"] is None]
        changed = [r["name"] for r in rows if r["mtime"] is not None and r["mtime"] > (p["updated"] or 0) + 1]
        if gone or changed:
            out.append({"page": p, "gone": len(gone), "changed": changed, "all_gone": rows and len(gone) == len(rows)})
    return out


def check_broken(con):
    rows = con.execute("SELECT l.src, l.target_raw FROM links l JOIN items i ON i.id=l.src "
                       "WHERE substr(l.src,1,7)='n:wiki/' AND l.src<>? AND l.target_id IS NULL",
                       ("n:" + REPORT,)).fetchall()
    out = collections.defaultdict(list)
    for r in rows:
        out[r["src"]].append(r["target_raw"])
    return out


def check_orphans(con, pages):
    out = []
    for e, p in pages.items():
        pid = "n:" + page_rel(p["slug"])
        n = con.execute("SELECT count(*) FROM links WHERE target_id=? AND src<>? AND src NOT IN (?,?,?)",
                        (pid, pid) + NOT_SOURCES).fetchone()[0]
        if not n:
            out.append(p)
    return out


def check_missing(con, pages):
    """Argomenti che compaiono nelle fonti di tante pagine diverse ma non hanno una pagina."""
    seen = collections.defaultdict(set)
    for e in pages:
        for (ent,) in con.execute("SELECT DISTINCT e2.entity FROM wiki_sources ws "
                                  "JOIN ai_entities e2 ON e2.id=ws.id WHERE ws.entity=? AND e2.entity<>?", (e, e)):
            seen[ent].add(e)
    have = {r[0] for r in con.execute("SELECT entity FROM wiki_pages")}
    out = [(ent, len(v)) for ent, v in seen.items() if ent not in have and len(v) >= MISSING_MIN_PAGES]
    out.sort(key=lambda x: (-x[1], x[0]))
    return out[:20]


def check_verify(pages):
    out = [(p, jl(p["verificare"])) for p in pages.values()]
    return sorted([x for x in out if x[1]], key=lambda x: -len(x[1]))


def contradictions(con, pages):
    out = []
    for r in con.execute("SELECT a, b, result FROM wiki_lint_pairs WHERE result IS NOT NULL AND result<>'[]'"):
        if r["a"] in pages and r["b"] in pages:
            for c in jl(r["result"]):
                out.append((pages[r["a"]], pages[r["b"]], c))
    return out


# ---------------------------------------------------------------- resoconto

def build(con):
    pages = live_pages(con)
    src = check_sources(con, pages)
    broken = check_broken(con)
    orphans = check_orphans(con, pages)
    missing = check_missing(con, pages)
    verify = check_verify(pages)
    contra = contradictions(con, pages)
    pairs_done = con.execute("SELECT count(*) FROM wiki_lint_pairs").fetchone()[0]

    body = []
    body += ["## Contraddizioni", ""]
    if contra:
        body.append("Affermazioni di due pagine che non tornano tra loro. Controlla le fonti e correggi la pagina "
                    "sbagliata (o aggiungi `bloccata: true` se l'hai sistemata a mano).")
        body.append("")
        for a, b, c in contra:
            body.append("- %s e %s: %s" % (page_link(a), page_link(b), one_line(c.get("perche", ""), 300)))
            if c.get("frase_a"):
                body.append("  - %s: «%s»" % (a["title"], one_line(c["frase_a"], 300)))
            if c.get("frase_b"):
                body.append("  - %s: «%s»" % (b["title"], one_line(c["frase_b"], 300)))
    else:
        body.append("_Nessuna trovata finora (%d coppie di pagine confrontate)._" % pairs_done)
    body.append("")

    body += ["## Pagine da aggiornare", ""]
    if src:
        body.append("Le fonti sono cambiate dopo che la pagina è stata scritta, o non ci sono più.")
        body.append("")
        for s in sorted(src, key=lambda s: s["page"]["title"].lower()):
            bits = []
            if s["all_gone"]:
                bits.append("tutte le fonti sono sparite")
            elif s["gone"]:
                bits.append("%d %s" % (s["gone"], "fonte sparita" if s["gone"] == 1 else "fonti sparite"))
            if s["changed"]:
                bits.append("cambiate: " + ", ".join(one_line(n, 60) for n in s["changed"][:4]) +
                            (" e altre %d" % (len(s["changed"]) - 4) if len(s["changed"]) > 4 else ""))
            body.append("- %s — %s" % (page_link(s["page"]), "; ".join(bits)))
    else:
        body.append("_Nessuna._")
    body.append("")

    body += ["## Link rotti", ""]
    if broken:
        for srcid, targets in sorted(broken.items()):
            stem = srcid.rsplit("/", 1)[-1][:-3]
            body.append("- [[%s]]: %s" % (stem, ", ".join("`%s`" % one_line(t, 80) for t in sorted(set(targets))[:8])))
    else:
        body.append("_Nessuno._")
    body.append("")

    body += ["## Argomenti senza pagina", ""]
    if missing:
        body.append("Ricorrono nelle fonti di più pagine ma non hanno una pagina loro (di solito perché le fonti "
                    "hanno poco testo). Se ti interessano, scrivici una nota: la wiki se ne accorge.")
        body.append("")
        body += ["- %s (nelle fonti di %d pagine)" % (ent, n) for ent, n in missing]
    else:
        body.append("_Nessuno._")
    body.append("")

    body += ["## Pagine orfane", ""]
    if orphans:
        body.append("Nessuna nota o pagina le collega. Valuta se collegarle da una nota o da un tema.")
        body.append("")
        body += ["- " + page_link(p) for p in sorted(orphans, key=lambda p: p["title"].lower())]
    else:
        body.append("_Nessuna._")
    body.append("")

    body += ["## Da verificare", ""]
    if verify:
        body.append("Punti che la wiki stessa ha segnato come incerti.")
        body.append("")
        for p, items in verify[:30]:
            body.append("- %s (%d): %s" % (page_link(p), len(items), one_line(items[0], 160)))
    else:
        body.append("_Niente in sospeso._")
    body.append("")

    counts = {"contraddizioni": len(contra), "da_aggiornare": len(src), "link_rotti": sum(len(v) for v in broken.values()),
              "senza_pagina": len(missing), "orfane": len(orphans), "da_verificare": len(verify)}
    return "\n".join(body).rstrip() + "\n", counts


def current_body(text):
    """Il resoconto senza intestazione e data: serve a capire se è cambiato qualcosa."""
    return text.split("\n## ", 1)[1] if "\n## " in text else ""


def run(con, force=False):
    with LOCK:
        if not force and time.time() - STATE["at"] < MIN_GAP:
            return None
        STATE["at"] = time.time()
        body, counts = build(con)
        if not touchable(REPORT):
            return counts
        try:
            with open(os.path.join(VAULT_ROOT, REPORT), encoding="utf-8") as f:
                old = f.read()
        except OSError:
            old = ""
        if current_body(old) == body.split("## ", 1)[1]:
            return counts  # niente di nuovo: non riscrivo (eviterebbe solo conflitti con la copia offline)
        total = sum(counts.values())
        fm = {"titolo": "Salute della wiki", "tipo": "salute",
              "descrizione": "Controlli automatici: contraddizioni, pagine da aggiornare, link rotti, orfane",
              "tag": ["wiki"], "aggiornato": now_local().date().isoformat(), "generato": "atlante"}
        text = "\n".join(["---", yaml.safe_dump(fm, allow_unicode=True, sort_keys=False, width=1000).strip(), "---", "",
                          "# Salute della wiki", "",
                          "_La riscrive Atlante: le modifiche a mano vanno perse._ Controllata il %s · %d segnalazioni."
                          % (now_local().strftime("%Y-%m-%d %H:%M"), total), "", body])
        save_note(con, REPORT, text)
        log(con, "lint", ", ".join("%s %d" % (k.replace("_", " "), v) for k, v in counts.items()), REPORT)
        HOOKS["resolve_links"]()
        return counts


def loop():
    time.sleep(120)  # lascio partire indice e pulizia
    while True:
        con = db.connect()
        try:
            run(con, force=True)
        except Exception:  # noqa: BLE001
            logger.exception("wiki: controllo di salute non riuscito")
        finally:
            con.close()
        time.sleep(EVERY)


def start():
    threading.Thread(target=loop, daemon=True, name="wiki-lint").start()


# ---------------------------------------------------------------- controllo dell'LLM: contraddizioni

def pair_key(a, b):
    return (a, b) if a < b else (b, a)


@router.get("/api/wiki/lint/next")
def lint_next(con=Depends(get_con)):
    pages = live_pages(con)
    if len(pages) < 2:
        return {"item": None}
    checked = {(r["a"], r["b"]): r["checked"] for r in con.execute("SELECT a, b, checked FROM wiki_lint_pairs")}
    cand = collections.Counter()
    # coppie con fonti in comune
    for r in con.execute("SELECT w1.entity AS a, w2.entity AS b, count(*) AS c FROM wiki_sources w1 "
                         "JOIN wiki_sources w2 ON w2.id=w1.id AND w2.entity>w1.entity GROUP BY w1.entity, w2.entity"):
        if r["a"] in pages and r["b"] in pages:
            cand[(r["a"], r["b"])] += r["c"]
    # coppie che si linkano
    for e, p in pages.items():
        for o in jl(p["related"]):
            if o in pages and o != e:
                cand[pair_key(e, o)] += 1
    for (a, b), _ in cand.most_common():
        when = checked.get((a, b))
        if when is not None and when >= max(pages[a]["updated"] or 0, pages[b]["updated"] or 0):
            continue
        return {"item": {"a": side(pages[a]), "b": side(pages[b])}}
    return {"item": None}


def side(p):
    text = "\n\n".join(x for x in (p["sintesi"], p["dettagli"]) if x)
    return {"entity": p["entity"], "title": p["title"], "text": text[:MAX_TEXT]}


class Contra(BaseModel):
    frase_a: str = ""
    frase_b: str = ""
    perche: str = ""


class PairIn(BaseModel):
    a: str
    b: str
    model: str = ""
    contraddizioni: list[Contra] = []


@router.post("/api/wiki/lint/pair")
def lint_pair(body: PairIn, con=Depends(get_con)):
    a, b = pair_key(body.a, body.b)
    found = [c.model_dump() for c in body.contraddizioni if c.perche.strip() or (c.frase_a.strip() and c.frase_b.strip())]
    if body.a != a:  # le frasi seguono l'ordine della coppia
        found = [{"frase_a": c["frase_b"], "frase_b": c["frase_a"], "perche": c["perche"]} for c in found]
    with db.writing(con):
        con.execute("INSERT OR REPLACE INTO wiki_lint_pairs(a, b, checked, result, model) VALUES(?,?,?,?,?)",
                    (a, b, time.time(), json.dumps(found[:5], ensure_ascii=False), body.model))
    if found:
        run(con, force=True)
    else:
        run(con)
    return {"ok": True, "found": len(found)}


@router.get("/api/wiki/lint")
def lint_report(con=Depends(get_con)):
    _, counts = build(con)
    return {"counts": counts, "pairs": con.execute("SELECT count(*) FROM wiki_lint_pairs").fetchone()[0]}


@router.post("/api/wiki/lint/run")
def lint_run(con=Depends(get_con)):
    return {"counts": run(con, force=True)}
