# Channel live notifier

## One-minute Supabase scheduler

`supabase/notifier.sql` installs the checker in a private PostgreSQL schema. The scheduler uses the Supabase `http` extension to read each channel’s public Live tab and calls Discord only for new live videos. It saves the delivery result per destination and video ID. Discord receives an explicit allowlist containing just the configured notification role.

Provision `http` in `extensions`, `pg_cron` and Vault. Store the Discord bot token in Vault as `livestream_discord`. Set the destination and sources in the private schema. Use `notifier.check_destination(d)` and `notifier.run_once()` with delivery disabled to check the configuration. After verification, enable the destination and schedule `select notifier.run_once()` with `* * * * *`. In `notifier.sources`, `last_success` and `last_error` report each source's health. The role must exist in the destination server. Discord gets a link only when YouTube marks that video live.

## GitHub Actions alternative

A scheduled GitHub Actions workflow checks the public Live tab of configured YouTube channels and sends a Discord message when a video has a live badge. A scheduled broadcast or replay has no live badge. The notifier posts a direct watch link. Set an optional Discord `role_id` in the configuration to mention that role alone. A role with mentionability turned off requires the bot’s channel-specific Mention Everyone permission.

Set two Actions secrets: `DISCORD_BOT_TOKEN` and `ALERT_CONFIG`. The configuration contains Discord `guild_id`, `channel_id`, and `bot_id` strings, a `sources` list of objects with a YouTube channel `id` and display `name`, and a `skip` list of video IDs already live at installation. The destination needs View Channel, Read Message History and Send Messages.

Manual dispatches default to a dry run. Enable only one scheduler for a destination. If using the GitHub workflow, scheduled checks run every five minutes, subject to GitHub's scheduling delays. If the bot lacks its posting permission, the workflow checks YouTube and reports the pending permission. GitHub may disable schedules for inactive public repositories after 60 days.

Only opaque delivery markers go into the Actions cache. After a cache miss the notifier also checks this bot's previous posts in the configured destination. An unchanged YouTube Live tab is expected to produce zero posts.

Run the unit tests with `python -m unittest`.
