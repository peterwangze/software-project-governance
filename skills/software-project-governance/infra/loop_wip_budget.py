"""Project WIP overrides and their audit history, published as one file."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from uuid import uuid4

from delivery_acceptance import _project_path, _regular_stat
from loop_admission import WIP_BUDGET_DEFAULTS


_CONFIG = ".governance/loop-wip-budget.json"
_RUNTIME = ".governance/flow-unit-runtime.json"
_CAS_LOCK = ".governance/flow-unit-runtime.cas.lock"
_VERSION = 1
_TIERS = tuple(WIP_BUDGET_DEFAULTS)


class _Members(list):
    """Preserve JSON object member order and repeated keys until validated."""



@dataclass(frozen=True)
class _JsonDecimal:
    """A JSON decimal token validated by the decoder, kept without rounding."""

    literal: str


def format_budget_json(value):
    """Render a budget document or response with exact decimal JSON numbers."""

    def render(item, depth):
        prefix = "  " * depth
        child_prefix = prefix + "  "
        if isinstance(item, dict):
            opening, closing = "{", "}"
            members = (
                json.dumps(key, ensure_ascii=False) + ": " + render(child, depth + 1)
                for key, child in item.items()
            )
        elif isinstance(item, list):
            opening, closing = "[", "]"
            members = (render(child, depth + 1) for child in item)
        elif isinstance(item, _JsonDecimal):
            return item.literal
        else:
            return json.dumps(item, ensure_ascii=False, allow_nan=False)

        lines = (",\n" + child_prefix).join(members)
        return opening + "\n" + child_prefix + lines + "\n" + prefix + closing if lines else opening + closing

    return render(value, 0) + "\n"


def _member_values(pairs):
    if not isinstance(pairs, _Members):
        raise ValueError("expected a JSON object")
    grouped = {}
    for key, value in pairs:
        grouped.setdefault(key, []).append(value)
    return grouped


def _plain(value):
    """Materialize object values only when no member would be lost."""
    if isinstance(value, _Members):
        return {key: _plain(_one(members, key)) for key, members in _member_values(value).items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _one(values, key):
    if len(values) != 1:
        raise ValueError(f"duplicate key {key!r}")
    return values[0]


@dataclass
class BudgetSnapshot:
    identity: str | None
    path: Path
    limits: dict = field(default_factory=lambda: dict(WIP_BUDGET_DEFAULTS))
    overrides: dict = field(default_factory=dict)
    values: dict = field(default_factory=dict)
    history: list | None = None
    extras: dict = field(default_factory=dict)
    diagnostics: list = field(default_factory=list)
    write_error: str | None = None

    def source(self, tier):
        return "project" if tier in self.overrides else "default"

    def report(self):
        return {
            "path": str(self.path),
            "budgets": {
                tier: {"effective_budget": self.limits[tier], "budget_source": self.source(tier)}
                for tier in _TIERS
            },
            "diagnostics": self.diagnostics,
            "history": self.history,
        }

    def warn(self, key, message, tier=None):
        problem = {"path": str(self.path), "key": key, "message": message}
        if tier is not None:
            problem.update(effective_budget=self.limits[tier], budget_source=self.source(tier))
        self.diagnostics.append(problem)


def _invalid_number(value):
    raise ValueError(f"invalid JSON number {value}")


def _valid_history(history):
    if not isinstance(history, list):
        return False
    seen = set()
    for index, receipt in enumerate(history):
        if not isinstance(receipt, dict) or not all(
            isinstance(receipt.get(key), str) and receipt[key].strip()
            for key in ("change_id", "at", "actor", "reason")
        ):
            return False
        if receipt["change_id"] in seen:
            return False
        seen.add(receipt["change_id"])
        changes = receipt.get("changes")
        if not isinstance(changes, dict) or not changes or not all(
            tier in _TIERS and isinstance(delta, dict) and
            {"old_override", "new_override"} <= delta.keys()
            and all(type(delta.get(key)) is int and delta[key] >= 0
                    for key in ("old_effective_budget", "new_effective_budget"))
            for tier, delta in changes.items()
        ):
            return False
        for tier, delta in changes.items():
            override = delta["new_override"]
            source = "default" if override is None else "project"
            if delta.get("new_budget_source", source) != source:
                raise ValueError(f"history[{index}].changes.{tier}: new override contradicts its budget source")
            if override is not None and (
                type(override) is not int or override != delta["new_effective_budget"]
            ):
                raise ValueError(f"history[{index}].changes.{tier}: new override contradicts its effective budget")
            previous = delta["old_override"]
            if (
                delta.get("old_override_present") is True and delta.get("old_budget_source") == "project"
                and type(previous) is int and previous >= 0 and previous != delta["old_effective_budget"]
            ):
                raise ValueError(f"history[{index}].changes.{tier}: old override contradicts its effective budget")
        try:
            if datetime.fromisoformat(receipt["at"]).utcoffset() is None:
                return False
        except ValueError:
            return False
    return True


def read_budget(root):
    """Read one project configuration without acquiring a lock or changing files."""
    root = Path(root)
    path = root / _CONFIG
    try:
        _regular_stat(_project_path(root, _CONFIG))
        raw = path.read_bytes()
    except FileNotFoundError:
        return BudgetSnapshot("absent", path, history=[])
    except (OSError, ValueError) as exc:
        snapshot = BudgetSnapshot(None, path, write_error=str(exc))
        snapshot.warn(None, f"Cannot read WIP budget: {exc}")
        return snapshot

    snapshot = BudgetSnapshot(hashlib.sha256(raw).hexdigest(), path)
    try:
        root_members = _member_values(json.loads(
            raw, object_pairs_hook=_Members, parse_float=_JsonDecimal, parse_constant=_invalid_number,
        ))
        version = _one(root_members.get("schema_version", []), "schema_version")
        if type(version) is not int or version != _VERSION:
            raise ValueError("unrecognized WIP budget schema_version")
        entries = _member_values(_one(root_members.get("budgets", []), "budgets"))
    except (ValueError, RecursionError) as exc:
        snapshot.write_error = str(exc)
        snapshot.warn(None, f"Cannot interpret WIP budgets: {exc}")
        return snapshot

    for key, members in entries.items():
        try:
            snapshot.values[key] = [_plain(v) for v in members]
        except (ValueError, RecursionError) as exc:
            snapshot.write_error = f"Cannot preserve budgets.{key}: {exc}"
            snapshot.warn(f"budgets.{key}", snapshot.write_error, key if key in _TIERS else None)
            continue
        value = snapshot.values[key][0]
        if key not in _TIERS:
            snapshot.warn(f"budgets.{key}", "Unknown tier; ignored.")
        elif len(members) != 1:
            snapshot.warn(f"budgets.{key}", f"Duplicate tier key ({len(members)} values); using default.", key)
        elif type(value) is not int or value < 0:
            snapshot.warn(f"budgets.{key}", "Expected a non-negative integer; using default.", key)
        else:
            snapshot.limits[key] = value
            snapshot.overrides[key] = value

    try:
        history = _plain(_one(root_members.get("history", []), "history"))
        if not _valid_history(history):
            raise ValueError("unrecognized audit history")
        snapshot.history = history
        snapshot.extras = {
            key: _plain(_one(values, key))
            for key, values in root_members.items()
            if key not in {"schema_version", "budgets", "history"}
        }
    except (ValueError, RecursionError) as exc:
        snapshot.write_error = str(exc)
        snapshot.warn("history", f"Cannot preserve existing audit material: {exc}")
    return snapshot


def budget_for_runtime(runtime_path):
    """Use project overrides only for a runtime at its exact standard location."""
    path = Path(runtime_path)
    if path.name == "flow-unit-runtime.json" and path.parent.name == ".governance":
        return read_budget(path.parent.parent)
    return None


def _edits(settings, resets):
    edits = {}
    for setting in settings:
        key, eq, value = setting.partition("=")
        if key not in _TIERS or eq != "=" or re.fullmatch(r"[0-9]+", value) is None:
            raise ValueError(f"Invalid WIP budget setting {setting!r}; use TIER=NON_NEGATIVE_INTEGER.")
        if key in edits:
            raise ValueError(f"Duplicate WIP budget request for {key!r}.")
        edits[key] = int(value)
    for key in resets:
        if key not in _TIERS:
            raise ValueError(f"Unknown WIP budget tier {key!r}.")
        if key in edits:
            raise ValueError(f"Duplicate WIP budget request for {key!r}.")
        edits[key] = None
    return edits


def _plan(config, edits):
    if config.write_error:
        raise ValueError(f"{config.path}: {config.write_error}; restore the original configuration before editing.")
    untouched = [key for key, values in config.values.items() if len(values) != 1 and key not in edits]
    if untouched:
        facts = ", ".join(
            f"budgets.{key}" + (f" (effective default {config.limits[key]})" if key in _TIERS else "")
            for key in untouched
        )
        raise ValueError(f"{config.path}: cannot preserve duplicate keys {facts}; requested {', '.join(edits)} not committed.")
    saved = {key: values[0] for key, values in config.values.items()}
    changes = {}
    for key, value in edits.items():
        previous = config.values.get(key, [])
        supplied = bool(previous)
        if (not supplied and value is None) or (
            len(previous) == 1 and type(previous[0]) is int and previous[0] == value
        ):
            continue
        if value is None:
            saved.pop(key)
        else:
            saved[key] = value
        changes[key] = {
            "old_override": previous[0] if len(previous) == 1 else None,
            "old_override_present": supplied,
            "new_override": value,
            "old_effective_budget": config.limits[key],
            "new_effective_budget": WIP_BUDGET_DEFAULTS[key] if value is None else value,
            "old_budget_source": config.source(key),
            "new_budget_source": "default" if value is None else "project",
        }
        if len(previous) > 1:
            changes[key]["old_duplicate_values"] = previous
    return saved, changes


def _checked_location(root, relative):
    try:
        _regular_stat(_project_path(root, relative))
    except FileNotFoundError:
        pass


def configure(root, *, settings, resets, actor, reason):
    """Validate first, then commit effective overrides and one receipt under the runtime CAS lock."""
    root = Path(root)
    edits = _edits(settings, resets)
    if not edits:
        if actor is not None or reason is not None:
            raise ValueError("Use --actor and --reason with --set or --reset.")
        return read_budget(root).report()
    if not actor or not actor.strip() or not reason or not reason.strip():
        raise ValueError("Changing WIP budgets requires a non-empty --actor and --reason.")
    if not root.is_dir():
        raise ValueError(f"Project directory is unavailable: {root}")
    _checked_location(root, _RUNTIME)
    _checked_location(root, _CAS_LOCK)
    config = read_budget(root)
    _, changes = _plan(config, edits)
    if not changes:
        return dict(config.report(), changed=False)

    from loop_paro_engine import _atomic_replace_bytes, _commit_lock

    with _commit_lock(root / _RUNTIME):
        config = read_budget(root)
        saved, changes = _plan(config, edits)
        if not changes:
            return dict(config.report(), changed=False)
        receipt = {
            "change_id": "wip-" + uuid4().hex,
            "at": datetime.now(timezone.utc).isoformat(),
            "actor": actor.strip(),
            "reason": reason.strip(),
            "changes": changes,
        }
        document = dict(config.extras, schema_version=_VERSION, budgets=saved, history=[*config.history, receipt])
        raw = format_budget_json(document).encode("utf-8")
        _atomic_replace_bytes(config.path, raw)
        return dict(read_budget(root).report(), changed=True, receipt=receipt)
