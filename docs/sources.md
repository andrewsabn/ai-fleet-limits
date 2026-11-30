# Quota sources

[Русский](ru/sources.md)

| Adapter | Primary source | Fallback or scope |
|---|---|---|
| Claude Code | Official status line JSON on standard input. Reads only `rate_limits.five_hour` and `rate_limits.seven_day`. [Status line reference](https://code.claude.com/docs/en/statusline) | Runs when Claude Code updates the status line. Use the sample timestamp to check freshness. |
| Codex CLI | Official `codex app-server` over stdio. Calls `initialize`, `initialized` and `account/rateLimits/read`. [App Server reference](https://developers.openai.com/codex/app-server/) | Optional `session_logs` points to a JSONL file or a directory of logs. The local log format is undocumented. The fallback uses the latest quota event by its timestamp. |
| Gemini agent | Capture a structured export of `/usage` with `command.data.groups[].buckets[]`. [Google agent quota command](https://antigravity.google/docs/cli/commands/usage/) | The export layout is version-dependent. This adapter does not send slash commands or automate a terminal. If your Gemini CLI build only offers an interactive view or a different shape, transfer the values using the manual adapter. |
| Ollama | Official `GET https://ollama.com/api/balance` with `OLLAMA_API_KEY`. Reads the included billing-period balance or the legacy session and weekly quotas. [Ollama API](https://docs.ollama.com/api/balance) | Set `local_daemon` to `true` to allow fallback to the local daemon. Its balance route is version-dependent. Purchased balance is outside subscription quota. |
| Kimi Code | `GET https://api.kimi.com/coding/v1/usages` with `KIMI_CODE_API_KEY`. This key-based route and its response shape are unofficial. [Kimi Code credential scope](https://www.kimi.com/code/docs/en/kimi-code/faq.html) | Supports explicit window durations and a separate billing balance. Use a Kimi Code key. The platform API balance is a separate product. |

To receive Claude readings, point your existing Claude Code status line handler at `python3 -m fleet_limits --capture claude` and pass through its JSON input. The working directory must resolve the package and config. Redirect the monitor's stdout if the handler already prints a status line. You can also read a Claude or Gemini JSON export with `--capture PROVIDER < reading.json`. To poll saved exports using `--collect`, set `reading_file` for that provider. The adapter uses top-level `observed_at` when present, otherwise the file modification time. Set `usage_group` when the Gemini export contains more than one group. Assign distinct provider IDs for independent quota pools. If several workers draw from the same pool, map them to one provider under `workers`.

Keys are supplied in the process environment. Keep raw logs and private exports local. SQLite stores only named quota windows, timestamps, a blocked flag, a source label and notice markers. When a payload lacks usable quota fields, the adapter reports a failure. Existing measurements age out after the configured freshness interval. A current explicit block prevents selection even when remaining quota still looks available.

## Add another provider

Set `"adapter": "manual"` in a provider entry. Send a normalized snapshot with `--capture PROVIDER`, for example `{"windows":{"7d":{"remaining":28,"resets_at":"2030-01-08T10:00:00Z"}}}`. To support a custom response, use `manual` in [adapters.py](../fleet_limits/adapters.py) as the parser template. Return a dictionary of `Window` values and a boolean blocked flag. Register the parser and its source label in `PARSERS` and `CAPTURE_SOURCES`.

`--import` accepts JSON Lines from a file or `-` for stdin. Each line requires `provider`, `observed_at` and `windows`. `resets_at` can be null and `blocked` defaults to false. An empty `windows` object is valid if `blocked` is true. Time values are Unix seconds or ISO 8601 strings with an offset. Percentages use 0–100. Names `weekly`, `seven_day` and `five_hour` normalize to `7d` and `5h`. Other names use their own rules in `fleet.json`. Reimporting the same provider and timestamp is idempotent. A malformed line rejects the batch. See [the synthetic data](../examples/week.jsonl).

CLI status codes are 0 for success, 1 for an empty selection, and 2 for invalid input or source failure. For multiple named sources, collection saves successful measurements and returns 2 if any source fails.
