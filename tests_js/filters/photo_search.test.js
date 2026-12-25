import { loadModule } from '../support/load_module.js';

describe('photo search box', () => {
  let input;
  let submitted;

  const type = (text) => {
    input.value = text;
    input.dispatchEvent(new window.Event('input', { bubbles: true }));
  };
  const press = (key) => {
    const event = new window.KeyboardEvent('keydown', { key, bubbles: true, cancelable: true });
    input.dispatchEvent(event);
    return event;
  };
  const list = () => document.getElementById('photo-search-suggestions');
  const shown = () => (list().hidden ? [] : [...list().children].filter((li) => !li.hidden).map((li) => li.id));

  const setUp = async (value = '') => {
    document.body.innerHTML = `
      <form id="filter-form"></form>
      <div id="photo-search">
        <input type="search" name="q" form="filter-form" value="${value}">
        <button type="submit"></button>
        <ul id="photo-search-suggestions" hidden>
          <li id="beach" data-name="beach" data-url="#labels=1" hidden></li>
          <li id="noel" data-name="Noël" data-url="#labels=2" hidden></li>
          <li id="text" data-search></li>
        </ul>
      </div>`;
    input = document.querySelector('input');
    submitted = 0;
    document.querySelector('form').requestSubmit = () => { submitted += 1; };
    (await loadModule('filters/photo_search.js')).filters.initPhotoSearch(window.testI18n, {});
  };

  it('offers labels that fit what is typed, whatever the case or accents', async () => {
    await setUp();
    type('BEA');
    expect(shown()).toEqual(['beach', 'text']);
    expect(document.getElementById('text').textContent).toBe('media:filters.searchFor');
    type('noel');
    expect(shown()).toEqual(['noel', 'text']);
    type('sandcastle');
    expect(shown()).toEqual([]);
    type('');
    expect(shown()).toEqual([]);
  });

  it('opens a label or searches for the text from the keyboard', async () => {
    await setUp();
    type('bea');
    press('Enter');
    expect([submitted, shown()]).toEqual([1, []]);  // the text, not the first label
    type('bea');
    press('ArrowDown');
    expect(input.getAttribute('aria-activedescendant')).toBe('beach');
    press('Enter');
    expect(window.location.hash).toBe('#labels=1');
    type('bea');
    press('ArrowUp');
    press('Enter');
    expect(submitted).toBe(2);
  });

  it('searches on Enter without a suggestion, but not while a character is composed', async () => {
    await setUp();
    type('sandcastle');
    input.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', isComposing: true, bubbles: true }));
    expect(submitted).toBe(0);
    press('Enter');
    expect(submitted).toBe(1);
  });

  it('shows that a search has started until the page is shown again', async () => {
    await setUp();
    const busy = () => document.querySelector('#photo-search button').getAttribute('aria-busy');
    const submit = () => document.querySelector('form').dispatchEvent(new window.Event('submit'));
    submit();
    expect(busy()).toBeNull();  // only the filters
    type('sandcastle');
    submit();
    expect(busy()).toBe('true');
    window.dispatchEvent(new window.Event('pageshow'));
    expect(busy()).toBeNull();
  });

  it('closes on Escape and keeps the text', async () => {
    await setUp();
    type('bea');
    expect(press('Escape').defaultPrevented).toBe(true);
    expect([shown(), input.value]).toEqual([[], 'bea']);
  });

  it('drops the search when the box is emptied with its clear button', async () => {
    await setUp('beach');
    input.value = '';
    input.dispatchEvent(new window.Event('search'));
    expect(submitted).toBe(1);
  });
});
