import {keepPreviousDashboardDesign, stableDashboardJson as stableStringify} from './dashboard-snapshots.mjs';
import {dashboardProjectProblem, normalizeDashboardTerrain} from './dashboard-project.mjs';
import {readStoredCameraView} from './storybook-camera-views.mjs';
import {createCameraPreferences, legacyCameraPreferencesKey} from './storybook-camera-preferences.mjs';
import {storybookLightControlLabels} from './storybook-state.mjs';
import {loadVacuumMap} from './storybook-vacuum-map.mjs';
import {vacuumMapMetadata} from './storybook-vacuum-alignment.mjs';
import {readVacuumSurvey, sampleVacuumSurvey, markVacuumMismatch, vacuumSurveyKey} from './storybook-vacuum-survey.mjs';
import '../public/control-actions.js';

/**
 * Roomcraft's Home Assistant transport. The editor artwork and interaction
 * live in /local/roomcraft/editor.html; this card supplies the authenticated
 * `hass` methods that only a Lovelace card receives. No token is serialized
 * into the iframe or stored in its local draft.
 */
const CHANNEL = 'roomcraft-ha';
const DASHBOARD = 'second-floor';
const HOME_DASHBOARD = 'roomcraft-home';
const STUDIO_PATHS = ['/second-floor/studio', '/roomcraft-home/studio'];
const PLAN_VIEW = 'plan';
const MAX_PNG_BYTES = 10 * 1024 * 1024;
const MAX_JSON_BYTES = 16 * 1024 * 1024;
const EDITOR_URL = '/local/roomcraft/editor.html';
const CAMERA_ELEMENT_TYPE = 'custom:roomcraft-camera-thumbnail';
const OBJECT_ELEMENT_TYPE = 'custom:roomcraft-object-control';
const MENU_ELEMENT_TYPE = 'custom:roomcraft-entity-menu';
const PLAN_WIDTH = 1536;
const PLAN_HEIGHT = 1024;
const SCENE_WIDTH = 1536;
const SCENE_HEIGHT = 864;
const SCENE_LEFT = 0;
const SCENE_TOP = 80;
const ROOMCRAFT_SCENE = 'full-width-v1';
const PREVIOUS_SCENE = 'wall-to-wall-v1';
const PREVIOUS_SCENE_BOUNDS = { width: 1472, height: 828, left: 20, top: 96 };
const HEADER_TOP = '5.3%';
const INTERFACE_BUTTON_TYPES = new Set(['uiEdit', 'uiStatusAir', 'uiStatusElectrical']);
const INTERFACE_BUTTON_VARS = Object.freeze({
  '--roomcraft-control-bg': 'rgba(16, 40, 43, 0.88)',
  '--roomcraft-control-border': 'rgba(216, 255, 240, 0.65)',
  '--roomcraft-control-color': '#d8fff0',
  '--roomcraft-control-shadow': '0 3px 10px rgba(7, 21, 24, 0.61)',
});
const CONTROL_ACTIONS = ['auto', 'toggle', 'activate', 'more-info', 'none'];
const VISUAL_KINDS = ['light', 'fan', 'climate', 'window', 'door', 'vacuum', 'device', 'none'];
const LIGHT_FORMS = ['table_lamp', 'bud_lamp', 'cloud_floor_lamp', 'bloom_ceiling', 'star_pendant', 'acorn_sconce'];
const controlActions = window.RoomcraftControlActions;
const DETAIL_VISIBILITY_EVENT = 'roomcraft-detail-visibility';
const DETAIL_VISIBILITY_KEY = 'roomcraft.show-object-details.v1';
const STORYBOOK_DETAIL_POSITION = `
  :host([data-detail-fit]) [data-storybook-detail]{left:var(--detail-left);top:var(--detail-top);
    right:auto;bottom:auto;transform:none}
`;

function measureDetail(badge) {
  if (!badge?.offsetWidth || !badge.offsetHeight) return undefined;
  return { width: badge.offsetWidth, height: badge.offsetHeight };
}

function readDetailVisibility() {
  try { return window.localStorage?.getItem(DETAIL_VISIBILITY_KEY) === 'true'; }
  catch { return false; }
}

let roomcraftDetailsVisible = readDetailVisibility();

function setDetailVisibility(visible) {
  roomcraftDetailsVisible = Boolean(visible);
  try { window.localStorage?.setItem(DETAIL_VISIBILITY_KEY, String(roomcraftDetailsVisible)); }
  catch { /* Storage can be unavailable in a locked-down WebView. */ }
  window.dispatchEvent?.(new CustomEvent(DETAIL_VISIBILITY_EVENT, {
    detail: { visible: roomcraftDetailsVisible },
  }));
}

function isObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

class BridgeError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

function findPlanCard(config) {
  if (Object.hasOwn(config, 'roomcraft_plan')) {
    const card = config.roomcraft_plan;
    if (isObject(card) && card.type === 'picture-elements' && Array.isArray(card.elements)) return card;
    throw new Error('The saved Roomcraft control projection is invalid.');
  }
  const view = Array.isArray(config.views)
    ? config.views.find(candidate => isObject(candidate) && candidate.path === PLAN_VIEW)
    : null;
  const card = Array.isArray(view?.cards)
    ? view.cards.find(candidate => isObject(candidate) && candidate.type === 'picture-elements')
    : null;
  if (!card) throw new Error('The Second Floor picture plan was not found.');
  return card;
}

function percent(value, span) { return `${Math.round(value / span * 10000) / 100}%`; }

function stylePercent(value) {
  if (typeof value !== 'string' || !/^-?\d{1,3}(?:\.\d+)?%$/.test(value)) return null;
  const number = Number.parseFloat(value);
  return Number.isFinite(number) ? number : null;
}

function sceneHotspot(hotspot) {
  const element = structuredClone(hotspot);
  if (isObject(element.style)) {
    const left = stylePercent(element.style.left);
    if (left !== null) element.style.left = percent(PLAN_WIDTH * left / 100 - SCENE_LEFT, SCENE_WIDTH);
    const width = stylePercent(element.style.width);
    if (width !== null) element.style.width = percent(PLAN_WIDTH * width / 100, SCENE_WIDTH);
    const top = stylePercent(element.style.top);
    if (top !== null) element.style.top = percent(PLAN_HEIGHT * top / 100 - SCENE_TOP, SCENE_HEIGHT);
    const height = stylePercent(element.style.height);
    if (height !== null) element.style.height = percent(PLAN_HEIGHT * height / 100, SCENE_HEIGHT);
  }
  return element;
}

function projectHotspot(element, scene) {
  const hotspot = structuredClone(element);
  const bounds = scene === PREVIOUS_SCENE ? PREVIOUS_SCENE_BOUNDS :
    { width: SCENE_WIDTH, height: SCENE_HEIGHT, left: SCENE_LEFT, top: SCENE_TOP };
  if (isObject(hotspot.style)) {
    const left = stylePercent(hotspot.style.left);
    if (left !== null) hotspot.style.left = percent(bounds.width * left / 100 + bounds.left, PLAN_WIDTH);
    const width = stylePercent(hotspot.style.width);
    if (width !== null) hotspot.style.width = percent(bounds.width * width / 100, PLAN_WIDTH);
    const top = stylePercent(hotspot.style.top);
    if (top !== null) hotspot.style.top = percent(bounds.height * top / 100 + bounds.top, PLAN_HEIGHT);
    const height = stylePercent(hotspot.style.height);
    if (height !== null) hotspot.style.height = percent(bounds.height * height / 100, PLAN_HEIGHT);
  }
  return hotspot;
}

function editableHotspots(elements, scene = null) {
  return Array.isArray(elements)
    ? elements.filter(element => isObject(element) && element.type === 'state-icon')
      .map((element, index) => ({
        ...((scene === ROOMCRAFT_SCENE || scene === PREVIOUS_SCENE)
          ? projectHotspot(element, scene) : structuredClone(element)),
        id: typeof element.id === 'string' ? element.id : `ha-dashboard-${index + 1}`,
      }))
    : [];
}

function validCameraThumbnail(item) {
  if (!isObject(item) || item.type !== 'cameraThumbnail') return false;
  const entity = item.entityId ?? '';
  const image = item.imageEntityId ?? '';
  const events = item.eventEntityIds ?? [];
  return typeof item.id === 'string' && item.id.length > 0 && item.id.length <= 128 &&
    typeof entity === 'string' && (entity === '' || /^camera\.[a-z0-9_]+$/.test(entity)) &&
    typeof image === 'string' && (image === '' || /^image\.[a-z0-9_]+$/.test(image)) &&
    (item.previewMode === undefined || ['event', 'live', 'live_auto', 'event_live', 'offline'].includes(item.previewMode)) &&
    Array.isArray(events) && events.length <= 6 &&
    events.every(id => typeof id === 'string' && /^binary_sensor\.[a-z0-9_]+$/.test(id)) &&
    new Set(events).size === events.length &&
    [item.x, item.y, item.w, item.h, item.rotation ?? 0].every(value => typeof value === 'number' && Number.isFinite(value)) &&
    item.x >= 0 && item.x <= PLAN_WIDTH && item.y >= 0 && item.y <= PLAN_HEIGHT &&
    item.w >= 40 && item.w <= PLAN_WIDTH && item.h >= 40 && item.h <= PLAN_HEIGHT;
}

function cameraThumbnailElements(items) {
  return items.filter(item => isObject(item) && item.type === 'cameraThumbnail').map(item => {
    if (!validCameraThumbnail(item)) throw new Error('The layout has an invalid camera thumbnail.');
    return {
      type: CAMERA_ELEMENT_TYPE,
      roomcraft_item_id: item.id,
      title: typeof item.name === 'string' ? item.name.slice(0, 120) : 'Camera',
      camera_entity: item.entityId || '',
      image_entity: item.imageEntityId || '',
      preview_mode: item.previewMode || 'event',
      event_entities: item.eventEntityIds || [],
      style: {
        left: percent(item.x - SCENE_LEFT, SCENE_WIDTH), top: percent(item.y - SCENE_TOP, SCENE_HEIGHT),
        width: percent(item.w, SCENE_WIDTH), height: percent(item.h, SCENE_HEIGHT),
        transform: `translate(-50%, -50%) rotate(${item.rotation || 0}deg)`,
        'z-index': 3,
      },
    };
  });
}

function validObjectControl(item) {
  if (!isObject(item) || item.type === 'cameraThumbnail') return false;
  return typeof item.id === 'string' && item.id.length > 0 && item.id.length <= 128 &&
    typeof item.entityId === 'string' && /^[a-z_]+\.[a-z0-9_]+$/.test(item.entityId) &&
    (item.controlLabel === undefined || typeof item.controlLabel === 'string' && item.controlLabel.length <= 80) &&
    (item.controlIcon === undefined || item.controlIcon === '' || typeof item.controlIcon === 'string' && /^mdi:[a-z0-9-]+$/.test(item.controlIcon)) &&
    (item.visualKind === undefined || item.visualKind === 'auto' || VISUAL_KINDS.includes(item.visualKind)) &&
    (item.lightForm === undefined || LIGHT_FORMS.includes(item.lightForm)) &&
    (item.tapAction === undefined || CONTROL_ACTIONS.includes(item.tapAction)) &&
    (item.holdAction === undefined || CONTROL_ACTIONS.includes(item.holdAction)) &&
    (item.tapEntityId === undefined || typeof item.tapEntityId === 'string' &&
      (item.tapEntityId === '' || /^[a-z_]+\.[a-z0-9_]+$/.test(item.tapEntityId))) &&
    (item.holdEntityId === undefined || typeof item.holdEntityId === 'string' &&
      (item.holdEntityId === '' || /^[a-z_]+\.[a-z0-9_]+$/.test(item.holdEntityId))) &&
    (item.presenceEntityId === undefined || typeof item.presenceEntityId === 'string' &&
      (item.presenceEntityId === '' || /^binary_sensor\.[a-z0-9_]+$/.test(item.presenceEntityId))) &&
    (item.vacuumMapEntityId === undefined || typeof item.vacuumMapEntityId === 'string' &&
      (item.vacuumMapEntityId === '' || /^camera\.[a-z0-9_]+$/.test(item.vacuumMapEntityId))) &&
    (item.vacuumMapId === undefined || Number.isSafeInteger(item.vacuumMapId) && item.vacuumMapId > 0) &&
    (item.vacuumPositionTransform === undefined || Array.isArray(item.vacuumPositionTransform) &&
      item.vacuumPositionTransform.length === 6 && item.vacuumPositionTransform.every(value =>
        Number.isFinite(value) && Math.abs(value) <= 10000)) &&
    [item.x, item.y, item.w, item.h, item.rotation ?? 0].every(value => typeof value === 'number' && Number.isFinite(value)) &&
    item.x >= 0 && item.x <= PLAN_WIDTH && item.y >= 0 && item.y <= PLAN_HEIGHT &&
    item.w >= 12 && item.w <= PLAN_WIDTH && item.h >= 12 && item.h <= PLAN_HEIGHT;
}

function objectVisualKind(item) {
  if (VISUAL_KINDS.includes(item.visualKind)) return item.visualKind;
  const type = String(item.type || '').toLowerCase();
  const entity = String(item.entityId || '').toLowerCase();
  const label = String(item.controlLabel || item.name || '').toLowerCase();
  const domain = entity.split('.')[0];
  if (domain === 'vacuum' || type.includes('robotvacuum') || /\b(robot )?vacuum\b/.test(label)) return 'vacuum';
  if (domain === 'fan' || (type.includes('fan') && !label.includes('fan light')) ||
      (domain === 'switch' && /\bfan\b/.test(label) && !/\blight\b/.test(label))) return 'fan';
  if (domain === 'climate' || /\b(air conditioner|thermostat|a\/c)\b/.test(label)) return 'climate';
  if (domain === 'lock' || /\b(door|garage)\b/.test(label)) return 'door';
  if (domain === 'cover' || type === 'window' || /\b(window|blind|blinds|shade|shades)\b/.test(label)) return 'window';
  if (domain === 'light' || /light|lamp|sconce/.test(type) || /\b(light|lamp)\b/.test(label)) return 'light';
  return 'device';
}

function objectControlElements(items) {
  return items.filter(item => isObject(item) && !['cameraThumbnail', 'climateDisplay'].includes(item.type) && item.entityId).map(item => {
    if (!validObjectControl(item)) throw new Error('The layout has an invalid object control.');
    const visualKind = objectVisualKind(item);
    return {
      type: OBJECT_ELEMENT_TYPE,
      roomcraft_item_id: item.id,
      entity: item.entityId,
      title: item.controlLabel || item.name || item.entityId,
      control_icon: item.controlIcon || '',
      control_zone: item.type === 'controlZone',
      roomcraft_visual_kind: visualKind,
      // Catalog lights retain their recognizable form while Home Assistant owns
      // the truthful off/on/unavailable state and transparent hit target.
      ...(visualKind === 'light' ? { roomcraft_light_form:
        LIGHT_FORMS.includes(item.lightForm) ? item.lightForm : 'table_lamp' } : {}),
      ...(visualKind === 'device' && item.type === 'humidifier' ? { roomcraft_device_form: 'humidifier' } : {}),
      ...(visualKind === 'device' && item.type === 'airPurifier' ? { roomcraft_device_form: 'air_purifier' } : {}),
      ...(visualKind === 'device' && item.type === 'presenceSwitch' ? { roomcraft_device_form: 'presence_switch' } : {}),
      ...(visualKind === 'window' ? { roomcraft_window_axis: item.w < item.h ? 'vertical' : 'horizontal' } : {}),
      roomcraft_tap_action: item.tapAction || 'auto',
      roomcraft_hold_action: item.holdAction || 'auto',
      ...(item.tapEntityId ? { roomcraft_tap_entity: item.tapEntityId } : {}),
      ...(item.holdEntityId ? { roomcraft_hold_entity: item.holdEntityId } : {}),
      ...(item.presenceEntityId ? { roomcraft_presence_entity: item.presenceEntityId } : {}),
      ...(item.vacuumMapEntityId ? { roomcraft_vacuum_map_entity: item.vacuumMapEntityId } : {}),
      ...(item.vacuumMapId ? { roomcraft_vacuum_map_id: item.vacuumMapId } : {}),
      ...(item.vacuumPositionTransform ? { roomcraft_vacuum_position_transform: item.vacuumPositionTransform } : {}),
      style: {
        left: percent(item.x - SCENE_LEFT, SCENE_WIDTH), top: percent(item.y - SCENE_TOP, SCENE_HEIGHT),
        width: percent(item.w, SCENE_WIDTH), height: percent(item.h, SCENE_HEIGHT),
        transform: `translate(-50%, -50%) rotate(${item.rotation || 0}deg)`,
        'z-index': 4,
      },
    };
  });
}

function uiItem(items, type) {
  return Array.isArray(items) ? items.find(item => isObject(item) && item.type === type) : null;
}

function uiStyle(item, zIndex = 12) {
  return {
    left: percent(item.x - SCENE_LEFT, SCENE_WIDTH), top: percent(item.y - SCENE_TOP, SCENE_HEIGHT),
    width: percent(item.w, SCENE_WIDTH), height: percent(item.h, SCENE_HEIGHT),
    transform: `translate(-50%, -50%) rotate(${item.rotation || 0}deg)`, 'z-index': zIndex,
  };
}

function interfaceButtonStyle(item, nativeIcon = false) {
  const style = { ...uiStyle(item), ...INTERFACE_BUTTON_VARS };
  if (nativeIcon) Object.assign(style, {
    background: 'var(--roomcraft-control-bg)', border: '1px solid var(--roomcraft-control-border)',
    'border-radius': '50%', padding: '0', color: 'var(--roomcraft-control-color)',
    'box-shadow': 'var(--roomcraft-control-shadow)', 'box-sizing': 'border-box',
    display: 'grid', 'place-items': 'center', '--mdc-icon-size': '24px',
  });
  return style;
}

function applyEditableUi(element, items) {
  const result = structuredClone(element);
  let item = null;
  if (result.type === 'state-label' && result.entity === 'sensor.time') item = uiItem(items, 'uiTime');
  else if (result.type === 'icon' && result.icon === 'mdi:pencil-ruler' &&
      STUDIO_PATHS.includes(result.tap_action?.navigation_path)) item = uiItem(items, 'uiEdit');
  else if (result.type === 'custom:roomcraft-status-popup' && result.roomcraft_status_kind === 'air') item = uiItem(items, 'uiStatusAir');
  else if (result.type === 'custom:roomcraft-status-popup' && result.roomcraft_status_kind === 'electrical') item = uiItem(items, 'uiStatusElectrical');
  else if (result.type === 'custom:roomcraft-weather-outdoor') {
    item = uiItem(items, 'uiWeatherOrb');
    if (item) {
      result.celestial_x = Math.round(item.x - SCENE_LEFT);
      result.celestial_y = Math.round(item.y - SCENE_TOP);
      result.celestial_size = Math.round(Math.min(item.w, item.h));
    }
    return result;
  }
  if (item) {
    const uniform = INTERFACE_BUTTON_TYPES.has(item.type);
    result.style = { ...(isObject(result.style) ? result.style : {}),
      ...(uniform ? interfaceButtonStyle(item, result.type === 'icon') : uiStyle(item)) };
    if (result.type === 'custom:roomcraft-status-popup')
      result.roomcraft_popup_direction = item.y > SCENE_TOP + SCENE_HEIGHT / 2 ? 'up' : 'down';
  }
  return result;
}

function entityMenuElement(items = [], existing = []) {
  const previous = existing.find(element => isObject(element) &&
    element.type === MENU_ELEMENT_TYPE && element.roomcraft_menu === true);
  const sections = Array.isArray(previous?.sections) ? previous.sections.slice(0, 12)
    .filter(section => isObject(section) && typeof section.title === 'string' &&
      section.title.length <= 60 && Array.isArray(section.entities))
    .map(section => ({ title: section.title, entities: section.entities.filter(entity =>
      typeof entity === 'string' && /^[a-z_]+\.[a-z0-9_]+$/.test(entity)).slice(0, 200) })) : [];
  const boundObjects = items.filter(item => isObject(item) &&
    typeof item.entityId === 'string' && /^[a-z_]+\.[a-z0-9_]+$/.test(item.entityId))
    .map(item => ({ entity_id: item.entityId,
      label: item.controlLabel || item.name || item.entityId,
      icon: item.controlIcon || '' }));
  const position = uiItem(items, 'uiMenu');
  return { type: MENU_ELEMENT_TYPE, roomcraft_menu: true, title: 'Devices and sensors',
    sections, bound_objects: boundObjects,
    style: position ? uiStyle(position) : { left: '5.2%', top: HEADER_TOP, 'z-index': 12 } };
}

function migrateHeaderChrome(element, previousScene) {
  const result = structuredClone(element);
  const previousTop = previousScene === PREVIOUS_SCENE ? '3.6%' : '9%';
  const stateLabel = result.type === 'state-label' && typeof result.entity === 'string' &&
    (result.entity === 'sensor.time' || result.entity.startsWith('weather.'));
  if (stateLabel) {
    if (typeof result.prefix === 'string' && /^(weather|time)\s*[·:]?\s*$/i.test(result.prefix)) {
      delete result.prefix;
    }
    result.style = isObject(result.style) ? result.style : {};
    Object.assign(result.style, {
      color: '#f5f9f5', 'font-size': 'clamp(11px, 1vw, 14px)', 'font-weight': '600',
      background: 'rgba(17, 33, 35, 0.42)', 'border-radius': '9px', padding: '4px 7px',
      'text-shadow': '0 1px 2px rgba(0, 0, 0, 0.55)',
    });
  }
  if (previousScene === ROOMCRAFT_SCENE || !isObject(result.style) || result.style.top !== previousTop) return result;
  const action = isObject(result.tap_action) ? result.tap_action : {};
  const editorLink = result.type === 'icon' && result.icon === 'mdi:pencil-ruler' &&
    STUDIO_PATHS.includes(action.navigation_path);
  if (stateLabel || editorLink) result.style.top = HEADER_TOP;
  return result;
}

function updatePlanCard(config, image, hotspots, items = []) {
  const next = structuredClone(config);
  const card = findPlanCard(next);
  const previousScene = card.roomcraft_scene;
  const objects = objectControlElements(items);
  const linkedEntities = new Set(objects.map(element => element.entity));
  const retained = Array.isArray(card.elements)
    ? card.elements.filter(element => isObject(element) && element.type !== 'state-icon' &&
      !((element.type === CAMERA_ELEMENT_TYPE || element.type === OBJECT_ELEMENT_TYPE) &&
        typeof element.roomcraft_item_id === 'string') &&
      !(element.type === MENU_ELEMENT_TYPE && element.roomcraft_menu === true))
    : [];
  card.image = image;
  card.roomcraft_scene = ROOMCRAFT_SCENE;
  card.elements = [...hotspots.filter(hotspot => !linkedEntities.has(hotspot.entity)).map(hotspot => {
    const element = sceneHotspot(hotspot);
    delete element.id;
    return element;
  }), ...objects, ...cameraThumbnailElements(items), entityMenuElement(items, card.elements || []),
    ...retained.map(element => applyEditableUi(migrateHeaderChrome(element, previousScene), items))];
  return { next, card };
}

function validateProject(project) {
  const problem = dashboardProjectProblem(project, {validCameraThumbnail, validObjectControl});
  if (problem) throw new BridgeError(400, problem);
  return normalizeDashboardTerrain(project);
}

function decodePng(dataUrl) {
  const prefix = 'data:image/png;base64,';
  if (typeof dataUrl !== 'string' || !dataUrl.startsWith(prefix)) {
    throw new Error('A rendered PNG is required.');
  }
  const encoded = dataUrl.slice(prefix.length);
  if (encoded.length > Math.ceil(MAX_PNG_BYTES / 3) * 4 + 4 ||
      !/^[A-Za-z0-9+/]*={0,2}$/.test(encoded)) {
    throw new Error('The PNG is too large or malformed.');
  }
  let binary;
  try { binary = atob(encoded); }
  catch { throw new Error('The PNG is malformed.'); }
  if (binary.length < 24 || binary.length > MAX_PNG_BYTES) {
    throw new Error('The PNG is malformed or too large.');
  }
  const bytes = Uint8Array.from(binary, character => character.charCodeAt(0));
  const signature = [137, 80, 78, 71, 13, 10, 26, 10];
  if (signature.some((part, index) => bytes[index] !== part)) {
    throw new Error('The PNG signature is invalid.');
  }
  const size = offset => ((bytes[offset] << 24) | (bytes[offset + 1] << 16) |
    (bytes[offset + 2] << 8) | bytes[offset + 3]) >>> 0;
  if (size(16) !== SCENE_WIDTH || size(20) !== SCENE_HEIGHT) {
    throw new Error('The plan PNG must be 1536 × 864 pixels.');
  }
  return bytes;
}

class RoomcraftEditorCard extends HTMLElement {
  static startupViewKey(dashboard) {
    // Read-only legacy migration key. New preferences belong to this frontend.
    return legacyCameraPreferencesKey(dashboard);
  }

  static async readStartupView(hass, dashboard) {
    return createCameraPreferences({host:window, dashboard, readLegacy:async () => {
      if (dashboard === 'roomcraft-home') return null;
      const {value} = await hass.callWS({
        type:'frontend/get_user_data', key:this.startupViewKey(dashboard),
      });
      return value;
    }}).read();
  }

  static async writeStartupView(_hass, dashboard, view) {
    return createCameraPreferences({host:window, dashboard}).write(view);
  }

  static validStartupView(view) {
    return readStoredCameraView(view) !== null;
  }

  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this._revisionSerial = 0;
    this._revisions = new Map();
    this._lookGeneration = 0;
    this._writeBusy = false;
    this._frameAttempts = 0;
    this._frameTimer = null;
    this._onMessage = this._onMessage.bind(this);
  }

  setConfig(config) {
    const previous = this.dashboardPath;
    this._config = config || {};
    if (previous !== this.dashboardPath) this._clearLook();
    if (this._iframe) return;
    const style = document.createElement('style');
    style.textContent = ':host{display:block;min-width:0}ha-card{display:block;overflow:hidden;background:#f4f6f1;border-radius:14px}.launch{display:flex;justify-content:flex-end;gap:8px;padding:6px 12px;background:#f4f6f1}button,.launch a{font:inherit;color:#365a46;background:white;border:1px solid #cbd9cc;border-radius:8px;padding:8px 12px;cursor:pointer}.launch :is(button,a){font-size:12px;padding:6px 10px}.launch a{margin-right:auto;text-decoration:none}iframe{display:block;width:100%;height:calc(100dvh - 174px);min-height:650px;border:0}iframe[hidden],.fallback[hidden]{display:none}.fallback{min-height:320px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:12px;text-align:center;padding:24px;color:#253a2b}.fallback h2{font-size:20px;margin:0}.fallback p{max-width:460px;line-height:1.5;margin:0}@media(max-width:700px){iframe{height:calc(100dvh - 150px);min-height:530px}}';
    const card = document.createElement('ha-card');
    const launch = document.createElement('div');
    launch.className = 'launch';
    if (this.dashboardPath === HOME_DASHBOARD) {
      const home = document.createElement('a');
      home.href = '/roomcraft-home/home';
      home.textContent = 'Roomcraft Home';
      launch.append(home);
    }
    const openEditor = () => {
      const popup = window.open(this._editorUrl(), '_blank');
      if (popup) this._popup = popup;
    };
    const openButton = document.createElement('button');
    openButton.type = 'button';
    openButton.textContent = 'Open editor in a new tab';
    openButton.addEventListener('click', openEditor);
    launch.append(openButton);
    const iframe = document.createElement('iframe');
    iframe.title = 'Roomcraft second-floor layout editor';
    iframe.setAttribute('referrerpolicy', 'same-origin');
    iframe.setAttribute('loading', 'eager');
    const fallback = document.createElement('section');
    fallback.className = 'fallback';
    fallback.hidden = true;
    const title = document.createElement('h2');
    title.textContent = 'Open Roomcraft in its own tab';
    const detail = document.createElement('p');
    detail.textContent = 'The embedded editor did not load in this browser tab. Open the full editor below and keep this Studio tab open for dashboard import and export.';
    const fallbackButton = document.createElement('button');
    fallbackButton.type = 'button';
    fallbackButton.textContent = 'Open editor in a new tab';
    fallbackButton.addEventListener('click', openEditor);
    fallback.append(title, detail, fallbackButton);
    iframe.addEventListener('load', () => {
      if (iframe.contentDocument?.URL !== 'about:blank') {
        iframe.hidden = false;
        fallback.hidden = true;
        clearTimeout(this._frameTimer);
      }
    });
    card.append(launch, iframe, fallback);
    this.shadowRoot.append(style, card);
    this._iframe = iframe;
    this._fallback = fallback;
    // Lovelace can create/configure a custom card while it is detached. Chrome
    // may leave an iframe added at that stage on about:blank after attachment.
    // Navigate only once the card and its shadow tree are in the live document.
    if (this.isConnected) this._navigateIframe();
  }

  get dashboardPath() {
    return this._config?.dashboard === HOME_DASHBOARD ? HOME_DASHBOARD : DASHBOARD;
  }

  set hass(value) {
    if (!value || this._hass?.user?.id !== value.user?.id ||
        this._hass?.user?.is_admin !== value.user?.is_admin || this._hass?.connection !== value.connection) this._clearLook();
    this._hass = value;
  }
  getCardSize() { return 12; }

  _clearLook() {
    this._lookConfig = undefined;
    this._lookGeneration++;
    this._revisions.clear();
  }

  _requireCurrentStudio(generation, publishing = false) {
    if (!this._hass?.connected || generation !== this._lookGeneration) {
      throw new BridgeError(409, 'The Studio connection changed. Import the current dashboard before publishing.');
    }
    if (publishing && !this._hass.user?.is_admin) {
      throw new BridgeError(403, 'An administrator Home Assistant login is required to publish a layout.');
    }
  }

  _editorUrl() {
    const params = new URLSearchParams({v: this._config.asset_version || 'current'});
    if (new URLSearchParams(location.search).get('panel') === 'models') params.set('panel','models');
    return EDITOR_URL + '?' + params;
  }

  _navigateIframe() {
    if (!this._iframe) return;
    const url = this._editorUrl();
    if (this._activeEditorUrl !== url) {
      this._activeEditorUrl = url;
      this._frameAttempts = 0;
      this._iframe.src = url;
    }
    this._watchIframe();
  }

  _watchIframe() {
    clearTimeout(this._frameTimer);
    if (!this.isConnected || !this._iframe) return;
    this._frameTimer = setTimeout(() => {
      if (!this.isConnected || !this._iframe) return;
      let current;
      try { current = this._iframe.contentDocument?.URL; }
      catch { return; }
      if (current === 'about:blank') {
        if (this._frameAttempts >= 3) {
          this._iframe.hidden = true;
          this._fallback.hidden = false;
          return;
        }
        this._frameAttempts += 1;
        this._iframe.src = `${this._editorUrl()}&retry=${this._frameAttempts}`;
        this._watchIframe();
      }
    }, 1500);
  }

  connectedCallback() {
    window.addEventListener('message', this._onMessage);
    this._navigateIframe();
  }
  disconnectedCallback() {
    window.removeEventListener('message', this._onMessage);
    clearTimeout(this._frameTimer);
    this._clearLook();
  }

  async _onMessage(event) {
    if (event.origin !== location.origin ||
        (event.source !== this._iframe?.contentWindow &&
         (event.source !== this._popup || this._popup?.closed))) return;
    const message = event.data;
    if (!message || message.channel !== CHANNEL) return;
    if (message.kind === 'navigate') {
      if (event.source === this._popup) {
        window.focus();
        this._popup.close();
      }
      const consolidated = this.dashboardPath === HOME_DASHBOARD;
      const path = consolidated || this._hass?.panels?.[HOME_DASHBOARD]
        ? '/roomcraft-home/home' : '/second-floor/plan';
      const from = location.pathname + location.search + location.hash;
      window.history.pushState(consolidated ? {from} : null, '', path);
      window.dispatchEvent(new CustomEvent('location-changed', {
        bubbles: true, composed: true, detail: { replace: false },
      }));
      return;
    }
    if (message.kind !== 'request' || !Number.isSafeInteger(message.id) ||
        message.id < 1 || !['GET', 'POST', 'CAMERA_GET', 'CAMERA_SET', 'TRACK_GET', 'LOOK_GET', 'VACUUM_MAP_GET'].includes(message.method)) return;
    let response;
    try {
      if (!this._hass?.connected) throw new Error('Home Assistant is disconnected.');
      let data;
      switch (message.method) {
        case 'GET': data = await this._readDashboard(); break;
        case 'POST': data = await this._writeDashboard(message.payload); break;
        case 'LOOK_GET':
          if (message.payload !== undefined) throw new Error('The appearance request takes no input.');
          data = this._readLook(this._lookConfig);
          break;
        case 'CAMERA_GET': data = await RoomcraftEditorCard.readStartupView(this._hass, this.dashboardPath); break;
        case 'CAMERA_SET': data = await RoomcraftEditorCard.writeStartupView(this._hass, this.dashboardPath, message.payload); break;
        case 'VACUUM_MAP_GET':
          data = await loadVacuumMap(this._hass, message.payload?.entityId, () => this._hass);
          break;
        case 'TRACK_GET': {
          const ids = message.payload;
          if (!Array.isArray(ids) || ids.length > 24 || !ids.every(id =>
            typeof id === 'string' && /^(?:sensor|binary_sensor)\.[a-z0-9_]+$/.test(id))) throw new Error('Invalid tracking sources.');
          data = customElements.get('roomcraft-storybook-card')?.trackSnapshots?.(this._hass.states || {}, ids) || {};
          break;
        }
      }
      response = { channel: CHANNEL, kind: 'response', id: message.id, ok: true, data };
    } catch (error) {
      response = { channel: CHANNEL, kind: 'response', id: message.id, ok: false,
        error: error instanceof Error ? error.message : 'Home Assistant transfer failed.',
        status: Number.isInteger(error?.status) ? error.status : undefined };
    }
    event.source?.postMessage(response, location.origin);
  }

  async _getConfig(session = this._hass, dashboard = this.dashboardPath) {
    const config = await session.callWS({ type: 'lovelace/config', url_path: dashboard });
    if (!isObject(config)) throw new Error('Home Assistant returned an invalid dashboard.');
    findPlanCard(config);
    return config;
  }

  _recordRevision(config) {
    const revision = `local-${Date.now()}-${++this._revisionSerial}`;
    this._revisions.set(revision, stableStringify(config));
    while (this._revisions.size > 4) this._revisions.delete(this._revisions.keys().next().value);
    return revision;
  }

  _result(config, revision) {
    const card = findPlanCard(config);
    const imageUrl = typeof card.image === 'string'
      ? new URL(card.image, location.origin).href : null;
    const entityOptions = Object.entries(this._hass?.states || {}).map(([entity_id, state]) => {
      const entity = this._hass?.entities?.[entity_id];
      const areaId = entity?.area_id || this._hass?.devices?.[entity?.device_id]?.area_id;
      return {
        entity_id,
        name: typeof state.attributes?.friendly_name === 'string'
          ? state.attributes.friendly_name.slice(0, 120) : entity_id,
        domain: entity_id.split('.')[0],
        area: this._hass?.areas?.[areaId]?.name || '',
        lightControls: storybookLightControlLabels(entity_id, state.attributes),
      };
    });
    return {
      project: isObject(config.roomcraft_layout) ? config.roomcraft_layout : null,
      imageUrl,
      hotspots: editableHotspots(card.elements, card.roomcraft_scene),
      entityOptions,
      storybookPreview: this._readLook(config),
      source: this.dashboardPath === HOME_DASHBOARD
        ? `${location.origin}/${HOME_DASHBOARD}/home` : `${location.origin}/${DASHBOARD}/${PLAN_VIEW}`,
      revision,
    };
  }

  async _readDashboard() {
    const generation = this._lookGeneration;
    const config = await this._getConfig();
    this._requireCurrentStudio(generation);
    this._lookConfig = config;
    return this._result(config, this._recordRevision(config));
  }

  _readLook(config) {
    if (!config) return null;
    return customElements.get('roomcraft-storybook-card')?.preview?.(
      config, this._hass?.states, Date.now(), this._hass?.config?.time_zone) ?? null;
  }

  async _uploadPng(bytes, session = this._hass) {
    const form = new FormData();
    form.append('file', new Blob([bytes], { type: 'image/png' }), 'roomcraft-second-floor.png');
    const response = await session.fetchWithAuth(
      '/api/image/upload', { method: 'POST', body: form });
    if (!response.ok) throw new Error(`Home Assistant image upload failed (${response.status}).`);
    const result = await response.json();
    if (!result || typeof result.id !== 'string' || !/^[a-f0-9]{32}$/.test(result.id)) {
      throw new Error('Home Assistant returned an invalid image ID.');
    }
    return `/api/image/serve/${result.id}/original`;
  }

  async _writeDashboard(payload) {
    if (!this._hass.user?.is_admin) throw new BridgeError(403, 'An administrator Home Assistant login is required to publish a layout.');
    if (this._writeBusy) throw new Error('A dashboard transfer is already in progress.');
    if (!isObject(payload) || typeof payload.revision !== 'string' ||
        !this._revisions.has(payload.revision)) {
      throw new BridgeError(409, 'Import the current dashboard layout before publishing.');
    }
    if (JSON.stringify(payload).length > MAX_JSON_BYTES) throw new Error('The layout transfer is too large.');
    const project = validateProject(payload.project);
    const bytes = decodePng(payload.pngDataUrl);
    const generation = this._lookGeneration;
    const session = this._hass;
    const dashboard = this.dashboardPath;
    this._writeBusy = true;
    try {
      const expected = this._revisions.get(payload.revision);
      const original = await this._getConfig(session, dashboard);
      this._requireCurrentStudio(generation, true);
      if (stableStringify(original) !== expected) {
        throw new BridgeError(409, 'The dashboard changed. Import it again before exporting.');
      }
      const image = await this._uploadPng(bytes, session);
      this._requireCurrentStudio(generation, true);
      const latest = await this._getConfig(session, dashboard);
      this._requireCurrentStudio(generation, true);
      if (stableStringify(latest) !== expected) {
        throw new BridgeError(409, 'The dashboard changed during image upload. Import it again before exporting.');
      }
      const { next } = updatePlanCard(latest, image, project.hotspots, project.items);
      next.roomcraft_layout = project;
      const publication = keepPreviousDashboardDesign(latest, next, new Date().toISOString());
      await session.callWS({ type: 'lovelace/config/save', url_path: dashboard, config: publication });
      const verified = await this._getConfig(session, dashboard);
      this._requireCurrentStudio(generation, true);
      if (stableStringify(verified) !== stableStringify(publication)) {
        throw new Error('Dashboard save could not be verified. Reload before trying again.');
      }
      this._lookConfig = verified;
      this._lookGeneration++;
      this._revisions.clear();
      return this._result(verified, this._recordRevision(verified));
    } finally {
      this._writeBusy = false;
    }
  }
}

function controlVisualKind(config) {
  if (VISUAL_KINDS.includes(config.roomcraft_visual_kind)) return config.roomcraft_visual_kind;
  return objectVisualKind({ type: config.control_zone ? 'controlZone' : '',
    entityId: config.entity, name: config.title, controlLabel: config.title });
}

function controlDisplayState(value, domain) {
  if (!value || value === 'unavailable' || value === 'unknown') return 'unavailable';
  if (controlActions.activationService(domain)) return 'ready';
  // A motor or light never lights up because another domain reports a mode,
  // sensor value, or the last time an action-only scene ran.
  if (['light', 'switch', 'fan', 'input_boolean', 'binary_sensor'].includes(domain)) {
    if (value === 'on') return 'on';
    if (value === 'off') return 'off';
    return 'unavailable';
  }
  if (domain === 'cover') {
    if (['open', 'opening'].includes(value)) return 'on';
    if (['closed', 'closing'].includes(value)) return 'off';
    return 'unavailable';
  }
  if (domain === 'lock') {
    if (['unlocked', 'unlocking'].includes(value)) return 'on';
    if (['locked', 'locking'].includes(value)) return 'off';
    return 'unavailable';
  }
  if (domain === 'climate') {
    if (['heat', 'cool', 'heat_cool', 'auto', 'dry', 'fan_only'].includes(value)) return 'on';
    if (value === 'off') return 'off';
    return 'unavailable';
  }
  if (domain === 'media_player') {
    if (value === 'playing') return 'on';
    if (['off', 'idle', 'paused', 'standby'].includes(value)) return 'off';
    return 'unavailable';
  }
  if (domain === 'vacuum') {
    if (['cleaning', 'returning'].includes(value)) return 'on';
    if (['off', 'idle', 'paused', 'docked'].includes(value)) return 'off';
    return 'unavailable';
  }
  if (value === 'on') return 'on';
  if (value === 'off') return 'off';
  return 'unavailable';
}

/** The linked object's own artwork and state treatment form its hit target. */
class RoomcraftObjectControl extends HTMLElement {
  static get detailVisibility() { return roomcraftDetailsVisible; }
  static set detailVisibility(visible) { setDetailVisibility(visible); }
  get detailSize() { return measureDetail(this._detail); }

  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this._vacuumSurvey = null;
    this._holdTimer = null;
    this._feedbackTimer = null;
    this._held = false;
    this._moved = false;
    this._detailsVisible = roomcraftDetailsVisible;
    this._onDetailVisibility = event => {
      this._detailsVisible = Boolean(event.detail?.visible);
      this._refreshDetailVisibility();
    };
    this._onDetailResize = () => this._refreshDetailPosition();
  }

  setConfig(config) {
    if (!isObject(config) || typeof config.entity !== 'string' ||
        !/^[a-z_]+\.[a-z0-9_]+$/.test(config.entity) ||
        !CONTROL_ACTIONS.includes(config.roomcraft_tap_action || 'auto') ||
        !CONTROL_ACTIONS.includes(config.roomcraft_hold_action || 'auto') ||
        (config.roomcraft_tap_entity !== undefined &&
          (typeof config.roomcraft_tap_entity !== 'string' ||
            !/^[a-z_]+\.[a-z0-9_]+$/.test(config.roomcraft_tap_entity))) ||
        (config.roomcraft_hold_entity !== undefined &&
          (typeof config.roomcraft_hold_entity !== 'string' ||
            !/^[a-z_]+\.[a-z0-9_]+$/.test(config.roomcraft_hold_entity))) ||
        (config.roomcraft_presence_entity !== undefined &&
          (typeof config.roomcraft_presence_entity !== 'string' ||
            !/^binary_sensor\.[a-z0-9_]+$/.test(config.roomcraft_presence_entity))) ||
        (config.roomcraft_visual_kind !== undefined && config.roomcraft_visual_kind !== 'auto' &&
          !VISUAL_KINDS.includes(config.roomcraft_visual_kind)) ||
        (config.roomcraft_light_form !== undefined && !LIGHT_FORMS.includes(config.roomcraft_light_form)) ||
        (config.roomcraft_device_form !== undefined && !['humidifier', 'air_purifier', 'presence_switch'].includes(config.roomcraft_device_form)) ||
        (config.roomcraft_window_axis !== undefined &&
          !['horizontal', 'vertical'].includes(config.roomcraft_window_axis)) ||
        (config.roomcraft_vacuum_map_entity !== undefined &&
          (typeof config.roomcraft_vacuum_map_entity !== 'string' ||
            !/^camera\.[a-z0-9_]+$/.test(config.roomcraft_vacuum_map_entity))) ||
        (config.roomcraft_vacuum_map_id !== undefined &&
          (!Number.isSafeInteger(config.roomcraft_vacuum_map_id) || config.roomcraft_vacuum_map_id < 1)) ||
        (config.roomcraft_vacuum_position_transform !== undefined &&
          (!Array.isArray(config.roomcraft_vacuum_position_transform) ||
            config.roomcraft_vacuum_position_transform.length !== 6 ||
            !config.roomcraft_vacuum_position_transform.every(value => Number.isFinite(value) && Math.abs(value) <= 10000)))) {
      throw new Error('The Roomcraft object has an invalid device binding.');
    }
    this._config = config;
    if (config.entity?.startsWith('vacuum.') && this._vacuumSurvey?.entity !== config.entity)
      this._vacuumSurvey = readVacuumSurvey(window.localStorage, config.entity);
    if (!this._button) this._build();
    this._refresh();
  }

  set hass(value) { this._hass = value; this._refresh(); }
  connectedCallback() {
    window.addEventListener?.(DETAIL_VISIBILITY_EVENT, this._onDetailVisibility);
    window.addEventListener?.('resize', this._onDetailResize);
    this._refreshDetailVisibility();
  }
  disconnectedCallback() {
    window.removeEventListener?.(DETAIL_VISIBILITY_EVENT, this._onDetailVisibility);
    window.removeEventListener?.('resize', this._onDetailResize);
    clearTimeout(this._holdTimer);
    clearTimeout(this._feedbackTimer);
    this._button?.removeAttribute('data-feedback');
  }

  _build() {
    const style = document.createElement('style');
    style.textContent = `
      :host{display:block;box-sizing:border-box;min-width:32px;min-height:32px;transition:left 1.3s linear,top 1.3s linear}
      :host([data-passive]),.target:disabled{pointer-events:none!important}
      .target{position:absolute;inset:0;width:100%;height:100%;padding:0;border:0;border-radius:12px;background:transparent;color:transparent;box-shadow:none;appearance:none;-webkit-appearance:none;cursor:pointer;touch-action:manipulation;user-select:none;-webkit-touch-callout:none;-webkit-tap-highlight-color:transparent}
      .target:hover,.target:focus-visible{outline:2px solid #7ee8d2;outline-offset:1px}
      .target:active{filter:brightness(1.25)}
      .target[data-toggleable="true"]::before{content:"";position:absolute;right:2px;top:2px;z-index:5;width:4px;height:4px;border-radius:50%;background:#e04444;box-shadow:0 0 0 1px #190b0bcc;pointer-events:none}
      .target[data-toggleable="true"][data-state="on"]::before{background:#2fe176;box-shadow:0 0 0 1px #061a0dcc}
      .radar-indicator{display:none;position:absolute;right:1px;top:11px;z-index:5;width:6px;height:6px;
        box-sizing:border-box;border-radius:50%;background:#b5adbd;box-shadow:0 0 0 1px #2d2637;pointer-events:none}
      :host([data-renderer="storybook"]) .target[data-radar] .radar-indicator{display:block}
      .target[data-radar="tracking"] .radar-indicator{background:#72daff;box-shadow:0 0 0 1px #18425d,0 0 7px #69d9ff;
        animation:roomcraft-radar-pulse 1.8s ease-in-out infinite}
      .target[data-radar="occupied"] .radar-indicator{background:#ffca70;box-shadow:0 0 0 1px #63401e,0 0 5px #ffc96d}
      .target[data-radar="unavailable"] .radar-indicator{border:1px solid #c6bdcf;background:#39313e}
      @keyframes roomcraft-radar-pulse{50%{box-shadow:0 0 0 1px #18425d,0 0 9px 2px #69d9ff9c}}
      @media(prefers-reduced-motion:reduce){.target[data-radar="tracking"] .radar-indicator{animation:none}}
      .target[data-feedback]::after{content:"";position:absolute;inset:1px;z-index:2;border:3px solid #d9fff4;border-radius:12px;background:#b8fff035;box-shadow:0 0 0 3px #15313cbb,0 0 14px 5px #6eead5c9;pointer-events:none}
      .target[data-feedback="hold"]::after{border-color:#fff2bc;background:#ffe8a42d;box-shadow:0 0 0 3px #372a1fbb,0 0 14px 5px #ffd47bc9}
      .target[data-state="unavailable"]{cursor:help}
      .target[data-state="unavailable"]:focus-visible{outline-color:#f8c36b}
      .art,.rotor,.blade,.hub{position:absolute;pointer-events:none;box-sizing:border-box}
      :host([data-renderer="storybook"]){transition:none}
      :host([data-renderer="storybook"]) .art{display:none!important}
      :host([data-renderer="storybook"][data-offset]) .target{
        border:1px solid #73597280;background:radial-gradient(circle,#f9e9cf9c 0 3px,transparent 4px);
      }
      .target[data-offline]::before,.target[data-toggleable="true"][data-offline]::before{
        content:"×";position:absolute;right:0;top:0;z-index:5;width:10px;height:10px;
        font:800 11px/9px system-ui,sans-serif;text-align:center;color:#ff575e;
        border-radius:50%;background:#271518;box-shadow:0 0 0 1px #ffc5c65c;pointer-events:none
      }
      .art{inset:5%;border-radius:50%;opacity:1;transition:background .18s,box-shadow .18s,filter .18s}
      .target[data-visual="none"] .art,.target[data-state="ready"] .art,
      .target[data-zone="true"][data-visual="device"] .art{display:none}
      .target[data-visual="light"][data-state="off"] .art{
        background:radial-gradient(circle at 38% 32%,#f8f1df 0 9%,#d8c8a7 10% 36%,#8b765a 37% 49%,#4c4338 50% 58%,transparent 60%);
        backdrop-filter:none;box-shadow:0 2px 4px #1520278c}
      .target[data-visual="light"][data-state="on"] .art{
        background:radial-gradient(circle at 40% 35%,#fff 0 10%,#fff4c8 11% 34%,#d8b56f 35% 48%,#7c6547 49% 57%,#ffd56b40 58% 72%,transparent 74%);
        box-shadow:0 0 11px 5px #ffd865a6,0 0 23px 11px #ffd86562}
      /* Crafted miniature fixtures. The button itself stays fully transparent;
         only the constructed shade/base/glass layers change with entity state. */
      .target[data-visual="light"][data-form="table_lamp"] .art,
      .target[data-visual="light"][data-form="bud_lamp"] .art{
        inset:6% 13% 3%;height:auto;border-radius:0;background:none!important;box-shadow:none!important;overflow:visible}
      .target[data-visual="light"][data-form="table_lamp"] .art::before,
      .target[data-visual="light"][data-form="bud_lamp"] .art::before{
        content:"";position:absolute;left:14%;top:1%;width:72%;height:43%;border:1px solid #665e61;
        border-radius:10% 10% 24% 24%/8% 8% 18% 18%;clip-path:polygon(15% 0,85% 0,100% 100%,0 100%);
        background:repeating-linear-gradient(96deg,transparent 0 8%,#705e4b24 9% 11%,transparent 12% 18%),
          linear-gradient(112deg,#fff8e8 0 12%,#e9d8bc 34%,#c8ad88 70%,#7b674e 100%);
        box-shadow:inset 0 2px #fffdf0b8,inset 0 -3px #5f4d3b55;
        filter:drop-shadow(0 3px 1px #24303959);transition:filter .18s,box-shadow .18s}
      .target[data-visual="light"][data-form="table_lamp"] .art::after,
      .target[data-visual="light"][data-form="bud_lamp"] .art::after{
        content:"";position:absolute;left:18%;right:18%;top:37%;bottom:0;
        background:radial-gradient(ellipse at 50% 90%,#e1d0ae 0 18%,#92734c 19% 23%,#584737 24% 27%,transparent 29%),
          radial-gradient(circle at 50% 18%,#f4e4b3 0 6%,#8a7047 7% 11%,transparent 12%),
          linear-gradient(90deg,transparent 45%,#71583c 46%,#e0bf75 49%,#fff0ad 50%,#8b6b40 54%,transparent 55%);
        filter:drop-shadow(0 2px 1px #24303959)}
      .target[data-visual="light"][data-form="table_lamp"][data-state="off"] .art::before,
      .target[data-visual="light"][data-form="bud_lamp"][data-state="off"] .art::before{filter:saturate(.5) brightness(.65) drop-shadow(0 2px 1px #24303966)}
      .target[data-visual="light"][data-form="table_lamp"][data-state="on"] .art::before,
      .target[data-visual="light"][data-form="bud_lamp"][data-state="on"] .art::before{filter:brightness(1.14) drop-shadow(0 0 4px #ffd66f) drop-shadow(0 0 8px #ffd66f99)}
      .target[data-visual="light"][data-form="cloud_floor_lamp"] .art{inset:1% 5%;border-radius:0;background:none!important;box-shadow:none!important;overflow:visible}
      .target[data-visual="light"][data-form="cloud_floor_lamp"] .art::before{content:"";position:absolute;left:14%;top:4%;width:72%;height:43%;border:1px solid #766b5e;border-radius:50% 50% 43% 43%;
        background:repeating-linear-gradient(90deg,#fff8e8 0 7%,#d8c9ad 8% 10%,#eee2ca 11% 18%);box-shadow:inset 0 3px #fffdf4c7,inset 0 -4px #796b596b;filter:drop-shadow(0 3px 1px #24303952)}
      .target[data-visual="light"][data-form="cloud_floor_lamp"] .art::after{content:"";position:absolute;left:19%;right:19%;top:42%;bottom:1%;background:radial-gradient(ellipse at 50% 93%,#d8c39b 0 22%,#8c6d45 23% 29%,#554536 30% 32%,transparent 34%),radial-gradient(circle at 50% 7%,#f0d99c 0 5%,#7e663f 6% 9%,transparent 10%),linear-gradient(90deg,transparent 46%,#72583a 47%,#e4c479 49%,#fff2af 50%,#8b6b40 54%,transparent 55%)}
      .target[data-visual="light"][data-form="cloud_floor_lamp"][data-state="off"] .art::before{filter:saturate(.4) brightness(.62)}
      .target[data-visual="light"][data-form="cloud_floor_lamp"][data-state="on"] .art::before{filter:brightness(1.12) drop-shadow(0 0 6px #ffe18a) drop-shadow(0 0 11px #ffe18a99)}
      .target[data-visual="light"][data-form="bloom_ceiling"] .art{inset:8%;border:2px solid #675843;border-radius:50%;background:radial-gradient(circle at 38% 34%,#fffef7 0 8%,#ffedb2 9% 23%,#ddd4c2 24% 55%,#9eaa9e 56% 72%,#765e3d 73% 82%,#3f3933 83%);box-shadow:inset 0 0 0 2px #fffef2a8}
      .target[data-visual="light"][data-form="bloom_ceiling"] .art::before{content:"";position:absolute;inset:12%;border-radius:50%;background:repeating-conic-gradient(from 22.5deg,transparent 0 43deg,#7565544f 44deg 45deg);box-shadow:inset 0 0 0 1px #7c6b565c}
      .target[data-visual="light"][data-form="bloom_ceiling"][data-state="off"] .art{filter:saturate(.45) brightness(.58);box-shadow:0 2px 3px #18232b80}
      .target[data-visual="light"][data-form="bloom_ceiling"][data-state="on"] .art{filter:brightness(1.13);box-shadow:0 0 7px 3px #ffd96fbd,0 0 15px 7px #ffd96f66}
      .target[data-visual="light"][data-form="star_pendant"] .art{inset:6%;border:1px solid #655b50;border-radius:0;clip-path:polygon(30% 3%,70% 3%,97% 30%,97% 70%,70% 97%,30% 97%,3% 70%,3% 30%);background:radial-gradient(circle at 42% 37%,#fffef5 0 8%,#ffe9a6 9% 25%,transparent 26%),conic-gradient(from 22.5deg,#fff9e3,#b7c5bf,#e5c98d,#d8cde0,#fff9e3);box-shadow:inset 0 0 0 3px #fffef27a}
      .target[data-visual="light"][data-form="star_pendant"] .art::before{content:"";position:absolute;inset:0;background:repeating-conic-gradient(from 22.5deg,transparent 0 43deg,#6c5c4f52 44deg 45deg);clip-path:inherit}
      .target[data-visual="light"][data-form="star_pendant"][data-state="off"] .art{filter:saturate(.42) brightness(.58);box-shadow:0 2px 3px #18232b80}
      .target[data-visual="light"][data-form="star_pendant"][data-state="on"] .art{filter:brightness(1.14);box-shadow:0 0 7px 3px #ffd96fbd,0 0 16px 8px #ffd96f66}
      .target[data-visual="light"][data-form="acorn_sconce"] .art{inset:5% 12%;border:1px solid #665847;border-radius:45% 45% 52% 52%/30% 30% 70% 70%;background:repeating-linear-gradient(90deg,#fff9e8 0 10%,#d5c4a3 11% 15%,#f2e5cc 16% 25%);box-shadow:inset 0 3px #fffef4b5,inset 0 -4px #6d5b4766}
      .target[data-visual="light"][data-form="acorn_sconce"] .art::before{content:"";position:absolute;left:5%;right:5%;top:-9%;height:31%;border:1px solid #5f4c35;border-radius:38% 38% 26% 26%;background:linear-gradient(120deg,#f5d995,#b98a45 47%,#74542f)}
      .target[data-visual="light"][data-form="acorn_sconce"] .art::after{content:"";position:absolute;left:44%;top:-23%;width:12%;height:22%;border-radius:35%;background:linear-gradient(90deg,#705433,#e0b96c,#6a4d30)}
      .target[data-visual="light"][data-form="acorn_sconce"][data-state="off"] .art{filter:saturate(.45) brightness(.58);box-shadow:0 2px 3px #18232b80}
      .target[data-visual="light"][data-form="acorn_sconce"][data-state="on"] .art{filter:brightness(1.15);box-shadow:0 0 7px 3px #ffd96fbd,0 0 15px 7px #ffd96f66}
      .target[data-visual="fan"] .art{inset:0;border-radius:0;background:radial-gradient(ellipse at center,#172630e8 0 26%,#172630a6 49%,transparent 76%);backdrop-filter:none;box-shadow:none}
      .target[data-visual="fan"][data-state="on"] .art{background:radial-gradient(ellipse at center,#22303ad9 0 27%,#263c468c 48%,transparent 76%);backdrop-filter:none;box-shadow:none}
      .rotor{inset:7%;display:none;transform-origin:50% 50%}
      .target[data-visual="fan"] .rotor{display:block}
      .target[data-visual="fan"][data-state="on"] .rotor{animation:roomcraft-spin 2.8s steps(8,end) infinite;filter:drop-shadow(0 0 4px #9bc9d69c)}
      .blade{width:14%;height:38%;top:11%;left:43%;transform-origin:50% 103%;
        background:linear-gradient(90deg,#8999a0,#d7e3e0 40%,#f6faf0 65%,#91a4a8);border:1px solid #5b7079;border-radius:48%}
      .blade:nth-child(1){transform:rotate(0deg)}
      .blade:nth-child(2){transform:rotate(72deg)}
      .blade:nth-child(3){transform:rotate(144deg)}
      .blade:nth-child(4){transform:rotate(216deg)}
      .blade:nth-child(5){transform:rotate(288deg)}
      .target[data-visual="fan"][data-state="off"] .blade{background:linear-gradient(90deg,#34464c,#6b7a7f 55%,#394b52);border-color:#26353b}
      .hub{width:28%;height:28%;top:36%;left:36%;border-radius:50%;background:radial-gradient(circle at 38% 35%,#c7d4d4,#7d9396 70%,#4c6469);border:2px solid #4e666b;box-shadow:0 1px 4px #17232a88}
      .target[data-visual="fan"][data-state="off"] .hub{background:radial-gradient(circle at 38% 35%,#8f9b9d,#34474d 75%)}
      .target[data-visual="window"] .art{border-radius:5px;backdrop-filter:none}
      .target[data-visual="window"][data-axis="horizontal"] .art{inset:auto 7%;top:50%;height:clamp(8px,22%,18px);transform:translateY(-50%)}
      .target[data-visual="window"][data-axis="vertical"] .art{inset:7% auto;left:50%;width:clamp(8px,22%,18px);transform:translateX(-50%)}
      .target[data-visual="door"] .art{inset:6%;border-radius:7px}
      .target[data-visual="door"][data-door-form="garage"] .art{
        inset:2%;overflow:visible;border:0;border-radius:8px;
        background:linear-gradient(90deg,transparent 0 12%,#d4d0c2 12% 88%,transparent 88%) bottom/100% 31% no-repeat,
          linear-gradient(180deg,#eadfcb,#cbbda7) 14% 28%/72% 50% no-repeat;
        box-shadow:0 4px 7px #07131a80;transition:filter .25s,box-shadow .25s}
      .target[data-visual="door"][data-door-form="garage"] .art::before{content:"";position:absolute;left:5%;top:5%;width:90%;height:47%;clip-path:polygon(50% 0,100% 48%,88% 100%,12% 100%,0 48%);background:linear-gradient(145deg,#d39a75,#9b6a56 52%,#69483f);border-radius:8px;filter:drop-shadow(0 2px 1px #26343d99);box-shadow:inset 0 1px #f0c19b80}
      .target[data-visual="door"][data-door-form="garage"] .art::after{content:"";position:absolute;left:22%;top:48%;width:56%;height:28%;transform-origin:50% 0;border:1px solid #52666b;border-radius:3px;background:repeating-linear-gradient(0deg,#d8dfd9 0 20%,#879b98 21% 23%,#c5d1cc 24% 25%);box-shadow:inset 0 0 0 2px #eef2eb,0 2px 3px #13232888;transition:transform .45s ease,filter .25s,box-shadow .25s}
      .target[data-visual="window"][data-state="off"] .art{
        background:repeating-linear-gradient(to bottom,#263b47 0 3px,#101e29 3px 7px);box-shadow:inset 0 0 0 2px #6c818c,0 2px 7px #07131a99}
      .target[data-visual="window"][data-axis="vertical"][data-state="off"] .art{background:repeating-linear-gradient(to right,#263b47 0 3px,#101e29 3px 7px)}
      .target[data-visual="window"][data-state="on"] .art{
        background:linear-gradient(to bottom,#c5dce0b8,#6c99a8a6 48%,#a9cbd1b8);
        box-shadow:inset 0 0 0 1.5px #d4e5e1,inset 0 2px 3px #e7f0e48a,0 1px 3px #0b1d27a8}
      .target[data-visual="window"][data-axis="vertical"][data-state="on"] .art{background:linear-gradient(to right,#c5dce0b8,#6c99a8a6 48%,#a9cbd1b8)}
      .target[data-visual="door"][data-door-form="garage"][data-entity-state="closed"] .art::after{transform:scaleY(1);filter:saturate(.78) brightness(.9)}
      .target[data-visual="door"][data-door-form="garage"][data-entity-state="open"] .art::after{transform:scaleY(.22);filter:brightness(1.12);box-shadow:inset 0 0 0 2px #e5eee8,0 5px 0 #21363c}
      .target[data-visual="door"][data-door-form="garage"][data-entity-state="opening"] .art::after{transform:scaleY(.48);filter:brightness(1.08)}
      .target[data-visual="door"][data-door-form="garage"][data-entity-state="closing"] .art::after{transform:scaleY(.76);filter:saturate(.82)}
      .target[data-visual="door"][data-door-form="entry"][data-state="off"] .art{background:linear-gradient(145deg,#101b27dd,#24313bd9);box-shadow:inset 0 0 0 3px #6c818c,0 2px 8px #07131a99}
      .target[data-visual="door"][data-door-form="entry"][data-state="on"] .art{background:linear-gradient(145deg,#d8ffc2bb,#54c87fab 45%,#e3ffccaa);box-shadow:inset 0 0 0 3px #edffe8,0 0 13px 5px #8bef9ca6}
      .target[data-visual="climate"] .art{inset:5%;border-radius:12px}
      .target[data-visual="climate"][data-state="off"] .art{
        background:#182a36c9;backdrop-filter:brightness(.28) saturate(.35);box-shadow:inset 0 0 0 3px #718896}
      .target[data-visual="climate"][data-state="on"] .art{
        background:linear-gradient(145deg,#b6f5f1c7,#4bc9d2ae);box-shadow:inset 0 0 0 3px #e9fffa,0 0 18px 7px #60e4dea6}
      .target[data-visual="vacuum"] .art{inset:15%;border-radius:50%;background:
        radial-gradient(circle at 42% 35%,#fafff7 0 8%,#a9bbb3 9% 13%,transparent 14%),
        radial-gradient(circle at 50% 49%,#d9eee4 0 4%,transparent 5%),
        radial-gradient(circle,#526766 0 17%,#20373a 18% 57%,#8ca7a0 58% 63%,#203235 64% 72%,transparent 73%);
        box-shadow:0 3px 7px #07161ba8,inset 0 0 0 2px #c7d9d1;transition:filter .2s,box-shadow .2s,transform .2s}
      .target[data-visual="vacuum"] .art::before{content:"";position:absolute;left:31%;top:55%;width:38%;height:18%;border-bottom:2px solid #b7e7d8;border-radius:0 0 50% 50%;background:
        radial-gradient(circle at 12% 12%,#b7e7d8 0 2px,transparent 2.5px),
        radial-gradient(circle at 88% 12%,#b7e7d8 0 2px,transparent 2.5px)}
      .target[data-visual="vacuum"][data-state="on"] .art{filter:brightness(1.18);box-shadow:0 0 0 3px #d7fff2,0 0 18px 7px #49e0b08f,inset 0 0 0 2px #dffcf1;animation:roomcraft-vacuum-pulse 1.6s steps(2,end) infinite}
      .target[data-visual="vacuum"][data-state="off"] .art{filter:brightness(.72) saturate(.62)}
      .target[data-visual="vacuum"][data-tracking="live"] .art::after{content:"";position:absolute;inset:29%;border-radius:50%;border:2px dashed #b8fff0;animation:roomcraft-vacuum-brush .8s steps(4,end) infinite}
      .target[data-visual="vacuum"][data-tracking="stale"] .art{filter:grayscale(.55) brightness(.72);box-shadow:0 0 0 2px #d7b66b99,inset 0 0 0 2px #a7956f}
      .target[data-visual="device"] .art{inset:3%;border-radius:12px}
      .target[data-visual="device"][data-state="off"] .art{background:#14212ca8;backdrop-filter:brightness(.3);box-shadow:inset 0 0 0 3px #84939a}
      .target[data-visual="device"][data-state="on"] .art{background:#a6efd278;box-shadow:inset 0 0 0 3px #d8fff0,0 0 13px 5px #5feab68a}
      .target[data-visual="device"][data-form="humidifier"] .art{
        inset:4% 15% 3%;border:1.5px solid #9fc8ca;border-radius:38% 38% 18% 18%/23% 23% 15% 15%;
        background:
          radial-gradient(circle at 50% 84%,#9ff4df 0 3%,#315e60 4% 6%,transparent 7%),
          radial-gradient(ellipse at 50% 6%,#f4fffb 0 8%,#819fa0 9% 12%,transparent 13%),
          linear-gradient(180deg,#e8f4f1 0 17%,#a8d1d2 18% 58%,#6ea3aa 59% 72%,#263e49 73% 100%);
        box-shadow:inset 0 0 0 2px #effff7aa,inset 0 -5px 5px #152d376b,0 3px 6px #07161b8f;
        backdrop-filter:none;transition:background .18s,box-shadow .18s,filter .18s}
      .target[data-visual="device"][data-form="humidifier"][data-state="off"] .art{filter:brightness(.7) saturate(.58)}
      .target[data-visual="device"][data-form="humidifier"][data-state="on"] .art{
        background:
          radial-gradient(circle at 50% 84%,#d9fff2 0 3%,#2d8a77 4% 6%,transparent 7%),
          radial-gradient(ellipse at 50% 6%,#fff 0 8%,#88c9c4 9% 12%,transparent 13%),
          linear-gradient(180deg,#f2fffa 0 17%,#bde8e3 18% 58%,#78c8be 59% 72%,#2c5b61 73% 100%);
        filter:none;box-shadow:inset 0 0 0 2px #f1fffaaa,inset 0 -5px 5px #1f5c5b66,0 0 11px 4px #77e9cd72,0 3px 6px #07161b8f}
      .target[data-visual="device"][data-form="humidifier"] .art::before,.target[data-visual="device"][data-form="humidifier"] .art::after{content:"";position:absolute;left:39%;top:-34%;width:22%;height:38%;border:2px solid #d8fff0;border-width:0 2px;border-radius:50%;opacity:0}
      .target[data-visual="device"][data-form="humidifier"][data-state="on"] .art::before{opacity:.8;animation:roomcraft-mist 2.4s ease-out infinite}
      .target[data-visual="device"][data-form="humidifier"][data-state="on"] .art::after{opacity:.6;animation:roomcraft-mist 2.4s 1.15s ease-out infinite}
      .target[data-visual="device"][data-form="air_purifier"] .art::before{content:"";position:absolute;left:20%;right:20%;top:26%;height:3px;border-radius:99px;background:#c9fff0;box-shadow:0 9px #9cebd7,0 18px #70d7c0;opacity:.22}
      .target[data-visual="device"][data-form="air_purifier"][data-state="on"] .art::before{opacity:.92;animation:roomcraft-airflow 1.8s ease-in-out infinite alternate}
      .target[data-visual="device"][data-form="presence_switch"] .art{
        inset:2% 13% 2%;overflow:visible;border:1px solid #526064;border-radius:6px;
        background:linear-gradient(145deg,#faf7ed,#d8d9d2 58%,#98a5a3);
        box-shadow:inset 0 1px #fff,0 2px 4px #07161b8f;filter:none}
      .target[data-visual="device"][data-form="presence_switch"] .art::before{
        content:"";position:absolute;left:22%;top:14%;width:56%;height:56%;box-sizing:border-box;
        border:1px solid #697778;border-radius:3px;background:linear-gradient(180deg,#fff,#dddcd4 54%,#a5afab);
        box-shadow:inset 0 1px #fff,0 1px 1px #34464b55}
      .target[data-visual="device"][data-form="presence_switch"] .art::after{
        content:"";position:absolute;left:18%;bottom:8%;width:64%;height:8%;border-radius:99px;
        background:radial-gradient(circle at 16% 50%,#708b82 0 11%,transparent 13%),radial-gradient(circle at 50% 50%,#708b82 0 11%,transparent 13%),radial-gradient(circle at 84% 50%,#708b82 0 11%,transparent 13%);
        opacity:.34;transform-origin:50% 50%}
      .target[data-visual="device"][data-form="presence_switch"][data-state="off"] .art{filter:brightness(.72) saturate(.62)}
      .target[data-visual="device"][data-form="presence_switch"][data-state="on"] .art{box-shadow:inset 0 1px #fff,0 0 8px 2px #ffe5988a,0 2px 4px #07161b8f}
      .target[data-visual="device"][data-form="presence_switch"][data-presence="on"] .art::after{
        background:radial-gradient(circle at 16% 50%,#b9ffe8 0 12%,transparent 14%),radial-gradient(circle at 50% 50%,#55e7b7 0 12%,transparent 14%),radial-gradient(circle at 84% 50%,#25b887 0 12%,transparent 14%);
        opacity:1;filter:drop-shadow(0 0 2px #64edc5);animation:roomcraft-presence-dots 1.35s steps(3,end) infinite}
      .target[data-state="unavailable"] .art{background:#28313bb8;box-shadow:inset 0 0 0 2px #87919b;filter:grayscale(1)}
      .target[data-visual="fan"][data-state="unavailable"] .art{background:radial-gradient(ellipse at center,#293842e6 0 27%,#29384299 49%,transparent 76%);box-shadow:none}
      .detail-badge{display:none;position:absolute;z-index:20;box-sizing:border-box;width:max-content;min-width:112px;max-width:190px;padding:6px 8px;border:1px solid #dff9ef;border-radius:8px;background:#10272ef2;color:#f4fff9;box-shadow:0 3px 12px #07171db8;pointer-events:none;text-align:left;font:600 10px/1.25 system-ui,sans-serif}
      :host([data-show-details="true"]) .detail-badge{display:block}
      :host([data-detail-side="right"]) .detail-badge{left:calc(100% + 7px);top:50%;transform:translateY(-50%)}
      :host([data-detail-side="left"]) .detail-badge{right:calc(100% + 7px);top:50%;transform:translateY(-50%)}
      :host([data-detail-side="top"]) .detail-badge{left:50%;bottom:calc(100% + 7px);transform:translateX(-50%)}
      :host([data-detail-side="bottom"]) .detail-badge{left:50%;top:calc(100% + 7px);transform:translateX(-50%)}
      .detail-name,.detail-entity{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
      .detail-name{font-size:11px}.detail-state{display:inline-block;margin-top:3px;padding:1px 5px;border-radius:999px;background:#57716d;color:#fff;text-transform:capitalize}
      .detail-state[data-state="on"]{background:#168b62}.detail-state[data-state="off"]{background:#485b65}.detail-state[data-state="ready"]{background:#7c6433}.detail-state[data-state="unavailable"]{background:#8a4b45}
      .detail-entity{margin-top:3px;color:#b9d6cf;font:500 8px/1.2 ui-monospace,SFMono-Regular,Consolas,monospace}
      .vacuum-panel{position:absolute;right:calc(100% + 10px);top:50%;z-index:10000;box-sizing:border-box;width:min(360px,80vw);max-height:min(500px,75vh);overflow:auto;padding:12px;border:1px solid #91bdb1;border-radius:16px;background:#10272ef5;color:#eff9f4;box-shadow:0 14px 45px #000a;transform:translateY(-50%);font:13px/1.35 system-ui,sans-serif;text-align:left}
      .vacuum-panel[hidden]{display:none}.vacuum-head{display:flex;align-items:center;gap:8px;margin-bottom:9px}.vacuum-head strong{flex:1;font-size:15px}.vacuum-state{padding:2px 7px;border-radius:999px;background:#31524d;color:#dff8ef;font-size:11px;text-transform:capitalize}.vacuum-close{width:32px;height:32px;border:1px solid #8eb8ad;border-radius:9px;background:#244045;color:#fff;cursor:pointer;font-size:18px}
      .vacuum-map{position:relative;min-height:142px;overflow:hidden;border-radius:11px;background:#07171b}.vacuum-map img{display:block;width:100%;height:auto;max-height:240px;object-fit:contain;background:#07171b}.vacuum-map img[hidden]{display:none}.vacuum-map-note{position:absolute;left:7px;bottom:7px;padding:3px 6px;border-radius:6px;background:#14282dd9;color:#dbeae5;font-size:10px}
      .vacuum-actions{display:grid;grid-template-columns:repeat(4,1fr);gap:7px;margin-top:9px}.vacuum-action{display:flex;min-height:58px;flex-direction:column;align-items:center;justify-content:center;gap:3px;border:1px solid #6f9f94;border-radius:10px;background:#21423f;color:#f2fff9;cursor:pointer;font:600 10px/1.1 system-ui}.vacuum-action:active{filter:brightness(1.25)}.vacuum-action[disabled]{opacity:.42;cursor:default}.vacuum-action ha-icon{width:22px;height:22px;color:#aeead8}
      .vacuum-rooms-title{margin:11px 1px 6px;color:#a9c9c0;font-size:10px;font-weight:700;letter-spacing:.08em;text-transform:uppercase}.vacuum-rooms{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px}.vacuum-room{min-height:38px;overflow:hidden;border:1px solid #618a82;border-radius:9px;background:#1c3738;color:#e8f5ef;padding:7px 8px;cursor:pointer;text-align:left;text-overflow:ellipsis;white-space:nowrap;font:600 11px system-ui}.vacuum-room:active{filter:brightness(1.25)}.vacuum-empty{color:#9ebcb5;font-size:11px}
      .vacuum-survey{margin-top:12px;padding:10px;border:1px solid #668d83;border-radius:11px;background:#173635}.vacuum-survey strong{display:block;margin-bottom:5px;color:#ddf8e8}.vacuum-survey p{margin:5px 0 8px;color:#bbd8ce;font-size:11px}.vacuum-survey-actions{display:grid;grid-template-columns:repeat(2,1fr);gap:6px}.vacuum-survey-actions button{min-height:34px;padding:5px;border:1px solid #7ca99b;border-radius:8px;background:#274d47;color:#effff7;cursor:pointer;font:600 11px system-ui}.vacuum-survey-actions button[disabled]{opacity:.45}.vacuum-survey img{width:100%;max-height:220px;object-fit:contain;border-radius:8px;background:#07171b}.vacuum-survey img[hidden]{display:none}
      @keyframes roomcraft-vacuum-pulse{50%{transform:scale(.96)}}
      @keyframes roomcraft-vacuum-brush{to{transform:rotate(360deg)}}
      @keyframes roomcraft-mist{0%{transform:translateY(7px) scale(.8);opacity:0}30%{opacity:.8}100%{transform:translateY(-15px) scale(1.35);opacity:0}}
      @keyframes roomcraft-airflow{to{transform:translateX(4px);filter:brightness(1.35)}}
      @keyframes roomcraft-presence-dots{0%,100%{transform:scale(.86);opacity:.48}50%{transform:scale(1.12);opacity:1}}
      @keyframes roomcraft-spin{to{transform:rotate(360deg)}}
      @keyframes roomcraft-door-opening{to{transform:scaleY(.28)}}
      @keyframes roomcraft-door-closing{to{transform:scaleY(1)}}
      @media(prefers-reduced-motion:reduce){:host{transition:none}.target[data-visual="fan"][data-state="on"] .rotor,.target[data-visual="vacuum"][data-state="on"] .art,.target[data-visual="vacuum"] .art::after,.target[data-visual="device"] .art::before,.target[data-visual="device"] .art::after,.target[data-visual="door"] .art{animation:none}}
      :host([data-renderer="storybook"]) .detail-badge{min-width:88px;max-width:164px}
      ${STORYBOOK_DETAIL_POSITION}
    `;
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'target';
    button.addEventListener('pointerdown', event => {
      if (event.button !== undefined && event.button !== 0) return;
      clearTimeout(this._holdTimer);
      this._held = false;
      this._moved = false;
      this._pointerStart = [event.clientX, event.clientY];
      if (this._actionFor('hold') === 'none') return;
      this._holdTimer = setTimeout(() => {
        if (this._moved) return;
        this._held = true;
        this._activate('hold');
      }, 550);
    });
    button.addEventListener('pointermove', event => {
      if (!this._pointerStart) return;
      if (Math.hypot(event.clientX - this._pointerStart[0], event.clientY - this._pointerStart[1]) > 8) {
        this._moved = true;
        clearTimeout(this._holdTimer);
      }
    });
    const stopHold = () => { clearTimeout(this._holdTimer); this._pointerStart = null; };
    button.addEventListener('pointerup', stopHold);
    button.addEventListener('pointercancel', stopHold);
    button.addEventListener('pointerleave', stopHold);
    button.addEventListener('click', () => {
      if (this._held || this._moved) { this._held = false; this._moved = false; return; }
      this._activate('tap');
    });
    button.addEventListener('contextmenu', event => {
      event.preventDefault();
      clearTimeout(this._holdTimer);
      if (this._held || this._moved || this._actionFor('hold') === 'none') return;
      this._held = true;
      this._activate('hold');
    });
    button.addEventListener('keydown', event => {
      if (!event.shiftKey || event.key !== 'Enter' || this._actionFor('hold') === 'none') return;
      event.preventDefault();
      if (!event.repeat) this._activate('hold');
    });
    const art = document.createElement('span');
    art.className = 'art';
    const rotor = document.createElement('span');
    rotor.className = 'rotor';
    for (let index = 0; index < 5; index++) {
      const blade = document.createElement('span');
      blade.className = 'blade';
      rotor.append(blade);
    }
    const hub = document.createElement('span');
    hub.className = 'hub';
    rotor.append(hub);
    art.append(rotor);
    button.append(art);
    const radarIndicator = document.createElement('span');
    radarIndicator.className = 'radar-indicator';
    radarIndicator.setAttribute('aria-hidden', 'true');
    button.append(radarIndicator);
    const detail = document.createElement('div');
    detail.className = 'detail-badge';
    detail.setAttribute('data-storybook-detail', '');
    detail.setAttribute('aria-hidden', 'true');
    const detailName = document.createElement('span');
    detailName.className = 'detail-name';
    const detailState = document.createElement('span');
    detailState.className = 'detail-state';
    const detailEntity = document.createElement('span');
    detailEntity.className = 'detail-entity';
    detail.append(detailName, detailState, detailEntity);
    const vacuumPanel = document.createElement('section');
    vacuumPanel.className = 'vacuum-panel';
    vacuumPanel.hidden = true;
    const vacuumHead = document.createElement('div');
    vacuumHead.className = 'vacuum-head';
    const vacuumTitle = document.createElement('strong');
    vacuumTitle.textContent = 'Robot vacuum';
    const vacuumState = document.createElement('span');
    vacuumState.className = 'vacuum-state';
    const vacuumClose = document.createElement('button');
    vacuumClose.type = 'button'; vacuumClose.className = 'vacuum-close'; vacuumClose.textContent = '×';
    vacuumClose.title = 'Close vacuum controls'; vacuumClose.setAttribute('aria-label', 'Close vacuum controls');
    vacuumClose.addEventListener('click', event => { event?.stopPropagation?.(); vacuumPanel.hidden = true; });
    vacuumHead.append(vacuumTitle, vacuumState, vacuumClose);
    const vacuumMap = document.createElement('div');
    vacuumMap.className = 'vacuum-map';
    const vacuumMapImage = document.createElement('img');
    vacuumMapImage.alt = 'Live vacuum map and robot position';
    const vacuumMapNote = document.createElement('span');
    vacuumMapNote.className = 'vacuum-map-note';
    vacuumMap.append(vacuumMapImage, vacuumMapNote);
    const vacuumActions = document.createElement('div');
    vacuumActions.className = 'vacuum-actions';
    const actionButtons = new Map();
    for (const [service, iconName, label] of [
      ['start', 'mdi:play', 'Start'], ['pause', 'mdi:pause', 'Pause'],
      ['return_to_base', 'mdi:home-map-marker', 'Dock'], ['locate', 'mdi:map-marker-radius', 'Locate'],
    ]) {
      const actionButton = document.createElement('button');
      actionButton.type = 'button'; actionButton.className = 'vacuum-action';
      actionButton.title = label; actionButton.setAttribute('aria-label', label);
      const actionIcon = document.createElement('ha-icon'); actionIcon.icon = iconName;
      const actionLabel = document.createElement('span'); actionLabel.textContent = label;
      actionButton.append(actionIcon, actionLabel);
      actionButton.addEventListener('click', event => { event?.stopPropagation?.(); this._runVacuumService(service); });
      vacuumActions.append(actionButton); actionButtons.set(service, actionButton);
    }
    const vacuumRoomsTitle = document.createElement('div');
    vacuumRoomsTitle.className = 'vacuum-rooms-title'; vacuumRoomsTitle.textContent = 'Clean a room';
    const vacuumRooms = document.createElement('div'); vacuumRooms.className = 'vacuum-rooms';
    const survey = document.createElement('section'); survey.className='vacuum-survey';
    const surveyTitle=document.createElement('strong');surveyTitle.textContent='LiDAR layout survey';
    const surveyStatus=document.createElement('p');
    const surveyButtons=document.createElement('div');surveyButtons.className='vacuum-survey-actions';
    const surveyToggle=document.createElement('button');surveyToggle.type='button';
    surveyToggle.addEventListener('click',event=>{event.stopPropagation();this._vacuumSurvey.enabled=!this._vacuumSurvey.enabled;this._saveVacuumSurvey();this._refreshVacuumPanel();});
    const surveyFlag=document.createElement('button');surveyFlag.type='button';surveyFlag.textContent='Mark layout error';
    surveyFlag.addEventListener('click',event=>{event.stopPropagation();this._vacuumSurvey=markVacuumMismatch(this._vacuumSurvey,this._hass?.states?.[this._config.roomcraft_vacuum_map_entity]);this._saveVacuumSurvey();this._refreshVacuumPanel();});
    const surveyExport=document.createElement('button');surveyExport.type='button';surveyExport.textContent='Export AI report';
    surveyExport.addEventListener('click',event=>{event.stopPropagation();this._exportVacuumSurvey();});
    const surveyClear=document.createElement('button');surveyClear.type='button';surveyClear.textContent='Clear survey';
    surveyClear.addEventListener('click',event=>{event.stopPropagation();this._vacuumSurvey={...this._vacuumSurvey,points:[],flags:[]};this._saveVacuumSurvey();this._refreshVacuumPanel();});
    const historyButton=document.createElement('button');historyButton.type='button';historyButton.textContent='Last cleaned route';
    const historyImage=document.createElement('img');historyImage.alt='Latest vacuum cleaning history map';historyImage.hidden=true;
    historyButton.addEventListener('click',event=>{event.stopPropagation();historyImage.hidden=!historyImage.hidden;});
    surveyButtons.append(surveyToggle,surveyFlag,surveyExport,surveyClear,historyButton);
    const historyStatus=document.createElement('p');
    survey.append(surveyTitle,surveyStatus,surveyButtons,historyStatus,historyImage);
    vacuumPanel.append(vacuumHead, vacuumMap, vacuumActions, survey, vacuumRoomsTitle, vacuumRooms);
    this.shadowRoot.append(style, button, detail, vacuumPanel);
    this._button = button;
    this._icon = null;
    this._detail = detail;
    this._detailName = detailName;
    this._detailState = detailState;
    this._detailEntity = detailEntity;
    this._vacuumPanel = vacuumPanel;
    this._vacuumTitle = vacuumTitle;
    this._vacuumState = vacuumState;
    this._vacuumMapImage = vacuumMapImage;
    this._vacuumMapNote = vacuumMapNote;
    this._vacuumActionButtons = actionButtons;
    this._vacuumRoomsTitle = vacuumRoomsTitle;
    this._vacuumRooms = vacuumRooms;
    this._vacuumSurveyStatus=surveyStatus;this._vacuumSurveyToggle=surveyToggle;this._vacuumSurveyFlag=surveyFlag;
    this._vacuumSurveyExport=surveyExport;this._vacuumSurveyClear=surveyClear;
    this._vacuumHistoryButton=historyButton;this._vacuumHistoryImage=historyImage;this._vacuumHistoryStatus=historyStatus;
    this._refreshDetailVisibility();
  }

  _refresh() {
    if (!this._button || !this._config) return;
    const state = this._hass?.states?.[this._config.entity];
    const value = state?.state || 'unavailable';
    const domain = this._config.entity.split('.')[0];
    const actionOnly = !!controlActions.activationService(domain);
    const displayValue = actionOnly && !['unavailable', 'unknown'].includes(value) ? 'ready' : value;
    const visualState = controlDisplayState(value, domain);
    const visualKind = controlVisualKind(this._config);
    this._button.setAttribute('data-state', visualState);
    if (value === 'unavailable' || value === 'unknown') this._button.setAttribute('data-offline', '');
    else this._button.removeAttribute('data-offline');
    const entityState = ['open', 'closed', 'opening', 'closing', 'locked', 'unlocked',
      'locking', 'unlocking'].includes(value) ? value :
      visualKind === 'door' && visualState === 'unavailable' ? 'unavailable' : '';
    if (entityState) this._button.setAttribute('data-entity-state', entityState);
    else this._button.removeAttribute('data-entity-state');
    this._button.setAttribute('data-visual', visualKind);
    this._button.setAttribute('data-door-form', visualKind === 'door' &&
      (domain === 'cover' || /\bgarage\b/i.test(this._config.title || '')) ? 'garage' : 'entry');
    this._button.setAttribute('data-form', visualKind === 'light' ? this._config.roomcraft_light_form || '' :
      visualKind === 'device' ? this._config.roomcraft_device_form || '' : '');
    this._button.setAttribute('data-axis', this._config.roomcraft_window_axis || 'horizontal');
    this._button.setAttribute('data-zone', String(this._config.control_zone === true));
    const presenceValue = this._config.roomcraft_presence_entity
      ? this._hass?.states?.[this._config.roomcraft_presence_entity]?.state || 'unavailable'
      : 'off';
    this._button.setAttribute('data-presence', presenceValue === 'on' ? 'on' :
      presenceValue === 'off' ? 'off' : 'unavailable');
    if (this.radarStatus) this._button.setAttribute('data-radar', this.radarStatus);
    else this._button.removeAttribute('data-radar');
    const label = this._config.title || state?.attributes?.friendly_name || this._config.entity;
    const tap = this._actionFor('tap');
    const hold = this._actionFor('hold');
    this._button.disabled = tap === 'none' && hold === 'none';
    if (this._button.disabled) this.setAttribute('data-passive', '');
    else this.removeAttribute('data-passive');
    if (hold !== 'none') this._button.setAttribute('aria-keyshortcuts', 'Shift+Enter');
    else this._button.removeAttribute('aria-keyshortcuts');
    this._button.setAttribute('data-toggleable', String(tap === 'toggle'));
    const describe = (action, gesture) => action === 'toggle' ? `${gesture} to toggle` :
      action === 'activate' ? `${gesture} to run` :
      action === 'vacuum-panel' ? `${gesture} for vacuum controls` :
      action === 'more-info' ? `${gesture} for details` : `${gesture} disabled`;
    const presenceDescription = this._config.roomcraft_presence_entity
      ? ` Presence ${presenceValue === 'on' ? 'detected' : presenceValue === 'off' ? 'clear' : 'unavailable'}.`
      : '';
    const radarDescription = {
      tracking: 'Live radar tracking',
      occupied: 'Occupancy detected, awaiting a mapped position',
      clear: 'Radar area clear',
      unavailable: 'Radar position unavailable',
    }[this.radarStatus];
    const trackingLabel = radarDescription ? ` ${radarDescription}.` : '';
    this._button.setAttribute('aria-label', `${label}: ${displayValue}.${presenceDescription}${trackingLabel} ${describe(tap, 'Tap')}; ${describe(hold, 'hold')}.`);
    this._button.title = [label, displayValue, radarDescription].filter(Boolean).join(' · ');
    this._detailName.textContent = label;
    this._detailState.textContent = displayValue;
    this._detailState.setAttribute('data-state', visualState === 'unavailable' ? 'unavailable' : displayValue);
    this._detailEntity.textContent = this._config.entity;
    this._refreshVacuumPanel();
    this._refreshVacuumPosition();
  }

  _refreshVacuumPosition() {
    if (this.getAttribute?.('data-renderer') === 'storybook') return;
    if (controlVisualKind(this._config || {}) !== 'vacuum') return;
    const transform = this._config.roomcraft_vacuum_position_transform;
    const mapState = this._hass?.states?.[this._config.roomcraft_vacuum_map_entity];
    const position = mapState?.attributes?.vacuum_position;
    if (this._config.roomcraft_vacuum_map_id !== undefined &&
        vacuumMapMetadata(mapState)?.mapId !== this._config.roomcraft_vacuum_map_id) {
      this._button?.removeAttribute('data-tracking');
      this.style.left = this._config.style?.left ?? '';
      this.style.top = this._config.style?.top ?? '';
      return;
    }
    if (!Array.isArray(transform) || transform.length !== 6 || !isObject(position) ||
        !Number.isFinite(Number(position.x)) || !Number.isFinite(Number(position.y))) {
      this._button?.removeAttribute('data-tracking');
      return;
    }
    const [a, b, c, d, e, f] = transform.map(Number);
    const projectX = a * Number(position.x) + b * Number(position.y) + c;
    const projectY = d * Number(position.x) + e * Number(position.y) + f;
    if (![projectX, projectY].every(Number.isFinite) || projectX < 0 || projectX > 1536 || projectY < 80 || projectY > 944) {
      this._button?.setAttribute('data-tracking', 'stale');
      return;
    }
    const entityState = this._hass?.states?.[this._config.entity]?.state || 'unknown';
    const age = Date.now() - Date.parse(mapState?.last_updated || '');
    const active = ['cleaning', 'returning'].includes(entityState);
    const stale = !Number.isFinite(age) || active && age > 20 * 60 * 1000;
    this._button?.setAttribute('data-tracking', stale ? 'stale' : active ? 'live' : 'parked');
    if (stale && active) return;
    this.style.left = `${Math.round(projectX / 1536 * 10000) / 100}%`;
    this.style.top = `${Math.round((projectY - 80) / 864 * 10000) / 100}%`;
    this._button.style['--vacuum-heading'] = `${Number(position.a) || 0}deg`;
  }

  _refreshDetailVisibility() {
    this.setAttribute('data-show-details', String(this._detailsVisible));
    this._detail?.setAttribute('aria-hidden', String(!this._detailsVisible));
    this._refreshDetailPosition();
  }

  _refreshDetailPosition() {
    if (!this._detailsVisible || typeof this.getBoundingClientRect !== 'function') return;
    const rect = this.getBoundingClientRect();
    const width = Number(window.innerWidth) || document.documentElement?.clientWidth || 0;
    const height = Number(window.innerHeight) || document.documentElement?.clientHeight || 0;
    const space = 200;
    const side = !width || rect.right + space <= width ? 'right'
      : rect.left >= space ? 'left'
      : rect.top >= 86 ? 'top'
      : rect.bottom + 86 <= height ? 'bottom' : 'right';
    this.setAttribute('data-detail-side', side);
  }

  _actionFor(kind) {
    const action = this._config[kind === 'hold' ? 'roomcraft_hold_action' : 'roomcraft_tap_action'];
    const target = this._targetFor(kind);
    const resolved = controlActions.resolve(action, kind, target, this._config.entity, this._hass?.services);
    if (kind === 'hold' && resolved === 'more-info' && target === this._config.entity && target.startsWith('vacuum.')) {
      return 'vacuum-panel';
    }
    return resolved;
  }

  _targetFor(kind) {
    return this._config?.[kind === 'hold' ? 'roomcraft_hold_entity' : 'roomcraft_tap_entity'] ||
      this._config?.entity || '';
  }

  _activate(kind) {
    const entityId = this._config?.entity;
    if (!entityId || !this._hass) return;
    let action = this._actionFor(kind);
    if (action === 'none') return;
    this._acknowledge(kind);
    if (action === 'vacuum-panel') {
      if (kind === 'tap' || this._vacuumPanel.hidden) this._toggleVacuumPanel();
      return;
    }
    const targetId = this._targetFor(kind);
    const targetState = this._hass.states?.[targetId]?.state;
    if (['toggle', 'activate'].includes(action) &&
        (['unavailable', 'unknown'].includes(targetState) ||
          !targetState && this.getAttribute?.('data-renderer') === 'storybook')) {
      action = 'more-info';
    }
    if (action === 'toggle' || action === 'activate') {
      try {
        const domain = targetId.split('.')[0];
        const service = action === 'activate' ? controlActions.activationService(domain) : 'toggle';
        Promise.resolve(this._hass.callService(action === 'activate' ? domain : 'homeassistant',
          service, { entity_id: targetId }))
          .catch(() => this._showDetails(targetId));
      } catch { this._showDetails(targetId); }
    } else {
      this._showDetails(targetId);
    }
  }

  _acknowledge(kind) {
    clearTimeout(this._feedbackTimer);
    this._button?.setAttribute('data-feedback', kind);
    this._feedbackTimer = setTimeout(() => this._button?.removeAttribute('data-feedback'), 650);
  }

  _showDetails(entityId) {
    this.dispatchEvent(new CustomEvent('hass-more-info', {
      bubbles: true, composed: true, detail: { entityId },
    }));
  }

  _toggleVacuumPanel() {
    if (!this._vacuumPanel) return;
    this._vacuumPanel.hidden = !this._vacuumPanel.hidden;
    if (!this._vacuumPanel.hidden) this._refreshVacuumPanel();
  }

  _runVacuumService(service) {
    const entityId = this._config?.entity;
    if (!entityId || typeof this._hass?.callService !== 'function') return;
    try {
      Promise.resolve(this._hass.callService('vacuum', service, { entity_id: entityId }))
        .catch(() => this._showDetails(entityId));
    } catch { this._showDetails(entityId); }
  }

  _cleanVacuumRoom(roomId) {
    const entityId = this._config?.entity;
    if (!entityId || !Number.isFinite(Number(roomId)) || typeof this._hass?.callService !== 'function') return;
    try {
      if (this._vacuumPanel) this._vacuumPanel.hidden = true;
      Promise.resolve(this._hass.callService('dreame_vacuum', 'vacuum_clean_segment',
        { segments: [Number(roomId)] }, { entity_id: entityId }))
        .catch(() => this._showDetails(entityId));
    } catch { this._showDetails(entityId); }
  }

  _saveVacuumSurvey() {
    try { window.localStorage?.setItem(vacuumSurveyKey(this._config.entity), JSON.stringify(this._vacuumSurvey)); }
    catch { this._vacuumSurveyStatus.textContent='This browser cannot save the survey. Export the report before leaving.'; }
  }

  _exportVacuumSurvey() {
    if (!this._vacuumSurvey) return;
    const report={...this._vacuumSurvey, exportedAt:new Date().toISOString(),
      note:'Coordinates are anonymous vacuum telemetry. Flags require human review; they do not automatically change the layout.'};
    const url=URL.createObjectURL(new Blob([JSON.stringify(report,null,2)],{type:'application/json'}));
    const link=document.createElement('a');link.href=url;link.download='roomcraft-vacuum-layout-survey.json';
    link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }

  _refreshVacuumPanel() {
    if (!this._vacuumPanel || controlVisualKind(this._config || {}) !== 'vacuum') {
      if (this._vacuumPanel) this._vacuumPanel.hidden = true;
      return;
    }
    const entityId = this._config.entity;
    const state = this._hass?.states?.[entityId];
    const value = state?.state || 'unavailable';
    this._vacuumTitle.textContent = this._config.title || state?.attributes?.friendly_name || 'Robot vacuum';
    this._vacuumState.textContent = value;
    const unavailable = ['unavailable', 'unknown'].includes(value);
    for (const button of this._vacuumActionButtons.values()) button.disabled = unavailable;

    const mapId = this._config.roomcraft_vacuum_map_entity;
    const mapState = mapId ? this._hass?.states?.[mapId] : null;
    if (this._vacuumSurvey) {
      const sampled=sampleVacuumSurvey(this._vacuumSurvey,{state:value,map:mapState,
        expectedMapId:this._config.roomcraft_vacuum_map_id,
        transform:this._config.roomcraft_vacuum_position_transform});
      if (sampled!==this._vacuumSurvey) {this._vacuumSurvey=sampled;this._saveVacuumSurvey();}
      this._vacuumSurveyToggle.textContent=this._vacuumSurvey.enabled?'Survey during cleaning: On':'Survey during cleaning: Off';
      this._vacuumSurveyToggle.setAttribute('aria-pressed',String(this._vacuumSurvey.enabled));
      this._vacuumSurveyStatus.textContent=`${this._vacuumSurvey.points.length} recorded positions · ${this._vacuumSurvey.flags.length} review flags. `+
        (state?.attributes?.mapping_available===true?'Dedicated mapping is available.':'Dedicated mapping is unavailable on this robot right now.');
      this._vacuumSurveyFlag.disabled=!mapState;this._vacuumSurveyExport.disabled=!this._vacuumSurvey.points.length&&!this._vacuumSurvey.flags.length;
      this._vacuumSurveyClear.disabled=this._vacuumSurveyExport.disabled;
    }
    const history=mapState?.attributes?.cleaning_history_picture;
    const historyEntry=history && typeof history==='object' ? Object.entries(history).find(([name])=>/^1:/.test(name)) : null;
    const historyPath=historyEntry?.[1];
    this._vacuumHistoryButton.disabled=typeof historyPath!=='string'||!historyPath.startsWith('/');
    if (!this._vacuumHistoryButton.disabled) {
      this._vacuumHistoryImage.src=typeof this._hass?.hassUrl==='function'?this._hass.hassUrl(historyPath):historyPath;
    } else {this._vacuumHistoryImage.hidden=true;this._vacuumHistoryImage.removeAttribute('src');}
    const historyEntity=`sensor.${entityId.split('.')[1]}_cleaning_history`;
    const records=this._hass?.states?.[historyEntity]?.attributes||{};
    const latest=Object.values(records).filter(entry=>entry&&typeof entry==='object'&&Number.isFinite(Number(entry.timestamp))).sort((a,b)=>Number(b.timestamp)-Number(a.timestamp))[0];
    this._vacuumHistoryStatus.textContent=latest?`Latest run: ${latest.status||'recorded'} · ${latest.cleanup_method||'cleaning'} · mop pad ${latest.mop_pad||'unknown'}. The route image shows where the vacuum traveled; it does not prove every point was mopped.`:'Cleaning history unavailable.';
    const picture = mapState?.attributes?.entity_picture;
    let source = picture && typeof this._hass?.hassUrl === 'function' ? this._hass.hassUrl(picture) : picture || '';
    if (source) {
      const version = encodeURIComponent(mapState.state || mapState.last_updated || 'current');
      source += `${source.includes('?') ? '&' : '?'}roomcraft_v=${version}`;
      this._vacuumMapImage.src = source;
      this._vacuumMapImage.hidden = false;
    } else {
      this._vacuumMapImage.removeAttribute?.('src');
      this._vacuumMapImage.hidden = true;
    }
    const updatedAt = Date.parse(mapState?.last_updated || '');
    const stale = !Number.isFinite(updatedAt) || Date.now() - updatedAt > 20 * 60 * 1000;
    this._vacuumMapNote.textContent = !mapId ? 'Map not linked' : !mapState ? 'Map unavailable' : stale ? 'Last map may be stale' : 'Live position map';

    const rooms = Object.values(mapState?.attributes?.rooms || {})
      .filter(room => isObject(room) && Number.isFinite(Number(room.room_id)))
      .sort((a, b) => Number(a.order ?? 999) - Number(b.order ?? 999));
    this._vacuumRooms.replaceChildren();
    this._vacuumRoomsTitle.hidden = rooms.length === 0;
    if (!rooms.length) {
      const empty = document.createElement('span'); empty.className = 'vacuum-empty';
      empty.textContent = mapId ? 'Room list unavailable' : 'Link a map camera in Layout Studio';
      this._vacuumRooms.append(empty);
    } else {
      for (const room of rooms) {
        const roomButton = document.createElement('button');
        roomButton.type = 'button'; roomButton.className = 'vacuum-room';
        roomButton.textContent = String(room.custom_name || room.name || `Room ${room.room_id}`);
        roomButton.title = `Clean ${roomButton.textContent}`;
        roomButton.addEventListener('click', event => { event?.stopPropagation?.(); this._cleanVacuumRoom(room.room_id); });
        this._vacuumRooms.append(roomButton);
      }
    }
  }
}

/** Small object-like status marker with an animated icon and an on-demand sensor panel. */
class RoomcraftStatusPopup extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this._open = false;
  }

  setConfig(config) {
    const kind = config?.roomcraft_status_kind;
    const entities = config?.entities;
    if (!isObject(config) || !['electrical', 'air'].includes(kind) || !Array.isArray(entities) ||
        entities.length < 1 || entities.length > 10 || entities.some(entry => !isObject(entry) ||
          typeof entry.entity !== 'string' || !/^[a-z_]+\.[a-z0-9_]+$/.test(entry.entity) ||
          entry.name !== undefined && (typeof entry.name !== 'string' || entry.name.length > 48))) {
      throw new Error('The Roomcraft status popup has an invalid configuration.');
    }
    this._config = config;
    if (!this._button) this._build();
    this._panel.setAttribute('data-direction', config.roomcraft_popup_direction === 'up' ? 'up' : 'down');
    this._refresh();
  }

  set hass(value) { this._hass = value; this._refresh(); }

  _build() {
    const style = document.createElement('style');
    style.textContent = `
      :host{display:block;position:relative;width:100%;height:100%;font:12px/1.25 system-ui,sans-serif;color:#eef8f3}
      .marker{position:absolute;inset:0;width:100%;height:100%;box-sizing:border-box;display:grid;place-items:center;border:1px solid var(--roomcraft-control-border,#d8fff0a6);border-radius:50%;background:var(--roomcraft-control-bg,#10282be0);color:var(--roomcraft-control-color,#d8fff0);box-shadow:var(--roomcraft-control-shadow,0 3px 10px #0715189c),0 0 0 0 #49e0b000;cursor:pointer;-webkit-tap-highlight-color:transparent}.marker:active{transform:scale(.92)}.marker:focus-visible{outline:2px solid #fff;outline-offset:2px}
      .glyph{font-size:24px;line-height:1;text-shadow:0 0 8px #77efd2}.marker[data-kind="electrical"] .glyph{animation:roomcraft-electric 1.7s steps(3,end) infinite}.marker[data-kind="air"] .glyph{animation:roomcraft-air 2.8s ease-in-out infinite}
      .marker[data-severity="warn"]{border-color:#ffd16f;color:#ffe7ad;box-shadow:0 0 13px #eaa72f99}.marker[data-severity="alert"]{border-color:#ff8f77;color:#ffe1da;box-shadow:0 0 15px #ff5a3d9e}.marker[data-severity="unavailable"]{filter:grayscale(.8);opacity:.72}
      .panel{position:absolute;z-index:12;top:calc(100% + 9px);right:0;width:238px;box-sizing:border-box;padding:10px;border:1px solid #9ed7c9;border-radius:13px;background:#10282bf2;box-shadow:0 13px 30px #0009;backdrop-filter:blur(8px)}.panel[data-direction="up"]{top:auto;bottom:calc(100% + 9px)}.panel[hidden]{display:none}.head{display:flex;align-items:center;justify-content:space-between;gap:8px;margin:0 2px 7px;color:#d9f5ec;font-size:11px;font-weight:750;letter-spacing:.08em;text-transform:uppercase}.close{border:0;background:transparent;color:#b9d6cd;cursor:pointer;font-size:18px;line-height:1}
      .rows{display:grid;gap:5px}.row{display:grid;grid-template-columns:8px minmax(0,1fr) auto;align-items:center;gap:7px;min-height:28px;padding:4px 6px;border:0;border-radius:8px;background:#244043;color:inherit;text-align:left;font:inherit;cursor:pointer}.row:active{filter:brightness(1.25)}.dot{width:7px;height:7px;border-radius:50%;background:#65dab2;box-shadow:0 0 7px #65dab2}.row[data-severity="warn"] .dot{background:#ffc963;box-shadow:0 0 7px #ffc963}.row[data-severity="alert"] .dot,.row[data-severity="unavailable"] .dot{background:#ff806a;box-shadow:0 0 7px #ff806a}.name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#d6e8e2}.value{color:#fff;font-weight:700;font-variant-numeric:tabular-nums}
      @keyframes roomcraft-electric{50%{text-shadow:0 0 14px #fff,0 0 24px #75e5ff;transform:translateY(-1px)}}@keyframes roomcraft-air{50%{transform:scale(1.09);opacity:.78}}@media(prefers-reduced-motion:reduce){.glyph{animation:none!important}}
    `;
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'marker';
    button.setAttribute('data-kind', this._config.roomcraft_status_kind);
    const glyph = document.createElement('span');
    glyph.className = 'glyph';
    glyph.textContent = this._config.roomcraft_status_kind === 'electrical' ? 'ϟ' : '◌';
    button.append(glyph);
    button.addEventListener('click', () => this._setOpen(!this._open));
    const panel = document.createElement('section');
    panel.className = 'panel'; panel.hidden = true; panel.setAttribute('role', 'dialog');
    panel.setAttribute('data-direction', this._config.roomcraft_popup_direction === 'up' ? 'up' : 'down');
    const head = document.createElement('header'); head.className = 'head';
    const title = document.createElement('span');
    title.textContent = this._config.title || (this._config.roomcraft_status_kind === 'electrical' ? 'Electrical' : 'Indoor air');
    const close = document.createElement('button');
    close.type = 'button'; close.className = 'close'; close.textContent = '×';
    close.setAttribute('aria-label', 'Close status details');
    close.addEventListener('click', () => this._setOpen(false));
    head.append(title, close);
    const rows = document.createElement('div'); rows.className = 'rows';
    panel.append(head, rows);
    this.shadowRoot.append(style, button, panel);
    this._button = button; this._panel = panel; this._rows = rows;
  }

  _setOpen(open) {
    this._open = Boolean(open);
    this._panel.hidden = !this._open;
    this._button.setAttribute('aria-expanded', String(this._open));
  }

  _severity(entityId, state) {
    if (!state || ['unknown', 'unavailable'].includes(state.state)) return 'unavailable';
    const value = Number(state.state);
    if (!Number.isFinite(value)) return 'ok';
    if (entityId.includes('carbon_dioxide')) return value >= 1500 ? 'alert' : value >= 1000 ? 'warn' : 'ok';
    if (entityId.includes('pm2_5')) return value >= 35 ? 'alert' : value >= 12 ? 'warn' : 'ok';
    if (entityId.includes('humidity')) return value < 25 || value > 65 ? 'alert' : value < 30 || value > 60 ? 'warn' : 'ok';
    if (entityId.includes('volatile_organic')) return value >= .6 ? 'alert' : value >= .3 ? 'warn' : 'ok';
    if (this._config.roomcraft_status_kind === 'electrical' && entityId.includes('power'))
      return value >= 5000 ? 'alert' : value >= 3000 ? 'warn' : 'ok';
    return 'ok';
  }

  _value(state) {
    if (!state || ['unknown', 'unavailable'].includes(state.state)) return 'Unavailable';
    const number = Number(state.state);
    const value = Number.isFinite(number) ? number.toLocaleString(undefined, {
      maximumFractionDigits: Math.abs(number) < 10 ? 2 : 0,
    }) : state.state === 'on' ? 'On' : state.state === 'off' ? 'Off' : state.state;
    return `${value}${state.attributes?.unit_of_measurement ? ` ${state.attributes.unit_of_measurement}` : ''}`;
  }

  _refresh() {
    if (!this._rows || !this._config) return;
    const severities = [];
    const rows = this._config.entities.map(entry => {
      const state = this._hass?.states?.[entry.entity];
      const severity = this._severity(entry.entity, state);
      severities.push(severity);
      const row = document.createElement('button');
      row.type = 'button'; row.className = 'row'; row.setAttribute('data-severity', severity);
      row.setAttribute('aria-label', `${entry.name || state?.attributes?.friendly_name || entry.entity}: ${this._value(state)}`);
      row.addEventListener('click', () => this.dispatchEvent(new CustomEvent('hass-more-info', {
        bubbles: true, composed: true, detail: { entityId: entry.entity },
      })));
      const dot = document.createElement('span'); dot.className = 'dot';
      const name = document.createElement('span'); name.className = 'name';
      name.textContent = entry.name || state?.attributes?.friendly_name || entry.entity;
      const value = document.createElement('span'); value.className = 'value'; value.textContent = this._value(state);
      row.append(dot, name, value);
      return row;
    });
    this._rows.replaceChildren(...rows);
    const severity = severities.includes('alert') ? 'alert' : severities.includes('warn') ? 'warn' :
      severities.every(value => value === 'unavailable') ? 'unavailable' : 'ok';
    this._button.setAttribute('data-severity', severity);
    this._button.setAttribute('aria-label', `${this._config.title || 'Home status'}: ${severity}. Tap for details`);
  }
}

/** A single doorway into every HA entity; the plan itself stays uncluttered. */
class RoomcraftEntityMenu extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this._section = 'on-plan';
    this._limit = 80;
    this._registry = [];
    this._devices = [];
    this._areas = [];
    this._onKeyDown = event => { if (event.key === 'Escape') this._close(); };
    this._onDetailVisibility = event => {
      roomcraftDetailsVisible = Boolean(event.detail?.visible);
      this._renderDetailToggle();
    };
  }

  get isOpen() { return Boolean(this._portal?.isConnected); }

  setConfig(config) {
    if (!isObject(config)) throw new Error('Invalid Roomcraft entity menu.');
    this._config = config;
    if (!this._launch) this._build();
  }

  set hass(value) {
    this._hass = value;
    if (this._portal) this._renderRows();
  }

  connectedCallback() {
    window.addEventListener?.(DETAIL_VISIBILITY_EVENT, this._onDetailVisibility);
  }

  disconnectedCallback() {
    window.removeEventListener?.(DETAIL_VISIBILITY_EVENT, this._onDetailVisibility);
    this._returnFocus = null;
    this._close();
  }

  open({returnFocus} = {}) {
    if (this._portal) return;
    this._returnFocus = returnFocus || this._launch;
    this._open();
  }

  _build() {
    const style = document.createElement('style');
    style.textContent = ':host{display:block}.launch{width:43px;height:43px;display:grid;place-items:center;border:1px solid #d8e3d5;border-radius:12px;background:#183336ed;color:#f5f7ee;box-shadow:0 3px 12px #14242180;cursor:pointer;font:700 24px/1 system-ui}.launch:focus-visible{outline:3px solid #81dfcc;outline-offset:2px}';
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'launch';
    button.textContent = '☰';
    button.title = 'Devices and sensors';
    button.setAttribute('aria-label', 'Open devices and sensors menu');
    button.addEventListener('click', () => this.open());
    this.shadowRoot.append(style, button);
    this._launch = button;
  }

  _close() {
    document.removeEventListener('keydown', this._onKeyDown);
    this._portal?.remove();
    this._portal = null;
    this._returnFocus?.focus();
    this._returnFocus = null;
  }

  _open() {
    if (this._portal) return;
    this._limit = 80;
    const portal = document.createElement('div');
    const root = portal.attachShadow({ mode: 'open' });
    const style = document.createElement('style');
    style.textContent = ':host{position:fixed;inset:0;z-index:10000;display:block;font:14px/1.4 system-ui,sans-serif;color:#ecf4ee}.scrim{position:absolute;inset:0;background:#071517b8}.drawer{position:absolute;top:0;bottom:0;left:0;width:min(620px,100vw);box-sizing:border-box;display:flex;flex-direction:column;background:#142a2c;box-shadow:12px 0 32px #0008}.head{padding:16px 18px 8px;border-bottom:1px solid #ffffff24}.title{display:flex;align-items:center;justify-content:space-between;gap:10px}.title strong{font-size:19px}.close{border:1px solid #a9cbc250;background:#294447;color:white;border-radius:9px;min-width:38px;min-height:38px;cursor:pointer}.links{display:flex;gap:12px;flex-wrap:wrap;margin:9px 0 5px}.links a{color:#ace5d5;text-decoration:none;font-weight:600}.portal-links{margin:0 0 12px;color:#8fb4aa;font-size:12px}.portal-links::before{content:"Device portals · ";color:#a9c9c0}.portal-links a{font-weight:600}.detail-mode{display:flex;align-items:center;justify-content:space-between;gap:12px;width:100%;box-sizing:border-box;margin:0 0 10px;padding:9px 11px;border:1px solid #87bcb0;border-radius:9px;background:#203b3d;color:#eef8f3;cursor:pointer;font:inherit;text-align:left}.detail-mode strong,.detail-mode small{display:block}.detail-mode small{margin-top:2px;color:#a9c9c0}.detail-mode .switch{flex:none;min-width:48px;padding:4px 7px;border-radius:999px;background:#596d6a;color:#fff;text-align:center;font-size:11px}.detail-mode[aria-pressed="true"]{border-color:#bfe9d8;background:#294d47}.detail-mode[aria-pressed="true"] .switch{background:#168b62}.search{box-sizing:border-box;width:100%;min-height:43px;border:1px solid #8ab3a9;border-radius:9px;background:#f4f9f6;color:#153032;padding:8px 11px;font:inherit}.sections{display:flex;gap:7px;overflow-x:auto;padding:10px 18px;border-bottom:1px solid #ffffff20}.section{flex:none;border:1px solid #799a90;border-radius:999px;background:transparent;color:#deebe5;padding:7px 11px;cursor:pointer;font:inherit}.section[aria-pressed="true"]{background:#bfe9d8;color:#15352d;border-color:#bfe9d8;font-weight:700}.summary{padding:8px 18px;color:#a9c9c0;font-size:12px}.rows{overflow:auto;flex:1;padding:0 12px 14px}.row{display:flex;align-items:center;gap:8px;margin:5px 0;border:1px solid #ffffff22;border-radius:10px;background:#203b3d}.detail{flex:1;min-width:0;display:flex;flex-direction:column;align-items:flex-start;gap:2px;padding:9px 11px;border:0;background:transparent;color:inherit;text-align:left;cursor:pointer;font:inherit}.row-icon{flex:none;width:20px;height:20px;margin-left:8px;color:#bfe9d8}.name{font-weight:650;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:100%}.meta{color:#a9c5bd;font-size:11px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:100%}.state{flex:none;font-size:11px;color:#cde8df;max-width:120px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.toggle{flex:none;min-width:42px;min-height:38px;margin-right:5px;border:1px solid #87bcb0;border-radius:8px;background:#31594d;color:white;cursor:pointer}.toggle[disabled]{opacity:.45;cursor:default}.more{display:block;width:100%;margin:8px 0;padding:10px;border:1px solid #87bcb0;border-radius:8px;background:#31594d;color:white;cursor:pointer}.empty{padding:28px 10px;text-align:center;color:#b8d1c8}@media(max-width:540px){.head{padding:11px 12px 6px}.sections{padding:8px 12px}.rows{padding:0 8px 10px}.state{max-width:74px}}';
    const scrim = document.createElement('div');
    scrim.className = 'scrim';
    scrim.addEventListener('click', () => this._close());
    const drawer = document.createElement('section');
    drawer.className = 'drawer';
    drawer.setAttribute('role', 'dialog');
    drawer.setAttribute('aria-modal', 'true');
    drawer.setAttribute('aria-label', 'Devices and sensors');
    const head = document.createElement('header');
    head.className = 'head';
    const title = document.createElement('div');
    title.className = 'title';
    const heading = document.createElement('strong');
    heading.textContent = 'Home controls';
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'close';
    close.textContent = '×';
    close.setAttribute('aria-label', 'Close devices and sensors');
    close.addEventListener('click', () => this._close());
    title.append(heading, close);
    const links = document.createElement('nav');
    links.className = 'links';
    for (const [label, href] of [
      ['Live Home', '/second-floor/live'], ['Layout Studio', '/second-floor/studio'],
      ['System Health', '/second-floor/health'], ['Main Dashboard', '/dashboard-dashboard/0'],
    ]) {
      const link = document.createElement('a');
      link.href = href;
      link.textContent = label;
      links.append(link);
    }
    const portalLinks = document.createElement('nav');
    portalLinks.className = 'links portal-links';
    portalLinks.setAttribute('aria-label', 'Official device web portals');
    for (const [label, href] of [
      ['Dreame', 'https://smarthome.dreame.tech/'],
      ['Deco', 'http://tplinkdeco.net/'],
    ]) {
      const link = document.createElement('a');
      link.href = href;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.textContent = label;
      portalLinks.append(link);
    }
    const detailMode = document.createElement('button');
    detailMode.type = 'button';
    detailMode.className = 'detail-mode';
    detailMode.addEventListener('click', () => setDetailVisibility(!roomcraftDetailsVisible));
    const detailCopy = document.createElement('span');
    const detailTitle = document.createElement('strong');
    detailTitle.textContent = 'Show object details on plan';
    const detailHint = document.createElement('small');
    detailHint.textContent = 'Names, live states, and entity IDs';
    detailCopy.append(detailTitle, detailHint);
    const detailSwitch = document.createElement('span');
    detailSwitch.className = 'switch';
    detailMode.append(detailCopy, detailSwitch);
    const search = document.createElement('input');
    search.type = 'search';
    search.className = 'search';
    search.placeholder = 'Search every entity, room, or device';
    search.setAttribute('aria-label', 'Search devices and sensors');
    search.addEventListener('input', () => { this._limit = 80; this._renderRows(); });
    head.append(title);
    if (this._config.show_navigation !== false) head.append(links, portalLinks);
    head.append(detailMode, search);
    const sections = document.createElement('div');
    sections.className = 'sections';
    const summary = document.createElement('div');
    summary.className = 'summary';
    const rows = document.createElement('div');
    rows.className = 'rows';
    drawer.append(head, sections, summary, rows);
    root.append(style, scrim, drawer);
    document.body.append(portal);
    document.addEventListener('keydown', this._onKeyDown);
    this._portal = portal;
    this._sections = sections;
    this._summary = summary;
    this._rows = rows;
    this._search = search;
    this._detailToggle = detailMode;
    this._detailSwitch = detailSwitch;
    this._renderDetailToggle();
    this._renderSections();
    this._renderRows();
    search.focus();
    this._loadRegistry();
  }

  _renderDetailToggle() {
    if (!this._detailToggle || !this._detailSwitch) return;
    this._detailToggle.setAttribute('aria-pressed', String(roomcraftDetailsVisible));
    this._detailToggle.setAttribute('aria-label', roomcraftDetailsVisible
      ? 'Hide object details on plan' : 'Show object details on plan');
    this._detailSwitch.textContent = roomcraftDetailsVisible ? 'ON' : 'OFF';
  }

  async _loadRegistry() {
    if (typeof this._hass?.callWS !== 'function') return;
    const requests = ['config/entity_registry/list', 'config/device_registry/list', 'config/area_registry/list'];
    const results = await Promise.allSettled(requests.map(type => this._hass.callWS({ type })));
    if (!this._portal) return;
    [this._registry, this._devices, this._areas] = results.map(result =>
      result.status === 'fulfilled' && Array.isArray(result.value) ? result.value : []);
    this._renderRows();
  }

  _renderSections() {
    if (!this._sections) return;
    this._sections.replaceChildren();
    const choices = [['on-plan', 'On plan'], ['all', 'All entities'],
      ...(Array.isArray(this._config?.sections) ? this._config.sections
        .filter(section => isObject(section) && typeof section.title === 'string' && Array.isArray(section.entities))
        .map(section => [section.title, section.title]) : [])];
    for (const [key, label] of choices) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'section';
      button.textContent = label;
      button.setAttribute('aria-pressed', String(this._section === key));
      button.addEventListener('click', () => {
        this._section = key;
        this._limit = 80;
        this._renderSections();
        this._renderRows();
      });
      this._sections.append(button);
    }
  }

  _catalog() {
    const states = this._hass?.states || {};
    const byId = new Map();
    for (const [entityId, state] of Object.entries(states)) {
      byId.set(entityId, { entityId, name: state.attributes?.friendly_name || entityId,
        state: state.state, disabled: false, area: '', domain: entityId.split('.')[0] });
    }
    const areas = new Map(this._areas.map(area => [area.area_id, area.name]));
    const devices = new Map(this._devices.map(device => [device.id, device]));
    for (const entity of this._registry) {
      if (typeof entity.entity_id !== 'string') continue;
      const record = byId.get(entity.entity_id) || { entityId: entity.entity_id,
        name: entity.entity_id, state: 'disabled', disabled: true,
        area: '', domain: entity.entity_id.split('.')[0] };
      record.name = entity.name || entity.original_name || record.name;
      record.disabled = Boolean(entity.disabled_by) || !byId.has(entity.entity_id);
      record.area = areas.get(entity.area_id || devices.get(entity.device_id)?.area_id) || '';
      byId.set(entity.entity_id, record);
    }
    const bound = new Map((Array.isArray(this._config?.bound_objects) ? this._config.bound_objects : [])
      .filter(item => isObject(item) && typeof item.entity_id === 'string')
      .map(item => [item.entity_id, item]));
    for (const record of byId.values()) {
      const item = bound.get(record.entityId);
      if (item) record.name = item.label || record.name;
      record.onPlan = Boolean(item);
      record.icon = item?.icon || '';
    }
    return [...byId.values()];
  }

  _renderRows() {
    if (!this._portal || !this._rows) return;
    const search = this._search.value.trim().toLocaleLowerCase();
    const featured = Array.isArray(this._config?.sections)
      ? this._config.sections.find(section => isObject(section) && section.title === this._section) : null;
    const featuredIds = new Set(Array.isArray(featured?.entities) ? featured.entities : []);
    const matches = this._catalog().filter(item => {
      if (search) return `${item.name} ${item.entityId} ${item.area} ${item.domain}`.toLocaleLowerCase().includes(search);
      if (this._section === 'on-plan') return item.onPlan;
      if (this._section === 'all') return true;
      return featuredIds.has(item.entityId);
    }).sort((a, b) => (a.area || 'zz').localeCompare(b.area || 'zz') ||
      a.domain.localeCompare(b.domain) || a.name.localeCompare(b.name));
    this._summary.textContent = `${matches.length} entities · ${this._registry.length ? 'including disabled registrations' : 'live states'}`;
    this._rows.replaceChildren();
    for (const item of matches.slice(0, this._limit)) {
      const row = document.createElement('div');
      row.className = 'row';
      if (item.icon) {
        const icon = document.createElement('ha-icon');
        icon.className = 'row-icon';
        icon.icon = item.icon;
        row.append(icon);
      }
      const detail = document.createElement('button');
      detail.type = 'button';
      detail.className = 'detail';
      const name = document.createElement('span');
      name.className = 'name';
      name.textContent = item.name;
      const meta = document.createElement('span');
      meta.className = 'meta';
      meta.textContent = `${item.area ? item.area + ' · ' : ''}${item.entityId}`;
      detail.append(name, meta);
      detail.addEventListener('click', () => { this._close(); this._showDetails(item.entityId); });
      const status = document.createElement('span');
      status.className = 'state';
      status.textContent = item.disabled ? 'Disabled' :
        ['scene', 'button'].includes(item.domain) && !['unavailable', 'unknown'].includes(item.state)
          ? 'Ready' : item.state || 'Unknown';
      row.append(detail, status);
      if (['light', 'switch', 'fan', 'input_boolean'].includes(item.domain)) {
        const toggle = document.createElement('button');
        toggle.type = 'button';
        toggle.className = 'toggle';
        toggle.textContent = '⏻';
        toggle.title = `Toggle ${item.name}`;
        toggle.setAttribute('aria-label', `Toggle ${item.name}`);
        toggle.disabled = item.disabled || ['unavailable', 'unknown'].includes(item.state);
        toggle.addEventListener('click', () => {
          try {
            Promise.resolve(this._hass.callService('homeassistant', 'toggle', { entity_id: item.entityId }))
              .catch(() => this._showDetails(item.entityId));
          } catch { this._showDetails(item.entityId); }
        });
        row.append(toggle);
      } else if (controlActions.activationService(item.domain)) {
        const run = document.createElement('button');
        run.type = 'button';
        run.className = 'toggle';
        run.textContent = 'Run';
        run.title = `Run ${item.name}`;
        run.setAttribute('aria-label', `Run ${item.name}`);
        run.disabled = item.disabled || ['unavailable', 'unknown'].includes(item.state);
        run.addEventListener('click', () => {
          try {
            Promise.resolve(this._hass.callService(item.domain, controlActions.activationService(item.domain),
              { entity_id: item.entityId })).catch(() => this._showDetails(item.entityId));
          } catch { this._showDetails(item.entityId); }
        });
        row.append(run);
      }
      this._rows.append(row);
    }
    if (!matches.length) {
      const empty = document.createElement('p');
      empty.className = 'empty';
      empty.textContent = search ? 'No matching devices or sensors.' : 'No controls in this group yet.';
      this._rows.append(empty);
    } else if (matches.length > this._limit) {
      const more = document.createElement('button');
      more.type = 'button';
      more.className = 'more';
      more.textContent = `Show more (${matches.length - this._limit} remaining)`;
      more.addEventListener('click', () => { this._limit += 80; this._renderRows(); });
      this._rows.append(more);
    }
  }

  _showDetails(entityId) {
    this.dispatchEvent(new CustomEvent('hass-more-info', {
      bubbles: true, composed: true, detail: { entityId },
    }));
  }
}

/**
 * A picture-elements overlay. The still is fetched through the current HA
 * session; no camera token or snapshot URL is stored in public Site assets.
 * Battery cameras are woken only by a tap or a configured event sensor.
 * HA's native image element owns stream transport and credentials.
 */
class RoomcraftCameraThumbnail extends HTMLElement {
  get detailSize() { return measureDetail(this._detailEntity); }

  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this._requestSerial = 0;
    this._imageKey = '';
    this._pendingKey = '';
    this._objectUrl = null;
    this._liveElement = null;
    this._lastFailure = 0;
    this._failedImageKey = '';
    this._stillReady = false;
    this._stillPending = false;
    this._stillError = 'Latest event unavailable';
    this._stillFooter = 'LATEST EVENT';
    this._imageLoadTimer = null;
    this._liveReady = false;
    this._liveTimer = null;
    this._liveStartedAt = 0;
    this._liveFailedAt = 0;
    this._liveFailedCameraId = '';
    this._turnOnRequestedAt = 0;
    this._turnOnError = false;
    this._turnOnTimer = null;
    this._eventTriggerStates = new Map();
    this._eventLiveUntil = 0;
    this._eventTimer = null;
    this._eventCameraId = '';
    this._eventStartAttempted = false;
    this._eventStartPending = false;
    this._eventStartError = false;
    this._eventOwnsStream = false;
    this._eventSequence = 0;
    this._videoSample = null;
    this._lastVideoAdvanceAt = 0;
    this._holdTimer = null;
    this._held = false;
    this._detailsVisible = roomcraftDetailsVisible;
    this._onDetailVisibility = event => {
      this._detailsVisible = Boolean(event.detail?.visible);
      this._refreshDetailVisibility();
    };
    this._onDetailResize = () => this._refreshDetailPosition();
  }

  setConfig(config) {
    if (!isObject(config) || typeof config.camera_entity !== 'string' ||
        (config.camera_entity && !/^camera\.[a-z0-9_]+$/.test(config.camera_entity)) ||
        typeof config.image_entity !== 'string' ||
        (config.image_entity && !/^image\.[a-z0-9_]+$/.test(config.image_entity)) ||
        !['event', 'live', 'live_auto', 'event_live', 'offline'].includes(config.preview_mode ?? 'event') ||
        (config.event_entities !== undefined &&
          (!Array.isArray(config.event_entities) || config.event_entities.length > 6 ||
            config.event_entities.some(id => typeof id !== 'string' || !/^binary_sensor\.[a-z0-9_]+$/.test(id)) ||
            new Set(config.event_entities).size !== config.event_entities.length))) {
      throw new Error('The Roomcraft camera thumbnail has an invalid entity.');
    }
    if (this._config && (this._config.camera_entity !== config.camera_entity ||
        this._config.preview_mode !== config.preview_mode ||
        JSON.stringify(this._config.event_entities || []) !== JSON.stringify(config.event_entities || []))) {
      this._closeEventWindow();
      this._eventTriggerStates.clear();
    }
    this._config = config;
    if (!this._frame) this._build();
    this._name.textContent = typeof config.title === 'string' ? config.title : 'Camera';
    this._detailEntity.textContent = config.camera_entity || config.image_entity || 'No camera entity';
    this._frame.setAttribute('aria-label', `Open ${this._name.textContent} camera details`);
    this._refresh();
  }

  set hass(value) {
    this._hass = value;
    this._refresh();
  }

  connectedCallback() {
    window.addEventListener?.(DETAIL_VISIBILITY_EVENT, this._onDetailVisibility);
    window.addEventListener?.('resize', this._onDetailResize);
    this._refreshDetailVisibility();
    this._refresh();
  }

  disconnectedCallback() {
    window.removeEventListener?.(DETAIL_VISIBILITY_EVENT, this._onDetailVisibility);
    window.removeEventListener?.('resize', this._onDetailResize);
    ++this._requestSerial;
    clearTimeout(this._holdTimer);
    clearTimeout(this._turnOnTimer);
    this._closeEventWindow();
    this._stopLive();
    this._revokeImage();
  }

  _build() {
    const style = document.createElement('style');
    style.textContent = ':host{display:block;box-sizing:border-box;min-width:40px;min-height:40px}.frame{box-sizing:border-box;display:block;position:relative;width:100%;height:100%;min-height:40px;overflow:hidden;padding:0;border:2px solid #e4ebdf;border-radius:9px;background:#182a2c;color:#fff;box-shadow:0 4px 15px #1118;cursor:pointer;font:inherit;text-align:left}.frame:active{filter:brightness(1.18);transform:scale(.985)}.media,.still,.live{position:absolute;inset:0;width:100%;height:100%}.still{object-fit:cover}.live{display:block;overflow:hidden;opacity:0;pointer-events:none}.head,.foot{position:absolute;left:7px;right:7px;z-index:2;font:600 10px/1.2 system-ui,sans-serif;text-shadow:0 1px 3px #000}.head{top:6px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.foot{bottom:6px}.detail-entity{display:none;position:absolute;z-index:20;box-sizing:border-box;width:max-content;max-width:190px;overflow:hidden;padding:5px 7px;border:1px solid #dff9ef;border-radius:7px;background:#10272ef2;color:#c8e8df;box-shadow:0 3px 12px #07171db8;text-overflow:ellipsis;white-space:nowrap;pointer-events:none;font:500 8px/1.2 ui-monospace,SFMono-Regular,Consolas,monospace;text-shadow:0 1px 2px #000}:host([data-show-details="true"]) .detail-entity{display:block}:host([data-detail-side="right"]) .detail-entity{left:calc(100% + 7px);top:50%;transform:translateY(-50%)}:host([data-detail-side="left"]) .detail-entity{right:calc(100% + 7px);top:50%;transform:translateY(-50%)}:host([data-detail-side="top"]) .detail-entity{left:50%;bottom:calc(100% + 7px);transform:translateX(-50%)}:host([data-detail-side="bottom"]) .detail-entity{left:50%;top:calc(100% + 7px);transform:translateX(-50%)}.message{position:absolute;inset:25px 7px 20px;display:flex;align-items:center;justify-content:center;text-align:center;color:#e1e9e3;font:500 10px/1.2 system-ui,sans-serif}.still[hidden],.head[hidden],.foot[hidden],.message[hidden]{display:none}';
    style.textContent += STORYBOOK_DETAIL_POSITION;
    const frame = document.createElement('button');
    frame.type = 'button';
    frame.className = 'frame';
    frame.setAttribute('part', 'frame');
    frame.addEventListener('click', () => {
      if (this._held) { this._held = false; return; }
      this._activateCamera();
    });
    frame.addEventListener('pointerdown', event => {
      if (event.button !== 0) return;
      this._held = false;
      clearTimeout(this._holdTimer);
      this._holdTimer = setTimeout(() => {
        this._held = true;
        this._openDetails();
      }, 550);
    });
    for (const name of ['pointerup', 'pointercancel', 'pointerleave']) {
      frame.addEventListener(name, () => clearTimeout(this._holdTimer));
    }
    frame.addEventListener('contextmenu', event => {
      event.preventDefault();
      this._openDetails();
    });
    const media = document.createElement('div');
    media.className = 'media';
    const still = document.createElement('img');
    still.className = 'still';
    still.alt = '';
    still.hidden = true;
    still.addEventListener('load', () => {
      if (!this._objectUrl || still.src !== this._objectUrl) return;
      if (!still.naturalWidth || !still.naturalHeight) { this._stillFailed(); return; }
      clearTimeout(this._imageLoadTimer);
      this._imageLoadTimer = null;
      this._pendingKey = '';
      this._stillPending = false;
      this._stillReady = true;
      this._renderCamera();
    });
    still.addEventListener('error', () => {
      if (this._objectUrl && still.src === this._objectUrl) this._stillFailed();
    });
    const name = document.createElement('div');
    name.className = 'head';
    const foot = document.createElement('div');
    foot.className = 'foot';
    const detailEntity = document.createElement('div');
    detailEntity.className = 'detail-entity';
    detailEntity.setAttribute('data-storybook-detail', '');
    const message = document.createElement('div');
    message.className = 'message';
    media.append(still);
    frame.append(media, name, foot, message);
    this.shadowRoot.append(style, frame, detailEntity);
    this._frame = frame;
    this._media = media;
    this._still = still;
    this._name = name;
    this._foot = foot;
    this._detailEntity = detailEntity;
    this._message = message;
    this._refreshDetailVisibility();
  }

  _refreshDetailVisibility() {
    this.setAttribute('data-show-details', String(this._detailsVisible));
    this._refreshDetailPosition();
  }

  _refreshDetailPosition() {
    if (!this._detailsVisible || typeof this.getBoundingClientRect !== 'function') return;
    const rect = this.getBoundingClientRect();
    const width = Number(window.innerWidth) || document.documentElement?.clientWidth || 0;
    const height = Number(window.innerHeight) || document.documentElement?.clientHeight || 0;
    const space = 200;
    const side = !width || rect.right + space <= width ? 'right'
      : rect.left >= space ? 'left'
      : rect.top >= 86 ? 'top'
      : rect.bottom + 86 <= height ? 'bottom' : 'right';
    this.setAttribute('data-detail-side', side);
  }

  _openDetails() {
    const entityId = this._config?.camera_entity;
    if (entityId) this.dispatchEvent(new CustomEvent('hass-more-info', {
      bubbles: true, composed: true, detail: { entityId },
    }));
  }

  _activateCamera() {
    const entityId = this._config?.camera_entity;
    const state = this._hass?.states?.[entityId]?.state;
    if (this._config?.preview_mode !== 'live' || state !== 'idle' ||
        typeof this._hass?.callService !== 'function') {
      this._openDetails();
      return;
    }
    if (this._turnOnRequestedAt && Date.now() - this._turnOnRequestedAt < 15000) return;
    this._turnOnRequestedAt = Date.now();
    this._turnOnError = false;
    clearTimeout(this._turnOnTimer);
    this._turnOnTimer = setTimeout(() => {
      this._turnOnRequestedAt = 0;
      this._turnOnError = true;
      this._renderCamera();
    }, 15000);
    this._turnOnTimer.unref?.();
    this._renderCamera();
    try {
      Promise.resolve(this._hass.callService('camera', 'turn_on', { entity_id: entityId }))
        .catch(() => {
          clearTimeout(this._turnOnTimer);
          this._turnOnRequestedAt = 0;
          this._turnOnError = true;
          this._renderCamera();
        });
    } catch {
      clearTimeout(this._turnOnTimer);
      this._turnOnRequestedAt = 0;
      this._turnOnError = true;
      this._renderCamera();
    }
  }

  _revokeImage() {
    clearTimeout(this._imageLoadTimer);
    this._imageLoadTimer = null;
    if (this._objectUrl) URL.revokeObjectURL(this._objectUrl);
    this._objectUrl = null;
    this._imageKey = '';
    this._pendingKey = '';
    this._stillReady = false;
    this._stillPending = false;
  }

  _stillFailed() {
    this._failedImageKey = this._pendingKey || this._imageKey;
    this._lastFailure = Date.now();
    this._revokeImage();
    this._stillError = 'Latest event unavailable';
    this._renderCamera();
  }

  _stopLive() {
    if (this._liveTimer) clearInterval(this._liveTimer);
    this._liveTimer = null;
    this._liveElement?.remove();
    this._liveElement = null;
    this._liveCameraId = '';
    this._liveReady = false;
    this._liveStartedAt = 0;
    this._videoSample = null;
    this._lastVideoAdvanceAt = 0;
  }

  _eventWindowOpen(now = Date.now()) {
    return this._config?.preview_mode === 'event_live' &&
      this._eventCameraId === this._config.camera_entity &&
      this._eventLiveUntil > now;
  }

  _stopStartedEventStream(cameraId) {
    if (!cameraId || typeof this._hass?.callService !== 'function') return;
    try {
      Promise.resolve(this._hass.callService('camera', 'turn_off', { entity_id: cameraId }))
        .catch(() => {});
    } catch { /* A failed cleanup must not hide the last event image. */ }
  }

  _releaseEventStream() {
    if (!this._eventOwnsStream) return;
    this._eventOwnsStream = false;
    this._stopStartedEventStream(this._eventCameraId);
  }

  _closeEventWindow() {
    clearTimeout(this._eventTimer);
    this._eventTimer = null;
    ++this._eventSequence;
    this._releaseEventStream();
    this._eventCameraId = '';
    this._eventLiveUntil = 0;
    this._eventStartAttempted = false;
    this._eventStartPending = false;
    this._eventStartError = false;
  }

  _requestEventStream(cameraId) {
    this._eventStartAttempted = true;
    if (typeof this._hass?.callService !== 'function') {
      this._eventStartError = true;
      return;
    }
    this._eventStartPending = true;
    this._eventStartError = false;
    const sequence = ++this._eventSequence;
    let request;
    try { request = this._hass.callService('camera', 'turn_on', { entity_id: cameraId }); }
    catch { request = Promise.reject(new Error('Camera start failed.')); }
    Promise.resolve(request).then(() => {
      if (sequence !== this._eventSequence || !this._eventWindowOpen()) {
        // The request may finish after the 60-second event window has closed.
        this._stopStartedEventStream(cameraId);
        return;
      }
      this._eventStartPending = false;
      this._eventOwnsStream = true;
      this._renderCamera();
    }).catch(() => {
      if (sequence !== this._eventSequence) return;
      this._eventStartPending = false;
      this._eventStartError = true;
      this._liveFailedAt = Date.now();
      this._liveFailedCameraId = cameraId;
      this._stopLive();
      this._refreshStill();
      this._renderCamera();
    });
  }

  _syncEventWindow(cameraId) {
    if (this._config.preview_mode !== 'event_live' || !cameraId ||
        this._eventCameraId && this._eventCameraId !== cameraId) {
      if (this._eventLiveUntil || this._eventOwnsStream || this._eventStartPending) this._closeEventWindow();
      return;
    }
    const now = Date.now();
    let triggered = false;
    for (const entityId of this._config.event_entities || []) {
      const on = this._hass.states?.[entityId]?.state === 'on';
      if (on && !this._eventTriggerStates.get(entityId)) triggered = true;
      this._eventTriggerStates.set(entityId, on);
    }
    if (triggered) {
      const wasOpen = this._eventWindowOpen(now);
      this._eventCameraId = cameraId;
      this._eventLiveUntil = now + 60000;
      if (!wasOpen || this._eventStartError ||
          !this._eventOwnsStream && !this._eventStartPending) {
        this._eventStartAttempted = false;
        this._eventStartError = false;
        this._liveFailedAt = 0;
        this._liveFailedCameraId = '';
      }
    }
    if (!this._eventWindowOpen(now)) {
      if (this._eventLiveUntil || this._eventOwnsStream || this._eventStartPending) this._closeEventWindow();
      return;
    }
    clearTimeout(this._eventTimer);
    this._eventTimer = setTimeout(() => this._refresh(), Math.max(1, this._eventLiveUntil - now));
    this._eventTimer.unref?.();
    if (!this._eventStartAttempted && !this._eventStartPending && !this._eventOwnsStream &&
        !this._cameraUnavailable) {
      if (this._cameraState === 'streaming') this._eventStartAttempted = true;
      else this._requestEventStream(cameraId);
    }
  }

  _renderCamera() {
    if (!this._frame || !this._config) return;
    const offline = this._config.preview_mode === 'offline';
    const eventGate = this._config.preview_mode !== 'event_live' || this._eventWindowOpen();
    const live = !offline && eventGate && this._liveReady && this._liveElement?.parentNode === this._media;
    const still = !offline && this._stillReady && !!this._objectUrl;
    const startable = this._config.preview_mode === 'live' && this._cameraState === 'idle';
    this._frame.setAttribute('aria-label', startable
      ? 'Start ' + this._name.textContent + ' camera stream; hold for details'
      : 'Open ' + this._name.textContent + ' camera details');
    this._frame.title = startable ? 'Tap to start stream · Hold for details' : 'Open camera details';
    if (this._liveElement) this._liveElement.style.opacity = live ? '1' : '0';
    this._still.hidden = !still || live;
    const hasMedia = Boolean(live || still);
    this._name.hidden = hasMedia;
    this._foot.hidden = hasMedia;
    this._message.hidden = hasMedia;
    if (live) {
      this._foot.textContent = 'LIVE';
    } else if (still) {
      this._foot.textContent = this._turnOnRequestedAt || this._eventStartPending ? 'CONNECTING · PREVIEW'
        : this._turnOnError || this._eventStartError ? 'PREVIEW · LIVE UNAVAILABLE'
        : this._liveFailedCameraId === this._config.camera_entity && this._liveFailedAt
          ? 'PREVIEW · LIVE UNAVAILABLE'
        : this._wantsLive ? this._stillFooter.replace(/^LATEST EVENT/, 'PREVIEW')
        : this._stillFooter;
    } else if (offline) {
      this._message.textContent = 'Camera preview off';
      this._foot.textContent = 'OFF';
    } else if (this._liveTimer || this._turnOnRequestedAt || this._eventStartPending) {
      this._message.textContent = 'Connecting to camera…';
      this._foot.textContent = 'CONNECTING';
    } else if (this._stillPending) {
      this._message.textContent = 'Loading latest event…';
      this._foot.textContent = 'LOADING';
    } else if (startable && !this._turnOnError) {
      this._message.textContent = 'Tap to start camera';
      this._foot.textContent = 'READY';
    } else if (this._wantsLive || this._cameraUnavailable) {
      this._message.textContent = 'Camera unavailable';
      this._foot.textContent = 'UNAVAILABLE';
    } else {
      this._message.textContent = this._stillError;
      this._foot.textContent = this._stillFooter;
    }
  }

  _eventTime(state) {
    // Image entity state is the event timestamp. last_updated could simply be
    // an HA restart, so do not present it as the event time.
    const timestamp = typeof state?.state === 'string' ? Date.parse(state.state) : NaN;
    if (!Number.isFinite(timestamp)) return '';
    return new Intl.DateTimeFormat(undefined, {
      month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
    }).format(new Date(timestamp));
  }

  _startLive(cameraId) {
    if (this._liveElement && this._liveCameraId !== cameraId) this._stopLive();
    if (this._liveElement) {
      this._liveElement.hass = this._hass;
      return;
    }
    if (this._liveFailedCameraId === cameraId && Date.now() - this._liveFailedAt < 30000) return;
    if (typeof customElements.get('hui-image-element') !== 'function') return;
    const element = document.createElement('hui-image-element');
    if (typeof element.setConfig !== 'function') return;
    element.className = 'live';
    try {
      element.setConfig({
        type: 'image', entity: cameraId,
        camera_image: cameraId, camera_view: 'live',
        tap_action: { action: 'none' }, hold_action: { action: 'none' },
      });
    } catch { return; }
    this._liveElement = element;
    this._liveCameraId = cameraId;
    this._liveStartedAt = Date.now();
    this._media.append(element);
    element.hass = this._hass;
    this._liveTimer = setInterval(() => this._pollLive(), 500);
    this._liveTimer.unref?.();
    this._pollLive();
  }

  _pollLive() {
    if (!this._liveElement) return;
    const mode = this._config?.preview_mode;
    const state = this._hass?.states?.[this._liveCameraId]?.state;
    const allowed = mode === 'event_live' ? this._eventWindowOpen()
      : mode === 'live_auto' ? !!state && state !== 'unavailable' && state !== 'unknown'
      : state === 'streaming';
    if (!allowed) {
      this._stopLive();
      this._refreshStill();
      this._renderCamera();
      return;
    }
    // Home Assistant nests video or MJPEG images inside open shadow roots.
    // Inspect decoded media; a mounted element can still be blank or failed.
    const stack = [this._liveElement];
    let playing = false;
    while (stack.length && !playing) {
      const node = stack.pop();
      const tag = String(node.tagName || node.tag || '').toLowerCase();
      if (tag === 'video' &&
          node.readyState >= 2 && node.videoWidth > 0 && node.videoHeight > 0 &&
          !node.paused && !node.ended) {
        if (mode !== 'live_auto') {
          playing = true;
          break;
        }
        // ONVIF/WebRTC cameras can remain "idle" in HA while video is playing.
        // A decoded first frame alone is insufficient evidence of a live feed.
        const time = Number(node.currentTime);
        const quality = typeof node.getVideoPlaybackQuality === 'function'
          ? node.getVideoPlaybackQuality()?.totalVideoFrames : undefined;
        const frames = Number.isFinite(quality) ? quality
          : Number.isFinite(node.webkitDecodedFrameCount) ? node.webkitDecodedFrameCount
          : Number.isFinite(node.mozPaintedFrames) ? node.mozPaintedFrames : NaN;
        if (this._videoSample?.node === node &&
            (Number.isFinite(time) && time > this._videoSample.time + 0.015 ||
             Number.isFinite(frames) && frames > this._videoSample.frames)) {
          this._lastVideoAdvanceAt = Date.now();
        }
        this._videoSample = { node, time, frames };
        playing = this._lastVideoAdvanceAt > 0 && Date.now() - this._lastVideoAdvanceAt < 2000;
        if (playing) break;
      }
      if (tag === 'img' && node.complete && node.naturalWidth > 0 && node.naturalHeight > 0) {
        // A decoded still can also appear in hui-image-element. Accept only
        // this camera's same-origin stream endpoint as MJPEG live media.
        try {
          const url = new URL(node.currentSrc || node.src, location.origin);
          const prefix = '/api/camera_proxy_stream/';
          if (url.origin === location.origin && url.pathname.startsWith(prefix) &&
              decodeURIComponent(url.pathname.slice(prefix.length)) === this._liveCameraId) {
            playing = true;
            break;
          }
        } catch { /* Ignore malformed image URLs. */ }
      }
      if (node.shadowRoot) stack.push(node.shadowRoot);
      for (const child of node.children || []) stack.push(child);
    }
    if (playing) {
      this._liveReady = true;
      this._liveFailedAt = 0;
      this._liveFailedCameraId = '';
    } else if (this._liveReady) {
      this._liveReady = false;
      this._liveStartedAt = Date.now();
      this._refreshStill();
    } else if (Date.now() - this._liveStartedAt >= 15000) {
      this._liveFailedAt = Date.now();
      this._liveFailedCameraId = this._liveCameraId;
      this._stopLive();
      if (mode === 'event_live') this._releaseEventStream();
    }
    this._renderCamera();
  }

  _refresh() {
    if (!this._frame || !this._hass || !this._config) return;
    const cameraId = this._config.camera_entity;
    if (this._previousCameraId !== cameraId) {
      if (this._eventCameraId) this._closeEventWindow();
      this._stopLive();
      this._liveFailedCameraId = '';
      this._turnOnRequestedAt = 0;
      this._turnOnError = false;
      clearTimeout(this._turnOnTimer);
      this._previousCameraId = cameraId;
    }
    this._cameraState = this._hass.states?.[cameraId]?.state;
    this._cameraUnavailable = !!cameraId &&
      (!this._cameraState || this._cameraState === 'unavailable' || this._cameraState === 'unknown');
    this._syncEventWindow(cameraId);
    const mode = this._config.preview_mode;
    const eventGate = this._eventWindowOpen();
    this._wantsLive = mode === 'live' || mode === 'live_auto' ||
      (mode === 'event_live' ? eventGate : this._cameraState === 'streaming');
    if (this._cameraState === 'streaming') {
      this._turnOnRequestedAt = 0;
      this._turnOnError = false;
      clearTimeout(this._turnOnTimer);
    } else if (this._config.preview_mode !== 'live') {
      this._turnOnRequestedAt = 0;
      this._turnOnError = false;
      clearTimeout(this._turnOnTimer);
    }
    if (this._config.preview_mode === 'offline') {
      this._stopLive();
      ++this._requestSerial;
      this._revokeImage();
      this._renderCamera();
      return;
    }
    // Auto mode is for cameras whose native WebRTC stream plays even when HA
    // reports idle. Event mode mounts only inside a sensor-triggered window.
    const mountLive = cameraId && !this._cameraUnavailable &&
      (mode === 'live_auto' || mode === 'event_live' && eventGate ||
       mode !== 'event_live' && this._cameraState === 'streaming');
    if (mountLive) this._startLive(cameraId);
    else this._stopLive();
    if (!this._liveReady) this._refreshStill();
    this._renderCamera();
  }

  _refreshStill() {
    if (!this._hass || !this._config || this._config.preview_mode === 'offline') return;
    const cameraId = this._config.camera_entity;
    const imageId = this._config.image_entity;
    if (!imageId) {
      ++this._requestSerial;
      this._revokeImage();
      this._stillError = cameraId ? 'Latest event image not assigned' : 'Assign a camera in Roomcraft';
      return;
    }
    const eventState = this._hass.states?.[imageId];
    const picture = eventState?.attributes?.entity_picture;
    const eventTime = this._eventTime(eventState);
    this._stillFooter = eventTime ? 'LATEST EVENT · ' + eventTime : 'LATEST EVENT';
    if (typeof picture !== 'string' || !picture) {
      ++this._requestSerial;
      this._revokeImage();
      this._stillError = 'Latest event unavailable';
      return;
    }
    let url;
    try { url = new URL(picture, location.origin); }
    catch { ++this._requestSerial; this._revokeImage(); this._stillError = 'Latest event unavailable'; return; }
    // Restrict authenticated requests to HA's own image endpoint. Never send
    // the HA bearer token to a URL supplied by an arbitrary entity state.
    if (url.origin !== location.origin || !url.pathname.startsWith('/api/image_proxy/')) {
      ++this._requestSerial;
      this._revokeImage();
      this._stillError = 'Latest event unavailable';
      return;
    }
    const key = imageId + '|' + picture + '|' + eventState.state;
    if (this._imageKey === key && this._objectUrl) return;
    if (this._pendingKey === key) return;
    if (this._failedImageKey === key && Date.now() - this._lastFailure < 30000) return;
    this._revokeImage();
    this._pendingKey = key;
    this._stillPending = true;
    this._stillError = 'Latest event unavailable';
    const serial = ++this._requestSerial;
    this._imageLoadTimer = setTimeout(() => {
      if (serial !== this._requestSerial || this._pendingKey !== key || this._stillReady) return;
      ++this._requestSerial;
      this._stillFailed();
    }, 12000);
    this._imageLoadTimer.unref?.();
    Promise.resolve().then(() => this._hass.fetchWithAuth(url.pathname + url.search))
      .then(response => {
        if (!response.ok) throw new Error('Image request failed (' + response.status + ').');
        return response.blob();
      })
      .then(blob => {
        if (!blob.type.startsWith('image/')) throw new Error('Image response was not an image.');
        if (serial !== this._requestSerial) return;
        this._imageKey = key;
        this._objectUrl = URL.createObjectURL(blob);
        // Keep the placeholder until the browser actually decodes the image.
        this._still.src = this._objectUrl;
      })
      .catch(() => {
        if (serial !== this._requestSerial) return;
        this._stillFailed();
      });
  }
}

if (!customElements.get('roomcraft-editor-card')) {
  customElements.define('roomcraft-editor-card', RoomcraftEditorCard);
}
if (!customElements.get('roomcraft-camera-thumbnail')) {
  customElements.define('roomcraft-camera-thumbnail', RoomcraftCameraThumbnail);
}
if (!customElements.get('roomcraft-object-control')) {
  customElements.define('roomcraft-object-control', RoomcraftObjectControl);
}
if (!customElements.get('roomcraft-entity-menu')) {
  customElements.define('roomcraft-entity-menu', RoomcraftEntityMenu);
}
if (!customElements.get('roomcraft-status-popup')) {
  customElements.define('roomcraft-status-popup', RoomcraftStatusPopup);
}
if (!Array.isArray(window.customCards)) window.customCards = [];
if (!window.customCards.some(card => card.type === 'roomcraft-editor-card')) {
  window.customCards.push({ type: 'roomcraft-editor-card', name: 'Roomcraft Editor',
    description: 'Edit and publish the Second Floor layout using Home Assistant authentication.' });
}
