# If it doesn't start

- **Windows, "The process cannot access the file because it is being used by another process" while installing `pywin32`:** Windows Search or Defender opened a freshly written file mid-install, and uv does not retry. Install with pip instead, which does:

  ```powershell
  python -m venv "$env:USERPROFILE\.venvs\orcaslicer-mcp"
  & "$env:USERPROFILE\.venvs\orcaslicer-mcp\Scripts\python" -m pip install orcaslicer-mcp
  ```

  Then set `"command"` to `C:\Users\<you>\.venvs\orcaslicer-mcp\Scripts\orcaslicer-mcp.exe` with no `args`. Upgrade later with the same pip command plus `-U`.
- **macOS, a GUI client set up with the config file:** apps started from the Dock don't get your terminal's PATH, so `"command": "uvx"` can fail without a message. Run `which uvx` in Terminal and put the full path it prints (usually `~/.local/bin/uvx`) in `"command"`.
- **A client that probes the newer MCP protocol first:** the server answers every stdio connection with the classic `initialize` handshake, because some clients send `server/discover` and then `initialize` anyway, which the MCP SDK would refuse. Set `ORCA_MCP_PROTOCOL=auto` to let the client's first request choose instead.
- **Updates:** take new OrcaSlicer MCP builds from the [releases page](https://github.com/MaxEllis/OrcaSlicer/releases). The build checks there for you; stock OrcaSlicer's own updates would remove the API. To update a plugin you installed from a file, install the newer file over it. OrcaSlicer then turns the plugin off and asks for its permissions again: click **Yes**, then tick **Activate** again.
- **OrcaSlicer on another port or another computer:** on this computer the connector finds OrcaSlicer's port by itself. The build uses 13130 and the plugin 13131, so both can be open at once, and then the connector uses the build. Set `ORCA_API_URL` for OrcaSlicer on another computer with **Allow LAN access** turned on there, or to pick one of the two by its port. With `ORCA_API_TOKEN` set by hand, `ORCA_API_URL` defaults to `http://127.0.0.1:13130`.
- **Clients that rewrite their own config file** (Claude Desktop) drop servers added by hand, so use the `.mcpb` extension there.
- **Too many tools:** orcaslicer-mcp has 95 tools (28 with the plugin), and some AI apps limit how many they pass to the model. Set `ORCA_MCP_TOOLS=core` for a [short list](tools.md#which-tools-are-offered) of 26. VS Code's agent mode allows 128 per chat, counted across every connector; if you go over, open the tools picker in the Chat view and switch off the connectors or tools you don't use. In Cursor, older versions send only the first 40 MCP tools to the model and say so in Cursor's MCP settings: turn off the tools you don't need there. Since early 2026 Cursor loads tool descriptions only when they are needed ([dynamic context discovery](https://cursor.com/blog/dynamic-context-discovery)), so the limit should no longer get in the way, though Cursor hasn't said it is gone. If your app still warns, switch off other connectors you aren't using, or the tool groups you don't need (the [tools page](tools.md) lists them).
