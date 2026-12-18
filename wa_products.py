"""
Interested products out of the WhatsApp "All time summary"     TEST SITE 2026-12-17, PRODUCTION 2026-12-18
============================================================================
User (2026-12-17): "take interested product from all time summary instead of airtable (no need of sku) in whatsapp msgs".

The summary is normal text ("... a question about the Brioni Intense 100 ml EDP Men Perfume from Fragrant Souq ...").
Fixed rules, no AI: a product = words written with capital letters that
  a) start with one of OUR brands (core.brands) and go on with a name            "Xerjoff Erba Pura"
  b) or have a perfume word / size in them                                       "Habanera Black 100ml EDP"
  c) or are exactly a perfume name of our Item Master, 2 words or more           "Erba Gold"
  d) or stand in quotes / after "called" where the text says it is a product     "a perfume called 'Marriage'"
     (added 2026-12-17, user's screenshot: a perfume 'Marriage' was asked for, but Interested products was empty)
A brand alone ("asked about Creed") is not a product. The same product mentioned several times is shown once.

PRODUCTION (2026-12-18, user: "yes start stage 3 whatsapp messages"): step 3 of the CRM on the live site. Same code
as the test site.

  SECTION 1  finder(brands, perfume_names) -> a function: text -> [product names], latest mentioned first
  SECTION 2  from_database(cur)            -> the finder with our lists (read again every 10 minutes)
"""

import re
import time
import unicodedata

# small words that may stand INSIDE a name, never at its end ("Acqua di Parma", "Perfume for Men")
JOIN = {"de", "di", "da", "du", "des", "del", "della", "la", "le", "les", "l", "el", "al", "of", "for", "by", "the", "pour",
        "et", "en", "a", "au", "aux", "in", "no", "ml", "x", "&", "|", "-", "–", "edp", "edt"}
PERFUME = re.compile(r"\b(edp|edt|edc|eau de|extrait|parfum|perfume|cologne|\d{2,3}\s?ml)\b", re.I)
SIZE = re.compile(r"\b(\d{1,4}(?:\.\d+)?)\s?ml\b", re.I)
# words that say nothing about WHICH perfume it is
NOISE = {"edp", "edt", "edc", "eau", "de", "extrait", "parfum", "parfume", "perfume", "perfumes", "cologne", "ml", "spray",
         "men", "women", "unisex", "man", "woman", "him", "her", "for", "in", "the", "by", "tester", "original", "new", "mens",
         "womens", "gift", "set", "sample", "of", "and", "toilette", "pc", "1pc", "bottle", "niche", "arabic", "oil", "fragrance", "fragrances", "a", "or", "no",
         "only", "aed", "am", "pm"}
# capital-letter words that end a name
STOP = {"fragrant", "fragrantsouq", "fragrantsouq.com", "whatsapp", "tabby", "tamara", "aramex", "instagram", "aed", "usd", "dubai",
        "sharjah", "uae", "agent", "customer", "order", "website", "i", "he", "she", "they", "it", "this", "no", "both", "stock",
        "mohammed", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "pdf", "url", "http", "https"}
ABBREVIATION = {"no.", "st.", "mr.", "mrs.", "dr.", "vol.", "n."}
# rule d: a name in quotes. Most quotes are chat ('Okay', 'Thank you'), so the words next to it must say it is a product
QUOTED = re.compile(r"(?<!\w)['\"‘“]([^\W_](?:[^'\"‘’“”\n]|['’](?=\w)){1,60}?)[.,;:!?]?['\"’”](?!\w)")
THING = r"(?:perfumes?|fragrances?|scents?|colognes?|products?)"
SAYS_PRODUCT = re.compile(r"(?:\b" + THING + r"(?: (?:is|was))?(?: (?:called|named|titled))?"
                          r"|\b(?:availability|prices?|cost|units?|bottles?) (?:of|for)(?: the| a)?"
                          r"|\b(?:ask\w*|inquir\w*|enquir\w*)(?: \w+)? about(?: the| a)?"
                          r"|\b(?:interest|interested) in(?: the| a)?"
                          r"|\b(?:business|shop|store|agent|they) (?:carries|carry|sells?|stocks?)(?: the| a)?"
                          r"|\bproducts including|\bpayment link for|\bsearched for|\bintent to (?:order|buy)|\bif they meant),? ?$", re.I)
PRODUCT_AFTER = re.compile(r"\s(?:" + THING + r"\b|(?:is|was) (?:available|out of stock|in stock)\b|(?:is |was )?priced at\b)", re.I)
LIKELY = re.compile(r"\s?\((?:likely|possibly|probably)", re.I)       # 'Channel' (likely Chanel): not sure, so not shown
AND_ALSO = re.compile(r"^,?\s?(?:and|or|,)?\s?$", re.I)
CALLED = re.compile(r"\b(?:perfume|fragrance|scent|cologne)s? (?:called|named) (?=[A-Z])")
CHAT = {"ok", "okay", "yes", "hello", "hi", "thanks", "thank", "you", "this", "that", "these", "available", "price", "prices", "pricee",
        "sure", "done", "please", "pls", "how", "what", "where", "when", "which", "why", "need", "want", "have", "my", "delivery",
        "location", "number", "num", "per", "buy", "discount", "code", "offer", "offers", "sale", "free", "catalogue", "catalog", "any", "your"}
BRANDS_NOT_USED = {"test", "test brand"}


# ============================================================ SECTION 1: the rules
def simple(s):
    """Same length, lower case, without accents: Estée -> estee"""
    return "".join((unicodedata.normalize("NFKD", c)[0] if unicodedata.normalize("NFKD", c) else c).lower()[:1] or c for c in s)


def words(s):
    return re.findall(r"[a-z0-9]+", simple(s).replace("'", "").replace("’", ""))


def spans(text):
    """Pieces of text written as a name, as lists of (word, start, end)."""
    piece = []
    for m in re.finditer(r"[^\s]+", text):
        raw = m.group()
        lead = len(raw) - len(raw.lstrip("(\"'“‘[*"))
        w = raw[lead:].rstrip(".,;:!?)\"'”’]*")
        tail = raw[lead + len(w):]
        low = simple(w)
        if lead and piece and raw[0] in "[\"“":                     # a new date or a quote starts a new piece
            yield piece
            piece = []
        good = bool(w) and low not in STOP and (w[0].isupper() or w[0].isdigit() or (low in JOIN and piece))
        if good:
            piece.append((w, m.start() + lead, m.start() + lead + len(w)))
        if piece and (not good or (tail.strip(")'\"”’*") and raw.lower() not in ABBREVIATION)):
            yield piece
            piece = []
    if piece:
        yield piece


def tidy(name):
    """Takes off what is not the name: a price at the end, "2x" in front, a bracket or quote left open."""
    name = re.sub(r"\s+", " ", name)
    name = re.sub(r"^(?:\d+\s?x\s|\d+\)\s|\d[\d,.]*\sfor\s)", "", name)
    name = re.sub(r"(^|\s)['‘’]|['‘’](?=\s|$)", r"\1", name)           # quotes around words (D'Orage stays)
    if name.count(")") > name.count("("):
        name = name[:name.rindex(")")]
    if name.count("(") > name.count(")"):
        i = name.rindex("(")
        name = name + ")" if PERFUME.search(name[i:]) and "SKU" not in name[i:] else name[:i]
    name = re.sub(r"\s(?:for|at)\s\d[\d,.]*$", "", name.strip())
    return name.strip(" -–|&")


def finder(brands, perfume_names):
    names = sorted({simple(b).strip() for b in brands if b and simple(b).strip() not in BRANDS_NOT_USED}, key=len, reverse=True)
    brand_re = re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(n) for n in names) + r")(?![a-z0-9])") if names else None
    known = {" ".join(words(p)) for p in perfume_names if p and len(words(p)) >= 2}

    def clean(text, piece):
        while piece and (simple(piece[-1][0]) in JOIN - {"ml", "edp", "edt"} or not re.search(r"\w", piece[-1][0])):
            piece = piece[:-1]
        while piece and simple(piece[0][0]) in ("the", "a", "an", "for", "in", "|", "-", "&"):
            piece = piece[1:]
        return tidy(text[piece[0][1]:piece[-1][2]]) if piece else ""

    def products_in(text, piece):
        name = clean(text, piece)
        if not name:
            return []
        low = simple(name)
        hits = []
        for m in (brand_re.finditer(low) if brand_re else []):
            if name[m.start()].isupper() or name[m.start()].isdigit():
                hits.append((m.start(), m.end()))
        if hits:
            name = name[hits[0][0]:]
            own = set(words(name[:hits[0][1] - hits[0][0]]))
            rest = [w for w in words(name) if w not in own and w not in NOISE and not re.fullmatch(r"\d+(ml)?", w)]
            number = re.match(r"\s\d+(?!\s?ml|\d|[,.]\d)", name[hits[0][1] - hits[0][0]:], re.I)   # "Reef 33"
            return [name] if rest or number else []
        rest = [w for w in words(name) if w not in NOISE and not re.fullmatch(r"\d+(ml)?", w)]
        if PERFUME.search(name) and rest:
            return [name]
        return [name] if rest and " ".join(words(name)) in known else []

    def is_name(name):
        """a quoted text that can be a perfume: no chat words, and more than only a brand"""
        w = words(name)
        rest = [x for x in w if x not in NOISE and not re.fullmatch(r"\d+(ml)?", x)]
        return bool(rest) and len(w) <= 9 and not (set(w) & (CHAT | STOP)) and simple(name).strip() not in names

    def quoted(text):
        """rule d -> [(place in the text, name)]"""
        out, last = [], None                                      # last = where the quoted product before this one ended
        for m in QUOTED.finditer(text):
            before, name = text[max(0, m.start() - 60):m.start()], tidy(m.group(1))
            ok = (SAYS_PRODUCT.search(before) or PRODUCT_AFTER.match(text, m.end())
                  or (last is not None and AND_ALSO.match(text[last:m.start()])))     # 'Imagination' and 'Meteor'
            if ok and not LIKELY.match(text, m.end()) and name[:1].isupper() and is_name(name):
                out.append((m.start(), name))
                last = m.end()
        for m in CALLED.finditer(text):                           # a perfume called Marriage (no quotes)
            piece = next(spans(text[m.end():m.end() + 80]), None)
            name = clean(text[m.end():m.end() + 80], piece) if piece and piece[0][1] == 0 else ""
            if name and is_name(name):
                out.append((m.end(), name))
        return out

    def find(text):
        found = []                                                # [(words, sizes, name)]
        text = text or ""
        places = [(piece[0][1], products_in(text, piece)) for piece in spans(text)] + [(at, [name]) for at, name in quoted(text)]
        for _, here in sorted(places, key=lambda x: x[0]):
            for name in here:
                sizes = set(SIZE.findall(name))
                key = {w for w in words(SIZE.sub(" ", name)) if w not in NOISE}
                for i, (k, s, n) in enumerate(found):
                    if (key <= k or k <= key) and (not s or not sizes or s == sizes):   # same product: the fuller name stays
                        best = name if (len(key), len(sizes), len(name)) > (len(k), len(s), len(n)) else n
                        found.pop(i)
                        found.append((k | key, s | sizes, best))
                        break
                else:
                    found.append((key, sizes, name))
        return [n for _, _, n in reversed(found)]
    return find


# ============================================================ SECTION 2: with our brand and perfume lists
_cache = {"at": 0, "find": None}


def from_database(cur):
    """cur = cursor that gives rows as dictionaries"""
    if not _cache["find"] or time.time() - _cache["at"] > 600:
        cur.execute("SELECT name FROM core.brands")
        brands = [r["name"] for r in cur.fetchall()]
        cur.execute("SELECT DISTINCT perfume_name FROM core.products WHERE perfume_name IS NOT NULL AND deleted_at IS NULL")
        _cache.update(find=finder(brands, [r["perfume_name"] for r in cur.fetchall()]), at=time.time())
    return _cache["find"]
