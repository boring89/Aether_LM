"""The knowledge map in Aether's days (M31).

Whatever Aether reads, looks at, draws, makes or tries out waits in ``inner["to_map"]`` (``_met``). In its sleep
the ``map`` step hands up to ``map_batch`` of them to the model at once, which names their concepts and the
links between them (``MAP_PROMPT``), and they go onto the map (``Knowledge.Add``). One model call per sleep,
none while awake. Without the Knowledge component, nothing waits and the step is skipped.

M34: with the web, each map step also looks one of the new concepts up on Wikidata and puts what Wikidata
says of it onto the map as links (kind "wikidata"), so the map holds checked facts beside its own readings.
"""

from __future__ import annotations

import re

from aether.knowledge.store import MAP_PROMPT, key_of, parse_map

KIND_WORD = {"read": "read", "looked": "looked at a picture", "drew": "drew", "made": "wrote a program",
             "experiment": "did an experiment", "heard": "listened to a sound", "composed": "composed a tune",
             "watched": "watched a video"}


class KnowingMixin:
    map_batch = 8
    map_queue = 40
    facts_tries = 4  # 12-16: concepts tried on Wikidata per map step, until one gives facts

    def _met(self, kind: str, title: str, text: str) -> None:
        """Something to put on the knowledge map in the next sleep."""
        if not self._can("Knowledge.Add"):
            return
        entry = {"time": self.clock(), "kind": kind, "title": str(title)[:160], "text": str(text)[:500]}
        self.inner["to_map"] = (self.inner["to_map"] + [entry])[-self.map_queue:]

    def map_step(self) -> dict | None:
        """The sleep's ``map`` step: the waiting things, their concepts and links, onto the map."""
        batch = self.inner["to_map"][:self.map_batch]
        if not batch or self.model is None or not self._can("Knowledge.Add"):
            return None
        listing = "\n".join(f"{i}. ({KIND_WORD.get(e['kind'], e['kind'])}) «{e['title']}»: {e['text'][:350]}"
                            for i, e in enumerate(batch, 1))
        try:
            reply = self.model.chat([{"role": "system", "content": MAP_PROMPT},
                                     {"role": "user", "content": listing}])
        except Exception:  # noqa: BLE001 - no model tonight: they wait for the next sleep
            return None
        text = re.sub(r"<think>.*?</think>", "", reply.content or "", flags=re.S)
        concepts, links = parse_map(self._hant(text), len(batch))
        added = {"things": 0, "concepts": 0, "links": 0}
        left = list(links)  # a link goes with the first thing that names one of its ends
        for index, entry in enumerate(batch, 1):
            names = concepts.get(index) or []
            if not names:
                continue
            keys = {key_of(n) for n in names}
            mine = [link for link in left if key_of(link[0]) in keys or key_of(link[2]) in keys]
            left = [link for link in left if link not in mine]
            result = self.request("Knowledge.Add", {"kind": entry["kind"], "title": entry["title"],
                                                    "concepts": names, "links": [list(l) for l in mine],
                                                    "time": float(entry["time"])}).wait(30)
            if getattr(result, "ok", False):
                added["things"] += 1
                added["concepts"] += result.value.get("concepts", 0)
                added["links"] += result.value.get("links", 0)
        # a reply with nothing usable is not retried; 12-13: by identity, since the background lane may have
        # added to the queue meanwhile and its cap may have pushed some of the batch out
        self.inner["to_map"] = [e for e in self.inner["to_map"] if not any(e is b for b in batch)]
        if added["concepts"]:
            added["facts"] = self._check_facts([(n, batch[i - 1]["title"]) for i, names in concepts.items()
                                                if 1 <= i <= len(batch) for n in names])
        return added

    def _check_facts(self, met: list[tuple[str, str]]) -> int:
        """M34: a concept met today, looked up on Wikidata; its facts go onto the map. How many links.

        12-16: up to ``facts_tries`` concepts are tried, in turn, until one gives facts. Most of her concepts are
        named in Traditional Chinese, and Wikidata has no Chinese label for many of them (後設研究, 完全彈性碰撞,
        黨員直選 found nothing in zh, zh-tw or zh-hant), so trying only the first left 0 facts at six sleeps
        running. Names with an English part in brackets go first, since those search best."""
        if not self._can("Web.Search"):
            return 0
        fresh, seen = [], set()
        for name, title in met:
            key = key_of(name)
            if key not in self.inner.setdefault("facts_checked", []) and key not in seen:
                seen.add(key)
                fresh.append((name, title))
        fresh.sort(key=lambda pair: not re.search(r"\(([A-Za-z][^()]{1,60})\)", pair[0]))
        for name, title in fresh[:self.facts_tries]:
            links = self._facts_of(name, title)
            if links:
                return links
        return 0

    def _facts_of(self, name: str, title: str) -> int:
        self.inner["facts_checked"] = (self.inner["facts_checked"] + [key_of(name)])[-300:]
        english = re.search(r"\(([A-Za-z][^()]{1,60})\)", name)
        query = english.group(1) if english else re.sub(r"\s*\(.*?\)", "", name)
        lang = "zh" if re.search(r"[\u4e00-\u9fff]", query) else "en"
        found = self.request("Web.Search", {"query": query, "site": "wikidata", "lang": lang}).wait(40)
        hits = list(found.value or []) if getattr(found, "ok", False) else []
        pick = self._choose(f"{name}, as met in «{title}»", hits) if hits else None
        if not pick:
            return 0
        page = self.request("Web.Read", {"ref": pick["ref"]}).wait(40)
        facts = (page.value or {}).get("facts") if getattr(page, "ok", False) else None
        links = [[name, p, v] for p, v in facts or []
                 if v and not re.fullmatch(r"[-+\d\s.:,/]+(BCE)?", v) and key_of(v) != key_of(name)][:10]
        if not links:
            return 0
        result = self.request("Knowledge.Add", {"kind": "wikidata", "title": page.value["title"][:160],
                                                "concepts": [name], "links": links}).wait(30)
        return result.value.get("links", 0) if getattr(result, "ok", False) else 0
