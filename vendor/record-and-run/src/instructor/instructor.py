# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

import os
import sys
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from tqdm import tqdm
from datetime import datetime, timedelta
from pathlib import Path
import numpy as np
from PIL import Image, ImageFile
import yaml
import matplotlib
matplotlib.use("Agg")  # Non-interactive backend, safe for threads
import matplotlib.pyplot as plt
import matplotlib.patches as patches
import matplotlib.image as mpimg

# Add project root to path to enable imports from any location
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from src.llm.utils import model_loader

class Instructor:
    def __init__(self, config, overwrite=False):
        self.llm = model_loader(config)

        # Paths
        self.event_path = config["data_paths"]["event_path"]
        self.index_file_path = config["data_paths"]["instruction_path"]
        self.overwrite = overwrite

    def _get_completion_with_images(self, prompt, image_path_ls, image_text_ls=None):
        """
        Get LLM completion with images.
        """
        full_prompt = ""
        if image_text_ls:
            for label in image_text_ls:
                full_prompt += f"{label}\n"
        full_prompt += f"\n{prompt}"

        message = self.llm.create_text_image_message(full_prompt, image_path_ls)
        return self.llm.get_completion([message])

    def get_scroll_text(self, scroll_value, lines_per_scroll=3):
        dx, dy = scroll_value['dx'], scroll_value['dy']
        if dx == 0 and dy != 0:
            direction = 'up' if dy > 0 else 'down'
            amount = abs(dy) * lines_per_scroll
        elif dy == 0 and dx != 0:
            direction = 'right' if dx > 0 else 'left'
            amount = abs(dx) * lines_per_scroll
        else:
            raise ValueError(f"Invalid scroll value: {scroll_value}")
        return direction, amount

    def mark_coordinates(self, coordinates, image_path):
        x, y = coordinates
        output_path = image_path.replace(".png", "_marked.png")

        # Load the image
        img = mpimg.imread(image_path)

        # Use object-oriented API (thread-safe, no pyplot global state)
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_agg import FigureCanvasAgg

        dpi = 100
        height, width, _ = img.shape
        fig = Figure(figsize=(width / dpi, height / dpi), dpi=dpi)
        canvas = FigureCanvasAgg(fig)
        ax = fig.add_subplot(111)
        ax.imshow(img)

        # Define cursor shape (Windows-style arrow)
        cursor_shape = [
            (x, y),                # Tip of the cursor
            (x, y + 20),           # Upper edge
            (x + 6, y + 14),       # Inner right edge
            (x + 10, y + 24),      # Rightmost point
            (x + 13, y + 23),      # Right inner corner
            (x + 9, y + 13),       # Inner corner towards tip
            (x + 16, y + 13),      # Right base
        ]

        # Create a polygon patch for the cursor
        cursor = patches.Polygon(cursor_shape, closed=True, facecolor='white', edgecolor='black', linewidth=1.5)

        # Add the cursor to the plot
        ax.add_patch(cursor)

        # Remove axes for a clean look
        ax.axis('off')
        ax.set_xlim([0, width])
        ax.set_ylim([height, 0])

        # Save the result
        fig.savefig(output_path, bbox_inches='tight', pad_inches=0)
        print(f"Marked coordinates saved to {output_path}")
        return output_path

    def _normalize_path(self, path):
        return path.replace('\\', '/') if isinstance(path, str) else path

    def event_to_text(self, event):
        act = event['action']
        val = event['value']
        # Prefer local path if it exists, otherwise use remote path
        before = event.get('before_screenshot_path', event.get('remote_before_screenshot_path'))
        after = event.get('after_screenshot_path', event.get('remote_after_screenshot_path'))
        before = self._normalize_path(before)
        after = self._normalize_path(after)

        if act in ('left click', 'double left click', 'triple left click', 'right click'):
            marked = self.mark_coordinates(val, before)
            prompt = (
                f"Generate an instruction for a computer agent to replicate the user action described below. "
                f"The user performed a {act} at the cursor location as shown in the 'Marked click' screenshot. "
                "Identify the clicked element, describe its type, location, and visual appearance so that the agent can easily understand and follow where to click."
                "Additionally, describe the effect of the action based on the 'After click' screenshot very briefly. "
                "Answer in a short phrase and do not use any bullet points or lists. Action:"
            )
            action_text = self._get_completion_with_images(
                prompt,
                image_path_ls=[marked, after],
                image_text_ls=["Marked click:", "After click:"]
            )
            event_type = 'CLICK'

        elif act == 'drag':
            start, end = val
            marked_before = self.mark_coordinates(start, before)
            marked_after = self.mark_coordinates(end, after)
            prompt = (
                "Generate an instruction for a computer agent to replicate the user action described below."
                f"User dragged from {start} to {end}. "
                "Please describe the starting point of the drag including the location and the element being dragged. "
                "Please describe the ending point of the drag including the location and final position of the element being dropped. "
                "Refer to the marked drag start and the after-drag screenshot; describe the drag target, direction, and resulting effect in detail."
                "Answer in a short phrase and do not use any bullet points or lists."

            )
            action_text = self._get_completion_with_images(
                prompt,
                image_path_ls=[marked_before, marked_after],
                image_text_ls=["Start drag", "After drag:"]
            )
            event_type = 'DRAG'

        elif act == 'scroll':
            marked = self.mark_coordinates([val["x"], val["y"]], before)
            direction, amount = self.get_scroll_text(val)
            prompt = (
                "Generate an instruction for a computer agent to replicate the user action described below."
                f"User moved mouse to the location marked in the screenshot and scrolled {direction} by approximately {amount} lines."
                "Please generate an instruction for this scroll action including where the mouse was positioned when the scroll started, you can refer the position of the mouse based on the UI element under the mouse cursor in the 'Marked scroll' screenshot. "
                "Answer in a short phrase and do not use any bullet points or lists. Action:"
            )
            action_text = self._get_completion_with_images(
                prompt,
                image_path_ls=[marked, after],
                image_text_ls=["Mouse position before scroll:", "After scroll:"]
            )
            event_type = "SCROLL"

        elif act == 'key':
            prompt = (
                "Generate an instruction for a computer agent to replicate the user action described below. "
                f"The user typed the text: \"{val}\". "
                "Based on the 'Before typing' and 'After typing' screenshots, identify where the text was entered "
                "(e.g., which input field, text box, or area), and describe the effect of typing this text. "
                "Answer in a short phrase and do not use any bullet points or lists. Action:"
            )
            action_text = self._get_completion_with_images(
                prompt,
                image_path_ls=[before, after],
                image_text_ls=["Before typing:", "After typing:"]
            )
            event_type = 'KEY'

        elif act == 'specialkey':
            prompt = (
                "Generate an instruction for a computer agent to replicate the user action described below. "
                f"The user pressed the special key: \"{val}\". "
                "Based on the 'Before key press' and 'After key press' screenshots, describe what happened when this key was pressed. "
                "Explain the context of where the key was pressed and what effect it had on the interface. "
                "Answer in a short phrase and do not use any bullet points or lists. Action:"
            )
            action_text = self._get_completion_with_images(
                prompt,
                image_path_ls=[before, after],
                image_text_ls=["Before key press:", "After key press:"]
            )
            event_type = 'KEY'

        else:
            raise ValueError(f"Unknown action type: {act}")

        return action_text, event_type

    def reflection(self, instructions_path: str, user_goal: str = None, output_path: str = None):
        """
        Generate a playbook/tutorial from instructions.jsonl

        Args:
            instructions_path: Path to instructions.jsonl file
            user_goal: Optional user goal that may differ from the example
            output_path: Optional path to save the playbook (default: same dir as instructions)

        Returns:
            Dictionary containing playbook and optional adaptation notes
        """
        # Load instructions
        with open(instructions_path, 'r', encoding='utf-8') as f:
            instructions = [json.loads(l) for l in f]

        # Extract action texts
        action_list = [inst["action"] for inst in instructions]

        # Create numbered action list for the prompt
        numbered_actions = "\n".join([f"{i+1}. {action}" for i, action in enumerate(action_list)])

        # Generate playbook
        playbook_prompt = f"""You are an expert at analyzing user interactions and creating clear tutorials.

Given the following sequence of actions a user performed, generate a comprehensive playbook/tutorial that explains:
1. What the user is trying to accomplish (the overall goal)
2. The key steps involved (group related actions into logical steps)
3. Preserve the order of actions and key steps, especially what action leads to what effect
4. Preserve the ways of doing things when there can be multiple approaches to achieve the same effect, because the user may want to follow the same approach

**Action Sequence:**
{numbered_actions}

**Instructions:**
- Identify the overall objective/goal
- Group related actions into logical steps (typically 3-7 main steps)
- For each step, describe:
  - The purpose of the step
  - What actions are involved
  - The exact approach the user took to achieve the effect
  - Any important details or considerations
- Write in a clear, tutorial-style format
- Use present tense and imperative mood ("Click...", "Enter..." )

**Output Format:**

## Overall Goal
[What is the user trying to accomplish?]

## Step-by-Step Guide

### Step 1: [Step Title]
**Purpose:** [What this step accomplishes]
**Actions:**
- [To achieve this effect, the user does this action...]
- [To achieve this effect, the user does this action...]

### Step 2: [Step Title]
**Purpose:** [What this step accomplishes]
**Actions:**
- [To achieve this effect, the user does this action...]
- [To achieve this effect, the user does this action...]

[Continue for all steps...]

## Key Points
- [Important consideration 1]
- [Important consideration 2]
- [Important consideration 3]

Generate the playbook now:"""

        print("Generating playbook from instructions...")
        message = self.llm.create_text_message(playbook_prompt)
        playbook = self.llm.get_completion([message])

        result = {
            "playbook": playbook,
            "num_instructions": len(action_list)
        }

        # Generate adaptation notes if user goal is provided
        if user_goal:
            adaptation_prompt = f"""You are an expert at adapting tutorials to specific user needs.

**Original Playbook:**
{playbook}

**User's Specific Goal:**
{user_goal}

The user's goal may be similar but not exactly the same as the example in the playbook above.

**Task:**
Analyze the differences step-by-step and create an adaptation guide that:
1. Identifies which steps remain exactly the same
2. For steps that need changes, add the changes right after the steps to specify EXACTLY what to change using placeholders like {{name}}
3. Highlights the specific parameters/values that need to be replaced
4. Notes any steps that can be skipped or need to be added

**Output Format:**

### Copy the original playbook here, then for each step add adaptation notes after each step as needed right after this step.

[Continue for all steps...]

### Summary
[1-2 sentence summary of the main differences]

"""

            print(f"Generating adaptation notes for user goal: '{user_goal}'...")
            message = self.llm.create_text_message(adaptation_prompt)
            adaptation_notes = self.llm.get_completion([message])
            result["user_goal"] = user_goal
            result["adaptation_notes"] = adaptation_notes

        # Save to file if output path provided
        if output_path is None:
            # Default: save in same directory as instructions
            base_dir = os.path.dirname(instructions_path)
            output_path = os.path.join(base_dir, "playbook.txt")

        with open(output_path, 'w', encoding='utf-8') as f:
            if not user_goal:
                f.write(playbook)
                f.write("\n\n")

            else:
                f.write(adaptation_notes)
                f.write("\n")

        print(f"\n[OK] Playbook saved to: {output_path}")

        return result

    def generate_cli_agent_instruction(self, instructions_path: str, playbook_path: str, user_goal: str = None, output_path: str = None):
        """
        Generate a CLI Agent Instruction markdown file for coding agents like Claude Code.
        This should be run AFTER reflection() to use the generated playbook.

        Args:
            instructions_path: Path to instructions.jsonl file
            playbook_path: Path to playbook.txt file (generated by reflection)
            user_goal: Optional user goal (if different from the example)
            output_path: Optional path to save the instruction (default: same dir as instructions)

        Returns:
            Dictionary containing the generated instruction content
        """
        # Load instructions
        with open(instructions_path, 'r', encoding='utf-8') as f:
            instructions = [json.loads(l) for l in f]

        # Load playbook
        with open(playbook_path, 'r', encoding='utf-8') as f:
            playbook_content = f.read()

        # Extract action texts
        action_list = [inst["action"] for inst in instructions]
        numbered_actions = "\n".join([f"{i+1}. {action}" for i, action in enumerate(action_list)])

        # Derive file paths for reference
        base_dir = os.path.dirname(instructions_path)
        screenshots_dir = os.path.join(base_dir, "screenshots")
        events_path = os.path.join(base_dir, "events.jsonl")

        # Normalize paths for cross-platform compatibility
        screenshots_dir = screenshots_dir.replace('\\', '/')
        events_path = events_path.replace('\\', '/')
        instructions_path_normalized = instructions_path.replace('\\', '/')
        playbook_path_normalized = playbook_path.replace('\\', '/')

        # Create LLM prompt to extract CLI-relevant information
        cli_extraction_prompt = f"""You are an expert at extracting information relevant for coding agents (like Claude Code) that automate tasks using scripts, CLI commands, or programmatic interactions.

**Context:**
A user recorded a UI-based workflow that will be automated by a coding agent. The agent will NOT interact with the UI directly - instead, it will use scripts, command-line tools, APIs, or programmatic methods to achieve the same goal.

**Original Playbook (from UI recording):**
{playbook_content}

**Detailed Actions (from UI recording):**
{numbered_actions}

**User's Specific Goal (if different from example):**
{user_goal if user_goal else "Same as the example in the playbook"}

---

**Your Task:**
Generate a clear, concise instruction document for a coding agent that includes:

1. **Modified Goal**: Restate the user's goal in a way that's relevant for scripting/automation (remove UI-specific language like "click", "type", replace with actions like "execute", "send request", "run command")

2. **Key Information for Automation**: Extract from the playbook and actions:
   - What data/inputs are needed (search queries, file paths, URLs, etc.)
   - What operations need to be performed (API calls, file operations, web scraping, etc.). There can be differences in how the user achieved the goal via UI vs how a coding agent would do it, so adapt the steps accordingly.
   - What the expected outcome/result should be
   - Any parameters or values that need to be replaced (from adaptation notes)
   - Filter out UI-specific details that are irrelevant for scripting:
     * Mouse positions, click coordinates, screen locations
     * UI element descriptions (button colors, icons, visual appearance)
     * Window management (opening/closing windows, tabs)
     * Keep ONLY the semantic actions (what data to process, what operations to perform)

**Output Format (Markdown):**

# CLI Agent Instruction

## Goal
[Modified goal for scripting/automation - no UI-specific language]

## Key Information

### Parameters
- **parameter_name**: description (e.g., `query`: "msft stock price")
- [List all parameters that need to be provided]

### Required Operations
1. [Operation 1: e.g., "Search Google via API/web scraping"]
2. [Operation 2: e.g., "Parse stock price from results"]
3. [Continue for all operations...]

### Expected Output
[What the automation should produce/achieve]


## Important Considerations
- [Any edge cases, error handling, or important notes]
- [Performance considerations]
- [Dependencies or prerequisites]

---

Generate the CLI Agent Instruction now (in markdown format):"""

        print("Generating CLI Agent Instruction from playbook and instructions...")
        message = self.llm.create_text_message(cli_extraction_prompt)
        cli_instruction_content = self.llm.get_completion([message])

        # Append reference paths section (hardcoded)
        reference_section = f"""

---

## Reference Paths

For detailed information, refer to the following files:

- **Screenshots Directory**: `{screenshots_dir}`
- **Instructions File**: `{instructions_path_normalized}`
- **Events File**: `{events_path}`
- **Playbook File**: `{playbook_path_normalized}`

Use these files if you need to:
- Review the original UI recording (screenshots)
- Understand low-level event details (events.jsonl)
- See the raw action descriptions (instructions.jsonl)
- Review the original playbook (playbook.txt)
"""

        full_instruction = cli_instruction_content + reference_section

        # Prepare result
        result = {
            "cli_instruction": full_instruction,
            "num_instructions": len(action_list),
            "user_goal": user_goal
        }

        # Save to file
        if output_path is None:
            # Default: save in same directory as instructions
            base_dir = os.path.dirname(instructions_path)
            output_path = os.path.join(base_dir, "CLI_Agent_Instruction.md")

        with open(output_path, 'w', encoding='utf-8') as f:
            f.write(full_instruction)

        print(f"\n[OK] CLI Agent Instruction saved to: {output_path}")

        return result

    def run(self, max_workers=10):
        """
        Process all events concurrently using ThreadPoolExecutor.
        """
        # Load events
        with open(self.event_path) as f:
            events = [json.loads(l) for l in f]

        print(f"Processing {len(events)} events concurrently (max {max_workers} workers)...")

        results = [None] * len(events)

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_to_idx = {
                executor.submit(self.event_to_text, event): idx
                for idx, event in enumerate(events)
            }

            for future in tqdm(as_completed(future_to_idx), total=len(events), desc="Events"):
                idx = future_to_idx[future]
                try:
                    act_text, event_type = future.result()
                    results[idx] = {"action": act_text}
                    try:
                        print(f"  {act_text[:100]}...")
                    except UnicodeEncodeError:
                        print(f"  {act_text[:100].encode('ascii', 'replace').decode('ascii')}...")
                except Exception as e:
                    print(f"  [ERROR] Failed to process event: {e}")
                    results[idx] = {"action": f"error: {str(e)}"}

        # Write all results to file
        with open(self.index_file_path, 'w', encoding='utf-8') as f:
            for result in results:
                json.dump(result, f, ensure_ascii=False)
                f.write('\n')

        print(f"\n[OK] {len(results)} instructions saved to {self.index_file_path}")


if __name__ == "__main__":
    import os
    import argparse

    # Parse arguments
    parser = argparse.ArgumentParser(description="Record-and-Run Instructor - Event to Playbook Pipeline")
    parser.add_argument("--config", type=str, default="configs/config.yaml", help="Path to config file")
    parser.add_argument("--data-dir", type=str, required=True, help="Directory containing events.jsonl or instructions.jsonl")
    parser.add_argument("--goal", type=str, default=None, help="User goal for playbook adaptation")
    parser.add_argument("--skip-events", action="store_true", help="Skip event-to-instruction conversion (use existing instructions.jsonl)")
    args = parser.parse_args()

    # Load config
    with open(args.config) as f:
        cfg = yaml.safe_load(f)

    # Set paths
    cfg["data_paths"]["event_path"] = os.path.join(args.data_dir, "events.jsonl")
    cfg["data_paths"]["instruction_path"] = os.path.join(args.data_dir, "instructions.jsonl")
    playbook_path = os.path.join(args.data_dir, "playbook.txt")

    print("="*70)
    print("Record-and-Run Instructor - End-to-End Pipeline")
    print("="*70)
    print(f"Data Directory: {args.data_dir}")
    print(f"Config: {args.config}")
    print("="*70 + "\n")

    # Initialize instructor
    inst = Instructor(cfg, overwrite=True)

    # Step 1: Convert events to instructions (if not skipped)
    if not args.skip_events:
        if os.path.exists(cfg["data_paths"]["event_path"]):
            print("[Step 1/2] Converting events to instructions (concurrent processing)...")
            print(f"  Input: {cfg['data_paths']['event_path']}")
            print(f"  Output: {cfg['data_paths']['instruction_path']}\n")

            inst.run()

            print("\n[OK] Instructions generated successfully!\n")
        else:
            print(f"[ERROR] Events file not found: {cfg['data_paths']['event_path']}")
            print("Use --skip-events if you want to generate playbook from existing instructions.jsonl")
            exit(1)
    else:
        print("[Step 1/2] Skipped (using existing instructions.jsonl)\n")

    # Step 2: Generate playbook from instructions
    if os.path.exists(cfg["data_paths"]["instruction_path"]):
        print("[Step 2/3] Generating playbook from instructions...")
        print(f"  Input: {cfg['data_paths']['instruction_path']}")
        print(f"  Output: {playbook_path}")
        if args.goal:
            print(f"  User Goal: {args.goal}")
        print()

        result = inst.reflection(
            instructions_path=cfg["data_paths"]["instruction_path"],
            output_path=playbook_path,
            user_goal=args.goal
        )

        print("\n[OK] Playbook generated successfully!\n")

        # Step 3: Generate CLI Agent Instruction
        cli_agent_instruction_path = os.path.join(args.data_dir, "CLI_Agent_Instruction.md")
        print("[Step 3/3] Generating CLI Agent Instruction for coding agents...")
        print(f"  Input: {cfg['data_paths']['instruction_path']}, {playbook_path}")
        print(f"  Output: {cli_agent_instruction_path}")
        if args.goal:
            print(f"  User Goal: {args.goal}")
        print()

        cli_result = inst.generate_cli_agent_instruction(
            instructions_path=cfg["data_paths"]["instruction_path"],
            playbook_path=playbook_path,
            user_goal=args.goal,
            output_path=cli_agent_instruction_path
        )

        print("\n" + "="*70)
        print("Pipeline Complete!")
        print("="*70)
        print(f"Instructions: {result['num_instructions']}")
        print(f"Playbook: {playbook_path}")
        print(f"CLI Agent Instruction: {cli_agent_instruction_path}")
        print("="*70)

    else:
        print(f"[ERROR] Instructions file not found: {cfg['data_paths']['instruction_path']}")
        print("Run without --skip-events to generate instructions first.")
        exit(1)
