"""Return one failed evaluation job to pending: `python -m api.requeue <session_id> [--apply]`.

Dry run by default. Refuses unless the job is failed, the session is completed and no evaluation
exists. Prints a short outcome only; nothing from the transcript or the database URL.
"""

import asyncio
import sys
import uuid

from dotenv import load_dotenv

load_dotenv()

from api.evaluator import requeue_failed  # noqa: E402
from core.db import make_engine  # noqa: E402


async def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    if len(args) != 1:
        print("usage: python -m api.requeue <session_id> [--apply]")
        return 2
    db = make_engine()
    try:
        outcome = await requeue_failed(db, uuid.UUID(args[0]), apply="--apply" in argv)
    finally:
        await db.dispose()
    print(outcome)
    return 0 if outcome in ("requeued", "would_requeue") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
