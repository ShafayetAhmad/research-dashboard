#!/usr/bin/python3 -I
"""Fill the deploy templates from /etc/dashboard/hardware.conf.

  render.py check <hardware.conf>                 validate only, print the values
  render.py render <hardware.conf> <src> <dst>    write <dst> from template <src>

Templates use @NAME@ for values. Lines between a line containing @IF:NAME@ and a line containing @ENDIF@
are kept only when NAME is not empty; the two marker lines are always dropped.

hardware.conf is read as plain KEY=value lines (optionally quoted). Nothing in it is executed here.
Every value is checked against a strict pattern before it reaches a udev rule, a unit file or XML,
because those files are run or parsed by root.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

NAME = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}"
RULES: dict[str, tuple[str, bool]] = {          # key -> (pattern, may be empty)
    "BACKLIGHT": (NAME, False),
    "TOUCH_DEVICE": (r"[A-Za-z0-9 _.:()/+-]{1,128}", True),     # no quotes, <, >, & or backslash
    "OUTPUT": (NAME, False),
    "TRANSFORM": (r"0|90|180|270", False),
    "DRM_DEVICE": (r"/dev/dri/card[0-9]{1,2}", True),
    "KIOSK_VT": (r"[1-9]|1[0-2]", False),
    "BROWSER": (r"[A-Za-z0-9_./-]{1,128}", False),
    "KIOSK_MEMORY_HIGH": (r"[0-9]{1,6}[KMG]?", False),
    "KIOSK_MEMORY_MAX": (r"[0-9]{1,6}[KMG]?", False),
}
DEFAULTS = {"BACKLIGHT": "intel_backlight", "TOUCH_DEVICE": "", "OUTPUT": "eDP-1", "TRANSFORM": "90", "DRM_DEVICE": "",
            "KIOSK_VT": "3", "BROWSER": "google-chrome", "KIOSK_MEMORY_HIGH": "1000M", "KIOSK_MEMORY_MAX": "1200M"}


class ConfigError(ValueError):
    pass


def parse(text: str) -> dict[str, str]:
    values = dict(DEFAULTS)
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.fullmatch(r"([A-Z_][A-Z0-9_]*)=(.*)", line)
        if not m:
            raise ConfigError(f"line {n}: expected KEY=value")
        key, val = m.group(1), m.group(2).strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        elif val and val[0] in "\"'":
            raise ConfigError(f"line {n}: unbalanced quote")
        if key not in RULES:
            raise ConfigError(f"line {n}: unknown setting {key}")
        values[key] = val
    for key, (pat, may_be_empty) in RULES.items():
        v = values[key]
        if v == "" and may_be_empty:
            continue
        if not re.fullmatch(pat, v):
            raise ConfigError(f"{key}={v!r} is not allowed (expected {pat}{', or empty' if may_be_empty else ''})")
    return values


def render(template: str, values: dict[str, str]) -> str:
    out, keep = [], [True]
    for line in template.splitlines(keepends=True):
        m = re.search(r"@IF:([A-Z_]+)@", line)
        if m:
            if m.group(1) not in values:
                raise ConfigError(f"template condition on unknown setting {m.group(1)}")
            keep.append(keep[-1] and values[m.group(1)] != "")
            continue
        if "@ENDIF@" in line:
            if len(keep) == 1:
                raise ConfigError("@ENDIF@ without @IF@")
            keep.pop()
            continue
        if keep[-1]:
            out.append(line)
    if len(keep) != 1:
        raise ConfigError("@IF@ without @ENDIF@")
    text = "".join(out)

    def sub(m: re.Match) -> str:
        if m.group(1) not in values:
            raise ConfigError(f"unknown placeholder @{m.group(1)}@")
        return values[m.group(1)]
    return re.sub(r"@([A-Z_]+)@", sub, text)


def main(argv: list[str]) -> int:
    try:
        if len(argv) == 3 and argv[1] == "check":
            values = parse(Path(argv[2]).read_text())
            for k, v in values.items():
                print(f"{k}={v}")
            return 0
        if len(argv) == 5 and argv[1] == "render":
            values = parse(Path(argv[2]).read_text())
            text = render(Path(argv[3]).read_text(), values)
            dst = Path(argv[4])
            tmp = dst.with_name(f".{dst.name}.new")
            tmp.write_text(text)
            os.replace(tmp, dst)
            return 0
    except (ConfigError, OSError) as exc:
        print(f"hardware.conf: {exc}", file=sys.stderr)
        return 1
    print(__doc__.split("\n\n")[1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
