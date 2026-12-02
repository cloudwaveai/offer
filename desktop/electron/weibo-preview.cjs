'use strict';

// Read only: match a video to the requested post using its existing poster or
// an explicit post link/id. Never play, pause, scroll, or read its stream URL.
function videoRegion(postId, posters) {
  if (document.visibilityState !== 'visible') return null;
  const videos = [...document.querySelectorAll('video')];
  for (const video of videos) {
    let matched = !!video.poster && posters.includes(video.poster) && videos.filter(node => node.poster === video.poster).length === 1;
    const card = video.closest('[data-mid],[mid],[data-id],.card,article');
    if (card) {
      const ids = ['data-mid','mid','data-id'].map(key => card.getAttribute(key)).filter(value => /^\d{1,32}$/.test(value || ''));
      if (ids.length && !ids.includes(postId)) continue;
      matched ||= ['data-mid','mid','data-id'].some(key => card.getAttribute(key) === postId);
      if (!matched) matched = [...card.querySelectorAll('a[href]')].some(anchor => {
        try { const u = new URL(anchor.href, location.href);
          return u.origin === location.origin && ['/detail/'+postId, '/status/'+postId].includes(u.pathname); }
        catch { return false; }
      });
    }
    if (!matched) continue;
    let visible = true;
    for (let n = video; n; n = n.parentElement) {
      const s = getComputedStyle(n);
      if (n.hidden || s.display === 'none' || s.visibility === 'hidden' || s.opacity === '0') visible = false;
    }
    const r = video.getBoundingClientRect();
    const x = Math.max(0, Math.ceil(r.left)), y = Math.max(0, Math.ceil(r.top));
    const width = Math.floor(Math.min(innerWidth, r.right)) - x, height = Math.floor(Math.min(innerHeight, r.bottom)) - y;
    if (visible && width > 1 && height > 1 && width * height <= 4000000) return { x, y, width, height };
  }
  return null;
}

async function capturePreview(contents, postId, urls, guard, images, isCurrent) {
  if (!/^\d{1,32}$/.test(postId || '') || typeof contents.capturePage !== 'function') return null;
  let timer, expired = false;
  const current = () => !expired && isCurrent();
  try {
    return await Promise.race([(async () => {
      await guard?.check();
      if (!current()) return null;
      const region = await contents.executeJavaScriptInIsolatedWorld(1090, [{
        code: `(${videoRegion.toString()})(${JSON.stringify(postId)},${JSON.stringify(urls)})`,
      }]);
      if (!region || !current()) return null;
      const bitmap = await contents.capturePage(region, { stayHidden: true, stayAwake: false });
      if (!current()) return null;
      const bytes = bitmap.toPNG();
      if (!bytes.length) return null;
      return { ...await images.save(bytes), capture_mode: 'visible_video_frame' };
    })(), new Promise(resolve => { timer = setTimeout(() => { expired = true; resolve(null); }, 2000); })]);
  } catch { return null; }
  finally { clearTimeout(timer); }
}
module.exports = { videoRegion, capturePreview };
