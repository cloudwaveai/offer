'use strict';

function readRelatedSearches() {
  const text = node => (node?.innerText || node?.textContent || '').replace(/\s+/g, ' ').trim();
  const visible = node => {
    if (!node?.getClientRects().length) return false;
    for (let parent = node; parent; parent = parent.parentElement) {
      const style = getComputedStyle(parent);
      if (parent.hidden || style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    }
    return true;
  };
  const titles={'相关搜索':'related_search','大家还在搜':'people_also_search'};
  const rows = [], seen = new Set(), positions = {};
  for (const [selector, region] of [['#content_right', 'right'], ['#rs,#rs_new', 'bottom'],['#content_left','inline']]) {
    for (const root of document.querySelectorAll(selector)) {
      const headings = [...root.querySelectorAll('h2,h3,h4,div,span')].filter(node => Object.hasOwn(titles,text(node)) && visible(node));
      const modules = new Set();
      for (const heading of headings) {
        let module = heading.parentElement;
        while (module && module !== root && !module.querySelector('a[href]')) module = module.parentElement;
        if (module && root.contains(module)) modules.add(module);
      }
      for (const module of modules) {
        let section='';
        for (const anchor of module.querySelectorAll('*')) {
          const label=text(anchor);
          if(Object.hasOwn(titles,label))section=titles[label];
          else if(['百度热搜','百度热榜','热搜榜','猜你喜欢'].includes(label))section='';
          if(!section || anchor.tagName!=='A' || !anchor.hasAttribute('href'))continue;
          if (!visible(anchor) || anchor.closest('[data-tuiguang],.ec_tuiguang_container,[data-ad]')) continue;
          const term = text(anchor);
          if (!term || term.length > 200) continue;
          let url;
          try { url = new URL(anchor.getAttribute('href'), location.href); } catch { continue; }
          if (url.protocol !== 'https:' || url.host !== 'www.baidu.com' || url.username || url.password || url.pathname !== '/s') continue;
          const query = (url.searchParams.get('wd') || url.searchParams.get('word') || '').replace(/\s+/g, ' ').trim();
          const actualRegion=anchor.closest('#rs,#rs_new')?'bottom':region;
          const group=actualRegion+'\0'+section;
          if (query !== term || seen.has(group + '\0' + term)) continue;
          seen.add(group + '\0' + term);
          positions[group]=(positions[group] || 0)+1;
          rows.push({ term, url: url.href, region:actualRegion,section,position:positions[group] });
          if (rows.length >= 100) return rows;
        }
      }
    }
  }
  return rows;
}

module.exports = { readRelatedSearches };
