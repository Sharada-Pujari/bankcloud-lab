"""Synthetic service inventory and versioned, curated runbook excerpts."""

SERVICES = {
    "payments-api": {
        "name": "Payments API", "group": "Payment platforms", "region": "ap-south-1",
        "health": "healthy", "availability": "99.99%", "p95": "128 ms",
        "rollback_ready": True, "window": "Sun 02:00–04:00 UTC", "risk": "Elevated",
        "plan": "Deploy a 5% canary; compare error rate, p95 latency, and reconciliation before promotion.",
    },
    "core-ledger": {
        "name": "Core Ledger", "group": "Core banking", "region": "ap-south-1",
        "health": "degraded", "availability": "98.74%", "p95": "822 ms",
        "rollback_ready": True, "window": "Sun 01:00–03:00 UTC", "risk": "Elevated",
        "plan": "Perform ledger maintenance during the allowed window and verify journal reconciliation.",
    },
    "identity-gateway": {
        "name": "Identity Gateway", "group": "Identity services", "region": "ap-south-1",
        "health": "healthy", "availability": "99.98%", "p95": "96 ms",
        "rollback_ready": False, "window": "Sat 22:00–23:00 UTC", "risk": "Elevated",
        "plan": "Stage an identity release and confirm synthetic login checks pass.",
    },
    "reporting-worker": {
        "name": "Reporting Worker", "group": "Data platforms", "region": "ap-south-1",
        "health": "unknown", "availability": None, "p95": None,
        "rollback_ready": True, "window": "Sat 03:00–04:00 UTC", "risk": "Standard",
        "plan": "Roll out a reporting canary and compare report freshness and backlog.",
    },
}

RUNBOOKS = {
    "payments-api": {
        "ref": "RB-101 · v3", "title": "Payments API canary rollout",
        "summary": "Start with a 5% canary. Check error rate, p95 latency and reconciliation before promotion.",
        "checks": ["Health must be green", "Rollback artifact must be verified", "An independent reviewer must approve"],
    },
    "core-ledger": {
        "ref": "RB-204 · v2", "title": "Core Ledger maintenance",
        "summary": "Defer non-emergency changes during degraded health. Verify journal reconciliation before and after maintenance.",
        "checks": ["Wait for healthy telemetry", "Verify journal reconciliation", "An independent reviewer must approve"],
    },
    "identity-gateway": {
        "ref": "RB-309 · v4", "title": "Identity Gateway release",
        "summary": "Verify a rollback artifact and run synthetic login checks before scheduling a change.",
        "checks": ["Health must be green", "Rollback artifact must be verified", "An independent reviewer must approve"],
    },
    "reporting-worker": {
        "ref": "RB-410 · v1", "title": "Reporting Worker rollout",
        "summary": "Verify the telemetry feed and compare batch freshness before and after a canary.",
        "checks": ["Verify telemetry", "Confirm batch backlog is clear", "An independent reviewer must approve"],
    },
}


def inventory():
    return [{"id": key, **{k: row[k] for k in ("name", "group", "region", "health", "availability", "p95")}}
            for key, row in SERVICES.items()]


def health(service_id):
    row = SERVICES[service_id]
    return {"service": service_id, "name": row["name"], "state": row["health"],
            "availability": row["availability"], "p95": row["p95"],
            "available": row["health"] != "unknown"}


def policy_status(service_id):
    row = SERVICES[service_id]
    blockers = []
    if row["health"] == "unknown":
        blockers.append("Telemetry is unavailable; health could not be verified.")
    elif row["health"] != "healthy":
        blockers.append("The service is degraded; production changes must wait.")
    if not row["rollback_ready"]:
        blockers.append("No verified rollback artifact is on record.")
    return {"service": service_id, "ready": not blockers, "blockers": blockers, "plan": row["plan"],
            "window": row["window"], "risk": row["risk"], "runbook": RUNBOOKS[service_id]["ref"]}
