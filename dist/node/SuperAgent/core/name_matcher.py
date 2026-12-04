"""
Name Matching Utilities
Fuzzy matching, masked name handling, and title normalization
"""
from difflib import SequenceMatcher
from typing import Optional, Set
import re


# E-wallet banks that use different matching rules
EWALLET_BANKS: Set[str] = {"dana", "ovo", "gopay", "linkaja", "shopeepay", "sakuku"}

# Honorific titles to strip from names
NAME_TITLES: Set[str] = {
    "mr", "mrs", "ms", "miss", "mister", "bpk", "bapak", "ibu", "ny", "nyonya",
    "tn", "tuan", "sdr", "sdri", "dr", "drs", "dra", "ir", "prof", "h", "hj", "haji",
}

# Maximum extra words allowed in bank name vs expected name
NAME_MATCH_MAX_EXTRA_WORDS = 1


def fuzzy_match(a: str, b: str) -> float:
    """Calculate similarity ratio between two strings.
    
    Args:
        a: First string
        b: Second string
        
    Returns:
        Similarity ratio (0.0 to 1.0)
    """
    a, b = a.lower().strip(), b.lower().strip()
    return SequenceMatcher(None, a, b).ratio()


def is_masked_name(name: str) -> bool:
    """Check if name contains masked characters (XXX pattern).
    
    Args:
        name: Name to check
        
    Returns:
        True if name appears to be masked
    """
    for word in name.upper().split():
        if re.match(r"^[A-Z]*[^X][X]{2,}$", word) or re.match(r"^[A-Z]{3,}[X]{1}$", word):
            return True
    return False


def masked_word_matches_real(masked_word: str, real_word: str) -> bool:
    """Check if masked word matches real word.
    
    Args:
        masked_word: Word with X masking (e.g., "JOHXXX")
        real_word: Real word (e.g., "JOHN")
        
    Returns:
        True if they match
    """
    masked_lower, real_lower = masked_word.lower(), real_word.lower()
    visible = masked_lower.rstrip("x")
    
    if not visible or not real_lower:
        return False
    
    if real_lower.startswith(visible) and len(real_lower) >= len(masked_lower):
        return True
    
    if visible in real_lower and len(real_lower) >= len(masked_lower):
        return True
    
    return False


def match_masked_to_real(masked_name: str, real_name: str) -> bool:
    """Match masked name against real name.
    
    Args:
        masked_name: Name with masking (e.g., "JOHN XXX")
        real_name: Real name (e.g., "John Doe")
        
    Returns:
        True if names match
    """
    masked_words = masked_name.upper().split()
    real_words = real_name.lower().split()
    
    if not masked_words or not real_words:
        return False
    
    # Word-by-word matching
    matched, used_real_indices = 0, set()
    for mw in masked_words:
        for i, rw in enumerate(real_words):
            if i in used_real_indices:
                continue
            if masked_word_matches_real(mw, rw) or (
                "X" not in mw.upper() and fuzzy_match(mw, rw) >= 0.85
            ):
                matched += 1
                used_real_indices.add(i)
                break
    
    if (matched / len(masked_words)) >= 0.8:
        return True
    
    # Concatenated matching
    real_concat = real_name.lower().replace(" ", "")
    pos, concat_matched = 0, 0
    
    for mw in masked_words:
        visible = mw.lower().rstrip("x")
        if not visible:
            continue
        
        idx = real_concat.find(visible, pos)
        if idx != -1:
            concat_matched += 1
            pos = idx + len(visible)
        else:
            for start in range(pos, len(real_concat)):
                chunk = real_concat[start: start + len(visible)]
                if fuzzy_match(visible, chunk) >= 0.85:
                    concat_matched += 1
                    pos = start + len(visible)
                    break
    
    if len(masked_words) > 0 and (concat_matched / len(masked_words)) >= 0.8:
        return True
    
    return False


def normalize_person_name(name: str, drop_apostrophes: bool = False) -> str:
    """Normalize person name for matching.
    
    Args:
        name: Name to normalize
        drop_apostrophes: Whether to remove apostrophes
        
    Returns:
        Normalized name
    """
    # Convert to lowercase
    name = name.lower().strip()
    
    # Replace punctuation with spaces
    for char in ".,'-`":
        if drop_apostrophes or char != "'":
            name = name.replace(char, " ")
    
    # Collapse multiple spaces
    name = " ".join(name.split())
    
    # Remove leading titles
    words = name.split()
    while words and words[0] in NAME_TITLES:
        words.pop(0)
    
    return " ".join(words)


def name_matches_core(
    extracted_name: str,
    bank_holder_name: str,
    bank_str: str = "",
    threshold: float = 0.95,
) -> bool:
    """Core name matching logic with fuzzy matching and masked name support.
    
    Args:
        extracted_name: Name extracted from bank screen
        bank_holder_name: Expected holder name
        bank_str: Bank identifier (for ewallet special handling)
        threshold: Similarity threshold (0.0 to 1.0)
        
    Returns:
        True if names match
    """
    if not extracted_name or not bank_holder_name:
        return False
    
    # Direct fuzzy match
    if fuzzy_match(extracted_name, bank_holder_name) >= threshold:
        return True
    
    extracted_words = extracted_name.lower().split()
    bank_words = bank_holder_name.lower().split()
    
    # Allow extra words (titles/prefixes) in extracted name
    if (
        len(extracted_words) >= len(bank_words)
        and (len(extracted_words) - len(bank_words)) <= NAME_MATCH_MAX_EXTRA_WORDS
    ):
        for i in range(len(extracted_words) - len(bank_words) + 1):
            if (
                fuzzy_match(
                    bank_holder_name.lower(),
                    " ".join(extracted_words[i: i + len(bank_words)])
                ) >= threshold
            ):
                return True
    
    # Allow extra words in holder name
    if len(bank_words) >= len(extracted_words):
        for i in range(len(bank_words) - len(extracted_words) + 1):
            if (
                fuzzy_match(
                    extracted_name.lower(),
                    " ".join(bank_words[i: i + len(extracted_words)])
                ) >= threshold
            ):
                return True
    
    # Per-word fuzzy matching
    if extracted_words and bank_words:
        matched_words = sum(
            1
            for ew in extracted_words
            if any(fuzzy_match(ew, bw) >= 0.9 for bw in bank_words)
        )
        if matched_words >= len(extracted_words) * 0.8:
            return True
    
    # Masked name matching
    if is_masked_name(extracted_name) and match_masked_to_real(extracted_name, bank_holder_name):
        return True
    
    if match_masked_to_real(extracted_name, bank_holder_name):
        return True
    
    return False


# ══════════════════════════════════════════════════════════════════════════════
# STRICT MATCHER — shared by Mpobot (Mystic), markisa_server and wd_agent
# ══════════════════════════════════════════════════════════════════════════════

_name_matches_core = name_matches_core

# Honorific words that are not part of the person's actual name. Only LEADING
# ones are dropped, and only when at least one word remains afterwards.
_NAME_TITLES = NAME_TITLES

def _normalize_person_name(name: str, drop_apostrophes: bool = False) -> str:
    """Lowercase, turn . , - ' ` into spaces (or drop apostrophes), collapse
    spaces, and strip leading titles: "MR. restu" / "Mr' restu" -> "restu"."""
    n = _strip_optional_bank(name or "").lower()
    if drop_apostrophes:
        n = re.sub(r"['\u2019`]", "", n)
    n = re.sub(r"[.,\-'\u2019`]+", " ", n)
    words = n.split()
    while len(words) > 1 and words[0] in _NAME_TITLES:
        words.pop(0)
    return " ".join(words)

# STRICT mode: the bank name and the holder name must have the SAME number of
# words, in the SAME order, each word matching (small typos allowed).
#   "Santoso Budi"  vs "Budi Santoso"   -> NO MATCH (order)
#   "Restu S.Kom"   vs "restu"          -> NO MATCH (extra words)
#   "Budi"          vs "Budi Santoso"   -> NO MATCH (missing 2nd name)
#   "MR. restu"     vs "restu"          -> VALID    (title/punctuation ignored)
# Masked words ("Dxxx", "Da***") are compared position by position too.
# Set to False to go back to the old lenient matching.
NAME_MATCH_STRICT = True
NAME_MATCH_WORD_SIMILARITY = 0.85   # per-word typo tolerance in strict mode

def _strict_word_ok(ext_w: str, real_w: str) -> bool:
    e, r = ext_w.lower(), real_w.lower()
    if not e or not r:
        return False
    if e == r or SequenceMatcher(None, e, r).ratio() >= NAME_MATCH_WORD_SIMILARITY:
        return True
    m = re.match(r"^([^*\u2022\u25CF\u00B7#_]*)[*\u2022\u25CF\u00B7#_]+", e)
    if m:  # star mask, e.g. da******d : only the leading letters are reliable
        pre = m.group(1)
        return bool(pre) and r.startswith(pre) and len(r) > len(pre)
    m = re.match(r"^(.*?[^x])x+$", e)
    if m:  # x mask, e.g. dxxx : leading letters AND length must fit
        return r.startswith(m.group(1)) and len(r) == len(e)
    return False

# Bank screens (and sites) often cut a long name short, so the LAST word may be
# shortened: "restu tahazudin is" ~ "restu tahazudin ismail",
#             "restu tahaz"       ~ "restu tahazudin".
# Allowed only when: the name has 2+ words, all earlier words match fully, the
# short last word is a real prefix of the long one (>= MIN chars) and the whole
# names are still >= MIN_RATIO similar (so "restu t" is not enough).
NAME_MATCH_ALLOW_TRUNCATED_LAST = True
NAME_MATCH_TRUNC_MIN_CHARS = 2
NAME_MATCH_TRUNC_MIN_RATIO = 0.80

def _truncated_last_ok(ext_w: str, real_w: str, ext: str, hol: str) -> bool:
    a, b = ext_w.lower(), real_w.lower()
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if len(short) < NAME_MATCH_TRUNC_MIN_CHARS or not long_.startswith(short):
        return False
    return SequenceMatcher(None, ext.lower(), hol.lower()).ratio() >= NAME_MATCH_TRUNC_MIN_RATIO

def _strict_names_match(ext: str, hol: str) -> bool:
    ew, hw = ext.split(), hol.split()
    if not ew or len(ew) != len(hw):
        return False
    if not all(_strict_word_ok(a, b) for a, b in zip(ew[:-1], hw[:-1])):
        return False
    if _strict_word_ok(ew[-1], hw[-1]):
        return True
    return (
        NAME_MATCH_ALLOW_TRUNCATED_LAST
        and len(ew) >= 2
        and _truncated_last_ok(ew[-1], hw[-1], ext, hol)
    )

# Some holders are saved without spaces ("restutahazudinismail"). When the two
# names are identical once ALL spaces are removed (order is still checked, one
# typo allowed on long names), they count as the same name.
NAME_MATCH_IGNORE_SPACES = True
NAME_MATCH_NOSPACE_MIN_RATIO = 0.95

def _same_ignoring_spaces(ext: str, hol: str) -> bool:
    a, b = ext.replace(" ", "").lower(), hol.replace(" ", "").lower()
    if not a or not b:
        return False
    if a == b:
        return True
    return SequenceMatcher(None, a, b).ratio() >= NAME_MATCH_NOSPACE_MIN_RATIO

# ───────────────────────────────────────────────────────────────────────────
# MASKED NAMES (e-wallet screens): "SUHXXXX FERXXXXXXXX", "Bu*** Sa*****"
# Rules:
#  * Word count must match the holder name  ("AR*******H Budi" vs "ARIEF" = NO).
#  * If the holder was saved as ONE word with no spaces ("suhamadferdiansyah"),
#    the masked words are laid end to end: total length must be equal and the
#    visible letters must line up ("SUHXXXX FERXXXXXXXX" = 7 + 11 = 18 = YES).
#  * "_" counts as a space ("SUHXXXX_FERXXXXXXXX").
# ───────────────────────────────────────────────────────────────────────────
_MASK_CHARS = "*\u2022\u25CF\u00B7#"
# The wallet brand sometimes bleeds a masked token in front of the name
# ("Da******D" on a DANA screen). Dropped ONLY for that wallet, and only if
# the name does not match without dropping it.
_EWALLET_BRAND_PREFIX = {"dana": "da", "ovo": "ov", "gopay": "go",
                         "linkaja": "li", "shopeepay": "sh", "sakuku": "sa"}

def _mask_tokens(text: str) -> list:
    t = _strip_optional_bank(text or "")
    return [w for w in re.split(r"[\s_]+", t.strip()) if w]

def _token_is_masked(tok: str) -> bool:
    t = tok.lower()
    return (any(c in t for c in _MASK_CHARS)
            or bool(re.fullmatch(r"x{2,}", t))
            or bool(re.search(r"[^x]x{2,}$", t)))

def _looks_masked(name: str) -> bool:
    return any(_token_is_masked(w) for w in _mask_tokens(name))

def _masked_tokens_vs_holder(tokens: list, hol_words: list) -> bool:
    if len(hol_words) >= 2 or (len(hol_words) == 1 and len(tokens) == 1):
        if len(tokens) != len(hol_words):
            return False
        return all(_strict_word_ok(t, w) for t, w in zip(tokens, hol_words))
    if len(hol_words) == 1 and len(tokens) >= 2:
        h = hol_words[0]
        if sum(len(t) for t in tokens) != len(h):
            return False
        pos = 0
        for t in tokens:
            if not _strict_word_ok(t, h[pos:pos + len(t)]):
                return False
            pos += len(t)
        return True
    return False

def masked_names_match(extracted: str, holder: str, bank: str = "") -> bool:
    if not extracted or not holder:
        return False
    tokens = _mask_tokens(extracted)
    hol = _mask_tokens(_normalize_person_name(holder))
    if not tokens or not hol:
        return False
    if _masked_tokens_vs_holder(tokens, hol):
        return True
    pre = _EWALLET_BRAND_PREFIX.get((bank or "").lower().strip())
    if pre and len(tokens) >= 2 and _token_is_masked(tokens[0]) and tokens[0].lower().startswith(pre):
        return _masked_tokens_vs_holder(tokens[1:], hol)
    return False


def _bni_ewallet_word_matches(masked_word: str, real_word: str) -> bool:
    """
    BNI's e-wallet top-up screens mask names like 'RI**N' or 'AR*******H' —
    leading ~2 chars visible, asterisks in the middle, and an unreliable
    trailing char (sometimes the real last letter, sometimes a literal 'X'
    placeholder). Only the leading prefix (before the first '*') is
    consistently trustworthy, so that's all we match on.
    """
    m = masked_word.split("*")[0].strip().lower()
    r = real_word.strip().lower()
    if not m or not r:
        return False
    return r.startswith(m)


def name_matches(
    extracted_name: str,
    bank_holder_name: str,
    bank_str: str = "",
    threshold: float = 0.95,
    use_wd_masks: bool = False,
) -> bool:
    if not extracted_name or not bank_holder_name:
        return False
    if use_wd_masks and _looks_masked(extracted_name):
        return masked_names_match(extracted_name, bank_holder_name, bank_str)
    if NAME_MATCH_STRICT:
        # apostrophes -> space ("Mr'restu") or removed ("O'Neil" == "ONeil")
        for drop in (False, True):
            ext = _normalize_person_name(extracted_name, drop)
            hol = _normalize_person_name(bank_holder_name, drop)
            if ext and hol and _strict_names_match(ext, hol):
                return True
            # Same name typed with or without spaces:
            # "RESTU TAHAZUDIN ISMAIL" == "restutahazudinismail"
            if NAME_MATCH_IGNORE_SPACES and ext and hol and _same_ignoring_spaces(ext, hol):
                return True
        return False
    # ---- lenient (old) behaviour ----
    if _name_matches_core(extracted_name, bank_holder_name, bank_str, threshold):
        return True
    for drop in (False, True):
        ext = _normalize_person_name(extracted_name, drop)
        hol = _normalize_person_name(bank_holder_name, drop)
        if ext and hol and _name_matches_core(ext, hol, bank_str, threshold):
            return True
    return False


def bni_ewallet_name_matches(
    extracted_masked: str,
    real_name: str,
    threshold: float = 0.7,
    bank: str = "",
    use_wd_masks: bool = False,
) -> bool:
    """E-wallet name check.

    With ``use_wd_masks=False`` this keeps the original prefix-counting rules
    used by the Mystic and Markisa servers. With ``use_wd_masks=True`` it uses
    the WD Agent's mask rules (word count / no-space holder handling).
    """
    if not extracted_masked or not real_name:
        return False
    if use_wd_masks:
        if not _looks_masked(extracted_masked):
            return name_matches(extracted_masked, real_name)
        return masked_names_match(extracted_masked, real_name, bank)
    masked_words = [w for w in extracted_masked.strip().split() if w]
    real_words   = [w for w in real_name.strip().split() if w]
    if not masked_words or not real_words:
        return False

    matched = 0
    used_masked_indices = set()
    for rw in real_words:
        for i, mw in enumerate(masked_words):
            if i in used_masked_indices:
                continue
            if _bni_ewallet_word_matches(mw, rw):
                matched += 1
                used_masked_indices.add(i)
                break

    ratio = matched / len(real_words)
    return ratio >= threshold


# The site tags some tickets with "OPTIONAL BANK" (also seen as "(Optional Bank)",
# "optional-bank"). It is a label, not part of the person's name, so it is
# removed before any name is extracted or compared.
_OPTIONAL_BANK_RE = re.compile(r"[\(\[]?\s*optional[\s_\-]*bank\s*[\)\]]?", re.IGNORECASE)

def _strip_optional_bank(text: str) -> str:
    if not text:
        return ""
    t = _OPTIONAL_BANK_RE.sub(" ", text)
    t = re.sub(r"[ \t]+", " ", t).strip()
    return t.strip(" -\u2013\u2014|:,")


def classify_name_check(expected, extracted, transfer_type="", bank_name="", use_wd_masks=False):
    """Same decision as wd_agent's checker_worker:
         nothing extracted from the screen      -> 'SS ERROR'
         names match (strict Mystic rules)      -> 'VALID'
         names do not match                     -> 'NO MATCH'
       Masked e-wallet names (DANA/OVO/GoPay... 'RI**N') use the e-wallet matcher."""
    expected  = (expected or "").strip()
    extracted = (extracted or "").strip()
    if not extracted:
        return "SS ERROR"
    hint = f"{transfer_type} {bank_name}".lower()
    is_ewallet = any(w in hint for w in EWALLET_BANKS)
    try:
        if is_ewallet and "*" in extracted:
            ok = bni_ewallet_name_matches(extracted, expected, use_wd_masks=use_wd_masks)
        else:
            ok = name_matches(extracted, expected, use_wd_masks=use_wd_masks)
    except Exception as e:
        print(f"⚠️ name check error ({e}) — treating as SS ERROR", flush=True)
        return "SS ERROR"
    return "VALID" if ok else "NO MATCH"
