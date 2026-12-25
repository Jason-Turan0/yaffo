import { loadModule } from './support/load_module.js';

const loadSearchableSelect = async () => {
  const PO = await loadModule('searchable-select.js');
  PO.COMPONENTS.searchableSelect.initAll(window.testI18n);
  return window.SearchableSelect;
};

const fixture = ({ disabled = false, searchDisabled = false } = {}) => {
  document.documentElement.dataset.selectSearch = 'Type to search';
  document.documentElement.dataset.selectNoResults = 'No results';
  document.documentElement.dataset.selectPlaceholder = 'Select';
  document.body.innerHTML = `
    <label>
      Person
      <select class="searchable-select"${disabled ? ' disabled' : ''}${searchDisabled ? ' data-search-disabled' : ''}>
        <option value="">Choose one</option>
        <option value="ada">Ada Lovelace</option>
        <option value="grace" selected>Grace Hopper</option>
        <option value="katherine">Katherine Johnson</option>
      </select>
    </label>`;
  Element.prototype.scrollIntoView = vi.fn();
  return document.querySelector('select');
};

const optionTexts = () =>
  Array.from(document.querySelectorAll('.searchable-select-option')).map((el) => el.textContent);

describe('SearchableSelect', () => {
  it('treats provider-supplied model labels as text', async () => {
    const select = fixture();
    const label = '<img src=x onerror="window.bad=true"> Model';
    select.selectedOptions[0].textContent = label;
    await loadSearchableSelect();
    expect(document.querySelector('.searchable-select-text').textContent).toBe(label);
    expect(document.querySelector('.searchable-select-display img')).toBeNull();
  });

  it('auto-initializes searchable selects and hides the original select', async () => {
    const select = fixture();

    await loadSearchableSelect();

    expect(select.dataset.searchableInitialized).toBe('true');
    expect(select.style.display).toBe('none');
    expect(document.querySelector('.searchable-select-text').textContent).toBe('Grace Hopper');
    expect(optionTexts()).toEqual(['Choose one', 'Ada Lovelace', 'Grace Hopper', 'Katherine Johnson']);
  });

  it('filters options from the search input and shows the no-results state', async () => {
    fixture();
    await loadSearchableSelect();

    const search = document.querySelector('.searchable-select-search');
    search.value = 'ada';
    search.dispatchEvent(new Event('input', { bubbles: true }));

    expect(optionTexts()).toEqual(['Ada Lovelace']);

    search.value = 'zzz';
    search.dispatchEvent(new Event('input', { bubbles: true }));

    expect(document.querySelector('.searchable-select-no-results').textContent).toBe('components:select.noResults');
  });

  it('renders the search input on open and filters visible options while typing', async () => {
    fixture();
    await loadSearchableSelect();

    document.querySelector('.searchable-select-display').click();

    expect(document.querySelector('.searchable-select-wrapper').classList.contains('open')).toBe(true);
    const search = document.querySelector('.searchable-select-search');
    expect(search).not.toBeNull();
    expect(search.placeholder).toBe('components:select.typeToSearch');

    search.value = 'hop';
    search.dispatchEvent(new Event('input', { bubbles: true }));

    expect(optionTexts()).toEqual(['Grace Hopper']);

    search.value = '';
    search.dispatchEvent(new Event('input', { bubbles: true }));

    expect(optionTexts()).toEqual(['Choose one', 'Ada Lovelace', 'Grace Hopper', 'Katherine Johnson']);
  });

  it('selects an option, dispatches change, updates text, and closes', async () => {
    const select = fixture();
    const change = vi.fn();
    select.addEventListener('change', change);
    await loadSearchableSelect();

    document.querySelector('[data-value="ada"]').click();

    expect(select.value).toBe('ada');
    expect(change).toHaveBeenCalledTimes(1);
    expect(document.querySelector('.searchable-select-text').textContent).toBe('Ada Lovelace');
    expect(document.querySelector('.searchable-select-wrapper').classList.contains('open')).toBe(false);
  });

  it('supports keyboard navigation and enter selection', async () => {
    const select = fixture();
    await loadSearchableSelect();
    const display = document.querySelector('.searchable-select-display');
    const wrapper = document.querySelector('.searchable-select-wrapper');

    display.click();
    wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
    wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
    wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));

    expect(select.value).toBe('ada');
  });

  it('omits the search input when search is disabled but still supports keyboard selection', async () => {
    const select = fixture({ searchDisabled: true });
    await loadSearchableSelect();

    expect(document.querySelector('.searchable-select-search')).toBeNull();
    const display = document.querySelector('.searchable-select-display');
    const wrapper = document.querySelector('.searchable-select-wrapper');

    display.click();
    expect(wrapper.classList.contains('open')).toBe(true);
    wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
    wrapper.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));

    expect(select.value).toBe('');
  });

  it('does not open disabled selects', async () => {
    fixture({ disabled: true });
    await loadSearchableSelect();

    document.querySelector('.searchable-select-display').click();

    expect(document.querySelector('.searchable-select-wrapper').classList.contains('open')).toBe(false);
    expect(document.querySelector('.searchable-select-wrapper').classList.contains('disabled')).toBe(true);
  });

  it('initializes selects added by htmx swaps and skips already-initialized selects', async () => {
    const select = fixture();
    const SearchableSelect = await loadSearchableSelect();

    SearchableSelect.init(select);
    expect(document.querySelectorAll('.searchable-select-wrapper')).toHaveLength(1);

    document.body.insertAdjacentHTML('beforeend', `
      <select class="searchable-select">
        <option value="one">One</option>
      </select>`);
    document.dispatchEvent(new Event('htmx:afterSwap'));
    await Promise.resolve();

    expect(document.querySelectorAll('.searchable-select-wrapper')).toHaveLength(2);
  });

  describe('with data-allow-new', () => {
    const load = async () => {
      const select = fixture();
      select.setAttribute('data-allow-new', '');
      await loadSearchableSelect();
      return select;
    };
    const type = (text, key = 'Enter') => {
      document.querySelector('.searchable-select-display').click();
      const search = document.querySelector('.searchable-select-search');
      search.value = text;
      search.dispatchEvent(new Event('input', { bubbles: true }));
      const shown = optionTexts();
      if (key) search.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true }));
      return shown;
    };

    it('adds what was typed, even when someone listed starts the same', async () => {
      const select = await load();
      expect(type(' Ada ')).toEqual(['Ada Lovelace', 'components:select.addNew']);
      expect(select.value).toBe('Ada');
      expect(document.querySelector('.searchable-select-text').textContent).toBe('Ada');
    });

    it('picks the person listed when the whole name is typed in any case', async () => {
      const select = await load();
      expect(type('ada lovelace')).toEqual(['Ada Lovelace']);
      expect(select.value).toBe('ada');
    });

    it('drops an added name once another is chosen', async () => {
      const select = await load();
      type('Maya');
      type('Noor');
      expect(select.value).toBe('Noor');
      expect(select.options).toHaveLength(5);
      type('Grace Hopper');
      expect(select.options).toHaveLength(4);
    });

    it('closes on Escape without closing the dialog around it', async () => {
      await load();
      const onEscape = vi.fn();
      document.addEventListener('keydown', onEscape);
      type('Maya', 'Escape');
      document.removeEventListener('keydown', onEscape);
      expect(document.querySelector('.searchable-select-wrapper').classList.contains('open')).toBe(false);
      expect(onEscape).not.toHaveBeenCalled();
    });
  });

  describe('which way it opens', () => {
    const openWith = async ({ top, height = 300, dialog = null }) => {
      fixture();
      await loadSearchableSelect();
      const wrapper = document.querySelector('.searchable-select-wrapper');
      const dropdown = document.querySelector('.searchable-select-dropdown');
      wrapper.getBoundingClientRect = () => ({ top, bottom: top + 40 });
      Object.defineProperty(dropdown, 'offsetHeight', { value: height });
      if (dialog) {
        document.querySelector('label').style.overflowY = 'hidden';
        document.querySelector('label').getBoundingClientRect = () => dialog;
      }
      document.querySelector('.searchable-select-display').click();
      return { up: wrapper.classList.contains('opens-up'), maxHeight: dropdown.style.maxHeight };
    };

    beforeEach(() => vi.stubGlobal('innerHeight', 800));
    afterEach(() => vi.unstubAllGlobals());

    it.each([
      ['down when it fits', { top: 100 }, { up: false, maxHeight: '' }],
      ['up at the bottom of the window', { top: 700 }, { up: true, maxHeight: '' }],
      ['up when the dialog around it would cut it off', { top: 400, dialog: { top: 50, bottom: 460 } }, { up: true, maxHeight: '' }],
      ['shorter when neither side has room', { top: 400, height: 600 }, { up: true, maxHeight: '392px' }],
      ['down when there is even less room above', { top: 200, height: 600 }, { up: false, maxHeight: '552px' }],
    ])('opens %s', async (_, where, expected) => {
      expect(await openWith(where)).toEqual(expected);
    });
  });
});
