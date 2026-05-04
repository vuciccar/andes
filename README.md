# Hantavirus / MV Hondius monitoring agent with free website + RSS

This repository contains a scheduled monitoring agent for the BBC story at:

```text
https://www.bbc.co.uk/news/articles/cy0294829ndo
```

It checks credible news, official public-health sources, and scientific literature, then publishes:

- a simple static website,
- an RSS feed at `/feed.xml`,
- archived Markdown updates in `updates/`.

The intended free setup is:

```text
GitHub Actions = scheduled agent runner
GitHub Pages   = free public website host
RSS reader     = how you receive updates
```

## Fast setup

1. Create a free GitHub account.
2. Create a new **public** repository, for example `hantavirus-monitor`.
3. Upload all files from this folder into the repository.
4. In the repository, open **Settings → Actions → General**.
5. Under **Workflow permissions**, choose **Read and write permissions** and save.
6. Open **Settings → Pages**.
7. Under **Build and deployment → Source**, choose **GitHub Actions** and save.
8. Open **Actions → publish-rss-site → Run workflow**.

When the workflow has completed, your site should be available at:

```text
https://YOUR-GITHUB-USERNAME.github.io/YOUR-REPO-NAME/
```

Your RSS feed should be:

```text
https://YOUR-GITHUB-USERNAME.github.io/YOUR-REPO-NAME/feed.xml
```

Add the feed URL to any RSS reader.

## How the workflow behaves

The workflow in `.github/workflows/publish-rss-site.yml` runs hourly by default:

```yaml
- cron: "17 * * * *"
```

The first run creates a baseline update. After that, the agent keeps state in `updates/state.json` and publishes a new RSS item only when it sees new or changed relevant material.

The generated website is built into `public/` during the workflow and deployed to GitHub Pages. The update history in `updates/` is committed back to the repository so the next scheduled run knows what has changed.

## Files

```text
agent.py                                  # concurrent monitoring/synthesis agent
build_site.py                             # creates public/index.html and public/feed.xml
config.yaml                               # active watch list and source scoring
config.example.yaml                       # backup example config
requirements.txt                          # Python dependencies for the agent
.github/workflows/publish-rss-site.yml    # scheduled GitHub workflow
updates/                                  # generated after first run
public/                                   # generated during workflow; deployed to Pages
```

## Changing what it watches

Edit `config.yaml`.

Useful sections:

- `queries`: news search queries.
- `scientific_queries`: PubMed and Europe PMC search queries.
- `monitored_pages`: exact URLs to watch for changes.
- `trusted_domains`: source scoring rules.
- `relevance_signals`: terms that must appear for an item to be retained.

## Optional: custom site URL

For the normal GitHub Pages URL, no setting is needed. The workflow infers it from the repository name.

For a custom domain, create a repository variable:

```text
Settings → Secrets and variables → Actions → Variables → New repository variable
Name: SITE_URL
Value: https://your-domain.example/
```

## Optional: email or webhook notifications

RSS is the simplest route. Email/webhook notifications are still supported if you add repository secrets such as `WEBHOOK_URL` or SMTP settings, then remove `--no-notify` from the workflow's `Run monitor` step.

## Running locally for testing

On Windows PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
python agent.py --config config.yaml --output updates --include-all --no-notify
python build_site.py --updates updates --site public --config config.yaml --site-url http://localhost/
```

Open:

```text
public/index.html
public/feed.xml
```

## Important notes

This is a triage/synthesis tool, not medical advice. It should prioritize official health-agency updates and laboratory or epidemiological evidence over social media or unsourced reports.

A free GitHub Pages site is public. Do not put private credentials, sensitive notes, or private health information into this repository.
