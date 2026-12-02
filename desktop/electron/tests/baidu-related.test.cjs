'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { parseHTML } = require('linkedom');
const { readRelatedSearches } = require('../baidu-related.cjs');

function read(html) {
  const { document, Element } = parseHTML(html);
  Element.prototype.getClientRects = function () { return this.closest('[hidden]') ? [] : [{}]; };
  return JSON.parse(JSON.stringify(vm.runInNewContext(`(${readRelatedSearches.toString()})()`, {
    document, location: new URL('https://www.baidu.com/s?wd=环平保险'), URL,
    getComputedStyle: () => ({ visibility: 'visible', display: 'block', opacity: '1' }),
  })));
}

test('captures only visible related-search modules with original links, order and region', () => {
  const rows = read(`<div id="content_right"><section><h3>相关搜索</h3>
    <a href="/s?wd=环平保险客服热线&amp;rsv_re_ename=related">环平保险客服热线</a>
    <a href="/s?wd=环平保险是正规公司吗">环平保险是正规公司吗</a>
    <a hidden href="/s?wd=隐藏">隐藏</a><a href="javascript:evil()">非法</a>
    <a href="https://evil.example/s?wd=外站">外站</a><a href="/s?wd=不一致">词条</a>
    </section><section><h3>百度热搜</h3><a href="/s?wd=热榜">热榜</a></section></div>
    <div id="rs"><h3>相关搜索</h3><a href="/s?wd=海力保险">海力保险</a></div>`);
  assert.deepEqual(rows.map(r => [r.term, r.region, r.position]), [
    ['环平保险客服热线', 'right', 1], ['环平保险是正规公司吗', 'right', 2], ['海力保险', 'bottom', 1],
  ]);
  assert.equal(new URL(rows[0].url).searchParams.get('rsv_re_ename'), 'related');
});

test('absent modules return empty without inventing suggestions from normal results', () => {
  assert.deepEqual(read('<div id="content_left"><h3>相关搜索报道</h3><a href="/s?wd=普通结果">普通结果</a></div>'), []);
});

test('a following hot-search heading terminates a directly nested related module',()=>{
  const rows=read('<div id="content_right"><h3>相关搜索</h3><a href="/s?wd=相关词">相关词</a><h3>百度热搜</h3><a href="/s?wd=热榜">热榜</a></div>');
  assert.deepEqual(rows.map(r=>r.term),['相关词']);
});

test('people-also-search cards in results retain their module, visual order and separate repeated terms',()=>{
  const rows=read(`<div id="content_left"><section><h2>大家还在搜</h2>
    <a href="/s?wd=环平保险客服人工电话24小时">环平保险客服人工电话24小时</a>
    <a href="/s?wd=环平保险我的保单">环平保险我的保单</a>
    <a href="/s?wd=怎么把保险取消">怎么把保险取消</a>
    <a href="/s?wd=保险自动扣款怎么追回">保险自动扣款怎么追回</a>
    <a hidden href="/s?wd=隐藏">隐藏</a>
    <a href="https://evil.example/s?wd=外站">外站</a>
    </section><section><h3>百度热搜</h3><a href="/s?wd=热榜">热榜</a></section></div>
    <div id="content_right"><h3>相关搜索</h3><a href="/s?wd=环平保险我的保单">环平保险我的保单</a></div>`);
  const people=rows.filter(row=>row.section==='people_also_search');
  assert.deepEqual(people.map(row=>[row.term,row.region,row.position]),[
    ['环平保险客服人工电话24小时','inline',1],['环平保险我的保单','inline',2],
    ['怎么把保险取消','inline',3],['保险自动扣款怎么追回','inline',4],
  ]);
  assert.equal(rows.filter(row=>row.term==='环平保险我的保单').length,2);
});
