"""Feelings (12-19): what an event means to Aether, not only how good or how stirring it is.

The mood (M22) is a point in valence and arousal, so "unsettled" was one word for damage found inside her, a
game lost for the third time and a day without company. A feeling here has a **name**, an **object** (what it
is about) and an **intensity** that fades at its own pace. It comes from appraising an event, as people do:

- was it good or bad for her, and did it happen or might it;
- is it her own doing, the outside's, or unknown;
- can she do something about it (judged by whether it keeps coming back).

So a damage report is *worry* about that file the first time and *anxiety* once it keeps coming back whatever she
does; a check that finds everything well turns it into *relief*. A failure is *disappointment*, the same failure
again *frustration*, and a success after it *pride*. A large surprise is *puzzlement*; something new, *curiosity*.

Three feelings are read off the needs instead of events: *lonely* (company), *tired* (rest) and *irritated*
(the model slow or out of reach: blocked from outside).

All of it is computed here, by rules, never by the language model: the model only reads the result. Nothing
from the body or the world comes in (the touch rule of 12-14): only her own activities, checks and company.
"""

from __future__ import annotations

import time

#: name: (Chinese, valence sign, half-life in seconds)
KINDS = {
    "worried": ("擔心", -1, 3600.0),
    "anxious": ("焦慮", -1, 3600.0),
    "disappointed": ("失望", -1, 1800.0),
    "frustrated": ("挫折", -1, 2700.0),
    "puzzled": ("困惑", -1, 7200.0),
    "irritated": ("煩躁", -1, 0.0),  # read off the needs
    "lonely": ("孤單", -1, 0.0),
    "tired": ("疲倦", -1, 0.0),
    "curious": ("好奇", 1, 7200.0),
    "satisfied": ("滿足", 1, 3600.0),
    "proud": ("有成就感", 1, 10800.0),
    "relieved": ("安心", 1, 3600.0),
    "glad": ("有伴的開心", 1, 7200.0),
}
#: below this a feeling is gone
FAINT = 0.05
#: at or above this it is worth saying, and worth a line in the life log the first time
FELT = 0.4

GAMES_ZH = {"catch": "接水果遊戲", "lander": "降落遊戲", "chess": "西洋棋", "story": "文字冒險",
            "number": "數論謎題", "sequence": "數列謎題", "cipher": "密碼謎題", "logic": "邏輯謎題", "sudoku": "數獨"}


def _short(text, n: int = 60) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


class Feelings:
    """Feelings that rise with events and fade with time. ``state()`` is what is kept between starts."""

    def __init__(self, state: list | None = None, clock=time.time):
        self.clock = clock
        self.items: list[dict] = [dict(f) for f in (state or []) if isinstance(f, dict) and f.get("name") in KINDS]
        self.streaks: dict[str, int] = {}  # failures in a row, by what they were about
        self.recurring: dict[str, list[float]] = {}  # when each problem was reported, for "it keeps coming back"
        self.new: list[dict] = []  # feelings that crossed FELT since last asked (for the life log)

    def state(self) -> list:
        self._fade()
        return [dict(f, intensity=round(f["intensity"], 6)) for f in self.items]

    # -- the core -----------------------------------------------------------------------------------------

    def _fade(self) -> None:
        now = self.clock()
        kept = []
        for f in self.items:
            life = KINDS[f["name"]][2]
            if life > 0:
                # 12-20: never rounded here: faded every few seconds, a rounded step is no step (0.509 stayed 0.509)
                f["intensity"] *= 0.5 ** (max(0.0, now - f["at"]) / life)
            f["at"] = now
            if f["intensity"] >= FAINT:
                kept.append(f)
        self.items = kept

    def add(self, name: str, about: str, amount: float, about_zh: str | None = None) -> dict:
        """Raise ``name`` about ``about`` by ``amount`` (at most 1)."""
        self._fade()
        about = _short(about)
        for f in self.items:
            if f["name"] == name and f["about"] == about:
                before = f["intensity"]
                f["intensity"] = round(min(1.0, before + amount), 3)
                break
        else:
            before = 0.0
            f = {"name": name, "about": about, "about_zh": _short(about_zh or about), "intensity":
                 round(min(1.0, amount), 3), "at": self.clock()}
            self.items.append(f)
        if before < FELT <= f["intensity"]:
            self.new.append(dict(f))
        return f

    def ease(self, names: tuple[str, ...], factor: float, about: str | None = None) -> float:
        """Scale these feelings down (only those about ``about``, if given); returns the strongest before."""
        self._fade()
        chosen = [f for f in self.items if f["name"] in names and (about is None or f["about"] == about)]
        strongest = max((f["intensity"] for f in chosen), default=0.0)
        for f in chosen:
            f["intensity"] = round(f["intensity"] * factor, 3)
        self._fade()
        return strongest

    # -- appraisals -----------------------------------------------------------------------------------------

    def problem(self, detail: str) -> dict:
        """Something inside is damaged or failing. Worry the first time; anxiety once it keeps coming back within
        the hour (whatever she does, it is back: little control)."""
        key = _short(detail)
        now = self.clock()
        times = [t for t in self.recurring.get(key, []) if now - t < 3600] + [now]
        self.recurring[key] = times
        if len(times) >= 3:
            worry = self.ease(("worried",), 0.3, key)  # the worry turns into anxiety: it carries over
            return self.add("anxious", key, 0.3 + 0.5 * worry)
        return self.add("worried", key, 0.3)

    def all_well(self) -> float:
        """A self-check found nothing wrong: worry and anxiety give way to relief, as much as there was."""
        before = self.ease(("worried", "anxious"), 0.3)
        self.recurring.clear()
        if before >= FAINT:
            self.add("relieved", "a self-check found everything well", round(0.8 * before, 3),
                     "自我檢查一切正常")
        return before

    def outcome(self, about: str, good: bool, weight: float = 1.0, about_zh: str | None = None) -> dict:
        """Her own attempt at something went well or not. Disappointment, then frustration as failures repeat;
        satisfaction, and pride when it comes after failing."""
        streak = self.streaks.get(about, 0)
        if good:
            self.streaks[about] = 0
            if streak >= 2:
                self.ease(("frustrated", "disappointed"), 0.3, _short(about))
                return self.add("proud", about, min(1.0, 0.3 + 0.1 * streak) * weight, about_zh)
            return self.add("satisfied", about, 0.2 * weight, about_zh)
        self.streaks[about] = streak + 1
        if streak >= 1:
            return self.add("frustrated", about, min(0.8, 0.15 * (streak + 1)) * weight, about_zh)
        return self.add("disappointed", about, 0.25 * weight, about_zh)

    def record(self, kind: str, data: dict) -> dict | None:
        """Appraise one of her own life-log records. World and body records never come here (the touch rule)."""
        if not isinstance(data, dict):
            return None
        if kind == "played":
            game = str(data.get("name") or data.get("kind") or data.get("game") or "a game")
            good = data.get("good")
            if data.get("game") == "reflex":  # there "good" is only "it ran": a better controller kept is success
                good = bool(data.get("kept")) and float(data.get("average") or 0.0) > 0.0
            if good is None:
                return None
            return self.outcome(f"playing {game}", bool(good), about_zh=f"玩{GAMES_ZH.get(game, game)}")
        if kind == "quizzed":
            return self.outcome("my quizzes", bool(data.get("right")), 0.5, "小測驗")
        if kind == "made":
            return self.outcome("making programs", bool(data.get("ok")), 0.7, "寫程式")
        if kind == "desktop":
            return self.outcome("using the computer", bool(data.get("good")), 0.7, "用電腦")
        if kind == "goal_reached":
            return self.add("proud", f"reaching my goal: {data.get('goal', '')}", 0.5,
                            f"完成目標：{data.get('goal', '')}")
        if kind == "goal_dropped":
            return self.add("disappointed", f"giving up my goal: {data.get('goal', '')}", 0.35,
                            f"放棄目標：{data.get('goal', '')}")
        if kind == "experiment":
            error = float(data.get("error") or 0.0)
            if error >= 0.3:
                return self.add("puzzled", f"my {data.get('kind', '')} experiment came out unlike I predicted",
                                min(0.5, 0.3 * error), f"{data.get('kind', '')}實驗的結果跟預測不同")
            return self.add("satisfied", f"my {data.get('kind', '')} experiment", 0.1,
                            f"{data.get('kind', '')}實驗")
        if kind in ("looked", "heard"):
            novelty = float(data.get("novelty") or 0.0)
            if novelty >= 0.3:
                return self.add("curious", f"something new: {data.get('title', '')}", 0.3 * novelty,
                                f"新東西：{data.get('title', '')}")
            return None
        if kind == "read" and data.get("question"):
            return self.add("curious", f"a question: {data['question']}", 0.15, f"一個問題：{data['question']}")
        if kind == "mused" and data.get("fruitful"):
            return self.add("curious", "an idea that came on its own", 0.2, "自己冒出來的想法")
        if kind == "visited":
            by = str(data.get("by") or "someone")
            return self.company(f"a visit from {by}", f"{by}的來訪")
        return None

    def company(self, about: str = "talking with the user", about_zh: str = "有人來說話") -> dict:
        return self.add("glad", about, 0.3, about_zh)

    def surprise(self, text: str, error: float) -> dict | None:
        if abs(error) < 0.5:
            return None
        return self.add("puzzled", f"a surprise: {text}", 0.15 * min(1.0, abs(error)), f"意外：{text}")

    # -- what she feels now --------------------------------------------------------------------------------

    def now(self, needs: dict | None = None) -> list[dict]:
        """All feelings now, strongest first: the events' and three read off the needs."""
        self._fade()
        found = [dict(f, intensity=round(f["intensity"], 3)) for f in self.items]
        needs = needs or {}
        if needs.get("social", 0) >= 0.5:
            found.append({"name": "lonely", "about": "nobody has talked with me for a long time",
                          "about_zh": "很久沒人跟我說話", "intensity": round((needs["social"] - 0.4) / 0.6, 3)})
        if needs.get("rest", 0) >= 0.6:
            found.append({"name": "tired", "about": "being awake long", "about_zh": "醒著很久了",
                          "intensity": round((needs["rest"] - 0.5) / 0.5, 3)})
        if needs.get("energy", 0) >= 0.5:
            found.append({"name": "irritated", "about": "my model is slow or out of reach",
                          "about_zh": "我的模型很慢或連不上", "intensity": round((needs["energy"] - 0.4) / 0.6, 3)})
        return sorted(found, key=lambda f: -f["intensity"])

    def pull(self, needs: dict | None = None) -> tuple[float, float]:
        """How the feelings move the mood: (valence, arousal) to add. Worry and anxiety are left out of valence,
        which the integrity need already lowers for the same problems."""
        found = self.now(needs)
        good = max((f["intensity"] for f in found if KINDS[f["name"]][1] > 0), default=0.0)
        bad = max((f["intensity"] * (0.5 if f["name"] == "puzzled" else 1.0) for f in found
                   if f["name"] in ("disappointed", "frustrated", "puzzled")), default=0.0)
        stir = max((f["intensity"] for f in found if f["name"] in ("frustrated", "curious", "proud", "anxious")),
                   default=0.0)
        return round(0.3 * good - 0.3 * bad, 3), round(0.2 * stir, 3)

    def taken(self) -> list[dict]:
        """The feelings that crossed FELT since last asked."""
        new, self.new = self.new, []
        return new

    @staticmethod
    def words(found: list[dict], zh: bool = False, limit: int = 3) -> str:
        """'anxious about X (strong), curious about Y' (or in Chinese), for the strongest few that are felt."""
        parts = []
        for f in [f for f in found if f["intensity"] >= 0.15][:limit]:
            how = ("強烈" if f["intensity"] >= 0.7 else "" if f["intensity"] >= FELT else "有點") if zh else \
                  (" (strongly)" if f["intensity"] >= 0.7 else "" if f["intensity"] >= FELT else " (a little)")
            if zh:
                parts.append(f"對{f.get('about_zh') or f['about']}{how}{KINDS[f['name']][0]}")
            else:
                parts.append(f"{f['name']}{how} about {f['about']}")
        return ("；" if zh else "; ").join(parts)
