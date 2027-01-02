# Configuration

Press `o` in the app to create and open the config file. Changes apply as soon as you close the editor. The file is `~/Library/Application Support/boxcrane/config.json`, and everything in it is optional.

```json
{
  "gui": {
    "theme": { "name": "tokyonight" },
    "sidePanelWidth": 0.4
  },
  "logs": { "tail": 500 },
  "ignore": ["buildkit"],
  "customCommands": {
    "containers": [
      { "name": "Bash", "args": ["exec", "-it", "{container}", "bash"], "attach": true }
    ]
  }
}
```

| Setting | Meaning |
| --- | --- |
| `gui.theme.name` | `blood` (default), `blood-light`, `harbor`, `harbor-light`, `catppuccin`, `tokyonight`, `gruvbox`, `nord`, `dracula`, `rosepine`, or `terminal`, which uses your terminal's own colours. Without it, the theme you picked with `ctrl+p` is used. |
| `gui.theme.activeBorderColor`, `selectedLineBgColor` | Replace the theme's accent and selection colours. A `#rrggbb` value or a number from 0 to 255. |
| `gui.sidePanelWidth` | Width of the left side, as a fraction of the screen. |
| `gui.screenMode` | `normal`, `half` or `fullscreen` at startup. |
| `logs.tail` | How many earlier lines to load when you open logs. |
| `logs.since` | How far back system logs go, such as `10m`. |
| `refreshIntervalMs` | How often lists refresh. The default is 2000. Load is measured every second either way. |
| `ignore` | Hide anything whose name contains one of these. |

## Your own commands

Each entry in `customCommands` runs through boxcrane's native VM engine with the given `args`. Find them with `ctrl+p`, or press `;`.

- `{container}`, `{image}`, `{volume}`, `{network}`, `{machine}` and `{registry}` stand for the selected one. `{resource}` is whatever is selected.
- `"attach": true` hands the terminal over, which interactive commands need.

## Environment variables

| Variable | Meaning |
| --- | --- |
| `NO_COLOR` | No colours. |
| `BOXCRANE_OWNER` | The name put on sandboxes you create. Otherwise it is guessed from the agent that is calling. |
| `BOXCRANE_VM` | `vz` runs every VM on Apple's Virtualization.framework, whose devices run in a sandbox. `hv` runs them on Boxcrane's own VM program, which is the usual one from macOS 27 on, and fails if that cannot do it, as with `--share`. |
| `ANTHROPIC_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN` | The key for `bx claude`. It stays on the Mac. |
| `OPENAI_API_KEY`, `CODEX_API_KEY` | The key for `bx codex`. It stays on the Mac. |
| `BOXCRANE_ANTHROPIC_URL`, `BOXCRANE_OPENAI_URL` | Another server for that API: `https://HOST[:PORT][/PATH]`, or `http://127.0.0.1:PORT` for tests. |
| `BOXCRANE_NO_ACTIVITY` | Set to `1` to stop recording the commands run in sandboxes. The record is `activity.jsonl` next to the config file. It never leaves your Mac. |
