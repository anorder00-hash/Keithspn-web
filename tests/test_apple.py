"""Offline tests for website lookup, authentication and saved listings."""
from datetime import datetime, timezone
from pathlib import Path
import json, sys, sqlite3, tempfile, unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from apple import apple_id, parse_event, matches, AppleUnavailable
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
    def test_apple_contract(self):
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

