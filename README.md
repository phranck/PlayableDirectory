<div align="center">

[![Pull request checks](https://img.shields.io/github/actions/workflow/status/phranck/PlayableDirectory/checks.yml?event=pull_request&style=flat&color=b266e6&label=PR%20checks)](https://github.com/phranck/PlayableDirectory/actions/workflows/checks.yml?query=event%3Apull_request)
[![Weekly run](https://img.shields.io/github/actions/workflow/status/phranck/PlayableDirectory/directory.yml?branch=main&style=flat&color=6986ff&label=weekly%20run)](https://github.com/phranck/PlayableDirectory/actions/workflows/directory.yml)
[![Podcasts](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2Fphranck%2FPlayableDirectory%2Fmain%2Fdirectory.json&query=%24.podcasts&style=flat&color=15c0ea&label=podcasts)](https://github.com/phranck/PlayableDirectory/blob/main/directory.json)
[![Last commit](https://img.shields.io/github/last-commit/phranck/PlayableDirectory?style=flat&color=00dfc0&label=last%20commit)](https://github.com/phranck/PlayableDirectory/commits/main)
[![Code size](https://img.shields.io/github/languages/code-size/phranck/PlayableDirectory?style=flat&color=70e55a&label=code%20size)](https://github.com/phranck/PlayableDirectory)

<img src="hero.png" alt="The logo of Playable, an open mouth as a play sign, with the line: everything is playable." width="860">

</div>

# Playable Directory

This repository builds the podcast directory of the app Playable. Once a week it takes the public database of the [Podcast Index](https://podcastindex.org) and turns it into one small catalog for each language. The app loads the catalogs of the languages somebody chose and searches them on the device, so nobody learns what is searched for.

## What it builds

- **`<language>.tsv.xz`** has every active podcast of a language, the most popular first. A podcast is active if it has at least three episodes and one of them is from the last twelve months. `FIELDS` in [`build_directory.py`](build_directory.py) names the fields of a line.
- **`addresses-<digits>.bin`** lists shortened hashes of all public feed addresses. The app uses them to tell that an address is no secret before somebody shares it. [`public_addresses.py`](public_addresses.py) explains the rules.
- **`index.json`** names all files with their sizes and checksums. The published index also identifies the Development run and attempt in `publication`.

The files are published in the public CloudKit database of Playable. [`directory.json`](directory.json) records the verified Development publication, its database date and the number of podcasts in each language. It appears with the first successful run.

## What it is built from

| Source | Content |
| --- | --- |
| [Database of the Podcast Index](https://public.podcastindex.org/podcastindex_feeds.db.tgz) | All podcasts. Its [terms](https://api.podcastindex.org/tos_v2.0.html) allow to load, store and redistribute it |
| Release [`bindings`](https://github.com/phranck/PlayableDirectory/releases/tag/bindings) | The number of the book binding that the app draws for a podcast, in one file for each language |
| [`front.json`](front.json) | The podcasts that are suggested first, in their order |
| [`topics.json`](topics.json) | The 17 topics and the words of the Podcast Index that belong to them |
| [`examples.json`](examples.json), [`minimums.json`](minimums.json) | Well-known podcasts and the least numbers that a complete database has |
| A private list | Podcasts that the app does not suggest. They stay in the directory and are found by their name or author |

Nothing is published if the database looks incomplete: if there are too few podcasts, if most of the examples are missing, or if the number of podcasts differs by more than 10 % from the directory in use.

## Try it

You need Python 3.12 or later, `curl`, the [GitHub CLI](https://cli.github.com) with a login, and about 6 GB of free space. This builds the whole directory in a new folder and publishes nothing:

```bash
./build.sh --without-list directory
```

The workflow **Trial** does the same on GitHub, also in a fork. The tests need nothing but Python and use an invented database:

```bash
python3 -m unittest
```

## How it is published

| Workflow | Starts | What it does |
| --- | --- | --- |
| [Directory](.github/workflows/directory.yml) | Every Monday morning, or by hand | Builds the directory, publishes it in CloudKit Development and commits `directory.json` |
| [Production](.github/workflows/production.yml) | By hand | Publishes the files that are in Development in Production, where the released app reads them |
| [Trial](.github/workflows/trial.yml) | By hand | Builds the directory and publishes nothing |
| [Checks](.github/workflows/checks.yml) | With every pull request, or by hand | Runs the tests and checks the workflows |

If the number of podcasts really has changed by more than 10 %, start **Directory** by hand with `accept-changes`.

The publisher prepares the public counts and checks all parts before switching the index. It reads the index back even if CloudKit loses the reply. If it cannot confirm the active index, it stops without deleting any parts. A cleanup warning or a failure to commit `directory.json` leaves the verified publication active. If the summary is missing or stale, run **Directory** again and review the new publication.

After testing Development, enter both `database` and `publication` from the reviewed `directory.json` in **Production**. The publication combines the GitHub run ID and attempt. A rebuild of the same export gets a new identifier. Production checks both values before writing and keeps the fetched files byte for byte. Older indexes remain readable but cannot be promoted without a reviewed identifier.

A file that a new index no longer names stays in CloudKit for at least a day, so nobody loses a download that is under way.

### Secrets

The secrets belong to two environments of the repository. Both accept only the branch `main`.

| Environment | Secret | Content |
| --- | --- | --- |
| `development` | `NEVER_SUGGESTED` | The private list, with the ID of a podcast in each line |
| `development`, `production` | `CLOUDKIT_DEVELOPMENT_KEY_ID`, `CLOUDKIT_DEVELOPMENT_KEY` | ID and private half of the server-to-server key for CloudKit Development |
| `production` | `CLOUDKIT_PRODUCTION_KEY_ID`, `CLOUDKIT_PRODUCTION_KEY` | The same for CloudKit Production |

**Directory** and **Production** stop at once if one of their secrets is missing. [`Directory.ckdb`](Directory.ckdb) has the record type and the role that the user of each key needs.

### What the logs do not say

Everybody can load the database, run this code and compare the result. With the size or the checksum of a published catalog, they could find out by trying which podcasts are on the private list. So no message has a size, a checksum or the ID of a podcast, and no run keeps its files. The publisher reports fixed error categories and standard HTTP status codes. It keeps response bodies, record names, user IDs and exception details out of the log.

## Add bindings for a language

Every file of the release `bindings` is a JSON object with the ID of a podcast and the number of its binding:

```json
{"917393e3-1b1e-5cef-ace4-edaa54e1f810": {"binding": 12}}
```

A new language only needs its file there. The next run takes it up:

```bash
gh release upload bindings <language>.json --repo phranck/PlayableDirectory
```
