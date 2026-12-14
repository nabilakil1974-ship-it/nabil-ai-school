"""A small stand-in for Google's OAuth and YouTube Data API endpoints (same URLs, same JSON shapes), for tests."""
import json, httpx


class FakeYouTube:
    def __init__(self, handle="@nabilakil8708", existing=None, fail_playlist_once=False):
        self.handle, self.uploads, self.playlists, self.items, self.calls = handle, [], {}, [], []
        self.existing = existing or []          # (videoId, title) already on the channel
        self.fail_playlist_once = fail_playlist_once
        self.transport = httpx.MockTransport(self.handler)

    def handler(self, req: httpx.Request) -> httpx.Response:
        u, m = req.url, req.method
        self.calls.append(f"{m} {u.host}{u.path}")
        if u.host == "oauth2.googleapis.com":
            form = dict(x.split("=", 1) for x in req.content.decode().split("&"))
            if form.get("grant_type") == "authorization_code":
                return httpx.Response(200, json={"access_token": "AT1", "refresh_token": "RT1", "expires_in": 3599})
            return httpx.Response(200, json={"access_token": "AT2", "expires_in": 3599})
        assert req.headers.get("authorization", "").startswith("Bearer "), "every API call is authorised"
        if u.path == "/youtube/v3/channels":
            if "contentDetails" in u.params.get("part", ""):
                return httpx.Response(200, json={"items": [{"id": "UC1", "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]})
            return httpx.Response(200, json={"items": [{"id": "UC1", "snippet": {"title": "Nabil Akil", "customUrl": self.handle}}]})
        if u.path == "/upload/youtube/v3/videos" and m == "POST":
            body = json.loads(req.content)
            self.pending = body
            return httpx.Response(200, headers={"Location": "https://www.googleapis.com/upload/youtube/v3/videos?upload_id=U1"})
        if u.path == "/upload/youtube/v3/videos" and m == "PUT":
            vid = f"VID{len(self.uploads) + 1}"
            self.uploads.append({"id": vid, "size": len(req.content), **self.pending})
            return httpx.Response(200, json={"id": vid, "status": {"privacyStatus": "private"}})   # unaudited project: locked private
        if u.path == "/youtube/v3/playlists" and m == "GET":
            return httpx.Response(200, json={"items": [{"id": pid, "snippet": {"title": t}} for t, pid in self.playlists.items()]})
        if u.path == "/youtube/v3/playlists" and m == "POST":
            t = json.loads(req.content)["snippet"]["title"]; pid = f"PL{len(self.playlists) + 1}"
            self.playlists[t] = pid
            return httpx.Response(200, json={"id": pid})
        if u.path == "/youtube/v3/playlistItems" and m == "POST":
            if self.fail_playlist_once:
                self.fail_playlist_once = False
                return httpx.Response(503, json={"error": {"message": "backend error", "errors": [{"reason": "backendError"}]}})
            s = json.loads(req.content)["snippet"]
            self.items.append((s["playlistId"], s["resourceId"]["videoId"]))
            return httpx.Response(200, json={"id": "PI"})
        if u.path == "/youtube/v3/playlistItems" and m == "GET":
            return httpx.Response(200, json={"items": [{"snippet": {"title": t, "resourceId": {"videoId": v}}, "status": {"privacyStatus": "public"}} for v, t in self.existing]})
        return httpx.Response(404, json={"error": {"message": "not faked: " + u.path}})
