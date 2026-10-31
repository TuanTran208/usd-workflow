"""Clip slots: the pure arithmetic behind a sequence's USD Value Clips.

A sequence layer stitches each shot's animation cache onto the sequence
timeline with Value Clips. Clips want three parallel arrays — asset paths,
`active` and `times` — and getting them subtly wrong shows up as a character
frozen or jumping in the wrong shot, not as an error. So the arithmetic lives
here, apart from pxr, where it can be tested with plain numbers.

One slot is one stretch of sequence frames served by one file. A shot with a
cache gets a `cache` slot; a shot without one, and every gap between shots,
gets a `layout` slot that falls back to the layout export so the character
stays posed instead of vanishing. Slots are not merged even when adjacent
layout slots could be: one slot per table row (plus one per gap) keeps slots
traceable to the table.

The two kinds differ only in where the file's own frames start. A cache is
authored from frame 0, so its first frame lines up with the slot start. The
layout export holds the whole sequence timeline, so its frame at the slot
start is the slot start itself. That offset, `local_start`, is the only thing
`clip_times` needs to know.

This module never imports pxr or Maya; the pxr part is added next to it later.
"""

from dataclasses import dataclass
from typing import List, Mapping, Sequence, Tuple

from .shot_table import ShotTable


CACHE = "cache"
LAYOUT = "layout"


@dataclass(frozen=True)
class ClipSlot:
    """One stretch of sequence frames, `start`..`end` inclusive, read from one file."""
    start: int
    end: int
    asset_path: str
    local_start: int  # the file's frame at `start`: 0 for a cache, `start` for a layout export
    source: str       # "cache" | "layout"


def _layout_slot(start: int, end: int, layout_path: str) -> ClipSlot:
    return ClipSlot(start, end, layout_path, local_start=start, source=LAYOUT)


def build_slots(table: ShotTable, caches: Mapping[str, str], layout_path: str) -> List[ClipSlot]:
    """Cover the table's whole range with slots, in playback order.

    `caches` maps shot name to its cache file. Walking the shots in order and
    filling any space before each one means gaps need no special case later.
    Assumes the table is validated (sorted, non-overlapping).
    """
    slots: List[ClipSlot] = []
    cursor = table.start
    for shot in table.shots:
        if shot.seq_start > cursor:
            slots.append(_layout_slot(cursor, shot.seq_start - 1, layout_path))
        cache = caches.get(shot.name)
        if cache is None:
            slots.append(_layout_slot(shot.seq_start, shot.seq_end, layout_path))
        else:
            slots.append(ClipSlot(shot.seq_start, shot.seq_end, cache, local_start=0, source=CACHE))
        cursor = shot.seq_end + 1
    return slots


def clip_active(slots: Sequence[ClipSlot]) -> List[Tuple[float, float]]:
    """`(stage time, clip index)` pairs: which clip is live from each slot's start.

    The index is the slot's own position, matching one asset path per slot, so
    a layout file used by several slots is listed once per slot rather than
    shared — the arrays stay parallel.
    """
    return [(float(slot.start), float(index)) for index, slot in enumerate(slots)]


def clip_times(slots: Sequence[ClipSlot]) -> List[Tuple[float, float]]:
    """`(stage time, clip time)` pairs mapping the sequence timeline into each file.

    Each slot contributes its first frame and the frame just past its last, so
    interpolation between the two runs one-to-one and the last frame is
    included. Adjacent slots therefore author two entries at the same stage
    time; that duplicate is how USD represents a jump between clips.
    """
    times: List[Tuple[float, float]] = []
    for slot in slots:
        after_end = slot.end + 1
        times.append((float(slot.start), float(slot.local_start)))
        times.append((float(after_end), float(slot.local_start + after_end - slot.start)))
    return times
