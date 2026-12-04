"""What goes wrong in the audio program, in words."""

from __future__ import annotations


class JobError(ValueError):
    """The job cannot be done at all (a setting that makes no sense, a folder that cannot be written): the message says what to change."""


class SoundProblem(ValueError):
    """One file cannot be read or used. It is told in the answer for that file; the rest of the job goes on."""
