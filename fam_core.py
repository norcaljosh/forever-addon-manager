"""
Forever Addon Manager - core logic (no user interface).

Finds where each installed WoW Forever addon comes from, checks for new versions, and
installs / uninstalls them. Python 3.8+ standard library only.
"""
import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

APP_NAME = "Forever Addon Manager"
APP_VERSION = "1.0"
# Settings, records and backups live next to the app: next to the .exe when packaged
# (a one-file exe unpacks its code to a temp folder, so __file__ isn't a good home).
HERE = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
CONFIG_PATH = os.path.join(HERE, "config.json")
STATE_PATH = os.path.join(HERE, "state.json")
BACKUP_DIR = os.path.join(HERE, "backups")
USER_AGENT = "ForeverAddonManager/" + APP_VERSION
CURSE_GAME_ID = 1  # World of Warcraft

DEFAULT_CONFIG = {
    "addons_path": "",            # found automatically on first run
    "wowup_addons_json": "",      # found automatically (optional)
    "disabled": [],               # addons (main folder names) with updates turned off
    "curseforge_api_key": "",     # optional, free from console.curseforge.com
    "github_token": "",           # optional, only for heavy use (GitHub allows 60 checks/hour)
    "overrides": {},              # { "Folder": {"source": "github", "id": "owner/repo"} }
    "allow_prereleases": False,
    "backups_to_keep": 5,
    "columns": {},                # table layout: order, hidden, widths
    "ui_scale": "Medium",         # font scale: Small / Medium / Large
    "background": "default",      # table background picture: default / custom / none
    "background_fade": "Medium",  # Subtle / Medium / Bold
    "background_opts": {},        # picture layout: mode fit/fill, zoom, x, y, bar colour, fade_bars
}

FOREVER_INTERFACE = re.compile(r"\b16\d{3}\b")   # WoW Forever's interface numbers (16001...)
FOREVER_TOC_SUFFIX = re.compile(r"[_-](forever|camelot)\.toc$", re.I)
FLAVOR_WORD = re.compile(r"[_-](forever|camelot|mainline|retail|classic|vanilla|era|bcc|tbc|wrath|wotlkc?|cata|mists|mop|anniversary)\.zip$", re.I)
OTHER_FLAVOR_SUFFIX = re.compile(r"[_-](mainline|classic|vanilla|era|bcc|tbc|wrath|wotlkc?|cata|mists|mop|anniversary)(\.zip)?$", re.I)
SOURCE_NAMES = {"github": "GitHub", "wowi": "WoWInterface", "curseforge": "CurseForge", "wago": "Wago"}


# ================================================================ config / state

def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True)
    os.replace(tmp, path)


def detect_wowup_json():
    p = os.path.join(os.environ.get("APPDATA", ""), "WowUp", "addons.json")
    return p if os.path.isfile(p) else ""


def detect_addons_path():
    """Find WoW Forever's AddOns folder: WowUp's settings, Battle.net's registry, common places."""
    cands = []
    prefs = load_json(os.path.join(os.environ.get("APPDATA", ""), "WowUp", "preferences.json"), {})
    for inst in prefs.get("wow_installations", []) if isinstance(prefs, dict) else []:
        loc = inst.get("location") or ""
        if "_forever_" in loc.lower() or "forever" in (inst.get("displayName") or "").lower():
            cands.append(os.path.join(os.path.dirname(loc), "Interface", "AddOns"))
    if os.name == "nt":
        try:
            import winreg
            for key in (r"SOFTWARE\WOW6432Node\Blizzard Entertainment\World of Warcraft",
                        r"SOFTWARE\Blizzard Entertainment\World of Warcraft"):
                try:
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as k:
                        p = winreg.QueryValueEx(k, "InstallPath")[0]
                        root = os.path.dirname(p.rstrip("\\/"))
                        cands.append(os.path.join(root, "_forever_", "Interface", "AddOns"))
                except OSError:
                    pass
        except ImportError:
            pass
        for drive in "CDEFGH":
            for base in (r"\World of Warcraft", r"\Program Files (x86)\World of Warcraft",
                         r"\Program Files\World of Warcraft", r"\Games\World of Warcraft"):
                cands.append(drive + ":" + base + r"\_forever_\Interface\AddOns")
    for c in cands:
        if c and os.path.isdir(c):
            return c
    return ""


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(load_json(CONFIG_PATH, {}))
    changed = not os.path.exists(CONFIG_PATH)
    if "exclusions" in cfg:  # older name
        cfg["disabled"] = cfg.pop("exclusions")
        changed = True
    if not cfg.get("addons_path") or not os.path.isdir(cfg["addons_path"]):
        found = detect_addons_path()
        if found:
            cfg["addons_path"], changed = found, True
    if not cfg.get("wowup_addons_json"):
        found = detect_wowup_json()
        if found:
            cfg["wowup_addons_json"], changed = found, True
    if changed:
        save_json(CONFIG_PATH, cfg)
    return cfg


def load_state():
    st = load_json(STATE_PATH, {})
    st.setdefault("packages", {})     # what this manager installed: source, version, folders
    st.setdefault("discovered", {})   # sources it found by searching
    st.setdefault("groups", {})       # folders that ship in one download
    return st


def wtf_path(cfg):
    return os.path.normpath(os.path.join(cfg.get("addons_path", ""), "..", "..", "WTF"))


# ================================================================ names

def tokens(name):
    """'SpokenQuestsAudioAlliance' -> {spoken, quests, audio, alliance}; 'quests-audio' -> {quests, audio}"""
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name or "")
    return {t for t in re.split(r"[^A-Za-z0-9]+", s.lower()) if t}


def author_token(author):
    """'Jaliborc (João Cardoso)' -> 'Jaliborc'"""
    m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9_-]*)", strip_colors(author or ""))
    return m.group(1) if m else ""


def variant_of(filename):
    """'MaxDps-v11.2.26-classic.zip' -> 'classic' (which game build a file is for)."""
    m = FLAVOR_WORD.search(filename or "")
    return m.group(1).lower() if m else ""


def version_from_filename(filename):
    m = re.search(r"v?\d+(?:\.\d+)+[a-z]?", filename or "", re.I)
    return m.group(0) if m else filename


def split_github_id(ident):
    """'owner/repo#prefix' -> ('owner/repo', 'prefix')"""
    repo, _, prefix = (ident or "").partition("#")
    return repo, prefix


# ================================================================ TOC scanning

def read_toc(path):
    """The ## fields of a .toc file as a lower-cased dict."""
    fields = {}
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                m = re.match(r"^##\s*([^:]+):\s*(.*?)\s*$", line)
                if m:
                    fields.setdefault(m.group(1).strip().lower(), m.group(2))
    except OSError:
        pass
    return fields


def strip_colors(s):
    s = re.sub(r"\|c[0-9a-fA-F]{8}", "", s or "")
    s = re.sub(r"\|T[^|]*\|t", "", s)
    return s.replace("|r", "").strip()


def pick_toc(folder_path, name):
    """The .toc WoW Forever would load for this folder."""
    tocs = [f for f in os.listdir(folder_path) if f.lower().endswith(".toc")]
    lower = {t.lower(): t for t in tocs}
    for cand in (name + "_forever.toc", name + "-forever.toc", name + "_camelot.toc", name + "-camelot.toc", name + ".toc"):
        if cand.lower() in lower:
            return os.path.join(folder_path, lower[cand.lower()])
    return os.path.join(folder_path, tocs[0]) if tocs else None


def read_git_remote(path):
    try:
        with open(os.path.join(path, ".git", "config"), "r", encoding="utf-8", errors="replace") as f:
            m = re.search(r'\[remote "origin"\][^\[]*?url\s*=\s*(\S+)', f.read())
        return m.group(1) if m else ""
    except OSError:
        return ""


def github_repo_from_url(url):
    m = re.search(r"github\.com[/:]([\w.-]+)/([\w.-]+?)(?:\.git)?(?:[/#?]|$)", url or "")
    return f"{m.group(1)}/{m.group(2)}" if m else ""


class Folder:
    def __init__(self, name, path):
        self.name = name
        self.path = path
        toc = pick_toc(path, name)
        self.toc_path = toc
        self.toc = read_toc(toc) if toc else {}
        self.title = strip_colors(self.toc.get("title", name)) or name
        self.version = self.toc.get("version", "").strip()
        self.author = strip_colors(self.toc.get("author", ""))
        deps = self.toc.get("dependencies") or self.toc.get("requireddeps") or self.toc.get("dep") or ""
        self.deps = [d.strip() for d in deps.split(",") if d.strip()]
        self.curse_id = self.toc.get("x-curse-project-id", "").strip()
        self.wowi_id = self.toc.get("x-wowi-id", "").strip()
        self.wago_id = self.toc.get("x-wago-id", "").strip()
        self.website = self.toc.get("x-website", "").strip()
        self.git_remote = read_git_remote(path)


# ================================================================ packages

class Package:
    """One addon as downloaded: a main folder plus the folders that ship with it."""

    def __init__(self, main):
        self.main = main
        self.folders = [main]
        self.sources = []         # usable sources, best first: (kind, id, why)
        self.all_sources = []     # every lead, usable or not
        self.excluded = False     # updates off
        self.installed_version = main.version
        self.latest = None
        self.status = "Not checked"
        self.note = ""
        self.variant = ""         # which per-game file worked last time (e.g. "classic")
        self.adds = []            # folders the next update would add

    @property
    def name(self):
        return self.main.name

    @property
    def folder_names(self):
        return [f.name for f in self.folders]

    @property
    def source_label(self):
        src = self.sources or self.all_sources
        if not src:
            return "Unknown"
        k, i, _ = src[0]
        return f"{SOURCE_NAMES.get(k, k)}: {i}"


def read_wowup(path):
    """WowUp's tracked addons: {folder: {"provider", "id", "folders", "version"}}"""
    data = load_json(path, {}) if path else {}
    out = {}

    def walk(x):
        if isinstance(x, dict):
            if "providerName" in x and "installedFolders" in x:
                yield x
            else:
                for v in x.values():
                    yield from walk(v)
        elif isinstance(x, list):
            for v in x:
                yield from walk(v)

    for a in walk(data):
        folders = [f.strip() for f in (a.get("installedFolders") or "").split(",") if f.strip()]
        provider = (a.get("providerName") or "").lower()
        kind = {"github": "github", "wowinterface": "wowi", "curseforge": "curseforge", "wago": "wago"}.get(provider)
        rec = {"provider": kind, "id": str(a.get("externalId") or ""), "folders": folders}
        for f in folders:
            out[f] = rec
    return out


def scan(cfg, state):
    """Find every addon folder and group them into packages with their likely sources."""
    root = cfg.get("addons_path", "")
    if not root or not os.path.isdir(root):
        raise RuntimeError("WoW Forever's AddOns folder wasn't found - set it in Settings.")
    folders = {}
    for name in sorted(os.listdir(root), key=str.lower):
        p = os.path.join(root, name)
        if os.path.isdir(p) and not name.startswith("."):
            try:
                if any(f.lower().endswith(".toc") for f in os.listdir(p)):
                    folders[name] = Folder(name, p)
            except OSError:
                pass
    wowup = read_wowup(cfg.get("wowup_addons_json", ""))
    off = {e.lower() for e in cfg.get("disabled", [])}
    owner, groups = {}, {}

    def join(child, main):
        if child in owner or child == main or child in groups and len(groups[child]) > 1:
            return
        owner[child] = main
        groups.setdefault(main, [main]).append(child)

    def group_from(names, first_is_main=True):
        names = [n for n in names if n in folders]
        if len(names) < 2:
            return
        main = next((n for n in names if n in groups and n not in owner), None)  # extend an existing group
        if not main:
            main = names[0] if first_is_main else min(names, key=lambda n: (len(n), n.lower()))
        main = owner.get(main, main)
        groups.setdefault(main, [main])
        for n in names:
            if n != main:
                join(n, main)

    # 1. folders installed / known to ship together
    for main, rec in state.get("packages", {}).items():
        if main in folders:
            group_from([main] + rec.get("folders", []))
    for main, names in state.get("groups", {}).items():
        group_from([main] + list(names))
    # 2. WowUp's groups
    for rec in wowup.values():
        if rec["provider"] and rec["folders"]:
            group_from(rec["folders"])
    # 3. same CurseForge / WoWInterface id in their TOCs
    by_id = {}
    for name, f in folders.items():
        for key in (f.curse_id and "c" + f.curse_id, f.wowi_id and "w" + f.wowi_id):
            if key:
                by_id.setdefault(key, []).append(name)
    for names in by_id.values():
        group_from(names, first_is_main=False)
    # 4. modules: "Main_Something" (or "MainSomething") that depends on "Main"
    for name, f in folders.items():
        if name in owner:
            continue
        for d in f.deps:
            if d in folders and name.lower().startswith(d.lower()) and name != d:
                join(name, owner.get(d, d))
                break

    packages = []
    for name, f in folders.items():
        if name in owner:
            continue
        pkg = Package(f)
        pkg.folders = [folders[n] for n in groups.get(name, [name])]
        pkg.excluded = name.lower() in off
        rec = state.get("packages", {}).get(name)
        if rec:
            pkg.installed_version = rec.get("version") or pkg.installed_version
            pkg.variant = rec.get("variant", "")
        find_sources(pkg, cfg, wowup, rec, state.get("discovered", {}).get(name))
        packages.append(pkg)
    return packages


def find_sources(pkg, cfg, wowup, rec, disc):
    """Sources for an addon, best first. Reads local files only."""
    out = []

    def add(kind, ident, why):
        ident = str(ident).strip()
        if ident and (kind, ident) not in [(k, i) for k, i, _ in out]:
            out.append((kind, ident, why))

    ov = cfg.get("overrides", {}).get(pkg.name)
    if ov and ov.get("source") and ov.get("id"):
        add(ov["source"], ov["id"], "your choice")
    if rec and rec.get("source") and rec.get("id"):
        add(rec["source"], rec["id"], "last install")
    if disc and disc.get("source") and disc.get("id"):
        add(disc["source"], disc["id"], disc.get("why", "found by search"))
    for f in pkg.folders:
        w = wowup.get(f.name)
        if w and w["provider"]:
            add(w["provider"], w["id"], "WowUp")
            break
    m = pkg.main
    repo = github_repo_from_url(m.git_remote)
    if repo:
        add("github", repo, "git checkout")
    if m.wowi_id:
        add("wowi", m.wowi_id, "TOC X-WoWI-ID")
    repo = github_repo_from_url(m.website)
    if repo:
        add("github", repo, "TOC website")
    if m.curse_id:
        add("curseforge", m.curse_id, "TOC X-Curse-Project-ID")
    if m.wago_id:
        add("wago", m.wago_id, "TOC X-Wago-ID")
    pkg.all_sources = out
    pkg.sources = [s for s in out if usable(s, cfg)]
    pkg.note = ""
    if not pkg.sources and out:
        kinds = {SOURCE_NAMES.get(k, k) for k, _, _ in out}
        pkg.note = ("On CurseForge: add your free CurseForge API key in Settings" if "CurseForge" in kinds
                    else "Only on " + ", ".join(sorted(kinds)) + " (not supported)")
    return pkg.sources


def curse_key_problem(key):
    """CurseForge's Core API keys look like '$2a$10$...' (about 60 characters). A 36-character
    'xxxxxxxx-xxxx-...' value is an author upload token, which the Core API refuses (HTTP 403)."""
    key = (key or "").strip()
    if not key:
        return ""
    if re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", key):
        return ("That looks like a CurseForge author upload token, not a Core API key. "
                "Create an API key at console.curseforge.com - it starts with $2a$10$.")
    if not key.startswith("$2a$"):
        return "CurseForge API keys usually start with $2a$10$ - check you copied the whole key."
    return ""


def usable(src, cfg):
    return src[0] in ("github", "wowi") or (src[0] == "curseforge" and bool(cfg.get("curseforge_api_key")))


# ================================================================ progress

class Progress:
    """Shared progress for the UI: which job, which step, bytes moved and speed.
    Written by the worker thread, read by the UI every 100 ms."""
    WEIGHT = {"Downloading": (0.0, 0.55), "Backing up": (0.55, 0.3), "Installing": (0.85, 0.15), "Removing": (0.55, 0.45)}

    def __init__(self):
        self.reset()

    def reset(self):
        self.active, self.kind, self.index, self.count, self.name = False, "", 0, 0, ""
        self.step, self.done_bytes, self.total_bytes, self.speed = "", 0, 0, 0.0
        self._mark = (0.0, 0)

    def start(self, kind, count):
        self.reset()
        self.active, self.kind, self.count = True, kind, count

    def item(self, index, name):
        self.index, self.name = index, name
        self.step, self.done_bytes, self.total_bytes = "", 0, 0

    def begin(self, step, total=0):
        self.step, self.done_bytes, self.total_bytes, self.speed = step, 0, total, 0.0
        self._mark = (time.time(), 0)

    def add(self, n):
        self.done_bytes += n
        now = time.time()
        t0, b0 = self._mark
        if now - t0 >= 0.4:
            inst = (self.done_bytes - b0) / (now - t0)
            self.speed = inst if self.speed == 0 else self.speed * 0.6 + inst * 0.4
            self._mark = (now, self.done_bytes)

    def fraction(self):
        if not self.active or not self.count:
            return 0.0
        part = 0.0
        if self.kind in ("update", "uninstall") and self.step in self.WEIGHT:
            start, width = self.WEIGHT[self.step]
            inner = (self.done_bytes / self.total_bytes) if self.total_bytes else 0.0
            part = start + width * min(1.0, inner)
        return min(1.0, (max(self.index, 1) - 1 + part) / self.count)

    def text(self):
        if not self.active:
            return ""
        if self.kind == "check":
            return f"Checking {self.index}/{self.count}   {self.name}"
        line = f"{self.step or 'Preparing'} {self.index}/{self.count}   {self.name}"
        if self.total_bytes:
            line += f"   {human_bytes(self.done_bytes)} / {human_bytes(self.total_bytes)}"
        elif self.done_bytes:
            line += f"   {human_bytes(self.done_bytes)}"
        if self.speed > 0:
            verb = "download" if self.step == "Downloading" else "write"
            line += f"   {human_bytes(self.speed)}/s {verb}"
        return line


def human_bytes(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


NO_PROGRESS = Progress()


# ================================================================ HTTP

class Http:
    def __init__(self, cfg):
        self.cfg = cfg
        self._releases = {}

    def get(self, url, headers=None, data=None, timeout=60):
        h = {"User-Agent": USER_AGENT}
        h.update(headers or {})
        req = urllib.request.Request(url, headers=h, data=data)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", errors="replace")

    def json(self, url, headers=None, data=None):
        return json.loads(self.get(url, headers, data))

    def github(self, path):
        h = {"Accept": "application/vnd.github+json"}
        if self.cfg.get("github_token"):
            h["Authorization"] = "Bearer " + self.cfg["github_token"]
        return self.json("https://api.github.com" + path, h)

    def releases(self, repo):
        """A repo's recent releases, fetched once per run."""
        if repo not in self._releases:
            rels = self.github(f"/repos/{repo}/releases?per_page=100")
            if not isinstance(rels, list):
                raise RuntimeError("unexpected GitHub reply")
            self._releases[repo] = rels
        return self._releases[repo]

    def curse(self, path, body=None):
        h = {"x-api-key": self.cfg["curseforge_api_key"], "Accept": "application/json"}
        data = None
        if body is not None:
            h["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        return self.json("https://api.curseforge.com" + path, h, data)

    def download(self, url, dest, headers=None, progress=NO_PROGRESS):
        h = {"User-Agent": USER_AGENT}
        host = urllib.parse.urlparse(url).hostname or ""
        for k, v in (headers or {}).items():
            # a CurseForge key goes only to CurseForge's own servers (its CDN now asks for it)
            if k.lower() == "x-api-key" and not (host.endswith("forgecdn.net") or host.endswith("curseforge.com")):
                continue
            h[k] = v
        req = urllib.request.Request(url, headers=h)
        with urllib.request.urlopen(req, timeout=300) as r, open(dest, "wb") as f:
            try:
                total = int(r.headers.get("Content-Length") or 0)
            except ValueError:
                total = 0
            progress.begin("Downloading", total)
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                f.write(chunk)
                progress.add(len(chunk))


class Release:
    def __init__(self, source, ident, version, url, filename, date="", headers=None, extra=None):
        self.source, self.id, self.version, self.url = source, ident, version, url
        self.filename, self.date, self.headers = filename, date, headers or {}
        self.extra = extra or {}


# ================================================================ GitHub

def tag_prefixes(rels):
    """Monorepos tag each part separately: 'spoken/v3.16.0', 'bosses-audio/v1.0.0'."""
    out = []
    for r in rels:
        tag = r.get("tag_name") or ""
        if "/" in tag:
            p = tag.rsplit("/", 1)[0]
            if p not in out:
                out.append(p)
    return out


def best_prefix(name, prefixes):
    """The tag prefix that names this addon: all its words appear in the addon's name."""
    t = tokens(name)
    fits = [p for p in prefixes if tokens(p) and tokens(p) <= t]
    return max(fits, key=lambda p: len(tokens(p))) if fits else ""


def latest_github(http, ident, cfg, pkg_name="", variant=""):
    repo, prefix = split_github_id(ident)
    rels = http.releases(repo)
    if not prefix and pkg_name:
        prefix = best_prefix(pkg_name, tag_prefixes(rels))
    for rel in rels:
        if rel.get("draft") or (rel.get("prerelease") and not cfg.get("allow_prereleases")):
            continue
        tag = rel.get("tag_name") or ""
        if prefix and not tag.startswith(prefix + "/"):
            continue
        assets = [a for a in rel.get("assets", []) if a.get("name", "").lower().endswith(".zip")]
        if not assets:
            continue
        asset = next((a for a in assets if variant and variant_of(a["name"]) == variant), None) \
            or choose_github_asset(http, rel, assets)
        others = [(a["name"], a["browser_download_url"]) for a in assets if a is not asset]
        version = tag.rsplit("/", 1)[-1] if prefix else (tag or rel.get("name") or asset["name"])
        return Release("github", f"{repo}#{prefix}" if prefix else repo, version, asset["browser_download_url"],
                       asset["name"], (rel.get("published_at") or "")[:10], extra={"others": others})
    if any(not r.get("draft") for r in rels):
        raise RuntimeError("has no release downloads (source code only)" if not prefix else f"no '{prefix}' release with a .zip")
    raise RuntimeError("has no releases (source code only)")


def choose_github_asset(http, rel, assets):
    # 1. the packager's release.json says which zip is for which game (by interface number)
    meta = next((a for a in rel.get("assets", []) if a.get("name") == "release.json"), None)
    if meta:
        try:
            info = json.loads(http.get(meta["browser_download_url"]))
            for r in info.get("releases", []):
                for md in r.get("metadata", []):
                    if str(md.get("flavor", "")).lower() in ("forever", "camelot") or FOREVER_INTERFACE.search(str(md.get("interface", ""))):
                        a = next((x for x in assets if x["name"] == r.get("filename")), None)
                        if a:
                            return a
        except Exception:
            pass
    # 2. a zip named for Forever, 3. the plain zip (contents are checked before install)
    for a in assets:
        if re.search(r"forever|camelot", a["name"], re.I):
            return a
    plain = [a for a in assets if not OTHER_FLAVOR_SUFFIX.search(a["name"][:-4]) and "nolib" not in a["name"].lower()]
    return (plain or assets)[0]


def github_repo_exists(http, repo):
    try:
        r = http.github(f"/repos/{repo}")
        return isinstance(r, dict) and not r.get("archived") and r.get("full_name")
    except urllib.error.HTTPError:
        return ""


def search_github(http, pkg, user=""):
    """Repos that might be this addon (for Find source)."""
    title = re.sub(r"[^\w\s-]", " ", pkg.main.title).strip() or pkg.name
    q = f"{pkg.name} in:name user:{user}" if user else f"{title} wow addon"
    res = http.github("/search/repositories?q=" + urllib.parse.quote(q) + "&per_page=10")
    return [(r["full_name"], r.get("description") or "", r.get("stargazers_count", 0), (r.get("pushed_at") or "")[:10])
            for r in res.get("items", [])]


# ================================================================ WoWInterface

def wowi_page_files(http, ident):
    """WoWInterface pages can carry one file per game version (Retail, Classic, BC, Wrath...).
    The API only returns the main one, so read the others off the addon's page."""
    html = http.get(f"https://www.wowinterface.com/downloads/info{ident}")
    out, seen = [], set()
    for m in re.finditer(r'(?:https?://www\.wowinterface\.com)?/downloads/(dlfile\d+/([^"\'?<>\s]+\.zip))', html, re.I):
        url = "https://www.wowinterface.com/downloads/" + m.group(1)
        if url not in seen:
            seen.add(url)
            out.append((urllib.parse.unquote(m.group(2)), url))
    return out


def latest_wowi(http, ident, variant=""):
    if variant:
        try:
            for name, url in wowi_page_files(http, ident):
                if variant_of(name) == variant:
                    return Release("wowi", ident, version_from_filename(name), url, name)
        except Exception:
            pass
    data = http.json(f"https://api.mmoui.com/v3/game/WOW/filedetails/{ident}.json")
    d = data[0] if isinstance(data, list) and data else data
    if not isinstance(d, dict) or not d.get("UIDownload"):
        raise RuntimeError("addon not found on WoWInterface")
    date = ""
    try:
        date = time.strftime("%Y-%m-%d", time.gmtime(int(d.get("UIDate")) / 1000))
    except (ValueError, TypeError):
        pass
    return Release("wowi", ident, str(d.get("UIVersion", "")), d["UIDownload"], d.get("UIFileName") or f"{ident}.zip", date)


# ================================================================ CurseForge

_curse_type_cache = {}


def curse_forever_type(http):
    if "id" not in _curse_type_cache:
        types = http.curse(f"/v1/games/{CURSE_GAME_ID}/version-types").get("data", [])
        found = next((t for t in types if re.search(r"forever|camelot", (t.get("slug", "") + " " + t.get("name", "")), re.I)), None)
        _curse_type_cache["id"] = found and found.get("id")
    return _curse_type_cache["id"]


def curse_file_is_forever(f, type_id):
    if type_id and any(v.get("gameVersionTypeId") == type_id for v in f.get("sortableGameVersions", [])):
        return True
    return any(re.match(r"^1\.6\d", str(v)) or re.search(r"forever", str(v), re.I) for v in f.get("gameVersions", []))


def latest_curseforge(http, ident, cfg):
    t = curse_forever_type(http)
    files = http.curse(f"/v1/mods/{ident}/files?pageSize=50" + (f"&gameVersionTypeId={t}" if t else "")).get("data", [])
    allowed = (1, 2, 3) if cfg.get("allow_prereleases") else (1,)
    files = [f for f in files if f.get("releaseType") in allowed and f.get("isAvailable", True) and curse_file_is_forever(f, t)]
    if not files:
        raise RuntimeError("no WoW Forever file in this project")
    f = max(files, key=lambda x: x.get("fileDate", ""))
    url = f.get("downloadUrl")
    if not url:  # the author turned off third-party downloads; the CDN path still follows this pattern
        fid = int(f["id"])
        url = f"https://edge.forgecdn.net/files/{fid // 1000}/{fid % 1000}/{urllib.parse.quote(f['fileName'])}"
    folders = [m.get("name") for m in f.get("modules", []) if m.get("name")]
    return Release("curseforge", str(ident), f.get("displayName") or f.get("fileName"), url, f.get("fileName", "addon.zip"),
                   (f.get("fileDate") or "")[:10], headers={"x-api-key": cfg["curseforge_api_key"]},
                   extra={"folders": folders, "file_id": f.get("id")})


def murmur2(data, seed=1):
    """32-bit MurmurHash2, as CurseForge uses for addon fingerprints."""
    m, r = 0x5BD1E995, 24
    length = len(data)
    h = (seed ^ length) & 0xFFFFFFFF
    i = 0
    while length >= 4:
        k = data[i] | (data[i + 1] << 8) | (data[i + 2] << 16) | (data[i + 3] << 24)
        k = (k * m) & 0xFFFFFFFF
        k ^= k >> r
        k = (k * m) & 0xFFFFFFFF
        h = (h * m) & 0xFFFFFFFF
        h ^= k
        i += 4
        length -= 4
    if length == 3:
        h ^= data[i + 2] << 16
    if length >= 2:
        h ^= data[i + 1] << 8
    if length >= 1:
        h ^= data[i]
        h = (h * m) & 0xFFFFFFFF
    h ^= h >> 13
    h = (h * m) & 0xFFFFFFFF
    h ^= h >> 15
    return h


def file_hash(path):
    with open(path, "rb") as f:
        data = f.read()
    return murmur2(bytes(b for b in data if b not in (9, 10, 13, 32)))


def folder_fingerprint(folder_path):
    """CurseForge's fingerprint for an addon folder: the TOC files, everything they load, and the
    XML includes of those, each hashed with whitespace removed; then the sorted hashes, hashed."""
    files, seen = [], set()

    def add(path):
        key = os.path.normcase(os.path.abspath(path))
        if key in seen or not os.path.isfile(path):
            return
        seen.add(key)
        files.append(path)
        if path.lower().endswith(".xml"):
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    text = re.sub(r"<!--.*?-->", "", f.read(), flags=re.S)
                for inc in re.findall(r'<(?:Include|Script)\s+file\s*=\s*"([^"]+)"', text, re.I):
                    add(os.path.join(os.path.dirname(path), *re.split(r"[\\/]", inc)))
            except OSError:
                pass

    names = os.listdir(folder_path)
    for n in names:
        if n.lower().endswith(".toc"):
            add(os.path.join(folder_path, n))
            try:
                with open(os.path.join(folder_path, n), "r", encoding="utf-8-sig", errors="replace") as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith("#"):
                            add(os.path.join(folder_path, *re.split(r"[\\/]", line)))
            except OSError:
                pass
    for n in names:
        if n.lower() == "bindings.xml":
            add(os.path.join(folder_path, n))
    hashes = sorted(file_hash(p) for p in files)
    return murmur2("".join(str(h) for h in hashes).encode("ascii"))


def curse_fingerprint_match(http, pkg):
    """Ask CurseForge which project this exact folder came from."""
    fp = folder_fingerprint(pkg.main.path)
    res = http.curse(f"/v1/fingerprints/{CURSE_GAME_ID}", {"fingerprints": [fp]}).get("data", {})
    for m in res.get("exactMatches", []):
        if m.get("id"):
            return str(m["id"])
    return ""


def curse_slugs(pkg):
    """Likely CurseForge page names: 'Scrap' -> 'scrap', 'AtlasLoot Forever [Core]' -> 'atlasloot-forever'."""
    out = []
    for text in (pkg.name, re.sub(r"\[[^\]]*\]|\([^)]*\)", "", pkg.main.title)):
        s = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", text or "")
        for cand in (re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-"),
                     re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")):
            if cand and cand not in out:
                out.append(cand)
    return out


def curse_search(http, pkg):
    """CurseForge projects that may be this addon, best first: exact page names (slugs), then a name
    search (with and without the Forever filter). Projects by a different author than the TOC's are skipped."""
    t = curse_forever_type(http)
    found, seen = [], set()
    want = tokens(pkg.name) | tokens(pkg.main.title)
    author = author_token(pkg.main.author).lower()

    def consider(mods, exact):
        for mod in mods:
            mid = str(mod.get("id", ""))
            if not mid or mid in seen:
                continue
            names = [a.get("name", "").lower() for a in mod.get("authors", [])]
            if author and names and not any(author in n or n in author for n in names if n):
                continue
            overlap = len(tokens(mod.get("name", "")) & want)
            if exact or overlap:
                seen.add(mid)
                found.append((100 if exact else overlap, mid, mod.get("name", "")))

    for slug in curse_slugs(pkg):
        consider(http.curse(f"/v1/mods/search?gameId={CURSE_GAME_ID}&slug={urllib.parse.quote(slug)}").get("data", []), True)
    q = urllib.parse.quote(re.sub(r"\[[^\]]*\]", "", pkg.main.title or pkg.name).strip() or pkg.name)
    for extra in ((f"&gameVersionTypeId={t}" if t else ""), "&sortField=2&sortOrder=desc"):
        consider(http.curse(f"/v1/mods/search?gameId={CURSE_GAME_ID}&searchFilter={q}&pageSize=30{extra}").get("data", []), False)
    found.sort(key=lambda x: -x[0])
    return found


# ================================================================ finding sources online

def latest(http, pkg, cfg, sources=None):
    """Newest release from the first source that answers."""
    errors = []
    for kind, ident, why in (pkg.sources if sources is None else sources):
        try:
            if kind == "github":
                return latest_github(http, ident, cfg, pkg.name, pkg.variant)
            if kind == "wowi":
                return latest_wowi(http, ident, pkg.variant)
            if kind == "curseforge":
                return latest_curseforge(http, ident, cfg)
        except urllib.error.HTTPError as e:
            msg = f"{SOURCE_NAMES.get(kind)} {ident}: HTTP {e.code}"
            if e.code == 403 and kind == "github":
                msg += " (GitHub's hourly limit - try later, or add a GitHub token in Settings)"
            if e.code in (401, 403) and kind == "curseforge":
                msg = "CurseForge refused your API key (HTTP %d). " % e.code + (
                    curse_key_problem(cfg.get("curseforge_api_key")) or "Check the key in Settings (console.curseforge.com).")
            errors.append(msg)
        except Exception as e:
            errors.append(f"{SOURCE_NAMES.get(kind)} {ident}: {e}")
    raise RuntimeError("; ".join(errors) or "no usable source")


def curse_error(e, cfg):
    if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403):
        return f"your API key was refused (HTTP {e.code}). " + (curse_key_problem(cfg.get("curseforge_api_key")) or "Check it in Settings.")
    return str(e)


def discover(http, cfg, state, pkg, packages, log):
    """Look online for a source. Returns ((kind, id, why), notes)."""
    notes = []
    # 1. a part of an addon we already know, released from the same GitHub repo (e.g. Spoken's packs)
    for k in packages:
        if k is pkg or not k.sources or k.sources[0][0] != "github":
            continue
        if not pkg.name.lower().startswith(k.name.lower()) or pkg.name.lower() == k.name.lower():
            continue
        repo, _ = split_github_id(k.sources[0][1])
        try:
            prefixes = tag_prefixes(http.releases(repo))
        except Exception:
            continue
        own = best_prefix(k.name, prefixes)
        pre = best_prefix(pkg.name, [p for p in prefixes if p != own])
        if pre:
            return ("github", f"{repo}#{pre}", f"same repo as {k.name}"), notes
    # 2. GitHub: the TOC's author + the folder name (e.g. Jaliborc/Scrap)
    author = author_token(pkg.main.author)
    if author:
        for name in dict.fromkeys([pkg.name, re.sub(r"\W", "", pkg.main.title)]):
            repo = github_repo_exists(http, f"{author}/{name}")
            if repo:
                try:
                    latest_github(http, repo, cfg, pkg.name)
                    return ("github", repo, "author's GitHub"), notes
                except Exception as e:
                    notes.append(f"Found on GitHub ({repo}) but it {e}")
                    break
    # 3. CurseForge (needs a key): exact fingerprint, then name + author search; must have a Forever file
    if cfg.get("curseforge_api_key"):
        tried = []
        try:
            mid = curse_fingerprint_match(http, pkg)
            if mid and mid == pkg.main.curse_id:
                notes.append(f"CurseForge project {mid} matches these files but has no WoW Forever file")
                mid = ""
            if mid:
                tried.append(mid)
                try:
                    latest_curseforge(http, mid, cfg)
                    return ("curseforge", mid, "CurseForge fingerprint"), notes
                except Exception as e:
                    notes.append(f"CurseForge project {mid} matches these files but has {e}")
        except Exception as e:
            notes.append("CurseForge check failed: " + curse_error(e, cfg))
        try:
            for score, mid, name in curse_search(http, pkg)[:6]:
                if mid in tried or mid == pkg.main.curse_id:
                    continue
                tried.append(mid)
                try:
                    latest_curseforge(http, mid, cfg)
                    return ("curseforge", mid, f"CurseForge: {name}"), notes
                except Exception as e:
                    if score >= 100:  # an exact page-name match that didn't work: say why
                        notes.append(f"CurseForge '{name}' ({mid}): {curse_error(e, cfg)}")
        except Exception as e:
            notes.append("CurseForge search failed: " + curse_error(e, cfg))
    else:
        notes.append("CurseForge not searched (add your free API key in Settings)")
    # 4. a GitHub repo with exactly the folder's name - only suggested, never used on its own
    try:
        exact = [r for r in search_github(http, pkg) if r[0].split("/")[1].lower() == pkg.name.lower()]
        if exact:
            notes.append(f"Possible GitHub match: {exact[0][0]} - check it with Find source")
    except Exception:
        pass
    return None, notes


def remember_discovery(cfg, state, pkg, src, packages):
    state.setdefault("discovered", {})[pkg.name] = {"source": src[0], "id": src[1], "why": src[2]}
    # parts released together from one repo tag (e.g. 'owner/repo#quests-audio') ship as one download:
    # group them. (CurseForge downloads are grouped from the file's own folder list instead.)
    same = [p.name for p in packages if p is not pkg and p.sources and p.sources[0][:2] == src[:2]] \
        if src[0] == "github" and "#" in src[1] else []
    if same:
        names = sorted([pkg.name] + same, key=lambda n: (len(n), n.lower()))
        groups = state.setdefault("groups", {})
        for main in list(groups):  # fold any earlier partial group of these parts into one
            if main in names or set(groups[main]) & set(names):
                names = sorted(set(names) | {main} | set(groups.pop(main)), key=lambda n: (len(n), n.lower()))
        groups[names[0]] = names[1:]
    save_json(STATE_PATH, state)


def check(http, cfg, state, pkg, packages, log, force_search=False):
    """Check one addon; may look online for a source first."""
    pkg.latest, pkg.adds = None, []
    if pkg.excluded:
        pkg.status, pkg.note = "Updates off", ""
        return
    tried_discovery = False
    if not pkg.sources:
        # searching costs GitHub's hourly allowance: an addon that wasn't found is searched again after a day
        miss = state.setdefault("not_found", {}).get(pkg.name)
        import hashlib
        key_now = hashlib.sha256((cfg.get("curseforge_api_key") or "").encode()).hexdigest()[:12]
        if miss and time.time() - miss.get("at", 0) < 86400 and miss.get("key") == key_now and not force_search:
            src, notes = None, miss.get("notes", [])
        else:
            src, notes = discover(http, cfg, state, pkg, packages, log)
            if not src and not any("failed" in n for n in notes):  # real "not found", not an error
                state["not_found"][pkg.name] = {"at": time.time(), "key": key_now, "notes": notes}
                save_json(STATE_PATH, state)
        tried_discovery = True
        if not src:
            pkg.status = "Not found online"
            pkg.note = "; ".join(notes) if notes else "Not in WowUp, its TOC, GitHub or CurseForge - use Set source"
            curse = next((i for k, i, _ in pkg.all_sources if k == "curseforge"), "")
            if curse and not cfg.get("curseforge_api_key"):
                pkg.status = "Needs CurseForge key"
                pkg.note = f"On CurseForge (project {curse}) - add your free API key in Settings"
            return
        state.get("not_found", {}).pop(pkg.name, None)
        pkg.sources.insert(0, src)
        remember_discovery(cfg, state, pkg, src, packages)
    try:
        rel = latest(http, pkg, cfg)
    except Exception as e:
        # a TOC's CurseForge ID can point at the project an addon was forked from: search for the real one
        if not tried_discovery and any(s[0] == "curseforge" for s in pkg.sources):
            src, notes = discover(http, cfg, state, pkg, packages, log)
            if src and src[:2] not in [s[:2] for s in pkg.sources]:
                pkg.sources.insert(0, src)
                remember_discovery(cfg, state, pkg, src, packages)
                try:
                    rel = latest(http, pkg, cfg)
                    pkg.note = f"TOC's CurseForge ID has no Forever file; using {src[2]}"
                except Exception as e2:
                    pkg.status, pkg.note = "Error", str(e2)
                    return
            else:
                pkg.status, pkg.note = "Error", str(e) + ("; " + "; ".join(notes) if notes and "refused" not in str(e) else "")
                return
        else:
            pkg.status, pkg.note = "Error", str(e)
            return
    pkg.latest = rel
    local = set(pkg.folder_names)
    folders = rel.extra.get("folders") or []
    if folders:
        pkg.adds = [f for f in folders if f not in local and not os.path.isdir(os.path.join(cfg["addons_path"], f))]
        mine = [f for f in folders if f in local or os.path.isdir(os.path.join(cfg["addons_path"], f))]
        if len(mine) > 1 and set(mine) - local:  # other local folders ship in this download: group them
            state.setdefault("groups", {})[pkg.name] = sorted(set(mine) - {pkg.name})
            save_json(STATE_PATH, state)
    newer = is_newer(rel.version, pkg.installed_version)
    pkg.status = {True: "Update available", False: "Up to date"}.get(newer, "Different version")
    where = f"{SOURCE_NAMES.get(rel.source)} {rel.id}" + (f" ({rel.date})" if rel.date else "")
    extra = []
    if pkg.adds:
        extra.append(f"adds {len(pkg.adds)} folder{'s' if len(pkg.adds) != 1 else ''}: {', '.join(pkg.adds[:4])}" + ("..." if len(pkg.adds) > 4 else ""))
    if newer is None:
        extra.append("can't compare version names - update to be sure")
    pkg.note = (pkg.note + "; " if pkg.note else "") + where + ("; " + "; ".join(extra) if extra else "")


# ================================================================ versions

def version_key(v):
    v = re.sub(r"\.zip$", "", (v or "").lower())
    return tuple(int(n) for n in re.findall(r"\d+", v))


def is_newer(latest_v, installed_v):
    """True if latest looks newer; None if we can't tell."""
    a, b = version_key(latest_v), version_key(installed_v)
    if not a or not b:
        return None if (latest_v or "").strip().lower() != (installed_v or "").strip().lower() else False
    return a > b


# ================================================================ installing

def zip_folders(zf):
    """Top-level addon folders inside a zip, refusing unsafe paths."""
    tops = set()
    for n in zf.namelist():
        p = n.replace("\\", "/")
        if p.startswith("/") or ".." in p.split("/") or re.match(r"^[A-Za-z]:", p):
            raise RuntimeError(f"unsafe path in zip: {n}")
        parts = p.split("/")
        if len(parts) > 1 and parts[0]:
            tops.add(parts[0])
    return sorted(tops)


def forever_compatible(zf):
    """Does the zip have a TOC WoW Forever treats as current? None if there are no TOCs."""
    found_any = False
    for n in zf.namelist():
        parts = n.replace("\\", "/").split("/")
        if len(parts) == 2 and parts[1].lower().endswith(".toc"):
            found_any = True
            if FOREVER_TOC_SUFFIX.search(parts[1]):
                return True
            try:
                text = zf.read(n).decode("utf-8", errors="replace")
            except Exception:
                continue
            m = re.search(r"^##\s*Interface:\s*(.+)$", text, re.M)
            if m and FOREVER_INTERFACE.search(m.group(1)):
                return True
    return False if found_any else None


def wow_running():
    if os.name != "nt":
        return False
    try:
        import subprocess
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Wow.exe", "/NH"], capture_output=True, text=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return "wow.exe" in out.lower()
    except Exception:
        return False


STORED_EXT = (".ogg", ".mp3", ".blp", ".tga", ".png", ".jpg", ".m2", ".zip")


def _zip_tree(dest, items, progress):
    """items: [(full_path, archive_name)]"""
    sized = []
    for full, arc in items:
        try:
            sized.append((full, arc, os.path.getsize(full)))
        except OSError:
            pass
    progress.begin("Backing up", sum(s for _, _, s in sized))
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for full, arc, size in sized:
            stored = os.path.splitext(full)[1].lower() in STORED_EXT  # already compressed: just store
            z.write(full, arc, compress_type=zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED)
            progress.add(size)


def _files_under(paths):
    out = []
    for p in paths:
        if not os.path.isdir(p):
            continue
        base = os.path.dirname(p)
        for dirpath, _, names in os.walk(p):
            for fn in names:
                full = os.path.join(dirpath, fn)
                out.append((full, os.path.relpath(full, base)))
    return out


def list_backups(pkg_name):
    if not os.path.isdir(BACKUP_DIR):
        return []
    return sorted(f for f in os.listdir(BACKUP_DIR)
                  if f.startswith(pkg_name + "_20") and f.endswith(".zip") and not f.endswith(".settings.zip"))


def backup_folders(cfg, pkg_name, paths, progress=NO_PROGRESS, settings_files=None):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d_%H-%M-%S")
    dest = os.path.join(BACKUP_DIR, f"{pkg_name}_{stamp}.zip")
    _zip_tree(dest, _files_under(paths), progress)
    if settings_files:
        wtf = wtf_path(cfg)
        _zip_tree(dest[:-4] + ".settings.zip", [(f, os.path.relpath(f, wtf)) for f in settings_files], NO_PROGRESS)
    keep = int(cfg.get("backups_to_keep", 5))
    for old in (list_backups(pkg_name)[:-keep] if keep > 0 else []):
        for fn in (old, old[:-4] + ".settings.zip"):
            try:
                os.remove(os.path.join(BACKUP_DIR, fn))
            except OSError:
                pass
    return dest


def work_dir(root):
    """A temp folder on the same drive as AddOns, so moving new folders in is instant."""
    try:
        return tempfile.mkdtemp(prefix="fam_", dir=os.path.dirname(os.path.abspath(root)))
    except OSError:
        return tempfile.mkdtemp(prefix="fam_")


def alternates(http, rel):
    """Other files of the same release / page, best guesses for Forever first."""
    if rel.source == "github":
        files = rel.extra.get("others", [])
    elif rel.source == "wowi":
        try:
            files = wowi_page_files(http, rel.id)
        except Exception:
            files = []
    else:
        files = []
    order = {"forever": 0, "camelot": 0, "classic": 1, "": 2}
    files = [f for f in files if f[1] != rel.url and f[0].lower().endswith(".zip") and "nolib" not in f[0].lower()]
    files.sort(key=lambda f: order.get(variant_of(f[0]), 3))
    return [Release(rel.source, rel.id, version_from_filename(name) if rel.source == "wowi" else rel.version,
                    url, name, rel.date) for name, url in files]


def candidate_releases(http, cfg, pkg, rel, log):
    """rel first, then the other files of the same release/page, then the other sources."""
    yield rel
    yield from alternates(http, rel)
    for src in [s for s in pkg.sources if s[:2] != (rel.source, rel.id)]:
        try:
            other = latest(http, pkg, cfg, sources=[src])
        except Exception as e:
            log(f"  {SOURCE_NAMES.get(src[0])} {src[1]}: {e}")
            continue
        yield other
        yield from alternates(http, other)


def install(http, cfg, state, pkg, rel, log, force=False, progress=NO_PROGRESS):
    """Download the best file for WoW Forever and replace the addon's folders."""
    root = cfg["addons_path"]
    if pkg.excluded:
        raise RuntimeError("updates are turned off for this addon")
    tmpdir = work_dir(root)
    try:
        zpath = os.path.join(tmpdir, "download.zip")
        chosen, tops, problems = None, None, []
        for n, cand in enumerate(candidate_releases(http, cfg, pkg, rel, log)):
            if n >= 8:
                break
            log(f"{'Downloading' if n == 0 else '  Trying'} {pkg.name} {cand.version if n == 0 else cand.filename} "
                f"from {SOURCE_NAMES.get(cand.source)}...")
            try:
                try:
                    http.download(cand.url, zpath, cand.headers, progress=progress)
                except TypeError:
                    http.download(cand.url, zpath, cand.headers)
                with zipfile.ZipFile(zpath) as zf:
                    t = zip_folders(zf)
                    if not t:
                        raise RuntimeError("no addon folders in it")
                    if pkg.name not in t and not force:
                        raise RuntimeError(f"doesn't contain {pkg.name} (it has: {', '.join(t[:6])})")
                    if forever_compatible(zf) is False and not force:
                        raise RuntimeError("not built for WoW Forever")
            except (RuntimeError, zipfile.BadZipFile, urllib.error.URLError, OSError) as e:
                if "unsafe path" in str(e):
                    raise
                problems.append(f"{cand.filename}: {e}")
                log(f"  {cand.filename}: {e}")
                continue
            chosen, tops = cand, t
            break
        if not chosen:
            raise RuntimeError("no WoW Forever build found (" + "; ".join(problems[-3:]) + ")")
        if chosen is not rel:
            log(f"  Using {chosen.filename} - it's the build for WoW Forever.")
        new = [t for t in tops if t not in pkg.folder_names and not os.path.isdir(os.path.join(root, t))]
        if new:
            log(f"  Adds {len(new)} folder(s): {', '.join(new)}")
        with zipfile.ZipFile(zpath) as zf:
            replace = sorted(set(pkg.folder_names) | set(tops))
            existing = [os.path.join(root, r) for r in replace if os.path.isdir(os.path.join(root, r))]
            backup = backup_folders(cfg, pkg.name, existing, progress)
            log(f"  Backed up to {os.path.basename(backup)}")
            stage = os.path.join(tmpdir, "x")
            members = [m for m in zf.infolist() if m.filename.replace("\\", "/").split("/")[0] in tops]
            progress.begin("Installing", sum(m.file_size for m in members))
            for member in members:
                zf.extract(member, stage)
                progress.add(member.file_size)
        for r in replace:
            p = os.path.join(root, r)
            if os.path.isdir(p):
                shutil.rmtree(p)
        for t in tops:
            shutil.move(os.path.join(stage, t), os.path.join(root, t))
        state.setdefault("packages", {})[pkg.name] = {
            "source": chosen.source, "id": chosen.id, "version": chosen.version, "folders": tops,
            "installed": time.strftime("%Y-%m-%d %H:%M"), "file": chosen.filename,
            "variant": variant_of(chosen.filename) if (chosen is not rel or pkg.variant) else "",
        }
        save_json(STATE_PATH, state)
        pkg.variant = state["packages"][pkg.name]["variant"]
        pkg.latest = chosen
        return f"Updated {pkg.name} to {chosen.version}"
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ================================================================ uninstall / restore

def saved_settings_files(cfg, folder_names):
    """WTF\\Account\\*\\SavedVariables\\<Folder>.lua (+ .bak), account-wide and per character."""
    wtf = wtf_path(cfg)
    want = {n.lower() + ".lua" for n in folder_names} | {n.lower() + ".lua.bak" for n in folder_names}
    out = []
    acct = os.path.join(wtf, "Account")
    if not os.path.isdir(acct):
        return out
    for dirpath, dirs, files in os.walk(acct):
        if os.path.basename(dirpath).lower() == "savedvariables":
            out += [os.path.join(dirpath, f) for f in files if f.lower() in want]
            dirs[:] = []
    return out


def dependents(pkg, packages):
    """Other addons that need one of this addon's folders."""
    mine = {n.lower() for n in pkg.folder_names}
    return [p for p in packages if p is not pkg and any(d.lower() in mine for f in p.folders for d in f.deps)]


def uninstall(cfg, state, pkg, log, with_settings=False, progress=NO_PROGRESS):
    root = cfg["addons_path"]
    paths = [os.path.join(root, n) for n in pkg.folder_names if os.path.isdir(os.path.join(root, n))]
    settings = saved_settings_files(cfg, pkg.folder_names) if with_settings else []
    backup = backup_folders(cfg, pkg.name, paths, progress, settings_files=settings)
    log(f"  Backed up to {os.path.basename(backup)}")
    progress.begin("Removing", len(paths) + len(settings))
    for p in paths:
        shutil.rmtree(p, ignore_errors=True)
        progress.add(1)
    for f in settings:
        try:
            os.remove(f)
        except OSError:
            pass
        progress.add(1)
    state.get("packages", {}).pop(pkg.name, None)
    state.get("discovered", {}).pop(pkg.name, None)
    state.get("groups", {}).pop(pkg.name, None)
    save_json(STATE_PATH, state)
    extra = f" and {len(settings)} saved-settings file(s)" if settings else ""
    return f"Uninstalled {pkg.name} ({len(paths)} folder(s){extra})"


def restore_last_backup(cfg, state, pkg_name, log):
    files = list_backups(pkg_name)
    if not files:
        raise RuntimeError(f"no backup for {pkg_name}")
    path = os.path.join(BACKUP_DIR, files[-1])
    root = cfg["addons_path"]
    with zipfile.ZipFile(path) as zf:
        for t in zip_folders(zf):
            p = os.path.join(root, t)
            if os.path.isdir(p):
                shutil.rmtree(p)
        zf.extractall(root)
    settings = path[:-4] + ".settings.zip"
    if os.path.exists(settings):
        with zipfile.ZipFile(settings) as zf:
            zip_folders(zf)  # safety check
            zf.extractall(wtf_path(cfg))
    state.get("packages", {}).pop(pkg_name, None)  # the restored files' own TOC version applies again
    save_json(STATE_PATH, state)
    return f"Restored {pkg_name} from {files[-1]}"
