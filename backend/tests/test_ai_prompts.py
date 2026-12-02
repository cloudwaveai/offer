import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from app.ai_prompts import PromptLibrary


class PromptLibraryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'ai-prompts.json'
        self.library = PromptLibrary(self.path)

    def test_multiple_templates_are_persisted_and_used_only_by_their_bound_scene(self):
        first = self.library.save('简历精简', 'resume_summary', '保留时间和岗位')
        second = self.library.save('简历详细', 'resume_summary', '详细整理经历')
        custom = self.library.save('其他业务', '自定义场景', '自定义要求')
        self.library.bind('resume_summary', second['id'])
        reopened = PromptLibrary(self.path)
        self.assertEqual(reopened.resolve('resume_summary'), '详细整理经历')
        self.assertEqual(reopened.resolve('person_match'), '')
        self.assertEqual(len(reopened.snapshot()['items']), 3)
        self.assertEqual(reopened.snapshot()['items'][0], first)
        with self.assertRaises(ValueError): reopened.bind('person_match', custom['id'])
        reopened.bind('resume_summary', None)
        self.assertEqual(reopened.resolve('resume_summary'), '')

    def test_editing_moving_and_deleting_keeps_unrelated_templates_and_bindings(self):
        one = self.library.save('一个', 'resume_summary', '旧')
        other = self.library.save('另一个', 'person_match', '保留')
        self.library.bind('resume_summary', one['id']); self.library.bind('person_match', other['id'])
        edited = self.library.save('改名', 'resume_summary', '新', one['id'])
        self.assertEqual(edited['id'], one['id'])
        self.assertEqual(self.library.resolve('resume_summary'), '新')
        self.library.save('改场景', 'resume_names', '新场景', one['id'])
        self.assertEqual(self.library.resolve('resume_summary'), '')
        self.library.bind('resume_names', one['id']); self.library.delete(one['id'])
        self.assertEqual(self.library.resolve('resume_names'), '')
        self.assertEqual(self.library.resolve('person_match'), '保留')

    def test_corrupt_file_and_failed_write_never_destroy_previous_configuration(self):
        self.path.write_text('{broken', encoding='utf-8')
        with self.assertRaises(ValueError): self.library.save('不能覆盖', 'resume_summary', '内容')
        self.assertEqual(self.path.read_text(encoding='utf-8'), '{broken')
        self.path.unlink()
        self.library.save('保留', 'resume_summary', '内容'); before = self.path.read_bytes()
        with patch('app.ai_prompts.os.replace', side_effect=OSError('disk')), self.assertRaises(OSError):
            self.library.save('失败', 'resume_names', '内容')
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.glob('*.tmp')), [])

    def test_validation_and_missing_ids_do_not_write(self):
        for values in [('', 'scene', 'text'), ('name', '', 'text'), ('name', 'scene', ''), ('x'*101, 'scene', 'text')]:
            with self.assertRaises(ValueError): self.library.save(*values)
        with self.assertRaises(KeyError): self.library.delete('absent')
        with self.assertRaises(KeyError): self.library.save('name','scene','text','absent')
        self.assertFalse(self.path.exists())

    def test_all_existing_ai_scenarios_use_only_the_bound_template(self):
        import httpx
        from app import ai_client, summarize, resume_match, match_ai, leak_check
        from app.config import settings
        scenes = ['resume_summary','resume_names','person_match','leak_check']
        for scene in scenes:
            item = self.library.save(scene, scene, '专用要求-' + scene)
            self.library.bind(scene, item['id'])
        requests = []
        answer = {'name':'甲','names':['甲'],'sections':[], 'results':[
            {'id':'candidate','verdict':'可能','score':80,'reason':'依据资料'}], 'verdict':'clean','hits':[],'reason':'无泄露'}
        def handle(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, json={'stop_reason':'end_turn','content':[{'type':'text','text':json.dumps(answer)}]})
        real = httpx.Client
        with patch.object(settings,'ai_prompts_path',str(self.path)), patch.object(settings,'ai_api_format','anthropic'), \
             patch.object(settings,'deepseek_api_key','fixture'), patch.object(settings,'deepseek_model','test'), \
             patch.object(settings,'deepseek_base_url','https://gateway.example/v1'), \
             patch.object(ai_client.httpx,'Client',side_effect=lambda **kw: real(transport=httpx.MockTransport(handle),**kw)):
            self.assertEqual(summarize.summarize_pdf(b'%PDF-fixture')['name'],'甲')
            self.assertEqual(resume_match._guess_names_ai_call(['resume.pdf']),['甲'])
            self.assertEqual(match_ai._call_ai({},[{'id':'candidate'}])['candidate']['score'],80)
            self.assertEqual(leak_check.check_leak('provided text')['verdict'],'clean')
        for scene, request in zip(scenes,requests):
            self.assertIn('专用要求-' + scene, request['system'])
            for other in set(scenes) - {scene}: self.assertNotIn('专用要求-' + other, request['system'])


if __name__ == '__main__': unittest.main()
