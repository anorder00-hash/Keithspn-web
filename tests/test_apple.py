"""Offline tests for website lookup, authentication and saved listings."""
from datetime import datetime, timezone
from pathlib import Path
import json, sys, sqlite3, tempfile, unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from apple import apple_id, parse_event, matches, likely, AppleUnavailable
from feeds import build_event, ZONE
from server import Companion
import test_webapp

GAME="umc.cse.48yduygbm3nqw06291xdzb4dn"
URL="https://tv.apple.com/us/sporting-event/philadelphia-flyers-at-chicago-blackhawks/"+GAME
SHARE="https://sports.apple.com/event/"+GAME
STAMP=1798401600
START=datetime.fromtimestamp(STAMP,timezone.utc)
DAY=START.astimezone(ZONE).date()
TEAMS=["Philadelphia Flyers","Chicago Blackhawks"]

def game():
    return build_event("nhl:example"," at ".join(TEAMS),"NHL",["hockey"],DAY,START,["ESPN"],"Official","")

def page(**changes):
    r={"title":" at ".join(TEAMS),"id":GAME,"leagueName":"NHL","sportName":"Hockey","leagueAbbreviation":"nhl",
       "competitors":[{"name":n,"isHome":bool(i),"id":"umc.cst.testteam00000"+str(i)} for i,n in enumerate(TEAMS)],
       "eventTime":{"gameKickOffStartTime":STAMP*1000,"liveBadgeTime":{"startTime":STAMP*1000,"endTime":(STAMP+3600)*1000}},
       "url":URL}
    r.update(changes)
    return '<script id="serialized-server-data">'+json.dumps({"data":[{"data":{"eventResource":r}}]})+'</script>'

class Tests(unittest.TestCase):
    def test_college_basketball_names_and_teams(self):
        with tempfile.TemporaryDirectory() as folder:
            app=Companion(folder+"/state","test")
            for division,school,apple_name,host in [
                    ("Women’s","LSU Tigers","LSU Lady Tigers","Alcorn State Lady Braves"),
                    ("Men’s","Cleary University Cougars","Cleary Cougars","Duquesne Dukes"),
                    ("Men’s","McDaniel Green Terror","McDaniel College Green Terror","George Mason Patriots")]:
                event=dict(game(),categories=["collegeBasketball"],league=division+" college basketball",title=school+" at "+host)
                raw=page(sportName="Basketball",leagueAbbreviation="wcbk" if division=="Women’s" else "cbk",
                         leagueName=event["league"],competitors=[{"name":apple_name,"isHome":False},{"name":host,"isHome":True}])
                r=parse_event(raw,GAME)
                link="https://tv.apple.com/us/sporting-event/"+(apple_name+" at 6 "+host).lower().replace(" ","-")+"/"+GAME
                self.assertTrue(likely(event,link))
                self.assertTrue(matches(event,r,ZONE))
                self.assertFalse(matches(event,dict(r,gender="m" if division=="Women’s" else "w"),ZONE))
                self.assertFalse(matches(event,dict(r,stamp=STAMP+3600),ZONE))
                self.assertFalse(matches(dict(event,title=school+" at Other Team"),r,ZONE))
                self.assertTrue(app.apple.team_pages(event))
            same=dict(event,title="Kentucky Wildcats at Other Team")
            men=app.apple.team_pages(same)
            women=app.apple.team_pages(dict(same,league="Women’s college basketball"))
            self.assertTrue(men and women and set(men).isdisjoint(women))
            app.apple.pool.shutdown()

    def test_nhl_supplementary_listing_requires_matching_us_record(self):
        ca=URL.replace("/us/","/ca/")
        self.assertIsNone(apple_id(ca))
        for event_page,expected in [(page(),"ready"),(page(eventTime={"gameKickOffStartTime":(STAMP+3600)*1000}),"missing"),
                                    (page(url=ca),"unavailable")]:
            with tempfile.TemporaryDirectory() as folder:
                app=Companion(folder+"/db","key")
                def fetch(url):
                    if "/ca/team/" in url:return ca
                    if url==SHARE+"?l=en-us":return event_page
                    return ""
                app.apple.fetch=fetch
                result=app.apple.resolve(game())
                self.assertEqual(result["status"],expected)
                self.assertEqual(result.get("appleTVURL"),URL if expected=="ready" else None)
                app.apple.pool.shutdown()

    def test_army_football_alias_keeps_time_and_sport_checks(self):
        event=dict(game(),categories=["collegeFootball"],league="College football",
                   title="Army Black Knights at Virginia Tech Hokies")
        raw=page(sportName="Football",leagueName="College Football",leagueAbbreviation="cfb",
                 competitors=[{"name":"Army West Point Black Knights","isHome":False},
                              {"name":"Virginia Tech Hokies","isHome":True}])
        record=parse_event(raw,GAME)
        link="https://tv.apple.com/us/sporting-event/army-west-point-black-knights-vs-virginia-tech-hokies/"+GAME
        self.assertTrue(likely(event,link))
        self.assertTrue(matches(event,record,ZONE))
        self.assertFalse(matches(event,dict(record,stamp=STAMP+3600),ZONE))
        self.assertFalse(likely(dict(event,categories=["collegeBasketball"],league="Men’s college basketball"),link))

    def test_team_page_slug_keeps_am_together(self):
        from apple import slug
        self.assertEqual(slug("Texas A&M Aggies"),"texas-am-aggies")
        self.assertEqual(slug("East Texas A&M Lions"),"east-texas-am-lions")
        self.assertEqual(slug("Texas A&M-Corpus Christi Islanders"),"texas-am-corpus-christi-islanders")

    def test_ids_and_domains(self):
        self.assertEqual(apple_id(SHARE+"?tz=MST&c=private"),GAME)
        self.assertEqual(apple_id(URL),GAME)
        for fake in ["https://sports.apple.com.invalid/event/","http://sports.apple.com/event/",
                     "https://user@sports.apple.com/event/","https://tv.apple.com/us/sporting-event/../"]:
            self.assertIsNone(apple_id(fake+GAME))
        with self.assertRaises(AppleUnavailable):parse_event(page(url="https://bad.test/"+GAME),GAME)
        with self.assertRaises(AppleUnavailable):parse_event(page(id=GAME+"a"),GAME)
    def test_checks_date_home_away_and_league(self):
        row=parse_event(page(),GAME)
        self.assertTrue(matches(game(),row,ZONE))
        for wrong in [dict(day="2027-01-01"),dict(startUTC="2026-12-27T23:00:00Z"),
                      dict(title=" at ".join(TEAMS[::-1])),dict(categories=["collegeHockey"])]:
            self.assertFalse(matches(dict(game(),**wrong),row,ZONE))
        self.assertFalse(matches(game(),dict(row,sport="nfl"),ZONE))
    def test_multisport_conservative_matching(self):
        base=parse_event(page(),GAME)
        for sport,league in [("collegeFootball","College football"),("collegeBasketball","Men’s college basketball"),
                             ("collegeHockey","Men’s college hockey"),("nfl","NFL")]:
            e=dict(game(),categories=[sport],league=league)
            r=dict(base,sport=sport,gender="m")
            self.assertTrue(matches(e,r,ZONE))
            if sport in ("collegeBasketball","collegeHockey"):
                self.assertFalse(matches(e,dict(r,gender="w"),ZONE))
        tennis=dict(game(),title="Wimbledon · Alice Doe vs. Sally Roe",categories=["tennis"])
        players=[dict(t,aliases=[a]) for t,a in zip(base["teams"],["alicedoe","sallyroe"])]
        match=dict(base,sport="tennis",teams=players,league="Wimbledon")
        self.assertTrue(matches(tennis,match,ZONE))
        self.assertFalse(matches(tennis,dict(match,league="US Open"),ZONE))
        for sport,title,league in [("cycling","Tour de France · Stage 4","Road cycling"),("golf","Masters · Round 4","PGA")]:
            row=dict(base,sport=sport,title=title,league=league)
            e=dict(game(),title=title,league=league,categories=[sport],startUTC=None)
            self.assertTrue(matches(e,row,ZONE))
            self.assertFalse(matches(e,dict(row,title=title.replace("4","3")),ZONE))
    def test_import_and_restart(self):
        with tempfile.TemporaryDirectory() as d:
            path=d+"/db"
            app=Companion(path,"key")
            requested=[]
            def fetch(url):
                requested.append(url)
                return page()
            app.apple.fetch=fetch
            app.apple.learn(SHARE+"?tracking=unused")
            self.assertEqual(requested,[SHARE+"?l=en-us"])
            restart=Companion(path,"key")
            restart.apple.fetch=lambda url: self.fail("Unexpected fetch")
            self.assertEqual(restart.apple.resolve(game())["appleTVURL"],URL)
            self.assertEqual(restart.apple.annotate([game()])[0]["appleStatus"],"ready")
            self.assertTrue(any("testteam" in p for p in restart.apple.team_pages(game())))
    def test_legacy_database(self):
        with tempfile.TemporaryDirectory() as d:
            path=d+"/existing"
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE web_sessions (digest TEXT PRIMARY KEY, expires INTEGER NOT NULL)")
                db.execute("INSERT INTO web_sessions VALUES('legacy',9000000000)")
            a=Companion(path,"abc")
            with a.store.connect() as db:
                self.assertEqual(db.execute("SELECT remember FROM web_sessions WHERE digest='legacy'").fetchone(),(1,))

class API(unittest.TestCase):
    setUp=test_webapp.WebApp.setUp
    tearDown=test_webapp.WebApp.tearDown
    call=test_webapp.WebApp.call
    login=test_webapp.WebApp.login
    denied=test_webapp.WebApp.denied
    def test_automatic_select_needs_explicit_permission(self):
        self.app.demo=False
        self.denied(401,"/api/auto-select",method="PUT",body={"allowed":True})
        cookie=self.login()
        self.denied(400,"/api/auto-select",cookie,method="PUT",body={"allowed":"false"})
        self.assertFalse(self.app.state()["allowDirectvSelect"])
        def check(allow):
            with patch.object(self.app.apple,"resolve",return_value={"status":"ready","live":True,"appleTVURL":URL}):
                _,raw=self.call("/api/apple/resolve",token=self.key,method="POST",body=game(),web=False)
            ans=json.loads(raw)
            self.assertEqual(ans["appleTVURL"],URL)
            self.assertTrue(ans["eventLive"])
            self.assertIs(ans["live"],allow)
        check(False)
        for permission in (True,False):
            self.call("/api/auto-select",cookie,method="PUT",body={"allowed":permission})
            check(permission)
            self.assertIs(Companion(self.path,self.key).state()["allowDirectvSelect"],permission)

    @patch("server.schedule_now",return_value=datetime.fromtimestamp(STAMP-100,ZONE))
    def test_apple_contract(self,_now):
        self.app.demo=False
        self.app.apple.fetch=lambda url:page() if url.startswith("https://sports.apple.com/event/") else '<a href="'+URL+'">'
        for path in ["/api/apple/import","/api/apple/resolve"]:
            self.denied(401,path,method="POST",body={})
        browser=self.login(True)
        self.denied(400,"/api/apple/import",browser,method="POST",body={"url":"https://wrong.test"})
        self.call("/api/apple/import",browser,method="POST",body={"url":SHARE})
        self.call("/api/saved",browser,method="POST",body=game())
        _,raw=self.call("/api/apple/resolve",token=self.key,method="POST",body=game(),web=False)
        self.assertEqual(json.loads(raw)["appleTVURL"],URL)
        _,state=self.call("/api/state",browser)
        self.assertEqual(json.loads(state)["saved"][0]["appleTVURL"],URL)
        self.app.apple.pool.shutdown()
    def test_rolling_session_only_after_opt_in(self):
        with patch("server.clock.time",return_value=1800000000):
            saved=self.login(True); short=self.login(False)
        with patch("server.clock.time",return_value=1800000000+89*86400):
            self.denied(401,"/api/state",short)
            renewed=self.call("/api/state",saved)[0]
            self.assertIn("Max-Age=7776000",renewed["Set-Cookie"])
            self.assertIn("HttpOnly",renewed["Set-Cookie"])
        with patch("server.clock.time",return_value=1800000000+92*86400):
            self.call("/api/state",saved)
            self.call("/api/session",saved,method="DELETE")
            self.denied(401,"/api/state",saved)

