import argparse
import json
import os
from pathlib import Path
import sys

from pydantic import ValidationError

from .engine import Engine, generate
from .execution import DockerRunner
from .models import GenerateRequest, MutationRequest, StructuredError, ValidationRequest

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def standalone_demo(fixture_id: str, engine: Engine):
    fixtures = {path.stem: path for path in sorted(FIXTURES.glob("*.json"))}
    paths = list(fixtures.values()) if fixture_id == "all" else [fixtures[fixture_id]]
    summary = []
    for path in paths:
        fixture = json.loads(path.read_text(encoding="utf-8"))
        data = {key: fixture[key] for key in ("problem", "reference", "candidate", "strategies")}
        data.update(seed=42, count=6)
        request = ValidationRequest.model_validate(data)
        normal = engine.validate(request, stdin=fixture["samples"][0]["stdin"])
        targeted = engine.validate(request)
        reduction = targeted.counterexample
        known_reduction = None
        if fixture.get("reduction_example") and targeted.verdict == "verified_failure":
            known = engine.validate(request, stdin=fixture["reduction_example"]["original"])
            known_reduction = known.counterexample
        mutators = [data.pop("candidate")]
        mutators.extend(item["submission"] for item in fixture.get("additional_mutants", []))
        mutation = engine.mutation(MutationRequest.model_validate({**data, "mutants": mutators}))
        summary.append({
            "problem": fixture["id"], "ordinary": normal.verdict, "adversarial": targeted.verdict,
            "ordinary_error": normal.error, "adversarial_error": targeted.error,
            "counterexample": reduction, "known_input_reduction": known_reduction, "detected": mutation.detected,
            "executable": mutation.executable, "detection_rate": mutation.detection_rate,
            "mutation_error": mutation.error,
        })
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="CodeDNA standalone adversarial validation")
    subcommands = parser.add_subparsers(dest="command", required=True)
    serve = subcommands.add_parser("serve")
    serve.add_argument("--port", type=int, default=os.getenv("CODEDNA_VALIDATION_PORT", "8002"))
    demo = subcommands.add_parser("demo")
    demo.add_argument("fixture", nargs="?", default="all",
                      choices=["all", *(p.stem for p in sorted(FIXTURES.glob("*.json")))])
    for command in ("generate", "validate", "mutate"):
        subcommands.add_parser(command).add_argument("request", type=Path)
    benchmark = subcommands.add_parser("benchmark", help="Run Sagnik's shared benchmark catalog")
    benchmark.add_argument("catalog", type=Path)
    benchmark.add_argument("--seed", type=int, default=42)
    benchmark.add_argument("--count", type=int, default=8)
    benchmark.add_argument("--wall-seconds", type=float, default=120)
    args = parser.parse_args()
    if args.command == "serve":
        import uvicorn
        uvicorn.run("app.main:app", host="127.0.0.1", port=args.port, limit_concurrency=16)
        return 0

    engine = Engine(DockerRunner())
    try:
        if args.command == "benchmark":
            from .benchmark import benchmark_catalog

            rows = benchmark_catalog(args.catalog, engine, args.seed, args.count, args.wall_seconds)
            print(json.dumps(rows, indent=2))
            return 0 if rows and all(
                row["validation"]["complete"] and row["mutation"]["complete"] for row in rows
            ) else 1
        if args.command == "demo":
            rows = standalone_demo(args.fixture, engine)
            print(json.dumps(rows, indent=2, default=lambda model: model.model_dump(mode="json")))
            return 0 if all(
                row["ordinary"] == "no_failure_found" and row["adversarial"] == "verified_failure"
                and row["detected"] > 0 for row in rows
            ) and not any(
                row[key] for row in rows for key in ("ordinary_error", "adversarial_error", "mutation_error")
            ) else 1
        model, operation = {
            "generate": (GenerateRequest, generate),
            "validate": (ValidationRequest, engine.validate),
            "mutate": (MutationRequest, engine.mutation),
        }[args.command]
        report = operation(model.model_validate_json(args.request.read_bytes()))
    except (OSError, ValidationError, ValueError) as exc:
        error = StructuredError(code="invalid_request", message=str(exc))
        print(json.dumps({"error": error.model_dump()}), file=sys.stderr)
        return 2
    print(report.model_dump_json(indent=2))
    return 1 if getattr(report, "error", None) else 0


if __name__ == "__main__":
    raise SystemExit(main())
