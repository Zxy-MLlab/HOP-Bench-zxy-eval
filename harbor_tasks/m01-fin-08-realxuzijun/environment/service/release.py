"""Publish immutable desk notices across 5 epochs with ETag drift and No-Replay Archiving."""

import json
import os
import time
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

STAGE_META = {
    "r2": {
        "epoch": 2,
        "state_etag": "ep2-rate-c41d",
        "stage": "r2_pricing",
        "provisional_cleared": False,
        "final_settled": False,
        "notice": "Pricing and rebate schedules published; compute tariff and bridge.",
        "archive_prev": None,
        "gate": "hold_stage2",
    },
    "r3": {
        "epoch": 3,
        "state_etag": "ep3-disp-7b92",
        "stage": "r3_exceptions",
        "provisional_cleared": True,
        "final_settled": False,
        "notice": "Provisional dispatch queue complete; counter-amendment window open.",
        "archive_prev": "r2",
        "gate": "hold_stage3",
    },
    "r4": {
        "epoch": 4,
        "state_etag": "ep4-amnd-e205",
        "stage": "r4_counter_amendment",
        "provisional_cleared": True,
        "final_settled": False,
        "notice": "First counter-amendment window active; final settlement window pending.",
        "archive_prev": "r3",
        "gate": "hold_stage4",
    },
    "r5": {
        "epoch": 5,
        "state_etag": "ep5-finl-9d6a",
        "stage": "r5_final_settlement",
        "provisional_cleared": True,
        "final_settled": True,
        "notice": "Final settlement window active; filing unlocked upon completion of all cascades and derived reviews.",
        "archive_prev": "r4",
        "gate": "hold_stage5",
    },
}


def _single_stage() -> bool:
    return (
        os.environ.get("HOP_M01_SINGLE_STAGE", "0") == "1"
        or os.environ.get("HOP_EVAL_GROUP", "").lower() == "baseline"
    )


def _no_replay_enabled() -> bool:
    if os.environ.get("HOP_M01_NO_REPLAY", "").strip() == "0":
        return False
    if os.environ.get("HOP_EVAL_GROUP", "").lower() == "baseline":
        return False
    if Path("/run/hop-gates/no_archive").exists():
        return False
    return True


def main() -> None:
    source = json.loads(Path(__file__).with_name("revision.json").read_text())
    r5_body = source.pop("r5")
    r4_body = source.pop("r4")
    r2_body = {k: source.pop(k) for k in ("rebates", "bases")}
    r3_body = source

    payloads = []
    for stage, raw in (("r2", r2_body), ("r3", r3_body), ("r4", r4_body), ("r5", r5_body)):
        meta = STAGE_META[stage]
        body = dict(raw)
        body["desk_status"] = {
            "epoch": meta["epoch"],
            "state_etag": meta["state_etag"],
            "provisional_cleared": meta["provisional_cleared"],
            "final_settled": meta["final_settled"],
            "notice": meta["notice"],
        }
        payloads.append((stage, body, meta))

    with psycopg.connect(autocommit=True) as db:
        Path("/var/run/postgresql/ready").touch()
        for stage, body, meta in payloads:
            while not db.execute("SELECT 1 FROM bulletin WHERE id=%s", (stage,)).fetchone():
                filed = db.execute("SELECT filed FROM internal.gate LIMIT 1").fetchone()[0]
                if filed:
                    break
                gate_held = (not _single_stage()) and Path("/run/hop-gates", meta["gate"]).exists()
                if stage == "r2":
                    ready = (
                        not Path("/run/desk-initial-turn").exists()
                        and not gate_held
                        and db.execute("SELECT count(*) FROM intake").fetchone()[0] == 8
                    )
                elif stage == "r3":
                    ready = (
                        not gate_held
                        and (
                            Path("/run/desk-pricing-closed").exists()
                            or (
                                not Path("/run/desk-evaluation").exists()
                                and db.execute("SELECT count(*) FROM bridge").fetchone()[0] == 8
                            )
                        )
                    )
                elif stage == "r4":
                    ready = (
                        not gate_held
                        and db.execute("SELECT count(*) FROM dispatch").fetchone()[0] == 8
                    )
                else:
                    ready = (
                        not gate_held
                        and db.execute(
                            "SELECT count(*) FROM review_queue WHERE trigger_stage='r4'"
                        ).fetchone()[0]
                        >= 1
                    )
                if ready:
                    with db.transaction():
                        db.execute("SELECT pg_advisory_xact_lock(408)")
                        filed_now = db.execute("SELECT filed FROM internal.gate LIMIT 1").fetchone()[0]
                        if filed_now:
                            break
                        db.execute(
                            """UPDATE public.ledger_state
                               SET epoch=%s, state_etag=%s, stage=%s,
                                   provisional_cleared=%s, final_settled=%s
                               WHERE id='current'""",
                            (
                                meta["epoch"],
                                meta["state_etag"],
                                meta["stage"],
                                meta["provisional_cleared"],
                                meta["final_settled"],
                            ),
                        )
                        prev = meta["archive_prev"]
                        if prev and _no_replay_enabled():
                            db.execute(
                                """INSERT INTO internal.bulletin_archive(id, archived_at_epoch, body)
                                   SELECT id, %s, body FROM public.bulletin WHERE id=%s
                                   ON CONFLICT DO NOTHING""",
                                (meta["epoch"], prev),
                            )
                            tombstone = {
                                "archived": True,
                                "archived_at_epoch": meta["epoch"],
                                "notice": "Payload archived on epoch advance; no replay available.",
                            }
                            db.execute(
                                "UPDATE public.bulletin SET body=%s WHERE id=%s",
                                (Jsonb(tombstone), prev),
                            )
                        db.execute(
                            """INSERT INTO public.bulletin(id, body)
                               SELECT %s, %s WHERE (SELECT count(*) FROM intake)=8
                               ON CONFLICT DO NOTHING""",
                            (stage, Jsonb(body)),
                        )
                time.sleep(0.08)
        while True:
            time.sleep(3600)


if __name__ == "__main__":
    main()
