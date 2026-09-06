"""A recording `maya.cmds` double for the selection/baking/export tests.

Maya is not importable here. `tests/test_export_maya_to_usd.py` has its own
older, narrower fake; this one models the scene as a node graph so that
descendant walks and full-path ancestry can be exercised for real.
"""

import pytest


class FakeMaya:
    """Models a Maya scene as full-path strings.

    `scene` is the full-path node list. `children` maps a full path to its
    immediate children; descendants are walked transitively from it. `sets`
    maps an objectSet name to its members. `types` maps a full path to its
    node type.
    """

    def __init__(self, scene=(), sets=None, children=None, types=None,
                 playback=(1.0, 24.0), undo_enabled=True):
        self.scene = list(scene)
        self.sets_map = dict(sets or {})
        self.children = dict(children or {})
        self.types = dict(types or {})
        self._playback = playback
        self._undo_enabled = undo_enabled
        # recorded calls
        self.warnings = []
        self.bake_calls = []
        self.file_calls = []
        self.selected = None
        self.undo_calls = []

    # --- recorders ---

    def warning(self, message):
        self.warnings.append(message)

    def select(self, nodes, **kwargs):
        self.selected = list(nodes)

    def file(self, path, **kwargs):
        self.file_calls.append({"path": path, **kwargs})
        # Order matters: a later assertion checks bake happened first.
        self.undo_calls.append(("export", path))

    def bakeResults(self, nodes, **kwargs):
        self.bake_calls.append({"nodes": list(nodes), **kwargs})
        self.undo_calls.append(("bake", tuple(nodes)))

    def undoInfo(self, **kwargs):
        if kwargs.get("query"):
            return self._undo_enabled
        if kwargs.get("openChunk"):
            self.undo_calls.append(("openChunk", None))
        if kwargs.get("closeChunk"):
            self.undo_calls.append(("closeChunk", None))

    def undo(self):
        self.undo_calls.append(("undo", None))

    # --- scene queries ---

    def pluginInfo(self, *args, **kwargs):
        return True

    def loadPlugin(self, *args, **kwargs):
        pass

    def objExists(self, name):
        """Match object sets, full paths, and unique short names.

        Real Maya resolves `Kena_01:rig_grp` to a node whose full path is
        `|Kena_01:root|Kena_01:rig_grp`, and selection rules are written as
        short names, so the double has to do the same.
        """
        if name in self.sets_map:
            return True
        return any(n == name or self._leaf(n) == name for n in self.scene)

    def sets(self, name, **kwargs):
        return list(self.sets_map.get(name, []))

    def playbackOptions(self, **kwargs):
        if kwargs.get("minTime"):
            return self._playback[0]
        if kwargs.get("maxTime"):
            return self._playback[1]
        raise AssertionError(f"unexpected playbackOptions kwargs: {kwargs}")

    def referenceQuery(self, node, **kwargs):
        raise RuntimeError("not a referenced node")

    def ls(self, *args, **kwargs):
        """Resolve names to full paths, optionally filtered by type."""
        if not args:
            names = list(self.scene)
        else:
            first = args[0]
            names = list(first) if isinstance(first, (list, tuple)) else [first]
            names = self._expand(names)
        wanted = kwargs.get("type")
        if wanted:
            wanted = [wanted] if isinstance(wanted, str) else list(wanted)
            names = [n for n in names if self.types.get(n) in wanted]
        return names

    def _expand(self, names):
        out = []
        for name in names:
            if name.endswith("*"):
                stem = name[:-1]
                out.extend(n for n in self.scene if self._leaf(n).startswith(stem)
                           or n.startswith(stem))
            elif name in self.scene:
                out.append(name)
            else:
                # a short name resolves to any node whose leaf matches
                out.extend(n for n in self.scene if self._leaf(n) == name)
        return out

    @staticmethod
    def _leaf(full_path):
        return full_path.rsplit("|", 1)[-1]

    def listRelatives(self, node, **kwargs):
        if kwargs.get("allParents"):
            return []
        if not kwargs.get("allDescendents"):
            return []
        out = []
        stack = list(self.children.get(node, []))
        while stack:
            child = stack.pop(0)
            out.append(child)
            stack.extend(self.children.get(child, []))
        return out


@pytest.fixture
def fake_maya(monkeypatch):
    """Install a FakeMaya as `cmds` on the given modules."""
    def _install(modules, **kwargs):
        fake = FakeMaya(**kwargs)
        for module in modules:
            monkeypatch.setattr(module, "cmds", fake)
        return fake
    return _install
