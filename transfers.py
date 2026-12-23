"""Persistent transfer queue. Each transfer has a stable dataset ID and local manifest."""
from concurrent.futures import ThreadPoolExecutor
import threading
import time
import uuid
from pathlib import Path
from queue import Queue

from common import Problem, check, files, linked, read_json, safejoin, save_json, sha
from network import NetworkFailure

class Paused(Exception):
    pass


def manifest(api, key):
    items=[]
    while True:
        batch=api.call('items',id=key,first=len(items))['files']
        items.extend(batch)
        if len(batch)<1000:
            return items


def parallel(items, worker, stop):
    """Bound futures and allow one transfer to pause without orphaned writers."""
    iterator=iter(items)
    def run():
        for item in iterator:
            if stop.is_set():
                return
            try:
                worker(item)
            except Exception:
                stop.set()
                raise
    with ThreadPoolExecutor(max_workers=4) as executor:
        tasks=[executor.submit(run) for _ in range(4)]
        errors=[task.exception() for task in tasks if task.exception()]
    if errors:
        raise next((e for e in errors if not isinstance(e,Paused)),errors[0])


def upload(api, job, cache, stop, update):
    source = Path(job['source'])
    key=job['id']
    block_size=api.chunk
    def active():
        if stop.is_set():
            raise Paused()
    update(0,0,'扫描文件')
    index=[]
    single=job.get("single",False)
    if single:
        check(source.is_file() and not linked(source), "请选择有效文件，不能上传快捷链接")
    for name,p in ([(source.name,source)] if single else files(source)):
        active()
        st=p.stat()
        index.append([name,st.st_size,st.st_mtime_ns])
    check(index,"文件夹中没有可上传的文件")
    if cache.exists():
        check(read_json(cache)==index,"原文件已更改，请取消后重新上传")
    else:
        save_json(cache,index)
    total=sum(x[1] for x in index)
    job["total"]=total
    state=api.call('start',id=key,count=len(index),total=total,name=job['name'],
                   folder=job['folder'],note=job['note'],metadata=job.get('metadata'))
    if state['ready']:
        return
    update(0,total,"正在上传")
    def send(item):
        i,(name,length,mtime)=item
        active()
        offset,expected,done=progress.get(str(i),(0,None,False))
        if done:
            update(length,total,None)
            return
        path=safejoin(source.parent if single else source,name)
        digest=sha(path,active)
        check(not expected or expected==digest,"原文件内容变化，请取消后重新上传")
        update(offset,total,None)
        with path.open('rb') as f:
            f.seek(offset)
            while True:
                active()
                blob=f.read(block_size)
                check(len(blob)==min(block_size,length-offset), "文件读取不完整")
                check(path.stat().st_mtime_ns==mtime, "上传期间原文件已修改")
                ans=api.call("push",blob,id=key,idx=i,name=name,length=length,offset=offset,digest=digest)
                check(ans['next']==offset+len(blob),"服务端分块位置不一致")
                offset=ans["next"]
                update(len(blob),total,None)
                if offset==length:
                    return
    for start in range(0,len(index),1000):
        active()
        progress=api.call("progress",id=key,first=start)
        parallel(enumerate(index[start:start+1000],start),send,stop)
    active()
    update(0,total,"确认完整性")
    api.call("finish",id=key)


def download(api,job,cache,stop,update):
    key,root=job['id'],Path(job["dest"])
    block_size=api.chunk
    def active():
        if stop.is_set():
            raise Paused()
    update(0,0,"获取清单")
    contents=manifest(api,key)
    chosen=job.get("selected")
    if chosen:
        contents=[f for f in contents if f['name'].split('/')[0] in chosen]
    check(contents,"没有符合条件的文件")
    total=sum(x['length'] for x in contents)
    job["total"]=total
    root.mkdir(parents=True,exist_ok=True)
    update(0,total,"正在下载")
    def get(entry):
        active()
        final=safejoin(root,entry["name"])
        final.parent.mkdir(parents=True,exist_ok=True)
        if final.exists():
            check(final.is_file() and sha(final,active)==entry["digest"],
                  "目标文件已存在且内容不同，请另选空目录")
            update(entry['length'],total,None)
            return
        part=safejoin(root,f".partial-{job['task']}-{entry['idx']}")
        offset=part.stat().st_size if part.exists() else 0
        check(offset<=entry['length'],"临时文件大小异常")
        update(offset,total,None)
        with part.open("ab") as f:
            while offset < entry["length"]:
                active()
                block=api.call('read',id=key,idx=entry['idx'],offset=offset)
                check(len(block)==min(block_size,entry["length"]-offset), "下载内容不完整")
                f.write(block)
                offset+=len(block)
                update(len(block),total,None)
        if sha(part,active)!=entry["digest"]:
            part.unlink()
            raise Problem("下载校验失败，请重试")
        check(not final.exists(),"下载目标已存在")
        part.rename(final)
    parallel(contents,get,stop)


class Transfers:
    def __init__(self,api,folder,notify):
        self.api,self.folder,self.notify=api,folder,notify
        self.queue=Queue()
        self.lock=threading.RLock()
        self.jobs=read_json(folder/"tasks.json",[])
        self.current=None
        self.ended=False
        for j in self.jobs:
            if j['state'] not in ('完成','取消','失败'):
                j.update(state="暂停",message="可继续未完成的任务")
        threading.Thread(target=self.worker,daemon=True).start()

    def save(self):
        with self.lock:
            save_json(self.folder/"tasks.json",self.jobs)

    def add(self,kind,**data):
        j=dict(task=uuid.uuid4().hex,kind=kind,state='排队',moved=0,total=0,message='',**data)
        if kind=='upload':
            j['id']=j['task']
        with self.lock:
            self.jobs.insert(0,j)
            self.save()
        self.queue.put(j)
        return j

    def pause(self,j):
        with self.lock:
            if j is self.current:
                j['state']='暂停中'
                self.stop.set()
            elif j['state']=='排队':
                j['state']='暂停'
            self.save()

    def resume(self,j):
        if j['state'] in ("暂停","失败") and self.current is not j:
            j.update(state='排队',message='')
            self.save()
            self.queue.put(j)

    def cancel(self,j):
        with self.lock:
            check(j['state'] in ('暂停','失败') and self.current is not j,"请先暂停任务")
            previous=j['state']
            j['state']='取消中'
        try:
            if j['kind']=='upload':
                try:
                    self.api.call('discard',id=j['id'])
                except Problem as e:
                    if str(e)!="数据集不存在或无访问权限":
                        raise
            self.cache(j).unlink(missing_ok=True)
            j.update(state='取消',message='已保留本地文件')
        except Exception:
            j['state']=previous
            raise
        finally:
            self.save()

    def remove(self, j):
        """Forget a terminal transfer locally without changing any server data."""
        with self.lock:
            check(j is not self.current and j['state'] in ('完成', '取消', '失败'),
                  "只能移除已完成、已取消或失败的任务记录")
            self.jobs.remove(j)
            self.cache(j).unlink(missing_ok=True)
            self.save()
        self.notify()

    def cache(self,j):
        return self.folder/(j['task']+'.json')

    def worker(self):
        while not self.ended:
            job=self.queue.get()
            if job is None or self.ended:
                return
            with self.lock:
                if job["state"]!="排队":
                    continue
                self.current=job
                self.stop=threading.Event()
                job.update(state="准备",message="")
            try:
                self.run_job(job)
            except Paused:
                job.update(state="暂停",message="可继续传输")
            except Exception as e:
                job.update(state="失败",message=str(e))
            else:
                job.update(state='完成',message='校验通过',moved=job['total'])
                self.cache(job).unlink(missing_ok=True)
            finally:
                with self.lock:
                    self.current=None
                    job["speed"]=0
                    self.save()
                self.notify()

    def run_job(self,j):
        for retry in range(5):
            last=time.monotonic()
            running=0
            j.update(moved=0,speed=0,message='')
            def update(amount,total,state):
                nonlocal last,running
                with self.lock:
                    if state and not self.stop.is_set():
                        j["state"]=state
                    j["total"]=total
                    j["moved"]+=amount
                    running+=amount
                    now=time.monotonic()
                    if now-last>=0.5:
                        j['speed']=int(running/(now-last))
                        last,running=now,0
            try:
                action=upload if j['kind']=='upload' else download
                action(self.api,j,self.cache(j),self.stop,update)
                return
            except NetworkFailure:
                if retry==4:
                    raise
                with self.lock:
                    if j['state']=='暂停中' or self.ended:
                        raise Paused()
                    self.stop.clear()
                    j.update(state="等待重连",message=f"自动重试 {retry+1}/4",speed=0)
                if self.stop.wait(2**retry * 2):
                    raise Paused()

    def shutdown(self):
        self.ended=True
        with self.lock:
            if self.current:
                self.pause(self.current)
        self.queue.put(None)
