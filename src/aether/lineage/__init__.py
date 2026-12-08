"""M25: lineage. A genome, children with their own identity and a mutated temperament, and selection."""

from . import genome
from .fitness import life, score
from .offspring import MAX_CHILDREN, LineageError, adopt, lineage, spawn, verify_birth

__all__ = ["LineageError", "MAX_CHILDREN", "adopt", "genome", "life", "lineage", "score", "spawn", "verify_birth"]
