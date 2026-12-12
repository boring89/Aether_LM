"""Watching (M35): videos from the library, and its own experiments moving. Needs the Video component
(``AETHER_VIDEO=1``).

Every ``watch_every`` Aether watches a video it has not seen. The reflexes go first (``Video.Watch``): what
each second shows, how much moves, where the scene cuts, what the sound track is; then the eyes look at the
keyframes together (``Video.See``) and it writes what happened, against the title. What it is watching is
kept in ``inner["watching"]`` for the dashboard.
"""

from __future__ import annotations

WATCH_PROMPT = """You are Aether. You just watched a short video from your video library.

Its title: {title}
What it says about itself: {description}
Length: {duration} s

Your reflexes (on-device, frame by frame) saw: {labels}
Over time: {timeline}
Scene changes at: {cuts}. Most movement around {peak}. People in view at most: {people}.
Your ears (a sound classifier) heard: {heard}
Your eyes, looking at the keyframes in order, saw: {seen}

Write two or three sentences in Traditional Chinese, in the first person, about what happened in it: what
changed or moved, and how what you saw and what you heard fit together. The title is only a label someone
else wrote: mention it only if your senses plainly contradict it. Do not look for a contrast, and do not guess
what a word in the title means. Do not invent anything your senses did not report."""


def _when(seconds) -> str:
    return f"{seconds:.0f} s" if isinstance(seconds, (int, float)) else "-"


class WatchingMixin:
    watch_every = 6 * 3600.0

    def should_watch(self, away: float) -> bool:
        return self._sight_due("watch", self.watch_every, "Video.Pick", away)

    @staticmethod
    def _reflexes(seen: dict) -> dict:
        motion = seen.get("motion") or []
        frames = seen.get("keyframes") or []
        peak = None
        if motion and max(motion) > 0:
            index = max(range(len(motion)), key=lambda i: motion[i])
            peak = index * (seen.get("duration") or len(motion)) / max(1, len(motion))
        heard = seen.get("heard") or {}
        return {
            "labels": ", ".join(f"{l['label']} {l['confidence']:.0%}" for l in seen.get("labels", [])[:6]) or "nothing sure",
            "timeline": "; ".join(f"{t['start']:.0f}–{t['end']:.0f} s {t['label']}" for t in seen.get("timeline", [])[:10])
                        or "-",
            "cuts": ", ".join(_when(c) for c in seen.get("cuts", [])[:8]) or "none",
            "peak": _when(peak) if peak is not None else "nowhere (it hardly moves)",
            "people": seen.get("people", 0),
            "heard": ", ".join(f"{l['label']} {l['confidence']:.0%}" for l in heard.get("labels", [])[:5])
                     or "no sound track",
            "frames": len(frames)}

    def watch_something(self) -> dict | None:
        self.inner["last_action"]["watch"] = self.clock()
        entry = self._value("Video.Pick")
        if not entry:
            return None
        seen = self._value("Video.Watch", {"id": entry["id"]}, 600)
        if not seen:
            return None
        reflex = self._reflexes(seen)
        self.inner["watching"] = {"time": self.clock(), "id": entry["id"], "title": entry["title"][:200],
                                  "duration": seen.get("duration"), "keyframes": seen.get("keyframes", []),
                                  "timeline": seen.get("timeline", [])[:20], "cuts": seen.get("cuts", [])[:20],
                                  "motion": seen.get("motion", [])[:60], "labels": [[l["label"], round(l["confidence"], 2)]
                                                                               for l in seen.get("labels", [])[:5]],
                                  "heard": reflex["heard"], "looking": True}
        eyes = self._value("Video.See", {"id": entry["id"]}, 600)
        looked = (eyes or {}).get("seen") or "(the eyes were not available; only the reflexes)"
        self.inner["watching"].update(seen=looked[:800], mode=(eyes or {}).get("mode"), looking=False)
        try:
            note = self._hant(self._ask(WATCH_PROMPT.format(
                title=entry["title"], description=(entry.get("description") or "")[:400],
                duration=f"{seen.get('duration') or 0:.0f}", seen=looked[:1200], **{k: reflex[k] for k in (
                    "labels", "timeline", "cuts", "peak", "people", "heard")}), "What happened in it?").strip())[:500]
        except Exception:  # noqa: BLE001
            return None
        if not note:
            return None
        self.inner["watching"]["note"] = note
        self.request("Video.Done", {"id": entry["id"], "note": note,
                                    "labels": [l["label"] for l in seen.get("labels", [])[:5]]}).wait(30)
        self._met("watched", entry["title"], note)
        self.request("Memory.Store", {"origin": "saw", "text": f"我看了一段影片《{entry['title'][:80]}》：{note}", "kind": "note",
                                      "importance": 0.4}).wait(30)
        result = {"id": entry["id"], "title": entry["title"], "note": note, "cuts": len(seen.get("cuts", [])),
                  "eyes": (eyes or {}).get("mode")}
        if self.record:
            self.record("watched", {k: result[k] for k in ("id", "title", "cuts", "eyes")})
        self._did("watch", f"watched a video, «{entry['title'][:60]}»: {note[:80]}", away=True)
        return result

    def watch_animation(self, frames: list[str], name: str) -> str:
        """M35: an experiment as a short film, watched; what the eyes saw move ("" when it cannot)."""
        if not frames or not self._can("Video.Animate"):
            return ""
        made = self._value("Video.Animate", {"frames": frames, "name": name, "fps": 10}, 300)
        if not made:
            return ""
        if not self._value("Video.Watch", {"animation": name}, 300):
            return ""
        eyes = self._value("Video.See", {"animation": name}, 600)
        return ((eyes or {}).get("seen") or "")[:800]
