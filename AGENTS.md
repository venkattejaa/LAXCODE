# Notes for coding agents

LAXCODE is a terminal coding assistant in Python 3.10+. It depends only on `rich` and `aiohttp`.

| Path | What it holds |
|---|---|
| `laxcode/main.py` | The command line, setup and the chat loop |
| `laxcode/core/agent.py` | The conversation loop and the approval question |
| `laxcode/core/session.py` | Saved conversations |
| `laxcode/providers/` | NVIDIA, OpenAI, Claude and local servers |
| `laxcode/tools/` | Everything the model can do |
| `laxcode/config/manager.py` | Settings and keys |

Check every change with `ruff check .`, `ruff format .` and `pytest`.

Rules that must not break:

- A tool that changes files or runs programs asks the user first (`dangerous = True`), and `preview` hides
  nothing.
- Every path from the model goes through `workspace_path`.
- API keys are never printed, logged or written to `config.json`.
- Messages are only added to the end of a conversation, and every tool call gets a result. Providers refuse the
  conversation otherwise.
- Tests use stand-in servers and never run a destructive command.
