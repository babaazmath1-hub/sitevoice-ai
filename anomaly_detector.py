"""Explainable AI anomaly detection (rule-based, statistical, and Isolation Forest) for SITEVOICE AI."""

from __future__ import annotations

import math
import statistics
from datetime import date, timedelta
from typing import Any, Optional

from attendance_service import STATUS_LABELS, compute_wage_paise, get_attendance_trend
from database import format_inr, get_db, get_default_site_id, log_activity, paise_to_rupees, utc_now_iso
from wage_calculator import calculate_weekly_wages, default_week_range

try:
    import numpy as np
    from sklearn.ensemble import IsolationForest

    SKLEARN_AVAILABLE = True
except ImportError:  # pragma: no cover
    np = None
    IsolationForest = None
    SKLEARN_AVAILABLE = False

MIN_ATTENDANCE_BASELINE = 5
MIN_ADVANCE_BASELINE = 4
MIN_ML_SAMPLES = 20

STATUS_SCORES = {"full_day": 1.0, "half_day": 0.5, "absent": 0.0}
SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "informational": 3}


def _quartiles(values: list[float]) -> tuple[float, float]:
    """Compute Q1 and Q3 deterministically for small lists."""
    s = sorted(values)
    n = len(s)
    mid = n // 2
    lower = s[:mid]
    upper = s[mid:] if n % 2 == 0 else s[mid + 1 :]
    q1 = statistics.median(lower) if lower else s[0]
    q3 = statistics.median(upper) if upper else s[-1]
    return float(q1), float(q3)


def _make_alert(
    *,
    alert_key: str,
    severity: str,
    category: str,
    detection_method: str,
    detection_date: str,
    worker: Optional[dict[str, Any]],
    title: str,
    what_happened: str,
    why_flagged: str,
    supporting_data: str,
    recommended_action: str,
    source_records: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Build a non-accusatory, 5-part explainable AI anomaly alert."""
    affected = (
        f"{worker['full_name']} ({worker['job_role']}, {worker['worker_code']})"
        if worker
        else "Site-wide records"
    )
    return {
        "alert_key": alert_key,
        "severity": severity,
        "category": category,
        "detection_method": detection_method,
        "detection_date": detection_date,
        "worker_id": int(worker["id"]) if worker else None,
        "worker_name": worker["full_name"] if worker else None,
        "job_role": worker["job_role"] if worker else None,
        "title": title,
        "explanation": {
            "what_happened": what_happened,
            "affected_worker": affected,
            "why_flagged": why_flagged,
            "supporting_data": supporting_data,
            "recommended_action": recommended_action,
        },
        "source_records": source_records or [],
        "review": {
            "status": "open",
            "notes": "",
            "reviewed_at": "",
        },
    }


def _detect_attendance_anomalies(
    workers_by_id: dict[int, dict[str, Any]],
    att_by_worker: dict[int, list[dict[str, Any]]],
    dup_log_rows: list[Any],
    dup_db_rows: list[Any],
    today_str: str,
) -> tuple[list[dict[str, Any]], dict[int, str]]:
    """
    Module 1: Per-worker self-baseline attendance anomaly detection.
    Compares each worker strictly against their own historical schedule.
    """
    alerts: list[dict[str, Any]] = []
    baseline_notes: dict[int, str] = {}

    for wid, w in workers_by_id.items():
        records = att_by_worker.get(wid, [])
        if len(records) < MIN_ATTENDANCE_BASELINE:
            baseline_notes[wid] = (
                f"Insufficient historical attendance baseline ({len(records)}/{MIN_ATTENDANCE_BASELINE} records)."
            )
            continue

        baseline_notes[wid] = f"Self-baseline active ({len(records)} records)."
        recent_n = 3 if len(records) >= 6 else 2
        baseline = records[:-recent_n]
        recent = records[-recent_n:]

        base_scores = [STATUS_SCORES[r["status"]] for r in baseline]
        rec_scores = [STATUS_SCORES[r["status"]] for r in recent]
        base_mean = statistics.mean(base_scores)
        rec_mean = statistics.mean(rec_scores)

        rec_absences = sum(1 for r in recent if r["status"] == "absent")
        rec_half_days = sum(1 for r in recent if r["status"] == "half_day")
        base_abs_rate = sum(1 for r in baseline if r["status"] == "absent") / len(baseline)
        base_half_rate = sum(1 for r in baseline if r["status"] == "half_day") / len(baseline)
        latest_date = recent[-1]["attendance_date"]

        # 1. Sudden attendance decrease vs worker's own baseline
        if base_mean >= 0.75 and (base_mean - rec_mean) >= 0.40:
            sev = "critical" if rec_absences >= 3 else "high"
            alerts.append(
                _make_alert(
                    alert_key=f"att-drop-{wid}-{latest_date}",
                    severity=sev,
                    category="attendance",
                    detection_method="statistical_zscore",
                    detection_date=latest_date,
                    worker=w,
                    title=f"Sudden attendance decrease: {w['full_name']}",
                    what_happened=(
                        f"{w['full_name']}'s recent attendance averaged {round(rec_mean * 100)}% "
                        f"over the last {recent_n} logged days, down from {round(base_mean * 100)}% previously."
                    ),
                    why_flagged="Recent attendance score dropped by >= 40 percentage points compared to the worker's own prior baseline.",
                    supporting_data=(
                        f"Baseline ({len(baseline)} days): mean={base_mean:.2f}; "
                        f"Recent ({recent_n} days ending {latest_date}): mean={rec_mean:.2f} "
                        f"({rec_absences} absent, {rec_half_days} half-day)."
                    ),
                    recommended_action="Check with the site maistry whether leave was requested or if attendance entries were missed.",
                    source_records=[{"table": "attendance", "id": int(r["id"]), "date": r["attendance_date"]} for r in recent],
                )
            )
        # 2. Unusual absenteeism vs worker's own baseline
        elif rec_absences >= 2 and base_abs_rate <= 0.15:
            alerts.append(
                _make_alert(
                    alert_key=f"att-absent-{wid}-{latest_date}",
                    severity="high",
                    category="attendance",
                    detection_method="rule_based",
                    detection_date=latest_date,
                    worker=w,
                    title=f"Unusual absenteeism: {w['full_name']}",
                    what_happened=f"{w['full_name']} had {rec_absences} absence(s) in the last {recent_n} logged days.",
                    why_flagged="Recent absences exceeded worker's historical absence rate (<= 15%).",
                    supporting_data=f"Baseline absence rate: {round(base_abs_rate * 100, 1)}% ({len(baseline)} days); Recent: {rec_absences}/{recent_n} absent.",
                    recommended_action="Confirm worker availability and verify whether replacement labour is needed.",
                    source_records=[{"table": "attendance", "id": int(r["id"]), "date": r["attendance_date"]} for r in recent if r["status"] == "absent"],
                )
            )

        # 3. Repeated half-day attendance
        last_7_records = [r for r in records if r["attendance_date"] >= (date.today() - timedelta(days=6)).isoformat()]
        half_7 = [r for r in last_7_records if r["status"] == "half_day"]
        if len(half_7) >= 3 and base_half_rate <= 0.35:
            alerts.append(
                _make_alert(
                    alert_key=f"att-halfday-{wid}-{latest_date}",
                    severity="medium",
                    category="attendance",
                    detection_method="rule_based",
                    detection_date=latest_date,
                    worker=w,
                    title=f"Repeated half-day attendance: {w['full_name']}",
                    what_happened=f"{w['full_name']} logged {len(half_7)} half-day entries within the last 7 days.",
                    why_flagged="Repeated half-day pattern differs from the worker's prior full-day schedule.",
                    supporting_data=f"Baseline half-day rate: {round(base_half_rate * 100, 1)}%; Last 7 days: {len(half_7)} half-day(s).",
                    recommended_action="Verify shift timings and confirm half-day vs full-day status with supervisor.",
                    source_records=[{"table": "attendance", "id": int(r["id"]), "date": r["attendance_date"]} for r in half_7],
                )
            )

        # 4. Unexpected variance / pattern shift
        if len(baseline) >= 3 and len(recent) >= 3:
            base_std = statistics.pstdev(base_scores)
            rec_std = statistics.pstdev(rec_scores)
            if base_std <= 0.15 and rec_std >= 0.40 and (base_mean - rec_mean) < 0.40:
                alerts.append(
                    _make_alert(
                        alert_key=f"att-shift-{wid}-{latest_date}",
                        severity="medium",
                        category="attendance",
                        detection_method="statistical_zscore",
                        detection_date=latest_date,
                        worker=w,
                        title=f"Attendance pattern shift: {w['full_name']}",
                        what_happened=f"{w['full_name']}'s attendance schedule became irregular recently.",
                        why_flagged="Recent day-to-day attendance variability increased sharply compared to stable historical consistency.",
                        supporting_data=f"Baseline std={base_std:.2f} vs Recent std={rec_std:.2f}.",
                        recommended_action="Review recent daily entries to verify accurate roll-call logging.",
                        source_records=[{"table": "attendance", "id": int(r["id"]), "date": r["attendance_date"]} for r in recent],
                    )
                )

    # 5. Duplicate attendance DB conflicts or blocked attempts
    for d_row in dup_db_rows:
        wid = int(d_row["worker_id"])
        w = workers_by_id.get(wid)
        att_date = d_row["attendance_date"]
        alerts.append(
            _make_alert(
                alert_key=f"att-dup-db-{wid}-{att_date}",
                severity="critical",
                category="attendance",
                detection_method="rule_based",
                detection_date=att_date,
                worker=w,
                title=f"Duplicate attendance records found on {att_date}",
                what_happened=f"Multiple attendance entries ({d_row['cnt']}) were found for {w['full_name'] if w else wid} on {att_date}.",
                why_flagged="More than one attendance record exists for the same worker and date.",
                supporting_data=f"Count={d_row['cnt']} on {att_date}.",
                recommended_action="Inspect the attendance log for that date and remove any unintended entry.",
            )
        )

    if dup_log_rows:
        latest_log = dup_log_rows[0]
        alerts.append(
            _make_alert(
                alert_key=f"att-dup-blocked-{today_str}-{len(dup_log_rows)}",
                severity="informational",
                category="attendance",
                detection_method="rule_based",
                detection_date=today_str,
                worker=None,
                title=f"{len(dup_log_rows)} duplicate attendance attempt(s) prevented",
                what_happened=f"System safeguards blocked {len(dup_log_rows)} repeated attendance command(s) in the last 14 days.",
                why_flagged="A worker already had an attendance entry for the same date when another log command arrived.",
                supporting_data=f"Latest blocked message: {latest_log['summary']}",
                recommended_action="No action required unless an intentional correction ('Change <name> to ...') was needed.",
            )
        )

    return alerts, baseline_notes


def _detect_advance_anomalies(
    workers_by_id: dict[int, dict[str, Any]],
    adv_by_worker: dict[int, list[dict[str, Any]]],
    weekly_by_worker: dict[int, dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[int, str]]:
    """
    Module 2: Cash advance anomaly detection with leave-one-out statistical
    outliers and explicit insufficient-history baseline reporting.
    """
    alerts: list[dict[str, Any]] = []
    adv_baselines: dict[int, str] = {}

    for wid, w in workers_by_id.items():
        txs = adv_by_worker.get(wid, [])
        daily_wage_paise = int(w["daily_wage_paise"])

        if len(txs) < MIN_ADVANCE_BASELINE:
            adv_baselines[wid] = (
                f"Insufficient historical advance baseline ({len(txs)}/{MIN_ADVANCE_BASELINE} transactions); rule checks applied."
            )
        else:
            adv_baselines[wid] = f"Statistical advance baseline active ({len(txs)} transactions)."

        # 1. Statistical outlier (when >= 4 transactions exist) + Rule-based large amount check
        amounts_rs = [paise_to_rupees(int(t["amount_paise"])) for t in txs]
        for idx, t in enumerate(txs):
            amt_p = int(t["amount_paise"])
            amt_rs = amounts_rs[idx]
            adv_date = t["advance_date"]

            if len(txs) >= MIN_ADVANCE_BASELINE:
                others = amounts_rs[:idx] + amounts_rs[idx + 1 :]
                mean_other = statistics.mean(others)
                std_other = statistics.pstdev(others)
                _, q3 = _quartiles(others)
                q1, _ = _quartiles(others)
                iqr = max(q3 - q1, 0.0)
                z_score = (amt_rs - mean_other) / std_other if std_other > 0 else 0.0
                is_iqr_outlier = amt_rs > (q3 + 1.5 * iqr) and amt_rs > (1.8 * mean_other)
                is_z_outlier = z_score >= 2.0 or (std_other == 0 and amt_rs >= 2.0 * mean_other)

                if is_iqr_outlier or is_z_outlier:
                    alerts.append(
                        _make_alert(
                            alert_key=f"adv-outlier-{t['id']}",
                            severity="high",
                            category="advance",
                            detection_method="statistical_zscore",
                            detection_date=adv_date,
                            worker=w,
                            title=f"Unusually large advance: {w['full_name']} ({format_inr(amt_p)})",
                            what_happened=f"A cash advance of {format_inr(amt_p)} was recorded for {w['full_name']} on {adv_date}.",
                            why_flagged="Transaction amount is a statistical outlier compared to this worker's prior advances.",
                            supporting_data=(
                                f"Worker's other {len(others)} advances average ₹{mean_other:,.0f} "
                                f"(std=₹{std_other:,.0f}, z-score={z_score:.2f})."
                            ),
                            recommended_action="Confirm with the contractor and worker that the recorded advance amount is accurate (not a speech/typing typo like extra zero).",
                            source_records=[{"table": "advances", "id": int(t["id"]), "date": adv_date}],
                        )
                    )
                    continue

            # Rule-based check (especially when insufficient statistical history)
            if amt_p > daily_wage_paise * 2:
                alerts.append(
                    _make_alert(
                        alert_key=f"adv-large-{t['id']}",
                        severity="medium",
                        category="advance",
                        detection_method="rule_based",
                        detection_date=adv_date,
                        worker=w,
                        title=f"Large single advance: {w['full_name']} ({format_inr(amt_p)})",
                        what_happened=f"Advance of {format_inr(amt_p)} on {adv_date} exceeds 2× daily wage ({format_inr(daily_wage_paise)}).",
                        why_flagged="Deterministic threshold: single advance > 2× worker's daily wage rate.",
                        supporting_data=f"{adv_baselines[wid]} Amount={format_inr(amt_p)}, Daily rate={format_inr(daily_wage_paise)}.",
                        recommended_action="Verify that the advance amount was approved and matches the cash paid out.",
                        source_records=[{"table": "advances", "id": int(t["id"]), "date": adv_date}],
                    )
                )

        # 2. Multiple advances in short period (same day or consecutive days) & potential duplicate transactions
        for idx in range(len(txs) - 1):
            t1 = txs[idx]
            t2 = txs[idx + 1]
            d1 = date.fromisoformat(t1["advance_date"])
            d2 = date.fromisoformat(t2["advance_date"])
            gap_days = abs((d2 - d1).days)
            if gap_days <= 1 and int(t1["amount_paise"]) == int(t2["amount_paise"]):
                alerts.append(
                    _make_alert(
                        alert_key=f"adv-dup-{t1['id']}-{t2['id']}",
                        severity="high",
                        category="advance",
                        detection_method="rule_based",
                        detection_date=t2["advance_date"],
                        worker=w,
                        title=f"Potential duplicate advance: {w['full_name']}",
                        what_happened=(
                            f"Two identical advances of {format_inr(int(t1['amount_paise']))} were logged "
                            f"on {t1['advance_date']} and {t2['advance_date']}."
                        ),
                        why_flagged="Identical advance amounts for the same worker within 24 hours.",
                        supporting_data=f"Advance IDs #{t1['id']} and #{t2['id']}, both {format_inr(int(t1['amount_paise']))}.",
                        recommended_action="Verify whether two separate cash payments occurred or if one entry was logged twice.",
                        source_records=[
                            {"table": "advances", "id": int(t1["id"]), "date": t1["advance_date"]},
                            {"table": "advances", "id": int(t2["id"]), "date": t2["advance_date"]},
                        ],
                    )
                )

        by_date: dict[str, list[dict[str, Any]]] = {}
        for t in txs:
            by_date.setdefault(t["advance_date"], []).append(t)
        for adv_d, day_txs in by_date.items():
            if len(day_txs) >= 2:
                total_d = sum(int(x["amount_paise"]) for x in day_txs)
                alerts.append(
                    _make_alert(
                        alert_key=f"adv-multi-{wid}-{adv_d}",
                        severity="medium",
                        category="advance",
                        detection_method="rule_based",
                        detection_date=adv_d,
                        worker=w,
                        title=f"Multiple advances on {adv_d}: {w['full_name']}",
                        what_happened=f"{len(day_txs)} cash advances totaling {format_inr(total_d)} were recorded on {adv_d}.",
                        why_flagged="Multiple advance transactions recorded for one worker on the same date.",
                        supporting_data=f"Transactions: {', '.join('#' + str(x['id']) + ' ' + format_inr(int(x['amount_paise'])) for x in day_txs)}.",
                        recommended_action="Confirm each advance entry corresponds to an actual disbursement.",
                        source_records=[{"table": "advances", "id": int(x["id"]), "date": adv_d} for x in day_txs],
                    )
                )

        # 3. Sudden increase in advance frequency (last 7 days vs prior history)
        cutoff_7 = (date.today() - timedelta(days=6)).isoformat()
        recent_txs = [t for t in txs if t["advance_date"] >= cutoff_7]
        older_txs = [t for t in txs if t["advance_date"] < cutoff_7]
        if len(recent_txs) >= 3 and older_txs:
            span_days = max((date.fromisoformat(cutoff_7) - date.fromisoformat(older_txs[0]["advance_date"])).days, 7)
            older_weekly_rate = (len(older_txs) / span_days) * 7.0
            if len(recent_txs) >= max(3, older_weekly_rate * 2.0):
                alerts.append(
                    _make_alert(
                        alert_key=f"adv-freq-{wid}-{recent_txs[-1]['advance_date']}",
                        severity="high",
                        category="advance",
                        detection_method="statistical_zscore",
                        detection_date=recent_txs[-1]["advance_date"],
                        worker=w,
                        title=f"Advance frequency spike: {w['full_name']}",
                        what_happened=f"{w['full_name']} had {len(recent_txs)} advances in the last 7 days.",
                        why_flagged="Weekly advance frequency is >= 2× the worker's prior weekly average.",
                        supporting_data=f"Recent 7 days: {len(recent_txs)} advances; Prior average: {older_weekly_rate:.1f}/week.",
                        recommended_action="Review upcoming Saturday payout capacity with the worker.",
                        source_records=[{"table": "advances", "id": int(x["id"]), "date": x["advance_date"]} for x in recent_txs],
                    )
                )

        # 4. Negative net payable / high advance-to-earnings ratio this week
        w_week = weekly_by_worker.get(wid)
        if w_week:
            net_p = int(w_week["net_payable_paise"])
            gross_p = int(w_week["gross_earnings_paise"])
            adv_p = int(w_week["total_advances_paise"])
            if net_p < 0:
                alerts.append(
                    _make_alert(
                        alert_key=f"adv-overdrawn-{wid}-{date.today().isoformat()}",
                        severity="critical",
                        category="advance",
                        detection_method="rule_based",
                        detection_date=date.today().isoformat(),
                        worker=w,
                        title=f"Advances exceed weekly earnings: {w['full_name']}",
                        what_happened=f"Advances ({format_inr(adv_p)}) exceed gross weekly wages ({format_inr(gross_p)}), leaving {format_inr(net_p)}.",
                        why_flagged="Net payable balance is negative for the active 7-day period.",
                        supporting_data=f"Gross={format_inr(gross_p)}, Advances={format_inr(adv_p)}, Net={format_inr(net_p)}.",
                        recommended_action="Verify advance entries and attendance logs before Saturday settlement; carry forward balance if confirmed.",
                    )
                )

    return alerts, adv_baselines


def _detect_wage_anomalies(
    workers_by_id: dict[int, dict[str, Any]],
    att_rows: list[dict[str, Any]],
    payout_rows: list[dict[str, Any]],
    this_week: dict[str, Any],
    last_week: dict[str, Any],
    db_path: Optional[str] = None,
) -> list[dict[str, Any]]:
    """
    Module 3: Cross-check attendance wages, payout statuses, and weekly wage variations
    directly against original SQLite records.
    """
    alerts: list[dict[str, Any]] = []
    this_by_w = {w["worker_id"]: w for w in this_week["workers"]}
    last_by_w = {w["worker_id"]: w for w in last_week["workers"]}

    # 1. Attendance vs wage_earned_paise mismatch
    for a in att_rows:
        wid = int(a["worker_id"])
        w = workers_by_id.get(wid)
        if not w:
            continue
        expected_p = compute_wage_paise(int(w["daily_wage_paise"]), a["status"])
        actual_p = int(a["wage_earned_paise"])
        if actual_p != expected_p:
            alerts.append(
                _make_alert(
                    alert_key=f"wage-mismatch-att-{a['id']}",
                    severity="critical",
                    category="wage",
                    detection_method="rule_based",
                    detection_date=a["attendance_date"],
                    worker=w,
                    title=f"Attendance & wage mismatch: {w['full_name']} ({a['attendance_date']})",
                    what_happened=(
                        f"Attendance on {a['attendance_date']} ({STATUS_LABELS[a['status']]}) recorded {format_inr(actual_p)}, "
                        f"which differs from current rate expectation ({format_inr(expected_p)})."
                    ),
                    why_flagged="Stored attendance wage differs from daily_wage × status factor (possibly due to a later wage rate edit).",
                    supporting_data=f"Attendance #{a['id']}: stored={format_inr(actual_p)}, current rate expects={format_inr(expected_p)}.",
                    recommended_action="Confirm whether the old rate applied on that date or update the attendance entry.",
                    source_records=[{"table": "attendance", "id": int(a["id"]), "date": a["attendance_date"]}],
                )
            )

    # 2. Inconsistent payout_statuses records vs recalculated weekly net payable
    for p in payout_rows:
        wid = int(p["worker_id"])
        w = workers_by_id.get(wid)
        if not w:
            continue
        if p["status"] == "paid":
            recalc = calculate_weekly_wages(
                start_date=p["period_start"],
                end_date=p["period_end"],
                site_id=int(p["site_id"]),
                worker_id=wid,
                db_path=db_path,
            )
            if recalc["workers"]:
                expected_net = max(int(recalc["workers"][0]["net_payable_paise"]), 0)
                paid_p = int(p["paid_amount_paise"])
                if paid_p != expected_net:
                    alerts.append(
                        _make_alert(
                            alert_key=f"wage-payout-diff-{wid}-{p['period_start']}-{p['period_end']}",
                            severity="critical",
                            category="wage",
                            detection_method="rule_based",
                            detection_date=p["period_end"],
                            worker=w,
                            title=f"Inconsistent payout record: {w['full_name']}",
                            what_happened=(
                                f"Payout for {p['period_start']}..{p['period_end']} was marked PAID at {format_inr(paid_p)}, "
                                f"but current records calculate {format_inr(expected_net)}."
                            ),
                            why_flagged="Attendance or advance entries changed after the payout was marked paid.",
                            supporting_data=f"Paid snapshot={format_inr(paid_p)}, Recalculated net={format_inr(expected_net)}.",
                            recommended_action="Reconcile the payout difference with the worker and update payment status.",
                        )
                    )

    # 3. Unexpected week-over-week wage variation (>= 40% change with >= 3 days prior baseline)
    for wid, cur_w in this_by_w.items():
        prev_w = last_by_w.get(wid)
        w = workers_by_id.get(wid)
        if not prev_w or not w:
            continue
        prev_days = prev_w["full_days"] + prev_w["half_days"]
        prev_gross = int(prev_w["gross_earnings_paise"])
        cur_gross = int(cur_w["gross_earnings_paise"])
        if prev_days >= 3 and prev_gross > 0:
            change_ratio = abs(cur_gross - prev_gross) / prev_gross
            if change_ratio >= 0.40:
                direction = "lower" if cur_gross < prev_gross else "higher"
                alerts.append(
                    _make_alert(
                        alert_key=f"wage-var-{wid}-{this_week['period_end']}",
                        severity="medium",
                        category="wage",
                        detection_method="statistical_zscore",
                        detection_date=this_week["period_end"],
                        worker=w,
                        title=f"Weekly wage variation: {w['full_name']}",
                        what_happened=(
                            f"{w['full_name']}'s gross wages this week ({format_inr(cur_gross)}) are "
                            f"{round(change_ratio * 100)}% {direction} than last week ({format_inr(prev_gross)})."
                        ),
                        why_flagged="Week-over-week gross wage changed by >= 40% relative to a multi-day prior week.",
                        supporting_data=f"Last week: {format_inr(prev_gross)} ({prev_days} working days); This week: {format_inr(cur_gross)}.",
                        recommended_action="Review this week's attendance entries to ensure all working days were logged.",
                    )
                )

    return alerts


def _run_isolation_forest(
    workers_by_id: dict[int, dict[str, Any]],
    att_rows: list[dict[str, Any]],
    adv_rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    Module 4: Multivariate Isolation Forest outlier detection.
    Only executes when sklearn is available AND >= MIN_ML_SAMPLES (20) worker-day
    records exist; never trains on tiny sample datasets.
    """
    sample_count = len(att_rows)
    if not SKLEARN_AVAILABLE:
        return [], {
            "enabled": False,
            "model": "IsolationForest",
            "status": "library_unavailable",
            "samples_available": sample_count,
            "minimum_required": MIN_ML_SAMPLES,
            "note": "scikit-learn is unavailable; using statistical and rule-based detection.",
        }

    if sample_count < MIN_ML_SAMPLES:
        return [], {
            "enabled": False,
            "model": "IsolationForest",
            "status": "insufficient_data",
            "samples_available": sample_count,
            "minimum_required": MIN_ML_SAMPLES,
            "note": (
                f"Isolation Forest skipped ({sample_count}/{MIN_ML_SAMPLES} worker-day records). "
                "Requires >= 20 records for reliable multivariate scoring; using rules and per-worker statistics."
            ),
        }

    # Index advances by (worker_id, date)
    adv_map: dict[tuple[int, str], int] = {}
    for ad in adv_rows:
        key = (int(ad["worker_id"]), ad["advance_date"])
        adv_map[key] = adv_map.get(key, 0) + int(ad["amount_paise"])

    features: list[list[float]] = []
    meta_rows: list[dict[str, Any]] = []

    for a in att_rows:
        wid = int(a["worker_id"])
        w = workers_by_id.get(wid)
        if not w:
            continue
        daily_p = max(int(w["daily_wage_paise"]), 1)
        score = STATUS_SCORES.get(a["status"], 0.0)
        wage_ratio = int(a["wage_earned_paise"]) / daily_p
        adv_ratio = adv_map.get((wid, a["attendance_date"]), 0) / daily_p
        features.append([score, wage_ratio, adv_ratio])
        meta_rows.append({"att": a, "worker": w, "score": score, "wage_ratio": wage_ratio, "adv_ratio": adv_ratio})

    X = np.array(features, dtype=float)
    # Verify non-degenerate variance across features before training
    if np.all(np.std(X, axis=0) < 1e-6):
        return [], {
            "enabled": False,
            "model": "IsolationForest",
            "status": "uniform_data",
            "samples_available": len(features),
            "minimum_required": MIN_ML_SAMPLES,
            "note": "All historical attendance & advance feature vectors are identical; no multivariate outliers exist.",
        }

    model = IsolationForest(n_estimators=100, contamination=0.08, random_state=42)
    preds = model.fit_predict(X)
    scores = model.decision_function(X)

    ml_alerts: list[dict[str, Any]] = []
    for idx, (pred, df_score) in enumerate(zip(preds, scores)):
        if int(pred) == -1 and float(df_score) < -0.04:
            info = meta_rows[idx]
            a = info["att"]
            w = info["worker"]
            ml_alerts.append(
                _make_alert(
                    alert_key=f"ml-iforest-{a['id']}",
                    severity="medium",
                    category="ml_pattern",
                    detection_method="ml_isolation_forest",
                    detection_date=a["attendance_date"],
                    worker=w,
                    title=f"ML multivariate outlier: {w['full_name']} ({a['attendance_date']})",
                    what_happened=(
                        f"Isolation Forest flagged {w['full_name']}'s {a['attendance_date']} activity "
                        f"({STATUS_LABELS[a['status']]}, advance ratio {info['adv_ratio']:.2f}× daily wage) as statistically unusual."
                    ),
                    why_flagged=f"Unsupervised Isolation Forest anomaly score = {float(df_score):.3f} (< -0.04 threshold across {len(features)} records).",
                    supporting_data=(
                        f"Features: attendance_score={info['score']}, wage_ratio={info['wage_ratio']:.2f}, "
                        f"advance_to_wage_ratio={info['adv_ratio']:.2f}."
                    ),
                    recommended_action="Review this day's combined attendance and cash advance entries; dismiss if expected.",
                    source_records=[{"table": "attendance", "id": int(a["id"]), "date": a["attendance_date"]}],
                )
            )

    return ml_alerts, {
        "enabled": True,
        "model": "IsolationForest",
        "status": "active",
        "samples_available": len(features),
        "minimum_required": MIN_ML_SAMPLES,
        "outliers_flagged": len(ml_alerts),
        "note": f"Isolation Forest trained on {len(features)} worker-day records (unsupervised indicator; requires human review).",
    }


def detect_all_anomalies(
    site_id: Optional[int] = None,
    days: int = 30,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Run full Phase 4 anomaly detection pipeline and merge human review statuses.
    """
    lookback = max(14, min(int(days), 90))
    today = date.today()
    today_str = today.isoformat()
    start_str = (today - timedelta(days=lookback - 1)).isoformat()

    with get_db(db_path) as conn:
        sid = site_id or get_default_site_id(conn)
        workers = conn.execute(
            "SELECT * FROM workers WHERE site_id = ? AND is_active = 1 ORDER BY full_name ASC",
            (sid,),
        ).fetchall()
        att_rows = conn.execute(
            """
            SELECT * FROM attendance
            WHERE site_id = ? AND attendance_date BETWEEN ? AND ?
            ORDER BY attendance_date ASC, id ASC
            """,
            (sid, start_str, today_str),
        ).fetchall()
        adv_rows = conn.execute(
            """
            SELECT * FROM advances
            WHERE site_id = ? AND advance_date BETWEEN ? AND ?
            ORDER BY advance_date ASC, id ASC
            """,
            (sid, start_str, today_str),
        ).fetchall()
        payout_rows = conn.execute(
            "SELECT * FROM payout_statuses WHERE site_id = ?",
            (sid,),
        ).fetchall()
        dup_db_rows = conn.execute(
            """
            SELECT worker_id, attendance_date, COUNT(*) AS cnt
            FROM attendance
            WHERE site_id = ?
            GROUP BY worker_id, attendance_date
            HAVING cnt > 1
            """,
            (sid,),
        ).fetchall()
        dup_log_rows = conn.execute(
            """
            SELECT id, summary, created_at FROM activity_logs
            WHERE site_id = ? AND summary LIKE '%already marked%'
            ORDER BY id DESC LIMIT 20
            """,
            (sid,),
        ).fetchall()
        review_rows = conn.execute(
            "SELECT * FROM anomaly_reviews WHERE site_id = ?",
            (sid,),
        ).fetchall()

    workers_by_id = {int(w["id"]): dict(w) for w in workers}
    att_by_worker: dict[int, list[dict[str, Any]]] = {}
    for r in att_rows:
        att_by_worker.setdefault(int(r["worker_id"]), []).append(dict(r))

    adv_by_worker: dict[int, list[dict[str, Any]]] = {}
    for r in adv_rows:
        adv_by_worker.setdefault(int(r["worker_id"]), []).append(dict(r))

    cur_start, cur_end = default_week_range(today)
    prev_end = date.fromisoformat(cur_start) - timedelta(days=1)
    prev_start, prev_end_str = default_week_range(prev_end)

    this_week = calculate_weekly_wages(start_date=cur_start, end_date=cur_end, site_id=sid, db_path=db_path)
    last_week = calculate_weekly_wages(start_date=prev_start, end_date=prev_end_str, site_id=sid, db_path=db_path)
    weekly_by_worker = {w["worker_id"]: w for w in this_week["workers"]}

    att_alerts, att_baselines = _detect_attendance_anomalies(
        workers_by_id, att_by_worker, dup_log_rows, dup_db_rows, today_str
    )
    adv_alerts, adv_baselines = _detect_advance_anomalies(
        workers_by_id, adv_by_worker, weekly_by_worker
    )
    wage_alerts = _detect_wage_anomalies(
        workers_by_id, [dict(r) for r in att_rows], [dict(p) for p in payout_rows], this_week, last_week, db_path=db_path
    )
    ml_alerts, ml_status = _run_isolation_forest(
        workers_by_id, [dict(r) for r in att_rows], [dict(r) for r in adv_rows]
    )

    all_alerts = att_alerts + adv_alerts + wage_alerts + ml_alerts
    review_map = {r["alert_key"]: dict(r) for r in review_rows}

    for alert in all_alerts:
        rev = review_map.get(alert["alert_key"])
        if rev:
            alert["review"] = {
                "status": rev["review_status"],
                "notes": rev["review_notes"],
                "reviewed_at": rev["reviewed_at"],
            }

    all_alerts.sort(key=lambda a: (SEVERITY_ORDER.get(a["severity"], 9), a["detection_date"]), reverse=False)

    # Severity counts (all & open)
    severity_counts = {"critical": 0, "high": 0, "medium": 0, "informational": 0}
    category_counts = {"attendance": 0, "advance": 0, "wage": 0, "ml_pattern": 0}
    review_counts = {"open": 0, "reviewed": 0, "dismissed": 0}
    for a in all_alerts:
        severity_counts[a["severity"]] = severity_counts.get(a["severity"], 0) + 1
        category_counts[a["category"]] = category_counts.get(a["category"], 0) + 1
        r_stat = a["review"]["status"]
        review_counts[r_stat] = review_counts.get(r_stat, 0) + 1

    # Module 8: Visual analytics datasets from real DB records
    trend_14 = get_attendance_trend(days=14, end_date=today_str, site_id=sid, db_path=db_path)

    # Advance trend for 14 days
    adv_by_day: dict[str, int] = {}
    for ad in adv_rows:
        adv_by_day[ad["advance_date"]] = adv_by_day.get(ad["advance_date"], 0) + int(ad["amount_paise"])
    adv_trend = []
    for item in trend_14:
        adv_trend.append(
            {
                "date": item["date"],
                "label": item["label"],
                "amount": paise_to_rupees(adv_by_day.get(item["date"], 0)),
            }
        )

    worker_comparison = []
    for wid, w in workers_by_id.items():
        w_att = att_by_worker.get(wid, [])
        worker_comparison.append(
            {
                "worker_name": w["full_name"],
                "full_days": sum(1 for r in w_att if r["status"] == "full_day"),
                "half_days": sum(1 for r in w_att if r["status"] == "half_day"),
                "absent_days": sum(1 for r in w_att if r["status"] == "absent"),
            }
        )

    return {
        "site_id": sid,
        "period_start": start_str,
        "period_end": today_str,
        "alerts": all_alerts,
        "summary": {
            "total_alerts": len(all_alerts),
            "severity_counts": severity_counts,
            "category_counts": category_counts,
            "review_counts": review_counts,
        },
        "ml_model": ml_status,
        "baselines": {
            "attendance": {workers_by_id[k]["full_name"]: v for k, v in att_baselines.items()},
            "advances": {workers_by_id[k]["full_name"]: v for k, v in adv_baselines.items()},
        },
        "visual_analytics": {
            "attendance_trends_14d": trend_14,
            "worker_attendance_comparison": worker_comparison,
            "advance_trends_14d": adv_trend,
            "wage_distribution": [
                {
                    "worker_name": w["worker_name"],
                    "gross": w["gross_earnings"],
                    "advances": w["total_advances"],
                    "net": w["net_payable"],
                }
                for w in this_week["workers"]
            ],
            "anomaly_breakdown": {
                "by_category": category_counts,
                "by_severity": severity_counts,
            },
        },
    }


def review_anomaly_alert(
    alert_key: str,
    review_status: str,
    review_notes: str = "",
    site_id: Optional[int] = None,
    worker_id: Optional[int] = None,
    category: str = "general",
    severity: str = "medium",
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    Persist human contractor review ('open', 'reviewed', 'dismissed') and notes.
    Never alters attendance, advance, or wage tables.
    """
    if not alert_key or not str(alert_key).strip():
        raise ValueError("alert_key is required.")
    if review_status not in ("open", "reviewed", "dismissed"):
        raise ValueError("review_status must be 'open', 'reviewed', or 'dismissed'.")

    now_iso = utc_now_iso()
    reviewed_at = now_iso if review_status in ("reviewed", "dismissed") else ""

    with get_db(db_path) as conn:
        sid = site_id or get_default_site_id(conn)
        conn.execute(
            """
            INSERT INTO anomaly_reviews (
                alert_key, site_id, worker_id, category, severity,
                review_status, review_notes, reviewed_at, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (alert_key, site_id)
            DO UPDATE SET
                review_status = excluded.review_status,
                review_notes = excluded.review_notes,
                reviewed_at = excluded.reviewed_at,
                updated_at = excluded.updated_at
            """,
            (
                alert_key.strip(),
                sid,
                worker_id,
                category,
                severity,
                review_status,
                review_notes.strip(),
                reviewed_at,
                now_iso,
                now_iso,
            ),
        )
        log_activity(
            conn,
            sid,
            "anomaly_review",
            f"Anomaly alert '{alert_key}' marked {review_status.upper()}" + (f": {review_notes.strip()}" if review_notes.strip() else "."),
            metadata={"alert_key": alert_key, "review_status": review_status},
        )

    return {
        "alert_key": alert_key.strip(),
        "site_id": sid,
        "status": review_status,
        "notes": review_notes.strip(),
        "reviewed_at": reviewed_at,
    }


def get_source_record_detail(
    table_name: str,
    record_id: int,
    site_id: Optional[int] = None,
    db_path: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Fetch original attendance or advance record for audit inspection."""
    if table_name not in ("attendance", "advances"):
        raise ValueError("Source table must be 'attendance' or 'advances'.")

    with get_db(db_path) as conn:
        if table_name == "attendance":
            row = conn.execute(
                """
                SELECT a.*, w.full_name, w.job_role, w.daily_wage_paise
                FROM attendance a
                JOIN workers w ON w.id = a.worker_id
                WHERE a.id = ?
                """,
                (record_id,),
            ).fetchone()
            if not row:
                return None
            if site_id is not None and int(row["site_id"]) != int(site_id):
                return None
            return {
                "table": "attendance",
                "id": int(row["id"]),
                "worker_name": row["full_name"],
                "job_role": row["job_role"],
                "date": row["attendance_date"],
                "status": STATUS_LABELS.get(row["status"], row["status"]),
                "amount_formatted": format_inr(int(row["wage_earned_paise"])),
                "source": row["source"],
                "raw_command": row["raw_command"],
                "notes": row["notes"],
                "created_at": row["created_at"],
            }

        row = conn.execute(
            """
            SELECT adv.*, w.full_name, w.job_role
            FROM advances adv
            JOIN workers w ON w.id = adv.worker_id
            WHERE adv.id = ?
            """,
            (record_id,),
        ).fetchone()
        if not row:
            return None
        if site_id is not None and int(row["site_id"]) != int(site_id):
            return None
        return {
            "table": "advances",
            "id": int(row["id"]),
            "worker_name": row["full_name"],
            "job_role": row["job_role"],
            "date": row["advance_date"],
            "status": "Cash Advance",
            "amount_formatted": format_inr(int(row["amount_paise"])),
            "source": row["source"],
            "raw_command": row["raw_command"],
            "notes": row["notes"],
            "created_at": row["created_at"],
        }
