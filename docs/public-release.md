# Preparing a public release

Suggested GitHub description

> My Agentic Flow — the Linux setup I use every day for Orca Chat, Hermes,
> Claude Code, specialist advice and local Ollama models.

## Before changing visibility

1. Review the intended default branch against the tested commit. A fresh
   clone follows that branch. Review other branches, tags, past commits,
   issues, workflow logs and release assets for private material.
2. Run the checks below. The first checks **indexed paths only** for common
   environment files, key files, book formats, runtime data and profile
   knowledge. It prints filenames only. Also scan full history for secrets,
   inspect example configs, screenshots and assignments, and rotate any
   exposed credentials. Keep scan results private.
3. Review licenses and attribution for vendored dependencies, skills and
   artwork. Record the exact kit revision, tested service versions, breaking
   changes and recovery steps in release notes.
4. Rehearse the [install](install.md) on a clean Linux host without a book
   mount or gateway. Verify [a first chat and browser pane](../README.md#work-from-orca)
   and [an update](install.md#updating) from the prior version. Tag the
   tested revision after CI passes. A tag identifies kit source only.

```bash
make public-check
bash scripts/test_kit_update.sh
git log --all --oneline -- .env
```

## Sharing knowledge

Share a reading list with publisher links, a sample profile and a short
original note. Let users supply their own library. Keep books outside Git
and start with [the inventory and reviewed plan](knowledge-apply.md).
Check the configured model and data destination before classification
or learning. Files on a local disk can still be read by a cloud model.

The kit tracks `knowledge-sources.txt` and `knowledge-assignments.json`.
Review changes for titles, folder names, notes and fingerprints before
committing. Keep personal assignments in a separate private checkout if
you want a clean public tracking branch.

For a downloadable collection, include only material you can redistribute.
Record the author, source, license, attribution and checksum for each file.
A public Drive link can be forwarded. Keep private documents and account
details out of the collection. Test the viewer link signed out.

## Maintaining the diagram

Open [flow.drawio.svg](assets/flow.drawio.svg) from disk in diagrams.net.
Export SVG with a dark background and **Include a copy of my diagram**
enabled. Check the resulting file in a browser and on the README.
