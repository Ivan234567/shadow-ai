# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import os
import json
import threading
import time
from pathlib import Path
from datetime import datetime
from PIL import Image
from pynput import keyboard, mouse
import cv2
import numpy as np
from mss import mss


def timestamp_str() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S_%f")

def iso_timestamp() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S.%fZ")

class Listener:
    def __init__(self, local_dir: str,
                 drag_threshold: int = 5, overwrite: bool = False, recording_dir: str = None,
                 monitor: int = 1):
        # Monitor selection (1 = primary, 2 = second, etc. per mss indexing)
        self.monitor = monitor
        # Directories
        self.local_dir = Path(local_dir)
        self.screenshot_dir = self.local_dir / 'screenshots'
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)
        self.output_file = self.local_dir / 'events.jsonl'
        self.local_dir.mkdir(parents=True, exist_ok=True)
        if overwrite:
            for f in self.screenshot_dir.glob('*'):
                f.unlink(missing_ok=True)
            self.output_file.unlink(missing_ok=True)
        # Input buffers
        self.key_buffer = []
        self.special_buffer = []
        self.ctrl_pressed = False
        self.alt_pressed = False
        # Merge state
        self.click_count = 0
        self.last_click_time = None
        self.last_click_coords = None
        self.scroll_dx = 0
        self.scroll_dy = 0
        self.last_scroll_coords = None
        self.drag_start = None
        self.drag_threshold = drag_threshold
        # Screenshot grouping
        self.group_before = None
        self.first_screenshot_timestamp = None
        # Timer & lock
        self.flush_timer = None
        self.lock = threading.RLock()
        # Screen recording
        self.recording_dir = Path(recording_dir) if recording_dir else self.local_dir.parent / 'recording'
        self.recording_dir.mkdir(parents=True, exist_ok=True)
        self.recording_thread = None
        self.recording_active = False
        self.video_writer = None

    def _capture(self, path: Path):
        try:
            with mss() as sct:
                mon = sct.monitors[self.monitor]
                screenshot = sct.grab(mon)
                img = Image.frombytes('RGB', screenshot.size, screenshot.rgb)
                img.save(str(path))
        except Exception:
            pass

    def _start_group(self):
        if not self.group_before:
            fn = timestamp_str()
            if not self.first_screenshot_timestamp:
                self.first_screenshot_timestamp = fn
            p = self.screenshot_dir / f"{fn}_before.png"
            self.group_before = p
            threading.Thread(target=self._capture, args=(p,), daemon=True).start()

    def _ensure_before(self):
        # Guarantee a before-screenshot exists
        if not self.group_before:
            self._start_group()

    def _end_group_and_record(self, action, value):
        # Ensure before screenshot
        self._ensure_before()
        fn = timestamp_str()
        after = self.screenshot_dir / f"{fn}_after.png"
        threading.Thread(target=self._capture, args=(after,), daemon=True).start()
        evt = {
            'action': action,
            'value': value,
            'timestamp': iso_timestamp(),
            'before_screenshot_path': str(self.group_before),
            'after_screenshot_path': str(after)
        }

        with self.output_file.open('a', encoding='utf-8') as f:
            f.write(json.dumps(evt, ensure_ascii=False) + '\n')
        # Reset group
        self.group_before = None

    def _schedule_group_flush(self):
        if self.flush_timer:
            self.flush_timer.cancel()
        t = threading.Timer(1.0, self._flush_group)
        t.daemon = True
        t.start()
        self.flush_timer = t

    def _flush_group(self):
        with self.lock:
            # clicks
            if self.click_count:
                action = {1: 'left click', 2: 'double left click'}.get(
                    self.click_count, 'triple left click')
                coords = self.last_click_coords or (0, 0)
                self._end_group_and_record(action, coords)
                self.click_count = 0
                self.last_click_time = None
            # scrolls
            if self.scroll_dx or self.scroll_dy:
                coords = self.last_scroll_coords or (0, 0)
                val = {'x': coords[0], 'y': coords[1], 'dx': self.scroll_dx, 'dy': self.scroll_dy}
                self._end_group_and_record('scroll', val)
                self.scroll_dx = self.scroll_dy = 0
                self.last_scroll_coords = None
            self.flush_timer = None

    def _flush_text(self):
        if self.key_buffer:
            self._start_group()
            self._end_group_and_record('key', ''.join(self.key_buffer))
            self.key_buffer.clear()
        if self.special_buffer:
            self._start_group()
            self._end_group_and_record('specialkey', '+'.join(self.special_buffer))
            self.special_buffer.clear()

    def _on_key_press(self, key):
        with self.lock:
            if key in (keyboard.Key.ctrl_l, keyboard.Key.ctrl_r):
                self.ctrl_pressed = True
                return
            if key in (keyboard.Key.alt_l, keyboard.Key.alt_r, keyboard.Key.alt_gr):
                self.alt_pressed = True
                return
            if self.ctrl_pressed or self.alt_pressed:
                raw = getattr(key, 'char', None)
                if self.ctrl_pressed and raw and len(raw) == 1 and ord(raw) < 32:
                    id_ = chr(ord(raw) + 96)
                else:
                    id_ = raw or (getattr(key, 'name', None) if hasattr(key, 'name') else str(key))
                # Build modifier prefix (supports ctrl+alt combos)
                parts = []
                if self.ctrl_pressed:
                    parts.append("ctrl")
                if self.alt_pressed:
                    parts.append("alt")
                parts.append(id_)
                self.special_buffer.append("+".join(parts))
                self.ctrl_pressed = False
                self.alt_pressed = False
                self._flush_text()
                return
            # space merges in buffer
            if key == keyboard.Key.space:
                self.key_buffer.append(' ')
                return
            if key == keyboard.Key.backspace:
                if self.key_buffer:
                    self.key_buffer.pop()
                else:
                    self.special_buffer.append('backspace')
                    self._flush_text()
                return
            ch = getattr(key, 'char', None)
            if ch:
                self.key_buffer.append(ch)
                return
            if getattr(key, 'name', None) == 'esc':
                self.stop()
                return
            self.special_buffer.append(getattr(key, 'name', str(key)))
            self._flush_text()

    def _on_key_release(self, key):
        if key in (keyboard.Key.ctrl_l, keyboard.Key.ctrl_r):
            self.ctrl_pressed = False
        if key in (keyboard.Key.alt_l, keyboard.Key.alt_r, keyboard.Key.alt_gr):
            self.alt_pressed = False

    def _on_click(self, x, y, button, pressed):
        with self.lock:
            self._flush_text()
            self._start_group()
            if button == mouse.Button.left and pressed:
                self.drag_start = (x, y)
            elif button == mouse.Button.left and not pressed:
                if self.drag_start:
                    dx = x - self.drag_start[0]
                    dy = y - self.drag_start[1]
                    if dx*dx + dy*dy >= self.drag_threshold**2:
                        self._end_group_and_record('drag', [self.drag_start, (x, y)])
                        self.drag_start = None
                        return
                    self.drag_start = None
                now = datetime.now()
                if self.last_click_time and (now - self.last_click_time).total_seconds() < 1:
                    self.click_count += 1
                else:
                    self.click_count = 1
                self.last_click_time = now
                self.last_click_coords = (x, y)
                self._schedule_group_flush()
            elif button == mouse.Button.right and not pressed:
                self._end_group_and_record('right click', (x, y))

    def _on_scroll(self, x, y, dx, dy):
        with self.lock:
            self._flush_text()
            self._start_group()
            self.scroll_dx += dx
            self.scroll_dy += dy
            self.last_scroll_coords = (x, y)
            self._schedule_group_flush()

    def _record_screen(self, output_path: Path, fps: int = 10):
        """Records screen in a separate thread."""
        fourcc = cv2.VideoWriter_fourcc(*'mp4v')
        with mss() as sct:
            # Get screen dimensions from selected monitor
            monitor = sct.monitors[self.monitor]
            width = monitor['width']
            height = monitor['height']

            self.video_writer = cv2.VideoWriter(
                str(output_path),
                fourcc,
                fps,
                (width, height)
            )

            frame_duration = 1.0 / fps
            while self.recording_active:
                start_time = time.time()

                # Capture screen
                screenshot = sct.grab(monitor)
                frame = np.array(screenshot)
                # Convert BGRA to BGR
                frame = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)

                self.video_writer.write(frame)

                # Maintain target FPS
                elapsed = time.time() - start_time
                sleep_time = max(0, frame_duration - elapsed)
                if sleep_time > 0:
                    time.sleep(sleep_time)

            self.video_writer.release()
            self.video_writer = None

    def start_recording(self):
        """Start screen recording."""
        if self.recording_active:
            return

        # Wait for first screenshot timestamp
        while not self.first_screenshot_timestamp:
            time.sleep(0.01)

        video_filename = f"user_recording_{self.first_screenshot_timestamp}.mp4"
        video_path = self.recording_dir / video_filename

        self.recording_active = True
        self.recording_thread = threading.Thread(
            target=self._record_screen,
            args=(video_path,),
            daemon=True
        )
        self.recording_thread.start()

    def stop_recording(self):
        """Stop screen recording."""
        if not self.recording_active:
            return

        self.recording_active = False
        if self.recording_thread:
            self.recording_thread.join(timeout=5)
            self.recording_thread = None

    def start(self):
        self.kb_listener = keyboard.Listener(
            on_press=self._on_key_press,
            on_release=self._on_key_release
        )
        self.ms_listener = mouse.Listener(
            on_click=self._on_click,
            on_scroll=self._on_scroll
        )
        self.kb_listener.start()
        self.ms_listener.start()

        # Start screen recording (always enabled)
        threading.Thread(target=self.start_recording, daemon=True).start()

        self.kb_listener.join()
        self.ms_listener.join()

    def stop(self):
        # Stop screen recording first
        self.stop_recording()

        # flush any pending groups
        self._flush_text()
        self._flush_group()
        if self.flush_timer:
            self.flush_timer.cancel()
        if self.kb_listener:
            self.kb_listener.stop()
        if self.ms_listener:
            self.ms_listener.stop()

if __name__ == '__main__':
    overwrite = input("This will clear previous data. Do you want to continue? (y/n): ").strip().lower() == 'y'
    project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
    listener = Listener(
        local_dir=os.path.join(project_root, 'data'),
        recording_dir=os.path.join(project_root, 'recording'),
        overwrite=overwrite
    )
    print("Starting input listener with screen recording enabled...")
    print("Press ESC to stop recording.")
    listener.start()
