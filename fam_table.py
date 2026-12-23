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
STRIPE_BG = "#f6f8fa"
GRID = "#e3e7ec"
HEAD_BG = "#eef1f4"
HEAD_LINE = "#c3cad2"
PAD_X, PAD_Y, MIN_ROW, ARROW_W, INDENT = 5, 4, 22, 14, 16


class Table(ttk.Frame):
    def __init__(self, parent, columns, layout=None, on_layout=None, on_select=None, colors=None):
        """columns: [(key, title, default_width, wraps)] - the first column is always shown."""
        super().__init__(parent)
        self.columns = {c[0]: {"title": c[1], "width": c[2], "wrap": c[3]} for c in columns}
        self._default_widths = {c[0]: c[2] for c in columns}
        self.default_order = [c[0] for c in columns]
        self.first = self.default_order[0]
        self.on_layout, self.on_select = on_layout, on_select
        self.colors = colors or {}
        self.font = tkfont.nametofont("TkDefaultFont")
        self.head_font = self.font.copy()
        self.head_font.configure(weight="bold")
        self.rows, self.sel, self.anchor = [], set(), None
        self.hits, self.clipped = [], []
        self.order, self.hidden = list(self.default_order), set()
        self.apply_layout(layout or {})

        self.head = tk.Canvas(self, height=26, background=HEAD_BG, highlightthickness=0, borderwidth=0)
        self.body = tk.Canvas(self, background="white", highlightthickness=0, borderwidth=0)
        self.vsb = ttk.Scrollbar(self, orient="vertical", command=self.body.yview)
        self.hsb = ttk.Scrollbar(self, orient="horizontal", command=self._xview)
        self.body.configure(yscrollcommand=self.vsb.set, xscrollcommand=self.hsb.set)
        self.head.grid(row=0, column=0, sticky="ew")
        self.body.grid(row=1, column=0, sticky="nsew")
        self.vsb.grid(row=0, column=1, rowspan=2, sticky="ns")
        self.hsb.grid(row=2, column=0, sticky="ew")
        self.rowconfigure(1, weight=1)
        self.columnconfigure(0, weight=1)

        self.body.bind("<Configure>", lambda e: self.draw())
        self.body.bind("<Button-1>", self._click)
        self.body.bind("<Motion>", self._hover)
        self.body.bind("<Leave>", lambda e: self._tip_hide())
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
            w = self.columns[k]["width"]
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
    def _fit(self, text, width):
        if self.font.measure(text) <= width:
            return text, False
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.font.measure(text[:mid] + "…") <= width:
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
        for k, x0, x1 in cols:
            title, _ = self._fit(self.columns[k]["title"], x1 - x0 - 2 * PAD_X)
            h.create_text(x0 + PAD_X, 13, anchor="w", text=title, font=self.head_font, fill="#1d2733")
            h.create_line(x1 - 1, 3, x1 - 1, 23, fill=HEAD_LINE)
        h.create_line(0, 25, total_w, 25, fill=HEAD_LINE)
        # body
        b = self.body
        b.delete("all")
        self.hits, self.clipped = [], []
        y, n = 0, 0
        for row in self.rows:
            y = self._draw_row(row, row, y, cols, total_w, 0, n)
            n += 1
            if row.get("expanded"):
                for child in row.get("children", []):
                    y = self._draw_row(child, row, y, cols, total_w, 1, n)
        b.configure(scrollregion=(0, 0, total_w, max(y, 1)))
        h.configure(scrollregion=(0, 0, total_w, 26))
        if self._drag and self._drag.get("moving"):
            self._draw_marker()

    def _draw_row(self, row, parent, y, cols, total_w, depth, n):
        b = self.body
        selected = parent["iid"] in self.sel
        bg = SEL_BG if selected else (STRIPE_BG if n % 2 else "white")
        rect = b.create_rectangle(0, y, total_w, y + MIN_ROW, fill=bg, width=0)
        fg = self.colors.get(row.get("tag") or parent.get("tag") if depth == 0 else "child", "#1d2733")
        bottom = y + MIN_ROW
        for k, x0, x1 in cols:
            text = str(row["cells"].get(k, "") or "")
            x = x0 + PAD_X
            if k == self.first:
                x += depth * INDENT
                if depth == 0 and row.get("children"):
                    b.create_text(x, y + PAD_Y + self.font.metrics("linespace") // 2, anchor="w",
                                  text="▾" if row.get("expanded") else "▸", font=self.font, fill="#5b6672")
                x += ARROW_W
            width = max(10, x1 - x - PAD_X)
            if self.columns[k]["wrap"]:
                item = b.create_text(x, y + PAD_Y, anchor="nw", text=text, width=width, font=self.font, fill=fg)
            else:
                shown, cut = self._fit(text, width)
                item = b.create_text(x, y + PAD_Y, anchor="nw", text=shown, font=self.font, fill=fg)
                if cut:
                    self.clipped.append((x0, y, x1, text, item))
            bb = b.bbox(item)
            if bb:
                bottom = max(bottom, bb[3] + PAD_Y)
        for i, (x0, cy, x1, text, item) in enumerate(self.clipped):
            if cy == y:
                self.clipped[i] = (x0, y, x1, text, bottom)
        b.coords(rect, 0, y, total_w, bottom)
        b.create_line(0, bottom, total_w, bottom, fill=GRID)
        self.hits.append((y, bottom, parent, depth))
        return bottom + 1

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
        if depth == 0 and row.get("children") and first and first[1] <= x <= first[1] + PAD_X + ARROW_W + 4:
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
            self.columns[d["key"]]["width"] = max(40, int(x - d["x0"]))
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
        self.head.create_rectangle(mx - 2, 0, mx + 2, 26, fill="#1f6fd1", width=0, tags="marker")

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
