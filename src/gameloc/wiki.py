"""Glossary candidates from a MediaWiki XML dump (Fandom ``Special:Export``, a WikiTeam3 ``--xml --curonly``
dump or a Fandom database dump): one row per article with its kind (character, race, item, location, skill,
enemy, term), categories, Japanese name, gender and first sentence, and whether the glossary has it yet."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .glossary import Glossary

# First match wins: races before characters ("Yamato people"), enemies before characters ("Boss characters").
KINDS = (
    ("race", r"\brac(e|es)\b|species|tribe|clan|famil(y|ies)|bloodline|kin\b|ethnic"),
    ("enemy", r"enem|monster|boss|bestiar|creature"),
    ("character", r"character|people|person|npc|protagonist|antagonist|villain|cast\b|hero"),
    ("item", r"item|weapon|armou?r|equipment|accessor|consumable|material|gear|key item|treasure"),
    ("location", r"location|place|cit(y|ies)|town|village|region|countr|nation|map|dungeon|area|realm|world"),
    ("skill", r"skill|abilit|spell|magic|technique|\barts?\b|attack|combo|talent"),
    ("term", r"term|lore|organi[sz]ation|title|rank|faction|god|deit|event|mechanic"),
)
_SKIP_TITLE = re.compile(r"/|\(disambiguation\)|^list of|gallery|^main page$", re.I)
_SKIP_CATEGORY = re.compile(r"disambiguation|stub|images?\b|videos?\b|music|soundtrack|episode|chapter|staff|"
                            r"voice act|real[- ]world|merchandise|community|templates?", re.I)
_CATEGORY = re.compile(r"\[\[\s*Category\s*:\s*([^\]|]+)", re.I)
_INFOBOX = re.compile(r"\{\{\s*([^{}|\n]+)")
_FIELD = r"^\s*\|\s*(?:{names})\s*=\s*([^\n|}}]+)"
_JA = re.compile(_FIELD.format(names="japanese|kanji|jp|ja|jpname|japanese_name|name_jp|jname"), re.I | re.M)
_GENDER = re.compile(_FIELD.format(names="gender|sex"), re.I | re.M)


def _plain(wikitext: str) -> str:
    """First sentence of the article body, markup removed."""
    text = re.sub(r"\{\{[^{}]*\}\}", "", wikitext)
    text = re.sub(r"\{\{[^{}]*\}\}", "", text)  # nested templates, one more level
    text = re.sub(r"<ref[^>]*/>|<ref.*?</ref>|<[^>]+>|\[\[(?:File|Image|Category):[^\]]*\]\]", "", text, flags=re.S)
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", text)
    text = re.sub(r"\[https?://\S+ ([^\]]*)\]", r"\1", text)
    text = re.sub(r"'{2,}", "", text)
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith(("{", "|", "!", "=", "*", "#", ":", "__")):
            return re.split(r"(?<=[.!?])\s", line, maxsplit=1)[0][:300]
    return ""


def kind_of(categories: list[str], templates: list[str]) -> str | None:
    """``None``: not a game article (disambiguation, media, staff...)."""
    if any(_SKIP_CATEGORY.search(c) for c in categories):
        return None
    for names in (categories, templates):
        for kind, pattern in KINDS:
            if any(re.search(pattern, name, re.I) for name in names):
                return kind
    return "term"


def pages(path: Path) -> Iterator[dict[str, Any]]:
    """Main-namespace, non-redirect articles with the text of their last revision."""
    title = ns = text = ""
    redirect = False
    for _, elem in ET.iterparse(path, events=("end",)):
        tag = elem.tag.rsplit("}", 1)[-1]
        if tag == "title":
            title = elem.text or ""
        elif tag == "ns":
            ns = elem.text or ""
        elif tag == "redirect":
            redirect = True
        elif tag == "text":
            text = elem.text or ""  # revisions come oldest first: the last one wins
        elif tag == "page":
            if ns == "0" and not redirect and not _SKIP_TITLE.search(title):
                yield {"title": title, "text": text}
            title = ns = text = ""
            redirect = False
            elem.clear()


def candidates(dumps: list[Path], glossary: Glossary | None) -> list[dict[str, Any]]:
    known: set[str] = set()
    if glossary:
        for term in glossary.terms:
            known.update(name.casefold() for name in (term.source, term.key, *term.aliases))
    rows = []
    for dump in dumps:
        for page in pages(dump):
            text = page["text"]
            categories = [c.strip() for c in _CATEGORY.findall(text)]
            kind = kind_of(categories, [t.strip() for t in _INFOBOX.findall(text)[:3]])
            if kind is None:
                continue
            row: dict[str, Any] = {"source": page["title"], "kind": kind, "categories": categories}
            for key, pattern in (("ja", _JA), ("gender", _GENDER)):
                match = pattern.search(text)
                value = re.sub(r"\{\{[^{}]*\}\}|<[^>]+>|\[\[|\]\]|'{2,}", "", match.group(1)).strip() if match else ""
                if value:
                    row[key] = value
            row["summary"] = _plain(text)
            row["in_glossary"] = bool(glossary) and (page["title"].casefold() in known
                                                     or row.get("ja", "").casefold() in known)
            rows.append(row)
    return rows


def summary(rows: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    total, found = Counter(r["kind"] for r in rows), Counter(r["kind"] for r in rows if r["in_glossary"])
    return {kind: {"articles": total[kind], "in_glossary": found[kind], "missing": total[kind] - found[kind]}
            for kind, _ in sorted(total.items(), key=lambda item: -item[1])}


if __name__ == "__main__":  # self-check on a tiny dump
    import tempfile

    sample = """<mediawiki xmlns="http://www.mediawiki.org/xml/export-0.11/">
<page><title>Kuon</title><ns>0</ns><revision><text>{{Infobox character
| japanese = クオン
| gender = Female
}}
'''Kuon''' is a [[Tuskur]] girl. She travels.
[[Category:Characters]]</text></revision></page>
<page><title>Yamato</title><ns>0</ns><revision><text>An empire. [[Category:Locations]]</text></revision></page>
<page><title>Old</title><ns>0</ns><redirect title="Kuon"/><revision><text>#REDIRECT [[Kuon]]</text></revision></page>
<page><title>Kuon/Gallery</title><ns>0</ns><revision><text>x</text></revision></page>
<page><title>Category:Characters</title><ns>14</ns><revision><text>x</text></revision></page>
<page><title>Kamunagi</title><ns>0</ns><revision><text>An order. [[Category:Tribes]]</text></revision></page>
</mediawiki>"""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "dump.xml"
        path.write_text(sample, encoding="utf-8")
        got = {r["source"]: r for r in candidates([path], None)}
    assert set(got) == {"Kuon", "Yamato", "Kamunagi"}, got
    assert (got["Kuon"]["kind"], got["Kuon"]["ja"], got["Kuon"]["gender"]) == ("character", "クオン", "Female")
    assert got["Kuon"]["summary"] == "Kuon is a Tuskur girl.", got["Kuon"]["summary"]
    assert got["Yamato"]["kind"] == "location" and got["Kamunagi"]["kind"] == "race"
    print("ok")
