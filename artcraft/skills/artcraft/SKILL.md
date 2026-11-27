---
name: artcraft
description: Choose and coordinate the local ArtCraft apps for design, image, vector, motion, video, document, spreadsheet, presentation, PDF, and software investigation work.
---

Use the ArtCraft tools exposed by the local ArtCraft plugin. Tool names start with the app name followed by `__`.

Choose the app by the artifact:

- FigCraft: interface design, prototypes, components, and design systems.
- DesignCraft: page layout, typography, print, and PDF output.
- PhotoCraft: raster image editing and image export.
- VectorCraft: vector illustration and SVG output.
- EffectCraft: motion graphics and compositing.
- FilmCraft: video editing and export.
- GridCraft: spreadsheets, formulas, and charts.
- WordCraft: documents and page-based text.
- DeckCraft: slides, presentations, and PPTX. It can work on an open deck when the app was started with its local control port.
- PdfCraft: inspect and edit PDFs, pages, forms, and annotations. Open the approved file in the plugin session. Use command_list, command_run, and command_batch for operations beyond the core tools.

- Craft Anything: evidence-based investigation of software, binaries, and websites. Start with core_investigation_show and core_session_show. All toolsets are listed. Obtain owner approval for actions that execute target code or change devices.

Sessions start headless and stay pinned. Desktop attachment is explicit through artcraft__session, before document work. The desktop app must expose its configured local control port. All tools, prompts and resources use the same selected session. Never silently switch sessions, replay a failed write, or assume a disconnected operation did not run. If a session stopped, explain the risk of lost unsaved headless work before asking the owner to approve replacement with confirm_discard. Inspect the document after cancellation or a lost reply because the app may already have applied the edit.

PdfCraft compact mode preserves the full tool catalog through tool_search and tool_call. Use tool_search with an exact name to obtain its current input schema before tool_call. Do not guess parameters.

Run /usr/bin/python3 -I update.py --local to check installed versions and backend startup. Run update.py to compare official releases. Use --apply only with the user's approval. Desktop updates are handled by the launcher.

Inspect the current document and available commands before editing. Use a batch when several related commands form one edit. Render or inspect the result after changes. Save only to a path the user has approved or provided. If an app is unavailable, call `artcraft__status` and report which app could not start.

## Maintenance

Check compatibility periodically and after engine, app or host updates. Use the bundled checks and an isolated file round trip. Assess improvements against observed failures. Apply only stable releases published by fashionwonderland in the matching plugin repository. Preserve open documents and verify the installed version after updating.

Inspect the maintenance field in status at the start of a task. Report available updates or failed checks. Each installation checks the official stable release and local compatibility on first server startup and weekly while active. Failed release lookups retry after one day.
