"""Run the product team's catalog through the configured C++ sandbox."""

import json
from pathlib import Path

from .engine import Engine
from .models import Limits
from .product_contract import (
    ProductMutationRequest, ProductValidationRequest, to_mutation_request, to_validation_request,
)


def benchmark_catalog(path: Path, engine: Engine, seed: int, count: int, wall_seconds: float) -> list[dict]:
    catalog = json.loads(path.read_text(encoding="utf-8"))
    limits = Limits(wall_seconds=wall_seconds)
    results = []
    for item in catalog:
        payload = {key: item[key] for key in (
            "problem_id", "formal_schema", "constraints", "reference_solution",
        )}
        payload.update(strategies=item["default_strategies"], test_count=count, seed=seed)
        validate = to_validation_request(ProductValidationRequest.model_validate({
            **payload, "candidate_solution": item["flawed_candidate"], "minimization_enabled": True,
        })).model_copy(update={"limits": limits})
        mutate = to_mutation_request(ProductMutationRequest.model_validate({
            **payload, "mutants": item["extra_mutants"],
        })).model_copy(update={"limits": limits})
        generated_run = engine.validate(validate)
        mutation_run = engine.mutation(mutate)
        sample = engine.validate(validate, stdin=item["sample_cases"][0]["input"])
        known = None
        if generated_run.replay.runner != "docker-unavailable" and item.get("known_counterexamples"):
            known = engine.validate(validate, stdin=item["known_counterexamples"][0]["original_input"])
        results.append({
            "problem_id": item["problem_id"],
            "seed": seed,
            "validation": generated_run.model_dump(mode="json"),
            "mutation": mutation_run.model_dump(mode="json"),
            "ordinary_sample": sample.model_dump(mode="json"),
            "known_original": known.model_dump(mode="json") if known else None,
        })
    return results
