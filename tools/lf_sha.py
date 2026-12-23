"""Each path's LF-normalised sha256[:16], for a Desk packet.

    python -I C:/projects/sample/tsar/tools/lf_sha.py PATH...
"""
import hashlib
import pathlib
import sys

for arg in sys.argv[1:]:
    data = pathlib.Path(arg).read_bytes().replace(b"\r\n", b"\n")
    print(hashlib.sha256(data).hexdigest()[:16], arg)
