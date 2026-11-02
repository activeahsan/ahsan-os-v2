# Ahsan Obsidian tools for ChatGPT Desktop

The personal `ahsan-obsidian` plugin starts `obsidian_mcp.py` locally through the Core Python environment. It searches and writes only inside the configured Obsidian vault.

Installed plugin source: `%USERPROFILE%\plugins\ahsan-obsidian`

Tool behavior:

- `search_obsidian(query)`: note paths and short excerpts.
- `read_obsidian_note(path)`: one selected Markdown note within the vault.
- `save_to_obsidian(text)`: a new inbox note, returning the exact saved text and path.
- `get_ahsan_os_status()`: local vault and worker-log availability.

The plugin is installed in the personal Codex marketplace. A new desktop Chat or Work conversation may need the plugin enabled from the Plugins menu; restart the desktop app if it was open during installation. The server is local and cannot serve cloud-only or mobile conversations while this PC is off.

Reinstall its Python dependency with:

```powershell
.\.venv\Scripts\python.exe -m pip install -r integrations\chatgpt\requirements.txt
```

Validate transport without exposing note content:

```powershell
.\.venv\Scripts\python.exe tools\check_obsidian_mcp.py
```
