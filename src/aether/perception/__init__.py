"""Multimodal perception without the LLM (M10)."""

from .audio import Transcript, Whisper, say, speech_ratio, to_wav
from .component import Perception
from .router import AUDIO_SUFFIXES, IMAGE_SUFFIXES, Percept, PerceptionRouter, media_kind
from .screen import DesktopAnalyzer, ImageScreenAnalyzer
from .vision import Label, PerceptionError, TextLine, VisionKit
from .vlm import VisionModel
