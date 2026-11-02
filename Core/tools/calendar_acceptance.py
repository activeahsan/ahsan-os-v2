from __future__ import annotations

import json
from ahsan_os.database import SessionLocal
from ahsan_os.services.calendar_acceptance import run_calendar_acceptance
from ahsan_os.settings import Settings


def main() -> None:
    settings = Settings()
    session = SessionLocal()
    try:
        print(json.dumps(run_calendar_acceptance(session, settings)))
    finally:
        session.close()


if __name__ == "__main__":
    main()
