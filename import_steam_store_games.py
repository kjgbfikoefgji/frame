import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from pathlib import Path


OUT_PATH = Path("steam_all_games.json")
PAGE_SIZE = 100
STEAM_SEARCH_URL = "https://store.steampowered.com/search/results/"


def fetch_page(start):
    params = {
        "query": "",
        "start": start,
        "count": PAGE_SIZE,
        "dynamic_data": "",
        "sort_by": "_ASC",
        "category1": "998",
        "snr": "1_7_7_151_7",
        "infinite": "1",
    }
    url = STEAM_SEARCH_URL + "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 FRAME local importer"})
    for attempt in range(6):
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            if error.code != 429 or attempt == 5:
                raise
            wait_seconds = 8 + attempt * 8
            print(f"rate limited at {start}, waiting {wait_seconds}s")
            time.sleep(wait_seconds)


def parse_games(results_html):
    games = []
    for block in re.findall(r"<a\s+href=.*?</a>", results_html, flags=re.S):
        app_match = re.search(r'data-ds-appid="(\d+)"', block)
        if not app_match:
            continue
        appid = int(app_match.group(1))
        title_match = re.search(r'<span class="title">(.*?)</span>', block, flags=re.S)
        if not title_match:
            continue
        name = html.unescape(re.sub(r"\s+", " ", title_match.group(1)).strip())
        if not name:
            continue
        img_match = re.search(r'<img src="([^"]+)"', block)
        image = html.unescape(img_match.group(1)) if img_match else f"https://cdn.akamai.steamstatic.com/steam/apps/{appid}/capsule_616x353.jpg"
        release_match = re.search(r'<div class="col search_released responsive_secondrow">(.*?)</div>', block, flags=re.S)
        release = html.unescape(re.sub(r"\s+", " ", release_match.group(1)).strip()) if release_match else "Steam"
        games.append({
            "steam_id": appid,
            "game_name": name,
            "game_slug": f"steam-app-{appid}",
            "genre": "Steam",
            "platforms": ["PC"],
            "rating": "Steam",
            "owners": "Steam catalog",
            "positive": 0,
            "negative": 0,
            "release": release or "Steam",
            "image": image,
        })
    return games


def load_existing():
    if not OUT_PATH.exists():
        return {"games": [], "next_start": 0, "total_count": None}
    data = json.loads(OUT_PATH.read_text(encoding="utf-8-sig"))
    if data.get("source") != STEAM_SEARCH_URL:
        return {"games": [], "next_start": 0, "total_count": None}
    games = data.get("games", [])
    return {
        "games": games,
        "next_start": data.get("next_start", len(games)),
        "total_count": data.get("total_count"),
    }


def save(games, next_start, total_count):
    OUT_PATH.write_text(json.dumps({
        "updated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "source": STEAM_SEARCH_URL,
        "total_count": total_count,
        "count": len(games),
        "next_start": next_start,
        "games": games,
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    state = load_existing()
    games = state["games"]
    seen = {item["steam_id"] for item in games}
    next_start = state["next_start"]
    total_count = state["total_count"]

    while total_count is None or next_start < total_count:
        data = fetch_page(next_start)
        total_count = int(data.get("total_count") or total_count or 0)
        page_games = parse_games(data.get("results_html", ""))
        added = 0
        for game in page_games:
            if game["steam_id"] in seen:
                continue
            seen.add(game["steam_id"])
            games.append(game)
            added += 1
        next_start += PAGE_SIZE
        save(games, next_start, total_count)
        if next_start % 1000 == 0 or added == 0:
            print(f"saved {len(games)} / {total_count}")
        if added == 0 and not page_games:
            break
        time.sleep(0.7)

    save(games, next_start, total_count)
    print(f"done {len(games)} / {total_count}")


if __name__ == "__main__":
    main()
