"""
Targeted Gemini post-edit for Sinhala drafts produced by NLLB.

Why "targeted": calling Gemini on every sentence is slow, uses quota and lets Gemini rewrite
sentences that were already fine. So only sentences that LOOK wrong are sent:
  - the English contains a glossary term but the Sinhala draft does not contain the agreed Sinhala term, or
  - the draft contains a known-bad rendering (BAD_WORDS, built from your own error log).
Gemini may only fix terms/grammar. An edit is accepted only if it passes safety checks
(same numbers, similar length, not empty); otherwise the NLLB draft is kept. Any failure keeps the draft.

Settings (.env):  SI_POSTEDIT=1 to switch on (default off);  LLM_API_KEY, LLM_MODEL (same as the generator);
                  GLOSSARY_PATH=data/mt/glossary.csv
Use:   from scripts.sinhala_refiner import post_edit
       final_si = post_edit(english_sentences, nllb_sentences)       # lists of equal length
"""
import csv
import json
import os
import re
import time
import unicodedata
from pathlib import Path

# Known-bad Sinhala renderings seen in real output. Add every new wrong word you find.
BAD_WORDS = ["ගුවන් ගමනාගමනය", "දත්ත වංචාව", "අස්ථාවරකරණය", "ඩ්රොප්-අප්", "ඩ් රොප්-අප්",
             "සෝපරීක්ෂාකාරී", "ප්‍රධාන සංඛ්‍යා", "ප් රධාන සංඛ් යා"]

_NUM = re.compile(r"\d+(?:[.,]\d+)?")


def nfc(s):
    return unicodedata.normalize("NFC", s).strip()


def load_glossary(path=None):
    path = path or os.getenv("GLOSSARY_PATH", "data/mt/glossary.csv")
    if not Path(path).exists():
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [(r["en"].strip(), nfc(r["si"])) for r in csv.DictReader(f) if r.get("en") and r.get("si")]


def _has_term(en_text, term):
    return re.search(rf"(?<![A-Za-z]){re.escape(term)}(?![A-Za-z])", en_text, re.I) is not None


def _sinhala_has(si_text, si_term):
    """Sinhala words change their ending (ජාලය / ජාලයක් / ජාල), so compare without the last letter."""
    base = si_term[:-1] if len(si_term) > 3 else si_term
    return base in si_text


def needs_edit(en, si, glossary, bad_words=BAD_WORDS):
    if not si.strip():
        return True
    if any(b in si for b in bad_words):
        return True
    return any(_has_term(en, e) and not _sinhala_has(si, s) for e, s in glossary)


def accept(en, draft, edited):
    """Safety checks: never trust the editor blindly."""
    if not edited or not edited.strip():
        return False
    en_numbers = sorted(_NUM.findall(en))
    draft_numbers = sorted(_NUM.findall(draft))
    edited_numbers = sorted(_NUM.findall(edited))
    if en_numbers != draft_numbers or en_numbers != edited_numbers:
        return False
    ratio = len(edited) / max(1, len(draft))
    return 0.5 <= ratio <= 2.0                          # no big additions or deletions


def _client():
    from dotenv import load_dotenv
    from google import genai
    from google.genai import types
    load_dotenv()
    cfg = types.GenerateContentConfig(response_mime_type="application/json", temperature=0.0)
    return genai.Client(api_key=os.environ["LLM_API_KEY"]), os.getenv("LLM_MODEL", "gemini-3.5-flash-lite"), cfg


def _ask(client, model, cfg, prompt, n, retries=3):
    for k in range(retries):
        try:
            arr = json.loads(client.models.generate_content(model=model, contents=prompt, config=cfg).text)
            if isinstance(arr, list) and len(arr) == n:
                return [nfc(str(x)) for x in arr]
        except Exception:
            pass
        time.sleep(3 * (k + 1))
    return None


def post_edit(en_sents, si_sents, glossary=None, batch=10, ask=None, report=None):
    """Return the final Sinhala list. `ask(prompt, n)` can be injected for tests. `report` (list) collects changes."""
    assert len(en_sents) == len(si_sents)
    glossary = load_glossary() if glossary is None else glossary
    todo = [i for i, (e, s) in enumerate(zip(en_sents, si_sents)) if needs_edit(e, s, glossary)]
    final = list(si_sents)
    if not todo:
        return final
    if ask is None:
        try:
            client, model, cfg = _client()
        except (ImportError, KeyError, OSError):
            return final
        ask = lambda prompt, n: _ask(client, model, cfg, prompt, n)
    gloss = "\n".join(f"- {e} = {s}" for e, s in glossary) or "(none)"
    for j in range(0, len(todo), batch):
        idx = todo[j:j + batch]
        items = [{"en": en_sents[i], "draft": si_sents[i]} for i in idx]
        prompt = ("You are a Sinhala editor. Each item has an English sentence and a machine-translated Sinhala DRAFT.\n"
                  "Fix ONLY wrong technical terms, grammar and fluency in the draft.\n"
                  "Do NOT add or remove information. Keep tense, negation, numbers and names exactly.\n"
                  "Use these glossary terms exactly when they appear:\n" + gloss + "\n"
                  "If the draft is already correct, return it unchanged.\n"
                  "Return ONLY a JSON array of corrected Sinhala strings, same length and order.\n\n"
                  + json.dumps(items, ensure_ascii=False))
        res = ask(prompt, len(items))
        if res is None:
            continue                                    # keep NLLB drafts
        for i, edited in zip(idx, res):
            if accept(en_sents[i], si_sents[i], edited):
                if report is not None and edited != si_sents[i]:
                    report.append((en_sents[i], si_sents[i], edited))
                final[i] = edited
    return final
