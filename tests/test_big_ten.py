"""The B1G+ route is distinct from both Apple event pages and the BTN channel."""
from datetime import date
import json, sys, unittest
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import test_webapp
from feeds import ZONE, parse_uw, sport_event, merge_events, lookup_big_ten
from apple import team_scope

LINK="https://www.bigtenplus.com/en-int/livestream/kwik-trip-holiday-face-off/2278222"
HTML="""<table><tr><th>Time</th><th>Sport</th><th>Opponent</th><th>TV</th><th>Links</th></tr>
<tr><td>Tuesday, December 29, 2026</td></tr>
<tr><td>7:30 p.m.</td><td>Men's Hockey</td><td>Northern Michigan</td><td>B1G+</td>
<td><a href="https://example.com/listen">Radio</a><a href="%s">Watch</a></td></tr>
<tr><td>Wednesday, December 30, 2026</td></tr>
<tr><td>7:30 p.m.</td><td>Men's Hockey</td><td>Holiday Face-Off</td><td>B1G+</td><td></td></tr></table>"""%LINK

def uw(html=HTML,day=29):
    return sport_event(parse_uw(html, date(2026,12,day),ZONE)[0])

def espn():
    return dict({k:v for k,v in uw().items() if k!="bigTenURL"},id="espn:1",
                title="Northern Michigan Wildcats at Wisconsin Badgers",sourceName="ESPN scoreboard",broadcasts=[])

class NetworkCoverage(unittest.TestCase):
    def test_official_hockey_networks_are_fixture_specific(self):
        from server import game_options
        for key,day,title,channel in [
            ("womens-college-hockey:401903768","08","Wisconsin Badgers at St. Thomas-Minnesota Tommies","B1G+"),
            ("womens-college-hockey:401903769","09","Wisconsin Badgers at St. Thomas-Minnesota Tommies","B1G+"),
            ("mens-college-hockey:401923198","09","Michigan State Spartans at Wisconsin Badgers","BTN")]:
            event=dict(espn(),id="espn:hockey/"+key,day="2027-01-"+day,title=title)
            self.assertEqual(game_options(event)["broadcasts"],[channel])
            self.assertEqual(game_options(dict(event,broadcasts=["ESPN"]))["broadcasts"],["ESPN"])
            for changes in [dict(day="2027-01-11"),dict(id="other"),dict(title="Other"),dict(categories=["nfl"])]:
                self.assertEqual(game_options(dict(event,**changes))["broadcasts"],[])
            self.assertNotIn("bigTenURL",game_options(event))

class Streams(unittest.TestCase):
    def test_links_stay_in_their_row(self):
        self.assertEqual(uw()["bigTenURL"],LINK)
        self.assertNotIn("bigTenURL",uw(day=30))
        self.assertNotIn("bigTenURL",uw(HTML.replace("B1G+","BTN")))
        for raw in (LINK+"?next=foo",LINK.replace("com","com.invalid"),LINK+"/x",LINK.replace("https:","http:"),
                    LINK+'">Watch</a><a href="'+LINK+"1"):
            self.assertNotIn("bigTenURL",uw(HTML.replace(LINK,raw)))
        self.assertEqual(team_scope("collegeHockey","Women's college hockey"),"collegeHockey:w")
        self.assertEqual(team_scope("collegeHockey","Men's college hockey"),"collegeHockey:m")

    @patch('feeds.download',return_value=HTML)
    def test_merged_game_and_old_saves(self,fetch):
        event,=merge_events([uw(),espn()])
        self.assertEqual(event["bigTenURL"],LINK)
        self.assertEqual(event["id"],"espn:1")
        del event["bigTenURL"]
        self.assertEqual(lookup_big_ten(event,ZONE),LINK)
        for change in [dict(day="2026-12-30"),dict(startUTC="2026-12-30T03:00:00Z"),
                       dict(title="Michigan Wolverines at Wisconsin Badgers"),dict(league="Women’s college hockey"),
                       dict(title="Northern Michigan State at Wisconsin Badgers"),dict(broadcasts=["BTN"])]:
            self.assertIsNone(lookup_big_ten(dict(event,**change),ZONE))
        self.assertIsNone(lookup_big_ten(uw(day=30),ZONE))

class API(unittest.TestCase):
    setUp=test_webapp.WebApp.setUp
    tearDown=test_webapp.WebApp.tearDown
    call=test_webapp.WebApp.call
    denied=test_webapp.WebApp.denied
    login=test_webapp.WebApp.login
    @patch('feeds.download',return_value=HTML)
    def test_phone_and_web(self,fetch):
        self.app.demo=False
        path="/api/big-ten/resolve"
        posted=dict(espn(),broadcasts=["B1G+"],bigTenURL=LINK+"999")
        self.denied(401,path,body=posted,method="POST")
        self.assertFalse(fetch.called)
        cookie=self.login()
        self.denied(400,path,cookie,body=dict(posted,broadcasts=["BTN"]),method="POST")
        for options in [dict(cookie=cookie),dict(token=self.key,web=False)]:
            _,body=self.call(path,body=posted,method="POST",**options)
            row=json.loads(body)
            self.assertEqual(row['bigTenURL'],LINK)
            self.assertEqual(row['eventID'],posted['id'])
            self.assertNotIn("live",row)
            _,body=self.call(path,body=uw(day=30),method="POST",**options)
            self.assertIsNone(json.loads(body)['bigTenURL'])
