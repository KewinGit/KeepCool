"""The pixel art chain: a large picture from a generator becomes a small picture drawn in pixels.

This package needs Pillow and numpy, so it does not run in the Python that runs KeepCool: it runs in a separate environment
(see keepcool/pixel.py), as "python -m pixelart <job file>", and talks JSON. Nothing in it is imported by the rest of
KeepCool except catalogue.py, which is the table of the methods and needs nothing.

The chain is a list of steps, each of which a style or a recipe may switch on, tune or replace by a command of the project:

1. background: the ground of the large picture goes (flooded from the border, edges kept soft, no halo);
2. subject: the separate pieces left are counted;
3. reduce: the subject is fitted to a canvas and made small, by one of the methods of catalogue.py;
4. palette: every colour becomes the nearest colour of a palette, in OKLab, or the picture is limited to a number of colours;
5. clean: isolated pixels, jagged edges, and an outline if wanted.

A step takes the frames of one picture (one frame for a still, several for an animation, which are decided together: one ground, one
box, one scale, one palette) and gives back the frames, numbers that say what it did, and warnings. The same input and the same
settings give the same bytes.
"""

VERSION = 1
