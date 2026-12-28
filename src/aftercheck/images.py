"""Compare screenshots against the noise measured on the page itself.

Every page is loaded several times before the update and several times after it. A block of 8 x 8
pixels has changed only when the *smallest* difference between a "before" and an "after" picture
is larger than the *largest* difference inside either group. A block that differs from load to
load therefore sets its own, higher bar, and a still block sets a low one.

One case needs its own rule: a block that never moved before the update and never stands still
after it. Its new restlessness is the change, so it must not raise the bar.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import combinations
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from PIL import Image

BLOCK = 8
# Difference of colour, out of 255, that nobody can see. Blocks below it are equal.
INVISIBLE = 2.0
# Connected changed blocks: 4 blocks are 16 x 16 pixels, a letter or two.
SMALLEST_REGION = 4
# How many blocks noise reaches to the left and right: three or four digits of normal text.
SIDEWAYS = 4

Pixels = NDArray[np.uint8]
Blocks = NDArray[np.float32]
Flags = NDArray[np.bool_]


@dataclass(frozen=True)
class Region:
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class VisualDiff:
    changed: float  # share of the page that changed
    threshold: float  # share that changes between two loads of the same version
    unstable: float  # share of the page where changes are hard to see, because it never stands still
    height_change: int = 0
    regions: list[Region] = field(default_factory=list)

    @property
    def significant(self) -> bool:
        return bool(self.regions)


@dataclass(frozen=True)
class Picture:
    """A screenshot, cut to the height of the picture it is compared with."""

    pixels: Pixels
    present: Flags  # rows that exist in this picture; the others were added to fit the height
    rows: NDArray[np.int64]  # a hash of every row, so that equal rows are found at once

    @property
    def height(self) -> int:
        return len(self.pixels)


def load(path: Path, width: int | None = None) -> Picture:
    with Image.open(path) as image:
        pixels: Pixels = np.ascontiguousarray(np.asarray(image.convert("RGB"), dtype=np.uint8)[:, :width])
    rows = np.fromiter((hash(row.tobytes()) for row in pixels), dtype=np.int64, count=len(pixels))
    return Picture(pixels, np.ones(len(pixels), dtype=np.bool_), rows)


def align(reference: Picture, picture: Picture) -> Picture:
    """Fit a picture to the height of the reference by cutting or opening it in one place.

    When something of another height appears near the top, everything below it moves. Without this
    step the whole rest of the page would count as changed.
    """
    shift = picture.height - reference.height
    if shift == 0:
        return picture
    gap = abs(shift)
    both = min(reference.height, picture.height)
    # Rows that differ above the cut, where nothing moved, and below it, where everything did.
    above = _running(reference.rows[:both] != picture.rows[:both])
    below = _running(reference.rows[-both:] != picture.rows[-both:]) if both else above
    cut = int(np.argmin(above + (below[-1] - below)))
    if shift > 0:
        keep = np.r_[0:cut, cut + gap : picture.height]
        return Picture(picture.pixels[keep], picture.present[keep], picture.rows[keep])
    hole = Picture(
        np.zeros((gap, *picture.pixels.shape[1:]), dtype=np.uint8),
        np.zeros(gap, dtype=np.bool_),
        np.zeros(gap, dtype=np.int64),
    )
    return Picture(
        np.concatenate([picture.pixels[:cut], hole.pixels, picture.pixels[cut:]]),
        np.concatenate([picture.present[:cut], hole.present, picture.present[cut:]]),
        np.concatenate([picture.rows[:cut], hole.rows, picture.rows[cut:]]),
    )


def _running(flags: Flags) -> NDArray[np.int64]:
    return np.concatenate([np.zeros(1, dtype=np.int64), np.cumsum(flags, dtype=np.int64)])


def _blocks(first: Picture, second: Picture) -> Blocks:
    """Average colour difference of every block."""
    height, width = first.pixels.shape[:2]
    down, across = -(-height // BLOCK), -(-width // BLOCK)
    result: Blocks = np.zeros((down, across), dtype=np.float32)
    missing = first.present != second.present
    # Most rows are equal, so only the rest is worth the arithmetic.
    bands = np.unique(np.flatnonzero(missing | (first.rows != second.rows)) // BLOCK)
    if len(bands) == 0:
        return result
    chosen = (bands[:, None] * BLOCK + np.arange(BLOCK)).ravel()
    inside = chosen < height
    real = chosen[inside]
    a, b = first.pixels[real], second.pixels[real]
    gap = np.zeros((len(chosen), across * BLOCK), dtype=np.uint8)
    # Unsigned bytes cannot hold a negative difference: subtract the smaller from the larger.
    gap[inside, :width] = np.where(
        missing[real, None], 255, (np.maximum(a, b) - np.minimum(a, b)).max(axis=2)
    )
    grid = gap.reshape(len(bands), BLOCK, across, BLOCK)
    result[bands] = grid.mean(axis=(1, 3), dtype=np.float32)
    return result


def _grow(values: Blocks) -> Blocks:
    """Give every block the largest value of itself and its neighbours.

    Sideways it reaches further: next to the last digit of a counter, which differs on every load,
    are the digits that change once in ten or a hundred loads.
    """
    padded = np.pad(values, ((1, 1), (SIDEWAYS, SIDEWAYS)), mode="edge")
    rows, columns = values.shape
    shifted = [padded[y : y + rows, x : x + columns] for y in range(3) for x in range(2 * SIDEWAYS + 1)]
    result: Blocks = np.max(shifted, axis=0)
    return result


def _regions(flags: Flags) -> list[tuple[Region, int]]:
    """Connected groups of blocks as rectangles in pixels, with the number of blocks in each."""
    waiting = {(int(y), int(x)) for y, x in np.argwhere(flags)}
    found = []
    while waiting:
        queue = [waiting.pop()]
        members = []
        while queue:
            y, x = queue.pop()
            members.append((y, x))
            for near in ((y + dy, x + dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1)):
                if near in waiting:
                    waiting.remove(near)
                    queue.append(near)
        top, left = min(m[0] for m in members), min(m[1] for m in members)
        bottom, right = max(m[0] for m in members), max(m[1] for m in members)
        region = Region(left * BLOCK, top * BLOCK, (right - left + 1) * BLOCK, (bottom - top + 1) * BLOCK)
        found.append((region, len(members)))
    return sorted(found, key=lambda item: -item[1])


@lru_cache(maxsize=512)
def compare(before: tuple[Path, ...], after: tuple[Path, ...]) -> VisualDiff:
    """Compare all loads before an update with all loads after it."""
    width = min(_size(path)[0] for path in (*before, *after))
    pictures = [load(path, width) for path in (*before, *after)]
    reference = pictures[0]
    shifts = [picture.height - reference.height for picture in pictures]
    aligned = [align(reference, picture) for picture in pictures]

    old, new = range(len(before)), range(len(before), len(pictures))
    pairs = {(a, b): _blocks(aligned[a], aligned[b]) for a, b in combinations(range(len(pictures)), 2)}

    def between(a: int, b: int) -> Blocks:
        return pairs[(min(a, b), max(a, b))]

    def largest_inside(*groups: Sequence[int]) -> Blocks:
        inside = [between(a, b) for group in groups for a, b in combinations(group, 2)]
        return _grow(np.max(inside, axis=0)) if inside else np.zeros_like(between(0, 1))

    def changed(first: Sequence[int], second: Sequence[int], bar: Blocks) -> Flags:
        smallest = np.min([between(a, b) for a in first for b in second], axis=0)
        flags: Flags = smallest > bar + INVISIBLE
        return flags

    bar = largest_inside(old, new)
    unstable: Flags = bar > INVISIBLE
    flags = changed(old, new, bar)
    restless_now: Flags = np.zeros_like(flags)
    if len(before) > 1:
        still_before: Flags = largest_inside(old) <= INVISIBLE
        restless_now = still_before & unstable & changed(old, new, np.zeros_like(bar))

    # How much would be reported if one load of an unchanged page were taken for an update?
    threshold = 0.0
    for group in (old, new):
        for one in group:
            rest = [index for index in group if index != one]
            if len(rest) > 1:
                false_alarm = changed([one], rest, largest_inside(rest))
                threshold = max(threshold, float(false_alarm.mean()))

    regions = [region for region, blocks in _regions(flags & ~unstable) if blocks >= SMALLEST_REGION]
    restless = flags & unstable
    if float(restless.mean()) > threshold:
        regions += [region for region, blocks in _regions(restless) if blocks >= SMALLEST_REGION]

    regions += [region for region, blocks in _regions(restless_now) if blocks >= SMALLEST_REGION]
    flags = flags | restless_now

    height_change = 0
    old_shifts, new_shifts = [shifts[i] for i in old], [shifts[i] for i in new]
    if min(new_shifts) > max(old_shifts):
        height_change = min(new_shifts) - max(old_shifts)
    elif max(new_shifts) < min(old_shifts):
        height_change = max(new_shifts) - min(old_shifts)
    if abs(height_change) >= BLOCK and not regions:
        regions = [Region(0, reference.height - BLOCK, width, BLOCK)]
    return VisualDiff(
        changed=float(flags.mean()),
        threshold=threshold,
        unstable=float(unstable.mean()),
        height_change=height_change if abs(height_change) >= BLOCK else 0,
        regions=regions[:20],
    )


def _size(path: Path) -> tuple[int, int]:
    with Image.open(path) as image:
        return image.size


def differ(paths: Sequence[Path]) -> bool:
    """Do loads of the same version already differ from each other?"""
    if len({_size(path) for path in paths}) > 1:
        return True
    first, *others = [load(path) for path in paths]
    return any(bool((_blocks(first, other) > INVISIBLE).any()) for other in others)


def closest(before: Sequence[Path], after: Sequence[Path]) -> tuple[Path, Path]:
    """The pair with the least noise between them, for the report."""
    width = min(_size(path)[0] for path in (*before, *after))
    old = [(path, load(path, width)) for path in before[:3]]
    new = [(path, load(path, width)) for path in after[:3]]
    scored = [(float(_blocks(a, align(a, b)).mean()), x, y) for x, a in old for y, b in new]
    _, first, second = min(scored)
    return first, second
