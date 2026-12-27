import unittest, tempfile, threading, json, secrets, sqlite3, struct, sys
from datetime import date
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen, Request
from urllib.error import HTTPError
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from server import Companion, make_handler, PUBLIC_FILES, validate_event
from feeds import tournament_day, tennis_rows, sport_event, build_event, ZONE

class WebApp(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=str(Path(self.tmp.name)/"house.sqlite3")
        self.key=secrets.token_urlsafe(32)
        self.app=Companion(self.path,self.key,demo=True)
        self.http=ThreadingHTTPServer(('127.0.0.1',0),make_handler(self.app))
        self.thread=threading.Thread(target=self.http.serve_forever,kwargs={'poll_interval':0.01},daemon=True)
        self.thread.start()
    def tearDown(self):
        self.http.shutdown();self.http.server_close();self.thread.join(timeout=3);self.tmp.cleanup()
    def call(self,route,cookie="",token="",body=None,method="GET",web=True,more=None):
        head={"X-KeithSPN":"web"} if web else {}
        if cookie:head['Cookie']=cookie
        if token:head['Authorization']='Bearer '+token
        if body is not None:head['Content-Type']='application/json'
        head.update(more or {})
        request=Request("http://127.0.0.1:"+str(self.http.server_port)+route,headers=head,method=method,
                        data=json.dumps(body).encode() if body is not None else None)
        with urlopen(request,timeout=4) as r:return r.headers,r.read()
    def denied(self,status,*args,**kwargs):
        with self.assertRaises(HTTPError) as error:self.call(*args,**kwargs)
        self.assertEqual(error.exception.code,status)
    def login(self,remember=False,old=""):
        head,_=self.call("/api/session",cookie=old,token=self.key,method="POST",more={"X-KeithSPN-Remember":"yes" if remember else "no"})
        header=head['Set-Cookie']
        for flag in ("Secure","HttpOnly","SameSite=Strict","Path=/"):self.assertIn(flag,header)
        self.assertEqual("Max-Age=7776000" in header,remember)
        self.assertNotIn(self.key,header)
        return header.split(';')[0]
    def test_assets_scope_and_content_types(self):
        for file,mime in PUBLIC_FILES.items():
            head,raw=self.call("/"+file)
            self.assertEqual(head['Content-Type'],mime)
            self.assertTrue(raw)
            if file.endswith('webmanifest'):
                manifest=json.loads(raw)
                self.assertEqual(manifest["display"],"standalone")
                for icon in manifest['icons']:
                    image=self.call(icon['src'])[1]
                    self.assertEqual('x'.join(map(str,struct.unpack('>II',image[16:24]))),icon['sizes'])
        self.denied(404,"/server.py");self.denied(404,"/house.sqlite3")
    def test_two_clients_and_restart(self):
        mac=self.login();phone=self.login(True)
        self.assertNotEqual(mac,phone)
        event=json.loads(self.call('/api/calendar?from=2027-06-28&to=2027-07-11&sport=tennis',mac)[1])['events'][0]
        self.call('/api/saved',mac,body=event,method="POST")
        self.call('/api/channels',mac,body={'ESPN':['Sling']},method='PUT')
        restart=Companion(self.path,self.key)
        self.assertTrue(restart.valid_session(phone.split('=')[1]))
        state=json.loads(self.call('/api/state',phone)[1])
        self.assertEqual(state['saved'][0]['title'],event['title'])
        self.assertEqual(state['channelAccess'],{'ESPN':[]})
        self.assertNotIn('Sling',state['services'])
        self.assertEqual(restart.store.state()['channelAccess'],{'ESPN':['Sling']})
        self.call('/api/saved?id='+event['id'],phone,method="DELETE")
        self.assertEqual(json.loads(self.call('/api/state',mac)[1])['saved'],[])
        self.assertEqual(json.loads(self.call('/api/state',token=self.key,web=False)[1])['saved'],[])
    def test_auth_boundary(self):
        self.denied(401,"/api/state")
        self.denied(401,"/api/session",token='incorrect',method="POST")
        self.denied(403,"/api/session",token=self.key,method="POST",web=False)
        cookie=self.login()
        self.denied(401,"/api/state",cookie=cookie,web=False)
        self.denied(401,"/api/channels",cookie=cookie,body={},method="PUT",more={"Sec-Fetch-Site":"cross-site"})
        self.denied(401,"/api/session",cookie=cookie,method="POST")
        self.denied(401,"/api/state",cookie=cookie,token="wrong")
        self.assertNotIn(self.key,self.call("/api/state",cookie)[1].decode())
    def test_logout_expiry_rotation(self):
        cookie=self.login(True);new=self.login(True,cookie)
        self.denied(401,"/api/state",cookie)
        with sqlite3.connect(self.path) as db:
            digest=db.execute('select digest from web_sessions').fetchone()[0]
            self.assertNotIn(new.split('=')[1],digest)
        self.assertFalse(Companion(self.path,"a-different-valid-key-for-testing").valid_session(new.split('=')[1]))
        header,_=self.call('/api/session',new,method="DELETE")
        self.assertIn('Max-Age=0',header["Set-Cookie"])
        self.denied(401,'/api/state',new)
        short=self.login()
        with patch('server.clock.time',return_value=4000000000):self.assertFalse(self.app.valid_session(short.split('=')[1]))
    def test_tennis_restricted_and_other_categories(self):
        for day,title in [('2027-01-17','Australian Open'),('2027-05-23','French Open'),('2027-06-28','Wimbledon'),('2027-08-29','US Open')]:
            e=tournament_day(date.fromisoformat(day),'tennis')[0]
            self.assertIn(title,e['title'])
            self.assertIsNone(e['startUTC'])
            self.assertEqual(validate_event(e,ZONE)['title'],e['title'])
        with self.assertRaises(ValueError):validate_event(dict(e,title="Miami Open"),ZONE)
        self.assertEqual(tournament_day(date(2027,4,8),'tennis'),[])
        self.assertTrue(tournament_day(date(2027,4,8),'golf'))
        self.assertTrue(sport_event(dict(e,title="Wisconsin Badgers",league="Women’s college hockey",categories=['collegeHockey']))['featured'])
    def test_arizona_match(self):
        m={'id':'15','startDate':'2027-06-01T03:00:00Z',
           'competitors':[{'athlete':{'displayName':name}} for name in ['A','B']]}
        data={'events':[{'name':name,'groupings':[{'competitions':[m]}]} for name in ['Roland-Garros','Miami Open','US Open Cup']]}
        rows=tennis_rows(data,date(2027,5,31),ZONE,'wta')
        self.assertEqual(len(rows),1)
        self.assertIn('French Open',rows[0]['title'])

if __name__=='__main__':unittest.main()
