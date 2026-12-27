"""KeithSPN companion, a small single-household HTTPS-behind-proxy service.

Deploy with a persistent SQLite volume and TLS at the hosting provider. The Python
server listens on plain HTTP inside the private container only.
"""
from __future__ import annotations
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from datetime import date, datetime, time, timezone, timedelta
from zoneinfo import ZoneInfo
from http.cookies import SimpleCookie, CookieError
import re, secrets, hashlib, hmac, json, sqlite3, threading, time as clock, os, argparse
import control, feeds, apple
from broadcast import provider
from link_scan import LinkScan, ENDED
from apple import sport_of, AppleIndex, AppleUnavailable, SPORT_NAMES, apple_id
from feeds import big_ten_event, lookup_big_ten, fetch_day, build_event, parse_iso, norm, event_sort, CATEGORIES, SPORTS, sport_event, TOURNAMENTS, slam_name, tournament_day, published_nfl

HERE=Path(__file__).resolve().parent
STATIC=HERE/"static"
DEFAULT_APPS=["DIRECTV","ESPN","B1G+","Peacock","Netflix","HBO Max","FloBikes"]

def game_services(apps):
    return [name for name in apps if not norm(name).startswith("sling")]

# Sports channels in this household's MySports Original and MyEntertainment
# packs. These editable defaults do not establish rights to an individual game.
# https://www.directv.com/genre-packs/mysports/ and /support/article/000115551
DIRECTV_CHANNELS = ("ABC","CBS","FOX","NBC","ESPN","ESPN2","ESPNU","ESPNEWS",
    "ACC Network","SEC Network","BTN","CBS Sports Network","FS1","FS2","Golf Channel",
    "MLB Network","NBA TV","NFL Network","NHL Network","TBS","TNT","truTV","USA Network","CNBC")
ESPN_STREAMS = ("ESPN+","ESPN Unlimited","SEC Network+","ACC Network Extra","ESPN3")
HOUSEHOLD_CHANNEL_DEFAULTS = {n:["DIRECTV"] for n in DIRECTV_CHANNELS}
HOUSEHOLD_CHANNEL_DEFAULTS.update({n:["ESPN"] for n in ESPN_STREAMS})
HOUSEHOLD_CHANNEL_DEFAULTS["B1G+"]=["B1G+"]
CHANNELS = [*HOUSEHOLD_CHANNEL_DEFAULTS,"NBCSN","Netflix","Peacock","Tennis Channel",
            "FloBikes","Max","HBO Max","Regional sports network"]
CHANNEL_ALIASES = {
    "bigten+":"B1G+","bigtenplus":"B1G+","b1gplus":"B1G+","bigtennetwork":"BTN","bigten":"BTN","b1gnetwork":"BTN","cbssn":"CBS Sports Network",
    "secn":"SEC Network","accn":"ACC Network","secn+":"SEC Network+","secnetworkplus":"SEC Network+",
    "accnx":"ACC Network Extra","espnplus":"ESPN+","usanet":"USA Network","usa":"USA Network",
    "foxsports1":"FS1","foxsports2":"FS2","golf":"Golf Channel","nhln":"NHL Network",
    "nfln":"NFL Network","nhlnetworkus":"NHL Network","mlbn":"MLB Network"}
def channel_name(name):
    return CHANNEL_ALIASES.get(norm(name),name)

# Official game-specific gaps in the Dec 27 guide. Apply only to the
# matching fixture when the feed has no network. Never generate an event URL.
# https://tommiesports.com/sports/whockey/schedule/2026-27
# https://uwbadgers.com/sports/mens-ice-hockey/schedule/2026-27
HOCKEY_BROADCASTS = {
    ("espn:hockey/womens-college-hockey:401903768","2027-01-08","Wisconsin Badgers at St. Thomas-Minnesota Tommies"): "B1G+",
    ("espn:hockey/womens-college-hockey:401903769","2027-01-09","Wisconsin Badgers at St. Thomas-Minnesota Tommies"): "B1G+",
    ("espn:hockey/mens-college-hockey:401923198","2027-01-09","Michigan State Spartans at Wisconsin Badgers"): "BTN",
}

def game_options(event):
    networks = [channel_name(n) for n in event.get("broadcasts",[])]
    if not networks and "collegeHockey" in event.get("categories",[]):
        network=HOCKEY_BROADCASTS.get((event.get("id"),event.get("day"),event.get("title")))
        if network:networks.append(network)
    return dict(event,broadcasts=list(dict.fromkeys(networks)),listedServices=game_services(event.get("listedServices",[])))

def schedule_now(zone):
    return datetime.now(zone)

FINISHED=ENDED

def on_schedule(event,now,apple):
    """The saved list is a view. Keep the underlying records for guide updates."""
    today=now.date().isoformat()
    status=event.get("status","").strip().lower()
    if event["day"] < today or FINISHED.match(status):
        return False
    start=parse_iso(event.get("startUTC"))
    if not start or start>now:
        return True  # An unconfirmed start stays visible for that local day.
    if status in ("delayed","weather delay","rain delay","suspended"):return True
    records=apple.known(event)
    match=records[0] if len(records)==1 else None
    if match and match.get("ended"):return False
    # A live feed takes precedence over a projected end time in overtime.
    if status in ("live","in progress","in-progress","halftime","half time","intermission",
                  "end of period","overtime","shootout","end of quarter","playing"):
        return True
    return bool(match and match.get("begins") and match["begins"]<=now.timestamp()<match.get("ends",0))

MAX_REQUEST=100_000
SESSION_COOKIE="__Host-keithspn"
REMEMBER_SECONDS=90*86400
PUBLIC_FILES={
    "admin.html":"text/html; charset=utf-8","admin.css":"text/css; charset=utf-8",
    "admin.js":"application/javascript; charset=utf-8",
    "index.html":"text/html; charset=utf-8", "style.css":"text/css; charset=utf-8",
    "app.js":"application/javascript; charset=utf-8","tv.js":"application/javascript; charset=utf-8",
    "sw.js":"application/javascript; charset=utf-8", "manifest.webmanifest":"application/manifest+json",
    "icon.png":"image/png","icon-192.png":"image/png","icon-512.png":"image/png",
    "apple-touch-icon.png":"image/png","wordmark.webp":"image/webp"
}

class Store:
    def __init__(self,path):
        self.path=path
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS saved (id TEXT PRIMARY KEY, body TEXT NOT NULL, saved_at TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS preferences (key TEXT PRIMARY KEY, body TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS web_sessions (digest TEXT PRIMARY KEY, expires INTEGER NOT NULL, remember INTEGER NOT NULL DEFAULT 0)")
            if "remember" not in {r[1] for r in db.execute("PRAGMA table_info(web_sessions)")}:
                db.execute("ALTER TABLE web_sessions ADD COLUMN remember INTEGER NOT NULL DEFAULT 0")
                # Only remembered cookies ever lived longer than a day in v2.
                db.execute("UPDATE web_sessions SET remember=1 WHERE expires>?",(int(clock.time())+86400,))
    def connect(self):
        return sqlite3.connect(self.path,timeout=10)
    def state(self):
        with self.connect() as db:
            saved=[sport_event(json.loads(row[0])) for row in db.execute("SELECT body FROM saved")]
            setting=db.execute("SELECT body FROM preferences WHERE key='channels'").fetchone()
        channels=json.loads(setting[0]) if setting else {}
        return {"saved":sorted(saved,key=event_sort),"channelAccess":channels}
    def save(self,event):
        with self.connect() as db:
            db.execute("INSERT INTO saved VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                       (event["id"],json.dumps(event,ensure_ascii=False),datetime.now(timezone.utc).isoformat()))
    def remove(self,event_id):
        with self.connect() as db: db.execute("DELETE FROM saved WHERE id=?",(event_id,))
    def channels(self,mapping):
        with self.connect() as db:
            db.execute("INSERT INTO preferences VALUES ('channels',?) ON CONFLICT(key) DO UPDATE SET body=excluded.body",
                       (json.dumps(mapping,ensure_ascii=False),))
    def allow_select(self,enabled=None):
        with self.connect() as db:
            if enabled is not None:
                if type(enabled) is not bool:raise ValueError("Expected a switch")
                db.execute("INSERT OR REPLACE INTO preferences VALUES ('allow_directv_select',?)",
                           (json.dumps(enabled),))
            row=db.execute("SELECT body FROM preferences WHERE key='allow_directv_select'").fetchone()
            return bool(row and row[0]=="true")
    def refresh_existing(self,events):
        with self.connect() as db:
            for e in events:
                db.execute("UPDATE saved SET body=? WHERE id=?",(json.dumps(e,ensure_ascii=False),e["id"]))

def validate_event(e,zone):
    if not isinstance(e,dict): raise ValueError("Expected an event object")
    fields=("id","title","league","day","categories","broadcasts")
    if any(k not in e for k in fields): raise ValueError("Missing event field")
    def checked(k,max_len,default=""):
        value=e.get(k,default)
        if not isinstance(value,str) or len(value)>max_len: raise ValueError("Invalid "+k)
        return value.strip()
    def array(k):
        value=e.get(k,[])
        if not isinstance(value,list) or len(value)>30 or any(not isinstance(x,str) or len(x)>100 for x in value):
            raise ValueError("Invalid "+k)
        return value
    title=checked("title",240); event_id=checked("id",240); league=checked("league",120)
    if not title or not event_id: raise ValueError("Event name and ID are required")
    day=date.fromisoformat(checked("day",10))
    categories=array("categories")
    if not categories or not set(categories)<=CATEGORIES: raise ValueError("Invalid category")
    if "tennis" in categories and not slam_name(title.split(" · ")[0]):
        raise ValueError("Select a Grand Slam")
    raw=e.get("startUTC")
    start=parse_iso(raw)
    if raw and not start: raise ValueError("Invalid start timestamp")
    if start and start.astimezone(zone).date()!=day: raise ValueError("Event day and local start time differ")
    link=checked("sourceURL",1600)
    if not link.startswith("https://"):link=""
    return build_event(event_id,title,league,categories,day,start,array("broadcasts"),checked("sourceName",160,"Personal entry"),
                       link,checked("status",80,"Saved"),bool(e.get("featured",False)),array("listedServices"),
                       checked("timeKind",20,"start" if start else "unknown"))

def validate_channels(body):
    if not isinstance(body,dict) or len(body)>300:raise ValueError("Invalid channel mapping")
    result={}
    for name,apps in body.items():
        if not isinstance(name,str) or not name.strip() or len(name)>100 or not isinstance(apps,list) or len(apps)>30:
            raise ValueError("Invalid channel mapping")
        if any(not isinstance(a,str) or not a.strip() or len(a)>80 for a in apps):raise ValueError("Invalid service")
        result[name.strip()]=list(dict.fromkeys(a.strip() for a in apps))
    return result

def demo_schedule(day,zone):
    # Synthetic records for end-to-end QA. Never used as live fallback.
    def item(i,title,league,cat,hour,minute,networks,featured=False,apps=None):
        dt=datetime.combine(day,time(hour,minute),zone) if hour is not None else None
        return build_event("demo:"+day.isoformat()+":"+str(i),title,league,cat,day,dt,networks,
                           "DEMO • not a real event","","Illustration",featured,apps,"start" if dt else "unknown")
    return {"day":day.isoformat(),"timezone":zone.key,"fetchedAt":datetime.now(timezone.utc).isoformat(),
            "demo":True,"sources":[{"name":"Synthetic demo","state":"ok","count":7}],
            "events":[item(1,"International road race (demo)","Pro cycling",["cycling"],6,30,[],False),
                      item(2,"Wisconsin vs. Example State (demo)","College football",["collegeFootball","wisconsin"],10,0,["ESPN"],True),
                      item(3,"Wisconsin basketball exhibition (demo)","Men’s college basketball",["collegeBasketball","wisconsin"],15,0,["BTN"],True),
                      item(4,"Montreal Canadiens vs. Example Club (demo)","NHL",["hockey"],17,0,["ESPN+"],True,["ESPN"]),
                      item(5,"Lake State vs. Valley (demo)","Women’s college hockey",["collegeHockey"],None,0,[],False),
                      item(6,"Desert Invitational (demo)","PGA Tour",["golf"],11,30,["Golf Channel"],False),
                      item(7,"Green Bay Packers vs. Example Team (demo)","NFL",["nfl"],11,0,["Netflix"],False,["Netflix"])]}

class Companion:
    game_options=staticmethod(game_options)

    def start_scan(self):
        if not self.demo and not self.scan:
            self.scan=LinkScan(self)
            self.scan.start()

    def annotate(self,events):
        # The scanner runs independently. A guide or phone request never waits
        # for link discovery or trusts a URL stored by a client.
        rows=self.apple.annotate(events)
        if self.scan:self.scan.annotate(rows)
        return self.personalize(rows)

    def personalize(self,rows):
        edition=self.control.live
        if not edition:return rows
        now=datetime.now(self.zone)
        return [control.apply_policy(e,edition[1],now) for e in rows]

    def preview_day(self,day,prefs,sport="all"):
        if self.demo:
            data=demo_schedule(day,self.zone)
            for kind in ("tennis","golf"):data["events"].extend(self.calendar(day,kind))
        else:
            data=fetch_day(day,self.zone,self.postal,self.listing_url,self.listing_token,sport=sport,settings=prefs)
        rows=[e for e in data["events"] if sport_of(e) in prefs["sports"] and sport in ("all",sport_of(e))]
        if prefs.get("feed"):
            try:
                added=[e for e in control.hosted_schedule(prefs,self.zone) if e["day"]==day.isoformat() and sport in ("all",sport_of(e))]
                rows=feeds.merge_events(rows+added)
                data["sources"].append({"name":"Online schedule","state":"ok","count":len(added)})
            except (control.Invalid,ValueError,OSError):
                data["sources"].append({"name":"Online schedule","state":"error","count":0})
        if prefs["csv"]:
            added=[e for e in control.read_schedule(prefs,self.zone) if e["day"]==day.isoformat() and sport in ("all",sport_of(e))]
            data["sources"].append({"name":"Imported schedule","state":"ok","count":len(added)})
            rows=feeds.merge_events(rows+added)
        return dict(data,events=rows,demo=self.demo)

    def allowed_game(self,event):
        # Refresh the authoritative route before opening a provider's installed app.
        try:
            raw,url,_,_=self.control.game(event["id"])
            if control.identity(raw)!=control.identity(event):return None
            # Never let a stale automatic result authorize a launch. Admin
            # overrides have their own event identity and confirmation check.
            if provider(url) and (not self.scan or self.scan.verified_provider(raw)!=url):return None
            return self.control.plan(raw,self.control.live[1],url,datetime.now(self.zone))
        except control.Invalid:return None

    def __init__(self,db_path,token,postal="85207",zone_id="America/Phoenix",demo=False):
        self.store=Store(db_path);self.token=token;self.postal=postal
        self.zone=ZoneInfo(zone_id);self.demo=demo;self.cache={};self.lock=threading.Lock()
        self.apple=AppleIndex(self.store,self.zone)
        self.scan=None
        self.day_locks=[threading.Lock() for _ in range(64)]
        self.refresh_lock=threading.Lock()
        self.saved_refresh={}
        self.refresh_pending=False
        self.listing_url=os.environ.get("SPORTS_DECK_LISTINGS_URL","").strip() or None
        self.listing_token=os.environ.get("SPORTS_DECK_LISTINGS_TOKEN","").strip() or None
        self.control=control.Control(self,HOUSEHOLD_CHANNEL_DEFAULTS,
            lambda:{channel_name(n):game_services(v) for n,v in self.store.state()["channelAccess"].items()})

    def refresh_saved(self,events,now):
        # A phone can stay in My schedule without visiting each sport in Guide.
        # Refresh started games off the request path, once per sport per 2 minutes.
        day=now.date()
        sports={sport_of(e) for e in events if e["day"]==day.isoformat()
                and (start:=parse_iso(e.get("startUTC"))) and start<=now
                and not FINISHED.match(e.get("status","").strip())}
        with self.refresh_lock:
            if self.refresh_pending:return
            stamp=clock.monotonic()
            due=[s for s in sorted(sports) if s and stamp-self.saved_refresh.get(s,-1000)>=120]
            if not due:return
            self.refresh_pending=True
            self.saved_refresh.update(dict.fromkeys(due,stamp))
        def work():
            try:
                for sport in due:
                    try:self.schedule(day,force=True,sport=sport)
                    except Exception:print("Could not refresh saved "+sport+" listings",flush=True)
            finally:
                with self.refresh_lock:self.refresh_pending=False
        threading.Thread(target=work,daemon=True).start()

    def state(self):
        result=self.store.state()
        if not self.demo:
            now=schedule_now(self.zone)
            self.refresh_saved(result["saved"],now)
            result["savedIds"]=[e["id"] for e in result["saved"]]
            result["saved"]=[e for e in result["saved"] if on_schedule(e,now,self.apple)]
        # Filter old preferences too, without deleting existing channel choices.
        result["channelAccess"]={channel_name(n):game_services(v) for n,v in result["channelAccess"].items()}
        result["saved"]=[game_options(e) for e in result["saved"]]
        result["allowDirectvSelect"]=self.store.allow_select()
        result["sportOptions"]=[{"id":tag,"name":name} for tag,name in SPORT_NAMES.items()]
        result["appleLookupVersion"]=0 if self.demo else 1
        if not self.demo:result["saved"]=self.annotate(result["saved"])
        if self.scan:result["linkScan"]=self.scan.report()
        if self.control.live and self.demo:result["saved"]=self.personalize(result["saved"])
        configured={norm(n) for n in result["channelAccess"]}
        result["channelSuggestions"]=[n for n in CHANNELS if norm(n) not in configured]
        result["channelDefaults"]={n:apps for n,apps in HOUSEHOLD_CHANNEL_DEFAULTS.items() if norm(n) not in configured}
        result.update({"tournaments":[{"tour":t,"name":n,"start":a,"end":b} for t,n,a,b,url in TOURNAMENTS],"timezone":self.zone.key,"postalCode":self.postal,"services":DEFAULT_APPS,
                       "demo":self.demo,
                       "publishedNFL":[] if self.demo else published_nfl(self.zone)})
        if self.control.live:
            rev,p=self.control.live
            result["clientSettings"]={k:p[k] for k in control.PRESENTATION} | {"revision":rev,"providers":p["providers"]}
            result["allowDirectvSelect"]=p["select"]
            result["sportOptions"]=[{"id":"all","name":"All sports"}]+[{"id":k,"name":v} for k,v in control.named_sports(p).items()]
            result["services"]=p["providers"]
            result["channelDefaults"]={}
            result["channelAccess"]={n:[s for s in p["providers"] if s in apps] for n,apps in p["channels"].items()}
            result["channelSuggestions"]=[]
            result["publishedNFL"]=self.personalize(result["publishedNFL"]) if "nfl" in p["sports"] else []
        return result
    def session_digest(self,session):
        # A household key change invalidates old sessions. Only digests go to disk.
        return hmac.new(self.token.encode(),session.encode(),hashlib.sha256).hexdigest()
    def new_session(self,prior,remember):
        value=secrets.token_urlsafe(32)
        now=int(clock.time())
        with self.store.connect() as db:
            db.execute("DELETE FROM web_sessions WHERE expires <= ? OR digest = ?",(now,self.session_digest(prior)))
            db.execute("INSERT INTO web_sessions(digest,expires,remember) VALUES(?,?,?)",(self.session_digest(value),now+(REMEMBER_SECONDS if remember else 86400),int(remember)))
        return value
    def end_session(self,value):
        if value:
            with self.store.connect() as db:
                db.execute("DELETE FROM web_sessions WHERE digest=?",(self.session_digest(value),))
    def valid_session(self,value):
        if len(value)!=43:return False
        with self.store.connect() as db:
            return db.execute("SELECT 1 FROM web_sessions WHERE digest=? AND expires>?",
                              (self.session_digest(value),int(clock.time()))).fetchone() is not None
    def renew(self,value):
        if len(value)!=43:return False
        now=int(clock.time())
        with self.store.connect() as db:
            return db.execute("UPDATE web_sessions SET expires=? WHERE digest=? AND remember=1 AND expires>? AND expires<=?",
                              (now+REMEMBER_SECONDS,self.session_digest(value),now,now+REMEMBER_SECONDS-86400)).rowcount==1
    def calendar(self,day,sport):
        rows=tournament_day(day,sport)
        if self.demo:
            for row in rows:
                row.update(id="demo:"+row["id"],title=row["title"]+" (demo)",sourceName="Demo calendar",sourceURL="")
        return rows
    def schedule(self,day,force=False,sport="all",background=False):
        # A slow feed for a future day must not block today's schedule.
        with self.day_locks[day.toordinal()%len(self.day_locks)]:
            edition=self.control.live
            if sport!="all" and sport not in (edition[1]["sports"] if edition else SPORTS):raise ValueError("Unsupported sport")
            key=(day.isoformat(),sport)
            with self.lock:old=self.cache.get(key)
            if old and clock.monotonic()-old[0] < (30 if force else 600):
                return old[1]
            if edition:
                data=self.preview_day(day,edition[1],sport)
            elif self.demo:
                data=demo_schedule(day,self.zone)
                for kind in ("tennis","golf"):
                    data["events"].extend(self.calendar(day,kind))
                data["sources"][0]["count"]=len(data["events"])
                if sport!="all":
                    data["events"]=[e for e in data["events"] if sport in e["categories"]]
                    data["sources"][0]["count"]=len(data["events"])
            else:
                data=fetch_day(day,self.zone,self.postal,self.listing_url,self.listing_token,sport=sport)
                data["demo"]=False
            with self.control.lock:
                if edition is not self.control.live:raise ValueError("Refresh the updated guide")
                self.store.refresh_existing(data["events"])
                if self.scan and not background:
                    self.scan.ingest(data["events"],full_day=day if sport=="all" else None,
                                     problems=sum(row["state"]!="ok" for row in data["sources"]))
                with self.lock:
                    # A refreshed whole day supersedes earlier category snapshots.
                    if sport=="all":
                        for k in list(self.cache):
                            if k[0]==key[0]:self.cache.pop(k,None)
                    elif force:self.cache.pop((key[0],"all"),None)
                    self.cache[key]=(clock.monotonic(),data)
                    if len(self.cache)>40:
                        oldest=min(self.cache,key=lambda k:self.cache[k][0])
                        self.cache.pop(oldest,None)
                return data

def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version="KeithSPN"
        def log_message(self,format,*args):
            # Log method/path only; no query, authorization header, request payload, or token.
            print(f"{self.command} {urlsplit(self.path).path}",flush=True)
        def send_payload(self,status,data,content_type="application/json; charset=utf-8",cookie=None,renewed=False,admin=None):
            raw=data if isinstance(data,bytes) else json.dumps(data,ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            if admin is not None:
                ttl=control.LIFETIME if admin else 0
                self.send_header("Set-Cookie",f"{control.ADMIN_COOKIE}={admin}; Max-Age={ttl}; Path=/; HttpOnly; Secure; SameSite=Strict")
            if cookie is not None:
                age=REMEMBER_SECONDS if cookie else 0
                lifetime=f"Max-Age={age}; " if not cookie or renewed or self.headers.get("X-KeithSPN-Remember")=="yes" else ""
                self.send_header("Set-Cookie",f"{SESSION_COOKIE}={cookie}; Path=/; {lifetime}HttpOnly; Secure; SameSite=Strict")
            self.send_header("Content-Type",content_type)
            self.send_header("Content-Length",str(len(raw)))
            self.send_header("Cache-Control","no-store")
            self.send_header("X-Content-Type-Options","nosniff")
            self.send_header("Referrer-Policy","no-referrer")
            self.send_header("X-Frame-Options","DENY")
            self.send_header("Content-Security-Policy","default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; manifest-src 'self'; worker-src 'self'; form-action 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            if self.command!="HEAD": self.wfile.write(raw)
        def session_value(self):
            cookies=SimpleCookie()
            try:cookies.load(self.headers.get("Cookie",""))
            except CookieError:return ""
            return cookies[SESSION_COOKIE].value if SESSION_COOKIE in cookies else ""
        def web_request(self):
            # No cross-origin CORS opt-in. Browser clients must set a custom header.
            return (self.headers.get("X-KeithSPN")=="web" and
                    self.headers.get("Sec-Fetch-Site","same-origin") in ("same-origin","none"))
        def auth(self,allow_session=True):
            header=self.headers.get("Authorization","")
            if header:
                if hmac.compare_digest(header.encode(),("Bearer "+app.token).encode()):return True
            elif allow_session and self.web_request() and app.valid_session(self.session_value()):return True
            self.send_payload(401,{"error":"Enter the household access key."})
            return False
        def read_json(self):
            length=int(self.headers.get("Content-Length","0"))
            if not 0<length<=(control.MAX_BODY if self.path.startswith("/api/admin/") else MAX_REQUEST): raise ValueError("Invalid request size")
            return json.loads(self.rfile.read(length))
        def route(self):
            url=urlsplit(self.path); path=url.path; params=parse_qs(url.query)
            try:
                filename="index.html" if path=="/" else path[1:]
                if path in ("/admin","/admin/"):filename="admin.html"
                if self.command=="GET" and filename in PUBLIC_FILES:
                    return self.send_payload(200,(STATIC/filename).read_bytes(),PUBLIC_FILES[filename])
                if self.command=="GET" and path=="/health":
                    return self.send_payload(200,{"status":"ok","linkScanRunning":bool(app.scan and app.scan.running)})
                if not path.startswith("/api/"):
                    return self.send_payload(404,{"error":"Not found"})
                if path.startswith("/api/admin/"):
                    return app.control.route(self,path[len("/api/admin/"):])
                if path=="/api/session" and self.command in ("POST","DELETE"):
                    if not self.web_request():
                        return self.send_payload(403,{"error":"Use the KeithSPN website."})
                    if self.command=="DELETE":
                        app.end_session(self.session_value())
                        return self.send_payload(200,{"ok":True},cookie="")
                    if not self.auth(allow_session=False):return
                    value=app.new_session(self.session_value(),self.headers.get("X-KeithSPN-Remember")=="yes")
                    return self.send_payload(200,{"ok":True},cookie=value)
                if not self.auth():return
                edition=app.control.live
                prefs=edition[1] if edition else None
                if self.command=="POST" and path=="/api/device":
                    if not self.headers.get("Authorization"):return self.send_payload(403,{"error":"Use the phone app."})
                    return self.send_payload(200,app.control.phone(self.read_json()))
                if prefs and path in ("/api/channels","/api/auto-select","/api/apple/import"):
                    return self.send_payload(403,{"error":"Manage these settings in KeithSPN Admin."})
                if self.command=="POST" and path=="/api/app/resolve":
                    event=validate_event(self.read_json(),app.zone)
                    row=app.allowed_game(event) if prefs and not app.demo else None
                    plan=(row or {}).get("playback",{})
                    name=plan.get("preferred")
                    if plan.get("kind")=="provider":name=row["providerName"]
                    if not name or name not in control.SERVICES or plan["kind"]=="blocked":raise ValueError()
                    return self.send_payload(200,{k:row.get(k) for k in ("id","day","title","league","startUTC")} | {"name":name})
                if self.command=="GET" and path=="/api/link-scan":
                    if not app.scan:return self.send_payload(200,{"active":False})
                    start=end=None
                    if "from" in params or "to" in params:
                        start=date.fromisoformat(params.get("from",[""])[0])
                        end=date.fromisoformat(params.get("to",[""])[0])
                        if not 0<=(end-start).days<=30:raise ValueError()
                    return self.send_payload(200,app.scan.report(str(start) if start else None,str(end) if end else None))
                if self.command=="GET" and path=="/api/state":
                    cookie=self.session_value() if not self.headers.get("Authorization") and self.web_request() else ""
                    renew=bool(cookie and app.renew(cookie))
                    return self.send_payload(200,app.state(),cookie=cookie if renew else None,renewed=renew)
                if self.command=="POST" and path=="/api/provider/resolve":
                    if not app.scan or app.demo:raise ValueError()
                    event=validate_event(self.read_json(),app.zone)
                    if prefs:
                        selected=app.allowed_game(event)
                        link=selected.get("providerURL") if selected else None
                    else:link=app.scan.verified_provider(event)
                    return self.send_payload(200,{"eventID":event["id"],"title":event["title"],
                        "league":event["league"],"startUTC":event["startUTC"],"day":event["day"],
                        "providerName":provider(link),"providerURL":link})
                if self.command=="POST" and path=="/api/big-ten/resolve":
                    event=validate_event(self.read_json(),app.zone)
                    if app.demo or "collegeHockey" not in event["categories"] or not big_ten_event(event):raise ValueError("Expected a B1G+ event")
                    if prefs and ("B1G+" not in prefs["providers"] or control.active_override(event,prefs)):raise ValueError()
                    try:stream=app.scan.catalog.big_ten(event) if app.scan else lookup_big_ten(event,app.zone)
                    except (OSError,ValueError):stream=None
                    if app.scan:app.scan.remember(event,stream,"ready" if stream else "app")
                    return self.send_payload(200,{"eventID":event["id"],"day":event["day"],
                        "title":event["title"],"startUTC":event["startUTC"],"league":event["league"],
                        "bigTenURL":stream})
                if self.command=="POST" and path in ("/api/apple/resolve","/api/apple/import"):
                    if app.demo:return self.send_payload(400,{"error":"Apple TV requires a live guide."})
                    payload=self.read_json()
                    if not isinstance(payload,dict):raise ValueError()
                    if path=="/api/apple/import":
                        if not apple_id(payload.get("url")):
                            return self.send_payload(400,{"error":"Use an Apple Sports event link or a US Apple TV sporting event link."})
                        try:result=app.apple.learn(payload["url"])
                        except AppleUnavailable:
                            return self.send_payload(422,{"error":"Apple did not return a supported sporting event. Check the link and try again."})
                        if app.scan:app.scan.retry_unmatched(result["sport"])
                        return self.send_payload(200,result)
                    event=validate_event(payload,app.zone)
                    # A supplemental feed hint is private. Match it back to the original listing.
                    for tag in ["all"]+event["categories"]:
                        cached=app.cache.get((event["day"],tag))
                        if cached:
                            row=next((e for e in cached[1]["events"] if e["id"]==event["id"] and e.get("appleHint")),None)
                            if row:
                                event["appleHint"]=row["appleHint"]
                                break
                    manual=control.active_override(event,prefs) if prefs else None
                    if prefs and event["id"] in prefs["links"] and not manual:raise ValueError()
                    if manual:
                        if not apple_id(manual["url"]):raise ValueError()
                        event["appleHint"]=manual["url"]
                    result=app.apple.resolve(event)
                    if manual and result.get("appleTVURL")!=manual["url"]:raise ValueError()
                    if app.control.live is not edition:raise ValueError()
                    if app.scan and not (sport_of(event)=="collegeHockey" and big_ten_event(event)):
                        app.scan.remember(event,result.get("appleTVURL"),result["status"])
                    # The installed 3.x phone build uses "live" to arm a blind Select.
                    # Keep the actual live window separate from permission to press it.
                    result["eventLive"]=result["live"]
                    if prefs:
                        active=app.allowed_game(event) if result["eventLive"] and prefs["select"] else None
                        result["live"]=bool(active and not manual and active["playback"]["directOnly"]
                                            and active.get("appleTVURL")==result.get("appleTVURL"))
                        result["delay"]=prefs["delay"]
                    else:result["live"]=result["eventLive"] and app.store.allow_select()
                    return self.send_payload(200,result)
                if self.command=="PUT" and path=="/api/auto-select":
                    body=self.read_json()
                    if not isinstance(body,dict) or type(body.get("allowed")) is not bool:
                        raise ValueError("Expected a switch")
                    return self.send_payload(200,{"allowed":app.store.allow_select(body["allowed"])})
                if self.command=="GET" and path=="/api/calendar":
                    # Small, local calendar so tournament days can be saved even
                    # when the match or coverage providers are still responding.
                    first=date.fromisoformat(params.get("from",[""])[0])
                    last=date.fromisoformat(params.get("to",[""])[0])
                    sport=params.get("sport",[""])[0]
                    if sport not in ("tennis","golf") or not 0<=(last-first).days<31:raise ValueError("Invalid calendar search")
                    rows=[event for i in range((last-first).days+1)
                          for event in app.calendar(first+timedelta(days=i),sport)]
                    return self.send_payload(200,{"events":rows})
                if self.command=="GET" and path=="/api/schedule":
                    day=date.fromisoformat(params.get("day",[datetime.now(app.zone).date().isoformat()])[0])
                    if abs((day-datetime.now(app.zone).date()).days)>370:raise ValueError("Date outside supported range")
                    data=app.schedule(day,params.get("refresh",["0"])[0]=="1",params.get("sport",["all"])[0])
                    rows=[game_options(e) for e in data["events"]]
                    if not app.demo:rows=app.annotate(rows)
                    elif prefs:rows=app.personalize(rows)
                    if prefs and prefs["favoritesFirst"]:rows.sort(key=lambda e:not e["featured"])
                    return self.send_payload(200,dict(data,events=rows))
                if self.command=="POST" and path=="/api/saved":
                    event=validate_event(self.read_json(),app.zone)
                    app.store.save(event)
                    if app.scan:app.scan.ingest([event],saved=True)
                    return self.send_payload(200,app.state())
                if self.command=="DELETE" and path=="/api/saved":
                    event_id=params.get("id",[""])[0]
                    if not event_id or len(event_id)>240:raise ValueError("Invalid event ID")
                    app.store.remove(event_id)
                    return self.send_payload(200,app.state())
                if self.command=="PUT" and path=="/api/channels":
                    app.store.channels(validate_channels(self.read_json()))
                    return self.send_payload(200,app.state())
                return self.send_payload(404,{"error":"Not found"})
            except control.Invalid as e:return self.send_payload(e.status,{"error":e.message})
            except (ValueError,KeyError,TypeError,json.JSONDecodeError,CookieError):
                return self.send_payload(400,{"error":"Invalid request or event details."})
            except Exception as e:
                print("Request failed:",type(e).__name__,flush=True)
                return self.send_payload(503,{"error":"Companion temporarily unavailable. Try again."})
        do_GET=route
        do_POST=route
        do_DELETE=route
        do_PUT=route
    return Handler

def main():
    parser=argparse.ArgumentParser(description="KeithSPN desktop guide + schedule API")
    parser.add_argument("--demo",action="store_true",help="Use explicitly labeled synthetic schedule data")
    parser.add_argument("--port",type=int,default=int(os.environ.get("PORT","8080")))
    parser.add_argument("--host",default=os.environ.get("HOST","127.0.0.1"))
    args=parser.parse_args()
    token=os.environ.get("SPORTS_DECK_TOKEN","")
    if len(token)<24:raise SystemExit("Set SPORTS_DECK_TOKEN to a random household access key of at least 24 characters.")
    path=os.environ.get("SPORTS_DECK_DB","keithspn.sqlite3")
    app=Companion(path,token,os.environ.get("SPORTS_DECK_ZIP","85207"),
                  os.environ.get("SPORTS_DECK_TIMEZONE","America/Phoenix"),args.demo or os.environ.get("SPORTS_DECK_DEMO")=="1")
    print(f"KeithSPN listening on {args.host}:{args.port}; demo={app.demo}",flush=True)
    with ThreadingHTTPServer((args.host,args.port),make_handler(app)) as server:
        app.start_scan()
        try:server.serve_forever()
        finally:
            if app.scan:app.scan.stop.set()

if __name__=="__main__":main()
