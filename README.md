# ArtCraft plugin

Connect 11 creative applications and ArtCraft Launcher through one local MCP server. Each app keeps its own session. The launcher provides app discovery, tool search, schema lookup and invocation. Use app-prefixed tools for direct document editing. PdfCraft exposes its full catalog through compact search.

## Requirements

macOS, Python 3.9 or newer, ArtCraft Launcher in /Applications and matching app CLIs. Standalone tools are discovered in ~/.local/bin. Use update.py --local to check available apps. Use --apply only to update verified official CLIs. On other platforms provide the upstream app CLIs and craft-ai-mcp on PATH. Their availability and behavior have only been verified on macOS. The signed binary updater is macOS-only. Some backends allow reads and writes under the home directory.

To use the four launcher tools, enable **Settings > AI agents > Let AI agents use Craft apps** in ArtCraft Launcher. With this setting off, discovery works and the launcher rejects tool calls.

## Install

```sh
codex plugin marketplace add fashionwonderland/artcraft-codex-plugin
codex plugin add artcraft@wonderland-local
```

Open a new local chat and select the plugin. Ask it to inspect an open document or create a new file in a headless session.

## Verification and updates

Run `python3 -BI artcraft/check.py` from the repository root. Add `--live` to check discovery across installed backends and verify the compact PDF catalog. The server checks stable GitHub Releases (or stable version tags when there is no release) weekly while running. To install a newer release, refresh the Git marketplace with `codex plugin marketplace upgrade wonderland-local` and run the plugin add command again.
