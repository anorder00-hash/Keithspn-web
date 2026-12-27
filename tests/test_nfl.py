"""NFL search data and shared schedule regression tests. No network required."""
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from feeds import ZONE, fetch_day, published_nfl, parse_iso
from server import Companion, validate_event, validate_channels

DAY = date(2026, 12, 25)

def scoreboard(stamp="2026-12-25T18:00Z", event_id="401873141"):
    return json.dumps({"events": [{
        "id":event_id, "shortName":"GB @ CHI", "date":stamp,
        "status":{"type":{"description":"In Progress"}},
        "competitions":[{
            "competitors":[
                {"homeAway":"home","team":{"displayName":"Chicago Bears"}},
                {"homeAway":"away","team":{"displayName":"Green Bay Packers"}}],
            "geoBroadcasts":[
                {"region":"ca","media":{"shortName":"Canadian TV"}},
                {"region":"us","media":{"shortName":"Netflix"}},
                {"type":{"shortName":"Radio"},"media":{"shortName":"Radio"}}]
        }]
    }]})

class NFLTests(unittest.TestCase):
    def test_fox_default_only_applies_until_a_provider_is_chosen_or_cleared(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=str(Path(tmp)/"test.sqlite")
            app=Companion(path,"test")
            app.store.channels({"NBC":["Peacock"]})
            defaults=app.state()["channelDefaults"]
            self.assertEqual(defaults["FOX"],["DIRECTV"])
            self.assertNotIn("NBC",defaults)
            for services in (["Sling"],["Sling","DIRECTV"],[]):
                channels={"Fox":services,"NBC":["Peacock"]}
                app.store.channels(validate_channels(channels))
                state=Companion(path,"test").state()
                self.assertNotIn("FOX",state["channelDefaults"])
                self.assertNotIn("NBC",state["channelDefaults"])
                self.assertEqual(state["channelAccess"],{"Fox":[s for s in services if s!="Sling"],"NBC":["Peacock"]})
                self.assertEqual(app.store.state()["channelAccess"],channels)

    def test_outage_keeps_christmas_games_on_local_day_only(self):
        with patch("feeds.download",side_effect=OSError):
            result=fetch_day(DAY, sport="nfl")
            self.assertEqual(result["events"],published_nfl(ZONE))
            self.assertEqual([r["state"] for r in result["sources"]],["error","ok"])
            self.assertEqual([e["broadcasts"] for e in result["events"]],[["Netflix"],["Netflix"],["FOX"]])
            self.assertEqual([parse_iso(e["startUTC"]).astimezone(ZONE).strftime("%H:%M")
                              for e in result["events"]],["11:00","14:30","18:15"])
            self.assertEqual(fetch_day(date(2026,12,26),sport="nfl")["events"],[])
            self.assertEqual(len(fetch_day(date(2026,12,26),ZoneInfo("UTC"),sport="nfl")["events"]),1)
            self.assertEqual(fetch_day(DAY,sport="collegeFootball")["events"],[])
            all_sports=fetch_day(DAY)
            self.assertEqual([e for e in all_sports["events"] if "nfl" in e["categories"]],result["events"])

    def test_save_while_live_feed_is_loading_and_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=str(Path(tmp)/"test.sqlite")
            app=Companion(db,"test")
            app.listing_url=None
            game=app.state()["publishedNFL"][0]
            app.store.save(validate_event(game,ZONE))
            with patch("feeds.download",return_value=scoreboard("2026-12-25T18:05Z")) as gets:
                rows=app.schedule(DAY,sport="nfl")["events"]
            self.assertTrue(all("football/nfl/scoreboard?dates=" in call.args[0] for call in gets.call_args_list))
            self.assertEqual(len(rows),3)
            self.assertEqual(rows[0]["id"],game["id"])
            self.assertEqual(rows[0]["title"],"Green Bay Packers at Chicago Bears")
            self.assertEqual(rows[0]["status"],"In Progress")
            self.assertEqual(rows[0]["startUTC"],"2026-12-25T18:05:00Z")
            self.assertEqual(rows[0]["broadcasts"],["Netflix"])
            self.assertEqual(rows[0]["listedServices"],["Netflix"])
            self.assertFalse(rows[0]["featured"])
            app.store.save(validate_event(rows[0],ZONE))
            self.assertEqual(Companion(db,"test").store.state()["saved"],[rows[0]])
            self.assertEqual(app.state()["channelAccess"],{})
            app.store.remove(game["id"])
            self.assertEqual(app.state()["saved"],[])

    def test_live_only_date_and_synthetic_demo_are_separate(self):
        other=date(2027,1,3)
        with patch("feeds.download",return_value=scoreboard("2027-01-03T20:25Z","other")):
            rows=fetch_day(other,sport="nfl")["events"]
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["title"],"Green Bay Packers at Chicago Bears")
        self.assertEqual(rows[0]["listedServices"],["Netflix"])
        with tempfile.TemporaryDirectory() as tmp:
            app=Companion(str(Path(tmp)/"test.sqlite"),"test",demo=True)
            self.assertFalse(app.state()["publishedNFL"])
            rows=app.schedule(DAY,sport="nfl")["events"]
            self.assertEqual(len(rows),1)
            self.assertIn("(demo)",rows[0]["title"])
