# Copyright (c) Shadow AI project.
#
# Генерация playbook из записанной сессии: instructions.jsonl -> playbook.txt -> CLI_Agent_Instruction.md
# Аргументы: <session_dir> [goal]

import json
import sys
from datetime import datetime
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parents[1]
SHADOW_DIR = WEB_DIR.parent
VENDOR_DIR = SHADOW_DIR / "vendor" / "record-and-run"
sys.path.insert(0, str(VENDOR_DIR))
sys.path.insert(0, str(WEB_DIR))

import yaml  # noqa: E402

from src.instructor.instructor import Instructor  # noqa: E402


def main() -> int:
    session_dir = Path(sys.argv[1])
    goal = sys.argv[2].strip() if len(sys.argv) > 2 else ""
    workspace_id = sys.argv[3] if len(sys.argv) > 3 else ""

    config = yaml.safe_load((VENDOR_DIR / "configs" / "config.yaml").read_text(encoding="utf-8"))
    config["data_paths"] = {
        "event_path": str(session_dir / "events.jsonl"),
        "instruction_path": str(session_dir / "instructions.jsonl"),
        "playbook_path": str(session_dir / "playbook.txt"),
    }

    print(f"session: {session_dir.name}", flush=True)
    print(f"goal   : {goal or '(нет — playbook как есть)'}", flush=True)

    instructor = Instructor(config, overwrite=True)

    print("\n[1/3] события -> инструкции (по одному vision-запросу на действие)", flush=True)
    instructor.run()

    print("\n[2/3] инструкции -> playbook", flush=True)
    instructor.reflection(
        instructions_path=config["data_paths"]["instruction_path"],
        output_path=config["data_paths"]["playbook_path"],
        user_goal=goal or None,
    )

    print("\n[3/3] playbook -> CLI_Agent_Instruction.md", flush=True)
    instructor.generate_cli_agent_instruction(
        instructions_path=config["data_paths"]["instruction_path"],
        playbook_path=config["data_paths"]["playbook_path"],
        user_goal=goal or None,
        output_path=str(session_dir / "CLI_Agent_Instruction.md"),
    )

    metadata = {
        "session_id": session_dir.name.replace("session_", ""),
        "goal": goal,
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    (session_dir / "metadata.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # автоматически завести/обновить регламент из этой сессии
    if workspace_id:
        try:
            import db
            import playbooks

            db.init_db()
            text = (session_dir / "playbook.txt").read_text(encoding="utf-8")
            rec = db.one(
                "SELECT title FROM recordings WHERE workspace_id = ? AND session_id = ?",
                (workspace_id, metadata["session_id"]),
            )
            res = playbooks.sync_from_session(
                workspace_id, metadata["session_id"], text, goal, created_by="",
                session_title=(rec["title"] if rec else metadata["session_id"]),
            )
            print(f"\nPLAYBOOK_SYNC: id={res['playbook_id']} version={res['version']} "
                  f"created={res['created']}", flush=True)
        except Exception as e:  # noqa: BLE001 — генерация важнее синхронизации
            print(f"[warn] регламент не синхронизирован: {e}", flush=True)

    print("\nDONE: playbook готов", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
