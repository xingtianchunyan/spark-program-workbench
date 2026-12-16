function parseTalkLocation(value) {
  try {
    const url = new URL(value);
    if (url.origin !== 'https://talk.nervos.org') return null;
    const match = url.pathname.match(/^\/t\/(?:(?!\d+\/)[^/]+\/)?([1-9]\d{0,14})(?:\/([1-9]\d{0,14}))?\/?$/);
    if (!match) return null;
    const floor = match[2] || url.hash.match(/^#post[_-]([1-9]\d{0,14})$/)?.[1] || '1';
    return {topicId: match[1], floor, url: url.origin + url.pathname + url.hash};
  } catch {
    return null;
  }
}
