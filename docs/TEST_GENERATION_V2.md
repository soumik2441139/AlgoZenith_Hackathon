# Intelligent Test Generation V2 (`validation-engine/app/test_generation.py`)

## Key Capabilities
1. **Canonical Normalized Deduplication (`normalize_case_hash`):** Normalizes `\r\n` → `\n` and trailing line whitespace while preserving token order, values, and internal line boundaries. Removes true duplicates before sandbox execution without collapsing semantically distinct inputs.
2. **Historical Mistake-Informed Prioritization (`prioritize_strategies`):** Boosts deterministic strategies linked to persisted Mistake Memory categories (`incorrect_initialization` → `all_negative`/`min`/`single`, `integer_overflow` → `overflow`/`max`, `duplicate_handling` → `duplicates`/`all_equal`, `unsorted_assumption` → `unsorted`/`reverse_sorted`). Unverified AI output is never used as an authoritative testcase.
3. **Validation Profiles:**
   - **`FAST`:** Prioritizes high-signal deterministic edge/boundary strategies and caps suite size to `min(requested_count, 8)` for rapid initial feedback and lower execution cost.
   - **`THOROUGH`:** Runs the full requested suite across prioritized deterministic + seeded randomized strategies.
   - Both profiles explicitly report `exhaustive: false` and attach `generation_metadata` (`profile`, `seed`, `requested_count`, `effective_count`, `generated_count`, `unique_count`, `deduplicated_count`, `category_coverage`, `strategies_used`).
4. **100% Seed Reproducibility:** Identical `(problem, strategies, seed, profile, mistake_categories)` always produces the exact same ordered testcase sequence.
