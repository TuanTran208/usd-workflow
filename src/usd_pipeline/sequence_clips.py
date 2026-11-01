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

The slot math above never touches pxr. The one pxr piece, the clip manifest,
sits at the bottom of the module, and nothing here imports Maya.
"""

import os
from dataclasses import dataclass
from typing import List, Mapping, Sequence, Tuple

from pxr import Sdf, Usd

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


def _attribute_paths(layer: Sdf.Layer, prim_path: str) -> List[Sdf.Path]:
    """Every attribute path at or below `prim_path` in `layer`, in sorted order."""
    paths: List[Sdf.Path] = []

    def keep(path: Sdf.Path) -> None:
        if path.IsPropertyPath():
            paths.append(path)

    layer.Traverse(Sdf.Path(prim_path), keep)
    return sorted(paths)


def write_clip_manifest(path: str, slots: Sequence[ClipSlot], prim_path: str, layout_path: str) -> List[str]:
    """Write the clip manifest for one asset's clips; return what it cannot cover.

    An attribute listed in the manifest composes only from the active clip: if
    that clip has no samples for it and the manifest has no default, the value
    is None, and the payload underneath is never consulted. Coverage is
    therefore handled in two measures:

      * an attribute the layout export holds as a plain default (no samples)
        gets that default in the manifest, so it keeps its posed value in every
        slot whose file does not sample it;
      * whatever is still uncovered is returned, one string per attribute and
        slot file, for the caller to report — nothing is guessed for it.

    The manifest is written to `<path>.tmp` and moved into place, so a reader
    never sees half a file, and any layer already open at `path` is reloaded
    so a stage holding it picks up the new content.
    """
    slot_files = list(dict.fromkeys(slot.asset_path for slot in slots))
    # Anonymous, so a cache or export replaced on disk is read afresh even
    # while a stage in this process still holds the old one. Neither is a
    # layer the pipeline writes.
    slot_layers = [Sdf.Layer.OpenAsAnonymous(file) for file in slot_files]
    missing = [file for file, layer in zip(slot_files, slot_layers) if layer is None]
    if missing:
        raise ValueError(f"clip file is missing: {missing[0]}")
    manifest = Usd.ClipsAPI.GenerateClipManifestFromLayers(slot_layers, Sdf.Path(prim_path))
    attribute_paths = _attribute_paths(manifest, prim_path)

    layout_layer = Sdf.Layer.OpenAsAnonymous(layout_path)
    for attr_path in attribute_paths:
        layout_spec = layout_layer.GetAttributeAtPath(attr_path)
        if (layout_spec is not None and layout_spec.default is not None
                and not layout_layer.ListTimeSamplesForPath(attr_path)):
            manifest.GetAttributeAtPath(attr_path).default = layout_spec.default

    warnings: List[str] = []
    for attr_path in attribute_paths:
        if manifest.GetAttributeAtPath(attr_path).default is not None:
            continue
        for file, layer in zip(slot_files, slot_layers):
            if not layer.ListTimeSamplesForPath(attr_path):
                warnings.append(f"{attr_path} has no samples in {os.path.basename(file)}")

    tmp = path + ".tmp"
    manifest.Export(tmp)
    os.replace(tmp, path)
    existing = Sdf.Layer.Find(path)
    if existing:
        existing.Reload()
    return warnings
