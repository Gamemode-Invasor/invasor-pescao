"""MAKO Renderer's configuration (v2), as plain data: where it lives and how its profiles
and per-game matching (`active_in`) are changed. No I/O besides finding paths; tested
on its own (tests/test_mako.py).

    version = 2
    [global]            allow_fp16, dll (optional)
    [[profile]]         name, active_in = ["<steam appid>", "Game.exe", …], multiplier, …
                        (MAKO 5.0 added frame_generation_model, mako_fg_mode and
                        mailbox_presentation_compatibility; 5.5 added anti_lag and
                        overlay options; 5.8 added partitioned_real_fps, fg_camera_input,
                        fg_movement_input, fg_motion_boost and scaling_anti_aliasing;
                        MAKO uses its defaults for those a profile doesn't have, and so
                        does Pescao.)
    [profile.handheld]  optional (MAKO 4.5+, set in mako-ui), with [profile.docked]: the
    [profile.docked]    profile's options on battery and on AC. Pescao edits one general
                        set of options, so it only offers to remove these (unify).

MAKO applies the profile whose `active_in` contains the game's Steam app id (as a
string) or its executable/process name (MAKO_PROFILE, set at launch, wins over that).
A game should be in one profile at most. The same format as lsfg-vk 2, which MAKO
comes from; mako-ui's own side files (profile-metadata.json…) aren't touched.
"""
import os
from pathlib import Path

VERSION = 2
MAX_NAME = 64


def config_path(env=None):
    """Where MAKO reads its config: $MAKO_CONFIG, else $XDG_CONFIG_HOME/mako-render/conf.toml."""
    env = os.environ if env is None else env
    if env.get("MAKO_CONFIG"):
        return Path(env["MAKO_CONFIG"])
    base = Path(env["XDG_CONFIG_HOME"]) if env.get("XDG_CONFIG_HOME") else Path.home() / ".config"
    return base / "mako-render" / "conf.toml"


def check(data):
    """Raise ValueError unless `data` is a config we can safely change (v2, right shape)."""
    if data.get("version", VERSION) != VERSION:
        raise ValueError(f"MAKO config version {data.get('version')!r} isn't supported (only {VERSION})")
    if not isinstance(data.get("global", {}), dict):
        raise ValueError("MAKO config: [global] isn't a table")
    profiles = data.get("profile", [])
    if not isinstance(profiles, list) or not all(isinstance(p, dict) for p in profiles):
        raise ValueError("MAKO config: profiles aren't [[profile]] tables")


def new_config():
    return {"version": VERSION, "global": {}, "profile": []}


def profiles(data):
    return data.setdefault("profile", [])


def names(data):
    return [p.get("name") for p in data.get("profile", []) if isinstance(p.get("name"), str)]


def find(data, name):
    for p in data.get("profile", []):
        if p.get("name") == name:
            return p
    raise KeyError(f"no profile named {name!r}")


def check_name(data, name, current=None):
    if not isinstance(name, str) or not name.strip():
        raise ValueError("a profile needs a name")
    name = name.strip()
    if len(name) > MAX_NAME:
        raise ValueError(f"profile names are {MAX_NAME} characters at most")
    if name != current and name in names(data):
        raise ValueError(f"there's already a profile named {name!r}")
    return name


def create(data, name, values, copy_from=None):
    """Add a profile: a copy of `copy_from` (without its games) or `values`. Keys are
    written alphabetically, as mako-ui does."""
    name = check_name(data, name)
    if copy_from:
        base = dict(find(data, copy_from))
    else:
        base = {**FIXED, **{k: v for k, v in values.items() if not (k in OPTIONAL_TEXT and v == "")}}
        if "frame_generation_type" in base:
            fg = base.pop("frame_generation_type")
            if fg == "adaptive":
                base["adaptive"] = True
                base["partitioned_real_fps"] = 0
            elif fg == "partitioned":
                base["adaptive"] = False
                base["partitioned_real_fps"] = base.get("partitioned_real_fps") or DEFAULT_PARTITIONED_REAL_FPS
            else:
                base["adaptive"] = False
                base["partitioned_real_fps"] = 0
    base.pop("active_in", None)
    base["name"] = name
    profile = {k: base[k] for k in sorted(base)}
    profiles(data).append(profile)
    return profile


def rename(data, old, new):
    """Rename a profile; returns its new (trimmed) name."""
    profile = find(data, old)
    profile["name"] = check_name(data, new, current=old)
    return profile["name"]


def delete(data, name):
    data["profile"] = [p for p in data.get("profile", []) if p.get("name") != name]


POWER_MODES = ("handheld", "docked")


def has_power_modes(profile):
    """The profile has separate battery/AC options: MAKO uses those instead of its
    general ones whenever it knows the power source (always, on a Steam Deck)."""
    return any(isinstance(profile.get(m), dict) for m in POWER_MODES)


def unify(profile):
    """One set of options for battery and AC: the general ones (the profile's own keys)."""
    for m in POWER_MODES:
        profile.pop(m, None)


# Profile keys mako-ui writes in every new profile that aren't options here ("none" is
# the only pacing MAKO supports).
FIXED = {"pacing": "none"}

# Text options where empty means "automatic": the key is left out instead.
OPTIONAL_TEXT = ("gpu", "dll")


def set_value(profile, key, value):
    if key in ("name", "active_in"):
        raise ValueError(f"{key} isn't changed this way")
    if key in OPTIONAL_TEXT and value == "":
        profile.pop(key, None)  # empty = let MAKO choose the GPU
    else:
        _put(profile, key, value)


def _put(profile, key, value):
    """profile[key] = value; a key the profile didn't have (one MAKO 5 added, say) goes
    before the first key that sorts after it, which is where mako-ui writes it in an
    alphabetical profile. The other keys keep their order."""
    if key in profile:
        profile[key] = value
        return
    items = list(profile.items())
    at = next((i for i, (k, _) in enumerate(items) if k > key), len(items))
    items.insert(at, (key, value))
    profile.clear()
    profile.update(items)


# Ultra performance is a preset: it sets these and locks them while it's on (as mako-ui does).
# Its flow scale depends on the frame generation model: MAKO FG 0.6, LSFG 0.7.
ULTRA_FLOW_SCALE = {"mako-fg": 0.6, "lossless-scaling": 0.7}
DEFAULT_FLOW_SCALE = 0.8
# The model MAKO uses for a profile without frame_generation_model (made before MAKO 5.0).
DEFAULT_MODEL = "mako-fg"
# MAKO FG modes, lightest last; Ultra performance uses at least "performance".
FG_MODES = ("quality", "balanced", "performance", "extra-performance")
ULTRA_FG_MODES = FG_MODES[2:]
FG_TYPES = ("fixed", "adaptive", "partitioned")
DEFAULT_PARTITIONED_REAL_FPS = 60


def _positive_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def fg_type(profile):
    """Virtual frame generation type shown in the UI: fixed, adaptive or partitioned."""
    if profile.get("adaptive"):
        return "adaptive"
    if _positive_int(profile.get("partitioned_real_fps")):
        return "partitioned"
    return "fixed"


def ultra_flow_scale(profile):
    return ULTRA_FLOW_SCALE.get(profile.get("frame_generation_model", DEFAULT_MODEL), ULTRA_FLOW_SCALE[DEFAULT_MODEL])


def change(data, profile, key, value):
    """Set one profile option with the side effects mako-ui (MAKO 5.8) applies, so a
    profile edited here ends up as mako-ui would leave it. ValueError if the option is
    locked by another one. Returns the keys changed besides `key`."""
    if key == "frame_generation_type":
        if value not in FG_TYPES:
            raise ValueError(f"unknown frame generation type {value!r}")
        if value == "fixed":
            _put(profile, "adaptive", False)
            _put(profile, "partitioned_real_fps", 0)
            return ["adaptive", "partitioned_real_fps"]
        if value == "adaptive":
            _put(profile, "adaptive", True)
            return ["adaptive"]
        _put(profile, "adaptive", False)
        changed = ["adaptive", "dynamic_cadence_recovery"]
        if not _positive_int(profile.get("partitioned_real_fps")):
            _put(profile, "partitioned_real_fps", DEFAULT_PARTITIONED_REAL_FPS)
            changed.append("partitioned_real_fps")
        _put(profile, "dynamic_cadence_recovery", False)
        return sorted(changed)
    also = {}
    ultra = profile.get("ultra_performance")
    if key in ("flow_scale", "performance_mode") and ultra:
        raise ValueError(f"{key} is set by Ultra performance: turn that off first")
    if key == "scaling_method" and ultra and profile.get("scaling_enabled"):
        raise ValueError("the scaling method is set by Ultra performance (MAKO Scaler): turn that off first")
    if key == "mako_fg_mode" and ultra and value not in ULTRA_FG_MODES:
        raise ValueError("Ultra performance uses the Performance or Extra performance MAKO FG mode: turn it off first")
    if key == "ultra_performance":
        # FP16 stays the global choice (allow_fp16): since MAKO 4.5 the preset doesn't touch it.
        # mako-ui turns performance_mode on with either model (MAKO FG ignores it), so a switch
        # to LSFG while Ultra is on finds LSFG Performance already set. mako_fg_mode stays as it
        # is: MAKO raises it to Performance while Ultra is on (shown()).
        also = {"flow_scale": ultra_flow_scale({**profile, key: value}) if value else DEFAULT_FLOW_SCALE,
                "performance_mode": bool(value)}
    elif key == "frame_generation_model" and ultra:
        also = {"flow_scale": ultra_flow_scale({**profile, key: value})}
        if profile.get("performance_mode") is not True:
            also["performance_mode"] = True  # as shown(): Ultra means LSFG Performance
    elif key == "dynamic_cadence_recovery" and value:
        # Recovery rechecks the native cadence: real-frame caps would fight it.
        also = {"adaptive_auto_base_fps_cap": False, "adaptive_fractional_real_frame_priority": "auto", "base_fps_cap": 0,
                "gpu_headroom_percent": 0, "partitioned_real_fps": 0}
    elif (key == "base_fps_cap" and value > 0) or (key == "adaptive_auto_base_fps_cap" and value) \
            or (key == "gpu_headroom_percent" and value > 0) or (key == "partitioned_real_fps" and value > 0) \
            or key == "adaptive_fractional_real_frame_priority":
        also = {"dynamic_cadence_recovery": False}
    set_value(profile, key, value)
    for k, v in also.items():
        _put(profile, k, v)
    return sorted(also)


def shown(values):
    """A profile's options (all of them, defaults filled in) as MAKO uses them, which is how
    mako-ui shows them: while Ultra performance is on, its flow scale, LSFG Performance, at
    least the Performance MAKO FG mode and, with scaling on, MAKO Scaler. Nothing is written."""
    if not values.get("ultra_performance"):
        return values
    out = {**values, "flow_scale": ultra_flow_scale(values), "performance_mode": True}
    if out.get("mako_fg_mode") not in ULTRA_FG_MODES:
        out["mako_fg_mode"] = ULTRA_FG_MODES[0]
    if out.get("scaling_enabled"):
        out["scaling_method"] = "mako"
    return out


def set_global(data, key, value):
    table = data.setdefault("global", {})
    if key == "dll" and value == "":
        table.pop("dll", None)  # empty = let MAKO find Lossless.dll itself
    else:
        table[key] = value


def game_entry(appid):
    """What goes in `active_in` for a game: its id as a string, for Steam games and
    non-Steam shortcuts alike (the shortcut's id from shortcuts.vdf). Never a title."""
    appid = str(appid)
    if not (appid.isascii() and appid.isdigit()) or len(appid) > 20:
        raise ValueError(f"invalid appid {appid!r}")
    return str(int(appid))


def games(profile):
    """A profile's active_in as a list. MAKO accepts one entry as a plain string
    (`active_in = "1245620"`, as mako-ui may write it) or a list of them."""
    value = profile.get("active_in")
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [g for g in value if isinstance(g, str)]
    return []


def unique_name(data, base):
    """`base` as a profile name, made unique with " (2)", " (3)"… if needed."""
    base = (base or "").strip()[: MAX_NAME - 5] or "Game"
    taken = set(names(data))
    name, n = base, 2
    while name in taken:
        name, n = f"{base} ({n})", n + 1
    return name


def is_custom(data, name, entry):
    """A profile is a game's own when that game is the only entry in its active_in
    (a convention: nothing extra is stored in MAKO's file)."""
    try:
        return games(find(data, name)) == [entry]
    except KeyError:
        return False


def make_custom(data, entry, title, defaults):
    """Give the game its own profile, named after it: a copy of the profile it uses (or
    the defaults), with only this game in active_in. Returns its name. If the game's
    profile is already its own, that one is kept."""
    current = game_profile(data, entry)
    if current is not None and is_custom(data, current, entry):
        return current
    # Turned off and on again: its old profile (named after it, now unused) comes back
    # with the values it had.
    base = (title or "").strip()[: MAX_NAME - 5]
    if current is None and base in names(data) and not games(find(data, base)):
        assign(data, entry, base)
        return base
    name = unique_name(data, title)
    create(data, name, defaults, copy_from=current)
    assign(data, entry, name)
    return name


def game_profile(data, entry):
    """Name of the profile whose active_in has `entry`, or None."""
    for p in data.get("profile", []):
        if entry in games(p):  # whole entries: "87" never matches "878670"
            return p.get("name")
    return None


def assign(data, entry, name):
    """Make `entry` use profile `name` (None = no profile): removed from every other
    profile first, so a game is in one at most. Other active_in entries are untouched."""
    target = find(data, name) if name is not None else None
    for p in data.get("profile", []):
        current = games(p)
        if entry in current:
            rest = [g for g in current if g != entry]
            if rest:
                p["active_in"] = rest
            else:
                del p["active_in"]
    if target is not None:
        target["active_in"] = [*games(target), entry]  # a plain-string entry becomes a list
