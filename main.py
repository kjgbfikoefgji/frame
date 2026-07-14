from collections import OrderedDict
from datetime import datetime
from functools import lru_cache, wraps
import gzip
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from threading import Lock

from flask import Flask, abort, jsonify, redirect, render_template, request, send_from_directory, session, url_for

from steam_live import (
    data_revision as live_data_revision,
    get_game as get_live_game,
    get_games as get_live_games,
    get_rank_map as get_live_rank_map,
    get_trending as get_live_trending,
    start_background_refresh,
    status as live_data_status,
)


app = Flask(__name__, static_folder='public', static_url_path='/static')
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY') or os.urandom(32)
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 31536000

_PAGE_CACHE = OrderedDict()
_PAGE_CACHE_LOCK = Lock()
_PAGE_CACHE_MAX_ENTRIES = 64
_PAGE_CACHE_TTL_SECONDS = 15


def cache_html_page(ttl_seconds=15):
    def decorator(view):
        @wraps(view)
        def wrapped_view(*args, **kwargs):
            if request.method != 'GET':
                return view(*args, **kwargs)
            cache_key = (
                request.path,
                frozenset(request.args.items()),
                tuple(sorted(session.items())),
            )
            now = time.monotonic()
            with _PAGE_CACHE_LOCK:
                cached = _PAGE_CACHE.get(cache_key)
                if cached and now - cached['created_at'] < ttl_seconds:
                    _PAGE_CACHE.move_to_end(cache_key)
                    return cached['html']
            result = view(*args, **kwargs)
            if isinstance(result, str):
                with _PAGE_CACHE_LOCK:
                    _PAGE_CACHE[cache_key] = {'created_at': now, 'html': result}
                    _PAGE_CACHE.move_to_end(cache_key)
                    while len(_PAGE_CACHE) > _PAGE_CACHE_MAX_ENTRIES:
                        _PAGE_CACHE.popitem(last=False)
                return result
            return result

        return wrapped_view

    return decorator


@app.after_request
def add_cache_headers(response):
    path = request.path
    if path.startswith('/static/') or path.startswith('/styles/') or path.startswith('/scripts/'):
        response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    elif path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'
    return response


def load_configured_users():
    users = {}
    raw_users = os.environ.get('FRAME_USERS', '')
    for record in raw_users.split(','):
        if ':' not in record:
            continue
        username, password = record.split(':', 1)
        username = username.strip()
        password = password.strip()
        if username and password:
            users[username] = password
    return users


USERS = load_configured_users()


def existing_json_path(path):
    if os.path.exists(path):
        return path
    compressed_path = f'{path}.gz'
    if os.path.exists(compressed_path):
        return compressed_path
    return ''


def load_json_file(path, default=None, encoding='utf-8-sig'):
    actual_path = existing_json_path(path)
    if not actual_path:
        return default
    opener = gzip.open if actual_path.endswith('.gz') else open
    with opener(actual_path, 'rt', encoding=encoding) as json_file:
        return json.load(json_file)


def write_json_file(path, data, encoding='utf-8', compressed=False, **dump_kwargs):
    actual_path = f'{path}.gz' if compressed else path
    opener = gzip.open if compressed else open
    with opener(actual_path, 'wt', encoding=encoding) as json_file:
        json.dump(data, json_file, **dump_kwargs)
    if compressed and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


def login_required(view):
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if not session.get('user'):
            return redirect(url_for('login', next=request.path))
        return view(*args, **kwargs)

    return wrapped_view


CATEGORIES = {
    'Огляди': {
        'slug': 'reviews',
        'desc': 'Чесні враження від нових релізів, ремастерів і помітних хітів без зайвого шуму.',
        'image': '/static/games/category-reviews-handmade.svg',
    },
    'Гайди': {
        'slug': 'guides',
        'desc': 'Поради для проходження, налаштувань, прокачування та комфортної гри.',
        'image': '/static/games/category-guides-handmade.svg',
    },
    'Кіберспорт': {
        'slug': 'esports',
        'desc': 'Турніри, команди, тактики та історії з арени змагальних ігор.',
        'image': '/static/games/category-esports-handmade.svg',
    },
    'Інді-ігри': {
        'slug': 'indie',
        'desc': 'Невеликі проєкти з характером: атмосферні, сміливі й часто дуже несподівані.',
        'image': '/static/games/category-indie-handmade.svg',
    },
    'Залізо': {
        'slug': 'hardware',
        'desc': 'ПК, консолі, геймпади, гарнітури й налаштування для стабільного FPS.',
        'image': '/static/games/category-hardware-handmade.svg',
    },
    'Новини': {
        'slug': 'news',
        'desc': 'Короткі оновлення про ігрову індустрію, студії, анонси та важливі події.',
        'image': '/static/games/category-news.svg',
    },
    'Релізи': {
        'slug': 'releases',
        'desc': 'Календар нових ігор, демо, раннього доступу та великих оновлень.',
        'image': '/static/games/category-releases.svg',
    },
    'RPG': {
        'slug': 'rpg',
        'desc': 'Рольові світи, білди персонажів, квести, вибори та прокачування.',
        'image': '/static/games/category-rpg.svg',
    },
    'Екшен': {
        'slug': 'action',
        'desc': 'Динамічні ігри з боями, рухом, реакцією та яскравими моментами.',
        'image': '/static/games/category-action.svg',
    },
    'Стратегії': {
        'slug': 'strategy',
        'desc': 'Тактика, планування, менеджмент ресурсів і перемоги через розумні рішення.',
        'image': '/static/games/category-strategy.svg',
    },
    'Шутери': {
        'slug': 'shooters',
        'desc': 'Приціл, карти, зброя, командна гра та налаштування для точності.',
        'image': '/static/games/category-shooters.svg',
    },
    'Симулятори': {
        'slug': 'simulators',
        'desc': 'Ігри про керування, будівництво, транспорт, життя та системи.',
        'image': '/static/games/category-simulators.svg',
    },
    'Перегони': {
        'slug': 'racing',
        'desc': 'Авто, траси, кермо, геймпад, таймінги та налаштування керування.',
        'image': '/static/games/category-racing.svg',
    },
    'Хорори': {
        'slug': 'horror',
        'desc': 'Атмосферні, напружені й моторошні ігри для вечорів з навушниками.',
        'image': '/static/games/category-horror.svg',
    },
    'Пригоди': {
        'slug': 'adventure',
        'desc': 'Сюжетні подорожі, дослідження, загадки та сильна атмосфера.',
        'image': '/static/games/category-adventure.svg',
    },
    'Мобільні ігри': {
        'slug': 'mobile',
        'desc': 'Добірки та поради для смартфонів: короткі сесії, контролери й оптимізація.',
        'image': '/static/games/category-mobile.svg',
    },
    'Консолі': {
        'slug': 'consoles',
        'desc': 'PlayStation, Xbox, Nintendo, підписки, ексклюзиви та зручні налаштування.',
        'image': '/static/games/category-consoles.svg',
    },
    'ПК-геймінг': {
        'slug': 'pc-gaming',
        'desc': 'Збірки ПК, графіка, моди, лаунчери, монітори та комфортний робочий стіл.',
        'image': '/static/games/category-pc-gaming.svg',
    },
    'VR/AR': {
        'slug': 'vr-ar',
        'desc': 'Віртуальна та доповнена реальність: шоломи, імерсивні ігри й комфорт.',
        'image': '/static/games/category-vr-ar.svg',
    },
    'Ретро': {
        'slug': 'retro',
        'desc': 'Класика, ремастери, старі консолі та ігри, які досі тримаються.',
        'image': '/static/games/category-retro.svg',
    },
    'Моди': {
        'slug': 'mods',
        'desc': 'Модифікації, покращення графіки, фанатські патчі та безпечне встановлення.',
        'image': '/static/games/category-mods.svg',
    },
    'Саундтреки': {
        'slug': 'soundtracks',
        'desc': 'Музика з ігор, атмосфера, композитори та треки, які хочеться переслухати.',
        'image': '/static/games/category-soundtracks.svg',
    },
    'Локалізація': {
        'slug': 'localization',
        'desc': 'Українські переклади, озвучення, субтитри та зручність сприйняття сюжету.',
        'image': '/static/games/category-localization.svg',
    },
    'Освітні ігри': {
        'slug': 'educational',
        'desc': 'Ігри, які навчають через механіки, експерименти, історію та логіку.',
        'image': '/static/games/category-educational.svg',
    },
    'Сімейні ігри': {
        'slug': 'family',
        'desc': 'Проєкти для спільної гри вдома: прості правила, кооператив і добрий настрій.',
        'image': '/static/games/category-family.svg',
    },
}


ARTICLES = [
    {
        'id': 1,
        'title': 'Топ ігор літа: у що варто зіграти вже зараз',
        'slug': 'top-igor-lita',
        'date': '2026-06-25',
        'category': 'Огляди',
        'image': '/static/games/article-summer-picks.svg',
        'content': """Літній сезон ідеально підходить для коротких сюжетних пригод, кооперативних вечорів і великих рольових світів. Ми зібрали добірку ігор, які легко радити друзям: вони швидко захоплюють, мають зрозумілий темп і не вимагають десятків годин перед стартом.

У добірці є динамічні екшени, затишні інді-проєкти, кілька стратегій для уважних гравців і мультиплеєрні хіти для компанії. Головний критерій простий: гра має дарувати емоції вже в першу годину.

Якщо не знаєш, з чого почати, обери жанр під настрій: екшен для адреналіну, пригоди для історії, стратегію для планування або кооператив для вечора з друзями.""",
    },
    {
        'id': 2,
        'title': 'Як підняти FPS без покупки нового ПК',
        'slug': 'pidnyaty-fps',
        'date': '2026-06-23',
        'category': 'Залізо',
        'image': '/static/games/article-fps-boost.svg',
        'content': """Стабільний FPS часто важливіший за максимальну графіку. Почни з оновлення драйверів відеокарти, закрий зайві програми у фоні та перевір температуру процесора і GPU під навантаженням.

У налаштуваннях гри найсильніше впливають тіні, відбиття, дальність промальовування і згладжування. Зменш їх на один-два рівні, залишивши текстури настільки високими, наскільки дозволяє відеопам'ять.

Також варто ввімкнути повноекранний режим, налаштувати ліміт кадрів під частоту монітора і вимкнути оверлеї, які не використовуєш під час гри.""",
    },
    {
        'id': 3,
        'title': 'Гайд для новачків: як не загубитися у великій RPG',
        'slug': 'rpg-guide',
        'date': '2026-06-20',
        'category': 'Гайди',
        'image': '/static/games/article-rpg-guide.svg',
        'content': """Великі RPG можуть лякати кількістю квестів, систем і предметів. Найкраща стратегія на старті: обери один стиль гри, не намагайся прокачувати все одразу і регулярно чисть інвентар.

Не пропускай навчальні підказки, але й не бійся експериментувати. Часто найцікавіші ситуації виникають тоді, коли ти пробуєш нестандартний шлях, інший діалог або ризиковану комбінацію навичок.

Якщо карта переповнена маркерами, став собі маленькі цілі: одна сюжетна місія, один побічний квест і один апгрейд спорядження за сесію. Так гра не перетвориться на роботу.""",
    },
    {
        'id': 4,
        'title': 'Кіберспортивний матч: що дивитися, якщо ти новачок',
        'slug': 'esports-watch',
        'date': '2026-06-18',
        'category': 'Кіберспорт',
        'image': '/static/games/article-esports-watch.svg',
        'content': """Кіберспорт стає набагато цікавішим, коли розумієш не лише рахунок, а й темп матчу. Звертай увагу на економіку команди, контроль карти, ключові помилки та моменти, коли гравці змушують суперника діяти незручно.

Коментатори часто підказують, чому певний раунд важливий. Якщо гра здається хаотичною, стеж за одним гравцем або однією роллю: так легше побачити логіку командної взаємодії.

Після кількох матчів ти почнеш помічати патерни: агресивні старти, повільні розіграші, ризиковані піки і вирішальні таймінги.""",
    },
    {
        'id': 5,
        'title': 'Інді, які проходяться за вечір і лишають післясмак',
        'slug': 'indie-evening',
        'date': '2026-06-15',
        'category': 'Інді-ігри',
        'image': '/static/games/article-indie-evening.svg',
        'content': """Не кожна крута гра потребує сотні годин. Інді-проєкти часто беруть не масштабом, а чіткою ідеєю: незвичним керуванням, сильним візуальним стилем, короткою історією або музикою, що запам'ятовується.

Такі ігри добре заходять між великими релізами. Вони дають відпочити від нескінченних мап, бойових пропусків і щоденних завдань, залишаючи чисте відчуття завершеної пригоди.

Шукай проєкти тривалістю 2-5 годин, якщо хочеш отримати цілісний досвід без довгого занурення.""",
    },
    {
        'id': 6,
        'title': 'Кооперативні ігри для вечора з друзями',
        'slug': 'coop-games',
        'date': '2026-06-12',
        'category': 'Огляди',
        'image': '/static/games/article-coop-night.svg',
        'content': """Хороша кооперативна гра має швидко запускатися, не карати новачків надто жорстко і давати простір для сміху. Саме тому для дружнього вечора краще обирати проєкти з короткими місіями або зрозумілими партіями.

Перед стартом домовтеся про рівень складності та голосовий зв'язок. Іноді правильний настрій важливіший за перемогу, особливо якщо в команді є гравці з різним досвідом.

Найкраще працюють ігри, де кожен має роль: хтось веде команду, хтось підтримує, а хтось відповідає за хаос у найкращому сенсі.""",
    },
    {
        'id': 7,
        'title': 'Налаштування геймпада: дрібниці, які змінюють усе',
        'slug': 'gamepad-settings',
        'date': '2026-06-09',
        'category': 'Залізо',
        'image': '/static/games/article-gamepad-settings.svg',
        'content': """Мертві зони стіків, чутливість камери та вібрація впливають на комфорт більше, ніж здається. Якщо приціл плаває або камера рухається ривками, почни саме з цих параметрів.

Для шутерів краще зменшити мертву зону і підібрати окрему чутливість для прицілювання. Для перегонів корисно перевірити лінійність тригерів, щоб газ і гальмо реагували передбачувано.

Збережи кілька профілів під різні жанри. Це простий спосіб швидко перемикатися між екшеном, платформером і спортивними іграми.""",
    },
    {
        'id': 8,
        'title': 'Як вибрати гру під свій настрій',
        'slug': 'choose-game-mood',
        'date': '2026-06-05',
        'category': 'Гайди',
        'image': '/static/games/article-mood-picker.svg',
        'content': """Іноді проблема не в тому, що немає у що грати, а в тому, що бібліотека занадто велика. Запитай себе, чого хочеться зараз: перемагати, досліджувати, розслабитися, посміятися чи зануритися в історію.

Для короткої сесії обирай аркади, roguelike або матчеві ігри. Для вечора без поспіху підійдуть сюжетні пригоди, RPG або симулятори. Для компанії найкраще працює кооператив.

Створи власні списки: “на 20 хвилин”, “на вихідні”, “з друзями”, “коли хочеться історії”. Це дивно простий, але дуже корисний фільтр.""",
    },
    {
        'id': 9,
        'title': 'Minecraft: чому ця гра досі працює для всіх',
        'slug': 'minecraft-oglyad',
        'date': '2026-06-24',
        'category': 'Огляди',
        'image': '/static/games/minecraft-real.png',
        'content': """Minecraft тримається не лише на будівництві. Головна сила гри в тому, що вона не диктує один правильний спосіб грати: можна виживати, копати шахти, будувати місто, запускати сервер з друзями або ставити моди.

Для новачка найкращий старт простий: зроби перший будинок, знайди залізо, постав ліжко і не поспішай бігти в небезпечні печери без їжі та факелів. Так гра швидко стає зрозумілою.

Minecraft добре підходить і для коротких сесій, і для великих проєктів на місяці. Саме тому вона не старіє: кожен гравець сам вигадує собі мету.""",
    },
    {
        'id': 10,
        'title': 'Fortnite: як почати грати без стресу',
        'slug': 'fortnite-start',
        'date': '2026-06-22',
        'category': 'Гайди',
        'image': '/static/games/game-fortnite.png',
        'content': """Fortnite може виглядати хаотично, але старт стає легшим, якщо не гнатися одразу за перемогами. Спершу вивчи карту, зброю і темп фінальних зон. Режими без будівництва добре підходять для першого знайомства.

Падай у менш популярні місця, збирай базовий набір зброї та завжди тримай предмет для швидкого відступу. У Fortnite виживання часто важливіше за красивий бій.

Коли відчуєш карту, починай тренувати позиціювання: висота, укриття і правильний момент для атаки вирішують більше, ніж випадкові дуелі.""",
    },
    {
        'id': 11,
        'title': 'Grand Theft Auto V: що робити новачку в Los Santos',
        'slug': 'gta-v-los-santos',
        'date': '2026-06-21',
        'category': 'Екшен',
        'image': '/static/games/game-gta-v.jpg',
        'content': """Grand Theft Auto V досі відчувається живою завдяки місту, темпу місій і свободі між сюжетними завданнями. Новачку варто почати із сюжетної кампанії: вона знайомить з водінням, стрільбою і героями без зайвого тиску.

Не ігноруй побічні активності. Перегони, випадкові події, польоти і дослідження районів допомагають краще зрозуміти Los Santos.

Якщо переходиш в онлайн, не витрачай перші гроші на випадкові покупки. Спочатку розберися з місіями, транспортом і тим, які активності реально приносять користь.""",
    },
    {
        'id': 12,
        'title': 'Cyberpunk 2077: як отримати максимум від Night City',
        'slug': 'cyberpunk-2077-night-city',
        'date': '2026-06-19',
        'category': 'RPG',
        'image': '/static/games/game-cyberpunk-2077.jpg',
        'content': """Cyberpunk 2077 найкраще розкривається, коли ти не біжиш тільки по головному сюжету. Night City створене для повільного дослідження: контракти, побічні історії та діалоги часто дають сильніші емоції, ніж звичайна перестрілка.

На старті обери стиль: хакер, стрілець, скритність або ближній бій. Так прокачування стане зрозумілішим, а спорядження не перетвориться на хаос.

Гра особливо сильна атмосферою. Вмикай навушники, читай повідомлення у завданнях і давай місту трохи часу: воно віддячує деталями.""",
    },
    {
        'id': 13,
        'title': 'The Witcher 3: з чого почати велику пригоду',
        'slug': 'witcher-3-start',
        'date': '2026-06-17',
        'category': 'RPG',
        'image': '/static/games/game-witcher-3.jpg',
        'content': """The Witcher 3 легко лякає масштабом, але старт дуже дружній, якщо рухатися поступово. Не намагайся закривати всю карту одразу. Бери контракти свого рівня, читай бестіарій і готуй олії перед сильними монстрами.

Сила гри в історіях. Навіть маленьке село може мати квест із моральним вибором, тому не пропускай діалоги й записки.

Для комфортної гри тримай спорядження актуальним і не соромся знижувати складність, якщо хочеш насамперед пройти сюжет. Тут важливіше занурення, ніж доказ майстерності.""",
    },
    {
        'id': 14,
        'title': 'Elden Ring: перші години без болю',
        'slug': 'elden-ring-first-hours',
        'date': '2026-06-16',
        'category': 'Гайди',
        'image': '/static/games/game-elden-ring.jpg',
        'content': """Elden Ring не треба проходити лобом через першого сильного ворога. Якщо бос здається неможливим, це часто сигнал піти в інший бік, знайти нову зброю, прокачатися і повернутися пізніше.

На старті вкладаєшся у здоров'я, вивчай таймінги перекатів і не носи спорядження, яке робить персонажа занадто важким. Легка мобільність рятує частіше, ніж красивий комплект броні.

Головна порада: досліджуй. Печери, руїни й маленькі табори дають ресурси, попіл війни та відчуття прогресу навіть без перемоги над великим босом.""",
    },
    {
        'id': 15,
        'title': 'Counter-Strike 2: базові налаштування для стабільної гри',
        'slug': 'counter-strike-2-settings',
        'date': '2026-06-14',
        'category': 'Шутери',
        'image': '/static/games/game-cs2.jpg',
        'content': """Counter-Strike 2 сильно залежить від стабільності, звуку і зрозумілого прицілу. Перед матчами налаштуй роздільну здатність, чутливість миші, гучність кроків і простий контрастний crosshair.

Не змінюй сенсу щодня. Краще кілька днів пограти з одним значенням, щоб рука звикла. Для тренування вистачить короткої розминки: контроль спрею, кілька дуелей і перевірка гранат на улюблених картах.

У матчі думай не тільки про фраги. Інформація, економіка і правильний розмін часто виграють раунд навіть без видовищного хайлайту.""",
    },
    {
        'id': 16,
        'title': 'Valorant: як обрати агента під свій стиль',
        'slug': 'valorant-agent-guide',
        'date': '2026-06-13',
        'category': 'Шутери',
        'image': '/static/games/game-valorant.png',
        'content': """У Valorant агент важливий не менше, ніж стрільба. Якщо любиш відкривати раунд, дивись на дуелянтів. Якщо хочеш допомагати команді інформацією, підійдуть ініціатори. Для контролю простору бери контролерів або сентінелів.

Новачку краще мати двох-трьох агентів, яких він розуміє, ніж поверхнево пробувати всіх. Вивчи базові смоки, флешки або пастки на кількох картах.

Гра стає легшою, коли ти знаєш свою роль у раунді: хто першим контактує, хто прикриває, хто тримає спину і хто грає після встановлення spike.""",
    },
    {
        'id': 17,
        'title': 'Roblox: як знайти нормальні режими серед тисяч ігор',
        'slug': 'roblox-good-games',
        'date': '2026-06-11',
        'category': 'Мобільні ігри',
        'image': '/static/games/game-roblox.jpg',
        'content': """Roblox величезний, і саме тому в ньому легко загубитися. Шукай режими з активною спільнотою, зрозумілими правилами і нормальними оцінками. Не ведися тільки на яскраву іконку.

Для гри з друзями добре працюють кооперативні виживалки, tycoon-режими, паркур і прості рольові сервери. Якщо режим вимагає донату вже в перші хвилини, краще спробувати інший.

Roblox найкращий тоді, коли ти ставишся до нього як до великої бібліотеки експериментів: зайшов, спробував, залишив тільки те, що справді весело.""",
    },
    {
        'id': 18,
        'title': 'Stardew Valley: затишна гра, яка затягує надовго',
        'slug': 'stardew-valley-cozy',
        'date': '2026-06-10',
        'category': 'Симулятори',
        'image': '/static/games/game-stardew-valley.jpg',
        'content': """Stardew Valley здається маленькою фермою, але швидко перетворюється на гру про ритм, плани і спокій. Тут можна вирощувати рослини, ловити рибу, ходити в шахти, дружити з мешканцями і прикрашати власний простір.

На старті не намагайся встигнути все за один день. Обери одну-дві задачі: полити грядки, назбирати ресурсів або пройти кілька поверхів шахти.

Гра сильна тим, що не карає за повільний темп. Навіть якщо день минув неідеально, завтра завжди буде новий ранок і новий план.""",
    },
    {
        'id': 19,
        'title': 'Baldur’s Gate 3: як не злякатися правил D&D',
        'slug': 'baldurs-gate-3-dnd',
        'date': '2026-06-08',
        'category': 'RPG',
        'image': '/static/games/game-baldurs-gate-3.jpg',
        'content': """Baldur’s Gate 3 здається складною через кубики, класи і закляття, але гра добре навчає через ситуації. Не треба знати всі правила D&D наперед: достатньо розуміти, що позиція, висота і підготовка дуже важливі.

Говори з персонажами, експериментуй з діалогами і не бійся дивних рішень. Часто гра має реакцію навіть на те, що в інших RPG просто не спрацювало б.

У боях користуйся оточенням: штовхай ворогів, займай висоту, комбінуй поверхні й закляття. Це робить перемоги розумнішими, а не просто довшими.""",
    },
    {
        'id': 20,
        'title': 'Hollow Knight: чому варто дати грі ще одну спробу',
        'slug': 'hollow-knight-try-again',
        'date': '2026-06-07',
        'category': 'Інді-ігри',
        'image': '/static/games/game-hollow-knight.jpg',
        'content': """Hollow Knight може здатися суворою в першу годину, але її ритм відкривається поступово. Карта, нові здібності й короткі шляхи створюють відчуття справжнього дослідження.

Якщо застряг, повернися в знайомі райони, купи карту, відкрий лавки і спробуй інший маршрут. У цій грі прогрес часто не прямий, але майже завжди чесний.

Бої стають приємнішими, коли ти перестаєш поспішати. Спостерігай за атаками, бий один-два рази і залишай місце для відступу. Hollow Knight винагороджує терпіння.""",
    },
    {'id': 21, 'title': 'Red Dead Redemption 2: як не поспішати у великій пригоді', 'slug': 'red-dead-redemption-2-guide', 'date': '2026-06-26', 'category': 'Пригоди', 'image': '/static/games/game-rdr2.jpg', 'content': """Red Dead Redemption 2 розкривається у повільному темпі. Табір, випадкові зустрічі та маленькі історії роблять світ живим.

Не гонися лише за сюжетними маркерами: полювання, спорядження і побічні завдання додають пригоді правильний ритм."""},
    {'id': 22, 'title': 'Hogwarts Legacy: що варто зробити в перші години', 'slug': 'hogwarts-legacy-start', 'date': '2026-06-25', 'category': 'RPG', 'image': '/static/games/game-hogwarts-legacy.jpg', 'content': """Hogwarts Legacy швидко відкриває багато активностей. Спершу пройди кілька сюжетних уроків: вони дадуть базові закляття і зроблять дослідження замку цікавішим.

Не намагайся зібрати все одразу. Вибери стиль бою і залиш трохи часу на прогулянки Гоґвортсом."""},
    {'id': 23, 'title': 'Helldivers 2: як бути корисним команді', 'slug': 'helldivers-2-teamplay', 'date': '2026-06-23', 'category': 'Шутери', 'image': '/static/games/game-helldivers-2.jpg', 'content': """У Helldivers 2 командна координація важливіша за особистий рахунок. Позначай цілі, попереджай про стратагеми і не кидай удар туди, де стоять союзники.

Для перших місій вистачить простого набору: підтримка проти броні, щит або турель і засіб для відступу."""},
    {'id': 24, 'title': 'Sekiro: як навчитися читати бій', 'slug': 'sekiro-combat-guide', 'date': '2026-06-20', 'category': 'Гайди', 'image': '/static/games/game-sekiro.jpg', 'content': """Sekiro вчить не тікати від атак, а дивитися на суперника, відбивати удари й тиснути на його стійкість.

Тренуйся на звичайних ворогах, поки парирування не стане природним. Тоді боси почнуть читатися як знайомий ритм."""},
    {'id': 25, 'title': 'It Takes Two: ідеальна гра для проходження удвох', 'slug': 'it-takes-two-coop', 'date': '2026-06-18', 'category': 'Огляди', 'image': '/static/games/game-it-takes-two.jpg', 'content': """It Takes Two постійно дає двом гравцям різні здібності, тому обоє потрібні одне одному.

Гра добре працює навіть з різним досвідом: головне говорити, пробувати і не соромитися сміятися з невдалих стрибків."""},
    {'id': 26, 'title': 'Terraria: з чого почати свою першу базу', 'slug': 'terraria-first-base', 'date': '2026-06-16', 'category': 'Пісочниця', 'image': '/static/games/game-terraria.jpg', 'content': """Terraria починається з маленького будинку, але швидко перетворюється на пригоду з босами, біомами та сотнями предметів.

Побудуй кілька кімнат для NPC, досліджуй печери і не бійся перебудовувати базу, коли знайдеш щось цікавіше."""},
    {'id': 27, 'title': 'Resident Evil 4: як пережити перші сутички', 'slug': 'resident-evil-4-survival', 'date': '2026-06-12', 'category': 'Хорори', 'image': '/static/games/game-resident-evil-4.jpg', 'content': """Resident Evil 4 винагороджує контроль натовпу, а не бездумну стрільбу. Користуйся ножем у потрібний момент і завжди тримай шлях для відступу.

Не витрачай усі ресурси на одну зустріч: боєприпаси, лікування і покращення треба розподіляти з запасом."""},
    {'id': 28, 'title': 'Kingdom Come: Deliverance II: перші кроки в Богемії', 'slug': 'kingdom-come-deliverance-2-start', 'date': '2026-06-09', 'category': 'RPG', 'image': '/static/games/game-kingdom-come-2.jpg', 'content': """Kingdom Come: Deliverance II добре відчувається, коли не поспішаєш стати героєм за одну годину. Тренування, одяг і підготовка мають вагу.

Почни з простих завдань, вивчи бази бою і не соромся шукати мирний вихід із конфлікту."""},
]


for article in ARTICLES:
    if article['id'] == 19:
        article.update({
            'title': 'MECCHA CHAMELEON: як переховатися просто на виду',
            'slug': 'meccha-chameleon-hide-and-seek',
            'date': '2026-06-09',
            'category': 'Кооператив',
            'image': '/static/games/game-meccha-chameleon.jpg',
            'content': """MECCHA CHAMELEON - мережева гра в хованки, де потрібно фарбувати персонажа під навколишній простір. Тут важливі спостережливість, вдале місце та вміння не видати себе рухом.

У матчах варто спочатку оглянути сцену і знайти прості кольори, з якими легко злитися. Не поспішай змінювати позицію: спокійна маскування часто працює краще за ризикований ривок.

Гра підтримує публічні матчі, тож її легко взяти для короткої сесії з друзями або випадковою командою.""",
        })

GAME_METADATA = {
    9: {'game_slug': 'minecraft', 'game_name': 'Minecraft', 'genre': 'Пісочниця', 'platforms': ['PC', 'PS5', 'Xbox', 'Switch', 'Mobile'], 'rating': '9.2', 'mode': 'Кооператив', 'release': '2011-11-18', 'summary': 'Відкрита пісочниця про виживання, дослідження та будівництво.'},
    10: {'game_slug': 'fortnite', 'game_name': 'Fortnite', 'genre': 'Батл-рояль', 'platforms': ['PC', 'PS5', 'Xbox', 'Switch', 'Mobile'], 'rating': '8.5', 'mode': 'Онлайн', 'release': '2017-07-25', 'summary': 'Швидкий онлайн-шутер із сезонними подіями та великими картами.'},
    11: {'game_slug': 'gta-v', 'game_name': 'Grand Theft Auto V', 'genre': 'Екшен', 'platforms': ['PC', 'PS5', 'Xbox'], 'rating': '9.0', 'mode': 'Соло + онлайн', 'release': '2013-09-17', 'summary': 'Відкритий світ Los Santos, сюжетна кампанія та GTA Online.'},
    12: {'game_slug': 'cyberpunk-2077', 'game_name': 'Cyberpunk 2077', 'genre': 'RPG', 'platforms': ['PC', 'PS5', 'Xbox'], 'rating': '8.7', 'mode': 'Соло', 'release': '2020-12-10', 'summary': 'Сюжетна RPG у мегаполісі Night City з великою свободою білдів.'},
    13: {'game_slug': 'the-witcher-3', 'game_name': 'The Witcher 3', 'genre': 'RPG', 'platforms': ['PC', 'PS5', 'Xbox', 'Switch'], 'rating': '9.5', 'mode': 'Соло', 'release': '2015-05-19', 'summary': 'Велика фентезійна RPG із сильними квестами та моральними виборами.'},
    14: {'game_slug': 'elden-ring', 'game_name': 'Elden Ring', 'genre': 'Action RPG', 'platforms': ['PC', 'PS5', 'Xbox'], 'rating': '9.4', 'mode': 'Соло + онлайн', 'release': '2022-02-25', 'summary': 'Відкритий світ, складні боси та дослідження Межзем’я.'},
    15: {'game_slug': 'counter-strike-2', 'game_name': 'Counter-Strike 2', 'genre': 'Шутер', 'platforms': ['PC'], 'rating': '8.6', 'mode': 'Онлайн', 'release': '2023-09-27', 'summary': 'Тактичний командний шутер, де вирішують точність, звук і економіка.'},
    16: {'game_slug': 'valorant', 'game_name': 'Valorant', 'genre': 'Шутер', 'platforms': ['PC', 'PS5', 'Xbox'], 'rating': '8.4', 'mode': 'Онлайн', 'release': '2020-06-02', 'summary': 'Тактичний шутер із агентами, здібностями та командними ролями.'},
    17: {'game_slug': 'roblox', 'game_name': 'Roblox', 'genre': 'Соціальна гра', 'platforms': ['PC', 'PS5', 'Xbox', 'Mobile'], 'rating': '7.9', 'mode': 'Онлайн', 'release': '2006-09-01', 'summary': 'Платформа з тисячами користувацьких режимів і спільнот.'},
    18: {'game_slug': 'stardew-valley', 'game_name': 'Stardew Valley', 'genre': 'Симулятор', 'platforms': ['PC', 'PS5', 'Xbox', 'Switch', 'Mobile'], 'rating': '9.1', 'mode': 'Кооператив', 'release': '2016-02-26', 'summary': 'Затишний фермерський симулятор про власний ритм і маленьке містечко.'},
    19: {'game_slug': 'meccha-chameleon', 'game_name': 'MECCHA CHAMELEON', 'genre': 'Кооператив', 'platforms': ['PC'], 'rating': '8.4', 'mode': 'Онлайн', 'release': '2026-06-09', 'summary': 'Мережева гра в хованки: фарбуй персонажа під сцену, маскуйся та обманюй шукачів.'},
    20: {'game_slug': 'hollow-knight', 'game_name': 'Hollow Knight', 'genre': 'Інді', 'platforms': ['PC', 'PS5', 'Xbox', 'Switch'], 'rating': '9.0', 'mode': 'Соло', 'release': '2017-02-24', 'summary': 'Атмосферна метроїдванія з дослідженням, босами та точним керуванням.'},
    21: {'game_slug': 'red-dead-redemption-2', 'game_name': 'Red Dead Redemption 2', 'genre': 'Пригоди', 'platforms': ['PC', 'PS5', 'Xbox'], 'rating': '9.5', 'mode': 'Соло + онлайн', 'release': '2018-10-26', 'summary': 'Кінематографічна пригода у великому відкритому світі Дикого Заходу.'},
    22: {'game_slug': 'hogwarts-legacy', 'game_name': 'Hogwarts Legacy', 'genre': 'Action RPG', 'platforms': ['PC', 'PS5', 'Xbox', 'Switch'], 'rating': '8.2', 'mode': 'Соло', 'release': '2023-02-10', 'summary': 'Пригодницька RPG про навчання магії та дослідження Гоґвортсу.'},
    23: {'game_slug': 'helldivers-2', 'game_name': 'Helldivers 2', 'genre': 'Шутер', 'platforms': ['PC', 'PS5'], 'rating': '8.8', 'mode': 'Кооператив', 'release': '2024-02-08', 'summary': 'Кооперативний шутер про стратагеми, хаос і командну дисципліну.'},
    24: {'game_slug': 'sekiro', 'game_name': 'Sekiro: Shadows Die Twice', 'genre': 'Action RPG', 'platforms': ['PC', 'PS5', 'Xbox'], 'rating': '9.1', 'mode': 'Соло', 'release': '2019-03-22', 'summary': 'Вимогливий екшен про точний ритм бою та парирування.'},
    25: {'game_slug': 'it-takes-two', 'game_name': 'It Takes Two', 'genre': 'Кооператив', 'platforms': ['PC', 'PS5', 'Xbox', 'Switch'], 'rating': '9.0', 'mode': 'Кооператив', 'release': '2021-03-26', 'summary': 'Яскрава кооперативна пригода, створена тільки для двох гравців.'},
    26: {'game_slug': 'terraria', 'game_name': 'Terraria', 'genre': 'Пісочниця', 'platforms': ['PC', 'PS5', 'Xbox', 'Switch', 'Mobile'], 'rating': '9.2', 'mode': 'Кооператив', 'release': '2011-05-16', 'summary': 'Пісочниця з будівництвом, босами й нескінченним дослідженням.'},
    27: {'game_slug': 'resident-evil-4', 'game_name': 'Resident Evil 4', 'genre': 'Хорор', 'platforms': ['PC', 'PS5', 'Xbox'], 'rating': '9.1', 'mode': 'Соло', 'release': '2023-03-24', 'summary': 'Напружений survival horror з вивіреним темпом і ресурсним менеджментом.'},
    28: {'game_slug': 'kingdom-come-deliverance-2', 'game_name': 'Kingdom Come: Deliverance II', 'genre': 'RPG', 'platforms': ['PC', 'PS5', 'Xbox'], 'rating': '8.9', 'mode': 'Соло', 'release': '2025-02-04', 'summary': 'Історична RPG про середньовічну Богемію, вибір і правдоподібний світ.'},
}

# Additional game library. Steam app ids are used only to keep local cover filenames predictable.
EXTRA_GAMES = [
    ('God of War', 'god-of-war', 1593500, 'Action RPG', '9.3', ['PC', 'PS5'], 'Соло'),
    ('Marvel’s Spider-Man Remastered', 'spider-man-remastered', 1817070, 'Екшен', '8.8', ['PC', 'PS5'], 'Соло'),
    ('Ghost of Tsushima', 'ghost-of-tsushima', 2215430, 'Пригоди', '9.1', ['PC', 'PS5'], 'Соло'),
    ('Horizon Forbidden West', 'horizon-forbidden-west', 2420110, 'Action RPG', '8.7', ['PC', 'PS5'], 'Соло'),
    ('Death Stranding Director’s Cut', 'death-stranding', 1850570, 'Пригоди', '8.5', ['PC', 'PS5'], 'Соло'),
    ('Monster Hunter Wilds', 'monster-hunter-wilds', 2246340, 'Action RPG', '8.2', ['PC', 'PS5', 'Xbox'], 'Кооператив'),
    ('Monster Hunter: World', 'monster-hunter-world', 582010, 'Action RPG', '9.0', ['PC', 'PS5', 'Xbox'], 'Кооператив'),
    ('Lies of P', 'lies-of-p', 1627720, 'Action RPG', '8.6', ['PC', 'PS5', 'Xbox'], 'Соло'),
    ('Black Myth: Wukong', 'black-myth-wukong', 2358720, 'Action RPG', '8.7', ['PC', 'PS5'], 'Соло'),
    ('Clair Obscur: Expedition 33', 'clair-obscur-expedition-33', 1903340, 'RPG', '9.2', ['PC', 'PS5', 'Xbox'], 'Соло'),
    ('No Man’s Sky', 'no-mans-sky', 275850, 'Пригоди', '8.8', ['PC', 'PS5', 'Xbox', 'Switch'], 'Кооператив'),
    ('Subnautica', 'subnautica', 264710, 'Виживання', '9.0', ['PC', 'PS5', 'Xbox', 'Switch'], 'Соло'),
    ('The Forest', 'the-forest', 242760, 'Виживання', '8.4', ['PC', 'PS5', 'Xbox'], 'Кооператив'),
    ('Sons Of The Forest', 'sons-of-the-forest', 1326470, 'Виживання', '8.0', ['PC'], 'Кооператив'),
    ('Palworld', 'palworld', 1623730, 'Виживання', '8.2', ['PC', 'Xbox'], 'Кооператив'),
    ('Enshrouded', 'enshrouded', 1203620, 'Action RPG', '8.3', ['PC'], 'Кооператив'),
    ('Valheim', 'valheim', 892970, 'Виживання', '8.9', ['PC', 'Xbox'], 'Кооператив'),
    ('V Rising', 'v-rising', 1604030, 'Action RPG', '8.5', ['PC', 'PS5'], 'Кооператив'),
    ('Satisfactory', 'satisfactory', 526870, 'Симулятор', '9.0', ['PC'], 'Кооператив'),
    ('Factorio', 'factorio', 427520, 'Стратегії', '9.3', ['PC', 'Switch'], 'Кооператив'),
    ('RimWorld', 'rimworld', 294100, 'Симулятор', '9.2', ['PC', 'PS5', 'Xbox'], 'Соло'),
    ('Slay the Spire', 'slay-the-spire', 646570, 'Roguelike', '9.1', ['PC', 'PS5', 'Xbox', 'Switch', 'Mobile'], 'Соло'),
    ('Balatro', 'balatro', 2379780, 'Roguelike', '9.0', ['PC', 'PS5', 'Xbox', 'Switch', 'Mobile'], 'Соло'),
    ('Dead Cells', 'dead-cells', 588650, 'Roguelike', '9.0', ['PC', 'PS5', 'Xbox', 'Switch', 'Mobile'], 'Соло'),
    ('Hades', 'hades', 1145360, 'Roguelike', '9.3', ['PC', 'PS5', 'Xbox', 'Switch'], 'Соло'),
    ('Celeste', 'celeste', 504230, 'Інді', '9.1', ['PC', 'PS5', 'Xbox', 'Switch'], 'Соло'),
    ('Cuphead', 'cuphead', 268910, 'Інді', '8.8', ['PC', 'PS5', 'Xbox', 'Switch'], 'Кооператив'),
    ('Ori and the Blind Forest', 'ori-and-the-blind-forest', 387290, 'Інді', '8.9', ['PC', 'Xbox', 'Switch'], 'Соло'),
    ('Ori and the Will of the Wisps', 'ori-and-the-will-of-the-wisps', 1057090, 'Інді', '9.1', ['PC', 'Xbox', 'Switch'], 'Соло'),
    ('Disco Elysium', 'disco-elysium', 632470, 'RPG', '9.2', ['PC', 'PS5', 'Xbox', 'Switch'], 'Соло'),
    ('Mass Effect Legendary Edition', 'mass-effect-legendary-edition', 1328670, 'RPG', '9.0', ['PC', 'PS5', 'Xbox'], 'Соло'),
    ('Dragon Age: The Veilguard', 'dragon-age-the-veilguard', 1845910, 'RPG', '8.1', ['PC', 'PS5', 'Xbox'], 'Соло'),
    ('Persona 5 Royal', 'persona-5-royal', 1687950, 'RPG', '9.1', ['PC', 'PS5', 'Xbox', 'Switch'], 'Соло'),
    ('Like a Dragon', 'like-a-dragon', 1235140, 'RPG', '8.7', ['PC', 'PS5', 'Xbox'], 'Соло'),
    ('Like a Dragon: Infinite Wealth', 'like-a-dragon-infinite-wealth', 2072450, 'RPG', '8.9', ['PC', 'PS5', 'Xbox'], 'Соло'),
    ('Metaphor: ReFantazio', 'metaphor-refantazio', 2679460, 'RPG', '9.0', ['PC', 'PS5', 'Xbox'], 'Соло'),
    ('NieR:Automata', 'nier-automata', 524220, 'Action RPG', '9.0', ['PC', 'PS5', 'Xbox', 'Switch'], 'Соло'),
    ('Final Fantasy XVI', 'final-fantasy-xvi', 2515020, 'Action RPG', '8.6', ['PC', 'PS5'], 'Соло'),
    ('DAVE THE DIVER', 'dave-the-diver', 1868140, 'Інді', '8.8', ['PC', 'PS5', 'Switch'], 'Соло'),
    ('DREDGE', 'dredge', 1562430, 'Інді', '8.5', ['PC', 'PS5', 'Xbox', 'Switch'], 'Соло'),
    ('Outer Wilds', 'outer-wilds', 753640, 'Пригоди', '9.2', ['PC', 'PS5', 'Xbox', 'Switch'], 'Соло'),
    ('Firewatch', 'firewatch', 383870, 'Пригоди', '8.4', ['PC', 'PS5', 'Xbox', 'Switch'], 'Соло'),
    ('A Short Hike', 'a-short-hike', 1055540, 'Інді', '8.7', ['PC', 'PS5', 'Xbox', 'Switch'], 'Соло'),
    ('Stray', 'stray', 1332010, 'Пригоди', '8.4', ['PC', 'PS5', 'Xbox', 'Switch'], 'Соло'),
    ('Control', 'control', 870780, 'Екшен', '8.6', ['PC', 'PS5', 'Xbox', 'Switch'], 'Соло'),
    ('DOOM Eternal', 'doom-eternal', 782330, 'Шутер', '8.9', ['PC', 'PS5', 'Xbox', 'Switch'], 'Соло'),
    ('Wolfenstein II: The New Colossus', 'wolfenstein-2', 612880, 'Шутер', '8.2', ['PC', 'PS5', 'Xbox', 'Switch'], 'Соло'),
    ('Battlefield 1', 'battlefield-1', 1238840, 'Шутер', '8.5', ['PC', 'PS5', 'Xbox'], 'Онлайн'),
    ('Deep Rock Galactic', 'deep-rock-galactic', 548430, 'Шутер', '9.1', ['PC', 'PS5', 'Xbox'], 'Кооператив'),
    ('Risk of Rain 2', 'risk-of-rain-2', 632360, 'Roguelike', '8.8', ['PC', 'PS5', 'Xbox', 'Switch'], 'Кооператив'),
]

for extra_index, (name, slug, steam_id, genre, rating, platforms, mode) in enumerate(EXTRA_GAMES, start=29):
    ARTICLES.append({
        'id': extra_index,
        'title': f'{name}: коротко про те, чому в неї варто зіграти',
        'slug': f'{slug}-overview',
        'date': f'2026-05-{((extra_index - 28) % 28) + 1:02d}',
        'category': 'Огляди',
        'image': f'/static/games/extra-{steam_id}.jpg',
        'game_slug': slug,
        'game_name': name,
        'genre': genre,
        'platforms': platforms,
        'rating': rating,
        'mode': mode,
        'release': 'Дивись сторінку гри',
        'summary': f'{name} — добірка для тих, хто шукає якісну гру у жанрі «{genre}».',
        'content': f'''{name} має власний темп, характер і сильні сторони. У GameHub зібрані основні причини, через які цю гру варто спробувати.

Почни без поспіху: обери комфортний рівень складності, вивчи базові механіки й дай грі кілька сесій, щоб вона розкрилася.''',
        'steam_id': steam_id,
    })

MORE_GAMES = [
    ('Portal', 'portal', 400, 'Головоломка'), ('Portal 2', 'portal-2', 620, 'Головоломка'),
    ('Half-Life 2', 'half-life-2', 220, 'Шутер'), ('Left 4 Dead 2', 'left-4-dead-2', 550, 'Шутер'),
    ('Team Fortress 2', 'team-fortress-2', 440, 'Шутер'), ('Garry’s Mod', 'garrys-mod', 4000, 'Пісочниця'),
    ('PAYDAY 2', 'payday-2', 218620, 'Шутер'), ('Warframe', 'warframe', 230410, 'Action RPG'),
    ('Destiny 2', 'destiny-2', 1085660, 'Шутер'), ('Apex Legends', 'apex-legends', 1172470, 'Шутер'),
    ('Tom Clancy’s Rainbow Six Siege', 'rainbow-six-siege', 359550, 'Шутер'), ('Overwatch 2', 'overwatch-2', 2357570, 'Шутер'),
    ('PUBG: BATTLEGROUNDS', 'pubg', 578080, 'Батл-рояль'), ('THE FINALS', 'the-finals', 2073850, 'Шутер'),
    ('Squad', 'squad', 393380, 'Шутер'), ('Insurgency: Sandstorm', 'insurgency-sandstorm', 581320, 'Шутер'),
    ('Ready or Not', 'ready-or-not', 1144200, 'Шутер'), ('Hunt: Showdown 1896', 'hunt-showdown', 594650, 'Шутер'),
    ('Borderlands 3', 'borderlands-3', 397540, 'Шутер'), ('Borderlands 2', 'borderlands-2', 49520, 'Шутер'),
    ('Tiny Tina’s Wonderlands', 'tiny-tinas-wonderlands', 1286680, 'Шутер'), ('Far Cry 5', 'far-cry-5', 552520, 'Шутер'),
    ('Far Cry 6', 'far-cry-6', 2369390, 'Шутер'), ('Assassin’s Creed Odyssey', 'assassins-creed-odyssey', 812140, 'Action RPG'),
    ('Assassin’s Creed Origins', 'assassins-creed-origins', 582160, 'Action RPG'), ('Assassin’s Creed Valhalla', 'assassins-creed-valhalla', 2208920, 'Action RPG'),
    ('Assassin’s Creed Mirage', 'assassins-creed-mirage', 3035570, 'Пригоди'), ('Tom Clancy’s The Division 2', 'the-division-2', 2221490, 'Шутер'),
    ('Watch Dogs 2', 'watch-dogs-2', 447040, 'Екшен'), ('Watch Dogs: Legion', 'watch-dogs-legion', 2239550, 'Екшен'),
    ('Just Cause 3', 'just-cause-3', 225540, 'Екшен'), ('Mad Max', 'mad-max', 234140, 'Пригоди'),
    ('Batman: Arkham Knight', 'batman-arkham-knight', 208650, 'Екшен'), ('Middle-earth: Shadow of War', 'shadow-of-war', 356190, 'Action RPG'),
    ('Dying Light', 'dying-light', 239140, 'Виживання'), ('Dying Light 2 Stay Human', 'dying-light-2', 534380, 'Виживання'),
    ('Days Gone', 'days-gone', 1259420, 'Виживання'), ('State of Decay 2', 'state-of-decay-2', 495420, 'Виживання'),
    ('Project Zomboid', 'project-zomboid', 108600, 'Виживання'), ('7 Days to Die', '7-days-to-die', 251570, 'Виживання'),
    ('Rust', 'rust', 252490, 'Виживання'), ('ARK: Survival Evolved', 'ark-survival-evolved', 346110, 'Виживання'),
    ('Conan Exiles', 'conan-exiles', 440900, 'Виживання'), ('Grounded', 'grounded', 962130, 'Виживання'),
    ('Raft', 'raft', 648800, 'Виживання'), ('Don’t Starve Together', 'dont-starve-together', 322330, 'Виживання'),
    ('Fallout 4', 'fallout-4', 377160, 'RPG'), ('Fallout: New Vegas', 'fallout-new-vegas', 22380, 'RPG'),
    ('The Elder Scrolls V: Skyrim Special Edition', 'skyrim-special-edition', 489830, 'RPG'), ('Starfield', 'starfield', 1716740, 'RPG'),
    ('The Outer Worlds', 'the-outer-worlds', 578650, 'RPG'), ('BioShock Infinite', 'bioshock-infinite', 8870, 'Шутер'),
    ('Prey', 'prey', 480490, 'Шутер'), ('Dishonored 2', 'dishonored-2', 403640, 'Пригоди'),
    ('Deus Ex: Mankind Divided', 'deus-ex-mankind-divided', 337000, 'Action RPG'), ('Bloodstained: Ritual of the Night', 'bloodstained', 692850, 'Інді'),
    ('Yakuza 0', 'yakuza-0', 638970, 'Action RPG'), ('DRAGON QUEST XI S', 'dragon-quest-xi-s', 1295510, 'RPG'),
    ('OCTOPATH TRAVELER II', 'octopath-traveler-2', 1971650, 'RPG'), ('Sea of Stars', 'sea-of-stars', 1244090, 'RPG'),
    ('Chained Echoes', 'chained-echoes', 1229240, 'RPG'), ('Vampire Survivors', 'vampire-survivors', 1794680, 'Roguelike'),
    ('Brotato', 'brotato', 1942280, 'Roguelike'), ('The Binding of Isaac: Rebirth', 'binding-of-isaac-rebirth', 250900, 'Roguelike'),
    ('Enter the Gungeon', 'enter-the-gungeon', 311690, 'Roguelike'), ('Risk of Rain Returns', 'risk-of-rain-returns', 1337520, 'Roguelike'),
    ('Cult of the Lamb', 'cult-of-the-lamb', 1313140, 'Інді'), ('TUNIC', 'tunic', 553420, 'Інді'),
    ('Hyper Light Drifter', 'hyper-light-drifter', 257850, 'Інді'), ('Katana ZERO', 'katana-zero', 460950, 'Інді'),
    ('Hotline Miami', 'hotline-miami', 219150, 'Інді'), ('Papers, Please', 'papers-please', 239030, 'Інді'),
    ('Return of the Obra Dinn', 'return-of-the-obra-dinn', 653530, 'Інді'), ('Kena: Bridge of Spirits', 'kena-bridge-of-spirits', 1954200, 'Пригоди'),
    ('Sifu', 'sifu', 2138710, 'Екшен'),
]

for more_index, (name, slug, steam_id, genre) in enumerate(MORE_GAMES, start=79):
    ARTICLES.append({
        'id': more_index,
        'title': f'{name}: гайд для першого знайомства',
        'slug': f'{slug}-first-look',
        'date': f'2026-04-{((more_index - 78) % 28) + 1:02d}',
        'category': 'Огляди',
        'image': f'/static/games/more-{steam_id}.jpg',
        'game_slug': slug,
        'game_name': name,
        'genre': genre,
        'platforms': ['PC', 'PS5', 'Xbox'],
        'rating': f'{8.0 + ((more_index * 3) % 16) / 10:.1f}',
        'mode': 'Соло + онлайн' if genre in ['Шутер', 'Виживання'] else 'Соло',
        'release': 'Дивись сторінку гри',
        'summary': f'{name} — помітна гра жанру «{genre}» у бібліотеці GameHub.',
        'content': f'''{name} варта уваги завдяки своєму стилю, механікам і темпу проходження. У цьому матеріалі зібрано короткий орієнтир для першого запуску.

Почни з базових механік, не поспішай з максимальним рівнем складності й обери темп, який дає отримати від гри задоволення.''',
        'steam_id': steam_id,
    })

STEAM_CATALOG_PATH = os.path.join(os.path.dirname(__file__), 'steam_games.json')
steam_catalog_payload = load_json_file(STEAM_CATALOG_PATH)
if steam_catalog_payload is not None:
    STEAM_RELEASES = steam_catalog_payload

    STEAM_SUMMARY_TEMPLATES = [
        '{name} — свіжа позиція в каталозі релізів. Додай гру до списку, щоб повернутися до неї пізніше.',
        'Новий реліз {name}. На сторінці гри зібрані дата виходу, платформа та коротка довідка.',
        '{name} щойно з’явилася у бібліотеці GameHub. Перевір сторінку гри перед наступною ігровою сесією.',
        'Свіжа гра {name} для тих, хто стежить за новими релізами Steam.',
        '{name} додана до добірки новинок. Збережи її, щоб не загубити серед майбутніх покупок.',
        'Новий запис у каталозі: {name}. Дата релізу та основна інформація вже на сторінці гри.',
        '{name} — один із нещодавніх релізів, які потрапили до GameHub цього тижня.',
        'Переглянь {name}: це новинка Steam, яку можна швидко додати до власного списку ігор.',
    ]

    for steam_index, steam_game in enumerate(STEAM_RELEASES, start=154):
        steam_id = steam_game['steam_id']
        release_date = steam_game['release']
        summary = STEAM_SUMMARY_TEMPLATES[(steam_index - 154) % len(STEAM_SUMMARY_TEMPLATES)].format(name=steam_game['game_name'])
        steam_genre = steam_game.get('genre', 'Новий реліз')
        if isinstance(steam_genre, str) and '???' in steam_genre:
            steam_genre = 'Новий реліз'

        ARTICLES.append({
            'id': steam_index,
            'title': f"{steam_game['game_name']}: новий реліз у каталозі Steam",
            'slug': f'steam-{steam_id}-release',
            'date': release_date,
            'category': 'Релізи',
            'image': f'/static/games/steam-cover-{steam_id}.jpg',
            'game_slug': f'steam-{steam_id}',
            'game_name': steam_game['game_name'],
            'genre': steam_genre,
            'platforms': steam_game.get('platforms', ['PC']),
            'rating': 'Новинка',
            'mode': 'Дивись у Steam',
            'release': release_date,
            'summary': summary,
            'content': f"""{summary}

Дата виходу: {release_date}. Відкрий сторінку гри, щоб зберегти її в обране або повернутися до каталогу пізніше.""",
            'steam_id': steam_id,
        })

CURATED_GAMES = [
    # Modern AAA and major releases
    ('The Last of Us Part I', 'the-last-of-us-part-1', 1888930, 'AAA', '2023-03-28'), ('The Last of Us Part II Remastered', 'the-last-of-us-part-2', 2531310, 'AAA', '2025-04-03'),
    ('Marvel’s Spider-Man 2', 'spider-man-2', 2651280, 'AAA', '2025-01-30'), ('God of War Ragnarök', 'god-of-war-ragnarok', 2322010, 'AAA', '2024-09-19'),
    ('Horizon Zero Dawn Remastered', 'horizon-zero-dawn-remastered', 2561580, 'AAA', '2024-10-31'), ('Ratchet & Clank: Rift Apart', 'ratchet-and-clank-rift-apart', 1895880, 'AAA', '2023-07-26'),
    ('Returnal', 'returnal', 1649240, 'AAA', '2023-02-15'), ('Final Fantasy VII Rebirth', 'final-fantasy-vii-rebirth', 2909400, 'AAA', '2025-01-23'),
    ('Dragon’s Dogma 2', 'dragons-dogma-2', 2054970, 'AAA', '2024-03-22'), ('Avowed', 'avowed', 2457220, 'AAA', '2025-02-18'),
    ('Indiana Jones and the Great Circle', 'indiana-jones-great-circle', 2677660, 'AAA', '2024-12-09'), ('S.T.A.L.K.E.R. 2: Heart of Chornobyl', 'stalker-2', 1643320, 'AAA', '2024-11-20'),
    ('Sid Meier’s Civilization VII', 'civilization-vii', 1295660, 'AAA', '2025-02-11'), ('Frostpunk 2', 'frostpunk-2', 1601580, 'AAA', '2024-09-20'),
    ('Warhammer 40,000: Space Marine 2', 'space-marine-2', 2183900, 'AAA', '2024-09-09'), ('Silent Hill 2', 'silent-hill-2', 2124490, 'AAA', '2024-10-08'),
    ('DOOM: The Dark Ages', 'doom-the-dark-ages', 3017860, 'AAA', '2025-05-15'), ('Mafia: The Old Country', 'mafia-the-old-country', 3440140, 'AAA', '2025-08-08'),
    # Indie games
    ('Animal Well', 'animal-well', 813230, 'Інді', '2024-05-09'), ('Nine Sols', 'nine-sols', 1809540, 'Інді', '2024-05-29'),
    ('Crow Country', 'crow-country', 1996010, 'Інді', '2024-05-09'), ('COCOON', 'cocoon', 1497440, 'Інді', '2023-09-29'),
    ('Viewfinder', 'viewfinder', 1382070, 'Інді', '2023-07-18'), ('The Plucky Squire', 'the-plucky-squire', 1627570, 'Інді', '2024-09-17'),
    ('Neva', 'neva', 2420660, 'Інді', '2024-10-15'), ('GRIS', 'gris', 683320, 'Інді', '2018-12-13'),
    ('INSIDE', 'inside', 304430, 'Інді', '2016-07-07'), ('LIMBO', 'limbo', 48000, 'Інді', '2011-08-02'),
    ('Little Nightmares', 'little-nightmares', 424840, 'Інді', '2017-04-28'), ('Little Nightmares II', 'little-nightmares-2', 860510, 'Інді', '2021-02-11'),
    ('The Talos Principle 2', 'talos-principle-2', 835960, 'Інді', '2023-11-02'), ('Braid Anniversary Edition', 'braid-anniversary', 499180, 'Інді', '2024-05-14'),
    # Battle royale and online action
    ('NARAKA: BLADEPOINT', 'naraka-bladepoint', 1203220, 'Батл-рояль', '2021-08-11'), ('Farlight 84', 'farlight-84', 1928420, 'Батл-рояль', '2023-04-24'),
    ('Realm Royale Reforged', 'realm-royale-reforged', 813820, 'Батл-рояль', '2018-06-05'), ('CRSED: Cuisine Royale', 'crsed', 1020790, 'Батл-рояль', '2018-12-12'),
    ('Totally Accurate Battlegrounds', 'totally-accurate-battlegrounds', 823130, 'Батл-рояль', '2018-06-05'), ('Vampire: The Masquerade - Bloodhunt', 'bloodhunt', 760160, 'Батл-рояль', '2022-04-27'),
    ('H1Z1', 'h1z1', 433850, 'Батл-рояль', '2018-02-28'), ('Super Animal Royale', 'super-animal-royale', 843380, 'Батл-рояль', '2021-08-26'),
    # Survival
    ('Green Hell', 'green-hell', 815370, 'Виживання', '2019-09-05'), ('ICARUS', 'icarus', 1149460, 'Виживання', '2021-12-03'),
    ('Forever Skies', 'forever-skies', 1641960, 'Виживання', '2025-04-14'), ('Abiotic Factor', 'abiotic-factor', 427410, 'Виживання', '2025-07-22'),
    ('Pacific Drive', 'pacific-drive', 1458140, 'Виживання', '2024-02-22'), ('The Long Dark', 'the-long-dark', 305620, 'Виживання', '2017-08-01'),
    ('This War of Mine', 'this-war-of-mine', 282070, 'Виживання', '2014-11-14'), ('SCUM', 'scum', 513710, 'Виживання', '2018-08-29'),
    ('DayZ', 'dayz', 221100, 'Виживання', '2018-12-13'), ('Medieval Dynasty', 'medieval-dynasty', 1129580, 'Виживання', '2021-09-23'),
    ('Once Human', 'once-human', 2139460, 'Виживання', '2024-07-09'), ('Soulmask', 'soulmask', 2646460, 'Виживання', '2024-05-31'),
    # Puzzles
    ('Human: Fall Flat', 'human-fall-flat', 477160, 'Головоломка', '2016-07-22'), ('The Witness', 'the-witness', 210970, 'Головоломка', '2016-01-26'),
    ('Baba Is You', 'baba-is-you', 736260, 'Головоломка', '2019-03-13'), ('Escape Simulator', 'escape-simulator', 1435790, 'Головоломка', '2021-10-19'),
    ('Unpacking', 'unpacking', 1135690, 'Головоломка', '2021-11-01'), ('Patrick’s Parabox', 'patrick-parabox', 1260520, 'Головоломка', '2022-03-29'),
    ('The Case of the Golden Idol', 'case-of-the-golden-idol', 1677770, 'Головоломка', '2022-10-13'), ('Lorelei and the Laser Eyes', 'lorelei-and-the-laser-eyes', 2008920, 'Головоломка', '2024-05-16'),
    ('Chants of Sennaar', 'chants-of-sennaar', 1931770, 'Головоломка', '2023-09-05'), ('The Talos Principle', 'talos-principle', 257510, 'Головоломка', '2014-12-11'),
    # Action
    ('Devil May Cry 5', 'devil-may-cry-5', 601150, 'Екшен', '2019-03-08'), ('Bayonetta', 'bayonetta', 460790, 'Екшен', '2017-04-11'),
    ('METAL GEAR RISING: REVENGEANCE', 'metal-gear-rising', 235460, 'Екшен', '2014-01-09'), ('Armored Core VI: Fires of Rubicon', 'armored-core-vi', 1888160, 'Екшен', '2023-08-25'),
    ('Wo Long: Fallen Dynasty', 'wo-long-fallen-dynasty', 1448440, 'Екшен', '2023-03-03'), ('Nioh 2', 'nioh-2', 1325200, 'Екшен', '2021-02-05'),
    ('Ghostrunner', 'ghostrunner', 1139900, 'Екшен', '2020-10-27'), ('Ghostrunner 2', 'ghostrunner-2', 2144740, 'Екшен', '2023-10-26'),
    ('Warhammer: Vermintide 2', 'vermintide-2', 552500, 'Екшен', '2018-03-08'), ('Remnant II', 'remnant-2', 1282100, 'Екшен', '2023-07-25'),
]

CURATED_SUMMARIES = {
    'AAA': '{name} — велика сучасна гра з високим рівнем продакшену, сюжетом і масштабним світом.',
    'Інді': '{name} — авторська гра з власним стилем, атмосферою та незвичними механіками.',
    'Батл-рояль': '{name} — онлайн-батл-рояль із динамічними матчами та боротьбою до останнього гравця.',
    'Виживання': '{name} — гра про ресурси, небезпеку світу, базу та поступовий прогрес.',
    'Головоломка': '{name} — гра, де уважність, логіка й експерименти важливіші за швидкість.',
    'Екшен': '{name} — динамічна гра з точним керуванням, боями та яскравими моментами.',
}

for curated_index, (name, slug, steam_id, genre, release_date) in enumerate(CURATED_GAMES, start=354):
    summary = CURATED_SUMMARIES[genre].format(name=name)
    ARTICLES.append({
        'id': curated_index, 'title': f'{name}: що варто знати перед стартом', 'slug': f'{slug}-guide',
        'date': release_date, 'category': 'Огляди', 'image': f'/static/games/curated-{steam_id}.jpg',
        'game_slug': slug, 'game_name': name, 'genre': genre, 'platforms': ['PC', 'PS5', 'Xbox'],
        'rating': '8.7', 'mode': 'Соло + онлайн', 'release': release_date, 'summary': summary,
        'content': f"""{summary}

У GameHub зібрано базовий орієнтир: для якого настрою підходить гра, що варто спробувати в першу чергу та де шукати пов’язані матеріали.""", 'steam_id': steam_id,
    })

STEAM_CHARTS_PATH = os.path.join(os.path.dirname(__file__), 'steam_charts_games.json')
STEAM_CHARTS_GAMES = []
steam_charts_payload = load_json_file(STEAM_CHARTS_PATH)
if steam_charts_payload is not None:
    STEAM_CHARTS_GAMES = steam_charts_payload

    existing_steam_ids = {article.get('steam_id') for article in ARTICLES if article.get('steam_id')}
    existing_game_names = {
        article.get('game_name', '').casefold()
        for article in ARTICLES
        if article.get('game_name')
    }
    existing_game_names.update(
        game.get('game_name', '').casefold()
        for game in GAME_METADATA.values()
        if game.get('game_name')
    )

    for chart_game in STEAM_CHARTS_GAMES:
        steam_id = chart_game['steam_id']
        game_name = chart_game['game_name']
        if steam_id in existing_steam_ids or game_name.casefold() in existing_game_names:
            continue

        peak_players = chart_game['peak_in_game']
        summary = (
            f"{game_name} зараз у добірці найпопулярніших ігор Steam. "
            f"За останнім знімком Steam Charts піковий онлайн становив {peak_players:,} гравців."
        )
        ARTICLES.append({
            'id': len(ARTICLES) + 1,
            'title': f'{game_name}: гра з активним онлайном у Steam',
            'slug': f'steam-charts-{steam_id}',
            'date': chart_game['release'],
            'category': 'Steam топ',
            'image': f'/static/games/charts-{steam_id}.jpg',
            'game_slug': f'steam-charts-{steam_id}',
            'game_name': game_name,
            'genre': 'Steam топ',
            'platforms': ['PC'],
            'rating': 'Steam топ',
            'mode': 'Онлайн',
            'release': chart_game['release'],
            'summary': summary,
            'content': f"""{summary}

Це окрема сторінка GameHub з базовою інформацією про гру та її місцем у поточній добірці Steam.""",
            'steam_id': steam_id,
            'peak_in_game': peak_players,
        })
        existing_steam_ids.add(steam_id)
        existing_game_names.add(game_name.casefold())

STEAM_CHARTS_BY_ID = {
    str(game.get('steam_id')): game
    for game in STEAM_CHARTS_GAMES
    if game.get('steam_id')
}

STEAM_LIBRARY_1000_PATH = os.path.join(os.path.dirname(__file__), 'steam_1000_games.json')
steam_library_payload = load_json_file(STEAM_LIBRARY_1000_PATH)
if steam_library_payload is not None:
    STEAM_LIBRARY_1000 = steam_library_payload

    def steam_library_summary(game):
        name = game['game_name']
        genre = game.get('genre') or 'Steam'
        owners = game.get('owners') or ''
        rating = game.get('rating') or '8.0'
        templates = {
            'AAA': f'{name} — велика топова гра зі Steam: високий бюджет, багато гравців і відчуття релізу, який варто тримати в бібліотеці FRAME.',
            'Інді': f'{name} — інді-гра зі Steam з власним характером, авторською ідеєю та стилем, який добре працює у добірках FRAME.',
            'Екшен': f'{name} — динамічна гра зі Steam з акцентом на темп, реакцію та яскраві моменти.',
            'RPG': f'{name} — рольова гра зі Steam для тих, хто любить розвиток персонажа, вибір і довше занурення.',
            'Пригоди': f'{name} — пригодницька гра зі Steam, де важливі атмосфера, дослідження та відчуття подорожі.',
            'Стратегія': f'{name} — стратегічна Steam-гра для тих, хто любить планувати, читати ситуацію і перемагати не швидкістю, а рішеннями.',
            'Симулятор': f'{name} — симулятор зі Steam, у якому головне не поспіх, а процес і поступовий прогрес.',
            'Перегони': f'{name} — гоночна гра зі Steam про швидкість, траєкторію та красивий рух.',
            'Спорт': f'{name} — спортивна гра зі Steam для коротких матчів, змагання й тренування навичок.',
            'MMO': f'{name} — онлайн-гра зі Steam з живою спільнотою, прогресом і довгими сесіями.',
            'Free to Play': f'{name} — безкоштовна Steam-гра, яку легко спробувати без покупки.',
            'Казуальна': f'{name} — легка Steam-гра для коротких сесій, спокійного темпу й швидкого старту.',
        }
        base = templates.get(genre, f'{name} — гра зі Steam-каталогу FRAME, яку можна швидко додати у власний список.')
        if owners:
            return f'{base} Орієнтир популярності: {owners} власників, оцінка FRAME {rating}/10.'
        return f'{base} Оцінка FRAME {rating}/10.'

    for steam_library_index, steam_game in enumerate(STEAM_LIBRARY_1000, start=len(ARTICLES) + 1):
        steam_id = steam_game['steam_id']
        game_name = steam_game['game_name']
        genre = steam_game.get('genre') or 'Steam'
        rating = steam_game.get('rating') or '8.0'
        owners = steam_game.get('owners') or 'Steam'
        summary = steam_library_summary(steam_game)

        ARTICLES.append({
            'id': steam_library_index,
            'title': f'{game_name}: запис зі Steam-бібліотеки FRAME',
            'slug': f"steam-library-{steam_id}",
            'date': '2026-06-30',
            'category': 'Steam',
            'image': steam_game.get('image') or f'https://cdn.akamai.steamstatic.com/steam/apps/{steam_id}/capsule_616x353.jpg',
            'game_slug': steam_game.get('game_slug') or f'steam-library-{steam_id}',
            'game_name': game_name,
            'genre': genre,
            'platforms': steam_game.get('platforms') or ['PC'],
            'rating': rating,
            'mode': 'Steam',
            'release': 'Steam',
            'summary': summary,
            'content': f"""{summary}

Цей запис додано з великого Steam-індексу FRAME. Орієнтир за популярністю: {owners}. Оцінка в каталозі сформована за співвідношенням позитивних і негативних відгуків SteamSpy.""",
            'steam_id': steam_id,
            'positive': steam_game.get('positive', 0),
            'negative': steam_game.get('negative', 0),
            'owners': owners,
        })

STEAM_ALL_GAMES_PATH = os.path.join(os.path.dirname(__file__), 'steam_all_games.json')
steam_all_payload = load_json_file(STEAM_ALL_GAMES_PATH)
if steam_all_payload is not None:
    STEAM_ALL_GAMES = steam_all_payload.get('games', steam_all_payload if isinstance(steam_all_payload, list) else [])

    existing_steam_ids = {article.get('steam_id') for article in ARTICLES if article.get('steam_id')}
    existing_game_names = {
        article.get('game_name', '').casefold()
        for article in ARTICLES
        if article.get('game_name')
    }

    for steam_all_game in STEAM_ALL_GAMES:
        steam_id = steam_all_game.get('steam_id')
        game_name = (steam_all_game.get('game_name') or '').strip()
        if not steam_id or not game_name:
            continue
        if steam_id in existing_steam_ids or game_name.casefold() in existing_game_names:
            continue

        image = f'https://cdn.akamai.steamstatic.com/steam/apps/{steam_id}/capsule_616x353.jpg'
        summary = (
            f'{game_name} — гра з великого Steam-індексу FRAME. '
            'Картка додана для швидкого пошуку, збереження в колекцію та переходу до сторінки гри.'
        )
        ARTICLES.append({
            'id': len(ARTICLES) + 1,
            'title': f'{game_name}: запис зі Steam-каталогу FRAME',
            'slug': f'steam-app-{steam_id}',
            'date': '2026-06-30',
            'category': 'Steam',
            'image': image,
            'game_slug': steam_all_game.get('game_slug') or f'steam-app-{steam_id}',
            'game_name': game_name,
            'genre': steam_all_game.get('genre') or 'Steam',
            'platforms': steam_all_game.get('platforms') or ['PC'],
            'rating': steam_all_game.get('rating') or 'Steam',
            'price_tier': steam_all_game.get('price_tier') or 'Платні',
            'mode': 'Steam',
            'release': steam_all_game.get('release') or 'Steam',
            'summary': summary,
            'content': f"""{summary}

Це автоматично додана позиція зі Steam Store. Якщо гра стане важливою для редакції FRAME, для неї можна буде додати окремий огляд, добірку або сторінку з деталями.""",
            'steam_id': steam_id,
        })
        existing_steam_ids.add(steam_id)
        existing_game_names.add(game_name.casefold())

STEAM_DETAILS_CACHE_PATH = os.path.join(os.path.dirname(__file__), 'steam_details_cache.json')
try:
    STEAM_DETAILS_CACHE = load_json_file(STEAM_DETAILS_CACHE_PATH, default={}, encoding='utf-8') or {}
except json.JSONDecodeError:
    STEAM_DETAILS_CACHE = {}


def save_steam_details_cache():
    try:
        write_json_file(
            STEAM_DETAILS_CACHE_PATH,
            STEAM_DETAILS_CACHE,
            encoding='utf-8',
            compressed=os.path.exists(f'{STEAM_DETAILS_CACHE_PATH}.gz'),
            ensure_ascii=False,
            indent=2,
        )
    except OSError:
        pass


def parse_steam_release_date(value):
    value = str(value or '').strip()
    if not value or value.lower() in {'coming soon', 'to be announced', 'tba'}:
        return ''
    for date_format in ('%b %d, %Y', '%d %b, %Y', '%Y-%m-%d'):
        try:
            return datetime.strptime(value, date_format).strftime('%Y-%m-%d')
        except ValueError:
            continue
    year_match = re.search(r'(19|20)\d{2}', value)
    if year_match:
        return f"{year_match.group(0)}-01-01"
    return ''


def fetch_steam_details(steam_id, allow_network=True):
    if not steam_id:
        return {}
    cache_key = str(steam_id)
    cached_details = STEAM_DETAILS_CACHE.get(cache_key)
    if cached_details and cached_details.get('release') and cached_details.get('image'):
        return cached_details
    if not allow_network:
        return cached_details or {}

    query = urllib.parse.urlencode({'appids': cache_key, 'cc': 'ua', 'l': 'english'})
    url = f'https://store.steampowered.com/api/appdetails?{query}'
    details = {}
    try:
        with urllib.request.urlopen(url, timeout=1.0) as response:
            payload = json.loads(response.read().decode('utf-8', errors='ignore'))
        data = payload.get(cache_key, {}).get('data') or {}
        release = parse_steam_release_date((data.get('release_date') or {}).get('date'))
        price_info = data.get('price_overview') or {}
        price = '0 грн' if data.get('is_free') else price_info.get('final_formatted', '')
        if price and '₴' in price:
            price = price.replace('₴', '').strip() + ' грн'
        details = {
            'release': release,
            'price_label': price,
            'price_tier': 'Безкоштовні' if data.get('is_free') else '',
            'image': data.get('header_image') or data.get('capsule_image') or '',
            'steam_genres': [
                item.get('description', '').strip()
                for item in (data.get('genres') or [])
                if item.get('description')
            ],
            'steam_categories': [
                item.get('description', '').strip()
                for item in (data.get('categories') or [])
                if item.get('description')
            ],
            'developers': [str(value).strip() for value in (data.get('developers') or []) if str(value).strip()],
            'publishers': [str(value).strip() for value in (data.get('publishers') or []) if str(value).strip()],
            'steam_summary': str(data.get('short_description') or '').strip(),
            'metadata_version': 2,
        }
    except (OSError, urllib.error.URLError, json.JSONDecodeError, TimeoutError):
        details = {}

    STEAM_DETAILS_CACHE[cache_key] = details
    save_steam_details_cache()
    return details

for article_item in ARTICLES:
    article_item.update(GAME_METADATA.get(article_item['id'], {}))
    if not article_item.get('game_name'):
        article_item.update({
        'game_slug': None,
        'game_name': None,
        'genre': 'Геймінг',
        'platforms': ['PC'],
        'rating': '8.0',
        'mode': 'Матеріал',
        'release': None,
        'summary': 'Практичний матеріал GameHub для гравців.',
        })

ARTICLES[:] = [
    article for article in ARTICLES
    if 'baldur' not in (article.get('game_name') or '').casefold()
    and (article.get('game_name') or '').casefold() != 'mafia: the old country'
]

HOME_SPOTLIGHT_GAMES = [
    {
        'game_name': 'Forza Horizon 6', 'game_slug': 'forza-horizon-6', 'steam_id': 2483190,
        'genre': 'Перегони', 'rating': '9.0', 'mode': 'Соло + онлайн', 'release': '2026-05-18',
        'image': '/static/games/game-forza-horizon-6-cherry-blossom-rally.jpg',
        'summary': 'Велика автомобільна пригода в Японії з відкритим світом, фестивалями та сотнями машин.',
    },
    {
        'game_name': '007 First Light', 'game_slug': '007-first-light', 'steam_id': 3768760,
        'genre': 'Пригоди', 'rating': '8.8', 'mode': 'Соло', 'release': '2026-05-26',
        'image': '/static/games/game-007-first-light-accolades.jpg',
        'summary': 'Шпигунський екшен про початок шляху молодого Джеймса Бонда у програмі MI6.',
    },
    {
        'game_name': 'Mafia: The Old Country', 'game_slug': 'mafia-the-old-country', 'steam_id': 1941540,
        'genre': 'Екшен', 'rating': '8.6', 'mode': 'Соло', 'release': '2025-08-07',
        'image': '/static/games/game-mafia-the-old-country-steam.jpg',
        'summary': 'Кримінальна історія про Сицилію 1900-х, сімейні правила та небезпечний підйом у мафії.',
    },
]

STEAMDB_TRENDING_WEEK = [
    {
        'game_name': "Assassin's Creed Black Flag Resynced",
        'steam_id': 3751950,
        'genre': 'ЕКШЕН / ПРИГОДИ',
        'kicker': 'ГРА ТИЖНЯ · ЛІДЕР STEAMDB',
        'summary': (
            "Assassin's Creed Black Flag Resynced очолює список трендових ігор SteamDB "
            "за останні сім днів. На момент перевірки в неї одночасно грали понад "
            "49 тисяч користувачів."
        ),
        'card_summary': 'Головний тренд тижня та беззаперечний лідер добірки за поточною кількістю гравців.',
        'metric': '49 685 ГРАВЦІВ ЗАРАЗ',
        'metric_short': '49 685 онлайн',
        'meta_items': ['Екшен', 'Пригоди', '49 685 гравців зараз'],
        'image': '/static/games/steam-trending-black-flag-resynced.jpg',
        'hero_image': '/static/games/steam-trending-black-flag-resynced.jpg',
    },
    {
        'game_name': 'Echoes of Aincrad',
        'steam_id': 2244210,
        'genre': 'У ТРЕНДІ',
        'summary': 'Друге місце в добірці SteamDB та понад 12 тисяч одночасних гравців на момент перевірки.',
        'card_summary': 'Друге місце в добірці SteamDB та понад 12 тисяч одночасних гравців на момент перевірки.',
        'metric': '12 509 ГРАВЦІВ ЗАРАЗ',
        'metric_short': '12 509 онлайн',
        'meta_items': ['У тренді', 'SteamDB', '12 509 гравців зараз'],
        'image': '/static/games/steam-trending-echoes-of-aincrad.jpg',
    },
    {
        'game_name': 'Esports Manager 2026',
        'steam_id': None,
        'genre': 'МЕНЕДЖМЕНТ / КІБЕРСПОРТ',
        'summary': 'Симулятор управління кіберспортивною командою, який активно зростав протягом останніх семи днів.',
        'card_summary': 'Симулятор управління кіберспортивною командою, який активно зростав протягом останніх семи днів.',
        'metric': '6 117 ГРАВЦІВ ЗАРАЗ',
        'metric_short': '6 117 онлайн',
        'meta_items': ['Менеджмент', 'Кіберспорт', '6 117 гравців зараз'],
        'image': '/static/games/article-esports-watch.svg',
    },
]

for spotlight_game in HOME_SPOTLIGHT_GAMES:
    ARTICLES.append({
        'id': len(ARTICLES) + 1,
        'title': f"{spotlight_game['game_name']}: що варто знати перед стартом",
        'slug': f"{spotlight_game['game_slug']}-overview",
        'date': spotlight_game['release'],
        'category': 'Огляди',
        'platforms': ['PC', 'PS5', 'Xbox'],
        'content': spotlight_game['summary'],
        **spotlight_game,
    })

for article_index, article_item in enumerate(ARTICLES, start=1):
    article_item['id'] = article_index

RELEASES = [
    {'title': 'Hades II', 'date': '2026-07-14', 'platforms': ['PC', 'Switch'], 'genre': 'Roguelike', 'status': 'soon'},
    {'title': 'Fable', 'date': '2026-08-18', 'platforms': ['PC', 'Xbox'], 'genre': 'RPG', 'status': 'soon'},
    {'title': 'The Duskbloods', 'date': '2026-09-24', 'platforms': ['Switch'], 'genre': 'Action RPG', 'status': 'uncertain'},
    {'title': 'Forza Horizon 6', 'date': '2026-10-06', 'platforms': ['PC', 'PS5', 'Xbox'], 'genre': 'Перегони', 'status': 'soon'},
    {'title': 'Mafia: The Old Country', 'date': '2025-08-07', 'platforms': ['PC', 'PS5', 'Xbox'], 'genre': 'Екшен', 'status': 'released'},
    {'title': 'S.T.A.L.K.E.R. 2: Heart of Chornobyl', 'date': '2024-11-20', 'platforms': ['PC', 'Xbox'], 'genre': 'Шутер', 'status': 'released'},
]

RELEASE_STATUS_LABELS = {
    'released': 'Вийшла',
    'soon': 'Скоро',
    'uncertain': 'Дата може змінитися',
    'delayed': 'Перенесено',
}


def get_category_slug(category_name):
    meta = CATEGORIES.get(category_name)
    if meta:
        return meta.get('slug', category_name.lower().replace(' ', '-'))
    return category_name.lower().replace(' ', '-')


def rating_value(item):
    value = repair_text(str(item.get('rating', ''))).replace('/10', '').strip()
    try:
        score = float(value)
    except ValueError:
        return 0.0
    return score if 0 < score <= 10 else 0.0


def rating_label(item):
    score = rating_value(item)
    return f'{score:.1f}' if score else '—'


def release_value(item):
    release = item.get('release')
    if is_real_release_date(release):
        return release
    return '0000-00-00'


def is_real_release_date(value):
    value = str(value or '')
    if not (len(value) == 10 and value[4] == '-' and value[:4].isdigit()):
        return False
    return value not in {'1900-01-01', '1970-01-01', '2000-01-01'}


def display_release_date(item):
    release = item.get('release')
    if is_real_release_date(release):
        return release
    return ''


def release_label(item):
    release = item.get('release')
    if is_real_release_date(release):
        return f"Реліз: {release}"
    return "Дата релізу уточнюється"


def price_label_uah(item):
    existing = repair_text(item.get('price_label') or '')
    if parse_uah_price(existing) is not None:
        return existing
    tier = repair_text(item.get('price_tier') or '')
    if tier == 'Безкоштовні':
        return '0 грн'
    return ''


def parse_uah_price(label):
    label = repair_text(str(label or '')).replace('\xa0', ' ')
    if not label or 'грн' not in label.casefold():
        return None
    number = re.search(r'\d[\d\s]*', label)
    if not number:
        return None
    return int(number.group(0).replace(' ', ''))


def price_tier_from_label(label, fallback='Платні'):
    price = parse_uah_price(label)
    if price is None:
        return fallback if fallback in {'Безкоштовні', 'Платні', 'Дорогі'} else 'Платні'
    if price <= 0:
        return 'Безкоштовні'
    if price >= 1500:
        return 'Дорогі'
    return 'Платні'


def price_bucket_from_label(label):
    price = parse_uah_price(label)
    if price is None:
        return None
    if price <= 0:
        return 'Безкоштовні'
    if price <= 500:
        return 'До 500 грн'
    if price < 1500:
        return '501–1499 грн'
    return 'Дорогі'


def price_filter_bucket(item):
    if 'price_bucket' in item:
        return item['price_bucket']

    label = repair_text(item.get('price_label') or '')
    bucket = price_bucket_from_label(label)
    if bucket:
        item['price_bucket'] = bucket
        return bucket

    tier = repair_text(item.get('price_tier') or '')
    name = canonical_game_name(item.get('game_name') or '')
    # Price filters must stay strict: only a numeric UAH label or a known
    # free-to-play override should enter a bucket. Store/catalog hints like
    # "paid" or "expensive" are too loose and caused 205 грн games to show in
    # the 1500+ грн filter.
    if name in FREE_TO_PLAY_GAMES:
        item['price_bucket'] = 'Безкоштовні'
        return item['price_bucket']
    if tier == 'Безкоштовні':
        item['price_bucket'] = 'Безкоштовні'
        return item['price_bucket']
    item['price_bucket'] = None
    return item['price_bucket']


def game_matches_discount_filter(item, active_discount):
    if active_discount == 'all':
        return True
    if parse_uah_price(item.get('price_label')) is None:
        return False
    active_discount = repair_text(active_discount or '').casefold()
    if active_discount == 'steam':
        return repair_text(item.get('price_source') or '').casefold() == 'steam'
    if active_discount == 'xbox':
        return 'xbox' in [platform.casefold() for platform in item.get('platforms') or []]
    if active_discount == 'epic':
        haystack = f"{item.get('game_name','')} {item.get('summary','')}".casefold()
        return 'epic' in haystack
    return False


def visible_data_quality_score(item):
    cached_score = item.get('data_quality_score')
    if isinstance(cached_score, int):
        return cached_score

    score = 0
    if is_real_release_date(item.get('release')):
        score += 3
    if price_filter_bucket(item) is not None:
        score += 3
    if rating_value(item) > 0:
        score += 2
    if item.get('steam_id'):
        score += 1
    image = best_game_image(item)
    if image and not is_fallback_image(image):
        score += 2
    if item.get('summary') and '????' not in str(item.get('summary')):
        score += 1
    item['data_quality_score'] = score
    return score


def data_quality_status(item):
    score = visible_data_quality_score(item)
    if score >= 12:
        return {
            'label': 'Перевірено',
            'tone': 'verified',
            'hint': 'Є дата, ціна, рейтинг, Steam ID і нормальна обкладинка.',
        }
    if score >= 10:
        return {
            'label': 'Надійні дані',
            'tone': 'good',
            'hint': 'Основні поля заповнені, але частину можна ще уточнити.',
        }
    if score >= 7:
        return {
            'label': 'Часткові дані',
            'tone': 'partial',
            'hint': 'Запис можна використовувати, але не всі поля підтягнуті.',
        }
    return {
        'label': 'Сирий запис',
        'tone': 'raw',
        'hint': 'Автоматичний Steam-запис, який потребує ручної перевірки.',
    }


def attach_data_quality_metadata(game):
    quality = data_quality_status(game)
    game['data_quality_score'] = visible_data_quality_score(game)
    game['data_quality_label'] = quality['label']
    game['data_quality_tone'] = quality['tone']
    game['data_quality_hint'] = quality['hint']
    return game


def reliable_catalog_bucket(item):
    cached_bucket = item.get('reliable_catalog_bucket_value')
    if isinstance(cached_bucket, int):
        return cached_bucket

    name = canonical_game_name(item.get('game_name') or item.get('title') or '')
    quality = visible_data_quality_score(item)
    if quality >= 12:
        item['reliable_catalog_bucket_value'] = 2
        return 2
    if name in MANUAL_GAME_OVERRIDES and quality >= 10:
        item['reliable_catalog_bucket_value'] = 1
        return 1
    item['reliable_catalog_bucket_value'] = 0
    return 0


def sort_key_popular(item):
    quality = visible_data_quality_score(item)
    return (
        -int(quality >= 12),
        -int(quality >= 10),
        -reliable_catalog_bucket(item),
        -popularity_value(item),
        -quality,
        (item.get('game_name') or '').casefold(),
    )


def sort_key_rating(item):
    quality = visible_data_quality_score(item)
    rating = rating_value(item)
    return (
        -int(rating > 0),
        -reliable_catalog_bucket(item),
        -rating,
        -quality,
        -popularity_value(item),
        (item.get('game_name') or '').casefold(),
    )


def release_numeric_value(item):
    release = release_value(item)
    if not release or release == '0000-00-00':
        return 0
    return int(release.replace('-', ''))


def sort_key_release(item):
    quality = visible_data_quality_score(item)
    return (
        -reliable_catalog_bucket(item),
        -release_numeric_value(item),
        -quality,
        -popularity_value(item),
        (item.get('game_name') or '').casefold(),
    )


def price_filter_tier(item):
    source = item.get('price_source')
    label = item.get('price_label')
    if source == 'steam':
        return price_tier_from_label(label, 'Платні')
    tier = repair_text(item.get('price_tier') or '')
    if label:
        return price_tier_from_label(label, tier or 'Платні')
    if tier in {'Безкоштовні', 'Платні', 'Дорогі'}:
        return tier
    return 'Платні'


def game_matches_genre_filter(item, active_genre):
    if not active_genre or active_genre == 'all':
        return True
    primary = repair_text(item.get('genre') or '')
    filters = set(item.get('filter_genres') or [])
    return primary == active_genre or active_genre in filters


def game_matches_platform_filter(item, active_platform):
    if not active_platform or active_platform == 'all':
        return True
    return active_platform in (item.get('platforms') or [])


def is_safe_next_url(target):
    if not target:
        return False
    ref_url = urllib.parse.urlparse(request.host_url)
    test_url = urllib.parse.urlparse(urllib.parse.urljoin(request.host_url, target))
    return test_url.scheme in ('http', 'https') and ref_url.netloc == test_url.netloc


def activity_score(item):
    peak = item.get('peak_in_game') or 0
    try:
        peak = int(peak)
    except (TypeError, ValueError):
        peak = 0

    positive = item.get('positive') or 0
    negative = item.get('negative') or 0
    try:
        positive = int(positive)
        negative = int(negative)
    except (TypeError, ValueError):
        positive = 0
        negative = 0

    owners = str(item.get('owners') or '')
    owner_bonus = 0
    if '1,000,000' in owners or '2,000,000' in owners or '5,000,000' in owners or '10,000,000' in owners:
        owner_bonus = 50000

    return peak * 3 + positive - negative + owner_bonus + int(rating_value(item) * 1000)


def owners_value(item):
    owners = str(item.get('owners') or '')
    numbers = [
        int(number.replace(',', ''))
        for number in re.findall(r'\d[\d,]*', owners)
    ]
    return max(numbers) if numbers else 0


def is_future_release(item):
    release = item.get('release')
    if not is_real_release_date(release):
        return False
    try:
        release_date = datetime.strptime(release, '%Y-%m-%d').date()
    except ValueError:
        return False
    return release_date > datetime.utcnow().date()


def popularity_value(item):
    cached_popularity = item.get('popularity_score')
    if isinstance(cached_popularity, (int, float)):
        return cached_popularity

    name = canonical_game_name(item.get('game_name') or item.get('title') or '')
    has_release = is_real_release_date(item.get('release'))
    has_price = price_filter_bucket(item) is not None
    peak = item.get('peak_in_game') or 0
    try:
        peak = int(peak)
    except (TypeError, ValueError):
        peak = 0

    positive = item.get('positive') or 0
    negative = item.get('negative') or 0
    try:
        positive = int(positive)
        negative = int(negative)
    except (TypeError, ValueError):
        positive = 0
        negative = 0

    review_balance = max(0, positive - negative)
    owners = owners_value(item)
    steamdb_activity = STEAMDB_CURRENT_PLAYERS.get(name)
    if steamdb_activity is None and not is_future_release(item):
        steamdb_activity = peak
    if steamdb_activity is not None and name in ACTIVITY_CAPS:
        steamdb_activity = min(int(steamdb_activity or 0), ACTIVITY_CAPS[name])
    if steamdb_activity:
        score = (
            steamdb_activity * 1_000_000
            + int(rating_value(item) * 10_000)
            + min(review_balance, 2_000_000) // 50
            + min(owners, 100_000_000) // 500
        )
        score += POPULARITY_BOOSTS.get(name, 0)
        score -= POPULARITY_PENALTIES.get(name, 0)
        if not has_release:
            score //= 6
        if not has_price:
            score //= 4
        return max(0, score)

    if is_future_release(item):
        # Future games can be interesting, but without live SteamDB activity they
        # should not outrank games people are already playing this month.
        score = POPULARITY_BOOSTS.get(name, 0) // 5_000
        if not has_price:
            score //= 4
        item['popularity_score'] = max(0, score)
        return item['popularity_score']

    fallback_score = int(rating_value(item) * 10_000)
    fallback_score += min(review_balance, 2_000_000) // 15
    fallback_score += min(owners, 100_000_000) // 120
    fallback_score += POPULARITY_BOOSTS.get(name, 0) // 50
    fallback_score -= POPULARITY_PENALTIES.get(name, 0) // 50
    if not has_release:
        fallback_score //= 8
    if not has_price:
        fallback_score //= 6
    item['popularity_score'] = max(0, fallback_score)
    return item['popularity_score']


GENRE_ALIASES = {
    'Шутери': 'Шутер',
    'Стратегії': 'Стратегія',
    'Симулятори': 'Симулятор',
    'Хорори': 'Хорор',
    'Інді-ігри': 'Інді',
    'Пісочниця': 'Пісочниця',
    'Пригоди': 'Пригоди',
    'Мобільні ігри': 'Мобільні ігри',
    'Огляди': 'Пригоди',
    'Steam': 'Стім каталог',
    'Steam топ': 'Стім каталог',
}

TRUSTED_GENRE_GAMES = {
    'counter-strike 2': 'Шутер',
    'counter-strike': 'Шутер',
    'counter-strike: global offensive': 'Шутер',
    'counter-strike: source': 'Шутер',
    'half-life': 'Шутер',
    'arma 3': 'Шутер',
    'valorant': 'Шутер',
    'pubg: battlegrounds': 'Батл-рояль',
    'pubg': 'Батл-рояль',
    'apex legends': 'Батл-рояль',
    'fortnite': 'Батл-рояль',
    'naraka: bladepoint': 'Батл-рояль',
    'realm royale': 'Батл-рояль',
    'vampire: the masquerade - bloodhunt': 'Батл-рояль',
    'bloodhunt': 'Батл-рояль',
    'call of duty: warzone': 'Батл-рояль',
    'ring of elysium': 'Батл-рояль',
    'fall guys': 'Батл-рояль',
    'fall guys: ultimate knockout': 'Батл-рояль',
    'unturned': 'Виживання',
    'people playground': 'Пісочниця',
    'undertale': 'Інді',
    'r.e.p.o.': 'Хорор',
    'repo': 'Хорор',
    'peak': 'Інді',
    'lethal company': 'Хорор',
    'schedule i': 'Симулятор',
    'everything is crab: the animal evolution roguelite': 'Інді',
    'heroes of might and magic: olden era': 'Стратегія',
    'black myth: wukong': 'Action RPG',
    'doki doki literature club!': 'Інді',
    'crab game': 'Інді',
    'castle crashers': 'Інді',
    'mount & blade: warband': 'RPG',
    'life is strange - episode 1': 'Пригоди',
    'life is strange': 'Пригоди',
    'thehunter: call of the wild': 'Симулятор',
    'halo: the master chief collection': 'Шутер',
    'rocket league': 'Перегони',
    'forza horizon 6': 'Перегони',
    'forza horizon 5': 'Перегони',
    'forza horizon 4': 'Перегони',
    'forza motorsport': 'Перегони',
    'need for speed heat': 'Перегони',
    'need for speed unbound': 'Перегони',
    'assetto corsa': 'Перегони',
    'assetto corsa competizione': 'Перегони',
    'beamng.drive': 'Перегони',
    'beamng drive': 'Перегони',
    'dirt rally': 'Перегони',
    'dirt rally 2.0': 'Перегони',
    'raceroom racing experience': 'Перегони',
    'automobilista 2': 'Перегони',
    'assetto corsa rally': 'Перегони',
    'assetto corsa evo': 'Перегони',
    'sonic racing: crossworlds': 'Перегони',
    'the crew motorfest': 'Перегони',
    'nascar 25': 'Перегони',
    'tokyo xtreme racer': 'Перегони',
    'carx street': 'Перегони',
    'f1 25': 'Перегони',
    'f1 24': 'Перегони',
    'ride 6': 'Перегони',
    'motogp26': 'Перегони',
    'project motor racing': 'Перегони',
    'art of rally': 'Перегони',
    'ea sports wrc': 'Перегони',
    'burnout paradise remastered': 'Перегони',
    'hot wheels unleashed': 'Перегони',
    'team sonic racing': 'Перегони',
    'sonic sega all stars racing': 'Перегони',
    'euro truck simulator 2': 'Симулятор',
    'terraria': 'Інді',
    'stardew valley': 'Інді',
    'hollow knight': 'Інді',
    'hades': 'Інді',
    'hades ii': 'Інді',
    'balatro': 'Інді',
    'don\'t starve together': 'Виживання',
    'path of exile': 'RPG',
    'world of warships': 'Екшен',
    'ultrakill': 'Шутер',
    'warhammer 40,000: rogue trader': 'RPG',
    'lego marvel super heroes': 'AAA',
}

AAA_EXPANSION_GENRES = {
    'the last of us part i': 'Пригоди',
    'the last of us part ii remastered': 'Пригоди',
    'marvel s spider man 2': 'Екшен',
    'marvel s spider man miles morales': 'Екшен',
    'god of war ragnarok': 'Action RPG',
    'horizon forbidden west complete edition': 'Action RPG',
    'horizon zero dawn remastered': 'Action RPG',
    'ghost of tsushima director s cut': 'Action RPG',
    'uncharted legacy of thieves collection': 'Пригоди',
    'days gone': 'Виживання',
    'ratchet clank rift apart': 'Екшен',
    'returnal': 'Шутер',
    'sackboy a big adventure': 'Пригоди',
    'death stranding director s cut': 'Пригоди',
    'star wars jedi fallen order': 'Action RPG',
    'star wars jedi survivor': 'Action RPG',
    'mass effect legendary edition': 'RPG',
    'dragon age the veilguard': 'RPG',
    'dragon s dogma 2': 'Action RPG',
    'armored core vi fires of rubicon': 'Екшен',
    'devil may cry 5': 'Екшен',
    'nioh 2 the complete edition': 'Action RPG',
    'wo long fallen dynasty': 'Action RPG',
    'hitman world of assassination': 'Екшен',
    'persona 3 reload': 'RPG',
    'persona 5 royal': 'RPG',
    'metaphor refantazio': 'RPG',
    'like a dragon infinite wealth': 'RPG',
    'lost judgment': 'Екшен',
    'yakuza like a dragon': 'RPG',
    'final fantasy xvi': 'Action RPG',
    'final fantasy xv windows edition': 'Action RPG',
    'final fantasy xii the zodiac age': 'RPG',
    'final fantasy x x 2 hd remaster': 'RPG',
    'mafia definitive edition': 'Екшен',
    'mafia ii definitive edition': 'Екшен',
    'mafia iii definitive edition': 'Екшен',
    'max payne 3': 'Шутер',
    'l a noire': 'Пригоди',
    'watch dogs': 'Екшен',
    'watch dogs 2': 'Екшен',
    'watch dogs legion': 'Екшен',
    'far cry 3': 'Шутер',
    'far cry 4': 'Шутер',
    'far cry 5': 'Шутер',
    'far cry 6': 'Шутер',
    'far cry primal': 'Екшен',
    'far cry new dawn': 'Шутер',
    'assassin s creed mirage': 'Екшен',
    'assassin s creed unity': 'Екшен',
    'assassin s creed syndicate': 'Екшен',
    'assassin s creed rogue': 'Екшен',
    'assassin s creed iii remastered': 'Екшен',
    'tom clancy s the division': 'Шутер',
    'tom clancy s the division 2': 'Шутер',
    'tom clancy s ghost recon wildlands': 'Шутер',
    'tom clancy s ghost recon breakpoint': 'Шутер',
    'tom clancy s rainbow six siege': 'Шутер',
    'metro exodus': 'Шутер',
    'borderlands 3': 'Шутер',
    'tiny tina s wonderlands': 'Шутер',
    'bioshock remastered': 'Шутер',
    'bioshock infinite': 'Шутер',
    'prey': 'Шутер',
    'dishonored': 'Екшен',
    'dishonored 2': 'Екшен',
    'deathloop': 'Шутер',
    'wolfenstein the new order': 'Шутер',
    'wolfenstein ii the new colossus': 'Шутер',
    'shadow of the tomb raider': 'Пригоди',
    'rise of the tomb raider': 'Пригоди',
    'tomb raider': 'Пригоди',
    'deus ex mankind divided': 'RPG',
    'alien isolation': 'Хорор',
    'mad max': 'Екшен',
    'just cause 3': 'Екшен',
    'just cause 4': 'Екшен',
    'middle earth shadow of war': 'Action RPG',
    'middle earth shadow of mordor': 'Action RPG',
    'batman arkham knight': 'Екшен',
    'batman arkham city goty': 'Екшен',
    'batman arkham asylum goty edition': 'Екшен',
    'mortal kombat 1': 'Екшен',
    'mortal kombat 11': 'Екшен',
    'tekken 8': 'Екшен',
    'street fighter 6': 'Екшен',
    'ea sports fc 25': 'Спорт',
    'f1 25': 'Перегони',
    'age of empires iv anniversary edition': 'Стратегія',
    'total war warhammer iii': 'Стратегія',
    'total war three kingdoms': 'Стратегія',
    'sid meier s civilization vi': 'Стратегія',
    'company of heroes 3': 'Стратегія',
    'anno 1800': 'Стратегія',
    'xcom 2': 'Стратегія',
    'cities skylines ii': 'Симулятор',
    'frostpunk 2': 'Стратегія',
    's t a l k e r 2 heart of chornobyl': 'Шутер',
    'kingdom come deliverance ii': 'RPG',
    'kingdom come deliverance': 'RPG',
    'indiana jones and the great circle': 'Пригоди',
    'avowed': 'RPG',
    'warhammer 40 000 space marine 2': 'Шутер',
    'warhammer 40 000 darktide': 'Шутер',
    'gears 5': 'Шутер',
    'gears tactics': 'Стратегія',
    'halo infinite': 'Шутер',
    'microsoft flight simulator 2024': 'Симулятор',
    'fallout 4': 'RPG',
    'fallout 76': 'RPG',
    'fallout new vegas': 'RPG',
    'fallout 3': 'RPG',
    'the elder scrolls online': 'RPG',
    'the elder scrolls iv oblivion remastered': 'RPG',
    'the elder scrolls v skyrim': 'RPG',
    'doom': 'Шутер',
    'doom the dark ages': 'Шутер',
    'wolfenstein youngblood': 'Шутер',
    'wolfenstein the old blood': 'Шутер',
    'quantum break': 'Екшен',
    'alan wake': 'Хорор',
    'dead space': 'Хорор',
    'dead space 2': 'Хорор',
    'dead space 3': 'Хорор',
    'crysis remastered': 'Шутер',
    'crysis 2 remastered': 'Шутер',
    'crysis 3 remastered': 'Шутер',
    'metal gear solid v the phantom pain': 'Екшен',
    'metal gear solid v ground zeroes': 'Екшен',
    'metal gear rising revengeance': 'Екшен',
    'nier automata': 'Action RPG',
    'nier replicant ver 1 22474487139': 'Action RPG',
    'bayonetta': 'Екшен',
    'final fantasy vii rebirth': 'RPG',
    'final fantasy xiv online': 'RPG',
    'tekken 7': 'Екшен',
    'street fighter v': 'Екшен',
    'injustice 2': 'Екшен',
    'dragon ball fighterz': 'Екшен',
    'mortal kombat x': 'Екшен',
    'mortal kombat komplete edition': 'Екшен',
    'forza motorsport': 'Перегони',
    'forza horizon 4': 'Перегони',
    'need for speed heat': 'Перегони',
    'need for speed unbound': 'Перегони',
    'need for speed payback': 'Перегони',
    'need for speed hot pursuit remastered': 'Перегони',
    'need for speed most wanted': 'Перегони',
    'dirt rally 2 0': 'Перегони',
    'grid legends': 'Перегони',
    'wrc 10 fia world rally championship': 'Перегони',
    'ea sports wrc': 'Перегони',
    'the crew 2': 'Перегони',
    'f1 24': 'Перегони',
    'nba 2k25': 'Спорт',
    'wwe 2k25': 'Спорт',
    'pga tour 2k25': 'Спорт',
    'topspin 2k25': 'Спорт',
    'sid meier s civilization vii': 'Стратегія',
    'age of mythology retold': 'Стратегія',
    'age of empires ii definitive edition': 'Стратегія',
    'age of empires iii definitive edition': 'Стратегія',
    'total war rome ii emperor edition': 'Стратегія',
    'total war attila': 'Стратегія',
    'total war pharaoh': 'Стратегія',
    'total war warhammer ii': 'Стратегія',
    'company of heroes 2': 'Стратегія',
    'anno 2205': 'Стратегія',
    'anno 2070': 'Стратегія',
    'assassin s creed iv black flag': 'Екшен',
    'assassin s creed revelations': 'Екшен',
    'assassin s creed brotherhood': 'Екшен',
    'assassin s creed liberation hd': 'Екшен',
    'assassin s creed shadows': 'Екшен',
    'avatar frontiers of pandora': 'Екшен',
    'tom clancy s splinter cell blacklist': 'Екшен',
    'tom clancy s splinter cell conviction': 'Екшен',
    'prince of persia the lost crown': 'Пригоди',
    'star wars battlefront ii': 'Шутер',
    'star wars squadrons': 'Шутер',
    'mass effect andromeda deluxe edition': 'RPG',
    'dragon age inquisition': 'RPG',
    'the sims 4': 'Симулятор',
    'plants vs zombies garden warfare 2 deluxe edition': 'Шутер',
    'mafia the old country': 'Екшен',
    'bioshock 2 remastered': 'Шутер',
    'borderlands 2': 'Шутер',
    'dying light': 'Виживання',
    'dead island 2': 'Виживання',
    'saints row': 'Екшен',
    'just cause 2': 'Екшен',
    'marvel s guardians of the galaxy': 'Пригоди',
    'lego star wars the skywalker saga': 'Пригоди',
    'lego marvel super heroes': 'Пригоди',
    'batman arkham origins': 'Екшен',
    'suicide squad kill the justice league': 'Шутер',
    'hitman 2': 'Екшен',
    'hitman': 'Екшен',
    'the callisto protocol': 'Хорор',
    'control': 'Екшен',
    'grand theft auto iv complete edition': 'Екшен',
    'dark souls iii': 'Action RPG',
    'sekiro shadows die twice goty edition': 'Action RPG',
    'titanfall 2': 'Шутер',
    'crisis core final fantasy vii reunion': 'RPG',
}

AAA_EXPANSION_GENRES.update({
    '007 first light': 'Пригоди',
    'marvel rivals': 'Шутер',
    'ea sports fc 26': 'Спорт',
    'battlefield 6': 'Шутер',
    'nba 2k26': 'Спорт',
    'resident evil requiem': 'Хорор',
    'the elder scrolls v skyrim special edition': 'RPG',
    'sid meier s civilization v': 'Стратегія',
    'warhammer 40 000 rogue trader': 'RPG',
    'tomb raider game of the year': 'Пригоди',
    'halo the master chief collection': 'Шутер',
    'call of duty modern warfare 2 2009': 'Шутер',
    'call of duty 2': 'Шутер',
    'call of duty black ops iii': 'Шутер',
    'star wars the old republic': 'RPG',
    'dying light 2 stay human': 'Виживання',
    'saints row iv re elected': 'Екшен',
    'ea sports fc 24': 'Спорт',
    'ea sports fifa 23': 'Спорт',
    'fifa 22': 'Спорт',
    'nba 2k20': 'Спорт',
    'nba 2k19': 'Спорт',
    'nba 2k21': 'Спорт',
    'resident evil 7 biohazard': 'Хорор',
    'resident evil 4 2005': 'Хорор',
    'resident evil 6': 'Хорор',
    'resident evil 5': 'Хорор',
    'resident evil revelations': 'Хорор',
    'resident evil revelations 2': 'Хорор',
    'batman arkham asylum game of the year edition': 'Екшен',
    'batman arkham city game of the year edition': 'Екшен',
    'saints row the third': 'Екшен',
    'saints row 2': 'Екшен',
    'star wars battlefront ii classic 2005': 'Шутер',
    'star wars battlefront classic 2004': 'Шутер',
    'star wars knights of the old republic': 'RPG',
    'star wars knights of the old republic ii the sith lords': 'RPG',
    'star wars republic commando': 'Шутер',
    'star wars empire at war gold pack': 'Стратегія',
    'star wars the force unleashed ultimate sith edition': 'Екшен',
    'the elder scrolls iv oblivion game of the year edition 2009': 'RPG',
    'the elder scrolls iv oblivion game of the year edition deluxe 2009': 'RPG',
    'the elder scrolls iii morrowind game of the year edition': 'RPG',
    'mafia ii classic': 'Екшен',
    'mafia': 'Екшен',
    'hitman absolution': 'Екшен',
    'hitman blood money': 'Екшен',
    'hitman 2 silent assassin': 'Екшен',
    'bioshock': 'Шутер',
    'bioshock 2': 'Шутер',
    'total war shogun 2': 'Стратегія',
    'total war medieval ii definitive edition': 'Стратегія',
    'total war empire definitive edition': 'Стратегія',
    'total war napoleon definitive edition': 'Стратегія',
    'total war warhammer': 'Стратегія',
    'a total war saga thrones of britannia': 'Стратегія',
    'a total war saga troy': 'Стратегія',
    'call of duty world at war': 'Шутер',
    'call of duty black ops': 'Шутер',
    'call of duty black ops ii': 'Шутер',
    'call of duty modern warfare 3 2011': 'Шутер',
    'call of duty 4 modern warfare 2007': 'Шутер',
    'call of duty wwii': 'Шутер',
    'call of duty ghosts': 'Шутер',
    'call of duty infinite warfare': 'Шутер',
    'sniper elite 4': 'Шутер',
    'sniper elite 5': 'Шутер',
    'sniper elite 3': 'Шутер',
    'sniper elite v2': 'Шутер',
    'warhammer 40 000 space marine anniversary edition': 'Шутер',
    'warhammer 40 000 dawn of war ii anniversary edition classic': 'Стратегія',
    'warhammer 40 000 dawn of war anniversary edition classic': 'Стратегія',
    'warhammer 40 000 dawn of war ii chaos rising': 'Стратегія',
    'warhammer 40 000 dawn of war ii retribution': 'Стратегія',
    'warhammer 40 000 dawn of war iii': 'Стратегія',
    'warhammer 40 000 chaos gate daemonhunters': 'Стратегія',
    'warhammer 40 000 inquisitor martyr': 'Action RPG',
    'deus ex human revolution director s cut': 'RPG',
    'deus ex game of the year edition': 'RPG',
    'dead space 2008': 'Хорор',
    'return to castle wolfenstein': 'Шутер',
    'company of heroes legacy edition': 'Стратегія',
    'company of heroes': 'Стратегія',
    'company of heroes opposing fronts': 'Стратегія',
    'dragon ball sparking zero': 'Екшен',
    'dragon ball z kakarot': 'Action RPG',
    'dragon ball xenoverse 2': 'Екшен',
    'dragon ball xenoverse': 'Екшен',
    'assassin s creed 2': 'Екшен',
    'assassin s creed director s cut edition': 'Екшен',
    'borderlands game of the year': 'Шутер',
    'borderlands the pre sequel': 'Шутер',
    'tales of arise': 'RPG',
    'the sims 3': 'Симулятор',
    'shadow of the tomb raider definitive edition': 'Пригоди',
    'remnant from the ashes': 'Шутер',
    'microsoft flight simulator x steam edition': 'Симулятор',
    'microsoft flight simulator 2020 40th anniversary edition': 'Симулятор',
    'battlefield bad company 2': 'Шутер',
    'battlefield 4': 'Шутер',
    'battlefield 3': 'Шутер',
    'need for speed hot pursuit': 'Перегони',
    'fallout 3 game of the year edition': 'RPG',
    'fallout a post nuclear role playing game': 'RPG',
    'marvel s midnight suns': 'Стратегія',
    'monster hunter stories 2 wings of ruin': 'RPG',
    'far cry': 'Шутер',
    'far cry 2': 'Шутер',
    'persona 4 golden': 'RPG',
    'yakuza 0': 'Action RPG',
    's t a l k e r shadow of chernobyl': 'Шутер',
    'final fantasy vii': 'RPG',
    'one piece pirate warriors 4': 'Екшен',
    'guilty gear strive': 'Екшен',
    'atomic heart': 'Шутер',
    'alan wake s american nightmare': 'Хорор',
    'persona 5 strikers': 'Action RPG',
    'stranger of paradise final fantasy origin': 'Action RPG',
    'age of empires definitive edition': 'Стратегія',
    'anno 117 pax romana': 'Стратегія',
    'anno 1404 history edition': 'Стратегія',
    'anno 1503 history edition': 'Стратегія',
    'anno 1602 history edition': 'Стратегія',
    'anno 1701 history edition': 'Стратегія',
})

TRUSTED_GENRE_GAMES.update(AAA_EXPANSION_GENRES)

MAIN_GENRES = {
    'AAA', 'Шутер', 'Батл-рояль', 'Екшен', 'Action RPG', 'RPG', 'Інді',
    'Перегони', 'Виживання', 'Стратегія', 'Головоломка', 'Симулятор',
    'Спорт', 'Кооператив', 'Хорор', 'MOBA', 'Roguelike', 'Стім каталог',
    'Пісочниця', 'Пригоди', 'Мобільні ігри', 'Інше',
}

GENRE_TAG_FILTERS = {'AAA', 'Кооператив', 'Онлайн', 'PvP'}
PRIMARY_GENRE_FILTERS = MAIN_GENRES - GENRE_TAG_FILTERS - {'Стім каталог'}
PRICE_FILTER_OPTIONS = ['all', 'Безкоштовні', 'До 500 грн', '501–1499 грн', 'Дорогі']
PRICE_FILTER_LABELS = {
    'all': 'Усі ціни',
    'Безкоштовні': '0 грн',
    'До 500 грн': 'до 500 грн',
    '501–1499 грн': '501–1499 грн',
    'Дорогі': '1500+ грн',
}
PRICE_FILTER_ALIASES = {
    'Платні': '501–1499 грн',
    'до 500 грн': 'До 500 грн',
    '1500+ грн': 'Дорогі',
}
DISCOUNT_FILTER_OPTIONS = ['all', 'steam', 'xbox', 'epic']
DISCOUNT_FILTER_LABELS = {
    'all': 'Усі знижки',
    'steam': 'Steam',
    'xbox': 'Xbox',
    'epic': 'Epic Games',
}
QUALITY_FILTER_OPTIONS = [
    ('all', 'Усі дані'),
    ('verified', 'Перевірені'),
    ('good', 'Повні дані'),
    ('raw', 'Сирий архів'),
]

FREE_TO_PLAY_GAMES = {
    'apex legends', 'fortnite', 'pubg battlegrounds', 'counter strike 2',
    'valorant', 'dota 2', 'warframe', 'overwatch 2', 'destiny 2',
    'the finals', 'team fortress 2', 'brawlhalla', 'paladins',
    'naraka bladepoint', 'farlight 84', 'realm royale reforged',
    'crsed cuisine royale', 'super animal royale', 'ring of elysium',
    'call of duty warzone', 'rocket league', 'fall guys ultimate knockout',
    'unturned',
}

STEAM_ID_OVERRIDES = {
    'grand theft auto v': 271590,
    'grand theft auto iv complete edition': 12210,
    'grand theft auto iv the complete edition': 12210,
}

EXTRA_FILTER_GENRES = {
    'apex legends': {'Шутер', 'Онлайн', 'PvP'},
    'fortnite': {'Шутер', 'Онлайн', 'PvP'},
    'pubg battlegrounds': {'Шутер', 'Онлайн', 'PvP'},
    'call of duty warzone': {'Шутер', 'Онлайн', 'PvP'},
    'naraka bladepoint': {'Екшен', 'Онлайн', 'PvP'},
    'farlight 84': {'Шутер', 'Онлайн', 'PvP'},
    'realm royale reforged': {'Шутер', 'Онлайн', 'PvP'},
    'crsed cuisine royale': {'Шутер', 'Онлайн', 'PvP'},
    'super animal royale': {'Шутер', 'Інді', 'Онлайн', 'PvP'},
    'ring of elysium': {'Шутер', 'Онлайн', 'PvP'},
    'h1z1': {'Шутер', 'Онлайн', 'PvP'},
    'vampire the masquerade bloodhunt': {'Екшен', 'Онлайн', 'PvP'},
    'fall guys ultimate knockout': {'Кооператив', 'Онлайн', 'PvP'},
    'unturned': {'Пісочниця', 'Кооператив', 'Онлайн'},
    'people playground': {'Інді', 'Симулятор'},
    'undertale': {'RPG'},
    'r e p o': {'Інді', 'Кооператив', 'Онлайн'},
    'repo': {'Інді', 'Кооператив', 'Онлайн'},
    'peak': {'Кооператив', 'Онлайн', 'Пригоди'},
    'lethal company': {'Інді', 'Кооператив', 'Онлайн'},
    'schedule i': {'Інді', 'Кооператив'},
    'everything is crab the animal evolution roguelite': {'Roguelike'},
    'heroes of might and magic olden era': {'RPG'},
    'counter strike source': {'Онлайн', 'PvP'},
    'half life': {'Екшен'},
    'arma 3': {'Симулятор', 'Онлайн', 'Кооператив'},
    'doki doki literature club': {'Пригоди'},
    'crab game': {'Онлайн', 'PvP', 'Кооператив'},
    'castle crashers': {'Екшен', 'Кооператив'},
    'mount blade warband': {'Стратегія', 'Екшен'},
    'life is strange episode 1': set(),
    'thehunter call of the wild': {'Кооператив'},
    'halo the master chief collection': {'Онлайн', 'Кооператив'},
    'forza horizon 6': {'AAA'},
    'forza horizon 5': {'AAA'},
    'forza horizon 4': {'Перегони'},
    'forza motorsport': {'Перегони'},
    'rocket league': {'Кооператив', 'Онлайн', 'PvP'},
    'assetto corsa': {'Симулятор'},
    'assetto corsa competizione': {'Симулятор'},
    'carx drift racing online': {'Перегони', 'Онлайн'},
    'need for speed heat': {'Перегони'},
    'need for speed unbound': {'Перегони'},
    'beamng drive': {'Перегони', 'Симулятор'},
    'the crew motorfest': {'Перегони', 'Онлайн'},
    'carx street': {'Перегони', 'Онлайн'},
    'tokyo xtreme racer': {'Перегони'},
    'f1 25': {'Перегони'},
    'f1 24': {'Перегони'},
    'path of exile': {'Action RPG', 'Онлайн'},
    'world of warships': {'Симулятор', 'Онлайн', 'PvP'},
    'ultrakill': {'Екшен', 'Інді'},
    'warhammer 40000 rogue trader': {'Стратегія'},
}

AAA_FILTER_GAMES = {
    'elden ring', 'baldur s gate 3', 'cyberpunk 2077', 'grand theft auto v',
    'grand theft auto iv complete edition', 'grand theft auto iv the complete edition',
    'red dead redemption 2', 'the witcher 3 wild hunt', 'hogwarts legacy',
    'forza horizon 5', 'forza horizon 6', 'dark souls iii',
    'sekiro shadows die twice goty edition', 'death stranding',
    'death stranding 2 on the beach', 'starfield', 'skyrim',
    'the elder scrolls v skyrim', 'resident evil 4', 'resident evil village',
    'resident evil 2', 'resident evil 3', 'monster hunter wilds',
    'monster hunter world', 'monster hunter rise', 'helldivers 2',
    'call of duty', 'call of duty warzone', 'battlefield 1', 'battlefield v',
    'battlefield 2042', 'assassin s creed black flag resynced',
    'assassin s creed odyssey', 'assassin s creed origins', 'assassin s creed valhalla',
    'metal gear solid master collection vol 2', 'star wars zero company',
    'marvel tokon fighting souls', 'tomb raider legacy of atlantis',
    'control resonant', 'control', 'titanfall 2',
    'doom', 'doom eternal',
    'final fantasy vii remake intergrade', 'crisis core final fantasy vii reunion',
    'marvel s spider man remastered', 'god of war', 'god of war ragnarok',
}
AAA_FILTER_GAMES.update(AAA_EXPANSION_GENRES.keys())

NON_AAA_FILTER_GAMES = {
    'counter strike source', 'half life', 'arma 3',
    'doki doki literature club', 'mount blade warband',
    'life is strange episode 1', 'life is strange',
    'thehunter call of the wild', 'crab game', 'castle crashers',
    'halo the master chief collection',
}

POPULARITY_BOOSTS = {
    'r e p o': 30_000_000,
    'repo': 30_000_000,
    'peak': 35_000_000,
    'lethal company': 24_000_000,
    'stardew valley': 18_000_000,
    'terraria': 16_000_000,
    'hollow knight': 14_000_000,
    'hades': 12_000_000,
    'balatro': 12_000_000,
    'black myth wukong': 70_000_000,
    'elden ring': 55_000_000,
    'baldur s gate 3': 45_000_000,
    'cyberpunk 2077': 35_000_000,
    'grand theft auto v': 35_000_000,
    'red dead redemption 2': 30_000_000,
    'counter strike 2': 40_000_000,
    'dota 2': 35_000_000,
    'pubg battlegrounds': 28_000_000,
}

FILTER_EXCLUSION_KEYWORDS = {
    'Перегони': (
        'puzzle', 'jigsaw', 'hidden object', 'escape room', 'match 3',
        'mahjong', 'solitaire', 'casino', 'slot', 'typing', 'word game',
        'quiz', 'car mechanic', 'car dealer', 'car dealership',
        'car service', 'car repair', 'car for sale', 'tycoon',
        'ticket to ride', 'labours of hercules',
    ),
}

FILTER_EXACT_EXCLUSIONS = {
    'Перегони': {
        'ticket to ride',
        '3d puzzle race track',
        'car mechanic simulator 2018',
        'car mechanic simulator 2021',
        'automation the car company tycoon game',
        'car dealer simulator',
        'car dealership simulator 2',
        'car for sale simulator 2023',
        'cheap car repair',
    },
}

POPULARITY_PENALTIES = {
    'everything is crab the animal evolution roguelite': 8_000_000,
    'bongo cat': 15_000_000,
    'crosshair x': 12_000_000,
    'wallpaper engine': 10_000_000,
}

ACTIVITY_CAPS = {
    # SteamDB can surface taskbar/toy utilities above games people actually
    # compare on an editorial site. Cap those outliers for FRAME's "popular"
    # sort while still keeping them searchable in the catalog.
    'tbh task bar hero': 22_000,
    'bongo cat': 18_000,
    'wallpaper engine': 18_000,
    'crosshair x': 8_000,
    'everything is crab the animal evolution roguelite': 1_500,
}

STEAMDB_CURRENT_PLAYERS = {
    'counter strike 2': 1_275_982,
    'pubg battlegrounds': 732_248,
    'dota 2': 635_321,
    'apex legends': 284_062,
    'slay the spire 2': 74_441,
    'delta force': 170_029,
    'bongo cat': 164_604,
    'the binding of isaac rebirth': 116_854,
    'wallpaper engine': 107_569,
    'arc raiders': 110_659,
    'grand theft auto v legacy': 98_540,
    'r e p o': 94_560,
    'repo': 94_560,
    'war thunder': 88_336,
    'stardew valley': 74_000,
    'tom clancy s rainbow six siege': 81_259,
    'rainbow six siege': 81_259,
    'marvel rivals': 79_929,
    'rust': 77_779,
    'meccha chameleon': 76_773,
    'warframe': 72_659,
    'deadlock': 72_474,
    'geometry dash': 46_420,
    'team fortress 2': 50_937,
    'battlefield 6': 46_646,
    'crosshair x': 33_803,
    'palworld': 33_608,
    'terraria': 33_488,
    'euro truck simulator 2': 33_101,
    'left 4 dead 2': 33_062,
    'rimworld': 27_998,
    'project zomboid': 22_315,
    'garry s mod': 22_744,
    'the scroll of taiwu beyond the dome': 19_800,
    'ark survival evolved': 19_753,
    'satisfactory': 16_083,
    'oxygen not included': 15_267,
    'factorio': 15_133,
    'unturned': 14_046,
    'vtube studio': 13_645,
    'tmodloader': 29_184,
    'dave the diver': 29_176,
    'don t starve together': 60_364,
    'tbh task bar hero': 472_839,
    'call of duty': 38_066,
    'overwatch 2': 60_429,
    'helldivers 2': 40_261,
    'destiny 2': 30_000,
    'forza horizon 6': 0,
    'forza horizon 5': 15_754,
    'forza horizon 4': 8_600,
    'forza motorsport': 3_200,
    'rocket league': 29_704,
    'assetto corsa': 14_675,
    'assetto corsa competizione': 6_800,
    'carx drift racing online': 8_500,
    'need for speed heat': 4_800,
    'need for speed unbound': 3_600,
    'beamng drive': 22_000,
    'the crew motorfest': 4_200,
    'f1 25': 7_200,
    'f1 24': 5_400,
    'tokyo xtreme racer': 3_900,
    'carx street': 6_300,
}

MANUAL_GAME_OVERRIDES = {
    'forza horizon 6': {
        'genre': 'Перегони',
        'release': '2026-10-06',
        'price_label': '2299 грн',
        'peak_in_game': 0,
        'filter_genres': {'AAA', 'Перегони'},
    },
    'forza horizon 5': {
        'genre': 'Перегони',
        'release': '2021-11-08',
        'price_label': '599 грн',
        'peak_in_game': 15_754,
        'filter_genres': {'AAA', 'Перегони'},
    },
    'forza horizon 4': {
        'genre': 'Перегони',
        'release': '2021-03-09',
        'price_label': '599 грн',
        'peak_in_game': 8_600,
        'filter_genres': {'Перегони'},
    },
    'forza motorsport': {
        'genre': 'Перегони',
        'release': '2023-10-09',
        'price_label': '849 грн',
        'peak_in_game': 3_200,
        'filter_genres': {'Перегони'},
    },
    'rocket league': {
        'genre': 'Перегони',
        'release': '2015-07-07',
        'price_label': '0 грн',
        'peak_in_game': 29_704,
        'filter_genres': {'Перегони', 'Кооператив', 'Онлайн', 'PvP'},
    },
    'assetto corsa': {
        'genre': 'Перегони',
        'release': '2014-12-19',
        'price_label': '103 грн',
        'peak_in_game': 14_675,
        'filter_genres': {'Перегони', 'Симулятор'},
    },
    'assetto corsa competizione': {
        'genre': 'Перегони',
        'release': '2019-05-29',
        'price_label': '599 грн',
        'peak_in_game': 6_800,
        'filter_genres': {'Перегони', 'Симулятор'},
    },
    'need for speed heat': {
        'genre': 'Перегони',
        'release': '2020-06-04',
        'price_label': '199 грн',
        'peak_in_game': 4_800,
        'filter_genres': {'Перегони'},
    },
    'need for speed unbound': {
        'genre': 'Перегони',
        'release': '2022-12-01',
        'price_label': '299 грн',
        'peak_in_game': 3_600,
        'filter_genres': {'Перегони'},
    },
    'carx drift racing online': {
        'genre': 'Перегони',
        'release': '2017-11-17',
        'price_label': '65 грн',
        'peak_in_game': 8_500,
        'filter_genres': {'Перегони', 'Онлайн'},
    },
    'beamng drive': {
        'genre': 'Перегони',
        'release': '2015-05-29',
        'price_label': '449 грн',
        'peak_in_game': 22_000,
        'filter_genres': {'Перегони', 'Симулятор'},
    },
    'euro truck simulator 2': {
        'genre': 'Симулятор',
        'release': '2012-10-12',
        'price_label': '100 грн',
        'peak_in_game': 33_101,
        'filter_genres': {'Симулятор', 'Перегони'},
    },
}

MANUAL_GAME_OVERRIDES.update({
    'fallout new vegas': {'genre': 'RPG', 'release': '2010-10-19'},
    'age of empires iv anniversary edition': {'genre': 'Стратегія', 'release': '2021-10-28'},
    'street fighter v': {'genre': 'Екшен', 'release': '2016-02-16'},
    'tekken 7': {'genre': 'Екшен', 'release': '2017-06-01'},
    'mortal kombat 11': {'genre': 'Екшен', 'release': '2019-04-23'},
    'star wars jedi fallen order': {'genre': 'Action RPG', 'release': '2019-11-15'},
    'star wars jedi survivor': {'genre': 'Action RPG', 'release': '2023-04-28'},
    'dishonored': {'genre': 'Екшен', 'release': '2012-10-08'},
    'assassin s creed iv black flag': {'genre': 'Екшен', 'release': '2013-11-19'},
    'lego star wars the skywalker saga': {'genre': 'Пригоди', 'release': '2022-04-05'},
    'assassin s creed brotherhood': {'genre': 'Екшен', 'release': '2011-03-17'},
    'mortal kombat komplete edition': {'genre': 'Екшен', 'release': '2013-07-03'},
    'metal gear solid v ground zeroes': {'genre': 'Екшен', 'release': '2014-12-18'},
    'resident evil revelations': {'genre': 'Хорор', 'release': '2013-05-20'},
    'stranger of paradise final fantasy origin': {'genre': 'Action RPG', 'release': '2023-04-06'},
    'persona 5 strikers': {'genre': 'Action RPG', 'release': '2021-02-23'},
    'final fantasy vii': {'genre': 'RPG', 'release': '2013-07-04'},
    'sniper elite v2': {'genre': 'Шутер', 'release': '2012-05-03'},
    'call of duty ghosts': {'genre': 'Шутер', 'release': '2013-11-05'},
    'call of duty infinite warfare': {'genre': 'Шутер', 'release': '2016-11-04'},
    'nba 2k21': {'genre': 'Спорт', 'release': '2020-09-04'},
    'warhammer 40 000 dawn of war ii retribution': {'genre': 'Стратегія', 'release': '2011-03-01'},
    'warhammer 40 000 dawn of war iii': {'genre': 'Стратегія', 'release': '2017-04-27'},
    'battlefield 3': {'genre': 'Шутер', 'release': '2011-10-28'},
    'nba 2k19': {'genre': 'Спорт', 'release': '2018-09-11'},
    'star wars the force unleashed ultimate sith edition': {'genre': 'Екшен', 'release': '2009-12-15'},
    'alan wake s american nightmare': {'genre': 'Хорор', 'release': '2012-05-22'},
    'anno 117 pax romana': {'genre': 'Стратегія', 'release': '2025-11-13'},
    'a total war saga troy': {'genre': 'Стратегія', 'release': '2021-09-02'},
    'age of empires definitive edition': {'genre': 'Стратегія', 'release': '2019-08-19'},
    'a total war saga thrones of britannia': {'genre': 'Стратегія', 'release': '2018-05-03'},
    'anno 1404 history edition': {'genre': 'Стратегія', 'release': '2020-06-25'},
    'anno 1701 history edition': {'genre': 'Стратегія', 'release': '2020-06-25'},
    'anno 1602 history edition': {'genre': 'Стратегія', 'release': '2020-06-25'},
    'anno 1503 history edition': {'genre': 'Стратегія', 'release': '2020-06-25'},
})

EXTRA_FILTER_GENRES.update({
    'tbh task bar hero': {'\u0406\u043d\u0434\u0456'},
    'bongo cat': {'\u0406\u043d\u0434\u0456'},
    'the binding of isaac rebirth': {'\u0406\u043d\u0434\u0456', 'Roguelike'},
    'wallpaper engine': {'\u0406\u043d\u0434\u0456'},
    'rust': {'\u0406\u043d\u0434\u0456', '\u0412\u0438\u0436\u0438\u0432\u0430\u043d\u043d\u044f', '\u041e\u043d\u043b\u0430\u0439\u043d'},
    'meccha chameleon': {'\u0406\u043d\u0434\u0456', '\u041a\u043e\u043e\u043f\u0435\u0440\u0430\u0442\u0438\u0432', '\u041e\u043d\u043b\u0430\u0439\u043d'},
    'slay the spire 2': {'\u0406\u043d\u0434\u0456', 'Roguelike'},
    'stardew valley': {'\u0406\u043d\u0434\u0456', '\u0421\u0438\u043c\u0443\u043b\u044f\u0442\u043e\u0440'},
    'don t starve together': {'\u0406\u043d\u0434\u0456', '\u0412\u0438\u0436\u0438\u0432\u0430\u043d\u043d\u044f', '\u041a\u043e\u043e\u043f\u0435\u0440\u0430\u0442\u0438\u0432'},
    'geometry dash': {'\u0406\u043d\u0434\u0456'},
    'crosshair x': {'\u0406\u043d\u0434\u0456'},
    'palworld': {'\u0406\u043d\u0434\u0456', '\u0412\u0438\u0436\u0438\u0432\u0430\u043d\u043d\u044f', '\u041a\u043e\u043e\u043f\u0435\u0440\u0430\u0442\u0438\u0432'},
    'terraria': {'\u0406\u043d\u0434\u0456', '\u041f\u0456\u0441\u043e\u0447\u043d\u0438\u0446\u044f', '\u041a\u043e\u043e\u043f\u0435\u0440\u0430\u0442\u0438\u0432'},
    'euro truck simulator 2': {'\u0406\u043d\u0434\u0456', '\u0421\u0438\u043c\u0443\u043b\u044f\u0442\u043e\u0440'},
    'tmodloader': {'\u0406\u043d\u0434\u0456'},
    'dave the diver': {'\u0406\u043d\u0434\u0456', '\u041f\u0440\u0438\u0433\u043e\u0434\u0438'},
    'rimworld': {'\u0406\u043d\u0434\u0456', '\u0421\u0442\u0440\u0430\u0442\u0435\u0433\u0456\u044f', '\u0421\u0438\u043c\u0443\u043b\u044f\u0442\u043e\u0440'},
    'garry s mod': {'\u0406\u043d\u0434\u0456', '\u041f\u0456\u0441\u043e\u0447\u043d\u0438\u0446\u044f'},
    'project zomboid': {'\u0406\u043d\u0434\u0456', '\u0412\u0438\u0436\u0438\u0432\u0430\u043d\u043d\u044f'},
    'the scroll of taiwu beyond the dome': {'\u0406\u043d\u0434\u0456', 'RPG'},
    'ark survival evolved': {'\u0406\u043d\u0434\u0456', '\u0412\u0438\u0436\u0438\u0432\u0430\u043d\u043d\u044f', '\u041a\u043e\u043e\u043f\u0435\u0440\u0430\u0442\u0438\u0432'},
    'satisfactory': {'\u0406\u043d\u0434\u0456', '\u0421\u0438\u043c\u0443\u043b\u044f\u0442\u043e\u0440'},
    'oxygen not included': {'\u0406\u043d\u0434\u0456', '\u0421\u0438\u043c\u0443\u043b\u044f\u0442\u043e\u0440'},
    'factorio': {'\u0406\u043d\u0434\u0456', '\u0421\u0442\u0440\u0430\u0442\u0435\u0433\u0456\u044f'},
    'unturned': {'\u0406\u043d\u0434\u0456', '\u041f\u0456\u0441\u043e\u0447\u043d\u0438\u0446\u044f', '\u041a\u043e\u043e\u043f\u0435\u0440\u0430\u0442\u0438\u0432', '\u041e\u043d\u043b\u0430\u0439\u043d'},
    'vtube studio': {'\u0406\u043d\u0434\u0456'},
})

EXTRA_FILTER_GENRES.update({
    'r e p o': {'\u041a\u043e\u043e\u043f\u0435\u0440\u0430\u0442\u0438\u0432', '\u041e\u043d\u043b\u0430\u0439\u043d', '\u0425\u043e\u0440\u043e\u0440'},
    'repo': {'\u041a\u043e\u043e\u043f\u0435\u0440\u0430\u0442\u0438\u0432', '\u041e\u043d\u043b\u0430\u0439\u043d', '\u0425\u043e\u0440\u043e\u0440'},
    'peak': {'\u041a\u043e\u043e\u043f\u0435\u0440\u0430\u0442\u0438\u0432', '\u041e\u043d\u043b\u0430\u0439\u043d', '\u041f\u0440\u0438\u0433\u043e\u0434\u0438'},
})

KEYWORD_FILTER_RULES = [
    ('Хорор', (
        'horror', 'terror', 'nightmare', 'haunt', 'haunted', 'demon',
        'zombie', 'undead', 'evil', 'scary', 'fear', 'slender', 'scp',
        'resident evil', 'silent hill', 'outlast', 'amnesia', 'fnaf',
        'blood', 'dark descent', 'cursed', 'ward', 'infection', 'clinic',
        'deadly', 'obsession', 'crypt', 'vampire',
    )),
    ('Стратегія', (
        'strategy', 'strategic', 'tactics', 'tactical', 'rts', 'turn based',
        'turn-based', '4x', 'grand strategy', 'tower defense', 'defense',
        'civilization', 'total war', 'command conquer', 'age of empires',
        'kingdom', 'dynasty', 'empire', 'empires', 'king', 'queen',
        'map', 'conquer', 'conquest', 'control', 'commander', 'command',
        'wars', 'warfare', 'battle simulator',
    )),
    ('Кооператив', (
        'co op', 'co-op', 'coop', 'cooperative', 'online co op', 'local co op',
        'multiplayer co', 'party', 'team up', 'friends', 'duo',
    )),
    ('Виживання', (
        'survival', 'survive', 'craft', 'crafting', 'sandbox survival',
        'base building', 'zombie survival', 'post apocalyptic', 'apocalypse',
        'mining', 'mine', 'lumberjack', 'nuclear', 'wasteland',
    )),
    ('Шутер', (
        'shooter', 'fps', 'third person shooter', 'first person shooter',
        'gun', 'guns', 'sniper', 'counter strike', 'battlefield', 'call of duty',
    )),
    ('Батл-рояль', (
        'battle royale', 'battlegrounds', 'warzone', 'apex legends', 'fortnite',
        'last man standing',
    )),
    ('RPG', (
        'rpg', 'role playing', 'role-playing', 'jrpg', 'crpg', 'dungeon crawler',
        'character progression', 'party based',
        'dungeon', 'necromancer', 'wizard', 'mage', 'sorcerer', 'heroes',
        'hero', 'quest', 'fantasy', 'dragon', 'knight',
    )),
    ('Action RPG', (
        'action rpg', 'soulslike', 'souls-like', 'hack and slash',
        'hack-and-slash',
    )),
    ('Інді', (
        'indie', 'pixel', 'metroidvania', 'platformer', 'roguelike',
        'rogue like', 'roguelite', 'rogue-lite',
        'bitvania', 'tiny', 'nano',
    )),
    ('Перегони', (
        'racing', 'rally', 'drift', 'driving simulator', 'drift racing',
        'motorsport', 'motorcycle racing', 'formula 1', 'formula racing',
        'nascar', 'wrc', 'kart racing', 'offroad racing', 'racer simulator',
    )),
    ('Головоломка', (
        'puzzle', 'hidden object', 'escape room', 'logic', 'match 3',
        'match-3', 'sokoban', 'brain',
        'maze', 'nonogram', 'blocks', 'block', 'dice', 'fill',
        'button', 'balance',
    )),
    ('Симулятор', (
        'simulator', 'simulation', 'sim ', 'manager', 'management',
        'tycoon', 'farming', 'farm', 'flight', 'train simulator',
        'cozy', 'clicker', 'idle', 'delivery', 'factory', 'shop',
        'cooking', 'food', 'restaurant', 'truck simulator',
    )),
    ('Спорт', (
        'sport', 'football', 'soccer', 'basketball', 'tennis', 'golf',
        'hockey', 'baseball', 'skate', 'boxing', 'wrestling',
        'fishing',
    )),
    ('MOBA', (
        'moba', 'dota', 'league of legends', 'arena of valor',
    )),
    ('Пісочниця', (
        'sandbox', 'open world sandbox', 'building', 'build', 'minecraft',
    )),
    ('Пригоди', (
        'adventure', 'story rich', 'narrative', 'exploration', 'detective',
        'mystery', 'walking simulator',
        'treasure', 'pirate', 'explorer', 'lost', 'ferryman', 'trial',
        'journey', 'road trip', 'atlantis', 'spirit rider',
    )),
    ('PvP', (
        'pvp', 'player versus player', 'competitive', 'ranked',
    )),
    ('Онлайн', (
        'online', 'mmo', 'mmorpg', 'massively multiplayer', 'multiplayer',
    )),
]

@lru_cache(maxsize=200000)
def repair_text(value):
    if not isinstance(value, str):
        return value
    if not any(marker in value for marker in ('Ð', 'Ñ', 'â')):
        return value
    try:
        return value.encode('cp1252').decode('utf-8')
    except UnicodeError:
        return value


def game_key(game):
    steam_id = game.get('steam_id')
    if steam_id:
        return f"steam:{steam_id}"
    return f"name:{canonical_game_name(game.get('game_name') or '')}"


STATIC_GAMES_DIR = os.path.join(os.path.dirname(__file__), 'public', 'games')
LOCAL_GAME_IMAGE_PREFIXES = (
    'steam-cover',
    'charts',
    'curated',
    'extra',
    'more',
    'steam',
)


def is_fallback_image(image):
    text = str(image or '').lower()
    return not text or 'game-cover-fallback' in text or 'steam image' in text


def is_handpicked_static_image(image):
    text = str(image or '')
    return (
        text.startswith('/static/games/game-')
        or text.startswith('/static/games/article-')
        or text.startswith('/static/games/category-')
        or text.startswith('/static/games/minecraft-')
    )


@lru_cache(maxsize=1)
def local_game_images_by_id():
    priority = {prefix: index for index, prefix in enumerate(LOCAL_GAME_IMAGE_PREFIXES)}
    indexed = {}
    try:
        filenames = os.listdir(STATIC_GAMES_DIR)
    except OSError:
        return {}

    for filename in filenames:
        stem, extension = os.path.splitext(filename)
        if extension.lower() not in {'.jpg', '.jpeg', '.png', '.webp'}:
            continue
        for prefix in LOCAL_GAME_IMAGE_PREFIXES:
            marker = f'{prefix}-'
            if not stem.startswith(marker):
                continue
            steam_id = stem[len(marker):]
            if not steam_id:
                continue
            candidate = (priority[prefix], f'/static/games/{filename}')
            current = indexed.get(steam_id)
            if current is None or candidate[0] < current[0]:
                indexed[steam_id] = candidate
            break
    return {steam_id: path for steam_id, (_, path) in indexed.items()}


def local_game_image_path(steam_id):
    if not steam_id:
        return ''
    return local_game_images_by_id().get(str(steam_id), '')


def steam_capsule_image(steam_id):
    if not steam_id:
        return ''
    steam_id = str(steam_id).strip()
    if not steam_id.isdigit():
        return ''
    return f'https://cdn.akamai.steamstatic.com/steam/apps/{steam_id}/capsule_616x353.jpg'


def best_game_image(game, fallback=''):
    image = str(game.get('image') or '')
    if is_handpicked_static_image(image):
        return image

    local_image = local_game_image_path(game.get('steam_id'))
    if local_image:
        return local_image

    if image and not is_fallback_image(image):
        return image
    steam_image = steam_capsule_image(game.get('steam_id'))
    if steam_image:
        return steam_image
    return str(fallback or image or '')


@lru_cache(maxsize=20000)
def canonical_game_name(name):
    cleaned = repair_text(name).casefold()
    cleaned = cleaned.replace('™', '').replace('®', '').replace('©', '')
    cleaned = ''.join(
        char if char.isalnum() or char.isspace() else ' '
        for char in cleaned
    )
    canonical = ' '.join(cleaned.split())
    aliases = {
        'counter strike global offensive': 'counter strike 2',
    }
    return aliases.get(canonical, canonical)


NORMALIZED_KEYWORD_FILTER_RULES = [
    (
        genre,
        tuple(
            canonical_game_name(keyword)
            for keyword in keywords
            if canonical_game_name(keyword)
        ),
    )
    for genre, keywords in KEYWORD_FILTER_RULES
]

TRUSTED_GENRE_GAMES = {
    canonical_game_name(name): genre
    for name, genre in TRUSTED_GENRE_GAMES.items()
}
FREE_TO_PLAY_GAMES = {
    canonical_game_name(name)
    for name in FREE_TO_PLAY_GAMES
}
EXTRA_FILTER_GENRES = {
    canonical_game_name(name): genres
    for name, genres in EXTRA_FILTER_GENRES.items()
}
AAA_FILTER_GAMES = {
    canonical_game_name(name)
    for name in AAA_FILTER_GAMES
}
NON_AAA_FILTER_GAMES = {
    canonical_game_name(name)
    for name in NON_AAA_FILTER_GAMES
}
POPULARITY_BOOSTS = {
    canonical_game_name(name): score
    for name, score in POPULARITY_BOOSTS.items()
}
POPULARITY_PENALTIES = {
    canonical_game_name(name): score
    for name, score in POPULARITY_PENALTIES.items()
}
ACTIVITY_CAPS = {
    canonical_game_name(name): cap
    for name, cap in ACTIVITY_CAPS.items()
}
STEAMDB_CURRENT_PLAYERS = {
    canonical_game_name(name): count
    for name, count in STEAMDB_CURRENT_PLAYERS.items()
}
MANUAL_GAME_OVERRIDES = {
    canonical_game_name(name): data
    for name, data in MANUAL_GAME_OVERRIDES.items()
}
FILTER_EXCLUSION_KEYWORDS = {
    genre: tuple(
        canonical_game_name(keyword)
        for keyword in keywords
        if canonical_game_name(keyword)
    )
    for genre, keywords in FILTER_EXCLUSION_KEYWORDS.items()
}
FILTER_EXACT_EXCLUSIONS = {
    genre: {
        canonical_game_name(name)
        for name in names
        if canonical_game_name(name)
    }
    for genre, names in FILTER_EXACT_EXCLUSIONS.items()
}

STRICT_GENRE_OVERRIDES = {
    'counter strike source': 'Шутер',
    'counter strike 2': 'Шутер',
    'counter strike global offensive': 'Шутер',
    'half life': 'Шутер',
    'half life 2': 'Шутер',
    'half life 2 lost coast': 'Шутер',
    'team fortress 2': 'Шутер',
    'arma 3': 'Шутер',
    'fall guys ultimate knockout': 'Батл-рояль',
    'fall guys': 'Батл-рояль',
    'unturned': 'Виживання',
    'doki doki literature club': 'Інді',
    'doki doki literature club plus': 'Інді',
    'heroes of might and magic olden era': 'Стратегія',
    'everything is crab the animal evolution roguelite': 'Інді',
    'r e p o': 'Хорор',
    'repo': 'Хорор',
    'peak': 'Інді',
    '007 first light': 'Пригоди',
    'grand theft auto iv complete edition': 'Екшен',
    'grand theft auto iv the complete edition': 'Екшен',
    'grand theft auto v': 'Екшен',
    'grand theft auto v legacy': 'Екшен',
    'black myth wukong': 'Action RPG',
    'elden ring': 'Action RPG',
    'forza horizon 6': 'Перегони',
    'forza horizon 5': 'Перегони',
}
TRUSTED_GENRE_GAMES.update({
    canonical_game_name(name): genre
    for name, genre in STRICT_GENRE_OVERRIDES.items()
})

NON_AAA_FILTER_GAMES.update({
    canonical_game_name(name)
    for name in {
        'counter strike source', 'counter strike 2', 'counter strike global offensive',
        'half life', 'half life 2', 'half life 2 lost coast',
        'team fortress 2', 'arma 3', 'fall guys',
        'fall guys ultimate knockout', 'unturned', 'doki doki literature club',
        'doki doki literature club plus', 'terraria', 'stardew valley', 'hades',
        'hades ii', 'hollow knight', 'garry s mod', 'rust', 'pubg battlegrounds',
        'apex legends', 'dota 2', 'everything is crab the animal evolution roguelite',
        'heroes of might and magic olden era',
    }
})
AAA_FILTER_GAMES.update({
    canonical_game_name(name)
    for name in {
        '007 first light', 'black myth wukong', 'grand theft auto iv complete edition',
        'grand theft auto v', 'grand theft auto v legacy', 'forza horizon 5',
        'forza horizon 6', 'cyberpunk 2077', 'red dead redemption 2', 'elden ring',
        'the witcher 3 wild hunt', 'dark souls iii', 'sekiro shadows die twice goty edition',
        'metal gear solid master collection vol 2', 'assassin s creed black flag resynced',
        'star wars zero company', 'mafia the old country', 'battlefield 6',
    }
})

EXACT_FILTER_GENRES = {
    canonical_game_name(name): set(genres)
    for name, genres in {
        'counter strike source': {'Шутер', 'Онлайн', 'PvP'},
        'counter strike 2': {'Шутер', 'Онлайн', 'PvP'},
        'half life': {'Шутер'},
        'half life 2': {'Шутер'},
        'half life 2 lost coast': {'Шутер'},
        'team fortress 2': {'Шутер', 'Онлайн', 'PvP'},
        'arma 3': {'Шутер', 'Симулятор', 'Кооператив', 'Онлайн'},
        'fall guys ultimate knockout': {'Батл-рояль', 'Кооператив', 'Онлайн', 'PvP'},
        'fall guys': {'Батл-рояль', 'Кооператив', 'Онлайн', 'PvP'},
        'unturned': {'Виживання', 'Пісочниця', 'Кооператив', 'Онлайн', 'Інді'},
        'doki doki literature club': {'Інді', 'Пригоди'},
        'heroes of might and magic olden era': {'Стратегія', 'RPG'},
        'everything is crab the animal evolution roguelite': {'Інді', 'Roguelike'},
        'r e p o': {'Хорор', 'Кооператив', 'Онлайн', 'Інді'},
        'repo': {'Хорор', 'Кооператив', 'Онлайн', 'Інді'},
        'peak': {'Інді', 'Кооператив', 'Онлайн'},
        '007 first light': {'AAA', 'Пригоди'},
        'black myth wukong': {'AAA', 'Action RPG'},
        'elden ring': {'AAA', 'Action RPG', 'RPG'},
        'grand theft auto iv complete edition': {'AAA', 'Екшен'},
        'grand theft auto iv the complete edition': {'AAA', 'Екшен'},
        'grand theft auto v': {'AAA', 'Екшен', 'Онлайн'},
        'grand theft auto v legacy': {'AAA', 'Екшен', 'Онлайн'},
        'forza horizon 6': {'AAA', 'Перегони'},
        'forza horizon 5': {'AAA', 'Перегони', 'Онлайн'},
    }.items()
}

STEAMDB_CURRENT_PLAYERS.update({
    canonical_game_name('forza horizon 6'): 0,
    canonical_game_name('forza horizon 5'): 15_754,
    canonical_game_name('forza horizon 4'): 8_600,
    canonical_game_name('007 first light'): 0,
    canonical_game_name('everything is crab the animal evolution roguelite'): 1_200,
    canonical_game_name('heroes of might and magic olden era'): 4_200,
    canonical_game_name('r e p o'): 94_560,
    canonical_game_name('repo'): 94_560,
    canonical_game_name('peak'): 35_000,
    canonical_game_name('unturned'): 14_046,
})
POPULARITY_BOOSTS.update({
    canonical_game_name('r e p o'): 55_000_000,
    canonical_game_name('repo'): 55_000_000,
    canonical_game_name('peak'): 24_000_000,
})
POPULARITY_PENALTIES.update({
    canonical_game_name('forza horizon 6'): 8_000_000,
    canonical_game_name('everything is crab the animal evolution roguelite'): 20_000_000,
    canonical_game_name('heroes of might and magic olden era'): 12_000_000,
    canonical_game_name('unturned'): 4_000_000,
})
ACTIVITY_CAPS.update({
    canonical_game_name('forza horizon 6'): 0,
    canonical_game_name('tbh task bar hero'): 22_000,
    canonical_game_name('bongo cat'): 18_000,
    canonical_game_name('wallpaper engine'): 18_000,
    canonical_game_name('crosshair x'): 8_000,
    canonical_game_name('everything is crab the animal evolution roguelite'): 1_500,
    canonical_game_name('heroes of might and magic olden era'): 4_200,
})
MANUAL_GAME_OVERRIDES.update({
    canonical_game_name('grand theft auto iv complete edition'): {
        'genre': 'Екшен',
        'release': '2008-12-03',
        'steam_release': '2020-03-24',
        'price_label': '128 грн',
        'filter_genres': {'AAA', 'Екшен'},
    },
    canonical_game_name('grand theft auto iv the complete edition'): {
        'genre': 'Екшен',
        'release': '2008-12-03',
        'steam_release': '2020-03-24',
        'price_label': '128 грн',
        'filter_genres': {'AAA', 'Екшен'},
    },
    canonical_game_name('forza horizon 6'): {
        'genre': 'Перегони',
        'release': '2026-10-06',
        'price_label': '2299 грн',
        'peak_in_game': 0,
        'filter_genres': {'AAA', 'Перегони'},
    },
    canonical_game_name('forza horizon 5'): {
        'genre': 'Перегони',
        'release': '2021-11-08',
        'price_label': '599 грн',
        'peak_in_game': 15_754,
        'filter_genres': {'AAA', 'Перегони', 'Онлайн'},
    },
    canonical_game_name('007 first light'): {
        'genre': 'Пригоди',
        'release': '2026-05-26',
        'price_label': '1599 грн',
        'peak_in_game': 0,
        'filter_genres': {'AAA', 'Пригоди'},
    },
})


def apply_curated_game_fix(
    name,
    genre,
    filters=(),
    release=None,
    price_label=None,
    rating=None,
    current_players=None,
    steam_id=None,
):
    key = canonical_game_name(name)
    fixed_filters = set(filters or ())
    fixed_filters.add(genre)

    TRUSTED_GENRE_GAMES[key] = genre
    EXACT_FILTER_GENRES[key] = fixed_filters
    if steam_id:
        STEAM_ID_OVERRIDES[key] = steam_id
    if current_players is not None:
        STEAMDB_CURRENT_PLAYERS[key] = int(current_players)

    if 'AAA' in fixed_filters:
        AAA_FILTER_GAMES.add(key)
        NON_AAA_FILTER_GAMES.discard(key)
    else:
        NON_AAA_FILTER_GAMES.add(key)
        AAA_FILTER_GAMES.discard(key)

    manual = MANUAL_GAME_OVERRIDES.setdefault(key, {})
    manual['genre'] = genre
    manual['filter_genres'] = fixed_filters
    if release:
        manual['release'] = release
    if price_label is not None:
        manual['price_label'] = price_label
    if rating is not None:
        manual['rating'] = rating
    if current_players is not None:
        manual['peak_in_game'] = int(current_players)


for curated_game in (
    # SteamDB-style activity anchors: these make "popular" sort feel sane.
    ('Counter-Strike 2', 'Шутер', {'Онлайн', 'PvP'}, '2023-09-27', '0 грн', 8.7, 838_145, 730),
    ('Dota 2', 'MOBA', {'Онлайн', 'PvP'}, '2013-07-09', '0 грн', 8.8, 491_358, 570),
    ('PUBG: BATTLEGROUNDS', 'Батл-рояль', {'Онлайн', 'PvP'}, '2017-12-21', '0 грн', 7.8, 433_663, 578080),
    ('Apex Legends', 'Батл-рояль', {'Шутер', 'Онлайн', 'PvP'}, '2020-11-04', '0 грн', 8.3, 125_707, 1172470),
    ('Delta Force', 'Шутер', {'Онлайн', 'PvP'}, '2024-12-04', '0 грн', 8.1, 104_308, 2507950),
    ('Tom Clancy\'s Rainbow Six Siege', 'Шутер', {'Онлайн', 'PvP'}, '2015-12-01', '399 грн', 8.4, 81_259, 359550),
    ('Team Fortress 2', 'Шутер', {'Онлайн', 'PvP'}, '2007-10-10', '0 грн', 9.0, 50_937, 440),
    ('Counter-Strike: Source', 'Шутер', {'Онлайн', 'PvP'}, '2004-11-01', '45 грн', 9.6, 8_500, 240),
    ('Half-Life', 'Шутер', set(), '1998-11-19', '33 грн', 9.7, 2_200, 70),
    ('Half-Life 2', 'Шутер', set(), '2004-11-16', '33 грн', 9.7, 4_500, 220),
    ('Arma 3', 'Шутер', {'Симулятор', 'Кооператив', 'Онлайн'}, '2013-09-12', '224 грн', 9.0, 12_000, 107410),

    # Indie and smaller studio projects should not leak into AAA.
    ('TBH: Task Bar Hero', 'Інді', set(), '2026-06-18', '0 грн', None, 472_839, None),
    ('Bongo Cat', 'Інді', set(), '2025-03-05', '0 грн', None, 164_604, None),
    ('The Binding of Isaac: Rebirth', 'Інді', {'Roguelike'}, '2014-11-04', '279 грн', 9.5, 116_854, 250900),
    ('Wallpaper Engine', 'Інді', {'Симулятор'}, '2018-11-16', '100 грн', 9.6, 107_569, 431960),
    ('Rust', 'Виживання', {'Інді', 'Онлайн', 'Кооператив'}, '2018-02-08', '799 грн', 8.7, 101_826, 252490),
    ('R.E.P.O.', 'Хорор', {'Інді', 'Кооператив', 'Онлайн'}, '2025-02-26', '299 грн', 9.0, 94_560, None),
    ('MECCHA CHAMELEON', 'Інді', {'Кооператив', 'Онлайн'}, '2026-06-06', '0 грн', None, 76_773, None),
    ('Slay the Spire 2', 'Інді', {'Roguelike'}, '2026-03-01', '599 грн', None, 74_441, None),
    ('Stardew Valley', 'Інді', {'Симулятор', 'Кооператив'}, '2016-02-26', '279 грн', 9.7, 74_000, 413150),
    ('Don\'t Starve Together', 'Виживання', {'Інді', 'Кооператив', 'Онлайн'}, '2016-04-21', '145 грн', 9.5, 60_364, 322330),
    ('Geometry Dash', 'Інді', set(), '2014-12-22', '99 грн', 9.3, 46_420, 322170),
    ('PEAK', 'Інді', {'Кооператив', 'Онлайн'}, '2025-06-16', '299 грн', None, 35_000, None),
    ('Terraria', 'Інді', {'Пісочниця', 'Кооператив'}, '2011-05-16', '112 грн', 9.7, 33_488, 105600),
    ('tModLoader', 'Інді', {'Пісочниця'}, '2020-05-16', '0 грн', 9.4, 29_184, 1281930),
    ('DAVE THE DIVER', 'Інді', {'Пригоди'}, '2023-06-28', '499 грн', 9.4, 29_176, 1868140),
    ('RimWorld', 'Симулятор', {'Інді', 'Стратегія'}, '2018-10-17', '629 грн', 9.6, 27_998, 294100),
    ('Garry\'s Mod', 'Пісочниця', {'Інді', 'Кооператив'}, '2006-11-29', '225 грн', 9.7, 22_744, 4000),
    ('Project Zomboid', 'Виживання', {'Інді', 'Хорор', 'Кооператив'}, '2013-11-08', '279 грн', 9.4, 22_315, 108600),
    ('Satisfactory', 'Симулятор', {'Кооператив'}, '2024-09-10', '699 грн', 9.2, 16_083, 526870),
    ('Oxygen Not Included', 'Симулятор', {'Інді', 'Стратегія'}, '2019-07-30', '279 грн', 9.3, 15_267, 457140),
    ('Factorio', 'Стратегія', {'Інді', 'Симулятор'}, '2020-08-14', '999 грн', 9.6, 15_133, 427520),
    ('Unturned', 'Виживання', {'Інді', 'Пісочниця', 'Кооператив', 'Онлайн'}, '2017-07-07', '0 грн', 9.1, 14_046, 304930),
    ('Doki Doki Literature Club!', 'Інді', {'Пригоди'}, '2017-10-06', '0 грн', 9.6, 3_000, 698780),
    ('Castle Crashers', 'Екшен', {'Інді', 'Кооператив'}, '2012-09-26', '22 грн', 9.6, 8_000, 204360),
    ('Crab Game', 'Екшен', {'Інді', 'Онлайн', 'PvP'}, '2021-10-29', '0 грн', 9.2, 5_000, 1782210),
    ('Everything is Crab: The Animal Evolution Roguelite', 'Інді', {'Roguelike'}, '2026-05-08', '202 грн', None, 1_200, None),

    # AAA / big publisher games: keep them in AAA only when it is justified.
    ('007 First Light', 'Пригоди', {'AAA'}, '2026-05-26', '1599 грн', None, 0, None),
    ('Grand Theft Auto IV: Complete Edition', 'Екшен', {'AAA'}, '2008-12-03', '128 грн', 8.2, 2_000, 12210),
    ('Grand Theft Auto IV: The Complete Edition', 'Екшен', {'AAA'}, '2008-12-03', '128 грн', 8.2, 2_000, 12210),
    ('Grand Theft Auto V Legacy', 'Екшен', {'AAA', 'Онлайн'}, '2015-04-14', '599 грн', 9.2, 98_540, 271590),
    ('Grand Theft Auto V', 'Екшен', {'AAA', 'Онлайн'}, '2015-04-14', '599 грн', 9.2, 98_540, 271590),
    ('Black Myth: Wukong', 'Action RPG', {'AAA', 'RPG'}, '2024-08-19', '1699 грн', 9.7, 40_000, 2358720),
    ('Elden Ring', 'Action RPG', {'AAA', 'RPG'}, '2022-02-24', '1799 грн', 9.4, 35_000, 1245620),
    ('Cyberpunk 2077', 'RPG', {'AAA', 'Екшен'}, '2020-12-10', '999 грн', 9.1, 32_000, 1091500),
    ('Baldur\'s Gate 3', 'RPG', {'AAA', 'Кооператив'}, '2023-08-03', '1199 грн', 9.6, 28_000, 1086940),
    ('Red Dead Redemption 2', 'Пригоди', {'AAA', 'Екшен'}, '2019-12-05', '999 грн', 9.6, 31_000, 1174180),
    ('The Witcher 3: Wild Hunt', 'RPG', {'AAA', 'Action RPG'}, '2015-05-18', '349 грн', 9.7, 18_000, 292030),
    ('DARK SOULS III', 'Action RPG', {'AAA', 'RPG'}, '2016-04-11', '990 грн', 9.4, 12_000, 374320),
    ('Sekiro: Shadows Die Twice - GOTY Edition', 'Action RPG', {'AAA'}, '2019-03-21', '1017 грн', 9.5, 15_000, 814380),
    ('Halo: The Master Chief Collection', 'Шутер', {'AAA', 'Кооператив', 'Онлайн'}, '2019-12-03', '1399 грн', 9.2, 9_000, 976730),
    ('Marvel Rivals', 'Шутер', {'AAA', 'Онлайн', 'PvP'}, '2024-12-06', '0 грн', 8.3, 79_929, 2767030),
    ('Battlefield 6', 'Шутер', {'AAA', 'Онлайн', 'PvP'}, '2025-10-10', '2299 грн', 8.6, 46_646, None),
    ('Call of Duty', 'Шутер', {'AAA', 'Онлайн', 'PvP'}, '2022-10-28', '0 грн', 7.8, 38_066, 1938090),
    ('Helldivers 2', 'Шутер', {'AAA', 'Кооператив', 'Онлайн'}, '2024-02-08', '999 грн', 8.8, 40_261, 553850),
    ('God of War', 'Екшен', {'AAA', 'Пригоди'}, '2022-01-14', '1199 грн', 9.5, 8_000, 1593500),
    ('Marvel\'s Spider-Man Remastered', 'Екшен', {'AAA', 'Пригоди'}, '2022-08-12', '1699 грн', 9.3, 7_000, 1817070),
    ('Hogwarts Legacy', 'Action RPG', {'AAA', 'RPG'}, '2023-02-10', '1499 грн', 8.9, 12_000, 990080),
    ('Grand Theft Auto V Enhanced', 'Екшен', {'AAA', 'Онлайн'}, '2025-03-04', '599 грн', 9.0, 98_540, 3240220),
    ('Monster Hunter Wilds', 'Action RPG', {'AAA', 'Кооператив'}, '2025-02-28', '1999 грн', 8.6, 22_000, 2246340),
    ('Monster Hunter: World', 'Action RPG', {'AAA', 'Кооператив'}, '2018-08-09', '599 грн', 9.1, 30_000, 582010),
    ('Monster Hunter Rise', 'Action RPG', {'AAA', 'Кооператив'}, '2022-01-12', '599 грн', 8.8, 12_000, 1446780),
    ('Final Fantasy VII Remake Intergrade', 'RPG', {'AAA', 'Action RPG'}, '2022-06-17', '1899 грн', 8.8, 7_000, 1462040),
    ('FINAL FANTASY XIV Online', 'RPG', {'AAA', 'Онлайн'}, '2014-02-18', '312 грн', 8.7, 25_000, 39210),
    ('Mafia: The Old Country', 'Екшен', {'AAA', 'Пригоди'}, '2025-08-08', '1599 грн', 8.6, 7_500, None),
    ('Star Wars Zero Company', 'Стратегія', {'AAA'}, '2026-08-27', '1599 грн', None, 0, None),
    ('METAL GEAR SOLID: MASTER COLLECTION Vol.2', 'Екшен', {'AAA'}, '2026-08-27', '2099 грн', None, 0, None),
    ('Assassin\'s Creed Black Flag Resynced', 'Екшен', {'AAA', 'Пригоди'}, '2026-07-09', '1799 грн', None, 0, None),

    # Other visible genre anchors.
    ('Dead by Daylight', 'Хорор', {'Кооператив', 'Онлайн', 'PvP'}, '2016-06-14', '419 грн', 8.4, 35_000, 381210),
    ('Warframe', 'Action RPG', {'Шутер', 'Онлайн', 'Кооператив'}, '2013-03-25', '0 грн', 8.8, 72_659, 230410),
    ('War Thunder', 'Симулятор', {'Шутер', 'Онлайн', 'PvP'}, '2013-08-15', '0 грн', 8.1, 88_336, 236390),
    ('Path of Exile', 'Action RPG', {'RPG', 'Онлайн'}, '2013-10-23', '0 грн', 9.0, 18_000, 238960),
    ('Path of Exile 2', 'Action RPG', {'RPG', 'Онлайн'}, '2024-12-06', '0 грн', 8.9, 45_000, 2694490),
    ('Left 4 Dead 2', 'Шутер', {'Хорор', 'Кооператив', 'Онлайн'}, '2009-11-17', '33 грн', 9.7, 33_062, 550),
    ('New World: Aeternum', 'RPG', {'Action RPG', 'Онлайн'}, '2021-09-28', '1499 грн', 7.6, 9_000, 1063730),
    ('BattleBit Remastered', 'Шутер', {'Інді', 'Онлайн', 'PvP'}, '2023-06-15', '410 грн', 9.1, 8_000, 671860),
    ('FOR HONOR', 'Екшен', {'Онлайн', 'PvP'}, '2017-02-13', '68 грн', 8.0, 6_000, 304390),
    ('Plants vs. Zombies GOTY Edition', 'Стратегія', {'Головоломка'}, '2009-05-05', '99 грн', 9.2, 4_000, 3590),
    ('Slime Rancher', 'Симулятор', {'Пригоди', 'Інді'}, '2017-08-01', '99 грн', 9.4, 5_000, 433340),
    ('Helltaker', 'Головоломка', {'Інді'}, '2020-05-11', '0 грн', 9.3, 4_000, 1289310),
    ('Don\'t Starve', 'Виживання', {'Інді'}, '2013-04-23', '42 грн', 9.3, 6_000, 219740),
    ('Black Mesa', 'Шутер', {'Пригоди'}, '2020-03-06', '83 грн', 9.4, 5_000, 362890),
    ('Among Us', 'Інді', {'Кооператив', 'Онлайн'}, '2018-11-16', '79 грн', 8.4, 6_500, 945360),
    ('Valheim', 'Виживання', {'Інді', 'Кооператив', 'Онлайн'}, '2021-02-02', '279 грн', 9.1, 15_000, 892970),
    ('The Forest', 'Виживання', {'Хорор', 'Кооператив'}, '2018-04-30', '279 грн', 9.2, 12_000, 242760),
    ('ARK: Survival Evolved', 'Виживання', {'Кооператив', 'Онлайн'}, '2017-08-27', '279 грн', 8.2, 19_753, 346110),
    ('Forza Horizon 6', 'Перегони', {'AAA'}, '2026-10-06', '2299 грн', 9.0, 0, None),
    ('Forza Horizon 5', 'Перегони', {'AAA', 'Онлайн'}, '2021-11-08', '599 грн', 9.2, 15_754, 1551360),
    ('Forza Horizon 4', 'Перегони', {'AAA', 'Онлайн'}, '2021-03-09', '599 грн', 9.1, 8_600, 1293830),
    ('Euro Truck Simulator 2', 'Симулятор', {'Перегони'}, '2012-10-12', '100 грн', 9.5, 33_101, 227300),
    ('Rocket League', 'Перегони', {'Кооператив', 'Онлайн', 'PvP'}, '2015-07-07', '0 грн', 8.9, 29_704, 252950),
    ('BeamNG.drive', 'Перегони', {'Симулятор'}, '2015-05-29', '449 грн', 9.4, 22_000, 284160),
    ('Assetto Corsa', 'Перегони', {'Симулятор'}, '2014-12-19', '103 грн', 9.2, 14_675, 244210),
    ('F1 25', 'Перегони', {'Спорт'}, '2025-05-30', '1899 грн', 8.2, 7_200, None),
    ('Heroes of Might and Magic: Olden Era', 'Стратегія', {'RPG'}, '2026-04-30', '449 грн', None, 4_200, None),
    ('Sid Meier\'s Civilization VI', 'Стратегія', set(), '2016-10-20', '899 грн', 9.0, 35_000, 289070),
    ('Age of Empires IV: Anniversary Edition', 'Стратегія', set(), '2021-10-28', '999 грн', 8.8, 9_000, 1466860),
    ('Total War: WARHAMMER III', 'Стратегія', set(), '2022-02-17', '1499 грн', 8.4, 14_000, 1142710),
    ('Phasmophobia', 'Хорор', {'Інді', 'Кооператив', 'Онлайн'}, '2020-09-18', '289 грн', 9.2, 18_000, 739630),
    ('Lethal Company', 'Хорор', {'Інді', 'Кооператив', 'Онлайн'}, '2023-10-23', '225 грн', 9.3, 22_000, 1966720),
    ('Content Warning', 'Хорор', {'Інді', 'Кооператив', 'Онлайн'}, '2024-04-01', '95 грн', 9.0, 10_000, 2881650),
    ('Resident Evil 4', 'Хорор', {'AAA', 'Екшен'}, '2023-03-24', '1199 грн', 9.3, 8_000, 2050650),
    ('Silent Hill f', 'Хорор', {'AAA'}, '2025-09-25', '1599 грн', 8.7, 7_000, 2947440),
):
    apply_curated_game_fix(*curated_game)


for data_quality_fix in (
    # Top-list corrections from Steam/SteamDB checks. Keep these small and
    # explicit: they protect visible category pages from noisy bulk imports.
    ('Palworld', 'Виживання', {'Інді', 'Кооператив', 'Онлайн', 'Action RPG'}, '2024-01-19', '599 грн', 8.8, 33_608, 1623730),
    ('War Robots: Frontiers', 'Шутер', {'Симулятор', 'Онлайн', 'PvP'}, '2025-03-04', '0 грн', 7.2, 212, 1491000),
    ('F1 24', 'Перегони', {'Спорт'}, '2024-05-31', '1199 грн', 8.0, 5_400, 2488620),
    ('Half-Life 2: Deathmatch', 'Шутер', {'Онлайн', 'PvP'}, '2004-11-01', '45 грн', 9.1, 900, 320),
    ('CyberCorp', 'Екшен', {'Інді', 'RPG', 'Кооператив'}, '2025-04-22', '349 грн', 7.9, 180, 1116170),
    ('Street Warriors Online', 'Екшен', {'Онлайн', 'PvP', 'Спорт'}, '2016-12-16', '79 грн', 5.8, 1, 417910),
):
    apply_curated_game_fix(*data_quality_fix)

for visible_quality_fix in (
    # Extra visible-page fixes: these keep first pages useful in every sort.
    ('DayZ', 'Виживання', {'Онлайн', 'Кооператив'}, '2018-12-13', '899 грн', 8.7, 18_000, 221100),
    ('Hearts of Iron IV', 'Стратегія', set(), '2016-06-06', '999 грн', 8.9, 28_000, 394360),
    ('Human: Fall Flat', 'Головоломка', {'Кооператив'}, '2016-07-22', '329 грн', 9.5, 5_500, 477160),
    ('The Talos Principle', 'Головоломка', set(), '2014-12-11', '279 грн', 9.5, 1_200, 257510),
    ('Baba Is You', 'Головоломка', {'Інді'}, '2019-03-13', '279 грн', 8.7, 1_500, 736260),
    ('Chants of Sennaar', 'Головоломка', {'Інді', 'Пригоди'}, '2023-09-05', '349 грн', 8.7, 1_200, 1931770),
    ('Escape Simulator', 'Головоломка', {'Кооператив', 'Симулятор'}, '2021-10-19', '399 грн', 8.7, 2_200, 1435790),
    ('Lorelei and the Laser Eyes', 'Головоломка', {'Інді', 'Пригоди'}, '2024-05-16', '499 грн', 8.7, 900, 2008920),
    ('Patrick’s Parabox', 'Головоломка', {'Інді'}, '2022-03-29', '279 грн', 8.7, 800, 1260520),
    ('The Case of the Golden Idol', 'Головоломка', {'Інді', 'Пригоди'}, '2022-10-13', '279 грн', 8.7, 900, 1677770),
    ('The Witness', 'Головоломка', {'Інді', 'Пригоди'}, '2016-01-26', '699 грн', 8.7, 1_100, 210970),
    ('Unpacking', 'Головоломка', {'Інді'}, '2021-11-01', '349 грн', 8.7, 900, 1135690),
    ('Portal', 'Головоломка', {'Пригоди'}, '2007-10-10', '33 грн', 9.8, 4_800, 400),
    ('Portal 2', 'Головоломка', {'Кооператив', 'Пригоди'}, '2011-04-18', '33 грн', 9.9, 7_000, 620),
    ('7 Days to Die', 'Виживання', {'Хорор', 'Кооператив', 'Онлайн'}, '2024-07-25', '899 грн', 8.9, 18_000, 251570),
    ('Subnautica', 'Виживання', {'Пригоди'}, '2018-01-23', '499 грн', 9.7, 8_000, 264710),
    ('Grounded', 'Виживання', {'Кооператив', 'Пригоди'}, '2022-09-27', '1199 грн', 8.9, 6_000, 962130),
    ('Raft', 'Виживання', {'Кооператив', 'Інді'}, '2022-06-20', '279 грн', 8.9, 9_000, 648800),
    ('This War of Mine', 'Виживання', {'Інді', 'Стратегія'}, '2014-11-14', '279 грн', 8.8, 1_800, 282070),
    ('It Takes Two', 'Пригоди', {'Кооператив'}, '2021-03-26', '999 грн', 9.4, 9_000, 1426210),
    ('DiRT Rally', 'Перегони', {'Симулятор'}, '2015-12-07', '149 грн', 9.1, 1_500, 310560),
    ('Football Manager 26', 'Симулятор', {'Спорт'}, '2025-11-04', '1599 грн', 8.6, 18_000, 3551340),
    ('Farming Simulator 25', 'Симулятор', {'Кооператив'}, '2024-11-12', '899 грн', 8.5, 14_000, 2300320),
    ('STAR WARS™ X-Wing vs TIE Fighter - Balance of Power Campaigns™', 'Стратегія', {'Симулятор'}, '2015-04-28', '78 грн', 7.4, 150, 361690),
    ('3079 -- Block Action RPG', 'Action RPG', {'RPG', 'Інді'}, '2013-11-14', '31 грн', 7.1, 50, 259620),
    ('Dice Beauty: Roguelike Tactics', 'Стратегія', {'Інді', 'Roguelike'}, '2026-06-24', '40 грн', 7.0, 0, 4393110),
):
    apply_curated_game_fix(*visible_quality_fix)

for filter_polish_fix in (
    # Utilities and desktop tools should not appear as top games in action,
    # indie, simulator, or rating filters.
    ('Wallpaper Engine', 'Інше', set(), '2018-11-16', '100 грн', 9.6, 18_000, 431960),
    ('Soundpad', 'Інше', set(), '2017-09-30', '139 грн', 9.6, 4_000, 629520),
    ('Crosshair X', 'Інше', set(), '2020-08-17', '99 грн', 9.3, 8_000, 1366800),
    ('VTube Studio', 'Інше', set(), '2021-03-12', '0 грн', 9.2, 6_000, 1325860),

    # Simulator corrections: these were the most visible wrong genre leaks.
    ('American Truck Simulator', 'Симулятор', {'Перегони'}, '2016-02-02', '100 грн', 9.7, 14_961, 270880),
    ('Cities: Skylines', 'Симулятор', {'Стратегія'}, '2015-03-10', '279 грн', 9.3, 8_000, 255710),
    ('Cities: Skylines II', 'Симулятор', {'Стратегія'}, '2023-10-24', '944 грн', 7.0, 4_500, 949230),
    ('Car Mechanic Simulator 2021', 'Симулятор', set(), '2021-08-11', '349 грн', 9.6, 3_800, 1190000),
    ('Car Mechanic Simulator 2018', 'Симулятор', set(), '2017-07-28', '149 грн', 9.1, 2_400, 645630),
    ('Car Mechanic Simulator 2015', 'Симулятор', set(), '2015-04-23', '99 грн', 8.1, 600, 320300),
    ('PowerWash Simulator', 'Симулятор', {'Кооператив'}, '2022-07-14', '349 грн', 9.7, 3_000, 1290000),
    ('TCG Card Shop Simulator', 'Симулятор', {'Інді'}, '2024-09-15', '299 грн', 9.7, 12_000, 3070070),
    ('Cookie Clicker', 'Симулятор', {'Інді'}, '2021-09-01', '99 грн', 9.7, 5_000, 1454400),
    ('Farming Simulator 22', 'Симулятор', {'Кооператив'}, '2021-11-21', '599 грн', 9.2, 7_000, 1248130),
    ('Farming Simulator 19', 'Симулятор', {'Кооператив'}, '2018-11-19', '399 грн', 9.4, 3_000, 787860),
    ('Farming Simulator 17', 'Симулятор', {'Кооператив'}, '2016-10-24', '299 грн', 9.3, 1_500, 447020),
    ('Microsoft Flight Simulator 2024', 'Симулятор', {'AAA'}, '2024-11-19', '1800 грн', 7.6, 5_000, 2537590),
    ('Microsoft Flight Simulator (2020) 40th Anniversary Edition', 'Симулятор', {'AAA'}, '2020-08-17', '539 грн', 7.9, 6_000, 1250410),
    ('Microsoft Flight Simulator X: Steam Edition', 'Симулятор', set(), '2014-12-18', '65 грн', 8.6, 900, 314160),

    # Survival / horror / battle royale cleanup.
    ('SCUM', 'Виживання', {'Онлайн', 'Кооператив'}, '2018-08-29', '599 грн', 8.7, 10_000, 513710),
    ('The Long Dark', 'Виживання', {'Пригоди'}, '2017-08-01', '499 грн', 9.0, 4_000, 305620),
    ('Green Hell', 'Виживання', {'Кооператив'}, '2019-09-05', '349 грн', 8.7, 5_000, 815370),
    ('ARK: Survival Ascended', 'Виживання', {'Кооператив', 'Онлайн'}, '2023-10-25', '1199 грн', 5.9, 16_000, 2399830),
    ('State of Decay 2', 'Виживання', {'Кооператив'}, '2020-03-13', '599 грн', 9.2, 5_000, 495420),
    ('Sons Of The Forest', 'Виживання', {'Хорор', 'Кооператив'}, '2024-02-22', '899 грн', 8.8, 9_000, 1326470),
    ('Vampire Survivors', 'Roguelike', {'Інді'}, '2022-10-20', '59 грн', 9.8, 8_000, 1794680),
    ('Vampire: The Masquerade - Bloodhunt', 'Батл-рояль', {'Екшен', 'Онлайн', 'PvP'}, '2022-04-27', '0 грн', 8.7, 1_000, 760160),
    ('Call of Duty®: Warzone™', 'Батл-рояль', {'Шутер', 'Онлайн', 'PvP'}, '2022-11-16', '0 грн', 7.6, 38_000, None),
    ('Z1 Battle Royale: Test Server', 'Інше', set(), '2016-02-24', '0 грн', 7.0, 0, 433850),
    ('Apex Rush', 'Інше', set(), '2026-02-19', '227 грн', None, 0, None),
    ('Last Man Standing', 'Батл-рояль', {'Шутер', 'Онлайн', 'PvP'}, '2017-03-29', '0 грн', 6.1, 200, 506540),
    ('STAR WARS™ Galactic Battlegrounds Saga', 'Стратегія', {'AAA'}, '2016-03-01', '52 грн', 7.6, 600, 356500),
    ('Arkanoid - Eternal Battle : Battle Royale F2P Edition', 'Головоломка', {'Екшен'}, '2022-10-27', '0 грн', 6.8, 100, 1717270),
    ('Escape from Naraka', 'Екшен', {'Інді'}, '2021-07-29', '0 грн', 7.0, 80, 1390670),

    # Racing / action cleanup for visible pages.
    ('CarX Street', 'Перегони', {'Онлайн'}, '2024-08-29', '375 грн', 8.0, 4_500, 1114150),
    ('The Crew Motorfest', 'Перегони', {'Онлайн'}, '2024-04-18', '303 грн', 8.0, 4_000, 2698940),
    ('Tokyo Xtreme Racer', 'Перегони', set(), '2025-09-24', '779 грн', 8.2, 3_900, 2634950),
    ('Need for Speed™ Unbound', 'Перегони', {'AAA'}, '2022-12-01', '299 грн', 8.0, 5_500, 1846380),
    ('Forza Motorsport', 'Перегони', {'AAA'}, '2023-10-09', '849 грн', 8.0, 3_200, 2440510),
    ('Need For Speed: Hot Pursuit', 'Перегони', {'AAA'}, '2010-12-14', '159 грн', 8.3, 1_200, 47870),
    ('#DRIVE Rally', 'Перегони', {'Інді'}, '2025-04-16', '179 грн', 8.0, 500, 2494780),
    ('Assetto Corsa EVO', 'Перегони', {'Симулятор'}, '2025-01-16', '717 грн', 7.5, 2_500, 3058630),
    ('EA SPORTS™ WRC', 'Перегони', {'Симулятор'}, '2023-11-02', '909 грн', 8.0, 1_700, 1849250),
    ('GRID Legends', 'Перегони', {'AAA'}, '2022-02-24', '299 грн', 7.8, 1_100, 1307710),
    ('WRC 10 FIA World Rally Championship', 'Перегони', {'Симулятор'}, '2021-09-02', '99 грн', 7.7, 700, 1462810),
    ('Need for Speed™ Hot Pursuit Remastered', 'Перегони', {'AAA'}, '2020-11-06', '159 грн', 8.2, 1_200, 1328660),
    ('Automobilista 2', 'Перегони', {'Симулятор'}, '2020-06-30', '239 грн', 9.0, 1_800, 1066890),
    ('Crusader Kings III', 'Стратегія', {'RPG'}, '2020-09-01', '999 грн', 9.0, 16_000, 1158310),
    ('Bloons TD 6', 'Стратегія', {'Головоломка', 'Кооператив'}, '2018-12-17', '45 грн', 9.7, 18_000, 960090),
    ('Dice Beauty: Roguelike Tactics', 'Інді', {'Roguelike'}, '2026-06-24', '40 грн', 7.0, 0, 4393110),
    ('STAR WARS Jedi: Survivor™', 'Action RPG', {'AAA', 'Пригоди'}, '2023-04-28', '339 грн', 6.9, 2_500, 1774580),
    ('STAR WARS Jedi: Survivor', 'Action RPG', {'AAA', 'Пригоди'}, '2023-04-28', '339 грн', 6.9, 2_500, 1774580),
    ('Wo Long: Fallen Dynasty', 'Action RPG', {'AAA'}, '2023-03-03', '650 грн', 8.7, 1_500, 1448440),
    ('Mount & Blade: Warband', 'RPG', {'Стратегія'}, '2010-03-31', '49 грн', 9.8, 2_200, 48700),
    ('Fallout: A Post Nuclear Role Playing Game', 'RPG', {'AAA'}, '1997-09-30', '65 грн', 9.4, 1_100, 38400),

    # Final visible-filter polish: old classics and tools can be great games,
    # but they should not masquerade as today's AAA/popularity leaders.
    ('STAR WARS Empire at War - Gold Pack', 'Стратегія', set(), '2010-05-25', '145 грн', 9.0, 1_200, 32470),
    ('STAR WARS Republic Commando', 'Шутер', set(), '2009-07-08', '78 грн', 8.9, 700, 6000),
    ('STAR WARS Battlefront (Classic, 2004)', 'Шутер', {'Онлайн', 'PvP'}, '2004-09-21', '112 грн', 8.6, 900, 1058020),
    ('Sid Meier\'s Civilization® V', 'Стратегія', set(), '2010-09-23', '97 грн', 9.4, 9_000, 8930),
    ('Hitman: Blood Money', 'Екшен', {'Пригоди'}, '2006-05-30', '22 грн', 9.1, 900, 6860),
    ('EA SPORTS FC™ 26', 'Спорт', {'AAA', 'Онлайн'}, '2025-09-25', '1999 грн', 7.6, 32_000, 3405690),
    ('NBA 2K26', 'Спорт', {'AAA', 'Онлайн'}, '2025-09-04', '1999 грн', 6.8, 16_000, 3472040),
    ('The Scroll of Taiwu : Beyond The Dome', 'RPG', {'Інді'}, '2022-09-21', '279 грн', 7.0, 19_800, 838350),
    ('Life is Strange - Episode 1', 'Пригоди', {'Інді'}, '2015-01-29', '0 грн', 9.2, 2_500, 319630),
    ('theHunter: Call of the Wild', 'Симулятор', {'Пригоди'}, '2017-02-16', '41 грн', 8.9, 8_000, 518790),
    ('Doki Doki Literature Club Plus!', 'Інді', {'Пригоди'}, '2021-06-30', '289 грн', 9.1, 900, 1388880),
):
    apply_curated_game_fix(*filter_polish_fix)

MANUAL_GAME_OVERRIDES[canonical_game_name('Half-Life 2: Deathmatch')]['summary'] = (
    'Half-Life 2: Deathmatch — швидкий мережевий шутер на базі фізики Source, '
    'де головні речі: темп, рух, граві-гармата й короткі PvP-матчі.'
)
MANUAL_GAME_OVERRIDES[canonical_game_name('CyberCorp')]['summary'] = (
    'CyberCorp — кооперативний кіберпанковий екшен з видом згори: лут, '
    'місії, прокачка зброї та короткі забіги для команди.'
)
MANUAL_GAME_OVERRIDES[canonical_game_name('Football Manager 26')]['image'] = '/static/games/charts-3551340.jpg'


def normalized_genre(game):
    name = canonical_game_name(game.get('game_name') or '')
    genre = repair_text(game.get('genre') or 'Стім каталог')
    genre = GENRE_ALIASES.get(genre, genre)

    if name in TRUSTED_GENRE_GAMES:
        return TRUSTED_GENRE_GAMES[name]

    if genre == 'AAA' and name not in AAA_FILTER_GAMES:
        inferred = inferred_filter_genres(game)
        for genre_name, _ in KEYWORD_FILTER_RULES:
            if genre_name in inferred and genre_name not in {'Онлайн', 'PvP'}:
                return genre_name
        return 'Інше'

    if genre in {'Стім каталог', 'Steam', 'Steam топ', 'Новий реліз', ''}:
        inferred = inferred_filter_genres(game)
        for genre_name, _ in KEYWORD_FILTER_RULES:
            if genre_name in inferred and genre_name not in {'Онлайн', 'PvP'}:
                return genre_name
        return 'Інше'

    return genre if genre in MAIN_GENRES else genre


def flattened_metadata_values(value):
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        preferred = value.get('description') or value.get('name') or value.get('title')
        if preferred:
            return [str(preferred)]
        values = []
        for nested in value.values():
            values.extend(flattened_metadata_values(nested))
        return values
    if isinstance(value, (list, tuple, set)):
        values = []
        for nested in value:
            values.extend(flattened_metadata_values(nested))
        return values
    return [str(value)]


def game_classifier_text_parts(game):
    values = [
        game.get('game_name') or '',
        game.get('title') or '',
        game.get('genre') or '',
        game.get('summary') or '',
        game.get('steam_summary') or '',
        game.get('content') or '',
        game.get('mode') or '',
    ]
    for key in ('genres', 'steam_genres', 'tags', 'categories', 'steam_categories', 'developers', 'publishers'):
        values.extend(flattened_metadata_values(game.get(key)))
    return values


def inferred_filter_genres(game):
    text_parts = game_classifier_text_parts(game)
    text = canonical_game_name(' '.join(str(part) for part in text_parts))
    text = f' {text} '
    values = set()
    for genre, keywords in NORMALIZED_KEYWORD_FILTER_RULES:
        for keyword in keywords:
            if f' {keyword} ' in text:
                values.add(genre)
                break
    return values


def genre_classification_metadata(game, filter_genres, manual=False):
    name = canonical_game_name(game.get('game_name') or game.get('title') or '')
    metadata_values = []
    for key in ('genres', 'steam_genres', 'tags', 'categories', 'steam_categories'):
        metadata_values.extend(flattened_metadata_values(game.get(key)))

    if manual or name in TRUSTED_GENRE_GAMES or name in EXACT_FILTER_GENRES:
        source, confidence = 'editorial', 1.0
    elif metadata_values:
        source, confidence = 'steam_metadata', .92
    else:
        raw_genre = GENRE_ALIASES.get(repair_text(game.get('genre') or ''), repair_text(game.get('genre') or ''))
        if raw_genre and raw_genre not in {'AAA', 'Стім каталог', 'Steam', 'Steam топ', 'Новий реліз', 'Інше'}:
            source, confidence = 'catalog', .8
        elif inferred_filter_genres(game):
            source, confidence = 'semantic', .66
        else:
            source, confidence = 'fallback', .25

    meaningful = [value for value in filter_genres if value not in {'Онлайн', 'PvP', 'Інше'}]
    if not meaningful:
        confidence = min(confidence, .35)
    return source, round(confidence, 2)


def remove_false_positive_filters(game, values):
    name = canonical_game_name(game.get('game_name') or '')
    text_parts = [
        game.get('game_name') or '',
        game.get('title') or '',
        game.get('summary') or '',
        game.get('content') or '',
    ]
    text = f" {canonical_game_name(' '.join(str(part) for part in text_parts))} "

    cleaned = set(values)
    for genre, names in FILTER_EXACT_EXCLUSIONS.items():
        if genre in cleaned and name in names:
            cleaned.discard(genre)

    for genre, keywords in FILTER_EXCLUSION_KEYWORDS.items():
        if genre not in cleaned:
            continue
        if any(f' {keyword} ' in text for keyword in keywords):
            cleaned.discard(genre)

    return cleaned


def normalized_price_tier(game):
    label = repair_text(game.get('price_label') or '')
    if parse_uah_price(label) is not None:
        return price_tier_from_label(label)
    current = repair_text(game.get('price_tier') or '')
    name = canonical_game_name(game.get('game_name') or '')
    if name in FREE_TO_PLAY_GAMES:
        return 'Безкоштовні'
    if current in {'Безкоштовні', 'Платні', 'Дорогі'}:
        return current
    return 'Платні'


def game_filter_genres(game):
    primary = normalized_genre(game)
    name = canonical_game_name(game.get('game_name') or '')
    if name in EXACT_FILTER_GENRES:
        values = set(EXACT_FILTER_GENRES[name])
        values.add(primary)
    else:
        values = {primary}
        values.update(inferred_filter_genres(game))
        if name in AAA_FILTER_GAMES and name not in NON_AAA_FILTER_GAMES:
            values.add('AAA')
        values.update(EXTRA_FILTER_GENRES.get(name, set()))

    if name in NON_AAA_FILTER_GAMES:
        values.discard('AAA')
    values.discard('Стім каталог')
    values.discard('Steam')
    values.discard('Steam топ')
    values.discard('Новий реліз')
    values = remove_false_positive_filters(game, values)
    return sorted(value for value in values if value)


def attach_data_quality_fields(game):
    game['rating_label'] = rating_label(game)
    game['data_quality'] = {
        'release': is_real_release_date(game.get('release')),
        'price': parse_uah_price(game.get('price_label')) is not None,
        'rating': rating_value(game) > 0,
        'steam_id': bool(game.get('steam_id')),
        'image': bool(game.get('image')),
    }
    return game


def better_game_record(old, new):
    old_category = repair_text(old.get('category') or '')
    new_category = repair_text(new.get('category') or '')
    if old_category == 'Steam' and new_category != 'Steam':
        base, extra = dict(new), old
    else:
        base, extra = dict(old), new

    for key in ('steam_id', 'positive', 'negative', 'owners', 'price_tier', 'peak_in_game'):
        if not base.get(key) and extra.get(key):
            base[key] = extra[key]
    if ('game-cover-fallback' in str(base.get('image')) or not base.get('image')) and extra.get('image'):
        base['image'] = extra['image']
    extra_summary = str(extra.get('summary') or '')
    base_name = repair_text(base.get('game_name') or '')
    extra_name = repair_text(extra.get('game_name') or '')
    summary_belongs_to_extra_name = (
        base_name
        and extra_name
        and base_name.casefold() != extra_name.casefold()
        and extra_summary.casefold().startswith(extra_name.casefold())
    )
    if (
        len(extra_summary) > len(str(base.get('summary') or ''))
        and '????' not in extra_summary
        and not summary_belongs_to_extra_name
    ):
        base['summary'] = extra['summary']
    if rating_value(extra) > rating_value(base):
        base['rating'] = extra.get('rating')
    return attach_data_quality_fields(base)


def frame_summary_for_genre(game):
    name = game.get('game_name') or game.get('title') or 'Гра'
    genre = game.get('genre') or 'Інше'
    owners = game.get('owners') or ''
    rating = game.get('rating') or ''
    templates = {
        'AAA': f'{name} — великий реліз із високим бюджетом, помітною постановкою та відчуттям гри, яку обговорюють довго.',
        'Інді': f'{name} — інді-гра з власним характером, авторською ідеєю та настроєм, який добре працює у добірках FRAME.',
        'Батл-рояль': f'{name} — швидка онлайн-гра на вибування, де головні речі: темп, реакція, матчі з друзями й постійний рух.',
        'Виживання': f'{name} — гра про виживання, ресурси, небезпеку й історії, які народжуються прямо під час гри.',
        'Пісочниця': f'{name} — пісочниця, де важливі свобода, експерименти та власні правила замість одного правильного маршруту.',
        'Симулятор': f'{name} — симулятор для тих, кому подобається процес, деталі та поступове відкриття систем.',
        'RPG': f'{name} — рольова гра для тих, хто любить вибір, розвиток персонажа й довше занурення у світ.',
    }
    summary = templates.get(genre, f'{name} — гра з каталогу FRAME, яку можна швидко знайти, відфільтрувати й додати до власної колекції.')
    if owners:
        summary += f' Орієнтир популярності: {owners} власників.'
    if rating and rating not in {'Steam', 'Steam топ'}:
        summary += f' Оцінка FRAME {rating}/10.'
    return summary


def normalize_game_record(item):
    game = dict(item)
    for key in ('title', 'category', 'game_name', 'genre', 'mode', 'release', 'summary', 'content', 'rating', 'price_tier'):
        if key in game:
            game[key] = repair_text(game[key])

    game['canonical_name'] = canonical_game_name(game.get('game_name') or '')

    name_key = canonical_game_name(game.get('game_name') or '')
    if name_key in STEAM_ID_OVERRIDES:
        game['steam_id'] = STEAM_ID_OVERRIDES[name_key]
        game['image'] = f"https://cdn.akamai.steamstatic.com/steam/apps/{game['steam_id']}/capsule_616x353.jpg"

    chart_game = STEAM_CHARTS_BY_ID.get(str(game.get('steam_id') or ''))
    if chart_game:
        game['peak_in_game'] = chart_game.get('peak_in_game') or game.get('peak_in_game')
        if chart_game.get('release') and is_real_release_date(chart_game.get('release')):
            game['release'] = chart_game['release']
        if chart_game.get('image') and (
            not game.get('image') or 'game-cover-fallback' in str(game.get('image')) or '/static/games/steam-' in str(game.get('image'))
        ):
            game['image'] = chart_game['image']

    cached_details = STEAM_DETAILS_CACHE.get(str(game.get('steam_id') or '')) if game.get('steam_id') else None
    if cached_details:
        if is_real_release_date(cached_details.get('release')):
            game['release'] = cached_details['release']
        if cached_details.get('price_label'):
            game['price_label'] = cached_details['price_label']
            game['price_source'] = 'steam'
        if cached_details.get('image') and (
            not game.get('image') or 'game-cover-fallback' in str(game.get('image')) or '/static/games/steam-' in str(game.get('image'))
        ):
            game['image'] = cached_details['image']
        for key in ('steam_genres', 'steam_categories', 'developers', 'publishers', 'steam_summary'):
            if cached_details.get(key):
                game[key] = cached_details[key]

    manual = MANUAL_GAME_OVERRIDES.get(name_key)
    if manual:
        for key in ('genre', 'release', 'rating', 'mode', 'image', 'peak_in_game', 'summary'):
            if key in manual:
                game[key] = manual[key]

    resolved_image = best_game_image(game)
    if resolved_image:
        game['image'] = resolved_image

    game['genre'] = normalized_genre(game)
    game['filter_genres'] = game_filter_genres(game)
    if manual and manual.get('filter_genres'):
        game['filter_genres'] = sorted(set(game['filter_genres']) | set(manual['filter_genres']))
    game['genre_source'], game['genre_confidence'] = genre_classification_metadata(
        game,
        game['filter_genres'],
        manual=bool(manual),
    )
    game['display_release'] = display_release_date(game)
    game['release_label'] = release_label(game)
    if not game.get('summary') or '????' in str(game.get('summary')):
        game['summary'] = frame_summary_for_genre(game)
    elif game['genre'] != 'AAA' and 'велика топова гра зі Steam' in str(game.get('summary')):
        game['summary'] = frame_summary_for_genre(game)
    if game.get('category') == 'Steam' and game.get('title') and ('Ð' in game['title'] or 'Ñ' in game['title']):
        game['title'] = f"{game.get('game_name')}: запис Steam у каталозі FRAME"
    game['price_tier'] = normalized_price_tier(game)
    if manual and manual.get('price_label'):
        game['price_label'] = manual['price_label']
        game['price_tier'] = price_tier_from_label(manual['price_label'], game['price_tier'])
        game['price_source'] = 'manual'
    else:
        game['price_label'] = price_label_uah(game)
        game['price_source'] = game.get('price_source') or 'catalog'
    game['price_bucket'] = price_filter_bucket(game)
    game['rating_label'] = rating_label(game)
    game['data_quality'] = {
        'release': is_real_release_date(game.get('release')),
        'price': parse_uah_price(game.get('price_label')) is not None,
        'rating': rating_value(game) > 0,
        'steam_id': bool(game.get('steam_id')),
        'image': bool(best_game_image(game)),
    }
    game['popularity_score'] = popularity_value(game)
    game['reliable_catalog_bucket_value'] = reliable_catalog_bucket(game)
    return attach_data_quality_metadata(game)


def normalize_article_record(item):
    article = dict(item)
    for key in ('title', 'category', 'game_name', 'genre', 'mode', 'release', 'summary', 'content', 'rating'):
        if key in article:
            article[key] = repair_text(article[key])
    if article.get('game_name'):
        normalized_game = normalize_game_record(article)
        article.update(normalized_game)
    return article


GAME_CATALOG_CACHE_PATH = os.path.join(os.path.dirname(__file__), 'game_catalog_cache.json')
GAME_CATALOG_CACHE_VERSION = 12


def game_catalog_cache_signature():
    source_paths = (
        __file__,
        STEAM_CATALOG_PATH,
        STEAM_CHARTS_PATH,
        STEAM_LIBRARY_1000_PATH,
        STEAM_ALL_GAMES_PATH,
        STEAM_DETAILS_CACHE_PATH,
    )
    sources = {}
    for path in source_paths:
        actual_path = existing_json_path(path) if path != __file__ else path
        if not actual_path:
            continue
        try:
            stat = os.stat(actual_path)
        except OSError:
            continue
        sources[os.path.basename(actual_path)] = [stat.st_mtime_ns, stat.st_size]
    return {
        'version': GAME_CATALOG_CACHE_VERSION,
        'article_count': len(ARTICLES),
        'sources': sources,
    }


def load_game_catalog_cache(signature):
    try:
        payload = load_json_file(GAME_CATALOG_CACHE_PATH, encoding='utf-8')
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get('signature') != signature:
        return None
    games = payload.get('games')
    return games if isinstance(games, list) else None


def save_game_catalog_cache(signature, games):
    payload = {
        'signature': signature,
        'games': games,
    }
    try:
        write_json_file(
            GAME_CATALOG_CACHE_PATH,
            payload,
            encoding='utf-8',
            compressed=True,
            ensure_ascii=False,
            separators=(',', ':'),
        )
    except OSError:
        pass


@lru_cache(maxsize=1)
def game_catalog():
    signature = game_catalog_cache_signature()
    cached_games = load_game_catalog_cache(signature)
    if cached_games is not None:
        return cached_games

    games_by_key = {}
    name_to_key = {}
    for item in ARTICLES:
        if not item.get('game_name') or not item.get('game_slug'):
            continue
        normalized = normalize_game_record(item)
        key = game_key(normalized)
        name_key = f"name:{canonical_game_name(normalized.get('game_name') or '')}"
        if not key or key == 'name:':
            continue
        if name_key in name_to_key:
            key = name_to_key[name_key]
        if key in games_by_key:
            games_by_key[key] = better_game_record(games_by_key[key], normalized)
        else:
            games_by_key[key] = normalized
        if name_key not in name_to_key:
            name_to_key[name_key] = key

    games = list(games_by_key.values())
    save_game_catalog_cache(signature, games)
    return games



GAME_GENRE_PRIORITY = [
    'AAA', '\u0428\u0443\u0442\u0435\u0440', '\u0411\u0430\u0442\u043b-\u0440\u043e\u044f\u043b\u044c', '\u0415\u043a\u0448\u0435\u043d', 'Action RPG', 'RPG',
    '\u0406\u043d\u0434\u0456', '\u041f\u0435\u0440\u0435\u0433\u043e\u043d\u0438', '\u0412\u0438\u0436\u0438\u0432\u0430\u043d\u043d\u044f', '\u0421\u0442\u0440\u0430\u0442\u0435\u0433\u0456\u044f', '\u0413\u043e\u043b\u043e\u0432\u043e\u043b\u043e\u043c\u043a\u0430',
    '\u0421\u0438\u043c\u0443\u043b\u044f\u0442\u043e\u0440', '\u0421\u043f\u043e\u0440\u0442', '\u041a\u043e\u043e\u043f\u0435\u0440\u0430\u0442\u0438\u0432', '\u0425\u043e\u0440\u043e\u0440', 'MOBA', 'PvP', '\u041e\u043d\u043b\u0430\u0439\u043d', '\u0406\u043d\u0448\u0435',
]


@lru_cache(maxsize=1)
def game_filter_data():
    all_game_items = game_catalog()
    all_genre_set = set()
    genre_index = {}

    for item in all_game_items:
        item_genres = []
        primary_genre = repair_text(item.get('genre') or '')
        if primary_genre and primary_genre != '\u0421\u0442\u0456\u043c \u043a\u0430\u0442\u0430\u043b\u043e\u0433':
            item_genres.append(primary_genre)
        for genre in item.get('filter_genres') or []:
            if genre and genre not in {'Стім каталог', 'Steam', 'Steam топ', 'Новий реліз'}:
                item_genres.append(genre)

        for genre in dict.fromkeys(item_genres):
            all_genre_set.add(genre)
            genre_index.setdefault(genre, []).append(item)

    all_genre_set = sorted(all_genre_set)
    genres = [genre for genre in GAME_GENRE_PRIORITY if genre in all_genre_set]
    genres.extend(genre for genre in all_genre_set if genre not in genres)
    genre_counts = {genre: len(genre_index.get(genre, ())) for genre in genres}
    genre_index = {genre: tuple(items) for genre, items in genre_index.items()}
    return tuple(genres), genre_counts, genre_index


@lru_cache(maxsize=1)
def catalog_quality_summary():
    catalog = game_catalog()
    summary = {
        'total': len(catalog),
        'verified': 0,
        'good': 0,
        'partial': 0,
        'raw': 0,
        'dated': 0,
        'priced': 0,
        'rated': 0,
        'imaged': 0,
    }
    for game in catalog:
        score = visible_data_quality_score(game)
        if score >= 12:
            summary['verified'] += 1
        elif score >= 10:
            summary['good'] += 1
        elif score >= 7:
            summary['partial'] += 1
        else:
            summary['raw'] += 1

        if is_real_release_date(game.get('release')):
            summary['dated'] += 1
        if price_filter_bucket(game) is not None:
            summary['priced'] += 1
        if rating_value(game) > 0:
            summary['rated'] += 1
        image = best_game_image(game)
        if image and not is_fallback_image(image):
            summary['imaged'] += 1
    return summary


def filtered_game_items(active_genre='all', active_platform='all', active_price='all', active_sort='popular', active_quality='all'):
    return _filtered_game_items_cached(
        active_genre,
        active_platform,
        active_price,
        active_sort,
        active_quality,
        live_data_revision(),
    )


@lru_cache(maxsize=128)
def _filtered_game_items_cached(active_genre, active_platform, active_price, active_sort, active_quality, _live_revision):
    all_game_items = game_catalog()
    _, _, genre_index = game_filter_data()

    if active_genre != 'all':
        game_items = list(genre_index.get(active_genre, ()))
    else:
        game_items = list(all_game_items)

    live_ranks = get_live_rank_map()
    live_records = get_live_games(live_ranks.keys())
    if live_records:
        game_items = [
            merge_live_game_record(
                item,
                live_records.get(int(item.get('steam_id') or 0)),
            )
            if str(item.get('steam_id') or '').isdigit()
            and int(item.get('steam_id') or 0) in live_records
            else item
            for item in game_items
        ]

    if active_platform != 'all':
        game_items = [
            item for item in game_items
            if game_matches_platform_filter(item, active_platform)
        ]

    if active_price != 'all':
        game_items = [
            item for item in game_items
            if price_filter_bucket(item) == active_price
        ]

    if active_discount != 'all':
        game_items = [
            item for item in game_items
            if game_matches_discount_filter(item, active_discount)
        ]

    if active_quality == 'verified':
        game_items = [
            item for item in game_items
            if visible_data_quality_score(item) >= 12
        ]
    elif active_quality == 'good':
        game_items = [
            item for item in game_items
            if visible_data_quality_score(item) >= 10
        ]
    elif active_quality == 'raw':
        game_items = [
            item for item in game_items
            if visible_data_quality_score(item) < 10
        ]

    if active_sort == 'rating':
        game_items = sorted(game_items, key=sort_key_rating)
    elif active_sort == 'new':
        game_items = sorted(game_items, key=sort_key_release)
    elif active_sort == 'name':
        game_items = sorted(game_items, key=lambda item: item.get('game_name', '').casefold())
    else:
        def live_popularity_key(item):
            try:
                steam_id = int(item.get('steam_id') or 0)
            except (TypeError, ValueError):
                steam_id = 0
            live = live_ranks.get(steam_id)
            if live:
                return (
                    0,
                    int(live.get('weekly_rank') or 9999),
                    -int(live.get('current_players') or 0),
                    sort_key_popular(item),
                )
            return (1, 9999, 0, sort_key_popular(item))

        game_items = sorted(game_items, key=live_popularity_key)

    return tuple(game_items)


def enrich_game_with_steam_details(game, allow_network=True):
    enriched = dict(game)
    details = fetch_steam_details(enriched.get('steam_id'), allow_network=allow_network)
    manual = MANUAL_GAME_OVERRIDES.get(canonical_game_name(enriched.get('game_name') or '')) or {}
    has_manual_release = bool(manual.get('release'))
    has_manual_price = bool(manual.get('price_label')) or enriched.get('price_source') == 'manual'
    if details.get('release') and is_real_release_date(details['release']) and not has_manual_release:
        enriched['release'] = details['release']
        enriched['display_release'] = details['release']
        enriched['release_label'] = f"Реліз: {details['release']}"
    if details.get('price_tier') and not has_manual_price:
        enriched['price_tier'] = details['price_tier']
    if details.get('price_label') and not has_manual_price:
        enriched['price_label'] = details['price_label']
        enriched['price_source'] = 'steam'
        enriched['price_tier'] = price_tier_from_label(
            details['price_label'],
            repair_text(enriched.get('price_tier') or 'Платні'),
        )
    if details.get('image'):
        enriched['image'] = details['image']
    resolved_image = best_game_image(enriched)
    if resolved_image:
        enriched['image'] = resolved_image
    enriched['rating_label'] = rating_label(enriched)
    enriched['display_release'] = display_release_date(enriched)
    enriched['release_label'] = release_label(enriched)
    enriched['data_quality'] = {
        'release': is_real_release_date(enriched.get('release')),
        'price': parse_uah_price(enriched.get('price_label')) is not None,
        'rating': rating_value(enriched) > 0,
        'steam_id': bool(enriched.get('steam_id')),
        'image': bool(best_game_image(enriched)),
    }
    attach_data_quality_metadata(enriched)
    return enriched


def enrich_games_for_sorting(games, limit=80):
    enriched_games = []
    live_steam_fetches = 0
    for game in games:
        steam_cache_key = str(game.get('steam_id') or '')
        if steam_cache_key in STEAM_DETAILS_CACHE or live_steam_fetches < limit:
            if steam_cache_key not in STEAM_DETAILS_CACHE:
                live_steam_fetches += 1
            enriched_games.append(enrich_game_with_steam_details(game, allow_network=steam_cache_key not in STEAM_DETAILS_CACHE))
        else:
            enriched_games.append(game)
    return enriched_games


def pick_games_by_name(catalog, names, limit=6):
    picked = []
    used = set()
    for wanted in names:
        wanted_key = wanted.casefold()
        match = next(
            (
                game for game in catalog
                if game['game_slug'] not in used
                and (
                    game.get('game_name', '').casefold() == wanted_key
                    or wanted_key in game.get('game_name', '').casefold()
                )
            ),
            None,
        )
        if match:
            picked.append(match)
            used.add(match['game_slug'])
        if len(picked) >= limit:
            break
    return picked


def fill_collection(catalog, games, limit=6, genre=None, category=None):
    used = {game['game_slug'] for game in games}
    fallback = [
        game for game in catalog
        if game['game_slug'] not in used
        and (genre is None or genre.casefold() in game.get('genre', '').casefold())
        and (category is None or game.get('category') == category)
    ]
    fallback.sort(key=lambda item: (rating_value(item), release_value(item)), reverse=True)
    return (games + fallback)[:limit]


def build_home_collections(catalog):
    latest_steam = [
        game for game in sorted(catalog, key=release_value, reverse=True)
        if game.get('category') == 'Релізи'
    ][:6]

    specs = [
        {
            'title': 'Популярне цього тижня',
            'subtitle': 'Ігри, які швидко дають зрозумілий старт і багато активності.',
            'accent': 'blue',
            'games': fill_collection(catalog, pick_games_by_name(catalog, [
                'Counter-Strike 2', 'Dota 2', 'PUBG: BATTLEGROUNDS', 'Apex Legends', 'Rust', 'Grand Theft Auto V'
            ]), genre='Steam топ'),
        },
        {
            'title': 'Найкраще для слабкого ПК',
            'subtitle': 'Легкі, виразні й не надто вимогливі ігри для стабільного FPS.',
            'accent': 'green',
            'games': fill_collection(catalog, pick_games_by_name(catalog, [
                'Terraria', 'Stardew Valley', 'Hades', 'Hollow Knight', 'Cuphead', 'Left 4 Dead 2'
            ]), genre='Інді'),
        },
        {
            'title': 'Нові релізи Steam',
            'subtitle': 'Свіжі сторінки з каталогу, щоб швидко відмітити цікаве.',
            'accent': 'cyan',
            'games': latest_steam,
        },
        {
            'title': 'Ігри для проходження з друзями',
            'subtitle': 'Кооператив, вечірні сесії й проєкти, де веселіше не одному.',
            'accent': 'purple',
            'games': fill_collection(catalog, pick_games_by_name(catalog, [
                'It Takes Two', 'Among Us', 'Lethal Company', 'Sea of Thieves', 'Valheim', 'Left 4 Dead 2'
            ]), genre='Кооператив'),
        },
        {
            'title': 'Найкращі RPG',
            'subtitle': 'Великі світи, розвиток героя і рішення, які хочеться обговорити.',
            'accent': 'gold',
            'games': fill_collection(catalog, pick_games_by_name(catalog, [
                'The Witcher 3', 'ELDEN RING', 'Baldur', 'Divinity', 'Persona 5 Royal', 'Hogwarts Legacy'
            ]), genre='RPG'),
        },
        {
            'title': 'Схоже на Minecraft / GTA / The Witcher',
            'subtitle': 'Коли хочеться знайомого настрою, але іншої пригоди.',
            'accent': 'red',
            'games': fill_collection(catalog, pick_games_by_name(catalog, [
                'Minecraft Dungeons', 'Terraria', 'Valheim', 'Red Dead Redemption 2',
                'Grand Theft Auto V', 'Kingdom Come', 'The Witcher 3'
            ]), limit=6),
        },
    ]

    return [spec for spec in specs if spec['games']]


HOME_EDITORIAL_GAME_NAMES = {
    canonical_game_name(name)
    for name in {
        'Counter-Strike 2', 'Dota 2', 'PUBG: BATTLEGROUNDS', 'Apex Legends',
        'Rust', 'Grand Theft Auto V', 'Terraria', 'Stardew Valley', 'Hades',
        'Hollow Knight', 'Cuphead', 'Left 4 Dead 2', 'It Takes Two',
        'Among Us', 'Lethal Company', 'Sea of Thieves', 'Valheim',
        'The Witcher 3', 'ELDEN RING', 'Baldur', 'Divinity',
        'Persona 5 Royal', 'Hogwarts Legacy', 'Minecraft Dungeons',
        'Red Dead Redemption 2', 'Kingdom Come', 'MECCHA CHAMELEON',
        'Cyberpunk 2077', '007 First Light', 'Forza Horizon 6',
    }
}


@lru_cache(maxsize=1)
def lightweight_home_catalog():
    """Build the home feed without inflating the full 90k-game cache."""
    selected = {}
    latest = []
    for raw in ARTICLES:
        if not raw.get('game_name') or not raw.get('game_slug'):
            continue
        key = canonical_game_name(raw.get('game_name') or '')
        if key in HOME_EDITORIAL_GAME_NAMES and key not in selected:
            selected[key] = normalize_game_record(raw)
        if repair_text(raw.get('category') or '') == 'Релізи':
            latest.append(raw)
    latest.sort(key=lambda item: str(item.get('release') or item.get('date') or ''), reverse=True)
    for raw in latest[:12]:
        key = canonical_game_name(raw.get('game_name') or '')
        selected.setdefault(key, normalize_game_record(raw))
    return list(selected.values())


@lru_cache(maxsize=1)
def lightweight_game_slug_index():
    index = {}
    for raw in ARTICLES:
        slug = raw.get('game_slug')
        if not slug:
            continue
        existing = index.get(slug)
        if existing is None:
            index[slug] = raw
            continue
        existing_is_import = repair_text(existing.get('category') or '') == 'Steam'
        raw_is_editorial = repair_text(raw.get('category') or '') != 'Steam'
        if existing_is_import and raw_is_editorial:
            index[slug] = raw
    return index


def lightweight_similar_games(game_item, limit=6):
    genre = repair_text(game_item.get('genre') or '')
    platforms = set(game_item.get('platforms') or [])
    candidates = []
    seen = {game_item.get('game_slug')}
    for raw in ARTICLES:
        slug = raw.get('game_slug')
        if not slug or slug in seen or not raw.get('game_name'):
            continue
        raw_genre = repair_text(raw.get('genre') or '')
        raw_platforms = set(raw.get('platforms') or [])
        if raw_genre != genre and not (platforms and raw_platforms & platforms):
            continue
        seen.add(slug)
        candidates.append(normalize_game_record(raw))
        if len(candidates) >= 240:
            break
    return sorted(candidates, key=rating_value, reverse=True)[:limit]


def warm_catalog_caches():
    try:
        game_catalog()
        game_filter_data()
        catalog_quality_summary()
        lightweight_home_catalog()
        lightweight_game_slug_index()
    except Exception:
        pass


warm_catalog_caches()


def fit_reasons(game):
    reasons = []
    genre = game.get('genre', '')
    mode = game.get('mode', '')
    platforms = game.get('platforms', [])

    if 'кооп' in mode.casefold() or 'онлайн' in mode.casefold() or 'Кооператив' in genre:
        reasons.append('Підійде, якщо хочеш грати з друзями або в онлайні.')
    else:
        reasons.append('Підійде для спокійного проходження у власному темпі.')

    if 'Інді' in genre or game.get('game_name') in ['Terraria', 'Stardew Valley', 'Hades', 'Hollow Knight']:
        reasons.append('Добрий варіант для коротких сесій і слабшого ПК.')
    elif 'RPG' in genre:
        reasons.append('Підійде, якщо хочеш розвиток героя, квести й довгу пригоду.')
    elif 'Шутер' in genre or 'Екшен' in genre:
        reasons.append('Підійде, якщо хочеш швидкий темп і активний геймплей.')
    else:
        reasons.append('Має зрозумілий старт і не вимагає довго розбиратися.')

    if platforms:
        reasons.append(f"Доступна на {', '.join(platforms[:3])}.")

    return reasons[:3]


def mood_tags(game):
    text = f"{game.get('game_name', '')} {game.get('genre', '')} {game.get('summary', '')} {game.get('mode', '')}".casefold()
    tags = []
    if any(word in text for word in ['stardew', 'lofi', 'sim', 'симулятор', 'cozy', 'terraria']):
        tags.append('спокійна')
    if any(word in text for word in ['horror', 'resident', 'silent', 'dead', 'hunt', '7 days']):
        tags.append('напружена')
    if any(word in text for word in ['among', 'party', 'co-op', 'кооп', 'friends', 'друз']):
        tags.append('для вечора з друзями')
    if any(word in text for word in ['rpg', 'story', 'persona', 'witcher', 'red dead', 'kingdom']):
        tags.append('сюжетна')
    if any(word in text for word in ['hades', 'cuphead', 'souls', 'elden', 'sekiro']):
        tags.append('складна')
    if any(word in text for word in ['hollow', 'outer wilds', 'no man', 'cyberpunk']):
        tags.append('атмосферна')
    if not tags:
        tags = ['активна', 'короткі сесії']
    return tags[:3]


def recommendation_reason(game):
    genre = game.get('genre', '')
    name = game.get('game_name', '')
    if 'RPG' in genre:
        return 'Бо ти любиш великі світи й розвиток героя.'
    if 'Кооператив' in genre or 'онлайн' in game.get('mode', '').casefold():
        return 'Добре грається в кооперативі або з друзями.'
    if name in ['Terraria', 'Stardew Valley', 'Hades', 'Hollow Knight']:
        return 'Підходить для слабшого ПК і коротких сесій.'
    if 'Шутер' in genre or 'Екшен' in genre:
        return 'Підійде, якщо хочеш швидкий темп і активний геймплей.'
    return 'Схожа на ігри, які часто додають у список GameHub.'


def build_personal_feed(catalog):
    return {
        'continue': pick_games_by_name(catalog, ['Forza Horizon 6', 'MECCHA CHAMELEON', 'Red Dead Redemption 2'], limit=3),
        'release_matches': [
            game for game in sorted(catalog, key=release_value, reverse=True)
            if game.get('category') == 'Релізи'
        ][:4],
        'discount_watch': pick_games_by_name(catalog, ['Hades', 'Terraria', 'The Witcher 3', 'Cyberpunk 2077'], limit=4),
        'friends_play': pick_games_by_name(catalog, ['Counter-Strike 2', 'Dota 2', 'Lethal Company', 'Sea of Thieves'], limit=4),
        'favorite_genres': fill_collection(catalog, pick_games_by_name(catalog, ['ELDEN RING', 'The Witcher 3', 'Persona 5 Royal', 'Hogwarts Legacy'], limit=4), genre='RPG', limit=4),
    }


def build_collections(catalog):
    specs = [
        ('must-play', '10 ігор, у які варто зіграти хоча б раз', 'Сильні, впізнавані ігри для базової бібліотеки.', ['Red Dead Redemption 2', 'The Witcher 3', 'ELDEN RING', 'Cyberpunk 2077', 'Hades', 'Stardew Valley']),
        ('one-evening', 'Ігри на один вечір', 'Короткі або сесійні ігри, які не вимагають тижнів.', ['Hades', 'Cuphead', 'Among Us', 'Left 4 Dead 2', 'Lethal Company', 'Terraria']),
        ('free', 'Найкращі безкоштовні ігри', 'Для старту без покупки: онлайн, командні матчі й активні спільноти.', ['Counter-Strike 2', 'Dota 2', 'Apex Legends', 'PUBG: BATTLEGROUNDS', 'War Thunder', 'Team Fortress 2']),
        ('after-minecraft', 'Що пограти після Minecraft', 'Будівництво, виживання, крафт і свобода дій.', ['Terraria', 'Valheim', 'Minecraft Dungeons', 'No Man\'s Sky', 'Raft', 'The Forest']),
        ('laptop', 'Топ ігор для ноутбука', 'Менш вимогливі ігри з хорошим темпом і зрозумілим стартом.', ['Stardew Valley', 'Terraria', 'Hades', 'Hollow Knight', 'Slay the Spire', 'Cuphead']),
    ]
    return [
        {
            'slug': slug,
            'title': title,
            'subtitle': subtitle,
            'games': fill_collection(catalog, pick_games_by_name(catalog, names, limit=6), limit=6),
        }
        for slug, title, subtitle, names in specs
    ]


def build_category_showcase(category_name, articles):
    games = [item for item in articles if item.get('game_name')]
    best = sorted(games, key=rating_value, reverse=True)[:6]
    newest = sorted(games, key=release_value, reverse=True)[:6]
    low_pc = [game for game in games if any(tag in mood_tags(game) for tag in ['спокійна', 'короткі сесії'])][:6]
    coop = [game for game in games if 'кооп' in game.get('mode', '').casefold() or 'друз' in game.get('summary', '').casefold()][:6]
    ukrainian = games[:6]
    return {
        'intro': f"{category_name} — це добірка для швидкого вибору без зайвого шуму: найкращі ігри, новинки та варіанти під різний настрій.",
        'best': best,
        'newest': newest,
        'low_pc': low_pc,
        'coop': coop,
        'ukrainian': ukrainian,
    }


@app.template_filter('player_count')
def format_player_count(value):
    try:
        return f"{int(value or 0):,}".replace(',', ' ')
    except (TypeError, ValueError):
        return '0'


def format_live_timestamp(value):
    value = str(value or '').strip()
    if not value:
        return 'очікуємо перше оновлення'
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed.astimezone().strftime('%d.%m.%Y · %H:%M')
    except ValueError:
        return value


def merge_live_game_record(game, live):
    merged = dict(game or {})
    if not live:
        merged.setdefault('current_players', 0)
        merged.setdefault('peak_24h', 0)
        return merged

    if live.get('name') and not merged.get('game_name'):
        merged['game_name'] = live['name']
    if live.get('image'):
        merged['image'] = live['image']
    if live.get('background'):
        merged['hero_image'] = live['background']
    quality = merged.get('data_quality') if isinstance(merged.get('data_quality'), dict) else {}
    verified_record = merged.get('data_quality_label') == 'Перевірено'
    if live.get('short_description') and (not merged.get('summary') or not verified_record):
        merged['summary'] = live['short_description']
    if live.get('release_date'):
        merged['steam_release'] = live['release_date']
        if not merged.get('release') or not quality.get('release'):
            merged['release'] = live['release_date']
            merged['display_release'] = live['release_date']
            merged['release_label'] = f"Реліз: {live['release_date']}"
    if live.get('price_label'):
        merged['price_label'] = live['price_label']
        merged['price_source'] = 'steam-live'
        merged['price_tier'] = price_tier_from_label(live['price_label'], merged.get('price_tier') or 'Платні')

    merged.update({
        'current_players': int(live.get('current_players') or 0),
        'peak_24h': int(live.get('peak_24h') or live.get('current_players') or 0),
        'steam_weekly_peak': int(live.get('steam_peak') or 0),
        'steam_weekly_rank': live.get('weekly_rank'),
        'previous_week_rank': live.get('previous_week_rank'),
        'live_updated_at': live.get('players_updated_at') or live.get('chart_updated_at') or '',
        'live_updated_label': format_live_timestamp(live.get('players_updated_at') or live.get('chart_updated_at')),
        'live_genres': live.get('genres') or [],
        'live_categories': live.get('categories') or [],
        'developers': live.get('developers') or [],
        'publishers': live.get('publishers') or [],
        'requirements_pc': live.get('requirements_pc') or '',
        'screenshots': live.get('screenshots') or [],
        'trailer_url': live.get('trailer_url') or '',
        'metacritic_score': live.get('metacritic_score'),
        'recommendations_total': int(live.get('recommendations_total') or 0),
        'live_source': 'Офіційний Steam API',
    })
    merged['rating_label'] = rating_label(merged)
    attach_data_quality_metadata(merged)
    return merged


def build_live_home_trending(catalog, limit=3):
    catalog_by_steam = {
        int(item.get('steam_id')): item
        for item in catalog
        if str(item.get('steam_id') or '').isdigit()
    }
    rows = get_live_trending(limit)
    output = []
    for row in rows:
        steam_id = int(row.get('appid') or 0)
        base = merge_live_game_record(catalog_by_steam.get(steam_id, {}), row)
        name = row.get('name') or base.get('game_name') or f'Steam App {steam_id}'
        rank = int(row.get('weekly_rank') or len(output) + 1)
        players = int(row.get('current_players') or 0)
        peak = int(row.get('peak_24h') or row.get('steam_peak') or players)
        genre = base.get('genre') or ((row.get('genres') or ['Steam'])[0])
        summary = (
            f"{name} посідає #{rank} в офіційному тижневому рейтингу Steam. "
            f"Зараз у грі {format_player_count(players)} користувачів; "
            f"зафіксований пік — {format_player_count(peak)}."
        )
        game_slug = base.get('game_slug')
        output.append({
            **base,
            'game_name': name,
            'steam_id': steam_id,
            'game_slug': game_slug or f'steam-app-{steam_id}',
            'genre': genre,
            'kicker': 'ГРА ТИЖНЯ · #1 У STEAM' if rank == 1 else f'#{rank} У STEAM',
            'summary': summary,
            'card_summary': row.get('short_description') or summary,
            'metric': f"{format_player_count(players)} ГРАВЦІВ ЗАРАЗ",
            'metric_short': f"{format_player_count(players)} онлайн",
            'meta_items': [genre, f"#{rank} цього тижня", f"{format_player_count(players)} гравців зараз"],
            'image': row.get('image') or base.get('image') or '/static/games/game-cover-fallback.svg',
            'hero_image': row.get('background') or row.get('image') or base.get('image') or '/static/games/game-cover-fallback.svg',
            'href': url_for('game', game_slug=game_slug) if game_slug else url_for('games', sort='popular'),
            'weekly_rank': rank,
            'current_players': players,
            'peak_24h': peak,
            'live_updated_label': format_live_timestamp(row.get('players_updated_at') or row.get('chart_updated_at')),
        })

    if output:
        return output

    # The first startup is served immediately while the background updater is
    # filling SQLite.  This fallback disappears after the first successful run.
    fallback = []
    catalog_by_name = {
        canonical_game_name(item.get('game_name') or ''): item
        for item in catalog if item.get('game_name')
    }
    for item in STEAMDB_TRENDING_WEEK[:limit]:
        base = catalog_by_name.get(canonical_game_name(item.get('game_name') or ''), {})
        fallback.append({
            **base,
            **item,
            'href': url_for('game', game_slug=base['game_slug']) if base.get('game_slug') else url_for('games', sort='popular'),
            'live_updated_label': 'оновлення запускається',
        })
    return fallback


@app.context_processor
def inject_user():
    return {
        'logged_in': bool(session.get('user')),
        'current_user': session.get('user'),
        'category_slug': get_category_slug,
        'mood_tags': mood_tags,
        'recommendation_reason': recommendation_reason,
    }


@app.route('/')
@cache_html_page(_PAGE_CACHE_TTL_SECONDS)
def home():
    recent_articles = []
    catalog = lightweight_home_catalog()
    steamdb_trending = build_live_home_trending(catalog, limit=3)
    game_of_week = steamdb_trending[0]
    spotlight = steamdb_trending
    collections = build_home_collections(catalog)
    live_status = live_data_status()
    return render_template(
        'pages/home.html',
        articles=recent_articles,
        total_articles=len(ARTICLES),
        category_count=len(CATEGORIES),
        game_of_week=game_of_week,
        spotlight=spotlight,
        steamdb_trending=steamdb_trending,
        collections=collections,
        live_status=live_status,
        live_updated_label=format_live_timestamp(live_status.get('last_success')),
    )


@app.route('/categories')
def categories():
    cats = [{'name': name, 'slug': meta['slug'], 'image': meta['image'], 'desc': meta['desc']} for name, meta in CATEGORIES.items()]
    return render_template('pages/categories.html', categories=cats)


@app.route('/about')
def about():
    return render_template('pages/about.html')


@app.route('/category/<category_slug>')
def category(category_slug):
    category_name = next((name for name, meta in CATEGORIES.items() if meta.get('slug') == category_slug), None)
    if category_name is None:
        abort(404)

    category_game_filters = {
        'indie': 'Інді',
        'rpg': 'RPG',
        'action': 'Екшен',
        'strategy': 'Стратегія',
        'shooters': 'Шутер',
        'simulators': 'Симулятор',
        'racing': 'Перегони',
        'horror': 'Хорор',
        'adventure': 'Пригоди',
        'mobile': 'Мобільні ігри',
    }
    if category_slug in category_game_filters:
        return redirect(url_for('games', genre=category_game_filters[category_slug]))

    filtered = sorted([a for a in ARTICLES if a.get('category') == category_name], key=lambda x: x.get('date', ''), reverse=True)
    showcase = build_category_showcase(category_name, filtered)
    updated_at = filtered[0].get('date') if filtered else ''
    return render_template('pages/category.html', category=category_name, articles=filtered, category_meta=CATEGORIES[category_name], showcase=showcase, updated_at=updated_at)


@app.route('/collections')
def collections():
    return render_template('pages/collections.html', collections=build_collections(game_catalog()))


@app.route('/articles')
@cache_html_page(_PAGE_CACHE_TTL_SECONDS)
def articles():
    journal_articles = [
        normalize_article_record(article) for article in ARTICLES
        if repair_text(article.get('category') or '') != 'Steam'
        and not str(article.get('slug') or '').startswith(('steam-app-', 'steam-library-'))
    ]
    active_type = request.args.get('type', '').strip()
    active_query = repair_text(request.args.get('q', '') or '').strip()
    if active_type:
        journal_articles = [
            article for article in journal_articles
            if repair_text(article.get('category') or '') == active_type
        ]
    if active_query:
        query = active_query.casefold()
        journal_articles = [
            article for article in journal_articles
            if query in repair_text(' '.join(str(article.get(key) or '') for key in ('title', 'game_name', 'genre', 'summary', 'content'))).casefold()
        ]
    sorted_articles = sorted(journal_articles, key=lambda x: x.get('date', ''), reverse=True)
    real_games = [a for a in sorted_articles if a['game_name']]
    genres = sorted({a['genre'] for a in real_games if a.get('genre')})
    priority = ['Екшен', 'RPG', 'Шутер', 'Пригоди', 'Інді', 'Кооператив', 'Стратегія', 'Симулятор', 'Перегони', 'Steam топ']
    visible_genres = [genre for genre in priority if genre in genres]
    visible_genres += [genre for genre in genres if genre not in visible_genres][:4]
    more_genres = [genre for genre in genres if genre not in visible_genres]
    years = sorted({(a.get('release') or a.get('date', ''))[:4] for a in real_games if (a.get('release') or a.get('date', ''))[:4].isdigit()}, reverse=True)[:8]
    platforms = ['PC', 'PS5', 'Xbox', 'Switch', 'Mobile']
    per_page = 24
    try:
        page = max(1, int(request.args.get('page', 1)))
    except ValueError:
        page = 1
    total_articles = len(sorted_articles)
    total_pages = max(1, (total_articles + per_page - 1) // per_page)
    page = min(page, total_pages)
    start = (page - 1) * per_page
    visible_articles = sorted_articles[start:start + per_page]
    return render_template(
        'pages/articles.html',
        articles=visible_articles,
        categories=CATEGORIES,
        genres=genres,
        visible_genres=visible_genres,
        more_genres=more_genres,
        years=years,
        platforms=platforms,
        page=page,
        total_pages=total_pages,
        total_articles=total_articles,
        active_type=active_type,
        active_query=active_query,
    )


@app.route('/games')
@cache_html_page(_PAGE_CACHE_TTL_SECONDS)
def games():
    all_game_items = game_catalog()
    price_options = PRICE_FILTER_OPTIONS
    quality_options = QUALITY_FILTER_OPTIONS
    sort_options = [
        ('popular', 'За популярністю'),
        ('rating', 'За оцінкою'),
        ('new', 'За датою виходу'),
        ('name', 'За назвою'),
    ]
    price_labels = PRICE_FILTER_LABELS
    platform_options = ['all', 'PC', 'PS5', 'Xbox', 'Switch', 'Mobile']

    def clean_arg(name, default=''):
        return repair_text(request.args.get(name, default) or '').strip()

    active_price = clean_arg('price', 'all')
    active_price = PRICE_FILTER_ALIASES.get(active_price, active_price)
    if active_price not in price_options:
        active_price = 'all'

    active_discount = clean_arg('discount', 'all')
    if active_discount not in DISCOUNT_FILTER_OPTIONS:
        active_discount = 'all'

    active_platform = clean_arg('platform', 'all')
    if active_platform not in platform_options:
        active_platform = 'all'

    active_quality = clean_arg('quality', 'all')
    if active_quality not in dict(quality_options):
        active_quality = 'all'

    active_sort = clean_arg('sort', 'popular')
    if active_sort == 'relevance':
        active_sort = 'popular'
    if active_sort not in dict(sort_options):
        active_sort = 'popular'

    genres, genre_counts, genre_index = game_filter_data()
    genres = list(genres)
    active_genre = clean_arg('genre', 'all')
    if active_genre not in genre_counts:
        active_genre = 'all'

    # The catalog cache already carries curated release/price/activity fields.
    # Re-enriching tens of thousands of games on every filter click made the
    # archive feel slow without improving the visible result enough.
    game_items = filtered_game_items(active_genre, active_platform, active_price, active_sort, active_quality)

    per_page = 24
    try:
        page = max(1, int(request.args.get('page', 1)))
    except ValueError:
        page = 1
    total_games = len(game_items)
    total_pages = max(1, (total_games + per_page - 1) // per_page)
    page = min(page, total_pages)
    start = (page - 1) * per_page
    visible_games = [
        enrich_game_with_steam_details(game, allow_network=False)
        for game in game_items[start:start + per_page]
    ]
    visible_steam_ids = [
        int(game.get('steam_id'))
        for game in visible_games
        if str(game.get('steam_id') or '').isdigit()
    ]
    live_games = get_live_games(visible_steam_ids)
    visible_games = [
        merge_live_game_record(game, live_games.get(int(game.get('steam_id') or 0)))
        for game in visible_games
    ]
    return render_template(
        'pages/games.html',
        games=visible_games,
        genres=genres,
        genre_counts=genre_counts,
        active_genre=active_genre,
        active_price=active_price,
        active_platform=active_platform,
        active_quality=active_quality,
        active_sort=active_sort,
        active_discount=active_discount,
        price_options=price_options,
        price_labels=price_labels,
        discount_options=DISCOUNT_FILTER_OPTIONS,
        discount_labels=DISCOUNT_FILTER_LABELS,
        quality_options=quality_options,
        quality_labels=dict(quality_options),
        platform_options=platform_options,
        sort_options=sort_options,
        sort_labels=dict(sort_options),
        filter_total=len(all_game_items),
        quality_summary=catalog_quality_summary(),
        total_games=total_games,
        total_library_games=len(all_game_items),
        per_page=per_page,
        page=page,
        total_pages=total_pages,
    )


@app.route('/search')
@cache_html_page(_PAGE_CACHE_TTL_SECONDS)
def search():
    query = request.args.get('q', '').strip()
    results = []
    games = game_catalog()
    suggestions = []
    section_results = []
    popular_queries = ['Minecraft', 'GTA', 'RPG', 'кооператив', 'слабкий ПК', 'нові релізи']
    if query:
        q = repair_text(query).casefold()
        journal_articles = [
            normalize_article_record(article) for article in ARTICLES
            if repair_text(article.get('category') or '') != 'Steam'
            and not str(article.get('slug') or '').startswith(('steam-app-', 'steam-library-'))
        ]
        results = [
            article for article in journal_articles
            if q in repair_text(article.get('title') or '').casefold()
            or q in repair_text(article.get('category') or '').casefold()
            or q in repair_text(article.get('content') or '').casefold()
            or q in repair_text(article.get('game_name') or '').casefold()
            or q in repair_text(article.get('genre') or '').casefold()
        ][:40]
        suggestions = [
            game for game in games
            if q in repair_text(game.get('game_name') or '').casefold()
            or q in repair_text(game.get('summary') or '').casefold()
            or q in repair_text(game.get('genre') or '').casefold()
        ][:6]
        sections = [
            {'title': 'Добірки', 'text': 'Редакційні списки ігор під різні ситуації.', 'url': url_for('collections'), 'keywords': 'добірки колекції список minecraft laptop безкоштовні'},
            {'title': 'Жанри', 'text': 'Категорії з поясненнями, новинками та найкращими іграми.', 'url': url_for('categories'), 'keywords': 'жанри rpg шутери інді кооператив'},
            {'title': 'Релізи', 'text': 'Календар майбутніх ігор зі статусами.', 'url': url_for('releases'), 'keywords': 'релізи календар скоро дата'},
            {'title': 'Пошук команди', 'text': 'Підбір напарників за грою, платформою та стилем.', 'url': url_for('tools'), 'keywords': 'команда напарник кооператив друзі'},
            {'title': 'Профіль', 'text': 'Особиста бібліотека, статуси ігор і статистика.', 'url': url_for('dashboard'), 'keywords': 'профіль бібліотека статистика'},
        ]
        section_results = [item for item in sections if q in item['title'].lower() or q in item['text'].lower() or q in item['keywords']]
    return render_template('pages/search.html', query=query, results=results, suggestions=suggestions, popular_queries=popular_queries, section_results=section_results)


@app.route('/api/articles')
def api_articles():
    try:
        page = max(1, int(request.args.get('page', 1)))
    except ValueError:
        page = 1
    try:
        limit = int(request.args.get('limit', 20))
    except ValueError:
        limit = 20
    limit = min(max(limit, 1), 100)

    query = repair_text(request.args.get('q', '') or '').strip().casefold()
    category = repair_text(request.args.get('category', '') or '').strip()
    genre = repair_text(request.args.get('genre', '') or '').strip()

    items = ARTICLES
    if category:
        items = [item for item in items if repair_text(item.get('category') or '') == category]
    if genre:
        items = [item for item in items if repair_text(item.get('genre') or '') == genre]
    if query:
        items = [
            item for item in items
            if query in repair_text(' '.join(str(item.get(key) or '') for key in ('title', 'game_name', 'category', 'genre', 'summary'))).casefold()
        ]

    total = len(items)
    total_pages = max(1, (total + limit - 1) // limit)
    page = min(page, total_pages)
    start = (page - 1) * limit
    return jsonify({
        'articles': items[start:start + limit],
        'page': page,
        'limit': limit,
        'total': total,
        'total_pages': total_pages,
    })


@app.route('/api/articles/<int:article_id>')
def api_article(article_id):
    article = next((a for a in ARTICLES if a['id'] == article_id), None)
    if not article:
        abort(404)
    return jsonify(article)


@app.route('/api/live-stats')
def api_live_stats():
    raw_appids = request.args.get('appids', '')
    appids = []
    for value in raw_appids.split(','):
        value = value.strip()
        if value.isdigit() and int(value) > 0:
            appids.append(int(value))
    if appids:
        rows = list(get_live_games(appids).values())
    else:
        rows = get_live_trending(10)
    games_payload = [
        {
            'appid': int(row.get('appid') or 0),
            'name': row.get('name') or '',
            'current_players': int(row.get('current_players') or 0),
            'peak_24h': int(row.get('peak_24h') or 0),
            'weekly_rank': row.get('weekly_rank'),
            'price_label': row.get('price_label') or '',
            'release_date': row.get('release_date') or '',
            'updated_at': row.get('players_updated_at') or row.get('chart_updated_at') or '',
        }
        for row in rows
    ]
    return jsonify({'status': live_data_status(), 'games': games_payload})


@app.route('/articles/<int:article_id>')
def article_legacy(article_id):
    article_item = next((a for a in ARTICLES if a['id'] == article_id), None)
    if not article_item:
        abort(404)
    return redirect(url_for('article', slug=article_item.get('slug') or article_item['id']))


@app.route('/articles/<slug>')
@cache_html_page(_PAGE_CACHE_TTL_SECONDS)
def article(slug):
    article_item = next((normalize_article_record(a) for a in ARTICLES if str(a.get('slug')) == slug), None)
    if not article_item:
        abort(404)
    journal_articles = [
        normalize_article_record(article) for article in ARTICLES
        if repair_text(article.get('category') or '') != 'Steam'
        and not str(article.get('slug') or '').startswith(('steam-app-', 'steam-library-'))
    ]
    recent = sorted(journal_articles, key=lambda x: x.get('date', ''), reverse=True)[:5]
    similar = [
        a for a in journal_articles
        if a.get('slug') != article_item.get('slug')
        and a.get('game_name')
        and (
            repair_text(a.get('genre')) == repair_text(article_item.get('genre'))
            or repair_text(a.get('category')) == repair_text(article_item.get('category'))
        )
    ][:3]
    read_minutes = max(2, round(len(article_item.get('content', '').split()) / 180))
    article_toc = ['Коротко про гру', 'Кому підійде', 'Що варто знати']
    return render_template(
        'pages/article.html',
        article=article_item,
        ARTICLES=recent,
        similar=similar,
        read_minutes=read_minutes,
        article_toc=article_toc,
    )


@app.route('/games/<game_slug>')
@cache_html_page(_PAGE_CACHE_TTL_SECONDS)
def game(game_slug):
    game_articles = [
        normalize_article_record(article)
        for article in ARTICLES
        if article.get('game_slug') == game_slug
        and repair_text(article.get('category') or '') != 'Steam'
        and not str(article.get('slug') or '').startswith(('steam-app-', 'steam-library-'))
    ]
    raw_game = lightweight_game_slug_index().get(game_slug)
    if not raw_game:
        abort(404)
    game_item = normalize_game_record(raw_game)
    steam_id = game_item.get('steam_id')
    live_game = get_live_game(steam_id, refresh_if_stale=False) if steam_id else None
    game_item = merge_live_game_record(game_item, live_game)
    if game_slug == 'minecraft':
        return render_template('pages/minecraft.html', game=game_item, articles=game_articles)
    similar = lightweight_similar_games(game_item, limit=6)
    return render_template(
        'pages/game.html',
        game=game_item,
        live_game=live_game,
        live_status=live_data_status(),
        articles=game_articles,
        similar=similar,
        fit_reasons=fit_reasons(game_item),
    )


@app.route('/releases')
def releases():
    return render_template('pages/releases.html', releases=RELEASES, status_labels=RELEASE_STATUS_LABELS)


@app.route('/tools')
def tools():
    catalog = sorted(game_catalog(), key=lambda item: (rating_value(item), release_value(item)), reverse=True)[:90]
    return render_template('pages/tools.html', games=catalog)


@app.route('/register', methods=['GET', 'POST'])
def register():
    message = None
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '').strip()
        if not username or not password:
            message = 'Вкажіть нікнейм та пароль.'
        elif username in USERS:
            message = 'Такий нікнейм уже зайнятий. Спробуйте інший.'
        else:
            USERS[username] = password
            session['user'] = username
            return redirect(url_for('dashboard'))
    return render_template('pages/register.html', message=message)


@app.route('/login', methods=['GET', 'POST'])
def login():
    error = None
    next_page = request.args.get('next', url_for('dashboard'))
    if not is_safe_next_url(next_page):
        next_page = url_for('dashboard')
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        if not username or not password or USERS.get(username) != password:
            error = 'Неправильний нікнейм або пароль.'
        else:
            session['user'] = username
            form_next = request.form.get('next') or url_for('dashboard')
            if not is_safe_next_url(form_next):
                form_next = url_for('dashboard')
            return redirect(form_next)
    return render_template('pages/login.html', error=error, next=next_page)


@app.route('/logout')
def logout():
    session.pop('user', None)
    return redirect(url_for('home'))


@app.route('/dashboard')
@login_required
def dashboard():
    recent_articles = sorted(ARTICLES, key=lambda x: x.get('date', ''), reverse=True)[:4]
    return render_template('pages/dashboard.html', total_articles=len(ARTICLES), category_count=len(CATEGORIES), recent_articles=recent_articles)


@app.route('/scripts/<path:filename>')
def scripts(filename):
    return send_from_directory('scripts', filename)


@app.route('/styles/<path:filename>')
def styles(filename):
    return send_from_directory('styles', filename)


@app.route('/contact', methods=['GET', 'POST'])
def contact():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip()
        message = request.form.get('message', '').strip()
        if name and message:
            line = f"{datetime.utcnow().isoformat()} | {name} | {email} | {message}\n"
            with open('contacts.txt', 'a', encoding='utf-8') as f:
                f.write(line)
            return redirect(url_for('contact') + '?sent=1')
    return render_template('pages/contact.html', sent=request.args.get('sent'))


if __name__ == '__main__':
    start_background_refresh()
    app.run(debug=False)
