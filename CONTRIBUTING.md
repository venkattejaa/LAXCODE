# Contributing

Bug reports, ideas and pull requests are welcome. For a larger change, please open an issue first so we can
agree on it.

## Set up

```bash
git clone https://github.com/venkattejaa/LAXCODE.git
cd LAXCODE
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

## Before a pull request

```bash
ruff check .
ruff format .
pytest
```

The tests need no API key: they use stand-in servers. Please add a test that fails without your change. Never
put a destructive command in a test in a way that could run it.

## A new tool

Add a class to a file in `laxcode/tools/` and import it in `laxcode/tools/__init__.py`:

```python
@register_tool
class CountTool(Tool):
    """Count lines"""

    name = "count"
    description = "Count the lines of a text file in the workspace."
    parameters = [ToolParameter("file_path", "string", "Path of the file")]

    async def execute(self, file_path: str) -> ToolResult:
        try:
            return ToolResult.ok(str(len(load_text(workspace_path(file_path)).splitlines())))
        except (ValueError, OSError) as e:
            return ToolResult.fail(str(e))
```

- Every path goes through `workspace_path`.
- A tool that changes something or runs a program sets `dangerous = True`. Its `preview` has to show the user
  everything that matters.

## A new provider

If it speaks OpenAI's format, a subclass of `CompatibleProvider` with a label and an address is enough (see
`nvidia_nim.py`). Otherwise write `chat` and `_headers` (see `anthropic.py`). Add it to `PROVIDERS`.

By contributing you agree that your work is published under the [MIT license](LICENSE).
