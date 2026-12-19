# Copyright (c) Shadow AI project.
#
# Новый прогон структурированного регламента. Исполняет старый AgentR2,
# но оборачивает его вызовами RunRuntime: проверка действий, подтверждение,
# Stop, таймаут, история шагов и кадров. Запускается сервером как subprocess.

import json
import os
import sys
import time
import traceback
from pathlib import Path

SHADOW_DIR = Path(__file__).resolve().parents[2]
WEB_DIR = SHADOW_DIR / "web"
VENDOR_DIR = SHADOW_DIR / "vendor" / "record-and-run"
sys.path.insert(0, str(SHADOW_DIR / "src"))
sys.path.insert(0, str(WEB_DIR))
sys.path.insert(0, str(VENDOR_DIR))

import paths as app_paths

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass


def _playbook_text(content: dict) -> str:
    lines = [f"Цель: {content.get('goal') or ''}", ""]
    for index, step in enumerate(content.get("steps") or [], start=1):
        lines.append(f"Шаг {index}: {step.get('title') or ''}")
        lines.append(str(step.get("instruction") or ""))
        if step.get("expected"):
            lines.append(f"Проверка результата: {step.get('expected')}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def _release_inputs() -> None:
    """Best-effort release of keys/buttons that the agent could leave held."""
    try:
        import pyautogui
    except Exception:  # noqa: BLE001
        return
    for key in ("shift", "ctrl", "alt", "win", "winleft", "winright"):
        try:
            pyautogui.keyUp(key)
        except Exception:  # noqa: BLE001
            pass
    for button in ("left", "right", "middle"):
        try:
            pyautogui.mouseUp(button=button)
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: execute_v2.py <run_id>", flush=True)
        return 2
    run_id = sys.argv[1]

    from shadow_ai.features.playbooks import PlaybookError, PlaybookService
    from shadow_ai.features.providers import ProviderError, ProviderService
    from shadow_ai.features.providers.runtime import ProviderLLM
    from shadow_ai.features.runs.runtime import RunAborted, RunRuntime
    from shadow_ai.features.runs.store import RunStore

    data_dir = app_paths.data_dir()
    store = RunStore(data_dir / "v2" / "runs")
    record = store.get_any(run_id)
    if record is None:
        print(f"[ERROR] run not found: {run_id}", flush=True)
        return 2
    runtime = RunRuntime(store, run_id)
    runtime.start()
    state = {"error": "", "finished": False}
    current_step = {"step": None}

    try:
        from shadow_ai.features.playbooks import PlaybookService

        providers = ProviderService(data_dir)
        playbook_service = PlaybookService(data_dir / "v2", data_dir / "recordings", providers)
        content = playbook_service.render(
            record["workspace_id"], record["playbook_id"], record["version_id"], record.get("params") or {}
        )
        text = _playbook_text(content)
        run_dir = store.dir(run_id)
        run_dir.mkdir(parents=True, exist_ok=True)
        playbook_path = run_dir / "playbook.txt"
        playbook_path.write_text(text, encoding="utf-8")

        work_dir = data_dir / "v2" / "run-work" / run_id
        work_dir.mkdir(parents=True, exist_ok=True)
        import config as app_config

        config = app_config.load_raw()
        config["working_dir"] = str(work_dir)
        config.setdefault("data_paths", {})["playbook_path"] = str(playbook_path)

        import src.actor.agentR2 as agent_module

        provider_llm = ProviderLLM(providers, "vision")
        agent_module.model_loader = lambda _config: provider_llm
        agent = agent_module.AgentR2(
            config, playbook=text, objective=str(content.get("goal") or record.get("goal") or "")
        )

        real_time = agent_module.time

        class InterruptibleTime:
            def __getattr__(self, name):
                return getattr(real_time, name)

            def sleep(self, seconds):
                end = real_time.monotonic() + max(0.0, float(seconds or 0))
                while True:
                    runtime.checkpoint()
                    remaining = end - real_time.monotonic()
                    if remaining <= 0:
                        return
                    real_time.sleep(min(0.2, remaining))

        agent_module.time = InterruptibleTime()

        original_completion = agent.llm.get_completion

        def gated_completion(*args, **kwargs):
            runtime.checkpoint()
            try:
                result = original_completion(*args, **kwargs)
            except RunAborted:
                raise
            except BaseException as error:
                state["error"] = f"{type(error).__name__}: {error}"
                raise
            usage = getattr(agent.llm, "last_usage", None)
            runtime.add_usage(usage)
            runtime.checkpoint()
            return result

        agent.llm.get_completion = gated_completion

        original_capture = agent.capture_screenshot_local

        def guarded_capture(*args, **kwargs):
            runtime.checkpoint()
            try:
                return original_capture(*args, **kwargs)
            except BaseException as error:
                state["error"] = f"{type(error).__name__}: {error}"
                raise

        agent.capture_screenshot_local = guarded_capture

        original_parse = agent.parse_action_response

        def guarded_parse(response):
            runtime.checkpoint()
            action = original_parse(response)
            if action is not None and getattr(action, "type", "") == "finish":
                state["finished"] = True
            return action

        agent.parse_action_response = guarded_parse

        original_execute = agent.coder.execute_action_code

        def gated_execute(action):
            runtime.checkpoint()
            step = runtime.begin_action(
                action, getattr(agent, "current_image_path", None)
            )
            current_step["step"] = step
            try:
                result = original_execute(action)
            except BaseException as error:
                runtime.mark_step_error(step, error)
                if not isinstance(error, RunAborted):
                    state["error"] = f"{type(error).__name__}: {error}"
                raise
            runtime.mark_executed(step)
            return result

        agent.coder.execute_action_code = gated_execute

        original_outcome = agent.generate_action_outcome

        def guarded_outcome(action, before_image, after_image):
            runtime.checkpoint()
            outcome = None
            try:
                outcome = original_outcome(action, before_image, after_image)
            finally:
                step = current_step.get("step")
                if step is not None:
                    runtime.complete_step(step, outcome or "", after_image)
                    current_step["step"] = None
            return outcome

        agent.generate_action_outcome = guarded_outcome

        try:
            step_limit = record.get("max_steps")
            agent.run(
                run_name=run_id,
                max_steps=int(step_limit) if step_limit is not None else None,
            )
        except RunAborted as error:
            runtime.finish(error.status, error.message)
            return 0 if error.status == "stopped" else 1
        except KeyboardInterrupt:
            runtime.finish("stopped", "Остановлено пользователем")
            return 0
        except BaseException as error:
            traceback.print_exc()
            runtime.finish("failed", f"{type(error).__name__}: {error}")
            return 1
        finally:
            _release_inputs()

        if state["error"]:
            runtime.finish("failed", state["error"])
            return 1
        if store.stop_path(run_id).exists():
            runtime.finish("stopped", "Остановлено пользователем")
            return 0
        steps_count = len(runtime.record.get("steps") or [])
        if state["finished"]:
            runtime.finish("done")
        elif record.get("max_steps") is not None and steps_count >= int(record["max_steps"]):
            runtime.finish("limit")
        else:
            runtime.finish("failed", "Агент завершил прогон без Finish")
        return 0
    except RunAborted as error:
        runtime.finish(error.status, error.message)
        return 0 if error.status == "stopped" else 1
    except (PlaybookError, ProviderError) as error:
        runtime.finish("failed", str(error))
        return 1
    except BaseException as error:
        traceback.print_exc()
        runtime.finish("failed", f"{type(error).__name__}: {error}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
