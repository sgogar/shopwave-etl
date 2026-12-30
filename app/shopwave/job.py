"""Cloud Run job: validate every landing file of one day that is not validated yet.

Files are normally validated within seconds of arrival by the service. The daily DAG
runs this job as a safety net, so a lost or failed notification never loses a file.
"""
import argparse
import json
import os
from datetime import date

from .reference import Reference
from .validate import Buckets, Rules, manifest_name, process_file


def sweep(storage, buckets, day, ref, rules, force=False):
    counts = {"already_done": 0}
    for name, generation in storage.list(buckets.landing, f"sales/dt={day}/").items():
        if name.endswith("/"):
            continue
        previous = storage.read(buckets.processed, manifest_name(name))
        if previous and not force:
            done = json.loads(previous[0])
            if (done["source_file"], done["source_generation"]) == (name, generation):
                counts["already_done"] += 1
                continue
        manifest = process_file(storage, buckets, name, ref, rules)
        if manifest:
            counts[manifest.status] = counts.get(manifest.status, 0) + 1
            print(json.dumps({"severity": "INFO", "message": f"file {manifest.status}", "file": name}), flush=True)
    return counts


def main():
    from .storage import GcsStorage

    parser = argparse.ArgumentParser()
    parser.add_argument("--date", type=date.fromisoformat, required=True)
    parser.add_argument("--force", action="store_true", help="validate again even if already done")
    args = parser.parse_args()
    env = os.environ
    counts = sweep(GcsStorage(), Buckets(env["LANDING_BUCKET"], env["PROCESSED_BUCKET"], env["REJECTED_BUCKET"]),
                   args.date, Reference.load(), Rules.from_json(env.get("VALIDATION_CONFIG")), args.force)
    print(json.dumps({"severity": "INFO", "message": "sweep finished", "date": str(args.date), **counts}), flush=True)


if __name__ == "__main__":
    main()
