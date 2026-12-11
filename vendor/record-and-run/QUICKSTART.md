# Record-and-Run Quick Start Guide

Get Record-and-Run running in 5 minutes!

## What is Record-and-Run?

Record-and-Run is an AI-powered automation agent that:
1. **Records** your demonstration of a task
2. **Generates** a reusable playbook from the recording
3. **Executes** the task automatically with a new goal

**Example**: Record downloading 1 image → Record-and-Run downloads all 50 images

---

## Installation (2 minutes)

### Prerequisites

- Windows 10/11
- Conda or Miniconda installed
- LLM API access (Azure OpenAI, OpenAI, or Anthropic)

### Setup

```bash
# 1. Activate conda environment
conda activate recordnrun

# 2. Install (if not already done)
pip install -e .
cd app && pip install -e . && cd ..

# 3. Test CLI
python -m app.cli list
```

Expected output: A table showing available sessions (may be empty on first run)

---

## Your First Automation (5 minutes)

### Scenario: Automate Form Filling

Let's automate filling out a web form.

### Step 1: Record a Demonstration

```bash
python -m app.cli record --session-id form_demo
```

**Do this during recording:**
1. Open browser
2. Navigate to the form
3. Fill in one form entry
4. Submit
5. Press **ESC** to stop recording

### Step 2: Generate Playbook

```bash
python -m app.cli generate form_demo
```

**When prompted for goal**, enter:
```
Fill out the form for all 10 entries from the Excel file
```

Record-and-Run will use AI to analyze your recording and create a playbook.

### Step 3: Execute Automation

```bash
python -m app.cli execute form_demo --max-steps 20
```

Watch as Record-and-Run:
- Takes screenshots
- Locates UI elements automatically
- Executes mouse clicks and keyboard typing
- Fills out all 10 form entries automatically

---

## Commands Reference

### Record

```bash
# Record a new session
python -m app.cli record

# Record with specific ID
python -m app.cli record --session-id my_task
```

**Tips:**
- Go slow and deliberate
- Wait for pages/apps to load
- Use mouse clicks (not keyboard shortcuts)
- Press ESC to stop

### Generate

```bash
# Generate playbook for a session
python -m app.cli generate <session-id>
```

**Tips:**
- Be specific about your goal
- Mention data sources (Excel, webpage, etc.)
- Example: "Download all 100 images from pages 1-10"

### Execute

```bash
# Execute automation
python -m app.cli execute <session-id>

# With step limit
python -m app.cli execute <session-id> --max-steps 10
```

**Tips:**
- Start with --max-steps 5 to test
- Don't touch mouse/keyboard during execution
- Check logs if something fails

### List & Show

```bash
# List all sessions
python -m app.cli list

# Show session details
python -m app.cli show <session-id>
```

---

## How It Works

### Simple View

```
1. You demonstrate a task (record)
   ↓
2. AI learns the pattern (generate)
   ↓
3. AI executes automatically (execute)
```

### Technical View

```
Your Computer (Windows)
├─ 1. Capture screenshot
├─ 2. LLM decides action       → LLM API
├─ 3. LLM predicts coordinates → LLM API
├─ 4. Execute with PyAutoGUI
└─ 5. Capture result screenshot
```

Supports Azure OpenAI, OpenAI, and Anthropic via LiteLLM.

---

## Example Use Cases

### 1. Data Entry

**Demo**: Enter 1 customer record
**Goal**: Enter all 100 customer records from CSV

### 2. Web Scraping

**Demo**: Download 1 product image
**Goal**: Download all product images from pages 1-50

### 3. Report Generation

**Demo**: Create one weekly report
**Goal**: Create monthly reports for all departments

### 4. Email Management

**Demo**: Send 1 status email
**Goal**: Send personalized status emails to all clients

---

## Troubleshooting

### "Session not found"

```bash
# List all sessions
python -m app.cli list

# Use exact session ID from the list
```

### "Screenshot capture failed"

```python
from mss import mss
with mss() as sct:
    print(sct.monitors)
    screenshot = sct.grab(sct.monitors[1])
    print(f"Captured: {screenshot.size}")
```

### Actions Execute in Wrong Location

- Ensure Windows display scaling is **100%**
- Settings > Display > Scale = 100%

### Authentication Errors

```bash
# Azure OpenAI
az login

# OpenAI / Anthropic: check API key in configs/config.yaml
```

---

## Tips for Best Results

### Recording

- Go slow during demonstration
- Use consistent actions
- Wait for page loads between actions
- Don't use keyboard shortcuts if UI clicking is clearer

### Goal Setting

- Be specific: "Download all 50 images from GitHub repo"
- Specify data source: "Use data from Excel file customers.xlsx"
- Set clear completion criteria

### Execution

- Start with --max-steps 5 to test
- Watch first few steps to catch errors
- Keep hands away during execution

---

## Performance

**Recording**: Instant capture of inputs
**Generation**: ~60 seconds for 40-50 events
**Execution**: ~5-8 seconds per step

**Example**: 20 automation steps = ~2-3 minutes total

---

## Check Logs

```bash
# View execution logs
# Location: data/session_<id>/run_<timestamp>/agent_log.txt
```

---

## Next Steps

- **INSTALLATION.md** - Detailed installation and config guide
- **CLAUDE.md** - Full project documentation
