import importlib.util
import json
import logging
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

from invasor import schema, tomlio
from invasor.modules import Form

from . import HERE

# The shape of a real MAKO v2 config (made-up values).
CONF = """version = 2

[global]
allow_fp16 = true

[[profile]]
active_in = [ "1000" ]
adaptive = false
flow_scale = 0.75
frame_generation_enabled = true
multiplier = 2
name = "default"
pacing = "none"
performance_mode = true
scaling_enabled = false
unknown_future_key = "kept"
"""


def load_backend():
    name = "pescao_backend_under_test"
    for n in [n for n in sys.modules if n == name or n.startswith(name + ".")]:
        del sys.modules[n]
    spec = importlib.util.spec_from_file_location(name, HERE / "backend.py", submodule_search_locations=[str(HERE)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class FakeGame:
    def info(self, appid):
        return {"1000": {"appid": "1000", "name": "Test Game", "shortcut": False}}.get(str(appid))

    def shortcut_exe(self, appid):
        return {"3000000001": '/games/Thing/Thing.exe'}.get(str(appid))


class FakeTask:
    def __init__(self, label):
        self.label, self.texts = label, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def update(self, fraction, text=""):
        self.texts.append(text)


class FakeHttp:
    """ctx.http: get_json answers `releases`; download writes b"tarball" at dest, or raises `deny`."""

    def __init__(self):
        self.releases, self.calls, self.deny = [], [], None

    def get_json(self, url, *, max_bytes):
        return self.releases

    def download(self, url, dest, *, checksum=None, task=None):
        self.calls.append((url, Path(dest).name, checksum, task))
        if self.deny:
            raise self.deny
        Path(dest).write_bytes(b"tarball")
        return {"path": str(dest)}


class FakeSteam:
    """ctx.steam's launch options, for one Steam that may lack set_launch_options."""

    def __init__(self):
        self.can, self.lines, self.verified = True, {}, True

    def supports(self, name):
        return self.can

    def launch_options(self, appid):
        return self.lines.get(str(appid), "")

    def set_launch_options(self, appid, line):
        self.lines[str(appid)] = line
        return {"applied": True, "verified": self.verified}


def github(version, sha256="ab" * 32):
    """GitHub's release list with one Renderer release."""
    name = f"MAKO-Renderer-v{version}-linux.tar.xz"
    asset = {"name": name, "browser_download_url": f"https://github.com/eugeniosegala/MAKO/releases/download/render-v{version}/{name}"}
    if sha256:
        asset["digest"] = f"sha256:{sha256}"
    return [{"tag_name": f"render-v{version}", "draft": False, "prerelease": False, "assets": [asset]}]


class FakeCtx:
    InvalidArgument = schema.InvalidArgument
    Unavailable = schema.Unavailable
    toml = tomlio

    def __init__(self):
        manifest = schema.parse_manifest(json.loads((HERE / "module.json").read_text()), "pescao")
        self.forms = {n: Form(f) for n, f in manifest["form_fields"].items()}
        self.game = FakeGame()
        self.log = logging.getLogger("test.pescao")
        self.http = FakeHttp()
        self.archive = type("Archive", (), {"extract": staticmethod(lambda *a, **k: [])})()
        self.steam = FakeSteam()
        self.tasks = []

    def task(self, label):
        self.tasks.append(FakeTask(label))
        return self.tasks[-1]


class Backend(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "mako-render" / "conf.toml"
        self.path.parent.mkdir()
        self.path.write_text(CONF)
        self.b = load_backend()
        self.b.mako.config_path = lambda env=None: self.path
        self.b._cli = lambda: None  # tests never ask the real mako-cli unless they say so
        self.ctx = FakeCtx()
        self.b.setup(self.ctx)
        self.b.updates.PREFIX = Path(d.name) / ".local"
        # The MAKO this Pescao is for; never the one installed on the machine running the tests.
        self.b.updates.installed = lambda: {"version": "5.8.0", "path": "/x", "local": True, "owner": "standalone"}

    def file(self):
        return tomllib.loads(self.path.read_text())

    def test_profile_values_are_validated_and_everything_else_kept(self):
        self.assertEqual(self.b.profile_get("default")["flow_scale"], 0.75)
        self.assertEqual(self.b.profile_set("default", "multiplier", 99), 5)  # clamped by the form
        self.assertEqual(self.b.profile_set("default", "flow_scale", 0.31), 0.3)
        with self.assertRaises(schema.InvalidArgument):
            self.b.profile_set("default", "pacing", "none")  # not a form field: kept, never set
        with self.assertRaises(schema.InvalidArgument):
            self.b.profile_set("default", "scaling_method", "xx")
        self.assertEqual(self.b.profile_set("default", "gpu", "AMD"), "AMD")
        self.assertEqual(self.b.profile_set("default", "gpu", ""), "")
        self.assertNotIn("gpu", self.file()["profile"][0])
        with self.assertRaises(schema.InvalidArgument):
            self.b.profile_set("default", "name", "x")
        p = self.file()["profile"][0]
        self.assertEqual((p["multiplier"], p["flow_scale"], p["unknown_future_key"], p["pacing"], p["active_in"]), (5, 0.3, "kept", "none", ["1000"]))
        self.assertTrue(self.path.with_name("conf.toml.invasor-backup").exists())

    def test_per_game_profile(self):
        self.b.profile_create("3x")
        self.assertEqual(self.b.game_profile("1000"), {"entry": "1000", "profile": "default", "custom": True})
        self.b.set_game_profile("1000", "3x")
        self.b.set_game_profile("3000000001", "3x")
        self.assertEqual(self.file()["profile"][1]["active_in"], ["1000", "3000000001"])
        self.assertNotIn("active_in", self.file()["profile"][0])
        self.assertEqual(self.b.profiles()[1]["games"], [{"entry": "1000", "name": "Test Game"}, {"entry": "3000000001", "name": None}])
        self.b.set_game_profile("1000", None)
        self.assertIsNone(self.b.game_profile("1000")["profile"])
        with self.assertRaises(schema.InvalidArgument):
            self.b.set_game_profile("1000", "ghost")

    def test_custom_profile_for_a_game(self):
        self.b.set_game_profile("2000", "default")  # "default" is now shared by two games
        self.assertFalse(self.b.game_profile("1000")["custom"])
        made = self.b.make_custom("1000")  # title from the game's name
        self.assertEqual(made, {"entry": "1000", "profile": "Test Game", "custom": True})
        self.assertEqual(self.b.game_profile("1000"), {"entry": "1000", "profile": "Test Game", "custom": True})
        own = self.file()["profile"][1]
        self.assertEqual((own["name"], own["flow_scale"], own["active_in"]), ("Test Game", 0.75, ["1000"]))
        self.assertEqual(self.file()["profile"][0]["active_in"], ["2000"])
        self.assertEqual(self.b.make_custom("1000")["profile"], "Test Game")  # already its own: kept

    def test_options_that_change_others(self):
        self.b.global_set("allow_fp16", False)
        self.b.profile_set("default", "ultra_performance", True)
        p = self.file()["profile"][0]
        # Since MAKO 4.5 FP16 is only the global choice: Ultra leaves it alone.
        # No frame_generation_model: MAKO FG, as MAKO 5.0 reads it, so Ultra's flow scale is 0.6.
        self.assertEqual((p["flow_scale"], p["performance_mode"], self.file()["global"]["allow_fp16"]), (0.6, True, False))
        with self.assertRaisesRegex(schema.InvalidArgument, "Ultra performance"):
            self.b.profile_set("default", "flow_scale", 0.9)
        self.assertEqual(self.b.profile_get("default")["flow_scale"], 0.6)
        self.assertEqual(self.b.profile_set("default", "frame_generation_model", "lossless-scaling"), "lossless-scaling")
        self.assertEqual(self.file()["profile"][0]["flow_scale"], 0.7)
        self.b.profile_set("default", "frame_generation_model", "mako-fg")
        # Ultra uses at least the Performance MAKO FG mode: shown that way, the stored one kept (as mako-ui does).
        self.assertEqual(self.b.profile_get("default")["mako_fg_mode"], "performance")
        self.assertNotIn("mako_fg_mode", self.file()["profile"][0])
        with self.assertRaisesRegex(schema.InvalidArgument, "Ultra performance"):
            self.b.profile_set("default", "mako_fg_mode", "quality")
        self.assertEqual(self.b.profile_set("default", "mako_fg_mode", "extra-performance"), "extra-performance")
        self.b.profile_set("default", "ultra_performance", False)
        p = self.file()["profile"][0]
        self.assertEqual((p["flow_scale"], p["performance_mode"], p["mako_fg_mode"]), (0.8, False, "extra-performance"))

    def test_mako_5_options(self):
        # A profile from before MAKO 5.0 shows MAKO's defaults for what it lacks.
        got = self.b.profile_get("default")
        self.assertEqual((got["frame_generation_model"], got["mako_fg_mode"], got["mailbox_presentation_compatibility"],
                          got["scaling_method"]), ("mako-fg", "balanced", False, "mako"))
        for key, value in (("frame_generation_model", "lossless-scaling"), ("mako_fg_mode", "quality"),
                           ("mailbox_presentation_compatibility", True), ("performance_mode", False)):
            self.assertEqual(self.b.profile_set("default", key, value), value)
        for key, value in (("frame_generation_model", "lsfg"), ("frame_generation_model", True), ("mako_fg_mode", "fast"),
                           ("mailbox_presentation_compatibility", "yes")):
            with self.subTest(key=key, value=value), self.assertRaises(schema.InvalidArgument):
                self.b.profile_set("default", key, value)
        text = self.path.read_text()
        for line in ('frame_generation_model = "lossless-scaling"', 'mako_fg_mode = "quality"', "mailbox_presentation_compatibility = true",
                     "performance_mode = false", 'unknown_future_key = "kept"'):
            self.assertIn(line, text)
        p = self.file()["profile"][0]
        self.assertEqual(list(p), sorted(p))  # still alphabetical, as mako-ui writes it
        self.b.profile_create("copy", copy_from="default")
        copy = self.file()["profile"][1]
        self.assertEqual((copy["frame_generation_model"], copy["mako_fg_mode"], copy["mailbox_presentation_compatibility"]),
                         ("lossless-scaling", "quality", True))

    def test_mako_5_5_options(self):
        # A profile from before MAKO 5.5 shows MAKO's defaults for anti_lag and overlay.
        got = self.b.profile_get("default")
        self.assertEqual(
            (got["anti_lag"], got["overlay"], got["overlay_style"], got["overlay_bar_position"],
             got["overlay_position"], got["overlay_size"], got["overlay_opacity"]),
            (False, False, "rectangle", "top", "top-left", "medium", 100),
        )
        for key, value in (
            ("anti_lag", True),
            ("overlay", True),
            ("overlay_style", "bar"),
            ("overlay_bar_position", "bottom"),
            ("overlay_position", "bottom-right"),
            ("overlay_size", "large"),
            ("overlay_opacity", 75),
        ):
            self.assertEqual(self.b.profile_set("default", key, value), value)
        self.assertEqual(self.b.profile_set("default", "overlay_opacity", 2), 10)  # clamped to min
        self.assertEqual(self.b.profile_set("default", "overlay_opacity", 75), 75)
        for key, value in (
            ("anti_lag", "yes"),
            ("overlay", 1),
            ("overlay_style", "compact"),
            ("overlay_bar_position", "left"),
            ("overlay_position", "middle"),
            ("overlay_size", "huge"),
            ("overlay_opacity", "high"),
        ):
            with self.subTest(key=key, value=value), self.assertRaises(schema.InvalidArgument):
                self.b.profile_set("default", key, value)
        p = self.file()["profile"][0]
        self.assertEqual(list(p), sorted(p))
        self.assertEqual(
            (p["anti_lag"], p["overlay"], p["overlay_style"], p["overlay_bar_position"],
             p["overlay_position"], p["overlay_size"], p["overlay_opacity"]),
            (True, True, "bar", "bottom", "bottom-right", "large", 75),
        )
        self.b.profile_create("copy", copy_from="default")
        copy = self.file()["profile"][1]
        self.assertEqual(
            (copy["anti_lag"], copy["overlay"], copy["overlay_style"], copy["overlay_opacity"]),
            (True, True, "bar", 75),
        )

    def test_mako_5_8_options(self):
        # A profile from before MAKO 5.8 shows MAKO's defaults and virtual frame_generation_type.
        got = self.b.profile_get("default")
        self.assertEqual(
            (got["frame_generation_type"], got["partitioned_real_fps"], got["fg_camera_input"],
             got["fg_movement_input"], got["fg_motion_boost"], got["scaling_anti_aliasing"]),
            ("fixed", 60, "off", "off", "off", False),
        )
        for key, value in (
            ("fg_camera_input", "right-stick"),
            ("fg_movement_input", "wasd"),
            ("fg_motion_boost", "strong"),
            ("scaling_anti_aliasing", True),
        ):
            self.assertEqual(self.b.profile_set("default", key, value), value)
        for key, value in (
            ("fg_camera_input", "gamepad"),
            ("fg_movement_input", "dpad"),
            ("fg_motion_boost", "mild"),
            ("scaling_anti_aliasing", "yes"),
            ("frame_generation_type", "turbo"),
        ):
            with self.subTest(key=key, value=value), self.assertRaises(schema.InvalidArgument):
                self.b.profile_set("default", key, value)
        # Switch Fixed -> Partitioned -> Adaptive -> Fixed; frame_generation_type is never written to conf.toml.
        self.assertEqual(self.b.profile_set("default", "frame_generation_type", "partitioned"), "partitioned")
        self.assertEqual(self.b.profile_get("default")["frame_generation_type"], "partitioned")
        self.assertEqual(self.b.profile_set("default", "partitioned_real_fps", 45), 45)
        self.assertEqual(self.b.profile_set("default", "frame_generation_type", "adaptive"), "adaptive")
        self.assertEqual(self.b.profile_get("default")["frame_generation_type"], "adaptive")
        self.assertEqual(self.b.profile_set("default", "frame_generation_type", "fixed"), "fixed")
        self.assertEqual(self.b.profile_get("default")["frame_generation_type"], "fixed")
        p = self.file()["profile"][0]
        self.assertNotIn("frame_generation_type", p)
        self.assertEqual(list(p), sorted(p))
        self.assertEqual(
            (p["fg_camera_input"], p["fg_movement_input"], p["fg_motion_boost"],
             p["scaling_anti_aliasing"], p["adaptive"], p["partitioned_real_fps"]),
            ("right-stick", "wasd", "strong", True, False, 0),
        )
        # Legacy "mild" value in conf.toml is normalized to "medium" when read.
        data = self.file()
        data["profile"][0]["fg_motion_boost"] = "mild"
        self.path.write_text(tomlio.dumps(data))
        self.assertEqual(self.b.profile_get("default")["fg_motion_boost"], "medium")

    def test_global(self):
        self.assertEqual(self.b.global_get(), {"allow_fp16": True, "dll": ""})
        self.b.global_set("allow_fp16", False)
        self.b.global_set("dll", "/x/Lossless.dll")
        self.assertEqual(self.file()["global"]["dll"], "/x/Lossless.dll")
        self.b.global_set("dll", "")
        self.assertEqual(self.file()["global"], {"allow_fp16": False})

    def test_profile_management_errors_are_clean(self):
        for call, args in (("profile_create", ("default",)), ("profile_rename", ("ghost", "x")),
                           ("profile_delete", ("ghost",)), ("profile_get", ("ghost",))):
            with self.subTest(call=call), self.assertRaises(schema.InvalidArgument) as cm:
                getattr(self.b, call)(*args)
            self.assertNotIn("'\"", str(cm.exception))

    def test_unsupported_or_broken_files_are_never_written(self):
        self.path.write_text("version = 3\n")
        with self.assertRaises(schema.Unavailable):
            self.b.profile_create("x")
        self.assertEqual(self.path.read_text(), "version = 3\n")
        self.assertIn("version", self.b.status()["error"])
        self.path.write_text("version = = 2")
        with self.assertRaises(schema.InvalidArgument):
            self.b.profiles()

    def test_new_profiles_match_mako_ui(self):
        # A profile as mako-ui creates it (MAKO 5.8.0), keys in its order.
        mako_ui = tomllib.loads("""[[profile]]
adaptive = false
adaptive_auto_base_fps_cap = false
adaptive_fractional_real_frame_priority = "auto"
adaptive_max_multiplier = 3
adaptive_stable_cadence = true
adaptive_target_refresh_rate = false
anti_lag = false
base_fps_cap = 0
dynamic_cadence_probe_interval_seconds = 2.0
dynamic_cadence_recovery = false
fg_camera_input = "off"
fg_motion_boost = "off"
fg_movement_input = "off"
flow_scale = 0.8
frame_generation_enabled = true
frame_generation_model = "mako-fg"
frame_generation_provisioned = true
frame_generation_refresh_threshold = 0
gamescope_vrr_mode = "follow-steam"
gpu_headroom_percent = 0
hdr_quality = "performance"
mailbox_presentation_compatibility = false
mako_fg_mode = "balanced"
multiplier = 2
name = "nuevo"
overlay = false
overlay_bar_position = "top"
overlay_opacity = 100
overlay_position = "top-left"
overlay_size = "medium"
overlay_style = "rectangle"
pacing = "none"
partitioned_real_fps = 0
performance_mode = false
scaling_anti_aliasing = false
scaling_enabled = false
scaling_factor = 1.5
scaling_method = "mako"
scaling_sharpness = 0.8
scaling_supersampling = false
swapchain_image_count_compatibility = false
target_fps = 120
ultra_performance = false
""")["profile"][0]
        self.b.profile_create("nuevo")
        ours = self.file()["profile"][1]
        self.assertEqual(list(ours.items()), list(mako_ui.items()))
        self.assertEqual([type(v) for v in ours.values()], [type(v) for v in mako_ui.values()])  # 2.0 stays a float

    def test_missing_file_is_created_on_first_change(self):
        self.path.unlink()
        self.assertEqual(self.b.profiles(), [])
        self.b.profile_create("default")
        self.assertEqual(self.file()["version"], 2)
        self.assertEqual(self.b.profiles()[0]["name"], "default")


    def test_updates_only_install_when_newer(self):
        u = self.b.updates
        calls = []
        self.ctx.http.releases = github("5.9.0")
        u.install = lambda archive, expected, extract: calls.append((Path(archive).read_bytes(), expected)) or "done"
        mine = {"path": "/x", "local": True, "owner": "standalone"}
        for have, state in ((None, "not_installed"), ({**mine, "version": "5.9.0"}, "up_to_date"),
                            ({**mine, "version": "5.10.0"}, "ahead"),
                            ({**mine, "version": "5.8.0", "owner": "decky"}, "decky"),
                            ({**mine, "version": "5.8.0", "local": False}, "system"),
                            ({**mine, "version": "5.8.0"}, "newer_available")):
            u.installed = lambda have=have: have
            with self.subTest(state=state):
                self.assertEqual(self.b.update_status()["state"], state)
                if state in ("up_to_date", "ahead", "decky", "system"):
                    with self.assertRaises(schema.InvalidArgument):
                        self.b.update_install()
                else:
                    self.assertEqual(self.b.update_install(), {"installed": "5.9.0"})
        self.assertEqual(calls, [(b"tarball", "5.9.0")] * 2)
        name = "MAKO-Renderer-v5.9.0-linux.tar.xz"
        url = f"https://github.com/eugeniosegala/MAKO/releases/download/render-v5.9.0/{name}"
        self.assertEqual([c[:3] for c in self.ctx.http.calls], [(url, name, ("sha256", "ab" * 32))] * 2)  # checked: no question
        self.assertEqual([c[3] for c in self.ctx.http.calls], self.ctx.tasks)
        self.assertEqual(self.ctx.tasks[0].label, "Updating MAKO Renderer to 5.9.0")
        self.assertEqual(list((u.PREFIX / "share").iterdir()), [])  # the download is removed

    def test_without_github_s_checksum_invasor_asks(self):
        u = self.b.updates
        self.ctx.http.releases = github("5.9.0", sha256=None)
        u.installed = lambda: None
        u.install = lambda *a: self.fail("must not install")
        self.ctx.http.deny = schema.Unavailable("the download wasn't allowed")
        with self.assertRaisesRegex(schema.Unavailable, "wasn't allowed"):
            self.b.update_install()
        self.assertIsNone(self.ctx.http.calls[0][2])  # no checksum: ctx.http asks the user

    def test_a_new_major_version_is_never_installed(self):
        u = self.b.updates
        self.ctx.http.releases = github("6.0.0")
        u.installed = lambda: {"version": "5.8.0", "path": "/x", "local": True, "owner": "standalone"}
        st = self.b.update_status()
        self.assertEqual((st["state"], st["latest_compat"], st["installed_compat"]), ("newer_available", "unsupported", "tested"))
        with self.assertRaisesRegex(schema.InvalidArgument, "new major version"):
            self.b.update_install()
        self.assertEqual(self.ctx.http.calls, [])

    def test_an_older_major_version_is_not_edited_but_updated(self):
        # MAKO 4.x: profiles aren't written with MAKO 5's options (Pescao 0.3.x is for it), but 5.8 installs over it.
        u = self.b.updates
        self.ctx.http.releases = github("5.8.0")
        u.installed = lambda: {"version": "4.6.0", "path": "/x", "local": True, "owner": "standalone"}
        u.install = lambda archive, expected, extract: "done"
        c = self.b.compat()
        self.assertEqual((c["installed"], c["compat"], c["tested"]), ("4.6.0", "unsupported", "5.8"))
        self.assertRegex(c["blocked"], r"MAKO 4\.6\.0 is from an older series: this Pescao needs MAKO 5\.x.*Pescao 0\.3\.x")
        before = self.path.read_text()
        for call, args in (("profile_set", ("default", "multiplier", 3)), ("profile_create", ("new",)), ("make_custom", ("2000",)),
                           ("set_game_profile", ("1000", None)), ("global_set", ("allow_fp16", False)), ("profile_delete", ("default",))):
            with self.subTest(call=call), self.assertRaisesRegex(schema.Unavailable, "older series"):
                getattr(self.b, call)(*args)
        self.assertEqual(self.path.read_text(), before)  # never written
        self.assertEqual(self.b.profiles()[0]["name"], "default")  # reading still works
        st = self.b.update_status()
        self.assertEqual((st["state"], st["latest_compat"], st["installed_compat"]), ("newer_available", "tested", "unsupported"))
        self.assertEqual(self.b.update_install(), {"installed": "5.8.0"})
        u.installed = lambda: {"version": "5.8.0", "path": "/x", "local": True, "owner": "standalone"}
        self.assertIsNone(self.b.compat()["blocked"])
        self.assertEqual(self.b.profile_set("default", "multiplier", 3), 3)

    def test_newer_unknown_or_missing_mako_is_not_blocked(self):
        for have in (None, {"version": None, "path": "/x", "local": True, "owner": None},
                     {"version": "6.0.0", "path": "/x", "local": True, "owner": "standalone"}):
            self.b.updates.installed = lambda have=have: have
            with self.subTest(have=have):
                self.assertIsNone(self.b.compat()["blocked"])
                self.assertEqual(self.b.profile_set("default", "multiplier", 4), 4)

    def test_launch_option_like_mako_ui(self):
        self.assertEqual(self.b.launch_option("default")["line"], "MAKO_PROFILE='default' ~/.local/bin/mako-launch %command%")
        self.b.profile_create("it's")
        self.assertEqual(self.b.launch_option("it's")["line"], "MAKO_PROFILE='it'\\''s' ~/.local/bin/mako-launch %command%")
        self.assertEqual(self.b.launch_option()["line"], "~/.local/bin/mako-launch %command%")
        with self.assertRaises(schema.InvalidArgument):
            self.b.launch_option("ghost")

    def test_launch_option_merged_into_the_game_s_own(self):
        m = self.b.merged
        line = "~/.local/bin/mako-launch %command%"
        self.assertEqual(m("", "p"), f"MAKO_PROFILE='p' {line}")
        self.assertEqual(m("PROTON_LOG=1 FOO='a  b' mangohud %command% -dx12", "p"),
                         f"MAKO_PROFILE='p' PROTON_LOG=1 FOO='a  b' mangohud {line} -dx12")
        self.assertEqual(m("X=1 MAKO_PROFILE='old one' ~/.local/bin/mako-launch %command%", "p"), f"MAKO_PROFILE='p' X=1 {line}")
        self.assertEqual(m("MAKO_PROFILE='it'\\''s' mako-launch %command%", "p"), f"MAKO_PROFILE='p' {line}")
        self.assertEqual(m("-novid -high", "p"), f"MAKO_PROFILE='p' {line} -novid -high")  # only game arguments
        mine = "WINE_X=1 MAKO_PROFILE='p' ~/.local/bin/mako-launch %command% --skip"
        self.assertEqual(m(mine, "p"), mine)  # already there: left exactly as the user wrote it
        mine = "WINE_X=1 MAKO_PROFILE='The Witcher 3' ~/.local/bin/mako-launch %command%"
        self.assertEqual(m(mine, "The Witcher 3"), mine)

    def test_launch_option_taken_out(self):
        w = self.b.without
        self.assertEqual(w("MAKO_PROFILE='The Witcher 3' ~/.local/bin/mako-launch %command%"), "")  # only %command% left: nothing
        self.assertEqual(w("WINE_X=1 MAKO_PROFILE='p' ~/.local/bin/mako-launch %command% --skip"), "WINE_X=1 %command% --skip")
        self.assertEqual(w("mangohud %command%"), "mangohud %command%")
        self.assertEqual(w(""), "")

    def test_remove_launch_option(self):
        steam = self.ctx.steam
        steam.lines["1000"] = "FOO=1 MAKO_PROFILE='default' ~/.local/bin/mako-launch %command%"
        self.assertEqual(self.b.remove_launch_option("1000"), {"line": "FOO=1 %command%", "verified": True})
        self.assertEqual(steam.lines["1000"], "FOO=1 %command%")
        steam.lines["2000"] = "MAKO_PROFILE='default' ~/.local/bin/mako-launch %command%"
        self.assertEqual(self.b.remove_launch_option("2000")["line"], "")
        steam.can = False
        with self.assertRaises(schema.Unavailable):
            self.b.remove_launch_option("1000")

    def test_apply_launch_option(self):
        steam = self.ctx.steam
        steam.lines["1000"] = "mangohud %command%"
        self.assertTrue(self.b.launch_option("default")["can_apply"])
        r = self.b.apply_launch_option("1000", "default")
        self.assertEqual(r, {"line": "MAKO_PROFILE='default' mangohud ~/.local/bin/mako-launch %command%", "verified": True})
        self.assertEqual(steam.lines["1000"], r["line"])
        self.assertEqual(self.b.apply_launch_option("1000", "default")["line"], r["line"])  # applying again changes nothing
        with self.assertRaises(schema.InvalidArgument):
            self.b.apply_launch_option("1000", "ghost")
        steam.can = False
        self.assertFalse(self.b.launch_option("default")["can_apply"])
        with self.assertRaisesRegex(schema.Unavailable, "copy"):
            self.b.apply_launch_option("1000", "default")

    def test_battery_and_ac_settings_become_one(self):
        data = self.file()
        data["profile"][0]["handheld"] = {"multiplier": 3}
        data["profile"][0]["docked"] = {"multiplier": 4}
        self.path.write_text(tomlio.dumps(data))
        self.assertTrue(self.b.profiles()[0]["power_modes"])
        self.assertTrue(self.b.profile_unify("default"))
        self.assertFalse(self.b.profiles()[0]["power_modes"])
        self.assertNotIn("handheld", self.file()["profile"][0])
        self.assertNotIn("docked", self.file()["profile"][0])
        with self.assertRaises(schema.InvalidArgument):
            self.b.profile_unify("ghost")

    def test_rename_and_delete_touch_only_conf_toml(self):
        before = sorted(p.name for p in self.path.parent.iterdir())
        self.b.profile_rename("default", "renamed")
        self.assertEqual(self.b.launch_option("renamed")["line"], "MAKO_PROFILE='renamed' ~/.local/bin/mako-launch %command%")
        self.b.profile_delete("renamed")
        after = sorted(p.name for p in self.path.parent.iterdir())
        self.assertEqual([n for n in after if n not in before], ["conf.toml.invasor-backup"])

    def test_launcher(self):
        import os
        os.environ["MAKO_LAUNCH_CONFIG"] = str(self.path.parent / "launcher.conf")
        self.addCleanup(os.environ.pop, "MAKO_LAUNCH_CONFIG")
        self.assertEqual(
            self.b.launcher_get(),
            {
                "disable_steam_overlay": True,
                "enable_hdr": False,
                "enable_zink": False,
                "zink_gamescope_composition": True,
                "force_alsa_audio": False,
            },
        )
        self.assertTrue(self.b.launcher_set("enable_zink", True))
        self.assertFalse(self.b.launcher_set("zink_gamescope_composition", False))
        self.assertTrue(self.b.launcher_set("enable_hdr", True))  # kept as disable_hdr_exposure, as mako-ui does
        self.assertFalse(self.b.launcher_set("disable_steam_overlay", False))
        self.assertEqual(
            (self.path.parent / "launcher.conf").read_text(),
            "version=1\ndisable_hdr_exposure=0\ndisable_steam_overlay=0\nenable_zink=1\nzink_gamescope_composition=0\nforce_alsa_audio=0\n",
        )
        self.assertEqual(
            self.b.launcher_get(),
            {
                "disable_steam_overlay": False,
                "enable_hdr": True,
                "enable_zink": True,
                "zink_gamescope_composition": False,
                "force_alsa_audio": False,
            },
        )
        (self.path.parent / "launcher.conf").write_text("version=9\n")
        with self.assertRaises(schema.Unavailable):
            self.b.launcher_set("enable_zink", False)
        self.assertEqual((self.path.parent / "launcher.conf").read_text(), "version=9\n")  # never overwritten

    def fake_cli(self, code, message=""):
        p = self.path.parent / "fake-cli"
        p.write_text(f"#!/bin/sh\necho '{message}'\nexit {code}\n")
        p.chmod(0o755)
        self.b._cli = lambda: str(p)

    def test_mako_validates_every_change(self):
        before = self.path.read_text()
        self.fake_cli(1, "Validation failed: multiplier must be between 2 and 5")
        with self.assertRaisesRegex(schema.InvalidArgument, "MAKO rejected the change: multiplier must be"):
            self.b.profile_set("default", "multiplier", 3)
        self.assertEqual(self.path.read_text(), before)  # original untouched
        self.assertIn("multiplier must be", self.b.status()["mako_problem"])
        self.fake_cli(0, "Validation success")
        self.assertEqual(self.b.profile_set("default", "multiplier", 3), 3)
        self.assertEqual(self.file()["profile"][0]["multiplier"], 3)
        self.assertIsNone(self.b.status()["mako_problem"])

    def test_a_broken_validator_does_not_block(self):
        self.b._cli = lambda: str(self.path.parent / "missing-cli")
        with self.assertLogs("test.pescao", "WARNING"):
            self.assertEqual(self.b.profile_set("default", "multiplier", 4), 4)


if __name__ == "__main__":
    unittest.main()
