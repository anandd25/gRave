"""Sound library: built-in presets plus presets users save.

A preset is a reusable sound: a catalog instrument with its settings, or an
AI/user-designed synth patch, plus the per-instrument sound controls (fx).
It does not contain bars or patterns; those belong to a beat.

Saved presets belong to one account (user_id) and only that account sees them.
Storage: Supabase (table `presets`) or backend/cache/presets.json, via grave.db.
"""
import re
import time
import uuid

from . import db
from .instruments import CATALOG
from .patch import KINDS, ROLES, patch_color, sanitize_patch
from .plan_schema import _params, sanitize_fx

LOCAL_FILE = "presets.json"
MAX_USER_PRESETS = 500  # per account


class PresetError(ValueError):
    """Invalid preset, or the store could not be reached."""

    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def storage_name() -> str:
    return db.storage_name()


# ---- validation ----------------------------------------------------------------

def _text(v, limit) -> str:
    return " ".join(v.split())[:limit] if isinstance(v, str) else ""


def sanitize_preset(raw) -> dict:
    """Validate a preset coming from the browser. Raises PresetError."""
    if not isinstance(raw, dict):
        raise PresetError("A preset must be a JSON object.")
    name = _text(raw.get("name"), 40)
    if not name:
        raise PresetError("Give the preset a name.")
    instrument = raw.get("instrument")
    out = {"name": name, "description": _text(raw.get("description"), 200), "fx": sanitize_fx(raw.get("fx"))}
    if instrument == "custom":
        if not isinstance(raw.get("patch"), dict):
            raise PresetError("A custom preset needs a synth patch.")
        patch = sanitize_patch({**raw["patch"], "name": name})
        kind = raw.get("kind") if raw.get("kind") in KINDS else "melodic"
        role = raw.get("role") if raw.get("role") in ROLES else "melody"
        out.update(instrument="custom", kind=kind, role=role, params={}, patch=patch)
    elif instrument in CATALOG:
        c = CATALOG[instrument]
        out.update(instrument=instrument, kind=c["kind"], role=c["role"],
                   params=_params(raw.get("params"), instrument), patch=None)
    else:
        raise PresetError("Unknown instrument.")
    return out


def _public(row: dict, builtin: bool = False) -> dict:
    """Shape shared by built-in and saved presets, with display fields resolved."""
    iid = row["instrument"]
    custom = iid == "custom"
    return {
        "id": str(row["id"]),
        "builtin": builtin,
        "name": row["name"],
        "description": row.get("description") or "",
        "instrument": iid,
        "kind": row["kind"],
        "role": row["role"],
        "engine": "patch" if custom else CATALOG[iid]["engine"],
        "color": patch_color(row["name"]) if custom else CATALOG[iid]["color"],
        "params": row.get("params") or {},
        "fx": sanitize_fx(row.get("fx")),
        "patch": row.get("patch") if custom else None,
        "created_at": row.get("created_at"),
    }


# ---- built-in presets --------------------------------------------------------------

# A few ready-made custom synth sounds, so the library shows what patches can do.
FACTORY_PATCHES = [
    {"name": "Rusty Chainsaw 808", "kind": "melodic", "role": "bass",
     "description": "Distorted, buzzing sub that snarls on long notes.",
     "patch": {"sources": [{"type": "sawtooth", "ratio": 1, "level": 0.7}, {"type": "sine", "ratio": 0.5, "level": 0.8}],
               "octave": -2, "pitch_env": {"amount": 1.5, "time": 0.08},
               "filter": {"type": "lowpass", "cutoff": 900, "resonance": 6, "env_amount": 0.4, "env_time": 0.2},
               "amp_env": {"attack": 0.003, "decay": 0.8, "sustain": 0.6, "release": 0.2},
               "lfo": {"target": "filter", "rate": 7, "depth": 0.3}, "drive": 0.8, "bitcrush": 0.2}},
    {"name": "Whispering Ghost Bell", "kind": "melodic", "role": "melody",
     "description": "Metallic FM bell with a breathy tail and echo.",
     "patch": {"sources": [{"type": "sine", "ratio": 1, "level": 0.7}, {"type": "noise", "level": 0.06}],
               "octave": 1, "fm": {"ratio": 3.5, "depth": 2.5},
               "filter": {"type": "bandpass", "cutoff": 2600, "resonance": 2},
               "amp_env": {"attack": 0.002, "decay": 2.2, "sustain": 0, "release": 0.8},
               "echo": {"mix": 0.4, "time": 0.35, "feedback": 0.45}}},
    {"name": "Haunted Toy Box", "kind": "melodic", "role": "melody",
     "description": "Broken wind-up toy: wobbly, lo-fi, slightly out of tune.",
     "patch": {"sources": [{"type": "triangle", "ratio": 2, "detune": 15, "level": 0.6}, {"type": "square", "ratio": 4, "level": 0.15}],
               "octave": 1, "amp_env": {"attack": 0.002, "decay": 0.35, "sustain": 0, "release": 0.2},
               "lfo": {"target": "pitch", "rate": 6, "depth": 0.35}, "bitcrush": 0.5}},
    {"name": "Crypt Door Hit", "kind": "hits", "role": "fx",
     "description": "Creaky metallic slam for big moments.",
     "patch": {"sources": [{"type": "noise", "level": 0.7}, {"type": "sawtooth", "ratio": 0.5, "level": 0.4}],
               "octave": -1, "pitch_env": {"amount": 2, "time": 0.3}, "fm": {"ratio": 1.41, "depth": 4},
               "filter": {"type": "lowpass", "cutoff": 1800, "resonance": 4, "env_amount": 0.6, "env_time": 0.4},
               "amp_env": {"attack": 0.001, "decay": 1.2, "sustain": 0, "release": 0.4}, "drive": 0.4}},
]


def builtin_presets() -> list[dict]:
    out = []
    for iid, c in CATALOG.items():
        out.append(_public({
            "id": f"builtin:{iid}", "name": c["name"], "description": c["blurb"], "instrument": iid,
            "kind": c["kind"], "role": c["role"], "params": _params({}, iid), "fx": {},
        }, builtin=True))
    for p in FACTORY_PATCHES:
        slug = re.sub(r"[^a-z0-9]+", "-", p["name"].lower()).strip("-")
        out.append(_public({
            "id": f"builtin:custom-{slug}", "name": p["name"], "description": p["description"], "instrument": "custom",
            "kind": p["kind"], "role": p["role"], "params": {}, "fx": {},
            "patch": sanitize_patch({**p["patch"], "name": p["name"]}),
        }, builtin=True))
    return out


# ---- saved presets (per account) ------------------------------------------------------

COLUMNS = "id,name,description,instrument,kind,role,params,fx,patch,created_at"


def _uuid(value, what: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError):
        raise PresetError(what, 404) from None


def _store_call(fn):
    """Run a store operation, turning storage errors into PresetError with the right status."""
    try:
        return fn()
    except db.StoreError as e:
        raise PresetError(str(e), e.status) from None


def user_presets(user_id: str) -> list[dict]:
    uid = _uuid(user_id, "Unknown account.")

    def load():
        if db.supabase():
            return db.sb("GET", f"presets?select={COLUMNS}&user_id=eq.{uid}&order=created_at.desc&limit={MAX_USER_PRESETS}")
        with db.lock:
            rows = [r for r in db.local_read(LOCAL_FILE) if r.get("user_id") == uid]
        return sorted(rows, key=lambda r: r.get("created_at", ""), reverse=True)

    out = []
    for row in _store_call(load):
        try:  # re-validate: never hand the browser a row it cannot play
            out.append(_public({**row, **sanitize_preset(row)}))
        except (PresetError, KeyError):
            continue
    return out


def create_preset(raw, user_id: str) -> dict:
    uid = _uuid(user_id, "Unknown account.")
    clean = {**sanitize_preset(raw), "user_id": uid}

    def save():
        if db.supabase():
            count = db.sb("GET", f"presets?select=id&user_id=eq.{uid}&limit={MAX_USER_PRESETS}")
            if len(count) >= MAX_USER_PRESETS:
                raise PresetError(f"Your library is full ({MAX_USER_PRESETS} presets). Delete some first.")
            rows = db.sb("POST", "presets", json=clean)
            if not rows:
                raise PresetError("Supabase did not return the saved preset.", 502)
            return rows[0]
        with db.lock:
            rows = db.local_read(LOCAL_FILE)
            if sum(1 for r in rows if r.get("user_id") == uid) >= MAX_USER_PRESETS:
                raise PresetError(f"Your library is full ({MAX_USER_PRESETS} presets). Delete some first.")
            row = {"id": str(uuid.uuid4()), "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **clean}
            rows.append(row)
            db.local_write(LOCAL_FILE, rows)
            return row

    return _public(_store_call(save))


def delete_preset(preset_id: str, user_id: str) -> None:
    """Delete one of the user's own presets. Other users' presets look like they don't exist."""
    uid = _uuid(user_id, "Unknown account.")
    pid = _uuid(preset_id, "Built-in presets cannot be deleted.")

    def remove():
        if db.supabase():
            return bool(db.sb("DELETE", f"presets?id=eq.{pid}&user_id=eq.{uid}"))
        with db.lock:
            rows = db.local_read(LOCAL_FILE)
            kept = [r for r in rows if not (r.get("id") == pid and r.get("user_id") == uid)]
            if len(kept) == len(rows):
                return False
            db.local_write(LOCAL_FILE, kept)
            return True

    if not _store_call(remove):
        raise PresetError("That preset no longer exists.", 404)
