"""Compute the merged package version: <core VERSION>-<revision> (fnpack format x.y.z[-r], integers only)."""
import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]


def main():
    lock = json.loads((ROOT / "sources.lock").read_text())
    core = pathlib.Path(
        subprocess.check_output(
            [sys.executable, str(ROOT / "scripts/resolve-sources.py"), "core"],
            text=True,
        ).strip()
    )
    core_version = (core / "VERSION").read_text().strip()
    revision = lock["package"]["revision"]
    print(f"{core_version}-{revision}")


if __name__ == "__main__":
    main()
