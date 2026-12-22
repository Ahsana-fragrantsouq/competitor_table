"""
Repeated chats in the WhatsApp "All time summary"               TEST SITE, 2026-12-21
============================================================================
User (2026-12-21, screenshot with the same chat five times): "delete duplicates". Then, screenshot with one chat repeated
from 15 to 21 Dec in other words: "still duplicates".

Until 21 Dec 2026 the WhatsApp bot summarized a whole chat again at every save, also on later days, so one chat stands
there several times in other words. without_repeats(text) takes an entry out only when a LATER entry
  a) says nearly the same (share of equal words in the same order: SAME on one day, SAME_LATER on another day), and
  b) has every number (price, size, phone ...), name and product of it, and every word of IMPORTANT.
     Small quoted talk ('Ok', 'Pls fast') does not count.
Up to LAST_REPEAT also the RETOLD chat (screenshot with one Issey Miyake chat five times: "why still duplicates"): the old
bot told the same chat again as it went on, each time with another small detail (what is in the gift set). See retold().
Another day counts only up to LAST_REPEAT (the bot is fixed since then) and DAYS apart: a customer who asks the same
again next month is a new chat. "Later entry" may be one that was itself taken out: the wording changes a little each time.
The latest entry always stays. Fixed rules, no AI. Airtable is not changed.

Used by whatsapp.py (a chat from the bot) and newdb.py SECTION 3n (/newdb-leads/run, which also cleans the old cards).
"""

import re
from datetime import date
from difflib import SequenceMatcher

from wa_products import SAYS_PRODUCT

SAME = 0.5
SAME_LATER = 0.55
RETOLD = 0.6
DAYS = 14
LAST_REPEAT = date(2026, 12, 21)
ENTRY = re.compile(r"\n\s*(?=\[\d{1,2}/\d{1,2}/\d{4}\])")
DAY = re.compile(r"\[(\d{1,2})/(\d{1,2})/(\d{4})\]")
QUOTE = re.compile(r"(?<!\w)['\"‘“](.+?)['\"’”](?!\w)")
IMPORTANT = re.compile(r"\b(cancel|refund|return|complain|exchang|damag|broken|fake|wrong|missing|late\b|delay|paid|authentic|original"
                       r"|wholesale|invoice|replac)", re.I)
# words with a capital letter that are not a name; the same currency is written in several ways
NOT_NAMES = {"customer", "agent", "aed", "dirham", "dirhams", "dhs", "whatsapp", "no", "the", "ml", "edp", "edt", "i", "url", "business",
             "uae", "vcard", "pdf", "ok", "okay", "yes", "hi", "hello", "thanks"}


def entries(all_time):
    """The chats of an all time summary, oldest first. Each starts on a new line with [day/month/year]."""
    return [e.strip() for e in ENTRY.split((all_time or "").strip()) if e.strip()]


def facts(text):
    """Numbers, names (capital letter inside a sentence), quoted products and important words of one entry."""
    found = {n.replace(",", "").rstrip(".") for n in re.findall(r"\d[\d,.]*", text)}

    def quoted(m):
        q = m.group(1)
        if SAYS_PRODUCT.search(text[:m.start()]):            # a perfume called 'Marriage'
            found.add(q.lower().strip(" .,"))
        return q if len(q.split()) > 1 and all(w[:1].isupper() for w in q.split()) else " "     # 'Hammali Office' is a name
    plain = QUOTE.sub(quoted, text)
    found |= {w.lower() for w in re.findall(r"(?<![.!?:] )(?<!^)\b[A-Z][\w-]*", plain) if w.lower() not in NOT_NAMES}
    return found | {m.lower() for m in IMPORTANT.findall(text)}


# words of nearly every summary: they do not show that two chats are the same
COMMON = {w[:5] for w in """the a an and or of to in on at by for with from as is was were are be been had has have it its this that these those
 they their them he she his her which who also then after before only any all not no yet but so if while during within into about
 customer agent business conversation session transcript message messages chat response responded respond replied reply recorded
 present visible context prior additional further specific details detail information product products price prices pricing payment
 delivery discussed discussion provided shared mentioned commitments commitment made were exchanged quoted asked asking inquired
 inquiry confirmed followed stated indicating indicated suggesting suggested appears brief briefly sent single consists contains
 meaningful taking place minimal ambiguous largely unclear remaining later several logistics coordination matter progress underway
 ongoing responding exchange text content readable empty blank initially then interaction visible extremely fragmented
 something including seemingly apparently descriptive full clear making multiple subsequently some may having attachments""".split()}
PRICE = re.compile(r"(?:\b(?:AED|dhs?|USD)|[$€])\s?(\d[\d,.]*)(?:\s?[–-]\s?(\d[\d,.]*))?|(\d[\d,.]*)\s?(?:AED|dirhams?|dhs?)\b", re.I)
SERIOUS = re.compile(r"\b(cancel|refund|return|complain|exchang|damag|broken|fake|wrong|missing)", re.I)


def look(body):
    """What retold() compares: the telling words (first 5 letters), prices and serious words of one entry."""
    return {"words": {w[:5] for w in re.findall(r"[^\W_]+", body.lower())} - COMMON,
            "prices": {n.replace(",", "").rstrip(".") for t in PRICE.findall(body) for n in t if n},
            "serious": {m.lower() for m in SERIOUS.findall(body)}}


def retold(old, own, k, same_day):
    """True when the later entry k tells the chat of the older entry again: most of its telling words, names and numbers are
    in k, two of three prices (a single price must be there), and every serious word (cancel, refund, complaint ...).
    Many equal names and numbers show the same chat by themselves, so then fewer equal words are enough. An entry with only
    1-2 telling words ("sent 'Ok'") must be in k completely, on the same day."""
    def share(a, b):
        return len(a & b) / len(a) if a else 1
    same_facts = share(own, k["facts"] | {f for f in own if f in k["text"]})
    words = share(old["words"], k["look"]["words"])
    if len(old["words"]) < 3:
        enough = same_day and words == 1
    else:
        enough = words >= RETOLD or (len(own) >= 6 and same_facts >= 0.7 and words >= 0.45)
    return (enough and same_facts >= RETOLD
            and share(old["prices"], set(re.findall(r"\d+(?:\.\d+)?", k["text"]))) >= 0.66
            and old["serious"] <= k["look"]["serious"])


def without_repeats(all_time, removed=None):
    """The all time summary without the repeated chats; None / '' stay as they are.
    removed: a list that gets (entry taken out, entry that stays for it), to check the rules."""
    if not all_time:
        return all_time
    kept, seen = [], []                                      # latest first; seen: (day, words, the entry that stays for it)
    for e in reversed(entries(all_time)):
        m = DAY.match(e)
        body, day = e[m.end():].strip() if m else e, None
        try:
            day = date(int(m.group(3)), int(m.group(2)), int(m.group(1))) if m else None
        except ValueError:
            pass
        words, own, stays = re.findall(r"\w+", body.lower()), facts(body), None
        mine = look(body)
        for day2, words2, k in seen:
            if not day or not day2 or day2 < day or (day != day2 and (day2 > LAST_REPEAT or (day2 - day).days > DAYS)):
                continue
            if day2 <= LAST_REPEAT and retold(mine, own, k, day == day2):
                stays = k
                break
            if not all(f in k["facts"] or f in k["text"] for f in own):
                continue
            need = SAME if day == day2 else SAME_LATER
            s = SequenceMatcher(None, words, words2, autojunk=False)
            if s.quick_ratio() >= need and s.ratio() >= need:
                stays = k                                    # a later entry says the same -> not kept
                break
        if not stays:
            stays = {"entry": e, "facts": own, "look": mine, "text": body.lower().replace(",", "")}
            kept.append(stays)
        elif removed is not None:
            removed.append((e, stays["entry"]))
        seen.append((day, words, stays))
    return "\n\n".join(k["entry"] for k in reversed(kept))
