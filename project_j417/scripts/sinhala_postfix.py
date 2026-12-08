"""
Safe, rule-based clean-up of Sinhala text produced by NLLB (no model, no network).

Fixes only TEXT bugs, never meaning:
  1. Broken conjuncts: "ප් රධාන" / "ව් යුහය" / "අවශ්ය"  ->  "ප්‍රධාන" / "ව්‍යුහය" / "අවශ්‍ය"
     (a virama followed by a space or directly by ර / ය must contain a ZWJ, U+200D)
  2. ",." and a comma right before a [kb_...] citation  ->  "."
  3. Bold markers with stray spaces:  "* ** ප්‍රධාන:**text"  ->  "* **ප්‍රධාන:** text"

Use:   from scripts.sinhala_postfix import fix_sinhala_text
       clean = fix_sinhala_text(raw)                 # or fix_sinhala_text(raw, log=changes_list)
Test:  py -m scripts.sinhala_postfix              (runs the built-in self-test)
"""
import re
import unicodedata

HAL = "්"      # virama (al-lakuna)
ZWJ = "‍"
RA, YA = "ර", "ය"
SIN = "඀-෿‍"

# Real words that start with ය / ර and legitimately follow a word ending in a virama,
# e.g. "ජාලයක් යනු ..." ("a network is ..."). They must NOT be glued to the previous word.
KEEP_RIGHT = {"යනු", "යුතු", "යන", "යැයි", "යැ", "යි", "යම්", "යම්කිසි", "යටතේ",
              "යොමු", "යොදා", "යොදන", "යවන", "යවා", "යාවත්කාලීන", "යෙදුම්", "යෙදුම"}
KEEP_LEFT = {"එක්", "වලින්", "මගින්", "මඟින්", "විසින්", "තුළින්", "නමුත්", "සමග්", "වන්", "ඇත්"}
# common words that end in a virama and may be followed by a ර/ය word, e.g. "එක් රවුටරයක්", "දත්ත වලින් රටා"

_SPACED = re.compile(rf"(?P<left>[{SIN}]*{HAL})[  ]+(?P<right>[{RA}{YA}][{SIN}]*)")
_BARE = re.compile(rf"(?<=[ක-ෆ]){HAL}(?=[{RA}{YA}])")   # consonant + virama + ර/ය, no ZWJ


def fix_sinhala_text(text: str, log=None) -> str:
    t = unicodedata.normalize("NFC", text)

    def glue(m):
        left, right = m.group("left"), m.group("right")
        if right in KEEP_RIGHT or left in KEEP_LEFT:
            return m.group(0)
        if log is not None:
            log.append(f"{left} {right}  ->  {left + ZWJ + right}")
        return left + ZWJ + right
    t = _SPACED.sub(glue, t)

    def bare(m):
        if log is not None:
            log.append("(missing ZWJ inserted)")
        return HAL + ZWJ
    t = _BARE.sub(bare, t)

    t = re.sub(r",\s*\.", ".", t)                       # ",."  -> "."
    t = re.sub(r",\s*(?=\[kb_)", ". ", t)               # "..., [kb_1]" -> "... . [kb_1]" handled below
    t = re.sub(r"\.\s*\.\s*(?=\[kb_)", ". ", t)
    t = re.sub(r"\*\*\s*(.+?)\s*\*\*[ \t]*", lambda m: f"**{m.group(1).strip()}** ", t)  # tidy bold spans
    # ---- safe punctuation / invisible-character clean-up (v2) ----
    t = re.sub("[\u200B\u200C\uFEFF\u00AD]", "", t)               # zero-width junk, BOM, soft hyphen
    t = re.sub(f"(?<!{HAL})\u200D", "", t)                           # a ZWJ is only valid right after a virama
    t = t.replace("\uFF0C", ",").replace("\u3002", ".")              # full-width , and . -> normal
    t = re.sub(r"[ \t]+([,.;:!?])(?!\.\.)", r"\1", t)                        # no space before punctuation
    t = re.sub(r"([,;:!?])\1+", r"\1", t)                            # ",," ";;" "!!" -> single
    t = re.sub(r"(?<!\.)\.\.(?!\.)", ".", t)                          # ".." -> "." (a real "..." is kept)
    t = re.sub(r"([.!?])\s*,", r"\1", t)                             # ".," or "?," -> "." / "?"
    t = re.sub(r"[ \t]{2,}", " ", t)
    return t


if __name__ == "__main__":
    sample = """* ** යන්ත් ර ඉගෙනීමේ අර්ථ දැක්වීම:** යන්ත් ර ඉගෙනීම යනු පරිගණකයන් දත්ත වලින් රටා ඉගෙන ගන්නා ක්ෂේත් රයකි. [kb_00000]
* **සෝපරීක්ෂාකාරී ඉගෙනීම:**සෝපරීක්ෂාකාරී ඉගෙනීම ආකෘතිය පුහුණු කරයි ඇති උදාහරණ භාවිතා කරමින්,. [kb_00002] [kb_00008]
* ** ප් රධාන ආයතන:** මෙම ක්ෂේත් රයේ සැලකිය යුතු සංඛ් යා අතරට ඇතුළත් වේ. [kb_00004]
* ** සාමාන් යකරණය සහ අස්ථාවරකරණය:** සාමාන් යකරණය මඟින් දත්ත වංචාව අඩු කර ගනී. [kb_00022]
* ** ප් රාථමික යතුර:** ප් රාථමික යතුරක් වගුවේ සෑම පේළියක්ම අද්විතීය ලෙස හඳුනා ගනී. [kb_00021]
* **IP ලිපිනය:** IP ලිපිනය යනු ජාලයක උපාංගයක් හඳුනා ගන්නා අද්විතීය අංකයකි. [kb_00037]
* ** පරිගණක ජාලය:** පරිගණක ජාලයක් යනු දත්ත බෙදා ගැනීමට සම්බන්ධ වූ උපාංග සමූහයකි. [kb_00036]
* **NoSQL:** NoSQL දත්ත සමුදායන් ස්ථාවර සැලැස්මක් අවශ්ය නොවේ,. [kb_00027]
* ** බැන්ඩ්විඩ්:** බැන්ඩ්විඩ් යනු තත්පරයට සම්ප් රේෂණය කළ හැකි උපරිම දත්ත ප් රමාණයයි. [kb_00050]
* **ACID:** ACID ගුණාංග වලින් වන අතර ඒවායේ පරමාණුකතාව සහ කල් පවතින බව, [kb_00033]
* **රවුටරය:** එක් රවුටරයක් ජාල අතර යොමු කරයි. [kb_00040]"""
    log = []
    out = fix_sinhala_text(sample, log)
    for a, b in zip(sample.splitlines(), out.splitlines()):
        print("BEFORE:", a)
        print("AFTER :", b, "\n")
    print(len(log), "fixes")
    for x in sorted(set(log)):
        print("  ", x)
    # safety checks: legitimate constructions must stay untouched
    assert "වලින් රටා" in out and "ජාලයක් යනු" in out and "IP ලිපිනය යනු" in out and "එක් රවුටරයක්" in out
    assert "යන්ත්‍ර" in out and "ක්ෂේත්‍රයකි" in out and "සංඛ්‍යා" in out and "අවශ්‍ය" in out
    assert ",." not in out and "බව. [kb_00033]" in out
    messy = "ජාලය  යනු ,, දත්ත ..සමූහයකි . [kb_1]\u200B ඒ\u200Dක ගනී ; නැහැ ." 
    fixed = fix_sinhala_text(messy)
    assert " ," not in fixed and ",," not in fixed and "\u200B" not in fixed and "ඒක" in fixed, fixed
    assert fix_sinhala_text("a ... b") == "a ... b"
    print("\nself-test passed")
