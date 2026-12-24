import { loadModule } from '../support/load_module.js';

describe('dropdown menus', () => {
  beforeEach(async () => {
    document.body.innerHTML = `
      <p id="elsewhere"></p>
      <details class="dropdown-menu" open><summary id="first" tabindex="0"></summary></details>
      <details class="dropdown-menu" open><summary id="second" tabindex="0"></summary><i id="inside"></i></details>`;
    (await loadModule('components/dropdown_menu.js')).COMPONENTS.initDropdownMenus();
  });

  const openMenus = () => [...document.querySelectorAll('.dropdown-menu[open] summary')].map((el) => el.id);

  it('closes all of them when a click lands elsewhere, and the others when it lands in one', () => {
    document.querySelector('#inside').click();
    expect(openMenus()).toEqual(['second']);
    document.querySelector('#elsewhere').click();
    expect(openMenus()).toEqual([]);
  });

  it('closes on Escape and keeps focus on its button', () => {
    document.querySelector('#second').focus();
    document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape' }));
    expect(openMenus()).toEqual([]);
    expect(document.activeElement.id).toBe('second');
  });
});
