"""fetch_sdist.py <project> <version> <sha256> <dir>: download a project's source archive
from PyPI into <dir>, check its sha256 and print its path."""
import hashlib
import json
import pathlib
import sys
import urllib.request

project, version, sha256, folder = sys.argv[1:5]
with urllib.request.urlopen(f"https://pypi.org/pypi/{project}/{version}/json", timeout=60) as response:
    release = json.load(response)
sdist = next(u for u in release["urls"] if u["packagetype"] == "sdist")
target = pathlib.Path(folder) / sdist["filename"]
target.parent.mkdir(parents=True, exist_ok=True)
with urllib.request.urlopen(sdist["url"], timeout=300) as response:
    data = response.read()
if hashlib.sha256(data).hexdigest() != sha256:
    sys.exit(f"checksum mismatch: {sdist['filename']}")
target.write_bytes(data)
print(target)
