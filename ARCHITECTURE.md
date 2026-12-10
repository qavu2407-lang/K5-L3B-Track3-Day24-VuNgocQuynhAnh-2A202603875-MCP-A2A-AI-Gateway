# Architecture Record · Day 24 · Track 3 · L3A

## 1. System overview

`day24 run` loads each case and emits `case_received`. `solve_case()` is the coordinator: it
dispatches bounded specialist steps, receives MCP evidence through `ResilientGateway`, applies
public policy to the evidence, and asks the verifier to check the draft before returning it. The
CLI validates the output, writes `outputs/<case_id>.json`, and emits `case_finalized`. Specialists
never open the local mock world or audit files.

```text
inputs/<case>.json
        │
        ▼
Coordinator ── task_assigned ──► Order / Item / Payment / Shipment / Refund agents
        │                                  │
        │                                  └── MCP calls through ResilientGateway
        │                                          │
        │                                          ▼
        │                                 Evidence Gateway + audit
        │                                          │
        ◄──────── handoff + evidence refs ─────────┘
        │
        ▼
Policy agent ──► Verifier ──► outputs/<case>.json + traces/trace.jsonl
```

Complaint text selects which assertions to investigate. It does not establish order status,
delivery, payment, refund, responsibility, or refund amount.

## 2. Agent ownership

| Actor | Input | Responsibility | Tools | Output / handoff |
| --- | --- | --- | --- | --- |
| Coordinator | One input case | Select the referenced order, dispatch specialists, combine results | None | Case facts and evidence-backed draft |
| Order agent | `case_id`, `order_id` | Establish whether the order exists and read its status | `get_order` | `ORDER_FOUND` or `ORDER_NOT_FOUND` |
| Order-item agent | `case_id`, `order_id` | Read items, seller IDs, prices, freight and shipping limits | `get_order_items` | Item evidence and values |
| Payment agent | Order-item and payment scope | Reconcile captures, authorization IDs, item total and freight | `get_payments` | Duplicate, mismatch, split-payment or reconciled result |
| Shipment agent | Order and item scope | Compare carrier delivery and handoff times with deadlines | `get_shipment` | On-time/late evidence and responsible carrier or seller |
| Refund agent | Order and payment scope | Read refund status, amount and expected date | `get_refunds` | Pending, failed, completed or absent refund evidence |
| Policy agent | Evidence-backed candidate issue | Fetch applicable business rules and resolve allowed source conflicts | `get_policy` | Policy evidence and `policy_decided` event |
| Verifier | Draft output and consumed refs | Check provenance, refund totals, uncertainty and status/action consistency | None | `PASS` or safe `insufficient_evidence` downgrade |

The coordinator does not call tools. Each specialist receives only its case and the relevant order
identifier. The verifier has no gateway reference.

## 3. Agent communication

The coordinator correlates all work by `case_id`; tool requests include that ID and the single
`referenced_order_id`. Each specialist has one bounded assignment followed by a handoff to the
coordinator. A missing or ambiguous order ID is not guessed. There are no agent-to-agent loops;
the workflow proceeds once through order, item, payment, shipment, refund and (when needed) policy
checks, then verifies and returns.

Trace records observable assignments, tool results consumed, handoffs, applied policies,
verification, and CLI lifecycle events. It contains decision codes and evidence refs, not prompt
text, personal data, or private reasoning.

## 4. Evidence lifecycle

Every evidence result comes from `gateway.try_call()` and is validated by the supplied MCP client.
The workflow retains the server-issued `evidence_ref` with its tool result and emits
`tool_result_consumed` when a specialist uses it. Output refs are restricted to evidence and policy
records relevant to the final assessment; refs are never synthesized or copied between cases.
`found=false` is evidence that the source has no matching entity. An absent order therefore yields
`insufficient_evidence`, low confidence, zero refund, and the real absence ref.

The verifier checks that every output ref was received in this case, each refund line sums to the
recommended amount, and `insufficient_evidence` cannot authorize a refund. The CLI and packager
then validate the public schemas and check refs against the MCP audit.

## 5. Failure policy

| Failure | Retry? | Fallback / resolution | Trace |
| --- | --- | --- | --- |
| MCP timeout, network failure, 5xx or 429 | `ResilientGateway`: up to 3 attempts, bounded exponential backoff with jitter and 60-second call timeout | `try_call` returns a failed outcome; the workflow lowers confidence and uses `insufficient_evidence` when a required source is unavailable | Assignment and handoff remain; no failed call is cited as evidence |
| Entity not found in an in-scope lookup | No; source returns a normal evidence response with `found=false` | Treat absence as evidence; an absent order is `insufficient_evidence` | `tool_result_consumed` cites the absence ref |
| Cross-case/out-of-scope or invalid request | No; gateway classifies it as permanent | Do not use the response; lower the case to investigation | Handoff records the failed lookup |
| Invalid MCP evidence response | No | Do not use it; lower the case to investigation | No response ref is cited |
| Required policy unavailable | Retry only if transient at gateway; otherwise no | Do not make the corresponding financial recommendation; return `insufficient_evidence` | Policy handoff and verifier event |
| Source conflict on delivery time | No retry | Fetch `data_sources`; carrier tracking is authoritative over the order record | `data_conflicts` records both sources and the selected source; policy ref is cited |
| Invalid specialist/output invariant | No | Verifier replaces the draft with safe `insufficient_evidence`, zero refund | `verification_completed` records `INVARIANT_FAILED` |
| LLM unavailable or invalid response | Not used in this implementation | Deterministic evidence rules require no LLM provider | No LLM prompt or answer is traced |

## 6. Verification invariants

Before finalization, the verifier enforces:

- All output fields satisfy the L3A schema and `case_id` matches the active case.
- Every cited evidence ref was returned by the gateway during this case; no simulated or invented
  refs are allowed.
- Affected order, item, seller, payment and shipment identifiers come from evidence.
- `recommended_refund_brl` equals the sum of `refund_lines[].amount_brl`, rounded to two decimals.
- `insufficient_evidence` uses low confidence, requests investigation and recommends no refund.
- A no-action result has no refund; an action-required result includes a resolution action.
- Conflicting delivery dates use the policy-selected shipment source and are reported in
  `data_conflicts`.

If an invariant fails, the draft is downgraded to `insufficient_evidence`; the verifier does not
repair it by guessing missing values.

## 7. Reproducibility

- Variant: L3A; Python used for the recorded run: 3.12.2.
- Dependencies are declared in `pyproject.toml`; no LLM provider or API key is required for the
  workflow.
- Cases run sequentially. MCP retry policy is the repository default (3 attempts, 60-second call
  timeout); the mock server's fault injection is stochastic and has no fixed seed in CLI runs.
- The observed development command was `day24 run --note dev`; schema/artifact validation used
  `day24 validate`. Fault-condition results and their exact timestamps are recorded separately in
  `results/runs.csv`.
- The world is built from the published case supplement and Kaggle Olist CSVs; conclusions describe
  this local simulation, not a live commerce system.
