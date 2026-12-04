"""The audio program: measures of sounds, and copies of them to listen to at one level.

This package needs NumPy, SciPy, soundfile and pyloudnorm, so it does not run in the Python that runs KeepCool: it runs in a separate
environment (see keepcool/audio.py), as "python -m audiolab <command> JOB.json", and talks JSON. Nothing in it is imported by the rest of
KeepCool.

What it guarantees:

- Files are read through soundfile (WAV, FLAC, OGG with Vorbis or Opus, MP3), mono or stereo, at any sample rate. A file that cannot be read
  (damaged, not audio, empty, too long, more than two channels, not a number in it) is a problem of that item, in words; the other files of
  the job are measured all the same.
- The same input and the same settings give the same answer: nothing here is random, and nothing depends on the order of the files.
- No file that is read is ever written to. Listening copies go into the folder the job names, under names of their own.
"""

VERSION = 1
