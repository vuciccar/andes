# Start here: free website + RSS version

This version runs on GitHub for free, publishes a small website, and gives you an RSS feed you can add to Feedly, Inoreader, NetNewsWire, Outlook, or another RSS reader.

Your final URLs will look like this:

```text
https://YOUR-GITHUB-USERNAME.github.io/YOUR-REPO-NAME/
https://YOUR-GITHUB-USERNAME.github.io/YOUR-REPO-NAME/feed.xml
```

## Setup

1. Create a free GitHub account, or sign in.
2. Create a new **public** repository, for example `hantavirus-monitor`.
3. Upload all files from this folder into that repository.
4. Go to **Settings → Actions → General → Workflow permissions** and choose **Read and write permissions**. Save.
5. Go to **Settings → Pages → Build and deployment → Source** and choose **GitHub Actions**. Save.
6. Go to **Actions → publish-rss-site → Run workflow**.
7. After the workflow finishes, open:

```text
https://YOUR-GITHUB-USERNAME.github.io/YOUR-REPO-NAME/feed.xml
```

Add that URL to your RSS reader.

## What happens next

The workflow runs hourly. The first run creates a baseline update. Later runs add a new RSS item only when the agent finds new or changed relevant material.

To change the watch list, edit `config.yaml`.
