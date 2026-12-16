(() => {
  // Only the deployed workbench and the local launcher can subscribe.
  if (!['https://spark-workbench-pilot-production.up.railway.app',
        'http://localhost:8765', 'http://127.0.0.1:8765'].includes(location.origin)) return false;
  if (!document.querySelector('meta[name="spark-workbench"][content="talk-follow-v1"]')) return false;

  const toPage = (type, details = {}) => {
    window.postMessage({source: 'spark-talk-extension', type, ...details}, window.location.origin);
  };
  if (!globalThis.sparkTalkFollowBridge) {
    globalThis.sparkTalkFollowBridge = true;
    chrome.runtime.onMessage.addListener(message => {
      if (message.type === 'active-topic') toPage('active-topic', {topic: message.topic});
    });
    window.addEventListener('message', async event => {
      if (event.source !== window || event.origin !== window.location.origin ||
          event.data?.source !== 'spark-workbench') return;
      const {type, enabled, url, reuse} = event.data;
      if (type === 'hello') { toPage('available'); return; }
      if (!['subscribe', 'open-topic'].includes(type)) return;
      try {
        const result = await chrome.runtime.sendMessage({type, enabled, url, reuse: reuse === true});
        if (!result?.ok) toPage('failed', {request: type});
      } catch {
        toPage('unavailable');
      }
    });
  }
  toPage('available');
  return true;
})();
