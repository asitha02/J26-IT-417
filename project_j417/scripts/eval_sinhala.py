"""
Compare English -> Sinhala translators on YOUR human-made test set.

Put in project_j417/scripts/ (or run it anywhere, e.g. Google Colab: it does not import the app) and run:

  py -m pip install sacrebleu transformers sentencepiece torch google-genai python-dotenv
  py -m scripts.eval_sinhala --test data/mt/test_refs.csv --systems nllb-600m,gemini

test_refs.csv (CSV UTF-8): columns  english, reference_si   (reference_si = a fluent speaker's own translation)

Systems (comma separated, in --systems):
  nllb-600m      facebook/nllb-200-distilled-600M   (what the app uses today)
  nllb-1.3b      facebook/nllb-200-distilled-1.3B   (needs ~6 GB RAM, or a GPU)
  nllb-3.3b      facebook/nllb-200-3.3B             (needs a GPU, e.g. Colab T4 in fp16)
  gemini         Gemini translating directly         (LLM_API_KEY, LLM_MODEL in .env or the environment)
  nllb-1.3b+gemini   NLLB draft, then Gemini corrects grammar/terms without changing the meaning
                     (any nllb-*+gemini works; the NLLB draft is reused from the cache)
  google         Google Cloud Translation API v2     (GOOGLE_TRANSLATE_API_KEY; optional reference point)

Results are cached in <outdir>/cache/<system>.json, so a re-run does not translate again. You can run the big
NLLB models on Colab, copy their cache files into data/mt/cache/, and score everything together on your PC.

Writes (to --outdir, default data/mt):
  results.csv        one row per system: chrF++, mean sentence chrF++, empty outputs, seconds per sentence
  eval_outputs.csv   every output side by side with the reference
  rating_sheet.csv   BLIND sheet for human raters (top systems in random order per row)
  rating_key.csv     which system was Option 1, 2, 3 (keep this away from the raters)
"""
import argparse
import csv
import hashlib
import html
import json
import os
import random
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TEST = PROJECT_ROOT / "data" / "mt" / "test_refs.csv"
DEFAULT_OUTDIR = PROJECT_ROOT / "data" / "mt"
DEFAULT_GLOSSARY = PROJECT_ROOT / "data" / "mt" / "glossary.csv"

NLLB_IDS = {
    "nllb-600m": "facebook/nllb-200-distilled-600M",
    "nllb-1.3b": "facebook/nllb-200-distilled-1.3B",
    "nllb-3.3b": "facebook/nllb-200-3.3B",
}
ALIASES = {"nllb": "nllb-600m"}
VALID_SYSTEMS = set(NLLB_IDS) | {"gemini", "google"}


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s).strip()


# ------------------------------------------------------------------ data
def read_refs(path):
    path = Path(path)
    if not path.exists():
        sys.exit(f"Test reference CSV not found: {path}\n"
                 "Create it with columns: english, reference_si")
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames or not {"english", "reference_si"} <= set(reader.fieldnames):
            sys.exit("Test reference CSV must contain columns: english, reference_si")
        rows = list(reader)
    out = [(nfc(r["english"]), nfc(r["reference_si"])) for r in rows
           if r.get("english", "").strip() and r.get("reference_si", "").strip()]
    if not out:
        sys.exit("Test reference CSV has no usable english/reference_si rows.")
    if len(out) < 20:
        print(f"WARNING: only {len(out)} usable rows. Use at least 60 for a result you can trust.")
    return out


def load_glossary(path):
    if not path:
        return []
    path = Path(path)
    if not path.exists():
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames or not {"en", "si"} <= set(reader.fieldnames):
            sys.exit("Glossary CSV must contain columns: en, si")
        return [(r["en"].strip(), r["si"].strip()) for r in reader if r.get("en") and r.get("si")]


def glossary_text(glossary):
    return "\n".join(f"- {en} = {si}" for en, si in glossary) or "(none)"


def sha(*parts: bytes) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p)
    return h.hexdigest()[:16]


# ------------------------------------------------------------------ systems
def run_nllb(model_id, sents, beams=4):
    import gc
    import torch
    from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

    cuda = torch.cuda.is_available()
    tok = AutoTokenizer.from_pretrained(model_id, src_lang="eng_Latn")
    model = AutoModelForSeq2SeqLM.from_pretrained(model_id, torch_dtype=torch.float16 if cuda else torch.float32)
    dev = "cuda" if cuda else "cpu"
    model.to(dev).eval()
    tgt = tok.convert_tokens_to_ids("sin_Sinh")
    bs = 8 if cuda else 4
    order = sorted(range(len(sents)), key=lambda i: len(sents[i]))
    out = [""] * len(sents)
    for s in range(0, len(order), bs):
        idx = order[s:s + bs]
        enc = tok([sents[i] for i in idx], return_tensors="pt", padding=True, truncation=True,
                  max_length=200).to(dev)
        with torch.no_grad():
            gen = model.generate(**enc, forced_bos_token_id=tgt, num_beams=beams, max_new_tokens=256)
        for i, t in zip(idx, tok.batch_decode(gen, skip_special_tokens=True)):
            out[i] = nfc(t)
        print(f"  {model_id}: {min(s + bs, len(order))}/{len(order)}")
    del model
    gc.collect()
    if cuda:
        torch.cuda.empty_cache()
    return out


def _gemini():
    from dotenv import load_dotenv
    from google import genai
    from google.genai import types

    load_dotenv()
    key = os.getenv("LLM_API_KEY")
    if not key:
        sys.exit("LLM_API_KEY is missing (put it in .env or set it in the environment).")
    cfg = types.GenerateContentConfig(response_mime_type="application/json", temperature=0.0)
    return genai.Client(api_key=key), os.getenv("LLM_MODEL", "gemini-3.5-flash-lite"), cfg


def _ask_json_list(client, model, cfg, prompt, n):
    for attempt in range(5):
        try:
            arr = json.loads(client.models.generate_content(model=model, contents=prompt, config=cfg).text)
            if isinstance(arr, list) and len(arr) == n:
                return [nfc(str(x)) for x in arr]
            raise ValueError("length mismatch")
        except Exception as e:                     # rate limit, bad JSON, ...
            wait = 5 * (attempt + 1)
            print(f"  gemini retry in {wait}s ({type(e).__name__})")
            time.sleep(wait)
    return None


def run_gemini(sents, glossary, batch=10):
    client, model, cfg = _gemini()
    out, failed = [], 0
    for i in range(0, len(sents), batch):
        chunk = sents[i:i + batch]
        prompt = ("Translate each English sentence into natural, clear written Sinhala for university students.\n"
                  "Keep the meaning exact, keep tense and negation, keep numbers and names unchanged.\n"
                  "Use these glossary terms exactly when they appear:\n" + glossary_text(glossary) + "\n"
                  "Return ONLY a JSON array of strings, same length and order.\n\n"
                  + json.dumps(chunk, ensure_ascii=False))
        res = _ask_json_list(client, model, cfg, prompt, len(chunk))
        if res is None:
            failed += len(chunk)
            res = [""] * len(chunk)
        out += res
        time.sleep(2)
    if failed:
        print(f"  WARNING: gemini failed on {failed} sentences (left empty).")
    return out


def run_postedit(sents, drafts, glossary, batch=10):
    client, model, cfg = _gemini()
    out, failed = [], 0
    for i in range(0, len(sents), batch):
        items = [{"en": s, "draft": d} for s, d in zip(sents[i:i + batch], drafts[i:i + batch])]
        prompt = ("You are a Sinhala editor. For each item, correct the Sinhala DRAFT, which is a machine "
                  "translation of the English sentence.\n"
                  "Fix grammar, fluency and terminology. Do NOT add or remove information, keep tense, negation, "
                  "numbers and names. If the draft is already correct, return it unchanged.\n"
                  "Use these glossary terms exactly when they appear:\n" + glossary_text(glossary) + "\n"
                  "Return ONLY a JSON array of corrected Sinhala strings, same length and order.\n\n"
                  + json.dumps(items, ensure_ascii=False))
        res = _ask_json_list(client, model, cfg, prompt, len(items))
        if res is None:
            failed += len(items)
            res = [d for d in drafts[i:i + batch]]        # fall back to the draft, and say so
        out += res
        time.sleep(2)
    if failed:
        print(f"  WARNING: post-editing failed on {failed} sentences (draft kept as is).")
    return out


def run_google(sents, batch=50):
    key = os.getenv("GOOGLE_TRANSLATE_API_KEY")
    if not key:
        sys.exit("GOOGLE_TRANSLATE_API_KEY is missing. Skip the 'google' system or create a key for the "
                 "Cloud Translation API.")
    out = []
    for i in range(0, len(sents), batch):
        data = urllib.parse.urlencode([("q", s) for s in sents[i:i + batch]] +
                                      [("source", "en"), ("target", "si"), ("format", "text"), ("key", key)])
        req = urllib.request.Request("https://translation.googleapis.com/language/translate/v2",
                                     data=data.encode("utf-8"))
        with urllib.request.urlopen(req, timeout=60) as r:
            res = json.loads(r.read().decode("utf-8"))
        out += [nfc(html.unescape(t["translatedText"])) for t in res["data"]["translations"]]
    return out


# ------------------------------------------------------------------ cache + dispatch
def cache_key(name, test_hash, glossary_hash):
    uses_gemini = "gemini" in name
    return sha(name.encode(), test_hash.encode(), (glossary_hash if uses_gemini else "").encode())


def compute(name, src, glossary, cache_dir, test_hash, glossary_hash):
    """Returns (outputs, seconds_total). Uses the cache when the test file (and glossary) are unchanged."""
    name = ALIASES.get(name, name)
    path = cache_dir / f"{name.replace('+', '_plus_')}.json"
    key = cache_key(name, test_hash, glossary_hash)
    if path.exists():
        try:
            c = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as e:
            print(f"[{name}] ignoring invalid cache {path.name}: {type(e).__name__}")
        else:
            if c.get("key") == key and len(c.get("outputs", [])) == len(src):
                print(f"[{name}] using cached outputs")
                return c["outputs"], c.get("seconds", 0.0)

    print(f"[{name}] translating {len(src)} sentences ...")
    t0 = time.time()
    base_secs = 0.0
    if "+" in name:
        base, editor = name.split("+", 1)
        if editor != "gemini":
            sys.exit(f"Unknown post-editor in {name!r}. Only '+gemini' is supported.")
        drafts, base_secs = compute(base, src, glossary, cache_dir, test_hash, glossary_hash)
        outputs = run_postedit(src, drafts, glossary)
    elif name in NLLB_IDS:
        outputs = run_nllb(NLLB_IDS[name], src)
    elif name == "gemini":
        outputs = run_gemini(src, glossary)
    elif name == "google":
        outputs = run_google(src)
    else:
        sys.exit(f"Unknown system {name!r}. Choose from: {', '.join(list(NLLB_IDS) + ['gemini', 'google', 'nllb-1.3b+gemini'])}")
    secs = base_secs + (time.time() - t0)
    cache_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"key": key, "seconds": secs, "outputs": outputs}, ensure_ascii=False),
                    encoding="utf-8")
    return outputs, secs


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--test", default=str(DEFAULT_TEST))
    ap.add_argument("--outdir", default=str(DEFAULT_OUTDIR))
    ap.add_argument("--systems", default="nllb-600m,gemini")
    ap.add_argument("--glossary", default=str(DEFAULT_GLOSSARY), help="optional CSV with columns en,si")
    ap.add_argument("--rate-top", type=int, default=3, help="how many top systems go into the blind rating sheet")
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()

    systems = []
    for value in (s.strip() for s in a.systems.split(",")):
        name = ALIASES.get(value, value)
        if name and name not in systems:
            systems.append(name)
    if not systems:
        ap.error("--systems must contain at least one system")
    invalid = [name for name in systems
               if name not in VALID_SYSTEMS
               and not ("+" in name
                        and name.split("+", 1)[0] in NLLB_IDS
                        and name.split("+", 1)[1] == "gemini")]
    if invalid:
        ap.error(f"Unknown system {invalid[0]!r}. Choose from: "
                 f"{', '.join(list(NLLB_IDS) + ['gemini', 'google', 'nllb-1.3b+gemini'])}")

    from sacrebleu.metrics import CHRF
    chrf = CHRF(word_order=2)                      # chrF++

    pairs = read_refs(a.test)
    src = [p[0] for p in pairs]
    ref = [p[1] for p in pairs]
    glossary = load_glossary(a.glossary)
    test_hash = sha(Path(a.test).read_bytes())
    glossary_hash = sha(Path(a.glossary).read_bytes()) if glossary else "none"
    out = Path(a.outdir)
    cache_dir = out / "cache"
    out.mkdir(parents=True, exist_ok=True)

    outputs, seconds = {}, {}
    for name in systems:
        outputs[name], seconds[name] = compute(name, src, glossary, cache_dir, test_hash, glossary_hash)

    rows = []
    for name in systems:
        hyp = outputs[name]
        sent = [chrf.sentence_score(h, [r]).score for h, r in zip(hyp, ref)]
        rows.append({"system": name,
                     "chrF++": round(chrf.corpus_score(hyp, [ref]).score, 2),
                     "mean_sentence_chrF++": round(sum(sent) / len(sent), 2),
                     "empty_outputs": sum(1 for h in hyp if not h.strip()),
                     "sec_per_sentence": round(seconds[name] / len(src), 2)})
    rows.sort(key=lambda r: -r["chrF++"])

    print("\n=== Results against the human reference (chrF++: higher is better, max 100) ===")
    print(f"{'system':22s}{'chrF++':>8s}{'mean sent.':>12s}{'empty':>7s}{'sec/sent':>10s}")
    for r in rows:
        print(f"{r['system']:22s}{r['chrF++']:8.2f}{r['mean_sentence_chrF++']:12.2f}"
              f"{r['empty_outputs']:7d}{r['sec_per_sentence']:10.2f}")
    print("\nchrF++ measures overlap with ONE human translation. A good translation worded differently scores "
          "lower, so confirm with the blind human ratings before choosing.")

    best = rows[0]["system"]
    worst = sorted(range(len(src)), key=lambda i: chrf.sentence_score(outputs[best][i], [ref[i]]).score)[:5]
    print(f"\n=== 5 weakest sentences of the best system ({best}). Look for a pattern: terms? tense? length? ===")
    for i in worst:
        print(f"EN : {src[i]}\nREF: {ref[i]}\nOUT: {outputs[best][i]}\n")

    with open(out / "results.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    with open(out / "eval_outputs.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["english", "reference_si"] + systems)
        for i in range(len(src)):
            w.writerow([src[i], ref[i]] + [outputs[s][i] for s in systems])

    top = [r["system"] for r in rows[: max(2, a.rate_top)]]
    if len(top) >= 2:
        rng = random.Random(a.seed)
        head = ["english"] + [f"Option{k + 1}" for k in range(len(top))]
        for k in range(len(top)):
            head += [f"Option{k + 1}_meaning_1to5", f"Option{k + 1}_fluency_1to5"]
        with open(out / "rating_sheet.csv", "w", encoding="utf-8-sig", newline="") as fs, \
             open(out / "rating_key.csv", "w", encoding="utf-8-sig", newline="") as fk:
            ws, wk = csv.writer(fs), csv.writer(fk)
            ws.writerow(head)
            wk.writerow(["row"] + [f"Option{k + 1}_is" for k in range(len(top))])
            for i in range(len(src)):
                order = top[:]
                rng.shuffle(order)
                ws.writerow([src[i]] + [outputs[s][i] for s in order] + [""] * (2 * len(top)))
                wk.writerow([i + 2] + order)
        print(f"Blind rating sheet covers: {', '.join(top)}")
    print(f"\nSaved to {out}: results.csv, eval_outputs.csv, rating_sheet.csv, rating_key.csv, cache/")


if __name__ == "__main__":
    main()
