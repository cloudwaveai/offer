"""Actual Toutiao search cards: redirect wrappers, legacy article paths and hot-board isolation."""
import hashlib
from urllib.parse import quote
import unittest

from desktop.media_parsers import parse_dom, published, toutiao_destination, page_problem


def jump(url): return 'https://sou.toutiao.com/search/jump?url='+quote(url,safe='')+'&aid=4916&jtoken='


def result(url,title='海力保险相关报道'):
    return f'''<div class="cs-card"><div class="cs-card-content">
      <div class="cs-header"><div class="text-xl"><a href="{url}">{title}</a></div></div>
      <div>公开搜索摘要<span class="text-ellipsis">金融界</span> <span class="text-ellipsis">9月28日</span></div>
    </div></div>'''


class ToutiaoMarkupTest(unittest.TestCase):
    def test_double_wrapped_legacy_article_keeps_id_and_observed_destination(self):
        url=jump(jump('http://www.toutiao.com/a7690410705631134251/?channel=&source=search_tab'))
        rows=parse_dom('toutiao',result(url))
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['platform_id'],'7690410705631134251')
        self.assertEqual(rows[0]['source_url'],'https://www.toutiao.com/a7690410705631134251/?channel=&source=search_tab')
        self.assertEqual(rows[0]['author'],'金融界')
        self.assertEqual(rows[0]['published_label'],'9月28日')
        self.assertIsNone(rows[0]['published_at'])
        self.assertEqual(rows[0]['content_scope'],'search_snippet')

    def test_verified_external_result_is_not_misrepresented_as_toutiao_article(self):
        url='https://example.org/public/article'
        rows=parse_dom('toutiao',result(jump(url)))
        self.assertEqual(rows[0]['platform_id'],hashlib.sha256(url.encode()).hexdigest())
        self.assertEqual(rows[0]['destination_host'],'example.org')
        self.assertEqual(rows[0]['source_url'],url)

    def test_hot_board_and_navigation_links_do_not_become_keyword_results(self):
        html='<div class="cs-card"><div class="text-m"><a href="'+jump('https://www.toutiao.com/article/100/')+'">无关热榜</a></div></div>'
        self.assertEqual(parse_dom('toutiao',html),[])
        self.assertEqual(parse_dom('toutiao',html.replace(jump('https://www.toutiao.com/article/100/'),'https://www.toutiao.com/article/100/')),[])

    def test_credentials_and_non_http_targets_are_rejected(self):
        for url in ('javascript:alert(1)','https://user:password@example.org/x'):
            self.assertEqual(toutiao_destination(jump(url)),'')

    def test_existing_timestamp_conversion_is_preserved(self):
        self.assertEqual(published(1790000000),published(1790000000000))
        self.assertIsNotNone(published(1790000000))

    def test_verification_document_is_detected_even_when_body_only_contains_an_iframe(self):
        self.assertEqual(page_problem('<title>安全验证</title><iframe></iframe>','https://so.toutiao.com/search?keyword=海力保险')[0],'risk')

    def test_login_only_search_page_stops_but_normal_footer_and_empty_results_do_not(self):
        url='https://so.toutiao.com/search?keyword=海力保险&page_num=1'
        prompt='<div>今日头条首页 登录 综合 资讯 视频 图片 登录后内容更精彩</div>'
        self.assertEqual(page_problem(prompt,url)[0],'login')
        self.assertEqual(page_problem(result('https://www.toutiao.com/article/100/')+prompt,url)[0],'')
        self.assertEqual(page_problem('<div>没有找到相关结果</div>'+prompt,url)[0],'')
        self.assertEqual(page_problem('<div>退出登录</div>'+prompt,url)[0],'')


if __name__=='__main__': unittest.main()
