# Unattended campaign runs through power cuts

[ADR-0025](../../docs/decisions/ADR-0025-power-cuts-during-the-campaign.md):
the measurement machine has no UPS and its power cuts are scheduled. This
directory makes a campaign resume by itself after any reboot, and makes the
harness wait out announced cuts instead of losing a run to them.

| Piece | Role |
|---|---|
| [`resume.py`](resume.py) | readiness gate, NodePort endpoint resolution, 120 s warm-up, then `harness run` (resumes) |
| [`adaptive.py`](adaptive.py) | with `ADAPTIVE=1`: after the base plan, one-block rounds for the cells the adaptive rule says must continue, each round recorded in `_campaign/adaptive-rounds.json` before it runs ([ADR-0027](../../docs/decisions/ADR-0027-adaptive-repetition-after-the-base-campaign.md)) |
| [`systemd/thesis-campaign.service`](systemd/thesis-campaign.service) | runs `resume.py` at boot and 5 min after any failure |
| [`systemd/thesis-prometheus-forward.service`](systemd/thesis-prometheus-forward.service) | persistent Prometheus forward the harness reads through |
| [`campaign.conf.example`](campaign.conf.example) | `/etc/thesis-campaign.conf` |
| [`outages.conf.example`](outages.conf.example) | `/etc/thesis-outages.conf`: announced cuts, in Asia/Tehran time |

Install on the measurement machine, as root:

```bash
cp experiments/campaign/systemd/*.service /etc/systemd/system/
cp experiments/campaign/campaign.conf.example /etc/thesis-campaign.conf   # then edit
cp experiments/campaign/outages.conf.example /etc/thesis-outages.conf     # add cuts as announced
systemctl daemon-reload
systemctl enable --now thesis-prometheus-forward.service
systemctl enable --now thesis-campaign.service
```

Point the notifier (`/etc/thesis-notify.conf`) at `UNIT=thesis-campaign` and
the campaign's `OUT` directory. Progress: `tail -f ~/work/campaign.log`, and
`<OUT>/_campaign/status.json`.

**One setting no software can make:** the firmware must be set to power on
when AC power returns ("Restore on AC Power Loss: Power On"). Without it,
nothing here runs after a cut until someone presses the power button.
