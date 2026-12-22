# Put this profile live (5 minutes)

GitHub profile READMEs only render from a **special repo named exactly after
your username**. This folder is everything you need.

## 1. Create the profile repo

- New repo → name it **exactly your username** (e.g. `framebolt/framebolt`
  — or `kaustup/kaustup` if that's your GitHub login). Public.
- GitHub shows a banner on the create page ("You are creating a special
  repository") when you get the name right.

## 2. Fix the username everywhere (only if yours isn't `framebolt`)

Find-replace `framebolt` → your username in:

- `README.md` (stats cards, streak, snake image, views counter, links)
- The snake image URL: `raw.githubusercontent.com/<user>/<user>/output/...`

The hero/divider SVGs are self-contained art — no username lookup — but the
title inside `assets/hero.svg` says `KAUSTUP @FRAMEBOLT`. Edit those two
text nodes if you want different branding.

## 3. Copy the files into the profile repo

```
README.md
assets/hero.svg
assets/divider.svg
.github/workflows/snake.yml
```

## 4. Turn on the snake

- Repo → **Actions** tab → enable workflows if prompted.
- Run **Generate Snake** once manually (`workflow_dispatch`), or wait for
  the 12-hour cron. It pushes an `output` branch with the SVG.
- Until the first run finishes, the snake section shows a broken image —
  that's expected for a few minutes, not a bug.

## 5. Personalise (optional, 2 minutes)

- `README.md` → `$ whoami` block: location, learning, links.
- Add social badges (X, Discord, website) under the views counter.
- If `github-readme-stats.vercel.app` is ever down, the cards show
  alt text instead of breaking the page — they're cosmetic only.

## Files in this folder

| File | What it is |
|---|---|
| `README.md` | The profile page itself (animated hero, typing effect, stats, snake) |
| `assets/hero.svg` | Custom animated terminal hero (SMIL — works offline, no external service) |
| `assets/divider.svg` | Animated gradient divider |
| `.github/workflows/snake.yml` | Snake generator → `output` branch |
| `SETUP.md` | This file |
