"""latest.json — по нему установленный ClipSync узнаёт о новой версии.
python build/make_manifest.py <папка с установщиками> [версия]"""
import hashlib
import json
import re
import sys
from pathlib import Path

folder = Path(sys.argv[1])
source = (Path(__file__).resolve().parent.parent / "clipsync.py").read_text(encoding="utf-8")
version = sys.argv[2] if len(sys.argv) > 2 else re.search(r'^VERSION = "(.+)"', source, re.M).group(1)
files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.glob("ClipSync-*.*"))}
(folder / "latest.json").write_text(json.dumps({"version": version, "files": files}, indent=2), encoding="utf-8")
print((folder / "latest.json").read_text())
