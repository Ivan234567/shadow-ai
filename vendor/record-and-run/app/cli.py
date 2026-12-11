# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

"""
Record-and-Run CLI Application - Interactive Command Interface

A user-friendly interface for recording demonstrations, generating playbooks,
and executing automated tasks.
"""

import os
import sys
import time
import json
import yaml
import ctypes
from pathlib import Path
from datetime import datetime
from typing import Optional, List, Tuple

import click
from rich.console import Console
from rich.prompt import Prompt, Confirm
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table
from rich.panel import Panel
from rich import box
from rich.layout import Layout
from rich.text import Text

# Add project root to path
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from src.recorder.input_listener import Listener
from src.instructor.instructor import Instructor
from src.actor.agentR2 import AgentR2

# Initialize rich console
console = Console()


# ============================================================================
# Window Management (PowerShell minimize/restore)
# ============================================================================

def get_console_window():
    """Get handle to console window"""
    return ctypes.windll.kernel32.GetConsoleWindow()

def minimize_console():
    """Minimize PowerShell window"""
    try:
        hwnd = get_console_window()
        if hwnd:
            SW_MINIMIZE = 6
            ctypes.windll.user32.ShowWindow(hwnd, SW_MINIMIZE)
            return True
    except Exception as e:
        console.print(f"[yellow]Note: Could not minimize window: {e}[/yellow]")
    return False

def restore_console():
    """Restore PowerShell window"""
    try:
        hwnd = get_console_window()
        if hwnd:
            SW_RESTORE = 9
            ctypes.windll.user32.ShowWindow(hwnd, SW_RESTORE)
            SW_SHOW = 5
            ctypes.windll.user32.ShowWindow(hwnd, SW_SHOW)
            # Bring to foreground
            ctypes.windll.user32.SetForegroundWindow(hwnd)
            return True
    except Exception as e:
        console.print(f"[yellow]Note: Could not restore window: {e}[/yellow]")
    return False


# ============================================================================
# UI Helpers
# ============================================================================

def show_welcome():
    """Display welcome message and help"""
    console.clear()

    welcome_text = Text()
    welcome_text.append("Record-and-Run", style="bold cyan")
    welcome_text.append(" - AI-Powered UI Automation\n\n", style="bold white")

    panel = Panel(
        welcome_text,
        title="[bold green]Welcome[/bold green]",
        border_style="green",
        box=box.DOUBLE
    )
    console.print(panel)

    console.print("\n[bold]What is Record-and-Run?[/bold]")
    console.print("Record-and-Run learns from your demonstration and automates repetitive tasks:")
    console.print("  1. [cyan]Record[/cyan] - Show AgentR2 how to do a task once")
    console.print("  2. [cyan]Generate[/cyan] - AI creates a reusable playbook")
    console.print("  3. [cyan]Execute[/cyan] - AgentR2 does the task automatically\n")

    console.print("[bold]Example:[/bold]")
    console.print("  [dim]Demo: Download 1 image from website[/dim]")
    console.print("  [dim]Goal: Download all 100 images automatically[/dim]\n")


def show_main_menu() -> str:
    """Show main menu and get user choice"""
    console.print("\n[bold cyan]What would you like to do?[/bold cyan]\n")

    options = {
        "1": ("Record New Session", "Start recording a new demonstration"),
        "2": ("Generate Playbook", "Create playbook from existing recording"),
        "3": ("Execute Automation", "Run automation with existing playbook"),
        "4": ("List Sessions", "View all recorded sessions"),
        "5": ("Help", "Show detailed help"),
        "6": ("Configure LLM", "Set up LLM provider and credentials"),
        "7": ("Exit", "Quit Record-and-Run")
    }

    for key, (title, desc) in options.items():
        console.print(f"  [{key}] [bold]{title}[/bold] - {desc}")

    console.print()
    choice = Prompt.ask(
        "[bold]Choose an option[/bold]",
        choices=list(options.keys()),
        default="1"
    )

    return choice


def select_session(title="Select a session") -> Optional[str]:
    """Show session list and let user select one"""
    sessions = list_sessions_data()

    if not sessions:
        console.print("\n[yellow]No sessions found![/yellow]")
        console.print("Record a new session first with option [bold]1[/bold]\n")
        return None

    # Display table
    table = Table(title=f"\n{title}", box=box.ASCII)
    table.add_column("#", style="cyan", width=6)
    table.add_column("Session ID", style="green")
    table.add_column("Events", justify="right")
    table.add_column("Playbook", justify="center")
    table.add_column("Created", style="dim")

    for idx, session in enumerate(sessions, 1):
        session_id = session['id']
        events = str(session['events'])
        has_playbook = "[green]Yes[/green]" if session['has_playbook'] else "[red]No[/red]"
        created = session.get('created', 'Unknown')

        table.add_row(str(idx), session_id, events, has_playbook, created)

    console.print(table)

    # Get user choice
    console.print(f"\nEnter [bold]session number[/bold] (1-{len(sessions)}) or [bold]ID[/bold]:")
    choice = Prompt.ask("[bold]Session[/bold]")

    # Try to parse as number first
    try:
        idx = int(choice)
        if 1 <= idx <= len(sessions):
            return sessions[idx - 1]['id']
    except ValueError:
        pass

    # Try as session ID
    for session in sessions:
        if session['id'] == choice or session['id'].startswith(choice):
            return session['id']

    console.print(f"[red]Invalid selection: {choice}[/red]")
    return None


def countdown(seconds=5, message="Starting in"):
    """Display countdown with visual feedback"""
    for i in range(seconds, 0, -1):
        console.print(f"\r{message} [bold cyan]{i}[/bold cyan]...", end="")
        time.sleep(1)
    console.print(f"\r{message} [bold green]NOW![/bold green]   ")


# ============================================================================
# Session Management
# ============================================================================

def get_config():
    """Load Record-and-Run configuration"""
    config_path = Path(project_root) / "configs" / "config.yaml"
    with open(config_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def get_data_dir():
    """Get data directory from config"""
    try:
        config_file = Path(__file__).parent / "config.json"
        if config_file.exists():
            with open(config_file, "r") as f:
                config = json.load(f)
                data_dir = Path(config.get("data_dir", os.path.join(project_root, "data")))
                # Resolve relative paths against project root
                if not data_dir.is_absolute():
                    data_dir = Path(project_root) / data_dir
                return data_dir
    except:
        pass
    return Path(project_root) / "data"


def get_config_path():
    """Get path to config.yaml"""
    return Path(project_root) / "configs" / "config.yaml"


def is_config_placeholder() -> bool:
    """Check if config.yaml still has placeholder values"""
    try:
        config = get_config()
        model_cfg = config.get("model", {})
        api_base = model_cfg.get("api_base", "")
        if isinstance(api_base, str) and "your-endpoint" in api_base:
            return True
        # No provider set at all
        if not model_cfg.get("provider"):
            return True
    except Exception:
        return True
    return False


def list_sessions_data() -> List[dict]:
    """Get list of all sessions with metadata"""
    data_dir = get_data_dir()
    sessions = []

    if not data_dir.exists():
        return sessions

    for session_dir in data_dir.iterdir():
        if session_dir.is_dir() and session_dir.name.startswith("session_"):
            session_id = session_dir.name.replace("session_", "")
            events_file = session_dir / "events.jsonl"
            playbook_file = session_dir / "playbook.txt"

            # Count events
            event_count = 0
            if events_file.exists():
                with open(events_file, "r", encoding="utf-8") as f:
                    event_count = len(f.readlines())

            # Get creation time
            created = datetime.fromtimestamp(session_dir.stat().st_mtime).strftime("%Y-%m-%d %H:%M")

            sessions.append({
                'id': session_id,
                'path': str(session_dir),
                'events': event_count,
                'has_playbook': playbook_file.exists(),
                'created': created
            })

    # Sort by creation time (newest first)
    sessions.sort(key=lambda x: x['created'], reverse=True)
    return sessions


# ============================================================================
# Interactive Commands
# ============================================================================

def interactive_record():
    """Interactive recording workflow"""
    console.print("\n[bold cyan]Recording Setup[/bold cyan]\n")

    # Ask for session ID
    default_id = f"session_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    session_id = Prompt.ask(
        "[bold]Session ID[/bold]",
        default=default_id.replace("session_", "")
    )

    # Remove 'session_' prefix if user added it
    if session_id.startswith("session_"):
        session_id = session_id.replace("session_", "")

    # Detect available monitors
    from mss import mss
    with mss() as sct:
        num_monitors = len(sct.monitors) - 1  # monitors[0] is the virtual combined screen

    monitor = 1
    if num_monitors > 1:
        console.print(f"\n[bold]Detected {num_monitors} monitors.[/bold]")
        with mss() as sct:
            for i in range(1, num_monitors + 1):
                m = sct.monitors[i]
                primary = " [green](primary)[/green]" if m['left'] == 0 and m['top'] == 0 else ""
                console.print(
                    f"  [{i}] {m['width']}x{m['height']} "
                    f"at position ({m['left']}, {m['top']}){primary}"
                )
        monitor = int(Prompt.ask(
            "[bold]Which monitor to record?[/bold]",
            choices=[str(i) for i in range(1, num_monitors + 1)],
            default="1",
        ))

    data_dir = get_data_dir()
    session_dir = data_dir / f"session_{session_id}"
    session_dir.mkdir(parents=True, exist_ok=True)

    # Show recording panel
    console.print()
    panel = Panel(
        f"[bold]Session:[/bold] {session_id}\n"
        f"[bold]Output:[/bold] {session_dir}\n\n"
        "[yellow]Instructions:[/yellow]\n"
        "  1. Countdown will start in 5 seconds\n"
        "  2. PowerShell will minimize automatically\n"
        "  3. Perform your demonstration task\n"
        "  4. Press [bold cyan]ESC[/bold cyan] when finished\n"
        "  5. PowerShell will restore automatically",
        title="[bold green]Recording Session[/bold green]",
        border_style="green",
        box=box.ASCII
    )
    console.print(panel)

    # Confirmation
    if not Confirm.ask("\n[bold]Ready to start recording?[/bold]", default=True):
        console.print("[yellow]Recording cancelled[/yellow]")
        return None

    # Countdown
    console.print()
    countdown(5, "Recording starts in")

    # Minimize PowerShell
    console.print("\n[dim]Minimizing PowerShell window...[/dim]")
    time.sleep(0.5)
    minimize_console()

    # Start recording
    try:
        listener = Listener(
            local_dir=str(session_dir),
            overwrite=True,
            monitor=monitor,
        )
        # start() blocks until ESC is pressed
        listener.start()
    finally:
        # Restore PowerShell
        restore_console()
        time.sleep(0.5)

    # Show completion
    console.print("\n[bold green][OK] Recording completed![/bold green]\n")

    # Count events
    events_file = session_dir / "events.jsonl"
    if events_file.exists():
        with open(events_file, "r", encoding="utf-8") as f:
            event_count = len(f.readlines())
        console.print(f"Recorded [bold cyan]{event_count}[/bold cyan] events")

    # Ask what to do next
    console.print("\n[bold]What would you like to do next?[/bold]\n")
    console.print("  [1] Generate playbook from this recording")
    console.print("  [2] Record again (redo)")
    console.print("  [3] Return to main menu")

    choice = Prompt.ask("[bold]Choose[/bold]", choices=["1", "2", "3"], default="1")

    if choice == "1":
        return ('generate', session_id)
    elif choice == "2":
        return interactive_record()
    else:
        return None


def interactive_generate(session_id=None):
    """Interactive playbook generation"""
    console.print("\n[bold cyan]Playbook Generation[/bold cyan]\n")

    # Select session if not provided
    if session_id is None:
        session_id = select_session("Select session to generate playbook")
        if session_id is None:
            return None

    data_dir = get_data_dir()
    session_dir = data_dir / f"session_{session_id}"
    events_file = session_dir / "events.jsonl"

    # Check if events exist
    if not events_file.exists():
        console.print(f"[red]No recording data found in session '{session_id}'[/red]")
        console.print("Record a session first with option [bold]1[/bold]\n")
        return None

    # Ask for goal
    console.print("\n[bold]What do you want to achieve with this automation?[/bold]\n")
    console.print("[dim]Examples:[/dim]")
    console.print("  [dim]- Download all images from GitHub repo testbed/data[/dim]")
    console.print("  [dim]- Fill out the form for all 50 customers[/dim]")
    console.print("  [dim]- Send personalized emails to all clients[/dim]\n")

    goal = Prompt.ask("[bold cyan]Your goal[/bold cyan]")

    if not goal or goal.strip() == "":
        console.print("[yellow]Goal cannot be empty[/yellow]")
        return None

    # Save goal to metadata
    metadata_file = session_dir / "metadata.json"
    metadata = {
        "session_id": session_id,
        "goal": goal,
        "created_at": datetime.now().isoformat()
    }
    with open(metadata_file, "w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2)

    # Generate playbook
    console.print()

    # Prepare config with data paths
    config = get_config()
    if "data_paths" not in config:
        config["data_paths"] = {}

    config["data_paths"]["event_path"] = str(events_file)
    config["data_paths"]["instruction_path"] = str(session_dir / "instructions.jsonl")
    playbook_path = str(session_dir / "playbook.txt")

    with Progress(
        SpinnerColumn("simpleDots"),
        TextColumn("[progress.description]{task.description}"),
        console=console
    ) as progress:
        task1 = progress.add_task("[cyan]Converting actions to instructions (concurrent)...", total=None)

        instructor = Instructor(config, overwrite=True)

        instructor.run()
        progress.update(task1, completed=True)

        task2 = progress.add_task("[cyan]Generating playbook with reflection...", total=None)
        instructor.reflection(
            instructions_path=config["data_paths"]["instruction_path"],
            output_path=playbook_path,
            user_goal=goal
        )
        progress.update(task2, completed=True)

        task3 = progress.add_task("[cyan]Generating CLI Agent Instruction...", total=None)
        cli_agent_instruction_path = str(session_dir / "CLI_Agent_Instruction.md")
        instructor.generate_cli_agent_instruction(
            instructions_path=config["data_paths"]["instruction_path"],
            playbook_path=playbook_path,
            user_goal=goal,
            output_path=cli_agent_instruction_path
        )
        progress.update(task3, completed=True)

    console.print("\n[bold green][OK] Playbook generated successfully![/bold green]\n")

    # Show playbook preview
    playbook_file = session_dir / "playbook.txt"
    if playbook_file.exists():
        with open(playbook_file, "r", encoding="utf-8") as f:
            playbook = f.read()

        # Show first 500 characters
        preview = playbook[:500] + ("..." if len(playbook) > 500 else "")
        panel = Panel(
            preview,
            title="[bold]Playbook Preview[/bold]",
            border_style="cyan",
            box=box.ASCII
        )
        console.print(panel)

    # Ask what to do next
    console.print("\n[bold]What would you like to do next?[/bold]\n")
    console.print("  [1] Execute this automation now")
    console.print("  [2] Return to main menu")

    choice = Prompt.ask("[bold]Choose[/bold]", choices=["1", "2"], default="1")

    if choice == "1":
        return ('execute', session_id)
    else:
        return None


def interactive_execute(session_id=None):
    """Interactive execution"""
    console.print("\n[bold cyan]Execute Automation[/bold cyan]\n")

    # Select session if not provided
    if session_id is None:
        session_id = select_session("Select session to execute")
        if session_id is None:
            return None

    data_dir = get_data_dir()
    session_dir = data_dir / f"session_{session_id}"
    playbook_file = session_dir / "playbook.txt"
    metadata_file = session_dir / "metadata.json"

    # Check if playbook exists
    if not playbook_file.exists():
        console.print(f"[red]No playbook found for session '{session_id}'[/red]")
        console.print("Generate a playbook first with option [bold]2[/bold]\n")
        return None

    # Load goal
    goal = "No goal specified"
    if metadata_file.exists():
        with open(metadata_file, "r", encoding="utf-8") as f:
            metadata = json.load(f)
            goal = metadata.get("goal", goal)

    # Ask for max steps
    max_steps = Prompt.ask(
        "[bold]Maximum steps[/bold]",
        default="50"
    )

    try:
        max_steps = int(max_steps)
    except ValueError:
        max_steps = 50

    # Show execution panel
    panel = Panel(
        f"[bold]Session:[/bold] {session_id}\n"
        f"[bold]Goal:[/bold] {goal}\n"
        f"[bold]Max Steps:[/bold] {max_steps}\n\n"
        "[yellow]What will happen:[/yellow]\n"
        "  - AgentR2 will take control of your mouse and keyboard\n"
        "  - Screenshots will be captured before and after each action\n"
        "  - AI will decide actions to achieve your goal\n"
        "  - Logs will be saved to session directory\n\n"
        "[yellow]Important:[/yellow] Do not touch mouse/keyboard during execution",
        title="[bold green]Starting Execution[/bold green]",
        border_style="green",
        box=box.ASCII
    )
    console.print(panel)

    # Confirmation
    if not Confirm.ask("\n[bold]Start execution?[/bold]", default=True):
        console.print("[yellow]Execution cancelled[/yellow]")
        return None

    # Load playbook
    with open(playbook_file, "r", encoding="utf-8") as f:
        playbook = f.read()

    # Execute
    console.print("\n[bold green]Starting agent execution...[/bold green]\n")

    config = get_config()
    run_name = f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}"

    agent = AgentR2(config, playbook, goal)
    agent.setup_logging(run_name)
    agent.run(max_steps=max_steps)

    console.print(f"\n[bold green][OK] Execution completed![/bold green]")
    console.print(f"\nLogs saved to: [cyan]{session_dir / run_name}[/cyan]\n")

    return None


def interactive_list():
    """Interactive session list"""
    console.print()
    sessions = list_sessions_data()

    if not sessions:
        console.print("[yellow]No sessions found![/yellow]")
        console.print("Record a new session first with option [bold]1[/bold]\n")
        return None

    # Display table
    table = Table(title="Record-and-Run Sessions", box=box.ASCII)
    table.add_column("Session ID", style="green")
    table.add_column("Events", justify="right")
    table.add_column("Playbook", justify="center")
    table.add_column("Created", style="dim")
    table.add_column("Path", style="dim", overflow="fold")

    for session in sessions:
        session_id = session['id']
        events = str(session['events'])
        has_playbook = "[green]Yes[/green]" if session['has_playbook'] else "[red]No[/red]"
        created = session['created']
        path = session['path']

        table.add_row(session_id, events, has_playbook, created, path)

    console.print(table)
    console.print()


def show_help():
    """Show detailed help"""
    console.clear()
    console.print("\n[bold cyan]Record-and-Run Help[/bold cyan]\n")

    console.print("[bold]1. Recording a Session[/bold]")
    console.print("   - Demonstrates a task to AgentR2 by performing it once")
    console.print("   - Captures keyboard, mouse, and screenshots")
    console.print("   - Press ESC to stop recording")
    console.print("   - PowerShell minimizes during recording\n")

    console.print("[bold]2. Generating a Playbook[/bold]")
    console.print("   - AI analyzes your recording")
    console.print("   - Creates a reusable playbook")
    console.print("   - Specify your goal (can be different from demo)\n")

    console.print("[bold]3. Executing Automation[/bold]")
    console.print("   - AgentR2 performs the task automatically")
    console.print("   - Uses AI to decide each action")
    console.print("   - Adapts to changes in the UI\n")

    console.print("[bold]Tips:[/bold]")
    console.print("   - Record slowly and deliberately")
    console.print("   - Use mouse clicks instead of keyboard shortcuts")
    console.print("   - Be specific about your goal")
    console.print("   - Start with max_steps=5 to test\n")

    Prompt.ask("\n[dim]Press Enter to continue[/dim]")


def require_llm_configured() -> bool:
    """Check LLM is configured. If not, offer to configure or return False."""
    if not is_config_placeholder():
        return True
    console.print("\n[red]LLM not configured.[/red] Please configure it first.\n")
    if Confirm.ask("[bold]Configure LLM now?[/bold]", default=True):
        interactive_configure_llm()
        return not is_config_placeholder()
    return False


def interactive_configure_llm():
    """Interactive LLM configuration"""
    console.print("\n[bold cyan]Configure LLM Provider[/bold cyan]\n")

    # Show current config
    config_path = get_config_path()
    try:
        config = get_config()
        model_cfg = config.get("model", {})
        if not is_config_placeholder():
            panel = Panel(
                f"[bold]Provider:[/bold] {model_cfg.get('provider', 'N/A')}\n"
                f"[bold]Model:[/bold] {model_cfg.get('model_name', 'N/A')}\n"
                f"[bold]Endpoint:[/bold] {model_cfg.get('api_base', 'N/A')}",
                title="[bold]Current Configuration[/bold]",
                border_style="cyan",
                box=box.ASCII,
            )
            console.print(panel)
            console.print()
    except Exception:
        config = {}

    # Select provider
    provider = Prompt.ask(
        "[bold]LLM Provider[/bold]",
        choices=["azure", "openai", "anthropic", "deepseek"],
        default="azure",
    )

    model_cfg = {"provider": provider}

    if provider == "azure":
        model_cfg["model_name"] = Prompt.ask(
            "[bold]Azure deployment name[/bold]",
            default="gpt-5.4",
        )
        model_cfg["api_base"] = Prompt.ask(
            "[bold]Azure endpoint URL[/bold]",
            default="https://your-endpoint.openai.azure.com/openai/v1",
        )

        # Run az login for Azure authentication
        console.print("\n[dim]Azure requires authentication via 'az login'.[/dim]")
        if Confirm.ask("[bold]Run 'az login' now?[/bold]", default=True):
            console.print("[dim]Launching Azure login...[/dim]")
            import subprocess
            result = subprocess.run(["az", "login"], shell=(sys.platform == "win32"))
            if result.returncode == 0:
                console.print("[bold green][OK] Azure login successful![/bold green]")
            else:
                console.print("[bold red][FAIL] Azure login failed.[/bold red]")
                console.print("[yellow]You can run 'az login' manually later.[/yellow]")
        else:
            console.print("[dim]Skipped. Make sure you run 'az login' before using Record-and-Run.[/dim]")

    elif provider == "openai":
        model_cfg["model_name"] = Prompt.ask(
            "[bold]Model name[/bold]",
            default="gpt-4o",
        )
        api_key = Prompt.ask(
            "[bold]OpenAI API key[/bold] (or set OPENAI_API_KEY env var)",
            default="",
        )
        if api_key:
            model_cfg["api_key"] = api_key

    elif provider == "anthropic":
        model_cfg["model_name"] = Prompt.ask(
            "[bold]Model name[/bold]",
            default="claude-sonnet-4-5-20250929",
        )
        api_key = Prompt.ask(
            "[bold]Anthropic API key[/bold] (or set ANTHROPIC_API_KEY env var)",
            default="",
        )
        if api_key:
            model_cfg["api_key"] = api_key

    # [shadow-ai patch] DeepSeek provider – see shadow/vendor/PATCHES.md
    elif provider == "deepseek":
        model_cfg["model_name"] = Prompt.ask(
            "[bold]DeepSeek model[/bold] (deepseek-flash supports images)",
            default="deepseek-flash",
        )
        model_cfg["api_base"] = Prompt.ask(
            "[bold]DeepSeek base URL[/bold]",
            default="https://api.deepseek.com",
        )
        api_key = Prompt.ask(
            "[bold]DeepSeek API key[/bold] (or set DEEPSEEK_API_KEY env var)",
            default="",
            password=True,
        )
        if api_key:
            model_cfg["api_key"] = api_key
        # Thinking mode is off by default: grounding calls use max_tokens=100.
        model_cfg["thinking"] = False

    # Build full config preserving data_paths
    full_config = config if isinstance(config, dict) else {}
    if "data_paths" not in full_config:
        full_config["data_paths"] = {
            "event_path": None,
            "instruction_path": None,
            "playbook_path": None,
        }
    full_config["model"] = model_cfg

    # Verify connection with a vision request (text + image)
    console.print("\n[dim]Verifying LLM connection (text + image request)...[/dim]")
    try:
        from PIL import Image as PILImage
        from src.llm.utils import model_loader

        llm = model_loader(full_config)

        # Create a small dummy image (100x100 solid color)
        dummy_img = PILImage.new("RGB", (100, 100), color=(70, 130, 180))
        message = llm.create_text_image_message(
            "This is a test image. Describe its color in a few words.",
            dummy_img,
        )
        response = llm.get_completion([message], timeout=30)
        console.print(
            f"[bold green][OK] Connection verified![/bold green] "
            f"Response: {response.strip()[:100]}"
        )
    except Exception as e:
        console.print(f"\n[bold red][FAIL] Verification failed:[/bold red] {e}")
        console.print("[yellow]Please check your credentials and try again.[/yellow]")
        if not Confirm.ask("\n[bold]Save config anyway?[/bold]", default=False):
            console.print("[yellow]Configuration not saved[/yellow]")
            return

    # Save config
    with open(config_path, "w", encoding="utf-8") as f:
        yaml.dump(full_config, f, default_flow_style=False, sort_keys=False)

    console.print(f"\n[bold green][OK] Configuration saved to {config_path}[/bold green]\n")


# ============================================================================
# Main Interactive Loop
# ============================================================================

@click.command()
def main():
    """Record-and-Run - Interactive CLI for AI-powered automation"""

    show_welcome()

    # First-run gate: must configure LLM or exit
    if is_config_placeholder():
        console.print("[yellow]LLM not configured. You must set it up before using Record-and-Run.[/yellow]\n")
        console.print("  [1] [bold]Configure LLM now[/bold]")
        console.print("  [2] [bold]Exit[/bold]\n")
        choice = Prompt.ask("[bold]Choose[/bold]", choices=["1", "2"], default="1")
        if choice == "2":
            console.print("\n[bold green]Goodbye![/bold green]\n")
            return
        interactive_configure_llm()
        # If still not configured after the flow (e.g. user didn't save), exit
        if is_config_placeholder():
            console.print("\n[red]LLM still not configured. Exiting.[/red]\n")
            return

    while True:
        choice = show_main_menu()

        try:
            if choice == "1":
                # Record
                result = interactive_record()
                if result and result[0] == 'generate':
                    if require_llm_configured():
                        result = interactive_generate(result[1])
                        if result and result[0] == 'execute':
                            interactive_execute(result[1])

            elif choice == "2":
                # Generate
                if require_llm_configured():
                    result = interactive_generate()
                    if result and result[0] == 'execute':
                        interactive_execute(result[1])

            elif choice == "3":
                # Execute
                if require_llm_configured():
                    interactive_execute()

            elif choice == "4":
                # List
                interactive_list()

            elif choice == "5":
                # Help
                show_help()

            elif choice == "6":
                # Configure LLM
                interactive_configure_llm()

            elif choice == "7":
                # Exit
                console.print("\n[bold green]Thank you for using Record-and-Run![/bold green]\n")
                break

        except KeyboardInterrupt:
            console.print("\n\n[yellow]Interrupted by user[/yellow]")
            if Confirm.ask("\n[bold]Return to main menu?[/bold]", default=True):
                continue
            else:
                break

        except Exception as e:
            console.print(f"\n[bold red]Error:[/bold red] {e}")
            console.print(f"[dim]{type(e).__name__}[/dim]\n")
            import traceback
            traceback.print_exc()

            if not Confirm.ask("\n[bold]Return to main menu?[/bold]", default=True):
                break


if __name__ == "__main__":
    main()
