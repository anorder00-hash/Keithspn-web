"""KeithSPN 4. Published settings are data. A dashboard never issues TV commands."""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import re
import secrets
import threading
from urllib.request import Request, build_opener
import time
from datetime import date, datetime
from http.cookies import SimpleCookie

import apple
import broadcast
import feeds
from link_scan import identity, eligible, ENDED

ADMIN_COOKIE = "__Host-keithspn-admin"
LIFETIME = 8 * 3600
# This installation's public verifier. The unique, random invitation is delivered
# separately to the owner. Re-deploying does not re-enable an already claimed site.
INVITATION_DIGEST = "6fcb22b035b7a8b3e34a4ad1739d712969df7e1cba081cab1eed114501cbe41a"
SPORTS = {k:v for k,v in apple.SPORT_NAMES.items() if k!="all"}
SPORTS.update({k:v[0] for k,v in feeds.EXTRAS.items()})
SPORTS["custom"] = "Other sports"
SERVICES = ["DIRECTV","ESPN","B1G+","Peacock","Netflix","HBO Max","FloBikes","NBC","Prime Video","Paramount+"]
REPORTS = {"connected","discovery","pairing","connection","lookup","link","app","sent","cancelled","sync","declined","verified"}
SLOT = re.compile(r"[0-9a-f]{12}")
PRESENTATION = ("accent","largeText","home","delay","favoritesFirst","label")
MAX_BODY = 220_000

class Invalid(Exception):
    def __init__(self, message, status=400):
        self.message, self.status = message, status

def require(ok, message="Check the form and try again.", code=400):
    if not ok:raise Invalid(message,code)

def field(v, size=80):
    require(isinstance(v,str) and 0 < len(v.strip()) <= size and v.isprintable(), "Check the length and spelling of each name.")
    return v.strip()

def many(values, limit):
    require(isinstance(values,list) and len(values)<=limit)
    return list(dict.fromkeys(field(x) for x in values))

def service(value):
    key=feeds.norm(value)
    if "sling" in key:return None
    aliases={"espn+":"ESPN","espnplus":"ESPN","espnunlimited":"ESPN","directtv":"DIRECTV",
             "directvstream":"DIRECTV","bigtenplus":"B1G+","bigten+":"B1G+","b1gplus":"B1G+",
             "max":"HBO Max","amazonprimevideo":"Prime Video","paramountplus":"Paramount+"}
    return aliases.get(key,next((n for n in SERVICES if feeds.norm(n)==key),value))

def is_favorite(event,prefs):
    # Independent from the Wisconsin tag needed by the school coverage parser.
    title=feeds.norm(event["title"])
    if event.get("featured") and event.get("sourceName")=="Personal entry":return True
    for value in prefs["teams"]:
        key=feeds.norm(value)
        if key in title:return True
        if key=="wisconsinbadgers" and "wisconsin" in event["categories"]:return True
        if key=="montrealcanadiens" and "hockey" in event["categories"] and "canadiens" in title:return True
    return False

def named_sports(p):
    return {k:(p["label"] if k=="custom" else name) for k,name in SPORTS.items() if k in p["sports"]}

def channel_services(e,p):
    by_name={feeds.norm(n):v for n,v in p["channels"].items()}
    available=set()
    for network in e.get("broadcasts",[]):
        for item in re.split(r"[/,;|]",network):
            name=feeds.norm(item)
            if name in by_name:available.update(by_name[name])
            elif name in ("peacock","netflix","flobikes","primevideo","amazonprimevideo","hbomax","directv","paramount+"):
                available.add(service(item.strip()))
    available.update(service(x) for x in e.get("listedServices",[]))
    return [x for x in p["providers"] if x in available]

def active_override(e,p):
    record=p["links"].get(e["id"])
    return record if record and record["signature"]==identity(e) else None

def apply_policy(event,p,now):
    e=dict(event)
    e["featured"]=is_favorite(e,p)
    choices=channel_services(e,p)
    override=active_override(e,p)
    ended=bool(ENDED.match(e.get("status","").strip()) or e["day"]<now.date().isoformat())
    url=e.get("providerURL") or e.get("bigTenURL")
    name=broadcast.provider(url)
    page=e.get("appleTVURL")
    if override:
        url=override["url"]
        name=broadcast.provider(url)
        page=url if apple.TV.fullmatch(url) else None
        e["linkOrigin"]="owner"
    # Never surface an arbitrary saved URL or a disallowed destination.
    for k in ("bigTenURL","providerURL","providerName","appleTVURL","playback","linkStatus"):
        e.pop(k,None)
    if e.get("appleStatus")=="ready":e["appleStatus"]="missing"
    if name not in p["providers"]:name=None
    if page and not apple.apple_id(page):page=None
    if name and name not in choices:choices=[x for x in p["providers"] if x in [*choices,name]]
    if override and name:choices=[name]+[n for n in choices if n!=name]
    e["listedServices"]=[s for s in p["providers"] if s in {service(x) for x in e.get("listedServices",[])}]
    preferred=choices[0] if choices else None
    if not ended and not (override and not url):
        if name and (not page or name==preferred):
            e.update(providerName=name,providerURL=url,linkStatus="ready")
            if name=="B1G+":e["bigTenURL"]=url
        elif page:
            e.update(appleTVURL=page,appleStatus="ready")
    if ended or (override and not url):route="blocked"
    elif e.get("providerURL"):route="provider"
    elif e.get("appleTVURL"):route="apple"
    elif preferred in SERVICES:route="app"
    else:route="pending"
    e["playback"]={"kind":route,"preferred":preferred,"available":choices,
                   "directOnly":bool(choices==["DIRECTV"] and not override and route=="apple"
                                     and not feeds.big_ten_event(e))}
    return e

CSV_URL=re.compile(r"https://raw[.]githubusercontent[.]com/[A-Za-z0-9_-]{1,60}/[A-Za-z0-9_.-]{1,120}/[A-Za-z0-9_-]{1,80}/(?:[A-Za-z0-9_-]+/){0,6}[A-Za-z0-9_-]+[.]csv")
schedule_lock=threading.Lock()
schedule_cache={}

def hosted_schedule(settings,zone):
    # Do not send the household ZIP, API keys or cookies off site. Only fetch
    # a fixed GitHub raw CSV path, without query, redirects or credentials.
    url=settings["feed"]
    require(CSV_URL.fullmatch(url),"Use a public raw GitHub CSV address.")
    with schedule_lock:
        stamp,raw=schedule_cache.get(url,(0,None))
        if not stamp or time.monotonic()-stamp>300:
            request=Request(url,headers={"Accept":"text/csv,text/plain"})
            try:
                with build_opener(apple.NoRedirect()).open(request,timeout=10) as response:
                    require(response.status==200,"Schedule unavailable.")
                    raw=response.read(70001).decode("utf-8-sig")
            except (OSError,UnicodeError):raw=None
            if len(schedule_cache)>8:schedule_cache.clear()
            schedule_cache[url]=(time.monotonic(),raw)
    require(raw and raw.strip(),"Check the public schedule file.")
    return read_schedule(dict(settings,csv=raw),zone)

def read_schedule(p,zone):
    """A small imported CSV is an extra guide source. No arbitrary network fetches."""
    raw=p.get("csv","")
    require(isinstance(raw,str) and len(raw.encode())<=70000,"Use a schedule of up to 70 KB.")
    if not raw.strip():return []
    rows=[]
    seen=set()
    try:
        source=csv.DictReader(io.StringIO(raw.lstrip("\ufeff")),strict=True)
        require(set(source.fieldnames or [])=={"date","time","sport","title","channel"},
                "Use the column headings date,time,sport,title,channel.")
        for line,r in enumerate(source,2):
            require(None not in r and len(rows)<400,"Include at most 400 rows and put commas inside quotes.")
            day=date.fromisoformat(r["date"].strip())
            stamp=datetime.strptime(day.isoformat()+" "+r["time"].strip(),"%Y-%m-%d %H:%M").replace(tzinfo=zone)
            sport=next((k for k,n in named_sports(p).items() if feeds.norm(r["sport"]) in (feeds.norm(n),feeds.norm(k))),None)
            require(sport,"Choose an enabled sport on row "+str(line)+".")
            title=field(r["title"],200)
            channel=field(r["channel"],80)
            require(sport!="tennis" or feeds.slam_name(title.split(" · ")[0]),"Tennis imports must start with a Grand Slam name.")
            require(sport!="cycling" or not feeds.NON_ROAD.search(title),"Use road cycling events only.")
            require("sling" not in feeds.norm(channel),"Sling is excluded from KeithSPN.")
            key="import:"+hashlib.sha256(str((sport,day,title)).encode()).hexdigest()[:32]
            require(key not in seen,"Duplicate event on row "+str(line)+".")
            seen.add(key)
            rows.append(feeds.build_event(key,title,named_sports(p)[sport],[sport],day,stamp,
                                          [channel],"Imported schedule",""))
    except (ValueError,AttributeError,csv.Error,TypeError):
        raise Invalid("Check the schedule dates (YYYY-MM-DD), 24-hour times (HH:MM) and columns.")
    return rows

def config(raw,zone,known):
    require(isinstance(raw,dict))
    p={k:raw.get(k) for k in PRESENTATION}
    require(p["accent"] in ("red","blue","green") and p["home"] in ("today","saved"))
    require(all(isinstance(p[k],bool) for k in ("largeText","favoritesFirst")))
    require(type(p["delay"]) is int and 3<=p["delay"]<=12,"Choose a delay of 3 to 12 seconds.")
    p["label"]=field(p["label"],32)
    require(feeds.norm(p["label"]) not in {feeds.norm(n) for k,n in SPORTS.items() if k!="custom"},"Use a different custom sport name.")
    p["teams"]=many(raw.get("teams"),60)
    require(all(len(feeds.norm(t))>=2 for t in p["teams"]),"Use at least two letters per favorite.")
    p["sports"]=many(raw.get("sports"),len(SPORTS))
    require(p["sports"] and set(p["sports"])<=SPORTS.keys(),"Select at least one supported sport.")
    p["exclude"]=many(raw.get("exclude"),len(feeds.SOURCES))
    require(set(p["exclude"])<=set(feeds.SOURCES))
    p["providers"]=many(raw.get("providers"),100)
    require(set(p["providers"])<=set(known),"Choose a supported service. Sling stays blocked.")
    require(isinstance(raw.get("select"),bool))
    p["select"]=raw["select"] and "DIRECTV" in p["providers"]
    channels=raw.get("channels")
    require(isinstance(channels,dict) and len(channels)<=300)
    p["channels"]={}
    names=set()
    for n,a in channels.items():
        n=field(n,100)
        require(feeds.norm(n) and feeds.norm(n) not in names and "sling" not in feeds.norm(n),"Use distinct channel names without Sling.")
        names.add(feeds.norm(n))
        services=many(a,50)
        require(set(services)<=set(known),"Unknown provider.")
        p["channels"][n]=services
    p["csv"]=raw.get("csv","")
    read_schedule(p,zone)
    p["feed"]=raw.get("feed","")
    require(isinstance(p["feed"],str) and (not p["feed"] or (len(p["feed"])<=512 and CSV_URL.fullmatch(p["feed"]) and "/../" not in p["feed"] and "/./" not in p["feed"])),
            "Use a raw GitHub CSV address with no credentials or query string.")
    # Link entries are created only by the server's validated link staging action.
    p["links"]={}
    return p

def secret_hash(password,salt):
    return hashlib.pbkdf2_hmac("sha256",password.encode(),bytes.fromhex(salt),600000).hex()

def same(a,b):
    return isinstance(a,str) and hmac.compare_digest(a.encode(),b.encode())

class Control:
    def __init__(self,app,defaults,channels):
        self.app=app
        self.store=app.store
        self.lock=threading.RLock()
        self.failures=[]
        self.verifier=INVITATION_DIGEST
        self.defaults=defaults
        self.original=channels
        self.live=None
        self.sid_secret=secrets.token_bytes(32)
        with self.store.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS owner (id INTEGER PRIMARY KEY, salt TEXT, password TEXT);
                CREATE TABLE IF NOT EXISTS admin_sessions (proof TEXT PRIMARY KEY, expires INTEGER);
                CREATE TABLE IF NOT EXISTS editions (id INTEGER PRIMARY KEY, stamp INTEGER, settings TEXT);
                CREATE TABLE IF NOT EXISTS staging (id INTEGER PRIMARY KEY, sequence INTEGER, settings TEXT);
                CREATE TABLE IF NOT EXISTS reports (id INTEGER PRIMARY KEY, stamp INTEGER, device TEXT, revision INTEGER, result TEXT);
                CREATE TABLE IF NOT EXISTS invites (device TEXT PRIMARY KEY, ticket TEXT, expires INTEGER, revision INTEGER, game TEXT);
            """)
            db.execute("DELETE FROM admin_sessions")
            latest=db.execute("SELECT id,settings FROM editions ORDER BY id DESC LIMIT 1").fetchone()
            if latest:self.live=(latest[0],json.loads(latest[1]))
        self.known=list(SERVICES)
        for group in (self.live[1]["channels"] if self.live else self.original()).values():
            for item in group:
                if service(item) and service(item) not in self.known:self.known.append(service(item))
        self.tests={}

    def initial(self):
        channels={n:list(v) for n,v in self.defaults.items()}
        for n,apps in self.original().items():
            if "sling" in feeds.norm(n):continue
            for old in list(channels):
                if feeds.norm(old)==feeds.norm(n):channels.pop(old)
            channels[n]=list(dict.fromkeys(service(s) for s in apps if service(s)))
        return dict(teams=["Wisconsin Badgers","Montréal Canadiens"],sports=[s for s in SPORTS if s in feeds.SPORTS],
                    providers=list(self.known),select=self.store.allow_select(),delay=5,channels=channels,
                    accent="red",home="today",favoritesFirst=False,largeText=False,label="Other sports",
                    links={},exclude=[],csv="",feed="")

    def session(self,token):
        return hmac.digest(self.sid_secret,token.encode(),"sha256").hex()

    def authenticate(self,body):
        with self.lock,self.store.connect() as db:
            now=time.time()
            self.failures=[x for x in self.failures if now-x<90]
            require(len(self.failures)<10,"Too many attempts. Wait 90 seconds.",429)
            self.failures.append(now)
            password=body.get("password")
            require(isinstance(password,str) and 12<=len(password)<=200,"Use a password of 12 to 200 characters.")
            current=db.execute("SELECT salt,password FROM owner WHERE id=1").fetchone()
            if current:
                require(same(secret_hash(password,current[0]),current[1]),"Check your admin password.",401)
            else:
                code=body.get("code","")
                valid=isinstance(code,str) and same(hashlib.sha256(code.strip().encode()).hexdigest(),self.verifier)
                require(valid and same(body.get("key"),self.app.token),"Check the setup code and household key.",401)
                require(not same(password,self.app.token) and password.strip() and not same(password,code),
                        "Choose a separate admin password.")
                salt=secrets.token_hex(16)
                db.execute("INSERT INTO owner VALUES(1,?,?)",(salt,secret_hash(password,salt)))
                base=self.initial()
                db.execute("INSERT INTO editions VALUES(1,?,?)",(int(now),json.dumps(base)))
                db.execute("INSERT INTO staging VALUES(1,1,?)",(json.dumps(base),))
                db.commit()
                self.live=(1,base)
            self.failures.clear()
            session=secrets.token_urlsafe(36)
            db.execute("DELETE FROM admin_sessions WHERE expires<=?",(now,))
            db.execute("INSERT INTO admin_sessions VALUES (?,?)",(self.session(session),now+LIFETIME))
            return session

    def valid(self,token):
        if not token:return False
        with self.store.connect() as db:
            return bool(db.execute("SELECT 1 FROM admin_sessions WHERE proof=? AND expires>?",
                                   (self.session(token),time.time())).fetchone())

    def rotate(self,body):
        old,new=body.get("password"),body.get("newPassword")
        require(isinstance(new,str) and 12<=len(new)<=200 and new.strip() and not same(new,self.app.token),
                "Choose a separate password between 12 and 200 characters.")
        with self.lock,self.store.connect() as db:
            salt,digest=db.execute("SELECT salt,password FROM owner WHERE id=1").fetchone()
            require(isinstance(old,str) and same(secret_hash(old,salt),digest),"Current password did not match.")
            salt=secrets.token_hex(16)
            db.execute("UPDATE owner SET salt=?,password=? WHERE id=1",(salt,secret_hash(new,salt)))
            db.execute("DELETE FROM admin_sessions")

    def info(self):
        with self.store.connect() as db:
            seq,settings=db.execute("SELECT sequence,settings FROM staging").fetchone()
            history=[dict(id=k,stamp=t) for k,t in db.execute("SELECT id,stamp FROM editions ORDER BY id DESC")]
            revision,live=self.live
        return dict(sequence=seq,draft=json.loads(settings),revision=revision,live=live,history=history,
                    sports=SPORTS,sources=feeds.SOURCES,providers=self.known,zone=self.app.zone.key,
                    today=datetime.now(self.app.zone).date().isoformat(),demo=self.app.demo)

    def check(self,b):
        info=self.info()
        require(b.get("sequence")==info["sequence"],"The draft changed in another window. Reload to see it.",409)
        return info

    def mutate(self,op,b):
        with self.lock,self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            info=self.check(b)
            p=info["draft"]
            if op=="draft":
                candidate=config(b.get("settings"),self.app.zone,self.known)
                candidate["links"]=p["links"]
                p=candidate
            elif op=="link":
                key=field(b.get("id"),240)
                if b.get("mode")=="clear":
                    p["links"].pop(key,None)
                else:
                    # Use only a server-side result from this exact draft.
                    item=self.tests.get(b.get("proof"))
                    require(item and item[0]>time.time() and item[1]==info["sequence"] and item[2]==key,
                            "Test that link again before saving it.")
                    require(len(p["links"])<150 or key in p["links"],"Remove an old link first.")
                    p["links"][key]=item[3]
            elif op=="restore":
                row=db.execute("SELECT settings FROM editions WHERE id=?",(b.get("id"),)).fetchone()
                require(row,"Version unavailable.")
                p=json.loads(row[0])
            elif op=="publish":
                old=info["live"]
                require(p!=old,"There are no draft changes to publish.")
                rev=info["revision"]+1
                require(not p["select"] or old["select"] or b.get("confirmSelect") is True,
                        "Confirm the DIRECTV safety check first.")
                db.execute("INSERT INTO editions VALUES(?,?,?)",(rev,int(time.time()),json.dumps(p)))
                db.execute("DELETE FROM editions WHERE id<=?",(rev-12,))
                db.execute("DELETE FROM invites")
                if self.app.scan:
                    if any(p[k]!=old[k] for k in ("exclude","csv","sports","label","feed")):
                        db.execute("DELETE FROM link_days")
                        removed=set(old["sports"])-set(p["sports"])
                        for sport in removed:
                            db.execute("DELETE FROM link_jobs WHERE sport=?",(sport,))
                        if any(p[k]!=old[k] for k in ("csv","label","feed")):
                            db.execute("DELETE FROM link_jobs WHERE id LIKE 'import:%'")
                        if set(p["exclude"])-set(old["exclude"]):
                            db.execute("DELETE FROM link_jobs WHERE id NOT IN (SELECT id FROM saved)")
                    if p["teams"]!=old["teams"]:
                        for key,raw,featured in db.execute("SELECT id,event,favorite FROM link_jobs").fetchall():
                            favorite=is_favorite(json.loads(raw),p)
                            if favorite!=featured:
                                db.execute("UPDATE link_jobs SET favorite=?,due=0 WHERE id=?",(favorite,key))
                    if p["providers"]!=old["providers"] or p["channels"]!=old["channels"]:
                        db.execute("UPDATE link_jobs SET due=0")
            else:raise Invalid("Unknown action.")
            db.execute("UPDATE staging SET sequence=sequence+1,settings=?",(json.dumps(p),))
            db.commit()
            self.tests.clear()
            if op=="publish":
                self.live=(rev,p)
                with self.app.lock:self.app.cache.clear()
                if self.app.scan:self.app.scan.seed_day=None
            return self.info()

    def game(self,key):
        with self.store.connect() as db:
            row=db.execute("SELECT event,url,status,due FROM link_jobs WHERE id=?",(key,)).fetchone()
        require(row,"This game has changed. Reload the list.",409)
        e=self.fill(json.loads(row[0]))
        require(eligible(e,datetime.now(self.app.zone)) and e["day"]>=datetime.now(self.app.zone).date().isoformat(),
                "That event has ended. Choose another game.",409)
        return e,row[1],row[2],row[3]

    def fill(self,row):
        base=dict(sourceName="Guide",sourceURL="",status="Scheduled",featured=False)
        base.update(row)
        return self.app.game_options(feeds.sport_event(base))

    def games(self,body):
        info=self.check(body)
        p=info["draft"]
        now=datetime.now(self.app.zone)
        day=date.fromisoformat(body["day"])
        require(0<=(day-now.date()).days<=14,"Choose a date in the next 14 days.")
        fresh=body.get("fresh") is True or self.app.demo
        sources=[]
        if fresh:
            # Bypass the regular guide cache, saved games and the live index.
            data=self.app.preview_day(day,p)
            sources=data["sources"]
            rows=[(self.fill(e),None,"preview",0) for e in data["events"]]
        else:
            with self.store.connect() as db:
                rows=[(self.fill(json.loads(raw)),url,status,due) for raw,url,status,due in db.execute(
                    "SELECT event,url,status,due FROM link_jobs WHERE day=? ORDER BY start",(day.isoformat(),))]
        out=[]
        for e,url,status,due in rows:
            if apple.sport_of(e) not in p["sports"] or not eligible(e,now):continue
            resolved=self.plan(e,p,url,now)
            out.append({"id":e["id"],"title":e["title"],"league":e["league"],"sport":apple.sport_of(e),
                        "start":e.get("startUTC"),"favorite":resolved["featured"],"kind":resolved["playback"]["kind"],
                        "channels":e["broadcasts"],"state":status,"due":due})
        if fresh:
            with self.lock:
                self.preview=(info["sequence"],time.time()+1200,{r[0]["id"]:r[0] for r in rows})
        return dict(events=out,sources=sources,preview=fresh)

    def plan(self,e,p,link,now):
        row=dict(e)
        if broadcast.provider(link):row["providerURL"]=link
        elif apple.apple_id(link):row["appleTVURL"]=link
        return apply_policy(row,p,now)

    def dry_lookup(self,e,p):
        """No learning, session changes, live index writes or TV commands from a simulation."""
        import tempfile
        from link_scan import discover
        with tempfile.TemporaryDirectory() as d:
            shadow=type(self.store)(d+"/snapshot.db")
            index=apple.AppleIndex(shadow,self.app.zone,self.app.apple.fetch)
            with self.store.connect() as source,shadow.connect() as target:
                for table in ("apple_events","apple_teams"):
                    for row in source.execute("SELECT * FROM "+table):
                        target.execute("INSERT OR IGNORE INTO "+table+" VALUES("+",".join("?"*len(row))+")",row)
            catalog=broadcast.Catalog(self.app.zone,self.app.scan.catalog.fetch if self.app.scan else None)
            return discover(e,index,catalog,p)

    def simulate(self,b):
        info=self.check(b)
        key=field(b.get("id"),240)
        now=datetime.now(self.app.zone)
        if b.get("preview"):
            prev=getattr(self,"preview",None)
            require(prev and prev[0]==info["sequence"] and prev[1]>time.time() and key in prev[2],
                    "Run the draft feed test again.")
            e,url,status,due=prev[2][key],None,"preview",0
        else:e,url,status,due=self.game(key)
        require(eligible(e,now),"That game has ended.")
        p=info["draft"]
        require(apple.sport_of(e) in p["sports"],"This sport is hidden in the draft.")
        live=self.plan(e,info["live"],url,now)
        replacement=None
        note=""
        if b.get("mode")=="block":
            replacement=""
            note="The phone will have no playback button for this event."
        elif b.get("mode")=="replace":
            link=field(b.get("url"),4096)
            if apple.apple_id(link):
                try:r=apple.parse_event(self.app.apple.fetch("https://sports.apple.com/event/"+apple.apple_id(link)+"?l=en-us"),apple.apple_id(link))
                except apple.AppleUnavailable:raise Invalid("Apple has not confirmed that event link.")
                require(apple.matches(e,r,self.app.zone) and not r["ended"],"That Apple event does not match the game or has ended.")
                replacement=r["url"]
                note="Apple confirmed the matchup and date. Auto-Select stays off on manual links."
            else:
                provider=broadcast.provider(link)
                require(provider and provider in p["providers"],"Paste an official event URL for an enabled provider or an Apple share link.")
                require(provider in channel_services(e,p) or link==url,
                        "The game's channel list does not include this service. Check your draft mappings.")
                replacement=link
                note="Provider URL format checked. Open the page and confirm the event yourself before staging."
        elif b.get("fresh") is True:
            url,status=self.dry_lookup(e,p)
            note="Fresh check completed separately from the live guide."
        proof=None
        if replacement is not None:
            entry=dict(signature=identity(e),title=e["title"],day=e["day"],url=replacement)
            p["links"][key]=entry
            proof=secrets.token_urlsafe(20)
            with self.lock:
                if len(self.tests)>=48:self.tests.pop(next(iter(self.tests)))
                self.tests[proof]=(time.time()+600,info["sequence"],key,entry)
        draft=self.plan(e,p,url,now)
        def result(row,prefs):
            plan=row["playback"]
            return dict(plan,link=row.get("providerURL") or row.get("appleTVURL"),
                        provider=row.get("providerName"),favorite=row["featured"],manual=bool(active_override(row,prefs)),
                        select=bool(plan["directOnly"] and prefs["select"]),delay=prefs["delay"])
        return dict(live=None if b.get("preview") else result(live,info["live"]),draft=result(draft,p),
                    status=status,due=due,note=note,proof=proof)

    def retry(self,b):
        require(self.app.scan,"Start the live scanner to retry missing games.")
        with self.store.connect() as db:
            if b.get("id"):
                key=field(b.get("id"),240)
                count=db.execute("UPDATE link_jobs SET due=0 WHERE id=?",(key,)).rowcount
            elif b.get("sport") in SPORTS:
                count=db.execute("UPDATE link_jobs SET due=0 WHERE url IS NULL AND sport=?",(b["sport"],)).rowcount
            else:
                require(b.get("sport")=="all")
                count=db.execute("UPDATE link_jobs SET due=0 WHERE url IS NULL").rowcount
        return dict(count=count)

    def diagnostic(self):
        now=int(time.time())
        with self.store.connect() as db:
            db.execute("DELETE FROM reports WHERE stamp<?",(now-604800,))
            db.execute("DELETE FROM invites WHERE expires<=?",(now,))
            rows=db.execute("SELECT stamp,device,revision,result FROM reports ORDER BY id DESC LIMIT 100").fetchall()
            targets=[r[0] for r in db.execute("SELECT DISTINCT device FROM reports WHERE stamp>? AND result='connected'",(now-600,))]
            invites=[dict(device=d,expires=x) for d,x in db.execute("SELECT device,expires FROM invites")]
            favorites=[]
            if self.app.scan and self.live:
                local=datetime.now(self.app.zone)
                for raw,url in db.execute("SELECT event,url FROM link_jobs WHERE favorite AND day>=? ORDER BY day,start IS NULL,start LIMIT 30",(local.date().isoformat(),)):
                    e=self.fill(json.loads(raw))
                    if not eligible(e,local):continue
                    row=self.plan(e,self.live[1],url,local)
                    favorites.append(dict(id=e["id"],day=e["day"],start=e.get("startUTC"),title=e["title"],kind=row["playback"]["kind"]))
                    if len(favorites)==5:break
        return dict(favorites=favorites,scan=self.app.scan.report() if self.app.scan else None,
                    reports=[dict(stamp=t,device=d,revision=r,result=v) for t,d,r,v in rows],
                    devices=targets,invites=invites)

    def offer(self,b):
        require(self.live and not self.app.demo,"Use the live guide to request a phone test.")
        device=b.get("device")
        require(device in self.diagnostic()["devices"],"Open KeithSPN on the opted-in phone and refresh diagnostics.")
        e,_,_,_=self.game(field(b["id"],240))
        require(self.live[0]==b["revision"],"Refresh the dashboard before requesting a test.")
        with self.store.connect() as db:
            db.execute("INSERT OR REPLACE INTO invites VALUES(?,?,?,?,?)",
                       (device,secrets.token_hex(16),int(time.time())+600,self.live[0],json.dumps([e["id"],identity(e)])))
        return self.diagnostic()

    def phone(self,b):
        # A phone pulls an expiring suggestion and asks locally. Only allow
        # short result codes. No customer-entered text or device credentials.
        require(self.live and not self.app.demo,"Diagnostics unavailable.",409)
        require(isinstance(b,dict) and b.keys()<=set(("device","revision","result","ticket")))
        tag=b.get("device")
        result=b.get("result")
        require(isinstance(tag,str) and SLOT.fullmatch(tag) and result in REPORTS and type(b["revision"]) is int)
        require(0<=b["revision"]<=self.live[0])
        now=int(time.time())
        with self.store.connect() as db:
            db.execute("DELETE FROM reports WHERE stamp<?",(now-604800,))
            recent=db.execute("SELECT count(*) FROM reports WHERE stamp>=?",(now-60,)).fetchone()[0]
            require(recent<120,"Wait before sending more reports.",429)
            if result!="connected" or not db.execute("SELECT 1 FROM reports WHERE device=? AND revision=? AND result='connected' AND stamp>?",
                                                      (tag,b["revision"],now-240)).fetchone():
                db.execute("INSERT INTO reports(stamp,device,revision,result) VALUES(?,?,?,?)",(now,tag,b["revision"],result))
                db.execute("DELETE FROM reports WHERE id<=(SELECT max(id)-300 FROM reports)")
            if b.get("ticket"):
                db.execute("DELETE FROM invites WHERE device=? AND ticket=?",(tag,b["ticket"]))
            if result!="connected":return {}
            item=db.execute("SELECT ticket,game FROM invites WHERE device=? AND expires>? AND revision=?",
                            (tag,now,self.live[0])).fetchone()
        if item and b["revision"]==self.live[0]:
            key,sig=json.loads(item[1])
            try:e,url,_,_=self.game(key)
            except Invalid:return {}
            if identity(e)==sig:
                plan=self.plan(e,self.live[1],url,datetime.now(self.app.zone))
                return dict(ticket=item[0],game=self.app.apple.annotate([e])[0] | {k:plan[k] for k in
                    ("featured","playback","providerURL","providerName","appleTVURL") if k in plan})
        return {}

    def route(self,h,path):
        try:
            require(h.headers.get("X-KeithSPN")=="admin" and
                    h.headers.get("Sec-Fetch-Site","same-origin") in ("same-origin","none"),"Use the dashboard.",403)
            cookies=SimpleCookie(h.headers.get("Cookie",""))
            token=cookies[ADMIN_COOKIE].value if ADMIN_COOKIE in cookies else ""
            if h.command=="GET" and path=="session":
                return h.send_payload(200,dict(claimed=bool(self.live),signedIn=self.valid(token)))
            require(h.command=="POST","Use POST.",405)
            if path=="login":
                b=h.read_json()
                require(isinstance(b,dict))
                new=self.authenticate(b)
                return h.send_payload(200,{"ok":True},admin=new)
            require(self.valid(token),"Sign in to KeithSPN Admin again.",401)
            if path=="logout":
                with self.store.connect() as db:db.execute("DELETE FROM admin_sessions WHERE proof=?",(self.session(token),))
                return h.send_payload(200,{"ok":True},admin="")
            b=h.read_json()
            require(isinstance(b,dict))
            if path=="password":
                self.rotate(b)
                return h.send_payload(200,{"ok":True},admin="")
            if path=="settings":data=self.info()
            elif path=="diagnostics":data=self.diagnostic()
            elif path in ("draft","restore","link","publish"):data=self.mutate(path,b)
            elif path=="games":data=self.games(b)
            elif path=="simulate":data=self.simulate(b)
            elif path=="learn":
                require(not self.app.demo and isinstance(b.get("url"),str) and apple.apple_id(b["url"]),
                        "Use a current Apple Sports or Apple TV event link.")
                try:data=self.app.apple.learn(b["url"])
                except (apple.AppleUnavailable,ValueError):raise Invalid("Apple could not confirm this game.")
                if self.app.scan:self.app.scan.retry_unmatched(data["sport"])
            elif path=="retry":data=self.retry(b)
            elif path=="invite":data=self.offer(b)
            elif path=="clear":
                with self.store.connect() as db:
                    db.execute("DELETE FROM invites")
                    db.execute("DELETE FROM reports")
                data=self.diagnostic()
            else:raise Invalid("Unknown action.",404)
            return h.send_payload(200,data)
        except Invalid as exc:
            return h.send_payload(exc.status,{"error":exc.message})
