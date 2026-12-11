# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import os
import sys
import time
import subprocess
import threading
from pathlib import Path
from datetime import datetime
import cv2
import numpy as np
from mss import mss


def timestamp_str() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S_%f")


class AutoScreenRecorder:
    def __init__(self, recording_dir: str = None):
        """Initialize the automatic screen recorder.

        Args:
            recording_dir: Directory to save recordings. Defaults to ../recording
        """
        self.recording_dir = Path(recording_dir) if recording_dir else Path(__file__).parent.parent / 'recording'
        self.recording_dir.mkdir(parents=True, exist_ok=True)

        self.recording_thread = None
        self.recording_active = False
        self.video_writer = None
        self.process = None

    def _record_screen(self, output_path: Path, fps: int = 10):
        """Records screen in a separate thread."""
        print(f"Starting screen recording: {output_path}")
        fourcc = cv2.VideoWriter_fourcc(*'mp4v')

        with mss() as sct:
            # Get screen dimensions from first capture
            monitor = sct.monitors[1]  # Primary monitor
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
            print("Screen recording stopped.")

    def start_recording(self, video_path: Path):
        """Start screen recording."""
        if self.recording_active:
            print("Recording is already active.")
            return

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

    def run_with_recording(self, script_path: str):
        """Run a script and record the screen while it's running.

        Args:
            script_path: Path to the Python script to run
        """
        video_filename = f"agent_recording_{timestamp_str()}.mp4"
        video_path = self.recording_dir / video_filename

        try:
            # Start screen recording
            self.start_recording(video_path)

            # Wait a moment for recording to initialize
            time.sleep(0.5)

            # Run the target script
            print(f"Starting {script_path}...")
            self.process = subprocess.Popen(
                [sys.executable, script_path],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1
            )

            # Monitor the process output in real-time
            def print_output(pipe, prefix):
                for line in pipe:
                    print(f"{prefix}: {line}", end='')

            # Create threads to print stdout and stderr
            stdout_thread = threading.Thread(target=print_output, args=(self.process.stdout, "OUT"), daemon=True)
            stderr_thread = threading.Thread(target=print_output, args=(self.process.stderr, "ERR"), daemon=True)
            stdout_thread.start()
            stderr_thread.start()

            # Wait for process to complete
            return_code = self.process.wait()

            print(f"\n{script_path} terminated with return code: {return_code}")

        except KeyboardInterrupt:
            print("\nUser interrupted the script.")
            if self.process:
                self.process.terminate()
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
        except Exception as e:
            print(f"Error running script: {e}")
        finally:
            # Stop recording
            self.stop_recording()
            print(f"Recording saved to: {video_path}")


if __name__ == '__main__':
    # Path to get_code.py
    get_code_script = Path(__file__).parent / 'get_code.py'

    if not get_code_script.exists():
        print(f"Error: {get_code_script} not found!")
        sys.exit(1)

    # Create recorder
    project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
    recorder = AutoScreenRecorder(
        recording_dir=os.path.join(project_root, 'recording')
    )

    print("="*60)
    print("Automatic Screen Recorder for get_code.py")
    print("="*60)
    print(f"Target script: {get_code_script}")
    print(f"Recording directory: {recorder.recording_dir}")
    print("\nThis will automatically record the screen while get_code.py runs.")
    print("Press Ctrl+C to stop.\n")

    # Run get_code.py with automatic recording
    recorder.run_with_recording(str(get_code_script))
