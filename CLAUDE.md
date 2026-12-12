# Claude Code instructions

Read `AGENTS.md` before changing this repository. It is the shared source for the project layout, API dependency rules, polling behavior, test commands, and release process.

Key rules:

- This is the Home Assistant integration. Make Ariston protocol and transport changes in the separate `python-ariston-api` repository.
- Keep the runtime pin in `manifest.json`, `requirements.txt`, `requirements_test.in`, and the generated `requirements_test.txt` lock consistent. Pin only published API versions.
- Keep the integration version in `manifest.json` separate from the `ariston` package version.
- Preserve the distinct setup and coordinator 429 handling. Add or update tests for setup retries and later polling when changing rate-limit behavior.
- Keep credentials, tokens, cookies, and sensitive account values out of logs. Preserve JSON debug output and diagnostic IDs; tell users to remove visible IDs and account details before sharing logs.
- Use the documented pytest and dependency-lock commands in `AGENTS.md`. CI also runs hassfest, HACS validation, and CodeQL.
