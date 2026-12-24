import { loadModule } from '../support/load_module.js';
// The server's filter table (yaffo/lib/filters/media_filter_params.py), kept in step
// by tests/yaffo/domain/test_media_filter_params.py.
import config from '../fixtures/media_filter_config.json';

// The client-side filter engine mirrors the home route's server-side filter
// semantics (yaffo/web/routes/home.py); these tests pin the shared rules: empty
// controls mean "no filter", any/all people-and-label matching, tag name/value
// matching, and the same flat-earth proximity bounding box.

const FORM_HTML = `
  <form id="filter-form">
    <input type="text" name="path" value="">
    <select name="year"><option value="" selected></option><option value="2021">2021</option></select>
    <select name="month"><option value="" selected></option><option value="7">7</option></select>
    <select name="device"><option value="" selected></option><option value="X-T4">X-T4</option></select>
    <select name="favorite"><option value="" selected></option><option value="1">1</option></select>
    <select name="media-type"><option value="" selected></option><option value="video">video</option></select>
    <select name="shape"><option value="" selected></option><option value="portrait">portrait</option><option value="landscape">landscape</option></select>
    <select name="gender"><option value="" selected></option><option value="0">0</option><option value="1">1</option></select>
    <input type="radio" name="person-match-type" value="any" checked>
    <input type="radio" name="person-match-type" value="all">
    <input type="checkbox" name="person" value="1">
    <input type="checkbox" name="person" value="2">
    <input type="radio" name="labels-match-type" value="any" checked>
    <input type="radio" name="labels-match-type" value="all">
    <input type="checkbox" name="labels" value="10">
    <input type="checkbox" name="labels" value="20">
    <select name="tag-name"><option value="" selected></option><option value="Event">Event</option></select>
    <select name="tag-value"><option value="" selected></option><option value="Vacation">Vacation</option></select>
    <input type="checkbox" name="location" value="Old Town">
    <input type="checkbox" name="unnamed" value="1">
    <input type="hidden" name="proximity-lat" value="">
    <input type="hidden" name="proximity-lon" value="">
    <input type="number" name="proximity-distance" value="">
  </form>
`;

const baseItem = () => ({
  id: 1,
  name: 'Old Town',
  photo_path: '/media/2021/IMG_1.jpg',
  media_type: 'photo',
  shape: 'landscape',
  lat: 43.4,
  lon: 11.8,
  year: 2021,
  month: 7,
  device: 'X-T4',
  favorite: true,
  person_ids: [1, 2],
  genders: [0, 1],
  label_ids: [10, 20],
  tags: [{ name: 'Event', value: 'Vacation' }],
});

let core;
let form;

const setControl = (name, value) => {
  const control = form.querySelector(`[name="${name}"]`);
  control.value = value;
};

const check = (name, value) => {
  form.querySelector(`[name="${name}"][value="${value}"]`).checked = true;
};

const predicate = () => core.buildPredicate(core.readCriteria(form, config), config, { distanceUnit: 'km' });

beforeEach(async () => {
  document.body.innerHTML = FORM_HTML;
  form = document.getElementById('filter-form');
  const app = await loadModule('filters/client_filter.js');
  core = app.filters.clientFilterCore;
});

describe('readCriteria', () => {
  it('treats an untouched form as no filters', () => {
    const criteria = core.readCriteria(form, config);
    expect(criteria).toMatchObject({
      path: null, year: null, month: null, device: null, favorite: false,
      media_type: null, shape: null, gender: null, tag_name: null, tag_value: null,
      unnamed: false, proximity_lat: null, proximity_lon: null, proximity_distance: null,
      person_match_type: 'any', labels_match_type: 'any',
    });
    expect(criteria.person_ids).toEqual([]);
    expect(criteria.label_ids).toEqual([]);
    expect(criteria.location_names).toEqual([]);
  });

  it('collects multi-select values and match types', () => {
    check('person', '1');
    check('person', '2');
    form.querySelector('[name="person-match-type"][value="all"]').checked = true;
    const criteria = core.readCriteria(form, config);
    expect(criteria.person_ids).toEqual([1, 2]);
    expect(criteria.person_match_type).toBe('all');
  });
});

describe('buildPredicate', () => {
  it('matches everything when nothing is selected', () => {
    expect(predicate()(baseItem())).toBe(true);
    expect(predicate()({ id: 2 })).toBe(true);
  });

  it('path filter is a case-insensitive substring over the stored path', () => {
    setControl('path', 'img_1');
    expect(predicate()(baseItem())).toBe(true);
    expect(predicate()({ ...baseItem(), photo_path: '/media/other.png' })).toBe(false);
  });

  it('filters on year, month, device, favorite and media type', () => {
    setControl('year', '2021');
    setControl('month', '7');
    setControl('device', 'X-T4');
    setControl('favorite', '1');
    expect(predicate()(baseItem())).toBe(true);
    expect(predicate()({ ...baseItem(), year: 2020 })).toBe(false);
    expect(predicate()({ ...baseItem(), favorite: false })).toBe(false);

    setControl('media-type', 'video');
    expect(predicate()(baseItem())).toBe(false);
    expect(predicate()({ ...baseItem(), media_type: 'video' })).toBe(true);
  });

  it('people: any matches one overlap, all requires every selected id', () => {
    check('person', '1');
    check('person', '2');
    expect(predicate()({ ...baseItem(), person_ids: [2, 9] })).toBe(true);

    check('person-match-type', 'all');
    expect(predicate()({ ...baseItem(), person_ids: [2, 9] })).toBe(false);
    expect(predicate()({ ...baseItem(), person_ids: [1, 2, 9] })).toBe(true);
  });

  it('gender matches when any face resolves to the selected gender', () => {
    setControl('gender', '0');
    expect(predicate()(baseItem())).toBe(true);
    expect(predicate()({ ...baseItem(), genders: [1] })).toBe(false);
    expect(predicate()({ ...baseItem(), genders: [] })).toBe(false);
  });

  it('labels follow the same any/all rules as people', () => {
    check('labels', '10');
    expect(predicate()({ ...baseItem(), label_ids: [10] })).toBe(true);
    expect(predicate()({ ...baseItem(), label_ids: [30] })).toBe(false);
  });

  it('tag name alone matches any value; name+value must both match', () => {
    setControl('tag-name', 'Event');
    expect(predicate()(baseItem())).toBe(true);
    expect(predicate()({ ...baseItem(), tags: [{ name: 'Place', value: 'x' }] })).toBe(false);

    setControl('tag-value', 'Vacation');
    expect(predicate()(baseItem())).toBe(true);
    expect(predicate()({ ...baseItem(), tags: [{ name: 'Event', value: 'Work' }] })).toBe(false);
  });

  it('location names match the marker name', () => {
    check('location', 'Old Town');
    expect(predicate()(baseItem())).toBe(true);
    expect(predicate()({ ...baseItem(), name: 'Beach' })).toBe(false);
    expect(predicate()({ ...baseItem(), name: null })).toBe(false);
  });

  it('unnamed-only keeps items whose name is null or empty', () => {
    check('unnamed', '1');
    expect(predicate()(baseItem())).toBe(false);
    expect(predicate()({ ...baseItem(), name: null })).toBe(true);
    expect(predicate()({ ...baseItem(), name: '' })).toBe(true);
  });

  it('proximity uses the server bounding box in the saved unit', () => {
    setControl('proximity-lat', '38.6');
    setControl('proximity-lon', '-90.2');
    setControl('proximity-distance', '1'); // 1 km ≈ 0.009° latitude
    const near = { ...baseItem(), lat: 38.6005, lon: -90.2 };
    const far = { ...baseItem(), lat: 38.62, lon: -90.2 };
    expect(predicate()(near)).toBe(true);
    expect(predicate()(far)).toBe(false);

    // the same distance in miles reaches farther
    const miles = core.buildPredicate(core.readCriteria(form, config), config, { distanceUnit: 'mi' });
    expect(miles({ ...baseItem(), lat: 38.614, lon: -90.2 })).toBe(true);
  });
});

describe('initClientFilter', () => {
  it('intercepts submit and hands the map a fresh predicate', async () => {
    const app = await loadModule('filters/client_filter.js');
    const received = [];
    app.filters.initClientFilter({
      form,
      config,
      distanceUnit: 'km',
      onApply: (p) => received.push(p),
    });

    expect(received).toHaveLength(1);  // the URL's filters (the form as loaded) apply straight away
    setControl('year', '2021');
    form.dispatchEvent(new window.Event('submit', { cancelable: true }));

    expect(received).toHaveLength(2);
    expect(received[1]({ ...baseItem(), year: 2021 })).toBe(true);
    expect(received[1]({ ...baseItem(), year: 1999 })).toBe(false);
  });
});

describe('exact media ids (the URL-only item filter)', () => {
  const CONTROLS = { year: ['year'], people: ['person_ids', 'person_match_type'] };

  const start = async (itemIds) => {
    window.history.replaceState(null, '', '/locations?item=1&item=3&year=2021');
    const app = await loadModule('filters/client_filter.js');
    const countEl = document.createElement('span');
    const received = [];
    const api = app.filters.initClientFilter({
      form, config, distanceUnit: 'km', itemIds, controls: CONTROLS, countEl,
      onApply: (p) => received.push(p),
    });
    return { api, countEl, received };
  };

  it('apply on load, counted as one filter', async () => {
    setControl('year', '2021');
    const { countEl, received } = await start([1, 3]);

    expect(received).toHaveLength(1);
    expect(received[0]({ ...baseItem(), id: 1 })).toBe(true);
    expect(received[0]({ ...baseItem(), id: 2 })).toBe(false);
    expect(received[0]({ ...baseItem(), id: 3, year: 1999 })).toBe(false);  // the URL's year applies too
    expect(countEl.textContent).toBe('2');
    expect(countEl.hidden).toBe(false);
  });

  it('are dropped, from the URL too, by the first Apply', async () => {
    const { countEl, received } = await start([1, 3]);
    check('person', '1');
    check('person-match-type', 'all');
    form.dispatchEvent(new window.Event('submit', { cancelable: true }));

    expect(received[1]({ ...baseItem(), id: 2 })).toBe(true);
    expect(window.location.search).toBe('?year=2021');
    expect(countEl.textContent).toBe('1');  // people, once, however many of its parameters
  });

  it('are dropped by Clear, which hides the count', async () => {
    const { api, countEl, received } = await start([1, 3]);
    api.clear();

    expect(received[1]({ ...baseItem(), id: 2 })).toBe(true);
    expect(countEl.textContent).toBe('0');
    expect(countEl.hidden).toBe(true);
  });

  it('leave a page without them unrestricted', async () => {
    const { received } = await start([]);
    expect(received[0]({ ...baseItem(), id: 99 })).toBe(true);
  });
});


describe('shape', () => {
  it('keeps only items of the selected shape', () => {
    setControl('shape', 'portrait');
    const matches = predicate();

    expect(matches({ ...baseItem(), shape: 'portrait' })).toBe(true);
    expect(matches({ ...baseItem(), shape: 'landscape' })).toBe(false);
  });

  it('drops an item whose dimensions were never recorded', () => {
    // Mirrors the SQL, where the NULL width/height comparison is false: an unsized
    // item has no known shape, so it belongs to none of them.
    setControl('shape', 'portrait');

    expect(predicate()({ ...baseItem(), shape: null })).toBe(false);
  });

  it('ignores an unknown shape rather than matching nothing', () => {
    setControl('shape', 'bogus');

    expect(core.readCriteria(form, config).shape).toBe(null);
    expect(predicate()({ ...baseItem(), shape: 'landscape' })).toBe(true);
  });
});

describe('the form is read from the server table', () => {
  it('reads a filter the JS never names, by its table entry', () => {
    // A parameter added to the server's table is read with no change here.
    const extended = {
      ...config,
      params: [...config.params, { param: 'rating', key: 'rating', kind: 'int', choices: [1, 2, 3], default: null }],
    };
    form.insertAdjacentHTML('beforeend', '<input name="rating" value="2">');
    expect(core.readCriteria(form, extended).rating).toBe(2);
    form.querySelector('[name="rating"]').value = '9';
    expect(core.readCriteria(form, extended).rating).toBe(null);
  });
});
