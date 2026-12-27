"""Schedule normalization. The feed records listings, never subscription entitlement."""
from __future__ import annotations
from datetime import datetime, date, timedelta, timezone
from zoneinfo import ZoneInfo
from html.parser import HTMLParser
from urllib.parse import urlencode, urlsplit, urlunsplit, parse_qsl, urljoin
from urllib.request import Request, urlopen
import json, re, unicodedata, hashlib, os, threading, time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed

MAX_BYTES = 4_000_000
ESPN_ROOT = "https://site.api.espn.com/apis/site/v2/sports/"
UW_URL = "https://uwbadgers.com/coverage"
ROAD_CALENDARS = {
    2026: "https://calendar.google.com/calendar/ical/5c9dc1a627cf55f1653d17573c2df58075d949559ec87e484b0cf90fa78bbf6d%40group.calendar.google.com/public/basic.ics",
    2027: "https://calendar.google.com/calendar/ical/9c88845985f0a95cdd218aef71b8968d7e7045d4310fe254aa0388746bf8f34d%40group.calendar.google.com/public/basic.ics",
}
ZONE = ZoneInfo("America/Phoenix")
SPORTS = {"nfl", "collegeFootball", "hockey", "collegeBasketball", "collegeHockey", "cycling", "golf", "tennis"}
# Keep the legacy Wisconsin tag for older saved entries and source reconciliation.
EXTRAS = {
    "nba": ("NBA", "basketball/nba"),
    "wnba": ("WNBA", "basketball/wnba"),
    "mlb": ("MLB", "baseball/mlb"),
    "mls": ("MLS", "soccer/usa.1"),
    "epl": ("Premier League", "soccer/eng.1"),
}
ALL_SPORTS = SPORTS | set(EXTRAS) | {"custom"}
CATEGORIES = ALL_SPORTS | {"wisconsin"}
SOURCES = ("ESPN", "Wisconsin Athletics", "NHL official schedule", "CBS Sports", "FBSchedules",
           "NFL.com", "The Inner Ring", "The Racing Draft", "FloBikes", "NBC Sports",
           "Sports Media Watch", "Golf major dates", "Grand Slam dates", "Supplemental broadcast listings")
_PUBLIC_CACHE = OrderedDict()
_CACHE_LOCK = threading.Lock()
_CACHE_LIMIT = 48_000_000

def _public_source(url):
    return url.startswith((ESPN_ROOT, "https://www.cbssports.com/", "https://www.nbcsports.com/",
        "https://www.flobikes.com/", "https://www.sportsmediawatch.com/", "https://cyclecitizens.cc/",
        "https://api-web.nhle.com/", "https://fbschedules.com/")) or url==UW_URL or url in ROAD_CALENDARS.values()

def sport_event(event):
    """Upgrade old records on read, preserving IDs and any explicit team markers."""
    e=dict(event)
    tags=list(e["categories"])
    league=norm(e["league"])
    if "wisconsin" in tags or "college" in league:
        if "basketball" in league: tags.append("collegeBasketball")
        elif "hockey" in league: tags.append("collegeHockey")
        elif "football" in league: tags.append("collegeFootball")
    if any(tag in tags for tag in ("collegeFootball","collegeBasketball","collegeHockey")):
        if re.search(r"\bWisconsin(?: Badgers)?(?=\s*(?:$|vs\.?\s|at\s|@|[·(]))",e["title"],re.I) or "wisconsinbadgers" in norm(e["title"]):
            tags.append("wisconsin")
    e["categories"]=list(dict.fromkeys(tags))
    if "wisconsin" in tags: e["featured"]=True
    if "hockey" in tags and "canadiens" in norm(e["title"]): e["featured"]=True
    return e

def norm(value):
    s = unicodedata.normalize("NFKD", str(value).casefold())
    return "".join(c for c in s if c.isalnum() or c == "+")

def unique(values):
    out = []
    seen = set()
    for v in values:
        v = str(v).strip()
        key = norm(v)
        if key and key not in seen:
            out.append(v); seen.add(key)
    return out

def iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

def parse_iso(value):
    if not value: return None
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return result if result.tzinfo else None
    except (ValueError, TypeError):
        return None

def download(url, token=None):
    # Adjacent dates reuse calendars, guide pages and overlapping scoreboards.
    # Keep these briefly in memory. Never cache private feed responses here.
    public=not token and _public_source(url)
    if public:
        with _CACHE_LOCK:
            item=_PUBLIC_CACHE.get(url)
            if item and time.monotonic()-item[0]<30:
                _PUBLIC_CACHE.move_to_end(url)
                return item[1].decode("utf-8-sig",errors="replace")
    headers = {"User-Agent": "KeithSPN/0.2.5 (personal schedule guide)", "Accept": "*/*"}
    if token: headers["Authorization"] = "Bearer " + token
    with urlopen(Request(url, headers=headers), timeout=12) as response:
        limit=16_000_000 if url.startswith(ESPN_ROOT) else MAX_BYTES
        raw = response.read(limit + 1)
        if len(raw) > limit: raise ValueError("source response exceeds size limit")
        if public:
            with _CACHE_LOCK:
                _PUBLIC_CACHE[url]=(time.monotonic(),raw)
                _PUBLIC_CACHE.move_to_end(url)
                while len(_PUBLIC_CACHE)>128 or sum(len(entry[1]) for entry in _PUBLIC_CACHE.values())>_CACHE_LIMIT:
                    _PUBLIC_CACHE.popitem(last=False)
        return raw.decode("utf-8-sig", errors="replace")

def build_event(id, title, league, categories, day, start, broadcasts, source, source_url,
                status="Scheduled", featured=False, listed_services=None, time_kind=None):
    return {
        "id": str(id), "title": str(title).strip(), "league": str(league),
        "categories": list(dict.fromkeys(categories)), "day": day.isoformat(),
        "startUTC": iso(start) if start else None, "timeKind": time_kind or ("start" if start else "unknown"),
        "broadcasts": unique(broadcasts), "listedServices": unique(listed_services or []),
        "sourceName": source, "sourceURL": source_url, "status": status, "featured": bool(featured)
    }

def is_wisconsin(teams):
    return any(norm(t.get("displayName","")) == "wisconsinbadgers" or norm(t.get("location","")) == "wisconsin" for t in teams)

def is_habs(teams):
    return any(norm(t.get("displayName","")) == "montrealcanadiens" or
               (norm(t.get("location","")) == "montreal" and norm(t.get("name","")) == "canadiens") for t in teams)

# The NFL's published Christmas schedule is available immediately, even while
# the daily scoreboard is loading. UTC keeps the evening game on the right day.
NFL_CHRISTMAS_URL = "https://www.nfl.com/news/christmas-netflix-2026-nfl-schedule-release"
NFL_CHRISTMAS = (
    # ESPN game ID, full matchup, kickoff UTC, U.S. network per NFL.com.
    ("401873141", "Green Bay Packers at Chicago Bears", "2026-12-25T18:00:00Z", "Netflix"),
    ("401873142", "Buffalo Bills at Denver Broncos", "2026-12-25T21:30:00Z", "Netflix"),
    ("401873143", "Los Angeles Rams at Seattle Seahawks", "2026-12-26T01:15:00Z", "FOX"),
)

def published_nfl(zone):
    rows=[]
    for game_id,title,stamp,channel in NFL_CHRISTMAS:
        start=parse_iso(stamp)
        day=start.astimezone(zone).date()
        # Share the live feed ID so saving before the refresh never creates a duplicate.
        rows.append(build_event("espn:football/nfl:"+game_id,title,"NFL",["nfl"],day,start,[channel],
                                "NFL.com Christmas schedule",NFL_CHRISTMAS_URL,
                                listed_services=["Netflix"] if channel=="Netflix" else []))
    return rows

def espn_parse(payload, day, zone, league, category, path, source_url, wisconsin_only=False):
    if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
        raise ValueError("scoreboard response format not recognized")
    events = []
    for event in payload["events"]:
        if not isinstance(event, dict): continue
        comp = (event.get("competitions") or [{}])[0]
        if not isinstance(comp, dict): continue
        dt = parse_iso(comp.get("date") or event.get("date"))
        if not dt or dt.astimezone(zone).date() != day: continue
        teams = [c.get("team",{}) for c in comp.get("competitors",[]) if isinstance(c,dict) and isinstance(c.get("team"),dict)]
        uw = is_wisconsin(teams)
        if wisconsin_only and not uw: continue
        categories = [category]
        if uw and "wisconsin" not in categories: categories.append("wisconsin")
        status = (event.get("status") or comp.get("status") or {}).get("type",{})
        status_name = status.get("description") or status.get("shortDetail") or "Scheduled"
        broadcaster_names = []
        for b in comp.get("broadcasts",[]):
            if isinstance(b,dict):
                broadcaster_names.extend(n for n in b.get("names",[]) if isinstance(n,str))
        for b in comp.get("geoBroadcasts",[]):
            if not isinstance(b,dict): continue
            if category=="nfl" and str(b.get("region") or "us").lower() not in ("us","usa"): continue
            media_type = b.get("type") or {}
            if "radio" in str(media_type.get("shortName","")).lower(): continue
            name = (b.get("media") or {}).get("shortName")
            if isinstance(name,str): broadcaster_names.append(name)
        broadcast = comp.get("broadcast")
        if isinstance(broadcast,str): broadcaster_names.append(broadcast)
        has_time = comp.get("timeValid", event.get("timeValid", True)) is not False and "tbd" not in status_name.lower()
        title = event.get("name") or event.get("shortName")
        if category=="nfl":
            sides={c.get("homeAway"):(c.get("team") or {}).get("displayName")
                   for c in comp.get("competitors",[]) if isinstance(c,dict) and isinstance(c.get("team"),dict)}
            if sides.get("away") and sides.get("home"):
                title=sides["away"]+" at "+sides["home"]
        if not title or not event.get("id"): continue
        links = event.get("links") or []
        detail_url = next((l.get("href") for l in links if isinstance(l,dict) and isinstance(l.get("href"),str)
                           and l["href"].startswith("https://")), source_url)
        # ESPN channel labels aren't a proof that a streaming account can play it.
        apps = ["Peacock" for n in broadcaster_names if norm(n) == "peacock"]
        if any(norm(n) == "espn+" for n in broadcaster_names): apps.append("ESPN")
        if category=="nfl":
            streams={"netflix":"Netflix","primevideo":"Prime Video","amazonprimevideo":"Prime Video"}
            apps.extend(streams[norm(n)] for n in broadcaster_names if norm(n) in streams)
        entry=build_event("espn:"+path+":"+str(event["id"]), title, league, categories, day,
                                  dt if has_time else None, broadcaster_names, "ESPN scoreboard",
                                  detail_url, status_name, uw or is_habs(teams), apps)
        if category in ("collegeHockey","collegeBasketball"):
            # ESPN Watch uses school names, while the scoreboard adds mascots.
            entry["schoolNames"]=[[str(t["displayName"]), *unique(t[k] for k in ("location","shortDisplayName") if t.get(k))]
                                  for t in teams if t.get("displayName")]
        if category=="collegeFootball": entry["_footballTeams"]=[team_options(t) for t in teams]
        elif league=="NHL": entry["_nhlTeams"]=nhl_pair_from_espn(teams)
        events.append(entry)
    return events

class EventBatch(list):
    """Successful records plus a warning when some individual requests failed."""
    def __init__(self, rows=(), failures=()):
        super().__init__(rows)
        self.failures=tuple(failures)

def espn_request_days(day,zone):
    # ESPN's scoreboard accepts single YYYYMMDD dates, not a date range.
    # Cover both Eastern and UTC day boundaries so a late Arizona game
    # isn't lost just because it starts after midnight elsewhere.
    first=datetime.combine(day,datetime.min.time(),tzinfo=zone)
    end=datetime.combine(day+timedelta(days=1),datetime.min.time(),tzinfo=zone)-timedelta(microseconds=1)
    days={day}
    for source_zone in (ZoneInfo("America/New_York"),timezone.utc):
        left=first.astimezone(source_zone).date();right=end.astimezone(source_zone).date()
        while left<=right:
            days.add(left);left+=timedelta(days=1)
    return [day]+sorted(days-{day})

def espn(day, zone, league, category, path, groups=None, wisconsin_only=False):
    collected={};failures=[];successful=0
    for request_day in espn_request_days(day,zone):
        params={"dates":request_day.strftime("%Y%m%d"),"limit":500}
        if groups is not None:params["groups"]=groups
        url=ESPN_ROOT+path+"/scoreboard?"+urlencode(params)
        try:
            rows=espn_parse(json.loads(download(url)),day,zone,league,category,path,"https://www.espn.com/",wisconsin_only)
            successful+=1
            for event in rows:
                old=collected.get(event["id"])
                if old:
                    old["broadcasts"]=unique(old["broadcasts"]+event["broadcasts"])
                    old["listedServices"]=unique(old["listedServices"]+event["listedServices"])
                else:collected[event["id"]]=event
        except Exception as exc:
            failures.append(exc)
    if not successful and failures:raise failures[0]
    # Retain data from successful dates if a neighboring request fails.
    return EventBatch(collected.values(),[type(exc).__name__ for exc in failures])

# Additional, independent TV-schedule sources. These are public webpages, not
# guaranteed APIs. Parse dated schedule tables, and fail visibly if markup changes.
FBS_BOWL_URL = "https://fbschedules.com/college-football-bowl-schedule/"
CBS_FOOTBALL_URL = "https://www.cbssports.com/college-football/schedule/"
EASTERN = ZoneInfo("America/New_York")
DATE_HEADING = re.compile(r"^(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\s+([A-Za-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})$", re.I)

def schedule_heading(s):
    match = DATE_HEADING.fullmatch(" ".join(s.split()))
    if not match: return None
    for fmt in ("%B %d %Y", "%b %d %Y"):
        try: return datetime.strptime(" ".join(match.groups()), fmt).date()
        except ValueError: pass
    return None

class FootballTables(HTMLParser):
    """Retain dated tables, including dates in captions or single-cell rows."""
    def __init__(self,date_parser=schedule_heading):
        super().__init__(convert_charrefs=True)
        self.date_parser=date_parser
        self.day = None; self.rows = []; self.level = 0
        self.row = None; self.cell = None; self.skip = 0
        self.block = None; self.block_text = []
    def handle_starttag(self, tag, attrs):
        if tag in ("script","style"): self.skip += 1; return
        if self.skip: return
        if tag == "table": self.level += 1
        elif tag == "tr" and self.level == 1: self.row = CoverageRow()
        elif tag == "a" and self.row is not None and self.cell is not None:
            url=dict(attrs).get("href") or ""
            if BIG_TEN_STREAM.fullmatch(url):self.row.streams.add(url)
        elif tag in ("th","td") and self.level == 1 and self.row is not None: self.cell = []
        elif self.cell is not None and tag in ("br","div","p","span","li"):
            self.cell.append("\n" if tag != "span" else " ")
        elif self.cell is None and tag in ("h1","h2","h3","h4","h5","h6","caption"):
            self.block = tag; self.block_text = []
    def handle_endtag(self, tag):
        if tag in ("script","style"): self.skip = max(0,self.skip-1); return
        if self.skip: return
        if self.block == tag:
            d = self.date_parser(" ".join(self.block_text))
            if d: self.day = d
            self.block = None
        if tag in ("th","td") and self.cell is not None and self.row is not None:
            self.row.append("".join(self.cell).strip()); self.cell = None
        elif tag == "tr" and self.level == 1 and self.row is not None:
            nonblank = [c for c in self.row if c.strip()]
            if len(nonblank) == 1 and self.date_parser(nonblank[0]):
                self.day = self.date_parser(nonblank[0])
            else: self.rows.append((self.day, self.row))
            self.row = None
        elif tag == "table" and self.level:
            self.level -= 1
        elif self.cell is not None and tag in ("div","p","li"):
            self.cell.append("\n")
        elif self.cell is not None and tag in ("span","a"): self.cell.append(" ")
    def handle_data(self, data):
        if self.skip: return
        if self.cell is not None: self.cell.append(data)
        elif self.block is not None: self.block_text.append(data)
        else:
            d = self.date_parser(data)
            if d: self.day = d

TEAM_ALIASES = {
    "pitt":"pittsburgh","cmichigan":"centralmichigan","wmichigan":"westernmichigan",
    "emichigan":"easternmichigan","nillinois":"northernillinois","ntexas":"northtexas",
    "ndakotastate":"northdakotastate","sdakotastate":"southdakotastate",
    "miamifl":"miami","miamifla":"miami","miamioh":"miamiohio",
    "connecticut":"uconn","massachusetts":"umass",
    "jmu":"jamesmadison","brighamyoung":"byu","centralflorida":"ucf",
    "southerncalifornia":"usc","louisianastate":"lsu","texaschristian":"tcu",
}
def football_team(value):
    s = " ".join(str(value).split()).strip()
    s = re.sub(r"^(?:(?:No\.?\s*|#)?\(?\d{1,2}\)?\s+)", "", s, flags=re.I)
    s = re.sub(r"\bSt\.(?=\s|$)", "State", s)
    key = norm(s)
    return TEAM_ALIASES.get(key,key)

def team_options(team):
    return sorted({football_team(team.get(key)) for key in ("location","displayName","shortDisplayName","abbreviation")
                   if team.get(key)} - {""})

def football_pair(e):
    return e.get("_footballTeams", [])

def same_football_game(a,b):
    aa,bb=football_pair(a),football_pair(b)
    if len(aa)!=2 or len(bb)!=2: return False
    if not ((set(aa[0]) & set(bb[0]) and set(aa[1]) & set(bb[1])) or
            (set(aa[0]) & set(bb[1]) and set(aa[1]) & set(bb[0]))): return False
    x,y=parse_iso(a["startUTC"]),parse_iso(b["startUTC"])
    return not (x and y) or abs((x-y).total_seconds()) <= 900

def compact(value):
    return " ".join(value.split())

def split_bowl_teams(value):
    # The bowl name and matchup are often on separate lines or links.
    for line in value.splitlines()[::-1]:
        line=compact(line)
        if re.search(r"\s+(?:vs\.?|at)\s+",line,re.I):
            value=line; break
    else: value=compact(value)
    value=re.sub(r"^.*?\b(?:Bowl(?: Game)?|CFP First Round|CFP National Championship|Playoff First Round)\s*[-–:]?\s+(?=\S)", "", value, flags=re.I)
    names=re.split(r"\s+(?:vs\.?|at)\s+",value,maxsplit=1,flags=re.I)
    return [compact(x) for x in names] if len(names)==2 else []

def eastern_listing(value, day):
    value=compact(value)
    # Only parse displayed clock times, not final scores or ticket times.
    match=re.search(r"(?<!\d)(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\.?(?:\s+(?:ET|EST|EDT))?\b",value,re.I)
    start=None
    if match:
        hour=int(match[1]); minute=int(match[2] or 0)
        if 1<=hour<=12 and 0<=minute<=59:
            start=datetime(day.year,day.month,day.day,hour%12+(12 if match[3].lower()=="p" else 0),minute,tzinfo=EASTERN)
        tail=value[match.end():]
    elif re.search(r"\b(?:TBA|TBD)\b",value,re.I):
        tail=re.sub(r"^.*?\b(?:TBA|TBD)\b", "", value, flags=re.I)
    else: return None,[],False
    # Extract TV/stream names without treating a ticket or score as a network.
    networks=re.findall(r"(?<![\w+])(?:ESPN(?:\+|[23U]| Deportes)?|ABC|CBS(?: Sports Network)?|CBSSN|FOX(?: Sports [12])?|FS[12]|NBC|Peacock|BTN|Big Ten Network|B1G\+|SEC(?: Network|N)\+?|ACC(?: Network|N)\+?|(?:The )?CW|TNT|TBS|truTV|HBO Max|Max|Paramount\+|Disney\+|NFL Network|FloSports|FloFootball)(?![\w+])",tail,re.I)
    aliases={"cbssn":"CBS Sports Network","cw":"The CW","foxsports1":"FS1","foxsports2":"FS2","secn":"SEC Network","accn":"ACC Network"}
    return start,unique([aliases.get(norm(n),n) for n in networks]),True

def parse_football_table(html, day, zone, source, url, bowl=False):
    p=FootballTables(); p.feed(html)
    found=[]; recognized=False; cols=None
    for date_label, row in p.rows:
        labels=[norm(c) for c in row]
        if bowl:
            if "bowl" in labels and any("time" in x and "tv" in x for x in labels):
                cols=(labels.index("bowl"),next(i for i,v in enumerate(labels) if "time" in v and "tv" in v)); recognized=True; continue
        elif "away" in labels and "home" in labels and any("time" in x for x in labels):
            cols=(labels.index("away"),labels.index("home"),next(i for i,v in enumerate(labels) if "time" in v)); recognized=True; continue
        if not cols or not date_label or len(row)<=max(cols): continue
        if not day-timedelta(days=1)<=date_label<=day+timedelta(days=1): continue
        names=split_bowl_teams(row[cols[0]]) if bowl else [compact(row[cols[0]]),compact(row[cols[1]])]
        if len(names)!=2 or not all(names) or max(map(len,names))>100: continue
        dt,networks,valid=eastern_listing(row[cols[-1]],date_label)
        if not valid: continue
        # ET dates can shift to the previous Arizona date for overnight games.
        if (dt.astimezone(zone).date() if dt else date_label)!=day: continue
        team_keys=[football_team(name) for name in names]
        if not all(team_keys) or team_keys[0]==team_keys[1]: continue
        featured="wisconsin" in team_keys
        cats=["collegeFootball"]+(["wisconsin"] if featured else [])
        digest=hashlib.sha256(("|".join(sorted(team_keys))+"|"+day.isoformat()).encode()).hexdigest()[:24]
        event=build_event("football:"+digest, " vs. ".join(names), "College football",cats,day,dt,networks,source,url,featured=featured)
        event["_footballTeams"]=[[key] for key in team_keys]
        found.append(event)
    if not recognized: raise ValueError("dated football schedule tables not found")
    return found

def cbs_football(day, zone):
    # The landing page carries the current schedule. For other regular-season
    # dates, try the verified season/week URL pattern, not a guessed date on a row.
    if day.month in (8,9,10,11):
        year=day.year
        sept1=date(year,9,1)
        labor=sept1+timedelta(days=(7-sept1.weekday())%7)
        week1=labor-timedelta(days=7)
        week=max(1,min(15,(day-week1).days//7+1)) if day>=week1 else 1
        url=CBS_FOOTBALL_URL+f"FBS/{year}/regular/{week}/"
    else: url=CBS_FOOTBALL_URL
    return parse_football_table(download(url),day,zone,"CBS Sports",url)

def fbs_bowls(day,zone):
    return parse_football_table(download(FBS_BOWL_URL),day,zone,"FBSchedules bowl schedule",FBS_BOWL_URL,True)


# Independent NHL schedules. League API times are UTC; explicitly filter its
# broadcast metadata to U.S. networks. Regional access remains unconfirmed.
NHL_SCHEDULE_URL="https://api-web.nhle.com/v1/schedule/"
CBS_NHL_URL="https://www.cbssports.com/nhl/schedule/"
NHL_TEAMS={
 "ANA":"Anaheim Ducks","BOS":"Boston Bruins","BUF":"Buffalo Sabres","CAR":"Carolina Hurricanes",
 "CBJ":"Columbus Blue Jackets","CGY":"Calgary Flames","CHI":"Chicago Blackhawks","COL":"Colorado Avalanche",
 "DAL":"Dallas Stars","DET":"Detroit Red Wings","EDM":"Edmonton Oilers","FLA":"Florida Panthers",
 "LAK":"Los Angeles Kings","MIN":"Minnesota Wild","MTL":"Montreal Canadiens","NJD":"New Jersey Devils",
 "NSH":"Nashville Predators","NYI":"New York Islanders","NYR":"New York Rangers","OTT":"Ottawa Senators",
 "PHI":"Philadelphia Flyers","PIT":"Pittsburgh Penguins","SEA":"Seattle Kraken","SJS":"San Jose Sharks",
 "STL":"St. Louis Blues","TBL":"Tampa Bay Lightning","TOR":"Toronto Maple Leafs","UTA":"Utah Mammoth",
 "VAN":"Vancouver Canucks","VGK":"Vegas Golden Knights","WPG":"Winnipeg Jets","WSH":"Washington Capitals",
}
NHL_ALIASES={norm(v):k for k,v in NHL_TEAMS.items()}
NHL_ALIASES.update({norm(k):k for k in NHL_TEAMS})
NHL_ALIASES.update({norm(k):v for k,v in {
 "Anaheim":"ANA","Boston":"BOS","Buffalo":"BUF","Carolina":"CAR","Columbus":"CBJ","Calgary":"CGY",
 "Chicago":"CHI","Colorado":"COL","Dallas":"DAL","Detroit":"DET","Edmonton":"EDM","Florida":"FLA",
 "Los Angeles":"LAK","LA":"LAK","Minnesota":"MIN","Montreal":"MTL","MON":"MTL","Canadiens":"MTL",
 "New Jersey":"NJD","NJ":"NJD","Nashville":"NSH","NY Islanders":"NYI","NY Rangers":"NYR","Islanders":"NYI",
 "Rangers":"NYR","Ottawa":"OTT","Philadelphia":"PHI","Pittsburgh":"PIT","Seattle":"SEA",
 "San Jose":"SJS","SJ":"SJS","St Louis":"STL","Tampa Bay":"TBL","TB":"TBL","Toronto":"TOR",
 "Utah":"UTA","Utah Hockey Club":"UTA","Vancouver":"VAN","Vegas":"VGK","Winnipeg":"WPG","Washington":"WSH"
}.items()})
def nhl_team_key(*values):
    for value in values:
        if isinstance(value,str) and norm(value) in NHL_ALIASES: return NHL_ALIASES[norm(value)]
    return ""

def nhl_pair_from_espn(teams):
    return sorted(k for t in teams if (k:=nhl_team_key(t.get("displayName"),t.get("location"),t.get("shortDisplayName"),t.get("abbreviation"))))

def nhl_broadcasts(networks):
    aliases={"esp+":"ESPN+","espnplus":"ESPN+","nhln":"NHL Network","espn":"ESPN"}
    return unique([aliases.get(norm(n),n) for n in networks if isinstance(n,str) and n.strip()])

def parse_nhl(payload, day, zone):
    if not isinstance(payload,dict) or not isinstance(payload.get("gameWeek"),list): raise ValueError("NHL schedule format changed")
    results=[]
    for section in payload["gameWeek"]:
        if not isinstance(section,dict) or not isinstance(section.get("games"),list): continue
        for game in section["games"]:
            if not isinstance(game,dict) or not game.get("id"): continue
            start=parse_iso(game.get("startTimeUTC"))
            if not start or start.astimezone(zone).date()!=day: continue
            away,home=game.get("awayTeam") or {},game.get("homeTeam") or {}
            a,b=nhl_team_key(away.get("abbrev")),nhl_team_key(home.get("abbrev"))
            if not a or not b: continue
            networks=nhl_broadcasts([item.get("network") for item in game.get("tvBroadcasts") or [] if isinstance(item,dict) and item.get("countryCode")=="US"])
            services=["ESPN"] if any(norm(n)=="espn+" for n in networks) else []
            state=game.get("gameScheduleState","OK")
            game_state=game.get("gameState")
            status={"PPD":"Postponed","CNCL":"Cancelled","TBD":"Time TBD"}.get(state,{"LIVE":"In progress","FINAL":"Final","OFF":"Final"}.get(game_state,"Scheduled"))
            event=build_event("nhl:"+str(game["id"]),NHL_TEAMS[a]+" at "+NHL_TEAMS[b],"NHL",["hockey"],day,start,networks,"NHL official schedule","https://www.nhl.com/schedule",status, "MTL" in (a,b),services)
            event["_nhlTeams"]=sorted([a,b]);results.append(event)
    return results

def nhl_schedule(day,zone):
    # Request a whole league week containing the Arizona day and the following UTC date.
    return parse_nhl(json.loads(download(NHL_SCHEDULE_URL+(day-timedelta(days=1)).isoformat())),day,zone)

def parse_cbs_nhl(html,day,zone,url):
    parser=FootballTables();parser.feed(html)
    result=[];cols=None;recognized=False
    for date_label,row in parser.rows:
        labels=[norm(x) for x in row]
        if "away" in labels and "home" in labels and any("time" in x for x in labels):
            recognized=True;cols=(labels.index("away"),labels.index("home"),next(i for i,x in enumerate(labels) if "time" in x));continue
        if not cols or not date_label or len(row)<=max(cols):continue
        a,b=nhl_team_key(compact(row[cols[0]])),nhl_team_key(compact(row[cols[1]]))
        if not a or not b:continue
        time,networks,valid=eastern_listing(row[cols[2]],date_label)
        if not valid or (time.astimezone(zone).date() if time else date_label)!=day:continue
        # CBS uses ESP+ for ESPN+. Record it only when the listing says so.
        if re.search(r"(?<!\w)ESP\+(?!\w)",row[cols[2]],re.I):networks=unique(networks+["ESPN+"])
        teams=sorted([a,b]);key=day.isoformat()+":"+":".join(teams)
        e=build_event("nhl-cbs:"+key,NHL_TEAMS[a]+" at "+NHL_TEAMS[b],"NHL",["hockey"],day,time,networks,"CBS Sports NHL",url,featured="MTL" in teams,
                      listed_services=["ESPN"] if "ESPN+" in networks else [])
        e["_nhlTeams"]=teams;result.append(e)
    if not recognized:
        # Explicit empty-day message; other malformed/blocked pages are errors.
        if re.search(r"no (?:games|schedule)(?: are)? (?:scheduled|at this time)",html,re.I):return []
        raise ValueError("CBS NHL schedule table not found")
    return result

def cbs_nhl(day,zone):
    url=CBS_NHL_URL+day.strftime("%Y%m%d")+"/"
    return parse_cbs_nhl(download(url),day,zone,url)

def same_nhl_game(a,b):
    x,y=a.get("_nhlTeams"),b.get("_nhlTeams")
    if not x or len(x)!=2 or x!=y:return False
    p,q=parse_iso(a["startUTC"]),parse_iso(b["startUTC"])
    return not (p and q) or abs((p-q).total_seconds())<=1800


BIG_TEN_STREAM = re.compile(r"https://www[.]bigtenplus[.]com/en-int/livestream/[a-z0-9-]{1,200}/[0-9]{1,15}")
BIG_TEN_NAMES = {"b1g+","bigten+","bigtenplus","b1gplus"}

def big_ten_event(event):
    return any(norm(n) in BIG_TEN_NAMES for n in event.get("broadcasts",[]))

class CoverageRow(list):
    def __init__(self):
        super().__init__()
        self.streams=set()
        self.airings=set()

class CoverageTable(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables=[]; self.table=None; self.level=0; self.row=None; self.cell=None
    def handle_starttag(self, tag, attrs):
        if tag == "table":
            if self.level == 0: self.table = []
            self.level += 1
        elif tag == "tr" and self.level == 1: self.row = CoverageRow()
        elif tag == "a" and self.row is not None and self.cell is not None:
            url=dict(attrs).get("href") or ""
            if BIG_TEN_STREAM.fullmatch(url):self.row.streams.add(url)
            if url.startswith(("https://www.peacocktv.com/watch/playback/event/","https://www.nbc.com/watch/cycling/")):
                self.row.airings.add(url.split("?",1)[0])
        elif tag in ("td","th") and self.row is not None: self.cell = []
        elif tag == "br" and self.cell is not None: self.cell.append(" ")
    def handle_endtag(self,tag):
        if tag in ("td","th") and self.cell is not None and self.row is not None:
            self.row.append(" ".join("".join(self.cell).split())); self.cell=None
        elif tag == "tr" and self.row is not None:
            if self.table is not None: self.table.append(self.row)
            self.row=None
        elif tag == "table" and self.level:
            self.level -= 1
            if self.level==0 and self.table is not None:
                self.tables.append(self.table); self.table=None
    def handle_data(self,data):
        if self.cell is not None: self.cell.append(data)

UW_SPORTS = {
    "football":"College football",
    "mensbasketball":"Men’s college basketball",
    "womensbasketball":"Women’s college basketball",
    "menshockey":"Men’s college hockey",
    "womenshockey":"Women’s college hockey"
}
def uw_date(label, requested):
    # Coverage page groups rows by weekday and month/day, sometimes with year.
    s = label.strip()
    s = re.sub(r"^(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\s+","",s,flags=re.I)
    for pattern in ("%B %d, %Y","%B %d %Y","%b %d, %Y","%B %d","%b %d"):
        try:
            parsed = datetime.strptime(s,pattern)
            if "%Y" in pattern: return parsed.date()
            options = []
            for year in (requested.year-1,requested.year,requested.year+1):
                try: options.append(date(year,parsed.month,parsed.day))
                except ValueError: pass
            return min(options, key=lambda value: abs((value-requested).days))
        except ValueError: pass
    return None

def uw_time(label, game_day):
    s = re.sub(r"\.","",label.lower()).replace("central time","").replace(" ct","").strip()
    if any(x in s for x in ("tba","tbd","to be","all day")): return None
    m = re.search(r"(\d{1,2})(?::(\d{2}))?\s*([ap])m",s)
    if not m: return None
    h=int(m[1]); minute=int(m[2] or 0)
    if not 1<=h<=12 or not 0<=minute<=59: return None
    h=h%12 + (12 if m[3]=="p" else 0)
    return datetime(game_day.year,game_day.month,game_day.day,h,minute,tzinfo=ZoneInfo("America/Chicago"))

def parse_uw(html, day, zone):
    parser=CoverageTable(); parser.feed(html)
    table=None; columns={}
    for candidate in parser.tables:
        for idx,row in enumerate(candidate):
            labels=[norm(v) for v in row]
            if all(k in labels for k in ("time","sport","opponent","tv")):
                table=candidate[idx+1:]; columns={k:labels.index(k) for k in ("time","sport","opponent","tv")}; break
        if table is not None: break
    if table is None: raise ValueError("Wisconsin live-events table not found")
    found=[]; game_day=None
    for row in table:
        nonblank=[x for x in row if x.strip()]
        if len(nonblank)==1:
            maybe=uw_date(nonblank[0],day)
            if maybe: game_day=maybe
            continue
        if not game_day or len(row)<=max(columns.values()): continue
        sport=norm(row[columns["sport"]]); league=UW_SPORTS.get(sport)
        if not league: continue
        opponent=row[columns["opponent"]]
        if not opponent: continue
        dt=uw_time(row[columns["time"]],game_day)
        local_day=dt.astimezone(zone).date() if dt else game_day
        if local_day != day: continue
        raw_tv=row[columns["tv"]]
        networks=[] if not raw_tv or norm(raw_tv) in ("tba","tbd","na") else [raw_tv]
        categories=["wisconsin"] + (["collegeFootball"] if sport=="football" else [])
        title="Wisconsin · "+opponent
        id="uw:"+sport+":"+game_day.isoformat()+":"+hashlib.sha256(opponent.encode()).hexdigest()[:12]
        found.append(build_event(id,title,league,categories,day,dt,networks,"Wisconsin Athletics",
                                 UW_URL,featured=True,listed_services=["Peacock"] if "peacock" in raw_tv.lower() else []))
        if len(row.streams)==1 and big_ten_event(found[-1]) and dt:
            found[-1]["bigTenURL"]=next(iter(row.streams))
    return found

def same_uw_game(event,uw):
    if not uw.get("startUTC") or uw["startUTC"]!=event.get("startUTC") or norm(uw["league"])!=norm(event["league"]):
        return False
    if uw["id"]==event["id"] and uw["title"]==event["title"]:return True
    sides=re.split(r"\s+(?:at|vs[.]?|@)\s+",event["title"],flags=re.I)
    if len(sides)!=2:return False
    school=norm(re.sub(r"^(?:#?\d+(?:/#?\d+)?\s+)","",uw["title"].split(" · ",1)[-1]))
    if not school:return False
    # A short school name such as Michigan cannot safely match Michigan State.
    for home,other in (sides,sides[::-1]):
        if norm(home) not in {"wisconsin","wisconsinbadgers"}:continue
        if norm(other)==school:return True
        # Old saves only have the display title. Require an entire nickname.
        words=other.split()
        if len(words)>1 and norm(" ".join(words[:-1]))==school and norm(words[-1]) not in ("state","college","tech","university"):
            return True
    return False

def lookup_big_ten(event,zone):
    # Resolve an old save from the public Wisconsin table. Never fetch a URL
    # supplied by a client or accept a different game in the same tournament.
    if not big_ten_event(event) or "wisconsin" not in event["categories"] or not event.get("startUTC"):
        return None
    day=date.fromisoformat(event["day"])
    matches=[]
    for uw in parse_uw(download(UW_URL),day,zone):
        if uw.get("bigTenURL") and same_uw_game(event,uw):matches.append(uw["bigTenURL"])
    return matches[0] if len(matches)==1 else None

def ics_properties(text):
    unfolded=re.sub(r"\r?\n[ \t]","",text)
    current=None
    for line in unfolded.splitlines():
        if line.upper()=="BEGIN:VEVENT": current={}
        elif line.upper()=="END:VEVENT":
            if current is not None: yield current
            current=None
        elif current is not None and ":" in line:
            key,val=line.split(":",1)
            parts=key.split(";")
            base=parts[0].upper()
            params={}
            for p in parts[1:]:
                if "=" in p:
                    a,b=p.split("=",1);params[a.upper()]=b.strip('"')
            current[base]=(val,params)

def ics_text(s):
    return re.sub(r"\\([nN,;\\])",lambda m: " " if m[1].lower()=="n" else m[1],s).strip()

def ics_date(prop):
    if not prop: return None,None
    val,params=prop
    try:
        if len(val)==8 or params.get("VALUE")=="DATE": return datetime.strptime(val[:8],"%Y%m%d").date(),None
        if val.endswith("Z"):
            dt=datetime.strptime(val,"%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        elif params.get("TZID"):
            dt=datetime.strptime(val,"%Y%m%dT%H%M%S").replace(tzinfo=ZoneInfo(params["TZID"]))
        else:
            # Floating calendar time: date is useful, but not a defensible Arizona time.
            return datetime.strptime(val[:8],"%Y%m%d").date(),None
        return dt.date(),dt
    except (ValueError,KeyError): return None,None

def parse_ics(text, day, zone, source, url):
    if "BEGIN:VCALENDAR" not in text.upper(): raise ValueError("calendar format not recognized")
    events=[]
    for item in ics_properties(text):
        # This parser handles ordinary race dates and multi-day ranges, not recurrence expansion.
        if "RRULE" in item or norm(item.get("STATUS",("",{}))[0])=="cancelled": continue
        title=ics_text(item.get("SUMMARY",("",{}))[0])
        if not title: continue
        start_day, dt=ics_date(item.get("DTSTART"))
        if not start_day: continue
        end_day,_=ics_date(item.get("DTEND"))
        if dt:
            if dt.astimezone(zone).date()!=day: continue
        elif not (start_day<=day<(end_day or start_day+timedelta(days=1))): continue
        uid=item.get("UID",(title,{}))[0]
        key=hashlib.sha256(uid.encode()).hexdigest()[:20]
        event_url=item.get("URL",("",{}))[0]
        if not event_url.startswith("https://"): event_url=url
        events.append(build_event("cycling:"+norm(source)+":"+key+":"+day.isoformat(),title,"Professional road cycling",
                                  ["cycling"],day,dt,[],source,event_url,"Race calendar",False,[],
                                  "start" if dt else "raceDate"))
    return events

def road_calendar(day, zone, neighbors=False):
    url=ROAD_CALENDARS.get(day.year)
    if not url: raise ValueError("Road calendar for requested year not configured")
    raw=download(url)
    result=parse_ics(raw,day,zone,"The Inner Ring","https://inrng.com/calendar/")
    if neighbors:
        for offset in (-1,1):
            adjacent=day+timedelta(days=offset)
            for e in parse_ics(raw,adjacent,zone,"The Inner Ring","https://inrng.com/calendar/"):
                e["_roadNeighbor"]=True;result.append(e)
    return result

# U.S. road cycling watch guide: The Racing Draft publishes race-level rights,
# NBC publishes stage-level air times, and Sports Media Watch lists TV times.
# Do not infer daily airtimes from a race-level rights listing.
RACING_DRAFT_ROOT="https://cyclecitizens.cc/pages/racing-"
NBC_TOUR_URL="https://www.nbcsports.com/cycling/tour-de-france"
SMW_CYCLING_URL="https://www.sportsmediawatch.com/tv-schedules/cycling-tv-schedule/"
CYCLING_SERVICES={"peacock":"Peacock","hbomax":"HBO Max","max":"HBO Max","flobikes":"FloBikes","espn+":"ESPN","paramount+":"Paramount+"}
SERVICE_PATTERN=r"Peacock|HBO\s+Max|FloBikes|ESPN\+|Paramount\+|NBCSN|NBC|USA Network|TNT|TBS|truTV|CBS Sports Network|CBS"
NON_ROAD=re.compile(r"\b(?:cyclo[ -]?cross|mountain bik(?:e|ing)|mtb|bmx|gravel|track cycling|downhill|superprestige|x2o|ethias cross|exact cross)\b",re.I)
ROAD_ALIASES={
 "rondevanvlaanderen":"tourofflanders","tourofflanders":"tourofflanders",
 "milanosanremo":"milansanremo","milansanremo":"milansanremo","sanremo":"milansanremo",
 "omloophetnieuwsblad":"omloophetnieuwsblad","omloopnieuwsblad":"omloophetnieuwsblad",
 "lavuelta":"vueltaaespana","vuelta":"vueltaaespana",
 "criteriumdudauphine":"tourauvergnerhonealpes","tourdeauvergnerhonealpes":"tourauvergnerhonealpes",
 "santostourdownunder":"tourdownunder","tourofthebasquecountry":"itzuliabasquecountry",
 "tourdebasquecountry":"itzuliabasquecountry","tourofpoland":"tourdepologne",
 "giroditaliadonne":"giroditalia","girodonnaitalia":"giroditalia"
}
def road_key(title):
    s=unicodedata.normalize("NFKD",str(title)).casefold()
    s="".join(c for c in s if not unicodedata.combining(c))
    female=bool(re.search(r"\b(?:women(?:'s|s)?|femmes?|feminin\w*|femenin\w*|donne|ladies|wwt|w-pro|we)\b",s))
    s=re.sub(r"\b(?:women(?:'s|s)?|femmes?|feminin\w*|femenin\w*|donne|ladies|men(?:'s|s)?)\b"," ",s)
    s=re.sub(r"\b(?:19|20)\d{2}\b|\b[12]\.(?:uwt|wwt|w-pro|pro|1|2)\b|\b(?:uci|worldtour|world tour|proseries|wwt|w-pro)\b"," ",s)
    s=re.sub(r"\([a-z]{2,3}\)|\[[a-z]{2,3}\]"," ",s)
    s=re.sub(r"\b(?:stage|etappe|etapa)\s*\d+.*$"," ",s)
    s=re.sub(r"\b(?:zwift|avec zwift|santos)\b"," ",s)
    s=re.sub(r"\s+(?:fra|ita|bel|esp|aus|ned|sui|ger|uae|por|gbr|nor|den|pol|can|usa|chn|jpn|slo|aut|cze|gre|tur)\s*$"," ",s)
    key=norm(s)
    return ROAD_ALIASES.get(key,key)+(":women" if female else ":men")

def cycling_networks(value):
    found=re.findall(r"(?<![\w+])(?:"+SERVICE_PATTERN+r")(?![\w+])",value,re.I)
    aliases={norm(n):n for n in ["Peacock","HBO Max","FloBikes","ESPN+","Paramount+","NBCSN","NBC","USA Network","TNT","TBS","truTV","CBS Sports Network","CBS"]}
    return unique([aliases.get(norm(n),n) for n in found])

def cycling_service_names(networks):
    return unique([CYCLING_SERVICES[norm(n)] for n in networks if norm(n) in CYCLING_SERVICES])

class RaceLinks(HTMLParser):
    """Visible link text with text offsets, avoiding embedded scripts and ads."""
    def __init__(self):
        super().__init__(convert_charrefs=True);self.parts=[];self.length=0;self.links=[];self.anchor=None;self.skip=0
    def add(self,s):
        self.parts.append(s);self.length+=len(s)
    def handle_starttag(self,tag,attrs):
        if tag in ("script","style"):self.skip+=1;return
        if self.skip:return
        if tag=="a":
            self.anchor=(dict(attrs).get("href",""),self.length)
        elif tag in ("div","p","h2","h3","li","br","section","span","time"):self.add(" ")
    def handle_endtag(self,tag):
        if tag in ("script","style"):self.skip=max(0,self.skip-1);return
        if self.skip:return
        if tag=="a" and self.anchor:
            self.links.append((self.anchor[0],self.anchor[1],self.length));self.anchor=None;self.add(" ")
        elif tag in ("div","p","h2","h3","li","section","span","time"):self.add(" ")
    def handle_data(self,data):
        if not self.skip:self.add(data)

MONTH_DATE=re.compile(r"([A-Za-z]{3,9})\.?\s+(\d{1,2})")
def month_day(value,year):
    value=compact(value)
    m=MONTH_DATE.fullmatch(value)
    if not m:return None
    for fmt in ("%b %d %Y","%B %d %Y"):
        try:return datetime.strptime(" ".join(m.groups())+" "+str(year),fmt).date()
        except ValueError:pass
    return None

def parse_racing_draft(html,day,zone,url):
    parser=RaceLinks();parser.feed(html);content="".join(parser.parts)
    if not re.search(r"racing draft",content,re.I):raise ValueError("Race guide format not recognized")
    year=day.year;valid=[]
    for href,begin,end in parser.links:
        link=urljoin(url,href);path=urlsplit(link)
        title=compact(content[begin:end])
        if path.scheme!="https" or path.hostname!="cyclecitizens.cc" or not re.fullmatch(r"/pages/racing/[^/]+-"+str(year),path.path):continue
        if not title or title.casefold() in ("where to watch","see the highlights","watch","view race"):continue
        valid.append((link,title,begin,end))
    found=[];recognized=False
    for i,(link,title,begin,end) in enumerate(valid):
        stop=valid[i+1][2] if i+1<len(valid) else min(len(content),end+350)
        tail=compact(content[end:min(stop,end+350)])
        m=re.match(r"^\s*[·•|–-]?\s*([A-Za-z]{3,9}\.?\s+\d{1,2})(?:\s+(?:to|–|-)\s+([A-Za-z]{3,9}\.?\s+\d{1,2}))?",tail,re.I)
        if not m:continue
        first=month_day(m[1],year);last=month_day(m[2],year) if m[2] else first
        if not first or not last or last<first:continue
        recognized=True
        if not first<=day<=last or NON_ROAD.search(title):continue
        # The season page lists the rights holder, not a promised daily live time.
        rights=re.search(r"\b(?:aired\s+on|on)\s+(Peacock|HBO\s+Max|FloBikes|ESPN\+|Paramount\+)(?=\s|$)",tail[m.end():],re.I)
        networks=cycling_networks(rights[1]) if rights else []
        key=road_key(title)
        ident=hashlib.sha256((key+":"+day.isoformat()).encode()).hexdigest()[:24]
        e=build_event("cycling-guide:"+ident,title,"Professional road cycling",["cycling"],day,None,networks,"The Racing Draft (US rights)",link,
                      "Broadcast time TBD" if networks else "US broadcast TBD",False,cycling_service_names(networks),"raceDate")
        e["_roadKey"]=key;found.append(e)
    if not recognized:raise ValueError("Race dates not recognized on season page")
    return found

def racing_draft(day,zone,neighbors=False):
    url=RACING_DRAFT_ROOT+str(day.year)
    raw=download(url)
    result=parse_racing_draft(raw,day,zone,url)
    if neighbors:
        for offset in (-1,1):
            adjacent=day+timedelta(days=offset)
            if adjacent.year!=day.year:continue
            for e in parse_racing_draft(raw,adjacent,zone,url):
                e["_roadNeighbor"]=True;result.append(e)
    return result

def cycling_eastern_time(value, day):
    m=re.search(r"(?<!\d)(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\.?",value,re.I)
    if not m:return None
    h,minute=int(m[1]),int(m[2] or 0)
    if not 1<=h<=12 or not 0<=minute<=59:return None
    return datetime(day.year,day.month,day.day,h%12+(12 if m[3].lower()=="p" else 0),minute,tzinfo=EASTERN)

def make_cycling_tv(title,day,start,networks,source,url,road_title=None):
    ident=hashlib.sha256((norm(title)+":"+iso(start)+":"+source).encode()).hexdigest()[:24]
    e=build_event("cycling-tv:"+ident,title,"Professional road cycling",["cycling"],day,start,networks,source,url,
                  "Broadcast scheduled",False,cycling_service_names(networks),"broadcast")
    if road_title:e["_roadKey"]=road_key(road_title)
    else:e["_rawCyclingTV"]=title
    return e

def parse_nbc_tour(html,day,zone,url=NBC_TOUR_URL):
    p=CoverageTable();p.feed(html);found=[];recognized=False
    for table in p.tables:
        columns=None
        for row in table:
            labels=[norm(c) for c in row]
            if "race" in labels and "datetime" in labels and "watchstream" in labels:
                columns=(labels.index("race"),labels.index("datetime"),labels.index("watchstream"));recognized=True;continue
            if not columns or len(row)<=max(columns):continue
            stage=compact(row[columns[0]])
            if not re.fullmatch(r"Stage\s+\d{1,2}",stage,re.I):continue
            stamp=row[columns[1]]
            date_match=re.search(r"(?<!\d)(\d{1,2})/(\d{1,2})/(\d{2,4})(?!\d)",stamp)
            if not date_match or not re.search(r"\b(?:ET|EST|EDT)\b",stamp,re.I):continue
            try:
                y=int(date_match[3]);source_day=date(y+2000 if y<100 else y,int(date_match[1]),int(date_match[2]))
            except ValueError:continue
            start=cycling_eastern_time(stamp[date_match.end():],source_day)
            if not start or start.astimezone(zone).date()!=day:continue
            networks=cycling_networks(row[columns[2]])
            if not networks:continue
            found.append(make_cycling_tv("Tour de France – "+stage,day,start,networks,"NBC Sports (stage airtime)",url,"Tour de France"))
            if len(row.airings)==1:found[-1]["stageStream"]=next(iter(row.airings))
    if not recognized:
        # NBC shows no table before publication some seasons, not a fabricated time.
        if re.search(r"there are no available events",html,re.I):return []
        raise ValueError("NBC Tour de France schedule table not found")
    return found

def nbc_tour(day,zone):
    return parse_nbc_tour(download(NBC_TOUR_URL),day,zone)

def smw_heading(s,year,reference):
    s=re.sub(r"\s+\d+\s+games?\s*$","",compact(s),flags=re.I)
    full=schedule_heading(s)
    if full:return full
    # Resolve relative date labels against the actual U.S. Eastern date, not
    # the date Keith selected or the server's local timezone.
    if s.lower()=="today":return reference
    if s.lower()=="tomorrow":return reference+timedelta(days=1)
    m=re.fullmatch(r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\s+([A-Za-z]+\.?\s+\d{1,2})",s,re.I)
    if not m:return None
    return month_day(m[1],year)

def parse_smw_cycling(html,day,zone,url=SMW_CYCLING_URL,reference=None):
    # Year is stated in the page's schedule header; never assign a month/day
    # from an old season to the currently selected year.
    p=RaceLinks();p.feed(html);visible=compact("".join(p.parts))
    match=re.search(r"Cycling TV Schedule\s+(20\d{2})",visible,re.I)
    if not match:raise ValueError("Cycling TV schedule season not recognized")
    year=int(match[1]);reference=reference or datetime.now(EASTERN).date()
    tab=FootballTables(date_parser=lambda s:smw_heading(s,year,reference));tab.feed(html)
    found=[];recognized=False;cols=None
    for date_label,row in tab.rows:
        labels=[norm(c) for c in row]
        if "time" in labels and ("gametv" in labels or "game" in labels):
            cols=(labels.index("time"),labels.index("gametv") if "gametv" in labels else labels.index("game"));recognized=True;continue
        if not cols or not date_label or len(row)<=max(cols):continue
        start=cycling_eastern_time(row[cols[0]],date_label)
        if not start or start.astimezone(zone).date()!=day:continue
        title=compact(row[cols[1]])
        if not title or NON_ROAD.search(title):continue
        networks=cycling_networks(title)
        if not networks:continue
        # SMW carries other cycling disciplines too; only emit a row after
        # matching it to a known ROAD race from the official calendar/guide.
        e=make_cycling_tv(title[:220],day,start,networks,"Sports Media Watch (airtime)",url)
        found.append(e)
    if not recognized:
        if "No more upcoming games" in visible:return []
        raise ValueError("Cycling TV listing table not found")
    return found

def smw_cycling(day,zone):
    return parse_smw_cycling(download(SMW_CYCLING_URL),day,zone)

FLO_WATCH_URL="https://www.flobikes.com/watch"
def parse_flo_watch(html,day,zone,url=FLO_WATCH_URL,reference=None):
    p=RaceLinks();p.feed(html);visible=compact("".join(p.parts))
    # The public watch list includes Canada-only events too. These candidate
    # times are used ONLY when a separate U.S. guide lists FloBikes for the race.
    heading=re.search(r"Live\s*(?:&|and)\s*Upcoming",visible,re.I)
    if not heading:raise ValueError("FloBikes upcoming list not found")
    section=visible[heading.end():]
    stop=re.search(r"Full Race Replays|Latest Replays|Featured Replays",section,re.I)
    if stop:section=section[:stop.start()]
    reference=reference or datetime.now(EASTERN).date()
    entries=re.split(r"\bUpcoming\b",section,flags=re.I)[1:]
    found=[]
    for row in entries[:80]:
        # Require an explicit Eastern clock label. Multi-day spans with just one
        # time do not describe every stage, so they are not imported.
        m=re.match(r"\s*(Today|Tomorrow|[A-Za-z]{3,9}\.?\s+\d{1,2})(?:,?\s+(20\d{2}))?\s*[,·|–-]?\s*(\d{1,2}:\d{2}\s*[AP]\.?M\.?)\s+(EST|EDT|ET)\s+(.*)",row,re.I)
        if not m:continue
        if m[1].lower()=="today":source_day=reference
        elif m[1].lower()=="tomorrow":source_day=reference+timedelta(days=1)
        else:
            source_day=month_day(m[1],int(m[2]) if m[2] else reference.year)
            if source_day and not m[2] and source_day<reference-timedelta(days=7):
                source_day=month_day(m[1],reference.year+1)
        if not source_day:continue
        start=cycling_eastern_time(m[3],source_day)
        if not start or start.astimezone(zone).date()!=day:continue
        title=re.split(r"\b(?:Watch Now|Start Streaming|View All|Live Now)\b",m[5],maxsplit=1,flags=re.I)[0].strip(" ·-")
        if not title or NON_ROAD.search(title):continue
        e=make_cycling_tv(title[:220],day,start,["FloBikes"],"FloBikes (airtime)",url)
        e["_needsUSFlo"]=True;found.append(e)
    return found

def flo_watch(day,zone):
    return parse_flo_watch(download(FLO_WATCH_URL),day,zone)


def road_title_matches(raw,key):
    # Preserve women's vs men's identities, even when the race names coincide.
    if NON_ROAD.search(raw):return False
    s=norm(raw)
    name,gender=key.rsplit(":",1)
    raw_gender=road_key(raw).rsplit(":",1)[-1]
    if gender!=raw_gender:return False
    aliases=[name]+[a for a,b in ROAD_ALIASES.items() if b==name]
    return any(len(n)>=5 and n in s for n in aliases)

def merge_road_events(events,calendar_available=False):
    """Enrich day-level road race records with US rights and actual airtimes.
    Preserve calendar identifiers for already-saved races where possible."""
    calendar=[];guide=[];timed=[];adjacent=[]
    for e in events:
        if "cycling" not in e["categories"] or not e["id"].startswith(("cycling:","cycling-guide:","cycling-tv:")):continue
        if e.get("_roadNeighbor"):
            e=dict(e);e["_roadKey"]=e.get("_roadKey") or road_key(e["title"]);adjacent.append(e);continue
        if e["id"].startswith("cycling-tv:"):timed.append(dict(e))
        elif e["id"].startswith("cycling-guide:"):guide.append(dict(e))
        else:
            e=dict(e);e["_roadKey"]=road_key(e["title"]);calendar.append(e)
    base=calendar[:]
    for e in guide:
        match=next((x for x in base if x["_roadKey"]==e["_roadKey"]),None)
        if match:
            if e["broadcasts"]:
                match["broadcasts"]=unique(match["broadcasts"]+e["broadcasts"])
                match["listedServices"]=unique(match["listedServices"]+e["listedServices"])
                match["status"]="Broadcast time TBD" if not match["startUTC"] else "Race start listed; airtime TBD"
                match["sourceName"]+=" + "+e["sourceName"];match["sourceURL"]=e["sourceURL"]
        elif not calendar_available or e["listedServices"]:base.append(e)
    # Official stage tables beat secondary TV listings. Don't assign a
    # race-level service to an individual stage unless its airtime row does.
    us_flo_keys={x["_roadKey"] for x in base+adjacent if "FloBikes" in x["listedServices"]}
    timed.sort(key=lambda e:(not e["sourceName"].startswith("NBC Sports"),e["startUTC"] or ""))
    for e in timed:
        key=e.get("_roadKey")
        if not key:
            candidates={x["_roadKey"] for x in base if road_title_matches(e.get("_rawCyclingTV",""),x["_roadKey"])}
            if not candidates:candidates={x["_roadKey"] for x in adjacent if road_title_matches(e.get("_rawCyclingTV",""),x["_roadKey"])}
            if len(candidates)!=1:continue
            key=candidates.pop();e["_roadKey"]=key
            original=next(x for x in base+adjacent if x["_roadKey"]==key)
            if e.get("_needsUSFlo") and key not in us_flo_keys:continue
            stage=re.search(r"\bStage\s+\d{1,2}\b",e["title"],re.I)
            e["title"]=original["title"]+(" – "+stage[0] if stage else "")
        match=next((x for x in base if x["_roadKey"]==key and x["timeKind"]!="broadcast"),None)
        if match:
            # Same persistent calendar ID; now represents the scheduled TV coverage.
            prior_name=match["sourceName"]
            if e.get("stageStream"):match["stageStream"]=e["stageStream"]
            match.update({k:e[k] for k in ("title","startUTC","timeKind","broadcasts","listedServices","status","sourceURL")})
            match["sourceName"]=unique([prior_name,e["sourceName"]])[0]+" + "+e["sourceName"] if e["sourceName"] not in prior_name else prior_name
        else:
            duplicate=next((x for x in base if x["_roadKey"]==key and x["timeKind"]=="broadcast" and (x["startUTC"]==e["startUTC"] or (set(x["broadcasts"]) & set(e["broadcasts"]) and abs((parse_iso(x["startUTC"])-parse_iso(e["startUTC"])).total_seconds())<=900))),None)
            if duplicate:
                duplicate["broadcasts"]=unique(duplicate["broadcasts"]+e["broadcasts"])
                duplicate["listedServices"]=unique(duplicate["listedServices"]+e["listedServices"])
                if e["sourceName"] not in duplicate["sourceName"]:duplicate["sourceName"]+=" + "+e["sourceName"]
            else:base.append(e)
    for e in base:
        e.pop("_roadKey",None);e.pop("_rawCyclingTV",None);e.pop("_needsUSFlo",None);e.pop("_roadNeighbor",None)
    return base


# Published 2027 main draws and golf major playing dates. These are venue
# calendar dates, never a guess at the TV schedule or at individual match times.
_PGA_URL="https://www.pgatour.com/article/news/latest/2026/08/26/pga-tour-announces-2027-schedule-through-tour-championship"
TOURNAMENTS=[
    ("tennis","Australian Open","2027-01-17","2027-01-31","https://ausopen.com/ticket-faqs"),
    ("tennis","French Open","2027-05-23","2027-06-06","https://travel.rolandgarros.com/en/category/nos-offres/opening-week"),
    ("tennis","Wimbledon","2027-06-28","2027-07-11","https://www.wimbledon.com/en_GB/the_championships/schedule"),
    ("tennis","US Open","2027-08-29","2027-09-12","https://www.usopen.org/amp/en_US/news/articles/2026-12-10/2027_us_open_tournament_dates_main_draw_fan_week_and_more.html"),
    ("pga","Masters Tournament","2027-04-08","2027-04-11",_PGA_URL),
    ("lpga","The Chevron Championship","2027-04-22","2027-04-25","https://www.lpga.com/tournaments/chevron-championship"),
    ("pga","PGA Championship","2027-05-20","2027-05-23",_PGA_URL),
    ("lpga","U.S. Women’s Open","2027-06-03","2027-06-06","https://www.lpga.com/tournaments/us-womens-open"),
    ("pga","U.S. Open","2027-06-17","2027-06-20",_PGA_URL),
    ("lpga","KPMG Women’s PGA Championship","2027-06-24","2027-06-27","https://www.lpga.com/tournaments/kpmgwomenspgachampionship"),
    ("lpga","The Amundi Evian Championship","2027-07-08","2027-07-11","https://www.lpga.com/tournaments/the-evian-championship"),
    ("pga","The Open Championship","2027-07-15","2027-07-18",_PGA_URL),
    ("lpga","AIG Women’s Open","2027-07-29","2027-08-01","https://www.lpga.com/tournaments/aigwomensopen")
]
SLAM_NAMES={"australianopen":"Australian Open","frenchopen":"French Open",
            "rolandgarros":"French Open","wimbledon":"Wimbledon","thechampionshipswimbledon":"Wimbledon",
            "wimbledonthechampionships":"Wimbledon","wimbledonchampionships":"Wimbledon",
            "usopen":"US Open","usopentennischampionships":"US Open"}

def slam_name(value):
    simplified=re.sub(r"\b(?:19|20)\d\d\b"," ",str(value))
    return SLAM_NAMES.get(norm(simplified))

def tournament_day(day,sport):
    found=[]
    for tour,title,first,last,url in TOURNAMENTS:
        kind="tennis" if tour=="tennis" else "golf"
        if kind!=sport or not first<=day.isoformat()<=last: continue
        label="Grand Slam tennis" if kind=="tennis" else tour.upper()+" Tour"
        num=(day-date.fromisoformat(first)).days+1
        name=title+(" · Main draw" if kind=="tennis" else "")+" · Day "+str(num)
        found.append(build_event("calendar:"+tour+":"+norm(title)+":"+day.isoformat(),name,label,[kind],
            day,None,[],"Published tournament dates",url,"Tournament date",time_kind="tournamentDate"))
    return found

def _tour_date(value):
    try: return date.fromisoformat(str(value)[:10])
    except ValueError:return None

def _tour_networks(row):
    names=[]
    for b in row.get("broadcasts") or []:
        if not isinstance(b,dict):continue
        if isinstance(b.get("names"),list): names.extend(x for x in b["names"] if isinstance(x,str))
    for b in row.get("geoBroadcasts") or []:
        if not isinstance(b,dict) or str(b.get("region","us")).lower() not in ("us","usa",""):continue
        if "radio" in norm((b.get("type") or {}).get("shortName","")):continue
        media=(b.get("media") or {}).get("shortName")
        if media:names.append(media)
    return unique(names)

def _tour_link(event,tour):
    return next((x["href"] for x in event.get("links") or [] if isinstance(x,dict)
        and isinstance(x.get("href"),str) and x["href"].startswith("https://")), "https://www.espn.com/"+("golf/" if tour in ("pga","lpga") else "tennis/"))

def _tour_apps(names):
    return unique(["ESPN" if norm(n)=="espn+" else n for n in names
                 if norm(n) in ("peacock","espn+","paramount+","hbomax","tennischannel+")])

def golf_rows(payload,day,tour):
    if not isinstance(payload,dict) or not isinstance(payload.get("events"),list):raise ValueError("Golf schedule format changed")
    events=[]
    for event in payload["events"]:
        if not isinstance(event,dict) or not event.get("name") or not event.get("id"):continue
        comp=next((c for c in event.get("competitions") or [] if isinstance(c,dict)),{})
        first=_tour_date(event.get("date") or event.get("startDate") or comp.get("date"))
        last=_tour_date(event.get("endDate") or comp.get("endDate")) or first
        if not first or not first<=day<=last:continue
        # Golf event timestamps commonly describe a tournament span. Only
        # publish a specific time for a dated broadcast provided separately.
        networks=unique(_tour_networks(event)+_tour_networks(comp))
        e=build_event("golf:"+tour+":"+str(event["id"])+":"+day.isoformat(),event["name"][:215]+" · Day "+str((day-first).days+1),
            tour.upper()+" Tour",["golf"],day,None,networks,"ESPN golf",_tour_link(event,tour),
            "Tournament date",False,_tour_apps(networks),"tournamentDate")
        events.append(e)
    return events

def golf_feed(day,tour):
    return golf_rows(json.loads(download(ESPN_ROOT+"golf/"+tour+"/scoreboard?dates="+day.strftime("%Y%m%d"))),day,tour)

def tennis_rows(payload,day,zone,tour):
    if not isinstance(payload,dict) or not isinstance(payload.get("events"),list):raise ValueError("Tennis schedule format changed")
    events=[]
    for event in payload["events"]:
        if not isinstance(event,dict):continue
        title=slam_name(event.get("name",""))
        if not title:continue
        groups=event.get("groupings") or [event]
        for group in groups:
            if not isinstance(group,dict):continue
            draw=str((group.get("grouping") or {}).get("displayName") or "")
            for match in group.get("competitions") or []:
                if not isinstance(match,dict) or not match.get("id"):continue
                stamp=match.get("startDate") or match.get("date")
                dt=parse_iso(stamp) if match.get("timeValid") is not False else None
                if (dt.astimezone(zone).date() if dt else _tour_date(stamp))!=day:continue
                players=[]
                for c in match.get("competitors") or []:
                    if not isinstance(c,dict):continue
                    player=(c.get("athlete") or {}).get("displayName") or (c.get("roster") or {}).get("displayName")
                    if player and norm(player) not in ("tbd","bye"):players.append(player)
                if len(players)<2:continue
                round_name=(match.get("round") or {}).get("displayName") or ""
                league=" · ".join(filter(None,["Grand Slam tennis",draw,round_name]))[:120]
                networks=_tour_networks(match)
                status=((match.get("status") or {}).get("type") or {}).get("description") or "Scheduled"
                # Both tour responses may carry the very same draw and match ID.
                key="slam:"+norm(title)+":"+str(match["id"])
                events.append(build_event(key,(title+" · "+" vs. ".join(players[:2]))[:240],league,["tennis"],day,dt,
                    networks,"ESPN tennis",_tour_link(event,tour),status,False,_tour_apps(networks)))
    return events

def tennis_feed(day,zone,tour):
    matches={};failures=[];ok=False
    for request_day in espn_request_days(day,zone):
        try:
            url=ESPN_ROOT+"tennis/"+tour+"/scoreboard?dates="+request_day.strftime("%Y%m%d")
            for e in tennis_rows(json.loads(download(url)),day,zone,tour):matches[e["id"]]=e
            ok=True
        except Exception as exc:failures.append(exc)
    if not ok and failures:raise failures[0]
    return EventBatch(matches.values(),[type(e).__name__ for e in failures])

def merge_golf_days(rows):
    # Use the same ID for a saved major date before and after the draw is posted.
    majors=[e for e in rows if e["id"].startswith(("calendar:pga:","calendar:lpga:"))]
    result=[]
    for e in rows:
        if e["id"].startswith("golf:"):
            name=norm(e["title"].split(" · ")[0])
            aliases={"themasters":"masterstournament","theopen":"theopenchampionship","masters":"masterstournament",
                     "uswomensopenpresentedbyally":"uswomensopen","theusopen":"usopen"}
            major=next((m for m in majors if m["league"]==e["league"] and
                        aliases.get(name,name)==norm(m["title"].split(" · ")[0])),None)
            if major:
                major["broadcasts"]=unique(major["broadcasts"]+e["broadcasts"])
                major["listedServices"]=unique(major["listedServices"]+e["listedServices"])
                major["sourceName"]="Published tournament dates + ESPN golf"
                major["sourceURL"]=e["sourceURL"]
                continue
        result.append(e)
    return result


def optional_listings(day, zone, postal, base, token):
    url=urlsplit(base)
    if url.scheme!="https" or not url.hostname: raise ValueError("listings URL must be HTTPS")
    query=dict(parse_qsl(url.query,keep_blank_values=True))
    query.update({"date":day.isoformat(),"region":"US","zip":postal,"timezone":zone.key})
    raw=json.loads(download(urlunsplit((url.scheme,url.netloc,url.path,urlencode(query),"")),token))
    if not isinstance(raw,dict) or not isinstance(raw.get("events"),list): raise ValueError("listing contract needs events array")
    events=[]
    for info in raw["events"][:1200]:
        if not isinstance(info,dict): continue
        required=("id","title","league","categories")
        if not all(k in info for k in required): continue
        categories=[x for x in info["categories"] if x in CATEGORIES] if isinstance(info["categories"],list) else []
        if not categories: continue
        title=str(info["title"])
        if "tennis" in categories:
            slam=slam_name(info.get("tournament") or title.split(" · ")[0])
            if not slam:continue
            if slam_name(title.split(" · ")[0])!=slam:title=slam+" · "+title
        dt=parse_iso(info.get("startUTC"))
        if (dt and dt.astimezone(zone).date()!=day) or (not dt and info.get("day")!=day.isoformat()): continue
        link=info.get("sourceURL","")
        if not isinstance(link,str) or not link.startswith("https://"): link=""
        networks=info.get("broadcasts",[]); apps=info.get("listedServices",[])
        if not isinstance(networks,list): networks=[]
        if not isinstance(apps,list): apps=[]
        events.append(build_event("listing:"+str(info["id"]),title[:240],str(info["league"])[:100],categories,day,dt,
                                  [x for x in networks if isinstance(x,str)],str(info.get("sourceName","Additional listings"))[:100],
                                  link,str(info.get("status","Scheduled"))[:80],bool(info.get("featured",False)),
                                  [x for x in apps if isinstance(x,str)],str(info.get("timeKind","start" if dt else "unknown"))))
        hint=info.get("appleTVURL") or info.get("appleSportsURL")
        if isinstance(hint,str) and len(hint)<=4096:
            events[-1]["appleHint"]=re.split(r"[?#]",hint,1)[0]
    return events

def event_sort(event):
    return (event["day"], event["startUTC"] is None, event["startUTC"] or "", not event["featured"], event["title"])

def merge_events(events):
    """Match exact event IDs, or conservative same-title/time matches. Keep source labels."""
    result=[]
    def source_order(e):
        # The live ESPN record carries current kickoff and status for an identical ID.
        priority=0 if e["id"].startswith("espn:") else 1 if e["id"].startswith("nhl:") else 2
        return priority,e["id"],e["sourceName"]!="ESPN scoreboard"
    for e in sorted(events,key=source_order):
        match=None
        for old in result:
            if old["id"]==e["id"]:
                match=old;break
            if old["day"]!=e["day"] or not set(old["categories"])&set(e["categories"]):continue
            if old["league"]==e["league"]=="NHL" and same_nhl_game(old,e):
                match=old;break
            if "collegeFootball" in old["categories"] and "collegeFootball" in e["categories"] and same_football_game(old,e):
                match=old;break
            if norm(old["title"])==norm(e["title"]) and old["startUTC"]==e["startUTC"]:
                match=old;break
            # Official Wisconsin listing and ESPN: unique league, same known start time.
            if "wisconsin" in old["categories"] and "wisconsin" in e["categories"] and norm(old["league"])==norm(e["league"]):
                a,b=parse_iso(old["startUTC"]),parse_iso(e["startUTC"])
                if a and b and abs((a-b).total_seconds())<=900 and old["sourceName"]!=e["sourceName"]:
                    match=old;break
        if match:
            match["broadcasts"]=unique(match["broadcasts"]+e["broadcasts"])
            match["listedServices"]=unique(match["listedServices"]+e["listedServices"])
            match["categories"]=list(dict.fromkeys(match["categories"]+e["categories"]))
            match["featured"]=match["featured"] or e["featured"]
            if not match["startUTC"] and e["startUTC"]:
                match["startUTC"]=e["startUTC"];match["timeKind"]="start"
            if e.get("bigTenURL") and same_uw_game(match,e):
                match["bigTenURL"]=e["bigTenURL"]
            if e.get("appleHint") and not match.get("appleHint"):match["appleHint"]=e["appleHint"]
            if not match.get("_nhlTeams") and e.get("_nhlTeams"): match["_nhlTeams"]=e["_nhlTeams"]
            if not match.get("_footballTeams") and e.get("_footballTeams"):
                match["_footballTeams"]=e["_footballTeams"]
            if e["sourceName"] not in match["sourceName"]:
                match["sourceName"]+=" + "+e["sourceName"]
        else: result.append(dict(e))
    for event in result:
        event.pop("_footballTeams",None);event.pop("_nhlTeams",None)
    return sorted(result,key=event_sort)

def fetch_day(day,zone=ZONE,postal="85207",listing_url=None,listing_token=None,sport="all",settings=None):
    if sport!="all" and sport not in ALL_SPORTS: raise ValueError("Unsupported sport")
    settings = settings or {}
    selected = set(settings.get("sports", SPORTS))
    tasks=[]
    def enabled(*tags):
        return any(t in selected and sport in ("all", t) for t in tags)
    for tag,(league,path) in EXTRAS.items():
        if enabled(tag):
            tasks.append(("ESPN "+league, lambda a=league,b=tag,c=path: espn(day,zone,a,b,c)))
    if enabled("nfl"):
        tasks.append(("ESPN NFL",lambda: espn(day,zone,"NFL","nfl","football/nfl")))
        published=[row for row in published_nfl(zone) if row["day"]==day.isoformat()]
        if published:tasks.append(("NFL.com Christmas schedule",lambda: published))
    if enabled("collegeFootball"):
        tasks.extend([
            ("ESPN college football (FBS)", lambda: espn(day,zone,"College football","collegeFootball","football/college-football",80)),
            ("ESPN college football (FCS)", lambda: espn(day,zone,"College football","collegeFootball","football/college-football",81)),
            ("ESPN college football (unfiltered)", lambda: espn(day,zone,"College football","collegeFootball","football/college-football")),
            ("CBS Sports college football",lambda: cbs_football(day,zone))])
        if day.month in (12,1):tasks.append(("FBSchedules bowl schedule",lambda: fbs_bowls(day,zone)))
    if enabled("hockey"):
        tasks.extend([
            ("ESPN NHL", lambda: espn(day,zone,"NHL","hockey","hockey/nhl")),
            ("NHL official schedule",lambda: nhl_schedule(day,zone)),
            ("CBS Sports NHL",lambda: cbs_nhl(day,zone))])
    if enabled("collegeBasketball","collegeHockey","collegeFootball"):
        tasks.append(("Wisconsin Athletics",lambda: parse_uw(download(UW_URL),day,zone)))
    if enabled("collegeBasketball"):
        tasks.extend([
            ("ESPN men’s college basketball", lambda: espn(day,zone,"Men’s college basketball","collegeBasketball","basketball/mens-college-basketball",50)),
            ("ESPN women’s college basketball", lambda: espn(day,zone,"Women’s college basketball","collegeBasketball","basketball/womens-college-basketball",50))])
    if enabled("collegeHockey"):
        tasks.extend([
            ("ESPN men’s college hockey", lambda: espn(day,zone,"Men’s college hockey","collegeHockey","hockey/mens-college-hockey")),
            ("ESPN women’s college hockey", lambda: espn(day,zone,"Women’s college hockey","collegeHockey","hockey/womens-college-hockey"))])
    if enabled("cycling"):
        tasks.extend([
            ("The Inner Ring pro road calendar",lambda: road_calendar(day,zone,True)),
            ("The Racing Draft (US cycling rights)",lambda: racing_draft(day,zone,True)),
            ("Sports Media Watch (cycling airtimes)",lambda: smw_cycling(day,zone)),
            ("FloBikes (airtimes, US cross-check)",lambda: flo_watch(day,zone))])
        if day.month in (6,7,8):tasks.append(("NBC Sports (Tour de France airtimes)",lambda: nbc_tour(day,zone)))
    if enabled("golf"):
        tasks.extend([("Golf major dates",lambda:tournament_day(day,"golf")),
                      ("ESPN PGA Tour",lambda:golf_feed(day,"pga")),
                      ("ESPN LPGA Tour",lambda:golf_feed(day,"lpga"))])
    if enabled("tennis"):
        tasks.append(("Grand Slam dates",lambda:tournament_day(day,"tennis")))
        # In the published 2027 season, skip tour requests outside the Slam
        # windows. Include lead-in dates for qualifying and Arizona offsets.
        in_window=any(t=="tennis" and date.fromisoformat(start)-timedelta(days=10)<=day<=date.fromisoformat(end)+timedelta(days=1)
                      for t,name,start,end,link in TOURNAMENTS)
        if day.year!=2027 or in_window:
            tasks.extend([("ESPN Grand Slams (ATP)",lambda:tennis_feed(day,zone,"atp")),
                          ("ESPN Grand Slams (WTA)",lambda:tennis_feed(day,zone,"wta"))])
    if listing_url:tasks.append(("Supplemental broadcast listings",lambda:optional_listings(day,zone,postal,listing_url,listing_token)))
    excluded=settings.get("exclude", [])
    tasks=[(name,fn) for name,fn in tasks if not any(name.startswith(x) for x in excluded)]
    reports=[];events=[]
    with ThreadPoolExecutor(max_workers=18) as pool:
        futs={pool.submit(fn):label for label,fn in tasks}
        for future in as_completed(futs):
            label=futs[future]
            try:
                batch=future.result()
                failures=getattr(batch,"failures",())
                rows=[sport_event(e) for e in batch if selected.intersection(e["categories"])]
                if sport!="all": rows=[e for e in rows if sport in e["categories"]]
                events.extend(rows)
                report={"name":label,"state":"partial" if failures else "ok","count":sum(not e.get("_roadNeighbor") for e in rows)}
                if failures:report["message"]="Some dates failed: "+", ".join(unique(failures))
                reports.append(report)
            except Exception as exc:
                # Never leak tokens, URLs or internal tracebacks to household users.
                reports.append({"name":label,"state":"error","count":0,"message":type(exc).__name__})
    road=[e for e in events if e["id"].startswith(("cycling:","cycling-guide:","cycling-tv:"))]
    others=[e for e in events if not e["id"].startswith(("cycling:","cycling-guide:","cycling-tv:"))]
    calendar_available=any(r["name"]=="The Inner Ring pro road calendar" and r["state"]=="ok" for r in reports)
    return {"day":day.isoformat(),"timezone":zone.key,"fetchedAt":iso(datetime.now(timezone.utc)),
            "events":merge_events(merge_golf_days(others)+merge_road_events(road,calendar_available)),"sources":sorted(reports,key=lambda x:x["name"])}
