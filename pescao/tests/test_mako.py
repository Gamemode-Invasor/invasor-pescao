import unittest
from pathlib import Path

import mako


def config():
    return {"version": 2, "global": {"allow_fp16": True}, "profile": [
        {"active_in": ["1000", "Other.exe"], "multiplier": 2, "name": "default"},
        {"multiplier": 3, "name": "3x"},
    ]}


class Paths(unittest.TestCase):
    def test_config_path(self):
        self.assertEqual(mako.config_path({"MAKO_CONFIG": "/x/c.toml"}), Path("/x/c.toml"))
        self.assertEqual(mako.config_path({"XDG_CONFIG_HOME": "/cfg"}), Path("/cfg/mako-render/conf.toml"))
        self.assertEqual(mako.config_path({}), Path.home() / ".config/mako-render/conf.toml")


class Profiles(unittest.TestCase):
    def test_check(self):
        mako.check(config())
        for bad in ({"version": 1}, {"version": 2, "global": []}, {"version": 2, "profile": {"name": "x"}}):
            with self.subTest(data=bad), self.assertRaises(ValueError):
                mako.check(bad)

    def test_create_copy_rename_delete(self):
        data = config()
        p = mako.create(data, " New ", {"multiplier": 2, "flow_scale": 1.0})
        self.assertEqual(list(p), ["flow_scale", "multiplier", "name", "pacing"])  # alphabetical, like mako-ui
        self.assertEqual(p["name"], "New")
        copy = mako.create(data, "Copy", {}, copy_from="default")
        self.assertNotIn("active_in", copy)  # its games stay with the original
        self.assertEqual(copy["multiplier"], 2)
        mako.rename(data, "Copy", "Renamed")
        self.assertEqual(mako.names(data), ["default", "3x", "New", "Renamed"])
        mako.delete(data, "Renamed")
        self.assertNotIn("Renamed", mako.names(data))
        for bad in ("", "  ", "3x", "x" * 65):
            with self.subTest(name=bad), self.assertRaises(ValueError):
                mako.create(data, bad, {})
        with self.assertRaises(KeyError):
            mako.rename(data, "ghost", "z")

    def test_values_and_global(self):
        data = config()
        mako.set_value(mako.find(data, "3x"), "flow_scale", 0.5)
        self.assertEqual(mako.find(data, "3x")["flow_scale"], 0.5)
        for key in ("name", "active_in"):
            with self.assertRaises(ValueError):
                mako.set_value(mako.find(data, "3x"), key, "x")
        mako.set_global(data, "dll", "/x/Lossless.dll")
        self.assertEqual(data["global"]["dll"], "/x/Lossless.dll")
        mako.set_global(data, "dll", "")
        self.assertNotIn("dll", data["global"])
        mako.set_value(mako.find(data, "3x"), "gpu", "AMD")
        self.assertEqual(mako.find(data, "3x")["gpu"], "AMD")
        mako.set_value(mako.find(data, "3x"), "gpu", "")
        self.assertNotIn("gpu", mako.find(data, "3x"))  # empty = automatic: left out
        self.assertNotIn("gpu", mako.create(data, "Fresh", {"gpu": "", "multiplier": 2}))


class PerGame(unittest.TestCase):
    def test_entries_are_numeric_ids_for_steam_and_shortcuts(self):
        self.assertEqual(mako.game_entry("1245620"), "1245620")
        self.assertEqual(mako.game_entry(3000000001), "3000000001")
        for bad in ("../1", "", "Game.exe", "12a"):
            with self.subTest(appid=bad), self.assertRaises(ValueError):
                mako.game_entry(bad)

    def test_one_profile_per_game_and_other_entries_untouched(self):
        data = config()
        self.assertEqual(mako.game_profile(data, "1000"), "default")
        mako.assign(data, "1000", "3x")
        self.assertEqual(mako.game_profile(data, "1000"), "3x")
        self.assertEqual(mako.find(data, "default")["active_in"], ["Other.exe"])  # not ours: kept
        mako.assign(data, "1000", "3x")  # twice: still once
        self.assertEqual(mako.find(data, "3x")["active_in"], ["1000"])
        mako.assign(data, "1000", None)
        self.assertIsNone(mako.game_profile(data, "1000"))
        self.assertNotIn("active_in", mako.find(data, "3x"))  # empty list removed
        with self.assertRaises(KeyError):
            mako.assign(data, "1000", "ghost")



class Custom(unittest.TestCase):
    def test_own_profile_copies_the_current_one(self):
        data = config()  # "1000" uses "default" (shared with Other.exe)
        name = mako.make_custom(data, "1000", "Test Game", {"multiplier": 9})
        self.assertEqual(name, "Test Game")
        own = mako.find(data, "Test Game")
        self.assertEqual((own["multiplier"], own["active_in"]), (2, ["1000"]))  # copied from "default"
        self.assertEqual(mako.find(data, "default")["active_in"], ["Other.exe"])
        self.assertTrue(mako.is_custom(data, "Test Game", "1000"))

    def test_already_own_is_kept_and_defaults_when_no_profile(self):
        data = config()
        first = mako.make_custom(data, "1000", "Test Game", {})
        self.assertEqual(mako.make_custom(data, "1000", "Renamed In Steam", {}), first)  # no duplicate
        fresh = mako.make_custom(data, "2000", "Other Game", {"multiplier": 4, "flow_scale": 1.0})
        self.assertEqual(mako.find(data, fresh)["multiplier"], 4)

    def test_names_are_unique_and_bounded(self):
        data = config()
        self.assertEqual(mako.unique_name(data, "3x"), "3x (2)")
        mako.create(data, "3x (2)", {})
        self.assertEqual(mako.unique_name(data, "3x"), "3x (3)")
        self.assertLessEqual(len(mako.unique_name(data, "x" * 200)), mako.MAX_NAME)
        self.assertEqual(mako.unique_name(data, "  "), "Game")
        self.assertFalse(mako.is_custom(data, "default", "1000"))  # shared with Other.exe



class StringActiveIn(unittest.TestCase):
    """mako-ui may write a single game as a plain string: active_in = "878670"."""

    def data(self):
        return {"version": 2, "profile": [{"active_in": "878670", "name": "default"}, {"name": "2x"}]}

    def test_whole_entries_only(self):
        data = self.data()
        self.assertEqual(mako.game_profile(data, "878670"), "default")
        self.assertIsNone(mako.game_profile(data, "87"))  # not a substring match
        self.assertTrue(mako.is_custom(data, "default", "878670"))

    def test_assign_and_remove(self):
        data = self.data()
        mako.assign(data, "1000", "default")
        self.assertEqual(mako.find(data, "default")["active_in"], ["878670", "1000"])
        data = self.data()
        mako.assign(data, "878670", "2x")
        self.assertNotIn("active_in", mako.find(data, "default"))
        self.assertEqual(mako.find(data, "2x")["active_in"], ["878670"])
        self.assertEqual(mako.games({"active_in": 5}), [])



class OffAndOn(unittest.TestCase):
    def test_turning_back_on_reuses_the_games_profile(self):
        data = config()
        name = mako.make_custom(data, "2000", "Some Game", {"multiplier": 2})
        mako.set_value(mako.find(data, name), "multiplier", 5)
        mako.assign(data, "2000", None)  # off: the profile stays, unused
        self.assertEqual(mako.make_custom(data, "2000", "Some Game", {"multiplier": 2}), "Some Game")
        self.assertEqual(mako.find(data, "Some Game")["multiplier"], 5)
        self.assertEqual(mako.names(data).count("Some Game"), 1)



class MakoUiRules(unittest.TestCase):
    """The side effects mako-ui (MAKO 5.8) applies when an option changes."""

    def profile(self, **kw):
        data = {"version": 2, "global": {"allow_fp16": False}, "profile": [{"name": "p", "flow_scale": 0.5, "performance_mode": False, **kw}]}
        return data, data["profile"][0]

    def test_ultra_performance_is_a_locking_preset(self):
        for model, ultra_scale in ((None, 0.6), ("mako-fg", 0.6), ("lossless-scaling", 0.7)):
            with self.subTest(model=model):
                data, p = self.profile(scaling_enabled=True, **({"frame_generation_model": model} if model else {}))
                self.assertEqual(mako.change(data, p, "ultra_performance", True), ["flow_scale", "performance_mode"])
                # performance_mode goes on with either model, as mako-ui does (MAKO FG ignores it).
                self.assertEqual((p["flow_scale"], p["performance_mode"], data["global"]["allow_fp16"]), (ultra_scale, True, False))
                for key, value in (("flow_scale", 0.9), ("performance_mode", False), ("scaling_method", "ls1"),
                                   ("mako_fg_mode", "quality"), ("mako_fg_mode", "balanced")):
                    with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, "Ultra performance"):
                        mako.change(data, p, key, value)
                self.assertNotIn("mako_fg_mode", p)  # MAKO raises it while Ultra is on; the stored one is kept
                mako.change(data, p, "ultra_performance", False)
                self.assertEqual((p["flow_scale"], p["performance_mode"]), (0.8, False))
                mako.change(data, p, "flow_scale", 0.9)
                mako.change(data, p, "mako_fg_mode", "quality")
                self.assertEqual((p["flow_scale"], p["mako_fg_mode"]), (0.9, "quality"))

    def test_new_keys_go_in_alphabetical_place_others_stay(self):
        data, p = self.profile()  # name, flow_scale, performance_mode: not alphabetical (made by hand)
        mako.change(data, p, "mako_fg_mode", "quality")
        mako.change(data, p, "adaptive", True)
        mako.change(data, p, "zzz", 1)
        self.assertEqual(list(p), ["adaptive", "mako_fg_mode", "name", "flow_scale", "performance_mode", "zzz"])
        data, p = self.profile(multiplier=2)
        p = {k: p[k] for k in sorted(p)}
        mako.change(data, p, "frame_generation_model", "mako-fg")
        mako.change(data, p, "anti_lag", True)
        mako.change(data, p, "overlay", True)
        mako.change(data, p, "overlay_style", "bar")
        self.assertEqual(list(p), sorted(p))

    def test_the_model_sets_ultra_s_flow_scale(self):
        data, p = self.profile(ultra_performance=True, flow_scale=0.6, performance_mode=True)
        self.assertEqual(mako.change(data, p, "frame_generation_model", "lossless-scaling"), ["flow_scale"])
        self.assertEqual((p["flow_scale"], p["performance_mode"]), (0.7, True))  # LSFG Performance, already on
        mako.change(data, p, "frame_generation_model", "mako-fg")
        self.assertEqual(p["flow_scale"], 0.6)
        self.assertEqual(mako.change(data, p, "mako_fg_mode", "extra-performance"), [])
        data, p = self.profile(ultra_performance=True, flow_scale=0.6)  # performance_mode false (by hand)
        self.assertEqual(mako.change(data, p, "frame_generation_model", "lossless-scaling"), ["flow_scale", "performance_mode"])
        self.assertTrue(p["performance_mode"])  # the file says what shown() shows
        data, p = self.profile()  # without Ultra the model changes nothing else
        self.assertEqual(mako.change(data, p, "frame_generation_model", "lossless-scaling"), [])
        self.assertEqual(p["flow_scale"], 0.5)
        mako.change(data, p, "performance_mode", True)  # LSFG Quality / Performance: free without Ultra
        self.assertTrue(p["performance_mode"])

    def test_shown_as_mako_uses_it(self):
        values = {"ultra_performance": False, "flow_scale": 0.5, "performance_mode": False, "mako_fg_mode": "quality",
                  "frame_generation_model": "mako-fg", "scaling_enabled": True, "scaling_method": "ls1"}
        self.assertEqual(mako.shown(values), values)
        ultra = {**values, "ultra_performance": True}
        self.assertEqual(mako.shown(ultra), {**ultra, "flow_scale": 0.6, "performance_mode": True, "mako_fg_mode": "performance",
                                             "scaling_method": "mako"})
        lsfg = {**ultra, "frame_generation_model": "lossless-scaling", "mako_fg_mode": "extra-performance", "scaling_enabled": False}
        self.assertEqual(mako.shown(lsfg), {**lsfg, "flow_scale": 0.7, "performance_mode": True})
        self.assertEqual(ultra["mako_fg_mode"], "quality")  # not changed in place

    def test_scaling_method_is_free_without_scaling(self):
        data, p = self.profile(ultra_performance=True, scaling_enabled=False)
        mako.change(data, p, "scaling_method", "mako")
        self.assertEqual(p["scaling_method"], "mako")

    def test_cadence_recovery_and_real_frame_caps_exclude_each_other(self):
        data, p = self.profile(adaptive_auto_base_fps_cap=True, adaptive_fractional_real_frame_priority="high", base_fps_cap=60,
                               gpu_headroom_percent=10, partitioned_real_fps=45)
        mako.change(data, p, "dynamic_cadence_recovery", True)
        self.assertEqual((p["adaptive_auto_base_fps_cap"], p["adaptive_fractional_real_frame_priority"], p["base_fps_cap"],
                          p["gpu_headroom_percent"], p["partitioned_real_fps"]), (False, "auto", 0, 0, 0))
        for key, value in (("base_fps_cap", 30), ("adaptive_auto_base_fps_cap", True), ("adaptive_fractional_real_frame_priority", "low"),
                           ("gpu_headroom_percent", 15), ("partitioned_real_fps", 40)):
            p["dynamic_cadence_recovery"] = True
            with self.subTest(key=key):
                mako.change(data, p, key, value)
                self.assertFalse(p["dynamic_cadence_recovery"])
        p["dynamic_cadence_recovery"] = True
        mako.change(data, p, "base_fps_cap", 0)  # removing a cap doesn't
        mako.change(data, p, "gpu_headroom_percent", 0)
        mako.change(data, p, "partitioned_real_fps", 0)
        self.assertTrue(p["dynamic_cadence_recovery"])

    def test_frame_generation_type_is_virtual_and_maps_to_adaptive_and_partitioned(self):
        self.assertEqual(mako.fg_type({}), "fixed")
        self.assertEqual(mako.fg_type({"adaptive": False, "partitioned_real_fps": 0}), "fixed")
        self.assertEqual(mako.fg_type({"adaptive": True, "partitioned_real_fps": 60}), "adaptive")
        self.assertEqual(mako.fg_type({"adaptive": False, "partitioned_real_fps": 45}), "partitioned")

        data = mako.new_config()
        fixed = mako.create(data, "Fixed", {"frame_generation_type": "fixed", "partitioned_real_fps": 60})
        self.assertNotIn("frame_generation_type", fixed)
        self.assertEqual((fixed["adaptive"], fixed["partitioned_real_fps"]), (False, 0))

        part = mako.create(data, "Part", {"frame_generation_type": "partitioned", "partitioned_real_fps": 45})
        self.assertNotIn("frame_generation_type", part)
        self.assertEqual((part["adaptive"], part["partitioned_real_fps"]), (False, 45))

        data, p = self.profile(adaptive=False, partitioned_real_fps=0, dynamic_cadence_recovery=True)
        self.assertEqual(mako.change(data, p, "frame_generation_type", "partitioned"),
                         ["adaptive", "dynamic_cadence_recovery", "partitioned_real_fps"])
        self.assertEqual((p["adaptive"], p["partitioned_real_fps"], p["dynamic_cadence_recovery"]), (False, 60, False))
        self.assertNotIn("frame_generation_type", p)

        mako.change(data, p, "partitioned_real_fps", 45)
        self.assertEqual(mako.change(data, p, "frame_generation_type", "adaptive"), ["adaptive"])
        self.assertEqual((p["adaptive"], p["partitioned_real_fps"]), (True, 45))  # preserved for switching back

        self.assertEqual(mako.change(data, p, "frame_generation_type", "partitioned"), ["adaptive", "dynamic_cadence_recovery"])
        self.assertEqual((p["adaptive"], p["partitioned_real_fps"]), (False, 45))

        self.assertEqual(mako.change(data, p, "frame_generation_type", "fixed"), ["adaptive", "partitioned_real_fps"])
        self.assertEqual((p["adaptive"], p["partitioned_real_fps"]), (False, 0))

        with self.assertRaises(ValueError):
            mako.change(data, p, "frame_generation_type", "other")

        for bad in ("60", True, -5):
            with self.subTest(bad=bad):
                self.assertEqual(mako.fg_type({"adaptive": False, "partitioned_real_fps": bad}), "fixed")
                data, malformed = self.profile(adaptive=False, partitioned_real_fps=bad)
                self.assertIn("partitioned_real_fps", mako.change(data, malformed, "frame_generation_type", "partitioned"))
                self.assertEqual(malformed["partitioned_real_fps"], 60)

    def test_one_setting_for_battery_and_ac(self):
        data, p = self.profile(multiplier=2, handheld={"multiplier": 3}, docked={"multiplier": 4})
        self.assertTrue(mako.has_power_modes(p))
        mako.unify(p)
        self.assertFalse(mako.has_power_modes(p))
        self.assertEqual(p, {"name": "p", "flow_scale": 0.5, "performance_mode": False, "multiplier": 2})
        mako.unify(p)  # nothing to remove: no change
        self.assertEqual(p["multiplier"], 2)


if __name__ == "__main__":
    unittest.main()
