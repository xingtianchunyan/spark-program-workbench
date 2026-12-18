function parseTalkLocation(value) {
  try {
    const url = new URL(value);
    if (url.origin !== 'https://talk.nervos.org' || url.username || url.password) return null;
    const match = url.pathname.match(/^\/t\/(?:(?!\d+\/)[^/]+\/)?([1-9]\d{0,14})(?:\/([1-9]\d{0,14}))?\/?$/);
    if (!match) return null;
    const floor = match[2] || url.hash.match(/^#post[_-]([1-9]\d{0,14})$/)?.[1] || '1';
    return {topicId: match[1], floor, url: url.origin + url.pathname + url.hash};
  } catch {
    return null;
  }
}

function talkNumber(value) {
  return (typeof value === 'string' || Number.isSafeInteger(value)) && /^[1-9]\d{0,14}$/.test(value);
}

// This script runs in the panel, worker and the isolated world on Talk. The
// Talk listener only scrolls a requested post. It never reads or sends its text.
if (globalThis.location?.origin === 'https://talk.nervos.org' && window === window.top) {
  chrome.runtime.onMessage.addListener((message, sender, respond) => {
    if (message?.type !== 'focus-floor' || sender.id !== chrome.runtime.id ||
        (sender.url !== chrome.runtime.getURL('panel.html') &&
         (sender.tab || (sender.url && sender.url !== chrome.runtime.getURL('background.js'))))) return false;
    const {topicId, floor} = message;
    if (!talkNumber(floor) || !talkNumber(topicId) || parseTalkLocation(location.href)?.topicId !== String(topicId)) {
      respond({ok:false});
      return false;
    }
    const post = document.getElementById('post_' + floor) ||
      document.querySelector('[data-post-number="' + floor + '"]');
    if (!post || !post.getClientRects().length || post.closest('.cooked')) {
      respond({ok:false});
      return false;
    }
    post.scrollIntoView({behavior:'instant', block:'start', inline:'nearest'});
    const header = document.querySelector('.d-header')?.getBoundingClientRect().bottom || 0;
    const offset = post.getBoundingClientRect().top - Math.max(0, header) - 8;
    if (offset < 0) window.scrollBy({top:offset, behavior:'instant'});
    respond({ok:true});
    return false;
  });
}

// Serialize explicit clicks, including two clicks before a new tab has loaded.
// Unlike automatic meeting navigation, a floor link never changes a tab's topic.
let floorNavigation = Promise.resolve();
async function focusTalkFloor(topicId, floor = 1, windowId) {
  if (!talkNumber(topicId) || !talkNumber(floor)) throw Error('请核对提案编号和楼层。');
  const move = floorNavigation.then(() => navigateTalkFloor(String(topicId), String(floor), windowId));
  floorNavigation = move.catch(() => {});
  return move;
}

async function navigateTalkFloor(topicId, floor, owner) {
  const windowId = owner ?? (await chrome.windows?.getCurrent?.())?.id;
  const scope = windowId == null ? {currentWindow:true} : {windowId};
  const url = 'https://talk.nervos.org/t/' + topicId + '/' + floor;
  const sameTopic = tab => {
    if (!Number.isInteger(tab?.id) || (windowId != null && tab.windowId !== windowId)) return false;
    if (tab.pendingUrl && parseTalkLocation(tab.pendingUrl)?.topicId !== topicId) return false;
    return parseTalkLocation(tab.url)?.topicId === topicId ||
      (tab.pendingUrl && (!tab.url || tab.url === 'about:blank'));
  };
  const tabs = (await chrome.tabs.query(scope)).filter(sameTopic);
  tabs.sort((a,b) => Number(b.active) - Number(a.active));
  for (const candidate of tabs) {
    const id = candidate.id;
    const current = await chrome.tabs.get(id).catch(() => null);
    if (!sameTopic(current)) continue;
    let located = false;
    if (!current.pendingUrl) {
      try {
        const result = await chrome.tabs.sendMessage(id, {type:'focus-floor', topicId, floor}, {frameId:0});
        located = result?.ok === true;
      } catch {
        // Pages open before the extension was installed have no content script.
      }
    }
    // The user may have moved or navigated the tab during the message exchange.
    const latest = await chrome.tabs.get(id).catch(() => null);
    if (!sameTopic(latest)) continue;
    if (latest.pendingUrl) located = parseTalkLocation(latest.pendingUrl)?.floor === floor;
    if (located && latest.active) return;
    if (!located && latest.pinned) continue;
    try {
      await chrome.tabs.update(id, located ? {active:true} : {url, active:true});
      return;
    } catch (error) {
      // A closed tab can be replaced. A temporary update error (e.g. the
      // user dragging a tab) must not spawn a duplicate for the same topic.
      if (sameTopic(await chrome.tabs.get(id).catch(() => null))) throw error;
    }
  }
  await chrome.tabs.create({windowId, url, active:true});
}
