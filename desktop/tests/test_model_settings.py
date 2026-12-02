import concurrent.futures
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'backend'))

from desktop import state
from desktop.model_settings import ModelSettings


class ModelSettingsTest(unittest.TestCase):
    def test_official_max_output_rejects_only_new_saves_and_preserves_old_configuration(self):
        self.store.list()
        original = self.path.read_bytes()
        body = {**self.body(), 'protocol':'openai', 'base_url':'https://api.deepseek.com',
                'model':'deepseek-flash', 'max_tokens':512000}
        with self.assertRaisesRegex(ValueError, '393216'):
            self.store.save(body)
        self.assertEqual(self.path.read_bytes(), original)
        official = self.store.save({**body, 'max_tokens':393216})
        self.assertEqual(official['max_tokens'],393216)
        # Reading a previously stored larger bound must not discard any model or credential.
        config = state.read_json(self.path)
        next(item for item in config['ai_models']['items'] if item['id'] == official['id'])['max_tokens'] = 512000
        state.write_json(self.path,config)
        before = self.path.read_bytes()
        self.assertEqual(self.store.list()['total'],2)
        self.assertEqual(self.path.read_bytes(),before)
        custom = self.store.save({**body,'base_url':'https://api.deepseek.com.gateway.example'})
        self.assertEqual(custom['max_tokens'],512000)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='offer-models-')
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/'settings.json'
        state.write_json(self.path, {'deepseek_api_key':'legacy-secret', 'deepseek_model':'legacy-model',
            'deepseek_base_url':'https://old.example/v1', 'ai_api_format':'openai_responses',
            'deepseek_max_tokens':256000, 'deepseek_timeout_seconds':120, 'business':{'keep':True}})
        self.store = ModelSettings(self.path)

    def body(self, **overrides):
        return dict(name='备用', protocol='anthropic', base_url='https://new.example/v1', model='new-model',
                    api_key='new-secret', max_tokens=1000000, timeout=90, enabled=True, **overrides)

    def test_migration_is_idempotent_and_preserves_current_and_unrelated_configuration(self):
        first = self.store.list()
        self.assertEqual(first['total'], 1)
        self.assertTrue(first['items'][0]['is_active'])
        self.assertEqual(first['items'][0]['protocol'], 'openai')
        self.assertEqual(first['items'][0]['max_tokens'], 256000)
        self.assertEqual(self.store.list(), first)
        config = state.read_json(self.path)
        self.assertEqual(config['deepseek_api_key'], 'legacy-secret')
        self.assertEqual(config['business'], {'keep':True})
        self.assertNotIn('secret', json.dumps(first))
        self.assertNotIn('legacy-secret', json.dumps(config['ai_models']))

    def test_multiple_models_switch_immediately_survive_reopen_and_blank_keys_are_retained(self):
        legacy = self.store.list()['items'][0]
        new = self.store.save(self.body())
        self.assertFalse(new['is_active'])
        self.store.activate(new['id'])
        current = state.read_json(self.path)
        self.assertEqual((current['deepseek_model'],current['deepseek_api_key'],current['ai_api_format']),
                         ('new-model','new-secret','anthropic'))
        self.assertEqual(current['deepseek_max_tokens'],1000000)
        self.assertEqual(current.get('ai_openai_transport',''),'')
        self.store.save({**self.body(), 'api_key':'', 'name':'改名'},new['id'])
        self.assertEqual(state.read_json(self.path)['deepseek_api_key'],'new-secret')
        reopened = ModelSettings(self.path)
        self.assertEqual(reopened.list()['total'],2)
        reopened.activate(legacy['id'])
        self.assertEqual(state.read_json(self.path)['ai_openai_transport'],'responses')

    def test_explicit_key_clear_persists_and_prevents_using_the_cleared_profile(self):
        self.store.list()
        item = self.store.save(self.body())
        self.store.activate(item['id'])
        cleared = self.store.save({**self.body(),'api_key':'','clear_key':True},item['id'])
        self.assertFalse(cleared['key_set'])
        self.assertFalse(cleared['ready'])
        before=self.path.read_bytes()
        with self.assertRaises(ValueError): self.store.activate(item['id'])
        self.assertEqual(self.path.read_bytes(),before)
        reopened = ModelSettings(self.path)
        row=next(row for row in reopened.list()['items'] if row['id']==item['id'])
        self.assertFalse(row['key_set'])
        self.assertEqual(state.read_json(self.path)['deepseek_api_key'],'')

    def test_missing_key_or_disabled_models_cannot_activate_and_delete_uses_available_fallback(self):
        legacy = self.store.list()['items'][0]
        missing = self.store.save({**self.body(), 'api_key':''})
        disabled = self.store.save({**self.body(), 'enabled':False})
        for item in (missing,disabled):
            before = self.path.read_bytes()
            with self.assertRaises(ValueError): self.store.activate(item['id'])
            self.assertEqual(self.path.read_bytes(),before)
        usable = self.store.save(self.body())
        self.store.delete(legacy['id'])
        self.assertEqual(state.read_json(self.path)['deepseek_model'],'new-model')
        self.store.delete(usable['id'])
        self.assertEqual(state.read_json(self.path)['deepseek_api_key'],'')
        self.assertFalse(any(item['is_active'] for item in self.store.list()['items']))

    def test_pagination_counts_and_deletion_clamp_to_the_last_available_page(self):
        self.store.list()
        for index in range(10): self.store.save({**self.body(),'name':str(index)})
        page = self.store.list(3,5)
        self.assertEqual((page['total'],page['page'],len(page['items'])),(11,3,1))
        self.store.delete(page['items'][0]['id'])
        page = self.store.list(3,5)
        self.assertEqual((page['total'],page['page'],len(page['items'])),(10,2,5))

    def test_failed_write_corrupt_registry_and_invalid_values_do_not_overwrite_data(self):
        self.store.list()
        original=self.path.read_bytes()
        with patch('desktop.model_settings.state.write_json',side_effect=OSError('disk')), self.assertRaises(OSError):
            self.store.save(self.body())
        self.assertEqual(self.path.read_bytes(),original)
        for body in [{**self.body(),'name':''},{**self.body(),'max_tokens':1000001},
                     {**self.body(),'base_url':'https://secret@host.example'},
                     {**self.body(),'api_key':'enc:v1:invalid-key'}]:
            with self.assertRaises(ValueError): self.store.save(body)
            self.assertEqual(self.path.read_bytes(),original)
        with self.assertRaises(KeyError): self.store.activate('absent')
        with self.assertRaises(KeyError): self.store.delete('absent')
        with self.assertRaises(KeyError): self.store.save(self.body(),'absent')
        config=state.read_json(self.path);config['ai_models']={'broken':True};state.write_json(self.path,config)
        broken=self.path.read_bytes()
        with self.assertRaises(ValueError): self.store.save(self.body())
        self.assertEqual(self.path.read_bytes(),broken)

    def test_concurrent_creations_preserve_all_models(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda index:self.store.save({**self.body(),'name':str(index)}),range(8)))
        self.assertEqual(self.store.list()['total'],9)


if __name__ == '__main__': unittest.main()
