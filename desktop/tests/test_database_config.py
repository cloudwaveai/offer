import os
from pathlib import Path
import unittest
from unittest.mock import patch
from desktop.database_config import connection_settings,environment,identifier,mysql_url


class DatabaseConfigTest(unittest.TestCase):
    def setUp(self):
        scope=patch.dict(os.environ,{},clear=True);scope.start();self.addCleanup(scope.stop)

    def test_saved_connection_preserves_credentials_and_is_mysql_by_default(self):
        selected=connection_settings({'database':{'db_name':'local_business','media_db_name':'local_media',
            'db_user':'test','db_password':'special@:#/quote\'','db_host':'127.0.0.1','db_port':3307}})
        self.assertEqual(selected['mode'],'mysql')
        url=mysql_url(selected,media=True)
        self.assertEqual(url.database,'local_media');self.assertEqual(url.password,"special@:#/quote'")
        self.assertNotIn("special@:#/quote'",url.render_as_string(hide_password=True))
        env=environment({'database':{'db_name':'local_business','media_db_name':'local_media'}},Path('example'))
        self.assertEqual(env['SQLITE_PATH'],'');self.assertEqual(env['DB_NAME'],'local_business')

    def test_explicit_sqlite_mode_remains_available_only_for_isolated_legacy_tests(self):
        with patch.dict(os.environ,{'OFFER_DATABASE_MODE':'sqlite'}):
            env=environment({},Path('example'))
        self.assertEqual(env['SQLITE_PATH'],str(Path('example')/'offer.sqlite3'))

    def test_invalid_names_ports_modes_and_configuration_are_rejected(self):
        for value in ('x; DROP DATABASE business','1invalid','x'*65,''):
            with self.subTest(value=value),self.assertRaises(ValueError):identifier(value)
        for database in ([],None,{'mode':'postgres'},{'db_port':0},{'db_port':65536}):
            with self.subTest(database=database),self.assertRaises(ValueError):connection_settings({'database':database})

    def test_environment_selects_cloud_database_without_editing_code(self):
        with patch.dict(os.environ,{'DB_HOST':'mysql.internal','DB_NAME':'cloud_business','MEDIA_DB_NAME':'cloud_media','DB_PORT':'3306'}):
            selected=connection_settings({})
        self.assertEqual(selected['host'],'mysql.internal');self.assertEqual(selected['name'],'cloud_business')
        self.assertEqual(selected['media_name'],'cloud_media')


if __name__=='__main__':unittest.main()
