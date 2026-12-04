import unittest
from unittest.mock import Mock

import notifier as n


CID = "UC" + "a" * 22
VID = "a12345abcde"
SRC = {"id": CID, "name": "Example"}
CFG = {"guild_id": "101", "channel_id": "202", "bot_id": "303", "sources": [SRC], "skip": []}


def listing(style, owner=CID):
    card = {"contentType": "LOCKUP_CONTENT_TYPE_VIDEO", "contentId": VID, "contentImage": {
        "thumbnailViewModel": {"overlays": [{"thumbnailOverlayBadgeViewModel": {
            "thumbnailBadges": [{"thumbnailBadgeViewModel": {"badgeStyle": style}}]}}]}}}
    tab = {"selected": True, "title": "Live", "content": {"richGridRenderer": {
        "contents": [{"richItemRenderer": {"content": {"lockupViewModel": card}}}]}}}
    return {"metadata": {"channelMetadataRenderer": {"externalId": owner}},
            "contents": {"twoColumnBrowseResultsRenderer": {"tabs": [{"tabRenderer": tab}]}}}


class NotifierTest(unittest.TestCase):
    def test_only_live_cards_on_expected_channel(self):
        self.assertEqual(n.live_ids(listing("THUMBNAIL_OVERLAY_BADGE_STYLE_LIVE"), CID), {VID})
        self.assertFalse(n.live_ids(listing("THUMBNAIL_OVERLAY_BADGE_STYLE_SCHEDULED"), CID))
        with self.assertRaises(ValueError):
            n.live_ids(listing("THUMBNAIL_OVERLAY_BADGE_STYLE_LIVE", "wrong"), CID)
        with self.assertRaises(ValueError):
            n.live_ids({}, CID)

    def test_permission_overrides(self):
        roles = [{"id":"101","permissions":str(1024+2048+65536)}]
        ch = {"permission_overwrites":[{"type":1,"id":"303","deny":"2048","allow":"0"}]}
        self.assertFalse(n.can_post(CFG, roles, [], ch))
        ch["permission_overwrites"][0].update(deny="0",allow="2048")
        self.assertTrue(n.can_post(CFG, roles, [], ch))

    def test_send_once_and_recover_if_cache_is_missing(self):
        discord=Mock()
        discord.already_posted.side_effect=[False,True]
        marks=set()
        for state in (marks,marks,set()):
            n.announce(CFG,SRC,VID,discord,state,b"test",True)
        self.assertEqual(discord.send.call_count,1)
        body=discord.send.call_args.args[0]
        self.assertIn("https://www.youtube.com/watch?v="+VID,body["content"])
        self.assertEqual(body["allowed_mentions"],{"parse":[]})
        self.assertTrue(body["enforce_nonce"])
        self.assertNotIn(VID,str(marks))

    def test_no_write_on_dry_run_baseline_or_failed_send(self):
        discord=Mock()
        discord.already_posted.return_value=False
        marks=set()
        n.announce(CFG,SRC,VID,discord,marks,b"x",False)
        n.announce(dict(CFG,skip=[VID]),SRC,VID,discord,marks,b"x",True)
        discord.send.assert_not_called()
        discord.send.side_effect=OSError("interrupted")
        with self.assertRaises(OSError):
            n.announce(CFG,SRC,VID,discord,marks,b"x",True)
        self.assertFalse(marks)

    def test_notifications_only_ping_the_configured_role(self):
        discord = Mock()
        discord.already_posted.return_value = False
        n.announce(dict(CFG, role_id="404"), SRC, VID, discord, set(), b"test", True)
        body = discord.send.call_args.args[0]
        self.assertEqual(body["allowed_mentions"], {"parse": [], "roles": ["404"]})
        self.assertTrue(body["content"].startswith("<@&404> "))

    def test_restricted_role_requires_channel_mention_permission(self):
        cfg = dict(CFG, role_id="404")
        roles = [{"id":"101", "permissions":str(1024+2048+65536)},
                 {"id":"404", "permissions":"0", "mentionable":False}]
        ch = {"permission_overwrites":[]}
        self.assertFalse(n.can_post(cfg, roles, [], ch))
        ch["permission_overwrites"] = [{"type":1,"id":"303","allow":str(1<<17),"deny":"0"}]
        self.assertTrue(n.can_post(cfg, roles, [], ch))
        self.assertFalse(n.can_post(dict(cfg,role_id="999"), roles, [], ch))
        self.assertFalse(n.can_post(dict(cfg,role_id="101"), roles, [], ch))


if __name__ == "__main__":
    unittest.main()
