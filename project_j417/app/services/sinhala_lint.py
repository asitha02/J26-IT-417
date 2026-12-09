"""
Scan Sinhala output and list the problems that are still there (counts + examples).

Run on an exported file:      py -m scripts.sinhala_lint path\\to\\notes_si.txt
Run on text in code:          from scripts.sinhala_lint import lint;  report = lint(text)
Use it BEFORE and AFTER every change: the counts are your evidence that errors went down.
"""
import re
import sys
import unicodedata
from collections import Counter

HAL, ZWJ = "්", "‍"
CONS = "ක-ෆ"
SIGNS = "ා-ෟෲෳ"          # dependent vowel signs
SIN = "඀-෿"

CHECKS = [
    # (name, regex, explanation)
    ("space before punctuation", r"[ \t]+[,.;:!?]", "remove the space"),
    ("double punctuation", r"[,;:!?]{2,}|(?<!\.)\.\.(?!\.)|[.!?]\s*,", "keep one mark"),
    ("comma/period with no space after", rf"[,;](?=[{SIN}A-Za-z])", "add a space"),
    ("full-width punctuation", "[，。；：]", "use normal , . ; :"),
    ("invisible junk", "[​‌﻿­]", "remove"),
    ("ZWJ not after a virama", rf"(?<!{HAL}){ZWJ}", "remove the ZWJ"),
    ("virama + space + ර/ය (check by eye)", None, "maybe a broken conjunct"),
    ("virama + ර/ය without ZWJ", rf"(?<=[{CONS}]){HAL}(?=[රය])", "insert ZWJ"),
    ("vowel sign right after virama", rf"{HAL}[{SIGNS}]", "wrong letter order"),
    ("two vowel signs in a row", rf"[{SIGNS}]{{2,}}", "wrong letter order"),
    ("vowel sign with no letter before it", rf"(?:^|[^{SIN}])[{SIGNS}{HAL}]", "orphan sign, letters lost"),
    ("repeated word", rf"\b([{SIN}]{{2,}})[ \t]+\1\b", "same word twice"),
    ("broken markdown", None, "unbalanced ** or a space inside **bold**"),
    ("Sinhala and English glued", rf"[A-Za-z][{SIN}]|[{SIN}][A-Za-z]", "missing space or wrong join"),
    ("line with no Sinhala (untranslated)", None, "English left as is"),
    ("sentence has no ending mark", None, "missing . ? ! (before citations)"),
]


def lint(text: str, context: int = 12, max_examples: int = 4):
    t = unicodedata.normalize("NFC", text)
    found = {}
    for name, rx, note in CHECKS:
        if rx is None:
            continue
        hits = [m for m in re.finditer(rx, t, re.M)]
        if hits:
            ex = []
            for m in hits[:max_examples]:
                a, b = max(0, m.start() - context), min(len(t), m.end() + context)
                ex.append(t[a:b].replace("\n", " ⏎ "))
            found[name] = (len(hits), note, ex)
    # virama + space + ra/ya, ignoring real words that legitimately follow (same lists as the fixer)
    from scripts.sinhala_postfix import KEEP_LEFT, KEEP_RIGHT
    sp = re.compile(rf"(?P<l>[{SIN}]*{HAL})[ \t]+(?P<r>[\u0DBB\u0DBA][{SIN}]*)")
    hits = [m for m in sp.finditer(t) if m.group("l") not in KEEP_LEFT and m.group("r") not in KEEP_RIGHT]
    if hits:
        found["virama + space + ර/ය (check by eye)"] = (len(hits), "maybe a broken conjunct",
            [t[max(0, m.start() - context):m.end() + context].replace("\n", " ⏎ ") for m in hits[:max_examples]])
    # markdown problems: odd number of ** on a line, spaces just inside **...**, stray backticks / [[ ]]
    md = []
    for line in t.splitlines():
        if line.count("**") % 2 == 1 or re.search(r"\*\*\s+\S[^*]*\*\*|\*\*[^*]*\S\s+\*\*", line) or re.search(r"`|\[\[|\]\]|\*\*\*", line):
            md.append(line.strip()[:60])
    if md:
        found["broken markdown"] = (len(md), "unbalanced ** or a space inside **bold**", md[:max_examples])
    # line-based checks
    no_sin, no_end = [], []
    for line in t.splitlines():
        body = re.sub(r"\[kb_\w+\]|[*#_\-\s]", "", line)
        if len(body) < 8:
            continue
        if not re.search(f"[{SIN}]", body):
            no_sin.append(line.strip()[:60])
        elif not re.search(r"[.?!:]\s*(\[kb_\w+\]\s*)*$", line.strip().rstrip("*").strip()) and not line.strip().startswith("#"):
            no_end.append(line.strip()[-40:])
    if no_sin:
        found["line with no Sinhala (untranslated)"] = (len(no_sin), "English left as is", no_sin[:max_examples])
    if no_end:
        found["sentence has no ending mark"] = (len(no_end), "missing . ? ! (before citations)", no_end[:max_examples])
    return found


def print_report(found):
    if not found:
        print("No problems found.")
        return
    total = sum(n for n, _, _ in found.values())
    print(f"{total} possible problems in {len(found)} kinds\n")
    for name, (n, note, ex) in sorted(found.items(), key=lambda kv: -kv[1][0]):
        print(f"[{n:>3}] {name}  ->  {note}")
        for e in ex:
            print(f"        ...{e}...")


def main():
    if len(sys.argv) > 2:
        sys.exit("usage: py -m scripts.sinhala_lint [file.txt]")
    if len(sys.argv) == 2:
        path = sys.argv[1]
    else:
        path = input("Path to the Sinhala text file: ").strip().strip('"')
        if not path:
            sys.exit("No file path provided.")
    sys.stdout.reconfigure(encoding="utf-8")
    with open(path, encoding="utf-8-sig") as file:
        print_report(lint(file.read()))


if __name__ == "__main__":
    main()
