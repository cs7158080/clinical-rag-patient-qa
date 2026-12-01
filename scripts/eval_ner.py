"""
eval_ner.py — Measure NER scan designs for de-identification against a gold list.

Fully local: python-docx + the local ONNX NER model. No ingestion, no DB,
no network. Does NOT modify app/ — multi-offset scanning is implemented here
on top of ner._extract_entities_window().

Text unit
---------
One text per .docx, read directly with python-docx (NOT the app parsers):
body paragraphs and tables (nested tables and content controls included) in
document order, merged cells deduped via cell._tc, paragraphs split on "\\n",
empty lines dropped, lines joined with "\\n". Headers/footers are not read.

Configurations
--------------
Window W in --window (default 800, 400, 300), overlap = min(150, W // 3).
A "view" at offset o tiles the text exactly like ner.extract_entities()
(same window size, overlap and window-ownership rule) but starts the tiling
at o; the first window is [0, o + overlap). View offset 0 == production.
  V1: offsets {0}   V2: {0, W/2}   V3: {0, W/3, 2W/3}
Each with and without a re-scan: found names are replaced by " " (what
Pass 2 sees after token scrubbing), the document is scanned again with the
same views, and new names are added. Row "today" = W=800, V1 + re-scan.

Every configuration also includes the deterministic patient-name step
(folder name + each of its words), as production does. All found names are
swept globally: whole word, one optional prefix letter ו/ה/ב/ל/מ/ש/כ.

Production mode (--production)
------------------------------
Measures the app code itself instead of the simulation: ner.extract_entities
(W400, 3 views), patterns.kept_entity_spans (all guards), N5 (a patient's
name words are swept only in that patient's own files; NER finds globally)
and the Pass 2 re-scan with add-and-replace. One row "production".

Modes
-----
--cache FILE       : memoise NER output per window text across runs (delete it
                     after replacing the model); --workers N parallel processes
--harvest OUT.json : union of candidate spans over all configurations
                     (span, labels, NER hits, corpus occurrences, files, context)
--gold GOLD.json   : metrics per configuration, printed as Markdown
                     GOLD = {"names": [...], "not_names": [...], "unsure": [...], "notes": "..."}
                     a name entry may be {"name": "לב", "context": ["גב' לב"]} — an
                     ambiguous string that is a name only inside those phrases

Usage:
    uv run python scripts/eval_ner.py --root <corpus> --models-dir <models>
        [--window N ...] [--harvest OUT.json] [--gold GOLD.json]
        [--workers N] [--cache FILE]
"""

import argparse
import hashlib
import json
import logging
import os
import re
import sys
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")
logging.disable(logging.CRITICAL)

from docx import Document  # noqa: E402
from docx.oxml.ns import qn  # noqa: E402
from docx.table import Table, _Cell  # noqa: E402
from docx.text.paragraph import Paragraph  # noqa: E402

from app.deidentification import ner  # noqa: E402
from app.deidentification.patterns import kept_entity_spans  # noqa: E402

HEB = "֐-׿"
PREFIX = "ובלמשכה"
QUOTES = "\"'״׳"  # " ' ״ ׳
TODAY = (800, "V1", True)

NEVER_REPLACE = [
    # family
    "אמא", "אבא", "סבא", "סבתא", "אחות", "אח",
    # domains
    "פרגמטיקה ותקשורת", "הבנת שפה", "הבעת שפה", "לקסיקון", "תחביר", "מורפולוגיה",
    "התארגנות להבעת מלל מורכב", "מובנות הדיבור", "מודעות פונולוגית", "זיכרון שמיעתי",
    "אורל מוטור", "אכילה", "שטף", "משחק",
    # domain synonyms
    "שטף וקול", "קול", "לקסיקון ושליפה", "אוצר מילים",
    "מובנות דיבור ויכולות אורומוטוריות",
    # clinical terms
    "ריור", "סטופינג", "לטרלי", "מורפו", "מובנות", "פומי", "שורוק", "סגול", "צירה",
]


# ---------------------------------------------------------------------------
# Corpus
# ---------------------------------------------------------------------------

def _block_lines(elm, parent):
    """Yield text lines of a body/cell element in document order."""
    for child in elm.iterchildren():
        if child.tag == qn("w:p"):
            yield from Paragraph(child, parent).text.split("\n")
        elif child.tag == qn("w:tbl"):
            table = Table(child, parent)
            seen = set()
            for row in table.rows:
                for cell in row.cells:
                    if cell._tc in seen:
                        continue
                    seen.add(cell._tc)
                    yield from _block_lines(cell._tc, cell)
        elif child.tag == qn("w:sdt"):
            content = child.find(qn("w:sdtContent"))
            if content is not None:
                yield from _block_lines(content, parent)


def read_docx_text(path: str) -> str:
    doc = Document(path)
    lines = (ln.strip() for ln in _block_lines(doc.element.body, doc))
    return "\n".join(ln for ln in lines if ln)


def load_corpus(root: str) -> "list[dict]":
    docs = []
    for folder in sorted(os.listdir(root)):
        fdir = os.path.join(root, folder)
        if not os.path.isdir(fdir):
            continue
        for fn in sorted(os.listdir(fdir)):
            if not fn.lower().endswith(".docx") or fn.startswith("~$") or "חוזה טיפול" in fn:
                continue
            docs.append({"patient": folder, "file": f"{folder}/{fn}",
                         "text": read_docx_text(os.path.join(fdir, fn))})
    return docs


# ---------------------------------------------------------------------------
# Scanning
# ---------------------------------------------------------------------------

def _init_worker(models_dir: str) -> None:
    logging.disable(logging.CRITICAL)
    ner.load_ner_model(models_dir)


def _run_window(text: str) -> "tuple[str, list[dict], float]":
    t0 = time.perf_counter()
    ents = ner._extract_entities_window(text)
    return text, ents, time.perf_counter() - t0


class WindowRunner:
    """NER per window text, memoised in memory and optionally on disk.

    Keyed by the exact window text, so a changed corpus or window size simply
    misses. The model file is NOT part of the key — delete the cache file
    after replacing the model. Cached seconds are the original call time, so
    runtime metrics do not depend on cache hits.
    """

    def __init__(self, models_dir: str, workers: int, cache_path: "str | None"):
        self.models_dir = models_dir
        self.workers = workers
        self.cache_path = cache_path
        self.cache: "dict[str, dict]" = {}
        if cache_path and os.path.isfile(cache_path):
            with open(cache_path, encoding="utf-8") as fh:
                self.cache = json.load(fh)
            print(f"cache: {len(self.cache)} windows loaded", file=sys.stderr)

    @staticmethod
    def _key(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def prefetch(self, texts: "list[str]") -> None:
        todo = list({t for t in texts if self._key(t) not in self.cache})
        if not todo:
            return
        print(f"NER: {len(todo)} new windows on {self.workers} workers", file=sys.stderr)
        if self.workers <= 1:
            ner.load_ner_model(self.models_dir)
            results = map(_run_window, todo)
            self._store(results)
        else:
            with ProcessPoolExecutor(self.workers, initializer=_init_worker,
                                     initargs=(self.models_dir,)) as pool:
                self._store(pool.map(_run_window, todo, chunksize=4))
        if self.cache_path:
            tmp = self.cache_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.cache, fh, ensure_ascii=False)
            os.replace(tmp, self.cache_path)

    def _store(self, results) -> None:
        for text, ents, sec in results:
            self.cache[self._key(text)] = {"ents": ents, "sec": sec}

    def get(self, text: str) -> dict:
        return self.cache[self._key(text)]


def view_offsets(window: int, variant: str) -> "list[int]":
    return {"V1": [0], "V2": [0, window // 2], "V3": [0, window // 3, 2 * window // 3]}[variant]


def view_windows(text_len: int, window: int, offset: int) -> "list[tuple[int, int]]":
    """Window [start, end) list of one tiling starting at *offset*."""
    overlap = min(150, window // 3)
    stride = window - overlap
    if offset == 0 or offset >= text_len:
        starts, ends = [0], [window]
    else:
        starts, ends = [0, offset], [offset + overlap, offset + window]
    while ends[-1] < text_len:
        starts.append(starts[-1] + stride)
        ends.append(starts[-1] + window)
    return list(zip(starts, ends))


def view_texts(text: str, window: int, offsets: "list[int]") -> "list[str]":
    return [text[ws:we] for o in offsets for ws, we in view_windows(len(text), window, o)]


def scan_view(text: str, window: int, offset: int,
              runner: WindowRunner) -> "tuple[list[dict], float]":
    """One tiling of *text* starting at *offset* — ner.extract_entities() semantics.

    Returns (entities with document offsets, summed NER seconds).
    """
    wins = view_windows(len(text), window, offset)
    out, seen, seconds = [], set(), 0.0
    for i, (ws, we) in enumerate(wins):
        is_last = we >= len(text)
        res = runner.get(text[ws:we])
        seconds += res["sec"]
        for ent in res["ents"]:
            g_start, g_end = ws + ent["start"], ws + ent["end"]
            # Entities starting in the overlap belong to the next window.
            if not is_last and g_start >= wins[i + 1][0]:
                continue
            key = (g_start, g_end, ent["label"])
            if key not in seen:
                seen.add(key)
                out.append({"text": ent["text"], "label": ent["label"],
                            "start": g_start, "end": g_end})
        if is_last:
            break
    return out, seconds


def never_replace_intervals(text: str) -> "list[tuple[int, int]]":
    spans = []
    for phrase in NEVER_REPLACE:
        pat = rf"(?<![{HEB}])[{PREFIX}]?{re.escape(phrase)}(?![{HEB}])"
        spans += [m.span() for m in re.finditer(pat, text)]
    return spans


def keep_span(text: str, s: int, e: int, never: "list[tuple[int, int]]") -> bool:
    """Pass 1 guards + acronym guard + never-replace list."""
    t = text[s:e]
    if len(t.strip()) < 2 or not re.search(f"[{HEB}]", t):
        return False
    before = text[s - 1] if s > 0 else ""
    after = text[e] if e < len(text) else ""
    if before.isalpha() or after.isalpha():
        return False
    if (before and before in QUOTES) or (after and after in QUOTES):
        return False
    return not any(ps <= s and e <= pe for ps, pe in never)


def kept_entities(text: str, ents: "list[dict]") -> "list[dict]":
    never = never_replace_intervals(text)
    return [e for e in ents if keep_span(text, e["start"], e["end"], never)]


# ---------------------------------------------------------------------------
# Sweep / occurrences
# ---------------------------------------------------------------------------

_pattern_cache: "dict[str, re.Pattern]" = {}


def name_pattern(name: str) -> "re.Pattern":
    """Whole word, one optional prefix letter; group 'n' is the name itself."""
    if name not in _pattern_cache:
        _pattern_cache[name] = re.compile(
            rf"(?<!\w)(?:[{PREFIX}])?(?P<n>{re.escape(name)})(?!\w)")
    return _pattern_cache[name]


def name_spans(text: str, name: str) -> "list[tuple[int, int]]":
    return [m.span("n") for m in name_pattern(name).finditer(text)]


def covered_mask(text: str, names: "set[str]") -> bytearray:
    mask = bytearray(len(text))
    for name in names:
        for s, e in name_spans(text, name):
            mask[s:e] = b"\x01" * (e - s)
    return mask


def blank_names(text: str, names: "set[str]") -> str:
    """Replace swept names by a space — what Pass 2 sees after token scrubbing."""
    spans = sorted({sp for n in names for sp in name_spans(text, n)})
    out, pos = [], 0
    for s, e in spans:
        if s < pos:
            continue
        out.append(text[pos:s])
        out.append(" ")
        pos = e
    out.append(text[pos:])
    return "".join(out)


def context(text: str, s: int, e: int, width: int = 40) -> str:
    snippet = text[max(0, s - width):s] + "[" + text[s:e] + "]" + text[e:e + width]
    return snippet.replace("\n", " ⏎ ")


def patient_names(docs: "list[dict]") -> "set[str]":
    names = set()
    for d in docs:
        names.add(d["patient"])
        names.update(w for w in d["patient"].split() if len(w) >= 2)
    return names


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

class Evaluator:
    def __init__(self, docs: "list[dict]", windows: "list[int]", runner: WindowRunner):
        self.docs = docs
        self.windows = windows
        self.runner = runner
        self.deterministic = patient_names(docs)
        self.results: "dict[tuple, dict]" = {}

    def configs(self):
        for w in self.windows:
            for v in ("V1", "V2", "V3"):
                for rescan in (False, True):
                    yield (w, v, rescan)

    def _scan(self, text: str, window: int, variant: str) -> "tuple[list[dict], float]":
        ents, seconds = [], 0.0
        for off in view_offsets(window, variant):
            e, s = scan_view(text, window, off, self.runner)
            ents += e
            seconds += s
        return ents, seconds

    def prefetch_first_pass(self) -> None:
        """Every window of every first-pass view, in one parallel batch."""
        texts = []
        for w in self.windows:
            offsets = sorted({o for v in ("V1", "V2", "V3") for o in view_offsets(w, v)})
            for d in self.docs:
                texts += view_texts(d["text"], w, offsets)
        self.runner.prefetch(texts)

    def run_all(self) -> None:
        """Run every configuration; re-scan windows are batched per configuration."""
        self.prefetch_first_pass()
        for cfg in self.configs():
            self.results[cfg] = self._run(cfg)
            print(f"done {config_name(cfg)}", file=sys.stderr)

    def _run(self, cfg) -> dict:
        """Return found names, raw kept spans (for harvest), runtime and re-scan finds."""
        window, variant, rescan = cfg
        spans = []  # (doc_index, start, end, label, text, source)
        seconds = 0.0
        for i, d in enumerate(self.docs):
            ents, sec = self._scan(d["text"], window, variant)
            seconds += sec
            for e in kept_entities(d["text"], ents):
                spans.append((i, e["start"], e["end"], e["label"], e["text"], "scan"))
        found = {s[4] for s in spans} | self.deterministic

        rescan_new: "dict[str, set[str]]" = defaultdict(set)  # file -> new names
        if rescan:
            blanked_docs = [blank_names(d["text"], found) for d in self.docs]
            self.runner.prefetch([t for b in blanked_docs
                                  for t in view_texts(b, window, view_offsets(window, variant))])
            for i, d in enumerate(self.docs):
                blanked = blanked_docs[i]
                ents, sec = self._scan(blanked, window, variant)
                seconds += sec
                for e in kept_entities(blanked, ents):
                    if e["text"] not in found:
                        rescan_new[d["file"]].add(e["text"])
                        spans.append((i, e["start"], e["end"], e["label"], e["text"],
                                      "rescan:" + context(blanked, e["start"], e["end"])))
            for names in rescan_new.values():
                found |= names
        return {"found": found, "spans": spans, "seconds": seconds,
                "rescan_new": rescan_new}


class ProductionEvaluator(Evaluator):
    """The app's own scan + guards + N5 + re-scan (one configuration)."""

    CFG = ("production",)

    def configs(self):
        yield self.CFG

    def _extract(self, text: str) -> "list[dict]":
        ents = ner.extract_entities(text)
        return kept_entity_spans(text, ents)

    def run_all(self) -> None:
        w = ner._WINDOW_CHARS
        offsets = list(ner._VIEW_OFFSETS)
        assert ner._OVERLAP_CHARS == min(150, w // 3), "eval tiling != production tiling"
        self.runner.prefetch([t for d in self.docs for t in view_texts(d["text"], w, offsets)])
        orig = ner._extract_entities_window
        ner._extract_entities_window = lambda t: self.runner.get(t)["ents"]
        ner._session = ner._session or object()
        try:
            spans, found_ner = [], set()
            for i, d in enumerate(self.docs):
                for e in self._extract(d["text"]):
                    spans.append((i, e["start"], e["end"], e["label"], e["text"], "scan"))
                    found_ner.add(e["text"])
            own = {d["patient"]: patient_names([d]) for d in self.docs}
            found_by_doc = [found_ner | own[d["patient"]] for d in self.docs]

            blanked = [blank_names(d["text"], found_by_doc[i]) for i, d in enumerate(self.docs)]
            self.runner.prefetch([t for b in blanked for t in view_texts(b, w, offsets)])
            rescan_new: "dict[str, set[str]]" = defaultdict(set)
            for i, d in enumerate(self.docs):
                for e in self._extract(blanked[i]):
                    if e["text"] not in found_by_doc[i]:
                        rescan_new[d["file"]].add(e["text"])
                        spans.append((i, e["start"], e["end"], e["label"], e["text"],
                                      "rescan:" + context(blanked[i], e["start"], e["end"])))
            new = set().union(*rescan_new.values()) if rescan_new else set()
            found_by_doc = [f | new for f in found_by_doc]
            seconds = sum(self.runner.get(t)["sec"] for d in self.docs
                          for t in view_texts(d["text"], w, offsets))
        finally:
            ner._extract_entities_window = orig
        self.results[self.CFG] = {
            "found": set().union(*found_by_doc), "found_by_doc": found_by_doc,
            "spans": spans, "seconds": seconds, "rescan_new": rescan_new,
        }


def config_name(cfg) -> str:
    if cfg == ProductionEvaluator.CFG:
        return "production"
    w, v, r = cfg
    name = f"W{w} {v}{' +rescan' if r else ''}"
    return name + " (today)" if cfg == TODAY else name


def harvest(ev: Evaluator, out_path: str) -> None:
    cands: "dict[str, dict]" = {}
    for cfg in ev.configs():
        res = ev.results[cfg]
        for i, s, e, label, text, source in res["spans"]:
            c = cands.setdefault(text, {"span": text, "labels": set(), "ner_hits": set(),
                                        "configs": set(), "context": None})
            c["labels"].add(label)
            c["ner_hits"].add((i, s, e) if source == "scan" else (i, s, e, "r"))
            c["configs"].add(config_name(cfg))
            if c["context"] is None:
                c["context"] = (context(ev.docs[i]["text"], s, e) if source == "scan"
                                else source[len("rescan:"):])

    rows = []
    for c in cands.values():
        files = sorted({d["file"] for d in ev.docs if name_spans(d["text"], c["span"])})
        occ = sum(len(name_spans(d["text"], c["span"])) for d in ev.docs)
        rows.append({
            "span": c["span"], "labels": sorted(c["labels"]), "ner_hits": len(c["ner_hits"]),
            "occurrences": occ, "files": files, "n_configs": len(c["configs"]),
            "context": c["context"],
        })
    rows.sort(key=lambda r: (-r["occurrences"], r["span"]))
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump({"patient_names": sorted(ev.deterministic), "candidates": rows},
                  fh, ensure_ascii=False, indent=2)
    print(f"{len(rows)} candidates -> {out_path}")


def parse_gold_names(entries) -> "dict[str, list[str] | None]":
    """name -> context phrases (None = every whole-word occurrence is a name).

    An entry is a string, or {"name": "לב", "context": ["גב' לב", ...]} for an
    ambiguous string that is a name only inside those phrases.
    """
    out = {}
    for e in entries:
        if isinstance(e, str):
            out[e] = None
        else:
            out[e["name"]] = list(e["context"])
    return out


def gold_name_spans(text: str, name: str, contexts: "list[str] | None") -> "list[tuple[int, int]]":
    """Occurrences of *name* that count as a name in *text*."""
    if contexts is None:
        return name_spans(text, name)
    spans = []
    for ctx in contexts:
        inner = name_pattern(name).search(ctx)
        if inner is None:
            raise ValueError(f"gold context {ctx!r} does not contain {name!r}")
        for m in re.finditer(rf"(?<!\w){re.escape(ctx)}(?!\w)", text):
            spans.append((m.start() + inner.start("n"), m.start() + inner.end("n")))
    return spans


def gold_occurrences(docs, gold_names: "dict[str, list[str] | None]"):
    """Merged gold intervals per document: [(doc_index, start, end)]."""
    occ = []
    for i, d in enumerate(docs):
        spans = sorted(sp for n, ctx in gold_names.items()
                       for sp in gold_name_spans(d["text"], n, ctx))
        merged = []
        for s, e in spans:
            if merged and s <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], e)
            else:
                merged.append([s, e])
        occ += [(i, s, e) for s, e in merged]
    return occ


def evaluate(ev: Evaluator, gold_path: str) -> None:
    with open(gold_path, encoding="utf-8") as fh:
        gold = json.load(fh)
    names = parse_gold_names(gold["names"])
    not_names = set(gold["not_names"])
    unsure = set(gold.get("unsure", []))
    # "folded": prefixed form -> base name; the base entry already covers it.
    labelled = set(names) | not_names | unsure | set(gold.get("folded", {}))
    occ = gold_occurrences(ev.docs, names)

    for n, ctx in names.items():
        for c in ctx or []:
            if not any(re.search(rf"(?<!\w){re.escape(c)}(?!\w)", d["text"]) for d in ev.docs):
                print(f"WARNING: gold context {c!r} not found in corpus", file=sys.stderr)

    # Swept occurrences of a contextual name outside its contexts are noise,
    # unless they lie inside an "unsure" phrase (e.g. a method name).
    def _outside(text: str, n: str, ctx: "list[str]") -> int:
        neutral = [sp for u in unsure for sp in name_spans(text, u)]
        spans = set(name_spans(text, n)) - set(gold_name_spans(text, n, ctx))
        return sum(1 for s, e in spans if not any(us <= s and e <= ue for us, ue in neutral))

    outside = {
        n: sum(_outside(d["text"], n, ctx) for d in ev.docs)
        for n, ctx in names.items() if ctx is not None
    }
    n_docs = len(ev.docs)

    rows, misses_by_cfg = [], {}
    for cfg in ev.configs():
        res = ev.results[cfg]
        found = res["found"]
        by_doc = res.get("found_by_doc") or [found] * len(ev.docs)
        masks = [covered_mask(d["text"], by_doc[i]) for i, d in enumerate(ev.docs)]
        missed = [(i, s, e) for i, s, e in occ if not all(masks[i][s:e])]
        miss_set = set(missed)

        # A gold name counts as found when every one of its occurrences is replaced.
        names_ok = sum(
            1 for n, ctx in names.items()
            if all(all(masks[i][s:e]) for i, d in enumerate(ev.docs)
                   for s, e in gold_name_spans(d["text"], n, ctx))
        )
        noise = sorted(found & not_names)
        noise_occ = sum(len(name_spans(d["text"], n)) for i, d in enumerate(ev.docs)
                        for n in noise if n in by_doc[i])
        ctx_noise = [n for n in outside if n in found and outside[n]]
        noise += [f"{n} (outside context)" for n in ctx_noise]
        noise_occ += sum(outside[n] for n in ctx_noise)
        unlabelled = sorted(found - labelled - ev.deterministic)
        rows.append({
            "cfg": config_name(cfg),
            "occ": f"{len(occ) - len(miss_set)}/{len(occ)}",
            "occ_pct": 100.0 * (len(occ) - len(miss_set)) / max(1, len(occ)),
            "names": f"{names_ok}/{len(names)}",
            "noise": len(noise), "noise_occ": noise_occ, "noise_list": noise,
            "rescan_docs": len(res["rescan_new"]) if cfg[-1] else "-",
            "sec_doc": res["seconds"] / n_docs,
            "unlabelled": unlabelled,
        })
        misses_by_cfg[config_name(cfg)] = [
            (ev.docs[i]["file"], ev.docs[i]["text"][s:e], context(ev.docs[i]["text"], s, e))
            for i, s, e in missed
        ]

    print("| Configuration | Occurrence recall | % | Distinct names | Noise (distinct) "
          "| Noise (occ.) | Re-scan docs w/ new names | Sec / doc |")
    print("|---|---|---|---|---|---|---|---|")
    for r in rows:
        print(f"| {r['cfg']} | {r['occ']} | {r['occ_pct']:.1f} | {r['names']} | {r['noise']} "
              f"| {r['noise_occ']} | {r['rescan_docs']} | {r['sec_doc']:.2f} |")

    print("\n## Missed occurrences\n")
    for cfg_name, misses in misses_by_cfg.items():
        print(f"### {cfg_name} — {len(misses)} missed")
        for f, t, ctx in misses:
            print(f"- `{f}` — {t} — {ctx}")
        print()

    print("## Noise spans per configuration\n")
    for r in rows:
        shown = [x.replace("\n", " ⏎ ") for x in r["noise_list"]]
        print(f"- {r['cfg']}: {', '.join(shown) or '—'}")
    print()

    print("## Found spans not in the gold list (label these)\n")
    for r in rows:
        if r["unlabelled"]:
            print(f"- {r['cfg']}: {', '.join(r['unlabelled'])}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True, help="patients root (one folder per patient)")
    ap.add_argument("--models-dir", required=True, help="directory containing heBERT_NER_onnx/")
    ap.add_argument("--window", type=int, action="append", help="window size (repeatable)")
    ap.add_argument("--harvest", help="write candidate spans to this JSON file")
    ap.add_argument("--gold", help="gold JSON file — print metrics per configuration")
    ap.add_argument("--workers", type=int, default=8, help="parallel NER processes (default 8)")
    ap.add_argument("--cache", help="JSON file memoising NER output per window text")
    ap.add_argument("--production", action="store_true",
                    help="measure the app's own scan/guards/N5/re-scan (one row)")
    args = ap.parse_args()
    if not args.harvest and not args.gold:
        ap.error("give --harvest and/or --gold")

    docs = load_corpus(args.root)
    print(f"{len(docs)} documents, {sum(len(d['text']) for d in docs)} chars", file=sys.stderr)
    runner = WindowRunner(args.models_dir, args.workers, args.cache)
    if args.production:
        ev = ProductionEvaluator(docs, [ner._WINDOW_CHARS], runner)
    else:
        ev = Evaluator(docs, args.window or [800, 400, 300], runner)
    ev.run_all()
    if args.harvest:
        harvest(ev, args.harvest)
    if args.gold:
        evaluate(ev, args.gold)
    return 0


if __name__ == "__main__":
    sys.exit(main())
