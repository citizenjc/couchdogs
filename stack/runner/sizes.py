"""Memory sizes as .env and recipes write them (6g, 512m, 2048k)."""
import re


class ConfigError(Exception):
    pass


def parse_size(value: str) -> int:
    m = re.fullmatch(r"(\d+)([kmg]?)b?", value.strip().lower())
    if not m:
        raise ConfigError(f"cannot read size {value!r} (use e.g. 2g)")
    return int(m.group(1)) * 1024 ** "_kmg".index(m.group(2) or "_")
