"""Export an installed Python SDK hierarchy and generate its analysis reports."""

import argparse
from pathlib import Path
import subprocess
import sys


def main():
    project = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", default="databricks.sdk", help="Installed Python import name")
    parser.add_argument("--output-dir", type=Path, default=project / "data" / "object_explorer",
                        help="Directory for all four JSON reports")
    args = parser.parse_args()
    if not all(part.isidentifier() for part in args.package.split(".")):
        parser.error("--package must be a valid Python import name")

    hierarchy = args.output_dir / f"{args.package.replace('.', '_')}_hierarchy.json"
    export_command = [
        sys.executable, str(project / "object_explorer.py"),
        "--package", args.package, "--output", str(hierarchy),
    ]
    analyze_command = [sys.executable, str(project / "analyze_hierarchy.py"), str(hierarchy)]
    for command in (export_command, analyze_command):
        result = subprocess.run(command, check=False)
        if result.returncode:
            return result.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
