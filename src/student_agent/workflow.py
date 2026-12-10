from __future__ import annotations

from datetime import datetime
from typing import Any

from .fallback import FALLBACK_CONFIDENCE, insufficient_evidence_output
from .resilience import ResilientGateway
from .trace import TraceWriter


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        # The case set and gateway use local-naive timestamps; normalize ISO UTC input to the
        # same representation before comparing it with those source timestamps.
        return parsed.replace(tzinfo=None)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(value, fmt)
            except ValueError:
                pass
    return None


def _money(value: Any) -> float:
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return 0.0


def _refund_line(reason: str, amount: float, entity_id: str | None) -> list[dict[str, Any]]:
    if amount <= 0:
        return []
    return [{"reason_code": reason, "amount_brl": round(amount, 2), "entity_id": entity_id}]


def _issue_output(
    *,
    case_id: str,
    issue: str,
    status: str,
    confidence: float,
    order_id: str | None,
    items: list[dict[str, Any]],
    payments: list[dict[str, Any]],
    shipment: dict[str, Any],
    refs: list[str],
    refund: float = 0.0,
    refund_lines: list[dict[str, Any]] | None = None,
    party_type: str = "unknown",
    party_id: str | None = None,
    cause: str | None = None,
    actions: list[str] | None = None,
    conflicts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": "day24-l3a-output-v2",
        "case_id": case_id,
        "assessment": {
            "primary_issue": issue,
            "case_status": status,
            "confidence": confidence,
        },
        "affected_entities": {
            "order_ids": [order_id] if order_id else [],
            "item_ids": [row["item_id"] for row in items if row.get("item_id")],
            "seller_ids": list(dict.fromkeys(
                row["seller_id"] for row in items if row.get("seller_id")
            )),
            "payment_references": list(dict.fromkeys(
                row["payment_reference"] for row in payments if row.get("payment_reference")
            )),
            "shipment_ids": [shipment["shipment_id"]] if shipment.get("shipment_id") else [],
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": cause or issue.upper(), "rank": 1}],
            "responsible_parties": [{"party_type": party_type, "party_id": party_id}],
        },
        "evidence_refs": list(dict.fromkeys(refs))[:30],
        "data_conflicts": conflicts or [],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": round(refund, 2),
            "refund_lines": refund_lines or [],
        },
        "resolution_actions": list(dict.fromkeys(actions or [])),
    }


def _verify(
    draft: dict[str, Any],
    *,
    case_id: str,
    refs: list[str],
    order: dict[str, Any],
    items: list[dict[str, Any]],
    payments: list[dict[str, Any]],
    shipment: dict[str, Any],
) -> str | None:
    """Check the draft against this case's evidence; return the first broken invariant."""
    assessment = draft["assessment"]
    entities = draft["affected_entities"]
    money = draft["financial_resolution"]
    refund = money["recommended_refund_brl"]
    if draft["case_id"] != case_id:
        return "CASE_ID_MISMATCH"
    if not draft["evidence_refs"] or not set(draft["evidence_refs"]) <= set(refs):
        return "EVIDENCE_REF_NOT_FROM_CASE"
    if abs(sum(line["amount_brl"] for line in money["refund_lines"]) - refund) > 0.01:
        return "REFUND_TOTAL_MISMATCH"
    if assessment["case_status"] == "no_action" and refund > 0:
        return "NO_ACTION_WITH_REFUND"
    if assessment["case_status"] == "action_required" and not draft["resolution_actions"]:
        return "ACTION_REQUIRED_WITHOUT_ACTION"
    if not 0 <= assessment["confidence"] <= 1:
        return "CONFIDENCE_OUT_OF_RANGE"
    if assessment["primary_issue"] == "insufficient_evidence" and (
        refund > 0 or assessment["confidence"] > 0.5
        or assessment["case_status"] != "needs_investigation"
    ):
        return "UNCERTAIN_BUT_DECISIVE"
    known = {
        "order_ids": {order.get("order_id")},
        "item_ids": {row.get("item_id") for row in items},
        "seller_ids": {row.get("seller_id") for row in items},
        "payment_references": {row.get("payment_reference") for row in payments},
        "shipment_ids": {shipment.get("shipment_id")},
    }
    if any(not set(entities[name]) <= ids for name, ids in known.items()):
        return "ENTITY_NOT_IN_EVIDENCE"
    return None


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Coordinate evidence-only specialist steps for one L3A complaint.

    Complaint text selects investigation paths; MCP evidence and the published policy decide
    the outcome. A failed or missing source can never create a guessed refund or evidence ref.
    """
    case_id = case["case_id"]
    order_ids = case.get("referenced_order_ids") or []
    order_id = order_ids[0] if len(order_ids) == 1 else None
    message = str(case.get("customer_message", "")).lower()
    evidence: dict[str, dict[str, Any]] = {}
    refs: list[str] = []
    failures: list[str] = []

    def assign(actor: str, code: str) -> None:
        trace.emit(case_id=case_id, event_type="task_assigned", actor="coordinator",
                   target=actor, decision_code=code)

    def handoff(actor: str, code: str) -> None:
        trace.emit(case_id=case_id, event_type="handoff", actor=actor,
                   target="coordinator", decision_code=code)

    async def call(actor: str, tool: str, **arguments: str) -> dict[str, Any] | None:
        if order_id is None:
            return None
        outcome = await gateway.try_call(tool, case_id=case_id, **arguments)
        if not outcome.ok or outcome.evidence is None:
            failures.append(f"{tool}:{outcome.error_kind or 'unknown'}")
            return None
        result = outcome.evidence
        evidence[tool] = result
        ref = result["evidence_ref"]
        refs.append(ref)
        trace.emit(case_id=case_id, event_type="tool_result_consumed", actor=actor,
                   tool_name=tool, evidence_refs=[ref])
        return result

    if order_id is None:
        result = insufficient_evidence_output(case_id, reason="MISSING_OR_AMBIGUOUS_ORDER_ID")
        trace.emit(case_id=case_id, event_type="verification_completed", actor="verifier",
                   decision_code="INSUFFICIENT_EVIDENCE")
        return result

    assign("order-agent", "LOOKUP_ORDER")
    order_evidence = await call("order-agent", "get_order", order_id=order_id)
    if order_evidence is None:
        handoff("order-agent", "ORDER_LOOKUP_FAILED")
        result = insufficient_evidence_output(
            case_id, reason="ORDER_LOOKUP_FAILED", evidence_refs=refs
        )
        trace.emit(case_id=case_id, event_type="verification_completed", actor="verifier",
                   decision_code="INSUFFICIENT_EVIDENCE", evidence_refs=refs)
        return result

    order = order_evidence["data"]
    if not order.get("found", True):
        handoff("order-agent", "ORDER_NOT_FOUND")
        result = insufficient_evidence_output(
            case_id, reason="ORDER_NOT_FOUND", evidence_refs=refs
        )
        trace.emit(case_id=case_id, event_type="verification_completed", actor="verifier",
                   decision_code="INSUFFICIENT_EVIDENCE", evidence_refs=refs)
        return result
    handoff("order-agent", "ORDER_FOUND")

    assign("order-item-agent", "LOOKUP_ORDER_ITEMS")
    item_evidence = await call("order-item-agent", "get_order_items", order_id=order_id)
    items_data = item_evidence["data"] if item_evidence else {}
    items = items_data.get("items", []) if items_data.get("found", True) else []
    if item_evidence is None or not items_data.get("found", True):
        failures.append("order_items:missing")
    handoff("order-item-agent", "ITEMS_FOUND" if item_evidence else "ITEMS_LOOKUP_FAILED")

    assign("payment-agent", "RECONCILE_PAYMENTS")
    payment_evidence = await call("payment-agent", "get_payments", order_id=order_id)
    payment_data = payment_evidence["data"] if payment_evidence else {}
    payments = payment_data.get("payments", []) if payment_data.get("found", True) else []
    if payment_evidence is None or not payment_data.get("found", True):
        failures.append("payments:missing")
    handoff("payment-agent", "PAYMENTS_FOUND" if payment_evidence else "PAYMENTS_LOOKUP_FAILED")

    assign("shipment-agent", "CHECK_DELIVERY")
    shipment_evidence = await call("shipment-agent", "get_shipment", order_id=order_id)
    shipment_data = shipment_evidence["data"] if shipment_evidence else {}
    shipment = shipment_data if shipment_data.get("found", True) else {}
    handoff("shipment-agent", "SHIPMENT_FOUND" if shipment_evidence else "SHIPMENT_LOOKUP_FAILED")

    assign("refund-agent", "CHECK_REFUNDS")
    refund_evidence = await call("refund-agent", "get_refunds", order_id=order_id)
    refund_data = refund_evidence["data"] if refund_evidence else {}
    refunds = refund_data.get("refunds", []) if refund_data.get("found", True) else []
    if refund_evidence is None or not refund_data.get("found", True):
        failures.append("refunds:missing")
    handoff("refund-agent", "REFUNDS_FOUND" if refund_evidence else "REFUNDS_LOOKUP_FAILED")

    status = str(order.get("order_status", "")).lower()
    captured = [p for p in payments if str(p.get("status", "captured")).lower() in
                {"captured", "paid", "approved", "settled"}]
    captured_total = round(sum(_money(p.get("payment_value")) for p in captured), 2)
    item_total = round(sum(_money(i.get("price")) + _money(i.get("freight_value"))
                           for i in items), 2)
    refunded_total = round(sum(_money(r.get("amount")) for r in refunds
                               if str(r.get("status", "")).lower() in
                               {"refunded", "succeeded", "completed", "paid"}), 2)
    pending_refunds = [r for r in refunds if str(r.get("status", "")).lower() == "pending"]
    failed_refunds = [r for r in refunds if str(r.get("status", "")).lower() == "failed"]

    duplicates: list[dict[str, Any]] = []
    groups: dict[tuple[str, float], list[dict[str, Any]]] = {}
    for payment in captured:
        auth = payment.get("authorization_id")
        if auth:
            groups.setdefault((str(auth), _money(payment.get("payment_value"))), []).append(payment)
    for group in groups.values():
        if len(group) > 1:
            duplicates.extend(group[1:])
    duplicate_refund = round(sum(_money(p.get("payment_value")) for p in duplicates), 2)
    overcharge = round(max(0.0, captured_total - item_total), 2)

    order_delivered = _parse_time(order.get("order_delivered_customer_date"))
    order_estimated = _parse_time(order.get("order_estimated_delivery_date"))
    shipment_delivered = _parse_time(shipment.get("delivered_at"))
    shipment_estimated = _parse_time(shipment.get("estimated_delivery_date")) or order_estimated
    handoff_time = _parse_time(shipment.get("handed_to_carrier_at"))
    shipping_limit = _parse_time(shipment.get("shipping_limit_date"))
    delivery_conflict = bool(order_delivered and shipment_delivered and
                             order_delivered != shipment_delivered)
    delivered_at = shipment_delivered or order_delivered
    is_late = bool(delivered_at and shipment_estimated and
                   delivered_at.date() > shipment_estimated.date())
    seller_late = bool(is_late and handoff_time and shipping_limit and
                       handoff_time > shipping_limit)
    delivery_claim = any(word in message for word in
                         ("late", "after the promised", "never received", "not received",
                          "where is my package", "where is my order"))
    payment_claim = any(word in message for word in
                        ("charge", "payment", "paid", "amount taken", "money is still"))
    refund_claim = any(word in message for word in ("refund", "money back", "money is still"))

    topics: list[str] = []
    if status in {"canceled", "cancelled", "unavailable"} and captured_total > 0:
        topics.append("refund")
    if payment_claim or len(captured) > 1:
        topics.append("payments")
    if delivery_claim or is_late:
        topics.append("late_delivery")
    if refund_claim or refunds:
        topics.append("refund_sla")
    if delivery_conflict:
        topics.append("data_sources")

    policies: dict[str, dict[str, Any]] = {}
    policy_evidence: dict[str, dict[str, Any]] = {}
    if topics:
        assign("policy-agent", "LOAD_APPLICABLE_POLICY")
        for topic in dict.fromkeys(topics):
            outcome = await gateway.try_call("get_policy", case_id=case_id, topic=topic)
            if not outcome.ok or outcome.evidence is None:
                failures.append(f"policy:{topic}:{outcome.error_kind or 'unknown'}")
                continue
            result = outcome.evidence
            policies[topic] = result["data"]
            policy_evidence[topic] = result
            ref = result["evidence_ref"]
            refs.append(ref)
            trace.emit(case_id=case_id, event_type="tool_result_consumed", actor="policy-agent",
                       tool_name="get_policy", evidence_refs=[ref])
            trace.emit(case_id=case_id, event_type="policy_decided", actor="policy-agent",
                       decision_code=f"POLICY_{topic.upper()}", evidence_refs=[ref])
        handoff("policy-agent", "POLICIES_APPLIED" if policies else "POLICY_LOOKUP_FAILED")

    conflict_rows: list[dict[str, Any]] = []
    if delivery_conflict:
        conflict_rows.append({
            "field": "delivered_at",
            "sources": ["order", "shipment"],
            "selected_source": "shipment",
            "resolution_code": "POLICY_CARRIER_TRACKING_AUTHORITATIVE",
        })

    issue = "insufficient_evidence"
    case_status = "needs_investigation"
    confidence = FALLBACK_CONFIDENCE
    party_type, party_id = "unknown", None
    cause = "INSUFFICIENT_EVIDENCE"
    refund_amount = 0.0
    lines: list[dict[str, Any]] = []
    actions = ["ESCALATE_TO_MANUAL_REVIEW"]

    # An explicit non-existent order is evidence of absence. Missing required sources on an
    # existing order are handled conservatively, while retaining any valid evidence obtained.
    required_missing = any(reason.startswith(("order_items:", "payments:")) for reason in failures)
    if required_missing:
        issue = "insufficient_evidence"
    elif failed_refunds:
        issue, case_status, confidence = "refund_failed", "action_required", 0.92
        party_type = "payment_provider"
        party_id = str(failed_refunds[0].get("payment_provider_id") or "payment_provider")
        failed_amount = sum(_money(row.get("amount")) for row in failed_refunds)
        refund_amount = round(
            failed_amount if failed_amount > 0 else max(0.0, captured_total - refunded_total), 2
        )
        lines = _refund_line("FAILED_REFUND_REISSUE", refund_amount,
                             failed_refunds[0].get("refund_id"))
        actions = ["REISSUE_FAILED_REFUND", "NOTIFY_CUSTOMER"]
        cause = "PAYMENT_PROVIDER_REFUND_FAILURE"
    elif pending_refunds:
        pending = pending_refunds[0]
        requested_at = _parse_time(pending.get("requested_at"))
        received_at = _parse_time(case.get("received_at"))
        age_days = (received_at - requested_at).days if received_at and requested_at else None
        sla_days = int(policies.get("refund_sla", {}).get("processing_days", 15))
        within_sla = age_days is not None and 0 <= age_days <= sla_days
        if pending.get("expected_by") and received_at:
            expected_by = _parse_time(pending.get("expected_by"))
            within_sla = within_sla or bool(expected_by and received_at <= expected_by)
        issue, confidence = "refund_pending", 0.88 if within_sla else 0.7
        case_status = "no_action" if within_sla else "needs_investigation"
        party_type = "platform"
        party_id = "platform"
        actions = ["INFORM_CUSTOMER_EXPECTED_REFUND_DATE"] if within_sla else [
            "ESCALATE_OVERDUE_REFUND"
        ]
        cause = "REFUND_PROCESSING_PENDING" if within_sla else "REFUND_PENDING_BEYOND_EXPECTED_DATE"
    elif status in {"canceled", "cancelled", "unavailable"}:
        if captured_total > refunded_total:
            issue = "unavailable_order_paid" if status == "unavailable" else "canceled_order_paid"
            case_status, confidence = "action_required", 0.94
            party_type, party_id = "platform", "platform"
            refund_amount = round(max(0.0, captured_total - refunded_total), 2)
            lines = _refund_line("CANCELED_OR_UNAVAILABLE_ORDER", refund_amount, order_id)
            actions = ["ISSUE_FULL_REFUND", "NOTIFY_CUSTOMER"]
            cause = "CANCELED_OR_UNAVAILABLE_ORDER_AFTER_CAPTURE"
        else:
            issue, case_status, confidence = "unsupported_claim", "no_action", 0.88
            party_type, party_id = "customer", None
            cause, actions = "NO_OUTSTANDING_CAPTURE", ["EXPLAIN_NO_OUTSTANDING_REFUND"]
    elif duplicates:
        issue, case_status, confidence = "duplicate_charge", "action_required", 0.96
        party_type, party_id = "payment_provider", "payment_provider"
        refund_amount = duplicate_refund
        lines = _refund_line("DUPLICATE_CAPTURE", refund_amount,
                             duplicates[0].get("payment_reference"))
        actions = ["REFUND_DUPLICATE_CAPTURE", "NOTIFY_CUSTOMER"]
        cause = "DUPLICATE_CAPTURE_SAME_AUTHORIZATION_AND_AMOUNT"
    elif captured_total > item_total and item_total > 0:
        issue, case_status, confidence = "payment_mismatch", "action_required", 0.95
        party_type, party_id = "payment_provider", "payment_provider"
        refund_amount = overcharge
        lines = _refund_line("CAPTURED_AMOUNT_ABOVE_ORDER_TOTAL", refund_amount, order_id)
        actions = ["REFUND_PAYMENT_DIFFERENCE", "NOTIFY_CUSTOMER"]
        cause = "CAPTURED_TOTAL_EXCEEDS_ITEMS_AND_FREIGHT"
    elif is_late:
        issue = "late_delivery_seller" if seller_late else "late_delivery_logistics"
        case_status, confidence = "action_required", 0.93
        party_type = "seller" if seller_late else "logistics_provider"
        party_id = (items[0].get("seller_id") if seller_late and items else
                    shipment.get("carrier_id"))
        refund_amount = round(sum(_money(item.get("freight_value")) for item in items), 2)
        lines = _refund_line("LATE_DELIVERY_FREIGHT", refund_amount, order_id)
        actions = ["REFUND_TOTAL_FREIGHT", "NOTIFY_CUSTOMER"]
        cause = "SELLER_HANDED_OVER_LATE" if seller_late else "LOGISTICS_DELIVERY_DELAY"
    elif delivery_claim and delivered_at and shipment_estimated:
        issue, case_status, confidence = "unsupported_claim", "no_action", 0.92
        party_type = "customer"
        cause, actions = "DELIVERY_RECORD_CONTRADICTS_CLAIM", ["EXPLAIN_DELIVERY_RECORD"]
    elif len(captured) > 1 and abs(captured_total - item_total) <= 0.01:
        issue, case_status, confidence = "valid_split_payment", "no_action", 0.94
        party_type, party_id = "customer", None
        actions = ["EXPLAIN_VALID_SPLIT_PAYMENT"]
        cause = "CAPTURES_RECONCILE_TO_ITEMS_AND_FREIGHT"
    elif payment_claim and payment_evidence and item_evidence:
        if captured_total <= item_total + 0.01:
            issue, case_status, confidence = "unsupported_claim", "no_action", 0.86
            party_type = "customer"
            cause, actions = "PAYMENTS_RECONCILE_TO_ORDER_TOTAL", ["EXPLAIN_PAYMENT_RECONCILIATION"]
    elif refund_claim and refunded_total >= captured_total and captured_total > 0:
        issue, case_status, confidence = "unsupported_claim", "no_action", 0.91
        party_type = "customer"
        cause, actions = "REFUND_ALREADY_COMPLETED", ["CONFIRM_REFUND_COMPLETION"]
    elif delivery_claim and not shipment:
        issue, case_status, confidence = "insufficient_evidence", "needs_investigation", 0.25
        cause, actions = "SHIPMENT_NOT_FOUND", ["ESCALATE_TO_MANUAL_REVIEW"]

    if failures and issue != "insufficient_evidence" and any(
        entry.startswith(("policy:", "refunds:")) for entry in failures
    ):
        # A missing policy/refund source must not support an irreversible recommendation.
        issue, case_status, confidence = "insufficient_evidence", "needs_investigation", 0.3
        party_type, party_id = "unknown", None
        cause, refund_amount, lines = "REQUIRED_EVIDENCE_OR_POLICY_UNAVAILABLE", 0.0, []
        actions = ["ESCALATE_TO_MANUAL_REVIEW"]

    # Keep output provenance precise: cite only the source records and policies that support
    # this assessment. The trace still records every specialist result that was consumed.
    relevant_tools = {"get_order"}
    relevant_policies: set[str] = set()
    if issue in {"canceled_order_paid", "unavailable_order_paid"}:
        relevant_tools |= {"get_order_items", "get_payments", "get_refunds"}
        relevant_policies.add("refund")
        if refunds:
            relevant_tools.add("get_refunds")
            relevant_policies.add("refund_sla")
    elif issue in {"duplicate_charge", "payment_mismatch", "valid_split_payment"}:
        relevant_tools |= {"get_order_items", "get_payments"}
        relevant_policies.add("payments")
    elif issue in {"late_delivery_seller", "late_delivery_logistics"}:
        relevant_tools |= {"get_order_items", "get_shipment"}
        relevant_policies.add("late_delivery")
        if delivery_conflict:
            relevant_policies.add("data_sources")
    elif issue in {"refund_pending", "refund_failed"}:
        relevant_tools |= {"get_payments", "get_refunds"}
        relevant_policies.add("refund_sla")
        if status in {"canceled", "cancelled", "unavailable"}:
            relevant_policies.add("refund")
    elif issue == "unsupported_claim":
        # Cite what contradicts the claim. A delivery complaint that also asks for money back is
        # refuted by the delivery record, so payment and refund records are not evidence for it.
        if cause == "DELIVERY_RECORD_CONTRADICTS_CLAIM":
            relevant_tools.add("get_shipment")
            relevant_policies.add("late_delivery")
            if delivery_conflict:
                relevant_policies.add("data_sources")
        else:
            relevant_tools |= {"get_order_items", "get_payments"}
            if payment_claim:
                relevant_policies.add("payments")
            if refund_claim:
                relevant_tools.add("get_refunds")
                relevant_policies.add("refund_sla")
    elif issue == "insufficient_evidence":
        relevant_tools |= set(evidence).intersection(
            {"get_order_items", "get_payments", "get_shipment", "get_refunds"}
        )

    used_refs = [evidence[tool]["evidence_ref"] for tool in evidence if tool in relevant_tools]
    used_refs.extend(policy_evidence[topic]["evidence_ref"] for topic in policy_evidence
                     if topic in relevant_policies)
    used_refs = list(dict.fromkeys(used_refs))

    result = _issue_output(
        case_id=case_id, issue=issue, status=case_status, confidence=confidence,
        order_id=order_id, items=items, payments=payments, shipment=shipment,
        refs=used_refs, refund=refund_amount, refund_lines=lines, party_type=party_type,
        party_id=party_id, cause=cause, actions=actions, conflicts=conflict_rows,
    )

    # The verifier sees only the draft and the evidence of this case; it calls no tool.
    problem = _verify(result, case_id=case_id, refs=refs, order=order, items=items,
                      payments=payments, shipment=shipment)
    verification = problem or "PASS"
    if verification != "PASS":
        result = insufficient_evidence_output(
            case_id, reason=verification, evidence_refs=refs
        )
    trace.emit(case_id=case_id, event_type="verification_completed", actor="verifier",
               decision_code=verification, evidence_refs=list(dict.fromkeys(refs))[:20],
               attributes={"evidence_count": len(refs), "failure_count": len(failures)})
    return result
