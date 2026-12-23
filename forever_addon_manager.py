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
# Row colours (pastel background, accent edge):
# red: out of date and can't update yet (errors, needs a key)   orange: not found online
# yellow: an update was found          green: installed matches latest   grey: updates off
STATUS_COLORS = {"red": ("#fde9e9", "#d64545"), "orange": ("#ffeedd", "#f08a24"),
                 "yellow": ("#fff6cf", "#d9a800"), "green": ("#e6f5e9", "#3aa35a"),
                 "off": ("#eff1f3", "#a0a7af")}
BG = "#f4f6f9"
BACKGROUND_DEFAULTS = {"mode": "fit", "zoom": 1.0, "x": 0.5, "y": 0.5, "bar": "#000000", "fade_bars": True}
UI_SCALES = {"Small": 0.8, "Medium": 1.0, "Large": 1.2}
PROJECT_URL = "https://github.com/norcaljosh/forever-addon-manager"
STATUS_TAG = {"Error": "red", "Needs CurseForge key": "red", "No source": "red",
              "Not found online": "orange",
              "Update available": "yellow", "Different version": "yellow",
              "Up to date": "green", "Updates off": "off"}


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
    root.geometry("1240x760")
    root.minsize(860, 520)
    root.configure(background=BG)
    pkgs = []
    busy = {"on": False}
    uiq = queue.Queue()

    def ui(fn):
        uiq.put(fn)

    # ---- icon
    try:
        from fam_icon import ICON_PNG
        icons = [tk.PhotoImage(data=ICON_PNG[n]) for n in (64, 32)]
        root.iconphoto(True, *icons)
        root._icons = icons
    except Exception:
        pass

    # ---- UI size: scale every named font, then spacing in the table
    import tkinter.font as tkfont
    FONT_NAMES = ("TkDefaultFont", "TkTextFont", "TkHeadingFont", "TkMenuFont", "TkFixedFont",
                  "TkCaptionFont", "TkSmallCaptionFont", "TkIconFont", "TkTooltipFont")
    base_sizes = {}
    for n in FONT_NAMES:
        try:
            base_sizes[n] = tkfont.nametofont(n).cget("size") or 9
        except tk.TclError:
            pass
    title_font = tkfont.Font(family=tkfont.nametofont("TkDefaultFont").cget("family"), size=15, weight="bold")
    chip_font = tkfont.Font(family=tkfont.nametofont("TkDefaultFont").cget("family"), size=9, weight="bold")
    mono_font = tkfont.Font(family="Consolas" if os.name == "nt" else "Courier", size=9)
    extra_fonts = [(title_font, 15), (chip_font, 9), (mono_font, 9)]  # (tkinter fonts can't be dict keys)

    def current_scale():
        return UI_SCALES.get(cfg.get("ui_scale", "Medium"), 1.0)

    def apply_fonts():
        f = current_scale()
        for n, size in base_sizes.items():
            sign = -1 if size < 0 else 1
            tkfont.nametofont(n).configure(size=sign * max(6, round(abs(size) * f)))
        for font, size in extra_fonts:
            font.configure(size=max(6, round(size * f)))

    apply_fonts()
    style = ttk.Style(root)
    style.configure("Tool.TButton", padding=(10, 4))
    style.configure("Primary.TButton", padding=(12, 4), font=chip_font)
    style.configure("TFrame", background=BG)
    style.configure("TLabel", background=BG)
    style.configure("TLabelframe", background=BG)
    style.configure("TLabelframe.Label", background=BG, foreground="#3a4654")
    style.configure("TCheckbutton", background=BG)

    # ---- the window is a stack of canvases, so one background picture can show behind all of it
    from fam_table import Backdrop
    backdrop = Backdrop(root)

    def paint(c, wash=None, strength=0.0):
        """Draw the slice of the picture behind canvas c (cached), or the plain window colour."""
        c.delete("bg")
        if not backdrop.enabled:
            c.configure(background=BG)
            return
        w, h = c.winfo_width(), c.winfo_height()
        if w < 2 or h < 2:
            return
        key = (w, h, c.winfo_rootx() - root.winfo_rootx(), c.winfo_rooty() - root.winfo_rooty(),
               id(backdrop._cache[1]) if backdrop._cache else 0, wash, strength)
        if getattr(c, "_slice_key", None) != key:
            c._slice = backdrop.photo(c, wash, strength)
            c._slice_key = (w, h, c.winfo_rootx() - root.winfo_rootx(), c.winfo_rooty() - root.winfo_rooty(),
                            id(backdrop._cache[1]) if backdrop._cache else 0, wash, strength)
        if c._slice is not None:
            c.create_image(0, 0, anchor="nw", image=c._slice, tags="bg")
            c.tag_lower("bg")

    _soon = {}

    def soon(fn):
        """Run fn once per burst of events (window resizing sends dozens a second)."""
        if _soon.get(fn):
            return
        _soon[fn] = True

        def go():
            _soon[fn] = False
            fn()
        root.after(60 if backdrop.resizing else 16, go)  # fewer, cheaper redraws while dragging

    # ---- header: title, folder, summary chips
    headc = tk.Canvas(root, height=60, highlightthickness=0, borderwidth=0, background=BG)
    headc.pack(fill="x")
    path_var = tk.StringVar(value=cfg.get("addons_path") or "(not found - set it in Settings)")
    chip_counts = {}
    CHIPS = (("green", "up to date"), ("yellow", "updates"), ("red", "need attention"),
             ("orange", "not found"), ("off", "updates off"))

    def draw_header():
        c = headc
        c.delete("fg")
        line_t, line_s = title_font.metrics("linespace"), tkfont.nametofont("TkDefaultFont").metrics("linespace")
        need = 12 + line_t + 2 + line_s + 10
        if int(c.cget("height")) != need:
            c.configure(height=need)
        paint(c)
        x, y = 14, 10
        c.create_text(x, y, anchor="nw", text=core.APP_NAME, font=title_font, fill="#16324f", tags="fg")
        tw = title_font.measure(core.APP_NAME)
        c.create_text(x + tw + 8, y + line_t - line_s - 1, anchor="nw", text=f"v{core.APP_VERSION}",
                      fill="#6b7783", tags="fg")
        c.create_text(x, y + line_t + 2, anchor="nw", text="AddOns folder:  " + path_var.get(), fill="#3a4654", tags="fg")
        right = c.winfo_width() - 14
        cy = need // 2
        ch = chip_font.metrics("linespace") + 8
        for key, label in reversed(CHIPS):
            n = chip_counts.get(key, 0)
            if not n:
                continue
            text = f"{n} {label}"
            cw = chip_font.measure(text) + 22
            bg, accent = STATUS_COLORS[key]
            rounded(c, right - cw, cy - ch / 2, right, cy + ch / 2, ch / 2, fill=bg, outline=accent, tags="fg")
            c.create_text(right - cw / 2, cy, text=text, font=chip_font, fill="#2a3645", tags="fg")
            right -= cw + 6

    def rounded(c, x0, y0, x1, y1, r, **kw):
        r = max(0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
        pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1,
               x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
        return c.create_polygon(pts, smooth=True, **kw)

    def update_chips():
        chip_counts.clear()
        for p in pkgs:
            k = STATUS_TAG.get(p.status, "")
            chip_counts[k] = chip_counts.get(k, 0) + 1
        draw_header()

    headc.bind("<Configure>", lambda e: soon(draw_header))
    path_var.trace_add("write", lambda *a: draw_header())

    # ---- toolbar (buttons are placed on the canvas once they exist, further down)
    barc = tk.Canvas(root, height=40, highlightthickness=0, borderwidth=0, background=BG)
    barc.pack(fill="x")
    toolbar = {"groups": [], "right": []}

    def layout_toolbar():
        c = barc
        c.delete("fg")
        h = max([b.winfo_reqheight() for g in toolbar["groups"] for b in g] + [24]) + 10
        if int(c.cget("height")) != h:
            c.configure(height=h)
        paint(c)
        x, cy = 12, h // 2
        for gi, group in enumerate(toolbar["groups"]):
            if gi:
                c.create_line(x + 4, 8, x + 4, h - 8, fill="#b8c2cc", tags="fg")
                x += 12
            for b in group:
                c.create_window(x, cy, anchor="w", window=b, tags="fg")
                x += b.winfo_reqwidth() + 4
        rx = c.winfo_width() - 12
        for b in toolbar["right"]:
            c.create_window(rx, cy, anchor="e", window=b, tags="fg")
            rx -= b.winfo_reqwidth() + 4

    barc.bind("<Configure>", lambda e: soon(layout_toolbar))

    # ---- table
    def save_layout(layout):
        cfg["columns"] = layout
        core.save_json(core.CONFIG_PATH, cfg)

    table = Table(root, COLUMNS, layout=cfg.get("columns"), on_layout=save_layout, colors=STATUS_COLORS,
                  scale=current_scale(), backdrop=backdrop)
    table.pack(fill="both", expand=True, padx=10, pady=(2, 0))

    # ---- tip + progress
    progc = tk.Canvas(root, height=70, highlightthickness=0, borderwidth=0, background=BG)
    progc.pack(fill="x")
    done_msg = {"text": "", "until": 0.0}
    TIP = ("Tip: drag a column header to move it, drag its edge to resize, right-click headers to show / hide "
           "columns. Ctrl / Shift click to select several rows.")

    def draw_progress():
        c = progc
        c.delete("fg")
        f = current_scale()
        line = tkfont.nametofont("TkDefaultFont").metrics("linespace")
        bh = max(12, round(18 * f))
        need = 6 + line + 8 + line + 6 + bh + 6 + line + 8
        if int(c.cget("height")) != need:
            c.configure(height=need)
        paint(c)
        w = c.winfo_width()
        y = 6
        c.create_text(14, y, anchor="nw", text=TIP, fill="#6b7783", tags="fg", width=max(100, w - 28))
        y += line + 8
        c.create_text(14, y, anchor="nw", text="Progress", font=chip_font, fill="#3a4654", tags="fg")
        y += line + 6
        x0, x1 = 14, max(20, w - 14)
        rounded(c, x0, y, x1, y + bh, bh / 2, fill="#e3e9f0", outline="#c9d3de", tags="fg")
        frac = prog.fraction() if prog.active else (1.0 if time.time() < done_msg["until"] else 0.0)
        if frac > 0:
            fx = max(x0 + bh, x0 + int((x1 - x0) * frac))
            rounded(c, x0, y, fx, y + bh, bh / 2, fill="#2f7be0" if prog.active else "#3aa35a", outline="", tags="fg")
            rounded(c, x0 + 2, y + 1, max(x0 + 3, fx - 2), y + bh / 2, bh / 4,
                    fill="#5c9bef" if prog.active else "#64bf80", outline="", tags="fg")
        if prog.active:
            c.create_text((x0 + x1) / 2, y + bh / 2 + 1, text=f"{int(frac * 100)}%", font=chip_font,
                          fill="#ffffff" if frac > 0.5 else "#1f4f8f", tags="fg")
            status = prog.text()
        elif time.time() < done_msg["until"]:
            status = done_msg["text"]
        else:
            status = "Idle"
        c.create_text(14, y + bh + 6, anchor="nw", text=status, fill="#3a4654", tags="fg")

    def finished(text):
        done_msg["text"], done_msg["until"] = "✓ " + text, time.time() + 8

    # ---- log
    logc = tk.Canvas(root, height=150, highlightthickness=0, borderwidth=0, background=BG)
    logc.pack(fill="x")
    logbox = tk.Text(logc, height=7, state="disabled", wrap="word", font=mono_font, background="#fbfcfd",
                     foreground="#2a3645", relief="flat", highlightthickness=1, highlightbackground="#d5dce4",
                     padx=8, pady=6)
    logbox.tag_configure("time", foreground="#9aa5b1")
    logbox.tag_configure("err", foreground="#c62828")
    logbox.tag_configure("ok", foreground="#2e7d32")
    log_item = logc.create_window(10, 4, anchor="nw", window=logbox)

    def layout_log():
        c = logc
        need = 7 * mono_font.metrics("linespace") + 30
        if int(c.cget("height")) != need:
            c.configure(height=need)
        paint(c)
        c.itemconfigure(log_item, width=max(50, c.winfo_width() - 20), height=need - 14)

    logc.bind("<Configure>", lambda e: soon(layout_log))
    backdrop.listen(lambda: (draw_header(), layout_toolbar(), layout_log()))

    log_path = os.path.join(core.HERE, "manager.log")

    def log(msg):
        try:  # also keep a log file next to the app, so problems can be looked at later
            if os.path.exists(log_path) and os.path.getsize(log_path) > 1_000_000:
                os.replace(log_path, log_path + ".old")
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S  ") + msg + "\n")
        except OSError:
            pass
        low = msg.lower()
        tag = "err" if ("error" in low or "failed" in low or "refused" in low or "not built" in low) else \
              ("ok" if low.startswith(("updated ", "restored ", "uninstalled ")) else "")

        def w():
            logbox.configure(state="normal")
            logbox.insert("end", time.strftime("%H:%M:%S  "), "time")
            logbox.insert("end", msg + "\n", tag)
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

    # ---- background picture (needs Pillow; the .exe includes it)
    from tkinter import filedialog
    FADES = {"Subtle": 0.86, "Medium": 0.76, "Bold": 0.62}  # how much white is mixed into the picture

    def resource(*parts):
        """Files shipped with the app (inside the .exe when packaged)."""
        return os.path.join(getattr(sys, "_MEIPASS", core.HERE), *parts)

    def custom_background():
        d = os.path.join(core.HERE, "backgrounds")
        if os.path.isdir(d):
            for f in os.listdir(d):
                if f.lower().startswith("custom."):
                    return os.path.join(d, f)
        return ""

    def apply_background(quiet=True):
        choice = cfg.get("background", "default")
        path = custom_background() if choice == "custom" else (resource("backgrounds", "default.jpg") if choice == "default" else "")
        if not path:
            backdrop.set(None)
            return
        try:
            from PIL import Image
        except ImportError:
            backdrop.set(None)
            if not quiet:
                messagebox.showinfo(core.APP_NAME, "Background pictures need the Pillow package.\n\n"
                                    "Open a command prompt and run:\n    py -m pip install pillow\n\n"
                                    "(The .exe version already includes it.)")
            else:
                log("Background picture: needs Pillow (py -m pip install pillow) - showing plain rows.")
            return
        try:
            img = Image.open(path)
            img.load()
            img.thumbnail((2400, 2400))
            backdrop.set(img, FADES.get(cfg.get("background_fade", "Medium"), 0.76), cfg.get("background_opts"))
        except Exception as e:
            backdrop.set(None)
            log(f"Background picture couldn't be loaded ({e}).")

    def set_background(choice):
        cfg["background"] = choice
        core.save_json(core.CONFIG_PATH, cfg)
        bg_var.set(choice)
        apply_background(quiet=False)

    def choose_background():
        path = filedialog.askopenfilename(parent=root, title="Choose a background picture",
                                          filetypes=[("Pictures", "*.png *.jpg *.jpeg *.bmp *.gif *.webp"), ("All files", "*.*")])
        if not path:
            bg_var.set(cfg.get("background", "default"))
            return
        try:
            from PIL import Image
            Image.open(path).verify()
        except ImportError:
            apply_background(quiet=False)  # explains how to get Pillow
            return
        except Exception:
            messagebox.showerror(core.APP_NAME, "That file isn't a picture the app can open.")
            return
        d = os.path.join(core.HERE, "backgrounds")
        os.makedirs(d, exist_ok=True)
        old = custom_background()
        if old:
            os.remove(old)
        import shutil
        shutil.copyfile(path, os.path.join(d, "custom" + os.path.splitext(path)[1].lower()))  # a copy, so it keeps working
        set_background("custom")
        log(f"Background picture: {os.path.basename(path)}")

    def picture_settings():
        """Layout of the picture: whole picture with bars, or fill and crop; zoom; position; bar colour."""
        from tkinter import colorchooser
        if not backdrop.enabled:
            messagebox.showinfo(core.APP_NAME, "Choose a background picture first (Edit > Background).")
            return
        o = dict(BACKGROUND_DEFAULTS, **(cfg.get("background_opts") or {}))
        win = tk.Toplevel(root)
        win.title("Picture settings")
        win.transient(root)
        win.resizable(False, False)
        frm = ttk.Frame(win, padding=14)
        frm.pack(fill="both", expand=True)
        mode = tk.StringVar(value=o["mode"])
        zoom = tk.DoubleVar(value=o["zoom"] * 100)
        px, py = tk.DoubleVar(value=o["x"] * 100), tk.DoubleVar(value=o["y"] * 100)
        bar = {"colour": o["bar"]}
        fade_bars = tk.BooleanVar(value=o["fade_bars"])
        pending = {"id": None}

        def changed(*_):
            opts = {"mode": mode.get(), "zoom": round(zoom.get()) / 100, "x": round(px.get()) / 100,
                    "y": round(py.get()) / 100, "bar": bar["colour"], "fade_bars": bool(fade_bars.get())}
            zl.configure(text=f"{round(zoom.get())}%")
            if pending["id"]:
                root.after_cancel(pending["id"])

            def go():  # wait for the slider to settle a moment: redrawing the picture takes a few ms
                cfg["background_opts"] = opts
                core.save_json(core.CONFIG_PATH, cfg)
                backdrop.set(backdrop.image, backdrop.wash, opts)
            pending["id"] = root.after(120, go)

        r = 0
        ttk.Label(frm, text="Layout").grid(row=r, column=0, sticky="nw", pady=4)
        lay = ttk.Frame(frm)
        lay.grid(row=r, column=1, sticky="w")
        ttk.Radiobutton(lay, text="Show the whole picture (spare space gets bars)", variable=mode, value="fit",
                        command=changed).pack(anchor="w")
        ttk.Radiobutton(lay, text="Fill the window (edges are cropped)", variable=mode, value="fill",
                        command=changed).pack(anchor="w")
        r += 1
        ttk.Label(frm, text="Zoom").grid(row=r, column=0, sticky="w", pady=4)
        zf = ttk.Frame(frm)
        zf.grid(row=r, column=1, sticky="we")
        ttk.Scale(zf, from_=25, to=300, variable=zoom, command=changed, length=300).pack(side="left")
        zl = ttk.Label(zf, text=f"{round(zoom.get())}%", width=6)
        zl.pack(side="left", padx=6)
        r += 1
        for label, var, ends in (("Left / right", px, "left ←  → right"), ("Up / down", py, "top ↑  ↓ bottom")):
            ttk.Label(frm, text=label).grid(row=r, column=0, sticky="w", pady=4)
            pf = ttk.Frame(frm)
            pf.grid(row=r, column=1, sticky="we")
            ttk.Scale(pf, from_=0, to=100, variable=var, command=changed, length=300).pack(side="left")
            ttk.Label(pf, text=ends, foreground="#6b7783").pack(side="left", padx=6)
            r += 1
        ttk.Label(frm, text="Bar colour").grid(row=r, column=0, sticky="w", pady=4)
        bf = ttk.Frame(frm)
        bf.grid(row=r, column=1, sticky="w")
        swatch = tk.Label(bf, width=4, background=bar["colour"], relief="solid", borderwidth=1)
        swatch.pack(side="left")

        def pick_colour():
            res = colorchooser.askcolor(color=bar["colour"], parent=win, title="Colour of the spare space")
            if res and res[1]:
                bar["colour"] = res[1]
                swatch.configure(background=res[1])
                changed()

        def black():
            bar["colour"] = "#000000"
            swatch.configure(background="#000000")
            changed()
        ttk.Button(bf, text="Choose...", command=pick_colour).pack(side="left", padx=6)
        ttk.Button(bf, text="Black", command=black).pack(side="left")
        r += 1
        ttk.Checkbutton(frm, text="Fade the bars like the picture (keeps text readable over them)",
                        variable=fade_bars, command=changed).grid(row=r, column=1, sticky="w", pady=(6, 0))
        r += 1

        def reset():
            mode.set("fit")
            zoom.set(100)
            px.set(50)
            py.set(50)
            fade_bars.set(True)
            black()
        btns = ttk.Frame(frm)
        btns.grid(row=r, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(btns, text="Reset", command=reset).pack(side="left", padx=4)
        ttk.Button(btns, text="Close", command=win.destroy).pack(side="left")

    def set_fade():
        cfg["background_fade"] = fade_var.get()
        core.save_json(core.CONFIG_PATH, cfg)
        apply_background(quiet=False)

    # ---- menu: Edit > Background, Font scale
    menubar = tk.Menu(root)
    edit = tk.Menu(menubar, tearoff=False)
    bgmenu = tk.Menu(edit, tearoff=False)
    bg_var = tk.StringVar(value=cfg.get("background", "default"))
    bgmenu.add_command(label="Choose a picture...", command=choose_background)
    bgmenu.add_separator()
    bgmenu.add_radiobutton(label="Default picture", variable=bg_var, value="default", command=lambda: set_background("default"))
    bgmenu.add_radiobutton(label="My picture", variable=bg_var, value="custom",
                           command=lambda: set_background("custom") if custom_background() else choose_background())
    bgmenu.add_radiobutton(label="No picture", variable=bg_var, value="none", command=lambda: set_background("none"))
    bgmenu.add_separator()
    bgmenu.add_command(label="Picture settings...", command=picture_settings)
    bgmenu.add_separator()
    fade_var = tk.StringVar(value=cfg.get("background_fade", "Medium"))
    for name in FADES:
        bgmenu.add_radiobutton(label=f"{name} picture", variable=fade_var, value=name, command=set_fade)
    edit.add_cascade(label="Background", menu=bgmenu)
    size_var = tk.StringVar(value=cfg.get("ui_scale", "Medium"))

    def set_size():
        cfg["ui_scale"] = size_var.get()
        core.save_json(core.CONFIG_PATH, cfg)
        apply_fonts()
        table.set_scale(current_scale())
        root.after(30, lambda: (draw_header(), layout_toolbar(), draw_progress(), layout_log()))
        log(f"Font scale: {cfg['ui_scale']}")
    scalemenu = tk.Menu(edit, tearoff=False)
    for name in UI_SCALES:
        scalemenu.add_radiobutton(label=name, variable=size_var, value=name, command=set_size)
    edit.add_cascade(label="Font scale", menu=scalemenu)
    edit.add_separator()
    edit.add_command(label="Settings...", command=lambda: do_settings())
    menubar.add_cascade(label="Edit", menu=edit)
    helpm = tk.Menu(menubar, tearoff=False)
    helpm.add_command(label="Project page", command=lambda: __import__("webbrowser").open(PROJECT_URL))
    helpm.add_command(label="About", command=lambda: messagebox.showinfo(
        core.APP_NAME, f"{core.APP_NAME} v{core.APP_VERSION}\nKeeps your WoW Forever addons up to date.\n\n{PROJECT_URL}"))
    menubar.add_cascade(label="Help", menu=helpm)
    root.configure(menu=menubar)

    # ---- rows
    def refresh():
        rows = []
        for p in pkgs:
            tag = STATUS_TAG.get(p.status, "")
            title = p.main.title if p.main.title == p.name else f"{p.main.title}  ({p.name})"
            folders = str(len(p.folders)) + (f" (+{len(p.adds)} new)" if p.adds else "")
            children = [{"cells": {"addon": f.name, "installed": f.version}} for f in p.folders[1:]]
            children += [{"cells": {"addon": f"{a}  (new in update)"}} for a in p.adds]
            rows.append({"iid": p.name, "tag": tag, "children": children, "cells": {
                "addon": title, "folders": folders, "installed": p.installed_version,
                "latest": p.latest.version if p.latest else "", "source": p.source_label,
                "status": p.status, "note": p.note}})
        table.set_rows(rows)
        update_chips()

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
        finished(f"Checked {len(before)} addons - {n} update{'s' if n != 1 else ''} available")

    def do_check():
        run_bg(check_all)  # always every addon

    def do_update(lst=None, force=False):
        if lst is None:  # the Update button: just the selected rows
            sel = selected()
            if not sel:
                messagebox.showinfo(core.APP_NAME, "Select the addons to update, or use Update all.")
                return
            lst = [p for p in sel if p.status in ("Update available", "Different version")]
        lst = [p for p in lst if not p.excluded and p.latest]
        if not lst:
            messagebox.showinfo(core.APP_NAME, "Nothing to update - no newer versions found. (Check for updates first.)")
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
            failed = [p for p in lst if p.status == "Error"]
            ok = len(lst) - len(failed)
            finished(f"Updated {ok} of {len(lst)} addon{'s' if len(lst) != 1 else ''}"
                     + (f" - failed: {', '.join(p.name for p in failed)}" if failed else ""))
            if failed:
                msg = "\n\n".join(f"{p.main.title}:\n{p.note}" for p in failed[:8])
                ui(lambda: messagebox.showwarning(core.APP_NAME, f"{len(failed)} update(s) didn't install:\n\n{msg}"))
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
                finished(f"Uninstalled {len(targets)} addon{'s' if len(targets) != 1 else ''}")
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
            win.geometry("980x380")
            ttk.Label(win, text="Pick the GitHub repository this addon comes from (check the author matches), "
                                "then press Use this source:", padding=6).pack(anchor="w")
            cols = [("repo", "Repository", 260, True), ("stars", "Stars", 60, True),
                    ("updated", "Updated", 100, True), ("desc", "Description", 520, True)]
            pick = Table(win, cols, layout=cfg.get("columns_find"),
                         on_layout=lambda l: (cfg.__setitem__("columns_find", l), core.save_json(core.CONFIG_PATH, cfg)))
            pick.pack(fill="both", expand=True, padx=6)

            def short(text, n=140):  # twice the old length; it wraps instead of being cut off
                text = " ".join((text or "").split())
                return text if len(text) <= n else text[:n - 1].rstrip() + "…"
            pick.set_rows([{"iid": full, "cells": {"repo": full, "stars": f"★{stars}", "updated": pushed,
                                                   "desc": short(desc)}}
                           for full, desc, stars, pushed in items])
            if items:
                pick.sel = {items[0][0]}
                pick.draw()

            def use():
                chosen = pick.selection()
                if not chosen:
                    messagebox.showinfo(core.APP_NAME, "Click a repository first.", parent=win)
                    return
                repo = chosen[0]
                cfg.setdefault("overrides", {})[p.name] = {"source": "github", "id": repo}
                state.get("not_found", {}).pop(p.name, None)
                core.save_json(core.CONFIG_PATH, cfg)
                log(f"Source for {p.name}: GitHub {repo}")
                win.destroy()
                do_scan()
            btns = ttk.Frame(win)
            btns.pack(pady=6)
            ttk.Button(btns, text="Use this source", command=use).pack(side="left", padx=4)
            ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="left")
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
        ttk.Label(frm, text="CurseForge key: sign in at console.curseforge.com and create an API key (starts with $2a$10$).\n"
                            "It lets the manager update CurseForge addons and identify unknown addons from their files.\n"
                            "GitHub token: only needed if you hit GitHub's limit of 60 checks an hour.",
                  foreground="#555").grid(row=r + 2, column=1, sticky="w", pady=6)

        def save():
            problem = core.curse_key_problem(vars_["curseforge_api_key"].get())
            if problem and not messagebox.askyesno(core.APP_NAME, problem + "\n\nSave it anyway?", parent=win):
                return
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

    def do_update_all():
        """Every yellow row - newer version found, or a version that differs from yours - whatever is selected."""
        do_update([p for p in pkgs if p.status in ("Update available", "Different version")])

    groups = [
        [("Check for updates", do_check, "Primary.TButton"), ("Rescan", lambda: do_scan(), None)],
        [("Update all", do_update_all, "Primary.TButton"), ("Update", lambda: do_update(), None),
         ("Force reinstall", do_force, None)],
        [("Uninstall", do_uninstall, None), ("Restore backup", do_restore_menu, None), ("Backups folder", open_backups, None)],
        [("Find source", do_find, None), ("Set source", do_set_source, None), ("Updates on / off", do_toggle, None)],
    ]
    for group in groups:
        row = []
        for text, cmd, sty in group:
            b = ttk.Button(barc, text=text, command=cmd, style=sty or "Tool.TButton")
            row.append(b)
            buttons.append(b)
        toolbar["groups"].append(row)
    b = ttk.Button(barc, text="⚙ Settings", command=do_settings, style="Tool.TButton")
    toolbar["right"].append(b)
    buttons.append(b)
    root.after(50, layout_toolbar)

    if core.curse_key_problem(cfg.get("curseforge_api_key")):
        log("CurseForge key: " + core.curse_key_problem(cfg.get("curseforge_api_key")))
    log(f"{core.APP_NAME} v{core.APP_VERSION}. Updates off for: {', '.join(cfg.get('disabled', [])) or 'none'}. "
        "Select rows (Ctrl / Shift for several) to act on just those.")
    apply_background()
    root.after(100, pump)
    if cfg.get("addons_path"):
        root.after(200, lambda: do_scan(then_check=True))
    else:
        root.after(300, lambda: (messagebox.showinfo(core.APP_NAME, "WoW Forever's AddOns folder wasn't found. Set it in Settings."),
                                 do_settings()))
    root.mainloop()


def crash_report():
    """The window runs without a console, so a startup error would just close it. Show it and save it."""
    import traceback
    text = traceback.format_exc()
    path = os.path.join(core.HERE, "error.log")
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + core.APP_VERSION + "\n" + text + "\n")
    except OSError:
        pass
    try:
        import tkinter as tk
        from tkinter import messagebox
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror(core.APP_NAME, f"Something went wrong:\n\n{text[-1500:]}\n\nSaved to {path}")
        r.destroy()
    except Exception:
        print(text)


if __name__ == "__main__":
    if any(a in sys.argv for a in ("--check", "--update-all")):
        sys.exit(cli(sys.argv))
    try:
        gui()
    except Exception:
        crash_report()
