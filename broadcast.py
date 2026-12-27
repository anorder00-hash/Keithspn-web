"""Discover provider event pages from public US listings. Never synthesize playback IDs."""
from __future__ import annotations
from collections import OrderedDict
from datetime import date, datetime, timedelta
from html import unescape
import json, re, threading, time
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import feeds
from apple import parts, sport_of, gender
from feeds import norm, parse_iso, BIG_TEN_STREAM

ESPN = "https://www.espn.com/watch/schedule/_/type/"
NBC = "https://www.nbcsports.com/watch/schedule"
PEACOCK = "https://www.peacocktv.com/sports/"
PATTERNS = {
    "ESPN": re.compile(r"https://www[.]espn[.]com/watch/player/_/id/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"),
    "Peacock": re.compile(r"https://www[.]peacocktv[.]com/watch/playback/event/[a-zA-Z0-9_-]{6,96}(?:/[a-zA-Z0-9_-]{6,96})?"),
    "FloBikes": re.compile(r"https://www[.]flobikes[.]com/live/[0-9]{3,15}"),
    "NBC": re.compile(r"https://www[.]nbc[.]com/watch/(?:golf|cycling|tennis|college-hockey|college-basketball)/[a-z0-9-]{1,180}/[0-9]{4,16}"),
    "B1G+": BIG_TEN_STREAM,
}
SCHOOLS = {
    "Wisconsin": ("uwbadgers.com", "Chicago"),
    "Michigan State": ("msuspartans.com", "New_York"),
    "Michigan": ("mgoblue.com", "New_York"),
    "Minnesota": ("gophersports.com", "Chicago"),
    "Minnesota Duluth": ("umdbulldogs.com", "Chicago"),
    "St. Thomas": ("tommiesports.com", "Chicago"),
    "Ohio State": ("ohiostatebuckeyes.com", "New_York"),
    "Oregon": ("goducks.com", "Los_Angeles"),
    "Washington": ("gohuskies.com", "Los_Angeles"),
}


def provider(url):
    if isinstance(url, str):
        return next((name for name, pattern in PATTERNS.items() if pattern.fullmatch(url)), None)


def one(urls):
    values = {u for u in urls if provider(u)}
    return next(iter(values)) if len(values) == 1 else None


def clean(s):
    return norm(re.sub(r"^(?:#\d+|\(\d+\))\s*", "", s.strip()))


def aliases(e):
    sides = parts(e)
    result = []
    for side in sides:
        names = {clean(side)}
        for team in e.get("schoolNames") or []:
            if team and clean(team[0]) == clean(side):
                names.update(clean(n) for n in team if n)
        if "wisconsinbadgers" in names:
            names.add("wisconsin")
        if "stthomasminnesotatommies" in names:
            names.update(["stthomas", "universityofstthomas"])
        result.append(names)
    return result


def pair_matches(e, text):
    names = aliases(e)
    if len(names) != 2 or names[0] & names[1]:
        return False
    sides = re.split(r"\s+(?:at|@|vs\.?|versus)\s+", text, flags=re.I)
    if len(sides) != 2:
        return False
    a,b = map(clean, sides)
    return ((a in names[0] and b in names[1]) or (b in names[0] and a in names[1]))


def espn_rows(page):
    marker = "window['__espnfitt__']="
    if marker not in page:
        raise ValueError("ESPN schedule unavailable")
    root = json.JSONDecoder().raw_decode(page.split(marker,1)[1].lstrip())[0]
    watch = root["page"]["content"]["watch"]
    stack = [watch["arngs"]]
    result = []
    while stack:
        value = stack.pop()
        if isinstance(value, list):
            stack.extend(value)
        elif isinstance(value, dict):
            url = urljoin("https://www.espn.com", value.get("hrf") or "")
            if provider(url) != "ESPN":
                stack.extend(x for x in value.values() if isinstance(x,(dict,list)))
                continue
            stamp = parse_iso(value.get("stme"))
            if not stamp or value.get("tp") not in ("upcoming","live"):
                continue
            def labels(key):
                return [v.get("name") or v.get("nme") or "" for v in value.get(key) or [] if isinstance(v,dict)]
            result.append((value.get("nme") or "", stamp, labels("ctgys"), labels("sctgys"), labels("bcsts"), url))
    return result


def round_number(title):
    m = re.search(r"\b(?:round|day)\s*(\d+)\b|\b(first|second|third|fourth|final|1st|2nd|3rd|4th)\s+round\b", title,re.I)
    if m:
        return int(m[1]) if m[1] else {"first":1,"second":2,"third":3,"fourth":4,"final":4,
                                      "1st":1,"2nd":2,"3rd":3,"4th":4}[m[2].lower()]


def slam_day(e):
    """Return the draw day only for a tournament calendar card."""
    if sport_of(e) != "tennis" or e.get("timeKind") != "tournamentDate":
        return None
    match = re.fullmatch(r"(.+) · Main draw · Day ([1-9][0-9]?)", e["title"])
    if match and feeds.slam_name(match[1]):
        return int(match[2])


def tour_match(e, title, league):
    """A match must identify both players. A golf feed must identify the full round."""
    head = e["title"].split(" · ")[0]
    if sport_of(e) == "golf":
        if ("lpga" in norm(e["league"])) != ("lpga" in norm(league)):
            return False
        if re.search(r"featured|holes?|group|alternate|highlights|replay|pro.am", title, re.I):
            return False
        names = {"masters":"masterstournament","themasters":"masterstournament",
                 "theopen":"theopenchampionship","theusopen":"usopen"}
        name = norm(re.split(r":|\(|\s+[-–·]\s+|\bRound\s*\d",title,1,flags=re.I)[0])
        number = round_number(e["title"])
        return (bool(number) and number==round_number(title)
                and names.get(name,name)==names.get(norm(head),norm(head)))
    if sport_of(e) == "tennis":
        slam = feeds.slam_name(head)
        if slam_day(e):
            # Only a named main broadcast for this day, never a court,
            # practice, qualifier or individual match.
            card = re.fullmatch(
                r"(.+?)\s*[:–-]?\s*(?:Main (?:Feed|Draw)\s*[:–-]?\s*)?"
                r"\(?Day\s+([1-9][0-9]?)\)?(?:\s*[:–-]?\s*\(?Main Feed\)?)?",
                title.strip(), re.I)
            return bool(card and feeds.slam_name(card[1]) == slam and int(card[2]) == slam_day(e))
        if not slam or len(parts(e))!=2:
            return False
        tokens = [k for k,v in feeds.SLAM_NAMES.items() if v==slam]
        if not any(t in norm(title+" "+league) for t in tokens):
            return False
        if gender(e["league"]) and gender(league) and gender(e["league"])!=gender(league):
            return False
        match = re.sub(r"^(?:Australian Open|Wimbledon|(?:U\.?S\.?|French) Open|Roland[- ]Garros)\s*[:–-]\s*","",title,flags=re.I)
        match = re.sub(r"\s*\([^)]*\)\s*$","",match)
        return pair_matches(e,match)
    return False


def race_match(e, title):
    if feeds.NON_ROAD.search(title) or re.search(r"replay|recap|highlight",title,re.I):
        return False
    def stage(s):
        m = re.search(r"\bstage\s*(\d+)\b",s,re.I)
        return int(m[1]) if m else None
    return (feeds.road_key(e["title"]) == feeds.road_key(title)
            and stage(e["title"]) == stage(title))


def espn_match(e, rows, zone):
    tag = sport_of(e)
    start = parse_iso(e.get("startUTC"))
    options = []
    for name, stamp, groups, leagues, networks, url in rows:
        if stamp.astimezone(zone).date().isoformat()!=e["day"]:
            continue
        if start and abs((start-stamp).total_seconds())>=60:
            continue
        if re.search(r"\b(?:en espa[nñ]ol|replay|highlights|radio|encore)\b",name,re.I):
            continue
        league = " ".join(leagues)
        if tag in ("collegeHockey","collegeBasketball"):
            sport = "hockey" if tag=="collegeHockey" else "basketball"
            if (not start or sport not in norm(league) or "ncaa" not in norm(league)
                    or not gender(league) or gender(league)!=gender(e["league"]) or not pair_matches(e,name)):
                continue
        elif tag in ("tennis","golf"):
            if tag=="tennis" and not start and not slam_day(e):continue
            if tag not in norm(" ".join(groups)) or not tour_match(e,name,league):
                continue
        elif tag=="cycling":
            if "cycling" not in norm(" ".join(groups)) or not race_match(e,name):
                continue
        else:
            continue
        options.append((name,url))
    main = [url for name,url in options if "mainfeed" in norm(name)]
    return one(main or [url for name,url in options])


def structured(page):
    for s in re.findall(r'<script\b[^>]*type=["\x27]application/ld\+json["\x27][^>]*>(.*?)</script>',page,re.S|re.I):
        try:stack=[json.loads(s)]
        except ValueError:continue
        while stack:
            v=stack.pop()
            if isinstance(v,list):stack.extend(v)
            if not isinstance(v,dict):continue
            if v.get("@type") in ("SportsEvent","BroadcastEvent","Event"):
                if not re.search("Cancelled|Postponed|Rescheduled",str(v.get("eventStatus",""))):
                    location = v.get("location") or {}
                    direct = location.get("url") if isinstance(location,dict) else None
                    link = direct if provider(direct) else v.get("url")
                    if provider(link) and parse_iso(v.get("startDate")) and isinstance(v.get("name"),str):
                        yield v["name"],parse_iso(v["startDate"]),link
            stack.extend(x for x in v.values() if isinstance(x,(dict,list)))


def flo_cards(page):
    cards = []
    for tag,body in re.findall(r'<a\b([^>]*)>(.*?)</a>',page,re.S|re.I):
        url=re.search(r'href="(/events/[0-9]+-[a-z0-9-]+/information|/live/[0-9]+)"',tag)
        meta=re.search(r'data-event-meta="([^"]+)"',body)
        title=re.search(r'data-analytics-name="([^"]+)"',tag)
        if not (url and meta and title):continue
        try:info=json.loads(unescape(meta[1]))
        except ValueError:continue
        dt=parse_iso(info.get("start"))
        if dt and not info.get("timeTbd") and info.get("numberOfDays")==1:
            cards.append((unescape(title[1]),dt,"https://www.flobikes.com"+url[1]))
    return cards


def nbc_rows(page):
    # Use only dated watch cards with a first-party event player. An affiliate
    # redirect, video recap, channel landing page or generic sign-in is not a link.
    yield from structured(page)
    days=re.split(r'data-day="(\d{4}-\d{2}-\d{2})"',page)
    for raw,block in zip(days[1::2],days[2::2]):
        try:day=date.fromisoformat(raw)
        except ValueError:continue
        for card in block.split('class="WatchScheduleItem"')[1:]:
            at=re.search(r'class="WatchScheduleItem-time"[^>]*>(.*?)<div class="WatchScheduleItem-info"',card,re.S)
            anchor=re.search(r'class="WatchScheduleItem-title">\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>',card,re.S)
            if not at or not anchor:continue
            stamp=feeds.cycling_eastern_time(re.sub("<[^>]+>"," ",at[1]),day)
            url=unescape(anchor[1]).split("?",1)[0]
            if stamp and provider(url) in ("Peacock","NBC"):
                yield unescape(re.sub("<[^>]+>","",anchor[2])).strip(),stamp,url


def school_rows(page, school, tz):
    parser=feeds.CoverageTable()
    parser.feed(page)
    result=[]
    for table in parser.tables:
        cols=None
        day=None
        for row in table:
            names=[norm(c) for c in row]
            if all(k in names for k in ("time","sport","opponent")):
                cols=[names.index(k) for k in ("time","sport","opponent")]
            elif sum(bool(v) for v in names)==1:
                day=feeds.uw_date(next(c for c in row if c.strip()),datetime.now(tz).date())
            elif cols and day and len(row)>max(cols) and len(row.streams)==1:
                t,league,opponent=(row[i] for i in cols)
                dt=feeds.uw_time(t,day)
                if dt and norm(league).replace("icehockey","hockey") in feeds.UW_SPORTS:
                    result.append((dt.replace(tzinfo=tz),league,school,opponent,next(iter(row.streams))))
    return result


class Catalog:
    """Small parsed listings cache shared by scan workers. Never fetch a client URL."""
    def __init__(self,zone,fetch=None):
        self.zone=zone
        self.fetch=fetch or feeds.download
        self.lock=threading.Lock()
        self.cache=OrderedDict()
        self.locks=[threading.Lock() for _ in range(16)]

    def read(self,url,parser):
        with self.locks[hash(url)%len(self.locks)]:
            with self.lock:
                old=self.cache.get(url)
            if old and old[0]>time.monotonic():
                return old[1]
            try:
                value=list(parser(self.fetch(url)))
                ttl=600
            except (OSError,ValueError,KeyError,IndexError,AttributeError,TypeError):
                value=[];ttl=300
            with self.lock:
                self.cache[url]=(time.monotonic()+ttl,value)
                if len(self.cache)>90:self.cache.popitem(last=False)
            return value

    def big_ten(self,e):
        if "wisconsin" in e["categories"]:
            try:
                url=feeds.lookup_big_ten(e,self.zone)
                if url:return url
            except (OSError,ValueError):pass
        start=parse_iso(e.get("startUTC"))
        if not start:return None
        found=set()
        for school,(host,area) in SCHOOLS.items():
            if not any(norm(school) in names for names in aliases(e)):continue
            rows=self.read("https://"+host+"/coverage",
                           lambda page:school_rows(page,school,ZoneInfo("America/"+area)))
            for when,league,first,second,url in rows:
                if (when==start and norm(league).replace("icehockey","hockey")==norm(e["league"]).replace("college","")
                    and pair_matches(e,first+" vs. "+second)):
                    found.add(url)
        return one(found)

    def espn(self,e):
        start=parse_iso(e.get("startUTC"))
        day=start.astimezone(feeds.EASTERN).date() if start else date.fromisoformat(e["day"])
        url=ESPN+"upcoming/startDate/"+day.strftime("%Y%m%d")
        link=espn_match(e,self.read(url,espn_rows),self.zone)
        if not link and day==datetime.now(feeds.EASTERN).date():
            link=espn_match(e,self.read(ESPN+"live",espn_rows),self.zone)
        return link

    def race_or_tour(self,e,services):
        tag=sport_of(e)
        start=parse_iso(e.get("startUTC"))
        def same(stamp):
            if stamp.astimezone(self.zone).date().isoformat()!=e["day"]:return False
            return not start or e.get("timeKind")!="broadcast" or abs((start-stamp).total_seconds())<60
        matches=set()
        if tag=="cycling" and provider(e.get("stageStream")) in ("NBC","Peacock") and e.get("timeKind")=="broadcast":
            return e["stageStream"]
        if tag=="cycling" and "flobikes" in services:
            for title,stamp,url in self.read(feeds.FLO_WATCH_URL,flo_cards):
                if not same(stamp) or not race_match(e,title):continue
                if provider(url)=="FloBikes":matches.add(url)
                else:
                    for name,dt,link in self.read(url,structured):
                        if dt==stamp and provider(link)=="FloBikes" and race_match(e,name):matches.add(link)
        if not services or services & {"peacock","nbc","nbcsn","usa","usanetwork","golfchannel"}:
            for page in [NBC, PEACOCK+tag]:
                for title,stamp,url in self.read(page,nbc_rows):
                    if not same(stamp) or provider(url) not in ("NBC","Peacock"):continue
                    if tag=="cycling" and race_match(e,title):matches.add(url)
                    elif tag=="golf" and tour_match(e,title,title):matches.add(url)
                    elif tag=="tennis" and start and abs((start-stamp).total_seconds())<60 and tour_match(e,title,title):
                        matches.add(url)
        return one(matches)

    def find(self,e):
        tag=sport_of(e)
        if tag not in ("collegeHockey","collegeBasketball","cycling","golf","tennis"):return None
        if feeds.big_ten_event(e) and tag in ("collegeHockey","collegeBasketball"):
            return self.big_ten(e)
        services={norm(n) for n in e.get("broadcasts",[])+e.get("listedServices",[])}
        if tag in ("cycling","tennis","golf"):
            if tag=="tennis" and not slam_day(e) and (not parts(e) or not e.get("startUTC")):return None
            direct=self.race_or_tour(e,services)
            if direct:return direct
        if (tag in ("collegeHockey","collegeBasketball","golf","tennis")
            or any(k.startswith("espn") for k in services)):
            return self.espn(e)
        return None
