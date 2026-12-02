from pathlib import Path
import tempfile
from desktop.media_store import MediaStore
from desktop.opinion.service import OpinionService
from desktop.tests.mysql_fixture import databases
from desktop.tests import test_opinion as cases
from desktop.tests import test_opinion_scheduling as scheduling_cases


class MySQLOpinionTest(cases.OpinionRepositoryTest):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='offer-opinion-mysql-');self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.store=MediaStore(self.root/'media.sqlite3',mysql_config=databases(self))
        self.service=OpinionService(self.store,cases.processor)


class MySQLOpinionSchedulingTest(scheduling_cases.OpinionSchedulingTest):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='offer-opinion-schedule-mysql-');self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.store=MediaStore(self.root/'media.sqlite3',mysql_config=databases(self))
        task=self.store.enqueue('weibo','保险',{'strict_entity':False});self.store.claim()
        self.store.ingest(task['id'],[{'platform_id':str(i),'content':f'保险理赔争议{i}。','source_url':f'https://example.org/{i}'} for i in range(3)])
        self.store.finish(task['id'],'done');self.rows=self.store.posts('weibo')['items']
