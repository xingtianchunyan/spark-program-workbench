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
    chrome.runtime.onMessage.addListener((message, sender, respond) => {
      if (message.type === 'active-topic') toPage('active-topic', {topic: message.topic});
      // Only the extension's own panel can check navigation or request logout.
      // Web page messages below never forward these commands.
      if (sender.id !== chrome.runtime.id || sender.url !== chrome.runtime.getURL('panel.html') ||
          location.origin !== 'https://spark-workbench-pilot-production.up.railway.app') return false;
      if (message.type === 'check-draft-navigation') {
        // A document navigation would interrupt active editing or a joined meeting.
        // Return only the guard state, never the editor contents.
        const blocked = !!document.querySelector(
          'dialog[open], #reviewSave:enabled, #reviewAddManual:disabled, .live-strip:not([hidden])'
        ) || document.querySelector('.mi-opinion-status')?.textContent === '尚未提交';
        respond({blocked});
        return false;
      }
      if (message.type === 'check-logout') { respond({ok:true}); return false; }
      if (message.type !== 'wallet-logout' || typeof message.csrf !== 'string' || !message.csrf) return false;
      fetch('/api/logout', {method:'POST', body:'{}', credentials:'same-origin', redirect:'error',
        headers:{'Content-Type':'application/json','X-CSRF-Token':message.csrf},
        signal:AbortSignal.timeout(12000)})
        .then(r=>r.ok ? r.json() : null)
        .then(result=>respond({ok:result?.ok===true}),()=>respond({ok:false}));
      return true;
    });
    window.addEventListener('message', async event => {
      if (event.source !== window || event.origin !== window.location.origin ||
          event.data?.source !== 'spark-workbench') return;
      const {type, enabled, url, reuse, floorJump} = event.data;
      if (type === 'hello') { toPage('available',{kind:'review-panel',version:chrome.runtime.getManifest().version}); return; }
      if (!['subscribe', 'open-topic'].includes(type)) return;
      try {
        const result = await chrome.runtime.sendMessage({type, enabled, url, reuse: reuse===true,
          floorJump: type==='open-topic' && floorJump===true});
        if (!result?.ok) toPage('failed', {request: type});
      } catch {
        toPage('unavailable');
      }
    });
  }
  toPage('available',{kind:'review-panel',version:chrome.runtime.getManifest().version});
  return true;
})();
