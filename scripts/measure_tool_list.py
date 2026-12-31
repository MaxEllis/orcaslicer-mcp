#!/usr/bin/env python3
"""What each tool list costs the model: tools, characters of tools/list JSON, and about how many tokens.

    uv run python scripts/measure_tool_list.py

Tokens are characters over four, a rule of thumb; the real count depends on the model and on how the app passes tools.
"""
import asyncio
import json
import os

from orcaslicer_mcp import server, toolsets

CASES = [("build, auto (or all)", "auto", False, False), ("build, core", "core", False, False),
         ("build, read-only", "auto", False, True), ("build, core, read-only", "core", False, True),
         ("plugin, auto", "auto", True, False), ("plugin, core", "core", True, False),
         ("plugin, read-only", "auto", True, True)]


def main() -> None:
    tools = asyncio.run(server._all_tools())
    print("| List | Tools | Characters | Tokens, about |\n|---|---|---|---|")
    for name, mode, plugin, read_only in CASES:
        os.environ[toolsets.TOOLS_ENV] = mode
        os.environ[toolsets.READ_ONLY_ENV] = "1" if read_only else "0"
        listed = toolsets.offered(tools, plugin)
        chars = len(json.dumps([t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in listed],
                               separators=(",", ":"), ensure_ascii=False))
        print(f"| {name} | {len(listed)} | {chars:,} | {round(chars / 4, -2):,.0f} |")


if __name__ == "__main__":
    main()
