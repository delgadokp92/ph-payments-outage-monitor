"""Public information protocol (docs/public-information-protocol.md), as code.

`check` rejects public text that breaks the rules; `template` writes safe fallback text from the evidence
alone. Change this file together with the protocol document.
"""
from __future__ import annotations

import re

LEVELS = {
    # level: (icon, EN label, FIL label, rank: higher = stronger signal)
    "confirmed_official": ("🔴", "Confirmed by the institution", "Kinumpirma ng institusyon", 4),
    "in_news": ("🟠", "Reported in the news", "Iniulat sa balita", 3),
    "user_reports": ("🟠", "Users are reporting problems", "May mga nag-uulat ng problema", 2),
    "site_unreachable": ("🟡", "Website not responding", "Hindi tumutugon ang website", 1),
    "maintenance": ("🗓️", "Scheduled maintenance", "Nakatakdang maintenance", 0),
    # Internal name "resolved", but we never say it's fixed: an alert ends when its signals stop.
    "resolved": ("⏹️", "Alert ended", "Tapos na ang alerto", -1),
    "false_alarm": ("⚪", "False alarm", "Maling alerto", -2),
}

SAFETY_LINE = {
    "en": "Never share your OTP, PIN or password with anyone, including accounts that reply to your complaint.",
    "fil": "Huwag ibigay ang iyong OTP, PIN o password kaninuman, pati sa mga account na sumasagot sa reklamo mo.",
}

HEADLINE_MAX, BODY_MAX = 90, 600

# Financial-health words, blame, alarm. Service problems only (protocol section 4).
_BANNED = re.compile(
    r"bankrupt|insolven|collaps|closing (down|its doors)|shut(ting)? down (the|its) (bank|operations)|"
    r"\bunsafe\b|not safe|at risk|bank run|lost (all )?(their|your|people'?s) (money|savings)|"
    r"\bmassive\b|\bchaos\b|\bpanic\b|hack(ed|ers?)\b|cyber ?attack|"
    r"nalugi|magsasara|bangkarote|withdraw (all|your)|move your (money|funds)|close your account",
    re.I,
)
_HANDLE = re.compile(r"(?<![\w.])@\w{2,}")
_LONG_NUMBER = re.compile(r"\d[\d\s-]{6,}\d")  # account / phone / reference numbers
_URL = re.compile(r"https?://|www\.", re.I)


def check(headline: str, body: str) -> list[str]:
    """Problems with one public text; an empty list means it may be published."""
    problems = []
    if not headline.strip() or not body.strip():
        problems.append("empty")
    if len(headline) > HEADLINE_MAX:
        problems.append(f"headline longer than {HEADLINE_MAX}")
    if len(body) > BODY_MAX:
        problems.append(f"body longer than {BODY_MAX}")
    for name, rx in (("banned wording", _BANNED), ("handle", _HANDLE), ("long number", _LONG_NUMBER),
                     ("link", _URL)):
        if rx.search(headline) or rx.search(body):
            problems.append(name)
    if "!" in headline + body:
        problems.append("exclamation mark")
    if re.search(r"\b[A-Z]{5,}\b", headline + " " + body.replace("PESONet", "").replace("InstaPay", "")):
        problems.append("all caps")
    return problems


def scrub(text: str) -> str:
    """For AI per-item summaries (operator view): drop handles, long numbers and links."""
    text = _HANDLE.sub("[someone]", text)
    text = _LONG_NUMBER.sub("[number]", text)
    return re.sub(r"https?://\S+", "[link]", text).strip()


CHANNEL_WORDS = {
    "en": {"app": "the mobile app", "online_banking": "online banking", "transfers": "transfers",
           "instapay": "InstaPay", "pesonet": "PESONet", "qrph": "QR Ph payments", "atm": "ATMs",
           "cards": "cards", "bills": "bills payment", "cash_in_out": "cash-in / cash-out", "other": "services"},
    "fil": {"app": "ang mobile app", "online_banking": "online banking", "transfers": "mga transfer",
            "instapay": "InstaPay", "pesonet": "PESONet", "qrph": "QR Ph", "atm": "mga ATM",
            "cards": "mga card", "bills": "bayad sa bills", "cash_in_out": "cash-in / cash-out",
            "other": "mga serbisyo"},
}


def _channels(ev: dict, lang: str) -> str:
    chans = [c for c, _ in sorted((ev.get("channels") or {}).items(), key=lambda kv: -kv[1])][:2]
    words = [CHANNEL_WORDS[lang].get(c, c) for c in chans]
    if not words:
        return CHANNEL_WORDS[lang]["other"]
    return (" and " if lang == "en" else " at ").join(words)


def template(level: str, name: str, ev: dict, since_pht: str) -> dict:
    """Plain, rule-safe text from the evidence alone (used when AI is off or its text fails `check`)."""
    n1 = ev.get("reports_1h", 0)
    ch_en, ch_fil = _channels(ev, "en"), _channels(ev, "fil")
    if level == "confirmed_official":
        en = (f"{name} reports a problem", f"{name} posted a notice about a service problem affecting {ch_en}, "
              f"first seen at {since_pht}. Follow {name}'s official channels for updates.")
        fil = (f"May abiso ang {name} tungkol sa problema", f"Nag-post ang {name} ng abiso tungkol sa problema sa "
               f"{ch_fil}, unang nakita {since_pht}. Sundan ang opisyal na channels ng {name} para sa update.")
    elif level == "in_news":
        en = (f"News reports a problem at {name}", f"News outlets report a service problem at {name} affecting "
              f"{ch_en}, first seen at {since_pht}. {name} has not posted a notice that we have seen.")
        fil = (f"May balita tungkol sa problema sa {name}", f"May mga balitang nag-uulat ng problema sa {name} "
               f"({ch_fil}), unang nakita {since_pht}. Wala pa kaming nakitang abiso mula sa {name}.")
    elif level == "user_reports":
        en = (f"Users report problems with {name}", f"{n1} people posted about problems with {name} in the last "
              f"hour, mostly about {ch_en}, well above normal. This is not confirmed by {name}.")
        fil = (f"May mga nag-uulat ng problema sa {name}", f"{n1} tao ang nag-post tungkol sa problema sa {name} "
               f"sa nakaraang oras, karamihan tungkol sa {ch_fil}. Hindi pa ito kinukumpirma ng {name}.")
    elif level == "site_unreachable":
        en = (f"{name} website not responding", f"Our checks could not reach {name}'s website since {since_pht}. "
              "This may or may not affect the app and transfers.")
        fil = (f"Hindi tumutugon ang website ng {name}", f"Hindi maabot ng aming pagsusuri ang website ng {name} "
               f"mula {since_pht}. Maaaring apektado o hindi ang app at mga transfer.")
    elif level == "maintenance":
        en = (f"{name}: scheduled maintenance", f"{name} posted a scheduled maintenance notice affecting {ch_en}. "
              "Check their notice for the exact times.")
        fil = (f"{name}: nakatakdang maintenance", f"Nag-post ang {name} ng abiso ng maintenance para sa {ch_fil}. "
               "Tingnan ang kanilang abiso para sa eksaktong oras.")
    elif level == "false_alarm":
        en = (f"{name}: false alarm", ev.get("correction") or "We checked, and this alert was wrong.")
        fil = (f"{name}: maling alerto", ev.get("correction") or "Sinuri namin at mali ang alertong ito.")
    else:  # resolved = alert ended. Say why it ended; never claim the problem is fixed unless quoting them.
        why = ev.get("resolved_reason", "")
        en_why, fil_why = {
            "restored_notice": (f"The alert ended because {name} or a news outlet said service is back.",
                                f"Natapos ang alerto dahil sinabi ng {name} o ng isang balita na bumalik na ang serbisyo."),
            "website_back": (f"The alert ended because {name}'s website is answering our checks again.",
                             f"Natapos ang alerto dahil sumasagot na ulit ang website ng {name} sa aming pagsusuri."),
            "reports_normal": (f"The alert ended because problem reports about {name} went back down.",
                               f"Natapos ang alerto dahil bumaba na ang dami ng ulat ng problema tungkol sa {name}."),
        }.get(why, (f"The alert ended because we stopped seeing new reports, notices or news about {name}.",
                    f"Natapos ang alerto dahil wala na kaming nakitang bagong ulat, abiso o balita tungkol sa {name}."))
        en = (f"{name}: alert ended", en_why + " This does not confirm the problem is fully fixed. "
              "If you still have a problem, contact them directly.")
        fil = (f"{name}: tapos na ang alerto", fil_why + " Hindi nito kinukumpirma na ganap nang naayos ang "
               "problema. Kung may problema ka pa rin, direktang kontakin sila.")
    return {"headline_en": en[0], "body_en": en[1], "headline_fil": fil[0], "body_fil": fil[1]}
