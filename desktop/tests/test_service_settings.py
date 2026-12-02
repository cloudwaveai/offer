import unittest
from desktop import state
from desktop.service_settings import display_values, update_values


class ServiceSettingsTest(unittest.TestCase):
    def view(self, config):
        return display_values(config, state.SERVICE_FIELDS, state.SECRET_FIELDS)

    def save(self, config, updates):
        return update_values(config, updates, state.SERVICE_FIELDS, state.SECRET_FIELDS)

    def test_unconfigured_inputs_are_blank_and_generated_defaults_are_not_real_configuration(self):
        for config in [state.DEFAULT_SERVICE_VALUES,
                       {'deepseek_base_url':'https://api.deepseek.com','deepseek_model':'deepseek-v4-flash'}, {
            'ai_api_format':'openai','deepseek_base_url':'https://api.deepseek.com',
            'deepseek_model':'deepseek-v4-flash','deepseek_max_tokens':8192,'deepseek_timeout_seconds':300}]:
            values = self.view(config)
            for key in ('deepseek_base_url','deepseek_model','deepseek_api_key','deepseek_max_tokens','deepseek_timeout_seconds'):
                self.assertEqual(values[key], '')

    def test_real_saved_configuration_is_not_erased_and_legacy_responses_is_one_openai_format(self):
        config = {'ai_api_format':'openai_responses','deepseek_base_url':'https://custom.example/v1',
                  'deepseek_model':'chosen','deepseek_api_key':'private','unknown':{'keep':True}}
        self.assertEqual(self.view(config)['ai_api_format'], 'openai')
        changed = self.save(config, {'ai_api_format':'openai','deepseek_api_key':'','deepseek_max_tokens':'',
                                     'deepseek_timeout_seconds':''})
        self.assertEqual(changed['deepseek_api_key'], 'private')
        self.assertEqual(changed['deepseek_model'], 'chosen')
        self.assertEqual(changed['unknown'], {'keep':True})
        self.assertIsNone(changed['deepseek_max_tokens'])
        self.assertIsNone(changed['deepseek_timeout_seconds'])
        self.assertEqual(changed['ai_openai_transport'], 'responses')
        self.assertNotIn('ai_configuration_saved', config)

    def test_output_presets_and_custom_limits_round_trip_without_changing_other_settings(self):
        for limit in (128000, 256000, 512000, 1000000, 8192):
            with self.subTest(limit=limit):
                saved = self.save({'deepseek_model': 'keep'}, {'deepseek_max_tokens': str(limit)})
                self.assertEqual(saved['deepseek_max_tokens'], limit)
                self.assertEqual(self.view(saved)['deepseek_max_tokens'], limit)
                self.assertEqual(saved['deepseek_model'], 'keep')
        for invalid in ('1000001', '128K', '1.5', '-1'):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.save({}, {'deepseek_max_tokens': invalid})

    def test_invalid_updates_do_not_mutate_settings(self):
        original = {'deepseek_model':'keep'}
        for updates in [{'ai_api_format':'openai_responses'}, {'deepseek_max_tokens':'0'},
                        {'deepseek_timeout_seconds':'-1'}, {'deepseek_base_url':'https://secret@invalid.example'},
                        {'ai_summary_prompt':'retired'}]:
            with self.assertRaises(ValueError): self.save(original, updates)
            self.assertEqual(original, {'deepseek_model':'keep'})


if __name__ == '__main__': unittest.main()
