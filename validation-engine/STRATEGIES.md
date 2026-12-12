# Adversarial strategy registry

Use [the versioned machine-readable registry](strategy-compatibility.v1.json) for AI-side validation and deterministic generation examples. Deployments can also confirm the active IDs and product aliases through `GET /capabilities`.

The standalone request accepts an `id` and optional integer `priority` from −1,000 to 1,000. Larger priorities run first. Equal priorities preserve request order. There are no per-strategy parameters. For example, use `"strategies": [{"id": "all_negative", "priority": 20}]` with a problem schema and a seed in `POST /v1/generate-tests`.

Product requests use `strategy_id`, integer `priority` with 1 first, display metadata, and empty `parameters`. For example, use `{"strategy_id":"all-negative-values","name":"Negative domain","description":"Test negative initialization","priority":1,"parameters":{}}`. The adapter translates known aliases and retains product-facing strategy IDs in case reports where a translated strategy generated the case.

| Product ID | Engine ID |
| --- | --- |
| `all-negative-values`, `negative-values` | `all_negative` |
| `boundary-extrema` | `max` |
| `single-element` | `single` |
| `overflow-stress` | `overflow` |
| `negative-balance`, `negative-complements` | `alternating` |
| `unsorted-permutation` | `unsorted` |
| `self-pair-trap`, `duplicate-cluster`, `zero-duplicate-prefix` | `duplicates` |
| `edge-indices`, `prefix-base-case` | `binary_boundary` |

| Stable ID | Generation and applicability |
| --- | --- |
| `min` | Try minimum scalar and element values and minimum lengths. |
| `max` | Try maximum scalar and element values and maximum lengths. |
| `single` | Prefer length one and values around zero. |
| `empty` | Prefer minimum length. An empty value is emitted only when the layout permits it. |
| `all_negative` | Prefer negative scalars and arrays of negative values where feasible. |
| `zero` | Prefer zero or its nearest legal value. |
| `all_equal` | Prefer short arrays with repeated values. |
| `duplicates` | Prefer repeated values in arrays and related target values where applicable. |
| `increasing` | Start at the lower bound and step upward. The range and declared ordering constrain the result. |
| `decreasing` | Reverse an increasing pattern, subject to the declared ordering. |
| `alternating` | Alternate low and high values. Distinct arrays alternate opposite ends of an admissible range. |
| `skewed` | Prefer many low values and one high value. |
| `unsorted` | Prefer short arrays with an inversion and, where feasible, a reachable Two Sum target. |
| `overflow` | Prefer short arrays of large values to exercise accumulation boundaries. |
| `binary_boundary` | Prefer short arrays targeting the first or last array value. |
| `random` | Draw seeded values, sizes, and strings within the declared domains. |

Length, order, value and distinctness constraints remain in force for every strategy. If a preferred pattern is impossible, the generator chooses a legal candidate or discards the attempt. It deduplicates accepted cases and can return fewer than the requested count. Further attempts may use seeded random generation. Unknown IDs are rejected with diagnostics and deterministic defaults are used when no supported strategy remains. Invalid parameter payloads on supported IDs return a structured input error. Strategy IDs and options never become shell arguments or executable expressions.
