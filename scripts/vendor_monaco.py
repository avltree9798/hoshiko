"""Bundle the Monaco editor into the Hoshiko package, for servers without internet access.

    python scripts/vendor_monaco.py      # before `pip install .` or `docker build`

Without a bundled copy the dashboard's code editor loads Monaco from a pinned
jsDelivr path. The tarball's SHA-512 is checked against the npm registry's
published integrity value before anything is unpacked.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import shutil
import sys
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ADMIN = ROOT / "src" / "hoshiko" / "_admin.py"
DEST = ROOT / "src" / "hoshiko" / "dashboard" / "monaco"


def main() -> int:
    version = re.search(r'MONACO_VERSION = "([^"]+)"', ADMIN.read_text()).group(1)
    with urllib.request.urlopen(f"https://registry.npmjs.org/monaco-editor/{version}", timeout=60) as r:
        dist = json.load(r)["dist"]
    algo, _, expected = dist["integrity"].partition("-")
    if algo != "sha512":
        print(f"unexpected integrity algorithm {algo}", file=sys.stderr)
        return 1
    with urllib.request.urlopen(dist["tarball"], timeout=300) as r:
        data = r.read()
    if base64.b64encode(hashlib.sha512(data).digest()).decode() != expected:
        print("monaco-editor tarball does not match the registry's integrity hash", file=sys.stderr)
        return 1
    if DEST.exists():
        shutil.rmtree(DEST)
    prefix = "package/min/vs/"
    count = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        for m in tf.getmembers():
            if not m.isfile() or not m.name.startswith(prefix) or ".." in m.name.split("/"):
                continue
            target = DEST / "vs" / m.name[len(prefix):]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(tf.extractfile(m).read())
            count += 1
    print(f"bundled monaco-editor {version}: {count} files in {DEST.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
