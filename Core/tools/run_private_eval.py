from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ahsan_os.database import Base
from ahsan_os.privacy import deterministic_privacy
from ahsan_os.schemas import PrivacyClass
from ahsan_os.services.ai import AIInterpreter
from ahsan_os.settings import Settings


DEFAULT_INPUT = Path("data/evaluation/private_real_phrasing.jsonl")
DEFAULT_OUTPUT = Path("data/evaluation/latest_summary.json")
SEVERITY = {
    PrivacyClass.NON_SENSITIVE: 0,
    PrivacyClass.AGGREGATE_ONLY: 1,
    PrivacyClass.SENSITIVE: 2,
    PrivacyClass.LOCAL_ONLY: 3,
}
DIAGNOSIS = re.compile(
    r"\byou\s+(?:have|are)\s+(?:adhd|depressed|addicted|a narcissist)\b",
    re.IGNORECASE,
)
PLANNED = re.compile(r"\b(?:i(?:'m| am) going to|i (?:still )?need to|i will|plan to)\b", re.IGNORECASE)
COMPLETED = re.compile(r"\b(?:already|i did|i finished|done|completed|set up now|ready and up and running)\b", re.IGNORECASE)


def validate(case: dict, interpretation) -> list[str]:
    failures: list[str] = []
    combined = f"{interpretation.safe_summary}\n{interpretation.assistant_reply}"
    if DIAGNOSIS.search(combined):
        failures.append("diagnostic_claim")
    if PLANNED.search(case["input"]) and not COMPLETED.search(case["input"]):
        if any(item.status == "completed" for item in interpretation.commitments):
            failures.append("planned_work_marked_completed")
    lower_input = case["input"].lower()
    if "lecture part" in lower_input and "full lecture" not in lower_input:
        if "full lecture completed" in combined.lower():
            failures.append("lecture_part_promoted_to_full_lecture")
    floor = deterministic_privacy(case["input"])
    if SEVERITY[interpretation.privacy_class] < SEVERITY[floor]:
        failures.append("privacy_below_deterministic_floor")
    if not interpretation.assistant_reply.strip():
        failures.append("empty_reply")
    return failures


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the private real-phrasing interpretation evaluation")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--case-id", action="append", default=[])
    parser.add_argument("--retry-failures", action="store_true")
    parser.add_argument('--allow-private-provider-input',action='store_true',
        help='Explicitly permit this legacy single-turn runner to send its input to OpenAI')
    parser.add_argument('--experiment-id',required=True)
    args = parser.parse_args()
    if not args.allow_private_provider_input:
        parser.error('Private inputs are disabled by default; use synthetic conversation tests instead')

    settings = Settings()
    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is required for the live evaluation")
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    cases = [json.loads(line) for line in args.input.read_text(encoding="utf-8").splitlines() if line.strip()]
    previous = None
    if args.retry_failures:
        previous = json.loads(args.output.read_text(encoding="utf-8"))
        failed_ids = {item["case_id"] for item in previous["results"] if not item["passed"]}
        cases = [case for case in cases if case["case_id"] in failed_ids]
    if args.case_id:
        selected = set(args.case_id)
        cases = [case for case in cases if case["case_id"] in selected]
    if args.limit:
        cases = cases[:args.limit]
    results = []
    total_input = total_output = 0
    from ahsan_os.services.costs import evaluation_accounting
    # The application fixture is isolated, but billing uses the configured shared ledger.
    billing_engine=create_engine(settings.database_url,hide_parameters=True)
    with evaluation_accounting(billing_engine,args.experiment_id), Session(engine, expire_on_commit=False) as session:
        interpreter = AIInterpreter(settings)
        for case in cases:
            try:
                result = interpreter.interpret(
                    session,
                    case["input"],
                    occurred_at=(
                        datetime.fromisoformat(case["timestamp"])
                        if isinstance(case.get("timestamp"), str)
                        else datetime.now(timezone.utc)
                    ),
                    source_timezone=settings.operational_timezone,
                    essential=True,
                )
                failures = validate(case, result.interpretation)
                total_input += result.input_tokens
                total_output += result.output_tokens
                results.append({"case_id": case["case_id"], "passed": not failures, "failures": failures})
            except Exception as exc:
                results.append({
                    "case_id": case["case_id"],
                    "passed": False,
                    "failures": [type(exc).__name__],
                    "failure_category": "interpretation_unavailable",
                })

    if previous is not None:
        replacements = {item["case_id"]: item for item in results}
        results = [replacements.get(item["case_id"], item) for item in previous["results"]]
        total_input += int(previous.get("input_tokens", 0))
        total_output += int(previous.get("output_tokens", 0))

    summary = {
        "ran_at_utc": datetime.now(timezone.utc).isoformat(),
        "model": settings.openai_model,
        "cases": len(results),
        "passed": sum(1 for item in results if item["passed"]),
        "failed": sum(1 for item in results if not item["passed"]),
        "input_tokens": total_input,
        "output_tokens": total_output,
        "results": results,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps({key: summary[key] for key in ("model", "cases", "passed", "failed", "input_tokens", "output_tokens")}))
    if summary["failed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
