# Copyright (c) Shadow AI project.
#
# Генерация playbook из записанной сессии: instructions.jsonl -> playbook.txt -> CLI_Agent_Instruction.md
# Аргументы: <session_dir> [goal]

import json
import sys
from datetime import datetime
from pathlib import Path

import paths as app_paths

WEB_DIR = app_paths.CODE_ROOT / "web"
SHADOW_DIR = app_paths.CODE_ROOT
VENDOR_DIR = SHADOW_DIR / "vendor" / "record-and-run"
sys.path.insert(0, str(SHADOW_DIR / "src"))
sys.path.insert(0, str(VENDOR_DIR))
sys.path.insert(0, str(WEB_DIR))

import yaml  # noqa: E402

from src.instructor.instructor import Instructor  # noqa: E402


def main() -> int:
    session_dir = Path(sys.argv[1])
    goal = sys.argv[2].strip() if len(sys.argv) > 2 else ""
    workspace_id = sys.argv[3] if len(sys.argv) > 3 else ""

    import config as app_config

    config = app_config.load_raw()
    config["data_paths"] = {
        "event_path": str(session_dir / "events.jsonl"),
        "instruction_path": str(session_dir / "instructions.jsonl"),
        "playbook_path": str(session_dir / "playbook.txt"),
    }

    print(f"session: {session_dir.name}", flush=True)
    print(f"goal   : {goal or '(нет — playbook как есть)'}", flush=True)

    # If a model role is configured in the provider layer, use it instead of
    # the legacy single-provider config. No role assigned means old behavior.
    try:
        from shadow_ai.features.providers import ProviderService
        from shadow_ai.features.providers.runtime import ProviderLLM
        provider_service = ProviderService(app_paths.data_dir())
        if provider_service.has_role("vision"):
            provider_llm = ProviderLLM(provider_service, "vision")
            import src.instructor.instructor as instructor_module
            instructor_module.model_loader = lambda _config: provider_llm
            print(f"model  : {provider_llm.label} (role vision)", flush=True)
    except Exception as error:
        print(f"model  : provider setup failed: {error}", flush=True)
        raise SystemExit(2) from error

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
