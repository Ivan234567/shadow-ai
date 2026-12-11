<h1 align="center"><img src="assets/logo.png" alt="Record-and-Run" width="100" /> Record-and-Run</h1>
<p align="center">
  <strong>Record once. Run your way.</strong>
</p>

<p align="center">
  <a href="#getting-started">Get Started</a> &nbsp;&bull;&nbsp;
  <a href="#record-and-run">About</a> &nbsp;&bull;&nbsp;
  <a href="#how-it-works">How It Works</a> &nbsp;&bull;&nbsp;
  <a href="#demos">Demos</a> &nbsp;&bull;&nbsp;
  <a href="#architecture">Architecture</a>
</p>

---
## Today's computer-use agents struggle with real-world tasks:

- **Planning failures** &mdash; the agent doesn't know _how_ to navigate proprietary or unfamiliar software.
- **Ambiguous intent** &mdash; there are many ways to do something, but you want it done _your_ way (e.g., use Edge, not Chrome; post to _this_ Slack channel, not that one).

A short screen recording is the most natural and efficient way to show an agent exactly what to do and how to do it.

## Record-and-Run

**Record-and-Run** turns a single demonstration into a reusable automation. You record yourself performing a task once, and the agent learns to repeat it &mdash; or adapt it to similar tasks &mdash; autonomously.

All you need is a Vision LLM API (GPT-4o, GPT-5, Claude, etc.). No model fine-tuning. No server infrastructure. Just record, generate, and run.

| | |
|---|---|
| **Less ambiguity, more efficiency** | The agent follows what you showed &mdash; fewer clarification questions, faster execution. |
| **Your routines, your way** | Consistent, predictable outcomes that match your preferred workflow. |
| **Handles unfamiliar software** | Higher success rate on uncommon apps, unseen UIs, and proprietary tools. |
| **Improved safety** | Built-in guardrails reduce risk &mdash; no arbitrary app launches, confirms risky actions. |
| **Generalizes beyond the demo** | Adapt to similar tasks without re-recording. Show it once for tickets to USA vs. Australia; ask it to check Belgium vs. Egypt. |

---

## Getting Started

> **Currently supports Windows only.**

1. Double-click **`install.bat`** to install.
2. Double-click **`run.bat`** and follow the instructions.

---

## Demos

### Example 1: Check World Cup ticket prices and send to Slack

Automate everyday tasks end-to-end. Here the agent checks live ticket prices on StubHub and reports the results to Slack &mdash; all from a single demonstration.

**User demonstrates:** Check the World Cup ticket price on StubHub for USA vs. Australia, then send a screenshot to Slack.

**Agent performs a similar task:** Check Belgium vs. Egypt World Cup ticket prices for 3 people on StubHub and send the lowest price with section number to Slack &mdash; using guest mode.

<table>
<tr>
<td align="center"><strong>User Recording</strong></td>
<td align="center"><strong>Agent Execution</strong></td>
</tr>
<tr>
<td align="center">

https://github.com/user-attachments/assets/5faabf6f-d3ab-40ec-9f47-147a54587eaa

</td>
<td align="center">

https://github.com/user-attachments/assets/07c74665-1b26-42e4-ae87-2c0e35d69982

</td>
</tr>
</table>

### Example 2: Fetch earnings data and add to an existing database

See how the agent orchestrates across multiple AI systems to complete a task. It fetches financial data from Google AI Mode search, then hands off to Copilot to merge it into an existing dataset.

**User demonstrates:** Find the previous earnings numbers for MSFT and put them in a CSV file.

**Agent performs a similar task:** Look up AAPL earnings the same way, then use Copilot to merge the data from `msft_earnings.csv` into `appl_and_msft_earnings.csv`.

<table>
<tr>
<td align="center"><strong>User Recording</strong></td>
<td align="center"><strong>Agent Execution</strong></td>
</tr>
<tr>
<td align="center">

https://github.com/user-attachments/assets/4b0d2900-9b48-4080-82a0-04fc6e55a892

</td>
<td align="center">

https://github.com/user-attachments/assets/8ff62839-7756-4bc5-978d-ce272e39019c

</td>
</tr>
</table>

---

## How It Works

Record-and-Run uses a simple three-phase workflow:

```
  Record                  Generate                 Execute
  --------               -----------              ----------
  Show the agent         AI creates a             Agent performs
  how to do it           reusable playbook        the task autonomously

  +------------+         +----------------+       +----------------+
  | Keyboard   |         | Screenshot     |       | Screenshot     |
  | + Mouse    | ------> | + Event        | ----> | + Playbook     |
  | + Screen   |         |   Analysis     |       | + LLM Agent    |
  +------------+         +----------------+       +----------------+

  Press ESC to stop      Adapts to your           Clicks, types, scrolls
                         specific goal            just like you would
```

**Phase 1 &mdash; Record:** Capture your keyboard, mouse, and screen as you perform a task.

**Phase 2 &mdash; Generate:** A Vision LLM analyzes your screenshots and actions, then produces a natural-language playbook. Optionally specify a different goal to generalize the recording.

**Phase 3 &mdash; Execute:** The agent follows the playbook step-by-step, using LLM-based visual grounding to locate UI elements and perform actions autonomously.

---

## Architecture

```
+-------------------------------------------------------------+
|                    Your Windows Machine                      |
|                                                              |
|   +--------------+    +---------------+    +---------------+ |
|   |  Recorder    |--->|  Instructor   |--->|   AgentR2     | |
|   |              |    |               |    |               | |
|   |  pynput      |    |  Screenshot   |    |  Playbook     | |
|   |  mss         |    |  + LLM        |    |  + LLM        | |
|   |  screenshots |    |  analysis     |    |  grounding    | |
|   +--------------+    +---------------+    +-------+-------+ |
|                                                    |         |
|                                             PyAutoGUI        |
|                                           (click, type,      |
|                                            scroll, etc.)     |
+-----------------------------+-------------------------------+
                              |
                     LLM API (via LiteLLM)
                    Azure / OpenAI / Anthropic
```

---

## Tips for Best Results

**Recording:**
- Go slow and deliberate &mdash; wait for pages to fully load.
- Prefer mouse clicks over keyboard shortcuts for clearer intent.
- Press **ESC** when finished.

**Goal setting:**
- Be specific: _"Download all 50 images from pages 1-10"_
- Mention data sources: _"Use the customer list in customers.xlsx"_

**Execution:**
- Don't touch the mouse or keyboard while the agent runs.
- Set Windows display scaling to **100%** for accurate coordinate mapping.

---

## Contributing

Contributions are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines,
including the Microsoft Contributor License Agreement (CLA) requirements.

This project has adopted the
[Microsoft Open Source Code of Conduct](https://opensource.microsoft.com/codeofconduct/).
For more information, see the
[Code of Conduct FAQ](https://opensource.microsoft.com/codeofconduct/faq/) or
contact <opencode@microsoft.com> with any additional questions or comments.

## Third-party code

Record-and-Run depends on several open-source libraries, including
[LiteLLM](https://github.com/BerriAI/litellm) (multi-provider LLM client),
[pynput](https://github.com/moses-palmer/pynput) (input capture),
[mss](https://github.com/BoboTiG/python-mss) (screenshot capture),
[PyAutoGUI](https://github.com/asweigart/pyautogui) (action execution),
[Pillow](https://github.com/python-pillow/Pillow), and
[OpenCV](https://github.com/opencv/opencv-python). See the
[NOTICE](NOTICE) file for the full list and licenses.

## Security

Please report security vulnerabilities as described in [SECURITY.md](SECURITY.md).
Do not file public GitHub issues for security problems.

## Trademarks

This project may contain trademarks or logos for projects, products, or
services. Authorized use of Microsoft trademarks or logos is subject to and must
follow [Microsoft's Trademark & Brand Guidelines](https://www.microsoft.com/en-us/legal/intellectualproperty/trademarks/usage/general).
Use of Microsoft trademarks or logos in modified versions of this project must
not cause confusion or imply Microsoft sponsorship. Any use of third-party
trademarks or logos are subject to those third-party's policies.

## License

This project is licensed under the [MIT License](LICENSE).
