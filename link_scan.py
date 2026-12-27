"""Rolling, server-side game link checks for one household.

The guide and phone read completed checks from SQLite. TV commands and
permission to press Select are deliberately outside this module.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
import logging
import re
import threading

from broadcast import Catalog, provider
from apple import SPORT_NAMES, TV, apple_id, sport_of, AppleUnavailable
from feeds import BIG_TEN_STREAM, big_ten_event, sport_event, parse_iso

DAYS_AHEAD = 14
HOUR = 3600
LOG = logging.getLogger("keithspn.links")
ENDED = re.compile(r"^(?:final(?! round)|finished|full time|completed?|ended|end of game|"
                   r"cancelled|canceled|postponed|abandoned|game over)\b", re.I)


def is_big_ten(event):
    return sport_of(event) == "collegeHockey" and big_ten_event(event)


def identity(event):
    # A new time, matchup, division or playback route invalidates any old URL.
    return json.dumps([event["day"], sport_of(event), event["league"], event["title"],
                       event.get("startUTC"), event.get("timeKind"), is_big_ten(event)])


def payload(event):
    # Retain only lookup inputs. Never persist a private listings URL or trust
    # an incoming preview URL. Apple still verifies every candidate.
    entry = {k: event.get(k) for k in ("id", "day", "league", "title", "startUTC",
                                      "timeKind", "categories", "broadcasts")}
    for k in ("schoolNames", "listedServices", "stageStream","status"):
        if event.get(k):
            entry[k] = event[k]
    hint = apple_id(event.get("appleHint")) or apple_id(event.get("sourceURL"))
    if hint:
        entry["appleHint"] = "https://sports.apple.com/event/" + hint
    return json.dumps(entry)


def eligible(event, now):
    if ENDED.match(event.get("status", "").strip()):
        return False
    start = parse_iso(event.get("startUTC"))
    # Allow ongoing games and long cycling stages even after the advertised start.
    return (not start or start >= now - timedelta(hours=8)
            or event.get("status", "").lower() in ("live", "in progress", "overtime"))


def interval(event, now, priority, ready):
    start = parse_iso(event.get("startUTC"))
    near = (start <= now + timedelta(hours=24) if start else
            event["day"] <= (now.date() + timedelta(days=1)).isoformat())
    if ready:
        wait = (4 if near else 18) * HOUR
    else:
        wait = ((10, 20, 60) if near else (60, 120, 360))[priority] * 60
    if start and start > now:
        # A long backoff must not skip the day before a game or kickoff.
        for threshold in (86400, 1800, 0):
            until = (start - now).total_seconds() - threshold
            if until > 0:
                wait = min(wait, max(60, until))
    return wait


def discover(event, index, catalog, settings=None):
    """The dashboard and background queue share the same decision rules."""
    preferred=None
    if settings:
        from control import channel_services
        choices=channel_services(event,settings)
        preferred=choices[0] if choices else None
    if is_big_ten(event):
        if settings and "B1G+" not in settings["providers"]:return None,"disabled"
        url=catalog.big_ten(event)
        return (url,"ready") if url else (None,"app")
    candidate=None
    if preferred in ("ESPN","B1G+","Peacock","FloBikes","NBC"):
        candidate=catalog.find(event)
        if candidate and provider(candidate)==preferred:return candidate,"ready"
    try:
        record,status=index.find(event)
    except AppleUnavailable:
        record,status=None,"unavailable"
    if record:
        return (None,"ended") if record.get("ended") else (record["url"],"ready")
    if status not in ("ambiguous","changed"):
        url=candidate or catalog.find(event)
        if url and (not settings or provider(url) in settings["providers"]):return url,"ready"
    return None,status


class LinkScan:
    def __init__(self, app, now=None):
        self.app = app
        self.store = app.store
        self.catalog = Catalog(app.zone)
        self.now = now or (lambda: datetime.now(app.zone))
        self.stop = threading.Event()
        self.claim = threading.Lock()
        self.busy = set()
        self.threads = []
        with self.store.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS link_days (
                    day TEXT PRIMARY KEY, checked REAL, problems INTEGER);
                CREATE TABLE IF NOT EXISTS link_jobs (
                    id TEXT PRIMARY KEY, day TEXT NOT NULL, sport TEXT, start TEXT,
                    favorite INTEGER, signature TEXT, event TEXT, status TEXT,
                    url TEXT, checked REAL, due REAL);
                CREATE INDEX IF NOT EXISTS link_due ON link_jobs(due);
                CREATE INDEX IF NOT EXISTS link_day ON link_jobs(day);
            """)

    def window(self):
        today = self.now().date()
        return today, today + timedelta(days=DAYS_AHEAD)

    @property
    def running(self):
        return bool(self.threads) and all(t.is_alive() for t in self.threads)

    def start(self):
        if self.app.demo or self.threads:
            return
        self.seed_saved()
        self.seed_day = self.now().date()
        for name, work, pause, idle in [
            ("listings", self.collect_one, 2, 30),
            ("links-1", self.check_one, 0.5, 4),
            ("links-2", self.check_one, 0.5, 4),
        ]:
            thread = threading.Thread(target=self._loop, name=name, daemon=True,
                                      args=(work, pause, idle))
            self.threads.append(thread)
            thread.start()

    def _loop(self, work, pause, idle):
        while not self.stop.is_set():
            try:
                wait = pause if work() else idle
            except Exception as exc:
                LOG.warning("Background check will retry (%s)", type(exc).__name__)
                wait = 30
            self.stop.wait(wait)

    def seed_saved(self):
        # Include personal entries and games already saved before this update.
        self.ingest(self.store.state()["saved"], saved=True)

    def ingest(self, rows, saved=False, full_day=None, problems=0):
        now = self.now()
        first, last = self.window()
        if full_day is not None and not first <= full_day <= last:
            return
        with self.store.connect() as db:
            for raw in rows:
                e = self.app.game_options(sport_event(raw))
                if self.app.control.live:
                    from control import is_favorite
                    settings=self.app.control.live[1]
                    if sport_of(e) not in settings["sports"]:continue
                    e["featured"]=is_favorite(e,settings)
                if not first.isoformat() <= e["day"] <= last.isoformat() or not sport_of(e):
                    continue
                if not eligible(e, now):
                    if not saved:
                        db.execute("DELETE FROM link_jobs WHERE id=?", (e["id"],))
                    continue
                signature = identity(e)
                event = payload(e)
                # Browsing or saving the same game does not restart its timer.
                # A saved snapshot must not supersede a newer feed record.
                db.execute("""
                    INSERT INTO link_jobs VALUES(?,?,?,?,?,?,?,'pending',NULL,0,0)
                    ON CONFLICT(id) DO UPDATE SET
                        day=excluded.day, sport=excluded.sport, start=excluded.start,
                        favorite=excluded.favorite, signature=excluded.signature, event=excluded.event,
                        status=CASE WHEN link_jobs.signature=excluded.signature THEN link_jobs.status ELSE 'pending' END,
                        url=CASE WHEN link_jobs.signature=excluded.signature THEN link_jobs.url END,
                        checked=CASE WHEN link_jobs.signature=excluded.signature THEN link_jobs.checked ELSE 0 END, due=0
                    WHERE ?=0 AND (link_jobs.signature<>excluded.signature
                         OR link_jobs.event<>excluded.event OR link_jobs.favorite<>excluded.favorite)
                """, (e["id"], e["day"], sport_of(e), e.get("startUTC"),
                      int(e.get("featured", False)), signature, event, int(saved)))
            if full_day is not None:
                day = full_day.isoformat()
                if not problems:
                    # Retain saved games and never prune on partial source coverage.
                    ids = {r["id"] for r in rows}
                    stale = [(key,) for (key,) in db.execute(
                        "SELECT id FROM link_jobs WHERE day=? AND id NOT IN (SELECT id FROM saved)", (day,))
                             if key not in ids]
                    db.executemany("DELETE FROM link_jobs WHERE id=?", stale)
                db.execute("INSERT OR REPLACE INTO link_days VALUES(?,?,?)",
                           (day, now.timestamp(), problems))

    def collect_one(self):
        first, last = self.window()
        now = self.now().timestamp()
        edition=self.app.control.live
        if getattr(self, "seed_day", None) != first:
            self.seed_saved()
            self.seed_day = first
        with self.store.connect() as db:
            days = {d: (stamp, issues) for d, stamp, issues in db.execute("SELECT * FROM link_days")}
            if any(not first.isoformat() <= day <= last.isoformat() for day in days):
                for table in ("link_jobs", "link_days"):
                    db.execute("DELETE FROM " + table + " WHERE day NOT BETWEEN ? AND ?",
                               (first.isoformat(), last.isoformat()))
                db.execute("DELETE FROM apple_events WHERE stamp<?", (now - 45*86400,))
        due = []
        for offset in range(DAYS_AHEAD + 1):
            day = first + timedelta(days=offset)
            stamp, issues = days.get(day.isoformat(), (0, 0))
            cadence = 1800 if not offset else HOUR if offset == 1 else 6*HOUR
            if issues:
                cadence = min(cadence, 1800)
            if not stamp or now - stamp >= cadence:
                due.append((bool(stamp), day))
        if not due:
            return False
        _, day = min(due)
        try:
            # Use the same feeds, timezone, ZIP and short-lived cache as the guide.
            data = self.app.schedule(day, sport="all", background=True)
        except Exception as exc:
            LOG.warning("Schedule check will retry (%s)", type(exc).__name__)
            self.ingest([], full_day=day, problems=1)
            return True
        # Also cover a day served from the guide's short-lived memory cache.
        problems = sum(s["state"] != "ok" for s in data["sources"])
        with self.app.control.lock:
            if edition is self.app.control.live:
                self.ingest(data["events"], full_day=day, problems=problems)
        return True

    def _take(self):
        first, last = self.window()
        now = self.now().timestamp()
        with self.claim, self.store.connect() as db:
            # Only two consumers in the single Render process. No database lock
            # is held while calling an external site.
            rows = db.execute("""
                SELECT j.id, j.event, j.checked,
                    CASE WHEN j.favorite THEN 0 WHEN s.id IS NOT NULL THEN 1 ELSE 2 END AS priority
                FROM link_jobs j LEFT JOIN saved s ON s.id=j.id
                WHERE j.due<=? AND j.day BETWEEN ? AND ?
                ORDER BY priority, j.day, j.start IS NULL, j.start, j.due, j.id LIMIT 3
            """, (now, first.isoformat(), last.isoformat()))
            for key, raw, checked, priority in rows:
                if key not in self.busy:
                    self.busy.add(key)
                    return key, raw, checked, priority
        return None

    def check_one(self):
        job = self._take()
        if not job:
            return False
        key, raw, checked, priority = job
        try:
            event = json.loads(raw)
            url = None
            try:
                edition=self.app.control.live
                url,status=discover(event,self.app.apple,self.catalog,edition[1] if edition else None)
            except (AppleUnavailable, OSError, ValueError):
                status = "unavailable"
            except Exception as exc:
                LOG.warning("Event lookup will retry (%s)", type(exc).__name__)
                status = "unavailable"
            now = self.now()
            if edition is not self.app.control.live:return True
            due = now.timestamp() + interval(event, now, priority, bool(url))
            with self.store.connect() as db:
                # If the event changed, or someone checked manually during this
                # request, never overwrite the newer result.
                if status == "ended":
                    db.execute("DELETE FROM link_jobs WHERE id=? AND event=? AND checked=?",
                               (key, raw, checked))
                    return True
                db.execute("""UPDATE link_jobs SET status=?,url=?,checked=?,due=?
                              WHERE id=? AND event=? AND checked=?""",
                           (status, url, now.timestamp(), due, key, raw, checked))
            return True
        finally:
            with self.claim:
                self.busy.discard(key)

    def verified_provider(self, event):
        """Only a checked, matching job may authorize a provider shortcut."""
        if not eligible(event,self.now()):return None
        with self.store.connect() as db:
            row=db.execute("SELECT url,checked FROM link_jobs WHERE id=? AND signature=?",
                           (event["id"],identity(event))).fetchone()
        if row and provider(row[0]) and self.now().timestamp()-row[1] < 24*HOUR:
            return row[0]
        return None

    def remember(self, event, url, status):
        # Manual checks are still authoritative and still perform live validation.
        if self.verified_provider(event) and not provider(url):return
        when = self.now()
        with self.store.connect() as db:
            db.execute("""UPDATE link_jobs SET url=?,status=?,checked=?,due=?
                          WHERE id=? AND signature=?""",
                       (url, status, when.timestamp(), when.timestamp()+interval(event, when, 0, bool(url)),
                        event["id"], identity(event)))

    def retry_unmatched(self, sport):
        # A newly imported team can unlock further games immediately.
        with self.store.connect() as db:
            db.execute("UPDATE link_jobs SET due=0 WHERE sport=? AND url IS NULL", (sport,))

    def annotate(self, events):
        pending = {e["id"]: e for e in events}
        ids = list(pending)
        with self.store.connect() as db:
            for offset in range(0, len(ids), 400):
                chunk = ids[offset:offset+400]
                rows = db.execute("""SELECT id,signature,status,url FROM link_jobs
                                     WHERE id IN (""" + ",".join("?"*len(chunk)) + ")", chunk)
                for key, signature, status, url in rows:
                    e = pending[key]
                    if identity(e) != signature or not eligible(e, self.now()):
                        continue
                    if is_big_ten(e):
                        if url and BIG_TEN_STREAM.fullmatch(url):
                            e.update(bigTenURL=url,providerURL=url,providerName="B1G+")
                        e["linkStatus"] = status
                    elif provider(url):
                        e.update(providerURL=url,providerName=provider(url),linkStatus="ready")
                    elif url and TV.fullmatch(url) and apple_id(url):
                        e.update(appleStatus="ready", appleTVURL=url)
                    elif not e.get("appleTVURL"):
                        e["appleStatus"] = status
        return events

    def report(self, first=None, last=None):
        today, end = self.window()
        window = (today.isoformat(), end.isoformat())
        result = dict(active=self.running, start=window[0], end=window[1], days=DAYS_AHEAD+1,
                      sports={k:dict(total=0,ready=0,checked=0) for k in SPORT_NAMES if k!="all"})
        live=self.app.control.live
        if live:
            from control import named_sports
            result["revision"]=live[0]
            result["sports"]={k:dict(total=0,ready=0,checked=0) for k in named_sports(live[1])}
        with self.store.connect() as db:
            result["scanned"], result["partial"], result["lastFeed"] = db.execute(
                """SELECT count(*),coalesce(sum(problems>0),0),max(checked)
                   FROM link_days WHERE day BETWEEN ? AND ?""", window).fetchone()
            if live:
                if first and last:result["links"]=[]
                p=live[1]
                for key,sport,raw,checked,url,sig in db.execute(
                    "SELECT id,sport,event,checked,url,signature FROM link_jobs WHERE day BETWEEN ? AND ?",window):
                    if sport not in result["sports"]:continue
                    entry=p["links"].get(key)
                    if entry and entry["signature"]==sig:
                        url=entry["url"]
                        checked=1
                    if url and provider(url) and provider(url) not in p["providers"]:url=None
                    count=result["sports"][sport]
                    count["total"]+=1
                    count["checked"]+=int(bool(checked))
                    count["ready"]+=int(bool(url))
                    if first and last and url:
                        e=json.loads(raw)
                        if first<=e["day"]<=last:
                            result["links"].append({k:e.get(k) for k in ("id","league","title","day","startUTC","timeKind")}
                                                   | {"sport":sport,"url":url,"provider":provider(url)})
                return result
            for sport, total, ready, checked in db.execute("""
                    SELECT sport,count(*),sum(url IS NOT NULL),sum(checked>0)
                    FROM link_jobs WHERE day BETWEEN ? AND ? GROUP BY sport""", window):
                result["sports"][sport] = dict(total=total,ready=ready,checked=checked)
            if first and last:
                result["links"] = []
                for raw, url in db.execute("""SELECT event,url FROM link_jobs
                        WHERE day BETWEEN ? AND ? AND url IS NOT NULL""",
                        (max(first, window[0]), min(last, window[1]))):
                    e = json.loads(raw)
                    result["links"].append({k:e[k] for k in ("id","league","title","day","startUTC","timeKind")}
                                           | {"sport":sport_of(e), "url":url,"provider":provider(url)})
        return result
