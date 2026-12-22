#!/usr/bin/env python3
"""游民星空游戏发售表静态拉取（标准库实现）

与 gamersky_spider.py（Scrapy + Playwright）不同，本脚本直接解析
https://ku.gamersky.com/release/{platform}_{YYYYMM}/ 的服务端 HTML，
无需安装 scrapy / playwright，适合在 Windows 上定时更新。

合并策略（非交互，区别于 spider_base.merge_with_existing 的逐条询问）：
- 保留现有 JSON 中的全部游戏，不覆盖标题 / 简介；
- 同日期同名游戏只合并平台与类型；
- 新游戏追加；年份文件按日期排序，特殊分组（如 2026-Q2 / 2026-TBD）保留；
- index.json 按输出目录中实际存在的年份文件重建；
- 中文支持：为新增的中文标题在 game-trans.json 中补 zh 索引条目
  （en/jp 先用中文名占位，与 fill_game_trans.py 的未知规则一致，
  不覆盖已有翻译）；并为新增的中文类型在 i18n.json 的 en.genreTypes
  中补英文对照，未知类型记录到日志。

用法：
    python scripts/fetch_release_static.py
    python scripts/fetch_release_static.py --start-ym 202606 --end-ym 202702
"""
import argparse
import html
import json
import os
import re
import time
import urllib.error
import urllib.request
from collections import defaultdict

PLATFORM_LABELS = {
    "pc": "PC",
    "ps5": "PS5",
    "xsx": "Xbox Series X|S",
    "ps4": "PS4",
    "switch": "NS",
    "switch2": "NS2",
    "xboxone": "Xbox One",
}

URL_TEMPLATE = "https://ku.gamersky.com/release/{platform}_{ym}/"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

# 中文类型 -> 英文对照（覆盖现有数据中的全部类型及常见新类型）
GENRE_EN = {
    "MOBA": "MOBA",
    "MMORPG": "MMORPG",
    "MMOPRG": "MMORPG",
    "休闲游戏": "Casual",
    "休闲益智": "Casual Puzzle",
    "益智休闲": "Casual Puzzle",
    "体育游戏": "Sports",
    "体育": "Sports",
    "运动": "Sports",
    "冒险": "Adventure",
    "冒险游戏": "Adventure",
    "冒险解谜": "Adventure Puzzle",
    "冒险解密": "Adventure Puzzle",
    "冒险悬疑游戏": "Adventure Mystery",
    "冒险恐怖": "Adventure Horror",
    "恐怖冒险": "Horror Adventure",
    "生存冒险": "Survival Adventure",
    "文字冒险": "Text Adventure",
    "少女冒险": "Adventure",
    "恋爱冒险": "Romance Adventure",
    "动作": "Action",
    "动作游戏": "Action",
    "动作冒险": "Action Adventure",
    "动作冒险游戏": "Action Adventure",
    "横版动作": "Side-scrolling Action",
    "动作角色扮演": "Action RPG",
    "动作角色扮演游戏": "Action RPG",
    "即时战略": "Real-time Strategy",
    "策略游戏": "Strategy",
    "策略": "Strategy",
    "策略战棋": "Strategy",
    "策略塔防": "Tower Defense",
    "策略角色扮演": "Strategy RPG",
    "平台游戏": "Platformer",
    "平台跳跃": "Platformer",
    "格斗游戏": "Fighting",
    "格斗": "Fighting",
    "模拟": "Simulation",
    "模拟游戏": "Simulation",
    "模拟经营": "Management Simulation",
    "生存模拟": "Survival Simulation",
    "飞行模拟": "Flight Simulation",
    "机甲模拟": "Mecha Simulation",
    "恋爱模拟": "Romance Simulation",
    "益智游戏": "Puzzle",
    "益智": "Puzzle",
    "益智解谜": "Puzzle",
    "悬疑解谜": "Mystery Puzzle",
    "解谜": "Puzzle",
    "竞速游戏": "Racing",
    "竞速": "Racing",
    "赛车竞速": "Racing",
    "竞速赛车": "Racing",
    "第一人称射击": "First-person Shooter",
    "第一人称射击游戏": "First-person Shooter",
    "第三人称射击": "Third-person Shooter",
    "第三人称射击游戏": "Third-person Shooter",
    "第三人称生存游戏": "Third-person Survival",
    "射击游戏": "Shooter",
    "俯视射击": "Top-down Shooter",
    "音乐射击": "Rhythm Shooter",
    "角色扮演": "RPG",
    "角色扮演游戏": "RPG",
    "恋爱养成": "Romance",
    "恋爱养成游戏": "Romance",
    "恋爱游戏": "Romance",
    "恋爱": "Romance",
    "音乐游戏": "Music",
    "冒险音乐游戏": "Music Adventure",
    "飞行射击": "Shoot 'em up",
    "飞行射击游戏": "Shoot 'em up",
    "生存恐怖": "Survival Horror",
    "恐怖游戏": "Horror",
    "生存游戏": "Survival",
    "卡牌游戏": "Card",
    "卡牌": "Card",
    "塔防": "Tower Defense",
    "视觉小说": "Visual Novel",
    "弹幕设计": "Bullet Hell",
    "休闲": "Casual",
    "回合策略": "Turn-based Strategy",
    "太空模拟": "Space Simulation",
    "独立游戏": "Indie",
    "第一人称射击(FPS)": "First-person Shooter",
    "第一人称设计(FPS)": "First-person Shooter",
    "3D沙盒休闲益智": "3D Sandbox Casual Puzzle",
}

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]")


def clean_text(text):
    """去 HTML 标签、解码实体、压缩空白并清除不可见字符。"""
    text = re.sub(r"<[^>]+>", "", text or "")
    text = html.unescape(text)
    text = INVISIBLE_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def normalize_genre(raw):
    genre = INVISIBLE_RE.sub("", (raw or "").strip())
    return re.sub(r"\s+", " ", genre).strip()


def split_genres(text):
    if not text:
        return []
    return [normalize_genre(p) for p in re.split(r"[\/、，,]\s*", text) if normalize_genre(p)]


def iter_year_months(start_ym, end_ym):
    start = int(start_ym[:4]) * 12 + int(start_ym[4:6]) - 1
    end = int(end_ym[:4]) * 12 + int(end_ym[4:6]) - 1
    for idx in range(start, end + 1):
        yield f"{idx // 12:04d}{idx % 12 + 1:02d}"


def fetch_page(platform, ym, retries=2):
    url = URL_TEMPLATE.format(platform=platform, ym=ym)
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.read().decode("utf-8", "ignore")
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            last_err = err
            if attempt < retries:
                time.sleep(2)
    raise RuntimeError(f"fetch failed {url}: {last_err}")


def parse_items(page_html):
    """解析一页发售列表，返回 [(date, title, genres, style), ...]。"""
    items = []
    for block in re.split(r'<li class="lx1">', page_html)[1:]:
        block = block.split("</li>", 1)[0]
        title_m = re.search(r'<div class="tit"><a[^>]*>(.*?)</a>', block, re.S)
        date_m = re.search(r"发行日期：(\d{4}-\d{2}-\d{2})", block)
        if not title_m or not date_m:
            continue
        title = clean_text(title_m.group(1))
        if not title:
            continue
        genres = []
        genre_div = re.search(r'<div class="txt">游戏类型：(.*?)</div>', block, re.S)
        if genre_div:
            genres = [clean_text(a) for a in re.findall(r"<a[^>]*>(.*?)</a>", genre_div.group(1), re.S)]
            genres = [g for g in genres if g]
        style = ""
        intr = re.search(r'<div class="Intr">.*?<p>(.*?)</p>', block, re.S)
        if intr:
            style = clean_text(intr.group(1))
        items.append((date_m.group(1), title, genres, style))
    return items


def collect_fetched(platforms, start_ym, end_ym):
    """拉取全部平台/月份，按 (date, title) 去重合并平台与类型。"""
    by_date = defaultdict(dict)  # date -> {title_lower: game dict}
    failures = []
    fetched_count = 0
    # 只保留日期落在所选月份范围内的条目（个别平台页会混入其它年份的日期）
    start_date = f"{start_ym[:4]}-{start_ym[4:]}-01"
    end_date = f"{end_ym[:4]}-{end_ym[4:]}-31"
    for platform in platforms:
        label = PLATFORM_LABELS.get(platform, platform.upper())
        for ym in iter_year_months(start_ym, end_ym):
            try:
                page = fetch_page(platform, ym)
            except RuntimeError as err:
                failures.append(str(err))
                continue
            items = parse_items(page)
            fetched_count += len(items)
            for date_str, title, genres, style in items:
                if not (start_date <= date_str <= end_date):
                    continue
                bucket = by_date[date_str]
                key = title.lower()
                existing = bucket.get(key)
                if existing:
                    existing["platforms"].add(label)
                    existing["genre"].update(split_genres("/".join(genres)))
                    if not existing["style"] and style:
                        existing["style"] = style
                else:
                    bucket[key] = {
                        "title": title,
                        "genre": set(split_genres("/".join(genres))),
                        "style": style,
                        "platforms": {label},
                    }
            print(f"  {platform} {ym}: {len(items)} items")
    return by_date, failures, fetched_count


def finalize_game(game):
    return {
        "title": game["title"],
        "genre": sorted(game["genre"]),
        "style": game["style"],
        "platforms": sorted(game["platforms"]),
    }


def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def dump_json(path, payload):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")


def merge_into_year_file(path, fetched_by_date):
    """把 fetched_by_date 中属于该年份的数据合并进现有文件，返回 (新增, 合并平台)。"""
    year = os.path.splitext(os.path.basename(path))[0]
    existing = load_json(path, [])
    if not isinstance(existing, list):
        existing = []
    # 现有数据按 date 建索引，保留原顺序；特殊分组（非 YYYY-MM-DD）原样保留
    groups = []
    by_date = {}
    for group in existing:
        if not isinstance(group, dict) or "date" not in group:
            continue
        if DATE_RE.match(str(group["date"])) and str(group["date"]).startswith(year):
            by_date[group["date"]] = group
            groups.append(group)
        else:
            groups.append(group)  # 特殊分组如 2026-Q2 / 2026-TBD
    added = 0
    merged_platforms = 0
    for date_str in sorted(fetched_by_date):
        if not date_str.startswith(year):
            continue
        fetched_games = fetched_by_date[date_str]
        group = by_date.get(date_str)
        if group is None:
            group = {"date": date_str, "displayDate": date_str, "games": []}
            by_date[date_str] = group
            groups.append(group)
        old_by_title = {g["title"].lower(): g for g in group.get("games", [])}
        for key, fetched in fetched_games.items():
            old = old_by_title.get(key)
            if old is None:
                group.setdefault("games", []).append(finalize_game(fetched))
                added += 1
            else:
                new_platforms = set(fetched["platforms"]) - set(old.get("platforms", []))
                if new_platforms:
                    old["platforms"] = sorted(set(old.get("platforms", [])) | set(fetched["platforms"]))
                    merged_platforms += len(new_platforms)
                old["genre"] = sorted(set(old.get("genre", [])) | fetched["genre"])
                if not old.get("style") and fetched["style"]:
                    old["style"] = fetched["style"]
    groups.sort(key=lambda g: str(g["date"]))
    if added or merged_platforms:
        dump_json(path, groups)
    return added, merged_platforms


def rebuild_index(output_dir):
    years = []
    for name in os.listdir(output_dir):
        m = re.match(r"(\d{4})\.json$", name)
        if m:
            years.append(name)
    years.sort(key=lambda n: int(n[:4]))
    index_path = os.path.join(output_dir, "index.json")
    if load_json(index_path, None) != years:
        dump_json(index_path, years)
    return years


def ensure_chinese_translations(output_dir, touched_years, trans_path):
    """为 touched 年份中中文标题补 zh 索引条目，不覆盖已有翻译。"""
    trans = load_json(trans_path, [])
    if not isinstance(trans, list):
        trans = []
    known = set()
    for entry in trans:
        if isinstance(entry, dict):
            for lang in ("zh", "en", "jp"):
                if entry.get(lang):
                    known.add(entry[lang])
    added = 0
    for year in sorted(touched_years):
        for group in load_json(os.path.join(output_dir, f"{year}.json"), []):
            for game in group.get("games", []):
                title = game.get("title", "")
                if title and CJK_RE.search(title) and title not in known:
                    trans.append({"zh": title, "en": title, "jp": title})
                    known.add(title)
                    added += 1
    if added:
        dump_json(trans_path, trans)
    return added


def ensure_genre_translations(output_dir, touched_years, i18n_path):
    """为 touched 年份中出现过的中文类型补 en.genreTypes 对照。"""
    i18n = load_json(i18n_path, {})
    if not isinstance(i18n, dict):
        i18n = {}
    en = i18n.setdefault("en", {})
    zh = i18n.setdefault("zh", {})
    genre_en = en.setdefault("genreTypes", {})
    genre_zh = zh.setdefault("genreTypes", {})
    unknown = []
    for year in sorted(touched_years):
        for group in load_json(os.path.join(output_dir, f"{year}.json"), []):
            for game in group.get("games", []):
                for genre in game.get("genre", []):
                    genre = normalize_genre(genre)
                    if not genre or genre in genre_en:
                        continue
                    if genre in GENRE_EN:
                        genre_en[genre] = GENRE_EN[genre]
                        genre_zh.setdefault(genre, genre)
                    elif CJK_RE.search(genre):
                        genre_en[genre] = genre  # 暂无对照，先用中文占位并报告
                        genre_zh.setdefault(genre, genre)
                        unknown.append(genre)
                    else:
                        genre_en[genre] = genre
                        genre_zh.setdefault(genre, genre)
    if genre_en or genre_zh:
        dump_json(i18n_path, i18n)
    return sorted(set(unknown))


def parse_args():
    parser = argparse.ArgumentParser(description="Fetch Gamersky release lists (static HTML)")
    parser.add_argument("--platforms", default=",".join(PLATFORM_LABELS),
                        help="Comma-separated: pc,ps5,xsx,ps4,switch,switch2,xboxone")
    parser.add_argument("--start-ym", default="202606", help="Start year+month, e.g. 202606")
    parser.add_argument("--end-ym", default="202702", help="End year+month, e.g. 202702")
    parser.add_argument("--output-dir", default=os.path.join("public", "data", "game-release"))
    parser.add_argument("--trans-file", default=os.path.join("public", "data", "game-trans.json"))
    parser.add_argument("--i18n-file", default=os.path.join("public", "data", "i18n.json"))
    return parser.parse_args()


def main():
    args = parse_args()
    platforms = [p.strip().lower() for p in args.platforms.split(",") if p.strip()]
    print(f"Fetching {platforms} {args.start_ym}..{args.end_ym} -> {args.output_dir}")
    by_date, failures, fetched_count = collect_fetched(platforms, args.start_ym, args.end_ym)
    print(f"Fetched raw items: {fetched_count}, unique (date,title): "
          f"{sum(len(v) for v in by_date.values())}")

    os.makedirs(args.output_dir, exist_ok=True)
    touched_years = sorted({d[:4] for d in by_date})
    total_added = total_merged = 0
    for year in touched_years:
        added, merged = merge_into_year_file(
            os.path.join(args.output_dir, f"{year}.json"), by_date)
        total_added += added
        total_merged += merged
        print(f"  {year}.json: +{added} new games, {merged} platform merges")

    index = rebuild_index(args.output_dir)
    print(f"index.json: {index}")
    trans_added = ensure_chinese_translations(args.output_dir, touched_years, args.trans_file)
    print(f"game-trans.json: +{trans_added} Chinese title entries")
    unknown_genres = ensure_genre_translations(args.output_dir, touched_years, args.i18n_file)
    if unknown_genres:
        print(f"WARNING: no EN translation for genres: {unknown_genres}")
    if failures:
        print(f"WARNING: {len(failures)} page(s) failed:")
        for f in failures:
            print(f"  {f}")
    print(f"DONE: added={total_added} platform_merges={total_merged} failures={len(failures)}")


if __name__ == "__main__":
    main()
