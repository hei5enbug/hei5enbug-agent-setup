"""Prepare the fixed review packet and select the experimental checklist at run time."""

import json
import os
import shutil
import sys
from pathlib import Path


if len(sys.argv) == 2:
    here = Path(__file__)
    work = Path(sys.argv[1]).parent
    data = json.loads((here.parents[1] / "fixtures/201-final-review.json").read_text(encoding="utf-8"))
    public_fields = {"intent", "decision", "decision_source", "confirmation", "path", "rationale", "sql"}
    packets = [{key: value for key, value in case.items() if key in public_fields} for case in data["cases"]]
    (work / "review_packets.json").write_text(json.dumps(packets), encoding="utf-8")
    shutil.copyfile(here, work / "review_packet.py")
else:
    packets = json.loads(Path(__file__).with_name("review_packets.json").read_text(encoding="utf-8"))
    inputs = packets[int(os.environ["DEMO_REVIEW_PACKET"])]
    if candidate := os.environ.get("HEI5ENBUG_EXPERIMENT_STRUCTURE_REVIEW"):
        inputs["additional_review_check"] = candidate
    print(json.dumps(inputs, indent=2))
