"""Distributed Aether (M19): erasure-coded, sealed, secret-shared replicas across nodes."""

from .erasure import decode, encode, join, split
from .replica import Replicator, recover, scan
