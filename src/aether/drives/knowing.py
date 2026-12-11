"""The knowledge map in Aether's days (M31).

Whatever Aether reads, looks at, draws, makes or tries out waits in ``inner["to_map"]`` (``_met``). In its sleep
the ``map`` step hands up to ``map_batch`` of them to the model at once, which names their concepts and the
links between them (``MAP_PROMPT``), and they go onto the map (``Knowledge.Add``). One model call per sleep,
none while awake. Without the Knowledge component, nothing waits and the step is skipped.
"""

from __future__ import annotations

import re

from aether.knowledge.store import MAP_PROMPT, key_of, parse_map

KIND_WORD = {"read": "read", "looked": "looked at a picture", "drew": "drew", "made": "wrote a program",
             "experiment": "did an experiment", "heard": "listened to a sound", "composed": "composed a tune"}


class KnowingMixin:
    map_batch = 8
    map_queue = 40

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
        self.inner["to_map"] = self.inner["to_map"][len(batch):]  # a reply with nothing usable is not retried
        return added
