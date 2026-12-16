"""The floating widget (tkinter)."""
from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from typing import Any, Optional

from . import APP
from .core import (FETCH_HOOKS, IS_MAC, IS_WIN, Provider, instance_messages, start_instance_listener, Scheduler, Snapshot, UsageWindow, build_providers,
                   config_path, fmt_delta, log, log_path, open_path, pace_pct, save_config, set_startup, startup_enabled)
from . import screen
from . import spend as spend_mod

THEME = {
    "bg": "#16181d", "panel": "#1d2027", "fg": "#e8e9ec", "muted": "#8b909a", "track": "#2b2f38",
    "ok": "#4fb37f", "warn": "#e2a336", "crit": "#e45858", "pace": "#c9ccd3", "err": "#e88a5a",
    "button": "#2b2f38", "button_hover": "#383d48", "primary": "#3d6fd6", "primary_hover": "#4c7ee6",
}
if IS_WIN:
    FONT, ICON_FONT = "Segoe UI", "Segoe UI Symbol"
elif IS_MAC:
    FONT, ICON_FONT = "Helvetica Neue", "Apple Symbols"
else:
    FONT, ICON_FONT = "DejaVu Sans", "DejaVu Sans"
SCALE = 1.25 if IS_MAC else 1.0  # macOS Tk renders point sizes smaller


def fsize(n: float) -> int:
    return int(round(n * SCALE))


def context_events() -> tuple[str, ...]:
    return ("<Button-2>", "<Control-Button-1>") if IS_MAC else ("<Button-3>",)


VIEWS = (("full", "Full"), ("condensed", "Condensed"), ("compact", "Compact"))
SORTS = (("manual", "As configured"), ("tightest", "Closest to limit first"))
EXPIRED = (("hide", "Hide until used again"), ("dim", "Show dimmed"), ("show", "Show the error"))
TRAY_MODES = (("off", "No tray icon"), ("both", "Tray icon + widget"), ("tray", "Tray icon only (open the widget from it)"))


def tray_mode(cfg: dict[str, Any]) -> str:
    """Background mode always means 'icon only, start hidden'."""
    return "tray" if cfg.get("background") else cfg.get("tray", "off")


def view_of(cfg: dict[str, Any]) -> str:
    v = cfg.get("view")
    if v in dict(VIEWS):
        return v
    return "compact" if cfg.get("compact") else "full"  # pre-2.1 configs


def visible_windows(p: Provider, snap: Snapshot) -> list[UsageWindow]:
    hidden = set(p.cfg.get("hidden") or [])
    return [w for w in snap.windows if w.label not in hidden]


class Widget:
    def __init__(self, providers: list[Provider], cfg: dict[str, Any], demo: bool = False):
        from .charts import RowTooltip
        self.providers, self.cfg, self.demo = providers, cfg, demo
        self.scheduler = Scheduler(providers)
        self.root = tk.Tk()
        self.root.title(APP)
        self.root.overrideredirect(True)
        self.root.configure(bg=THEME["bg"])
        self.root.attributes("-topmost", bool(cfg.get("always_on_top", True)))
        try:
            self.root.attributes("-alpha", float(cfg.get("opacity", 0.95)))
        except tk.TclError:
            pass
        self.width = int(cfg.get("width", 300))
        self.body = tk.Frame(self.root, bg=THEME["bg"], padx=12, pady=10)
        self.body.pack(fill="both", expand=True)
        self._drag = (0, 0)
        self._struct: Any = None
        self._vals: Any = None
        self._updaters: list = []
        self._settings = None
        self._proj_cache: dict[tuple, Any] = {}
        self.update_info = None
        self.update_error = ""
        self.tooltip = RowTooltip(self)
        self.visible = True
        self.paused = False
        self.tray = None
        self._tray_events: "queue.Queue[str]" = queue.Queue()
        self._tray_state: Any = None
        self._hook = self._make_fetch_hook(cfg)
        if not demo:
            FETCH_HOOKS.append(self._hook)
            threading.Thread(target=self._prune_history, daemon=True).start()
        for ev in context_events():
            self.root.bind(ev, lambda e: self._popup(e, None))
        self.render(force=True)
        self._place()
        if not demo:
            self._set_tray(tray_mode(self.cfg))
            if self.tray is not None and tray_mode(self.cfg) == "tray":
                self.hide_widget()  # icon-only / background mode starts in the tray
            start_instance_listener()
        self.scheduler.start()
        self._timers = {"tick": self.root.after(1000, self._tick), "events": self.root.after(150, self._poll_events)}
        if not demo:
            self._timers["update"] = self.root.after(15_000, self._auto_check)
            self._timers["whatsnew"] = self.root.after(1500, self._whats_new)

    # ----- visibility & tray
    def _set_tray(self, mode: str) -> None:
        from . import tray
        want = mode in ("both", "tray") and not self.demo and tray.available()
        if want and self.tray is None:
            self.tray = tray.create(self._tray_events)
            self.tray.start()
            self.tray.ready.wait(3)
            if not self.tray.ok:
                log("tray: icon unavailable; keeping the widget visible")
                self.tray.stop()
                self.tray = None
                self.show_widget()
            else:
                self._tray_state = None
                self._sync_tray_menu()
                self._update_tray()
        elif not want and self.tray is not None:
            self.tray.stop()
            self.tray = None
            self.show_widget()  # never leave the widget hidden with no way back

    def hide_widget(self) -> None:
        if self.tray is None:
            return  # without a tray icon there'd be no way to bring it back
        self.tooltip.hide()
        self.root.withdraw()
        self.visible = False
        self._sync_tray_menu()

    def show_widget(self) -> None:
        self.root.deiconify()
        self.root.attributes("-topmost", bool(self.cfg.get("always_on_top", True)))
        self.root.lift()
        self.visible = True
        self._sync_tray_menu()
        self._vals = None  # refresh numbers that changed while hidden

    def toggle_widget(self) -> None:
        self.hide_widget() if self.visible else self.show_widget()

    def _sync_tray_menu(self) -> None:
        if self.tray is not None:
            try:
                self.tray.set_menu_state(self.visible, self.paused, startup_enabled())
            except Exception as e:
                log(f"tray menu: {e!r}")

    def set_paused(self, paused: bool) -> None:
        """Stop or restart polling. The widget keeps showing the last numbers."""
        self.paused = paused
        self.scheduler.paused = paused
        if not paused:
            self.scheduler.refresh_all()
        log("updates paused" if paused else "updates resumed")
        self._sync_tray_menu()
        self._tray_state = None
        self.render(force=True)

    def toggle_paused(self) -> None:
        self.set_paused(not self.paused)

    def toggle_startup_from_tray(self) -> None:
        try:
            set_startup(not startup_enabled())
        except OSError as e:
            log(f"start at login failed: {e}")
        self._sync_tray_menu()

    def _poll_events(self) -> None:
        for q in (self._tray_events, instance_messages):
            while True:
                try:
                    ev = q.get_nowait()
                except queue.Empty:
                    break
                {"toggle": self.toggle_widget, "show": self.show_widget, "hide": self.hide_widget,
                 "refresh": self.scheduler.refresh_all, "pause": self.toggle_paused,
                 "stop": lambda: self.set_paused(True), "start": lambda: self.set_paused(False),
                 "startup": self.toggle_startup_from_tray, "settings": self.open_settings,
                 "add": lambda: self.open_settings(picker=True), "quit": self.quit}.get(ev, lambda: None)()
                if ev == "quit":
                    return
        self._timers["events"] = self.root.after(150, self._poll_events)

    def _update_tray(self) -> None:
        """Icon = tightest limit as a ring; tooltip = one line per subscription."""
        if self.tray is None:
            return
        lines, worst = [], None
        for p in self.providers:
            if not p.configured or p.parked:
                continue
            allw = visible_windows(p, self._snap(p))
            wins = [w for w in allw if w.used_pct is not None]
            if not wins:
                cash = [w for w in allw if w.is_money]
                if cash:
                    lines.append(f"{p.name}: " + " · ".join(spend_mod.money_short(w.amount or 0, w.currency) for w in cash))
                continue
            top = max(wins, key=lambda w: w.used_pct or 0)
            risk = any(((pr := self.projection(p, w, self._snap(p).fetched_at)) and pr.at_risk)
                       or ((ol := self.outlook(p, w, self._snap(p).fetched_at)) and ol.at_risk) for w in wins)
            lines.append(f"{p.name}: {top.used_pct:.0f}%{' ⚠' if risk else ''}")
            worst = top.used_pct if worst is None else max(worst, top.used_pct)
        from .tray import summary_tooltip
        if self.paused:
            lines.insert(0, "⏸ updates paused")
            worst = None
        hexcol = self._color(worst).lstrip("#") if worst is not None else "969ca8"
        rgb = tuple(int(hexcol[i:i + 2], 16) for i in (0, 2, 4))
        state = (summary_tooltip(lines), worst, rgb)
        if state != self._tray_state:
            self._tray_state = state
            self.tray.set_state(*state)

    # ----- history / projections
    @staticmethod
    def _make_fetch_hook(cfg: dict[str, Any]):
        # Runs on fetch threads, so it must not hold a reference to the widget: if a worker thread dropped
        # the last reference, Tk objects would be destroyed off the main thread (Tcl aborts on that).
        def on_fetch(p: Provider, snap: Snapshot) -> None:
            if cfg.get("history", True):
                from . import history
                history.record(history.provider_key(p.type, p.name), snap)
        return on_fetch

    @staticmethod
    def _prune_history() -> None:
        from . import history
        history.prune()

    def projection(self, p: Provider, w: UsageWindow, fetched_at: Optional[float]):
        """Cached per fetch; None when projections are off or there isn't enough data."""
        if not self.cfg.get("projections", True) or w.used_pct is None or w.is_money:
            return None  # money rows get outlook() instead: dollars per day, not percent per hour
        k = (id(p), w.label, fetched_at, int(time.time() // 60))
        if k not in self._proj_cache:
            from . import history
            samples = []
            if self.cfg.get("history", True) and not self.demo:
                samples = history.series(history.provider_key(p.type, p.name), w.label,
                                         time.time() - history.RECENT_S - 600)
            if len(self._proj_cache) > 500:
                self._proj_cache.clear()
            self._proj_cache[k] = history.project(w, samples)
        return self._proj_cache[k]

    def money_samples(self, p: Provider, w: UsageWindow, fetched_at: Optional[float]) -> list:
        """This money row's history since a week before the month started (cached per fetch and minute)."""
        k = ("money", id(p), w.label, fetched_at, int(time.time() // 60))
        if k not in self._proj_cache:
            samples: list = []
            if self.cfg.get("history", True) and not self.demo:
                from . import history
                since = spend_mod.month_bounds()[0].timestamp() - (spend_mod.RECENT_DAYS + 1) * 86400
                samples = history.money_series(history.provider_key(p.type, p.name), w.label, since)
            if len(self._proj_cache) > 500:
                self._proj_cache.clear()
            self._proj_cache[k] = samples
        return self._proj_cache[k]

    def outlook(self, p: Provider, w: UsageWindow, fetched_at: Optional[float]) -> Optional[spend_mod.Outlook]:
        """Projected month end / runs-out for a money row; None when projections are off or data is thin."""
        if not self.cfg.get("projections", True) or not w.is_money:
            return None
        k = ("outlook", id(p), w.label, fetched_at, int(time.time() // 60))
        if k not in self._proj_cache:
            self._proj_cache[k] = spend_mod.outlook(w, self.money_samples(p, w, fetched_at))
        return self._proj_cache[k]

    def api_budget(self) -> Optional[float]:
        try:
            b = float(self.cfg.get("api_budget") or 0)
        except (TypeError, ValueError):
            b = 0.0
        return b if b > 0 else None

    def money_rows(self) -> list[tuple[Provider, UsageWindow]]:
        return [(p, w) for p in self.providers if p.configured and not p.parked
                for w in visible_windows(p, self._snap(p)) if w.is_money]

    def api_totals(self) -> list[spend_mod.Total]:
        """Spend this month across API providers (per currency), for the "All APIs" row."""
        rows = []
        for p, w in self.money_rows():
            fetched = self._snap(p).fetched_at
            rows.append((p.name, w, self.money_samples(p, w, fetched), self.outlook(p, w, fetched)))
        return spend_mod.month_total(rows, self.api_budget())

    def show_api_total(self) -> bool:
        """The total row earns its place with two or more contributors, or whenever an overall budget is set."""
        if not self.cfg.get("api_total", True):
            return False
        n = len({id(p) for p, _w in self.money_rows()})
        return n >= 2 or (n >= 1 and self.api_budget() is not None)

    def pace_fraction(self, win: UsageWindow, now: float) -> float:
        """How far through its window a limit is (0..1), for the pace marker; -1 when there's no marker."""
        if not self.cfg.get("pace_marker", True):
            return -1
        p = pace_pct(win, now)
        return -1 if p is None else p / 100

    # ----- window plumbing
    def _place(self) -> None:
        self.root.update_idletasks()
        x, y = self.cfg.get("x"), self.cfg.get("y")
        sw = self.root.winfo_screenwidth()
        # A saved spot on a secondary monitor can have negative coordinates; keep it while that monitor is there.
        if x is None or y is None or not screen.on_screen(self.root, int(x), int(y)):
            x, y = sw - self.width - 24, 48
        self.root.geometry(f"+{int(x)}+{int(y)}")

    def _bind_drag(self, w, ctx=None) -> None:
        """Make w (and children) drag the window; right-click opens a menu for the row under the mouse."""
        ctx = getattr(w, "_ctx", ctx)
        if getattr(w, "_nodrag", False):
            return
        w.bind("<ButtonPress-1>", self._start_drag)
        w.bind("<B1-Motion>", self._on_drag)
        w.bind("<ButtonRelease-1>", self._end_drag)
        for ev in context_events():
            w.bind(ev, lambda e, c=ctx: self._popup(e, c))
        for c in w.winfo_children():
            self._bind_drag(c, ctx)

    def _start_drag(self, e) -> None:
        self.tooltip.hide()
        self._drag = (e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y())

    def _on_drag(self, e) -> None:
        self.root.geometry(f"+{e.x_root - self._drag[0]}+{e.y_root - self._drag[1]}")

    def _end_drag(self, _e) -> None:
        self.cfg["x"], self.cfg["y"] = self.root.winfo_x(), self.root.winfo_y()
        self._save()

    def _save(self) -> None:
        if not self.demo:
            save_config(self.cfg)

    # ----- menus
    def _popup(self, e, ctx) -> None:
        self.tooltip.hide()
        m = tk.Menu(self.root, tearoff=0)
        if ctx:
            p, label = ctx
            if p == "total":
                m.add_command(label="API spend history…", command=self.open_spend_history)
                m.add_command(label="Hide the All APIs row", command=self.hide_api_total)
                m.add_separator()
            elif p in self.providers:
                if label:
                    m.add_command(label=f"Hide “{label}”", command=lambda: self.hide_window(p, label))
                    w = self._win(p, label)
                    m.add_command(label="Spend history…" if w is not None and w.is_money else f"History of “{label}”…",
                                  command=lambda: self.open_history(p, label))
                if p.parked:
                    m.add_command(label=f"{p.name}: {p.park_reason}"[:90], state="disabled")
                    m.add_command(label="Try again now", command=self.scheduler.refresh_all)
                collapsed = bool(p.cfg.get("collapsed"))
                m.add_command(label=f"{'Expand' if collapsed else 'Collapse'} {p.name}",
                              command=lambda: self.toggle_collapse(p))
                if p.cfg.get("hidden"):
                    m.add_command(label=f"Show hidden limits ({len(p.cfg['hidden'])})",
                                  command=lambda: self.unhide_all(p))
                if p.usage_url:
                    m.add_command(label=f"Open {p.name} usage page", command=lambda: webbrowser.open(p.usage_url))
                m.add_separator()
        self._fill_menu(m)
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def _fill_menu(self, m: tk.Menu) -> None:
        if self.tray is not None:
            m.add_command(label="Hide to tray", command=self.hide_widget)
        m.add_command(label="Refresh now", command=self.scheduler.refresh_all,
                      state="disabled" if self.paused else "normal")
        m.add_command(label="Resume updates" if self.paused else "Pause updates", command=self.toggle_paused)
        m.add_command(label="Settings…", command=self.open_settings)
        m.add_command(label="Add subscription…", command=lambda: self.open_settings(picker=True))
        m.add_separator()
        self.v_view = tk.StringVar(value=view_of(self.cfg))
        views = tk.Menu(m, tearoff=0)
        for key, label in VIEWS:
            views.add_radiobutton(label=label, value=key, variable=self.v_view, command=self._set_view)
        m.add_cascade(label="View", menu=views)
        self.v_sort = tk.StringVar(value=self.cfg.get("sort", "manual"))
        sorts = tk.Menu(m, tearoff=0)
        for key, label in SORTS:
            sorts.add_radiobutton(label=label, value=key, variable=self.v_sort, command=self._set_sort)
        m.add_cascade(label="Sort", menu=sorts)
        self.v_top = tk.BooleanVar(value=bool(self.cfg.get("always_on_top", True)))
        m.add_checkbutton(label="Always on top", variable=self.v_top, command=self._toggle_top)
        op = tk.Menu(m, tearoff=0)
        for v in (1.0, 0.95, 0.85, 0.75, 0.6):
            op.add_command(label=f"{int(v * 100)}%", command=lambda v=v: self._set_opacity(v))
        m.add_cascade(label="Opacity", menu=op)
        if any(p.cfg.get("collapsed") for p in self.providers):
            m.add_command(label="Expand all", command=self.expand_all)
        self.v_startup = tk.BooleanVar(value=startup_enabled())
        m.add_checkbutton(label="Start at login", variable=self.v_startup, command=self._toggle_startup)
        m.add_separator()
        m.add_command(label="Open config file", command=lambda: open_path(config_path()))
        m.add_command(label="Open log", command=lambda: open_path(log_path()))
        m.add_command(label="About & updates…", command=lambda: self.open_settings(about=True))
        m.add_separator()
        m.add_command(label="Quit", command=self.quit)

    # ----- declutter actions
    def hide_window(self, p: Provider, label: str) -> None:
        hidden = list(p.cfg.get("hidden") or [])
        if label not in hidden:
            hidden.append(label)
        p.cfg["hidden"] = hidden
        self._save()
        self.render(force=True)

    def unhide_all(self, p: Provider) -> None:
        p.cfg.pop("hidden", None)
        self._save()
        self.render(force=True)

    def toggle_collapse(self, p: Provider) -> None:
        if p.cfg.get("collapsed"):
            p.cfg.pop("collapsed", None)
        else:
            p.cfg["collapsed"] = True
        self._save()
        self.render(force=True)

    def expand_all(self) -> None:
        for p in self.providers:
            p.cfg.pop("collapsed", None)
        self._save()
        self.render(force=True)

    def open_history(self, p: Provider, label: str) -> None:
        from .charts import HistoryWindow, SpendHistoryWindow
        w = self._win(p, label)
        if w is not None and w.is_money:
            SpendHistoryWindow(self, p, label)
        else:
            HistoryWindow(self, p, label)

    def open_spend_history(self) -> None:
        from .charts import SpendHistoryWindow
        SpendHistoryWindow(self, None, "")

    def hide_api_total(self) -> None:
        self.cfg["api_total"] = False
        self._save()
        self.render(force=True)

    # ----- simple settings toggles
    def _toggle_top(self) -> None:
        self.cfg["always_on_top"] = self.v_top.get()
        self.root.attributes("-topmost", self.cfg["always_on_top"])
        self._save()

    def _set_view(self) -> None:
        self.cfg["view"] = self.v_view.get()
        self.cfg.pop("compact", None)
        self._save()
        self.render(force=True)

    def _set_sort(self) -> None:
        self.cfg["sort"] = self.v_sort.get()
        self._save()
        self.render(force=True)

    def _set_opacity(self, v: float) -> None:
        self.cfg["opacity"] = v
        self.root.attributes("-alpha", v)
        self._save()

    def _toggle_startup(self) -> None:
        try:
            set_startup(self.v_startup.get())
        except OSError as e:
            self.v_startup.set(not self.v_startup.get())
            log(f"start at login failed: {e}")
        self._sync_tray_menu()

    def quit(self) -> None:
        for t in self._timers.values():
            try:
                self.root.after_cancel(t)
            except tk.TclError:
                pass
        if self._hook in FETCH_HOOKS:
            FETCH_HOOKS.remove(self._hook)
        if self.tray is not None:
            self.tray.stop()
            self.tray = None
        if not self.demo:
            self.cfg["x"], self.cfg["y"] = self.root.winfo_x(), self.root.winfo_y()
            save_config(self.cfg)
        self.root.destroy()

    # ----- settings
    def open_settings(self, picker: bool = False, about: bool = False) -> None:
        from .settings import SettingsDialog
        self.tooltip.hide()
        if self._settings and self._settings.alive():
            self._settings.top.lift()
            self._settings.top.focus_force()
        else:
            self._settings = SettingsDialog(self)
        if picker:
            self._settings.open_picker()
        if about:
            self._settings.show_about()

    def apply_config(self, cfg: dict[str, Any]) -> None:
        cfg["x"], cfg["y"] = self.root.winfo_x(), self.root.winfo_y()
        self.cfg.clear()
        self.cfg.update(cfg)
        self.root.attributes("-topmost", bool(self.cfg.get("always_on_top", True)))
        try:
            self.root.attributes("-alpha", float(self.cfg.get("opacity", 0.95)))
        except tk.TclError:
            pass
        self.width = int(self.cfg.get("width", 300))
        if not self.demo:
            save_config(self.cfg)
            self.providers = build_providers(self.cfg)
            self.scheduler.providers = self.providers
            self.scheduler.wake.set()
        self._proj_cache.clear()
        self._set_tray(tray_mode(self.cfg))
        self._sync_tray_menu()
        self.render(force=True)

    # ----- updates
    def _whats_new(self) -> None:
        """After an upgrade (in-app, git pull or pip), show that version's release notes once."""
        from . import __version__, update
        pending = self.cfg.pop("pending_whats_new", None)
        last = self.cfg.get("last_seen_version")
        self.cfg["last_seen_version"] = __version__
        self._save()
        since = (pending or {}).get("from") or last
        if not since or update.parse_version(__version__) <= update.parse_version(since):
            return  # first run, or no newer version: nothing to announce
        notes = ""
        local = update.local_changelog()
        if local:
            notes = update.notes_between(local, since, __version__)
        if not notes and pending:
            notes = pending.get("notes") or ""

        def show(text):
            if isinstance(text, str) and text.strip():
                from .settings import notes_dialog
                notes_dialog(self.root, f"What's new in SubUsage {__version__}", text,
                             footer=f"Updated from {since}")
        if notes:
            show(notes)
        else:  # pip installs don't ship CHANGELOG.md: fetch it for this version
            from .core import bg
            bg(lambda: update.notes_between(update.remote_changelog(f"v{__version__}") or "", since, __version__),
               show, self.root.after)

    def _auto_check(self) -> None:
        if self.cfg.get("check_updates", True):
            self.check_updates()
        self._timers["update"] = self.root.after(24 * 3600 * 1000, self._auto_check)

    def check_updates(self, on_done=None) -> None:
        from . import update

        def work():
            try:
                self.update_info, self.update_error = update.check(), ""
            except Exception as e:  # offline, rate limited...
                self.update_error = str(e)
                log(f"update check failed: {e}")
            self._struct = None  # rebuild so the footer shows/hides the update link
            if on_done:
                self.root.after(0, on_done)
        threading.Thread(target=work, daemon=True).start()

    # ----- rendering
    #
    # The layout is built once and then updated in place (text, colors, bar lengths), so the widget never
    # flashes on a refresh. It's rebuilt only when its *structure* changes (subscriptions added/removed,
    # collapsed, a limit hidden, view switched...), and then the new layout is assembled off-screen first.
    def _tick(self) -> None:
        self.render()
        self._timers["tick"] = self.root.after(1000, self._tick)

    def _snap(self, p: Provider) -> Snapshot:
        with p.lock:
            return p.snapshot

    def _win(self, p: Provider, label: str) -> Optional[UsageWindow]:
        for w in self._snap(p).windows:
            if w.label == label:
                return w
        return None

    def window_for(self, p: Provider, label: str) -> Optional[UsageWindow]:
        return self._win(p, label)

    def _tightness(self, p: Provider) -> tuple:
        snap = self._snap(p)
        wins = visible_windows(p, snap)
        risk = any(((pr := self.projection(p, w, snap.fetched_at)) is not None and pr.at_risk)
                   or ((ol := self.outlook(p, w, snap.fetched_at)) is not None and ol.at_risk) for w in wins)
        return (not risk, -max((w.used_pct or 0) for w in wins) if wins else 0)

    def _visible(self) -> list[Provider]:
        expired = self.cfg.get("expired_display", "hide")
        visible = [p for p in self.providers
                   if (p.configured or not self.cfg.get("hide_unconfigured", True))
                   and not (p.parked and expired == "hide")]
        if self.cfg.get("sort") == "tightest":
            visible.sort(key=self._tightness)
        if expired == "dim":
            visible.sort(key=lambda p: p.parked)  # stable: dimmed ones sink to the bottom
        return visible

    def _structure(self, visible: list[Provider]) -> tuple:
        view, expired = view_of(self.cfg), self.cfg.get("expired_display", "hide")
        parts: list[Any] = [view, self.width, expired, bool(self.update_info and self.update_info.available),
                            self.tray is not None, self.paused]
        if self.show_api_total():
            parts.append(("total", tuple((t.currency, t.limit, len(t.parts)) for t in self.api_totals())))
        for p in visible:
            snap = self._snap(p)
            wins = visible_windows(p, snap)
            if p.parked and expired == "dim":
                parts.append((id(p), "parked"))
                continue
            mode = "compact" if (p.cfg.get("collapsed") or view == "compact") else view
            if mode == "full":
                rows = tuple((w.label, bool(w.detail and (w.resets_at or w.is_money)), w.is_money, w.used_pct is None,
                              bool((pr := self.projection(p, w, snap.fetched_at)) and pr.at_risk)
                              or bool((ol := self.outlook(p, w, snap.fetched_at)) and ol.at_risk)) for w in wins)
            elif mode == "condensed":
                rows = tuple((w.label, w.is_money, w.used_pct is None) for w in wins)
            else:
                rows = tuple((w.label, w.is_money) for w in wins[:3] if w.used_pct is not None or w.is_money)
            parts.append((id(p), mode, bool(p.cfg.get("collapsed")), snap.plan, rows, len(snap.notes),
                          bool(snap.error)))
        return tuple(parts)

    def _values(self) -> tuple:
        return (int(time.time() // 30),) + tuple(
            (id(p), p.busy, s.fetched_at, s.error, tuple((w.label, w.used_pct, w.resets_at, w.amount) for w in s.windows))
            for p in self.providers for s in (self._snap(p),))

    def render(self, force: bool = False) -> None:
        visible = self._visible()
        struct = self._structure(visible)
        rebuilt = False
        if force or struct != self._struct:
            self._rebuild(visible)
            self._struct, rebuilt = struct, True
        vals = self._values()
        if rebuilt or vals != self._vals:
            self._vals = vals
            for update in self._updaters:
                try:
                    update()
                except tk.TclError:
                    pass
            self._update_tray()

    def _rebuild(self, visible: list[Provider]) -> None:
        self.rebuilds = getattr(self, "rebuilds", 0) + 1
        self.tooltip.hide()
        self._updaters = []
        view = view_of(self.cfg)
        old = self.body
        self.body = tk.Frame(self.root, bg=THEME["bg"], padx=12 if view == "full" else 10,
                             pady=10 if view == "full" else 7)
        if not visible:
            self._label(self.body, "No subscriptions found yet.\nClick ⚙ to add one or point the widget\n"
                        "at your Claude Code, Codex, Copilot… login.", THEME["muted"], 9).pack(anchor="w")
        expired = self.cfg.get("expired_display", "hide")
        draw = {"full": self._render_full, "condensed": self._render_condensed, "compact": self._render_compact}[view]
        if self.show_api_total():
            self._render_total(view)
            if visible:
                if view == "full":
                    tk.Frame(self.body, bg=THEME["track"], height=1).pack(fill="x", pady=(8, 8))
                else:
                    tk.Frame(self.body, bg=THEME["bg"], height=4 if view == "compact" else 7).pack(fill="x")
        for i, p in enumerate(visible):
            if i:
                if view == "full":
                    tk.Frame(self.body, bg=THEME["track"], height=1).pack(fill="x", pady=(8, 8))
                else:
                    tk.Frame(self.body, bg=THEME["bg"], height=4 if view == "compact" else 7).pack(fill="x")
            if p.parked and expired == "dim":
                self._render_parked(p)
            else:
                (self._render_compact if p.cfg.get("collapsed") else draw)(p)
        self._footer()
        self._bind_drag(self.body)
        # Swap in one go: Tk only repaints when idle, so the user never sees an empty frame.
        old.destroy()
        self.body.pack(fill="both", expand=True)

    def _footer(self) -> None:
        foot = tk.Frame(self.body, bg=THEME["bg"])
        foot.pack(fill="x", pady=(6, 0))
        info = self.update_info
        if info and info.available:
            up = tk.Label(foot, text=f"⬆ Update {info.latest}", fg=THEME["primary_hover"], bg=THEME["bg"],
                          font=(FONT, fsize(8), "bold"), cursor="hand2")
            up._nodrag = True  # type: ignore[attr-defined]
            up.pack(side="left")
            up.bind("<Button-1>", lambda _e: self.open_settings(about=True))
        if self.paused:
            pz = tk.Label(foot, text="⏸ Paused · resume", fg=THEME["warn"], bg=THEME["bg"],
                          font=(FONT, fsize(8), "bold"), cursor="hand2")
            pz._nodrag = True  # type: ignore[attr-defined]
            pz.pack(side="left", padx=(8 if info and info.available else 0, 0))
            pz.bind("<Button-1>", lambda _e: self.set_paused(False))
        buttons = [("⚙", self.open_settings), ("⟳", self.scheduler.refresh_all)]
        if self.tray is not None:
            buttons.insert(0, ("▁", self.hide_widget))  # minimize to tray
        for text, cmd in buttons:
            b = tk.Label(foot, text=text, fg=THEME["muted"], bg=THEME["bg"], font=(ICON_FONT, fsize(11)),
                         cursor="hand2")
            b._nodrag = True  # type: ignore[attr-defined]
            b.pack(side="right", padx=(8, 0))
            b.bind("<Button-1>", lambda _e, c=cmd: c())
            b.bind("<Enter>", lambda _e, b=b: b.configure(fg=THEME["fg"]))
            b.bind("<Leave>", lambda _e, b=b: b.configure(fg=THEME["muted"]))

    def _label(self, parent, text, color, size=9, bold=False, **kw):
        return tk.Label(parent, text=text, fg=color, bg=kw.pop("bg", THEME["bg"]), justify="left",
                        font=(FONT, fsize(size), "bold" if bold else "normal"), **kw)

    @staticmethod
    def _set(widget: tk.Label, **kw) -> None:
        """configure() only what changed: avoids needless redraws."""
        if any(widget.cget(k) != v for k, v in kw.items()):
            widget.configure(**kw)

    def _color(self, pct: Optional[float]) -> str:
        if pct is None:
            return THEME["muted"]
        if pct >= float(self.cfg.get("crit_pct", 90)):
            return THEME["crit"]
        if pct >= float(self.cfg.get("warn_pct", 70)):
            return THEME["warn"]
        return THEME["ok"]

    def _chevron(self, parent, p: Provider, size: int = 9) -> None:
        ch = tk.Label(parent, text="▸" if p.cfg.get("collapsed") else "▾", fg=THEME["muted"], bg=THEME["bg"],
                      font=(ICON_FONT, fsize(size)), cursor="hand2", padx=0)
        ch._nodrag = True  # type: ignore[attr-defined]
        ch.pack(side="left", padx=(0, 3))
        ch.bind("<Button-1>", lambda _e: self.toggle_collapse(p))
        for ev in context_events():
            ch.bind(ev, lambda e: self._popup(e, (p, None)))

    def _header(self, p: Provider, snap: Snapshot, size: int = 10, plan: bool = True):
        row = tk.Frame(self.body, bg=THEME["bg"])
        row._ctx = (p, None)  # type: ignore[attr-defined]
        row.pack(fill="x")
        self._chevron(row, p, size - 1)
        dot = tk.Canvas(row, width=8, height=8, bg=THEME["bg"], highlightthickness=0)
        dot.create_oval(0, 0, 8, 8, fill=p.accent, width=0)
        dot.pack(side="left", padx=(0, 6))
        self._label(row, p.name, THEME["fg"], size, True).pack(side="left")
        if plan and snap.plan:
            self._label(row, f"  {snap.plan}", THEME["muted"], size - 1).pack(side="left")
        row.bind("<Double-Button-1>", lambda _e: p.usage_url and webbrowser.open(p.usage_url))
        return row

    def _status_text(self, p: Provider, snap: Snapshot) -> str:
        if p.busy and not snap.fetched_at:
            return "loading…"
        if snap.fetched_at:
            age = time.time() - snap.fetched_at
            return "just now" if age < 60 else f"{fmt_delta(age)} ago"
        return ""

    def _notes_and_error(self, p: Provider, snap: Snapshot, wrap: int) -> None:
        for i in range(len(snap.notes)):
            lab = self._label(self.body, "", THEME["muted"], 8)
            lab.pack(anchor="w", pady=(3, 0))
            self._updaters.append(lambda lab=lab, i=i: self._set(
                lab, text=(self._snap(p).notes[i] if i < len(self._snap(p).notes) else "")))
        if snap.error:
            lab = self._label(self.body, "", THEME["err"], 8, wraplength=wrap)
            lab.pack(anchor="w", pady=(4, 0))
            self._updaters.append(lambda lab=lab: self._set(lab, text=f"⚠ {self._snap(p).error}"
                                                              if self._snap(p).error else ""))

    def _render_full(self, p: Provider) -> None:
        snap = self._snap(p)
        head = self._header(p, snap)
        status = self._label(head, "", THEME["muted"], 8)
        status.pack(side="right")
        self._updaters.append(lambda: self._set(status, text=self._status_text(p, self._snap(p))))
        bar_w = self.width - 24
        for w in visible_windows(p, snap):
            if w.is_money:
                self._money_row_full(p, w, bar_w)
                continue
            group = tk.Frame(self.body, bg=THEME["bg"])
            group._ctx = (p, w.label)  # type: ignore[attr-defined]
            group.pack(fill="x")
            line = tk.Frame(group, bg=THEME["bg"])
            line.pack(fill="x", pady=(5, 0))
            self._label(line, w.label, THEME["muted"], 9).pack(side="left")
            right = self._label(line, "", THEME["muted"], 9)
            right.pack(side="right")
            pct = self._label(line, "", THEME["ok"], 9, True)
            pct.pack(side="right")
            c = tk.Canvas(group, width=bar_w, height=6, bg=THEME["bg"], highlightthickness=0)
            c.pack(anchor="w", pady=(2, 0))
            c.create_rectangle(0, 0, bar_w, 6, fill=THEME["track"], width=0)
            fill = c.create_rectangle(0, 0, 0, 6, fill=THEME["ok"], width=0)
            pace = c.create_rectangle(0, 0, 0, 6, fill=THEME["pace"], width=0, state="hidden")
            detail = warn = None
            if w.detail and w.resets_at:
                detail = self._label(group, "", THEME["muted"], 8)
                detail.pack(anchor="w")
            proj = self.projection(p, w, snap.fetched_at)
            if proj and proj.at_risk:
                warn = self._label(group, "", THEME["warn"], 8)
                warn.pack(anchor="w")

            def update(label=w.label, right=right, pct=pct, c=c, fill=fill, pace=pace, detail=detail, warn=warn):
                win = self._win(p, label)
                if win is None:
                    return
                now = time.time()
                if win.resets_at:
                    left = win.resets_at - now
                    self._set(right, text=f"  ↻ {fmt_delta(left)}" if left > 60 else "  resetting")
                else:
                    self._set(right, text=f"  {win.detail}" if win.detail else "")
                color = self._color(win.used_pct)
                if win.used_pct is not None:
                    self._set(pct, text=f"{win.used_pct:.0f}%", fg=color)
                    c.coords(fill, 0, 0, bar_w * max(0.0, min(1.0, win.used_pct / 100)), 6)
                    c.itemconfigure(fill, fill=color)
                else:
                    self._set(pct, text="")
                    c.coords(fill, 0, 0, 0, 6)
                # Pace marker: where you'd be if you used the window evenly until it resets.
                elapsed = self.pace_fraction(win, now)
                if 0 < elapsed < 1:
                    x = int(bar_w * elapsed)
                    c.coords(pace, x - 1, 0, x + 1, 6)
                    c.itemconfigure(pace, state="normal")
                else:
                    c.itemconfigure(pace, state="hidden")
                if detail is not None:
                    self._set(detail, text=win.detail)
                if warn is not None:
                    pr = self.projection(p, win, self._snap(p).fetched_at)
                    self._set(warn, text=f"⚠ {pr.summary(now)}" if pr and pr.at_risk else "")
            self._updaters.append(update)
            self.tooltip.bind(self._all_widgets(group), p, w.label)
        self._notes_and_error(p, snap, bar_w)

    def _money_row_full(self, p: Provider, w: UsageWindow, bar_w: int) -> None:
        """A spend or balance row. With a soft budget: a colored bar and %. Without: the amount itself.
        Either way a line underneath says where it's heading (projected month end, or how long credit lasts)."""
        group = tk.Frame(self.body, bg=THEME["bg"])
        group._ctx = (p, w.label)  # type: ignore[attr-defined]
        group.pack(fill="x")
        line = tk.Frame(group, bg=THEME["bg"])
        line.pack(fill="x", pady=(5, 0))
        self._label(line, w.label, THEME["muted"], 9).pack(side="left")
        right = self._label(line, "", THEME["muted"], 9)
        right.pack(side="right")
        pct = self._label(line, "", THEME["fg"], 9, True)
        pct.pack(side="right")
        has_bar = w.used_pct is not None
        c = fill = pace = None
        if has_bar:
            c = tk.Canvas(group, width=bar_w, height=6, bg=THEME["bg"], highlightthickness=0)
            c.pack(anchor="w", pady=(2, 0))
            c.create_rectangle(0, 0, bar_w, 6, fill=THEME["track"], width=0)
            fill = c.create_rectangle(0, 0, 0, 6, fill=THEME["ok"], width=0)
            pace = c.create_rectangle(0, 0, 0, 6, fill=THEME["pace"], width=0, state="hidden")
        detail = self._label(group, "", THEME["muted"], 8, wraplength=bar_w)
        detail.pack(anchor="w")

        def update(label=w.label, right=right, pct=pct, c=c, fill=fill, pace=pace, detail=detail):
            win = self._win(p, label)
            if win is None or not win.is_money:
                return
            now = time.time()
            amount, cur = win.amount or 0.0, win.currency
            ol = self.outlook(p, win, self._snap(p).fetched_at)
            risk = bool(ol and ol.at_risk)
            if win.resets_at:
                left = win.resets_at - now
                self._set(right, text=f"  ↻ {fmt_delta(left)}" if left > 60 else "  resetting")
            else:
                self._set(right, text="")
            if win.used_pct is not None and win.limit:
                raw = amount / win.limit * 100 if win.kind == "spend" else (win.limit - amount) / win.limit * 100
                color = self._color(win.used_pct)
                self._set(pct, text=f"{max(0.0, raw):.0f}%", fg=color)
                if c is not None:
                    c.coords(fill, 0, 0, bar_w * max(0.0, min(1.0, win.used_pct / 100)), 6)
                    c.itemconfigure(fill, fill=color)
                    elapsed = self.pace_fraction(win, now)
                    if 0 < elapsed < 1:
                        x = int(bar_w * elapsed)
                        c.coords(pace, x - 1, 0, x + 1, 6)
                        c.itemconfigure(pace, state="normal")
                    else:
                        c.itemconfigure(pace, state="hidden")
                text = win.detail or (f"{spend_mod.money(amount, cur)} of {spend_mod.money(win.limit, cur)}"
                                      + (" left" if win.kind == "balance" else ""))
            else:
                self._set(pct, text=spend_mod.money(amount, cur) + (" left" if win.kind == "balance" else ""),
                          fg=THEME["warn"] if risk else THEME["fg"])
                text = ""
            if ol:
                text = (text + " · " if text else "") + ol.summary(cur, now)
            elif not text:
                text = win.detail
            self._set(detail, text=("⚠ " if risk else "") + text, fg=THEME["warn"] if risk else THEME["muted"])
        self._updaters.append(update)
        self.tooltip.bind(self._all_widgets(group), p, w.label)

    def _render_total(self, view: str) -> None:
        """The "All APIs" row: spend this month across API providers, with an optional overall soft budget."""
        bar_w = self.width - 24
        size = 10 if view != "condensed" else 9
        row = tk.Frame(self.body, bg=THEME["bg"])
        row._ctx = ("total", None)  # type: ignore[attr-defined]
        row.pack(fill="x")
        dot = tk.Canvas(row, width=8, height=8, bg=THEME["bg"], highlightthickness=0)
        dot.create_oval(0, 0, 8, 8, fill=THEME["primary"], width=0)
        dot.pack(side="left", padx=(0, 6))
        self._label(row, "All APIs", THEME["fg"], size, True).pack(side="left")
        if view != "compact":
            self._label(row, "  this month", THEME["muted"], size - 1).pack(side="left")
        row.bind("<Double-Button-1>", lambda _e: self.open_spend_history())
        head_amt = self._label(row, "", THEME["fg"], size, True)
        head_amt.pack(side="right")
        has_bar = view == "full" and self.api_budget() is not None
        c = fill = pace = pct = detail = None
        if view == "full":
            line = tk.Frame(self.body, bg=THEME["bg"])
            line._ctx = ("total", None)  # type: ignore[attr-defined]
            line.pack(fill="x", pady=(5, 0))
            self._label(line, "Spend (mo)", THEME["muted"], 9).pack(side="left")
            pct = self._label(line, "", THEME["fg"], 9, True)
            pct.pack(side="right")
            if has_bar:
                c = tk.Canvas(self.body, width=bar_w, height=6, bg=THEME["bg"], highlightthickness=0)
                c._ctx = ("total", None)  # type: ignore[attr-defined]
                c.pack(anchor="w", pady=(2, 0))
                c.create_rectangle(0, 0, bar_w, 6, fill=THEME["track"], width=0)
                fill = c.create_rectangle(0, 0, 0, 6, fill=THEME["ok"], width=0)
                pace = c.create_rectangle(0, 0, 0, 6, fill=THEME["pace"], width=0, state="hidden")
            detail = self._label(self.body, "", THEME["muted"], 8, wraplength=bar_w)
            detail._ctx = ("total", None)  # type: ignore[attr-defined]
            detail.pack(anchor="w")

        def update():
            totals = self.api_totals()
            if not totals:
                return
            t, now = totals[0], time.time()
            extra = "".join(f" + {spend_mod.money_short(x.amount, x.currency)}" for x in totals[1:])
            risk = t.over_by is not None and t.over_by > 0
            color = self._color(t.used_pct) if t.limit else (THEME["warn"] if risk else THEME["fg"])
            if view == "full":
                self._set(head_amt, text="")
                if t.limit:
                    self._set(pct, text=f"{t.amount / t.limit * 100:.0f}%", fg=color)
                    if c is not None:
                        c.coords(fill, 0, 0, bar_w * max(0.0, min(1.0, (t.used_pct or 0) / 100)), 6)
                        c.itemconfigure(fill, fill=color)
                        start, end = (b.timestamp() for b in spend_mod.month_bounds())
                        x = int(bar_w * (now - start) / (end - start))
                        c.coords(pace, x - 1, 0, x + 1, 6)
                        c.itemconfigure(pace, state="normal" if self.cfg.get("pace_marker", True) else "hidden")
                    text = f"{spend_mod.money(t.amount, t.currency)} of {spend_mod.money(t.limit, t.currency)}{extra}"
                else:
                    self._set(pct, text=spend_mod.money(t.amount, t.currency) + extra, fg=color)
                    text = ""
                if t.projected is not None:
                    text += (" · " if text else "") + f"~{spend_mod.money(t.projected, t.currency)} by month end"
                    if risk:
                        text += f" · {spend_mod.money(t.over_by, t.currency)} over budget"
                parts = " · ".join(f"{n} {spend_mod.money_short(a, t.currency)}" for n, a in t.parts[:3])
                text += (" · " if text else "") + parts if parts else ""
                self._set(detail, text=("⚠ " if risk else "") + text, fg=THEME["warn"] if risk else THEME["muted"])
            else:
                text = spend_mod.money_short(t.amount, t.currency) + extra
                if t.limit:
                    text = f"{t.amount / t.limit * 100:.0f}% · " + text
                elif t.projected is not None and view == "condensed":
                    text += f" · ~{spend_mod.money_short(t.projected, t.currency)}"
                self._set(head_amt, text=("⚠ " if risk else "") + text, fg=color)
        self._updaters.append(update)

    def _render_condensed(self, p: Provider) -> None:
        """One tight row per limit: label · mini bar · % · reset (or ⚠ time-to-limit)."""
        snap = self._snap(p)
        head = self._header(p, snap, size=9)
        if snap.error:
            err = self._label(head, "⚠", THEME["err"], 9)
            err.pack(side="right")
        font_t, bold_t = (FONT, fsize(8)), (FONT, fsize(8), "bold")
        font = tkfont.Font(root=self.root, font=font_t)   # for measuring only
        bold = tkfont.Font(root=self.root, font=bold_t)
        W = self.width - 20
        row_h = max(14, font.metrics("linespace") + 2)
        label_w = int(W * 0.36)
        pct_w = bold.measure("100%") + 6
        reset_w = font.measure("↻ 22h 59m") + 2
        x0, x1 = label_w, W - pct_w - reset_w - 6
        mid = row_h // 2
        for w in visible_windows(p, snap):
            c = tk.Canvas(self.body, width=W, height=row_h, bg=THEME["bg"], highlightthickness=0)
            c._ctx = (p, w.label)  # type: ignore[attr-defined]
            c.pack(anchor="w")
            text = w.label
            while text and font.measure(text) > label_w - 6:
                text = text[:-2] + "…" if len(text) > 2 else ""
            c.create_text(0, mid, text=text, anchor="w", fill=THEME["muted"], font=font_t)
            bare_money = w.is_money and w.used_pct is None  # no budget: the amount replaces the bar
            if not bare_money:
                c.create_rectangle(x0, mid - 2, x1, mid + 2, fill=THEME["track"], width=0)
            fill = c.create_rectangle(x0, mid - 2, x0, mid + 2, fill=THEME["ok"], width=0,
                                      state="hidden" if bare_money else "normal")
            pace = c.create_rectangle(0, 0, 0, 0, fill=THEME["pace"], width=0, state="hidden")
            pct = c.create_text(x1 + 6 + pct_w - 4, mid, text="", anchor="e", fill=THEME["ok"], font=bold_t)
            right = c.create_text(W, mid, text="", anchor="e", fill=THEME["muted"], font=font_t)

            def update(label=w.label, c=c, fill=fill, pace=pace, pct=pct, right=right):
                win = self._win(p, label)
                if win is None:
                    return
                now = time.time()
                color = self._color(win.used_pct)
                ol = self.outlook(p, win, self._snap(p).fetched_at) if win.is_money else None
                if win.is_money and win.used_pct is None:
                    c.itemconfigure(pct, text=spend_mod.money_short(win.amount or 0, win.currency),
                                    fill=THEME["warn"] if ol and ol.at_risk else THEME["fg"])
                elif win.used_pct is not None:
                    c.coords(fill, x0, mid - 2, x0 + (x1 - x0) * max(0.0, min(1.0, win.used_pct / 100)), mid + 2)
                    c.itemconfigure(fill, fill=color)
                    c.itemconfigure(pct, text=f"{win.used_pct:.0f}%", fill=color)
                else:
                    c.coords(fill, x0, mid - 2, x0, mid + 2)
                    c.itemconfigure(pct, text="")
                elapsed = self.pace_fraction(win, now)
                if win.is_money and win.used_pct is None:
                    elapsed = -1  # no bar, no pace marker
                if 0 < elapsed < 1:
                    x = x0 + int((x1 - x0) * elapsed)
                    c.coords(pace, x, mid - 3, x + 1, mid + 3)
                    c.itemconfigure(pace, state="normal")
                else:
                    c.itemconfigure(pace, state="hidden")
                pr = self.projection(p, win, self._snap(p).fetched_at)
                if pr and pr.at_risk and pr.hits_at:
                    c.itemconfigure(right, text=f"⚠ {fmt_delta(pr.hits_at - now)}", fill=THEME["warn"])
                elif ol and ol.at_risk:
                    c.itemconfigure(right, text="⚠ over" if ol.over_by else f"⚠ {fmt_delta(ol.runs_out_at - now)}",
                                    fill=THEME["warn"])
                elif ol and ol.month_end is not None and win.used_pct is None:
                    c.itemconfigure(right, text=f"~{spend_mod.money_short(ol.month_end, win.currency)}", fill=THEME["muted"])
                elif win.resets_at:
                    left = win.resets_at - now
                    c.itemconfigure(right, text=f"↻ {fmt_delta(left)}" if left > 60 else "now", fill=THEME["muted"])
                else:
                    c.itemconfigure(right, text="")
            self._updaters.append(update)
            self.tooltip.bind([c], p, w.label)
        if snap.error:
            lab = self._label(self.body, "", THEME["err"], 7, wraplength=W)
            lab.pack(anchor="w")
            self._updaters.append(lambda: self._set(lab, text=self._snap(p).error))

    def _render_compact(self, p: Provider) -> None:
        """One line: name + the first three percentages. Also used for collapsed subscriptions."""
        snap = self._snap(p)
        compact = view_of(self.cfg) == "compact"
        size = 10 if compact else 9
        row = self._header(p, snap, size=size, plan=False)
        nums = tk.Frame(row, bg=THEME["bg"])
        nums.pack(side="right")
        for w in [w for w in visible_windows(p, snap)[:3] if w.used_pct is not None or w.is_money]:
            lab = self._label(nums, "", THEME["ok"], size, True)
            lab.pack(side="left")
            lab._ctx = (p, w.label)  # type: ignore[attr-defined]

            def update(label=w.label, lab=lab):
                win = self._win(p, label)
                if win is None:
                    return
                if win.used_pct is None:
                    if win.is_money:
                        ol = self.outlook(p, win, self._snap(p).fetched_at)
                        self._set(lab, text=f" {spend_mod.money_short(win.amount or 0, win.currency)}"
                                  f"{'⚠' if ol and ol.at_risk else ''}", fg=THEME["warn"] if ol and ol.at_risk else THEME["fg"])
                    return
                pr = self.projection(p, win, self._snap(p).fetched_at)
                ol = self.outlook(p, win, self._snap(p).fetched_at)
                self._set(lab, text=f" {win.used_pct:.0f}%{'⚠' if (pr and pr.at_risk) or (ol and ol.at_risk) else ''}",
                          fg=self._color(win.used_pct))
            self._updaters.append(update)
            self.tooltip.bind([lab], p, w.label)
        if snap.error:
            self._label(nums, " ⚠", THEME["err"], size).pack(side="left")

    def _render_parked(self, p: Provider) -> None:
        """One dim line for a subscription whose login expired; it comes back when the login is used."""
        row = tk.Frame(self.body, bg=THEME["bg"])
        row._ctx = (p, None)  # type: ignore[attr-defined]
        row.pack(fill="x")
        dot = tk.Canvas(row, width=8, height=8, bg=THEME["bg"], highlightthickness=0)
        dot.create_oval(0, 0, 8, 8, outline=THEME["muted"], width=1)
        dot.pack(side="left", padx=(0, 6))
        self._label(row, p.name, THEME["muted"], 9, True).pack(side="left")
        self._label(row, "sign-in expired · returns when used", THEME["muted"], 8).pack(side="right")

    @staticmethod
    def _all_widgets(w) -> list:
        out = [w]
        for c in w.winfo_children():
            out += Widget._all_widgets(c)
        return out

    def run(self) -> None:
        self.root.mainloop()
