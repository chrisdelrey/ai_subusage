"""Hover tooltip with a mini chart, and the per-limit History window."""
from __future__ import annotations

import datetime as dt
import time
import tkinter as tk
from typing import Optional

from . import history, screen
from . import spend as spend_mod
from .core import UsageWindow, fmt_clock, fmt_delta, pace_pct
from .ui import FONT, THEME, fsize


def draw_bars(c: tk.Canvas, days: list[tuple[float, float]], x0: float, x1: float, y0: float, y1: float,
              color: str, currency: str = "USD", labels: bool = True, today_color: str = "") -> float:
    """Daily spend as bars inside (x0,y0)-(x1,y1); returns the scale maximum. Labels every few days."""
    n = len(days)
    if not n:
        return 0.0
    top = max((a for _d, a in days), default=0.0) or 1.0
    slot = (x1 - x0) / n
    gap = max(1.0, slot * 0.2)
    font = (FONT, fsize(7))
    for i, (d, a) in enumerate(days):
        bx0 = x0 + i * slot + gap / 2
        bx1 = bx0 + slot - gap
        h = (y1 - y0) * a / top
        fill = today_color if (today_color and i == n - 1) else color
        if a > 0:
            c.create_rectangle(bx0, y1 - max(1.0, h), bx1, y1, fill=fill, width=0)
        if labels and (n <= 10 or i % (7 if n > 20 else 2) == (n - 1) % (7 if n > 20 else 2)):
            c.create_text((bx0 + bx1) / 2, y1 + 10, text=dt.datetime.fromtimestamp(d).strftime("%d"),
                          fill=THEME["muted"], font=font)
    return top


def draw_series(c: tk.Canvas, samples: list[history.Sample], x0: float, x1: float, y0: float, y1: float,
                t0: float, t1: float, color: str, width: int = 2) -> None:
    """Step line of used% between times t0..t1 inside the box (x0,y0)-(x1,y1); y1 is the 0% baseline."""
    if t1 <= t0 or not samples:
        return

    def xy(t: float, u: float) -> tuple[float, float]:
        return (x0 + (x1 - x0) * (t - t0) / (t1 - t0), y1 - (y1 - y0) * max(0.0, min(100.0, u)) / 100)
    pts: list[float] = []
    before: Optional[float] = None
    for t, u, _ in samples:
        if t < t0:
            before = u
            continue
        if t > t1:
            break
        if not pts and before is not None:
            pts += xy(t0, before)
        if pts:
            pts += [xy(t, 0)[0], pts[-1]]  # hold the previous level until this sample (step line)
        pts += xy(t, u)
    if len(pts) >= 4:
        c.create_line(*pts, fill=color, width=width)
    elif len(pts) == 2:
        c.create_oval(pts[0] - 2, pts[1] - 2, pts[0] + 2, pts[1] + 2, fill=color, width=0)


def pct_text(v: float) -> str:
    """37.0 -> '37', 37.46 -> '37.5'."""
    return f"{v:.1f}".rstrip("0").rstrip(".")


def place_beside_widget(top: tk.Toplevel, widget) -> None:
    """Open a window next to the widget, on the widget's monitor."""
    wx, wy = widget.root.winfo_x(), widget.root.winfo_y()
    x, y = screen.beside(screen.work_area(top, wx, wy), wx, wy, widget.root.winfo_width(),
                         top.winfo_reqwidth(), top.winfo_reqheight())
    top.geometry(f"+{x}+{y}")


class RowTooltip:
    """Shows details for a limit on hover: usage, reset, projection, and this period's chart."""

    def __init__(self, widget):
        self.w = widget
        self.top: Optional[tk.Toplevel] = None
        self.after_id = None
        self.key = None

    def bind(self, widgets: list[tk.Misc], provider, label: str) -> None:
        k = (id(provider), label)
        for wd in widgets:
            wd.bind("<Enter>", lambda e, k=k: self._enter(e, k, provider, label), add="+")
            wd.bind("<Leave>", lambda e: self._leave(), add="+")

    def _enter(self, e, k, provider, label) -> None:
        if self.key == k and self.top is not None:
            self._cancel()
            return
        self.hide()
        self.key = k

        def open_tip():
            window = self.w.window_for(provider, label)  # latest data, not what was there at build time
            if window is not None:
                self.show(e.x_root, e.y_root, provider, window)
        self.after_id = self.w.root.after(450, open_tip)

    def _leave(self) -> None:
        self._cancel()
        self.after_id = self.w.root.after(150, self.hide)

    def _cancel(self) -> None:
        if self.after_id:
            self.w.root.after_cancel(self.after_id)
            self.after_id = None

    def hide(self) -> None:
        self._cancel()
        if self.top is not None:
            try:
                self.top.destroy()
            except tk.TclError:
                pass
        self.top, self.key = None, None

    def show(self, x: int, y: int, provider, window: UsageWindow) -> None:
        self.after_id = None
        now = time.time()
        key = history.provider_key(provider.type, provider.name)
        samples = history.series(key, window.label, now - (window.length_s or 7 * 86400) - 600) \
            if self.w.cfg.get("history", True) else []
        proj = history.project(window, samples, now)
        top = self.top = tk.Toplevel(self.w.root)
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        top.configure(bg=THEME["track"])
        box = tk.Frame(top, bg=THEME["panel"], padx=10, pady=8)
        box.pack(padx=1, pady=1)

        def line(text, color=THEME["fg"], size=8, bold=False):
            tk.Label(box, text=text, fg=color, bg=THEME["panel"], justify="left", wraplength=300,
                     font=(FONT, fsize(size), "bold" if bold else "normal")).pack(anchor="w")
        line(f"{provider.name} · {window.label}", bold=True, size=9)
        if window.is_money:
            self._money_body(box, line, provider, window, now)
            self._place(top, x, y)
            return
        # The vendor's own figures first, so they can be compared with its usage page.
        bits = []
        if window.used_pct is not None:
            bits.append(f"{pct_text(window.used_pct)}% used · {pct_text(100 - window.used_pct)}% left")
        if window.detail:
            bits.append(window.detail)
        if bits:
            line(" · ".join(bits), size=9)
        if window.resets_at:
            line(f"Resets in {fmt_delta(window.resets_at - now)} · {fmt_clock(window.resets_at, now)}", THEME["muted"])
        pace = pace_pct(window, now) if self.w.cfg.get("pace_marker", True) else None
        if pace is not None and window.used_pct is not None:
            diff = window.used_pct - pace
            how = ("right on pace" if abs(diff) < 1 else
                   f"{diff:.0f} points over pace" if diff > 0 else f"{-diff:.0f} points under pace")
            line(f"White tick = even pace: {pace:.0f}% by now. You're {how}.",
                 THEME["warn"] if diff >= 1 else THEME["muted"])
        if proj:
            src = {"recent": "last hour", "average": "since window start"}.get(proj.source, "")
            line(proj.summary(now) + (f"  ({proj.rate:.1f}%/h, {src})" if proj.rate and src else ""),
                 THEME["warn"] if proj.at_risk else THEME["ok"])
        period = history.current_period(samples, window)
        if window.resets_at and window.length_s:
            W, H = 240, 64
            c = tk.Canvas(box, width=W, height=H, bg=THEME["panel"], highlightthickness=0)
            c.pack(anchor="w", pady=(6, 0))
            t0, t1 = window.resets_at - window.length_s, window.resets_at
            c.create_rectangle(0, 0, W, H, outline=THEME["track"])
            c.create_line(0, H * 0.5, W, H * 0.5, fill=THEME["track"], dash=(2, 3))
            nx = W * (now - t0) / (t1 - t0)
            c.create_line(nx, 0, nx, H, fill=THEME["track"])
            if pace is not None:  # even pace: 0% at the window's start to 100% at its reset
                c.create_line(0, H - 2, W, 2, fill=THEME["pace"], dash=(1, 4))
            pts = period + ([(now, window.used_pct, window.resets_at)] if window.used_pct is not None else [])
            draw_series(c, pts, 0, W, 2, H - 2, t0, t1, THEME["ok"] if not (proj and proj.at_risk) else THEME["warn"])
            if proj and proj.rate > 0 and window.used_pct is not None:
                end_t = proj.hits_at or t1
                end_u = 100 if proj.hits_at else (proj.at_reset or window.used_pct)
                ex = W * (end_t - t0) / (t1 - t0)
                ny, ey = (H - 2) - (H - 4) * window.used_pct / 100, (H - 2) - (H - 4) * end_u / 100
                c.create_line(nx, ny, ex, ey, fill=THEME["muted"], dash=(3, 3))
            if not period:
                c.create_text(W / 2, H / 2, text="history builds up as the widget runs", fill=THEME["muted"],
                              font=(FONT, fsize(7)))
        if window.used_pct is not None and not window.detail:
            src = f"{provider.name} reports a percentage only, no counts."
            if provider.usage_url:
                src += f" Double-click {provider.name} to compare with its usage page."
            line(src, THEME["muted"], 7)
        self._place(top, x, y)

    def _place(self, top: tk.Toplevel, x: int, y: int) -> None:
        top.update_idletasks()
        tw, th = top.winfo_reqwidth(), top.winfo_reqheight()
        px, py = screen.near_pointer(screen.work_area(top, x, y), x, y, tw, th)  # same monitor as the pointer
        top.geometry(f"+{px}+{py}")

    def _money_body(self, box, line, provider, window: UsageWindow, now: float) -> None:
        """Spend/balance rows: the amount, the soft budget if any, the outlook, and two weeks of daily spend."""
        cur = window.currency
        bits = [spend_mod.money(window.amount or 0, cur) + (" left" if window.kind == "balance" else " this month")]
        if window.limit:
            bits.append(f"soft budget {spend_mod.money(window.limit, cur)}" if window.kind == "spend"
                        else f"of {spend_mod.money(window.limit, cur)}")
        if window.resets_at:
            bits.append(f"resets in {fmt_delta(window.resets_at - now)}")
        line(" · ".join(bits), THEME["muted"])
        samples = self.w.money_samples(provider, window, self.w._snap(provider).fetched_at)
        ol = self.w.outlook(provider, window, self.w._snap(provider).fetched_at)
        if ol:
            src = {"recent": "last 7 days", "average": "since the 1st"}.get(ol.source, "")
            line(ol.summary(cur, now) + (f"  ({src})" if src else ""), THEME["warn"] if ol.at_risk else THEME["ok"])
        days = spend_mod.daily(samples, window.kind, 14, now)
        W, H, T = 240, 76, 14   # T: band above the bars for the two labels
        c = tk.Canvas(box, width=W, height=H + 14, bg=THEME["panel"], highlightthickness=0)
        c.pack(anchor="w", pady=(6, 0))
        c.create_line(0, H, W, H, fill=THEME["track"])
        top = draw_bars(c, days, 0, W, T, H, THEME["primary"], cur, today_color=THEME["primary_hover"])
        if top and any(a > 0 for _d, a in days):
            c.create_text(W - 2, 6, text=f"peak {spend_mod.money_short(top, cur)}/day", anchor="e",
                          fill=THEME["muted"], font=(FONT, fsize(7)))
            week = sum(a for _d, a in days[-7:])
            c.create_text(2, 6, text=f"last 7 days {spend_mod.money_short(week, cur)}", anchor="w",
                          fill=THEME["muted"], font=(FONT, fsize(7)))
        else:
            c.create_text(W / 2, (H + T) / 2, text="daily spend builds up as the widget runs", fill=THEME["muted"],
                          font=(FONT, fsize(7)))
        if window.limit is None and window.kind == "spend":
            line("Tip: a monthly budget in Settings colors this row; it never limits the API.", THEME["muted"], 7)


class HistoryWindow:
    """A larger chart of one limit over the last day / week / month."""

    def __init__(self, widget, provider, label: str):
        self.w, self.provider, self.label = widget, provider, label
        self.key = history.provider_key(provider.type, provider.name)
        top = self.top = tk.Toplevel(widget.root)
        top.title(f"{provider.name} · {label}: history")
        top.configure(bg=THEME["bg"])
        top.attributes("-topmost", True)
        top.bind("<Escape>", lambda _e: top.destroy())
        outer = tk.Frame(top, bg=THEME["bg"], padx=14, pady=12)
        outer.pack(fill="both", expand=True)
        head = tk.Frame(outer, bg=THEME["bg"])
        head.pack(fill="x")
        tk.Label(head, text=f"{provider.name} · {label}", fg=THEME["fg"], bg=THEME["bg"],
                 font=(FONT, fsize(10), "bold")).pack(side="left")
        self.range_btns = {}
        for days, name in ((30, "30 days"), (7, "7 days"), (1, "24 hours")):
            b = tk.Label(head, text=name, fg=THEME["muted"], bg=THEME["bg"], font=(FONT, fsize(8)), padx=6,
                         cursor="hand2")
            b.pack(side="right")
            b.bind("<Button-1>", lambda _e, d=days: self.draw(d))
            self.range_btns[days] = b
        self.c = tk.Canvas(outer, width=560, height=220, bg=THEME["bg"], highlightthickness=0)
        self.c.pack(pady=(8, 0))
        self.note = tk.Label(outer, text="", fg=THEME["muted"], bg=THEME["bg"], font=(FONT, fsize(8)))
        self.note.pack(anchor="w")
        self.draw(7)
        top.update_idletasks()
        place_beside_widget(top, widget)

    def draw(self, days: int) -> None:
        for d, b in self.range_btns.items():
            b.configure(fg=THEME["fg"] if d == days else THEME["muted"])
        c = self.c
        c.delete("all")
        W, H, L, B = 560, 220, 34, 20
        now = time.time()
        t0 = now - days * 86400
        samples = history.series(self.key, self.label, t0 - 86400)
        for pct in (0, 50, 100):
            y = (H - B) - (H - B - 6) * pct / 100
            c.create_line(L, y, W, y, fill=THEME["track"], dash=() if pct == 0 else (2, 3))
            c.create_text(L - 6, y, text=f"{pct}%", anchor="e", fill=THEME["muted"], font=(FONT, fsize(7)))
        step = 86400 if days > 1 else 6 * 3600
        t = (int(t0 // step) + 1) * step
        while t < now:
            x = L + (W - L) * (t - t0) / (now - t0)
            c.create_line(x, H - B, x, H - B + 4, fill=THEME["muted"])
            d = dt.datetime.fromtimestamp(t)
            label = d.strftime("%a %d") if days > 1 else d.strftime("%H:%M")
            if days <= 7 or d.day % 5 == 0:
                c.create_text(x, H - B + 12, text=label, fill=THEME["muted"], font=(FONT, fsize(7)))
            t += step
        draw_series(c, samples, L, W, 6, H - B, t0, now, THEME["ok"])
        n = len([s for s in samples if s[0] >= t0])
        peak = max((s[1] for s in samples if s[0] >= t0), default=None)
        self.note.configure(text=f"{n} samples" + (f" · peak {peak:.0f}%" if peak is not None else "") +
                            ("" if n else " · history builds up while the widget runs"))


class SpendHistoryWindow:
    """Daily API spend for one provider's money row, or (provider None) all API providers together."""

    RANGES = ((90, "90 days"), (30, "30 days"), (14, "14 days"))

    def __init__(self, widget, provider, label: str):
        self.w, self.provider, self.label = widget, provider, label
        title = f"{provider.name} · {label}" if provider is not None else "All APIs"
        top = self.top = tk.Toplevel(widget.root)
        top.title(f"{title}: spend history")
        top.configure(bg=THEME["bg"])
        top.attributes("-topmost", True)
        top.bind("<Escape>", lambda _e: top.destroy())
        outer = tk.Frame(top, bg=THEME["bg"], padx=14, pady=12)
        outer.pack(fill="both", expand=True)
        head = tk.Frame(outer, bg=THEME["bg"])
        head.pack(fill="x")
        tk.Label(head, text=title, fg=THEME["fg"], bg=THEME["bg"], font=(FONT, fsize(10), "bold")).pack(side="left")
        self.range_btns = {}
        for days, name in self.RANGES:
            b = tk.Label(head, text=name, fg=THEME["muted"], bg=THEME["bg"], font=(FONT, fsize(8)), padx=6,
                         cursor="hand2")
            b.pack(side="right")
            b.bind("<Button-1>", lambda _e, d=days: self.draw(d))
            self.range_btns[days] = b
        self.c = tk.Canvas(outer, width=560, height=220, bg=THEME["bg"], highlightthickness=0)
        self.c.pack(pady=(8, 0))
        self.table = tk.Frame(outer, bg=THEME["bg"])
        self.table.pack(fill="x", pady=(6, 0))
        self.note = tk.Label(outer, text="", fg=THEME["muted"], bg=THEME["bg"], font=(FONT, fsize(8)), justify="left",
                             wraplength=560)
        self.note.pack(anchor="w")
        self.draw(30)
        top.update_idletasks()
        place_beside_widget(top, widget)

    def rows(self, since: float) -> list[tuple[str, str, str, list, Optional[float]]]:
        """(name, currency, kind, samples, live month-to-date) for what this window covers. Spend providers report
        the month's figure themselves, which beats what history can reconstruct; balance providers don't."""
        if self.provider is not None:
            win = self.w.window_for(self.provider, self.label)
            if win is None:
                return []
            key = history.provider_key(self.provider.type, self.provider.name)
            return [(self.provider.name, win.currency, win.kind, history.money_series(key, self.label, since),
                     win.amount if win.kind == "spend" else None)]
        live: dict[tuple[str, str], tuple[str, Optional[float]]] = {}
        for p in self.w.providers:
            for w in self.w._snap(p).windows:
                if w.is_money:
                    live[(history.provider_key(p.type, p.name), w.label)] = (p.name, w.amount if w.kind == "spend" else None)
        return [(live.get((key, label), (key.split(":", 1)[-1], None))[0], cur, kind, samples,
                 live.get((key, label), ("", None))[1])
                for key, label, cur, kind, samples in history.money_rows(since)]

    def draw(self, days: int) -> None:
        for d, b in self.range_btns.items():
            b.configure(fg=THEME["fg"] if d == days else THEME["muted"])
        c = self.c
        c.delete("all")
        for child in self.table.winfo_children():
            child.destroy()
        W, H, L, B = 560, 220, 48, 22
        now = time.time()
        t0 = spend_mod.day_start(now) - (days - 1) * 86400
        rows = self.rows(t0 - 2 * 86400)
        currencies = sorted({(cur or "USD").upper() for _n, cur, _k, _s, _m in rows}, key=lambda x: (x != "USD", x))
        cur = currencies[0] if currencies else "USD"
        total = [0.0] * days
        per_name: list[tuple[str, float, float]] = []  # name, this month, this range
        start_month = spend_mod.month_bounds()[0].timestamp()
        for name, rcur, kind, samples, live_month in rows:
            if (rcur or "USD").upper() != cur:
                continue
            daily = spend_mod.daily(samples, kind, days, now)
            for i, (_d, a) in enumerate(daily):
                total[i] += a
            month = live_month if live_month is not None else spend_mod.spent_since(samples, kind, start_month)
            per_name.append((name, month, sum(a for _d, a in daily)))
        series = [(t0 + i * 86400, total[i]) for i in range(days)]
        top = max(total) if total else 0.0
        for frac in (0, 0.5, 1):
            y = (H - B) - (H - B - 8) * frac
            c.create_line(L, y, W, y, fill=THEME["track"], dash=() if frac == 0 else (2, 3))
            if top:
                c.create_text(L - 6, y, text=spend_mod.money_short(top * frac, cur), anchor="e", fill=THEME["muted"],
                              font=(FONT, fsize(7)))
        draw_bars(c, series, L, W, 8, H - B, THEME["primary"], cur, today_color=THEME["primary_hover"])
        if not any(total):
            c.create_text((L + W) / 2, (H - B) / 2, text="Daily spend builds up while the widget runs "
                          "(it needs two readings on different days).", fill=THEME["muted"], font=(FONT, fsize(8)))
        per_name.sort(key=lambda r: -r[2])
        if len(per_name) > 1 or self.provider is None:
            hdr = ("Provider", "This month", f"Last {days} days", "Per day")
            for col, text in enumerate(hdr):
                tk.Label(self.table, text=text, fg=THEME["muted"], bg=THEME["bg"], font=(FONT, fsize(8)),
                         anchor="w" if col == 0 else "e", width=18 if col == 0 else 12).grid(row=0, column=col, sticky="ew")
            for r, (name, month, rng) in enumerate(per_name, start=1):
                vals = (name, spend_mod.money(month, cur), spend_mod.money(rng, cur), spend_mod.money(rng / days, cur))
                for col, text in enumerate(vals):
                    tk.Label(self.table, text=text, fg=THEME["fg"], bg=THEME["bg"], font=(FONT, fsize(8)),
                             anchor="w" if col == 0 else "e", width=18 if col == 0 else 12).grid(row=r, column=col, sticky="ew")
        month_sum = sum(m for _n, m, _r in per_name)
        rng_sum = sum(r for _n, _r0, r in per_name)
        extra = f" · other currencies not shown: {', '.join(currencies[1:])}" if len(currencies) > 1 else ""
        self.note.configure(text=f"This month {spend_mod.money(month_sum, cur)} · last {days} days "
                            f"{spend_mod.money(rng_sum, cur)} ({spend_mod.money(rng_sum / days, cur)}/day)"
                            f"{extra}\nFrom readings taken while the widget ran; vendors' own usage pages are the "
                            "authoritative figures. Budgets in SubUsage are reminders only.")
