import { loadModule } from '../support/load_module.js';

// Deleting a person submits a form built in JS. A native submit bypasses the
// fetch/htmx hooks that attach X-CSRF-Token, so the form must carry the token
// as a csrf_token field or the server answers "Request not verified".

const config = () => ({
  urls: {},
  buildUrl: (endpoint, params = {}) => `/${endpoint}/${params.person_id}`,
  csrfToken: 'token-123',
});

const fakeModal = () => ({ element: document.createElement('div'), open: vi.fn(), close: vi.fn() });

describe('people list delete', () => {
  beforeEach(() => {
    document.body.innerHTML = `
      <ul class="people-cards">
        <button data-action="delete" data-person-id="7" data-person-name="Ada">Delete</button>
      </ul>`;
    window.PHOTO_ORGANIZER.COMPONENTS.modal = { init: vi.fn(fakeModal) };
    window.PHOTO_ORGANIZER.confirmDialog = vi.fn(() => Promise.resolve(true));
  });

  it('submits the delete form with the CSRF token', async () => {
    const submit = vi.spyOn(HTMLFormElement.prototype, 'submit').mockImplementation(() => {});
    (await loadModule('people/list.js')).people.initList(window.testI18n, config());

    document.querySelector('[data-action="delete"]').click();
    await vi.waitFor(() => expect(submit).toHaveBeenCalled());

    const form = submit.mock.contexts[0];
    expect(form.method).toBe('post');
    expect(form.getAttribute('action')).toBe('/people_delete/7');
    expect(form.querySelector('input[name="csrf_token"]').value).toBe('token-123');
  });

  it('does not submit when the confirm dialog is cancelled', async () => {
    window.PHOTO_ORGANIZER.confirmDialog = vi.fn(() => Promise.resolve(false));
    const submit = vi.spyOn(HTMLFormElement.prototype, 'submit').mockImplementation(() => {});
    (await loadModule('people/list.js')).people.initList(window.testI18n, config());

    document.querySelector('[data-action="delete"]').click();
    await Promise.resolve();
    await Promise.resolve();

    expect(submit).not.toHaveBeenCalled();
  });
});

const pick = (select, value) => {
  select.value = value;
  select.dispatchEvent(new window.Event('change', { bubbles: true }));
};

describe('people suggestions', () => {
  const columns = (count) => Array(count).fill('208px').join(' ');
  const load = async (count, extra = '', across = 5) => {
    document.body.innerHTML = `
      <section class="people-suggestions">
        <div class="page-navigation" hidden>
          <button class="suggestions-prev"></button><span class="page-info"></span><button class="suggestions-next"></button>
        </div>
        <div class="people-suggestion-list" style="grid-template-columns: ${columns(across)}">
          ${Array.from({ length: count }, (_, i) => `<form class="people-suggestion" id="s${i + 1}"></form>`).join('')}
        </div>
        ${extra}
      </section>`;
    window.PHOTO_ORGANIZER.COMPONENTS.modal = { init: vi.fn(fakeModal) };
    (await loadModule('people/list.js')).people.initList(window.testI18n, config());
  };
  const shown = () => [...document.querySelectorAll('.people-suggestion:not([hidden])')].map((el) => el.id);
  const click = (selector) => document.querySelector(selector).click();

  beforeEach(() => sessionStorage.clear());
  afterEach(() => vi.restoreAllMocks());

  it('moves through them five at a time', async () => {
    await load(7);
    expect(shown()).toEqual(['s1', 's2', 's3', 's4', 's5']);
    expect(document.querySelector('.suggestions-prev').disabled).toBe(true);
    click('.suggestions-next');
    expect(shown()).toEqual(['s6', 's7']);
    expect(document.querySelector('.suggestions-next').disabled).toBe(true);
    click('.suggestions-prev');
    expect(shown()).toHaveLength(5);
  });

  it('shows as many as there are columns, and keeps up when the window changes', async () => {
    await load(12, '', 8);
    expect(shown()).toHaveLength(8);
    document.querySelector('.people-suggestion-list').style.gridTemplateColumns = columns(3);
    window.dispatchEvent(new window.Event('resize'));
    expect(shown()).toEqual(['s1', 's2', 's3']);
  });

  it('shows two at a time on a phone', async () => {
    vi.spyOn(window, 'matchMedia').mockImplementation((query) => ({ matches: query === '(max-width: 640px)' }));
    await load(7, '', 1);
    expect(shown()).toHaveLength(2);
  });

  it('can save a card only once it has a name', async () => {
    const card = '<form class="people-suggestion-name"><select name="name"><option value=""></option><option>Ada</option></select><button type="submit"></button></form>';
    await load(1, card);
    const save = document.querySelector('.people-suggestion-name [type="submit"]');
    expect(save.disabled).toBe(true);
    pick(document.querySelector('.people-suggestion-name select'), 'Ada');
    expect(save.disabled).toBe(false);
  });

  it('has no controls when they all fit', async () => {
    await load(5);
    expect(document.querySelector('.page-navigation').hidden).toBe(true);
  });

  it('returns to the same page once after a name is saved, or the last page if that one is gone', async () => {
    await load(7);
    click('.suggestions-next');
    document.querySelector('#s6').dispatchEvent(new window.Event('submit', { bubbles: true }));
    await load(6);
    expect(shown()).toEqual(['s6']);
    document.querySelector('#s6').dispatchEvent(new window.Event('submit', { bubbles: true }));
    await load(5);
    expect(shown()).toHaveLength(5);
    await load(7);
    expect(shown()[0]).toBe('s1');
  });
});

describe('people search', () => {
  const search = (text) => {
    const input = document.querySelector('#people-search');
    input.value = text;
    input.dispatchEvent(new window.Event('input'));
    return [...document.querySelectorAll('.people-card:not([hidden]) .person-name')].map((el) => el.textContent);
  };

  it('filters by name, ignoring case and accents, and says when nobody matches', async () => {
    document.body.innerHTML = `
      <input id="people-search">
      <ul class="people-cards">
        ${['Zoë Bennett', 'Maya Reyes'].map((name) => `<li class="people-card"><a class="person-name">${name}</a></li>`).join('')}
      </ul>
      <p class="people-search-empty" hidden></p>`;
    window.PHOTO_ORGANIZER.COMPONENTS.modal = { init: vi.fn(fakeModal) };
    (await loadModule('people/list.js')).people.initList(window.testI18n, config());
    const empty = document.querySelector('.people-search-empty');

    expect(search(' zoe ')).toEqual(['Zoë Bennett']);
    expect(empty.hidden).toBe(true);
    expect(search('nobody')).toEqual([]);
    expect(empty.hidden).toBe(false);
    expect(search('')).toHaveLength(2);
    expect(empty.hidden).toBe(true);
  });
});

describe('checking the faces of a suggestion', () => {
  const face = (id) => `<div class="face suggestion-face selected" data-face-id="${id}">
    <button type="button" class="suggestion-face-toggle" aria-pressed="true"></button>
    <button type="button" class="face-preview-button"></button></div>`;
  const respond = (body, status = 200) => ({ ok: status === 200, status, text: () => Promise.resolve(body) });
  const element = (selector) => document.querySelector(`#suggestionModal ${selector}`);
  const values = (name) => [...document.querySelectorAll(`.suggestion-choices [name="${name}"]`)].map((el) => el.value);
  const toggle = (id) => element(`[data-face-id="${id}"] .suggestion-face-toggle`).click();

  const load = async () => {
    document.body.innerHTML = `
      <section class="people-suggestions">
        <div class="page-navigation"><button class="suggestions-prev"></button><span class="page-info"></span><button class="suggestions-next"></button></div>
        <div class="people-suggestion-list"></div>
        <button class="js-check-faces" data-suggestion-id="5"></button>
        <button class="js-check-faces" data-suggestion-id="6"></button>
        <div id="suggestionModal"><form>
          <div class="suggestion-choices"></div><div class="suggestion-faces"></div><p class="suggestion-count"></p>
          <button type="submit" class="js-dismiss"></button><select name="name"><option value=""></option><option>Ada</option></select><button type="submit" class="js-save"></button>
        </form></div>
      </section>`;
    const open = vi.fn();
    window.PHOTO_ORGANIZER.COMPONENTS.modal = {
      init: vi.fn((id) => ({ ...fakeModal(), element: document.getElementById(id) ?? document.createElement('div'), open })),
    };
    const urls = { ...config(), buildUrl: (endpoint, params) => `/${endpoint}/${params.suggestion_id}` };
    (await loadModule('people/list.js')).people.initList(window.testI18n, urls);
    return open;
  };
  const check = async (id = 5) => {
    document.querySelector(`[data-suggestion-id="${id}"]`).click();
    await new Promise((resolve) => { setTimeout(resolve); });
  };

  afterEach(() => vi.unstubAllGlobals());

  it('sends the faces kept and the ones left out', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(respond([1, 2, 3].map(face).join('')))));
    const open = await load();
    await check();
    expect(open).toHaveBeenCalled();
    expect(fetch).toHaveBeenCalledWith('/people_suggestion_faces/5');
    expect(element('form').getAttribute('action')).toBe('/people_suggestion_name/5');

    toggle(1);
    toggle(2);
    toggle(2);
    element('[data-face-id="3"] .face-preview-button').click();
    element('form').dispatchEvent(new window.Event('submit'));

    expect(values('chosen')).toEqual(['2', '3']);
    expect(values('left_out')).toEqual(['1']);
    expect([...document.querySelectorAll('.suggestion-face.selected')].map((el) => el.dataset.faceId)).toEqual(['2', '3']);
  });

  it('needs a name and at least one face to save, and starts without a name each time', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(respond(face(1)))));
    await load();
    await check();
    expect(element('.js-save').disabled).toBe(true);
    pick(element('select'), 'Ada');
    expect(element('.js-save').disabled).toBe(false);
    toggle(1);
    expect(element('.js-save').disabled).toBe(true);
    await check();
    expect(element('select').value).toBe('');
    expect(element('.js-save').disabled).toBe(true);
  });

  it('says when the suggestion is gone or cannot be loaded', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(respond('No longer available', 404))));
    await load();
    await check();
    expect(element('.suggestion-faces').textContent).toBe('No longer available');
    expect(element('.js-save').disabled).toBe(true);
    fetch.mockRejectedValueOnce(new Error('offline'));
    await check();
    expect(element('.suggestion-faces').textContent).toBe('people:suggestion.loadFailed');
  });

  it('ignores a slow answer for a suggestion that is no longer open', async () => {
    let answerFirst;
    vi.stubGlobal('fetch', vi.fn()
      .mockReturnValueOnce(new Promise((resolve) => { answerFirst = resolve; }))
      .mockResolvedValueOnce(respond(face(2))));
    await load();
    await check(5);
    await check(6);
    answerFirst(respond(face(1)));
    await new Promise((resolve) => { setTimeout(resolve); });
    expect(element('.suggestion-face').dataset.faceId).toBe('2');
  });
});
