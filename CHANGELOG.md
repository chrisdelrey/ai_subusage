# Changelog

Every release has notes here; the release workflow publishes them, and the widget shows them before
you update ("What's new") and once after it restarts.

## 2.7.2
- **Windows app: Update now works.** It downloads the new release's installer and runs it; the installer upgrades SubUsage in place and starts the new version. Before, it failed with "unrecognized arguments: -m pip install…". If you're on 2.7.0 or 2.7.1 of the Windows app, download this one installer by hand from the releases page; after that, updates are one click.

## 2.7.1
- **Windows app:** a per-user `.msi` installer and a portable `.exe` are attached to each release, so Windows users don't need Python. Updating from the app opens the releases page. The builds aren't code-signed yet, so SmartScreen may ask you to confirm.
- **Multiple accounts per provider:** add the same provider more than once, give each a distinct name and its own login file, key or browser session, and each gets its own row and history. Thanks to ye-may for this, SubUsage's first outside contribution.
- **The real numbers on hover.** Hover a limit to see the vendor's own figures, the way its usage page shows them: `58% used · 42% left`, counts or amounts when the vendor reports them (`192 of 300`, `$12.50 of $50.00` for Claude extra usage), and the reset as a clock time (`Resets in 2d 4h · Fri 3:27 AM`). Vendors that only report a percentage (Claude, ChatGPT, Gemini, Nous…) say so, with a pointer to their usage page for comparing.
- **The white tick, explained.** It's the pace marker: where you'd be if you spread the limit evenly until it resets. The hover now says where it is and how far over or under it you are (`White tick = even pace: 68% by now. You're 10 points under pace.`), and the chart draws the same even-pace line. Don't want it? **Settings → Display → Pace marker**.
- **Multi-monitor fix:** the hover popup, History, Spend history and Settings now open on the widget's own monitor. Before, a widget on a monitor above or left of the main one sent them to the edge of the main monitor. The widget also keeps a saved position on a secondary monitor instead of jumping back to the main one (Windows).

## 2.7.0
- **API spend without budgets.** Every API provider now shows its amount as soon as the key works: **Spend (mo)** for month-to-date spend (OpenAI, Anthropic, DeepInfra…) or **Credit** for prepaid balance (OpenRouter, DeepSeek, fal, xAI…), in Full, Condensed and Compact views and in the tray tooltip. No budget needed; a budget is a *soft target* that only colors the bar and warns. SubUsage never limits anything at the vendor.
- **Where it's heading:** each spend row says `~$31 by month end` from your recent burn rate (or the month's average until there's a week of readings), and `… over budget` when the projection passes a budget; credit rows say `~$2.00/day · lasts ~12d`.
- **Spend history:** amounts are recorded locally alongside the percentages (kept 400 days). Hover a spend row for two weeks of daily bars; right-click → **Spend history…** for 14/30/90 days with totals and a per-day average.
- **All APIs total:** a row at the top adds up this month's spend across your API providers (prepaid ones count what history says they spent since the 1st), with a projected month end and the top contributors. It appears with two or more API providers, or whenever an overall budget is set; right-click it for the combined history with a per-provider table, or hide it.
- **Settings → API spend:** a new page for the overall soft budget and the All APIs row, with a one-paragraph explanation of what budgets do (and don't do) and a button for the spend history.
- Balance rows are labelled **Credit** whether or not a full balance is set (was "Credit used"), so hidden limits and history keep working when you add one later.

## 2.6.0
- **27 new subscriptions (39 built in).** Detected from your existing logins: **Windsurf**, **Kiro**, **Amazon Q Developer**, **Antigravity**, **Grok**, **Zed**, **Factory Droid**, **OpenCode Go**, **Kilo Pass**, **Codebuff**, **Amp**, **CodeRabbit**. With an API key: **MiniMax**, **Alibaba Coding Plan** (Qwen), **Warp**, **GitKraken AI**, **Chutes**, **Poe**. With a browser session: **Notion AI**, **Mistral** (Le Chat Pro/Team: Vibe and API budgets), **Perplexity**, **Augment Code**, **Devin**, **Raycast AI**, **T3 Chat**, **Manus**, **Ollama Cloud**. These are new, so please report any that misbehave.
- **API usage (14 APIs):** OpenAI API and Anthropic API (month-to-date spend, with an Admin key), OpenRouter, xAI API, DeepSeek, Moonshot, DeepInfra, Vercel AI Gateway, SiliconFlow, Venice, fal, ElevenLabs, Tavily and Linkup. Every endpoint is pre-set: paste just the key. Each has a **Get key ↗** button that opens the right page, and instructions for which kind of key it needs. An optional monthly budget (spend APIs) or full balance (prepaid APIs) turns the number into a bar.
- **Browser sessions:** for subscriptions whose usage is only on the vendor's website, paste the Cookie header or a whole "Copy as cURL" once. SubUsage keeps only the cookies that vendor needs and sends them only there. An expired session says so instead of disappearing.
- **Redesigned Settings window:** resizable (and it remembers its size), with a navigation menu: My providers, Add providers, Display, Tray & startup, History & data, About & updates. Save and Cancel stay visible at the bottom, and the provider list scrolls in its own full-height pane.
- **Providers grouped by vendor:** Claude and the Anthropic API sit together under Anthropic, ChatGPT and the OpenAI API under OpenAI, and so on, in Settings and in the widget. Each provider collapses to one line with its live status; click it to edit.
- **Search:** Add providers has a search box (name, vendor or plan; Enter adds the only match) and filters for Subscriptions, API usage and Browser session, and My providers can be filtered too.
- **Tray icon on macOS and Linux.** The ring icon now lives in the macOS menu bar and in Linux trays (StatusNotifierItem: KDE, Ubuntu, Cinnamon, XFCE, waybar…), not just Windows. Its menu adds **Pause/Resume updates** and a **Start at login** checkmark.
- **Run in background:** one switch in Settings starts SubUsage at login with only the tray icon showing; open the widget when you want it.
- **Pause updates:** stop all polling from the tray, the right-click menu or the command line; the widget keeps the last numbers and shows "Paused".
- **Command line control:** `--show`, `--hide`, `--toggle`, `--pause`, `--resume`, `--refresh` and `--quit` talk to the running widget; `--background` starts it hidden.
- New installs on macOS default to the menu bar icon plus the widget.

## 2.5.0
- **System tray icon (Windows).** SubUsage now sits in the tray. Its icon is a small ring that fills with your tightest limit (green, amber, red), and hovering it lists every subscription. **Left-click** shows or hides the widget. **Right-click** has Show/Hide, Refresh, Settings, Add subscription and Quit. Settings → System tray: *Tray icon + widget* (default), *Tray icon only* (starts hidden; open the widget when you want to track), or *No tray icon*. The widget gets a ▁ button and a "Hide to tray" menu item.
- **Launching SubUsage again brings the widget back** instead of doing nothing, on every OS.
- SubUsage is now credited to **Delrey Productions** (About, `--version`, license, package metadata).

## 2.4.0
- **New: GitHub plan allowances.** A new "GitHub" subscription tracks this month's Actions minutes and Codespaces compute and storage against what your Free or Pro plan includes. It also shows how much has been billed beyond the plan, and Copilot premium requests beyond your allowance. It uses GitHub's official billing API and needs a fine-grained token with Account → Plan: Read-only.
- **Copilot is now "GitHub Copilot".** Existing setups that used the old default name are renamed automatically, and their usage history is kept.

## 2.3.0
- **No more flashing on refresh:** the widget now builds its layout once and updates numbers, bars and countdowns in place. It only rebuilds when the layout itself changes (adding, hiding or collapsing something, switching views), and then swaps in the new layout in one step.
- **Release notes with every update:** when an update is available, Settings → About & updates shows a preview and a **What's new** button with the notes for every version since yours. After updating, a **What's new** window appears once, also after updating with `git pull` or pip. `--check-update` prints the notes too.
- Releases now require a CHANGELOG entry: the release workflow publishes that section as the GitHub release notes, and CI fails if the current version has none.

## 2.2.0
- **Time to limit:** warns when a limit is on pace to run out before it resets ("⚠ At this pace: limit in ~47m"), using the burn rate over the last hour or the average since the window started. Shown inline (Full), in place of the countdown (Condensed), and as ⚠ (Compact/collapsed). Can be turned off.
- **Usage history:** each check is stored locally in `history.db` (30-day retention, can be turned off or cleared). Hover any limit for details and a mini chart of the current window with its projection; right-click → History… for 24 h / 7 / 30 days.
- **Declutter:** hide individual limits (right-click), collapse a subscription to one line (▾), sort closest-to-limit first, unhide from Settings.
- **Expired logins are parked:** when a tool's saved login has expired (it hasn't been used lately), its subscription is hidden and SubUsage stops calling the vendor. A cheap local watch on the login file (or the macOS Keychain item for Claude, the GitHub CLI login for Copilot) brings it back automatically once the tool refreshes it. Settings → Expired logins: Hide (default) / Show dimmed / Show the error. API-key subscriptions are never parked, so a wrong key stays visible.
- Fix: the history hook no longer holds a reference to the widget, which could make Tk abort when a fetch thread finished.
- Right-click menus are now contextual to the limit or subscription under the mouse.

## 2.1.0
- Version and build display (Settings → About & updates, `--version`).
- In-app updates: daily check of GitHub Releases; one-click update via git, pip or zip; `--check-update`, `--update`.
- Condensed view (one row per limit) between Full and Compact.
- Release workflow: tag `vX.Y.Z` → GitHub Release.

## 2.0.0
- Cross-platform rewrite (Windows, macOS, Linux) as a package with one file per provider.
- Providers: Claude, ChatGPT (Codex), GitHub Copilot, Gemini CLI, Cursor, JetBrains AI, Nous Portal, GLM Coding Plan (z.ai), Kimi Code, Synthetic, ClinePass, custom command.
- Add-subscription picker with a catalog of not-yet-built-in subscriptions; Settings generated from provider fields; start at login on all OSes.
