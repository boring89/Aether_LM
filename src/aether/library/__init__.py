"""M27: a library to read. Texts kept offline, searchable, read in parts."""

from .store import PART, Library, parts
from .wikitext import clean

__all__ = ["Library", "PART", "clean", "parts"]
