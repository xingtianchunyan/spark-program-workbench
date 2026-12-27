importScripts('talk.js');

chrome.sidePanel.setPanelBehavior({openPanelOnActionClick: true}).catch(console.warn);

const FOLLOW_KEY = 'follow:';
const MEETING_KEY = 'meeting-topic:';
const pendingNavigation = new Map();
let nextUpdate = 0;

async function publishActiveTalk() {
  const update = ++nextUpdate;
  const registrations = await chrome.storage.session.get(null);
  const subscribers = Object.keys(registrations).filter(key => key.startsWith(FOLLOW_KEY));
  if (!subscribers.length) return;
  const [active] = await chrome.tabs.query({active: true, lastFocusedWindow: true, windowType: 'normal'});
  if (!active || update !== nextUpdate) return;
  // Never replace a project with the floating window's own about:blank page.
  if (!active.url && !subscribers.includes(FOLLOW_KEY + active.id)) return;
  const location = parseTalkLocation(active.url);
  const topic = location && {topicId: location.topicId, floor: location.floor};
  await Promise.all(subscribers.map(async key => {
    const tabId = Number(key.slice(FOLLOW_KEY.length));
    try {
      await chrome.tabs.sendMessage(tabId, {type: 'active-topic', topic}, {frameId: 0});
    } catch {
      // The page may close or reload between reading subscribers and delivering.
    }
  }));
}

function updateActiveTalk() {
  publishActiveTalk().catch(console.warn);
}

chrome.tabs.onActivated.addListener(updateActiveTalk);
chrome.tabs.onUpdated.addListener((tabId, change, tab) => {
  if (change.status === 'loading') {
    chrome.storage.session.remove(FOLLOW_KEY + tabId).catch(console.warn);
    chrome.storage.session.remove(MEETING_KEY + tabId).catch(console.warn);
  }
  if (tab.active && (change.url || change.status === 'complete')) updateActiveTalk();
});
chrome.tabs.onRemoved.addListener(tabId => {
  chrome.storage.session.remove(FOLLOW_KEY + tabId).catch(console.warn);
  chrome.storage.session.get(null).then(async entries => {
    for (const [key, target] of Object.entries(entries)) {
      if (key.startsWith(MEETING_KEY) && (key === MEETING_KEY + tabId || target === tabId)) {
        await chrome.storage.session.remove(key);
      }
    }
  }).catch(console.warn);
});
chrome.windows.onFocusChanged.addListener(windowId => {
  if (windowId !== chrome.windows.WINDOW_ID_NONE) updateActiveTalk();
});

async function openMeetingTopic(tab, url) {
  // Only navigate a tab that this workbench created for meetings. Leave an
  // unrelated, moved, or pinned page alone, even if it used to be our tab.
  const key = MEETING_KEY + tab.id;
  const target = (await chrome.storage.session.get(key))[key];
  if (Number.isInteger(target) && target !== tab.id) {
    const current = await chrome.tabs.get(target).catch(() => null);
    if (current && current.windowId === tab.windowId && !current.pinned &&
        parseTalkLocation(current.url) && (!current.pendingUrl || parseTalkLocation(current.pendingUrl))) {
      if (await chrome.tabs.update(target, {url, active: true}).catch(() => null)) return;
    }
  }
  const created = await chrome.tabs.create({windowId: tab.windowId, url, active: true});
  await chrome.storage.session.set({[key]: created.id});
}

async function handleWorkbenchMessage(message, tab) {
  const key = FOLLOW_KEY + tab.id;
  if (message.type === 'subscribe') {
    await chrome.action.setBadgeText({tabId: tab.id, text: message.enabled ? 'ON' : ''});
    if (message.enabled === true) {
      await chrome.storage.session.set({[key]: true});
      await publishActiveTalk();
    } else {
      await chrome.storage.session.remove(key);
    }
    return;
  }
  const location = parseTalkLocation(message.url);
  if (!location) throw new Error('Invalid Nervos Talk topic URL');
  if (message.floorJump === true) {
    await focusTalkFloor(location.topicId, location.floor, tab.windowId);
  } else if (message.reuse === true) {
    const previous = pendingNavigation.get(tab.id) || Promise.resolve();
    const navigation = previous.catch(() => {}).then(() => openMeetingTopic(tab, location.url));
    pendingNavigation.set(tab.id, navigation);
    try {
      await navigation;
    } finally {
      if (pendingNavigation.get(tab.id) === navigation) pendingNavigation.delete(tab.id);
    }
  } else {
    await chrome.tabs.create({windowId: tab.windowId, url: location.url, active: true});
  }
  await chrome.windows.update(tab.windowId, {focused: true}).catch(console.warn);
}

function fromWorkbench(sender) {
  if (!sender.tab || sender.frameId !== 0 || sender.id !== chrome.runtime.id) return false;
  // The Talk scroll listener is also part of this extension. Only a trusted
  // workbench document may subscribe to tab changes or request navigation.
  try {
    const origin = new URL(sender.url || sender.tab.url || sender.origin).origin;
    return ['https://spark-workbench-pilot-production.up.railway.app', 'https://workbench.nervospark.org',
            'http://localhost:8765', 'http://127.0.0.1:8765'].includes(origin) &&
      (!sender.origin || sender.origin === origin) &&
      (!sender.tab.url || new URL(sender.tab.url).origin === origin) &&
      (!sender.tab.pendingUrl || new URL(sender.tab.pendingUrl).origin === origin);
  } catch {
    return false;
  }
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (!fromWorkbench(sender) ||
      !['subscribe', 'open-topic'].includes(message?.type)) return false;
  handleWorkbenchMessage(message, sender.tab).then(
    () => respond({ok: true}),
    () => respond({ok: false})
  );
  return true;
});
