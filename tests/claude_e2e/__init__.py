"""H-05: automated end-to-end tests that drive a real Claude agent against ``saf-mcp-server``.

Claude (through the Claude Agent SDK and the owner's subscription token, never an API key) talks to
the MCP server over stdio; the server reads and writes a freshly seeded HubSpot emulator. Each run
is graded from the tool-call trace, the emulator database after the run and Claude's structured
final answer. ``scripts/run_claude_e2e.py`` is the entry point; the grading logic and the
no-extra-payment guards are unit-tested offline with recorded traces (``tests/claude``).
"""
