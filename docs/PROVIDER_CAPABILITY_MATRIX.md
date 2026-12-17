# Provider Capability Matrix

| Capability | Docker (`docker`) | Modal (`modal`) | Daytona (`daytona`) |
|---|---|---|---|
| **Status** | Production-ready (default local/VM) | Production-ready (Azure staging) | Foundation only (disabled by default) |
| **Isolation Profile** | `hardened_container` | `gvisor` | `hardened_container` (foundation) |
| **Network Isolation** | Yes (`--network=none`) | Yes (`block_network=True`) | Declared (`True`), unverified live |
| **Process / PID Isolation** | Yes (`--pids-limit`) | Yes (gVisor + child limits) | Declared (`True`), unverified live |
| **Resource Limits (CPU/RAM)** | Yes | Yes | Declared (`True`), unverified live |
| **Batch Execution (Compile Once)** | Yes | Yes | `False` until live SDK verified |
| **Immutable Image Digest** | Yes | Yes (required in prod) | Planned |
| **Cost Estimation** | Local / VM-billed (`$0` per-call) | Per-second conservative ledger | `False` (unverified) |
| **Supported Runtimes** | `cpp17` | `cpp17` | `cpp17` |

## Capability Negotiation Rules

Before execution begins, `negotiate_capabilities()` checks all `WorkloadRequirements`:
1. `require_network_isolation=True` (mandatory for untrusted user code)
2. `require_process_isolation=True`
3. `require_resource_limits=True`
4. `min_isolation_profile`: ranked strictly `hardened_container (1) < gvisor (2) < dedicated_vm (3)`. A provider with a lower rank is rejected with `ProviderCapabilityError`.
5. `runtime_id` must be present in `supported_runtimes`.
