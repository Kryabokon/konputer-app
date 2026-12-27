"""Personality engine: a director before each reply, a meter after it.

Two calls, `direct` and `measure`. Neither raises: a host can put them on the reply path without a guard.
"""
from .calls import direct, measure
from .config import Config

__all__ = ["Config", "direct", "measure"]
