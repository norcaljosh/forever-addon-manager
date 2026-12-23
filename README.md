# Forever Addon Manager

A small Windows app that keeps your **World of Warcraft: Forever** addons up to date.
It works out where each installed addon comes from, checks for new versions, and installs,
updates or uninstalls them, backing everything up first.

Python 3.8+ standard library only: no installs, no accounts, no ads.

## Getting started

1. Install [Python 3](https://www.python.org/downloads/) (tick "Add python.exe to PATH").
2. Download this repository (Code → Download ZIP) and unzip it anywhere.
3. Double-click **Forever Addon Manager.bat**.

It finds your WoW Forever `Interface\AddOns` folder by itself (from WowUp's settings,
Battle.net's install location or the usual places). If it can't, set it in **Settings**.

## Where it looks for each addon

In order:

1. A source you chose (**Set source** / **Find source**)
2. Where it installed the addon from last time
3. A source it found earlier by searching
4. WowUp's records, if you use WowUp (read only, WowUp isn't changed)
5. The addon's own `.toc` file: git checkout, `X-WoWI-ID`, a GitHub website, `X-Curse-Project-ID`
6. If none of those work, it searches:
   - **parts of an addon you already have**, released from the same GitHub repo with their own tags
     (e.g. a voice pack tagged `quests-audio/v2.6.0` next to the main addon's `spoken/v3.16.0`)
   - **the TOC author's GitHub**: `<Author>/<FolderName>`
   - **CurseForge** (with a key): an exact match from the folder's file fingerprints, then a
     search by name and author
7. Otherwise it says **Not found online**. An addon that wasn't found is searched again after a day.

It downloads from **GitHub releases**, **WoWInterface** and **CurseForge**. CurseForge needs your
own free API key from [console.curseforge.com](https://console.curseforge.com) (Settings). Wago needs
a paid key, so it isn't supported.

## Picking the WoW Forever build

Many addon pages carry one file per WoW version (Retail, Classic, BC, Wrath...). A download is
only installed if it has a TOC that WoW Forever loads (`## Interface: 16xxx` or a
`_Forever` / `_Camelot` .toc). If the first file isn't, the manager tries the page's or release's
other files, then the addon's other sources, and remembers which build worked.

A CurseForge ID in a TOC is checked too: forked addons often keep the original project's ID.
If that project has no Forever file, the manager looks for the real one.

## Addons in several parts

- **One download, many folders** (e.g. a main addon plus a module per class): shown as one row;
  the Folders column says when an update will add folders you don't have yet.
- **One repository, several releases**: each part follows its own tag prefix
  (`owner/repo#prefix`), and parts that come from the same release zip are shown as one row.

## Buttons

Select rows to act on just those (Ctrl / Shift for several).

| Button | What it does |
| --- | --- |
| Check for updates | Checks every addon |
| Update | Installs newer versions (asks first; backs up first) |
| Uninstall | Removes addons (backs up first; warns about addons that need them; can also remove their saved settings) |
| Find source | Searches for an addon with no known source; you confirm the match |
| Set source | `github owner/repo`, `github owner/repo#tag-prefix`, `wowi 12345` or `curseforge 123456` |
| Updates on / off | Never check or change this addon (e.g. your own, unpublished ones) |
| Force reinstall | Installs the latest even if it looks the same or isn't marked for Forever |
| Restore backup | Puts back the last backup, including uninstalled addons |
| Backups folder | Opens `backups\` (the last 5 per addon are kept) |
| Settings | AddOns folder, WowUp file, CurseForge key, GitHub token, updates off, beta versions |

The table: text wraps and rows grow to fit (Notes stay on one line; hover to read all of it).
Drag a column header to move it, drag its edge to resize, right-click the headers to show or
hide columns. The layout is remembered.

The **Progress** bar shows what's happening, e.g.
`Downloading 4/5  SomeAddon  5.2 MB / 9.5 MB  11.7 MB/s download`.

## Safety

- Every update and uninstall backs up the folders it replaces or removes.
- Downloads with unsafe paths are refused; a download must contain the addon's own folder.
- It warns you if WoW is running.
- Your settings, keys and records live in `config.json` / `state.json` next to the app and are
  never uploaded anywhere. API keys are only sent to the site they belong to.

## Command line

```
py forever_addon_manager.py --check        # list updates
py forever_addon_manager.py --update-all   # install every clear update
```

## Files

| File | |
| --- | --- |
| `forever_addon_manager.py` | the window and command line |
| `fam_core.py` | finding sources, checking, installing, uninstalling |
| `fam_table.py` | the table (wrapping rows, movable / hideable columns) |
| `config.json`, `state.json`, `backups\` | created on first run; stay on your PC |

Not affiliated with Blizzard Entertainment, CurseForge, WoWInterface, WowUp or GitHub.
