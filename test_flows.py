import os
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from common import CHUNK, LEGACY_CHUNK, Problem, safejoin
from backup import create_backup, restore_backup
from client import task_capabilities
from network import API, device_secret
from service import Service
from transfers import Transfers, Paused, upload, download, manifest

class TestCabinet(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp=Path(tmp.name)
        self.service=Service(self.tmp/'data',self.tmp/'cfg','127.0.0.1',0,lambda _:None).start()
        self.addCleanup(self.service.stop)
        self.a=self.client('a')
        self.b=self.client('b')
        self.dir=self.tmp/'资料'
        self.dir.mkdir()
        (self.dir/'图片').mkdir()
        (self.dir/'图片'/'1.jpg').write_bytes(b"abc")
        (self.dir/'空文件').write_bytes(b'')
        (self.dir/'点云.pcd').write_bytes(os.urandom(CHUNK+200))
        self.job=dict(id=uuid.uuid4().hex,name="测试集",folder=0,note='采集',source=str(self.dir))
        self.key=self.job['id']
        self.cache=self.tmp/'manifest.json'

    def client(self,name):
        api=API('127.0.0.1',self.service.port)
        self.addCleanup(api.close)
        api.call('info')
        self.assertEqual(api.pin,self.service.fingerprint)
        api.token=device_secret(self.tmp/name)
        api.call('identify',label='小林')
        return api

    def send(self):
        upload(self.a,self.job,self.cache,threading.Event(),lambda *_:None)

    def test_roundtrip(self):
        self.job['folder']=self.a.call('folder',folder=0,name='样本')['id']
        self.send()
        self.assertFalse(self.b.call('list',q='测试')['rows'])
        self.assertRaises(Problem,self.b.call,'items',id=self.key)
        row=self.a.call('list',q="样本")['rows'][0]
        self.assertEqual(row['n'],3)
        self.a.call('publish',id=self.key,visible=True)
        self.a.call('identify',label='新名称')
        pub=self.b.call('list',public=True,q='小林')['rows'][0]
        self.assertTrue(pub['author'].startswith('小林'))
        self.assertRaises(Problem,self.b.call,'publish',id=self.key,visible=False)
        dest=self.tmp/'out'
        copy=dict(id=self.key,task=uuid.uuid4().hex,dest=str(dest),selected=['图片'])
        download(self.b,copy,None,threading.Event(),lambda *_:None)
        self.assertFalse((dest/'点云.pcd').exists())
        copy['selected']=[]
        download(self.b,copy,None,threading.Event(),lambda *_:None)
        for f in self.dir.rglob('*'):
            if f.is_file():
                self.assertEqual(f.read_bytes(),(dest/f.relative_to(self.dir)).read_bytes())
        self.a.call('publish',id=self.key,visible=False)
        self.assertRaises(Problem,self.b.call,'read',id=self.key,idx=0,offset=0)
        self.assertEqual(self.b.call('list',public=True)['rows'],[])

    def test_upload_records_dataset_metadata(self):
        self.job['metadata'] = {
            'source_type': 'simulation',
            'project': '交会仿真',
            'capture_run': 'sim_0001',
            'sensor_name': 'rgb_front',
            'sensor_type': 'rgb',
            'calibration_path': 'calibration.yaml',
            'ground_truth_path': 'ground_truth.csv',
        }
        self.send()
        row = self.a.call('list', q='测试集')['rows'][0]
        self.assertEqual(row['metadata'], self.job['metadata'])

    def test_completed_upload_preserves_original_server_paths(self):
        self.send()
        stored = self.tmp/'data'/'datasets'/f'测试集-{self.key[:8]}'
        self.assertEqual((stored/'图片'/'1.jpg').read_bytes(), b'abc')
        self.assertEqual((stored/'点云.pcd').read_bytes(), (self.dir/'点云.pcd').read_bytes())
        self.assertFalse((self.tmp/'data'/'.datacabinet'/'objects'/self.key).exists())
        copied = self.tmp/'download'
        download(self.a,dict(id=self.key,task='readable',dest=str(copied)),None,
                 threading.Event(),lambda *_:None)
        self.assertEqual((copied/'图片'/'1.jpg').read_bytes(), b'abc')

    def test_integrity_check_reports_missing_and_corrupt_completed_files(self):
        self.send()
        picture = self.tmp/'data'/'datasets'/f'测试集-{self.key[:8]}'/'图片'/'1.jpg'
        self.assertEqual(self.service.catalog.verify_integrity()['issue_count'], 0)

        picture.write_bytes(b'xyz')
        self.assertEqual(self.service.catalog.verify_integrity()['issue_count'], 0)
        report = self.service.catalog.verify_integrity(deep=True)
        self.assertEqual(report['issue_count'], 1)
        self.assertEqual(report['problems'][0]['code'], 'digest_mismatch')

        picture.unlink()
        report = self.service.catalog.verify_integrity()
        self.assertEqual(report['issue_count'], 1)
        self.assertEqual(report['problems'][0]['code'], 'file_missing')

    def test_large_single_file_uses_eight_mebibyte_transfer_blocks(self):
        source = self.tmp/'large.bin'
        source.touch()
        with source.open('r+b') as stream:
            stream.truncate(20 * 1024**2)
        calls, original = [], self.a.call
        def counted(op, blob=None, **args):
            if op == 'push':
                calls.append(len(blob))
            return original(op, blob, **args)
        self.a.call = counted
        job = dict(id=uuid.uuid4().hex,name='大文件',folder=0,note='',source=str(source),single=True)
        upload(self.a,job,self.tmp/'large.json',threading.Event(),lambda *_:None)
        self.assertEqual(calls, [8 * 1024**2, 8 * 1024**2, 4 * 1024**2])

    def test_server_accepts_legacy_four_mebibyte_upload_blocks(self):
        source = self.tmp/'legacy.bin'
        with source.open('wb') as stream:
            stream.truncate(5 * 1024**2)
        calls, original = [], self.a.call
        self.a.chunk = LEGACY_CHUNK
        def counted(op, blob=None, **args):
            if op == 'push':
                calls.append(len(blob))
            return original(op, blob, **args)
        self.a.call = counted
        job = dict(id=uuid.uuid4().hex,name='兼容大文件',folder=0,note='',source=str(source),single=True)
        upload(self.a,job,self.tmp/'legacy.json',threading.Event(),lambda *_:None)
        self.assertEqual(calls, [4 * 1024**2, 1 * 1024**2])
        dest = self.tmp/'legacy-download'
        download(self.a,dict(id=job['id'],task='legacy',dest=str(dest)),None,threading.Event(),lambda *_:None)
        self.assertEqual((dest/'legacy.bin').stat().st_size, 5 * 1024**2)

    def test_task_capabilities_follow_task_state(self):
        queued = {'state': '排队', 'kind': 'upload', 'source': str(self.dir)}
        self.assertEqual(task_capabilities(queued, None), {
            '暂停': True, '继续 / 重试': False, '打开位置': True, '取消任务': False,
            '移除记录': False,
        })
        paused = {'state': '暂停', 'kind': 'download', 'dest': str(self.tmp/'missing')}
        self.assertEqual(task_capabilities(paused, None), {
            '暂停': False, '继续 / 重试': True, '打开位置': False, '取消任务': True,
            '移除记录': False,
        })

    def test_delete_dataset_moves_files_to_server_trash_and_audits(self):
        self.send()
        self.a.call('publish', id=self.key, visible=True)
        result = self.a.call('delete', id=self.key)
        self.assertEqual(self.a.call('list')['rows'], [])
        self.assertEqual(self.b.call('list', public=True)['rows'], [])
        self.assertTrue((self.tmp/'data'/'.datacabinet'/'trash'/result['deletion_id']/'图片'/'1.jpg').is_file())
        self.assertRaises(Problem, self.b.call, 'items', id=self.key)
        with self.service.catalog.session() as db:
            audit = db.execute("SELECT * FROM deletion_audit WHERE id=?", (result['deletion_id'],)).fetchone()
        self.assertEqual(audit['dataset'], self.key)
        self.assertEqual(audit['name'], '测试集')

    def test_completed_transfer_history_can_be_removed_locally(self):
        queue = Transfers(self.a, self.tmp/'history', lambda:None)
        self.addCleanup(queue.shutdown)
        task = queue.add('upload', **{key:value for key,value in self.job.items() if key!='id'})
        limit=time.monotonic()+15
        while task['state'] not in ('完成','失败') and time.monotonic()<limit:
            time.sleep(.05)
        self.assertEqual(task['state'], '完成', task)
        queue.remove(task)
        self.assertNotIn(task, queue.jobs)

    def test_offline_backup_and_restore_recovers_data_index_and_host_configuration(self):
        self.send()
        certificate = (self.tmp/'cfg'/'service.pem').read_bytes()
        # A real offline backup starts after active clients have disconnected.
        self.a.close()
        self.b.close()
        self.service.stop()
        backup = create_backup(self.tmp/'data', self.tmp/'cfg', self.tmp/'backups')
        self.assertTrue((backup/'manifest.json').is_file())
        self.assertTrue((backup/'datasets'/f'测试集-{self.key[:8]}'/'图片'/'1.jpg').is_file())

        shutil.rmtree(self.tmp/'data'/'datasets')
        (self.tmp/'data'/'.datacabinet'/'index.sqlite').unlink()
        (self.tmp/'cfg'/'service.pem').write_bytes(b'broken')

        restored = restore_backup(backup, self.tmp/'data', self.tmp/'cfg')
        self.assertTrue((self.tmp/'data'/'datasets'/f'测试集-{self.key[:8]}'/'图片'/'1.jpg').is_file())
        self.assertEqual((self.tmp/'cfg'/'service.pem').read_bytes(), certificate)
        db = sqlite3.connect(self.tmp/'data'/'.datacabinet'/'index.sqlite')
        try:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM dataset WHERE id=?", (self.key,)).fetchone()[0], 1)
        finally:
            db.close()
        self.assertTrue(Path(restored['data_rollback']).is_dir())

    def test_interruption(self):
        stop=threading.Event()
        def pause(amount,*_):
            if amount==CHUNK:
                stop.set()
        with self.assertRaises(Paused):
            upload(self.a,self.job,self.cache,stop,pause)
        self.assertFalse(self.a.call('list')['rows'])
        self.assertRaises(Problem,self.a.call,'finish',id=self.key)
        self.assertTrue(any(x[0]==CHUNK for x in self.a.call('progress',first=0,id=self.key).values()))
        previous=self.service.fingerprint
        self.a.close()
        self.b.close()
        self.service.stop()
        self.service=Service(self.tmp/'data',self.tmp/'cfg','127.0.0.1',0,lambda _:None).start()
        self.addCleanup(self.service.stop)
        self.assertEqual(self.service.fingerprint,previous)
        self.a=self.client('a')
        self.send()
        self.assertEqual(len(manifest(self.a,self.key)),3)
        partial=dict(id=self.key,task="one",dest=str(self.tmp/'copy'))
        stop.clear()
        with self.assertRaises(Paused):
            download(self.a,partial,None,stop,pause)
        stop.clear()
        download(self.a,partial,None,stop,lambda *_:None)
        self.assertEqual((self.dir/'点云.pcd').read_bytes(),(self.tmp/'copy'/'点云.pcd').read_bytes())

    def test_pin_and_names(self):
        with self.assertRaises(Problem):
            API('127.0.0.1',self.service.port,'0'*64).call('info')
        for s in ('../aa','foo/../x','C:/test','con.txt','x\\y','x:a','/photo','x.'):
            with self.assertRaises(Problem):
                safejoin(self.tmp,s)
        self.assertNotEqual(self.a.call('list')['uid'],self.b.call('list')['uid'])

    def test_admin_import(self):
        key=self.service.catalog.index_local(self.dir)
        self.assertEqual(len(manifest(self.b,key)),3)
        self.assertRaises(Problem,self.b.call,'publish',id=key,visible=False)
        self.assertEqual(self.service.catalog.registered()[0]['id'],key)
        self.service.catalog.unregister(key)
        self.assertRaises(Problem,self.b.call,'items',id=key)
        self.assertTrue((self.dir/'点云.pcd').is_file())
        self.assertRaises(Problem,self.service.catalog.index_local,self.tmp/'cfg')

    def test_single_file(self):
        source=self.dir/'点云.pcd'
        self.job.update(single=True,source=str(source))
        self.send()
        self.assertEqual([x['name'] for x in manifest(self.a,self.key)],[source.name])
        self.assertRaises(Problem,self.service.catalog.unregister,self.key)
        self.assertRaises(Problem,self.a.call,'discard',id=self.key)

    def test_many_files(self):
        for n in range(1022):
            (self.dir/'图片'/f'帧-{n}.bin').write_bytes(str(n).encode())
        self.send()
        self.assertEqual(len(manifest(self.a,self.key)),1025)
        dest=self.tmp/'out'
        download(self.a,dict(id=self.key,task='test',dest=str(dest)),None,threading.Event(),lambda *_:None)
        for f in self.dir.rglob('*'):
            if f.is_file():
                self.assertEqual(f.read_bytes(),(dest/f.relative_to(self.dir)).read_bytes())

    def test_team_sessions(self):
        self.send()
        self.a.call('publish',id=self.key,visible=True)
        barrier=threading.Barrier(30,timeout=25)
        def member(i):
            api=API('127.0.0.1',self.service.port,self.service.fingerprint,os.urandom(32).hex())
            try:
                barrier.wait()
                uid=api.call('identify',label=f'成员{i}')['id']
                self.assertEqual(api.call('list')['rows'],[])
                self.assertEqual(api.call('list',public=True,q='测试集')['rows'][0]['id'],self.key)
                self.assertEqual(len(manifest(api,self.key)),3)
                return uid
            finally:
                api.close()
        with ThreadPoolExecutor(30) as pool:
            ids=set(pool.map(member,range(30)))
        self.assertEqual(len(ids),30)

    def test_queue(self):
        q=Transfers(self.a,self.tmp/'a',lambda:None)
        self.addCleanup(q.shutdown)
        task=q.add('upload',**{k:v for k,v in self.job.items() if k!='id'})
        limit=time.monotonic()+15
        while task['state'] not in ('完成','失败') and time.monotonic()<limit:
            time.sleep(.05)
        self.assertEqual(task['state'],'完成',task)
        self.assertEqual(task['moved'],task['total'])

if __name__=="__main__":
    unittest.main()
