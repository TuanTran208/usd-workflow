"""The shot table: which shots a sequence has, and where each sits in time.

A sequence is shots laid end to end on one timeline. The table is the single
source of truth for that timing — every later step (stitching shot cameras,
offsetting animation, building the sequence layer) reads frame ranges from here
rather than from the shot files, so a wrong number here is wrong everywhere.
That is why it is validated on every read and write instead of trusted.

Each entry carries two timelines. `seq_start`/`seq_end` are frames on the
sequence timeline; the shot's own animation is authored from frame 0, so
`local_end` and `frame_count` are derived rather than stored and cannot drift
from the sequence range.

Overlap is an error: two shots claiming one frame has no sensible resolution.
A gap is only a warning: the editor may well have left frames for a transition
or a shot not yet made, and the table should still load.

The table is YAML, like the export config and shot manifest, so it can be
written by hand. This module never imports pxr or Maya.
"""

import os
import warnings
from dataclasses import dataclass, field
from typing import List

import yaml


SHOT_TABLE_SUFFIX = "_manifest.yaml"
SHOT_TABLE_VERSION = 1


class SequenceWarning(UserWarning):
    """A sequence problem worth telling the user about but not worth stopping for.

    Its own class so callers and tests can catch it without swallowing every
    UserWarning in the process.
    """


def warn(message: str) -> None:
    # stacklevel=2 attributes the warning to whoever called us, not to this helper.
    warnings.warn(message, SequenceWarning, stacklevel=2)


@dataclass
class ShotEntry:
    """One shot's place on the sequence timeline and the camera that frames it."""
    name: str
    seq_start: int
    seq_end: int
    camera: str
    camera_prim: str

    @property
    def local_end(self) -> int:
        """Last frame on the shot's own timeline, which starts at 0."""
        return self.seq_end - self.seq_start

    @property
    def frame_count(self) -> int:
        return self.local_end + 1


@dataclass
class ShotTable:
    sequence: str
    fps: float
    shots: List[ShotEntry] = field(default_factory=list)

    @property
    def start(self) -> int:
        return self.shots[0].seq_start

    @property
    def end(self) -> int:
        return self.shots[-1].seq_end

    def shot(self, name: str) -> ShotEntry:
        for entry in self.shots:
            if entry.name == name:
                return entry
        known = ", ".join(entry.name for entry in self.shots)
        raise ValueError(f"No shot named {name!r} in sequence {self.sequence!r}; known shots: {known}")


def shot_table_path(seq_dir: str, seq_name: str) -> str:
    """Where a sequence's table lives: <seq_dir>/<seq_name>_manifest.yaml."""
    return os.path.join(seq_dir, f"{seq_name}{SHOT_TABLE_SUFFIX}")


def validate(table: ShotTable) -> None:
    """Check the table's timing, sorting `table.shots` by start in place.

    Sorting happens here so every consumer sees shots in playback order no matter
    how the table was written, and so overlap needs only adjacent comparisons.
    """
    if not table.shots:
        raise ValueError(f"Sequence {table.sequence!r} has no shots")

    for shot in table.shots:
        if shot.seq_end < shot.seq_start:
            raise ValueError(
                f"Shot {shot.name!r} ends at frame {shot.seq_end}, before it starts at {shot.seq_start}")

    # Names key everything downstream (shot folders, clip slots, caches), so a
    # repeated one would silently share a folder and a cache.
    seen = set()
    for shot in table.shots:
        if shot.name in seen:
            raise ValueError(f"shot name '{shot.name}' appears more than once")
        seen.add(shot.name)

    table.shots.sort(key=lambda shot: shot.seq_start)

    for prev, nxt in zip(table.shots, table.shots[1:]):
        if nxt.seq_start <= prev.seq_end:
            raise ValueError(
                f"Shots {prev.name!r} ({prev.seq_start}-{prev.seq_end}) and {nxt.name!r} "
                f"({nxt.seq_start}-{nxt.seq_end}) overlap")
        if nxt.seq_start > prev.seq_end + 1:
            warn(f"frames {prev.seq_end + 1}..{nxt.seq_start - 1} belong to no shot")

    if not table.fps:
        raise ValueError(f"Sequence {table.sequence!r} needs a non-zero fps")


def _require(mapping: dict, key: str, where: str):
    if key not in mapping:
        raise ValueError(f"{where} is missing required key {key!r}")
    return mapping[key]


def read_shot_table(path: str) -> ShotTable:
    with open(path, encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}

    where = f"Shot table {path}"
    shots = []
    for index, raw in enumerate(_require(data, "shots", where)):
        entry_where = f"{where}, shot #{index + 1}"
        shots.append(ShotEntry(
            name=str(_require(raw, "name", entry_where)),
            seq_start=int(_require(raw, "seq_start", entry_where)),
            seq_end=int(_require(raw, "seq_end", entry_where)),
            camera=str(_require(raw, "camera", entry_where)),
            camera_prim=str(_require(raw, "camera_prim", entry_where)),
        ))
    table = ShotTable(
        sequence=str(_require(data, "sequence", where)),
        fps=float(_require(data, "fps", where)),
        shots=shots,
    )
    validate(table)
    return table


def write_shot_table(path: str, table: ShotTable) -> str:
    validate(table)
    data = {
        "version": SHOT_TABLE_VERSION,
        "sequence": table.sequence,
        "fps": table.fps,
        "shots": [
            {
                "name": shot.name,
                "seq_start": shot.seq_start,
                "seq_end": shot.seq_end,
                "camera": shot.camera,
                "camera_prim": shot.camera_prim,
            }
            for shot in table.shots
        ],
    }
    with open(path, "w", encoding="utf-8") as handle:
        yaml.safe_dump(data, handle, sort_keys=False)
    return path
