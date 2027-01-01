"""
Customer names out of the WhatsApp messages                                TEST SITE 2026-12-31, PRODUCTION 2027-01-01
================================================================================================
User (2026-12-31): "add customer names from whatsapp messages to customers do in test first".

Many WhatsApp customers have no real name: "Unknown", "No name", a phone number, a dot, an emoji or one letter. When their
all time summary says the name ("The customer, Nimila, followed up ...", "provided their name (Amna Mulla)"), that name is
put on the customer. Fixed rules, no AI: when it is not clear, nothing is changed.

  - Only customers WITHOUT a real name (no_real_name). A real name, or a name somebody changed before, always stays.
  - Advertising / automatic messages are not read (the "customer" there is a company).
  - Two different names in the chats of one customer -> not clear -> nothing is changed.
Each change is in the Change history (by "whatsapp"), so copying from Airtable again keeps the name (newdb.py).

Other details (2026-12-31, user: "whenever new messages come if the customer is not there in customers then automatically
add there with other available details"): a customer made from a WhatsApp message also gets the acquired sales channel
WhatsApp (whatsapp.py), and the address, mail id and contact number 2 that THEY gave in the chat - also when they give it
in a later chat. Only empty details are filled. Customers who came from somewhere else are not changed.

QA FIX F3 - F6 (2026-12-31, user: "fix the landing page and whatsapp details defects"):
  F3  a number / mail id / address that OUR AGENT (or the driver) gives in the chat is not the customer's (given_by_us)
  F4  "their second number 050...", "another number ..." is read as contact number 2 too
  F5  a brand, a perfume, a city or a day ("The customer, Dior Sauvage, asked ...") is not a name (NOT_A_NAME, product_words)
  F6  a mail id that another customer already has is not saved a second time

Where things are:
  SECTION 1  rules -> no_real_name(), name_in(), details_in()
  SECTION 2  save  -> give_name(), give_details() one customer (used by whatsapp.py for every new chat), fill_names() all customers
"""

import re

import audit
import wa_repeats

BY = "whatsapp"

# ============================================================ SECTION 1: rules
PLACEHOLDER = re.compile(r"(unknown|no\s*name|name not|whatsapp user|customer|guest|test)\b.*", re.I)


def no_real_name(name):
    """True for an empty name, Unknown, No name, a phone number, only signs / emoji, or one letter."""
    name = (name or "").strip()
    return sum(ch.isalpha() for ch in name) < 2 or bool(PLACEHOLDER.fullmatch(name))


W = r"[^\W\d_a-z][^\W\d_]*(?:['’-][^\W\d_]+)*"                     # one word that starts with a capital letter
NAME = r"['\"‘“]?(?P<n>" + W + r"(?: (?:bin |bint |al |el )?" + W + r"){0,3})['\"’”]?"
RULES = [re.compile(p) for p in (
    # "The customer, Nimila, followed up" / "The customer (Mohammed) sent"
    r"\b[Tt]he customer,? \(?(?:named |identified as )?" + NAME + r"(?:\)|,| (?=[a-z]+(?:ed|s)\b))",
    # "provided their name (Amna Mulla)" / "shared their name as Sinan" / "full name (Amer AlAnsari)"
    r"\b(?:their|his|her|full|customer's|customer’s) (?:full )?name,? ?(?:is |as |was |: ?|\()" + NAME + r"(?=[),.;]| (?:and|with|for|to)\b)",
)]
# our agents: "gave his name as Mohammed" can be the agent, so these names count only after "The customer"
AGENTS = {"mohammed", "mohammed ashref", "ashref"}
# the chat is an advertisement or an automatic message
NOT_A_PERSON = re.compile(r"promotion|broadcast|spam|automated|advertis|phishing|virtual assistant|pitch|misdirected|marketing|"
                          r"business partner|supplier|courier|solicit", re.I)
# a word that is never (part of) a person's name
NOT_A_NAME = re.compile(r"\b(the|agent|customer|unknown|not|no|whatsapp|fragrant|souq|fragrantsouq|llc|fzc|fze|trading|systems|"
                        r"company|perfumes?|parfum|oud|edp|edt|dubai|sharjah|ajman|uae|kuwait|saudi|qatar|oman|"
                        r"trendyol|amazon|noon|tabby|tamara|arabic|english|google|instagram|"
                        r"abu dhabi|al ain|fujairah|ras al khaimah|umm al quwain|riyadh|jeddah|doha|muscat|bahrain|"
                        r"monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", re.I)


def product_words(cur):
    """(brands, perfumes) in small letters: never a customer's name (QA FIX F5)."""
    cur.execute("SELECT DISTINCT lower(trim(name)) AS n FROM core.brands WHERE length(trim(name)) > 1")
    brands = {r["n"] for r in cur.fetchall()}
    brands |= {b.split()[-1] for b in brands if " " in b and len(b.split()[-1]) > 3}      # Christian Dior -> also "Dior"
    cur.execute("SELECT DISTINCT lower(trim(perfume_name)) AS n FROM core.products WHERE length(trim(perfume_name)) > 1")
    return brands, {r["n"] for r in cur.fetchall()}


def is_product(name, words):
    """True for a brand ("Dior"), a brand + its perfume ("Dior Sauvage") or a perfume of several words ("Baccarat Rouge").
    "Shaik Kaif" is a person: Shaik is a brand, but there is no perfume Kaif."""
    brands, perfumes = words
    w = name.lower().split()

    def perfume(text):                                       # "baccarat rouge" = the start of "baccarat rouge 540"
        return any(p == text or p.startswith(text + " ") for p in perfumes)
    return (" ".join(w) in brands or (len(w) > 1 and perfume(" ".join(w)))
            or any(" ".join(w[:i]) in brands and perfume(" ".join(w[i:])) for i in range(1, len(w))))


def name_in(all_time, words=((), ())):
    """The customer's name in an all time summary, or None when there is none or it is not clear.
    words = product_words(cur)."""
    found = {}
    for chat in wa_repeats.entries(all_time):
        if NOT_A_PERSON.search(chat):
            continue
        for i, rule in enumerate(RULES):
            for m in rule.finditer(chat):
                n = m.group("n")
                if (not NOT_A_NAME.search(n) and not no_real_name(n) and (i == 0 or n.lower() not in AGENTS)
                        and not is_product(n, words)):
                    found[n.lower()] = n
    if not found:
        return None
    best = max(found.values(), key=len)                      # "Amna" and "Amna Mulla" are the same person
    return best if all(set(k.split()) <= set(best.lower().split()) for k in found) else None


THEIR = r"\b(?:[Tt]heir|[Hh]is|[Hh]er|[Cc]ustomer['’]s) (?:full |own |complete )?"
# "provided his delivery address at Binghatti Corner, JVC, apartment 1919, and his ..." / "their address (Comb 38, Villa 2)"
ADDRESS = re.compile(THEIR + r"(?:[A-Z][a-z]+ )?(?:delivery |shipping |home |office |full )*address,? ?"
                     r"(?:\((?P<a>[^()\n]{6,200})\)|(?:as|at|is|in|:) ?(?P<b>[^\n;]{6,250}))")
# where the address ends and the sentence goes on
ADDRESS_END = re.compile(r"\.(?:\s|$)|,? (?:and|but|while|then|which|who|where|with|along with|for|to|via|before|after|on|"
                         r"because|so|noting|indicating|received|once|from|along|during|under)\b|,? (?!building|opposite|parking)[a-z]+ing\b|"
                         r"[,(] ?(?:the|their|his|her|contact|phone|cash|paying|an?)\b|\(")
EMAIL = re.compile(THEIR + r"(?:e-?mail|mail)(?: address| id)?,? ?(?:\(|as |is |: ?)?([\w.+-]+@[\w-]+(?:\.[\w-]+)+)")
# "their contact number 050...", "his second number (050...)", "gave another number: 050..." (QA FIX F4)
OTHER = r"(?:alternative|alternate|second|secondary|other|additional|different)"
PHONE2 = re.compile(r"(?:" + THEIR + r"(?:UAE |local )?(?:" + OTHER + r" )?(?:contact|phone|mobile|telephone)(?: number)?"
                    r"|(?:" + THEIR + r"|\ban? )" + OTHER + r" (?:contact |phone |mobile |telephone |WhatsApp )?number"
                    r"|\banother (?:contact |phone |mobile |telephone |WhatsApp )?number)"
                    r",? ?(?:\(|as |is |: ?)?(\+?\d[\d ()-]{6,16}\d)")

# QA FIX F3: who gives the number / mail id / address? "The agent shared their contact number 050..." = ours.
US = r"(?:agents?|team|staff|representative|store|shop|seller|driver|courier|company)"
VERB = r"(?:(?:also|then|later|again|further) )?(?:[a-z]+ed|gave|sent|told|said|is|was|were|will|gives|sends|shares|provides)\b"
# the last one of these before the detail is the one who does it. "asked the agent and shared their ..." = the customer
WHO = re.compile(r"\b(?P<us>" + US + r")(?:,? \(?[A-Z][\w'-]*\)?,?){0,2} " + VERB +
                 r"|\b(?:[Cc]ustomer|[Ss]?[Hh]e|[Bb]uyer|[Cc]lient)\b|(?:^|, |\band )[A-Z][\w'-]+ (?=" + VERB + r")")
GIVES = re.compile(r"\b(?:shar|provid|giv|gave|sen[dt]|offer|forward|suppl|mention|stat|list|includ|leav|left)", re.I)
SIDE = re.compile(r"\b(?:[Aa]fter|[Ww]hen|[Oo]nce|[Aa]s|[Ss]ince|[Bb]ecause|[Ww]hile|[Bb]efore|[Ii]f) [^,;]*,")     # "after the agent confirmed the price,"


def given_by_us(chat, m):
    """True when the agent (or driver ...) gives this detail in the sentence, so it is not the customer's."""
    if re.match(r"customer", m.group(0), re.I):              # "the customer's address" says whose it is
        return False
    before = SIDE.sub(" ", re.split(r"[.;!?\]]\s", chat[:m.start()])[-1])
    last = None
    for last in WHO.finditer(before):
        pass
    return bool(last and last.group("us") and GIVES.search(before[last.start():]))


def details_in(all_time):
    """{"address_line", "email", "phone2"} that the customer gave in the chats (the latest one); only what is found."""
    found = {}
    for chat in wa_repeats.entries(all_time):
        if NOT_A_PERSON.search(chat):
            continue
        for m in ADDRESS.finditer(chat):
            if given_by_us(chat, m):
                continue
            a = m.group("a") or ADDRESS_END.split(m.group("b"))[0]
            a = a.strip(" ,.'\"‘’“”")
            # an address has a number or at least two parts ("Dubai" alone or "a hotel" is not one)
            if len(a) >= 6 and re.search(r"\d|,", a) and re.search(r"[^\W\d_]{3}", a) and "http" not in a:
                found["address_line"] = a
        for m in EMAIL.finditer(chat):
            if "fragrantsouq" not in m.group(1).lower() and not given_by_us(chat, m):
                found["email"] = m.group(1).lower()
        for m in PHONE2.finditer(chat):
            if not given_by_us(chat, m):
                found["phone2"] = m.group(1)
    return found


# ============================================================ SECTION 2: save
def give_name(cur, cid, all_time, profile=None, words=None):
    """Puts a name on the customer when they have no real one: the WhatsApp profile name from the bot, else the name in
    their chats. Returns (old name, new name), or None when nothing was changed. cur = RealDictCursor."""
    cur.execute("SELECT name FROM crm.customers WHERE id = %s FOR UPDATE", (cid,))
    r = cur.fetchone()
    if not r or not no_real_name(r["name"]):
        return None
    new = profile.strip()[:200] if profile and not no_real_name(profile) else name_in(all_time, words or product_words(cur))
    if not new:
        return None
    cur.execute("""SELECT 1 FROM ops.audit_log WHERE table_name = 'crm.customers' AND record_id = %s AND action = 'update'
                      AND new_values->>'name' IS NOT NULL LIMIT 1""", (str(cid),))
    if cur.fetchone():                                       # somebody chose this name (Edit name)
        return None
    if not audit.write(cur, "crm.customers", cid, {"name": r["name"]}, {"name": new}, by=BY):
        return None                                          # without the history row an Airtable copy would undo it
    cur.execute("UPDATE crm.customers SET name = %s, updated_at = now() WHERE id = %s", (new, cid))
    return r["name"], new


def give_details(cur, cid, all_time):
    """Fills the EMPTY address / mail id / contact number 2 of a customer who was made from a WhatsApp message.
    Returns the names of the filled details."""
    from newdb import phone_e164                             # here = no import loop
    cur.execute("""SELECT phone_e164, phone2_e164, email::text AS email, address_line, created_by
                     FROM crm.customers WHERE id = %s FOR UPDATE""", (cid,))
    r = cur.fetchone()
    if not r or r["created_by"] != BY:
        return []
    d = details_in(all_time)
    new = {k: d[k] for k in ("address_line", "email") if d.get(k) and not r[k]}
    if new.get("email"):                                     # QA FIX F6: not the mail id of another customer
        cur.execute("SELECT 1 FROM crm.customers WHERE lower(email::text) = %s AND id <> %s LIMIT 1", (new["email"], cid))
        if cur.fetchone():
            print(f"[WHATSAPP] customer {cid}: mail id not added, another customer already has it", flush=True)
            del new["email"]
    phone2 = phone_e164(d["phone2"]) if d.get("phone2") and not r["phone2_e164"] else None
    if phone2 and phone2 != r["phone_e164"]:
        cur.execute("SELECT 1 FROM crm.customers WHERE phone_e164 = %s OR phone2_e164 = %s LIMIT 1", (phone2, phone2))
        if not cur.fetchone():                               # not the number of another customer
            new["phone2_e164"] = phone2
    if new:
        cur.execute("UPDATE crm.customers SET " + ", ".join(f"{k} = %({k})s" for k in new) +
                    ", updated_at = now() WHERE id = %(id)s", {**new, "id": cid})
        audit.write(cur, "crm.customers", cid, {k: r[k] for k in new}, new, by=BY)
    return sorted(new)


def fill_names(cur):
    """All WhatsApp customers saved before (/whatsapp-names/test and /run). Returns the report."""
    cur.execute("""SELECT c.id, c.name, string_agg(l.all_time_summary, E'\\n\\n' ORDER BY l.id) AS chats
                     FROM crm.leads l JOIN crm.customers c ON c.id = l.customer_id
                    WHERE l.source = 'whatsapp' GROUP BY c.id, c.name ORDER BY c.id""")
    rows = [r for r in cur.fetchall() if no_real_name(r["name"])]
    named, words = [], product_words(cur)
    for r in rows:
        got = name_in(r["chats"], words) and give_name(cur, r["id"], r["chats"], words=words)      # only then ask the database
        if got:
            named.append({"customer": r["id"], "old_name": got[0], "new_name": got[1]})
    return {"whatsapp_customers_without_a_real_name": len(rows), "names_found_in_the_chats": len(named),
            "still_without_a_name": len(rows) - len(named), "names": named}
