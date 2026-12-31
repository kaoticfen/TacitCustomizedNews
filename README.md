# TacitCustomizedNews

A custom news feed, on paper. This service reads the news feeds you choose, picks the stories
that match your interests, and prints a **one-page daily brief** on your network printer. QR codes
link to the full articles. Every brief is saved, so you can find and reprint it later.

- Set up feeds, topics, schedule, layout and printers in the browser
- Merges the same story from several publishers
- Keeps a rolling year of reports with headline search
- Charts of which keywords and topics are in the news
- Your own title, and a small cartoon Shiba, cat or bunny on the page if you like
- Dark, Monokai and Cyberpunk themes
- Optional: Claude for better topic matching and shorter summaries

It starts with feeds from The New York Times, The Wall Street Journal and The Atlantic, and the
topics AI, Tech, Philosophy and Economics. Only headlines and blurbs from public feeds are used;
reading full articles still needs your own subscriptions.

## Quick start

You need [Docker](https://docs.docker.com/get-started/get-docker/).

```sh
cp .env.example .env        # then set APP_PASSWORD and TZ
docker compose up -d --build
```

Open <http://localhost:8080>, or `http://<this-computer's-IP>:8080` from another device at home.
Press **Build now** to make the first brief. After that, one is built every day at 5:30 AM.

> **Home network only.** The service uses plain HTTP and a single password. Do not expose it to
> the internet. For access from outside, use a VPN such as Tailscale or WireGuard.

## Add a printer

Open **Printers** and enter the printer's IP address. Reserve that address in your router so it
does not change.

| Printer | Driver | Connection |
|---|---|---|
| Most printers since about 2012 (AirPrint, IPP Everywhere) | Automatic | IPP |
| Older office laser, such as an HP LaserJet 4050 | Generic PCL or Generic PostScript | Direct, port 9100 |
| Older laser that needs its own driver | Your model, if it is in the list | Direct, port 9100 |

Then press **Print test page**. The first printer you add is used for the daily brief.

## How stories are chosen

1. Recent items are read from every feed. Links printed in the last week are left out.
2. Items about the same event are merged.
3. Each story gets points for its place in the feed, matching topics, and extra publishers.
4. Stories matching a topic go first. A few others may fill the remaining space (2 by default).
5. If the page overflows, the lowest-ranked short items are dropped.

### Optional: Claude

Put an [Anthropic API key](https://platform.claude.com/) in `.env` as `ANTHROPIC_API_KEY`, then run
`docker compose up -d`. Once per build, the top headlines and blurbs are sent to Anthropic, which
charges your account. If the call fails, the brief is built with keyword ranking instead. You can
change the model or turn this off in Settings.

## Trends

The **Trends** page charts how many stories matched each keyword, for one day or up to a year. It
also shows topics over time, rising keywords, printed stories by publisher, and keywords that never
match. Good to know when reading it:

- It counts every story read from your feeds, after the age, opinion and headline filters. Switch
  to **Printed only** to count just what reached the page.
- A story that stays in a feed for several days is counted on the first day only.
- Counting starts with your first build. A keyword you add later is counted from then on.

## Good to know

- **The computer must be awake.** If it is asleep or off at the scheduled time, the brief is built
  when it is back, the same day.
- **Failed feeds** are listed at the bottom of the page. A build that fails completely is tried
  up to five times, ten minutes apart.
- **Printer off?** The report is saved and stays queued. You can retry from the Today page.

## Data and backups

Reports, settings and printers live in the `brief-data` Docker volume. To back it up:

```sh
docker compose cp brief:/data ./brief-backup
```

To update, run `git pull` and `docker compose up -d --build`. Do not run
`docker compose down -v` unless you want to delete all reports and settings.

## Troubleshooting

| Problem | Try |
|---|---|
| The page does not open | `docker compose ps`, then `docker compose logs brief` |
| Automatic printer setup fails | Check the IP address, or choose a specific driver |
| Printer cannot be reached from a Mac | System Settings > Privacy & Security > Local Network: allow Docker |
| Pages come out as garbled text | The driver does not match the printer; choose another |
| A feed always fails | Press **Test** next to it in Settings; publishers do retire feeds |
| Forgotten password | Change `APP_PASSWORD` in `.env` and run `docker compose up -d` |

## Development

You need [uv](https://docs.astral.sh/uv/) and [Pango](https://doc.courtbouillon.org/weasyprint/stable/first_steps.html).

```sh
uv sync
uv run pytest -n auto
uv run python -m app.cli build --no-print       # writes brief.pdf and shows scores
APP_PASSWORD=development uv run python -m app.main
```

On a Mac with Homebrew, put `DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib` before the commands if
WeasyPrint cannot find Pango. Printing itself only works in Docker.

The original single-file script that this service grew from is in [prototype/](prototype/).

## License

[MIT](LICENSE)
