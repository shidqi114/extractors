"""Upload organized houses (houses/<id>/house.json + photos/) to the new WordPress site.

The listing type (`real-estate`, from the theme's tf-real-estate plugin) is not in the
REST API by default; the Code Snippets snippet in wordpress/snippet.php turns it on and
registers the listing fields written here. Authentication is a WordPress application
password. Listings are created as drafts unless asked otherwise.
"""
from __future__ import annotations

import html
import json
import mimetypes
import re
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from .config import WordPressConfig

# Listing fields written through the REST `meta` object; the snippet must register each one.
META_KEYS = (
    "property_price_value", "property_price_unit", "property_price_prefix", "property_price_postfix",
    "property_price_to_call", "property_price_value_multiplication_unit",
    "property_size", "property_land", "property_rooms", "property_bedrooms", "property_bathrooms",
    "property_garage", "property_identity", "property_featured", "property_address", "property_country",
    "floors_plan_toggle", "custom_gallery", "gallery_image_type", "gallery_images",
    "virtual_tour_type", "toggle_custom_section", "agent_information_options", "property_agent_info",
    "hous_old_id",
)


class WordPressError(Exception):
    pass


@dataclass
class Listing:
    old_id: str
    title: str
    content: str
    meta: dict[str, str]
    terms: dict[str, list[str]]  # taxonomy -> wanted term names
    photos: list[Path]  # local files, first one becomes the featured image
    missing_photos: list[str] = field(default_factory=list)


@dataclass
class PushResult:
    old_id: str
    post_id: int
    status: str
    link: str
    edit_link: str
    uploaded: int
    reused: int
    unmatched_terms: list[str]
    meta_not_saved: list[str]
    missing_photos: list[str]


# ---------------------------------------------------------------- building a listing

def _num(value) -> str | None:
    """'130.0' -> '130', '1.5' -> '1.5', '' / None / junk -> None."""
    if value is None:
        return None
    s = str(value).strip().replace(",", ".")
    if not s:
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    return str(int(f)) if f.is_integer() else str(f)


def _int(value) -> int:
    n = _num(value)
    return int(float(n)) if n else 0


def _text(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def rupiah(value) -> str | None:
    n = _num(value)
    if n is None:
        return None
    return f"Rp {int(float(n)):,}".replace(",", ".") + ",-"


def _content(h: dict, price: str | None) -> str:
    """The description block, in the same markup as the listings already on the site."""
    desc_lines = [html.escape(line.strip()) for line in str(h.get("deskripsi") or "").splitlines() if line.strip()]
    parts = []
    if desc_lines:
        parts.append("<h2>" + "<br />".join(desc_lines) + "</h2>")
    if price:
        parts.append(f"<strong>Harga</strong>: {price}")

    def rows(items):
        items = [(label, html.escape(v)) for label, v in items if v]
        return "\n\n<hr class=\"detail\" />\n\n".join(
            f"<h4>{label}</h4>\n<div class=\"detailtxt\">{v}</div>" for label, v in items
        )

    def count(col, keep_zero=False):
        n = _num(h.get(col))
        return n if n and (keep_zero or n != "0") else None

    def m2(col):
        n = count(col)
        return f"{n} M²" if n else None

    watt = count("listrik")
    box1 = rows([
        ("Luas Tanah", m2("luastanah")),
        ("Luas Bangunan", m2("luasbangunan")),
        ("Jumlah Lantai", count("lantai")),
        ("Kamar Tidur", count("kamartidur", keep_zero=True)),
        ("Kamar Mandi", count("kamarmandi", keep_zero=True)),
        ("Kamar Pembantu", count("kamarpembantu")),
        ("Kamar Mandi Pembantu", count("kamarmandipembantu")),
    ])
    box2 = rows([
        ("Garasi", count("garasi")),
        ("Carport", count("carport")),
        ("Daya Listrik", f"{watt} Watt" if watt else None),
        ("Sertifikat", _text(h.get("sertifikat"))),
        ("Fasilitas", _text(h.get("fasilitas"))),
        ("Lokasi", _text(h.get("lokasi"))),
    ])
    boxes = "".join(f"\n<div class=\"regulerbox1a\">\n{b}\n</div>" for b in (box1, box2) if b)
    if boxes:
        parts.append(f"<div>{boxes}\n</div>")
    return "\n".join(parts)


def _photos(house_dir: Path, data: dict) -> tuple[list[Path], list[str]]:
    """Main photo first, then the photo rows in order; the same original file only once."""
    files, missing, seen = [], [], set()
    entries = []
    if data.get("main_photo"):
        entries.append(data["main_photo"])
    for p in data.get("photos") or []:
        entries.extend(p.get("images") or [])
    for e in entries:
        key = Path(str(e.get("original") or e.get("file") or "")).name.lower()
        if key and key in seen:
            continue
        seen.add(key)
        path = house_dir / e["file"] if e.get("file") else None
        if path and path.is_file():
            files.append(path)
        else:
            missing.append(str(e.get("original") or e.get("file")))
    return files, missing


def build_listing(house_dir: Path, cfg: WordPressConfig) -> Listing:
    path = house_dir / "house.json"
    if not path.is_file():
        raise WordPressError(f"{path} not found. Run `extractor organize` (or `extractor run`) first.")
    data = json.loads(path.read_text(encoding="utf-8"))
    h = data.get("house") or {}
    old_id = str(data.get(cfg.house_id) or h.get(cfg.house_id) or house_dir.name)
    title = _text(h.get("judul"))
    if not title:
        raise WordPressError(f"House {old_id} has no title (judul).")

    price_n = _num(h.get("harga"))
    price = rupiah(h.get("harga"))
    garage = _int(h.get("garasi")) + _int(h.get("carport"))
    meta = {
        "property_price_value": str(int(float(price_n))) if price_n else "",
        "property_price_unit": cfg.price_unit,
        "property_price_prefix": price or "",
        "property_price_postfix": "",
        "property_price_to_call": "0" if price_n else "1",
        "property_price_value_multiplication_unit": (
            str(int(float(price_n)) * int(cfg.price_unit)) if price_n and cfg.price_unit.isdigit() else ""
        ),
        "property_size": _num(h.get(cfg.size_column)) or "",
        "property_land": _num(h.get(cfg.land_column)) or "",
        "property_bedrooms": _num(h.get("kamartidur")) or "",
        "property_bathrooms": _num(h.get("kamarmandi")) or "",
        "property_garage": str(garage) if garage else "",
        "property_featured": "0",
        "property_address": _text(h.get("lokasi")),
        "property_country": cfg.country,
        "floors_plan_toggle": "0",
        "custom_gallery": "0",
        "gallery_image_type": "gallery-style-grid",
        "virtual_tour_type": "0",
        "toggle_custom_section": "0",
        "agent_information_options": "agent_info",
        "property_agent_info": "-1",
        "hous_old_id": old_id,
    }

    terms: dict[str, list[str]] = {}

    def want(taxonomy: str, value, mapping: dict[str, str]):
        v = _text(value)
        if not v:
            return
        name = next((t for k, t in mapping.items() if k.lower() == v.lower()), v)
        terms.setdefault(taxonomy, []).append(name)

    want("property-type", h.get("jenis"), cfg.type_terms)
    want("property-status", h.get("status"), cfg.status_terms)
    want("province-state", h.get("lokasi"), cfg.location_terms)
    if _int(h.get("carport")):
        terms.setdefault("property-feature", []).append("Carport")
    if _int(h.get("garasi")):
        terms.setdefault("property-feature", []).append("Garage")

    photos, missing = _photos(house_dir, data)
    return Listing(old_id, title, _content(h, price), meta, terms, photos, missing)


# ---------------------------------------------------------------- talking to WordPress

class WordPress:
    def __init__(self, cfg: WordPressConfig, client: httpx.Client | None = None):
        if not cfg.url or not cfg.username or not cfg.app_password:
            raise WordPressError(
                "Set wordpress.url and wordpress.username in config.yaml and "
                "EXTRACTOR_WP_APP_PASSWORD in .env."
            )
        self.cfg = cfg
        self.base = cfg.url.rstrip("/")
        self.api = f"{self.base}/wp-json/wp/v2"
        self.client = client or httpx.Client(
            auth=(cfg.username, cfg.app_password), timeout=cfg.timeout, follow_redirects=False,
            headers={"User-Agent": "extractor/0.1 (+hous.id migration)"},
        )
        self._terms: dict[str, list[dict]] = {}

    def _call(self, method: str, path: str, **kw) -> dict | list:
        url = path if path.startswith("http") else f"{self.api}{path}"
        r = self.client.request(method, url, **kw)
        if r.status_code >= 300:
            try:
                body = r.json()
                msg = f"{body.get('code')}: {body.get('message')}"
            except ValueError:
                body, msg = {}, r.text[:200]
            hint = ""
            if body.get("code") == "rest_no_route":
                hint = " (is the migration snippet active in Code Snippets?)"
            elif r.status_code in (401, 403):
                hint = " (check wordpress.username and EXTRACTOR_WP_APP_PASSWORD)"
            elif 300 <= r.status_code < 400:
                hint = " (redirected; the site may be blocking the request, try again from your own computer)"
            raise WordPressError(f"{method} {url} -> HTTP {r.status_code} {msg}{hint}")
        return r.json()

    @property
    def posts(self) -> str:
        return f"/{self.cfg.post_type}"

    def me(self) -> dict:
        return self._call("GET", "/users/me", params={"context": "edit"})

    def registered_meta(self) -> set[str]:
        """Listing fields the REST API accepts (registered by the snippet)."""
        schema = self._call("OPTIONS", self.posts)
        props = (schema.get("schema") or {}).get("properties") or {}
        return set(((props.get("meta") or {}).get("properties") or {}).keys())

    def term_id(self, taxonomy: str, name: str) -> int | None:
        if taxonomy not in self._terms:
            found, page = [], 1
            while True:
                batch = self._call("GET", f"/{taxonomy}", params={"per_page": 100, "page": page, "context": "view"})
                found.extend(batch)
                if len(batch) < 100:
                    break
                page += 1
            self._terms[taxonomy] = found
        want = name.strip().lower()
        for t in self._terms[taxonomy]:
            if html.unescape(t.get("name", "")).strip().lower() == want or t.get("slug", "").lower() == want:
                return t["id"]
        return None

    def get_post(self, post_id: int) -> dict | None:
        try:
            return self._call("GET", f"{self.posts}/{post_id}", params={"context": "edit"})
        except WordPressError as e:
            if "HTTP 404" in str(e) or "HTTP 410" in str(e):
                return None
            raise

    def upload(self, path: Path, post_id: int) -> int:
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        media = self._call(
            "POST", "/media", params={"post": post_id}, content=path.read_bytes(),
            headers={"Content-Type": ctype, "Content-Disposition": f'attachment; filename="{path.name}"'},
        )
        return media["id"]


# ---------------------------------------------------------------- push

def _load_state(path: Path) -> dict:
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def _save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def push(listing: Listing, wp: WordPress, state_path: Path, publish: bool = False) -> PushResult:
    """Create or update one listing. Re-running it updates the same post and skips uploaded photos."""
    state = _load_state(state_path)
    entry = state.setdefault(listing.old_id, {"post_id": None, "media": {}})

    registered = wp.registered_meta()
    if "hous_old_id" not in registered:
        raise WordPressError(
            "The listing fields aren't writable through the API yet. Activate the write snippet "
            "(wordpress/snippet.php) in Code Snippets, then run this again."
        )

    unmatched, term_ids = [], {}
    for tax, names in listing.terms.items():
        for name in names:
            tid = wp.term_id(tax, name)
            if tid is None:
                unmatched.append(f"{tax}: {name}")
            else:
                term_ids.setdefault(tax, []).append(tid)

    body = {"title": listing.title, "content": listing.content, **term_ids}
    post = wp.get_post(entry["post_id"]) if entry.get("post_id") else None
    if post is None:
        body["status"] = "publish" if publish else wp.cfg.status
        post = wp._call("POST", wp.posts, json=body)
        entry["post_id"], entry["media"] = post["id"], {}
        _save_state(state_path, state)
    elif publish:
        body["status"] = "publish"
    post_id = entry["post_id"]

    media_ids, uploaded, reused = [], 0, 0
    for photo in listing.photos:
        key = photo.name
        if key in entry["media"]:
            media_ids.append(entry["media"][key])
            reused += 1
            continue
        mid = wp.upload(photo, post_id)
        entry["media"][key] = mid
        media_ids.append(mid)
        uploaded += 1
        _save_state(state_path, state)

    meta = {k: v for k, v in listing.meta.items() if k in registered}
    meta["property_identity"] = str(post_id)
    meta["gallery_images"] = json.dumps(media_ids, separators=(",", ":"))
    body["meta"] = meta
    if media_ids:
        body["featured_media"] = media_ids[0]
    post = wp._call("POST", f"{wp.posts}/{post_id}", json=body)

    saved = post.get("meta") or {}
    not_saved = sorted(
        k for k, v in meta.items() if str(saved.get(k, "")) != str(v)
    ) + sorted(k for k in listing.meta if k not in registered)

    return PushResult(
        old_id=listing.old_id,
        post_id=post_id,
        status=post.get("status", ""),
        link=post.get("link") or f"{wp.base}/?post_type={wp.cfg.post_type}&p={post_id}&preview=true",
        edit_link=f"{wp.base}/wp-admin/post.php?post={post_id}&action=edit",
        uploaded=uploaded,
        reused=reused,
        unmatched_terms=unmatched,
        meta_not_saved=not_saved,
        missing_photos=listing.missing_photos,
    )
