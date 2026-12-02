'use strict';
for (const button of document.querySelectorAll('[data-window]')) {
  button.addEventListener('click', () => window.offerHost.window(button.dataset.window));
}
const chrome = document.getElementById('chrome');
chrome.addEventListener('dblclick', event => {
  if (!event.target.closest('button')) window.offerHost.window('maximize');
});
new ResizeObserver(() => window.offerHost.layout(chrome.getBoundingClientRect().height)).observe(chrome);
window.offerHost.onState(state => {
  document.getElementById('status').textContent = state.status || '';
  const maximize = document.getElementById('maximize');
  const maximized = !!state.maximized;
  maximize.classList.toggle('is-restore', maximized);
  maximize.title = maximize.ariaLabel = maximized ? '向下还原' : '最大化';
});
