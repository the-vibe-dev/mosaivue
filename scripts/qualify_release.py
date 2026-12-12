"""Bind private soak results and manual checks to the exact release tree."""
import argparse
import hashlib
import json
import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGETS = {"pi3": {"omxplayer"}, "pi4": {"gstreamer", "omxplayer"}, "ubuntu": {"gstreamer"}}
CHECKS = ("clean-install", "upgrade", "rollback", "reboot", "hdmi", "rotation", "source-recovery", "live-view")


def identity() -> str:
    # Keep public evidence outside the fingerprint to avoid a circular hash.
    paths = ["--", ".", ":(exclude)qualification/**"]
    if subprocess.check_output(["git", "status", "--porcelain", *paths], cwd=ROOT):
        raise ValueError("Commit the candidate before collecting release evidence")
    tree = subprocess.check_output(["git", "ls-files", "--stage", "-z", *paths], cwd=ROOT)
    return hashlib.sha256(tree).hexdigest()


def validate(row: dict, target: str, source: str, version: str) -> None:
    if (row.get("target") != target or row.get("source_id") != source or row.get("version") != version
            or row.get("backend") not in TARGETS[target]):
        raise ValueError(f"{target} has a different target, backend, version or source")
    if (row.get("status") != "sample_window_complete" or not 24 <= row.get("duration_hours", 0) < float("inf")
            or row.get("samples", 0) < 961 or row.get("gaps") or row.get("issues") or row.get("incomplete_reasons")):
        raise ValueError(f"{target} requires a complete 24-hour window without unresolved issues")
    if set(row.get("checks", [])) != set(CHECKS):
        raise ValueError(f"{target} requires explicit confirmation of all manual checks")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--identity", action="store_true")
    parser.add_argument("--record", choices=TARGETS)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--confirmed", nargs="+", choices=CHECKS)
    args = parser.parse_args()
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    folder = ROOT / "qualification" / version
    try:
        source = identity()
        if args.identity:
            print(source)
            return
        if args.record:
            if not args.report:
                parser.error("--record requires the private analyzer report")
            report = json.loads(args.report.read_text())
            if report["input_errors"] or len(report["runs"]) != 1:
                raise ValueError("Expected one complete run with no input errors")
            run = report["runs"][0]
            row = {k: run[k] for k in ("backend", "source_id", "version", "samples", "duration_hours",
                                       "status", "gaps", "issues", "incomplete_reasons")}
            row.update(target=args.record, checks=args.confirmed or [])
            validate(row, args.record, source, version)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{args.record}.json").write_text(json.dumps(row, indent=2) + "\n")
            return
        for target in TARGETS:
            validate(json.loads((folder / f"{target}.json").read_text()), target, source, version)
        print(f"Physical release checks complete for {version}")
    except (ValueError, KeyError, TypeError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
