from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import main  # noqa: E402


def by_name(catalog, name):
    key = main.canonical_game_name(name)
    return next(
        game for game in catalog
        if main.canonical_game_name(game.get('game_name') or '') == key
    )


def filtered(catalog, genre='all', price='all', sort='popular', quality='all'):
    return list(main.filtered_game_items(genre, 'all', price, sort, quality))


def names(games):
    return {
        main.canonical_game_name(game.get('game_name') or '')
        for game in games
    }


def assert_not_in(banned_names, games, label):
    found = names(games)
    bad = [
        name for name in banned_names
        if main.canonical_game_name(name) in found
    ]
    assert not bad, f'{label}: зайві ігри у списку: {bad}'


def assert_has_good_visible_data(games, label, limit=12):
    broken = []
    for game in games[:limit]:
        if not main.display_release_date(game):
            broken.append(f"{game.get('game_name')} / no release")
        if main.price_filter_bucket(game) is None:
            broken.append(f"{game.get('game_name')} / no price")
        if not game.get('image') or 'game-cover-fallback' in str(game.get('image')):
            broken.append(f"{game.get('game_name')} / fallback image")
    assert not broken, f'{label}: слабкі видимі дані: {broken}'


def main_check():
    catalog = main.game_catalog()

    assert main.rating_value({'rating': 'Steam топ'}) == 0.0
    assert main.rating_label({'rating': 'Steam топ'}) == '—'
    assert main.price_label_uah({'price_tier': 'Платні'}) == ''

    aaa_games = filtered(catalog, genre='AAA')
    assert by_name(catalog, '007 First Light') in aaa_games
    assert_not_in(
        [
            'Counter-Strike 2',
            'Counter-Strike: Source',
            'Half-Life',
            'Half-Life 2',
            'Half-Life 2: Lost Coast',
            'Team Fortress 2',
            'Arma 3',
            'Doki Doki Literature Club!',
            'Mount & Blade: Warband',
            'Life is Strange - Episode 1',
            'theHunter: Call of the Wild',
            'Crab Game',
            'Castle Crashers',
            'Unturned',
            'Fall Guys: Ultimate Knockout',
            'STAR WARS Empire at War - Gold Pack',
            'Sid Meier\'s Civilization® V',
        ],
        aaa_games,
        'AAA',
    )
    assert_has_good_visible_data(aaa_games, 'AAA')
    verified_aaa = filtered(catalog, genre='AAA', quality='verified')
    assert verified_aaa, 'AAA / Перевірені не має бути порожнім'
    for game in verified_aaa[:40]:
        assert main.visible_data_quality_score(game) >= 12, (
            f"У перевірених AAA є слабкий запис: {game.get('game_name')}"
        )

    forza5 = by_name(catalog, 'Forza Horizon 5')
    forza6 = by_name(catalog, 'Forza Horizon 6')
    assert main.popularity_value(forza5) > main.popularity_value(forza6)

    gta4 = by_name(catalog, 'Grand Theft Auto IV: Complete Edition')
    assert gta4.get('release') == '2008-12-03', gta4.get('release')

    expensive = filtered(catalog, genre='AAA', price='Дорогі')
    assert expensive, 'Фільтр 1500+ грн не має бути порожнім'
    for game in expensive[:60]:
        price = main.parse_uah_price(game.get('price_label'))
        assert price is not None and price >= 1500, (
            f"У дорогих знайшлась неправильна ціна: "
            f"{game.get('game_name')} / {game.get('price_label')}"
        )
        rendered_game = main.enrich_game_with_steam_details(game, allow_network=False)
        rendered_price = main.parse_uah_price(rendered_game.get('price_label'))
        assert rendered_price is not None and rendered_price >= 1500, (
            f"Кеш Steam перетер ручну дорогу ціну: "
            f"{rendered_game.get('game_name')} / {rendered_game.get('price_label')}"
        )

    indie = filtered(catalog, genre='Інді')
    assert len(indie) > 20, f'Інді має містити більше ігор, зараз {len(indie)}'
    assert_not_in(
        ['Heroes of Might and Magic: Olden Era', 'Black Myth: Wukong', 'Elden Ring'],
        indie[:30],
        'Топ інді',
    )
    indie_top_names = names(indie[:12])
    assert main.canonical_game_name('R.E.P.O.') in indie_top_names
    assert main.canonical_game_name('Everything is Crab: The Animal Evolution Roguelite') not in indie_top_names
    assert_has_good_visible_data(indie, 'Інді')

    racing = filtered(catalog, genre='Перегони')
    racing_names = names(racing[:8])
    assert main.canonical_game_name('Forza Horizon 5') in racing_names
    assert main.canonical_game_name('Forza Horizon 6') not in names(racing[:5])
    assert_has_good_visible_data(racing, 'Перегони')

    strategy_top = filtered(catalog, genre='Стратегія')[:30]
    assert_not_in(
        [
            'Half-Life 2: Lost Coast',
            'Half-Life 2',
            'Counter-Strike 2',
            'War Robots: Frontiers',
            'STAR WARS Republic Commando',
            'STAR WARS Battlefront (Classic, 2004)',
        ],
        strategy_top,
        'Топ стратегій',
    )
    assert_has_good_visible_data(filtered(catalog, genre='Стратегія'), 'Стратегія')

    horror = filtered(catalog, genre='Хорор')
    assert main.canonical_game_name('R.E.P.O.') in names(horror[:5])
    assert main.canonical_game_name('Hitman: Blood Money') not in names(horror[:40])
    assert_has_good_visible_data(horror, 'Хорор')

    rpg = filtered(catalog, genre='RPG')
    assert_has_good_visible_data(rpg, 'RPG')

    primary_genres = [
        'AAA', 'Інді', 'Шутер', 'Перегони', 'Стратегія', 'Хорор',
        'Кооператив', 'Батл-рояль', 'Екшен', 'RPG', 'Action RPG',
        'Симулятор', 'Головоломка', 'Виживання',
    ]
    for genre in primary_genres:
        for sort in ('popular', 'new', 'rating'):
            visible = filtered(catalog, genre=genre, sort=sort)
            assert_has_good_visible_data(visible, f'{genre} / {sort}')

    newest = filtered(catalog, genre='AAA', sort='new')
    dates = [main.release_value(game) for game in newest[:20]]
    assert dates == sorted(dates, reverse=True), 'Сортування за датою не спадне'

    print('OK: catalog filters look consistent')


if __name__ == '__main__':
    main_check()
