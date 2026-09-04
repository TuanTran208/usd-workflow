"""Exporter tests.

Maya is not importable here, so `cmds` is replaced with a recording fake. The
assertions are about the `file -typ "USD Export"` call the exporter builds.
"""

import pytest

from src.usd_pipeline import export_maya_to_usd as exporter
from src.usd_pipeline.config import load_default_config


def parse_options(options: str) -> dict:
    """Turn a `;k=v;k=v` translator options string back into a dict."""
    parsed = {}
    for pair in options.split(";"):
        if not pair:
            continue
        key, _, value = pair.partition("=")
        parsed[key] = value
    return parsed


class FakeCmds:
    def __init__(self, assemblies=("hero_01:root_GRP",), reference_path=None,
                 parents=(), playback=(1.0, 24.0), namespaces=None):
        self._assemblies = list(assemblies)
        self._reference_path = reference_path
        self._parents = list(parents)
        self._playback = playback
        # namespace -> (assemblies, reference_path) for batch tests
        self._namespaces = namespaces or {}
        self.file_calls = []
        self.selected = None
        self.warnings = []

    # --- recorded ---

    def file(self, path, **kwargs):
        self.file_calls.append({"path": path, **kwargs})

    def select(self, nodes, **kwargs):
        self.selected = nodes

    def warning(self, message):
        self.warnings.append(message)

    # --- scene queries ---

    def pluginInfo(self, *args, **kwargs):
        return True

    def loadPlugin(self, *args, **kwargs):
        pass

    def ls(self, pattern, **kwargs):
        namespace = pattern.split(":")[0]
        if self._namespaces:
            return list(self._namespaces.get(namespace, ((), None))[0])
        return list(self._assemblies)

    def referenceQuery(self, node, **kwargs):
        namespace = node.split(":")[0]
        if namespace.endswith("RN"):  # second call passes the reference node
            namespace = namespace[:-2]
        if self._namespaces:
            path = self._namespaces.get(namespace, ((), None))[1]
        else:
            path = self._reference_path
        if path is None:
            raise RuntimeError("not a referenced node")
        if kwargs.get("referenceNode"):
            return f"{namespace}RN"
        if kwargs.get("filename"):
            return path
        raise AssertionError(f"unexpected referenceQuery kwargs: {kwargs}")

    def listRelatives(self, node, **kwargs):
        return list(self._parents)

    def playbackOptions(self, **kwargs):
        if kwargs.get("minTime"):
            return self._playback[0]
        if kwargs.get("maxTime"):
            return self._playback[1]
        raise AssertionError(f"unexpected playbackOptions kwargs: {kwargs}")


@pytest.fixture
def fake_cmds(monkeypatch):
    def _install(**kwargs):
        fake = FakeCmds(**kwargs)
        monkeypatch.setattr(exporter, "cmds", fake)
        return fake
    return _install


# --- classification hand-off ---------------------------------------------

def test_get_asset_type_uses_the_reference_path(fake_cmds):
    fake_cmds(reference_path="D:/show/assets/Characters/hero.ma")

    result = exporter.get_asset_type("hero_01", ["hero_01:root_GRP"], load_default_config())

    assert result == "Character"


def test_get_asset_type_falls_back_to_parent_groups(fake_cmds):
    fake_cmds(reference_path=None, parents=["ENV_street_GRP"])

    result = exporter.get_asset_type("street_01", ["street_01:root_GRP"], load_default_config())

    assert result == "Environment"


def test_get_asset_type_uses_configured_fallback_when_nothing_matches(fake_cmds):
    fake_cmds(reference_path=None, parents=[])

    result = exporter.get_asset_type("thing_01", ["thing_01:root_GRP"], load_default_config())

    assert result == "Prop"


# --- the file translator call --------------------------------------------

def test_export_asset_calls_the_usd_export_translator(fake_cmds):
    fake = fake_cmds(reference_path="D:/show/assets/characters/hero.ma")

    exporter.export_asset("hero_01", "D:/out/hero_01.usd", pipeline_step="layout")

    call = fake.file_calls[0]
    assert call["path"] == "D:/out/hero_01.usd"
    assert call["typ"] == "USD Export"
    assert call["force"] == 1
    assert call["es"] == 1
    assert call["pr"] == 1


def test_export_asset_never_passes_mayausdexport_flags(fake_cmds):
    fake = fake_cmds(reference_path="D:/show/assets/characters/hero.ma")

    exporter.export_asset("hero_01", "D:/out/hero_01.usd", pipeline_step="layout")

    options = parse_options(fake.file_calls[0]["options"])
    for flag in ("selection", "append", "filterTypes", "exportRoots",
                 "usdModelRootOverridePath", "file"):
        assert flag not in options


def test_export_asset_sends_config_flags_in_the_options_string(fake_cmds):
    fake = fake_cmds(reference_path="D:/show/assets/characters/hero.ma")

    exporter.export_asset("hero_01", "D:/out/hero_01.usd", pipeline_step="layout")

    options = parse_options(fake.file_calls[0]["options"])
    assert options["exportSkels"] == "auto"
    assert options["exportBlendShapes"] == "1"
    assert options["shadingMode"] == "useRegistry"
    assert options["convertMaterialsTo"] == "[UsdPreviewSurface]"


def test_export_asset_lets_the_pipeline_step_win(fake_cmds):
    fake = fake_cmds(reference_path="D:/show/assets/characters/hero.ma")

    exporter.export_asset("hero_01", "D:/out/hero_01.usd", pipeline_step="animation")

    options = parse_options(fake.file_calls[0]["options"])
    assert options["animation"] == "1"
    assert options["staticSingleSample"] == "0"


def test_export_asset_selects_the_namespaced_nodes(fake_cmds):
    fake = fake_cmds(reference_path="D:/show/assets/characters/hero.ma")

    exporter.export_asset("hero_01:", "D:/out/hero_01.usd", pipeline_step="layout")

    assert fake.selected == ["hero_01:root_GRP"]


def test_export_asset_bakes_the_playback_range_when_animating(fake_cmds):
    fake = fake_cmds(reference_path="D:/show/assets/characters/hero.ma", playback=(5.0, 88.0))

    exporter.export_asset("hero_01", "D:/out/hero_01.usd", pipeline_step="animation")

    options = parse_options(fake.file_calls[0]["options"])
    assert options["startTime"] == "5"
    assert options["endTime"] == "88"


def test_export_asset_keeps_the_config_frame_range_for_static_steps(fake_cmds):
    fake = fake_cmds(reference_path="D:/show/assets/characters/hero.ma", playback=(5.0, 88.0))

    exporter.export_asset("hero_01", "D:/out/hero_01.usd", pipeline_step="layout")

    options = parse_options(fake.file_calls[0]["options"])
    assert options["startTime"] == "1"
    assert options["endTime"] == "1"


def test_export_asset_accepts_an_explicit_config(fake_cmds, tmp_path):
    import yaml

    config_path = tmp_path / "custom.yaml"
    config_path.write_text(yaml.dump({
        "asset_types": {
            "Vehicle": {
                "match": {"path_contains": ["/vehicles/"]},
                "overrides": {"geometry": {"defaultMeshScheme": "none"}},
            },
        },
        "pipeline_steps": {"layout": {}},
    }), encoding="utf-8")
    fake = fake_cmds(reference_path="D:/show/assets/vehicles/car.ma",
                     assemblies=["car_01:root_GRP"])

    exporter.export_asset("car_01", "D:/out/car_01.usd", pipeline_step="layout",
                          config=str(config_path))

    options = parse_options(fake.file_calls[0]["options"])
    assert options["defaultMeshScheme"] == "none"


def test_export_asset_warns_and_skips_when_namespace_is_empty(fake_cmds):
    fake = fake_cmds(assemblies=[])

    exporter.export_asset("ghost_01", "D:/out/ghost_01.usd", pipeline_step="layout")

    assert fake.file_calls == []
    assert fake.warnings


# --- batch export ---------------------------------------------------------

def test_export_assets_writes_one_file_from_a_combined_selection(fake_cmds):
    fake = fake_cmds(namespaces={
        "hero_01": (["hero_01:hero_GRP"], "D:/show/assets/characters/hero.ma"),
        "sidekick_01": (["sidekick_01:side_GRP"], "D:/show/assets/characters/side.ma"),
    })

    exporter.export_assets(["hero_01", "sidekick_01"], "D:/out/layout.usd",
                           pipeline_step="layout")

    assert len(fake.file_calls) == 1
    assert fake.selected == ["hero_01:hero_GRP", "sidekick_01:side_GRP"]


def test_export_assets_applies_the_shared_asset_type_overrides(fake_cmds):
    fake = fake_cmds(namespaces={
        "hero_01": (["hero_01:hero_GRP"], "D:/show/assets/characters/hero.ma"),
        "sidekick_01": (["sidekick_01:side_GRP"], "D:/show/assets/characters/side.ma"),
    })

    exporter.export_assets(["hero_01", "sidekick_01"], "D:/out/layout.usd",
                           pipeline_step="layout")

    options = parse_options(fake.file_calls[0]["options"])
    assert options["exportSkels"] == "auto"


def test_export_assets_drops_asset_type_overrides_when_types_are_mixed(fake_cmds):
    """One file, one flag set: Character overrides can't apply to a Prop too."""
    fake = fake_cmds(namespaces={
        "hero_01": (["hero_01:hero_GRP"], "D:/show/assets/characters/hero.ma"),
        "crate_01": (["crate_01:crate_GRP"], "D:/show/assets/props/crate.ma"),
    })

    exporter.export_assets(["hero_01", "crate_01"], "D:/out/layout.usd",
                           pipeline_step="layout")

    options = parse_options(fake.file_calls[0]["options"])
    assert options["exportSkels"] == "none"
    assert any("Character" in w and "Prop" in w for w in fake.warnings)


def test_export_assets_skips_missing_namespaces_but_exports_the_rest(fake_cmds):
    fake = fake_cmds(namespaces={
        "hero_01": (["hero_01:hero_GRP"], "D:/show/assets/characters/hero.ma"),
        "ghost_01": ([], None),
    })

    exporter.export_assets(["hero_01", "ghost_01"], "D:/out/layout.usd",
                           pipeline_step="layout")

    assert fake.selected == ["hero_01:hero_GRP"]
    assert any("ghost_01" in w for w in fake.warnings)


# --- namespace stripping collisions ---------------------------------------

def no_strip_config(tmp_path):
    import yaml

    path = tmp_path / "no_strip.yaml"
    path.write_text(yaml.dump({
        "defaults": {"general": {"stripNamespaces": 0}},
        "asset_types": {"Prop": {"match": {"path_contains": ["/props/"]}}},
        "pipeline_steps": {"layout": {}},
    }), encoding="utf-8")
    return str(path)


def test_export_assets_refuses_when_stripping_would_collide(fake_cmds):
    """crate_01:root_GRP and crate_02:root_GRP both become /root_GRP."""
    fake = fake_cmds(namespaces={
        "crate_01": (["crate_01:root_GRP"], "D:/show/assets/props/crate.ma"),
        "crate_02": (["crate_02:root_GRP"], "D:/show/assets/props/crate.ma"),
    })

    exporter.export_assets(["crate_01", "crate_02"], "D:/out/layout.usd",
                           pipeline_step="layout")

    assert fake.file_calls == []
    assert any("root_GRP" in w for w in fake.warnings)


def test_export_assets_names_the_colliding_namespaces_in_the_warning(fake_cmds):
    fake = fake_cmds(namespaces={
        "crate_01": (["crate_01:root_GRP"], "D:/show/assets/props/crate.ma"),
        "crate_02": (["crate_02:root_GRP"], "D:/show/assets/props/crate.ma"),
    })

    exporter.export_assets(["crate_01", "crate_02"], "D:/out/layout.usd",
                           pipeline_step="layout")

    warning = " ".join(fake.warnings)
    assert "crate_01:root_GRP" in warning
    assert "crate_02:root_GRP" in warning


def test_export_assets_exports_when_stripped_names_stay_unique(fake_cmds):
    fake = fake_cmds(namespaces={
        "crate_01": (["crate_01:crate_a_GRP"], "D:/show/assets/props/crate.ma"),
        "crate_02": (["crate_02:crate_b_GRP"], "D:/show/assets/props/crate.ma"),
    })

    exporter.export_assets(["crate_01", "crate_02"], "D:/out/layout.usd",
                           pipeline_step="layout")

    assert len(fake.file_calls) == 1


def test_export_assets_allows_duplicate_names_when_not_stripping(fake_cmds, tmp_path):
    """Without stripping, the ns: prefix keeps the prims distinct."""
    fake = fake_cmds(namespaces={
        "crate_01": (["crate_01:root_GRP"], "D:/show/assets/props/crate.ma"),
        "crate_02": (["crate_02:root_GRP"], "D:/show/assets/props/crate.ma"),
    })

    exporter.export_assets(["crate_01", "crate_02"], "D:/out/layout.usd",
                           pipeline_step="layout", config=no_strip_config(tmp_path))

    assert len(fake.file_calls) == 1
    assert fake.warnings == []


def test_export_asset_strips_namespaces_by_default(fake_cmds):
    fake = fake_cmds(reference_path="D:/show/assets/characters/hero.ma")

    exporter.export_asset("hero_01", "D:/out/hero_01.usd", pipeline_step="layout")

    assert parse_options(fake.file_calls[0]["options"])["stripNamespaces"] == "1"


def test_export_assets_warns_and_skips_when_nothing_is_found(fake_cmds):
    fake = fake_cmds(namespaces={"ghost_01": ([], None)})

    exporter.export_assets(["ghost_01"], "D:/out/layout.usd", pipeline_step="layout")

    assert fake.file_calls == []
    assert fake.warnings
