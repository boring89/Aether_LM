"""Self-modification (M16): Aether proposes changes to its own code under governance a human controls."""

from .component import SelfMod, hot_swap
from .governance import PROTECTED, Review, protected, review
from .workspace import SelfModError, Workspace, apply_edits, run_tests
