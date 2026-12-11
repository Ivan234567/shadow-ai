# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""
GPT-based Visual Grounder for UI Automation

Uses GPT-5 with iterative refinement to predict UI element coordinates
from screenshots and natural language descriptions.
"""

import os
import sys
import re
import json
from typing import Dict, Optional, Tuple
from PIL import Image, ImageDraw, ImageFont


class GPTGrounder:
    """
    Visual grounder using GPT with 100x100 normalized grid and iterative refinement
    """

    def __init__(self, llm, marked_image_base_path: str):
        """
        Initialize GPT Grounder

        Args:
            llm: GPT model instance (must have create_text_image_message and get_completion methods)
            marked_image_base_path: Base path for saving marked images during refinement
        """
        self.llm = llm
        self.marked_image_base_path = marked_image_base_path

    def _create_system_prompt(self) -> str:
        """Create system prompt for GPT coordinate prediction with normalized 100x100 grid"""
        return f"""Analyze screenshot and predict click coordinates to accomplish the task.

Use 100×100 normalized grid:
- X: 0 (left) to 100 (right)
- Y: 0 (top) to 100 (bottom)

Return JSON only: {{"x": <number>, "y": <number>}}
Use decimals for precision (e.g., {{"x": 45.5, "y": 32.0}})"""

    def _create_refinement_prompt(self, task_description: str, marker_refine_x: float, marker_refine_y: float) -> str:
        """Create prompt for coordinate refinement on a zoomed-in region with marker"""
        return f"""This is a zoomed-in region of a screenshot. The RED MARKER shows the current predicted click position at ({marker_refine_x:.1f}, {marker_refine_y:.1f}).

Task: "{task_description}"

Is the marker on the correct element? If not, provide the corrected coordinates.

Use 100×100 normalized grid for THIS image:
- X: 0 (left edge) to 100 (right edge)
- Y: 0 (top edge) to 100 (bottom edge)

Respond with JSON:
- If correct: {{"correct": true, "reason": "why the position is correct"}}
- If needs adjustment: {{"x": <new x 0-100>, "y": <new y 0-100>, "reason": "where the target actually is and why"}}"""

    def _parse_coordinates(self, response: str) -> Optional[Dict[str, float]]:
        """Parse JSON coordinates from GPT response"""
        try:
            # Try to find JSON in the response
            json_match = re.search(r'\{[^}]*"x"[^}]*"y"[^}]*\}', response)
            if json_match:
                coords = json.loads(json_match.group())
                return {"x": float(coords["x"]), "y": float(coords["y"])}
            else:
                print(f"[WARNING] No valid JSON found in response: {response}")
                return None
        except Exception as e:
            print(f"[ERROR] Failed to parse coordinates: {e}")
            print(f"Response was: {response}")
            return None

    @staticmethod
    def _get_font(size: int = 16):
        """Get a font, with fallbacks."""
        for path in [
            "C:/Windows/Fonts/arial.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]:
            try:
                return ImageFont.truetype(path, size)
            except (OSError, IOError):
                continue
        return ImageFont.load_default()

    @staticmethod
    def _draw_marker_on_image(img: Image.Image, x: int, y: int,
                              label: str = None, font=None) -> Image.Image:
        """Draw a solid red marker with crosshair and optional coordinate label. Returns a copy."""
        img = img.copy()
        draw = ImageDraw.Draw(img)
        radius = 10
        draw.ellipse(
            [(x - radius, y - radius), (x + radius, y + radius)],
            fill="red", outline="red",
        )
        line_length = 18
        draw.line([(x - line_length, y), (x + line_length, y)], fill="red", width=1)
        draw.line([(x, y - line_length), (x, y + line_length)], fill="red", width=1)

        if label and font:
            w, h = img.size
            # Position label to avoid going off-screen
            lx = x + 15 if x < w - 120 else x - 100
            ly = y - 25 if y > 30 else y + 15
            # Draw background for readability
            bbox = draw.textbbox((lx, ly), label, font=font)
            draw.rectangle([bbox[0] - 2, bbox[1] - 1, bbox[2] + 2, bbox[3] + 1], fill="black")
            draw.text((lx, ly), label, fill="yellow", font=font)

        return img

    def _save_marked_image(self, image_path: str, x: int, y: int,
                           output_path: str, grid_x: float = None, grid_y: float = None):
        """Draw marker (with optional coordinate label) on the image and save."""
        img = Image.open(image_path)
        label = f"({grid_x:.1f}, {grid_y:.1f})" if grid_x is not None else None
        font = self._get_font(16) if label else None
        img = self._draw_marker_on_image(img, x, y, label=label, font=font)
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        img.save(output_path)

    @staticmethod
    def _full_to_refine(pixel_x: int, pixel_y: int, refine_box: Tuple[int, int, int, int]) -> Tuple[float, float]:
        """Convert full-image pixel coordinates to refine-region 0-100 grid coordinates."""
        left, top, right, bottom = refine_box
        refine_grid_x = ((pixel_x - left) / (right - left)) * 100
        refine_grid_y = ((pixel_y - top) / (bottom - top)) * 100
        return (refine_grid_x, refine_grid_y)

    @staticmethod
    def _refine_to_full(refine_grid_x: float, refine_grid_y: float, refine_box: Tuple[int, int, int, int]) -> Tuple[int, int]:
        """Convert refine-region 0-100 grid coordinates to full-image pixel coordinates."""
        left, top, right, bottom = refine_box
        pixel_x = left + int((refine_grid_x / 100) * (right - left))
        pixel_y = top + int((refine_grid_y / 100) * (bottom - top))
        return (pixel_x, pixel_y)

    def _crop_and_mark(self, image_path: str, pixel_x: int, pixel_y: int,
                     output_path: str, refine_grid_x: float = None,
                     refine_grid_y: float = None) -> Tuple[int, int, int, int]:
        """
        Crop image centered on (pixel_x, pixel_y), covering half the width and half the height.
        Draws a marker with coordinate label at the prediction point.
        Returns the refine box (left, top, right, bottom) in full-image pixel coordinates.
        """
        img = Image.open(image_path)
        width, height = img.size

        half_w = width // 2
        half_h = height // 2

        # Center on the prediction, clamped to image bounds
        left = max(0, min(pixel_x - half_w // 2, width - half_w))
        top = max(0, min(pixel_y - half_h // 2, height - half_h))
        right = left + half_w
        bottom = top + half_h

        cropped = img.crop((left, top, right, bottom))

        # Always draw marker on crop
        marker_x = pixel_x - left
        marker_y = pixel_y - top
        label = f"({refine_grid_x:.1f}, {refine_grid_y:.1f})" if refine_grid_x is not None else None
        font = self._get_font(16) if label else None
        cropped = self._draw_marker_on_image(cropped, marker_x, marker_y, label=label, font=font)

        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        cropped.save(output_path)

        return (left, top, right, bottom)

    def predict_coordinates(self, image_path: str, description: str, max_iterations: int = 3) -> Tuple[int, int]:
        """
        Predict UI element coordinates using GPT with iterative refinement

        Args:
            image_path: Path to screenshot
            description: Natural language description of what to click
            max_iterations: Maximum refinement iterations (default: 3)

        Returns:
            Tuple of (x, y) pixel coordinates
        """
        print(f"-> Using GPT coordinate prediction for: {description}")

        # Get image dimensions
        img = Image.open(image_path)
        width, height = img.size
        base_path = self.marked_image_base_path.replace(".png", "")

        # Step 1: Initial prediction using 100x100 grid
        system_msg = {"role": "system", "content": self._create_system_prompt()}
        user_msg = self.llm.create_text_image_message(
            text=f"Task: {description}",
            images=image_path
        )

        try:
            response = self.llm.get_completion([system_msg, user_msg], max_completion_tokens=100, timeout=30)
            print(f"-> Initial GPT response: {response}")

            coords = self._parse_coordinates(response)
            if not coords:
                print(f"[ERROR] Failed to parse initial coordinates, using center")
                return (width // 2, height // 2)

            # Convert from 100x100 grid to actual pixels
            current_grid_x = coords["x"]
            current_grid_y = coords["y"]
            current_pixel_x = int((current_grid_x / 100) * width)
            current_pixel_y = int((current_grid_y / 100) * height)

            print(f"-> Initial: Grid({current_grid_x:.1f}, {current_grid_y:.1f}) = Pixels({current_pixel_x}, {current_pixel_y})")

            # Save initial prediction on full image
            self._save_marked_image(image_path, current_pixel_x, current_pixel_y,
                                    f"{base_path}_initial.png",
                                    grid_x=current_grid_x, grid_y=current_grid_y)

            # Step 2: Iterative refinement via zoomed-in region with marker
            for step in range(max_iterations):
                # Convert current prediction to refine-region 0-100 grid (need refine_box first)
                # Compute refine_box without saving yet
                half_w, half_h = width // 2, height // 2
                left = max(0, min(current_pixel_x - half_w // 2, width - half_w))
                top = max(0, min(current_pixel_y - half_h // 2, height - half_h))
                refine_box = (left, top, left + half_w, top + half_h)
                marker_refine_x, marker_refine_y = self._full_to_refine(current_pixel_x, current_pixel_y, refine_box)

                # Crop and mark with coordinate label
                refine_path = f"{base_path}_refine{step}.png"
                self._crop_and_mark(image_path, current_pixel_x, current_pixel_y,
                                    refine_path, refine_grid_x=marker_refine_x,
                                    refine_grid_y=marker_refine_y)

                print(f"-> Refinement step {step}: region {refine_box}, marker at refine grid({marker_refine_x:.1f}, {marker_refine_y:.1f})")

                # Ask GPT to refine on the zoomed image
                refinement_msg = self.llm.create_text_image_message(
                    text=self._create_refinement_prompt(description, marker_refine_x, marker_refine_y),
                    images=refine_path
                )

                try:
                    refinement_response = self.llm.get_completion([refinement_msg], max_completion_tokens=200, timeout=30)
                    print(f"-> Refinement response: {refinement_response}")

                    # Parse refinement JSON
                    refinement_json = re.search(r'\{[^{}]*\}', refinement_response)
                    if not refinement_json:
                        print(f"-> [WARNING] Could not parse refinement, stopping")
                        break

                    refinement = json.loads(refinement_json.group())
                    reason = refinement.get("reason", "")

                    # Check if position is confirmed correct
                    if refinement.get("correct"):
                        print(f"-> [OK] Position confirmed at step {step}: {reason}")
                        break

                    # Apply new coordinates (in refine-region grid space)
                    if "x" in refinement or "y" in refinement:
                        new_refine_x = float(refinement.get("x", marker_refine_x))
                        new_refine_y = float(refinement.get("y", marker_refine_y))

                        # Convert refine grid back to full image pixels
                        new_pixel_x, new_pixel_y = self._refine_to_full(new_refine_x, new_refine_y, refine_box)
                        new_grid_x = (new_pixel_x / width) * 100
                        new_grid_y = (new_pixel_y / height) * 100

                        print(f"-> Reason: {reason}")
                        print(f"-> Refine grid({marker_refine_x:.1f}, {marker_refine_y:.1f}) -> ({new_refine_x:.1f}, {new_refine_y:.1f})")
                        print(f"-> Full grid({current_grid_x:.1f}, {current_grid_y:.1f}) -> ({new_grid_x:.1f}, {new_grid_y:.1f}) = pixels({new_pixel_x}, {new_pixel_y})")

                        current_grid_x = new_grid_x
                        current_grid_y = new_grid_y
                        current_pixel_x = new_pixel_x
                        current_pixel_y = new_pixel_y

                except Exception as e:
                    print(f"-> [WARNING] Refinement step {step} failed: {e}")
                    break

            # Save final prediction on full image
            self._save_marked_image(image_path, current_pixel_x, current_pixel_y,
                                    f"{base_path}_final.png",
                                    grid_x=current_grid_x, grid_y=current_grid_y)
            print(f"-> Final coordinates: ({current_pixel_x}, {current_pixel_y})")

            return (current_pixel_x, current_pixel_y)

        except Exception as e:
            print(f"[ERROR] GPT coordinate prediction failed: {e}")
            import traceback
            traceback.print_exc()
            # Fallback to center
            return (width // 2, height // 2)


def main():
    """Test GPTGrounder with sample images, logging all output to file"""
    # Add project root to path
    project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
    if project_root not in sys.path:
        sys.path.insert(0, project_root)

    import yaml
    from src.llm.utils import model_loader

    # Output directory
    output_dir = os.path.join(project_root, "data", "test_grounding")
    os.makedirs(output_dir, exist_ok=True)
    log_path = os.path.join(output_dir, "test_log.txt")

    # Tee helper: print to console and write to file
    log_file = open(log_path, "w", encoding="utf-8")
    _original_print = print

    def log(*args, **kwargs):
        _original_print(*args, **kwargs)
        log_file.write(" ".join(str(a) for a in args) + "\n")
        log_file.flush()

    import builtins
    builtins.print = log

    print("=" * 80)
    print("GPT Grounder Test")
    print("=" * 80)

    # Test cases
    screenshots_dir = os.path.join(project_root, "data", "demo2", "screenshots")
    test_cases = [
        {
            "image": os.path.join(screenshots_dir, "20260216_223023_602217_after.png"),
            "tasks": [
                "Click the YouTube link",
                "Close the Chrome browser",
            ]
        },
        {
            "image": os.path.join(screenshots_dir, "20260216_223043_387111_after.png"),
            "tasks": [
                "Open Teams",
                "Click to go to the home page of Wikipedia",
                "View history of the commit",
                "View the issues",
            ]
        },
        {
            "image": os.path.join(screenshots_dir, "20260216_223225_068237_before.png"),
            "tasks": [
                "Open the Documents folder",
                "Sort the files in the current window",
            ]
        }
    ]

    # Initialize LLM client from config
    try:
        config_path = os.path.join(project_root, "configs", "config.yaml")
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f)
        llm = model_loader(config)
        print("[OK] LLM client initialized")
    except Exception as e:
        print(f"[ERROR] Failed to initialize LLM client: {e}")
        builtins.print = _original_print
        log_file.close()
        return

    # Run tests
    for test_idx, test_case in enumerate(test_cases):
        image_path = test_case["image"]

        if not os.path.exists(image_path):
            print(f"\n[ERROR] Image not found: {image_path}")
            continue

        # Get image info
        img = Image.open(image_path)
        width, height = img.size
        img_name = os.path.basename(image_path)

        print(f"\n{'='*80}")
        print(f"Test {test_idx + 1}: {img_name} ({width}x{height})")
        print(f"{'='*80}")

        for task_idx, task in enumerate(test_case["tasks"]):
            print(f"\n--- Task {task_idx + 1}: {task} ---")

            # Create task-specific output path
            task_slug = task.lower().replace(" ", "_")[:30]
            marked_image_path = os.path.join(
                output_dir,
                f"test{test_idx + 1}_task{task_idx + 1}_{task_slug}_marked.png"
            )

            # Initialize grounder
            grounder = GPTGrounder(llm, marked_image_path)

            # Predict coordinates
            try:
                x, y = grounder.predict_coordinates(
                    image_path=image_path,
                    description=task,
                    max_iterations=3
                )

                print(f"\n[RESULT] Final coordinates: ({x}, {y})")
                print(f"[RESULT] Marked image saved: {marked_image_path}")

            except Exception as e:
                print(f"[ERROR] Prediction failed: {e}")
                import traceback
                traceback.print_exc()

    print("\n" + "=" * 80)
    print("Testing Complete!")
    print(f"Results saved to: {output_dir}")
    print(f"Log saved to: {log_path}")
    print("=" * 80)

    builtins.print = _original_print
    log_file.close()


if __name__ == "__main__":
    main()
