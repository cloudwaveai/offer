'use strict';

// The embedded site's desktop header can ask its native client to activate the
// main window. Handle only the two known navigation controls in this view.
if (window === window.top && location.origin === 'https://www.douyin.com') {
  window.addEventListener('click', event => {
    if (!event.isTrusted || event.button !== 0 || event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return;
    const icon = event.target?.closest?.('.aBnh3mJz, .JUwOkKOl');
    if (!icon?.closest('#douyin-header, .BFXWU9R6, .bXkCQMZn')) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (icon.classList.contains('JUwOkKOl')) {
      const history = window.navigation;
      const index = history?.currentEntry?.index;
      const previous = history?.entries().findLast(entry => entry.index < index && entry.url &&
        new URL(entry.url).origin === location.origin && entry.url !== location.href);
      if (previous) {
        window.history.go(previous.index - index);
        return;
      }
    }
    location.assign('https://www.douyin.com/');
  }, true);
}
