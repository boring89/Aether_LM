"""Guard (M43 S1): safety, fabrication checks, review before a self-change is applied, exams and scores.

The module split (docs/m43.md §1) puts the parts that judge Aether in one place, out of her reach. S1 moves the
daily exam here (``guard.exam``): the paper's answer key and the marks live in Guard, which answers Drives only
with questions, right or wrong, and the finished mark. No Drives rule reaches Guard's files, and Guard is
swapped only at a full restart. Governance stays in ``security/`` and is referred to as part of Guard.
"""

from .exam import GuardComponent, paper

__all__ = ["GuardComponent", "paper"]
