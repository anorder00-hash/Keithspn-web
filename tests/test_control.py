"""Website access, draft isolation, playback rules and opt-in diagnostics."""
from copy import deepcopy
from datetime import datetime,timedelta
from hashlib import sha256
import json,secrets,sys,unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import control,server,feeds,apple,link_scan,test_webapp
from test_link_scan import ESPN

class Admin(unittest.TestCase):
    call=test_webapp.WebApp.call
    denied=test_webapp.WebApp.denied
    login=test_webapp.WebApp.login
    tearDown=test_webapp.WebApp.tearDown

    def setUp(self):
        test_webapp.WebApp.setUp(self)
        self.app.demo=False
        self.app.apple.fetch=lambda u:""
        self.app.refresh_saved=lambda *a:None
        self.scan=self.app.scan=link_scan.LinkScan(self.app)
        self.scan.catalog.fetch=lambda u:""
        self.headers={"X-KeithSPN":"admin"}
        self.activation=secrets.token_urlsafe()
        self.ctrl=self.app.control
        self.ctrl.verifier=sha256(self.activation.encode()).hexdigest()
        self.pw=secrets.token_urlsafe()
        self.form=dict(key=self.key,password=self.pw,code=self.activation)
        self.owner=""
        self.day=datetime.now(self.app.zone).date()+timedelta(days=1)
        dt=datetime.combine(self.day,datetime.min.time(),tzinfo=self.app.zone)+timedelta(hours=17)
        self.event=feeds.build_event("ice","Falcons at Tigers","Men’s college hockey",
                                     ["collegeHockey"],self.day,dt,["ESPN+"],"Fixture","")

    def activate(self):
        h,_=self.call("/api/admin/login",method="POST",body=self.form,more=self.headers)
        self.owner=h['Set-Cookie'].split(';')[0]
        for flag in ["Secure","SameSite=Strict","HttpOnly","Path=/"]:self.assertIn(flag,h["Set-Cookie"])
        return self.admin("settings")

    def admin(self,path,**kw):
        return json.loads(self.call("/api/admin/"+path,self.owner,body=kw,method="POST",more=self.headers)[1])

    def forbidden(self,status,path,**kw):
        self.denied(status,"/api/admin/"+path,self.owner,body=kw,method="POST",more=self.headers)

    def test_separate_owner_and_household_sessions(self):
        self.assertNotIn(self.activation,self.call("/admin")[1].decode())
        self.denied(404,"/control.py")
        self.forbidden(401,"login",**dict(self.form,code="incorrect"))
        self.forbidden(401,"login",**dict(self.form,key="wrong"))
        self.denied(403,"/api/admin/login",method="POST",body=self.form,more=dict(self.headers,**{"Sec-Fetch-Site":"cross-site"}))
        home=self.login(True)
        self.activate()
        self.denied(401,"/api/admin/settings",home,method="POST",body={},more=self.headers)
        self.denied(401,"/api/admin/settings",token=self.key,method="POST",body={},more=self.headers)
        self.denied(401,"/api/state",self.owner)
        self.denied(403,"/api/channels",home,body={},method="PUT")
        self.denied(403,"/api/auto-select",token=self.key,body={"allowed":True},method="PUT")
        self.forbidden(401,"login",**dict(self.form,password=secrets.token_urlsafe()))
        body=self.call("/api/state",home)[1].decode()
        for raw in (self.pw,self.activation,self.key,"admin_sessions","reports","draft","csv"):
            self.assertNotIn(raw,body)
        new=secrets.token_hex()
        self.admin("password",password=self.pw,newPassword=new)
        self.forbidden(401,"settings")
        self.forbidden(401,"login",password=self.pw)
        self.admin("login",password=new)
        self.assertEqual(self.call("/api/state",home)[0]["Cache-Control"],"no-store")

    def test_learn_restricted_to_owner(self):
        self.activate()
        link="https://sports.apple.com/event/umc.cse.48yduygbm3nqw06291xdzb4dn"
        self.denied(403,"/api/apple/import",token=self.key,body=dict(url=link),method="POST")
        self.forbidden(400,"learn",url="https://example.com")
        with patch.object(self.app.apple,"learn",return_value=dict(title="Test",sport="hockey",day=str(self.day))),patch.object(self.scan,"retry_unmatched") as retry:
            self.assertEqual(self.admin("learn",url=link)["title"],"Test")
            retry.assert_called_once_with("hockey")

    def test_automatic_provider_requires_current_check(self):
        self.activate()
        self.scan.ingest([self.event])
        self.scan.remember(self.event,ESPN,"ready")
        self.assertEqual(self.app.allowed_game(self.event)["providerURL"],ESPN)
        with self.app.store.connect() as db:db.execute("UPDATE link_jobs SET checked=0")
        self.assertIsNone(self.app.allowed_game(self.event))

    def test_validation_and_stale_draft(self):
        start=self.activate()
        for props in [dict(delay=True),dict(delay=99),dict(providers=["Sling TV"]),dict(select="yes"),
                      dict(sports=[]),dict(channels={"FOX":["Sling"]}),dict(exclude=["made up"]),
                      dict(csv="no columns"),dict(csv="date,time,sport,title,channel\n2027-01-01,17:45,tennis,Local Cup,ESPN")]:
            self.forbidden(400,"draft",sequence=1,settings=dict(start["draft"],**props))
        p=dict(start["draft"],select=True,delay=9,links={"ice":{"url":"https://not-allowed.example"}})
        self.assertEqual(self.admin("draft",settings=p,sequence=1)["draft"]["links"],{})
        self.forbidden(409,"draft",settings=p,sequence=1)
        self.forbidden(400,"publish",sequence=2)
        self.assertFalse(self.app.state()["allowDirectvSelect"])
        self.admin("publish",sequence=2,confirmSelect=True)
        self.assertTrue(self.app.state()["allowDirectvSelect"])
        self.assertEqual(self.app.state()["clientSettings"]["delay"],9)

    def test_draft_publish_restore_restart(self):
        self.app.store.channels({"FOX":["DIRECTV","Sling"],"ESPN+":["ESPN"]})
        self.app.store.save(self.event)
        self.scan.seed_saved()
        initial=self.activate()
        self.assertEqual(initial["draft"]["channels"]["FOX"],["DIRECTV"])
        self.assertFalse(self.app.state()["saved"][0]["featured"])
        settings=dict(initial["draft"],home="saved",teams=["Falcons"],largeText=True,accent="blue")
        self.admin("draft",settings=settings,sequence=1)
        self.assertEqual(self.app.state()["clientSettings"]["home"],"today")
        result=self.admin("simulate",sequence=2,id="ice")
        self.assertTrue(result["draft"]["favorite"])
        self.assertFalse(result["live"]["favorite"])
        self.assertEqual(result["draft"]["preferred"],"ESPN")
        self.admin("publish",sequence=2)
        self.assertTrue(self.app.state()["saved"][0]["featured"])
        with self.app.store.connect() as db:self.assertEqual(db.execute("SELECT favorite FROM link_jobs").fetchone()[0],1)
        self.admin("restore",id=1,sequence=3)
        self.assertTrue(self.app.state()["clientSettings"]["largeText"])
        self.admin("publish",sequence=4)
        other=server.Companion(self.path,self.key)
        self.assertEqual(other.state()["clientSettings"]["revision"],3)
        self.assertFalse(other.state()["clientSettings"]["largeText"])
        self.assertEqual(other.state()["saved"][0]["id"],"ice")
        self.assertFalse(other.control.valid(self.owner.split("=")[-1]))

    def test_new_sport_and_import_with_isolated_preview(self):
        p=self.activate()["draft"]
        p["sports"]=["custom","nba"]
        p["label"]="World Cup"
        p["csv"]="date,time,sport,title,channel\n"+str(self.day)+",18:30,World Cup,Team A at Team B,FS1"
        self.admin("draft",sequence=1,settings=p)
        basketball=dict(self.event,categories=["nba"],title="A at B",id="nba",league="NBA")
        with patch("feeds.espn",return_value=[basketball]):
            test=self.admin("games",sequence=2,day=str(self.day),fresh=True)
            self.assertEqual(len(test["events"]),2)
            self.assertEqual(self.app.cache,{})
            self.assertEqual(self.app.state()["saved"],[])
            self.assertFalse(self.scan.check_one())
            self.admin("publish",sequence=2)
            data=self.app.schedule(self.day)
            self.assertEqual(len(data["events"]),2)
            self.assertEqual([v["id"] for v in self.app.state()["sportOptions"]],["all","nba","custom"])
            self.assertEqual(self.scan.report()["sports"]["custom"]["total"],1)
            self.assertEqual(len(self.app.schedule(self.day,sport="custom")["events"]),1)

    def test_link_changes_are_exact_and_require_simulation(self):
        self.activate()
        self.scan.ingest([self.event])
        self.app.store.save(self.event)
        for url in ["https://www.sling.com",ESPN+"?foo=1","https://www.peacocktv.com/sports",
                    ESPN.replace('espn.com','espn.com.fake'),"shortcuts://foo"]:
            self.forbidden(400,"simulate",url=url,id="ice",sequence=1,mode="replace")
        result=self.admin("simulate",id="ice",sequence=1,mode="replace",url=ESPN)
        self.assertEqual(result["draft"]["link"],ESPN)
        self.assertEqual(result["live"]["kind"],"app")
        self.forbidden(400,"link",sequence=1,id="other",proof=result["proof"])
        self.admin("link",sequence=1,id="ice",proof=result["proof"])
        self.assertNotIn("providerURL",self.app.state()["saved"][0])
        self.admin("publish",sequence=2)
        def resolve(**kw):
            return json.loads(self.call('/api/provider/resolve',token=self.key,method='POST',body=dict(self.event,**kw))[1])
        self.assertEqual(resolve()["providerURL"],ESPN)
        self.assertIsNone(resolve(title="Different teams")["providerURL"])
        self.assertFalse(self.app.state()["saved"][0]["playback"]["directOnly"])
        self.assertEqual(self.scan.report()["sports"]["collegeHockey"]["ready"],1)
        staged=self.admin("simulate",id="ice",sequence=3,mode="block")
        self.admin("link",sequence=3,id="ice",proof=staged["proof"])
        self.admin("publish",sequence=4)
        self.assertIsNone(resolve()["providerURL"])
        self.assertEqual(self.app.state()["saved"][0]["playback"]["kind"],"blocked")
        self.denied(400,'/api/app/resolve',token=self.key,method='POST',body=self.event)
        self.denied(400,'/api/apple/resolve',token=self.key,method='POST',body=self.event)

    def test_search_isolated_retry_and_disabled_provider(self):
        self.activate()
        self.scan.ingest([self.event])
        self.scan.remember(self.event,ESPN,"ready")
        reply=self.admin("simulate",sequence=1,id="ice",fresh=True)
        self.assertEqual(reply["live"]["link"],ESPN)
        self.assertEqual(reply["draft"]["kind"],"app")
        self.assertEqual(self.scan.verified_provider(self.event),ESPN)
        self.assertEqual(self.admin("retry",sport="all")["count"],0)
        self.assertEqual(self.admin("retry",id="ice")["count"],1)
        settings=self.ctrl.info()["draft"]
        settings["providers"].remove("ESPN")
        self.admin("draft",sequence=1,settings=settings)
        self.admin("publish",sequence=2)
        e=self.app.annotate([self.event])[0]
        self.assertEqual(e["playback"]["kind"],"pending")
        self.assertNotIn("providerURL",e)
        self.assertEqual(self.scan.report(str(self.day),str(self.day))["links"],[])
        self.assertIsNone(json.loads(self.call("/api/provider/resolve",token=self.key,method="POST",body=e)[1])["providerURL"])

    def test_recurring_csv_restricts_host_and_format(self):
        p=self.activate()["draft"]
        for url in ["https://example.org/feed.csv","https://raw.githubusercontent.com/a/b/c/file.csv?key=x",
                    "https://raw.githubusercontent.com/a/b/c/../file.csv","http://raw.githubusercontent.com/a/b/c/file.csv"]:
            self.forbidden(400,"draft",settings=dict(p,feed=url),sequence=1)
        p["feed"]="https://raw.githubusercontent.com/example-org/demo/main/sports.csv"
        p["sports"]=["custom"]
        self.admin("draft",settings=p,sequence=1)
        with patch("control.build_opener") as opener:
            result=opener.return_value.open.return_value.__enter__.return_value
            result.status=200
            result.read.return_value=("date,time,sport,title,channel"+"\n"+str(self.day)+",14:00,custom,Example,FOX").encode()
            readings=self.admin("games",sequence=2,day=str(self.day),fresh=True)
            self.assertEqual(readings["events"][0]["title"],"Example")
            self.assertEqual(opener.return_value.open.call_args.args[0].full_url,p["feed"])
            self.assertNotIn(self.key,str(opener.return_value.open.call_args.args[0].headers))
        control.schedule_cache.clear()

    def test_service_order_and_sling_exclusion(self):
        p=self.activate()["draft"]
        p["channels"]["ESPN"]=["ESPN","DIRECTV"]
        e=dict(self.event,broadcasts=["ESPN"],listedServices=["Sling TV","Sling","Sling Orange"])
        self.assertEqual(control.channel_services(e,p),["DIRECTV","ESPN"])
        p["providers"]=["ESPN","DIRECTV"]
        self.assertEqual(control.channel_services(e,p),["ESPN","DIRECTV"])
        self.assertNotIn("Sling",str(control.apply_policy(e,p,datetime.now(self.app.zone))["playback"]))
        self.assertEqual(control.channel_services(dict(e,broadcasts=["Netflix"]),p),[])

    def test_phone_reports_ticket_expiry_and_no_secrets(self):
        self.activate()
        self.scan.ingest([self.event])
        tag=secrets.token_hex(6)
        body=dict(device=tag,result="connected",revision=1)
        def report(**kw):
            return json.loads(self.call("/api/device",token=self.key,body=dict(body,**kw),method="POST")[1])
        self.denied(401,"/api/device",method="POST",body=body)
        self.denied(403,"/api/device",self.login(),method="POST",body=body)
        self.denied(400,"/api/device",token=self.key,method="POST",body=dict(body,message="unexpected"))
        self.assertEqual(report(),{})
        self.admin("invite",device=tag,revision=1,id="ice")
        message=report()
        self.assertEqual(message["game"]["playback"]["preferred"],"ESPN")
        self.assertNotIn("select",message["game"])
        self.assertNotIn("ticket",str(self.admin("diagnostics")))
        report(result="declined",ticket=message["ticket"])
        self.assertEqual(report(),{})
        self.admin("invite",device=tag,revision=1,id="ice")
        with self.app.store.connect() as db:db.execute("UPDATE invites SET expires=0")
        self.assertEqual(report(),{})
        self.assertEqual(self.admin("clear")["reports"],[])

if __name__=="__main__":unittest.main()
