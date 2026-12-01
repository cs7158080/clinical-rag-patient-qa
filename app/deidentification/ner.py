"""
ner.py — Hebrew NER singleton using ONNX runtime.

Intentionally does NOT import torch.  The model (avichr/heBERT_NER) must be
converted to ONNX format (`python -m app.setup ner`) before this module can be used.

Public API
----------
load_ner_model(models_dir)   — load tokenizer + ONNX session (call once at startup)
is_model_loaded()            — True after a successful load_ner_model() call
extract_entities(text)       — run NER, return list of entity dicts
"""

import json
import logging
import os

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Module-level singletons
# ---------------------------------------------------------------------------

_session = None       # onnxruntime.InferenceSession
_tokenizer = None     # transformers.AutoTokenizer
_label_map = None     # dict[int, str]  e.g. {0: "O", 1: "B-PER", ...}

# Label map of avichr/heBERT_NER, identical to "id2label" in its config.json.
# Used as a fallback only when config.json is missing altogether.
_DEFAULT_LABEL_MAP: "dict[int, str]" = {
    0: "B_TIME",
    1: "B_PERS",
    2: "B_MONEY",
    3: "B_ORG",
    4: "B_PERCENT",
    5: "O",
    6: "B_LOC",
    7: "B_DATE",
}


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------

def load_ner_model(models_dir: str) -> None:
    """Load the heBERT_NER ONNX model.

    Expects the directory structure produced by `python -m app.setup ner`::

        <models_dir>/
        └── heBERT_NER_onnx/
            ├── model.onnx
            ├── config.json          (must contain "id2label")
            ├── tokenizer_config.json
            ├── vocab.txt
            └── ...

    Raises FileNotFoundError with an actionable message if the directory or
    model file is missing (i.e. the models folder was not copied / built yet).
    Raises ValueError if config.json exists but has no labels: without them
    every token would be labelled "O" and no entity would ever be found.

    This function is safe to call multiple times — subsequent calls are no-ops.
    """
    global _session, _tokenizer, _label_map

    if _session is not None:
        return  # already loaded

    onnx_path = os.path.join(models_dir, "heBERT_NER_onnx")

    if not os.path.isdir(onnx_path):
        raise FileNotFoundError(
            f"NER model directory not found: {onnx_path}\n"
            "Copy the 'models' folder from the release ZIP into the project folder.\n"
            "Developers: run `uv sync --extra setup` and then `uv run python -m app.setup ner`."
        )

    model_file = os.path.join(onnx_path, "model.onnx")
    if not os.path.isfile(model_file):
        raise FileNotFoundError(
            f"ONNX model file not found: {model_file}\n"
            "Copy the 'models' folder from the release ZIP into the project folder.\n"
            "Developers: run `uv sync --extra setup` and then `uv run python -m app.setup ner`."
        )

    # Load label map from config.json. This runs before _session is assigned so
    # a bad config can never leave is_model_loaded() True without usable labels.
    config_file = os.path.join(onnx_path, "config.json")
    if os.path.isfile(config_file):
        with open(config_file, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        raw_id2label = cfg.get("id2label")
        if not raw_id2label:
            raise ValueError(
                f"config.json has no 'id2label' labels: {config_file}\n"
                "Copy the 'models' folder from the release ZIP into the project folder.\n"
                "Developers: run `uv sync --extra setup` and then `uv run python -m app.setup ner`."
            )
        # config.json stores keys as strings; convert to int
        _label_map = {int(k): v for k, v in raw_id2label.items()}
    else:
        logger.warning(
            "config.json not found in %s — using default heBERT_NER label map.",
            onnx_path,
        )
        _label_map = dict(_DEFAULT_LABEL_MAP)

    # Load tokenizer (transformers — CPU only, no torch required for tokenisation)
    from transformers import AutoTokenizer  # noqa: PLC0415
    _tokenizer = AutoTokenizer.from_pretrained(onnx_path)

    # Load ONNX inference session.
    # Pin to single-threaded, sequential execution so inference is deterministic:
    # multi-threaded float reductions vary summation order between runs, which can
    # flip argmax on borderline tokens and make NER output non-reproducible — an
    # intermittent phantom entity (or, worse, an intermittent miss in Pass 1).
    import onnxruntime as ort  # noqa: PLC0415
    _so = ort.SessionOptions()
    _so.intra_op_num_threads = 1
    _so.inter_op_num_threads = 1
    _so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    _session = ort.InferenceSession(model_file, sess_options=_so)

    logger.info("NER model loaded from %s", onnx_path)


def is_model_loaded() -> bool:
    """Return True if the NER model has been successfully loaded."""
    return _session is not None


# ---------------------------------------------------------------------------
# Inference
# ---------------------------------------------------------------------------

# Sliding-window scan parameters (N1, measured by scripts/eval_ner.py on the
# real-data gold list: W400 + 3 views + re-scan = 343/344 name occurrences,
# W800 + 1 view = 302/344). The model finds more names in short windows, and
# a name close to a window edge is often missed, so the text is tiled three
# times, each tiling shifted by a third of the window, and the results are
# united. Module constants on purpose (23a-1), not config keys. The overlap
# must exceed the longest expected entity and stay below the window.
_WINDOW_CHARS = 400
_OVERLAP_CHARS = min(150, _WINDOW_CHARS // 3)
_VIEW_OFFSETS = (0, _WINDOW_CHARS // 3, 2 * _WINDOW_CHARS // 3)


def extract_entities(text: str) -> "list[dict]":
    """Run Hebrew NER on *text* and return a list of entity dicts.

    The text is scanned in overlapping windows of _WINDOW_CHARS (so the
    model's 512-token limit never drops the tail of a document), once per
    view in _VIEW_OFFSETS; entities of all views are united. Spans from
    different views may overlap — callers resolve that with
    patterns.kept_entity_spans. Entity offsets are relative to the full *text*.

    Each dict has the keys::

        {
            "text":  str,          # the original entity text
            "label": str,          # "PER" | "ORG"
            "start": int,          # character offset in *text*
            "end":   int,          # character offset (exclusive)
        }

    Raises RuntimeError if the model has not been loaded.
    """
    if not is_model_loaded():
        raise RuntimeError(
            "NER model is not loaded. Call load_ner_model(models_dir) first."
        )

    memo: "dict[str, list[dict]]" = {}   # identical windows across views run once
    entities: "list[dict]" = []
    seen: "set[tuple[int, int, str]]" = set()
    for offset in _VIEW_OFFSETS:
        for ent in _scan_view(text, offset, memo):
            key = (ent["start"], ent["end"], ent["label"])
            if key not in seen:
                seen.add(key)
                entities.append(ent)
    entities.sort(key=lambda e: (e["start"], e["end"]))
    return entities


def _view_windows(text_len: int, offset: int) -> "list[tuple[int, int]]":
    """[start, end) windows of one tiling. View 0 starts at 0; a view at
    *offset* starts with the short window [0, offset + overlap), then tiles
    from *offset* with the usual stride."""
    stride = _WINDOW_CHARS - _OVERLAP_CHARS
    if offset == 0 or offset >= text_len:
        starts, ends = [0], [_WINDOW_CHARS]
    else:
        starts, ends = [0, offset], [offset + _OVERLAP_CHARS, offset + _WINDOW_CHARS]
    while ends[-1] < text_len:
        starts.append(starts[-1] + stride)
        ends.append(starts[-1] + _WINDOW_CHARS)
    return list(zip(starts, ends))


def _scan_view(
    text: str, offset: int, memo: "dict[str, list[dict]] | None" = None
) -> "list[dict]":
    """Entities of one tiling, in full-text offsets.

    An entity starting inside the overlap with the next window belongs to
    that next window, which sees it in full (overlap > any entity length).
    """
    memo = {} if memo is None else memo
    windows = _view_windows(len(text), offset)
    out: "list[dict]" = []
    for i, (ws, we) in enumerate(windows):
        is_last = we >= len(text)
        window_text = text[ws:we]
        if window_text not in memo:
            memo[window_text] = _extract_entities_window(window_text)
        for ent in memo[window_text]:
            g_start = ws + ent["start"]
            if not is_last and g_start >= windows[i + 1][0]:
                continue
            out.append({"text": ent["text"], "label": ent["label"],
                        "start": g_start, "end": ws + ent["end"]})
        if is_last:
            break
    return out


def _extract_entities_window(text: str) -> "list[dict]":
    """Run the ONNX model on a single window (must fit in 512 tokens).

    Implementation notes
    --------------------
    * Tokenisation uses return_offsets_mapping=True and return_tensors="np" so
      no torch tensors are created anywhere in this path.
    * truncation=True/max_length=512 remain as a safety net only — callers
      size windows to stay under the limit.
    * The ONNX session returns logits; argmax gives token-level label ids.
    * BIO tagging is resolved to word-level spans: B-X starts a new entity of
      type X; I-X extends the current entity; any other tag closes the current
      entity.
    * Subword tokens (those whose offset_mapping start == previous token end
      and that are not the first token of a word) are merged into the same span.
    * [CLS] and [SEP] tokens (offset (0,0)) are skipped.
    """
    import numpy as np  # noqa: PLC0415 — available via onnxruntime dependency

    # Tokenise — use numpy tensors to avoid torch entirely
    inputs = _tokenizer(
        text,
        return_offsets_mapping=True,
        return_tensors="np",
        truncation=True,
        max_length=512,
    )

    offset_mapping = inputs.pop("offset_mapping")[0]  # shape (seq_len, 2)

    # Run ONNX inference — only input_ids and attention_mask are needed
    feed = {
        "input_ids": inputs["input_ids"],
        "attention_mask": inputs["attention_mask"],
    }
    # Some models also require token_type_ids
    if "token_type_ids" in [inp.name for inp in _session.get_inputs()]:
        feed["token_type_ids"] = inputs.get(
            "token_type_ids",
            np.zeros_like(inputs["input_ids"]),
        )

    outputs = _session.run(None, feed)
    logits = outputs[0][0]          # shape (seq_len, num_labels)
    label_ids = np.argmax(logits, axis=-1)  # shape (seq_len,)

    # Resolve token-level labels → entity spans
    entities: list[dict] = []
    current_entity: "dict | None" = None

    for idx, label_id in enumerate(label_ids):
        char_start, char_end = int(offset_mapping[idx][0]), int(offset_mapping[idx][1])

        # Skip special tokens ([CLS], [SEP], padding) which have offset (0, 0)
        if char_start == 0 and char_end == 0:
            if current_entity is not None:
                entities.append(current_entity)
                current_entity = None
            continue

        label_str: str = _label_map.get(int(label_id), "O")
        # Normalize label scheme: this model emits B_PERS / B_ORG (underscore,
        # no I_ tags); canonical form used below is B-PER / I-PER.
        label_str = label_str.replace("_", "-")
        if label_str.startswith("B-PERS") or label_str.startswith("I-PERS"):
            label_str = label_str[:2] + "PER"

        if label_str.startswith("B-"):
            entity_type = label_str[2:]  # strip "B-"
            # Flat B_-only scheme: merge consecutive same-type tokens
            # separated only by whitespace into a single span.
            if (
                current_entity is not None
                and current_entity["label"] == entity_type
                and text[current_entity["end"]:char_start].strip() == ""
            ):
                current_entity["text"] = text[current_entity["start"]:char_end]
                current_entity["end"] = char_end
            else:
                if current_entity is not None:
                    entities.append(current_entity)
                current_entity = {
                    "text": text[char_start:char_end],
                    "label": entity_type,
                    "start": char_start,
                    "end": char_end,
                }

        elif label_str.startswith("I-"):
            entity_type = label_str[2:]
            if current_entity is not None and current_entity["label"] == entity_type:
                # Extend current entity (handles subword tokens and multi-token spans)
                current_entity["text"] = text[current_entity["start"]:char_end]
                current_entity["end"] = char_end
            else:
                # Orphan I- tag — treat as new entity
                if current_entity is not None:
                    entities.append(current_entity)
                current_entity = {
                    "text": text[char_start:char_end],
                    "label": entity_type,
                    "start": char_start,
                    "end": char_end,
                }

        else:
            # "O" or unknown — close any open entity
            if current_entity is not None:
                entities.append(current_entity)
                current_entity = None

    # Flush final entity
    if current_entity is not None:
        entities.append(current_entity)

    # Filter to only the entity types relevant to the de-id pipeline
    # (PER → person names; ORG → educational/other institutions)
    relevant = {"PER", "ORG"}
    return [e for e in entities if e["label"] in relevant]
