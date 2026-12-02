"""Parse only job-card and JD evidence from the current page, entirely offline."""
import re
from bs4 import BeautifulSoup
from jd_evidence import extract

JOB_PATH = re.compile(r'^/job_detail/([A-Za-z0-9_~-]+)\.html$')
RISK_WORDS = ('您的访问行为异常', '访问过于频繁', '请完成安全验证', '账号存在异常',
              '当前设备暂不支持使用', '涉嫌违规操作', '请完成验证', '拖动滑块',
              '安全验证', '点击进行验证', '异常访问')


def page_risk(soup, url):
    if any(part in url for part in ('/web/user/', '/verify', '/security-check')):
        return 'login_or_verification_page'
    # Fail closed even for an unrecognised/hidden verification prompt.
    copy = BeautifulSoup(str(soup), 'html.parser')
    for node in copy(['script', 'style', 'noscript']):
        node.decompose()
    text = copy.get_text(' ', strip=True)
    if any(word in text for word in RISK_WORDS):
        return 'risk_notice'
    if copy.select_one('.header-login-btn') or not copy.select_one('.job-list-container'):
        return 'login_or_job_list_unavailable'
    return ''


def cards(soup):
    result = []
    for index, area in enumerate(soup.select('.job-list-container .card-area'), 1):
        link = area.select_one('a.job-name[href]')
        match = JOB_PATH.fullmatch(link.get('href', '')) if link else None
        if not match:
            continue
        company = area.select_one('.boss-name')
        city = area.select_one('.company-location')
        result.append({'job_id': match[1], 'job_title': link.get_text(' ', strip=True),
                       'company': company.get_text(' ', strip=True) if company else '',
                       'city': city.get_text(' ', strip=True) if city else '',
                       'selector': f'.card-area:has(a.job-name[href="/job_detail/{match[1]}.html"]) .job-info',
                       'active': area.select_one('.job-card-wrap.active') is not None})
    return result


def detail_record(soup, card, timestamp, observed_job=None):
    """Require matching panel id AND title; never attach the previous JD to a new card."""
    panel = soup.select_one('.job-detail-box')
    if panel is None:
        return None
    title = panel.select_one('.job-detail-info .job-name')
    identity = panel.select_one('.op-btn-like[ka]')
    expected_titles = {card['job_title']}
    # Cards sometimes append a benefit label to the title. Accept the canonical title
    # only when an already-passively-observed detail response carries the same job ID.
    if observed_job and observed_job['job_id'] == card['job_id']:
        expected_titles.add(observed_job['job_title'])
    if (not title or title.get_text(' ', strip=True) not in expected_titles or not identity
            or identity['ka'] != 'popjob_interest_tosign_' + card['job_id']):
        return None
    desc = panel.select_one('.job-detail-body .desc')
    if desc is None:
        return None
    desc = BeautifulSoup(str(desc), 'html.parser')
    # Remove CSS-hidden watermark spans locally; no page script or CSS changes.
    for style in list(desc.select('style')):
        for selectors, rules in re.findall(r'([^{}]+)\{([^{}]*)\}', style.get_text()):
            if re.search(r'(visibility\s*:\s*hidden|display\s*:\s*none|font-size\s*:\s*0)', rules):
                for selector in selectors.split(','):
                    if re.fullmatch(r'\.[A-Za-z_][\w-]*', selector.strip()):
                        for node in desc.select(selector.strip()):
                            node.decompose()
        style.decompose()
    for node in list(desc.select('script, noscript, [hidden], [aria-hidden="true"]')):
        node.decompose()
    for node in list(desc.select('[style]')):
        if re.search(r'(display\s*:\s*none|visibility\s*:\s*hidden)', node.get('style', '')):
            node.decompose()
    for br in desc.select('br'):
        br.replace_with('\n')
    jd = desc.get_text('', strip=False).strip()
    if not jd or any(x in jd for x in ('登录后查看', '展开全部', '查看更多职位描述')):
        return None
    record = extract({'at': timestamp, 'path': '/wapi/zpgeek/job/detail.json', 'data': {
        'code': 0, 'zpData': {'jobInfo': {'encryptId': card['job_id'],
        'jobName': title.get_text(' ', strip=True), 'locationName': card['city'], 'postDescription': jd},
        'brandComInfo': {'brandName': card['company']}}}})
    record['capture_method'] = 'current_dom_panel_id_and_title_verified'
    record['salary'] = ''  # DOM salaries use a custom font; do not guess the digits.
    return record


def scope(soup):
    return {'intent': [n.get_text(' ', strip=True) for n in soup.select('.expect-item.active')],
            'filters': list(dict.fromkeys(n.get_text(' ', strip=True)
                for n in soup.select('.filter-condition .active'))),
            'city': [n.get_text(' ', strip=True) for n in soup.select('.city-label, .city-name')]}
