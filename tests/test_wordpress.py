import json

import pytest
from typer.testing import CliRunner
from werkzeug import Response

from extractor.cli import app
from extractor.config import WordPressConfig
from extractor.wordpress import META_KEYS, WordPress, WordPressError, build_listing, push, rupiah

from .conftest import JPEG

HOUSE = {
    "id_rumah": 2428, "judul": "TEBET - Kost - Kostan, Akses Jalan 2 Mobil ", "jenis": "Rumah",
    "status": "Dijual", "harga": "5500000000", "pemilik": "Owner Name", "telppemilik": "0800000000",
    "deskripsi": "Dekat Tebet Eco Park,\nDekat Stasiun KRL Tebet & Cawang", "luastanah": "130",
    "luasbangunan": "210.0", "lantai": "3", "kamartidur": "14", "kamarmandi": "14", "kamarpembantu": "1",
    "kamarmandipembantu": "1", "garasi": "0", "carport": "1", "listrik": "1400", "sertifikat": "On Proses SHM",
    "fasilitas": "Air Jet Pump, Hadap Barat", "foto": "20261204144939_yg1m0.jpg", "lokasi": "Tebet",
    "alamat": "Jl. Private No. 1",
}


def _house_dir(root, missing=False):
    d = root / "houses" / "2428"
    (d / "photos").mkdir(parents=True)
    for name in ("main_20261204144939_yg1m0.jpg", "7_20261204144939_yg1m0.jpg", "8_b.jpg"):
        (d / "photos" / name).write_bytes(JPEG)
    photos = [
        {"id_foto": 7, "images": [{"file": "photos/7_20261204144939_yg1m0.jpg", "original": "20261204144939_yg1m0.jpg"}]},
        {"id_foto": 8, "images": [{"file": "photos/8_b.jpg", "original": "b.jpg"}]},
    ]
    if missing:
        photos.append({"id_foto": 9, "images": [{"file": None, "original": "gone.jpg", "status": "not_found"}]})
    (d / "house.json").write_text(json.dumps({
        "id_rumah": 2428, "house": HOUSE,
        "main_photo": {"file": "photos/main_20261204144939_yg1m0.jpg", "original": "20261204144939_yg1m0.jpg"},
        "photos": photos,
    }))
    return d


def test_rupiah():
    assert rupiah("890000000") == "Rp 890.000.000,-"
    assert rupiah("") is None


def test_build_listing(tmp_path):
    lst = build_listing(_house_dir(tmp_path, missing=True), WordPressConfig())
    assert lst.title == "TEBET - Kost - Kostan, Akses Jalan 2 Mobil"
    assert lst.meta["property_price_value"] == "5500000000"
    assert lst.meta["property_price_prefix"] == "Rp 5.500.000.000,-"
    assert lst.meta["property_size"] == "210" and lst.meta["property_land"] == "130"
    assert lst.meta["property_bedrooms"] == "14" and lst.meta["property_garage"] == "1"
    assert lst.terms == {"property-type": ["Home"], "property-status": ["For Sale"],
                         "province-state": ["Tebet"], "property-feature": ["Carport"]}
    assert set(lst.meta) <= set(META_KEYS)
    # main photo first, same original file only once, missing ones reported
    assert [p.name for p in lst.photos] == ["main_20261204144939_yg1m0.jpg", "8_b.jpg"]
    assert lst.missing_photos == ["gone.jpg"]
    assert "<h4>Luas Tanah</h4>\n<div class=\"detailtxt\">130 M²</div>" in lst.content
    assert "Dekat Tebet Eco Park,<br />Dekat Stasiun KRL Tebet &amp; Cawang" in lst.content
    assert "<h4>Garasi</h4>" not in lst.content  # zero is left out
    # the owner's name, phone and street address are never published
    blob = lst.content + json.dumps(lst.meta)
    assert "Owner Name" not in blob and "0800000000" not in blob and "Private" not in blob


class FakeWP:
    """Just enough of the WordPress REST API."""

    def __init__(self, server, registered=META_KEYS):
        self.posts, self.media, self.registered = {}, {}, set(registered)
        self.next_id = 100
        terms = {
            "property-type": [{"id": 80, "name": "Home", "slug": "home"}],
            "property-status": [{"id": 40, "name": "For Sale", "slug": "for-sale"}],
            "property-feature": [{"id": 81, "name": "Carport", "slug": "carport"}],
            "province-state": [{"id": 84, "name": "Bogor", "slug": "bogor"}],
        }
        api = "/wp-json/wp/v2"
        server.expect_request(f"{api}/real-estate", method="OPTIONS").respond_with_handler(self.options)
        server.expect_request(f"{api}/real-estate", method="POST").respond_with_handler(self.create)
        server.expect_request(f"{api}/media", method="POST").respond_with_handler(self.upload)
        for tax, items in terms.items():
            server.expect_request(f"{api}/{tax}", method="GET").respond_with_json(items)
        server.expect_request(f"{api}/users/me").respond_with_json({"id": 2, "name": "Adam"})
        import re
        server.expect_request(re.compile(rf"{api}/real-estate/\d+")).respond_with_handler(self.one)

    def _id(self):
        self.next_id += 1
        return self.next_id

    def options(self, req):
        meta = {k: {"type": "string"} for k in self.registered}
        return Response(json.dumps({"schema": {"properties": {"meta": {"properties": meta}}}}),
                        content_type="application/json")

    def _apply(self, post, body):
        for k in ("title", "content", "status", "featured_media", "property-type", "property-status",
                  "property-feature", "province-state"):
            if k in body:
                post[k] = body[k]
        post["meta"].update({k: v for k, v in body.get("meta", {}).items() if k in self.registered})
        return Response(json.dumps(post), content_type="application/json")

    def create(self, req):
        pid = self._id()
        self.posts[pid] = {"id": pid, "status": "draft", "meta": {}, "link": f"http://wp/?p={pid}"}
        return self._apply(self.posts[pid], req.get_json())

    def one(self, req):
        pid = int(req.path.rsplit("/", 1)[1])
        if pid not in self.posts:
            return Response(json.dumps({"code": "rest_post_invalid_id"}), status=404, content_type="application/json")
        if req.method == "GET":
            return Response(json.dumps(self.posts[pid]), content_type="application/json")
        return self._apply(self.posts[pid], req.get_json())

    def upload(self, req):
        assert req.headers["Content-Type"] == "image/jpeg"
        assert req.get_data() == JPEG
        mid = self._id()
        self.media[mid] = {"post": int(req.args["post"]), "name": req.headers["Content-Disposition"]}
        return Response(json.dumps({"id": mid}), status=201, content_type="application/json")


def _cfg(httpserver):
    return WordPressConfig(url=httpserver.url_for("/"), username="adam", app_password="x x x")


def test_push_creates_draft_then_updates_without_reuploading(tmp_path, httpserver):
    fake = FakeWP(httpserver)
    lst = build_listing(_house_dir(tmp_path), WordPressConfig())
    wp = WordPress(_cfg(httpserver))
    state = tmp_path / "wordpress.json"

    r = push(lst, wp, state)
    post = fake.posts[r.post_id]
    assert post["status"] == "draft"
    assert r.uploaded == 2 and r.reused == 0
    media_ids = sorted(fake.media)
    assert post["featured_media"] == media_ids[0]
    assert post["meta"]["gallery_images"] == json.dumps(media_ids, separators=(",", ":"))
    assert post["meta"]["property_identity"] == str(r.post_id)
    assert post["property-type"] == [80] and post["property-status"] == [40] and post["property-feature"] == [81]
    assert r.unmatched_terms == ["province-state: Tebet"]
    assert r.meta_not_saved == []
    assert all(m["post"] == r.post_id for m in fake.media.values())

    r2 = push(lst, wp, state)
    assert r2.post_id == r.post_id and r2.uploaded == 0 and r2.reused == 2
    assert len(fake.posts) == 1 and len(fake.media) == 2
    assert fake.posts[r.post_id]["status"] == "draft"

    push(lst, wp, state, publish=True)
    assert fake.posts[r.post_id]["status"] == "publish"


def test_push_refuses_without_snippet(tmp_path, httpserver):
    FakeWP(httpserver, registered=())
    lst = build_listing(_house_dir(tmp_path), WordPressConfig())
    with pytest.raises(WordPressError, match="snippet"):
        push(lst, WordPress(_cfg(httpserver)), tmp_path / "wordpress.json")


def test_cli_push_and_dry_run(tmp_path, httpserver, monkeypatch):
    FakeWP(httpserver)
    _house_dir(tmp_path / "out")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EXTRACTOR_WP_APP_PASSWORD", "x x x")
    (tmp_path / "config.yaml").write_text(
        f"db: {{dialect: sqlite}}\noutput_dir: out\nwordpress: {{url: '{httpserver.url_for('/')}', username: adam}}\n"
    )
    runner = CliRunner()
    dry = runner.invoke(app, ["wordpress", "push", "2428", "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert "For Sale" in dry.output
    res = runner.invoke(app, ["wordpress", "push", "2428"])
    assert res.exit_code == 0, res.output
    assert "post 101 (draft)" in res.output
    assert json.loads((tmp_path / "out" / "wordpress.json").read_text())["2428"]["post_id"] == 101
    chk = runner.invoke(app, ["wordpress", "check"])
    assert chk.exit_code == 0 and "Adam" in chk.output
    missing = runner.invoke(app, ["wordpress", "push", "9999"])
    assert missing.exit_code == 1 and "organize" in missing.output
