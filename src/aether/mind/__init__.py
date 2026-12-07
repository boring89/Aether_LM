"""Modular cognition (M11): small neural modules and a router around the LLM."""

from .component import Mind
from .experts import EXPERTS, Expert, Plan
from .router import GROUPS, Route, Router, group_of
from . import nn
