'use strict';

// Read the search field and its associated submit button in the existing document.
function readSearchForm() {
  const login = [...document.querySelectorAll('.douyin_login_new_class,[role="dialog"]')].some(node =>
    node.getBoundingClientRect().width > 0 && (node.innerText || '').includes('登录后即可搜索'));
  if (login) return { login_required: true };
  const point = node => {
    if (!node || node.disabled || node.getAttribute('aria-disabled') === 'true') return null;
    const r = node.getBoundingClientRect();
    const x = Math.round(r.left + r.width / 2), y = Math.round(r.top + r.height / 2);
    const hit = document.elementFromPoint(x, y);
    return r.width > 0 && r.height > 0 && hit && node.contains(hit) ? { x, y } : null;
  };
  const inputs = document.querySelectorAll('input[data-e2e="searchbar-input"], [data-e2e="searchbar"] input, input[type="search"], input[placeholder*="搜索"]');
  const input = [...inputs].find(node => !node.readOnly && point(node));
  if (!input) return {};
  let button;
  for (let group = input.parentElement; group && !button && group !== document.body; group = group.parentElement) {
    button = [...group.querySelectorAll('[data-e2e="searchbar-button"],button,[role="button"],[aria-label="搜索"]')]
      .find(node => (node.getAttribute('data-e2e') === 'searchbar-button' ||
        node.getAttribute('aria-label') === '搜索' || node.textContent.trim() === '搜索') && point(node));
  }
  return { field: point(input), button: point(button), value: input.value, focused: document.activeElement === input,
    selected: input.selectionStart === 0 && input.selectionEnd === input.value.length };
}

module.exports = { readSearchForm };
