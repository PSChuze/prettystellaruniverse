"""The website's friend finder on the account API (server/psu/login.py link_characters / link_friend_request):
who is listed and how each character stands with the viewer's, the rules a website partner card offer goes
through, the signed HTTP routes, and the game showing a stored offer as its own card offer (psu/social.py)."""
import json
import os
import shutil
import struct
import sys
import tempfile
import time
import unittest
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "..", "server")
LOGS = tempfile.mkdtemp(prefix="psu-friends-logs-")
os.environ["PSU_LOG_DIR"] = LOGS
sys.path[:0] = [SERVER]
from psu import db as dbm, gamelink, login, social  # noqa: E402

A, B, C, D = 0x11111111, 0x22222222, 0x33333333, 0x44444444
SECRET = b"s" * 40


def raw_char(name, cls=0):
    """A 0x0D02 body as the client sends it: name UTF-16 at +0x28, race, gender, class at +0x6A, appearance."""
    return bytes(0x28) + name.encode("utf-16-le").ljust(0x40, b"\0") + bytes([0, 1, cls]) + bytes(97)


def cid(gid, slot):
    return gid * 0x100 + slot


class Friends(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp(prefix="psu-friends-")
        login.STATE_DIR = social.STATE_DIR = self.state
        dbm._DB = None
        social.PENDING_CARD.clear()
        quiet = mock.patch.object(login, "event")          # observe.event also prints each line
        self.events = quiet.start()
        self.addCleanup(quiet.stop)
        self.db = dbm.DB(self.state)
        for name, gid in (("alice", A), ("bob", B), ("carol", C), ("dave", D)):
            self.db.c.execute("INSERT INTO accounts VALUES (?, ?, ?, ?, ?, ?)", (name, gid, b"", b"", time.time(), None))
        self.char(A, 0, "Aya", cls=2, level=37)
        self.char(A, 2, "Aki", cls=11, level=120)
        self.char(B, 0, "Bel", cls=0, level=5)
        self.char(C, 1, "Cid")
        self.char(D, 0, "Dan", level=9)

    def tearDown(self):
        self.db.c.close()
        if dbm._DB is not None:
            dbm._DB.c.close()
            dbm._DB = None
        shutil.rmtree(self.state, ignore_errors=True)

    def char(self, gid, slot, name, cls=None, level=None):
        self.db.save_character(gid, slot, name, raw_char(name, cls or 0))
        st = {}
        if cls is not None:
            st["cls"] = cls
        if level is not None:
            st["level"] = level
        self.db.save_char_state(gid, slot, st)

    def give_card(self, holder, owner_gid, owner_slot, slot=0):
        """`holder`'s account keeps the partner card of character owner_gid / owner_slot, as 0x1504 stores it."""
        owner = social.OfferedCard(None, owner_gid, self.db.characters(owner_gid)[owner_slot], "psu")
        self.db.store_card(holder, slot, social.card_record(owner))

    def request(self, src, dst):
        return login.link_friend_request({"from_key": f"{src[0]:08x}", "from_character": cid(*src),
                                          "to_key": f"{dst[0]:08x}", "to_character": cid(*dst)})

    def chars(self, keys, viewer=None):
        req = {"keys": [f"{k:08x}" if isinstance(k, int) else k for k in keys]}
        if viewer is not None:
            req["viewer_keys"] = [f"{k:08x}" for k in viewer]
        return login.link_characters(req)

    # --- /v1/characters --------------------------------------------------------------------------------

    def test_lists_named_characters_with_class_and_level(self):
        res = self.chars([A, C])
        self.assertTrue(res["ok"])
        self.assertEqual(res["accounts"][f"{A:08x}"], [
            {"id": cid(A, 0), "name": "Aya", "takes_requests": True, "job": "Force", "level": 37},
            {"id": cid(A, 2), "name": "Aki", "takes_requests": True, "job": "Acrotecher", "level": 120}])
        self.assertEqual(res["accounts"][f"{C:08x}"], [{"id": cid(C, 1), "name": "Cid", "takes_requests": True}])

    def test_leaves_out_unknown_banned_and_bad_keys(self):
        self.db.ban(B, time.time() + 3600, "test")
        res = self.chars([B, 0x55555555, "zz", "123", None, A])
        self.assertEqual(list(res["accounts"]), [f"{A:08x}"])

    def test_refuses_too_many_keys(self):
        self.assertEqual(self.chars([A] * 51), {"ok": False, "error": "bad_request"})
        self.assertEqual(login.link_characters({"keys": [], "viewer_keys": "x"})["error"], "bad_request")
        self.assertEqual(login.link_characters({"keys": "x"})["error"], "bad_request")

    def test_viewer_lists_are_empty_without_history(self):
        row = self.chars([B], viewer=[A])["accounts"][f"{B:08x}"][0]
        self.assertEqual((row["friends_with"], row["pending_with"], row["asked_by"]), ([], [], []))

    def test_friends_with_is_the_target_account_holding_the_viewers_card(self):
        self.give_card(B, A, 2)
        row = self.chars([B], viewer=[A])["accounts"][f"{B:08x}"][0]
        self.assertEqual(row["friends_with"], [cid(A, 2)])
        # the viewer holding the target's card is not the same: A's own card is still not with B
        self.give_card(C, A, 0)
        self.give_card(A, D, 0)
        row = self.chars([D], viewer=[A])["accounts"][f"{D:08x}"][0]
        self.assertEqual(row["friends_with"], [])

    def test_pending_and_asked_by_follow_website_offers(self):
        self.assertEqual(self.request((A, 0), (B, 0)), {"ok": True})
        self.assertEqual(self.request((B, 0), (A, 2)), {"ok": True})
        row = self.chars([B], viewer=[A])["accounts"][f"{B:08x}"][0]
        self.assertEqual(row["pending_with"], [cid(A, 0)])
        self.assertEqual(row["asked_by"], [cid(A, 2)])
        # a member with two accounts: ids never collide, and both accounts count
        self.assertEqual(self.request((C, 1), (B, 0)), {"ok": True})
        row = self.chars([B], viewer=[A, C])["accounts"][f"{B:08x}"][0]
        self.assertEqual(row["pending_with"], [cid(A, 0), cid(C, 1)])

    # --- /v1/friend-request ----------------------------------------------------------------------------

    def assert_refused(self, res, error):
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], error)
        self.assertTrue(res["message"].endswith("."), res["message"])

    def test_checks_each_character_belongs_to_its_key(self):
        self.assert_refused(login.link_friend_request({"from_key": f"{A:08x}", "from_character": cid(B, 0),
                                                       "to_key": f"{B:08x}", "to_character": cid(B, 0)}), "unknown")
        self.assert_refused(self.request((A, 1), (B, 0)), "unknown")          # empty slot
        self.assert_refused(login.link_friend_request({"from_key": f"{A:08x}", "from_character": True,
                                                       "to_key": f"{B:08x}", "to_character": cid(B, 0)}), "unknown")
        self.db.ban(B, time.time() + 3600)
        self.assert_refused(self.request((A, 0), (B, 0)), "unknown")
        self.assertEqual(self.db.card_offers(gid=A), [])

    def test_own_account(self):
        self.assert_refused(self.request((A, 0), (A, 2)), "self")

    def test_blacklist_either_way(self):
        self.db.set_blacklist(B, A, struct.pack("<I", A) + bytes(0x44))
        self.assert_refused(self.request((A, 0), (B, 0)), "blacklist")
        self.assert_refused(self.request((B, 0), (A, 0)), "blacklist")
        self.assertEqual(self.request((C, 1), (B, 0)), {"ok": True})

    def test_already_holds_the_card_or_already_offered(self):
        self.give_card(B, A, 0)
        self.assert_refused(self.request((A, 0), (B, 0)), "friends")
        self.assertEqual(self.request((A, 2), (B, 0)), {"ok": True})        # another character of the account
        self.assert_refused(self.request((A, 2), (B, 0)), "exists")

    def test_full_card_list_and_waiting_caps(self):
        for slot in range(social.MAX_CARDS):
            self.db.store_card(D, slot, bytes(0x1D4))
        self.assert_refused(self.request((A, 0), (D, 0)), "full")
        with mock.patch.object(login, "LINK_MAX_WAITING", 1):
            self.assertEqual(self.request((A, 0), (B, 0)), {"ok": True})
            self.events.assert_called_once_with(ev="card_offer_web", id=1, sender="0x11111111/0", to="0x22222222/0")
            self.assert_refused(self.request((C, 1), (B, 0)), "waiting_them")
            self.assert_refused(self.request((A, 2), (C, 1)), "waiting_me")

    def test_new_character_in_the_slot_drops_its_offers(self):
        self.request((A, 0), (B, 0))
        self.request((B, 0), (C, 1))
        self.db.save_character(B, 0, "Bea", raw_char("Bea"))
        self.assertEqual(self.db.card_offers(to_gid=B) + self.db.card_offers(gid=B), [])

    # --- the routes over signed HTTP -------------------------------------------------------------------

    def test_signed_routes(self):
        with mock.patch.object(gamelink, "SECRET", SECRET):
            srv = gamelink.serve({"/v1/characters": login.link_characters,
                                  "/v1/friend-request": login.link_friend_request}, 0, log=lambda m: None)
        try:
            port = srv.server_address[1]

            def post(path, obj, secret=SECRET):
                body = json.dumps(obj).encode()
                ts = str(int(time.time()))
                req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, method="POST", headers={
                    "Content-Type": "application/json", "X-Timestamp": ts,
                    "X-Signature": gamelink.signature(secret, ts, body)})
                try:
                    with urllib.request.urlopen(req, timeout=5) as r:
                        return r.status, json.load(r)
                except urllib.error.HTTPError as e:
                    return e.code, None

            with mock.patch.object(gamelink, "SECRET", SECRET):
                self.assertEqual(post("/v1/friend-request", {"from_key": f"{A:08x}", "from_character": cid(A, 0),
                                                             "to_key": f"{B:08x}", "to_character": cid(B, 0)}),
                                 (200, {"ok": True}))
                code, res = post("/v1/characters", {"keys": [f"{B:08x}"], "viewer_keys": [f"{A:08x}"]})
                self.assertEqual(code, 200)
                self.assertEqual(res["accounts"][f"{B:08x}"][0]["pending_with"], [cid(A, 0)])
                self.assertEqual(post("/v1/characters", {"keys": []}, secret=b"x" * 40)[0], 401)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_main_serves_both_routes(self):
        import inspect
        src = inspect.getsource(login.main)
        self.assertIn('"/v1/characters": link_characters', src)
        self.assertIn('"/v1/friend-request": link_friend_request', src)

    # --- the game shows a stored offer -----------------------------------------------------------------

    def player(self, gid, slot):
        p = mock.Mock()
        p.gid, p.slot, p.lid, p.game = gid, slot, 7, "psu"
        p.raw = self.db.characters(gid)[slot]
        return p

    def test_game_shows_offer_and_drops_it_once_answered(self):
        self.request((A, 2), (B, 0))
        self.request((C, 1), (B, 0))
        bel = self.player(B, 0)
        sent = []
        with mock.patch.object(social.WORLD, "relay", lambda p, data, what: sent.append((p, data, what))), \
                mock.patch.object(social, "offer_later") as later:
            oid = social.offer_card(bel)
            self.assertIsNotNone(oid)
            self.assertIsNone(social.offer_card(bel))                 # one open offer at a time
            (p, data, what), = sent
            self.assertIs(p, bel)
            rec = data[8 + 0x24:]
            self.assertEqual(struct.unpack_from(">H", data, 4)[0], 0x1503)
            self.assertEqual(rec[:0x40], raw_char("Aki")[0x28:0x68])
            self.assertEqual(struct.unpack_from("<I", rec, 0x48)[0], A)
            self.assertNotEqual(rec[0x42], 11)                        # Acrotecher shown to a PSU disc as PSU's
            sender = social.PENDING_CARD.pop(B)
            self.assertEqual((sender.gid, sender.game), (A, "aoti"))  # the disc from its class (no game kept)
            social.card_answered(bel, sender)
            later.assert_called_once()
        left = self.db.card_offers(to_gid=B)
        self.assertEqual([o[1:3] for o in left], [(C, 1)])

    def test_game_skips_other_slot_and_drops_offer_from_banned(self):
        self.request((A, 0), (B, 0))
        self.request((C, 1), (B, 0))
        self.db.ban(A, time.time() + 3600)
        with mock.patch.object(social.WORLD, "relay", lambda *a: None):
            self.assertIsNone(social.offer_card(self.player(D, 0)))
            social.offer_card(self.player(B, 0))
        self.assertEqual(social.PENDING_CARD[B].gid, C)
        self.assertEqual([o[1] for o in self.db.card_offers(to_gid=B)], [C])

    def test_in_game_offer_is_not_a_website_offer(self):
        self.request((A, 0), (B, 0))
        social.card_answered(self.player(B, 0), mock.Mock(spec=["gid", "raw", "game"]))
        social.card_answered(self.player(B, 0), None)
        self.assertEqual(len(self.db.card_offers(to_gid=B)), 1)


if __name__ == "__main__":
    unittest.main()
