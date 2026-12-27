"""One local day on both sides of UTC midnight, independent of the system clock."""
import sys, unittest, tempfile
from pathlib import Path
from datetime import date, datetime
from unittest.mock import patch, Mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from feeds import build_event, ZONE
from server import Companion, game_options, on_schedule

NOW=datetime(2026,12,27,18,30,tzinfo=ZONE)

def row(name,day,hour,status="Scheduled"):
    start=datetime(2026,12,day,hour,0,tzinfo=ZONE) if hour is not None else None
    return build_event(name,name,"NHL",["hockey"],date(2026,12,day),start,["NHL Network"],"Test","",status)

class ScheduleTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.app=Companion(str(Path(temp.name)/"tv.db"),"test")

    def test_shared_schedule_earliest_first_without_deleting(self):
        rows=[row("tomorrow",28,8), row("yesterday",26,23,"Live"), row("tbd",27,None),
              row("final",27,15,"Final/OT"),row("late",27,22),row("live",27,17,"In Progress"),
              row("earlier",27,13),row("tonight",27,19),row("canceled",28,10,"Cancelled")]
        for event in rows:self.app.store.save(event)
        with patch("server.schedule_now",return_value=NOW), patch.object(self.app,"refresh_saved"), patch.object(self.app.apple,"prefetch"):
            state=self.app.state()
            self.assertEqual([e["id"] for e in state["saved"]],["live","tonight","late","tbd","tomorrow"])
            self.assertEqual(len(state["savedIds"]),len(rows))
            self.app.store.refresh_existing([row("live",27,17,"Final")])
            self.assertEqual([e["id"] for e in self.app.state()["saved"]],["tonight","late","tbd","tomorrow"])
        self.assertEqual(len(self.app.store.state()["saved"]),len(rows))
        with patch("server.schedule_now",return_value=NOW.replace(day=28,hour=1)),patch.object(self.app.apple,"prefetch"):
            self.assertEqual([g["id"] for g in self.app.state()["saved"]],["tomorrow"])

    def test_apple_final_and_live(self):
        index=Mock()
        record={"begins":NOW.timestamp()-900,"ends":NOW.timestamp()+100,"ended":False}
        index.known.return_value=[record]
        self.assertTrue(on_schedule(row("started",27,18),NOW,index))
        record["ended"]=True
        self.assertFalse(on_schedule(row("done",27,18,"Live"),NOW,index))

    def test_packages_respect_manual_settings_and_exclude_sling(self):
        self.app.store.channels({"CBSSN":[],"ESPN":["Sling TV","DIRECTV"],"Big Ten Network":["Other"]})
        state=self.app.state()
        defaults=state["channelDefaults"]
        for key in ("FOX","FS1","NHL Network","TNT","USA Network","NFL Network","Golf Channel"):
            self.assertEqual(defaults[key],["DIRECTV"])
        self.assertEqual(defaults["B1G+"],["B1G+"])
        for key in ("SEC Network+","ESPN+","ACC Network Extra"):
            self.assertEqual(defaults[key],["ESPN"])
        for key in ("CBS Sports Network","BTN","ESPN","NFL RedZone","Regional sports network","Peacock","Tennis Channel"):
            self.assertNotIn(key,defaults)
        self.assertEqual(state["channelAccess"],{"CBS Sports Network":[],"BTN":["Other"],"ESPN":["DIRECTV"]})
        e=game_options({"broadcasts":["SECN+","CBSSN","USA Net","B1G+"],"listedServices":["SlingTV","DIRECTV"]})
        self.assertEqual(e["broadcasts"],["SEC Network+","CBS Sports Network","USA Network","B1G+"])
        self.assertEqual(e["listedServices"],["DIRECTV"])
