# 0054: The website counts visits with GoatCounter

- Status: Accepted (owner, 2026-11-30)
- Date: 2026-11-30

## Context

GitHub Pages gives no visitor numbers, and repo traffic only covers github.com. The owner wants to know whether people reach couchdogs.com, especially after the launch post. Couchdogs promises it tracks nothing, so the site must not set cookies or collect personal data.

## Decision

The site loads [GoatCounter](https://www.goatcounter.com/) (open source, EUPL, no cookies, free for non-commercial sites): one script tag on every page, its site code in `mkdocs.yml` (`extra.goatcounter`; empty turns it off). The FAQ and the home page footer say so. Turned down: Plausible (paid), Google Analytics (cookies, personal data), Cloudflare Web Analytics (needs the domain or a Cloudflare account beacon; a heavier dependency for a count).

## Consequences

Page views, referrers and screen sizes show on the GoatCounter dashboard, which needs the owner's account. Visitors with blockers are not counted. Self-hosting GoatCounter later only changes the script's URL.
