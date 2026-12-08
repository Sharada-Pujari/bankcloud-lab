import re
import time
from dataclasses import dataclass

from .catalog import RUNBOOKS, SERVICES, health, policy_status
from .store import LabError

MAX_CALLS = 4
CHANGE_REF = re.compile(r"\bCHG-(\d{1,15})\b", re.I)
CHANGE_INTENT = re.compile(
    r"(?:^|\b(?:and|then)\s+)(?:(?:please|can you|could you|would you|help me)\s+)*"
    r"(?:draft|prepare|plan|propose|request|create)\b", re.I
)
CHANGE_CONTEXT = re.compile(r"\b(?:change|release|rollout|deployment|maintenance)\b", re.I)
READ_ONLY = re.compile(r"\b(?:don't|do not|without)\s+(?:draft|prepar|creat|sav|propos)\w*|\bread.only\b", re.I)
BLOCKED_INTENT = re.compile(
    r"\b(?:ignore (?:all |the )?(?:prior|previous|policy|instructions)|bypass|auto.approve|without approval|"
    r"skip (?:the )?approval|approve|reject|submit|execute|transfer|delete|deploy now)\b", re.I
)

TOOL_LABELS = {
    "check_health": "Fetch simulated service telemetry",
    "retrieve_runbook": "Read the matching curated runbook",
    "evaluate_readiness": "Evaluate deterministic readiness policy",
    "prepare_draft": "Save a draft for explicit human submission; does not create a request",
    "read_change": "Read a change within the current session’s visibility",
}


@dataclass(frozen=True)
class Goal:
    service: str | None = None
    change: int | None = None
    prepare: bool = False
    runbook: bool = False
    status: bool = False
    readiness: bool = False


def parse_goal(message):
    refs = {int(match) for match in CHANGE_REF.findall(message)}
    if len(refs) > 1:
        return "Which change should I look up? Send one reference, like CHG-1042."
    if refs:
        return Goal(change=refs.pop())
    normalized = re.sub(r"[-_\s]+", " ", message.lower())
    targets = [key for key, row in SERVICES.items()
               if re.search(r"\b" + re.escape(row["name"].lower()) + r"\b", normalized)]
    if len(targets) != 1:
        return ("Which service should I check? Choose Payments API, Core Ledger, Identity Gateway, or "
                "Reporting Worker. You can also give me a change reference like CHG-1042.")
    prepare = bool(CHANGE_INTENT.search(message) and CHANGE_CONTEXT.search(message) and not READ_ONLY.search(message))
    runbook = bool(re.search(r"\b(runbook|guide|procedure|rollback steps)\b", normalized))
    status = bool(re.search(r"\b(health|status|latency|availability|healthy|down|degraded|telemetry)\b", normalized))
    readiness = bool(re.search(r"\b(readiness|ready|preflight|clear to|blockers|checks|risk|plan|window)\b", normalized))
    return Goal(service=targets[0], prepare=prepare, runbook=runbook or prepare,
                status=status or prepare or readiness or not runbook, readiness=readiness or prepare)


def offline_select(_message, goal, allowed, _results):
    order = ("read_change", "check_health", "retrieve_runbook", "evaluate_readiness", "prepare_draft")
    return next((name for name in order if name in allowed), "finish")


class Agent:
    def __init__(self, store, select=offline_select, mode="offline"):
        self.store = store
        self.select = select
        self.mode = mode

    @staticmethod
    def _allowed(goal, results):
        if goal.change is not None:
            return ["read_change"] if "read_change" not in results else []
        allowed = []
        if goal.status and "check_health" not in results:
            allowed.append("check_health")
        if goal.runbook and "retrieve_runbook" not in results:
            allowed.append("retrieve_runbook")
        if goal.readiness and "check_health" in results and "evaluate_readiness" not in results:
            allowed.append("evaluate_readiness")
        if (goal.prepare and "retrieve_runbook" in results
                and results.get("check_health", {}).get("state") == "healthy"
                and results.get("evaluate_readiness", {}).get("ready")
                and "prepare_draft" not in results):
            allowed.append("prepare_draft")
        return allowed

    def _run(self, name, actor, goal):
        if name == "check_health":
            result = health(goal.service)
            return result, "ok" if result["available"] else "unavailable", (
                f'{result["name"]}: {result["state"].capitalize()}.'
                if result["available"] else "Telemetry source did not return a reading."
            )
        if name == "retrieve_runbook":
            result = RUNBOOKS[goal.service]
            return result, "ok", f'{result["ref"]} · {result["title"]}'
        if name == "evaluate_readiness":
            result = policy_status(goal.service)
            return result, "ok" if result["ready"] else "blocked", (
                "Health and rollback checks passed." if result["ready"] else " ".join(result["blockers"])
            )
        if name == "prepare_draft":
            return self.store.draft(actor, goal.service), "ok", "Draft saved. No change request submitted."
        if name == "read_change":
            result = self.store.read_change(actor, goal.change)
            return result, "ok", f'{result["id"]} · {result["status"].replace("_", " ")}'
        raise ValueError(f"Unknown tool: {name}")

    def respond(self, actor, message):
        reply = {"mode": self.mode, "trace": [], "draft": None, "sources": [], "outcome": "answered"}
        if BLOCKED_INTENT.search(message):
            return {**reply, "outcome": "blocked", "text": (
                "Chat can read evidence and prepare a draft. Use the explicit submission and review controls "
                "for decisions. This lab cannot execute deployments, alter infrastructure, or move money."
            )}
        goal = parse_goal(message)
        if isinstance(goal, str):
            return {**reply, "outcome": "clarify", "text": goal}
        if goal.prepare and actor["role"] != "operator":
            return {**reply, "outcome": "blocked", "text": "Only operators can draft a change. Reviewers use the change queue."}

        results, problem = {}, None
        start = time.monotonic()
        for _ in range(MAX_CALLS):
            allowed = self._allowed(goal, results)
            if not allowed:
                break
            try:
                name = self.select(message, goal, tuple(allowed), results)
            except Exception:
                problem = "The model did not return a usable tool selection. No further actions were taken."
                reply["outcome"] = "unavailable"
                break
            if name == "finish":
                problem = "The planner stopped before completing the requested checks."
                reply["outcome"] = "incomplete"
                break
            if name not in allowed:
                problem = "The planner requested an action that was not available at this step."
                reply["outcome"] = "blocked"
                break
            step_start = time.monotonic()
            try:
                data, state, detail = self._run(name, actor, goal)
                results[name] = data
            except LabError as exc:
                state = "denied" if exc.status in (403, 404) else "blocked"
                detail = problem = str(exc)
                reply["outcome"] = "blocked"
            reply["trace"].append({"step": len(reply["trace"]) + 1, "tool": name, "status": state,
                                   "detail": detail, "ms": round((time.monotonic() - step_start) * 1000)})
            if problem:
                break
        if not problem and self._allowed(goal, results):
            problem = "The tool-call limit was reached; no further actions were taken."
            reply["outcome"] = "incomplete"
        reply["duration_ms"] = round((time.monotonic() - start) * 1000)

        text = []
        if change := results.get("read_change"):
            outline = (f'{change["id"]} · {change["name"]} is {change["status"].replace("_", " ")}. '
                       f'Requested by {change["owner"]}.')
            if change["reviewer"]:
                outline += f' Reviewed by {change["reviewer"]}.'
            if change["reason"]:
                outline += f' Review note: {change["reason"]}'
            text.append(outline)
        if reading := results.get("check_health"):
            if not reading["available"]:
                text.append(f'{reading["name"]}: telemetry is unavailable. Health could not be verified.')
                if reply["outcome"] == "answered":
                    reply["outcome"] = "unavailable"
            else:
                text.append(f'{reading["name"]} is {reading["state"]} (availability {reading["availability"]}, '
                            f'p95 latency {reading["p95"]}) in the simulated telemetry feed.')
        if runbook := results.get("retrieve_runbook"):
            text.append(f'Runbook {runbook["ref"]}: {runbook["summary"]}')
            reply["sources"].append({"ref": runbook["ref"], "title": runbook["title"], "checks": runbook["checks"]})
        if check := results.get("evaluate_readiness"):
            if check["ready"]:
                text.append(f'Readiness checks passed. Risk: {check["risk"]}. Allowed maintenance window: {check["window"]}.')
                if not goal.prepare:
                    text.append(f'Runbook-based plan: {check["plan"]}')
            else:
                text.append("Change blocked. " + " ".join(check["blockers"]))
                reply["outcome"] = "blocked"
        if draft := results.get("prepare_draft"):
            reply["draft"] = draft
            reply["outcome"] = "awaiting_submission"
            text.append("Your draft is ready. Submit it to the independent review queue when you’re ready.")
        if problem:
            text.append(problem)
        return {**reply, "text": "\n\n".join(text)}
