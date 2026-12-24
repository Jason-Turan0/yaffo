import { loadModule } from '../support/load_module.js';

describe('slider', () => {
  it('shows each slider its own value, from the start and as it moves', async () => {
    document.body.innerHTML = `
      <div class="slider"><output class="slider-value">80</output><input type="range" value="30"></div>
      <div class="slider"><output class="slider-value">10</output><input type="range" value="10"></div>
      <div class="slider"><input type="range" value="5"></div>`;
    await loadModule('components/slider.js');
    window.PHOTO_ORGANIZER.COMPONENTS.initSliders(window.testI18n);
    const [first, second] = document.querySelectorAll('.slider-value');
    expect(first.textContent).toBe('30');

    const input = document.querySelector('input');
    input.value = '45';
    input.dispatchEvent(new Event('input'));
    expect([first.textContent, second.textContent]).toEqual(['45', '10']);
  });
});
