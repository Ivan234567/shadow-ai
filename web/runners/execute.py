# Copyright (c) Shadow AI project.
#
# Исполнение сохранённого playbook агентом AgentR2.
# Аргументы: <session_dir> <max_steps> <run_name> [run_id]
#
# Если передан run_id — каждый шаг пишется в БД (runs/run_steps):
# действие, мысль, результат, скриншоты до/после, расход токенов.

import json
import os
import shutil
import sys
import traceback
from pathlib import Path

import paths as app_paths

WEB_DIR = app_paths.CODE_ROOT / "web"
SHADOW_DIR = app_paths.CODE_ROOT
VENDOR_DIR = SHADOW_DIR / "vendor" / "record-and-run"
sys.path.insert(0, str(SHADOW_DIR / "src"))
sys.path.insert(0, str(VENDOR_DIR))
sys.path.insert(0, str(WEB_DIR))

import yaml  # noqa: E402

from src.actor.agentR2 import AgentR2  # noqa: E402


def main() -> int:
    session_dir = Path(sys.argv[1])
    max_steps = int(sys.argv[2]) if len(sys.argv) > 2 else 20
    run_name = sys.argv[3] if len(sys.argv) > 3 else "run_manual"
    run_id = sys.argv[4] if len(sys.argv) > 4 else ""

    # очередь/расписание передают подставленный регламент через переменные окружения
    env_playbook = os.environ.get("SHADOW_PLAYBOOK")
    env_goal = os.environ.get("SHADOW_GOAL")

    playbook_path = session_dir / "playbook.txt"
    if env_playbook is not None and env_playbook.strip():
        playbook = env_playbook
    elif playbook_path.exists():
        playbook = playbook_path.read_text(encoding="utf-8")
    else:
        print("ERROR: playbook.txt не найден и SHADOW_PLAYBOOK пуст", flush=True)
        return 2

    goal = (env_goal or "").strip()
    if not goal:
        meta_file = session_dir / "metadata.json"
        if meta_file.exists():
            try:
                goal = json.loads(meta_file.read_text(encoding="utf-8")).get("goal", "")
            except json.JSONDecodeError:
                goal = ""
    if not goal:
        goal = "Follow the provided playbook and complete the demonstrated task."

    import config as app_config

    config = app_config.load_raw()
    config.setdefault("data_paths", {})["playbook_path"] = str(playbook_path)

    runs_mod = db = None
    if run_id:
        import db as _db  # noqa: F401
        import runs as _runs

        db, runs_mod = _db, _runs
        db.init_db()

    print(f"session : {session_dir.name}", flush=True)
    print(f"run     : {run_name} ({run_id or 'no-db'})", flush=True)
    print(f"goal    : {goal}", flush=True)
    print(f"steps   : {max_steps}", flush=True)

    try:
        from shadow_ai.features.providers import ProviderService
        from shadow_ai.features.providers.runtime import ProviderLLM
        provider_service = ProviderService(app_paths.data_dir())
        if provider_service.has_role("vision"):
            provider_llm = ProviderLLM(provider_service, "vision")
            import src.actor.agentR2 as agent_module
            agent_module.model_loader = lambda _config: provider_llm
            print(f"model   : {provider_llm.label} (role vision)", flush=True)
    except Exception as error:
        print(f"model   : provider setup failed: {error}", flush=True)
        raise SystemExit(2) from error

    agent = AgentR2(config, playbook=playbook, objective=goal)

    usage = {"in": 0, "out": 0}
    last = {"in": 0, "out": 0}
    step_no = {"n": 0}
    steps_dir = session_dir / run_name / "steps"
    status = {"value": "done", "error": ""}

    # ---- считаем токены по всем вызовам модели (включая grounder)
    orig_completion = agent.llm.get_completion

    def counting_completion(*a, **kw):
        result = orig_completion(*a, **kw)
        u = getattr(agent.llm, "last_usage", None) or {}
        try:
            usage["in"] += int(u.get("prompt_tokens") or 0)
            usage["out"] += int(u.get("completion_tokens") or 0)
        except (TypeError, ValueError):
            pass
        return result

    agent.llm.get_completion = counting_completion

    # ---- фиксируем каждый шаг
    orig_outcome = agent.generate_action_outcome

    def wrapped_outcome(action, before_image, after_image):
        outcome = orig_outcome(action, before_image, after_image)
        step_no["n"] += 1
        before_rel = after_rel = ""
        try:
            steps_dir.mkdir(parents=True, exist_ok=True)
            if before_image and Path(before_image).exists():
                dst = steps_dir / f"{step_no['n']:02d}_before.png"
                shutil.copyfile(before_image, dst)
                before_rel = str(dst.relative_to(session_dir)).replace("\\", "/")
            if after_image and Path(after_image).exists():
                dst = steps_dir / f"{step_no['n']:02d}_after.png"
                shutil.copyfile(after_image, dst)
                after_rel = str(dst.relative_to(session_dir)).replace("\\", "/")
        except OSError as e:
            print(f"[warn] не удалось сохранить скриншоты шага: {e}", flush=True)

        if run_id:
            try:
                runs_mod.add_step(
                    run_id,
                    step_no["n"],
                    action_type=getattr(action, "type", "") or "",
                    action=str(action)[:500],
                    thought=str(getattr(getattr(action, "thought", None), "value", "") or "")[:600],
                    outcome=(outcome or "")[:1000],
                    before=before_rel,
                    after=after_rel,
                    tokens_in=usage["in"] - last["in"],
                    tokens_out=usage["out"] - last["out"],
                )
            except Exception as e:  # noqa: BLE001 — запись шагов не должна ломать прогон
                print(f"[warn] шаг не записан в БД: {e}", flush=True)
            last["in"], last["out"] = usage["in"], usage["out"]
        return outcome

    agent.generate_action_outcome = wrapped_outcome

    try:
        agent.run(run_name=run_name, max_steps=max_steps)
        if step_no["n"] >= max_steps:
            status["value"] = "limit"
    except KeyboardInterrupt:
        status["value"] = "stopped"
    except Exception as e:  # noqa: BLE001
        status["value"] = "failed"
        status["error"] = f"{type(e).__name__}: {e}"
        print("[ERROR] прогон упал:", flush=True)
        traceback.print_exc()

    if run_id:
        try:
            runs_mod.finish_run(run_id, status["value"], step_no["n"], usage["in"], usage["out"],
                                status["error"])
        except Exception as e:  # noqa: BLE001
            print(f"[warn] не удалось финализировать прогон: {e}", flush=True)

    print(f"\nDONE: run finished, steps={step_no['n']}, tokens_in={usage['in']}, "
          f"tokens_out={usage['out']}, status={status['value']}", flush=True)
    return 0 if status["value"] in ("done", "limit") else 1


if __name__ == "__main__":
    sys.exit(main())
