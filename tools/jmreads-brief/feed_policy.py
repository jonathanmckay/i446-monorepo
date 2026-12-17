"""jm reads feed policy: what the card feed hides, and how many cards one
source may show in a day. Stdlib only; the one place these rules live.

2026-12-17, JM: "remove cal goals and vocab" and "limit all cards".

Readers call apply() on their stories (vault-mobile GET /brief does; the
desktop reader tools/personal-dashboard/jmreads_stories.py can with one
line). Writers that pick or rank their own items read cap_for() so the cut
is made where the ranking is: techmeme_brief.py (TOP_N) and letters.py.
Nothing here touches files: a hidden or capped item stays in its story file,
and /brief/feedback still accepts a vote on it.

Before this, only some writers had a cap, each its own: Techmeme 25, vocab 8,
Today 3 items, the x953 brief 5 / 10 / 3 by construction (it has run to 14);
Letters and both readers had none.
"""
from __future__ import annotations

# Story sources the feed no longer shows. 中文词汇 = vocab_card.py, retired
# 2026-12-17 (the words are headed for Anki); this hides vocab-*.json files
# already written.
# Today = today_card.py, cut the same week (JM in /1hcmc: "Cut the today
# card", after 7 thumbs-down and no thumbs-up).
HIDDEN_SOURCES = frozenset({"中文词汇", "Today"})
# Items cut from a source, by title prefix: the Calendar and Goals items in
# today-*.json files written before today_card.py went weather-only. Safe to
# empty once those files are older than the feed window (a week).
HIDDEN_ITEM_PREFIXES = {"Today": ("Calendar ·", "Goals ·")}
# The cap: cards per source per day, for every source. A source is what the
# card's header names: the section name (财新, Stratechery, ...), else the
# story's source.
CARDS_PER_SOURCE_PER_DAY = 10
# Per-source exceptions to the default, e.g. {"Techmeme": 15}.
CARD_CAPS: dict = {}


def cap_for(source: str) -> int:
    return max(0, int(CARD_CAPS.get(source, CARDS_PER_SOURCE_PER_DAY)))


def apply(stories: list) -> list:
    """`stories` (dicts with source, date, sections[{name, items[{title}]}])
    in display order, minus hidden sources and items, each source cut to its
    first cap_for() cards of the day. Sections left empty are dropped; the
    input is not modified."""
    shown: dict = {}
    out = []
    for st in stories:
        source = str(st.get("source") or "")
        if source in HIDDEN_SOURCES:
            continue
        legacy = tuple(HIDDEN_ITEM_PREFIXES.get(source, ()))
        sections = []
        for sec in st.get("sections") or []:
            outlet = str(sec.get("name") or "") or source
            slot, cap = (st.get("date"), outlet), cap_for(outlet)
            items = []
            for it in sec.get("items") or []:
                if legacy and str(it.get("title") or "").startswith(legacy):
                    continue
                if shown.get(slot, 0) >= cap:
                    break
                shown[slot] = shown.get(slot, 0) + 1
                items.append(it)
            if items:
                sections.append({**sec, "items": items})
        out.append({**st, "sections": sections})
    return out
