"""Persistent catalog. Managed objects use opaque names, never a client-supplied OS path."""
import hashlib
import re
import shutil
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from common import CHUNK, HOME, LEGACY_CHUNK, Problem, check, component, display, files, linked, relpath, safejoin, sha

SCHEMA = """
CREATE TABLE IF NOT EXISTS person(
 id INTEGER PRIMARY KEY AUTOINCREMENT, secret TEXT NOT NULL UNIQUE, label TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS folder(
 id INTEGER PRIMARY KEY, owner INTEGER, parent INTEGER, name TEXT, UNIQUE(owner,parent,name));
CREATE TABLE IF NOT EXISTS dataset(
 id TEXT PRIMARY KEY, owner INTEGER NOT NULL, folder INTEGER NOT NULL, name TEXT NOT NULL,
 note TEXT NOT NULL, n INTEGER NOT NULL, total INTEGER NOT NULL, ready INTEGER DEFAULT 0,
 published TEXT, signature TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP,
 external TEXT, materialized TEXT, UNIQUE(owner,folder,name));
CREATE TABLE IF NOT EXISTS item(
 dataset TEXT, idx INTEGER, name TEXT, norm TEXT, length INTEGER, digest TEXT, done INTEGER,
 PRIMARY KEY(dataset,idx), UNIQUE(dataset,norm));
CREATE TABLE IF NOT EXISTS dataset_metadata(
 dataset TEXT PRIMARY KEY, source_type TEXT NOT NULL,
 project TEXT NOT NULL, capture_run TEXT NOT NULL,
 sensor_name TEXT NOT NULL, sensor_type TEXT NOT NULL,
 calibration_path TEXT NOT NULL, ground_truth_path TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS deletion_audit(
 id TEXT PRIMARY KEY, dataset TEXT NOT NULL, owner INTEGER NOT NULL, name TEXT NOT NULL,
 n INTEGER NOT NULL, total INTEGER NOT NULL, was_published INTEGER NOT NULL,
 deleted TEXT NOT NULL, purge_after TEXT NOT NULL, storage TEXT NOT NULL, purged TEXT);
CREATE INDEX IF NOT EXISTS by_owner ON dataset(owner,folder);
CREATE INDEX IF NOT EXISTS by_public ON dataset(published);
CREATE INDEX IF NOT EXISTS by_deletion_purge ON deletion_audit(purge_after);
"""


class Catalog:
    def __init__(self, base, config=HOME):
        self.protected = [Path(config).resolve(), HOME.resolve()]
        self.base = Path(base).resolve() / ".datacabinet"
        self.objects = self.base / "objects"
        self.trash = self.base / "trash"
        self.datasets = self.base.parent / "datasets"
        self.objects.mkdir(parents=True, exist_ok=True)
        self.trash.mkdir(parents=True, exist_ok=True)
        self.datasets.mkdir(parents=True, exist_ok=True)
        check(not linked(self.base) and not linked(self.objects) and not linked(self.trash)
              and not linked(self.datasets), "数据目录不能是链接")
        self.db = self.base / "index.sqlite"
        self.locks = [threading.Lock() for _ in range(128)]
        self.gate = threading.RLock()
        with self.session() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            columns = {row['name'] for row in db.execute("PRAGMA table_info(dataset)")}
            if 'materialized' not in columns:
                db.execute("ALTER TABLE dataset ADD COLUMN materialized TEXT")
        self.cleanup_deleted()

    @contextmanager
    def session(self):
        db = sqlite3.connect(self.db, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def who(self, db, token, op, args):
        check(re.fullmatch('[a-f0-9]{64}', token or ''), "客户端身份无效")
        secret = hashlib.sha256(token.encode()).hexdigest()
        if op == "identify":
            name = display(args["label"], 32)
            db.execute("""INSERT INTO person(secret,label) VALUES(?,?)
                      ON CONFLICT(secret) DO UPDATE SET label=excluded.label""", (secret, name))
        row = db.execute("SELECT id,label FROM person WHERE secret=?", (secret,)).fetchone()
        check(row, "请先设置个人标识")
        return row

    @staticmethod
    def metadata(raw):
        """Validate optional scientific metadata submitted with a new dataset."""
        if raw is None:
            return None
        check(isinstance(raw, dict), "数据集信息格式错误")
        allowed = {
            'source_type', 'project', 'capture_run', 'sensor_name', 'sensor_type',
            'calibration_path', 'ground_truth_path',
        }
        check(set(raw).issubset(allowed), "数据集信息包含未知字段")
        source_type = raw.get('source_type')
        check(source_type in ('simulation', 'real'), "请选择仿真数据或真实数据")

        def value(name, limit=120):
            item = raw.get(name, '')
            check(isinstance(item, str), "数据集信息格式错误")
            item = item.strip()
            return display(item, limit) if item else ''

        def file_path(name):
            item = value(name, 2400)
            return relpath(item) if item else ''

        sensor_type = raw.get('sensor_type', '')
        check(sensor_type in ('rgb', 'depth', 'infrared', 'lidar', 'other'), "请选择传感器类型")
        return {
            'source_type': source_type,
            'project': value('project'),
            'capture_run': value('capture_run'),
            'sensor_name': value('sensor_name'),
            'sensor_type': sensor_type,
            'calibration_path': file_path('calibration_path'),
            'ground_truth_path': file_path('ground_truth_path'),
        }

    def request(self, token, op, a, data=b''):
        with self.session() as db:
            user = self.who(db, token, op, a)
            me = user["id"]
            if op == 'identify':
                return dict(user)
            if op == 'list':
                return self.listing(db, me, a)
            if op in ('folder', 'start'):
                parent = int(a.get("folder", 0))
                check(not parent or db.execute("SELECT 1 FROM folder WHERE owner=? AND id=?",
                      (me, parent)).fetchone(), "没有此文件夹")
                name = component(display(a['name']))
                if op == 'folder':
                    return {"id": db.execute("INSERT INTO folder(owner,parent,name) VALUES(?,?,?)",
                                              (me, parent, name)).lastrowid}
                key = a['id']
                check(re.fullmatch('[a-f0-9]{32}', key), "任务编号错误")
                total, count = a['total'], a['count']
                check(type(total) is int and type(count) is int and
                      0 <= total < 2**60 and 1 <= count <= 5000000, "数据集为空或超出限制")
                metadata = self.metadata(a.get('metadata'))
                with self.gate:
                    old = db.execute("SELECT * FROM dataset WHERE id=?", (key,)).fetchone()
                    if old:
                        check((old['owner'],old['name'],old['total'],old['n'],old['folder']) ==
                              (me,name,total,count,parent) and not old['external'], "任务信息不一致")
                        return {"ready": bool(old['ready'])}
                    note = str(a.get('note','')).strip()[:500]
                    check(shutil.disk_usage(self.objects).free > total + 64*1024**2, "服务器剩余空间不足")
                    db.execute("""INSERT INTO dataset(id,owner,folder,name,note,n,total)
                                  VALUES(?,?,?,?,?,?,?)""", (key,me,parent,name,note,count,total))
                    if metadata:
                        db.execute("""INSERT INTO dataset_metadata(
                                      dataset,source_type,project,capture_run,sensor_name,sensor_type,
                                      calibration_path,ground_truth_path)
                                      VALUES(:dataset,:source_type,:project,:capture_run,:sensor_name,
                                      :sensor_type,:calibration_path,:ground_truth_path)""",
                                   dict(dataset=key, **metadata))
                    (self.objects / key).mkdir(exist_ok=True)
                    db.commit()
                return {"ready": False}

            key = a['id']
            row = db.execute("SELECT * FROM dataset WHERE id=?", (key,)).fetchone()
            own = row and row['owner'] == me
            check(own or (row and row['published'] and row['ready']), "数据集不存在或无访问权限")
            if op == 'items':
                check(row['ready'], "数据尚未完成")
                rows = db.execute("""SELECT idx,name,length,digest FROM item WHERE dataset=?
                          AND idx>=? ORDER BY idx LIMIT 1000""", (key,int(a.get('first',0))))
                return {"files":[dict(x) for x in rows]}
            if op == 'read':
                check(row['ready'], "数据尚未完成")
                part = db.execute("SELECT * FROM item WHERE dataset=? AND idx=?",
                                  (key,int(a['idx']))).fetchone()
                check(part and 0 <= a['offset'] <= part['length'], "文件或偏移无效")
                block_size = a.get('chunk', LEGACY_CHUNK)
                check(type(block_size) is int and LEGACY_CHUNK <= block_size <= CHUNK,
                      "客户端分块配置无效")
                path = self.item_path(row, part)
                check(not linked(path) and path.stat().st_size == part['length'], "原始文件已变更")
                with path.open('rb') as f:
                    f.seek(a['offset'])
                    return f.read(block_size)
            check(own and not row['external'], "仅所有者可操作")
            if op == 'publish':
                check(row['ready'] and type(a['visible']) is bool, "数据尚未完成")
                if a['visible']:
                    db.execute("""UPDATE dataset SET published=CURRENT_TIMESTAMP,signature=?
                                  WHERE id=? AND published IS NULL""", (user['label'],key))
                else:
                    db.execute("UPDATE dataset SET published=NULL WHERE id=?", (key,))
                return {}
            if op == 'finish':
                if not row['ready']:
                    with self.gate:
                        s = db.execute("SELECT COUNT(*),SUM(length) FROM item WHERE dataset=? AND done=1",
                                       (key,)).fetchone()
                        check(tuple(s) == (row['n'],row['total']), "未完成全部文件校验")
                        materialized = self.materialize(row, db)
                        db.execute("UPDATE dataset SET ready=1,materialized=? WHERE id=?",
                                   (materialized, key))
                        db.commit()
                return {}
            if op == 'delete':
                check(row['ready'], "数据尚未完成")
                with self.gate:
                    return self.delete_dataset(db, row)
            check(not row['ready'], "已完成的数据集不能改写")
            if op == "progress":
                idx = int(a["first"])
                rows = db.execute("""SELECT idx,length,digest,done FROM item WHERE dataset=?
                                AND idx>=? AND idx<? ORDER BY idx""", (key,idx,idx+1000))
                result = {}
                for x in rows:
                    f = self.objects / key / str(x['idx'])
                    offset = x["length"] if x['done'] else (f.stat().st_size if f.exists() else 0)
                    result[str(x["idx"])] = [offset, x['digest'], x['done']]
                return result
            if op == "push":
                idx = int(a['idx'])
                check(0 <= idx < row['n'], "序号无效")
                with self.locks[hash((key,idx)) % len(self.locks)]:
                    return self.append(db, row, idx, a, data)
            if op == "discard":
                with self.gate:
                    current = db.execute("SELECT ready FROM dataset WHERE id=?", (key,)).fetchone()
                    check(current and not current[0], "只能取消未完成的任务")
                    db.execute("DELETE FROM item WHERE dataset=?", (key,))
                    db.execute("DELETE FROM dataset WHERE id=?", (key,))
                    db.commit()
                    shutil.rmtree(self.objects / key, ignore_errors=True)
                    shutil.rmtree(self.dataset_root(row), ignore_errors=True)
                return {}
            raise Problem("未识别的请求")

    def append(self, db, row, idx, a, data):
        key = row['id']
        name, length, digest = relpath(a['name']), int(a['length']), a['digest']
        offset = int(a['offset'])
        remaining = length-offset
        valid_size = len(data) == 0 if remaining == 0 else 0 < len(data) <= min(CHUNK, remaining)
        check(0 <= offset <= length <= row['total'] and valid_size
              and re.fullmatch('[0-9a-f]{64}',digest), "分块信息不一致")
        target = self.objects / key / str(idx)
        check(not linked(target) and not linked(target.parent), "存储位置异常")
        with self.gate:
            current = db.execute("SELECT ready FROM dataset WHERE id=?", (key,)).fetchone()
            check(current and not current[0], "任务已结束")
            part = db.execute("SELECT * FROM item WHERE dataset=? AND idx=?", (key,idx)).fetchone()
            if part:
                check((part['name'],part['length'],part['digest']) == (name,length,digest),
                      "本地文件发生变化，请重新建立任务")
                if part['done']:
                    return {"next":length}
            else:
                check(offset == 0, "请从上次保存的位置重试")
                db.execute("INSERT INTO item VALUES(?,?,?,?,?,?,0)",
                           (key,idx,name,name.casefold(),length,digest))
                db.commit()
        pos = target.stat().st_size if target.exists() else 0
        if pos > offset and pos == offset + len(data) and pos < length:
            return {"next":pos}
        check(pos == offset or pos == offset + len(data) == length, "传输位置已改变，请重试")
        if pos == offset:
            check(shutil.disk_usage(self.objects).free > len(data)+16*1024**2, "数据盘可用空间不足")
            with target.open('ab') as stream:
                stream.write(data)
        pos = offset + len(data)
        if pos == length:
            if sha(target) != digest:
                target.unlink(missing_ok=True)
                raise Problem("服务端校验失败，请重试此任务")
            db.execute("UPDATE item SET done=1 WHERE dataset=? AND idx=?", (key,idx))
        return {"next":pos}

    def dataset_root(self, row):
        """A completed dataset has a readable name plus an immutable ID suffix."""
        folder = component(f"{row['name'][:200]}-{row['id'][:8]}")
        root = self.datasets / folder
        check(root.resolve().is_relative_to(self.datasets.resolve()), "数据集存储位置异常")
        return root

    def item_path(self, row, item):
        if row['external']:
            return safejoin(row['external'], item['name'])
        if row['materialized']:
            return safejoin(self.base.parent, row['materialized'] + '/' + item['name'])
        return self.objects / row['id'] / str(item['idx'])

    def materialize(self, row, db):
        """Move verified internal objects into a readable, original-path dataset directory."""
        root = self.dataset_root(row)
        check(not linked(root), "数据集存储位置异常")
        root.mkdir(parents=True, exist_ok=True)
        rows = db.execute("SELECT idx,name,length,digest FROM item WHERE dataset=? ORDER BY idx", (row['id'],))
        for item in rows:
            source = self.objects / row['id'] / str(item['idx'])
            destination = safejoin(root, item['name'])
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                check(destination.is_file() and not linked(destination) and
                      destination.stat().st_size == item['length'] and sha(destination) == item['digest'],
                      "正式数据集目录内容异常")
            else:
                check(source.is_file() and not linked(source), "上传文件缺失")
                source.replace(destination)
        temporary = self.objects / row['id']
        if temporary.exists():
            temporary.rmdir()
        return root.relative_to(self.base.parent).as_posix()

    def storage_root(self, row):
        if row['materialized']:
            return safejoin(self.base.parent, row['materialized'])
        return self.objects / row['id']

    def delete_dataset(self, db, row):
        """Hide a completed owned dataset and retain its bytes in server trash for 30 days."""
        source = self.storage_root(row)
        check(source.is_dir() and not linked(source), "数据集文件不存在或存储位置异常")
        deletion_id = uuid.uuid4().hex
        storage = f"trash/{deletion_id}"
        target = safejoin(self.base, storage)
        check(target.parent.resolve() == self.trash.resolve() and not target.exists(), "回收区位置异常")
        now = datetime.now(timezone.utc)
        db.execute("""INSERT INTO deletion_audit(
                   id,dataset,owner,name,n,total,was_published,deleted,purge_after,storage)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                   (deletion_id,row['id'],row['owner'],row['name'],row['n'],row['total'],
                    int(bool(row['published'])),now.isoformat(),(now+timedelta(days=30)).isoformat(),storage))
        source.replace(target)
        db.execute("DELETE FROM dataset_metadata WHERE dataset=?", (row['id'],))
        db.execute("DELETE FROM item WHERE dataset=?", (row['id'],))
        db.execute("DELETE FROM dataset WHERE id=?", (row['id'],))
        db.commit()
        return {'deletion_id': deletion_id, 'purge_after': (now+timedelta(days=30)).isoformat()}

    def cleanup_deleted(self):
        """Purge expired server-trash bytes after 30 days and audit rows after one year."""
        now = datetime.now(timezone.utc)
        with self.session() as db:
            rows = db.execute("SELECT id,storage FROM deletion_audit WHERE purged IS NULL AND purge_after<=?",
                              (now.isoformat(),)).fetchall()
            for row in rows:
                target = safejoin(self.base, row['storage'])
                check(target.parent.resolve() == self.trash.resolve(), "回收区位置异常")
                if target.exists():
                    shutil.rmtree(target)
                db.execute("UPDATE deletion_audit SET purged=? WHERE id=?", (now.isoformat(), row['id']))
            cutoff = (now - timedelta(days=365)).isoformat()
            db.execute("DELETE FROM deletion_audit WHERE deleted<?", (cutoff,))

    def verify_integrity(self, deep=False, limit=200):
        """Report completed-data/index mismatches without changing either side.

        A normal pass is intentionally inexpensive: it checks the indexed file
        names, counts and lengths.  A deep pass also recomputes SHA-256 hashes.
        """
        check(type(deep) is bool and type(limit) is int and 1 <= limit <= 5000,
              "检查参数无效")
        with self.gate:
            with self.session() as db:
                datasets = [dict(row) for row in db.execute("""SELECT id,name,n,total,external,materialized
                    FROM dataset WHERE ready=1 ORDER BY created,id""")]
                entries = [dict(row) for row in db.execute("""SELECT dataset,idx,name,length,digest
                    FROM item ORDER BY dataset,idx""")]

            grouped = {row['id']: [] for row in datasets}
            for entry in entries:
                if entry['dataset'] in grouped:
                    grouped[entry['dataset']].append(entry)
            problems, issue_count = [], 0
            checked_files = 0

            def issue(row, code, path=''):
                nonlocal issue_count
                issue_count += 1
                if len(problems) < limit:
                    problems.append({
                        'dataset_id': row.get('id', ''),
                        'dataset_name': row.get('name', ''),
                        'code': code,
                        'path': str(path),
                    })

            expected_roots = set()
            for row in datasets:
                records = grouped[row['id']]
                if len(records) != row['n'] or sum(item['length'] for item in records) != row['total']:
                    issue(row, 'index_count_mismatch')
                if row['materialized']:
                    try:
                        stored = Path(row['materialized'])
                        check(len(stored.parts) == 2 and stored.parts[0] == 'datasets',
                              "正式目录索引异常")
                        expected_roots.add(stored.parts[1])
                    except Problem:
                        issue(row, 'storage_path_invalid', row['materialized'])
                expected = set()
                for item in records:
                    try:
                        path = self.item_path(row, item)
                    except (OSError, Problem, ValueError):
                        issue(row, 'storage_path_invalid', item['name'])
                        continue
                    expected.add(item['name'] if row['materialized'] or row['external'] else str(item['idx']))
                    checked_files += 1
                    if not path.is_file() or linked(path):
                        issue(row, 'file_missing', item['name'])
                    elif path.stat().st_size != item['length']:
                        issue(row, 'size_mismatch', item['name'])
                    elif deep and sha(path) != item['digest']:
                        issue(row, 'digest_mismatch', item['name'])

                if not row['external']:
                    try:
                        root = self.storage_root(row)
                        actual = {name for name, _ in files(root)}
                    except (OSError, Problem, ValueError):
                        issue(row, 'dataset_directory_missing')
                    else:
                        for name in actual - expected:
                            issue(row, 'unindexed_file', name)

            if self.datasets.exists():
                for path in self.datasets.iterdir():
                    if path.name not in expected_roots:
                        issue({}, 'unindexed_dataset_directory', path.name)
            return {
                'deep': deep,
                'checked_datasets': len(datasets),
                'checked_files': checked_files,
                'issue_count': issue_count,
                'problems': problems,
                'truncated': issue_count > len(problems),
            }

    def listing(self, db, me, a):
        public = bool(a.get('public'))
        parent, q = int(a.get('folder',0)), a.get("q","").strip().casefold()
        folders = [] if public else [dict(x) for x in db.execute(
            "SELECT id,parent,name FROM folder WHERE owner=? ORDER BY name",(me,))]
        parts = {f["id"]: f for f in folders}
        where = "d.published IS NOT NULL" if public else "d.owner=?"
        args = [] if public else [me]
        if not public and not q:
            where += " AND d.folder=?"
            args.append(parent)
        sql = """SELECT d.id,d.name,d.note,d.folder,d.owner,d.n,d.total,d.published,d.created,
                  COALESCE(d.signature,p.label) author,
                  m.source_type,m.project,m.capture_run,m.sensor_name,m.sensor_type,
                  m.calibration_path,m.ground_truth_path
                  FROM dataset d JOIN person p ON p.id=d.owner
                  LEFT JOIN dataset_metadata m ON m.dataset=d.id
                  WHERE d.ready=1 AND """ + where + " ORDER BY COALESCE(d.published,d.created) DESC,d.rowid DESC"
        result = []
        for entry in db.execute(sql,args):
            r = dict(entry)
            r['mine'] = me == r['owner']
            r['author'] += f" · {r['owner']:03d}"
            if r['source_type']:
                r['metadata'] = {name: r.pop(name) for name in (
                    'source_type', 'project', 'capture_run', 'sensor_name', 'sensor_type',
                    'calibration_path', 'ground_truth_path',
                )}
            else:
                for name in ('source_type', 'project', 'capture_run', 'sensor_name', 'sensor_type',
                             'calibration_path', 'ground_truth_path'):
                    r.pop(name)
                r['metadata'] = None
            r["path"] = ""
            if not public:
                i = r["folder"]
                while i in parts:
                    r["path"] = parts[i]["name"] + "/" + r["path"]
                    i = parts[i]["parent"]
            else:
                r["folder"] = 0
            if not q or q in " ".join((r['name'],r['path'],r['author'],r['note'])).casefold():
                result.append(r)
        return {"rows":result,"folders":folders,"uid":me}

    def index_local(self, root, progress=lambda s: None):
        """Administrator explicitly imports one existing folder as a public read-only snapshot."""
        root = Path(root).resolve()
        check(root.name and not str(root).startswith("\\\\") and all(
              not root.is_relative_to(p) and not p.is_relative_to(root)
              for p in [self.base, *self.protected]), "请选择数据柜存储目录和配置目录以外的本机资料子目录")
        component(display(root.name))
        key = uuid.uuid4().hex
        rows, total = [], 0
        for i, (name,p) in enumerate(files(root)):
            if i % 100 == 0:
                progress(f"正在登记第 {i+1} 个文件")
            length = p.stat().st_size
            rows.append((key,i,name,name.casefold(),length,sha(p),1))
            total += length
        check(rows, "目录为空")
        with self.session() as db:
            db.execute("INSERT OR IGNORE INTO person VALUES(0,'local','服务器资料')")
            db.execute("""INSERT INTO dataset(id,owner,folder,name,note,n,total,ready,published,signature,external)
                        VALUES(?,0,0,?,'管理员登记的只读目录',?,?,1,CURRENT_TIMESTAMP,'服务器资料',?)""",
                       (key,root.name,len(rows),total,str(root)))
            db.executemany("INSERT INTO item VALUES(?,?,?,?,?,?,?)",rows)
        return key

    def registered(self):
        with self.session() as db:
            return [dict(row) for row in db.execute(
                "SELECT id,name,external FROM dataset WHERE owner=0 AND external IS NOT NULL ORDER BY name")]

    def unregister(self, key):
        """Only remove the catalog entry. An external folder is never modified."""
        with self.session() as db:
            deleted = db.execute("DELETE FROM dataset WHERE id=? AND owner=0 AND external IS NOT NULL", (key,))
            check(deleted.rowcount == 1, "该目录未登记")
            db.execute("DELETE FROM item WHERE dataset=?", (key,))
