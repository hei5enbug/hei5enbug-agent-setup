from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
OFF_VALUES = {"false", "0", "off", "no"}
PLUGIN_NAME = "hei5enbug-agent-setup"


def detect_host() -> str:
    root = Path(__file__).resolve().parents[1]
    codex_root = os.environ.get("PLUGIN_ROOT")
    return "codex" if codex_root and Path(codex_root).resolve() == root else "claude"


def variable_name(key: str, host: str) -> str:
    prefix = "HEI5ENBUG_" if host == "codex" else "CLAUDE_PLUGIN_OPTION_"
    return prefix + key.upper()


def enabled(key: str) -> bool:
    """Return False only when the host's toggle for `key` is set to an off value."""
    value = os.environ.get(variable_name(key, detect_host()), "")
    return value.strip().casefold() not in OFF_VALUES


def option_value(key: str) -> str:
    """Return the current host's string option value, normalized or empty when unset."""
    return os.environ.get(variable_name(key, detect_host()), "").strip().lower()


def host_settings_mode() -> str:
    """Return "report" only when the host_settings option says so; any other value, or none, means "apply"."""
    return "report" if option_value("host_settings") == "report" else "apply"


CODEX_WORKER_KEYS = ("codex_worker_model", "codex_worker_effort")


def saved_options(keys: tuple[str, ...]) -> tuple[dict, str | None]:
    """Read this plugin's saved options from the Claude user settings without writing; return the values and a problem."""
    config = os.environ.get("CLAUDE_CONFIG_DIR")
    path = (Path(config) if config else Path.home() / ".claude") / "settings.json"
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, None
    except (OSError, ValueError):
        return {}, "Claude settings file is unreadable or malformed"
    configs = settings.get("pluginConfigs") if isinstance(settings, dict) else None
    if configs is None:
        return {}, None
    if not isinstance(configs, dict):
        return {}, "Claude settings pluginConfigs is malformed"
    for name in sorted(configs):
        if name.startswith(f"{PLUGIN_NAME}@") and isinstance(configs[name], dict):
            options = configs[name].get("options")
            if isinstance(options, dict):
                return {key: options[key] for key in keys if key in options}, None
    return {}, None


SERVICE_TIER_KEY = "codex_service_tier"


def service_tier_setting() -> str | None:
    """Return the Codex service tier the `codex_service_tier` option selects, or None for the default tier.

    HEI5ENBUG_CODEX_SERVICE_TIER overrides the saved Claude plugin option; "fast" is the only tier, and "default" or no value
    means none. Any other value raises ValueError naming the allowed values.
    """
    value = os.environ.get(variable_name(SERVICE_TIER_KEY, "codex"), "").strip().lower()
    if not value:
        saved, _ = saved_options((SERVICE_TIER_KEY,))
        value = str(saved.get(SERVICE_TIER_KEY, "")).strip().lower()
    if value in ("", "default"):
        return None
    if value != "fast":
        raise ValueError(f"codex_service_tier {ascii(value)[:40]} is not allowed; use default or fast")
    return value


def valid_worker_pair(model: object, effort: object) -> bool:
    """Whether the Codex pair is in the manifest option lists and allowed by the registry effort rules."""
    manifest = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["userConfig"]
    registry = json.loads((ROOT / "config" / "model-registry.json").read_text(encoding="utf-8"))
    model_key, effort_key = CODEX_WORKER_KEYS
    return (
        model in manifest[model_key]["options"]
        and effort in manifest[effort_key]["options"]
        and effort in registry["effort_rules"].get(model, [effort])
    )


def automatic_gpt_workers(registry: dict) -> tuple[str, ...]:
    return tuple(dict.fromkeys(
        entry["model"] for route in registry["runner"]["worker_routes"].values() for entry in route.values()
        if entry["model"].startswith("gpt-")
    ))


def worker_setting(host: str = "codex") -> tuple[str, str, str | None]:
    """Resolve the Codex worker model and effort from the manifest, with an optional notice for an ignored value.

    Each key comes from its HEI5ENBUG_ variable, its active Claude plugin option on Claude, or the saved options.
    An invalid value or pair resets both keys to the manifest defaults; a broken settings file ignores only the saved keys.
    """
    manifest = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["userConfig"]
    registry = json.loads((ROOT / "config" / "model-registry.json").read_text(encoding="utf-8"))
    keys = CODEX_WORKER_KEYS
    defaults = tuple(manifest[key]["default"] for key in keys)
    values: dict = {}
    for key in keys:
        text = os.environ.get(variable_name(key, "codex"), "").strip().lower()
        if not text and host == "claude":
            text = os.environ.get(variable_name(key, "claude"), "").strip().lower()
        if text:
            values[key] = text
    problem = None
    if len(values) < len(keys):
        saved, problem = saved_options(keys)
        for key in keys:
            if key not in values and key in saved:
                values[key] = saved[key].strip().lower() if isinstance(saved[key], str) else saved[key]
    note = f"Ignored the saved worker settings: {problem}; using defaults." if problem else None
    pair = [values.get(key, default) for key, default in zip(keys, defaults)]
    for key, value in zip(keys, pair):
        if value not in manifest[key]["options"]:
            return *defaults, f"Ignored {key} {ascii(value)[:40]}; using defaults."
    if host == "claude" and pair[0] not in ("auto", *registry["runner"]["worker_models"]):
        return *defaults, f"Ignored {keys[0]} {pair[0]} for the GPT worker; using defaults."
    if pair[1] not in registry["effort_rules"].get(pair[0], [pair[1]]):
        return *defaults, f"Ignored {keys[0]} {pair[0]} at {pair[1]}, which is not allowed; using defaults."
    return pair[0], pair[1], note


def qualifying_criteria(record: Mapping, criteria_by_case: Mapping[str, Sequence[str]]) -> list[str]:
    """Return the criteria on which Opus passed more cases than Sonnet in the recorded comparison."""
    passed = {
        (result["case"], result["model"])
        for result in record.get("results", [])
        if result["passed"] is True
    }
    criteria = {criterion for labels in criteria_by_case.values() for criterion in labels}
    hard = []
    for criterion in sorted(criteria):
        cases = [case for case, labels in criteria_by_case.items() if criterion in labels]
        opus = sum((case, "claude-opus-5-5") in passed for case in cases)
        sonnet = sum((case, "claude-sonnet-5-5") in passed for case in cases)
        if opus > sonnet:
            hard.append(criterion)
    return hard


def claude_worker_effort() -> tuple[str, str | None]:
    """Resolve the Claude worker agent's effort from the manifest, with an optional notice for an ignored value.

    The effort applies only through role pinning, so with it off the manifest default stands.
    """
    manifest = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["userConfig"]["worker_effort"]
    if os.environ.get(variable_name("role_pinning", "claude"), "").strip().casefold() in OFF_VALUES:
        return manifest["default"], "role pinning is off, so the worker runs on its definition's effort"
    value = os.environ.get(variable_name("worker_effort", "claude"), "").strip().lower() or manifest["default"]
    if value not in manifest["options"]:
        return manifest["default"], f"Ignored worker_effort {ascii(value)[:40]}; using the default."
    return value, None
