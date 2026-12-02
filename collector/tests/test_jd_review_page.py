from pathlib import Path
import sys
import unittest
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from jd_review_page import cards, detail_record, page_risk


def page(panel_id='abc', title='广告投放', jd='有元<span>保</span>经验优先'):
    return BeautifulSoup('''<div class="job-list-container"><div class="card-area">
    <div class="job-card-wrap active"><div class="job-info">
    <a class="job-name" href="/job_detail/abc.html">广告投放</a></div>
    <span class="boss-name">半糖公司</span></div></div></div>
    <div class="job-detail-box"><div class="job-detail-info"><span class="job-name">'''
    + title + '''</span></div><a class="op-btn-like" ka="popjob_interest_tosign_'''
    + panel_id + '''">收藏</a><div class="job-detail-body"><p class="desc">'''
    + jd + '</p></div></div>', 'html.parser')


class PageEvidenceTest(unittest.TestCase):
    def test_card_locator_keeps_identity_after_virtual_list_reorder(self):
        soup = page()
        card = cards(soup)[0]
        container = soup.select_one('.job-list-container')
        container.insert(0, BeautifulSoup('<div class="card-area"><div class="job-info">'
            '<a class="job-name" href="/job_detail/other.html">另一岗位</a></div></div>', 'html.parser'))
        self.assertEqual(soup.select_one(card['selector']).select_one('a')['href'], '/job_detail/abc.html')

    def test_match_across_inline_elements_not_company_name(self):
        soup = page()
        record = detail_record(soup, cards(soup)[0], 1793088000)
        self.assertEqual([m['keyword'] for m in record['matches']], ['元保'])
        self.assertEqual(record['url'], 'https://www.zhipin.com/job_detail/abc.html')

    def test_previous_panel_same_title_different_id_is_rejected(self):
        soup = page(panel_id='previous')
        self.assertIsNone(detail_record(soup, cards(soup)[0], 1793088000))

    def test_id_without_matching_title_is_rejected(self):
        soup = page(title='旧岗位')
        self.assertIsNone(detail_record(soup, cards(soup)[0], 1793088000))

    def test_decorated_card_requires_canonical_title_with_same_id(self):
        soup = page()
        card = cards(soup)[0]
        card['job_title'] += '-双休'
        self.assertIsNone(detail_record(soup, card, 1793088000))
        self.assertIsNone(detail_record(soup, card, 1793088000,
                         {'job_id': 'other-job', 'job_title': '广告投放'}))
        result = detail_record(soup, card, 1793088000,
                               {'job_id': 'abc', 'job_title': '广告投放'})
        self.assertEqual(result['job_title'], '广告投放')

    def test_hidden_watermark_cannot_create_or_break_match(self):
        soup = page(jd='<style>.noise {visibility:hidden;}</style>'
                    '半<span class="noise">元保</span>糖去冰<br>环平')
        record = detail_record(soup, cards(soup)[0], 1793088000)
        self.assertEqual(record['jd'], '半糖去冰\n环平')
        self.assertEqual({m['keyword'] for m in record['matches']}, {'半糖', '半糖去冰', '环平'})

    def test_risk_login_and_truncated_jd_fail_closed(self):
        soup = page(jd='登录后查看')
        self.assertIsNone(detail_record(soup, cards(soup)[0], 1793088000))
        self.assertEqual(page_risk(page(), 'https://www.zhipin.com/web/user/'), 'login_or_verification_page')
        soup = page(jd='当前设备暂不支持使用')
        self.assertEqual(page_risk(soup, 'https://www.zhipin.com/web/geek/jobs'), 'risk_notice')
        soup = page()
        soup.append(BeautifulSoup('<a class="header-login-btn">登录</a>', 'html.parser'))
        self.assertEqual(page_risk(soup, ''), 'login_or_job_list_unavailable')


if __name__ == '__main__':
    unittest.main()
