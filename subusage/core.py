"""Shared plumbing: data model, provider base class, HTTP, config, and platform helpers.

Nothing in here imports tkinter, so providers and tests run headless.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from . import APP, __version__

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")
NO_WINDOW = 0x08000000 if IS_WIN else 0  # CREATE_NO_WINDOW for subprocesses on Windows


# --------------------------------------------------------------------------------------------------
# Locations
# --------------------------------------------------------------------------------------------------

def config_dir() -> Path:
    override = os.environ.get("SUBUSAGE_CONFIG_DIR")
    if override:
        return Path(override)
    if IS_WIN:
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "SubUsageWidget"
    if IS_MAC:
        return Path.home() / "Library" / "Application Support" / "SubUsage"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "subusage"


def app_data_dirs() -> list[Path]:
    """Where desktop apps keep per-user data (VS Code-style apps, JetBrains...)."""
    if IS_WIN:
        return [Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")]
    if IS_MAC:
        return [Path.home() / "Library" / "Application Support"]
    return [Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")]


def config_path() -> Path:
    return config_dir() / "config.json"


def log_path() -> Path:
    return config_dir() / "widget.log"


def log(msg: str) -> None:
    try:
        p = log_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists() and p.stat().st_size > 512_000:
            p.unlink()
        with p.open("a", encoding="utf-8") as f:
            f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
    except OSError:
        pass


# --------------------------------------------------------------------------------------------------
# Data model
# --------------------------------------------------------------------------------------------------

@dataclass
class UsageWindow:
    label: str
    used_pct: Optional[float]           # 0..100
    resets_at: Optional[float] = None   # epoch seconds
    length_s: Optional[float] = None    # window length, enables the pace marker
    detail: str = ""                    # e.g. "$12.40 of $20.00"
    # Money rows (API usage). kind: "spend" = month-to-date spend, "balance" = prepaid credit left.
    # used_pct is only set when a (soft) budget/limit is configured; the amount is always shown.
    amount: Optional[float] = None
    currency: str = ""
    kind: str = ""
    limit: Optional[float] = None       # the soft budget (spend) or full balance (balance), if set

    @property
    def is_money(self) -> bool:
        return self.kind in ("spend", "balance") and self.amount is not None


@dataclass
class Snapshot:
    plan: str = ""
    windows: list[UsageWindow] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    fetched_at: Optional[float] = None
    error: str = ""


class ProviderError(Exception):
    """A user-facing problem (expired token, unexpected response...)."""


class NotConfigured(ProviderError):
    """No login/key for this provider on this machine. The widget hides these by default."""


class AuthExpired(ProviderError):
    """The saved login exists but is expired or rejected (usually: the tool hasn't been used lately).
    The provider is parked: no more network calls until its login changes."""


class HttpError(Exception):
    def __init__(self, status: int, body: str, retry_after: Optional[float] = None):
        super().__init__(f"HTTP {status}")
        self.status, self.body, self.retry_after = status, body, retry_after


# --------------------------------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------------------------------

UA = f"{APP}/{__version__}"


def http_json(url: str, headers: Optional[dict[str, str]] = None, *, method: str = "GET",
              json_body: Any = None, form: Optional[dict[str, str]] = None, timeout: float = 15,
              local_tls: bool = False) -> Any:
    """Small JSON-over-HTTPS helper on top of urllib. Raises HttpError / ProviderError."""
    raw = http_text(url, {"Accept": "application/json", **(headers or {})}, method=method, json_body=json_body,
                    form=form, timeout=timeout, local_tls=local_tls)
    try:
        return json.loads(raw) if raw.strip() else {}
    except ValueError:
        raise ProviderError("Usage endpoint returned something that isn't JSON") from None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # a cookie that's expired usually redirects to a login page
        return None


def http_text(url: str, headers: Optional[dict[str, str]] = None, *, method: str = "GET",
              json_body: Any = None, form: Optional[dict[str, str]] = None, timeout: float = 15,
              local_tls: bool = False, follow_redirects: bool = True) -> str:
    """Like http_json but returns the body as text (HTML pages, JSON lines).

    local_tls=True skips certificate checks, and is only honoured for 127.0.0.1 / localhost: some desktop
    apps (Antigravity) serve their local API over HTTPS with a self-signed certificate."""
    data = None
    hdrs = {"User-Agent": UA, "Accept": "*/*"}
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
        method = "POST" if method == "GET" else method
    elif form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        method = "POST" if method == "GET" else method
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    handlers: list[Any] = []
    if local_tls:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise ProviderError("refusing to skip certificate checks for a non-local host")
        import ssl
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
        handlers.append(urllib.request.ProxyHandler({}))  # never send local traffic through a proxy
    if not follow_redirects:
        handlers.append(_NoRedirect())
    opener = urllib.request.build_opener(*handlers) if handlers else None
    try:
        with (opener.open(req, timeout=timeout) if opener else urllib.request.urlopen(req, timeout=timeout)) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        ra = e.headers.get("Retry-After") if e.headers else None
        try:
            retry_after = float(ra) if ra else None
        except ValueError:
            retry_after = None
        body = ""
        try:
            body = e.read()[:400].decode("utf-8", "replace")
        except Exception:
            pass
        raise HttpError(e.code, body, retry_after) from None
    except urllib.error.URLError as e:
        raise ProviderError(f"Network error: {e.reason}") from None
    except (OSError, ValueError) as e:  # timeouts, resets, bad URLs
        raise ProviderError(f"Network error: {e}") from None


def parse_time(v: Any) -> Optional[float]:
    """ISO-8601 string, epoch seconds or epoch ms -> epoch seconds."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        if v <= 0:
            return None
        return v / 1000.0 if v > 1e12 else float(v)
    if isinstance(v, str) and v.strip():
        s = v.strip()
        if s.replace(".", "", 1).isdigit():
            return parse_time(float(s))
        s = s.replace("Z", "+00:00")
        if len(s) == 10:  # date only, e.g. "2026-12-01"
            s += "T00:00:00+00:00"
        # Trim fractional seconds beyond 6 digits (Python < 3.11 can't parse them).
        if "." in s:
            head, _, tail = s.partition(".")
            n = 0
            while n < len(tail) and tail[n].isdigit():
                n += 1
            frac, tz = tail[:n], tail[n:]
            s = f"{head}.{frac[:6].ljust(6, '0')}{tz}" if frac else head + tz
        try:
            d = dt.datetime.fromisoformat(s)
        except ValueError:
            return None
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return d.timestamp()
    return None


BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/143.0.0.0 Safari/537.36")


def parse_cookie_input(raw: str) -> tuple[str, dict[str, str]]:
    """Turn what a user pasted into (cookie_header, other_headers).

    Accepts a bare cookie value, "name=value; other=value", "Cookie: ...", or a whole "Copy as cURL"
    command from the browser's Network tab (any -H 'Cookie: ...', -b/--cookie, plus a few useful
    request headers such as x-csrftoken). Never logs or returns anything but the request headers."""
    import shlex
    text = (raw or "").strip()
    if not text:
        return "", {}
    if text.lower().startswith("curl ") or "\n" in text and "curl " in text.lower():
        try:
            parts = shlex.split(text.replace("\\\r\n", " ").replace("\\\n", " ").replace("^", ""), posix=True)
        except ValueError:
            parts = text.split()
        cookie, extra = "", {}
        keep = ("x-csrftoken", "x-csrf-token", "authorization", "x-cog-org-id", "x-notion-active-user-header",
                "x-notion-space-id", "notion-client-version")
        i = 0
        while i < len(parts):
            a = parts[i]
            if a in ("-H", "--header") and i + 1 < len(parts):
                name, _, value = parts[i + 1].partition(":")
                if name.strip().lower() == "cookie":
                    cookie = value.strip()
                elif name.strip().lower() in keep:
                    extra[name.strip()] = value.strip()
                i += 2
                continue
            if a in ("-b", "--cookie") and i + 1 < len(parts):
                cookie = parts[i + 1].strip()
                i += 2
                continue
            i += 1
        return cookie, extra
    if text.lower().startswith("cookie:"):
        text = text[7:].strip()
    return text, {}


def cookie_pairs(header: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in (header or "").split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name.strip():
            out[name.strip()] = value.strip()
    return out


def pick_cookies(header: str, names: tuple[str, ...] = (), prefixes: tuple[str, ...] = (),
                 bare_name: str = "") -> str:
    """Keep only the cookies a vendor needs (so unrelated cookies never leave the machine).
    A bare value (no "=") is treated as the value of bare_name."""
    h = (header or "").strip()
    if h and "=" not in h and bare_name:
        return f"{bare_name}={h}"
    pairs = cookie_pairs(h)
    if not names and not prefixes:
        return "; ".join(f"{k}={v}" for k, v in pairs.items())
    kept = [f"{k}={v}" for k, v in pairs.items()
            if k in names or any(k.startswith(p) for p in prefixes)]
    return "; ".join(kept)


def deep_find(obj: Any, pred: Callable[[dict[str, Any]], bool], depth: int = 8) -> Optional[dict[str, Any]]:
    """First dict (depth-first) for which pred(dict) is true."""
    if depth < 0:
        return None
    if isinstance(obj, dict):
        try:
            if pred(obj):
                return obj
        except Exception:
            pass
        children = obj.values()
    elif isinstance(obj, list):
        children = obj
    else:
        return None
    for c in children:
        hit = deep_find(c, pred, depth - 1)
        if hit is not None:
            return hit
    return None


def deep_get(obj: Any, *keys: str, depth: int = 8) -> Any:
    """Value of the first key (in order of keys) found anywhere in a nested structure."""
    for k in keys:
        hit = deep_find(obj, lambda d, k=k: k in d and d[k] is not None, depth)
        if hit is not None:
            return hit[k]
    return None


def pct_of(used: Optional[float], limit: Optional[float]) -> Optional[float]:
    if used is None or not limit or limit <= 0:
        return None
    return max(0.0, min(100.0, used / limit * 100))


def jwt_claims(token: str) -> dict[str, Any]:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload))
    except Exception:
        return {}


def read_json_file(p: Path, what: str) -> dict[str, Any]:
    if not p.exists():
        raise NotConfigured(f"{what} not found at {p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ProviderError(f"Couldn't read {p.name}: {e}") from None
    if not isinstance(data, dict):
        raise ProviderError(f"Unexpected format in {p.name}")
    return data


def expand(p: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(p)))


def fmt_delta(seconds: float) -> str:
    s = max(0, int(seconds))
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m:02d}m"
    return f"{m}m"


def fmt_clock(ts: float, now: Optional[float] = None) -> str:
    """A reset time the way vendors' usage pages show it: '3:40 PM' today, 'Tue 3:40 PM' this week,
    'Dec 28' later."""
    now = time.time() if now is None else now
    t, n = dt.datetime.fromtimestamp(ts), dt.datetime.fromtimestamp(now)
    clock = t.strftime("%I:%M %p").lstrip("0")
    if t.date() == n.date():
        return clock
    if 0 < (t.date() - n.date()).days < 7:
        return f"{t.strftime('%a')} {clock}"
    return f"{t.strftime('%b')} {t.day}"


def pace_pct(w: "UsageWindow", now: Optional[float] = None) -> Optional[float]:
    """Even pace: the % you'd have used by now if you spread the limit evenly over its window.
    This is where the white tick on a bar sits. None when the window's length or reset is unknown."""
    if not (w.resets_at and w.length_s):
        return None
    now = time.time() if now is None else now
    frac = 1 - (w.resets_at - now) / w.length_s
    return frac * 100 if 0 < frac < 1 else None


def title_case(s: Any) -> str:
    return str(s).replace("_", " ").replace("-", " ").strip().title() if s else ""


def fnum(v: Any) -> Optional[float]:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return None
    return None


def clamp_pct(v: Optional[float]) -> Optional[float]:
    return None if v is None else max(0.0, min(100.0, v))


PCT_USED_KEYS = ("usedPercent", "used_percent", "percentUsed", "percent_used", "usagePercent", "utilization")
PCT_LEFT_KEYS = ("percentRemaining", "remainingPercent", "remaining_percent", "percent_remaining")
LIMIT_KEYS = ("limit", "max", "maximum", "total", "quota", "entitlement", "max_requests", "request_limit")
USED_KEYS = ("used", "usage", "current", "currentValue", "requests", "consumed", "count")
LEFT_KEYS = ("remaining", "left", "available")
RESET_KEYS = ("resetsAt", "resets_at", "resetAt", "reset_at", "resetTime", "reset_time", "renewsAt",
              "renews_at", "nextRegenAt", "nextResetTime", "next_reset_at", "windowRefreshesAt", "until")


def first_num(d: dict[str, Any], keys: tuple[str, ...]) -> Optional[float]:
    for k in keys:
        v = fnum(d.get(k))
        if v is not None:
            return v
    return None


def normalize_quota(d: Any) -> Optional[tuple[float, Optional[float]]]:
    """Best-effort (used_pct, resets_at) from a loosely-shaped quota object."""
    if not isinstance(d, dict):
        return None
    pct = first_num(d, PCT_USED_KEYS)
    if pct is None:
        left = first_num(d, PCT_LEFT_KEYS)
        if left is not None:
            pct = 100 - left
    if pct is None:
        limit, used, rem = first_num(d, LIMIT_KEYS), first_num(d, USED_KEYS), first_num(d, LEFT_KEYS)
        if limit is None and used is not None and rem is not None:
            limit = used + rem
        if used is None and limit is not None and rem is not None:
            used = limit - rem
        if limit and used is not None and limit > 0:
            pct = used / limit * 100
    if pct is None:
        return None
    reset = None
    for k in RESET_KEYS:
        reset = parse_time(d.get(k))
        if reset:
            break
    return max(0.0, min(100.0, pct)), reset


def run_cmd(args: list[str], timeout: float = 10) -> Optional[str]:
    """Run a command and return stdout, or None if it isn't available / fails."""
    try:
        out = subprocess.run(args, capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout if out.returncode == 0 else None


def which(names: list[str], extra_dirs: tuple[str, ...] = ()) -> Optional[str]:
    """shutil.which, plus common install dirs that GUI-launched apps often miss on macOS/Linux."""
    import shutil
    dirs = list(extra_dirs) + ["/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / ".local/bin")]
    for n in names:
        hit = shutil.which(n)
        if hit:
            return hit
        for d in dirs:
            p = Path(d) / n
            if p.exists():
                return str(p)
    return None


# --------------------------------------------------------------------------------------------------
# Provider base class
# --------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Field:
    """A setting shown in the Settings window for a provider.

    kind: "path" (login file, with Find/Browse), "secret" (masked; accepts env:VAR), "text",
          "choice" (options = ((value, label), ...)), "command", "device_login" (button).
    """
    key: str
    label: str
    kind: str = "text"
    help: str = ""
    options: tuple[tuple[str, str], ...] = ()
    default: str = ""


# Called after every successful fetch with (provider, snapshot); the widget uses this to record history.
FETCH_HOOKS: list[Callable[["Provider", "Snapshot"], None]] = []


class Provider:
    """Subclass this to add a subscription. Implement fetch() and declare the class attributes."""

    # --- catalog metadata (shown in "Add subscription")
    type = "base"                 # unique id, also the config "type"
    default_name = "Provider"     # label in the widget
    vendor = ""                   # e.g. "Anthropic"
    plans = ""                    # e.g. "Pro, Max"
    auth = "auto"                 # "auto" (reads an existing CLI/app login), "key" (paste a key), "command"
    setup = ""                    # one or two sentences: how to make this provider work
    usage_url = ""                # opened on double-click
    accent = "#5aa9e6"            # dot color
    platforms = ("win", "mac", "linux")

    # --- polling
    min_poll = 60
    default_poll = 300

    # --- login file discovery (for auth == "auto" providers that read a file)
    path_key = "auth_path"        # config key holding a custom path
    login_dir = ""                # folder under the home dir, e.g. ".codex"
    login_file = ""               # file inside it, e.g. "auth.json"
    env_var = ""                  # env var that relocates login_dir
    login_what = "login file"

    fields: tuple[Field, ...] = ()

    # --- parking (see AuthExpired)
    parks_on_auth = True          # key-based providers set False: a bad key should stay visible
    PARK_WATCH_S = 30             # how often to look for a changed login while parked (local files)
    PARK_RETRY_S = 1800           # network retry while parked when there's nothing to watch

    def __init__(self, cfg: dict[str, Any]):
        self.cfg = cfg
        self.name = cfg.get("name") or self.default_name
        self.poll = max(self.min_poll, int(fnum(cfg.get("poll_seconds")) or self.default_poll))
        self.usage_url = cfg.get("usage_url") or type(self).usage_url
        self.snapshot = Snapshot()
        self.configured = True
        self.next_at = 0.0
        self.last_attempt = 0.0
        self.backoff = 0.0
        self.busy = False
        self.lock = threading.Lock()
        self.parked = False
        self.park_reason = ""
        self._park_sig: Any = None
        self._next_watch = 0.0
        self._retry_at = 0.0

    # ----- settings access
    def setting(self, key: str, default: str = "") -> str:
        """Config value for key; "env:NAME" values are read from the environment."""
        v = self.cfg.get(key)
        if v is None or v == "":
            for f in self.fields:
                if f.key == key and f.default:
                    v = f.default
                    break
        if v is None:
            return default
        v = str(v).strip()
        if v.startswith("env:"):
            return os.environ.get(v[4:].strip(), "").strip()
        return v or default

    def require_key(self, key: str = "api_key", what: str = "API key") -> str:
        v = self.setting(key)
        if not v:
            raise NotConfigured(f"No {what} set; add it in Settings")
        return v

    @classmethod
    def default_path(cls) -> Optional[Path]:
        if not cls.login_file:
            return None
        base = os.environ.get(cls.env_var) if cls.env_var else None
        return (Path(base) if base else Path.home() / cls.login_dir) / cls.login_file

    def login_path(self) -> Optional[Path]:
        custom = self.setting(self.path_key)
        return expand(custom) if custom else self.default_path()

    # ----- the one method subclasses must implement
    def fetch(self) -> Snapshot:  # pragma: no cover - abstract
        raise NotImplementedError

    # ----- login watching (parking)
    def watch_paths(self) -> list[Path]:
        """Files whose change means the login was refreshed (the tool was used). Default: the login file."""
        try:
            p = self.login_path()
        except Exception:
            return []
        return [p] if p else []

    def watch_signature(self) -> Any:
        """Cheap, local fingerprint of the login. None = nothing to watch (fall back to slow retries)."""
        sig = []
        for p in self.watch_paths():
            try:
                st = p.stat()
                sig.append((str(p), st.st_mtime_ns, st.st_size))
            except OSError:
                sig.append((str(p), None, None))
        return tuple(sig) or None

    def _watch_interval(self) -> float:
        paths = [str(p) for p in self.watch_paths()]
        if any(x.startswith("\\\\wsl") or x.startswith("//wsl") for x in paths):
            return float(self.poll)  # don't wake WSL more often than a normal poll would
        return float(self.PARK_WATCH_S)

    def park(self, reason: str) -> None:
        now = time.time()
        self.parked, self.park_reason = True, reason
        try:
            self._park_sig = self.watch_signature()
        except Exception:
            self._park_sig = None
        self._next_watch = now + self._watch_interval()
        self._retry_at = now + self.PARK_RETRY_S
        log(f"{self.name}: parked ({reason})")

    def check_unpark(self, now: Optional[float] = None) -> bool:
        """Called by the scheduler while parked. True when it's time to try fetching again."""
        now = now or time.time()
        if now < self._next_watch:
            return False
        self._next_watch = now + self._watch_interval()
        try:
            sig = self.watch_signature()
        except Exception:
            sig = None
        changed = sig is not None and sig != self._park_sig
        if changed or (self._park_sig is None and now >= self._retry_at):
            self.parked = False
            log(f"{self.name}: login changed, un-parking" if changed else f"{self.name}: retrying parked login")
            return True
        return False

    def http_error_message(self, e: HttpError) -> str:
        if e.status in (401, 403):
            return "Login expired or rejected; sign in again with the vendor's app or CLI"
        return f"HTTP {e.status} from usage endpoint"

    # ----- scheduler entry point (don't override)
    def run_fetch(self) -> None:
        self.last_attempt = time.time()
        try:
            snap = self.fetch()
            snap.fetched_at = time.time()
            with self.lock:
                self.snapshot, self.configured, self.backoff = snap, True, 0.0
            self.parked, self.park_reason = False, ""
            self.next_at = time.time() + self.poll
            for hook in list(FETCH_HOOKS):
                try:
                    hook(self, snap)
                except Exception as e:  # a hook must never break fetching
                    log(f"fetch hook failed: {e}")
        except AuthExpired as e:
            self._expired(str(e))
        except NotConfigured as e:
            with self.lock:
                self.configured = False
                self.snapshot = Snapshot(error=str(e))
            self.next_at = time.time() + max(self.poll, 600)
        except HttpError as e:
            if e.status in (401, 403) and self.parks_on_auth:
                log(f"{self.name}: HTTP {e.status} {e.body[:200]!r}")
                self._expired(self.http_error_message(e))
                return
            if e.status == 429:
                self.backoff = min(max(self.backoff * 2, self.poll, e.retry_after or 0), 3600)
                msg = f"Rate limited, retrying in {fmt_delta(self.backoff)}"
            else:
                self.backoff = min(max(self.backoff * 2, self.poll), 1800)
                msg = self.http_error_message(e)
            log(f"{self.name}: HTTP {e.status} {e.body[:200]!r}")
            self._keep_old(msg)
            self.next_at = time.time() + self.backoff
        except ProviderError as e:
            self._keep_old(str(e))
            self.next_at = time.time() + self.poll
        except Exception as e:  # never let one provider take down the widget
            log(f"{self.name}: {traceback.format_exc()}")
            self._keep_old(f"Error: {e}")
            self.next_at = time.time() + self.poll
        finally:
            self.busy = False

    def _expired(self, msg: str) -> None:
        if self.parks_on_auth:
            self._keep_old(msg)
            self.park(msg)
        else:
            self._keep_old(msg)
            self.next_at = time.time() + self.poll

    def _keep_old(self, msg: str) -> None:
        with self.lock:
            old = self.snapshot
            self.snapshot = Snapshot(plan=old.plan, windows=old.windows, notes=old.notes,
                                     fetched_at=old.fetched_at, error=msg)


# --------------------------------------------------------------------------------------------------
# Login discovery (Find… in Settings)
# --------------------------------------------------------------------------------------------------

def wsl_distros() -> list[str]:
    """Installed WSL distros (Windows only). `wsl -l -q` prints UTF-16."""
    if not IS_WIN:
        return []
    try:
        out = subprocess.run(["wsl.exe", "-l", "-q"], capture_output=True, timeout=15, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return []
    raw = out.stdout or b""
    text = raw.decode("utf-16-le", "ignore") if b"\x00" in raw else raw.decode("utf-8", "ignore")
    names = [ln.replace("\x00", "").strip() for ln in text.splitlines()]
    return [n for n in names if n and not n.lower().startswith("docker-desktop")]


def find_login_files(login_dir: str, login_file: str, default: Optional[Path] = None) -> list[Path]:
    """Look for a CLI login file in the home dir and, on Windows, in every WSL distro's home dirs.
    Touching a WSL path starts that distro if it isn't running."""
    found: list[Path] = []
    for cand in (default, Path.home() / login_dir / login_file):
        if cand and cand.exists() and cand not in found:
            found.append(cand)
    for distro in wsl_distros():
        for root in (Path(rf"\\wsl.localhost\{distro}"), Path(rf"\\wsl$\{distro}")):
            try:
                homes = [h for h in (root / "home").iterdir() if h.is_dir()]
            except OSError:
                continue
            homes.append(root / "root")
            for h in homes:
                try:
                    cand = h / login_dir / login_file
                    if cand.exists() and cand not in found:
                        found.append(cand)
                except OSError:
                    pass
            break  # \\wsl.localhost worked; don't double-list via \\wsl$
    return found


# --------------------------------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------------------------------

DEFAULT_PROVIDERS = ["claude", "codex", "copilot", "gemini", "cursor", "jetbrains", "nous"]

DEFAULT_CONFIG: dict[str, Any] = {
    "providers": [],          # filled from DEFAULT_PROVIDERS on first run
    "always_on_top": True,
    "view": "full",             # full | condensed | compact
    "sort": "manual",           # manual | tightest
    "history": True,            # keep local usage history (enables projections and charts)
    "projections": True,        # warn when a limit is on pace to run out before it resets
    "pace_marker": True,        # white tick on bars: where even use of the window would be by now
    "expired_display": "hide",  # parked (expired-login) subscriptions: hide | dim | show
    "tray": "both" if sys.platform in ("win32", "darwin") else "off",  # system tray: off | both | tray (icon only)
    "background": False,      # run in the background: start at login, icon only, widget starts hidden
    "check_updates": True,
    "opacity": 0.95,
    "width": 300,
    "warn_pct": 70,
    "crit_pct": 90,
    "hide_unconfigured": True,
    "x": None,
    "y": None,
}


def default_config() -> dict[str, Any]:
    from .providers import PROVIDERS
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    cfg["providers"] = [{"type": t, "enabled": True, "name": PROVIDERS[t].default_name,
                         "poll_seconds": PROVIDERS[t].default_poll} for t in DEFAULT_PROVIDERS if t in PROVIDERS]
    return cfg


def migrate_config(cfg: dict[str, Any]) -> bool:
    """Upgrade configs written by older versions. Returns True if anything changed."""
    from .providers import PROVIDERS
    changed = False
    for pc in cfg.get("providers", []):
        cls = PROVIDERS.get(pc.get("type"))
        old_names = getattr(cls, "old_names", ())
        if cls and pc.get("name") in old_names:  # a default name that was later renamed
            from . import history
            history.rename_key(history.provider_key(cls.type, pc["name"]), history.provider_key(cls.type, cls.default_name))
            pc["name"] = cls.default_name
            changed = True
    return changed


def load_config() -> dict[str, Any]:
    cfg = default_config()
    p = config_path()
    try:
        if p.exists():
            user = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(user, dict):
                cfg.update(user)
                if migrate_config(cfg):
                    save_config(cfg)
        else:
            save_config(cfg)
    except (OSError, ValueError) as e:
        log(f"config load failed: {e}")
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    p = config_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        if not IS_WIN:
            os.chmod(tmp, 0o600)  # may hold API keys
        tmp.replace(p)
    except OSError as e:
        log(f"config save failed: {e}")


def build_providers(cfg: dict[str, Any]) -> list[Provider]:
    from .providers import PROVIDERS
    out = []
    for pc in cfg.get("providers", []):
        if not pc.get("enabled", True):
            continue
        cls = PROVIDERS.get(pc.get("type"))
        if cls:
            out.append(cls(pc))
        else:
            log(f"unknown provider type {pc.get('type')!r}")
    return out


# --------------------------------------------------------------------------------------------------
# Scheduler
# --------------------------------------------------------------------------------------------------

class Scheduler(threading.Thread):
    def __init__(self, providers: list[Provider]):
        super().__init__(daemon=True)
        self.providers = providers
        self.wake = threading.Event()
        self.paused = False  # "Pause updates": no network calls until resumed

    def run(self) -> None:
        while True:
            if self.paused:
                self.wake.wait(5)
                self.wake.clear()
                continue
            now = time.time()
            for p in list(self.providers):
                if p.busy:
                    continue
                if p.parked:
                    if p.check_unpark(now):
                        p.busy = True
                        threading.Thread(target=p.run_fetch, daemon=True).start()
                    continue
                if now >= p.next_at:
                    p.busy = True
                    threading.Thread(target=p.run_fetch, daemon=True).start()
            self.wake.wait(5)
            self.wake.clear()

    def refresh_all(self) -> None:
        now = time.time()
        for p in self.providers:
            # A 60 s floor so mashing Refresh can't trip a vendor's 429 penalty box.
            p.next_at = min(p.next_at, max(now, p.last_attempt + 60))
            if p.parked:  # Refresh is an explicit "try again" for parked logins too
                p._next_watch, p._retry_at, p._park_sig = 0.0, 0.0, None
        self.wake.set()


# --------------------------------------------------------------------------------------------------
# Platform integration: start at login, open files, single instance
# --------------------------------------------------------------------------------------------------

def launch_args() -> list[str]:
    """Command that starts the widget without a console window."""
    if getattr(sys, "frozen", False):  # packaged app: the .exe is the launcher
        return [sys.executable]
    exe = Path(sys.executable)
    if IS_WIN:
        pyw = exe.with_name("pythonw.exe")
        exe = pyw if pyw.exists() else exe
    launcher = Path(__file__).resolve().parent.parent / "subusage.pyw"
    if launcher.exists():
        return [str(exe), str(launcher)]
    return [str(exe), "-m", "subusage"]


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
MAC_PLIST = Path.home() / "Library" / "LaunchAgents" / "com.subusage.widget.plist"


def linux_autostart() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart" / "subusage.desktop"


def startup_enabled() -> bool:
    if IS_WIN:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                winreg.QueryValueEx(k, APP)
                return True
        except OSError:
            return False
    if IS_MAC:
        return MAC_PLIST.exists()
    return linux_autostart().exists()


def set_startup(on: bool) -> None:
    args = launch_args()
    if IS_WIN:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, APP, 0, winreg.REG_SZ, " ".join(f'"{a}"' for a in args))
            else:
                try:
                    winreg.DeleteValue(k, APP)
                except OSError:
                    pass
        return
    if IS_MAC:
        if on:
            from xml.sax.saxutils import escape
            items = "".join(f"<string>{escape(a)}</string>" for a in args)
            MAC_PLIST.parent.mkdir(parents=True, exist_ok=True)
            MAC_PLIST.write_text(
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                '<plist version="1.0"><dict>'
                '<key>Label</key><string>com.subusage.widget</string>'
                f'<key>ProgramArguments</key><array>{items}</array>'
                '<key>RunAtLoad</key><true/>'
                '<key>ProcessType</key><string>Interactive</string>'
                '</dict></plist>\n', encoding="utf-8")
        elif MAC_PLIST.exists():
            MAC_PLIST.unlink()
        return
    path = linux_autostart()
    if on:
        import shlex
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("[Desktop Entry]\nType=Application\nName=SubUsage\n"
                        "Comment=AI subscription usage widget\n"
                        f"Exec={' '.join(shlex.quote(a) for a in args)}\n"
                        "X-GNOME-Autostart-enabled=true\nX-GNOME-Autostart-Delay=10\n", encoding="utf-8")
    elif path.exists():
        path.unlink()


def open_path(p: Path) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.touch()
    if IS_WIN:
        os.startfile(str(p))  # type: ignore[attr-defined]
    elif IS_MAC:
        subprocess.Popen(["open", str(p)])
    else:
        subprocess.Popen(["xdg-open", str(p)])


_instance_sock: Optional[socket.socket] = None
INSTANCE_PORT = 47823
# What a second launch can ask the running widget to do (python -m subusage --show, --pause, ...).
INSTANCE_COMMANDS = ("show", "hide", "toggle", "stop", "start", "refresh", "settings", "quit")
# Messages from a second launch ("show"), drained by the widget on the UI thread.
instance_messages: "queue.Queue[str]" = queue.Queue()


def start_instance_listener() -> None:
    """Accept "show" from a second launch, so starting SubUsage again brings the widget back."""
    sock = _instance_sock
    if sock is None:
        return

    def serve():
        while _instance_sock is sock:
            try:
                conn, _ = sock.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(2)
                try:
                    msg = conn.recv(32).decode("ascii", "ignore").strip()
                except OSError:
                    continue
                if msg in INSTANCE_COMMANDS:
                    instance_messages.put(msg)
    threading.Thread(target=serve, daemon=True, name="SubUsageInstance").start()


def signal_running_instance(msg: str = "show", port: int = INSTANCE_PORT) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
            s.sendall(msg.encode("ascii"))
        return True
    except OSError:
        return False


def acquire_single_instance(port: int = INSTANCE_PORT) -> bool:
    """True if no other widget is running (holds a localhost port for the process lifetime)."""
    global _instance_sock
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if IS_WIN:
        s.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR), 1)
    try:
        s.bind(("127.0.0.1", port))
        s.listen(1)
    except OSError:
        s.close()
        return False
    _instance_sock = s
    return True


def bg(fn: Callable[[], Any], done: Callable[[Any], None], after: Callable[[int, Callable], Any]) -> None:
    """Run fn off the UI thread, then call done(result_or_exception) via a Tk-style after()."""
    box: dict[str, Any] = {}

    def work():
        try:
            box["r"] = fn()
        except Exception as e:
            box["r"] = e
    t = threading.Thread(target=work, daemon=True)
    t.start()

    def poll():
        if t.is_alive():
            after(150, poll)
        else:
            done(box["r"])
    after(150, poll)
