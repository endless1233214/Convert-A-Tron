"""Record the passing route sets observed on each execution path."""
import argparse
import json
import xml.etree.ElementTree as ET
from pathlib import Path

from app.image_options import SEQUENCE_FIDELITY
from app.registry import BY_PAIR, DIRECT_EDGES

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("junit", type=Path)
parser.add_argument("regression", type=Path)
parser.add_argument("arch", choices=("amd64", "arm64"))
parser.add_argument("revision")
args = parser.parse_args()

tests = ET.parse(args.junit).findall(".//testcase")
lines = args.regression.read_text().splitlines()
report = {"architecture": args.arch, "revision": args.revision}
for kind, test_name, expected in (
    ("direct", "test_every_direct_pair", sorted(edge.id for edge in DIRECT_EDGES)),
    ("sequence", "test_preserved_sequence", sorted(BY_PAIR[pair].id for pair in SEQUENCE_FIDELITY)),
):
    prefix = test_name + "["
    legacy = sorted(test.attrib["name"][len(prefix):-1] for test in tests
                    if test.attrib["name"].startswith(prefix) and len(test) == 0)
    marker = f"Retained {kind} edges "
    retained, = (json.loads(line[len(marker):]) for line in lines if line.startswith(marker))
    if legacy != expected or retained != expected:
        raise ValueError(f"{kind} matrix does not cover the registered routes in both execution paths")
    report[kind] = {"legacy": legacy, "retained": retained}
print(json.dumps(report, separators=(",", ":")))
