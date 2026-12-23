#!/usr/bin/env python3
"""
Forever Addon Manager - keeps your World of Warcraft: Forever addons up to date.

  Window:        double-click "Forever Addon Manager.bat"  (or: py forever_addon_manager.py)
  Command line:  py forever_addon_manager.py --check        list what has updates
                 py forever_addon_manager.py --update-all   install every clear update

Finds where each addon comes from (WowUp's records, the addon's own files, GitHub,
WoWInterface, CurseForge), checks for new versions, installs or uninstalls them.
Everything it changes is backed up first. Python 3.8+ standard library only.
"""
import os
import re
import sys
import threading
import time

import fam_core as core


# ================================================================ command line

def cli(args):
    cfg = core.load_config()
    state = core.load_state()
    http = core.Http(cfg)
    pkgs = core.scan(cfg, state)
    print(f"{len(pkgs)} addons in {cfg['addons_path']}")
    for p in pkgs:
        core.check(http, cfg, state, p, pkgs, print)
        print(f"  {p.name:32} {p.installed_version[:22]:22} -> {(p.latest.version if p.latest else '-')[:22]:22} "
              f"{p.status}  {p.note}")
    if "--update-all" in args:
        if core.wow_running():
            print("WoW is running - close it first.")
            return 1
        for p in pkgs:
            if p.status == "Update available" and p.latest:
                try:
                    print(core.install(http, cfg, state, p, p.latest, print))
                except Exception as e:
                    print(f"  {p.name}: {e}")
    return 0


# ================================================================ window

COLUMNS = [  # key, title, width, wraps
    ("addon", "Addon", 230, True),
    ("folders", "Folders", 70, True),
    ("installed", "Installed", 130, True),
    ("latest", "Latest", 130, True),
    ("source", "Source", 190, True),
    ("status", "Status", 120, True),
    ("note", "Notes", 380, False),
]
STATUS_COLORS = {"update": "#0a7d18", "error": "#b00020", "off": "#7a828a", "notfound": "#8a6d00",
                 "child": "#5b6672"}


def gui():
    import queue
    import tkinter as tk
    from tkinter import ttk, messagebox, simpledialog
    from fam_table import Table

    cfg = core.load_config()
    state = core.load_state()
    http = core.Http(cfg)
    prog = core.Progress()

    root = tk.Tk()
    root.title(f"{core.APP_NAME} v{core.APP_VERSION}")
    root.geometry("1200x700")
    pkgs = []
    busy = {"on": False}
    uiq = queue.Queue()

    def ui(fn):
        uiq.put(fn)

    # ---- top: folder
    top = ttk.Frame(root, padding=6)
    top.pack(fill="x")
    path_var = tk.StringVar(value=cfg.get("addons_path") or "(not found - set it in Settings)")
    ttk.Label(top, text="AddOns folder:").pack(side="left")
    ttk.Label(top, textvariable=path_var, foreground="#555").pack(side="left", padx=4)

    bar = ttk.Frame(root, padding=(6, 0))
    bar.pack(fill="x")

    # ---- table
    def save_layout(layout):
        cfg["columns"] = layout
        core.save_json(core.CONFIG_PATH, cfg)

    table = Table(root, COLUMNS, layout=cfg.get("columns"), on_layout=save_layout, colors=STATUS_COLORS)
    table.pack(fill="both", expand=True, padx=6, pady=4)
    ttk.Label(root, text="Drag a column header to move it, drag its edge to resize, right-click headers to show / hide columns.",
              foreground="#777").pack(anchor="w", padx=8)

    # ---- progress
    pframe = ttk.LabelFrame(root, text="Progress", padding=(8, 4))
    pframe.pack(fill="x", padx=6, pady=(4, 4))
    BAR_H = 18
    canvas = tk.Canvas(pframe, height=BAR_H, highlightthickness=1, highlightbackground="#9aa7b4",
                       background="#e8edf2", borderwidth=0)
    canvas.pack(fill="x")
    fill = canvas.create_rectangle(0, 0, 0, BAR_H + 2, fill="#1f6fd1", width=0)
    pct = canvas.create_text(6, BAR_H // 2 + 1, anchor="w", text="", fill="#ffffff", font=("Segoe UI", 9, "bold"))
    prog_label = ttk.Label(pframe, text="Idle", foreground="#444")
    prog_label.pack(anchor="w", pady=(3, 0))

    def draw_progress():
        w = max(1, canvas.winfo_width())
        frac = prog.fraction() if prog.active else 0.0
        canvas.coords(fill, 0, 0, int(w * frac), BAR_H + 2)
        canvas.itemconfigure(pct, text=f"{int(frac * 100)}%" if prog.active else "",
                             fill="#ffffff" if frac > 0.04 else "#1f6fd1")
        prog_label.configure(text=prog.text() if prog.active else "Idle")

    # ---- log
    logbox = tk.Text(root, height=8, state="disabled", wrap="word")
    logbox.pack(fill="x", padx=6, pady=(0, 6))

    def log(msg):
        def w():
            logbox.configure(state="normal")
            logbox.insert("end", time.strftime("%H:%M:%S  ") + msg + "\n")
            logbox.see("end")
            logbox.configure(state="disabled")
        ui(w)

    def pump():
        try:
            while True:
                uiq.get_nowait()()
        except queue.Empty:
            pass
        draw_progress()
        root.after(100, pump)

    # ---- rows
    def refresh():
        rows = []
        for p in pkgs:
            tag = {"Update available": "update", "Error": "error", "Updates off": "off",
                   "Not found online": "notfound", "Needs CurseForge key": "notfound"}.get(p.status, "")
            title = p.main.title if p.main.title == p.name else f"{p.main.title}  ({p.name})"
            folders = str(len(p.folders)) + (f" (+{len(p.adds)} new)" if p.adds else "")
            children = [{"cells": {"addon": f.name, "installed": f.version}} for f in p.folders[1:]]
            children += [{"cells": {"addon": f"{a}  (new in update)"}} for a in p.adds]
            rows.append({"iid": p.name, "tag": tag, "children": children, "cells": {
                "addon": title, "folders": folders, "installed": p.installed_version,
                "latest": p.latest.version if p.latest else "", "source": p.source_label,
                "status": p.status, "note": p.note}})
        table.set_rows(rows)

    def selected():
        names = set(table.selection())
        return [p for p in pkgs if p.name in names]

    buttons = []

    def run_bg(fn, done=None):
        if busy["on"]:
            return
        busy["on"] = True
        for b in buttons:
            b.state(["disabled"])

        def work():
            try:
                fn()
            except Exception as e:
                log(f"Error: {e}")
            finally:
                def fin():
                    busy["on"] = False
                    for b in buttons:
                        b.state(["!disabled"])
                    refresh()
                    if done:
                        done()
                ui(fin)
        threading.Thread(target=work, daemon=True).start()

    def rescan():
        nonlocal pkgs
        old = {p.name: p for p in pkgs}
        pkgs = core.scan(cfg, state)
        for p in pkgs:  # keep check results while the source and version are unchanged
            o = old.get(p.name)
            if (o and o.latest and not p.excluded and p.sources and p.sources[0][:2] == (o.latest.source, o.latest.id)
                    and p.installed_version == o.installed_version and p.folder_names == o.folder_names):
                p.latest, p.status, p.note, p.adds = o.latest, o.status, o.note, o.adds
            elif p.excluded:
                p.status = "Updates off"

    def do_scan(then_check=False):
        def work():
            rescan()
            known = sum(1 for p in pkgs if p.sources)
            off = sum(1 for p in pkgs if p.excluded)
            log(f"Found {len(pkgs)} addons ({sum(len(p.folders) for p in pkgs)} folders): {known} with a source, "
                f"{off} with updates off.")
            if then_check:
                check_all()
        run_bg(work)

    def check_all():
        prog.start("check", len(pkgs))
        for i, p in enumerate(list(pkgs), 1):
            prog.item(i, p.name)
            core.check(http, cfg, state, p, pkgs, log)
            ui(refresh)
        prog.reset()
        before = {p.name for p in pkgs}
        rescan_keep = {p.name: (p.latest, p.status, p.note, p.adds) for p in pkgs}
        rescan()  # parts found to ship together are merged into one row
        for p in pkgs:
            if p.name in rescan_keep and p.status in ("Not checked", "Updates off"):
                p.latest, p.status, p.note, p.adds = rescan_keep[p.name]
        merged = len(before) - len(pkgs)
        n = sum(1 for p in pkgs if p.status == "Update available")
        log(f"Checked {len(before)} addons: {n} update(s) available." + (f" Merged {merged} into the addons they ship with." if merged > 0 else ""))

    def do_check():
        run_bg(check_all)  # always every addon

    def do_update(lst=None, force=False):
        if lst is None:
            sel = selected()
            lst = [p for p in (sel or pkgs) if p.status == "Update available" or (sel and p.status == "Different version")]
        lst = [p for p in lst if not p.excluded and p.latest]
        if not lst:
            messagebox.showinfo(core.APP_NAME, "Nothing to update. Check for updates first, or select addons that show a newer version.")
            return
        if core.wow_running() and not messagebox.askyesno(core.APP_NAME, "WoW is running. Updating addons while it runs can break them until you /reload.\n\nContinue anyway?"):
            return
        names = "\n".join(f"  {p.name}: {p.installed_version or '?'} -> {p.latest.version}" for p in lst[:25])
        if not messagebox.askyesno(core.APP_NAME, f"Update {len(lst)} addon(s)? Each is backed up first.\n\n{names}"):
            return

        def work():
            prog.start("update", len(lst))
            for i, p in enumerate(lst, 1):
                prog.item(i, p.name)
                try:
                    log(core.install(http, cfg, state, p, p.latest, log, force=force, progress=prog))
                    p.installed_version = p.latest.version
                    p.status, p.note, p.adds = "Up to date", "Just updated", []
                except Exception as e:
                    p.status, p.note = "Error", str(e)
                    log(f"  {p.name}: {e}")
            prog.reset()
            rescan()
        run_bg(work)

    def do_force():
        lst = [p for p in selected() if p.latest and not p.excluded]
        if not lst:
            messagebox.showinfo(core.APP_NAME, "Select an addon that has been checked (it has a Latest version).")
            return
        if messagebox.askyesno(core.APP_NAME, "Install the latest version even if it looks the same or isn't marked for WoW Forever?"):
            do_update(lst, force=True)

    def do_uninstall():
        lst = selected()
        if not lst:
            messagebox.showinfo(core.APP_NAME, "Select the addon(s) to uninstall.")
            return
        names = {p.name for p in lst}
        needed = {}
        for p in lst:
            for d in core.dependents(p, pkgs):
                if d.name not in names:
                    needed.setdefault(p.name, []).append(d.name)
        win = tk.Toplevel(root)
        win.title("Uninstall")
        win.transient(root)
        win.grab_set()
        frm = ttk.Frame(win, padding=12)
        frm.pack(fill="both", expand=True)
        folders = sum(len(p.folders) for p in lst)
        lines = [f"Remove {len(lst)} addon(s) ({folders} folder(s)) from the AddOns folder?", ""]
        lines += [f"  {p.main.title}: {', '.join(p.folder_names)}" for p in lst[:12]]
        lines += ["", "Each is backed up first - 'Restore backup' brings it back."]
        ttk.Label(frm, text="\n".join(lines), justify="left", wraplength=560).pack(anchor="w")
        unpublished = [p.name for p in lst if not p.all_sources]
        if unpublished:
            ttk.Label(frm, text=f"Not published online: {', '.join(unpublished)}. The backup will be the only other copy "
                                f"(unless you have one yourself).", foreground="#b00020", wraplength=560,
                      justify="left").pack(anchor="w", pady=(8, 0))
        also = tk.BooleanVar(value=False)
        if needed:
            txt = "; ".join(f"{d} needs {n}" for n, ds in needed.items() for d in ds)
            ttk.Label(frm, text=f"Warning: {txt}.", foreground="#8a6d00", wraplength=560, justify="left").pack(anchor="w", pady=(8, 0))
            dep_var = tk.BooleanVar(value=False)
            ttk.Checkbutton(frm, text="Also uninstall the addons that need them", variable=dep_var).pack(anchor="w")
        else:
            dep_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(frm, text="Also delete their saved settings (WTF\\...\\SavedVariables; backed up too)",
                        variable=also).pack(anchor="w", pady=(8, 0))
        btns = ttk.Frame(frm)
        btns.pack(anchor="e", pady=(12, 0))

        def go():
            win.destroy()
            targets = list(lst)
            if dep_var.get():
                extra = {d for ds in needed.values() for d in ds}
                targets += [p for p in pkgs if p.name in extra]
            if core.wow_running() and not messagebox.askyesno(core.APP_NAME, "WoW is running. Continue anyway?"):
                return

            def work():
                prog.start("uninstall", len(targets))
                for i, p in enumerate(targets, 1):
                    prog.item(i, p.name)
                    try:
                        log(core.uninstall(cfg, state, p, log, with_settings=also.get(), progress=prog))
                    except Exception as e:
                        log(f"  {p.name}: {e}")
                prog.reset()
                rescan()
            run_bg(work)
        ttk.Button(btns, text="Uninstall", command=go).pack(side="left", padx=4)
        ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="left")

    def do_toggle():
        lst = selected()
        if not lst:
            messagebox.showinfo(core.APP_NAME, "Select the addon(s) to switch updates on or off for.")
            return
        off = cfg.setdefault("disabled", [])
        for p in lst:
            if p.excluded:
                off[:] = [e for e in off if e.lower() != p.name.lower()]
                p.excluded, p.status, p.note = False, "Not checked", ""
                log(f"{p.name}: updates ON.")
            else:
                off.append(p.name)
                p.excluded, p.status, p.note, p.latest, p.adds = True, "Updates off", "", None, []
                log(f"{p.name}: updates OFF - it won't be checked or changed.")
        core.save_json(core.CONFIG_PATH, cfg)
        refresh()

    def parse_source(val):
        repo = core.github_repo_from_url(val)
        m = re.match(r"^(github|wowi|wowinterface|curseforge|curse)\s+(\S+)$", val, re.I)
        if m:
            kind = {"wowinterface": "wowi", "curse": "curseforge"}.get(m.group(1).lower(), m.group(1).lower())
            ident = m.group(2)
            if kind == "github":
                ident = core.github_repo_from_url(ident) or ident
            return {"source": kind, "id": ident}
        if repo:
            return {"source": "github", "id": repo}
        if re.match(r"^[\w.-]+/[\w.-]+(#[\w.-]+)?$", val):
            return {"source": "github", "id": val}
        return None

    def do_set_source():
        lst = selected()
        if len(lst) != 1:
            messagebox.showinfo(core.APP_NAME, "Select one addon.")
            return
        p = lst[0]
        val = simpledialog.askstring(core.APP_NAME, f"Source for {p.name}:\n\n"
                                     "  GitHub:        github owner/repo   (or paste its URL)\n"
                                     "  GitHub, one part of a repo:   github owner/repo#tag-prefix\n"
                                     "  WoWInterface:  wowi 12345\n"
                                     "  CurseForge:    curseforge 123456   (needs your API key)\n\n"
                                     "Leave empty to clear your choice.", parent=root)
        if val is None:
            return
        val = val.strip()
        ov = cfg.setdefault("overrides", {})
        if not val:
            ov.pop(p.name, None)
        else:
            parsed = parse_source(val)
            if not parsed:
                messagebox.showerror(core.APP_NAME, "Didn't understand that. Example: github owner/repo")
                return
            ov[p.name] = parsed
        state.get("not_found", {}).pop(p.name, None)
        core.save_json(core.CONFIG_PATH, cfg)
        log(f"Source for {p.name}: {ov.get(p.name, 'cleared')}")
        do_scan()

    def do_find():
        lst = [p for p in selected() if not p.excluded]
        if len(lst) != 1:
            messagebox.showinfo(core.APP_NAME, "Select one addon that has updates on.")
            return
        p = lst[0]
        result = {}

        def work():
            src, notes = core.discover(http, cfg, state, p, pkgs, log)
            result["src"], result["notes"] = src, notes
            try:
                user = core.author_token(p.main.author)
                items = core.search_github(http, p, user) if user else []
                items += [i for i in core.search_github(http, p) if i[0] not in [x[0] for x in items]]
            except Exception as e:
                items = []
                log(f"GitHub search failed: {e}")
            result["items"] = items

        def done():
            src = result.get("src")
            if src and messagebox.askyesno(core.APP_NAME, f"Found {p.name} at {core.SOURCE_NAMES.get(src[0])} {src[1]} "
                                                           f"({src[2]}).\n\nUse this source?"):
                core.remember_discovery(cfg, state, p, src, pkgs)
                state.get("not_found", {}).pop(p.name, None)
                core.save_json(core.STATE_PATH, state)
                log(f"Source for {p.name}: {core.SOURCE_NAMES.get(src[0])} {src[1]}")
                do_scan()
                return
            items = result.get("items") or []
            if not items:
                messagebox.showinfo(core.APP_NAME, f"Nothing found for {p.main.title}.\n\n" + "\n".join(result.get("notes", []))
                                    + "\n\nIf you know where it's from, use Set source.")
                return
            win = tk.Toplevel(root)
            win.title(f"Possible sources for {p.name}")
            win.geometry("760x320")
            ttk.Label(win, text="Pick the GitHub repository this addon comes from (check the author matches):",
                      padding=6).pack(anchor="w")
            lb = tk.Listbox(win, height=10)
            for full, desc, stars, pushed in items:
                lb.insert("end", f"{full}   ★{stars}   updated {pushed}   {desc[:70]}")
            lb.pack(fill="both", expand=True, padx=6)

            def use():
                i = lb.curselection()
                if not i:
                    return
                cfg.setdefault("overrides", {})[p.name] = {"source": "github", "id": items[i[0]][0]}
                state.get("not_found", {}).pop(p.name, None)
                core.save_json(core.CONFIG_PATH, cfg)
                log(f"Source for {p.name}: GitHub {items[i[0]][0]}")
                win.destroy()
                do_scan()
            ttk.Button(win, text="Use this source", command=use).pack(pady=6)
        run_bg(work, done)

    def do_restore():
        lst = selected()
        if len(lst) != 1:
            messagebox.showinfo(core.APP_NAME, "Select one addon.")
            return
        p = lst[0]
        if not core.list_backups(p.name):
            messagebox.showinfo(core.APP_NAME, f"There's no backup of {p.name} yet.")
            return
        if messagebox.askyesno(core.APP_NAME, f"Put back the last backup of {p.name}?"):
            run_bg(lambda: (log(core.restore_last_backup(cfg, state, p.name, log)), rescan()))

    def restore_uninstalled():
        """Backups of addons that are no longer installed (after Uninstall)."""
        if not os.path.isdir(core.BACKUP_DIR):
            return []
        have = {p.name for p in pkgs}
        names = sorted({f.rsplit("_20", 1)[0] for f in os.listdir(core.BACKUP_DIR)
                        if f.endswith(".zip") and not f.endswith(".settings.zip") and "_20" in f})
        return [n for n in names if n not in have]

    def do_restore_menu():
        gone = restore_uninstalled()
        if selected() or not gone:
            do_restore()
            return
        win = tk.Toplevel(root)
        win.title("Restore an uninstalled addon")
        ttk.Label(win, text="Backups of addons that aren't installed now:", padding=6).pack(anchor="w")
        lb = tk.Listbox(win, height=10, width=50)
        for n in gone:
            lb.insert("end", n)
        lb.pack(fill="both", expand=True, padx=6)

        def go():
            i = lb.curselection()
            if not i:
                return
            name = gone[i[0]]
            win.destroy()
            run_bg(lambda: (log(core.restore_last_backup(cfg, state, name, log)), rescan()))
        ttk.Button(win, text="Restore", command=go).pack(pady=6)

    def do_settings():
        win = tk.Toplevel(root)
        win.title("Settings")
        win.geometry("760x340")
        frm = ttk.Frame(win, padding=10)
        frm.pack(fill="both", expand=True)
        fields = [("addons_path", "WoW Forever AddOns folder"), ("wowup_addons_json", "WowUp addons.json (optional)"),
                  ("curseforge_api_key", "CurseForge API key (optional, free)"), ("github_token", "GitHub token (optional)")]
        vars_ = {}
        for i, (k, label) in enumerate(fields):
            ttk.Label(frm, text=label).grid(row=i, column=0, sticky="w", pady=3)
            v = tk.StringVar(value=cfg.get(k, ""))
            ttk.Entry(frm, textvariable=v, width=72, show="*" if "key" in k or "token" in k else "").grid(row=i, column=1, sticky="we", pady=3)
            vars_[k] = v
        off_var = tk.StringVar(value=", ".join(cfg.get("disabled", [])))
        r = len(fields)
        ttk.Label(frm, text="Updates off for").grid(row=r, column=0, sticky="w", pady=3)
        ttk.Entry(frm, textvariable=off_var, width=72).grid(row=r, column=1, sticky="we", pady=3)
        pre = tk.BooleanVar(value=cfg.get("allow_prereleases", False))
        ttk.Checkbutton(frm, text="Allow beta / alpha versions", variable=pre).grid(row=r + 1, column=1, sticky="w")
        ttk.Label(frm, text="CurseForge key: sign in at console.curseforge.com and create an API key. It lets the manager\n"
                            "update CurseForge addons and identify unknown addons from their files.\n"
                            "GitHub token: only needed if you hit GitHub's limit of 60 checks an hour.",
                  foreground="#555").grid(row=r + 2, column=1, sticky="w", pady=6)

        def save():
            for k, v in vars_.items():
                cfg[k] = v.get().strip()
            cfg["disabled"] = [e.strip() for e in off_var.get().split(",") if e.strip()]
            cfg["allow_prereleases"] = bool(pre.get())
            core.save_json(core.CONFIG_PATH, cfg)
            core._curse_type_cache.clear()
            state["not_found"] = {}  # new keys or paths: search again
            core.save_json(core.STATE_PATH, state)
            path_var.set(cfg["addons_path"] or "(not found - set it in Settings)")
            win.destroy()
            do_scan()
        ttk.Button(frm, text="Save", command=save).grid(row=r + 3, column=1, sticky="e")

    def open_backups():
        os.makedirs(core.BACKUP_DIR, exist_ok=True)
        if os.name == "nt":
            os.startfile(core.BACKUP_DIR)

    for text, cmd in (("Rescan", lambda: do_scan()), ("Check for updates", do_check), ("Update", lambda: do_update()),
                      ("Uninstall", do_uninstall), ("Find source", do_find), ("Set source", do_set_source),
                      ("Updates on / off", do_toggle), ("Force reinstall", do_force), ("Restore backup", do_restore_menu),
                      ("Backups folder", open_backups), ("Settings", do_settings)):
        b = ttk.Button(bar, text=text, command=cmd)
        b.pack(side="left", padx=2, pady=4)
        buttons.append(b)

    log(f"{core.APP_NAME} v{core.APP_VERSION}. Updates off for: {', '.join(cfg.get('disabled', [])) or 'none'}. "
        "Select rows (Ctrl / Shift for several) to act on just those.")
    root.after(100, pump)
    if cfg.get("addons_path"):
        root.after(200, lambda: do_scan(then_check=True))
    else:
        root.after(300, lambda: (messagebox.showinfo(core.APP_NAME, "WoW Forever's AddOns folder wasn't found. Set it in Settings."),
                                 do_settings()))
    root.mainloop()


if __name__ == "__main__":
    if any(a in sys.argv for a in ("--check", "--update-all")):
        sys.exit(cli(sys.argv))
    gui()
