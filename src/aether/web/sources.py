"""M34: reading three more sources' answers (the Stanford Encyclopedia, iNaturalist, Wikidata).

Pure functions from a response body to plain data, so they can be tested without the network.
"""

from __future__ import annotations

import re
from html import unescape

from ..network.gateway import _Text

SEP_HOST = "plato.stanford.edu"
INAT_HOST = "api.inaturalist.org"
PHOTO_HOSTS = ("inaturalist-open-data.s3.amazonaws.com", "static.inaturalist.org")
WIKIDATA_HOST = "www.wikidata.org"
# kinds of Wikidata values worth telling; identifiers, media and links are left out
FACT_TYPES = ("wikibase-item", "time", "quantity", "string", "monolingualtext")
# bookkeeping, not facts about the thing: Commons pages and categories, "described by source", main category
SKIP_PROPS = {"P373", "P935", "P1472", "P1343", "P910", "P1424", "P7084", "P1612", "P8989", "P2184"}
LICENSES = "cc0,cc-by,cc-by-sa,cc-by-nc,cc-by-nc-sa,cc-by-nd,cc-by-nc-nd"


def _text(html: str) -> str:
    parser = _Text()
    parser.feed(html)
    lines = [" ".join(line.split()) for line in "".join(parser.parts).splitlines()]
    return "\n".join(line for line in lines if line)


# ---------------------------------------------------------------- the Stanford Encyclopedia of Philosophy

def sep_hits(html: str, limit: int = 6) -> list[dict]:
    """Entries on a searcher.py page: slug, title and a snippet."""
    found: dict[str, dict] = {}
    marks = list(re.finditer(r'entry=/entries/([a-z0-9-]+)/[^"]*"[^>]*>(.*?)</a>', html, re.S))
    for i, mark in enumerate(marks):
        slug = mark.group(1)
        title = " ".join(unescape(re.sub(r"<[^>]+>", "", mark.group(2))).split())
        if slug in found or not title or title.startswith("http"):
            continue
        end = next((m.start() for m in marks[i + 1:] if m.group(1) != slug), len(html))
        snippet = " ".join(unescape(re.sub(r"<!--.*?-->|<[^>]+>", " ", html[mark.end():end], flags=re.S)).split())
        snippet = snippet.replace(f"https://plato.stanford.edu/entries/{slug}/", "").strip()
        found[slug] = {"slug": slug, "title": title[:200], "snippet": snippet[:240]}
        if len(found) >= limit:
            break
    return list(found.values())


def sep_entry(html: str) -> tuple[str, str]:
    """(title, text): the preamble and the main text, without the contents list or the bibliography."""
    title = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S)
    title = " ".join(unescape(re.sub(r"<[^>]+>", "", title.group(1))).split()) if title else ""
    start = html.find('id="preamble"')
    if start < 0:
        return title, ""
    end = html.find('id="bibliography"', start)
    body = html[start:end if end > 0 else len(html)]
    toc, main = body.find('id="toc"'), body.find('id="main-text"')
    if 0 <= toc < main:
        body = body[:toc] + "<div " + body[main:]
    return title, _text("<div " + body)


# ---------------------------------------------------------------- iNaturalist

def inat_observations(data: dict) -> list[dict]:
    """Research-grade observations with a licensed photo, in plain fields."""
    out = []
    for o in data.get("results") or []:
        photos = [p for p in o.get("photos") or [] if p.get("license_code") and p.get("url")]
        taxon = o.get("taxon") or {}
        if not photos or not taxon.get("name") or not isinstance(o.get("id"), int):
            continue
        photo = photos[0]
        common = taxon.get("preferred_common_name") or ""
        out.append({
            "id": o["id"], "name": taxon["name"], "common": common,
            "title": f"{common} ({taxon['name']})" if common else taxon["name"],
            "observed": str(o.get("observed_on") or "")[:10], "place": str(o.get("place_guess") or "")[:120],
            "description": " ".join(str(o.get("description") or "").split())[:400],
            "photo": re.sub(r"/square\.(jpe?g|png)", r"/medium.\1", photo["url"]),
            "license": f"{photo.get('attribution') or ''} [{photo['license_code']}]"[:200],
            "url": f"https://www.inaturalist.org/observations/{o['id']}"})
    return out


def is_picture(data: bytes) -> bool:
    return data.startswith(b"\xff\xd8\xff") or data.startswith(b"\x89PNG\r\n\x1a\n")


# ---------------------------------------------------------------- Wikidata

def wikidata_hits(data: dict) -> list[dict]:
    return [{"id": h["id"], "label": str(h.get("label") or h["id"])[:120],
             "description": str(h.get("description") or "")[:200]}
            for h in data.get("search") or [] if re.fullmatch(r"Q\d+", str(h.get("id", "")))]


def _label(entity: dict) -> str:
    labels = entity.get("labels") or {}
    for lang in ("zh-tw", "zh-hant", "zh", "en"):
        if lang in labels:
            return labels[lang]["value"]
    return next((v["value"] for v in labels.values()), "")


def wikidata_claims(entity: dict, most: int = 25) -> tuple[list[tuple[str, list]], set[str]]:
    """[(property id, [values])], and the ids whose labels are needed (properties and items)."""
    facts, wanted = [], set()
    for prop, claims in (entity.get("claims") or {}).items():
        if prop in SKIP_PROPS:
            continue
        values = []
        for claim in claims:
            snak = claim.get("mainsnak") or {}
            if snak.get("snaktype") != "value" or snak.get("datatype") not in FACT_TYPES:
                continue
            if claim.get("rank") == "deprecated":
                continue
            value = (snak.get("datavalue") or {}).get("value")
            kind = snak["datatype"]
            if kind == "wikibase-item" and isinstance(value, dict) and value.get("id"):
                values.append(("item", value["id"]))
                wanted.add(value["id"])
            elif kind == "time" and isinstance(value, dict):
                stamp = str(value.get("time", ""))
                precision = int(value.get("precision", 11))
                match = re.match(r"([+-])(\d+)-(\d\d)-(\d\d)", stamp)
                if match:
                    year = int(match.group(2)) * (-1 if match.group(1) == "-" else 1)
                    text = (f"{year}" if precision <= 9 else f"{year}-{match.group(3)}" if precision == 10
                            else f"{year}-{match.group(3)}-{match.group(4)}")
                    values.append(("text", text + (" BCE" if year < 0 and "BCE" not in text else "")))
            elif kind == "quantity" and isinstance(value, dict):
                amount = str(value.get("amount", "")).lstrip("+")
                unit = str(value.get("unit", ""))
                unit_id = unit.rsplit("/", 1)[-1] if unit.startswith("http") else ""
                if unit_id:
                    wanted.add(unit_id)
                values.append(("quantity", (amount, unit_id)))
            elif kind == "monolingualtext" and isinstance(value, dict):
                values.append(("text", str(value.get("text", ""))[:120]))
            elif kind == "string" and isinstance(value, str):
                values.append(("text", value[:120]))
            if len(values) >= 3:
                break
        if values:
            facts.append((prop, values))
            wanted.add(prop)
        if len(facts) >= most:
            break
    return facts, wanted


def wikidata_page(entity: dict, facts: list[tuple[str, list]], labels: dict[str, str]) -> tuple[str, list]:
    """The entity as lines of facts; and the facts as (property, value) pairs for the knowledge map."""
    pairs = []
    for prop, values in facts:
        shown = []
        for kind, value in values:
            if kind == "item":
                if value in labels:
                    shown.append(labels[value])
            elif kind == "quantity":
                amount, unit = value
                shown.append(f"{amount} {labels.get(unit, '')}".strip())
            else:
                shown.append(value)
        if shown and prop in labels:
            pairs += [(labels[prop], v) for v in shown]
    name = _label(entity)
    description = ((entity.get("descriptions") or {}).get("zh-tw") or (entity.get("descriptions") or {}).get("en")
                   or {}).get("value", "")
    lines = [f"{name}" + (f" ({description})" if description else "")]
    lines += [f"- {p}: {v}" for p, v in pairs]
    return "\n".join(lines), pairs


def labels_of(data: dict) -> dict[str, str]:
    return {key: _label(entity) for key, entity in (data.get("entities") or {}).items() if _label(entity)}
