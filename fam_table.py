"""
A table for tkinter that the built-in Treeview can't do:
  - text wraps inside its column and each row grows to fit (per column on/off)
  - drag a column header to move the column; drag a header's right edge to resize it
  - right-click a header for a menu that shows / hides columns
  - rows can have child rows (click the arrow to expand)
  - Ctrl / Shift click for multiple selection; hover a clipped cell to see all of it
"""
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

SEL_BG = "#cfe3fb"
SEL_EDGE = "#4a8fe0"
HOVER_EDGE = "#9cc3f0"
STRIPE_BG = "#f7f9fb"
GRID = "#e6e9ee"
HEAD_BG = "#eef1f5"
HEAD_LINE = "#c9d0d8"
TEXT = "#1d2733"


class Table(ttk.Frame):
    def __init__(self, parent, columns, layout=None, on_layout=None, on_select=None, colors=None, scale=1.0, backdrop=None):
        """columns: [(key, title, default_width, wraps)] - the first column is always shown.
        colors: {row tag: (pastel row background, accent colour for the left edge)}"""
        super().__init__(parent)
        self.scale = scale
        self.hover_iid = None
        self.backdrop, self._bg_photo, self._head_photo, self.bands = backdrop, None, None, []
        if backdrop:
            backdrop.listen(lambda: self.draw())
        self._bg_pending = False
        self.columns = {c[0]: {"title": c[1], "width": c[2], "wrap": c[3]} for c in columns}
        self._default_widths = {c[0]: c[2] for c in columns}
        self.default_order = [c[0] for c in columns]
        self.first = self.default_order[0]
        self.on_layout, self.on_select = on_layout, on_select
        self.colors = colors or {}
        self.font = tkfont.nametofont("TkDefaultFont")
        self.head_font = self.font.copy()
        self.head_font.configure(weight="bold")
        self._metrics()
        self.rows, self.sel, self.anchor = [], set(), None
        self.hits, self.clipped = [], []
        self.order, self.hidden = list(self.default_order), set()
        self.apply_layout(layout or {})

        self.head = tk.Canvas(self, height=self.head_h, background=HEAD_BG, highlightthickness=0, borderwidth=0)
        self.body = tk.Canvas(self, background="white", highlightthickness=0, borderwidth=0)
        self.vsb = ttk.Scrollbar(self, orient="vertical", command=self.body.yview)
        self.hsb = ttk.Scrollbar(self, orient="horizontal", command=self._xview)
        self.body.configure(yscrollcommand=self._yscroll, xscrollcommand=self._xscroll)
        self.head.grid(row=0, column=0, sticky="ew")
        self.body.grid(row=1, column=0, sticky="nsew")
        self.vsb.grid(row=0, column=1, rowspan=2, sticky="ns")
        self.hsb.grid(row=2, column=0, sticky="ew")
        self.rowconfigure(1, weight=1)
        self.columnconfigure(0, weight=1)

        self.body.bind("<Configure>", lambda e: self._draw_soon())
        self.body.bind("<Button-1>", self._click)
        self.body.bind("<Motion>", self._hover)
        self.body.bind("<Leave>", lambda e: (self._tip_hide(), self._set_hover(None)))
        for w in (self.body, self.head):
            w.bind("<MouseWheel>", self._wheel)
            w.bind("<Button-4>", lambda e: self.body.yview_scroll(-3, "units"))
            w.bind("<Button-5>", lambda e: self.body.yview_scroll(3, "units"))
        self.head.bind("<Button-1>", self._head_press)
        self.head.bind("<B1-Motion>", self._head_drag)
        self.head.bind("<ButtonRelease-1>", self._head_release)
        self.head.bind("<Motion>", self._head_hover)
        self.head.bind("<Button-3>", self._head_menu)
        self._drag = None
        self._tip = None

    # ------------------------------------------------------------ background picture
    def _draw_soon(self):
        """Window resizes send many events; redraw once per burst (about 60 times a second at most)."""
        if not getattr(self, "_draw_pending", False):
            self._draw_pending = True

            def go():
                self._draw_pending = False
                self.draw()
            self.after(60 if self.backdrop and self.backdrop.resizing else 16, go)

    @property
    def picture(self):
        return bool(self.backdrop and self.backdrop.enabled)

    def _yscroll(self, first, last):
        self.vsb.set(first, last)
        self._bg_soon()

    def _xscroll(self, first, last):
        self.hsb.set(first, last)
        self._bg_soon()

    def _bg_soon(self):
        if self.picture and not self._bg_pending:
            self._bg_pending = True
            self.after(15, self._draw_bg)

    def _draw_bg(self):
        """The picture stays put behind the rows (it doesn't scroll); status colours are blended into it."""
        self._bg_pending = False
        b = self.body
        b.delete("bg")
        self.head.delete("bg")
        if not self.picture:
            return
        try:
            from PIL import Image, ImageTk
        except ImportError:
            return
        w, h = max(1, b.winfo_width()), max(1, b.winfo_height())
        img = self.backdrop.region(b, w, h)
        if img is None:
            return
        # the header: the same picture behind a light wash
        hw, hh = max(1, self.head.winfo_width()), max(1, self.head.winfo_height())
        himg = self.backdrop.region(self.head, hw, hh)
        if himg is not None:
            himg = Image.blend(himg, Image.new("RGB", himg.size, HEAD_BG), 0.55)
            self._head_photo = ImageTk.PhotoImage(himg)
            self.head.create_image(self.head.canvasx(0), 0, anchor="nw", image=self._head_photo, tags="bg")
            self.head.tag_lower("bg")
        vx, vy = b.canvasx(0), b.canvasy(0)
        for y0, y1, colour, strength in self.bands:
            top, bot = max(y0, vy), min(y1, vy + h)
            if bot <= top:
                continue
            box = (0, int(top - vy), w, int(bot - vy))
            region = img.crop(box)
            img.paste(Image.blend(region, Image.new("RGB", region.size, colour), strength), box)
        self._bg_photo = ImageTk.PhotoImage(img)
        b.create_image(vx, vy, anchor="nw", image=self._bg_photo, tags="bg")
        b.tag_lower("bg")

    # ------------------------------------------------------------ size
    def _metrics(self):
        s = self.scale
        self.pad_x, self.pad_y = round(6 * s), round(5 * s)
        self.min_row = round(24 * s)
        self.arrow_w, self.indent = round(14 * s), round(18 * s)
        self.edge_w = max(3, round(4 * s))
        self.head_h = round(28 * s)

    def set_scale(self, scale):
        """UI size: fonts are scaled by the caller; this scales spacing and column widths."""
        self.scale = scale
        self.head_font = self.font.copy()
        self.head_font.configure(weight="bold")
        self._metrics()
        self.head.configure(height=self.head_h)
        self.draw()

    def _colw(self, k):
        return round(self.columns[k]["width"] * self.scale)

    # ------------------------------------------------------------ layout
    def apply_layout(self, layout):
        order = [k for k in layout.get("order", []) if k in self.columns]
        self.order = order + [k for k in self.default_order if k not in order]
        self.hidden = {k for k in layout.get("hidden", []) if k in self.columns and k != self.first}
        for k, w in (layout.get("widths") or {}).items():
            if k in self.columns:
                try:
                    self.columns[k]["width"] = max(40, int(w))
                except (TypeError, ValueError):
                    pass

    def layout(self):
        return {"order": list(self.order), "hidden": sorted(self.hidden),
                "widths": {k: c["width"] for k, c in self.columns.items()}}

    def _layout_changed(self):
        self.draw()
        if self.on_layout:
            self.on_layout(self.layout())

    def visible(self):
        return [k for k in self.order if k not in self.hidden]

    def _col_x(self):
        """[(key, x0, x1)] for visible columns; the last one stretches to fill the window."""
        out, x = [], 0
        vis = self.visible()
        avail = max(self.body.winfo_width(), 1)
        for i, k in enumerate(vis):
            w = self._colw(k)
            if i == len(vis) - 1 and x + w < avail:
                w = avail - x
            out.append((k, x, x + w))
            x += w
        return out

    # ------------------------------------------------------------ data
    def set_rows(self, rows):
        """rows: [{"iid", "cells": {key: text}, "tag", "children": [{"cells": {...}}]}]"""
        expanded = {r["iid"] for r in self.rows if r.get("expanded")}
        for r in rows:
            r["expanded"] = r["iid"] in expanded
        self.rows = rows
        ids = {r["iid"] for r in rows}
        self.sel &= ids
        self.draw()

    def selection(self):
        return [r["iid"] for r in self.rows if r["iid"] in self.sel]

    # ------------------------------------------------------------ drawing
    def _fit(self, text, width, font=None):
        font = font or self.font
        if font.measure(text) <= width:
            return text, False
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if font.measure(text[:mid] + "…") <= width:
                lo = mid
            else:
                hi = mid - 1
        return text[:lo] + "…", True

    def draw(self):
        cols = self._col_x()
        total_w = cols[-1][2] if cols else 0
        # header
        h = self.head
        h.delete("all")
        hh = self.head_h
        for k, x0, x1 in cols:
            title, _ = self._fit(self.columns[k]["title"], x1 - x0 - 2 * self.pad_x, self.head_font)
            h.create_text(x0 + self.pad_x, hh // 2, anchor="w", text=title, font=self.head_font, fill="#2a3645")
            h.create_line(x1 - 1, 5, x1 - 1, hh - 5, fill=HEAD_LINE)
        h.create_line(0, hh - 1, total_w, hh - 1, fill=HEAD_LINE)
        # body
        b = self.body
        b.delete("all")
        self.hits, self.clipped, self.bands = [], [], []
        y, n = 0, 0
        for row in self.rows:
            y = self._draw_row(row, row, y, cols, total_w, 0, n)
            n += 1
            if row.get("expanded"):
                for child in row.get("children", []):
                    y = self._draw_row(child, row, y, cols, total_w, 1, n)
        b.configure(scrollregion=(0, 0, total_w, max(y, 1)))
        h.configure(scrollregion=(0, 0, total_w, self.head_h))
        if self._drag and self._drag.get("moving"):
            self._draw_marker()
        self._draw_bg()

    def _draw_row(self, row, parent, y, cols, total_w, depth, n):
        b = self.body
        selected = parent["iid"] in self.sel
        tag = parent.get("tag")
        tint, accent = self.colors.get(tag, (None, None))
        if depth == 1 and tint:  # child rows: a lighter wash of the parent's colour
            tint = _mix(tint, "#ffffff", 0.55)
        bg = SEL_BG if selected else (tint or (STRIPE_BG if n % 2 else "#ffffff"))
        picture = self.picture
        # with a background picture the row colour is blended into the picture instead of painted
        rect = b.create_rectangle(0, y, total_w, y + self.min_row, fill="" if picture else bg, width=0)
        edge = b.create_rectangle(0, y, self.edge_w, y + self.min_row, fill=accent or bg, width=0) if (accent or selected) else None
        fg = "#56616d" if depth else TEXT
        bottom = y + self.min_row
        line = self.font.metrics("linespace")
        for k, x0, x1 in cols:
            text = str(row["cells"].get(k, "") or "")
            x = x0 + self.pad_x + (self.edge_w if x0 == 0 else 0)
            if k == self.first:
                x += depth * self.indent
                if depth == 0 and row.get("children"):
                    b.create_text(x, y + self.pad_y + line // 2, anchor="w",
                                  text="▾" if row.get("expanded") else "▸", font=self.font, fill="#5b6672")
                x += self.arrow_w
            width = max(10, x1 - x - self.pad_x)
            if self.columns[k]["wrap"]:
                item = b.create_text(x, y + self.pad_y, anchor="nw", text=text, width=width, font=self.font, fill=fg)
            else:
                shown, cut = self._fit(text, width)
                item = b.create_text(x, y + self.pad_y, anchor="nw", text=shown, font=self.font, fill=fg)
                if cut:
                    self.clipped.append((x0, y, x1, text, item))
            bb = b.bbox(item)
            if bb:
                bottom = max(bottom, bb[3] + self.pad_y)
        for i, (x0, cy, x1, text, item) in enumerate(self.clipped):
            if cy == y:
                self.clipped[i] = (x0, y, x1, text, bottom)
        b.coords(rect, 0, y, total_w, bottom)
        if picture and (selected or tint):
            self.bands.append((y, bottom, bg, 0.75 if selected else 0.6))
        if edge:
            b.coords(edge, 0, y, self.edge_w, bottom)
            if selected:
                b.itemconfigure(edge, fill=SEL_EDGE)
        b.create_line(0, bottom, total_w, bottom, fill=GRID)
        if depth == 0 and parent["iid"] == self.hover_iid and not selected:
            b.create_rectangle(1, y + 1, total_w - 2, bottom - 1, outline=HOVER_EDGE, width=1)
        self.hits.append((y, bottom, parent, depth))
        return bottom + 1

    def _set_hover(self, iid):
        if iid != self.hover_iid:
            self.hover_iid = iid
            self.draw()

    # ------------------------------------------------------------ body events
    def _row_at(self, event):
        y = self.body.canvasy(event.y)
        for y0, y1, row, depth in self.hits:
            if y0 <= y <= y1:
                return row, depth
        return None, 0

    def _click(self, event):
        self.body.focus_set()
        row, depth = self._row_at(event)
        if not row:
            self.sel.clear()
            self.draw()
            self._selected()
            return
        x = self.body.canvasx(event.x)
        first = next((c for c in self._col_x() if c[0] == self.first), None)
        if depth == 0 and row.get("children") and first and first[1] <= x <= first[1] + self.pad_x + self.edge_w + self.arrow_w + 4:
            row["expanded"] = not row.get("expanded")
            self.draw()
            return
        iid = row["iid"]
        ctrl, shift = event.state & 0x0004, event.state & 0x0001
        if shift and self.anchor:
            ids = [r["iid"] for r in self.rows]
            if self.anchor in ids:
                a, z = sorted((ids.index(self.anchor), ids.index(iid)))
                self.sel = set(ids[a:z + 1]) | (self.sel if ctrl else set())
        elif ctrl:
            self.sel ^= {iid}
            self.anchor = iid
        else:
            self.sel = {iid}
            self.anchor = iid
        self.draw()
        self._selected()

    def _selected(self):
        if self.on_select:
            self.on_select(self.selection())

    def _wheel(self, event):
        self.body.yview_scroll(int(-event.delta / 120) * 3 or (-1 if event.delta > 0 else 1), "units")

    def _xview(self, *args):
        self.body.xview(*args)
        self.head.xview(*args)

    # ------------------------------------------------------------ tooltip for clipped text
    def _hover(self, event):
        row, _ = self._row_at(event)
        self._set_hover(row["iid"] if row else None)
        x, y = self.body.canvasx(event.x), self.body.canvasy(event.y)
        for x0, y0, x1, text, y1 in self.clipped:
            if x0 <= x <= x1 and y0 <= y <= y1:
                self._tip_show(text, event.x_root + 12, event.y_root + 14)
                return
        self._tip_hide()

    def _tip_show(self, text, x, y):
        if self._tip and self._tip_text == text:
            self._tip.geometry(f"+{x}+{y}")
            return
        self._tip_hide()
        t = tk.Toplevel(self)
        t.wm_overrideredirect(True)
        t.geometry(f"+{x}+{y}")
        tk.Label(t, text=text, background="#fffbe6", relief="solid", borderwidth=1, wraplength=520,
                 justify="left", font=self.font, padx=6, pady=3).pack()
        self._tip, self._tip_text = t, text

    def _tip_hide(self):
        if self._tip:
            self._tip.destroy()
            self._tip = None

    # ------------------------------------------------------------ header: move, resize, menu
    def _head_col(self, x):
        for k, x0, x1 in self._col_x():
            if x0 <= x <= x1:
                return k, x0, x1
        return None, 0, 0

    def _near_edge(self, x):
        for k, x0, x1 in self._col_x()[:-1]:
            if abs(x - x1) <= 5:
                return k, x0
        return None, 0

    def _head_hover(self, event):
        x = self.head.canvasx(event.x)
        self.head.configure(cursor="sb_h_double_arrow" if self._near_edge(x)[0] else "")

    def _head_press(self, event):
        x = self.head.canvasx(event.x)
        k, x0 = self._near_edge(x)
        if k:
            self._drag = {"mode": "resize", "key": k, "x0": x0}
            return
        k, x0, x1 = self._head_col(x)
        self._drag = {"mode": "move", "key": k, "start": x, "moving": False} if k else None

    def _head_drag(self, event):
        d = self._drag
        if not d:
            return
        x = self.head.canvasx(event.x)
        if d["mode"] == "resize":
            self.columns[d["key"]]["width"] = max(40, int((x - d["x0"]) / self.scale))
            self.draw()
        elif abs(x - d["start"]) > 6:
            d["moving"], d["x"] = True, x
            self.head.configure(cursor="fleur")
            self._draw_marker()

    def _drop_index(self, x):
        cols = self._col_x()
        for i, (k, x0, x1) in enumerate(cols):
            if x < (x0 + x1) / 2:
                return i
        return len(cols)

    def _draw_marker(self):
        d = self._drag
        self.head.delete("marker")
        cols = self._col_x()
        i = self._drop_index(d["x"])
        mx = cols[i][1] if i < len(cols) else cols[-1][2] - 2
        self.head.create_rectangle(mx - 2, 0, mx + 2, self.head_h, fill="#1f6fd1", width=0, tags="marker")

    def _head_release(self, event):
        d, self._drag = self._drag, None
        self.head.configure(cursor="")
        self.head.delete("marker")
        if not d:
            return
        if d["mode"] == "resize":
            self._layout_changed()
            return
        if not d.get("moving"):
            return
        vis = self.visible()
        i = self._drop_index(self.head.canvasx(event.x))
        key = d["key"]
        target = vis[i] if i < len(vis) else None
        if target == key:
            return
        self.order.remove(key)
        self.order.insert(self.order.index(target) if target else len(self.order), key)
        self._layout_changed()

    def _head_menu(self, event):
        m = tk.Menu(self, tearoff=False)
        self._menu_vars = {}
        for k in self.order:
            v = tk.BooleanVar(value=k not in self.hidden)
            self._menu_vars[k] = v
            m.add_checkbutton(label=self.columns[k]["title"], variable=v,
                              state="disabled" if k == self.first else "normal",
                              command=lambda k=k: self._toggle(k))
        m.add_separator()
        m.add_command(label="Reset columns", command=self._reset)
        try:
            m.tk_popup(event.x_root, event.y_root)
        finally:
            m.grab_release()

    def _toggle(self, k):
        if k == self.first:
            return
        self.hidden ^= {k}
        self._layout_changed()

    def _reset(self):
        self.order, self.hidden = list(self.default_order), set()
        for k, w in self._default_widths.items():
            self.columns[k]["width"] = w
        self._layout_changed()


def _mix(c1, c2, t):
    """Blend two #rrggbb colours: t=0 gives c1, t=1 gives c2."""
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(a, b))


BG_DEFAULTS = {"mode": "fit", "zoom": 1.0, "x": 0.5, "y": 0.5, "bar": "#000000", "fade_bars": True}


class Backdrop:
    """One picture behind the whole window. Each part of the window draws the slice that lies
    behind it, so together they look like a single picture.

    Speed: the fade and the colours are worked out once when the picture is set (not on every
    resize). While the window is being resized a small preview copy is scaled (fast); a moment
    after the resizing stops, the full-quality picture is drawn."""

    PREVIEW = 640          # px, longest side of the copy used while dragging
    MAX_SOURCE = 2560      # px, bigger pictures are scaled down once
    SETTLE_MS = 180        # how long after the last resize event the sharp version is drawn

    def __init__(self, root):
        self.root = root
        self.image, self.wash, self.opts = None, 0.8, dict(BG_DEFAULTS)
        self._cache = None
        self.listeners = []
        self._size = (0, 0)
        self.resizing = False
        self._settle_id = None
        self._last_notify = 0.0
        root.bind("<Configure>", self._root_configure, add="+")

    @property
    def enabled(self):
        return self.image is not None

    def set(self, image=None, wash=0.8, opts=None):
        self.image, self.wash = image, wash
        self.opts = dict(BG_DEFAULTS, **(opts or {}))
        self._cache = None
        self._prepare()
        self.notify()

    def _prepare(self):
        """Everything that doesn't depend on the window size, done once."""
        if self.image is None:
            return
        from PIL import Image
        src = self.image.convert("RGB")
        if max(src.size) > self.MAX_SOURCE:
            src.thumbnail((self.MAX_SOURCE, self.MAX_SOURCE), Image.LANCZOS)
        self._pic = Image.blend(src, Image.new("RGB", src.size, "#ffffff"), self.wash)  # faded once
        small = self._pic.copy()
        small.thumbnail((self.PREVIEW, self.PREVIEW), Image.BILINEAR)
        self._pic_small = small
        try:
            bar = Image.new("RGB", (1, 1), self.opts.get("bar") or "#000000").getpixel((0, 0))
        except ValueError:
            bar = (0, 0, 0)
        if self.opts.get("fade_bars", True):
            bar = tuple(round(c + (255 - c) * self.wash) for c in bar)
        self._bar = bar

    def listen(self, fn):
        self.listeners.append(fn)

    def notify(self):
        for fn in list(self.listeners):
            try:
                fn()
            except Exception:
                pass

    def _root_configure(self, event):
        if event.widget is not self.root:
            return
        size = (event.width, event.height)
        if size == self._size or not self.enabled:
            self._size = size
            return
        self._size = size
        self.resizing = True
        if self._settle_id:
            self.root.after_cancel(self._settle_id)
        self._settle_id = self.root.after(self.SETTLE_MS, self._settled)

    def _settled(self):
        self._settle_id = None
        self.resizing = False
        self.notify()  # redraw everything sharp

    def full(self):
        w, h = max(1, self.root.winfo_width()), max(1, self.root.winfo_height())
        fast = self.resizing
        key = (w, h, fast)
        if not self._cache or self._cache[0] != key:
            self._cache = (key, self._compose(w, h, fast))
        return self._cache[1]

    def _compose(self, w, h, fast):
        """The picture at its own aspect ratio (never stretched): 'fit' shows all of it with bars in the
        spare space, 'fill' covers the area and crops. Zoom and x / y position move it around."""
        from PIL import Image
        o = self.opts
        src = self._pic_small if fast else self._pic
        zoom = max(0.1, float(o.get("zoom", 1.0)))
        sc = (max if o.get("mode") == "fill" else min)(w / src.width, h / src.height) * zoom
        iw, ih = max(1, round(src.width * sc)), max(1, round(src.height * sc))
        px = round((w - iw) * min(1, max(0, float(o.get("x", 0.5)))))
        py = round((h - ih) * min(1, max(0, float(o.get("y", 0.5)))))
        # only scale the part that will be visible (big zooms would otherwise make a huge image)
        vx0, vy0 = max(0, -px), max(0, -py)
        vx1, vy1 = min(iw, w - px), min(ih, h - py)
        canvas = Image.new("RGB", (w, h), self._bar)
        if vx1 > vx0 and vy1 > vy0:
            box = (vx0 / sc, vy0 / sc, vx1 / sc, vy1 / sc)
            part = src.resize((vx1 - vx0, vy1 - vy0), Image.NEAREST if fast else Image.BILINEAR, box=box,
                              reducing_gap=None if fast else 2.0)
            canvas.paste(part, (px + vx0, py + vy0))
        return canvas

    def region(self, widget, w=None, h=None):
        """The part of the picture behind this widget (PIL image), or None without a picture."""
        if not self.enabled:
            return None
        full = self.full()
        x = widget.winfo_rootx() - self.root.winfo_rootx()
        y = widget.winfo_rooty() - self.root.winfo_rooty()
        w = w or max(1, widget.winfo_width())
        h = h or max(1, widget.winfo_height())
        box = (x, y, x + w, y + h)
        if x < 0 or y < 0 or box[2] > full.width or box[3] > full.height:
            from PIL import Image
            out = Image.new("RGB", (w, h), self._bar)
            out.paste(full.crop((max(0, x), max(0, y), min(full.width, box[2]), min(full.height, box[3]))),
                      (max(0, -x), max(0, -y)))
            return out
        return full.crop(box)

    def photo(self, widget, tint=None, strength=0.0):
        """A tkinter image of the slice behind a widget, optionally washed with a colour."""
        img = self.region(widget)
        if img is None:
            return None
        from PIL import Image, ImageTk
        if tint and strength:
            img = Image.blend(img, Image.new("RGB", img.size, tint), strength)
        return ImageTk.PhotoImage(img)
