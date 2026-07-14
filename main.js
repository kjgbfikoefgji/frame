const darkModeToggle = document.getElementById('darkModeToggle');
const readingProgress = document.getElementById('readingProgress');
const prefersReducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
const lowPowerDevice = Boolean((navigator.hardwareConcurrency && navigator.hardwareConcurrency <= 4) || (navigator.deviceMemory && navigator.deviceMemory <= 4));
const motionEnabled = !prefersReducedMotion && !lowPowerDevice && window.matchMedia('(pointer: fine)').matches;
document.documentElement.classList.toggle('reduced-motion', !motionEnabled);
document.body.classList.add('js-enabled');

function markPageReady() {
  document.body.classList.remove('page-loading');
  document.body.classList.add('page-ready');
  document.documentElement.style.removeProperty('overflow');
  document.documentElement.style.removeProperty('overflow-y');
  document.body.style.removeProperty('overflow');
  document.body.style.removeProperty('overflow-y');
}

window.addEventListener('load', markPageReady);
window.addEventListener('pageshow', markPageReady);
window.setTimeout(markPageReady, 700);

function setDarkMode(enabled) {
  document.body.classList.toggle('dark-mode', enabled);
  document.body.classList.toggle('light-mode', !enabled);
  localStorage.setItem('gameHubThemeModeV2', enabled ? 'dark' : 'light');
  if (darkModeToggle) {
    darkModeToggle.textContent = enabled ? 'Світла' : 'Темна';
    darkModeToggle.setAttribute('aria-label', enabled ? 'Увімкнути світлу тему' : 'Увімкнути темну тему');
  }
}

const accentThemes = ['theme-cyberpunk', 'theme-rpg', 'theme-retro', 'theme-action'];
const accentLabels = ['Noir', 'RPG', 'Archive', 'Action'];
let accentIndex = Math.max(0, accentThemes.indexOf(localStorage.getItem('gameHubAccentThemeV1') || 'theme-cyberpunk'));

function applyAccentTheme(index) {
  accentThemes.forEach((theme) => document.body.classList.remove(theme));
  const theme = accentThemes[index % accentThemes.length];
  document.body.classList.add(theme);
  localStorage.setItem('gameHubAccentThemeV1', theme);
  if (darkModeToggle) darkModeToggle.textContent = accentLabels[index % accentLabels.length];
}

setDarkMode(true);
applyAccentTheme(accentIndex);

darkModeToggle?.addEventListener('click', () => {
  accentIndex = (accentIndex + 1) % accentThemes.length;
  applyAccentTheme(accentIndex);
});

function updateReadingProgress() {
  if (!readingProgress) return;
  const scrollTop = window.scrollY || document.documentElement.scrollTop;
  const maxScroll = document.documentElement.scrollHeight - window.innerHeight;
  const progress = maxScroll > 0 ? Math.min(100, Math.max(0, (scrollTop / maxScroll) * 100)) : 0;
  readingProgress.style.width = `${progress}%`;
}

window.addEventListener('scroll', updateReadingProgress, { passive: true });
window.addEventListener('resize', updateReadingProgress);
updateReadingProgress();

document.querySelectorAll('img').forEach((image, index) => {
  image.dataset.smoothImage = 'true';
  image.decoding = 'async';
  if (index > 0) image.loading = 'lazy';

  const markReady = () => image.classList.add('image-ready');
  const markError = () => {
    if (image.dataset.steamId) return;
    if (image.dataset.fallbackApplied === 'true') return;
    image.dataset.fallbackApplied = 'true';
    image.classList.add('image-error');
    image.src = '/static/games/game-cover-fallback.svg';
  };
  if (image.complete) markReady();
  else image.addEventListener('load', markReady, { once: true });
  image.addEventListener('error', markError, { once: true });
});

const motionMediaQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
const revealTargets = [...document.querySelectorAll('[data-reveal]')];

document.querySelectorAll([
  '.live-game-hero__panel',
  '.live-game-stats',
  '.live-game-section',
  '.live-game-sidebar > section',
  '.live-game-similar',
  '.library-game-card--frame',
].join(',')).forEach((element, index) => {
  if (element.matches('[data-reveal]')) return;
  element.classList.add('motion-reveal');
  element.dataset.reveal = '';
  element.style.setProperty('--motion-order', String(index % 4));
  revealTargets.push(element);
});

if (motionEnabled && 'IntersectionObserver' in window) {
  const revealObserver = new IntersectionObserver((entries, observer) => {
    entries.forEach((entry) => {
      if (!entry.isIntersecting) return;
      entry.target.classList.add('is-visible');
      observer.unobserve(entry.target);
    });
  }, { rootMargin: '0px 0px -7% 0px', threshold: 0.08 });
  revealTargets.forEach((element) => revealObserver.observe(element));
} else {
  revealTargets.forEach((element) => element.classList.add('is-visible'));
}

const motionHero = document.querySelector('[data-motion-hero]');
if (motionHero && motionEnabled) {
  let heroMotionFrame = 0;
  motionHero.addEventListener('pointermove', (event) => {
    const rect = motionHero.getBoundingClientRect();
    const x = (event.clientX - rect.left) / rect.width - 0.5;
    const y = (event.clientY - rect.top) / rect.height - 0.5;
    window.cancelAnimationFrame(heroMotionFrame);
    heroMotionFrame = window.requestAnimationFrame(() => {
      motionHero.style.setProperty('--hero-x', `${x * -16}px`);
      motionHero.style.setProperty('--hero-y', `${y * -12}px`);
    });
  });
  motionHero.addEventListener('pointerleave', () => {
    motionHero.style.setProperty('--hero-x', '0px');
    motionHero.style.setProperty('--hero-y', '0px');
  });
}

if (motionEnabled) {
  document.querySelectorAll('[data-tilt]').forEach((surface) => {
    let tiltFrame = 0;
    surface.addEventListener('pointermove', (event) => {
      const rect = surface.getBoundingClientRect();
      const x = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
      const y = Math.min(1, Math.max(0, (event.clientY - rect.top) / rect.height));
      window.cancelAnimationFrame(tiltFrame);
      tiltFrame = window.requestAnimationFrame(() => {
        surface.style.setProperty('--rx', `${(0.5 - y) * 4}deg`);
        surface.style.setProperty('--ry', `${(x - 0.5) * 5}deg`);
        surface.style.setProperty('--glare-x', `${x * 100}%`);
        surface.style.setProperty('--glare-y', `${y * 100}%`);
      });
    });
    surface.addEventListener('pointerleave', () => {
      surface.style.setProperty('--rx', '0deg');
      surface.style.setProperty('--ry', '0deg');
      surface.style.setProperty('--glare-x', '20%');
      surface.style.setProperty('--glare-y', '10%');
    });
  });
}

const frameMotionHome = document.querySelector('.frame-motion-home');
if (frameMotionHome && motionEnabled) {
  const sectionLinks = [...document.querySelectorAll('[data-section-link]')];
  const motionSections = [...document.querySelectorAll('[data-motion-section][id]')];
  let frameScrollFrame = 0;
  const updateFrameScrollState = () => {
    frameScrollFrame = 0;
    const maxScroll = Math.max(1, document.documentElement.scrollHeight - window.innerHeight);
    const progress = Math.min(1, Math.max(0, window.scrollY / maxScroll));
    document.documentElement.style.setProperty('--frame-page-progress', progress.toFixed(4));

    if (sectionLinks.length && motionSections.length) {
      const marker = window.scrollY + window.innerHeight * 0.36;
      let activeSection = motionSections[0];
      motionSections.forEach((section) => {
        if (section.offsetTop <= marker) activeSection = section;
      });
      sectionLinks.forEach((link) => {
        link.classList.toggle('is-active', link.dataset.sectionLink === activeSection.id);
      });
    }
  };

  const queueFrameScrollUpdate = () => {
    if (frameScrollFrame) return;
    frameScrollFrame = window.requestAnimationFrame(updateFrameScrollState);
  };

  window.addEventListener('scroll', queueFrameScrollUpdate, { passive: true });
  window.addEventListener('resize', queueFrameScrollUpdate, { passive: true });
  updateFrameScrollState();

  if (motionEnabled) {
    document.querySelectorAll('[data-magnetic]').forEach((control) => {
      control.addEventListener('pointermove', (event) => {
        const rect = control.getBoundingClientRect();
        const x = (event.clientX - rect.left - rect.width / 2) * 0.12;
        const y = (event.clientY - rect.top - rect.height / 2) * 0.16;
        control.style.setProperty('--magnetic-x', `${x.toFixed(2)}px`);
        control.style.setProperty('--magnetic-y', `${y.toFixed(2)}px`);
      });
      control.addEventListener('pointerleave', () => {
        control.style.setProperty('--magnetic-x', '0px');
        control.style.setProperty('--magnetic-y', '0px');
      });
    });

    document.querySelectorAll('[data-depth-card]').forEach((card) => {
      card.addEventListener('pointermove', (event) => {
        const rect = card.getBoundingClientRect();
        const x = ((event.clientX - rect.left) / rect.width) * 100;
        const y = ((event.clientY - rect.top) / rect.height) * 100;
        card.style.setProperty('--focus-x', `${x.toFixed(1)}%`);
        card.style.setProperty('--focus-y', `${y.toFixed(1)}%`);
      });
      card.addEventListener('pointerleave', () => {
        card.style.setProperty('--focus-x', '50%');
        card.style.setProperty('--focus-y', '50%');
      });
    });
  }
}

const LIBRARY_KEY = 'gameHubPlayerLibraryV1';
const ANALYTICS_KEY = 'gameHubLocalAnalyticsV1';
const libraryStatuses = {
  want: 'Хочу зіграти',
  playing: 'Граю зараз',
  finished: 'Пройшов',
  dropped: 'Покинув',
  favorite: 'Улюблені',
};

function readLibrary() {
  try {
    return JSON.parse(localStorage.getItem(LIBRARY_KEY) || '{}');
  } catch {
    return {};
  }
}

function writeLibrary(library) {
  localStorage.setItem(LIBRARY_KEY, JSON.stringify(library));
}

function trackEvent(type, payload = {}) {
  try {
    const events = JSON.parse(localStorage.getItem(ANALYTICS_KEY) || '[]');
    events.push({ type, payload, at: new Date().toISOString() });
    localStorage.setItem(ANALYTICS_KEY, JSON.stringify(events.slice(-80)));
  } catch {
    // Local analytics is optional; never block the UI.
  }
}

function updateLibraryButtons() {
  const library = readLibrary();
  document.querySelectorAll('[data-library-id]').forEach((button) => {
    const id = button.dataset.libraryId;
    const isActive = Boolean(library[id]);
    button.classList.toggle('active', isActive);
    const label = button.querySelector('span');
    if (label) {
      const baseLabel = button.dataset.libraryLabel || label.textContent || 'У список';
      button.dataset.libraryLabel = baseLabel;
      label.textContent = isActive ? 'У списку' : baseLabel;
    }
    button.setAttribute('aria-pressed', isActive ? 'true' : 'false');
  });
}

function renderLibraryDashboard() {
  const list = document.getElementById('libraryList');
  const empty = document.getElementById('libraryListEmpty');
  const library = readLibrary();
  const entries = Object.entries(library);

  document.querySelectorAll('[data-library-count]').forEach((node) => {
    const status = node.dataset.libraryCount;
    node.textContent = entries.filter(([, item]) => item.status === status).length;
  });

  if (!list) return;
  empty?.classList.toggle('d-none', entries.length > 0);
  list.innerHTML = entries.map(([id, item]) => `
    <article class="library-list__item" data-library-entry="${id}">
      <div>
        <strong>${item.title}</strong>
        <span>${libraryStatuses[item.status] || libraryStatuses.want}</span>
      </div>
      <select class="form-select form-select-sm" data-library-status="${id}">
        ${Object.entries(libraryStatuses).map(([value, label]) => `<option value="${value}" ${item.status === value ? 'selected' : ''}>${label}</option>`).join('')}
      </select>
      <button type="button" class="btn btn-outline-dark btn-sm" data-library-remove="${id}">Прибрати</button>
    </article>
  `).join('');

  list.querySelectorAll('[data-library-status]').forEach((select) => {
    select.addEventListener('change', () => {
      const next = readLibrary();
      if (next[select.dataset.libraryStatus]) {
        next[select.dataset.libraryStatus].status = select.value;
        writeLibrary(next);
        renderLibraryDashboard();
        updateLibraryButtons();
      }
    });
  });

  list.querySelectorAll('[data-library-remove]').forEach((button) => {
    button.addEventListener('click', () => {
      const next = readLibrary();
      delete next[button.dataset.libraryRemove];
      writeLibrary(next);
      renderLibraryDashboard();
      updateLibraryButtons();
      applyRecipeTools();
    });
  });
}

document.querySelectorAll('[data-library-id]').forEach((button) => {
  button.addEventListener('click', () => {
    if (button.hasAttribute('data-library-status-action')) return;
    const id = button.dataset.libraryId;
    const title = button.dataset.libraryTitle || 'Гра GameHub';
    const library = readLibrary();
    if (library[id]) delete library[id];
    else library[id] = { title, status: 'want', addedAt: new Date().toISOString() };
    writeLibrary(library);
    updateLibraryButtons();
    renderLibraryDashboard();
    applyRecipeTools();
    trackEvent('library-toggle', { id, title });
  });
});

document.querySelectorAll('[data-library-status-action]').forEach((button) => {
  button.addEventListener('click', (event) => {
    event.preventDefault();
    event.stopPropagation();
    const id = button.dataset.libraryId;
    const title = button.dataset.libraryTitle || 'Гра GameHub';
    const status = button.dataset.libraryStatusAction || 'want';
    const library = readLibrary();
    library[id] = { title, status, addedAt: new Date().toISOString() };
    writeLibrary(library);
    updateLibraryButtons();
    renderLibraryDashboard();
    trackEvent('quick-action', { id, title, status });
  });
});

function updateLegacyFavoriteButtons() {
  const favorites = JSON.parse(localStorage.getItem('favoriteGameHubArticles') || '[]');
  document.querySelectorAll('[data-favorite-id]').forEach((button) => {
    const isActive = favorites.includes(button.dataset.favoriteId);
    button.classList.toggle('active', isActive);
    const label = button.querySelector('span');
    if (label) label.textContent = isActive ? 'Збережено' : 'Зберегти';
  });
}

document.querySelectorAll('[data-favorite-id]').forEach((button) => {
  button.addEventListener('click', () => {
    const id = button.dataset.favoriteId;
    const favorites = JSON.parse(localStorage.getItem('favoriteGameHubArticles') || '[]');
    const next = favorites.includes(id) ? favorites.filter((item) => item !== id) : [...favorites, id];
    localStorage.setItem('favoriteGameHubArticles', JSON.stringify(next));
    updateLegacyFavoriteButtons();
  });
});

const categorySearch = document.getElementById('categorySearch');
const categoryCount = document.getElementById('categoryCount');
const emptyCategories = document.getElementById('emptyCategories');
const categoryItems = [...document.querySelectorAll('.category-item')];

function applyCategorySearch() {
  if (!categoryItems.length) return;
  const query = (categorySearch?.value || '').trim().toLowerCase();
  let visible = 0;
  categoryItems.forEach((item) => {
    const haystack = `${item.dataset.categoryName || ''} ${item.dataset.categoryDesc || ''}`.toLowerCase();
    const shouldShow = !query || haystack.includes(query);
    item.classList.toggle('d-none', !shouldShow);
    if (shouldShow) visible += 1;
  });
  if (categoryCount) categoryCount.textContent = `Показано ${visible} з ${categoryItems.length}`;
  emptyCategories?.classList.toggle('d-none', visible !== 0);
}

categorySearch?.addEventListener('input', applyCategorySearch);
applyCategorySearch();

const recipeGrid = document.getElementById('recipeGrid');
const recipeSearch = document.getElementById('recipeSearch');
const recipeSort = document.getElementById('recipeSort');
const recipeCount = document.getElementById('recipeCount');
const emptyRecipes = document.getElementById('emptyRecipes');
const favoritesOnly = document.getElementById('favoritesOnly');
const clearCatalogFilters = document.getElementById('clearCatalogFilters');
const filterPanelToggle = document.querySelector('[data-filter-panel-toggle]');
const advancedFilterPanel = document.getElementById('advancedFilterPanel');
const recipeFilters = recipeGrid ? [...recipeGrid.parentElement.querySelectorAll('.recipe-filter[data-filter]')] : [];
const platformFilters = [...document.querySelectorAll('.platform-filter[data-platform]')];
const viewToggles = [...document.querySelectorAll('.view-toggle[data-view]')];
const searchSuggestions = document.getElementById('searchSuggestions');
const activeFilterChips = document.getElementById('activeFilterChips');
const yearFilter = document.getElementById('yearFilter');
const ratingFilter = document.getElementById('ratingFilter');
const modeFilter = document.getElementById('modeFilter');
let activeGenre = 'all';
let activePlatform = 'all';
let activeYear = 'all';
let activeRating = 'all';
let activeMode = 'all';
let showLibraryOnly = false;

function updateActiveFilterChips() {
  if (!activeFilterChips) return;
  const chips = [];
  if (activeGenre !== 'all') chips.push({ label: activeGenre, type: 'genre' });
  if (activePlatform !== 'all') chips.push({ label: activePlatform, type: 'platform' });
  if (activeYear !== 'all') chips.push({ label: activeYear, type: 'year' });
  if (activeRating !== 'all') chips.push({ label: `${activeRating}+`, type: 'rating' });
  if (activeMode !== 'all') chips.push({ label: activeMode === 'multi' ? 'Мультиплеєр' : 'Одиночна', type: 'mode' });
  if (showLibraryOnly) chips.push({ label: 'Мій список', type: 'library' });

  activeFilterChips.innerHTML = chips.map((chip) => (
    `<button type="button" data-chip-remove="${chip.type}">${chip.label} <span>×</span></button>`
  )).join('');

  activeFilterChips.querySelectorAll('[data-chip-remove]').forEach((chip) => {
    chip.addEventListener('click', () => {
      const type = chip.dataset.chipRemove;
      if (type === 'genre') {
        activeGenre = 'all';
        recipeFilters.find((button) => button.dataset.filter === 'all')?.click();
        return;
      }
      if (type === 'platform') {
        activePlatform = 'all';
        platformFilters.find((button) => button.dataset.platform === 'all')?.click();
        return;
      }
      if (type === 'year' && yearFilter) yearFilter.value = activeYear = 'all';
      if (type === 'rating' && ratingFilter) ratingFilter.value = activeRating = 'all';
      if (type === 'mode' && modeFilter) modeFilter.value = activeMode = 'all';
      if (type === 'library') {
        showLibraryOnly = false;
        favoritesOnly?.classList.remove('active');
        if (favoritesOnly) favoritesOnly.textContent = 'Мій список';
      }
      applyRecipeTools();
    });
  });
}

function getRecipeItems() {
  return recipeGrid ? [...recipeGrid.querySelectorAll('.recipe-item')] : [];
}

function parseRating(value) {
  if (value === 'Steam топ') return 9;
  if (value === 'Новинка') return 8;
  const parsed = Number.parseFloat(String(value).replace('/10', '').replace(',', '.'));
  return Number.isFinite(parsed) ? parsed : 0;
}

function matchesMode(item) {
  if (activeMode === 'all') return true;
  const haystack = `${item.dataset.mode || ''} ${item.dataset.title || ''} ${item.dataset.genre || ''}`.toLowerCase();
  const isMulti = /онлайн|кооп|co-op|multi|мульти|друз|команд/.test(haystack);
  if (activeMode === 'multi') return isMulti;
  return !isMulti;
}

function applyRecipeTools() {
  if (!recipeGrid) return;

  const query = (recipeSearch?.value || '').trim().toLowerCase();
  const library = readLibrary();
  const items = getRecipeItems();

  const sorted = [...items].sort((a, b) => {
    const mode = recipeSort?.value || 'newest';
    if (mode === 'rating') return parseRating(b.dataset.rating) - parseRating(a.dataset.rating);
    if (mode === 'title') return a.dataset.title.localeCompare(b.dataset.title, 'uk');
    return (b.dataset.release || b.dataset.date).localeCompare(a.dataset.release || a.dataset.date);
  });

  sorted.forEach((item) => recipeGrid.appendChild(item));

  let visible = 0;
  sorted.forEach((item) => {
    const libraryId = item.dataset.libraryId;
    const matchesGenre = activeGenre === 'all' || item.dataset.genre === activeGenre;
    const matchesPlatform = activePlatform === 'all' || (item.dataset.platforms || '').split('|').includes(activePlatform);
    const matchesYear = activeYear === 'all' || item.dataset.year === activeYear;
    const matchesRating = activeRating === 'all' || parseRating(item.dataset.rating) >= Number(activeRating);
    const matchesSearch = !query || item.dataset.title.includes(query) || item.textContent.toLowerCase().includes(query);
    const matchesLibrary = !showLibraryOnly || Boolean(library[libraryId]);
    const shouldShow = matchesGenre && matchesPlatform && matchesYear && matchesRating && matchesMode(item) && matchesSearch && matchesLibrary;
    item.classList.toggle('d-none', !shouldShow);
    if (shouldShow) visible += 1;
  });

  if (recipeCount) {
    const suffix = showLibraryOnly ? ' у твоєму списку' : '';
    recipeCount.textContent = `Показано ${visible} з ${items.length} матеріалів${suffix}`;
  }

  updateActiveFilterChips();
  emptyRecipes?.classList.toggle('d-none', visible !== 0);
}

function setActiveButton(buttons, activeButton, activeClass = 'active') {
  buttons.forEach((item) => item.classList.toggle(activeClass, item === activeButton));
}

recipeFilters.forEach((button) => {
  button.addEventListener('click', () => {
    setActiveButton(recipeFilters, button);
    activeGenre = button.dataset.filter || 'all';
    trackEvent('filter-genre', { value: activeGenre });
    applyRecipeTools();
  });
});

platformFilters.forEach((button) => {
  button.addEventListener('click', () => {
    setActiveButton(platformFilters, button);
    activePlatform = button.dataset.platform || 'all';
    trackEvent('filter-platform', { value: activePlatform });
    applyRecipeTools();
  });
});

yearFilter?.addEventListener('change', () => {
  activeYear = yearFilter.value;
  applyRecipeTools();
});

ratingFilter?.addEventListener('change', () => {
  activeRating = ratingFilter.value;
  applyRecipeTools();
});

modeFilter?.addEventListener('change', () => {
  activeMode = modeFilter.value;
  applyRecipeTools();
});

recipeSearch?.addEventListener('input', applyRecipeTools);
recipeSearch?.addEventListener('change', () => trackEvent('catalog-search', { query: recipeSearch.value.trim() }));
recipeSort?.addEventListener('change', applyRecipeTools);

favoritesOnly?.addEventListener('click', () => {
  showLibraryOnly = !showLibraryOnly;
  favoritesOnly.classList.toggle('active', showLibraryOnly);
  favoritesOnly.textContent = showLibraryOnly ? 'Усі матеріали' : 'Мій список';
  applyRecipeTools();
});

clearCatalogFilters?.addEventListener('click', () => {
  activeGenre = 'all';
  activePlatform = 'all';
  activeYear = 'all';
  activeRating = 'all';
  activeMode = 'all';
  showLibraryOnly = false;
  if (recipeSearch) recipeSearch.value = '';
  if (recipeSort) recipeSort.value = 'newest';
  if (yearFilter) yearFilter.value = 'all';
  if (ratingFilter) ratingFilter.value = 'all';
  if (modeFilter) modeFilter.value = 'all';
  const genreAll = recipeFilters.find((button) => button.dataset.filter === 'all');
  const platformAll = platformFilters.find((button) => button.dataset.platform === 'all');
  if (genreAll) setActiveButton(recipeFilters, genreAll);
  if (platformAll) setActiveButton(platformFilters, platformAll);
  favoritesOnly?.classList.remove('active');
  if (favoritesOnly) favoritesOnly.textContent = 'Мій список';
  applyRecipeTools();
  updateSearchSuggestions();
});

filterPanelToggle?.addEventListener('click', () => {
  if (!advancedFilterPanel) return;
  const nextHidden = !advancedFilterPanel.hidden;
  advancedFilterPanel.hidden = nextHidden;
  filterPanelToggle.textContent = nextHidden ? 'Усі фільтри' : 'Сховати фільтри';
});

viewToggles.forEach((button) => {
  button.addEventListener('click', () => {
    setActiveButton(viewToggles, button);
    const isList = button.dataset.view === 'list';
    recipeGrid?.classList.toggle('list-view', isList);
    localStorage.setItem('gameHubCatalogView', isList ? 'list' : 'grid');
  });
});

if (recipeGrid && localStorage.getItem('gameHubCatalogView') === 'list') {
  recipeGrid.classList.add('list-view');
  const listButton = viewToggles.find((button) => button.dataset.view === 'list');
  if (listButton) setActiveButton(viewToggles, listButton);
}

function updateSearchSuggestions() {
  if (!recipeSearch || !searchSuggestions) return;
  const query = recipeSearch.value.trim().toLowerCase();
  if (query.length < 2) {
    searchSuggestions.classList.add('d-none');
    searchSuggestions.innerHTML = '';
    return;
  }

  const matches = getRecipeItems().filter((item) => item.dataset.title.includes(query)).slice(0, 6);
  const genreMatches = [...new Set(matches.map((item) => item.dataset.genre).filter(Boolean))].slice(0, 4);
  const popular = ['Minecraft', 'GTA', 'RPG', 'кооператив', 'слабкий ПК'].filter((item) => item.toLowerCase().includes(query) || query.length > 2).slice(0, 3);

  searchSuggestions.innerHTML = `
    ${matches.length ? `<strong>Ігри та матеріали</strong>${matches.map((item) => {
      const link = item.querySelector('.game-card__image')?.getAttribute('href') || '#';
      const title = item.querySelector('h2')?.textContent?.trim() || item.dataset.title;
      return `<a href="${link}">${title}</a>`;
    }).join('')}` : ''}
    ${genreMatches.length ? `<strong>Категорії</strong>${genreMatches.map((genre) => `<button type="button" data-suggestion-genre="${genre}">${genre}</button>`).join('')}` : ''}
    ${popular.length ? `<strong>Популярні запити</strong>${popular.map((item) => `<a href="/search?q=${encodeURIComponent(item)}">${item}</a>`).join('')}` : ''}
  `;
  searchSuggestions.classList.toggle('d-none', !matches.length && !genreMatches.length && !popular.length);

  searchSuggestions.querySelectorAll('[data-suggestion-genre]').forEach((button) => {
    button.addEventListener('mousedown', (event) => {
      event.preventDefault();
      const filterButton = recipeFilters.find((item) => item.dataset.filter === button.dataset.suggestionGenre);
      if (filterButton) filterButton.click();
      searchSuggestions.classList.add('d-none');
    });
  });
}

recipeSearch?.addEventListener('input', updateSearchSuggestions);
recipeSearch?.addEventListener('blur', () => window.setTimeout(() => searchSuggestions?.classList.add('d-none'), 140));

const gameLibraryGrid = document.getElementById('gameLibraryGrid');
const gameLibraryFilters = [...document.querySelectorAll('[data-game-filter]')];
const gameActiveFilters = document.getElementById('gameActiveFilters');
const gameViewButtons = [...document.querySelectorAll('[data-game-view]')];
let activeGameGenre = 'all';

function updateGameFilterChips() {
  if (!gameActiveFilters) return;
  gameActiveFilters.innerHTML = activeGameGenre === 'all'
    ? ''
    : `<button type="button" data-clear-game-filter>${activeGameGenre} <span>×</span></button>`;
  gameActiveFilters.querySelector('[data-clear-game-filter]')?.addEventListener('click', () => {
    gameLibraryFilters.find((button) => button.dataset.gameFilter === 'all')?.click();
  });
}

gameLibraryFilters.forEach((button) => {
  button.addEventListener('click', () => {
    if (button.tagName === 'A') return;
    const genre = button.dataset.gameFilter || 'all';
    activeGameGenre = genre;
    setActiveButton(gameLibraryFilters, button);
    gameLibraryGrid?.querySelectorAll('[data-game-genre]').forEach((card) => {
      card.classList.toggle('d-none', genre !== 'all' && card.dataset.gameGenre !== genre);
    });
    updateGameFilterChips();
  });
});

gameViewButtons.forEach((button) => {
  button.addEventListener('click', () => {
    setActiveButton(gameViewButtons, button);
    const isList = button.dataset.gameView === 'list';
    gameLibraryGrid?.classList.toggle('game-library__grid--list', isList);
    localStorage.setItem('gameHubGameView', isList ? 'list' : 'grid');
  });
});

if (gameLibraryGrid && localStorage.getItem('gameHubGameView') === 'list') {
  const listButton = gameViewButtons.find((button) => button.dataset.gameView === 'list');
  if (listButton) listButton.click();
}

document.querySelectorAll('img[data-steam-id]').forEach((image) => {
  const steamId = image.dataset.steamId;
  if (!steamId) return;
  const fallbacks = [
    `https://cdn.akamai.steamstatic.com/steam/apps/${steamId}/header.jpg`,
    `https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/${steamId}/header.jpg`,
    `https://cdn.akamai.steamstatic.com/steam/apps/${steamId}/library_600x900.jpg`,
  ];
  let fallbackIndex = 0;
  image.addEventListener('error', () => {
    if (fallbackIndex < fallbacks.length) {
      image.src = fallbacks[fallbackIndex];
      fallbackIndex += 1;
      return;
    }
    image.closest('.library-game-card')?.classList.add('library-game-card--missing-image');
  });
});

const releaseList = document.getElementById('releaseList');
const releaseViewButtons = [...document.querySelectorAll('[data-release-view]')];
const releasePlatformButtons = [...document.querySelectorAll('[data-release-platform]')];
let releasePlatform = 'all';

releaseViewButtons.forEach((button) => {
  button.addEventListener('click', () => {
    setActiveButton(releaseViewButtons, button);
    releaseList?.classList.toggle('release-list--calendar', button.dataset.releaseView === 'calendar');
  });
});

releasePlatformButtons.forEach((button) => {
  button.addEventListener('click', () => {
    releasePlatform = button.dataset.releasePlatform || 'all';
    setActiveButton(releasePlatformButtons, button);
    releaseList?.querySelectorAll('[data-release-platforms]').forEach((row) => {
      const platforms = (row.dataset.releasePlatforms || '').split('|');
      row.classList.toggle('d-none', releasePlatform !== 'all' && !platforms.includes(releasePlatform));
    });
  });
});

const compareGameA = document.getElementById('compareGameA');
const compareGameB = document.getElementById('compareGameB');
const compareTable = document.getElementById('compareTable');

function selectedGameData(select) {
  const option = select?.selectedOptions?.[0];
  if (!option) return null;
  return {
    title: option.dataset.title,
    genre: option.dataset.genre,
    rating: option.dataset.rating,
    platforms: option.dataset.platforms,
    release: option.dataset.release,
  };
}

function renderCompareTable() {
  if (!compareTable || !compareGameA || !compareGameB) return;
  const left = selectedGameData(compareGameA);
  const right = selectedGameData(compareGameB);
  if (!left || !right) return;
  compareTable.innerHTML = `
    <table>
      <thead><tr><th>Параметр</th><th>${left.title}</th><th>${right.title}</th></tr></thead>
      <tbody>
        <tr><td>Жанр</td><td>${left.genre}</td><td>${right.genre}</td></tr>
        <tr><td>Оцінка</td><td>${left.rating}</td><td>${right.rating}</td></tr>
        <tr><td>Платформи</td><td>${left.platforms}</td><td>${right.platforms}</td></tr>
        <tr><td>Реліз</td><td>${left.release}</td><td>${right.release}</td></tr>
      </tbody>
    </table>
  `;
}

compareGameA?.addEventListener('change', renderCompareTable);
compareGameB?.addEventListener('change', renderCompareTable);
renderCompareTable();

document.getElementById('pcCheckButton')?.addEventListener('click', () => {
  const cpu = document.getElementById('pcCpu')?.value || '';
  const gpu = document.getElementById('pcGpu')?.value || '';
  const ram = Number(document.getElementById('pcRam')?.value || 0);
  const os = document.getElementById('pcOs')?.value || '';
  const result = document.getElementById('pcCheckResult');
  const modernGpu = /rtx|rx|gtx 16|gtx 20|gtx 30|gtx 40|arc/i.test(gpu);
  let verdict = 'Запуститься на низьких налаштуваннях.';
  if (ram >= 16 && modernGpu && /windows/i.test(os)) verdict = 'Має добре запуститися на середніх або високих налаштуваннях.';
  if (ram < 8 || (!cpu && !gpu)) verdict = 'Рекомендовано оновити ПК або зменшити налаштування.';
  if (result) result.innerHTML = `<strong>${verdict}</strong><span>Оцінка приблизна: для точного результату звір системні вимоги конкретної гри.</span>`;
});

document.getElementById('priceTrackButton')?.addEventListener('click', () => {
  const game = document.getElementById('priceGame')?.selectedOptions?.[0]?.dataset.title || 'гра';
  const target = Number(document.getElementById('priceTarget')?.value || 400);
  const current = Math.max(199, Math.round(target * 1.35));
  const result = document.getElementById('priceTrackResult');
  if (result) result.innerHTML = `<strong>${game}</strong><span>Поточна демо-ціна: ${current} грн. Повідомимо, коли буде нижче ${target} грн.</span>`;
});

document.getElementById('teamFindButton')?.addEventListener('click', () => {
  const game = document.getElementById('teamGame')?.value || 'обрану гру';
  const platform = document.getElementById('teamPlatform')?.value || 'PC';
  const language = document.getElementById('teamLanguage')?.value || 'Українська';
  const style = document.getElementById('teamStyle')?.value || 'Спокійно';
  const result = document.getElementById('teamFindResult');
  if (result) result.innerHTML = `<strong>Знайдено 3 умовні профілі</strong><span>${game}, ${platform}, ${language}, стиль: ${style}. У повній версії тут буде список гравців.</span>`;
});

document.getElementById('weekPlanButton')?.addEventListener('click', () => {
  const hours = Number(document.getElementById('weekHours')?.value || 6);
  const goal = document.getElementById('weekGoal')?.value || 'Пройти гру';
  const plan = document.getElementById('weeklyPlan');
  const longSession = Math.max(90, Math.round(hours * 60 * 0.35));
  const shortSession = Math.max(35, Math.round(hours * 60 * 0.16));
  if (plan) {
    plan.innerHTML = `
      <div><strong>Понеділок</strong><span>${shortSession} хв: легка сюжетна сесія</span></div>
      <div><strong>Середа</strong><span>${shortSession + 20} хв: кооператив або гайди</span></div>
      <div><strong>Субота</strong><span>${longSession} хв: основна гра</span></div>
      <div><strong>Неділя</strong><span>${shortSession} хв: ціль тижня — ${goal.toLowerCase()}</span></div>
    `;
  }
});

const wizardDataNode = document.getElementById('wizardGameData');
const wizardResult = document.getElementById('wizardResult');
const wizardState = {};

function readWizardGames() {
  if (!wizardDataNode) return [];
  try {
    return JSON.parse(wizardDataNode.textContent || '[]');
  } catch {
    return [];
  }
}

function renderWizardResult() {
  if (!wizardResult) return;
  const games = readWizardGames();
  if (!Object.keys(wizardState).length) return;
  const scored = games.map((game) => {
    let score = 0;
    if (!wizardState.platform || (game.platforms || []).includes(wizardState.platform)) score += 2;
    if (!wizardState.mood || (game.moods || []).includes(wizardState.mood)) score += 3;
    const genreText = `${game.genre} ${game.summary}`.toLowerCase();
    if (wizardState.mode === 'friends' && /кооп|друз|online|multiplayer|команд/.test(genreText)) score += 2;
    if (wizardState.mode === 'solo' && !/кооп|друз|online|multiplayer|команд/.test(genreText)) score += 1;
    if (wizardState.time === 'short' && /(інд|hades|cuphead|slay|short|корот)/i.test(genreText)) score += 1;
    if (wizardState.time === 'long' && /(rpg|world|світ|story|сюжет)/i.test(genreText)) score += 1;
    return { game, score };
  }).sort((a, b) => b.score - a.score);

  const best = scored[0]?.game;
  if (!best) return;
  wizardResult.innerHTML = `
    <strong>${best.title}</strong>
    <span>Рекомендація: ${best.genre}. Настрій: ${(best.moods || []).join(', ')}.</span>
    <a class="btn btn-hero-primary btn-sm" href="${best.url}">Відкрити гру</a>
  `;
  trackEvent('wizard-result', { title: best.title, state: wizardState });
}

document.querySelectorAll('[data-wizard-choice]').forEach((button) => {
  button.addEventListener('click', () => {
    const key = button.dataset.wizardChoice;
    wizardState[key] = button.dataset.value;
    button.parentElement?.querySelectorAll('[data-wizard-choice]').forEach((item) => item.classList.toggle('active', item === button));
    const currentStep = Number(button.closest('.wizard-step')?.dataset.step || 1);
    const nextStep = document.querySelector(`.wizard-step[data-step="${currentStep + 1}"]`);
    if (nextStep) {
      document.querySelectorAll('.wizard-step').forEach((step) => step.classList.toggle('active', step === nextStep));
    }
    renderWizardResult();
  });
});

const livePlayerNodes = [...document.querySelectorAll('[data-live-players]')];
const livePeakNodes = [...document.querySelectorAll('[data-live-peak]')];
const liveUpdatedNodes = [...document.querySelectorAll('[data-live-updated]')];

function formatLiveNumber(value) {
  const number = Number(value || 0);
  return number > 0 ? new Intl.NumberFormat('uk-UA').format(number) : '—';
}

function formatLiveTime(value) {
  if (!value) return 'очікуємо оновлення';
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return new Intl.DateTimeFormat('uk-UA', {
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  }).format(parsed);
}

async function refreshVisibleLiveStats() {
  const appids = [...new Set(
    [...livePlayerNodes, ...livePeakNodes]
      .map((node) => node.dataset.livePlayers || node.dataset.livePeak || '')
      .filter((value) => /^\d+$/.test(value)),
  )];
  if (!appids.length) return;
  try {
    const response = await fetch(`/api/live-stats?appids=${encodeURIComponent(appids.join(','))}`, {
      headers: { Accept: 'application/json' },
      cache: 'no-store',
    });
    if (!response.ok) return;
    const payload = await response.json();
    const byApp = new Map((payload.games || []).map((game) => [String(game.appid), game]));
    livePlayerNodes.forEach((node) => {
      const game = byApp.get(node.dataset.livePlayers || '');
      if (game) {
        const nextValue = formatLiveNumber(game.current_players);
        if (node.textContent !== nextValue) {
          node.textContent = nextValue;
          node.classList.remove('live-stat-updated');
          void node.offsetWidth;
          node.classList.add('live-stat-updated');
        }
      }
    });
    livePeakNodes.forEach((node) => {
      const game = byApp.get(node.dataset.livePeak || '');
      if (game) {
        const nextValue = formatLiveNumber(game.peak_24h);
        if (node.textContent !== nextValue) {
          node.textContent = nextValue;
          node.classList.remove('live-stat-updated');
          void node.offsetWidth;
          node.classList.add('live-stat-updated');
        }
      }
    });
    const updatedAt = payload.status?.last_success;
    if (updatedAt) liveUpdatedNodes.forEach((node) => { node.textContent = formatLiveTime(updatedAt); });
  } catch {
    // Keep the server-rendered snapshot when the network is temporarily unavailable.
  }
}

if (livePlayerNodes.length || livePeakNodes.length) {
  window.setTimeout(refreshVisibleLiveStats, 1200);
  window.setInterval(refreshVisibleLiveStats, 60000);
}

updateLibraryButtons();
updateLegacyFavoriteButtons();
renderLibraryDashboard();
applyRecipeTools();

if (typeof AOS !== 'undefined') {
  AOS.init({
    duration: 400,
    easing: 'ease-out-cubic',
    once: true,
    offset: 50,
    mirror: false,
    disableMutationObserver: true,
    throttleDelay: 200,
  });
}
