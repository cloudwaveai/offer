import unittest
from desktop.baidu_identity import canonical_url, identity


class BaiduIdentityTest(unittest.TestCase):
    def test_site_ids_ignore_channel_parameters_but_not_different_articles(self):
        cases=[
            ('https://baijiahao.baidu.com/s?id=123&wfr=spider','https://baijiahao.baidu.com/s?id=123&wfr=search'),
            ('https://www.toutiao.com/article/123/','https://m.toutiao.com/i123/?utm_source=baidu'),
            ('https://www.zhihu.com/question/11/answer/22','https://www.zhihu.com/answer/22?utm_source=baidu'),
            ('https://mp.weixin.qq.com/s?__biz=MzABC%3D%3D&mid=123&idx=1&sn=abc','https://mp.weixin.qq.com/s?mid=123&idx=1&__biz=MzABC%3D%3D&scene=21'),
        ]
        for left,right in cases:
            with self.subTest(left=left):
                self.assertEqual(identity(left)['key'],identity(right)['key'])
                self.assertEqual(identity(left)['kind'],'article')
        self.assertNotEqual(identity(cases[0][0])['key'],identity('https://baijiahao.baidu.com/s?id=124')['key'])
        self.assertEqual(identity('https://baijiahao.baidu.com.evil.test/s?id=123')['kind'],'url')

    def test_normalization_is_conservative_and_preserves_resource_parameters_and_hash_routes(self):
        self.assertEqual(canonical_url('HTTPS://EXAMPLE.COM:443/%7earticle?utm_source=baidu&id=1'),'https://example.com/~article?id=1')
        pairs=[
            ('https://example.com/a?id=1','https://example.com/a?id=2'),
            ('http://example.com/a','https://example.com/a'),
            ('https://m.example.com/a','https://www.example.com/a'),
            ('https://example.com/Article','https://example.com/article'),
            ('https://example.com/a','https://example.com/a/'),
            ('https://example.com/#/a','https://example.com/#/b'),
            ('https://example.com/a?x=1&x=2','https://example.com/a?x=2&x=1'),
            ('https://example.com/a%2Fb','https://example.com/a/b'),
            ('https://baijiahao.baidu.com/s?id=1&id=2','https://baijiahao.baidu.com/s?id=1'),
        ]
        for left,right in pairs: self.assertNotEqual(identity(left)['key'],identity(right)['key'])
        self.assertIn('utm_source=x',canonical_url('https://example.com/a?signature=secret&utm_source=x'))

    def test_invalid_or_credential_urls_are_not_accepted(self):
        for value in ['javascript:alert(1)','file:///tmp/a','https://secret@host.test/a','https://x.test:bad/a','https://x.test/\nabc','https://x.test/\\a']:
            with self.subTest(value=value),self.assertRaises(ValueError):identity(value)


if __name__=='__main__':unittest.main()
