# Evidence-Driven AI Analysis (`ai-service/app/explanations/evidence_diagnosis.py`)

## Bounded Evidence Payload (`build_bounded_evidence_prompt`)
Supplies bounded problem context, candidate source excerpt (`<= 4,000` chars), confirmed failing testcase (`<= 512` chars), expected and actual outputs (`<= 256` chars), compiler/runtime diagnostics, historical mistakes, and `ai_mode` (`fast` | `deep`).

## Structured Diagnosis Output (`build_evidence_diagnosis`)
Attached as `ExplainResponse.evidence_diagnosis` on `/v1/explain`:
1. `root_cause_hypothesis` (inferred)
2. `suspicious_location` (grounded in actual candidate line numbers)
3. `faulty_assumption`
4. `observed_failure_explanation` (strictly grounded in confirmed execution facts)
5. `suggested_correction` (labeled as suggested, requiring engine re-verification)
6. `time_complexity` & `space_complexity` (conservatively estimated from candidate loops/containers)
7. `confidence` (`0.0..1.0`)
8. `evidence_refs` (verdict, counterexample ID, execution IDs)
9. `verification_status` (`inferred_from_verified_evidence` | `unverified_hypothesis`)
10. `claim_boundaries`: explicitly separates `confirmed_execution_evidence`, `inferred_root_cause`, `suggested_correction`, and `unverified_hypotheses`.

## Safety & Verdict Immutability
`enforce_verdict_immutability(engine_verdict, diagnosis)` guarantees AI output can NEVER override or contradict the validation engine's authoritative verdict. Deterministic fallback, PostgreSQL durable spend reservations, and actor quotas remain fully enforced.
