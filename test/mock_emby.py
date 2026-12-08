# -*- coding: utf-8 -*-
"""测试用 Mock Emby 服务器：模拟面板用到的 Emby 接口。"""

import json
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "mock-key"
VERSION = "4.8.0.0"


class EmbyState:
    def __init__(self):
        self.lock = threading.Lock()
        self.users = [{
            "Id": "u-admin",
            "Name": "admin",
            "Policy": {"IsAdministrator": True, "EnableAllFolders": True, "EnableAllDevices": True},
            "LastLoginDate": "2026-01-01T00:00:00.0000000Z",
        }]
        self.sessions = []
        self.devices = [{
            "Id": "dev1", "Name": "客厅电视", "AppName": "Emby for Android", "AppVersion": "3.5.0",
            "LastUserName": "admin", "DateLastActivity": "2026-01-01T00:00:00.0000000Z",
        }]
        self.tasks = [
            {"Id": "task-scan", "Name": "Scan Media Library", "State": "Idle", "Category": "Library",
             "LastExecutionResult": {"Status": "Completed", "StartTimeUtc": "2026-01-01T00:00:00Z"}},
            {"Id": "task-cache", "Name": "Cache Cleanup", "State": "Idle", "Category": "Maintenance",
             "LastExecutionResult": {"Status": "Completed", "StartTimeUtc": "2026-01-01T00:00:00Z"}},
        ]
        self.logs = [{"Name": "embyserver.txt", "Size": 1234, "DateModified": "2026-01-01T00:00:00.0000000Z"}]
        self.activity = [{
            "Name": "admin 播放了 测试电影", "ShortOverview": "", "Type": "play",
            "UserName": "admin", "Date": "2026-01-01T00:00:00.0000000Z",
        }]
        self.library = [
            {"Name": "电影", "ItemId": "lib-movies", "CollectionType": "movies", "Locations": ["/media/movies"]},
            {"Name": "剧集", "ItemId": "lib-tv", "CollectionType": "tvshows", "Locations": ["/media/tv"]},
        ]
        self.stops = []
        self.library_refreshes = 0
        self.item_refreshes = 0
        self.task_runs = []
        self.restarts = 0
        self.calls = []
        self.fail_paths = set()
        self.messages = []

    def add_playing_session(self, sid="s1", user="admin", uid="u-admin", client="Kodi", device="Living Room",
                            item="测试电影"):
        self.sessions.append({
            "Id": sid,
            "UserName": user,
            "UserId": uid,
            "Client": client,
            "DeviceName": device,
            "ApplicationVersion": "1.0",
            "RemoteEndPoint": "192.168.1.50",
            "LastActivityDate": "2026-01-01T00:00:00Z",
            "NowPlayingItem": {
                "Id": "item-1", "Name": item, "Type": "Movie",
                "RunTimeTicks": 72000000000, "Bitrate": 8000000,
            },
            "PlayState": {"PositionTicks": 18000000000, "IsPaused": False, "PlayMethod": "Transcode"},
            "TranscodingInfo": {"Bitrate": 6000000},
        })

    def user(self, uid):
        for u in self.users:
            if u["Id"] == uid:
                return u
        return None


STATE = EmbyState()


class MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _text(self, text, status=200):
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return {}

    def _auth_ok(self):
        return self.headers.get("X-Emby-Token") == TOKEN

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def do_DELETE(self):
        self.route("DELETE")

    def route(self, method):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        STATE.calls.append((method, path))
        with STATE.lock:
            if path == "/System/Info/Public":
                return self._json({"ServerName": "MockEmby", "Version": VERSION, "Id": "mock-server"})
            if not self._auth_ok():
                return self._json({"message": "unauthorized"}, 401)
            if path in STATE.fail_paths:
                return self._json({"message": "injected failure"}, 503)

            if path == "/Users/AuthenticateByName" and method == "POST":
                body = self._body()
                user = next((x for x in STATE.users if x.get("Name") == body.get("Username")), None)
                if not user or (user.get("MockPassword") and user.get("MockPassword") != body.get("Pw")):
                    return self._json({"message": "invalid"}, 401)
                return self._json({"User": user, "AccessToken": "mock-user-token"})
            if path == "/System/Info" and method == "GET":
                return self._json({"ServerName": "MockEmby", "Version": VERSION, "Id": "mock-server",
                                   "OperatingSystem": "Linux"})
            if path == "/Users" and method == "GET":
                # Emulate an Emby-compatible list endpoint omitting the admin flag;
                # GET /Users/{id} still returns the complete policy for fallback.
                listed = []
                for user in STATE.users:
                    item = dict(user)
                    if user.get("Id") == "u-admin" and isinstance(user.get("Policy"), dict):
                        item["Policy"] = {k: v for k, v in user["Policy"].items() if k != "IsAdministrator"}
                    listed.append(item)
                return self._json(listed)
            if path == "/Users/New" and method == "POST":
                body = self._body()
                uid = "u-" + str(len(STATE.users) + 1)
                policy = {
                    "IsAdministrator": False, "IsHidden": False, "IsDisabled": False,
                    "EnableMediaPlayback": True, "EnableRemoteAccess": True,
                    "EnableContentDownloading": False, "EnableAllFolders": True,
                    "EnabledFolders": [], "EnableAllDevices": True, "EnabledDevices": [],
                    "EnableVideoPlaybackTranscoding": True, "EnableAudioPlaybackTranscoding": True,
                }
                user = {"Id": uid, "Name": body.get("Name", "user"), "Policy": policy, "MockPassword": body.get("Password", "")}
                STATE.users.append(user)
                return self._json(user)
            m = re.match(r"^/Users/([^/]+)$", path)
            if m and method == "GET":
                u = STATE.user(m.group(1))
                return self._json(u, 200) if u else self._json({"message": "not found"}, 404)
            m = re.match(r"^/Users/([^/]+)/Policy$", path)
            if m and method == "POST":
                u = STATE.user(m.group(1))
                if not u:
                    return self._json({"message": "not found"}, 404)
                u["Policy"] = self._body()
                return self._json(None)
            m = re.match(r"^/Users/([^/]+)/Password$", path)
            if m and method == "POST":
                user = STATE.user(m.group(1))
                if not user:
                    return self._json({"message": "not found"}, 404)
                pwd = self._body()
                if "NewPw" in pwd: user["MockPassword"] = pwd["NewPw"]
                return self._json(None)
            m = re.match(r"^/Users/([^/]+)$", path)
            if m and method == "DELETE":
                STATE.users = [u for u in STATE.users if u["Id"] != m.group(1)]
                return self._json(None)
            m = re.match(r"^/Sessions/([^/]+)/Message$", path)
            if m and method == "POST":
                STATE.messages.append({"session_id": m.group(1), "body": self._body()})
                return self._json(None)
            if path == "/Sessions" and method == "GET":
                return self._json(STATE.sessions)
            m = re.match(r"^/Sessions/([^/]+)/Playing/Stop$", path)
            if m and method == "POST":
                STATE.stops.append(m.group(1))
                STATE.sessions = [s for s in STATE.sessions if s["Id"] != m.group(1)]
                return self._json(None)
            if path == "/Library/VirtualFolders" and method == "GET":
                return self._json(STATE.library)
            if path == "/Library/Refresh" and method == "POST":
                STATE.library_refreshes += 1
                return self._json(None)
            if re.match(r"^/Items/[^/]+/Refresh$", path) and method == "POST":
                STATE.item_refreshes += 1
                return self._json(None)
            if path == "/Items/Counts" and method == "GET":
                return self._json({"MovieCount": 120, "SeriesCount": 30, "EpisodeCount": 640,
                                   "SongCount": 0, "AlbumCount": 0, "TrailerCount": 0})
            if path == "/System/ActivityLog/Entries" and method == "GET":
                return self._json({"Items": STATE.activity, "TotalRecordCount": len(STATE.activity)})
            if path == "/Devices" and method == "GET":
                return self._json(STATE.devices)
            m = re.match(r"^/Devices/([^/]+)$", path)
            if m and method == "DELETE":
                STATE.devices = [d for d in STATE.devices if d["Id"] != m.group(1)]
                return self._json(None)
            if path == "/ScheduledTasks" and method == "GET":
                return self._json(STATE.tasks)
            m = re.match(r"^/ScheduledTasks/([^/]+)/Running$", path)
            if m and method == "POST":
                STATE.task_runs.append(m.group(1))
                return self._json(None)
            if path == "/System/Logs" and method == "GET":
                return self._json(STATE.logs)
            if path == "/System/Logs/Log" and method == "GET":
                name = (query.get("name") or [""])[0]
                return self._text("mock log content for %s\nline2\n" % name)
            if path == "/System/Restart" and method == "POST":
                STATE.restarts += 1
                return self._json(None)
            if path == "/System/Shutdown" and method == "POST":
                return self._json(None)
            return self._json({"message": "unknown route %s %s" % (method, path)}, 404)


def start(port=18098):
    server = ThreadingHTTPServer(("127.0.0.1", port), MockHandler)
    server.daemon_threads = True
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server
