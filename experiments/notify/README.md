# Campaign notifications

Pushes campaign progress to a phone through [ntfy](https://ntfy.sh): each
run's validity (monitor names only), the harness finishing or failing, a stall
alert when no record has appeared for an hour, and a daily heartbeat.
**Status only, never a measured value.** See the header of
[`campaign_notify.py`](campaign_notify.py) for why. From the measurement
machine's network ntfy.sh is reachable; Telegram and Discord are not
(checked 26/09/2026).

**ntfy.sh stopped being reachable from that machine on 07/10/2026** (nor are
other public ntfy servers), while Bale's bot API is (checked 24/10/2026). So
the notifier also sends through a Bale bot: set `BALE_TOKEN` and
`BALE_CHAT_ID` instead of `NTFY_TOPIC`. To set it up, create a bot with
`@botfather` in Bale, put `BALE_TOKEN=<token>` in the config, send the bot any
message, then `python3 -m notify.campaign_notify --bale-chats` prints the chat
ID to add as `BALE_CHAT_ID`. The token is a secret like the topic: root-owned
config only, never committed, and never printed in an error.

With Bale, the bot also answers read-only commands from that one chat, for
`POLL_SECONDS` (default 240) of each 5-minute tick, so a reply takes seconds:
`/status`, `/progress` (done of planned per scenario and a rough finish time;
needs `MATRIX=<run matrix path>`), `/last [n]`, `/invalid` and `/help`. Like
the pushed messages, replies carry run IDs, counts and monitor names, never a
measured value, and no command changes anything on the machine.

With `PREREGISTRATION=<plan path>` set, each new record also gets a
structural check ([`analysis_check.py`](analysis_check.py)), run in the idle
scheduling class because the notifier shares the load generator's CPUs: does
the record carry every metric the plan's criteria need for its scenario and
arm (a censored reaction or no cold start are expected absences), does it
meet each per-run manipulation check the plan registers (plan v4: an
`ours-rule` run whose controller never switched is valid but untestable),
and does the analysis pipeline still run over every record? Problems arrive as
"Analysis check: PROBLEM"; a clean check sends nothing. It never sends a
value or a verdict, and its pipeline outputs are discarded.

Every message ends with the date and time of its event, `DD/MM/YYYY HH:MM
Tehran` by default (`TIMEZONE=<IANA zone>` to change it); a message retried
after a failed send keeps its original time. The daily heartbeat hour,
`/status`, `/last` and `/progress`'s finish estimate use the same zone.
Messages lead with a campaign label, `LABEL=<text>`, or by default `C<n>`
taken from a `campaign<n>` directory in `RUNS_DIR` (so campaign 4 reads
`[C4]` without editing the root-owned config). Each run message also says
`Run k of N` when `MATRIX` is set.

`/etc/thesis-notify.conf`, root-owned and never committed (the topic name is
the only thing standing between the notifications and anyone who guesses it):

```
NTFY_SERVER=https://ntfy.sh
NTFY_TOPIC=<long random string>
RUNS_DIR=/home/softwarelab/work/rehearsal/runs-4
UNIT=rehearsal
STALL_MINUTES=60
```

Point `RUNS_DIR` and `UNIT` at each campaign's output directory and harness
unit. `python3 -m notify.campaign_notify --test` (with
`PYTHONPATH=experiments`) sends one test message; `--dry-run` prints instead
of sending. Units: [`systemd/`](systemd/).
