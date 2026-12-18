"""The example container's build: downloads the sbx package runshed's defaults pin ([linux.sbx]) and checks its
sha256. Arguments: the defaults (config.toml) and where to write the package."""

from __future__ import annotations

import hashlib
import sys
import tomllib
import urllib.request
from pathlib import Path

ASSET = "DockerSandboxes-linux-amd64-ubuntu2404.deb"   # _pin.TOOLS's for docker/sbx-releases


def main(defaults: Path, out: Path) -> None:
    sbx = tomllib.loads(defaults.read_text(encoding="utf-8"))["linux"]["sbx"]
    url = f"https://github.com/docker/sbx-releases/releases/download/v{sbx['version']}/{ASSET}"
    with urllib.request.urlopen(url, timeout=600) as answer:  # noqa: S310 (a fixed https URL)
        data = answer.read()
    found = hashlib.sha256(data).hexdigest()
    if found != sbx["deb_sha256"]:
        raise SystemExit(f"{url}: sha256 {found}, but the defaults pin {sbx['deb_sha256']}")
    out.write_bytes(data)
    print(f"sbx {sbx['version']}: {ASSET}, sha256 checked")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
