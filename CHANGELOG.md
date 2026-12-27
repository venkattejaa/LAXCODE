# Changelog

## Unreleased

- New: MCP servers. Programs, web services and services with a sign-in give LAXCODE more tools, and you are asked before every step. A server from a project starts only after you have seen its command and said yes. Needs Python 3.11 or newer.
- New: plugins with commands, skills and MCP servers, in the layout of Claude Code plugins. Your own commands and skills go in `~/.laxcode`.
- New: as many keys as you like, and backup models. When a key reaches its limit or a service is down, the next key or model in your list answers at once, and LAXCODE tells you. See `/keys` and `/backups`.
- New services: Groq, Google Gemini, OpenRouter, Mistral, Cerebras, Sarvam and DeepSeek.
- `/model` switches the model in the middle of a conversation.
- Safer with folders from others. On Windows, a project can no longer bring its own `git`, `npx` or `node` that runs in place of the real one. To run a program in the folder, write `.\\` in front, as in PowerShell.
- Safer paths: LAXCODE never opens a path on another computer, which would show that computer your Windows login. `lint` asks first when the project's settings for ruff lead to another file.
- Safer questions: characters nobody can see are shown, long gaps of empty lines become a note, and a question about an MCP server says when it gets one of your keys. No text from a server, a plugin or a model can control your terminal.
- A key is never sent to an address with `http://`, except on your own computer.
- When a service says how long a limit lasts, LAXCODE waits that long or tells you, instead of trying again for nothing.

## 1.5.1 (2026-12-27)

- With Ollama, a long conversation no longer loses its start without a word. When there is no room left, Ollama leaves out the oldest messages, such as what you asked for, and answers as if nothing had happened. LAXCODE now counts along, keeps room for the answer, stops before that happens and points you to `/compact`.
- A local model that thinks first can use up all its room before it says a word. LAXCODE now asks it once more without thinking.
- `/compact` tries a shorter record when a local model has no room for the first one, for example because it is full of numbers.

## 1.5.0 (2026-12-27)

- New: `/compact`. When a conversation gets too long for the model, you can go on with a summary of it instead of starting over. The model writes it, you see it, and the whole conversation stays saved.
- The list of steps tells a step you said no to (`not run`) from one that went wrong (`failed`). Before, both said `no`.
- When a command or a test run takes too long and is stopped, the model now sees what it printed until then, such as the test that hangs.
- A command that prints without end can no longer fill the memory. LAXCODE keeps the start and the end of the output.
- Ctrl+C also keeps the text when it comes at the very moment LAXCODE is working on a new piece of the answer.

## 1.4.0 (2026-12-27)

- You see the answer while it is written, with NVIDIA, OpenAI and local models. Claude's answers still come in one piece.
- A long answer no longer fails after 5 minutes. The time limit now only counts how long the model says nothing, which helps with slow models on your own computer.
- Ctrl+C keeps what was already written, so you can say "go on".
- LAXCODE follows the project rules in `AGENTS.md`, a file that other coding assistants read too. It can't switch off the questions. With `--yes` you get a warning, because then there are none.
- On Windows, commands find the real Python. Before, `python` could open the Microsoft Store's placeholder, and the model believed Python was not installed.

## 1.3.1 (2026-12-27)

- When a conversation is too long for the model, LAXCODE says so and what to do. Before, you got the provider's raw error on every message.
- A step from an answer that was cut off is no longer run. It could have been incomplete, such as a file without its end.
- Ollama gives most models only 4,096 tokens and quietly forgets the rest. LAXCODE now notices and tells you how to raise it.
- If a provider lists a model but can't run it, the error says so, and no longer shows your account number.
- `laxcode models` leaves out one more model that can't chat.

## 1.3.0 (2026-12-27)

Every NVIDIA model that 1.2.0 offered has been retired, so 1.2.0 no longer works. This version does, and most of the code is new.

**Now it asks first**

- Changing a file, running a command or the tests, and reading files that usually hold keys all need your yes. You see the exact change or command. Before, commands and edits ran without asking.
- Every tool stays inside the project folder. Before, searching and listing did not, and a folder whose name started the same as the project's was also open.

**Models**

- `laxcode models` shows what your provider offers right now, and `laxcode setup` checks your choice.
- Local models through Ollama, LM Studio and other OpenAI-compatible servers.
- Claude can use tools. OpenAI models get the conversation in the correct form.
- Busy servers are tried again, and errors say what to do.

**Fixed**

- `apply_diff` could put lines in the wrong place or keep the marks of the diff. Now a diff is applied only if every part fits.
- `edit` could replace a whole file when asked to create it, and changed Windows line endings.
- `grep` only searched a few kinds of files.
- A command that took too long kept running in the background.
- Ctrl+C stops the task and keeps the conversation. The end of input no longer makes an endless loop.
- Conversations are saved and can be continued with `/resume`.

**Removed**

- The animations, and eight packages that were installed but not needed.
- Python 3.9, which never worked.

## 1.2.0 (2026-04-27)

- New tools: `apply_diff`, `run_tests` and `lint`.
- `edit` can create files.
- Fixes for Windows terminals.
