"""What goes wrong in the chain, in words."""

from __future__ import annotations


class ChainError(ValueError):
    """The chain cannot do what it was asked: the message says what to change."""


class PictureError(ChainError):
    """A picture cannot be read, or is not safe to read."""


class Refused(ChainError):
    """A step looked at a picture and says that it would not be sound to go on (a grid that is not there, say). The picture is left large."""
