"""Inspect/register pre-existing model artifacts and explicitly promote evaluated candidates."""
from __future__ import annotations

import argparse
import json

from services.model_registry import model_history, promote_model, register_artifact


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage Random Forest model registry metadata; this command never retrains automatically.")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--name")
    parser.add_argument("--version")
    parser.add_argument("--artifact")
    parser.add_argument("--metrics-json", help="Path to metrics JSON produced by a temporal evaluation run")
    parser.add_argument("--register", action="store_true")
    parser.add_argument("--promote", metavar="MODEL_ID")
    parser.add_argument("--metric")
    parser.add_argument("--direction", choices=("lower", "higher"), default="lower")
    parser.add_argument("--minimum-improvement", type=float, default=0.0)
    args = parser.parse_args()
    if args.promote:
        if not args.metric:
            parser.error("--promote requires --metric")
        print(json.dumps(promote_model(args.promote, metric=args.metric, direction=args.direction,
                                       minimum_improvement=args.minimum_improvement), indent=2))
        return 0
    if args.register:
        if not (args.name and args.version and args.artifact):
            parser.error("--register requires --name, --version and --artifact")
        metrics = json.loads(open(args.metrics_json, encoding="utf-8").read()) if args.metrics_json else {}
        print(json.dumps(register_artifact(model_name=args.name, version=args.version,
                                           artifact_path=args.artifact, metrics=metrics), indent=2))
        return 0
    print(json.dumps(model_history(model_name=args.name), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
