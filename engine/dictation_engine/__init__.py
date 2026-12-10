"""Dictation engine: streaming speech recognition with failover, plus a time-boxed LLM
grammar pass. See engine.py for the guarantees and cli.py for the commands."""
from .engine import DictationEngine, DictationResult, EngineConfig

__all__ = ["DictationEngine", "DictationResult", "EngineConfig"]
