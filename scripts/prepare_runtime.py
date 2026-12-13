"""Prepare optional solver dependencies without system package privileges."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from conjecture_solver.runtime_bootstrap import prepare_runtime_environment

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("profile")
parser.add_argument("prefix")
parser.add_argument("--repair", action="store_true")
args = parser.parse_args()
prepare_runtime_environment(args.profile, Path(args.prefix).resolve(), repair=args.repair)
