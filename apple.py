"""Household Apple event index. Match schedule facts, never construct an event ID."""
from __future__ import annotations
import html, json, re, threading, time, unicodedata
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, quote
from urllib.request import Request, build_opener, HTTPRedirectHandler

from feeds import norm, parse_iso, ALL_SPORTS as SPORTS

SPORT_NAMES = {"all":"All sports", "nfl":"NFL", "hockey":"NHL", "collegeFootball":"College football",
               "collegeBasketball":"College basketball", "collegeHockey":"College hockey",
               "cycling":"Road cycling", "golf":"Golf", "tennis":"Grand Slam tennis"}
DIRECTORY = json.loads(Path(__file__).with_name("apple-teams.json").read_text(encoding="utf-8"))
EVENT = r"umc\.cse\.[a-z0-9]{10,64}"
TV = re.compile(r"https://tv\.apple\.com/us/sporting-event/([a-zA-Z0-9._~-]{1,240})/(" + EVENT + r")")
TEAM = re.compile(r"umc\.cst\.[a-z0-9]{10,64}")
OTHER = re.compile(r"\b(final|postponed|cancelled|canceled|suspended|completed|delayed)\b",re.I)

class AppleUnavailable(Exception):
    pass

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

def public_page(url):
    # Destinations are reconstructed from checked IDs. Never forward auth or share queries.
    parsed=urlsplit(url)
    if parsed.scheme!="https" or parsed.netloc not in ("sports.apple.com","tv.apple.com"):
        raise AppleUnavailable()
    try:
        req=Request(url,headers={"Accept-Language":"en-US,en;q=0.9","Accept":"text/html",
                                 "User-Agent":"KeithSPN/3.0 personal sports guide"})
        with build_opener(NoRedirect()).open(req,timeout=12) as r:
            data=r.read(4_000_001)
            if r.status!=200 or len(data)>4_000_000:raise AppleUnavailable()
            return data.decode("utf-8")
    except Exception as exc:
        raise AppleUnavailable() from exc

def apple_id(raw):
    if not isinstance(raw,str) or len(raw)>4096:return None
    base=re.split(r"[?#]",raw.strip(),1)[0]
    m=re.fullmatch("https://sports[.]apple[.]com/event/("+EVENT+")",base)
    if m:return m[1]
    m=TV.fullmatch(base)
    if m and m[1] not in (".",".."):return m[2]
    return None

def sport_of(e):
    return next((v for v in e["categories"] if v in SPORTS),"")

def sport_from_apple(r):
    league=norm(r.get("leagueAbbreviation") or "")
    name=norm(r.get("leagueName") or "")
    sport=norm(r.get("sportName") or "")
    for key, labels in [("nba",("nba","nationalbasketballassociation")), ("wnba",("wnba","womensnationalbasketballassociation")),
                        ("mlb",("mlb","majorleaguebaseball")), ("mls",("mls","majorleaguesoccer")),
                        ("epl",("epl","premierleague","englishpremierleague"))]:
        if name in labels or league in labels:return key
    if "nfl" in (league,name):return "nfl"
    if "nhl" in (league,name):return "hockey"
    if "tennis" in sport or league in ("atp","wta"):return "tennis"
    if "golf" in sport or league in ("pga","lpga","pgatour","lpgatour"):return "golf"
    if "cycling" in sport or "cycling" in name:return "cycling"
    if not any(x in name+league for x in ("ncaa","college","ncaaf","ncaab","ncaaw","ncaam","cfb","cbb","fbs","fcs")):return None
    for term,tag in [("basketball","collegeBasketball"),("hockey","collegeHockey"),("football","collegeFootball")]:
        if term in sport or term in name:return tag
    return None

def gender(text):
    n=norm(text)
    if "women" in n or n.startswith(("ncaaw","wcbb","wbb","wcha","wcbk")):return "w"
    if "men" in n or n.startswith(("ncaam","mcbb","mbb","cbk")):return "m"
    return ""

# Different teams at a school can use the very same display name. Keep their
# Apple identifiers and alternate spellings scoped to the correct competition.
def team_scope(sport,league):
    return sport+":"+gender(league) if sport in ("collegeBasketball","collegeHockey") else sport

ALTERNATE_TEAM_NAMES={
    "collegeFootball":(("Army Black Knights","Army West Point Black Knights"),),
    "collegeBasketball:w":(("LSU Tigers","LSU Lady Tigers"),),
    "collegeBasketball:m":(("Cleary University Cougars","Cleary Cougars"),
                           ("McDaniel Green Terror","McDaniel College Green Terror")),
}
def team_names(e,side):
    name=norm(side)
    for pair in ALTERNATE_TEAM_NAMES.get(team_scope(sport_of(e),e["league"]),()):
        aliases={norm(x) for x in pair}
        if name in aliases:return aliases
    return {name}

def slug(value):
    s=unicodedata.normalize("NFKD",value.casefold()).encode("ascii","ignore").decode()
    return re.sub("[^a-z0-9]+","-",s.replace(".","").replace("'","").replace("&","")).strip("-")[:175]

def parts(e):
    title=e["title"]
    tag=sport_of(e)
    if tag=="tennis":title=title.split(" · ")[-1]
    if tag.startswith("college") and title.startswith("Wisconsin · "):title=title.replace(" · "," vs. ",1)
    sides=re.split(r"\s+(?:at|@|vs\.?|versus)\s+",title,flags=re.I)
    return [re.sub(r"^(?:#\d+|\(\d+\))\s*","",x.strip()) for x in sides] if len(sides)==2 else []

def parse_event(page,event_id):
    m=re.search(r'<script\b[^>]*\bid="serialized-server-data"[^>]*>(.*?)</script>',page,re.S)
    if not m:raise AppleUnavailable()
    try:
        rows=[v["data"]["eventResource"] for v in json.loads(m[1])["data"]
              if isinstance(v,dict) and isinstance(v.get("data"),dict) and v["data"].get("eventResource")]
        if len(rows)!=1:raise AppleUnavailable()
        r=rows[0]
        tag=sport_from_apple(r)
        url=r["url"]
        if not tag or r["id"]!=event_id or not TV.fullmatch(url) or apple_id(url)!=event_id:
            raise AppleUnavailable()
        clock=r["eventTime"]
        stamp=int(clock["gameKickOffStartTime"])//1000
        if not 1_000_000_000<stamp<5_000_000_000:raise AppleUnavailable()
        league=(r.get("leagueAbbreviation") or "")+" "+(r.get("leagueName") or "")
        sides=[]
        for c in (r.get("competitors") or [])[:4]:
            name=c.get("name") or c.get("displayName") or ""
            if not name:continue
            names=[name]
            if tag.startswith("college"):
                if c.get("shortName"):names.append(c["shortName"])
                nick=c.get("nickname","")
                if nick and name.endswith(" "+nick):names.append(name[:-len(nick)-1])
                if c.get("location"):names.append(c["location"])
            sides.append({"name":name[:160],"aliases":[norm(n) for n in names if n],
                          "team":c["id"] if TEAM.fullmatch(c.get("id") or "") else "",
                          "home":c.get("isHome")})
        live=clock.get("liveBadgeTime") or {}
        return dict(id=event_id,url=url,title=r["title"][:300],sport=tag,league=league[:160],
                    stamp=stamp,teams=sides,gender=gender(league),ended=r.get("finalClockScore") is not None,
                    begins=int(live.get("startTime") or 0)//1000,ends=int(live.get("endTime") or 0)//1000)
    except (ValueError,IndexError,KeyError,TypeError,AttributeError,OverflowError) as exc:
        raise AppleUnavailable() from exc

def matches(e,r,zone):
    tag=sport_of(e)
    if r["sport"]!=tag or datetime.fromtimestamp(r["stamp"],zone).date().isoformat()!=e["day"]:return False
    dt=parse_iso(e.get("startUTC"))
    if dt and e.get("timeKind")=="start" and abs(dt.timestamp()-r["stamp"])>=60:return False
    if tag in ("collegeHockey","collegeBasketball"):
        sex=gender(e["league"])
        if not sex or r["gender"]!=sex:return False
    if tag in ("golf","cycling"):
        # Do not turn a whole tournament or race into a guessed round or stage.
        if tag=="golf" and ("lpga" in norm(e["league"]))!=("lpga" in norm(r["league"])):return False
        if tag=="golf":
            from broadcast import tour_match
            if tour_match(e,r["title"],r["league"]):return True
        return bool(norm(e["title"])) and norm(e["title"])==norm(r["title"])
    if not dt or e.get("timeKind")!="start":return False
    sides=parts(e)
    if len(sides)!=2 or len(r["teams"])!=2:return False
    a,b=map(norm,sides)
    if not a or not b or a==b:return False
    if tag=="tennis":
        tournament=norm(e["title"].split(" · ")[0])
        if not tournament or tournament not in norm(r["title"]+" "+r["league"]):return False
    ordered=re.search(r"\s(?:at|@)\s",e["title"],re.I)
    away,home=(team_names(e,s) for s in sides)
    if away & home:return False
    for left,right in (r["teams"],r["teams"][::-1]):
        if away.intersection(left["aliases"]) and home.intersection(right["aliases"]):
            if ordered and (left["home"] is not False or right["home"] is not True):return False
            return True
    return False

def urls(page):
    return list(dict.fromkeys(m[0] for m in TV.finditer(html.unescape(page.replace("\\/","/")))))[:150]

def likely(e,url):
    label=norm(TV.fullmatch(url)[1])
    names=parts(e)
    if names:return all(any(n and n in label for n in team_names(e,x)) for x in names)
    if sport_of(e)=="golf":
        return norm(e["title"].split(" · ")[0]) in label
    return label==norm(e["title"])

def team_url(name,key):
    if not TEAM.fullmatch(key) or not slug(name):raise AppleUnavailable()
    return "https://tv.apple.com/us/team/"+slug(name)+"/"+key


class AppleIndex:
    """Single household. Persist only checked public event metadata and team IDs."""
    def __init__(self,store,zone,fetch=public_page):
        self.store,self.zone,self.fetch=store,zone,fetch
        self.lock=threading.Lock()
        self.pages=OrderedDict()
        self.recent=OrderedDict()
        with store.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS apple_events (id TEXT PRIMARY KEY, sport TEXT, stamp INTEGER, checked REAL, body TEXT)")
            db.execute("CREATE INDEX IF NOT EXISTS apple_by_start ON apple_events(sport,stamp)")
            db.execute("CREATE TABLE IF NOT EXISTS apple_teams (sport TEXT, name TEXT, team TEXT, title TEXT, PRIMARY KEY(sport,name,team))")
            db.execute("DELETE FROM apple_events WHERE stamp<?",(time.time()-45*86400,))

    def links(self,url):
        with self.lock:
            cached=self.pages.get(url)
            if cached and time.monotonic()-cached[0]<240:
                if cached[1] is None:raise AppleUnavailable()
                return cached[1]
        try:page=self.fetch(url)
        except AppleUnavailable:
            # Many unmatched events can share one failed league listing.
            # Cool it down briefly rather than hitting it for every game.
            with self.lock:
                self.pages[url]=(time.monotonic(),None)
                if len(self.pages)>640:self.pages.popitem(last=False)
            raise
        if url.startswith("https://tv.apple.com/ca/team/"):
            # Use Canadian listings only to discover a candidate ID. record()
            # still requires the US event resource and its canonical US URL.
            page=page.replace("\\/","/").replace("https://tv.apple.com/ca/sporting-event/",
                                               "https://tv.apple.com/us/sporting-event/")
        found=urls(page)
        with self.lock:
            self.pages[url]=(time.monotonic(),found)
            if len(self.pages)>640:self.pages.popitem(last=False)
        return found

    def record(self,key):
        if not re.fullmatch(EVENT,key):raise AppleUnavailable()
        with self.store.connect() as db:
            row=db.execute("SELECT checked,body FROM apple_events WHERE id=?",(key,)).fetchone()
        if row and time.time()-row[0]<90:return json.loads(row[1])
        r=parse_event(self.fetch("https://sports.apple.com/event/"+key+"?l=en-us"),key)
        with self.store.connect() as db:
            db.execute("INSERT OR REPLACE INTO apple_events VALUES(?,?,?,?,?)",
                       (key,r["sport"],r["stamp"],time.time(),json.dumps(r)))
            for t in r["teams"]:
                if not t["team"]:continue
                for alias in t["aliases"]:
                    db.execute("INSERT OR REPLACE INTO apple_teams VALUES(?,?,?,?)",
                               (team_scope(r["sport"],r["league"]),alias,t["team"],t["name"]))
        return r

    def learn(self,url):
        key=apple_id(url)
        if not key:raise ValueError("Invalid Apple event link")
        r=self.record(key)
        with self.lock:self.recent.clear();self.pages.clear()
        return {"title":r["title"],"sport":r["sport"],"day":datetime.fromtimestamp(r["stamp"],self.zone).date().isoformat()}

    def known(self,e):
        dt=datetime.fromisoformat(e["day"]).replace(tzinfo=self.zone)
        with self.store.connect() as db:
            rows=db.execute("SELECT body FROM apple_events WHERE sport=? AND stamp BETWEEN ? AND ?",
                            (sport_of(e),dt.timestamp(),dt.timestamp()+90000))
            return [r for (body,) in rows if matches(e,r:=json.loads(body),self.zone)]

    def team_pages(self,e):
        tag=sport_of(e)
        scope=team_scope(tag,e["league"])
        teams=DIRECTORY.get(scope,{})
        result=[]
        with self.store.connect() as db:
            sides=parts(e)
            if tag=="collegeBasketball":sides.reverse()
            for side in sides:
                keys=team_names(e,side)
                for name,key in teams.items():
                    if norm(name) in keys or (name=="Wisconsin Badgers" and "wisconsin" in keys):result.append(team_url(name,key))
                for k in sorted(keys):
                    for name,key in db.execute("SELECT title,team FROM apple_teams WHERE sport=? AND name=? LIMIT 3",(scope,k)):
                        result.append(team_url(name,key))
        return list(dict.fromkeys(result))[:4]

    def indexes(self,e):
        tag=sport_of(e)
        scope=team_scope(tag,e["league"])
        if tag in ("nba","wnba","mlb","mls","epl") and not self.team_pages(e):
            for side in parts(e)[:1]:
                yield "https://tv.apple.com/us/search?term="+quote(side,safe="")
        if tag in ("golf","tennis","cycling"):
            # Search per tournament, not once per player or round. Only event
            # IDs from Apple may be considered; never launch a search page.
            name=e["title"].split(" · ")[0].split(" – Stage ")[0]
            yield "https://tv.apple.com/us/search?term="+quote(name,safe="")
        if tag in ("collegeBasketball","collegeHockey"):
            # Apple's related games are league-specific. Start from a current
            # event or a rolling team schedule, never a fixed game or a date.
            with self.store.connect() as db:
                rows=db.execute("SELECT body FROM apple_events WHERE sport=? AND stamp>? ORDER BY stamp LIMIT 48",
                                (tag,time.time()-4*3600)).fetchall()
            for (body,) in rows:
                row=json.loads(body)
                if row.get("gender")==gender(e["league"]):
                    yield row["url"]
                    break
            teams=DIRECTORY.get(scope,{})
            if tag=="collegeHockey":return
            anchors={"m":("Duquesne Dukes","Kentucky Wildcats"),"w":("LSU Lady Tigers","Duke Blue Devils")}
            for name in anchors.get(gender(e["league"]),()):
                if name not in teams:continue
                try:links=self.links(team_url(name,teams[name]))
                except AppleUnavailable:continue
                if links:
                    yield links[0]
                    break
            return
        # Follow a current league listing to its related games, even if neither
        # team of this particular matchup is known to the household yet.
        with self.store.connect() as db:
            roots=[json.loads(x[0])["url"] for x in db.execute(
                "SELECT body FROM apple_events WHERE sport=? AND stamp>? ORDER BY stamp LIMIT 2",
                (tag,time.time()-4*3600))]
            sample=db.execute("SELECT title,team FROM apple_teams WHERE sport=? LIMIT 2",(tag,)).fetchall()
        yield from roots
        if not roots:
            for name,key in (sample or list(DIRECTORY.get(tag,{}).items())[:2]):
                for link in self.links(team_url(name,key))[:1]:yield link
        if tag not in ("hockey","nfl"):yield "https://tv.apple.com/us/sports"

    def candidates(self,e):
        for raw in [e.get("appleHint"),e.get("sourceURL")]:
            key=apple_id(raw)
            if key:yield key
        teams=self.team_pages(e)
        for page in teams:
            try:options=self.links(page)
            except AppleUnavailable:continue
            for option in options:
                if likely(e,option):yield apple_id(option)
        if sport_of(e)=="hockey":
            for page in teams:
                try:options=self.links(page.replace("/us/team/","/ca/team/",1))
                except AppleUnavailable:continue
                for option in options:
                    if likely(e,option):yield apple_id(option)
        for page in self.indexes(e):
            try:options=self.links(page)
            except AppleUnavailable:continue
            for option in options:
                if likely(e,option):yield apple_id(option)

    @staticmethod
    def fingerprint(e):
        return (e["id"],sport_of(e),e["league"],e["title"],e["day"],e.get("startUTC"),e.get("timeKind"),e.get("appleHint"))

    def find(self,e):
        tag=sport_of(e)
        if not tag or (tag not in ("golf","cycling") and (not parts(e) or not e.get("startUTC"))):
            return None,"details"
        rows=self.known(e)
        if len(rows)>1:return None,"ambiguous"
        if rows:
            r=self.record(rows[0]["id"])
            return (r,"ready") if matches(e,r,self.zone) else (None,"changed")
        seen=set()
        failed=False
        for key in self.candidates(e):
            if not key or key in seen:continue
            seen.add(key)
            if len(seen)>5:break
            try:r=self.record(key)
            except AppleUnavailable:
                failed=True
                continue
            if matches(e,r,self.zone):return r,"ready"
        return None,"unavailable" if failed else "missing"

    def resolve(self,e):
        key=self.fingerprint(e)
        try:r,state=self.find(e)
        except AppleUnavailable:r,state=None,"unavailable"
        with self.lock:
            self.recent[key]=(time.monotonic(),state,r["url"] if r else None)
            if len(self.recent)>800:self.recent.popitem(last=False)
        output={"eventID":e["id"],"day":e["day"],"startUTC":e.get("startUTC"),"title":e["title"],
                "status":state,"live":False}
        if r:
            now=time.time()
            output.update(appleTVURL=r["url"],appleEventID=r["id"],
                          live=bool(not r["ended"] and r["begins"] and r["stamp"]<=now
                                    and r["begins"]<=now<r["ends"] and not OTHER.search(e.get("status",""))))
        return output

    def annotate(self,events):
        # No Internet access on the schedule path. Never save client-provided
        # match results. A live launch must re-check the association.
        out=[]
        for e in events:
            item={k:v for k,v in e.items() if k not in ("appleHint","schoolNames","stageStream")}
            f=self.fingerprint(e)
            with self.lock:
                when,state,link=self.recent.get(f,(0,None,None))
                if time.monotonic()-when>300:state=None
            if state:item["appleStatus"]=state
            if state=="ready" and link:item["appleTVURL"]=link
            out.append(item)
        return out
