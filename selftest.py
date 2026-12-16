"""Offline smoke test packaged alongside the GUI. Does not use any existing profiles."""
import json
import os
import tempfile
import time
from pathlib import Path


from common import CHUNK, check, save_json, sha


def verify(report):
    result=Path(report)
    steps=[]
    def record(label):
        steps.append(label)
        save_json(result,{"steps":steps})
    try:
        from client import Cabinet, preview
        from host import Host
        from network import API, device_secret
        from service import Service
        from transfers import manifest, download
        from PIL import Image, ImageTk
        import threading
        import tkinter as tk
        with tempfile.TemporaryDirectory() as work:
            folder=Path(work)
            data=folder/'dataset'
            data.mkdir()
            (data/'cloud.pcd').write_bytes(os.urandom(CHUNK+19))
            Image.new("RGB",(25,25),"#1659ed").save(data/'1.png')
            for n in range(24):
                (data/f'{n:02}.txt').write_text('测试文件',encoding='utf-8')
            host=Host(folder)
            host.withdraw()
            host.update_idletasks()
            host.destroy()
            record('host_ui')
            server=Service(folder/'disk',folder/'cert','127.0.0.1',0,lambda _:None).start()
            gui=None
            try:
                save_json(folder/'client'/'settings.json',dict(host='127.0.0.1',port=server.port,
                                                           pin=server.fingerprint,auto=True))
                gui=Cabinet(folder)
                gui.withdraw()
                errors=[]
                gui.alert=lambda e:errors.append(str(e))
                gui.report_callback_exception=lambda k,e,t:errors.append(str(e))
                def wait(condition):
                    deadline=time.time()+20
                    while not condition():
                        if errors:
                            raise RuntimeError(str(errors))
                        check(time.time()<deadline,'UI timeout: '+str(steps))
                        gui.update()
                        time.sleep(.025)
                    gui.update()
                wait(lambda:gui.api is not None)
                gui.active_label.set("小林")
                gui.enter()
                wait(lambda:hasattr(gui,'rows'))
                record('connect_and_identify')
                task=gui.jobs.add('upload',source=str(data),name='样本',note='',folder=0)
                gui.goto("tasks")
                wait(lambda:task['state'] in ('完成','失败'))
                check(task['state']=="完成",task['message'])
                record('upload')
                gui.goto("private")
                wait(lambda:task['id'] in gui.rows)
                gui.griddata.selection_set(task['id'])
                gui.update()
                other=API('127.0.0.1',server.port,server.fingerprint,device_secret(folder/'b'))
                other.call('identify',label='小林')
                check(not other.call('list',public=True)['rows'],'private visibility')
                gui.api.call('publish',id=task['id'],visible=True)
                check(len(other.call('list',public=True)['rows'])==1,'public visibility')
                record('publish')
                items=manifest(other,task['id'])
                sample=next(it for it in items if it['name']=='1.png')
                img=preview(other,task['id'],sample)
                photo=ImageTk.PhotoImage(img,master=gui)
                check(photo.width()==25,'preview')
                del photo
                dest=folder/'out'
                download(other,dict(id=task['id'],task='test',dest=str(dest)),None,threading.Event(),lambda *_:None)
                check(all(sha(dest/p.name)==sha(p) for p in data.iterdir()),'content mismatch')
                other.close()
                gui.api.close()
                check(not errors,str(errors))
                record('preview_download_sha256')
            finally:
                if gui:
                    gui.exit_app()
                server.stop()
            record('passed')
    except Exception as e:
        import traceback
        save_json(result,{"steps":steps,"error":traceback.format_exc()})
        raise
