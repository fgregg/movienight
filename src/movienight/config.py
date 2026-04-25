import tomllib
from pathlib import Path

from platformdirs import user_config_dir

CONFIG_PATH = Path(user_config_dir("movienight")) / "config.toml"

DEFAULT_SERVICES = ["Disney Plus", "Netflix", "Apple TV", "Kanopy"]


def load():
    if not CONFIG_PATH.exists():
        return {}
    with CONFIG_PATH.open("rb") as f:
        return tomllib.load(f)


def _toml_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    s = str(v).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'


def save(data):
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{k} = {_toml_value(v)}" for k, v in data.items() if v is not None]
    CONFIG_PATH.write_text("\n".join(lines) + "\n")


def require(key):
    cfg = load()
    if key not in cfg:
        raise SystemExit(f"missing config key {key!r} — run `movienight init` first")
    return cfg[key]
