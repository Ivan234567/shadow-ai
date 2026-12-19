# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""
AgentR2: Context-Aware UI Automation Agent

An autonomous computer use agent that executes tasks using:
- Playbook as contextual guidance
- LLM-driven decision making
- Memory-augmented reasoning
- GPT-based visual grounding (coordinate prediction)
- Structured action framework
"""

import sys
import os
import time
import yaml
import json
import numpy as np
from datetime import datetime
from typing import List, Dict, Optional, Any
from mss import mss
from PIL import Image

# Add project root to path to enable imports from any location
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from src.llm.utils import model_loader
from src.actor.base_action import BaseAction, COMMON_EXECUTABLE_ACTIONS
from src.actor.grounder import GPTGrounder


class LoggingPrinter:
    """Dual-output logger that writes to both console and file"""

    def __init__(self, log_file_path: str):
        self.terminal = sys.stdout
        self.log_file = open(log_file_path, 'a', encoding='utf-8', errors='replace')
        self.log_file.write(f"\n{'='*60}\n")
        self.log_file.write(f"AgentR2 Session Started: {datetime.now()}\n")
        self.log_file.write(f"{'='*60}\n\n")

    def write(self, message: str):
        self.terminal.write(message)
        self.log_file.write(message)
        self.log_file.flush()

    def flush(self):
        self.terminal.flush()
        self.log_file.flush()

    def close(self):
        self.log_file.write(f"\n{'='*60}\n")
        self.log_file.write(f"Session Ended: {datetime.now()}\n")
        self.log_file.write(f"{'='*60}\n")
        self.log_file.close()


class AgentMemory:
    """Memory system with automatic compaction for tracking past actions.

    Keeps the last 20 actions in full detail. When actions exceed 30,
    the oldest 10 are compressed into a short LLM-generated summary
    that references the playbook steps. This repeats every time the
    buffer grows past 30 again.
    """

    COMPACT_THRESHOLD = 30   # compact when we hit this many detailed actions
    KEEP_RECENT = 20         # keep this many detailed actions after compaction
    BATCH_SIZE = 10          # compress this many at a time

    def __init__(self, llm=None, playbook: str = ""):
        self.actions: List[Dict[str, Any]] = []
        self.compressed_summaries: List[str] = []
        self.llm = llm
        self.playbook = playbook
        self.total_steps = 0

    def add_action(self, action: BaseAction, outcome: str):
        """Store an action with its outcome, compact if threshold reached."""
        self.total_steps += 1
        entry = {
            "step": self.total_steps,
            "action_type": action.type,
            "action": str(action),
            "outcome": outcome,
            "arguments": action.arguments
        }
        self.actions.append(entry)

        if len(self.actions) >= self.COMPACT_THRESHOLD:
            self._compact()

    def _compact(self):
        """Compress the oldest BATCH_SIZE actions into a summary."""
        to_compress = self.actions[:self.BATCH_SIZE]
        self.actions = self.actions[self.BATCH_SIZE:]

        if not to_compress:
            return

        # Build text of actions to compress
        lines = []
        for entry in to_compress:
            lines.append(f"Step {entry['step']}: {entry['action']}")
            lines.append(f"  Outcome: {entry['outcome']}")
        actions_text = "\n".join(lines)

        step_range = f"Steps {to_compress[0]['step']}-{to_compress[-1]['step']}"

        # Use LLM to compress if available
        if self.llm:
            try:
                prompt = f"""Summarize these agent actions into a short passage (3-5 sentences).
The playbook below can be used as reference to describe which steps were being executed.
Focus on: what was accomplished, key information discovered, and current state after these actions.

**Playbook (for reference):**
{self.playbook}

**Actions to summarize:**
{actions_text}

Summary:"""
                message = self.llm.create_text_message(prompt)
                summary = self.llm.get_completion([message], timeout=30).strip()
                self.compressed_summaries.append(f"[{step_range}] {summary}")
                print(f"-> Memory compacted: {step_range} compressed into summary")
                return
            except Exception as e:
                print(f"-> Warning: LLM compaction failed ({e}), using fallback")

        # Fallback: simple text summary without LLM
        summary_lines = [f"[{step_range}] Executed {len(to_compress)} actions:"]
        for entry in to_compress:
            summary_lines.append(f"  - Step {entry['step']}: {entry['action_type']} -> {entry['outcome'][:80]}")
        self.compressed_summaries.append("\n".join(summary_lines))
        print(f"-> Memory compacted: {step_range} compressed (fallback)")

    def update_playbook(self, playbook: str):
        """Update the playbook reference (called when playbook is updated during execution)."""
        self.playbook = playbook

    def get_memory_context(self) -> str:
        """Format full memory context: compressed summaries + all detailed actions."""
        if not self.compressed_summaries and not self.actions:
            return "No previous actions in this session."

        context_lines = []

        # Compressed history
        if self.compressed_summaries:
            context_lines.append("Action History (summarized):")
            for summary in self.compressed_summaries:
                context_lines.append(summary)
            context_lines.append("")

        # All remaining actions in full detail
        if self.actions:
            context_lines.append("Recent Actions (detailed):")
            for entry in self.actions:
                context_lines.append(f"Step {entry['step']}: {entry['action']}")
                context_lines.append(f"  Outcome: {entry['outcome']}")

        return "\n".join(context_lines)


class Coder:
    """Translates actions into executable PyAutoGUI code"""

    def __init__(self, code_path: str):
        self.code_path = code_path

    def execute_action_code(self, action: BaseAction) -> str:
        """Generate and execute PyAutoGUI code for an action"""
        code = action.get_gui_code()

        # Write code to file for logging
        with open(self.code_path, "w", encoding='utf-8') as f:
            f.write(code)

        print(f"Generated code for {action.type}:")
        print(code)
        print("Executing action locally...")

        try:
            # Execute the code directly
            exec(code)
            print("[OK] Action executed successfully")
        except Exception as e:
            print(f"[ERROR] Failed to execute action: {e}")
            raise

        return code


class AgentR2:
    """Main orchestrator for context-aware UI automation"""

    def __init__(self, config: Dict, playbook: str, objective: str):
        """
        Initialize AgentR2

        Args:
            config: Configuration dictionary with LLM settings and paths
            playbook: Natural language guidance (paragraph describing how to accomplish tasks)
            objective: The user's goal/task to accomplish
        """
        self.config = config
        self.previous_playbook = playbook  # Previous version before last update
        self.current_playbook = playbook   # Working playbook - gets updated during execution
        self.objective = objective

        # Initialize LLM
        self.llm = model_loader(config)

        # Initialize memory (compacts oldest 10 into summary when reaching 30 actions, keeps 20 detailed)
        self.memory = AgentMemory(llm=self.llm, playbook=playbook)

        # Get working directory from config or use default
        working_base = config.get("working_dir", os.path.join(project_root, "working_dir"))

        # Image paths
        image_dir = os.path.join(working_base, "image")
        self.current_image_path = os.path.join(image_dir, "current_screenshot.png")
        self.marked_current_image_path = os.path.join(image_dir, "current_screenshot_marked.png")
        self.incoming_image_path = os.path.join(image_dir, "screenshot.png")
        self.last_image_path = os.path.join(image_dir, "last_screenshot.png")
        self.before_action_image_path = None  # Stores image path before action execution

        # Code execution path
        code_dir = os.path.join(working_base, "code")
        self.code_path = os.path.join(code_dir, "script.py")

        # Ensure directories exist
        os.makedirs(image_dir, exist_ok=True)
        os.makedirs(code_dir, exist_ok=True)

        # Initialize coder
        self.coder = Coder(self.code_path)

        # Initialize GPT Grounder (after paths and directories are set)
        self.grounder = GPTGrounder(self.llm, self.marked_current_image_path)

        # Execution state
        self.last_check_time = None
        self.trajectory_idx = None
        self.logger = None
        self.run_name = None

        # Use playbook directory for saving trajectories and logs
        data_paths = config.get("data_paths", {})
        playbook_path = data_paths.get("playbook_path", "")
        if playbook_path and os.path.isfile(playbook_path):
            self.save_trajectory_dir = os.path.dirname(playbook_path)
        else:
            # Fallback to data/demo if playbook_path not set
            self.save_trajectory_dir = os.path.join(project_root, "data", "demo")

        if not os.path.exists(self.save_trajectory_dir):
            os.makedirs(self.save_trajectory_dir)

    def setup_logging(self, run_name: str):
        """Setup logging system for the run"""
        self.run_name = run_name
        log_dir = os.path.join(self.save_trajectory_dir, run_name)
        os.makedirs(log_dir, exist_ok=True)

        log_file = os.path.join(log_dir, "agent_log.txt")
        self.logger = LoggingPrinter(log_file)
        sys.stdout = self.logger

        print(f"AgentR2 initialized for run: {run_name}")
        print(f"Objective: {self.objective}")
        print(f"Initial playbook: {len(self.current_playbook)} characters")
        print(f"Playbook will be updated dynamically during execution")
        print()

    def cleanup_working_dirs(self):
        """Clean working_dir/code and working_dir/image directories before run"""
        import shutil

        working_dirs = [
            os.path.dirname(self.code_path),  # working_dir/code
            os.path.dirname(self.current_image_path)  # working_dir/image
        ]

        for working_dir in working_dirs:
            if os.path.exists(working_dir):
                # Remove all files in the directory
                for item in os.listdir(working_dir):
                    item_path = os.path.join(working_dir, item)
                    try:
                        if os.path.isfile(item_path):
                            os.remove(item_path)
                        elif os.path.isdir(item_path):
                            shutil.rmtree(item_path)
                    except Exception as e:
                        print(f"Warning: Could not remove {item_path}: {e}")

        print("[OK] Cleaned working directories (code and image)")

    def update_playbook_with_context(self, last_action: Optional[BaseAction] = None) -> bool:
        """
        Update the current playbook with learned information from recent actions.

        This method analyzes recent actions, current screen state, and memory to fill
        in placeholders or add specific details to the playbook, making it more concrete
        and specific to the current task execution.

        Args:
            last_action: The most recently executed action

        Returns:
            bool: True if playbook was updated, False otherwise
        """
        # Get recent context
        memory_context = self.memory.get_memory_context()

        # Build update prompt
        update_prompt = f"""Update the playbook based on execution learnings.

**Objective**: {self.objective}

**Current Playbook**:
{self.current_playbook}

**Recent Actions**:
{memory_context}

**Task**: Analyze recent actions and current screenshot to identify specific information to record in the playbook.

Look for:
1. Placeholders ({{{{filename}}}}, {{{{path}}}}) that can be filled with concrete values
2. Vague instructions that can be clarified based on observations
3. New relevant information (UI element locations, file names, paths visible on screen)

**Rules**:
- Only update information DIRECTLY relevant to the objective
- Preserve playbook structure and flow
- Don't add unnecessary details

**Output**:

If updates needed:
<analysis>
- What was learned?
- Which placeholders can be filled?
- Is this relevant?
</analysis>
<playbook>
[Updated playbook]
</playbook>

If no updates: #NO UPDATE PLAYBOOK#
"""

        try:
            print("\n-> Analyzing if playbook should be updated...")

            # Get LLM response with current screenshot
            message = self.llm.create_text_image_message(
                update_prompt,
                [self.current_image_path]
            )
            response = self.llm.get_completion([message])

            # Check if no update needed
            if "#NO UPDATE PLAYBOOK#" in response:
                print("-> No playbook updates needed")
                return False

            # Extract analysis
            if "<analysis>" in response and "</analysis>" in response:
                analysis_start = response.find("<analysis>") + 10
                analysis_end = response.find("</analysis>")
                analysis = response[analysis_start:analysis_end].strip()
                print(f"-> Update analysis:\n{analysis}")

            # Extract updated playbook
            if "<playbook>" in response and "</playbook>" in response:
                playbook_start = response.find("<playbook>") + 10
                playbook_end = response.find("</playbook>")
                updated_playbook = response[playbook_start:playbook_end].strip()

                print("-> [OK] Playbook updated with new information")

                # Save current as previous before updating
                self.previous_playbook = self.current_playbook
                self.current_playbook = updated_playbook

                # Log the update
                if self.run_name:
                    update_log_path = os.path.join(
                        self.save_trajectory_dir,
                        self.run_name,
                        "playbook_updates.log"
                    )
                    with open(update_log_path, 'a') as f:
                        f.write(f"\n{'='*60}\n")
                        f.write(f"Update at step: {len(self.memory.actions)}\n")
                        f.write(f"Analysis: {analysis if 'analysis' in locals() else 'N/A'}\n")
                        f.write(f"\nPrevious Playbook:\n{self.previous_playbook}\n")
                        f.write(f"\n--- CHANGES ---\n")
                        f.write(f"\nUpdated Playbook:\n{updated_playbook}\n")

                return True
            else:
                print("-> Could not extract updated playbook from response")
                return False

        except Exception as e:
            print(f"-> Warning: Failed to update playbook: {e}")
            return False

    def get_next_action_prompt(self) -> str:
        """Generate prompt for LLM to propose next action"""

        memory_context = self.memory.get_memory_context()

        prompt = f"""You are an expert computer use agent accomplishing this objective:

**Objective**: {self.objective}

**Playbook**: {self.current_playbook}

**Recent Actions**: {memory_context}

Based on the screenshot, objective, playbook, and past actions, determine the next action.

**Important**: Prefer keyboard actions (HotKeyAction, PressKeyAction, TypeAction) over mouse clicks whenever possible, because keyboard execution is more reliable than mouse coordinate prediction. For example, use HotKeyAction ctrl+t to open a new tab instead of clicking the + button, ctrl+l to focus the address bar instead of clicking it, Enter to confirm instead of clicking OK, Tab to move between fields, etc.

**Available Actions**:
SingleClickAction, DoubleClickAction, RightClickAction, DragAction, ScrollAction, TypeAction, PressKeyAction, HotKeyAction, WaitAction, FinishAction

**For clicks/drags**: Describe WHAT and WHERE to click (no coordinates - grounding model finds them using your description).

**JSON Output**:
{{
  "thought": "Why this action (reference playbook step if applicable)",
  "action_type": "ActionClassName",
  "parameters": {{"thought": "Description for grounding", "param": "value"}}
}}

**Examples**:

SingleClickAction - left click on an element:
{{"thought": "Need to click the Save button to confirm changes.", "action_type": "SingleClickAction", "parameters": {{"thought": "Click the Save button in the top-right corner"}}}}

DoubleClickAction - double click to open a file or select a word:
{{"thought": "Open the document by double-clicking it.", "action_type": "DoubleClickAction", "parameters": {{"thought": "Double-click the report.pdf file icon"}}}}

RightClickAction - right click to open context menu:
{{"thought": "Need to open context menu to see more options.", "action_type": "RightClickAction", "parameters": {{"thought": "Right-click the selected file in the file list"}}}}

DragAction - drag an element from one location to another:
{{"thought": "Move the file into the target folder.", "action_type": "DragAction", "parameters": {{"thought": "Drag file to folder", "thought_for_start_coordinate": "The file icon in the center of the window", "thought_for_end_coordinate": "The Documents folder in the left sidebar"}}}}

ScrollAction - scroll up/down/left/right:
{{"thought": "Need to see more content below.", "action_type": "ScrollAction", "parameters": {{"direction": "down", "dy": 300}}}}

TypeAction - type text into a field:
{{"thought": "Enter the search query.", "action_type": "TypeAction", "parameters": {{"text": "quarterly report 2026", "end_with_enter": false}}}}

PressKeyAction - press a single key one or more times:
{{"thought": "Press Enter to confirm the dialog.", "action_type": "PressKeyAction", "parameters": {{"key": "enter"}}}}

HotKeyAction - press a keyboard shortcut (preferred over clicks when possible):
{{"thought": "Use keyboard shortcut to open a new tab.", "action_type": "HotKeyAction", "parameters": {{"keys": ["ctrl", "t"]}}}}

WaitAction - wait for a page or element to load:
{{"thought": "Wait for the page to finish loading.", "action_type": "WaitAction", "parameters": {{"duration": 2.0}}}}

FinishAction - task is complete:
{{"thought": "All steps completed successfully.", "action_type": "FinishAction", "parameters": {{}}}}

Provide JSON response:"""

        return prompt

    def parse_action_response(self, response: str) -> Optional[BaseAction]:
        """Parse LLM response and create action object with grounding validation"""
        try:
            # Extract JSON from response (handle markdown code blocks)
            if "```json" in response:
                start = response.find("```json") + 7
                end = response.find("```", start)
                json_str = response[start:end].strip()
            elif "```" in response:
                start = response.find("```") + 3
                end = response.find("```", start)
                json_str = response[start:end].strip()
            else:
                json_str = response.strip()

            action_data = json.loads(json_str)

            action_type = action_data["action_type"]
            parameters = action_data.get("parameters", {})

            print(f"\nLLM Reasoning: {action_data.get('thought', 'No thought provided')}")
            print(f"Proposed Action: {action_type}")
            print(f"Parameters: {parameters}")

            # Create preliminary action object
            action = BaseAction.from_action(action_type, **parameters)

            # If action requires grounding, use GPT coordinate prediction
            if hasattr(action, 'require_grounding') and action.require_grounding:
                print(f"\n-> Action requires grounding, using GPT coordinate prediction...")

                if action.type in ["click", "double_click", "right_click", "triple_click"]:
                    # Get description from action's thought parameter
                    description = action.thought.value if hasattr(action, 'thought') else str(action)
                    print(f"-> Grounding description: {description}")

                    # Get coordinates from GPT Grounder
                    x, y = self.grounder.predict_coordinates(
                        image_path=self.current_image_path,
                        description=description,
                        max_iterations=2
                    )

                    print(f"-> Grounded to coordinates: ({x}, {y})")

                    # Update action with grounded coordinates
                    parameters['coordinate'] = [x, y]
                    action = BaseAction.from_action(action_type, **parameters)

                elif action.type == "drag":
                    # Drag requires two points
                    start_desc = action.thought_for_start_coordinate.value if hasattr(action, 'thought_for_start_coordinate') else "start point"
                    end_desc = action.thought_for_end_coordinate.value if hasattr(action, 'thought_for_end_coordinate') else "end point"

                    print(f"-> Grounding start: {start_desc}")
                    x1, y1 = self.grounder.predict_coordinates(
                        image_path=self.current_image_path,
                        description=start_desc,
                        max_iterations=2
                    )

                    print(f"-> Grounding end: {end_desc}")
                    x2, y2 = self.grounder.predict_coordinates(
                        image_path=self.current_image_path,
                        description=end_desc,
                        max_iterations=2
                    )

                    print(f"-> Grounded drag: ({x1}, {y1}) -> ({x2}, {y2})")

                    # Update action with both coordinates
                    parameters['start_coordinate'] = [x1, y1]
                    parameters['end_coordinate'] = [x2, y2]
                    action = BaseAction.from_action(action_type, **parameters)

            return action

        except Exception as e:
            print(f"Error parsing action response: {e}")
            print(f"Response was: {response}")
            import traceback
            traceback.print_exc()
            return None

    def generate_action_outcome(self, action: BaseAction, before_image: str, after_image: str) -> str:
        """
        Generate a rich outcome description by comparing before and after screenshots.

        Args:
            action: The action that was executed
            before_image: Path to screenshot before action
            after_image: Path to screenshot after action

        Returns:
            str: Description of what changed after the action
        """
        try:
            # Check if both images exist
            if not os.path.exists(before_image) or not os.path.exists(after_image):
                return "Action executed (screenshots not available for comparison)"

            outcome_prompt = f"""Compare before and after screenshots for this action:

**Action**: {action}

Describe:
1. What changed on screen?
2. Success or failure indicators?
3. Important visible info (filenames, paths, messages)?

Keep it concise (1-2 sentences).

Examples:
- "Clicked download button. File 'report.pdf' downloading in bottom bar."
- "Typed in search field. Now shows 'machine learning papers'."
- "Scrolled down. Now showing items 11-20."
- "Clicked folder icon. Opened 'Documents' folder with 15 files."

Outcome:"""

            # Create message with both screenshots
            print("-> Generating outcome with GPT...")
            message = self.llm.create_text_image_message(
                outcome_prompt,
                [before_image, after_image]
            )

            outcome = self.llm.get_completion([message], timeout=30)
            print("-> Outcome generated")
            return outcome.strip()

        except Exception as e:
            print(f"[WARN] Failed to generate outcome description: {e}")
            import traceback
            traceback.print_exc()
            return "Action executed"

    def execute_action(self, action: BaseAction) -> str:
        """
        Execute an action. Stores before-action image path as class variable.

        Returns:
            str: The generated code
        """
        # Grounding is now handled in parse_action_response before this method
        # The action object already has coordinates if needed

        # Generate and execute code
        code = self.coder.execute_action_code(action)

        # Return only code - outcome will be generated after new screenshot arrives
        return code

    def status_check(self, timeout: int = 60, action=None) -> bool:
        """Check if new screenshot is available and analyze outcome if action provided

        Args:
            timeout: Seconds to wait before timing out (default: 1200 = 20 minutes)
            action: Optional action that was just executed (for outcome analysis)
        """
        current_time = time.time()
        if self.last_check_time is None:
            self.last_check_time = current_time

        image_dir = os.path.dirname(self.incoming_image_path)
        done_file = os.path.basename(self.incoming_image_path) + ".done"

        # Check if done file exists
        try:
            if done_file in os.listdir(image_dir):
                self.update_screenshot()
                self.last_check_time = current_time
                os.remove(os.path.join(image_dir, done_file))
                print("[OK] Screenshot received and updated")

                # If action provided, analyze outcome immediately using stored before_action_image_path
                if action is not None and os.path.exists(self.marked_current_image_path):
                    print("-> Analyzing action outcome...")
                    outcome = self.generate_action_outcome(action, self.marked_current_image_path, self.current_image_path)
                    print(f"-> Outcome: {outcome}")

                    # Record in memory
                    self.memory.add_action(
                        action=action,
                        outcome=outcome
                    )

                time.sleep(1)
                return True
        except (FileNotFoundError, OSError) as e:
            print(f"Warning: Error checking for screenshot: {e}")

        # Timeout after specified duration
        if current_time - self.last_check_time > timeout:
            if timeout < 60:  # Short timeout (post-action wait)
                print(f"[WARN] No new screenshot after {timeout}s - reusing current screenshot")
            else:
                print(f"[WARN] Warning: No screenshot for {timeout}s, proceeding anyway")
            self.last_check_time = current_time
            return True

        return False

    def capture_screenshot_local(self):
        """Capture screenshot locally on Windows and save to incoming path"""
        try:
            with mss() as sct:
                # Capture primary monitor
                monitor = sct.monitors[1]
                screenshot = sct.grab(monitor)

                # Convert to PIL Image
                img = Image.frombytes('RGB', screenshot.size, screenshot.rgb)

                # Save to incoming path
                img.save(self.incoming_image_path)
                print(f"[OK] Screenshot captured: {screenshot.size[0]}x{screenshot.size[1]}")
                return True
        except Exception as e:
            print(f"[ERROR] Failed to capture screenshot: {e}")
            return False

    def update_screenshot(self):
        """Update screenshot tracking"""
        incoming_image = None

        try:
            with open(self.incoming_image_path, "rb") as f:
                incoming_image = f.read()

            # Initialize if first time
            if not os.path.exists(self.current_image_path):
                with open(self.last_image_path, "wb") as f:
                    f.write(incoming_image)
                with open(self.current_image_path, "wb") as f:
                    f.write(incoming_image)
            else:
                # Save current as last, incoming as current
                with open(self.current_image_path, "rb") as f:
                    cur_image = f.read()
                with open(self.last_image_path, "wb") as f:
                    f.write(cur_image)
                with open(self.current_image_path, "wb") as f:
                    f.write(incoming_image)
        except IOError as e:
            print(f"Warning: Failed to update screenshot: {e}")
            return

        # Save to trajectory (separate try-except to ensure this always runs)
        if incoming_image is not None:
            try:
                trajectory_dir = os.path.join(self.save_trajectory_dir, self.run_name, "trajectory")
                os.makedirs(trajectory_dir, exist_ok=True)

                if self.trajectory_idx is None:
                    existing = [f for f in os.listdir(trajectory_dir) if f.endswith('.png')]
                    if existing:
                        # Safely parse indices, skip malformed filenames
                        indices = []
                        for f in existing:
                            try:
                                idx = int(f.split('_')[1].split('.')[0])
                                indices.append(idx)
                            except (IndexError, ValueError):
                                continue  # Skip malformed filenames
                        self.trajectory_idx = max(indices) + 1 if indices else 0
                    else:
                        self.trajectory_idx = 0

                trajectory_path = os.path.join(trajectory_dir, f"screenshot_{self.trajectory_idx}.png")
                with open(trajectory_path, "wb") as f:
                    f.write(incoming_image)

                self.trajectory_idx += 1
            except (IOError, OSError) as e:
                print(f"Warning: Failed to save trajectory screenshot: {e}")

    def run(self, run_name: str = "default_run", max_steps: int | None = None):
        """
        Main execution loop

        Args:
            run_name: Name for this run (for logging/trajectory)
            max_steps: Optional maximum number of actions; None means run until Finish.
        """
        self.setup_logging(run_name)
        # Skip working directory cleanup for Windows-only execution
        # self.cleanup_working_dirs()

        print("="*60)
        print("Starting AgentR2 Execution")
        print("="*60)
        print()

        step_count = 0

        # Capture initial screenshot immediately (Windows local)
        print("Capturing initial screenshot...")
        if not self.capture_screenshot_local():
            print("[ERROR] Failed to capture initial screenshot")
            return
        self.update_screenshot()

        try:
            while max_steps is None or step_count < max_steps:
                print(f"\n{'='*60}")
                print(f"Step {step_count + 1}")
                print(f"{'='*60}\n")

                # Capture screenshot BEFORE action
                print("-> Capturing before-action screenshot...")
                self.capture_screenshot_local()
                self.update_screenshot()

                # Get next action from LLM
                prompt = self.get_next_action_prompt()

                print("Requesting next action from LLM...")
                # Create message with text and image
                message = self.llm.create_text_image_message(
                    f"Current Screen:\n\n{prompt}",
                    [self.current_image_path]
                )
                response = self.llm.get_completion([message])

                # Parse action
                action = self.parse_action_response(response)

                if action is None:
                    print("[WARN] Failed to parse action, skipping...")
                    continue

                # Check for terminal actions
                if action.type == "finish":
                    print("\n[OK] Objective completed successfully!")
                    print(f"Total steps taken: {step_count + 1}")
                    break

                # Execute action
                print(f"\nExecuting action: {action.type}")
                self.execute_action(action)

                step_count += 1

                # Wait 1 second for action to complete
                print("-> Waiting 1s for action to execute...")
                time.sleep(1)

                # Capture screenshot AFTER action
                print("-> Capturing after-action screenshot...")
                self.capture_screenshot_local()
                self.update_screenshot()

                # Analyze outcome by comparing before/after screenshots
                outcome = "Action executed"
                if hasattr(self, 'last_image_path') and os.path.exists(self.last_image_path):
                    outcome = self.generate_action_outcome(action, self.last_image_path, self.current_image_path)
                    if outcome:
                        print(f"Outcome: {outcome}")

                # Store in memory so future LLM prompts see action history
                self.memory.add_action(action=action, outcome=outcome)

                print(f"\n[OK] Step {step_count} completed")

                # Update playbook with learned context
                # This intelligently fills in placeholders and adds specific information
                # try:
                #     self.update_playbook_with_context(last_action=action)
                # except Exception as e:
                #     print(f"Warning: Playbook update failed: {e}")

                # Brief pause between actions
                time.sleep(1)

            if max_steps is not None and step_count >= max_steps:
                print(f"\n[WARN] Reached maximum step limit ({max_steps})")

            print("\n" + "="*60)
            print("AgentR2 Execution Completed")
            print("="*60)

        except KeyboardInterrupt:
            print("\n\n[WARN] Execution interrupted by user")

        except Exception as e:
            print(f"\n\n[ERROR] Error during execution: {e}")
            import traceback
            traceback.print_exc()

        finally:
            if self.logger:
                sys.stdout = self.logger.terminal
                self.logger.close()
                print(f"\nLogs saved to: {os.path.join(self.save_trajectory_dir, run_name, 'agent_log.txt')}")


# Testing/Example usage
if __name__ == "__main__":
    # Example configuration
    config_path = os.path.join(project_root, "configs", "config.yaml")

    with open(config_path, "r") as f:
        config = yaml.safe_load(f)

    # Load playbook
    playbook_path = os.path.join(project_root, "data", "demo2", "playbook.txt")
    config["data_paths"]["playbook_path"] = playbook_path

    with open(playbook_path, "r") as f:
        playbook = f.read()

    objective = """Follow the provided instruction. Download all files in the source folder, save them into a new "output" subfolder inside the Downloads directory, and then zip that "output" folder."""

    # Initialize agent (uses playbook_path directory for trajectory storage)
    agent = AgentR2(config, playbook=playbook, objective=objective)

    # Run
    agent.run(run_name="demo2", max_steps=100)
