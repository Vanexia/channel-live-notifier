# Channel live notifier

A scheduled GitHub Actions workflow checks the public Live tab of configured YouTube channels and sends a Discord message when a video has a live badge. A scheduled broadcast or replay has no live badge. The notifier posts a direct watch link. Set an optional Discord `role_id` in the configuration to mention that role alone. A role with mentionability turned off requires the bot’s channel-specific Mention Everyone permission.

Set two Actions secrets: `DISCORD_BOT_TOKEN` and `ALERT_CONFIG`. The configuration contains Discord `guild_id`, `channel_id`, and `bot_id` strings, a `sources` list of objects with a YouTube channel `id` and display `name`, and a `skip` list of video IDs already live at installation. The destination needs View Channel, Read Message History and Send Messages.

Manual dispatches default to a dry run. Scheduled checks run every five minutes, subject to GitHub's scheduling delays. If the bot lacks its posting permission, the workflow checks YouTube and reports the pending permission. GitHub may disable schedules for inactive public repositories after 60 days. Monitor the Actions page for failures or disabled schedules.

Only opaque delivery markers go into the Actions cache. After a cache miss the notifier also checks this bot's previous posts in the configured destination. An unchanged YouTube Live tab is expected to produce zero posts.

Run the unit tests with `python -m unittest`.
