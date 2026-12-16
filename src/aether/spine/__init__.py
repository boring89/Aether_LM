"""Spine (M43): the learning middle layer, between Core's decisions and IO's fixed senses and actions.

Everything that learns from her use lives here (docs/m43.md §2): the planner slot (S3), her kept skills, habits
and reflexes for the body (S5), body controllers (S7). Spine never speaks and never decides what she wants; what it
does is logged as Spine's. S1 is only the package and its place in the module manifest (``aether.manifest``).
"""

from .component import SpineComponent  # noqa: E402
from .planner import plan  # noqa: E402

__all__ = ["SpineComponent", "plan"]
