"""Deterministic server checks using a local clock and no broadcaster accounts."""
import json, sys, tempfile, threading, unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch, Mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

import apple, feeds, server, broadcast
from link_scan import LinkScan, interval
import test_webapp

NOW=datetime(2026,12,27,10,tzinfo=feeds.ZONE)
APPLE="https://tv.apple.com/us/sporting-event/team-at-test/umc.cse.testabcd12345"
ESPN="https://www.espn.com/watch/player/_/id/12345678-1111-2222-3333-123456789abc"
PEACOCK="https://www.peacocktv.com/watch/playback/event/abc123def"
FLO="https://www.flobikes.com/live/123456"
def sample(key="test",days=0,tag="hockey",title="Away at Home",league="NHL",channels=()):
    dt=NOW+timedelta(days=days,hours=3)
    return feeds.build_event(key,title,league,[tag],dt.date(),dt,channels,"Test","")

def hockey():
    e=sample("ice",2,"collegeHockey","Bentley Falcons at Union Dutchmen","Men’s college hockey",["ESPN+"])
    e["schoolNames"]=[["Union Dutchmen","Union"],["Bentley Falcons","Bentley"]]
    return e

def player(e):
    return {"tp":"upcoming","hrf":ESPN.split(".com")[1],"stme":e["startUTC"],
            "ctgys":[{"name":"Hockey"}],"sctgys":[{"name":"NCAA Men's Hockey"}],
            "bcsts":[{"nme":"ESPN+"}],"nme":"#13 Bentley vs. Union"}

def schedule(row):
    data={"page":{"content":{"watch":{"arngs":[{"arngs":[row]}]}}}}
    return "window['__espnfitt__']="+json.dumps(data)+";"

class Scan(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.path=temp.name+"/db"
        self.app=server.Companion(self.path,"key")
        self.now=NOW
        self.scan=self.app.scan=LinkScan(self.app,lambda:self.now)
        self.scan.catalog.fetch=lambda u:""
        self.app.apple.fetch=lambda u:""
    def test_full_horizon_overnight_partial_and_restart(self):
        seen=[]
        def listing(day,*a,**kwargs):
            self.assertEqual(kwargs["sport"],"all")
            seen.append(day)
            return dict(events=[],sources=[{"state":"partial" if day==NOW.date() else "ok"}])
        with patch("server.fetch_day",listing):
            for i in range(15):self.assertTrue(self.scan.collect_one())
            self.assertFalse(self.scan.collect_one())
            self.assertEqual(seen,[NOW.date()+timedelta(days=d) for d in range(15)])
            self.assertEqual(self.scan.report()["partial"],1)
            self.assertEqual(set(self.scan.report()["sports"]),feeds.SPORTS)
            self.assertFalse(LinkScan(self.app,lambda:self.now).collect_one())
            self.now+=timedelta(days=1)
            self.scan.collect_one()
            self.assertEqual(seen[-1],NOW.date()+timedelta(days=15))
            self.assertEqual(self.scan.report()["partial"],0)
    def test_priority_retry_and_persist(self):
        rows=[sample("plain"),sample("saved",5),sample("uw",14,"collegeBasketball",
              "Wisconsin Badgers at Test","Men’s college basketball"),
              sample("mtl",2,title="Montreal Canadiens at Home"),sample("outside",15),
              dict(sample("cancel"),status="Canceled"),sample("yesterday",-1)]
        self.app.store.save(rows[1])
        self.scan.ingest(rows)
        seen=[]
        def check(e):
            seen.append(e["id"])
            return None,"missing"
        self.app.apple.find=check
        while self.scan.check_one():pass
        self.assertEqual(seen,["mtl","uw","saved","plain"])
        self.scan.ingest(rows)
        self.assertFalse(self.scan.check_one())
        self.now+=timedelta(hours=1)
        self.assertTrue(self.scan.check_one())
        self.assertEqual(seen[-1],"mtl")
        self.app.apple.find=lambda e:({"url":APPLE},"ready")
        self.assertTrue(self.scan.check_one())
        persisted=LinkScan(server.Companion(self.path,"key"),lambda:self.now)
        e=persisted.annotate([dict(rows[2])])[0]
        self.assertEqual(e.get("appleTVURL"),APPLE)
        changed=dict(rows[2],startUTC=rows[0]["startUTC"])
        self.assertNotIn("appleTVURL",persisted.annotate([changed])[0])
        self.assertLess(interval(rows[0],NOW,0,False),interval(rows[0],NOW,2,False))
    def test_ended_event_leaves_queue_without_deleting_save(self):
        e = sample()
        self.app.store.save(e)
        self.scan.ingest([e])
        self.app.apple.find = lambda event: ({"url": APPLE, "ended": True}, "ready")
        self.assertTrue(self.scan.check_one())
        self.assertEqual(self.scan.report()["sports"]["hockey"]["total"], 0)
        self.assertEqual(self.app.store.state()["saved"][0]["id"], e["id"])
    def test_no_rollback_if_rescheduled_during_lookup(self):
        row=sample()
        self.scan.ingest([row])
        def find(e):
            self.scan.ingest([dict(row,title="New at Home")])
            return {"url":APPLE},"ready"
        self.app.apple.find=find
        self.scan.check_one()
        self.assertEqual(self.scan.report()["sports"]["hockey"]["ready"],0)
    def test_failures_never_drop_saved_or_other_events(self):
        self.app.store.save(sample())
        self.scan.ingest([sample(),sample("other")])
        self.scan.ingest([],full_day=NOW.date(),problems=1)
        self.assertEqual(self.scan.report()["sports"]["hockey"]["total"],2)
        self.scan.ingest([],full_day=NOW.date())
        self.assertEqual(self.scan.report()["sports"]["hockey"]["total"],1)
        self.assertEqual(self.app.store.state()["saved"][0]["id"],"test")
        self.app.apple.find=Mock(side_effect=apple.AppleUnavailable)
        self.assertTrue(self.scan.check_one())
        self.assertFalse(self.scan.check_one())
        self.now+=timedelta(minutes=21)
        self.assertTrue(self.scan.check_one())
    def test_start_and_demo(self):
        demo=server.Companion(self.path,"key",demo=True)
        demo.start_scan()
        self.assertIsNone(demo.scan)
        event=threading.Event()
        def fixture(*a,**kw):
            event.set()
            return dict(events=[],sources=[])
        with patch.object(self.app,"schedule",side_effect=fixture):
            self.scan.start()
            try:
                self.assertTrue(self.scan.running)
                self.assertTrue(event.wait(2))
                self.scan.start()
                self.assertEqual(len(self.scan.threads),3)
            finally:
                self.scan.stop.set()
                for t in self.scan.threads:t.join(2)
    def test_all_sports_job_types(self):
        events=[sample(k,3,k) for k in feeds.SPORTS]
        self.scan.ingest(events)
        while self.scan.check_one():pass
        self.assertTrue(all(v["checked"]==1 for v in self.scan.report()["sports"].values()))

class Providers(unittest.TestCase):
    def test_espn_and_mismatches(self):
        e=hockey();row=player(e)
        def match(item):
            return broadcast.espn_match(e,broadcast.espn_rows(schedule(item)),feeds.ZONE)
        self.assertEqual(match(row),ESPN)
        for change in [dict(stme=sample("ice",3)["startUTC"]),dict(nme="Bentley vs. Cornell"),
                       dict(sctgys=[{"name":"NCAA Women's Hockey"}]),dict(tp="replay"),
                       dict(hrf=ESPN.replace(".com/",".com.fake/")),dict(hrf=ESPN+"?token=fake")]:
            self.assertIsNone(match(dict(row,**change)))
        self.assertIsNone(broadcast.one([ESPN,ESPN.replace("1111","5555")]))
    def test_tours_and_grand_slams(self):
        golf=sample(tag="golf",title="BMW Championship · Day 2",league="PGA Tour")
        self.assertTrue(broadcast.tour_match(golf,"BMW Championship: Main Feed (Second Round)","PGA Tour"))
        for name,league in [("BMW Championship: Featured Hole (Second Round)","PGA Tour"),
                            ("BMW Championship: Main Feed (Second Round)","LPGA Tour"),
                            ("BMW Championship: Main Feed (Third Round)","PGA Tour")]:
            self.assertFalse(broadcast.tour_match(golf,name,league))
        event=sample(tag="tennis",title="Wimbledon · Alex Doe vs. Nick Ray",league="Grand Slam tennis · Men's Singles")
        for title,group,valid in [("Nick Ray vs. Alex Doe","Wimbledon",True),("Nick Ray vs. Alex Doe","French Open",False),
                                  ("Other vs. Alex Doe","Wimbledon",False),("Nick Ray vs. Alex Doe","Wimbledon Women's Singles",False)]:
            self.assertEqual(broadcast.tour_match(event,title,group),valid)
        self.assertFalse(broadcast.tour_match(dict(event,title="Local Open · Alex Doe vs. Nick Ray"),"Alex Doe vs. Nick Ray","Local Open"))
    def test_match_round_and_day_feed_are_separate(self):
        def resolve(event, sport, group, name, day=None):
            item = dict(player(event), nme=name, ctgys=[{"name":sport}], sctgys=[{"name":group}])
            if day:
                item["stme"] = day + "T16:00:00Z"
            catalog = broadcast.Catalog(feeds.ZONE, lambda u:schedule(item) if u.startswith(broadcast.ESPN) else "")
            return catalog.find(event)
        golf = sample(tag="golf",title="BMW Championship · Day 2",league="PGA Tour")
        self.assertEqual(resolve(golf,"Golf","PGA Tour","BMW Championship: Main Feed (Second Round)"), ESPN)
        match = sample(tag="tennis",title="Wimbledon · Alex Doe vs. Nick Ray",league="Grand Slam tennis · Men's Singles")
        self.assertEqual(resolve(match,"Tennis","Wimbledon","Alex Doe vs. Nick Ray"), ESPN)
        self.assertIsNone(resolve(match,"Tennis","Wimbledon","Wimbledon: Day 1"))
        daily, = feeds.tournament_day(datetime(2027,6,28).date(),"tennis")
        def check(title, stamp="2027-06-28", sport="Tennis"):
            return resolve(daily,sport,"Wimbledon",title,stamp)
        self.assertEqual(check("Wimbledon: Day 1"), ESPN)
        self.assertEqual(check("2027 Wimbledon: Main Feed (Day 1)"), ESPN)
        for other in ("Wimbledon: Day 2","Wimbledon: Day 1 Court 3","Alex Doe vs. Nick Ray","US Open: Day 1"):
            self.assertIsNone(check(other))
        self.assertIsNone(check("Wimbledon: Day 1","2027-06-29"))
        self.assertIsNone(check("Wimbledon: Day 1",sport="Golf"))
    def test_cycling_stage_and_peacock(self):
        page='<table><tr><th>Race</th><th>Date &amp; Time</th><th>Watch/Stream</th></tr><tr><td>Stage 4</td><td>7/6/2027 9:00 AM ET</td><td><a href="'+PEACOCK+'">Peacock</a></td></tr></table>'
        stage,=feeds.parse_nbc_tour(page,datetime(2027,7,6).date(),feeds.ZONE)
        index=broadcast.Catalog(feeds.ZONE,lambda u:"")
        self.assertEqual(index.find(stage),PEACOCK)
        self.assertIsNone(index.find(dict(stage,stageStream="https://www.peacocktv.com/sports")))
        self.assertFalse(broadcast.race_match(stage,"Tour de France Femmes Stage 4"))
        self.assertFalse(broadcast.race_match(stage,"Tour de France Stage 5"))
    def test_flobikes_requires_us_listing_and_specific_stream(self):
        event=sample(tag="cycling",title="Paris-Roubaix",channels=["FloBikes"])
        meta=dict(start=event["startUTC"],numberOfDays=1)
        page='<a data-analytics-name="Paris-Roubaix" href="/events/123-paris-roubaix/information"><span data-event-meta="'+json.dumps(meta).replace('"','&quot;')+'"></span></a>'
        details={"@type":"SportsEvent","name":"Paris-Roubaix","startDate":event["startUTC"],"location":{"url":FLO}}
        def fetch(url):
            return page if url==feeds.FLO_WATCH_URL else '<script type="application/ld+json">'+json.dumps(details)+'</script>'
        self.assertEqual(broadcast.Catalog(feeds.ZONE,fetch).find(event),FLO)
        self.assertIsNone(broadcast.Catalog(feeds.ZONE,fetch).find(dict(event,broadcasts=[])))
        details["location"]["url"]="https://www.flobikes.com/live/123456?redirect=evil"
        self.assertIsNone(broadcast.Catalog(feeds.ZONE,fetch).find(event))

class API(unittest.TestCase):
    setUp=test_webapp.WebApp.setUp
    tearDown=test_webapp.WebApp.tearDown
    call=test_webapp.WebApp.call
    denied=test_webapp.WebApp.denied
    login=test_webapp.WebApp.login
    def test_private_status_and_exact_event_only(self):
        self.app.demo=False
        scan=self.app.scan=LinkScan(self.app,lambda:NOW)
        scan.catalog.fetch=lambda u:schedule(player(hockey()))
        self.app.apple.fetch=lambda u:""
        event=hockey()
        scan.ingest([event]);scan.check_one()
        self.denied(401,"/api/link-scan")
        self.denied(401,"/api/provider/resolve",method="POST",body=event)
        browser=self.login()
        data=json.loads(self.call("/api/link-scan?from=2026-12-27&to=2027-01-10",browser)[1])
        self.assertEqual(data["links"][0]["url"],ESPN)
        self.assertNotIn("schoolNames",str(data))
        self.denied(400,"/api/link-scan?from=2026-12-27&to=2027-03-01",browser)
        for change,answer in [(dict(providerURL="https://www.sling.com"),ESPN),(dict(title="Other at Union"),None)]:
            result=json.loads(self.call("/api/provider/resolve",token=self.key,web=False,method="POST",body=dict(event,**change))[1])
            self.assertEqual(result["providerURL"],answer)
            self.assertNotIn("live",result)
        self.app.store.save(event)
        with patch("server.schedule_now",return_value=NOW):
            result=json.loads(self.call("/api/state",token=self.key,web=False)[1])
            self.assertEqual(result["saved"][0]["providerURL"],ESPN)
