#!/usr/bin/env python3
"""Pixiv artwork, search, ranking, and artist gallery fetcher for Antigravity /pixiv."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import requests

KEYCHAIN_SERVICE = "antigravity-pixiv"
KEYCHAIN_ACCOUNT = "PHPSESSID"
DEFAULT_OUTPUT_ROOT = Path(os.environ.get("PIXIV_OUTPUT_DIR", "~/Desktop/Pixiv")).expanduser()
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

AI_EXACT_TAGS = {
    "ai",
    "ai生成",
    "ai生成作品",
    "aiイラスト",
    "aigenerated",
    "aiart",
    "ai画",
    "ai絵",
    "ai作品",
    "ai美女",
    "novelai",
    "stablediffusion",
    "midjourney",
    "nijijourney",
    "comfyui",
    "sdxl",
}
AI_SUBSTRING_TAGS = (
    "ai生成",
    "aiイラスト",
    "ai-generated",
    "novelai",
    "stablediffusion",
    "stable diffusion",
    "midjourney",
    "nijijourney",
)


def is_ai_artwork(ai_type: int | str | None, tags: list[str] | set[str] | None = None) -> bool:
    """Return True if artwork is marked as AI-generated or carries explicit AI tags."""
    try:
        if int(ai_type or 0) == 2:
            return True
    except (TypeError, ValueError):
        pass
    for raw_tag in tags or ():
        lowered = str(raw_tag).strip().lower()
        normalized = re.sub(r"[\s_\-]+", "", lowered)
        if normalized in AI_EXACT_TAGS or any(sub in lowered for sub in AI_SUBSTRING_TAGS):
            return True
    return False


def read_keychain_cookie() -> str | None:
    if sys.platform != "darwin":
        return os.environ.get("PIXIV_PHPSESSID") or None
    try:
        res = subprocess.run(
            [
                "security",
                "find-generic-password",
                "-s",
                KEYCHAIN_SERVICE,
                "-a",
                KEYCHAIN_ACCOUNT,
                "-w",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0:
            val = res.stdout.strip()
            if val:
                return val
    except OSError:
        pass
    return os.environ.get("PIXIV_PHPSESSID") or None


def save_keychain_cookie(value: str) -> None:
    if sys.platform != "darwin":
        raise RuntimeError("Keychain storage is only supported on macOS; set PIXIV_PHPSESSID env var instead.")
    res = subprocess.run(
        [
            "security",
            "add-generic-password",
            "-U",
            "-s",
            KEYCHAIN_SERVICE,
            "-a",
            KEYCHAIN_ACCOUNT,
            "-w",
            value,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or "Failed to write PHPSESSID to macOS Keychain.")


def clear_keychain_cookie() -> bool:
    if sys.platform != "darwin":
        return False
    res = subprocess.run(
        [
            "security",
            "delete-generic-password",
            "-s",
            KEYCHAIN_SERVICE,
            "-a",
            KEYCHAIN_ACCOUNT,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return res.returncode == 0


def sanitize_filename(name: str, max_len: int = 60) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", name).strip(" ._")
    if not cleaned:
        cleaned = "untitled"
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" ._")
    return cleaned


def parse_illust_id(target: str) -> str | None:
    target = target.strip()
    if target.isdigit():
        return target
    m = re.search(r"pixiv\.net/(?:[a-z]{2}/)?artworks/(\d+)", target)
    if m:
        return m.group(1)
    m = re.search(r"illust_id=(\d+)", target)
    if m:
        return m.group(1)
    return None


def parse_user_id(target: str) -> str | None:
    target = target.strip()
    if target.isdigit():
        return target
    m = re.search(r"pixiv\.net/(?:[a-z]{2}/)?users/(\d+)", target)
    if m:
        return m.group(1)
    m = re.search(r"member\.php\?id=(\d+)", target)
    if m:
        return m.group(1)
    return None


class PixivClient:
    def __init__(self, proxy: str | None = None, delay: float = 0.35, timeout: int = 20) -> None:
        self.session = requests.Session()
        self.timeout = timeout
        self.delay = delay
        self.cookie = read_keychain_cookie()
        self.session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Referer": "https://www.pixiv.net/",
                "Accept-Language": "zh-CN,zh;q=0.9,ja;q=0.8,en;q=0.7",
            }
        )
        if self.cookie:
            self.session.cookies.set("PHPSESSID", self.cookie, domain=".pixiv.net")

        effective_proxy = proxy or os.environ.get("PIXIV_PROXY")
        if effective_proxy:
            self.session.proxies.update({"http": effective_proxy, "https": effective_proxy})

    def _get(self, url: str, params: dict[str, Any] | None = None, referer: str | None = None, stream: bool = False) -> requests.Response:
        headers = {}
        if referer:
            headers["Referer"] = referer
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                resp = self.session.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=self.timeout,
                    stream=stream,
                )
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                return resp
            except requests.RequestException as exc:
                last_err = exc
                if attempt < 2:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise RuntimeError(f"Network error requesting {url}: {exc}") from exc
        raise RuntimeError(f"Failed requesting {url}: {last_err}")

    def _get_json(self, url: str, params: dict[str, Any] | None = None, referer: str | None = None) -> dict[str, Any]:
        resp = self._get(url, params=params, referer=referer)
        if resp.status_code == 401 or resp.status_code == 403:
            raise PermissionError(
                f"Pixiv returned HTTP {resp.status_code}. Login cookie (PHPSESSID) may be required or expired."
            )
        if resp.status_code == 404:
            raise LookupError(f"Pixiv resource not found (HTTP 404): {url}")
        resp.raise_for_status()
        try:
            data = resp.json()
        except ValueError as exc:
            raise RuntimeError(f"Non-JSON response from Pixiv ({url})") from exc
        if isinstance(data, dict) and data.get("error"):
            msg = data.get("message") or "Unknown Pixiv API error"
            raise RuntimeError(f"Pixiv API error: {msg}")
        return data

    def check_auth(self) -> dict[str, Any]:
        if not self.cookie:
            return {"configured": False, "valid": False, "message": "No PHPSESSID stored in Keychain."}
        try:
            resp = self._get("https://www.pixiv.net/ajax/user/extra")
            if resp.status_code == 200:
                payload = resp.json()
                if not payload.get("error"):
                    return {"configured": True, "valid": True, "message": "PHPSESSID is valid."}
            return {
                "configured": True,
                "valid": False,
                "message": f"PHPSESSID check failed (HTTP {resp.status_code}).",
            }
        except Exception as exc:
            return {"configured": True, "valid": False, "message": str(exc)}

    def get_illust_info(self, illust_id: str) -> dict[str, Any]:
        data = self._get_json(f"https://www.pixiv.net/ajax/illust/{illust_id}")
        body = data["body"]
        tags_raw = body.get("tags", {}).get("tags", [])
        tags = [t.get("tag") for t in tags_raw if t.get("tag")]
        return {
            "id": str(body.get("illustId", illust_id)),
            "title": body.get("illustTitle") or body.get("title") or "",
            "user_id": str(body.get("userId", "")),
            "user_name": body.get("userName") or "",
            "page_count": int(body.get("pageCount", 1)),
            "illust_type": int(body.get("illustType", 0)),
            "is_ugoira": int(body.get("illustType", 0)) == 2,
            "ai_type": int(body.get("aiType", 0)),
            "bookmark_count": int(body.get("bookmarkCount", 0)),
            "like_count": int(body.get("likeCount", 0)),
            "x_restrict": int(body.get("xRestrict", 0)),
            "tags": tags,
            "urls": body.get("urls", {}),
            "page_url": f"https://www.pixiv.net/artworks/{illust_id}",
        }

    def get_illust_pages(self, illust_id: str) -> list[dict[str, Any]]:
        data = self._get_json(f"https://www.pixiv.net/ajax/illust/{illust_id}/pages")
        return data.get("body", [])

    def download_illust(
        self,
        illust_id: str,
        out_dir: Path,
        quality: str = "original",
        max_pages: int = 0,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        info = self.get_illust_info(illust_id)
        pages = self.get_illust_pages(illust_id)
        if not pages:
            fallback_urls = info.get("urls", {})
            pages = [{"urls": fallback_urls, "width": None, "height": None}] if fallback_urls else []

        total_pages = len(pages)
        selected_pages = pages if max_pages <= 0 else pages[:max_pages]

        out_dir.mkdir(parents=True, exist_ok=True)
        safe_title = sanitize_filename(info["title"])
        quality_order = {
            "original": ["original", "regular", "small"],
            "regular": ["regular", "original", "small"],
            "small": ["small", "regular", "original"],
        }.get(quality, ["original", "regular", "small"])

        saved_files: list[dict[str, Any]] = []
        errors: list[str] = []

        for idx, page in enumerate(selected_pages):
            urls = page.get("urls", {})
            img_url = None
            used_quality = None
            for q in quality_order:
                if urls.get(q):
                    img_url = urls[q]
                    used_quality = q
                    break
            if not img_url:
                errors.append(f"p{idx}: no image URL available (login may be required)")
                continue

            ext = Path(urllib.parse.urlparse(img_url).path).suffix or ".jpg"
            filename = f"{info['id']}_p{idx}_{safe_title}{ext}"
            dest = out_dir / filename

            if dest.exists() and dest.stat().st_size > 0 and not overwrite:
                saved_files.append(
                    {
                        "page": idx,
                        "path": str(dest),
                        "quality": used_quality,
                        "size_bytes": dest.stat().st_size,
                        "width": page.get("width"),
                        "height": page.get("height"),
                        "skipped": True,
                    }
                )
                continue

            resp = self._get(img_url, referer=info["page_url"], stream=True)
            if resp.status_code != 200:
                errors.append(f"p{idx}: HTTP {resp.status_code} downloading {img_url}")
                continue

            tmp_dest = dest.with_suffix(dest.suffix + ".part")
            size = 0
            with tmp_dest.open("wb") as fh:
                for chunk in resp.iter_content(chunk_size=65536):
                    if chunk:
                        fh.write(chunk)
                        size += len(chunk)
            tmp_dest.replace(dest)

            saved_files.append(
                {
                    "page": idx,
                    "path": str(dest),
                    "quality": used_quality,
                    "size_bytes": size,
                    "width": page.get("width"),
                    "height": page.get("height"),
                    "skipped": False,
                }
            )
            if self.delay > 0 and idx < len(selected_pages) - 1:
                time.sleep(self.delay)

        result = {
            "id": info["id"],
            "title": info["title"],
            "user_id": info["user_id"],
            "user_name": info["user_name"],
            "page_url": info["page_url"],
            "total_pages": total_pages,
            "downloaded_pages": len(saved_files),
            "is_ugoira": info["is_ugoira"],
            "ai_type": info["ai_type"],
            "bookmark_count": info["bookmark_count"],
            "tags": info["tags"][:10],
            "files": saved_files,
            "errors": errors,
        }
        if info["is_ugoira"]:
            result["note"] = "Artwork is an Ugoira (animation); downloaded static cover frame."
        return result

    def search_artworks(
        self,
        keyword: str,
        limit: int = 5,
        order: str = "date_d",
        mode: str = "safe",
        ai: str = "exclude",
        min_users: int | None = None,
        s_mode: str = "s_tag",
    ) -> list[dict[str, Any]]:
        query = keyword.strip()
        if min_users and f"{min_users}users入り" not in query:
            query = f"{query} {min_users}users入り"

        encoded = urllib.parse.quote(query, safe="")
        results: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        page = 1
        max_api_pages = 5

        while len(results) < limit and page <= max_api_pages:
            params = {
                "word": query,
                "order": order,
                "mode": mode,
                "p": page,
                "s_mode": s_mode,
                "type": "all",
            }
            data = self._get_json(
                f"https://www.pixiv.net/ajax/search/artworks/{encoded}",
                params=params,
            )
            items = data.get("body", {}).get("illustManga", {}).get("data", [])
            if not items:
                break

            for item in items:
                if item.get("isAdContainer"):
                    continue
                iid = str(item.get("id", ""))
                if not iid or iid in seen_ids:
                    continue
                ai_type = int(item.get("aiType", 0))
                if ai == "exclude" and is_ai_artwork(ai_type, item.get("tags")):
                    continue
                seen_ids.add(iid)
                results.append(
                    {
                        "id": iid,
                        "title": item.get("title", ""),
                        "user_id": str(item.get("userId", "")),
                        "user_name": item.get("userName", ""),
                        "page_count": int(item.get("pageCount", 1)),
                        "ai_type": ai_type,
                        "tags": item.get("tags", [])[:8],
                        "page_url": f"https://www.pixiv.net/artworks/{iid}",
                    }
                )
                if len(results) >= limit:
                    break
            page += 1
            if len(results) < limit and self.delay > 0:
                time.sleep(self.delay)

        return results

    def get_ranking(
        self,
        mode: str = "daily",
        content: str = "illust",
        limit: int = 5,
        date: str | None = None,
        ai: str = "exclude",
    ) -> tuple[str | None, list[dict[str, Any]]]:
        results: list[dict[str, Any]] = []
        page = 1
        rank_date: str | None = date

        while len(results) < limit and page <= 4:
            params: dict[str, Any] = {
                "mode": mode,
                "p": page,
                "format": "json",
            }
            if content != "all":
                params["content"] = content
            if date:
                params["date"] = date

            data = self._get_json("https://www.pixiv.net/ranking.php", params=params)
            if not rank_date:
                rank_date = data.get("date")
            contents = data.get("contents", [])
            if not contents:
                break

            for item in contents:
                iid = str(item.get("illust_id", ""))
                if not iid:
                    continue
                ai_type = int(item.get("illust_content_type", {}).get("ai", 0)) if isinstance(item.get("illust_content_type"), dict) else 0
                if ai == "exclude" and is_ai_artwork(ai_type, item.get("tags")):
                    continue
                results.append(
                    {
                        "rank": item.get("rank"),
                        "id": iid,
                        "title": item.get("title", ""),
                        "user_id": str(item.get("user_id", "")),
                        "user_name": item.get("user_name", ""),
                        "page_count": int(item.get("illust_page_count", 1)),
                        "tags": item.get("tags", [])[:8],
                        "page_url": f"https://www.pixiv.net/artworks/{iid}",
                    }
                )
                if len(results) >= limit:
                    break
            page += 1
            if len(results) < limit and self.delay > 0:
                time.sleep(self.delay)

        return rank_date, results

    def get_user_artworks(self, user_id: str, limit: int = 5) -> dict[str, Any]:
        profile = self._get_json(f"https://www.pixiv.net/ajax/user/{user_id}/profile/all")
        body = profile.get("body", {})
        illusts_map = body.get("illusts") or {}
        manga_map = body.get("manga") or {}
        all_ids: list[str] = []
        if isinstance(illusts_map, dict):
            all_ids.extend(illusts_map.keys())
        if isinstance(manga_map, dict):
            all_ids.extend(manga_map.keys())
        all_ids = sorted(set(all_ids), key=lambda x: int(x) if x.isdigit() else 0, reverse=True)

        user_info = self._get_json(f"https://www.pixiv.net/ajax/user/{user_id}")
        user_name = user_info.get("body", {}).get("name", "")

        selected = all_ids[:limit]
        items = [
            {
                "id": iid,
                "page_url": f"https://www.pixiv.net/artworks/{iid}",
                "user_id": user_id,
                "user_name": user_name,
            }
            for iid in selected
        ]
        return {
            "user_id": user_id,
            "user_name": user_name,
            "total_works": len(all_ids),
            "items": items,
        }

    def top_artworks(
        self,
        keyword: str,
        limit: int = 10,
        mode: str = "safe",
        ai: str = "exclude",
        solo: bool = True,
        exclude_tags: set[str] | None = None,
        pool_limit: int = 160,
        proxy: str | None = None,
    ) -> tuple[int, list[dict[str, Any]]]:
        """Collect high-bookmark candidates across users入り tiers and rank by real bookmark_count."""
        cand_ids: list[str] = []
        seen: set[str] = set()

        def add_id(iid: Any) -> None:
            s = str(iid or "")
            if s.isdigit() and s not in seen:
                seen.add(s)
                cand_ids.append(s)

        q0 = urllib.parse.quote(keyword.strip(), safe="")
        try:
            d0 = self._get_json(
                f"https://www.pixiv.net/ajax/search/artworks/{q0}",
                params={"word": keyword.strip(), "order": "popular_d", "mode": mode, "p": 1, "s_mode": "s_tag", "type": "all"},
            )
            for item in d0.get("body", {}).get("popular", {}).get("permanent", []):
                add_id(item.get("id"))
        except Exception:
            pass

        tiers = [100000, 50000, 30000, 10000, 5000, 1000, 500]
        enough_high = max(limit * 6, 60)
        for tier in tiers:
            if len(cand_ids) >= enough_high and tier <= 5000:
                break
            tag_query = f"{keyword.strip()} {tier}users入り"
            qt = urllib.parse.quote(tag_query, safe="")
            max_p = 2 if tier in (50000, 10000, 5000) else 1
            for p in range(1, max_p + 1):
                try:
                    dt = self._get_json(
                        f"https://www.pixiv.net/ajax/search/artworks/{qt}",
                        params={"word": tag_query, "order": "date_d", "mode": mode, "p": p, "s_mode": "s_tag", "type": "all"},
                    )
                    items = dt.get("body", {}).get("illustManga", {}).get("data", [])
                    if not items:
                        break
                    for item in items:
                        if not item.get("isAdContainer"):
                            add_id(item.get("id"))
                except Exception:
                    break

        if len(cand_ids) < limit * 3:
            try:
                d_fb = self._get_json(
                    f"https://www.pixiv.net/ajax/search/artworks/{q0}",
                    params={"word": keyword.strip(), "order": "date_d", "mode": mode, "p": 1, "s_mode": "s_tag", "type": "all"},
                )
                for item in d_fb.get("body", {}).get("illustManga", {}).get("data", []):
                    if not item.get("isAdContainer"):
                        add_id(item.get("id"))
            except Exception:
                pass

        default_solo_exclude_tags = {
            "漫画", "4コマ", "まとめ", "ログ",
            "講座", "描き方", "メイキング", "チュートリアル", "フリー素材", "素材",
            "集合", "全員集合", "集合絵", "複数", "2girls", "3girls",
            "multiple girls", "couple", "ペア", "姉妹", "兄弟", "家族",
        }
        blocked_tags = set(exclude_tags or set())
        if solo:
            blocked_tags |= default_solo_exclude_tags

        def fetch_info(iid: str) -> dict[str, Any] | None:
            cl = PixivClient(proxy=proxy, delay=0.05)
            try:
                info = cl.get_illust_info(iid)
                if mode == "safe" and info.get("x_restrict", 0) != 0:
                    return None
                if ai == "exclude" and is_ai_artwork(info.get("ai_type", 0), info.get("tags")):
                    return None
                if solo:
                    if info.get("illust_type", 0) != 0 or info.get("page_count", 1) > 2:
                        return None
                tags = set(info.get("tags", []))
                if blocked_tags and (tags & blocked_tags):
                    return None
                return info
            except Exception:
                return None

        infos: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = [ex.submit(fetch_info, iid) for iid in cand_ids[:pool_limit]]
            for f in as_completed(futs):
                res = f.result()
                if res:
                    infos.append(res)

        infos.sort(key=lambda x: x.get("bookmark_count", 0), reverse=True)
        ranked: list[dict[str, Any]] = []
        for idx, info in enumerate(infos[:limit], 1):
            info["rank"] = idx
            ranked.append(info)
        return len(cand_ids), ranked


def download_batch(
    client: PixivClient,
    items: list[dict[str, Any]],
    out_dir: Path,
    quality: str,
    max_pages: int,
    overwrite: bool,
    ai: str = "exclude",
) -> list[dict[str, Any]]:
    downloaded: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        iid = item["id"]
        try:
            res = client.download_illust(
                iid,
                out_dir=out_dir,
                quality=quality,
                max_pages=max_pages,
                overwrite=overwrite,
            )
            if ai == "exclude" and is_ai_artwork(res.get("ai_type", 0), res.get("tags")):
                for f in res.get("files", []):
                    if not f.get("skipped"):
                        Path(f["path"]).unlink(missing_ok=True)
                continue
            if "rank" in item:
                res["rank"] = item["rank"]
            downloaded.append(res)
        except Exception as exc:
            downloaded.append(
                {
                    "id": iid,
                    "title": item.get("title", ""),
                    "user_name": item.get("user_name", ""),
                    "page_url": item.get("page_url", f"https://www.pixiv.net/artworks/{iid}"),
                    "files": [],
                    "errors": [str(exc)],
                }
            )
        if client.delay > 0 and idx < len(items) - 1:
            time.sleep(client.delay)
    return downloaded


def print_output(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    status = payload.get("status", "ok")
    if status != "ok":
        print(f"[ERROR] {payload.get('error', 'Unknown error')}", file=sys.stderr)
        return

    action = payload.get("action")
    if action == "auth":
        print(payload.get("message", ""))
        return

    print(f"Action: {action}")
    if payload.get("output_dir"):
        print(f"Output: {payload['output_dir']}")
    items = payload.get("artworks") or payload.get("items") or []
    for item in items:
        prefix = f"#{item['rank']} " if item.get("rank") else ""
        print(f"- {prefix}[{item.get('id')}] {item.get('title', '')} — {item.get('user_name', '')} ({item.get('page_url', '')})")
        for f in item.get("files", []):
            tag = "skipped" if f.get("skipped") else f"{f.get('size_bytes', 0)} bytes"
            print(f"    -> {f['path']} ({tag})")
        for err in item.get("errors", []):
            print(f"    [ERR] {err}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Fetch and download images from Pixiv.")
    parser.add_argument("--proxy", help="HTTP/HTTPS proxy URL (defaults to env PIXIV_PROXY/HTTPS_PROXY).")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    sub = parser.add_subparsers(dest="command", required=True)

    # fetch
    p_fetch = sub.add_parser("fetch", help="Download a Pixiv artwork by ID/URL (auto-detects user URL too).")
    p_fetch.add_argument("target", help="Pixiv artwork ID, artwork URL, or user URL.")
    p_fetch.add_argument("--out", help="Output directory.")
    p_fetch.add_argument("--quality", choices=["original", "regular", "small"], default="original")
    p_fetch.add_argument("--max-pages", type=int, default=0, help="Max pages per artwork (0 = all).")
    p_fetch.add_argument("--limit", type=int, default=5, help="Used if target is a user URL.")
    p_fetch.add_argument("--overwrite", action="store_true")
    p_fetch.add_argument("--json", action="store_true", dest="as_json")

    # top (default preference: highest real bookmark count + solo only unless --group)
    p_top = sub.add_parser("top", help="Search and rank artworks by real bookmark count (highest first, solo by default).")
    p_top.add_argument("keyword", help="Search keyword or Pixiv tag.")
    p_top.add_argument("--limit", type=int, default=10)
    p_top.add_argument("--mode", choices=["safe", "r18", "all"], default="safe")
    p_top.add_argument("--ai", choices=["include", "exclude"], default="exclude")
    p_top.add_argument("--solo", dest="solo", action="store_true", default=True, help="Keep single-character illustrations only (default).")
    p_top.add_argument("--group", "--no-solo", dest="solo", action="store_false", help="Allow multi-character / CP / group illustrations.")
    p_top.add_argument("--exclude-tags", help="Comma-separated tags to exclude.")
    p_top.add_argument("--pool-limit", type=int, default=160, help="Max candidate artworks to inspect for real bookmark counts.")
    p_top.add_argument("--max-pages", type=int, default=1, help="Max pages per artwork (0 = all).")
    p_top.add_argument("--quality", choices=["original", "regular", "small"], default="original")
    p_top.add_argument("--out", help="Output directory.")
    p_top.add_argument("--no-download", action="store_true")
    p_top.add_argument("--overwrite", action="store_true")
    p_top.add_argument("--json", action="store_true", dest="as_json")

    # search
    p_search = sub.add_parser("search", help="Search Pixiv artworks by keyword/tag.")
    p_search.add_argument("keyword", help="Search keyword or tag.")
    p_search.add_argument("--limit", type=int, default=5)
    p_search.add_argument("--order", choices=["date_d", "date", "popular_d"], default="date_d")
    p_search.add_argument("--mode", choices=["safe", "r18", "all"], default="safe")
    p_search.add_argument("--s-mode", choices=["s_tag", "s_tag_full", "s_tc"], default="s_tag")
    p_search.add_argument("--ai", choices=["include", "exclude"], default="exclude")
    p_search.add_argument("--min-users", type=int, help="Append <N>users入り tag (e.g. 1000, 5000).")
    p_search.add_argument("--max-pages", type=int, default=1, help="Max pages per artwork (0 = all).")
    p_search.add_argument("--quality", choices=["original", "regular", "small"], default="original")
    p_search.add_argument("--out", help="Output directory.")
    p_search.add_argument("--no-download", action="store_true")
    p_search.add_argument("--overwrite", action="store_true")
    p_search.add_argument("--json", action="store_true", dest="as_json")

    # rank
    p_rank = sub.add_parser("rank", help="Fetch Pixiv ranking artworks.")
    p_rank.add_argument(
        "mode",
        nargs="?",
        default="daily",
        choices=["daily", "weekly", "monthly", "rookie", "original", "male", "female", "daily_r18", "weekly_r18"],
    )
    p_rank.add_argument("--content", choices=["illust", "manga", "all"], default="illust")
    p_rank.add_argument("--date", help="Optional date YYYYMMDD.")
    p_rank.add_argument("--limit", type=int, default=5)
    p_rank.add_argument("--ai", choices=["include", "exclude"], default="exclude")
    p_rank.add_argument("--max-pages", type=int, default=1, help="Max pages per artwork (0 = all).")
    p_rank.add_argument("--quality", choices=["original", "regular", "small"], default="original")
    p_rank.add_argument("--out", help="Output directory.")
    p_rank.add_argument("--no-download", action="store_true")
    p_rank.add_argument("--overwrite", action="store_true")
    p_rank.add_argument("--json", action="store_true", dest="as_json")

    # user
    p_user = sub.add_parser("user", help="Fetch artworks by Pixiv artist ID or profile URL.")
    p_user.add_argument("target", help="Artist user ID or profile URL.")
    p_user.add_argument("--limit", type=int, default=5)
    p_user.add_argument("--ai", choices=["include", "exclude"], default="exclude")
    p_user.add_argument("--max-pages", type=int, default=1, help="Max pages per artwork (0 = all).")
    p_user.add_argument("--quality", choices=["original", "regular", "small"], default="original")
    p_user.add_argument("--out", help="Output directory.")
    p_user.add_argument("--no-download", action="store_true")
    p_user.add_argument("--overwrite", action="store_true")
    p_user.add_argument("--json", action="store_true", dest="as_json")

    # auth
    p_auth = sub.add_parser("auth", help="Manage optional Pixiv PHPSESSID cookie in macOS Keychain.")
    p_auth.add_argument("auth_action", choices=["status", "set", "clear"])
    p_auth.add_argument("--json", action="store_true", dest="as_json")

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    as_json = bool(getattr(args, "as_json", False))

    try:
        if args.command == "auth":
            if args.auth_action == "status":
                client = PixivClient(proxy=args.proxy)
                info = client.check_auth()
                print_output({"status": "ok", "action": "auth", **info}, as_json)
                return 0
            if args.auth_action == "set":
                if sys.stdin.isatty():
                    val = getpass.getpass("Paste Pixiv PHPSESSID (hidden): ").strip()
                else:
                    val = sys.stdin.read().strip()
                if not val:
                    raise ValueError("Empty PHPSESSID provided.")
                save_keychain_cookie(val)
                client = PixivClient(proxy=args.proxy)
                info = client.check_auth()
                print_output({"status": "ok", "action": "auth", "saved": True, **info}, as_json)
                return 0
            if args.auth_action == "clear":
                removed = clear_keychain_cookie()
                msg = "Removed PHPSESSID from Keychain." if removed else "No PHPSESSID found in Keychain."
                print_output({"status": "ok", "action": "auth", "removed": removed, "message": msg}, as_json)
                return 0

        client = PixivClient(proxy=args.proxy)

        if args.command == "fetch":
            illust_id = parse_illust_id(args.target)
            if illust_id:
                out_dir = Path(args.out).expanduser() if args.out else (DEFAULT_OUTPUT_ROOT / "artworks")
                art = client.download_illust(
                    illust_id,
                    out_dir=out_dir,
                    quality=args.quality,
                    max_pages=args.max_pages,
                    overwrite=args.overwrite,
                )
                print_output(
                    {
                        "status": "ok",
                        "action": "fetch",
                        "output_dir": str(out_dir),
                        "artworks": [art],
                    },
                    as_json,
                )
                return 0

            user_id = parse_user_id(args.target)
            if user_id:
                args.command = "user"
                args.ai = "exclude"
                args.no_download = False
                if args.max_pages == 0:
                    args.max_pages = 1
            else:
                raise ValueError(f"Unrecognized Pixiv artwork/user ID or URL: {args.target}")

        if args.command == "top":
            ex_tags = {t.strip() for t in (args.exclude_tags or "").split(",") if t.strip()}
            pool_size, items = client.top_artworks(
                keyword=args.keyword,
                limit=args.limit,
                mode=args.mode,
                ai=args.ai,
                solo=args.solo,
                exclude_tags=ex_tags,
                pool_limit=args.pool_limit,
                proxy=args.proxy,
            )
            folder_name = sanitize_filename(args.keyword, max_len=40)
            out_dir = Path(args.out).expanduser() if args.out else (DEFAULT_OUTPUT_ROOT / folder_name)
            if args.no_download:
                print_output(
                    {
                        "status": "ok",
                        "action": "top",
                        "keyword": args.keyword,
                        "pool_size": pool_size,
                        "count": len(items),
                        "items": items,
                    },
                    as_json,
                )
                return 0
            artworks = download_batch(
                client,
                items,
                out_dir=out_dir,
                quality=args.quality,
                max_pages=args.max_pages,
                overwrite=args.overwrite,
                ai=args.ai,
            )
            print_output(
                {
                    "status": "ok",
                    "action": "top",
                    "keyword": args.keyword,
                    "pool_size": pool_size,
                    "output_dir": str(out_dir),
                    "count": len(artworks),
                    "artworks": artworks,
                },
                as_json,
            )
            return 0

        if args.command == "search":
            items = client.search_artworks(
                keyword=args.keyword,
                limit=args.limit,
                order=args.order,
                mode=args.mode,
                ai=args.ai,
                min_users=args.min_users,
                s_mode=args.s_mode,
            )
            folder_name = sanitize_filename(args.keyword, max_len=40)
            out_dir = Path(args.out).expanduser() if args.out else (DEFAULT_OUTPUT_ROOT / folder_name)
            if args.no_download:
                print_output(
                    {
                        "status": "ok",
                        "action": "search",
                        "keyword": args.keyword,
                        "count": len(items),
                        "items": items,
                    },
                    as_json,
                )
                return 0
            artworks = download_batch(
                client,
                items,
                out_dir=out_dir,
                quality=args.quality,
                max_pages=args.max_pages,
                overwrite=args.overwrite,
                ai=args.ai,
            )
            print_output(
                {
                    "status": "ok",
                    "action": "search",
                    "keyword": args.keyword,
                    "output_dir": str(out_dir),
                    "count": len(artworks),
                    "artworks": artworks,
                },
                as_json,
            )
            return 0

        if args.command == "rank":
            rank_date, items = client.get_ranking(
                mode=args.mode,
                content=args.content,
                limit=args.limit,
                date=args.date,
                ai=args.ai,
            )
            date_tag = rank_date or time.strftime("%Y%m%d")
            out_dir = Path(args.out).expanduser() if args.out else (DEFAULT_OUTPUT_ROOT / "ranking" / f"{args.mode}_{date_tag}")
            if args.no_download:
                print_output(
                    {
                        "status": "ok",
                        "action": "rank",
                        "mode": args.mode,
                        "date": rank_date,
                        "count": len(items),
                        "items": items,
                    },
                    as_json,
                )
                return 0
            artworks = download_batch(
                client,
                items,
                out_dir=out_dir,
                quality=args.quality,
                max_pages=args.max_pages,
                overwrite=args.overwrite,
                ai=args.ai,
            )
            print_output(
                {
                    "status": "ok",
                    "action": "rank",
                    "mode": args.mode,
                    "date": rank_date,
                    "output_dir": str(out_dir),
                    "count": len(artworks),
                    "artworks": artworks,
                },
                as_json,
            )
            return 0

        if args.command == "user":
            uid = parse_user_id(args.target)
            if not uid:
                raise ValueError(f"Invalid Pixiv user ID or URL: {args.target}")
            uinfo = client.get_user_artworks(uid, limit=args.limit)
            folder_name = sanitize_filename(f"{uid}_{uinfo['user_name']}" if uinfo["user_name"] else uid, max_len=50)
            out_dir = Path(args.out).expanduser() if args.out else (DEFAULT_OUTPUT_ROOT / "users" / folder_name)
            if args.no_download:
                print_output(
                    {
                        "status": "ok",
                        "action": "user",
                        **uinfo,
                    },
                    as_json,
                )
                return 0
            artworks = download_batch(
                client,
                uinfo["items"],
                out_dir=out_dir,
                quality=args.quality,
                max_pages=args.max_pages,
                overwrite=args.overwrite,
                ai=args.ai,
            )
            print_output(
                {
                    "status": "ok",
                    "action": "user",
                    "user_id": uinfo["user_id"],
                    "user_name": uinfo["user_name"],
                    "total_works": uinfo["total_works"],
                    "output_dir": str(out_dir),
                    "count": len(artworks),
                    "artworks": artworks,
                },
                as_json,
            )
            return 0

        raise ValueError(f"Unsupported command: {args.command}")
    except Exception as exc:
        print_output({"status": "error", "error": str(exc)}, as_json)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
