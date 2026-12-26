"""What Nabil prepared once is kept for the platform server: only with the shared secret, only its own small text files."""
from test_wallet import env, w  # noqa: F401


def test_platform_files(w):
    with w[0] as c:
        go = lambda op, path, content=None, secret="srv": c.post("/api/internal/files", json={"op": op, "path": path, "content": content}, headers={"x-nabil-wallet-secret": secret})
        assert go("list", "explained/", secret="no").status_code == 403
        assert go("get", "explained/a.json").status_code == 404
        one = go("put", "explained/a.json", "درس").json()["sha"]
        assert go("get", "explained/a.json").json() == {"content": "درس", "sha": one}
        assert go("put", "explained/a.json", "درس ثاني").json()["sha"] != one
        go("put", "lesson-cache/g09.json", "x")
        assert go("list", "explained/").json() == {"paths": ["explained/a.json"]}
        assert go("put", "../x", "x").status_code == 400 and go("put", "explained/b.json", "").status_code == 413 and go("drop", "explained/a.json").status_code == 400
