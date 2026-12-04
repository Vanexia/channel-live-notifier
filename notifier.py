"""Send a channel-scoped Discord notification for each new public YouTube live stream."""
import argparse
import hashlib
import hmac
import http.client
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

VIDEO = re.compile(r"[A-Za-z0-9_-]{11}")
CHANNEL = re.compile(r"UC[A-Za-z0-9_-]{22}")
STATE = Path(".notifier-state/seen")


def configuration():
    cfg = json.loads(os.environ["ALERT_CONFIG"])
    if not all(re.fullmatch(r"[0-9]{15,20}", cfg[k]) for k in ("guild_id","channel_id","bot_id")):
        raise ValueError("Invalid Discord configuration")
    if "role_id" in cfg and (not re.fullmatch(r"[0-9]{15,20}",cfg["role_id"]) or cfg["role_id"] == cfg["guild_id"]):
        raise ValueError("Invalid notification role")
    if not cfg["sources"] or any(not CHANNEL.fullmatch(s["id"]) or not 1 <= len(s["name"]) <= 100
                                 for s in cfg["sources"]):
        raise ValueError("Invalid YouTube configuration")
    if any(not VIDEO.fullmatch(v) for v in cfg["skip"]):
        raise ValueError("Invalid baseline")
    return cfg


def is_live_badge(value):
    if isinstance(value, list):
        return any(is_live_badge(item) for item in value)
    if isinstance(value, dict):
        if value.get("badgeStyle") == "THUMBNAIL_OVERLAY_BADGE_STYLE_LIVE":
            return True
        if value.get("style") in ("LIVE","BADGE_STYLE_TYPE_LIVE_NOW"):
            return True
        return any(is_live_badge(item) for item in value.values())
    return False


def live_ids(data, channel_id):
    if data.get("metadata", {}).get("channelMetadataRenderer", {}).get("externalId") != channel_id:
        raise ValueError("Channel identity missing or mismatched")
    tabs = data["contents"]["twoColumnBrowseResultsRenderer"]["tabs"]
    active_tab = next((t["tabRenderer"] for t in tabs if t.get("tabRenderer",{}).get("selected")), {})
    if active_tab.get("title") != "Live":
        raise ValueError("Expected the channel's Live tab")
    cards = active_tab["content"]["richGridRenderer"]["contents"]
    live = set()
    recognized = 0
    for item in cards:
        card = item.get("richItemRenderer",{}).get("content",{})
        if "lockupViewModel" in card:
            v = card["lockupViewModel"]
            if v.get("contentType") != "LOCKUP_CONTENT_TYPE_VIDEO":
                continue
            vid = v["contentId"]
            badges = v.get("contentImage")
        elif "videoRenderer" in card:
            v = card["videoRenderer"]
            vid = v["videoId"]
            badges = [v.get("thumbnailOverlays"), v.get("badges")]
        else:
            continue
        if not VIDEO.fullmatch(vid):
            raise ValueError("Unexpected video identifier")
        recognized += 1
        if is_live_badge(badges):
            live.add(vid)
    if not recognized:
        raise ValueError("No recognizable video cards")
    return live


def check_youtube(source):
    url = "https://www.youtube.com/channel/" + source["id"] + "/streams?hl=en"
    req = urllib.request.Request(url, headers={"User-Agent":"Mozilla/5.0","Accept-Language":"en-US,en;q=0.8"})
    with urllib.request.urlopen(req,timeout=18) as response:
        page = response.read(8_000_001)
    if len(page) > 8_000_000:
        raise ValueError("Oversize response")
    body = page.decode()
    marker = re.search(r"\bytInitialData\s*=\s*",body)
    if not marker:
        raise ValueError("YouTube did not provide channel data")
    data, _ = json.JSONDecoder().raw_decode(body, marker.end())
    return live_ids(data,source["id"])


def can_post(cfg, roles, assigned, channel):
    guild, member = cfg["guild_id"], cfg["bot_id"]
    required = (1<<10) | (1<<11) | (1<<16)
    if "role_id" in cfg:
        target = next((role for role in roles if role["id"] == cfg["role_id"]), None)
        if not target or target["id"] == guild:
            return False
        if not target.get("mentionable"):
            required |= 1<<17
    permissions = 0
    for role in roles:
        if role["id"] == guild or role["id"] in assigned:
            permissions |= int(role["permissions"])
    if permissions & 8:
        return True
    overwrites = channel.get("permission_overwrites",[])
    for kind, ids in ((0,{guild}), (0,set(assigned)-{guild}), (1,{member})):
        allow = deny = 0
        for ow in overwrites:
            if ow["type"] == kind and ow["id"] in ids:
                allow |= int(ow["allow"])
                deny |= int(ow["deny"])
        permissions = (permissions & ~deny) | allow
    return permissions & required == required


class DiscordError(Exception):
    pass


class Discord:
    def __init__(self,cfg,token):
        self.cfg = cfg
        self.token = token
        self.guild = "/guilds/" + cfg["guild_id"]
        self.channel = "/channels/" + cfg["channel_id"]

    def request(self,method,path,body=None):
        headers = {"Authorization":"Bot "+self.token,"User-Agent":"DiscordBot (channel-live-notifier, 1.0)"}
        payload = json.dumps(body).encode() if body is not None else None
        if payload:
            headers["Content-Type"] = "application/json"
        for _ in range(3):
            conn = http.client.HTTPSConnection("discord.com",timeout=15)
            try:
                conn.request(method,"/api/v10"+path,body=payload,headers=headers)
                res = conn.getresponse()
                data = res.read()
                if res.status in (200,201):
                    return json.loads(data)
                if res.status in (202,429):
                    delay = float(json.loads(data).get("retry_after",2))
                    if 0 <= delay <= 10:
                        time.sleep(delay+0.25)
                        continue
                raise DiscordError("Discord HTTP "+str(res.status))
            finally:
                conn.close()
        raise DiscordError("Discord retry limit")

    def preflight(self):
        me = self.request("GET","/users/@me")
        if me["id"] != self.cfg["bot_id"] or not me.get("bot"):
            raise ValueError("Bot identity mismatch")
        channel = self.request("GET",self.channel)
        if (channel["id"] != self.cfg["channel_id"] or channel["guild_id"] != self.cfg["guild_id"]
                or channel["type"] not in (0,5)):
            raise ValueError("Destination mismatch")
        roles = self.request("GET",self.guild+"/roles")
        member = self.request("GET",self.guild+"/members/"+me["id"])
        return can_post(self.cfg,roles,member["roles"],channel)

    def already_posted(self,vid):
        link = "https://www.youtube.com/watch?v="+vid
        # Only search this bot's messages in the configured channel. A lost cache
        # or interrupted job must not issue a second announcement.
        for offset in range(0,10000,25):
            query = urllib.parse.urlencode({"channel_id":self.cfg["channel_id"],"author_id":self.cfg["bot_id"],
                                            "has":"link","limit":25,"offset":offset})
            result = self.request("GET",self.guild+"/messages/search?"+query)
            for group in result["messages"]:
                for msg in group:
                    if (msg["author"]["id"] == self.cfg["bot_id"] and msg["channel_id"] == self.cfg["channel_id"]
                            and link in msg.get("content","").split()):
                        return True
            if (offset+25 >= result["total_results"] or not result["messages"]):
                if result.get("doing_deep_historical_index"):
                    raise DiscordError("Search index pending")
                return False
        raise DiscordError("Search result limit")

    def send(self,body):
        result = self.request("POST",self.channel+"/messages",body)
        if result.get("channel_id") != self.cfg["channel_id"] or not result.get("id"):
            raise DiscordError("Unverified delivery")


def announce(cfg,source,vid,discord,marks,secret,enabled):
    key = hmac.new(secret,(cfg["channel_id"]+"/"+vid).encode(),hashlib.sha256).hexdigest()
    if vid in cfg["skip"] or key in marks or not enabled:
        return 0
    if discord.already_posted(vid):
        marks.add(key)
        return 0
    mentions = {"parse":[]}
    prefix = ""
    if cfg.get("role_id"):
        mentions["roles"] = [cfg["role_id"]]
        prefix = f"<@&{cfg['role_id']}> "
    discord.send({"content":f"{prefix}🔴 {source['name']} is live on YouTube!\nhttps://www.youtube.com/watch?v={vid}",
                  "allowed_mentions":mentions,"nonce":key[:24],"enforce_nonce":True})
    marks.add(key)
    return 1


def run(dry_run):
    cfg = configuration()
    token = os.environ["DISCORD_BOT_TOKEN"]
    discord = Discord(cfg,token)
    permitted = discord.preflight()
    marks = set(STATE.read_text().splitlines()) if STATE.exists() else set()
    previous = marks.copy()
    failures = live = sent = 0
    for i,source in enumerate(cfg["sources"],1):
        try:
            videos = check_youtube(source)
            live += len(videos)
            for vid in videos:
                sent += announce(cfg,source,vid,discord,marks,token.encode(),permitted and not dry_run)
        except Exception as exc:
            # Hosted logs are public. Never log source IDs, URLs, messages or tokens.
            print("Source",i,"check failed:",type(exc).__name__,flush=True)
            failures += 1
    changed = marks != previous
    if changed:
        STATE.parent.mkdir(parents=True,exist_ok=True)
        STATE.write_text("\n".join(sorted(marks))+"\n")
    if "GITHUB_OUTPUT" in os.environ:
        with open(os.environ["GITHUB_OUTPUT"],"a") as out:
            print("changed="+str(changed).lower(),file=out)
    print(f"Sources: {len(cfg['sources'])}. Live: {live}. Posted: {sent}. "
          f"Posting permission: {'ready' if permitted else 'pending'}. Dry run: {dry_run}.",flush=True)
    return int(bool(failures))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run",action="store_true")
    args = parser.parse_args()
    try:
        sys.exit(run(args.dry_run))
    except Exception as exc:
        print("Preflight failed:", str(exc) if isinstance(exc,DiscordError) else type(exc).__name__,file=sys.stderr)
        sys.exit(1)
