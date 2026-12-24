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

describe('people suggestions', () => {
  const load = async (count) => {
    document.body.innerHTML = `
      <section class="people-suggestions">
        <div class="page-navigation" hidden>
          <button class="suggestions-prev"></button><span class="page-info"></span><button class="suggestions-next"></button>
        </div>
        ${Array.from({ length: count }, (_, i) => `<form class="people-suggestion" id="s${i + 1}"></form>`).join('')}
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

  it.each([[1000, 3], [390, 2]])('at %i pixels wide shows %i at a time', async (width, size) => {
    vi.spyOn(window, 'matchMedia').mockImplementation((query) => ({
      matches: width <= Number(query.match(/max-width: (\d+)px/)[1]), addEventListener: vi.fn(),
    }));
    await load(7);
    expect(shown()).toHaveLength(size);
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

describe('people card menus', () => {
  beforeEach(async () => {
    document.body.innerHTML = `
      <ul class="people-cards">
        <details class="people-card-menu" open><summary id="first" tabindex="0"></summary></details>
        <details class="people-card-menu" open><summary id="second" tabindex="0"></summary></details>
      </ul>`;
    window.PHOTO_ORGANIZER.COMPONENTS.modal = { init: vi.fn(fakeModal) };
    (await loadModule('people/list.js')).people.initList(window.testI18n, config());
  });

  const openMenus = () => [...document.querySelectorAll('.people-card-menu[open] summary')].map((el) => el.id);

  it('closes the others when a click lands elsewhere', () => {
    document.querySelector('.people-cards').click();
    expect(openMenus()).toEqual([]);
  });

  it('closes on Escape and keeps focus on its button', () => {
    document.querySelector('#second').focus();
    document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape' }));
    expect(openMenus()).toEqual([]);
    expect(document.activeElement.id).toBe('second');
  });
});
