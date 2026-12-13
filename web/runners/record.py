# Copyright (c) Shadow AI project.
#
# Запись демонстрации в отдельном процессе.
# Аргументы: <session_dir> <stop_flag_path>
# Останавливается либо появлением файла-флага, либо клавишей ESC (штатный хук Listener).

import sys
import threading
import time
from pathlib import Path

import paths as app_paths

WEB_DIR = app_paths.CODE_ROOT / "web"
SHADOW_DIR = app_paths.CODE_ROOT
VENDOR_DIR = SHADOW_DIR / "vendor" / "record-and-run"
sys.path.insert(0, str(VENDOR_DIR))
sys.path.insert(0, str(WEB_DIR))

from src.recorder.input_listener import Listener  # noqa: E402


def main() -> int:
    session_dir = Path(sys.argv[1])
    stop_flag = Path(sys.argv[2])
    session_dir.mkdir(parents=True, exist_ok=True)

    listener = Listener(local_dir=str(session_dir), overwrite=True, monitor=1)
    print(f"recording -> {session_dir}", flush=True)
    print("press ESC or click Stop in the UI", flush=True)

    threading.Thread(target=listener.start, daemon=True).start()

    try:
        while True:
            if stop_flag.exists():
                print("stop request received", flush=True)
                break
            kb = getattr(listener, "kb_listener", None)
            if kb is not None and not getattr(kb, "running", True):
                print("listener stopped (ESC)", flush=True)
                break
            time.sleep(0.2)
    except KeyboardInterrupt:
        print("interrupted", flush=True)
    finally:
        try:
            listener.stop()
            time.sleep(0.4)
        except Exception as e:  # noqa: BLE001
            print(f"stop warning: {e}", flush=True)

    events = session_dir / "events.jsonl"
    count = sum(1 for _ in events.open(encoding="utf-8", errors="replace")) if events.exists() else 0
    print(f"recording stopped, events: {count}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
