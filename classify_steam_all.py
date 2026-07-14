import json
import re
from collections import Counter
from pathlib import Path


PATH = Path("steam_all_games.json")

G = {
    "indie": "\u0406\u043d\u0434\u0456",
    "steam": "\u0421\u0442\u0456\u043c \u043a\u0430\u0442\u0430\u043b\u043e\u0433",
    "action": "\u0415\u043a\u0448\u0435\u043d",
    "shooter": "\u0428\u0443\u0442\u0435\u0440",
    "battle": "\u0411\u0430\u0442\u043b-\u0440\u043e\u044f\u043b\u044c",
    "survival": "\u0412\u0438\u0436\u0438\u0432\u0430\u043d\u043d\u044f",
    "strategy": "\u0421\u0442\u0440\u0430\u0442\u0435\u0433\u0456\u044f",
    "puzzle": "\u0413\u043e\u043b\u043e\u0432\u043e\u043b\u043e\u043c\u043a\u0430",
    "horror": "\u0425\u043e\u0440\u043e\u0440",
    "sim": "\u0421\u0438\u043c\u0443\u043b\u044f\u0442\u043e\u0440",
    "sport": "\u0421\u043f\u043e\u0440\u0442",
    "coop": "\u041a\u043e\u043e\u043f\u0435\u0440\u0430\u0442\u0438\u0432",
    "racing": "\u041f\u0435\u0440\u0435\u0433\u043e\u043d\u0438",
    "free": "\u0411\u0435\u0437\u043a\u043e\u0448\u0442\u043e\u0432\u043d\u0456",
    "paid": "\u041f\u043b\u0430\u0442\u043d\u0456",
    "expensive": "\u0414\u043e\u0440\u043e\u0433\u0456",
}

KNOWN = {
    "counter-strike 2": G["shooter"],
    "pubg: battlegrounds": G["battle"],
    "dota 2": "MOBA",
    "team fortress 2": G["shooter"],
    "apex legends": G["battle"],
    "naraka: bladepoint": G["battle"],
    "lego marvel super heroes": "AAA",
    "lego marvel super heroes 2": "AAA",
    "lego star wars: the skywalker saga": "AAA",
    "grand theft auto v": "AAA",
    "red dead redemption 2": "AAA",
    "cyberpunk 2077": "AAA",
    "elden ring": "Action RPG",
    "black myth: wukong": "AAA",
    "tom clancy's rainbow six siege": G["shooter"],
    "forza horizon 4": G["racing"],
    "forza horizon 5": G["racing"],
    "need for speed heat": G["racing"],
    "need for speed unbound": G["racing"],
}

PATTERNS = [
    (G["racing"], r"\b(racing|race|racer|rally|drift|drifting|speed|forza|need for speed|motogp|f1\b|nascar|carx|assetto|automobilista|truck simulator|ride\b|mxgp|kart|wrc|dirt rally|the crew|burnout|flatout|hot wheels)\b"),
    (G["battle"], r"\b(battle royale|pubg|apex|naraka|realm royale|bloodhunt|h1z1|farlight)\b"),
    (G["shooter"], r"\b(counter-strike|rainbow six|call of duty|battlefield|doom|quake|team fortress|valorant|sniper|shooter|gunfire|insurgency|left 4 dead|payday|killing floor|borderlands|halo|titanfall)\b"),
    ("MOBA", r"\b(dota|league of legends|smite|moba|predecessor|heroes of the storm)\b"),
    (G["survival"], r"\b(survival|survive|rust|dayz|ark:|the forest|sons of the forest|green hell|7 days to die|subnautica|project zomboid|valheim|palworld|raft|long dark|icarus|scum)\b"),
    (G["strategy"], r"\b(strategy|strategic|civilization|total war|age of empires|crusader kings|europa universalis|hearts of iron|stellaris|xcom|command & conquer|company of heroes|frostpunk|rimworld|factorio|anno\b|cities:)\b"),
    ("RPG", r"\b(rpg|baldur|witcher|skyrim|fallout|persona|pathfinder|divinity|dragon age|mass effect|monster hunter|diablo|grim dawn|yakuza|like a dragon|kingdom come)\b"),
    ("Action RPG", r"\b(elden ring|dark souls|sekiro|nioh|lords of the fallen|lies of p|soulslike|remnant)\b"),
    (G["puzzle"], r"\b(puzzle|escape room|hidden object|portal|witness|talos|baba is you|unpacking|logic|jigsaw)\b"),
    (G["horror"], r"\b(horror|resident evil|silent hill|outlast|amnesia|phasmo|dead space|evil within|alien: isolation|fnaf|fear\b)\b"),
    (G["sim"], r"\b(simulator|simulation|sims\b|farming|flight simulator|powerwash|euro truck|american truck|train sim|bus simulator|house flipper|planet coaster|planet zoo)\b"),
    (G["sport"], r"\b(football|soccer|nba|fifa|ea sports|tennis|golf|hockey|wwe|ufc|skate|skater|olympic)\b"),
    (G["coop"], r"\b(co-op|coop|cooperative|it takes two|overcooked|plateup|helldivers|deep rock galactic|we were here)\b"),
    (G["indie"], r"\b(hollow knight|stardew|terraria|celeste|undertale|hades|dead cells|cuphead|limbo|inside|gris|cocoon|animal well|balatro|vampire survivors|brotato|slay the spire|binding of isaac|spelunky|risk of rain|ori and|katana zero|hotline miami|papers please|fez\b|braid|shovel knight)\b"),
    ("AAA", r"\b(lego |marvel|star wars|god of war|spider-man|horizon zero|the last of us|final fantasy|tekken|street fighter|mortal kombat|resident evil|assassin's creed|far cry|watch dogs|hitman|tomb raider|metal gear|death stranding|control\b)\b"),
]

FREE_NAMES = (
    "counter-strike", "dota 2", "pubg", "apex legends", "team fortress",
    "warframe", "war thunder", "path of exile", "lost ark", "destiny 2",
    "the finals", "marvel rivals", "free to play", "free-to-play", "f2p",
    "world of tanks", "world of warships", "brawlhalla", "paladins", "smite",
    "unturned", "vrchat", "rec room", "efootball", "yu-gi-oh", "goose goose duck",
    "super animal royale", "naraka", "once human", "delta force", "wuthering waves",
    "zenless zone zero", "honkai", "genshin", "tower of fantasy", "albion online",
    "eve online", "runescape", "old school runescape", "planetside", "splitgate",
    "war robots", "crossout", "stumble guys", "goose goose duck",
)
EXPENSIVE_NAMES = (
    "call of duty", "forza", "final fantasy", "dragon's dogma", "elden ring",
    "cyberpunk", "red dead", "grand theft auto", "lego ", "star wars",
    "resident evil", "tekken", "street fighter",
)


def classify(name):
    key = name.casefold().strip()
    if key in KNOWN:
        return KNOWN[key]
    for genre, pattern in PATTERNS:
        if re.search(pattern, key, re.I):
            return genre
    return G["steam"]


def price_tier(name):
    key = name.casefold()
    if any(part in key for part in FREE_NAMES):
        return G["free"]
    if any(part in key for part in EXPENSIVE_NAMES):
        return G["expensive"]
    return G["paid"]


def main():
    data = json.loads(PATH.read_text(encoding="utf-8-sig"))
    games = data.get("games", [])
    for game in games:
        name = game.get("game_name") or ""
        game["genre"] = classify(name)
        game["price_tier"] = price_tier(name)
        steam_id = game.get("steam_id")
        if steam_id:
            game["image"] = f"https://cdn.akamai.steamstatic.com/steam/apps/{steam_id}/capsule_616x353.jpg"
        if game.get("rating") in ("Steam", "????", "\u2014"):
            game["rating"] = "\u2014"
    PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    counts = Counter(game.get("genre") for game in games)
    for genre, count in counts.most_common(20):
        print(f"{genre.encode('unicode_escape').decode()} {count}")


if __name__ == "__main__":
    main()
