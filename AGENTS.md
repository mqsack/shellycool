# AGENTS.md

Guidance for Claude Code, Codex and other coding agents working in this project.

## Naming

Use Matthew Cusack for any author or copyright field.

## First Steps

- Read `README.md`, then the single source file it names.
- Run `git status --short` before edits; do not overwrite unrelated changes.

## Working Style

- This is a small single-file tool. Keep changes small and in the existing style.
- Never write passwords, API keys or tokens into files. Secrets stay in Windows Credential Manager or `%APPDATA%`.
- Built `.exe` files are not tracked; they are rebuilt from source (see README).