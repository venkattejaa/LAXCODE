# LAXCODE

[![CI](https://github.com/venkattejaa/LAXCODE/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/venkattejaa/LAXCODE/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)

**An AI coding assistant for your terminal that asks before it changes anything.**

Tell it what you want in plain words. It reads your project, edits files, runs your tests and explains
what it did. It works with free models from NVIDIA, with OpenAI, Claude and seven more services, or with a model on
your own computer. MCP servers and plugins give it more tools.

![A real LAXCODE session: it finds a bug, shows the change, asks, and runs the tests](docs/demo.svg)

## Install

You need [Python 3.10 or newer](https://www.python.org/downloads/) and [Git](https://git-scm.com/downloads).

```bash
pip install git+https://github.com/venkattejaa/LAXCODE.git
laxcode setup
```

`laxcode setup` asks where the model should run, takes your key, shows the models you can use and checks
that the one you pick works.

| Provider | Cost | What you need |
|---|---|---|
| `nvidia` | Free | A key from [build.nvidia.com](https://build.nvidia.com) |
| `groq`, `google`, `openrouter`, `mistral`, `cerebras`, `sarvam`, `deepseek` | See their sites | A key from that service |
| `openai` | Paid | A key from [platform.openai.com](https://platform.openai.com) |
| `anthropic` | Paid | A key from [platform.claude.com](https://platform.claude.com) |
| `local` | Free | [Ollama](https://ollama.com), LM Studio, llama.cpp or any other OpenAI-compatible server |

The model has to support tool calls. With a cloud provider, the parts of your project that LAXCODE reads
are sent to that provider. With `local`, they go only to the address you enter.

**Using Ollama?** On most computers it gives a model only 4,096 tokens, and quietly forgets the start of anything
longer. Raise the context length in the Ollama app under Settings, to 16,000 or more if your memory allows. LAXCODE
tells you when a conversation gets too long for it, before anything is forgotten. Models whose names end in `cloud`
run on Ollama's servers, not on your computer.

## Never stuck at a limit

Save as many keys as you like, for as many services as you like, and put more models behind the first one:

```bash
laxcode keys add groq                          # asks for the key, hidden while you type
laxcode backups add groq openai/gpt-oss-120b   # answers when the first model can't
laxcode backups                                # who answers, in order
```

When a key reaches its limit, LAXCODE goes on with the next key at once, and then with your backups, and tells you when
another model answers. It leaves a key alone for as long as the service asks. Your project only goes to models in that
list: a local model is never replaced by a cloud one unless you add it. Keys of the same account often share one limit, so a
second service helps more than a second key. Please keep to each service's own rules about accounts.

## Use

Open a terminal in your project, then:

```bash
laxcode                                      # chat
laxcode "Why does test_price.py fail?"       # one task
laxcode models                               # the models you can use now
laxcode --provider local --model qwen3:8b    # something else, only for this run
```

Answers appear while the model writes them. In a chat, Ctrl+C stops the current task and `/exit` leaves.

| Command | What it does |
|---|---|
| `/read FILE` | Show a file |
| `/glob PATTERN` | Find files by name, such as `**/*.py` |
| `/grep PATTERN` | Search inside files |
| `/new` | Start a new conversation |
| `/compact` | Go on with a summary, when a conversation gets long. The whole one stays saved |
| `/sessions` and `/resume ID` | List saved conversations and continue one |
| `/model` | Show the models, or switch in the middle of a chat: `/model groq NAME` |
| `/keys` and `/backups` | Show and change your keys and backup models |
| `/mcp` and `/plugins` | Show and change MCP servers and plugins |
| `/tools` and `/config` | Show what LAXCODE can do, and your settings |

**Project rules.** Put a file called `AGENTS.md` in the folder where you start LAXCODE, and it follows what you write
there, in plain words. Other coding assistants read the same file. It can't switch off the questions below. With
`--yes` there are no questions, so don't use that in a project from someone you don't know.

```markdown
Use Python 3.12 and type hints. Tests are in tests/ and run with pytest.
Never edit the files in migrations/.
```

## MCP servers

[MCP](https://modelcontextprotocol.io) servers give LAXCODE more tools: a browser, your issue tracker, a database.

```bash
laxcode mcp add files npx -y @modelcontextprotocol/server-filesystem .   # a program on this computer
laxcode mcp add docs https://example.com/mcp                             # a service on the web
laxcode mcp                                                              # what runs, and what went wrong
```

Programs, web services (also the older kind with SSE) and services that want you to sign in all work. For a sign-in, type
`/mcp login NAME` in a chat, and your browser opens. MCP needs Python 3.11 or newer.

- **You are asked before every step of a server**, with everything it is given. To let one tool run without asking, add
  `"allow": ["tool_name"]` to the server in `~/.laxcode/mcp.json`.
- **A project can bring servers too**, in a file called `.mcp.json`, the same one other assistants use. Starting one runs a
  command that somebody else wrote, so LAXCODE shows it and asks first, and again when it changes.
- A server gets your user name and a few harmless settings, but not your API keys. Give it what it needs with `--env NAME=VALUE`, or
  write `${NAME}` in the file to take it from your environment.

## Plugins

A plugin is a folder with commands, skills and MCP servers. The layout is the one of Claude Code plugins, so many of those
work here too. Hooks and agents in them are not used.

```bash
laxcode plugins add OWNER/REPO         # from GitHub. Add a name if the repository offers several
laxcode plugins add ./my-plugin        # from a folder
laxcode plugins                        # what you have
```

You see everything it brings before you say yes. For your own commands you need no plugin: a file
`~/.laxcode/commands/review.md` becomes `/review`, and `$ARGUMENTS` in it stands for the words after it. A project can have some in
`.laxcode/commands`. A skill is a file `skills/NAME/SKILL.md` with instructions that the model reads when a task needs them.

## What it may do

| Without asking | Only after you say yes |
|---|---|
| Read, list and search files in the project | Create or change a file. You see the exact change |
| Check Python code with ruff | Run a shell command. You see the exact command |
| | Run the tests |
| Read a skill | Read a file that usually holds keys, such as `.env` |
| | Every step of an MCP server |

- Every yes counts once. Pressing Enter means no, and after a no the remaining steps are skipped.
- File tools only work inside the folder you started LAXCODE in.
- A few destructive commands, such as deleting a whole disk, are refused even after a yes.
- In a script there is nobody to ask, so changes are refused. `--yes` allows everything: use it only
  where nothing can break, such as a container.

**What this does not protect you from:** LAXCODE is not a sandbox. A command you allow runs with all your
rights and can reach outside the project. The list of refused commands is a safety net, not a guarantee.
Read what you allow, and keep your work in Git.

## Settings

Everything is in `.laxcode` in your home folder: `config.json`, your keys and your conversations. Keys are
plain text files that only your user account should be able to read, and they are never shown or put in
`config.json`. Each has one key on every line. You can also use environment variables such as `NVIDIA_API_KEY`,
`GROQ_API_KEY`, `GEMINI_API_KEY` or `GROQ_API_KEY_2`, and those come first.

`config.json` also holds `max_tokens` (the longest answer), `timeout` (the seconds to wait for a silent model), `temperature`, `top_p`,
`show_tokens` and `auto_save`. Set `auto_save` to `false` to keep no conversations.

## If something goes wrong

| Message | What to do |
|---|---|
| `laxcode` is not recognized | Run it as `python -m laxcode` |
| No API key | Run `laxcode setup` |
| The provider can't run the model | Providers retire models, and some lists show models that are not ready. Run `laxcode setup` again and choose another |
| This conversation is too long | Go on with a summary with `/compact`, or start over with `/new` |
| Could not connect to the local model server | Start Ollama or LM Studio, and check the address in `laxcode setup` |

Anything else: [open an issue](https://github.com/venkattejaa/LAXCODE/issues).

## Status

Version 1.5 has automatic tests on Windows, macOS and Linux. NVIDIA has been used with real models. All other
services and local servers have so far only been tested against stand-in servers, so reports are welcome.

[What changed](CHANGELOG.md) · [How to contribute](CONTRIBUTING.md) · [Security](SECURITY.md) · [MIT license](LICENSE)

Made by [Sugali Venkata Teja Naik](https://github.com/venkattejaa), who also makes
[Laxmana](https://github.com/venkattejaa/laxmana), a personal assistant that asks first too.
