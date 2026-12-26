"""Fit the lab's customer groups from the official read-only snapshot."""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from inspect_beauty_audience import SEGMENTATION, SEGMENT_OUTPUT, SOURCE, segment_profile_path


ARTIFACTS = ("segment_assignments.csv", "segment_summary.csv", "segment_run.json")


def groups_ready():
    return segment_profile_path().is_file() and all((SEGMENT_OUTPUT / name).is_file() for name in ARTIFACTS)


def run_builder(script, *arguments):
    result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(script), *map(str, arguments)],
                            capture_output=True, encoding="utf-8", timeout=120)
    if result.returncode:
        raise ValueError(f"{script.stem} failed. Check the student-pack snapshot and installed dependencies.")


def prepare_groups():
    """Build in a staging directory. Never change the input of a frozen experiment."""
    SEGMENT_OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="marketlane-segments-", dir=SEGMENT_OUTPUT.parent) as directory:
        staging = Path(directory) / "groups"
        staging.mkdir()
        profiles = staging / "customer_profiles.csv"
        run_builder(SEGMENTATION.parent / "data" / "export_customer_profiles.py", "--source", SOURCE,
                    "--output", profiles)
        run_builder(SEGMENTATION / "build_segments.py", "--profiles", profiles, "--output-dir", staging)
        if not SEGMENT_OUTPUT.exists():
            try:
                staging.rename(SEGMENT_OUTPUT)
            except OSError:
                if not SEGMENT_OUTPUT.is_dir():
                    raise
            else:
                return group_run()
        pairs = [(profiles, segment_profile_path())]
        pairs.extend((staging / name, SEGMENT_OUTPUT / name) for name in ARTIFACTS)
        if any(not saved.is_file() or candidate.read_bytes() != saved.read_bytes() for candidate, saved in pairs):
            raise ValueError("The rebuilt groups differ from the saved files. Use a fresh workspace for a new run.")
    return group_run()


def group_run():
    return json.loads((SEGMENT_OUTPUT / "segment_run.json").read_text(encoding="utf-8"))
