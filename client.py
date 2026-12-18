import hashlib
import io
import os
import tkinter as tk
from datetime import datetime, timezone
from pathlib import Path
from tkinter import ttk, filedialog, messagebox, simpledialog

from common import DEFAULT, HOME, PORT, CHUNK, Problem, check, component, display, relpath, read_json, save_json, size
from network import API, device_secret
from transfers import Transfers, manifest
from widgets import (BLUE, BG, DANGER, FONT, GREEN, INK, LINE, MUTED, NAV, WHITE, Window,
                     button, dialog, entry, logo, panel, rule, table, text)


def clear(frame):
    for child in frame.winfo_children():
        child.destroy()


def scroll_dialog(parent, title, width, height):
    """A sheet with scrolling form content and a permanently visible action area."""
    d = tk.Toplevel(parent, bg=WHITE)
    d.title(title)
    d.minsize(min(width, 480), min(height, 500))
    d.geometry(f"{min(width, parent.winfo_screenwidth()-32)}x{min(height, parent.winfo_screenheight()-80)}")
    d.transient(parent)
    d.grab_set()
    x = max(0, parent.winfo_rootx() + (parent.winfo_width() - d.winfo_reqwidth()) // 2)
    y = max(0, parent.winfo_rooty() + (parent.winfo_height() - d.winfo_reqheight()) // 2)
    d.geometry(f"+{x}+{y}")
    outer = panel(d)
    outer.pack(fill="both", expand=True)
    footer = panel(outer, WHITE)
    footer.pack(side="bottom", fill="x", padx=25, pady=(10, 18))
    rule(footer)
    shell = panel(outer, WHITE)
    shell.pack(fill="both", expand=True)
    canvas = tk.Canvas(shell, bg=WHITE, highlightthickness=0, bd=0)
    bar = ttk.Scrollbar(shell, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=bar.set)
    bar.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)
    content = panel(canvas, WHITE)
    content_id = canvas.create_window((0, 0), window=content, anchor="nw")
    content.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.bind("<Configure>", lambda event: canvas.itemconfigure(content_id, width=event.width))
    def wheel(event):
        canvas.yview_scroll(-int(event.delta / 120), "units")
    for widget in (canvas, content):
        widget.bind("<MouseWheel>", wheel)
    d.bind("<Escape>", lambda _: d.destroy())
    return d, content, footer


def local_time(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc).astimezone().strftime('%m-%d  %H:%M')


def task_location(job):
    path = Path(job.get('dest') or job['source'])
    return path.parent if job.get('single') else path


def task_capabilities(job, current):
    """Return the actions that are meaningful for one transfer's current state."""
    if job is None:
        return {'暂停': False, '继续 / 重试': False, '打开位置': False, '取消任务': False}
    active = job is current
    state = job['state']
    return {
        '暂停': state == '排队' or (active and state != '暂停中'),
        '继续 / 重试': state in ('暂停', '失败') and not active,
        '打开位置': task_location(job).is_dir(),
        '取消任务': state in ('暂停', '失败') and not active,
        '移除记录': state in ('完成', '取消', '失败') and not active,
    }


def preview(api,key,info):
    from PIL import Image, ImageOps
    raw=b''.join(api.call('read',id=key,idx=info['idx'],offset=i)
                 for i in range(0,info['length'],CHUNK))
    check(hashlib.sha256(raw).hexdigest()==info['digest'],"图片校验失败")
    with Image.open(io.BytesIO(raw),formats=('JPEG','PNG','WEBP','BMP')) as im:
        check(im.width*im.height<32000000,"图片过大，请下载后查看")
        im.thumbnail((620,400))
        return ImageOps.exif_transpose(im).convert("RGB")


class Cabinet(Window):
    def __init__(self,home=HOME):
        super().__init__('数据柜',1270,810,1000,630)
        self.home=Path(home)/'client'
        self.config_file=self.home/'settings.json'
        self.settings=read_json(self.config_file,dict(host=DEFAULT,port=PORT,pin='',auto=True))
        self.api=self.jobs=None
        self.mode="private"
        self.folder=0
        self.generation=0
        self.attempt=0
        self.session=0
        self.protocol("WM_DELETE_WINDOW",self.exit_app)
        self.welcome()
        self.after(500,self.tick)

    def welcome(self):
        self.session+=1
        self.generation+=1
        clear(self)
        self.active_label=tk.StringVar()
        self.configure(bg=BG)
        row=panel(self,WHITE)
        row.pack(fill="x")
        logo(row).pack(side='left',padx=(24,10),pady=12)
        text(row,'数据柜',22,bold=True).pack(side='left')
        button(row,"服务器设置",self.connection,flat=True).pack(side="right",padx=20)
        rule(self)
        self.status=text(self,'●  等待连接',15,MUTED)
        self.status.pack(anchor='w',padx=26,pady=16)
        f=panel(self)
        f.place(relx=.5,rely=.52,anchor="center",width=435)
        logo(f,True).pack(pady=(0,12))
        text(f,"设置个人标识",32,bold=True).pack()
        text(f,"发布数据集时，团队成员会看到这个名字",16,MUTED).pack(pady=(8,28))
        self.namebox=entry(f,self.active_label)
        self.namebox.pack(fill="x",ipady=12)
        self.namebox.bind("<Return>",lambda e:self.enter())
        self.enterbtn=button(f,"进入数据柜",self.enter,True,pady=12)
        self.enterbtn.pack(fill="x",pady=14)
        text(f,"本机会记住此标识，可在设置中修改",14,MUTED).pack()
        self.info=text(f,'',14,DANGER,justify="left",wraplength=430)
        self.info.pack(pady=8)
        self.namebox.focus_set()
        if self.settings.get('auto',True):
            self.reconnect()
        else:
            self.enterbtn.configure(text="连接服务器")

    def reconnect(self):
        self.attempt+=1
        attempt=self.attempt
        cfg=self.settings.copy()
        self.status.config(text="●  正在连接   "+cfg['host'],fg=MUTED)
        self.enterbtn.config(state="disabled")
        def test():
            api=API(cfg['host'],cfg['port'],cfg['pin'])
            api.call('info')
            return api
        def ok(api):
            if attempt!=self.attempt:
                return
            self.enterbtn.config(state="normal",text='进入数据柜')
            self.status.config(text="●  已连接到团队服务器",fg=GREEN)
            self.api=api
            self.info.config(text="")
            if not cfg['pin']:
                self.info.config(text="请与服务端核对首次连接指纹前 16 位\n"+api.pin[:16].upper(),fg=MUTED)
            self.profile=self.home/api.pin
            self.api.token=device_secret(self.profile)
            old=read_json(self.profile/'display.json')
            if old:
                self.active_label.set(old['label'])
                if cfg["pin"]:
                    self.enter()
        def bad(e):
            if attempt==self.attempt:
                self.status.config(text="●  未连接",fg=DANGER)
                self.enterbtn.config(state="normal",text="重新连接")
                self.info.config(text=str(e)+"。可在右上角修改服务器设置。",fg=DANGER)
        self.run_async(test,ok,bad)

    def enter(self):
        if self.enterbtn.cget("state")=="disabled":
            return
        if self.api is None:
            return self.reconnect()
        label=self.active_label.get().strip()
        if not label:
            return self.namebox.focus_set()
        if not self.settings['pin']:
            if not self.confirm(self.api,self):
                return
            self.settings['pin']=self.api.pin
            save_json(self.config_file,self.settings)
        self.enterbtn.config(state="disabled")
        active=self.api
        def success(user):
            if active is not self.api:
                return
            self.label=user["label"]
            self.uid=user["id"]
            save_json(self.profile/'display.json',user)
            session=self.session
            self.jobs=Transfers(active,self.profile,lambda:self.events.put(
                lambda: self.completed() if session==self.session else None))
            self.shell()
        def failure(e):
            if active is not self.api:
                return
            self.enterbtn.config(state='normal',text='重新连接')
            self.info.config(text=str(e),fg=DANGER)
            self.api=None
        self.run_async(lambda:active.call('identify',label=label),success,failure)

    def confirm(self,api,parent):
        fp=api.pin.upper()
        return messagebox.askyesno("确认团队服务器",f"{api.host}:{api.port}\n\n请核对服务端窗口中的指纹\n"+
                '\n'.join(' '.join(fp[i:i+8] for i in range(j,j+32,8)) for j in (0,32))+
                "\n\n一致后选择「是」，以后将自动验证该服务器。",parent=parent,default="no")

    def connection(self):
        win,f=dialog(self,"服务器设置",510,430)
        host=tk.StringVar(value=self.settings['host'])
        port=tk.StringVar(value=str(self.settings['port']))
        auto=tk.BooleanVar(value=self.settings.get('auto',True))
        text(f,"服务器地址",14,MUTED).pack(anchor='w')
        entry(f,host).pack(fill='x',ipady=8,pady=5)
        text(f,"HTTPS 端口",14,MUTED).pack(anchor='w',pady=(6,0))
        entry(f,port).pack(fill='x',ipady=8,pady=5)
        tk.Checkbutton(f,text="启动时自动连接",bg=WHITE,variable=auto,
                       font=(FONT,-14),fg=INK).pack(anchor="w",pady=6)
        result=text(f,'',14,MUTED,wraplength=450,justify="left")
        result.pack(anchor='w',pady=4)
        foot=panel(f)
        foot.pack(side='bottom',fill='x')
        def defaults():
            host.set(DEFAULT)
            port.set(str(PORT))
            auto.set(True)
        def probe(save):
            name,p=host.get().strip(),port.get().strip()
            result.config(text="正在验证服务…",fg=MUTED)
            def work():
                api=API(name,p)
                api.call("info")
                api.close()
                return api
            def ok(api):
                if not win.winfo_exists() or (name,p)!=(host.get().strip(),port.get().strip()):
                    return
                result.config(text="连接成功    指纹 "+api.pin[:16].upper(),fg=GREEN)
                if not save:
                    return
                if self.jobs and (self.jobs.current or any(j['state']=='排队' for j in self.jobs.jobs)):
                    return result.config(text="请先暂停排队和传输中的任务",fg=DANGER)
                if self.settings["pin"]!=api.pin and not self.confirm(api,win):
                    return
                self.settings=dict(host=name,port=int(p),pin=api.pin,auto=auto.get())
                save_json(self.config_file,self.settings)
                self.attempt+=1
                if self.jobs:
                    self.jobs.shutdown()
                self.api=self.jobs=None
                self.folder=0
                self.welcome()
                if not self.settings["auto"]:
                    self.reconnect()
            self.run_async(work,ok,lambda e:result.config(text=str(e),fg=DANGER))
        button(foot,"恢复默认",defaults,flat=True).pack(side='left')
        button(foot,"保存并重连",lambda:probe(True),True).pack(side='right')
        button(foot,"测试连接",lambda:probe(False)).pack(side="right",padx=8)

    def rename_self(self):
        value=simpledialog.askstring("个人标识","修改发布署名，历史记录保留原名。",initialvalue=self.label,parent=self)
        if value and value.strip():
            def done(user):
                self.label=user["label"]
                save_json(self.profile/'display.json',user)
                self.avatar.config(text=f"●  {self.label} · {self.uid:03d}")
                self.reload()
            self.run_async(lambda:self.api.call('identify',label=value),done)

    def shell(self):
        self.generation+=1
        clear(self)
        self.config(bg=WHITE)
        top=panel(self)
        top.pack(fill="x",padx=16,pady=12)
        logo(top).pack(side="left")
        text(top,"数据柜",23,bold=True).pack(side="left",padx=(8,42))
        self.avatar=button(top,f"●  {self.label} · {self.uid:03d}",self.rename_self,flat=True)
        self.avatar.pack(side='right')
        self.term=tk.StringVar()
        self.search=entry(top,self.term,width=28)
        self.search.pack(side='left',ipady=7)
        self.search.bind('<Return>',lambda e:self.reload())
        button(top,"搜索",self.reload).pack(side="left",padx=6)
        button(top,"清除",self.reset_search,flat=True).pack(side="left")
        rule(self)
        left=panel(self,NAV,width=198)
        left.pack(side="left",fill="y")
        left.pack_propagate(False)
        s=panel(left,WHITE)
        s.pack(fill='x',padx=14,pady=18)
        text(s,'团队服务器',16,bold=True).pack(anchor='w',padx=13,pady=(10,0))
        self.badge=text(s,"●  已连接",14,GREEN)
        self.badge.pack(anchor='w',padx=13,pady=(4,9))
        self.nav={}
        for tag,title in [('private','个人空间'),('public','公共空间'),('tasks','传输中心')]:
            opt=button(left,title,lambda t=tag:self.goto(t),anchor="w",pady=11)
            opt.pack(padx=10,pady=2,fill="x")
            self.nav[tag]=opt
        button(left,"服务器设置",self.connection,flat=True).pack(side="bottom",fill="x",pady=(0,12))
        button(left,"修改个人标识",self.rename_self,flat=True).pack(side="bottom",fill="x")
        self.tip=text(left,"按名称或发布者搜索\n双击文件夹进入",13,MUTED,justify='left')
        self.tip.pack(padx=15,pady=22,anchor="w")
        self.work=panel(self)
        self.work.pack(fill="both",expand=True)
        self.goto("private")

    def goto(self,mode):
        self.mode=mode
        self.term.set("")
        if mode=='private':
            self.folder=0
        for tag,b in self.nav.items():
            b.configure(bg=BLUE if tag==mode else NAV,fg=WHITE if tag==mode else INK)
        self.reload()

    def reset_search(self):
        self.term.set('')
        self.reload()

    def reload(self):
        self.generation+=1
        generation=self.generation
        clear(self.work)
        if self.mode=="tasks":
            return self.task_page()
        q=self.term.get().strip()
        public=self.mode=='public'
        row=panel(self.work)
        row.pack(fill="x",padx=17,pady=16)
        button(row,"刷新",self.reload).pack(side="right")
        if not public:
            button(row,"上传文件夹",self.upload_box,True).pack(side='right',padx=7)
            button(row,"上传文件",lambda:self.upload_box(True)).pack(side="right",padx=(6,0))
            button(row,"新建文件夹",self.new_folder).pack(side='right')
            if self.folder:
                button(row,"‹ 上级",self.up,flat=True,padx=6).pack(side="left")
        self.heading=text(row,"公共空间" if public else "个人空间",20,bold=True,anchor="w")
        self.heading.pack(side="left",fill='x',expand=True)
        rule(self.work)
        self.status=text(self.work,"正在加载…",14,MUTED,anchor="w")
        self.status.pack(side="bottom",fill='x',padx=19,pady=9)
        self.detail=panel(self.work,BG,width=265)
        self.detail.pack(side='right',fill='y')
        self.detail.pack_propagate(False)
        text(self.detail,"选择数据集查看详情",15,MUTED).pack(pady=65)
        self.griddata=table(self.work,[('数据集名称',215),('发布者' if public else '可见范围',125),
                                     ('大小',94),('日期',76)])
        self.griddata.bind("<<TreeviewSelect>>",self.select)
        self.griddata.bind("<Double-1>",self.open_selected)
        self.griddata.bind("<Return>",self.open_selected)
        def done(data):
            if generation!=self.generation:
                return
            self.badge.config(text='●  已连接',fg=GREEN)
            self.folders={r['id']:r for r in data["folders"]}
            if not public and self.folder in self.folders:
                self.heading.config(text="个人空间  /  "+self.folders[self.folder]['name'])
            for item in self.folders.values():
                if (q and q.casefold() in item['name'].casefold()) or (not q and item['parent']==self.folder):
                    self.griddata.insert('','end',iid='f:'+str(item['id']),values=('▸  '+item['name'],'文件夹','',''))
            self.rows={r['id']:r for r in data["rows"]}
            for key,r in self.rows.items():
                vis=r['author'] if public else ("已发布" if r['published'] else "仅自己")
                self.griddata.insert('','end',iid=key,values=(r['name'],vis,size(r['total']),
                                              local_time(r['published'] or r['created'])[:5]))
            count=len(self.rows)
            hint=f"共 {count} 个数据集" if count else "暂无匹配的数据集" if q else (
                "还没有发布的数据集" if public else "选择「上传文件夹」或「上传文件」添加数据集")
            self.status.config(text=hint)
        def fail(e):
            if generation==self.generation:
                self.status.config(text=str(e)+"   ·   点击刷新重试",fg=DANGER)
                self.badge.config(text="●  连接异常",fg=DANGER)
        api,folder=self.api,self.folder
        self.run_async(lambda:api.call("list",public=public,q=q,folder=folder),done,fail)

    def up(self):
        self.folder=getattr(self,'folders',{}).get(self.folder,{}).get('parent',0)
        self.reset_search()

    def new_folder(self):
        val=simpledialog.askstring("新建文件夹","请输入文件夹名称",parent=self)
        if val:
            folder=self.folder
            self.run_async(lambda:self.api.call('folder',folder=folder,name=val),lambda _:self.reset_search())

    def open_selected(self,event):
        ids=self.griddata.selection()
        if ids and ids[0].startswith('f:'):
            self.folder=int(ids[0][2:])
            self.reset_search()
        elif ids and ids[0] in self.rows:
            self.choose(self.rows[ids[0]])


    def select(self,event):
        ids=self.griddata.selection()
        if not ids:
            return
        clear(self.detail)
        f=panel(self.detail)
        f.pack(fill="both",expand=True,padx=15,pady=14)
        key=ids[0]
        if key.startswith("f:"):
            text(f,"双击打开文件夹",16,MUTED).pack(pady=25)
            return
        r=self.rows[key]
        text(f,"数据集详情",18,bold=True).pack(anchor="w",pady=(0,12))
        text(f,r['name'][:65],17,bold=True,wraplength=230,justify='left').pack(anchor='w')
        text(f,"发布者   "+r['author'] if r['published'] else "仅自己可见",14,BLUE,
             wraplength=230).pack(anchor="w",pady=6)
        for tag,val in [('总大小',size(r['total'])),('文件数',f"{r['n']:,}"),
                        ('发布日期' if r['published'] else '上传日期',local_time(r['published'] or r['created']))]:
            line=panel(f)
            line.pack(fill="x",pady=4)
            text(line,tag,14,MUTED).pack(side='left')
            text(line,val,14).pack(side="right")
        metadata = r.get('metadata')
        if metadata:
            source = {'simulation': '仿真', 'real': '真实'}[metadata['source_type']]
            sensor = {'rgb': 'RGB 相机', 'depth': '深度相机', 'infrared': '红外相机',
                      'lidar': '点云雷达', 'other': '其他'}[metadata['sensor_type']]
            for tag, value in [('来源', source), ('项目', metadata['project']), ('批次', metadata['capture_run']),
                               ('传感器', metadata['sensor_name'] or sensor), ('类型', sensor)]:
                if value:
                    line=panel(f)
                    line.pack(fill="x",pady=4)
                    text(line,tag,14,MUTED).pack(side='left')
                    text(line,value,14,wraplength=140,justify='right').pack(side="right")
        if r['mine']:
            button(f,"撤回发布" if r['published'] else "发布到公共空间",lambda:self.publish(r)).pack(
                side="bottom",fill="x",pady=(6,0))
            button(f,"删除数据集",lambda:self.delete_dataset(r),flat=True,fg=DANGER).pack(
                side="bottom",fill="x",pady=(6,0))
        button(f,"选择下载",lambda:self.choose(r),True).pack(side="bottom",fill='x',pady=(6,0))
        button(f,"预览图片",lambda:self.show_image(r)).pack(side="bottom",fill='x')
        more=tk.Text(f,height=4,font=(FONT,-14),fg=MUTED,bg=BG,wrap='char',bd=0)
        more.pack(fill="both",expand=True,pady=10)
        more.insert("end",("位置   "+r['path']+"\n" if r['path'] else '')+r['note'])
        more.config(state='disabled')

    def publish(self,r):
        visible=not r['published']
        prompt=(f"以「{self.label}」发布「{r['name']}」？\n团队成员将能查看和下载全部内容。" if visible
                else "从公共空间撤回？已下载的副本仍会保留。")
        if messagebox.askyesno("发布范围",prompt,parent=self,default="no"):
            self.run_async(lambda:self.api.call('publish',id=r['id'],visible=visible),lambda _:self.reload())

    def delete_dataset(self, r):
        message = (f"删除「{r['name']}」？\n\n"
                   "若已发布，将同时从公共空间撤回。服务器会保留可恢复的副本 30 天；"
                   "删除记录保留 1 年。")
        if messagebox.askyesno("删除数据集", message, parent=self, default="no"):
            self.run_async(lambda:self.api.call('delete',id=r['id']),lambda _:self.reload())

    def upload_box(self,single=False):
        src=(filedialog.askopenfilename(parent=self,title="选择一个文件") if single else
             filedialog.askdirectory(parent=self,title="选择一个完整的数据集目录"))
        if not src:
            return
        w,f,footer=scroll_dialog(self,"上传数据集",590,700)
        body=panel(f, WHITE)
        body.pack(fill="both", expand=True, padx=25, pady=20)
        f=body
        text(f,src,14,MUTED,wraplength=485,justify="left").pack(anchor='w')
        name=tk.StringVar(value=Path(src).name)
        text(f,'数据集名称',14).pack(anchor='w',pady=(15,5))
        entry(f,name).pack(fill='x',ipady=7)
        target=getattr(self,'folders',{}).get(self.folder,{}).get("name","根目录")
        text(f,"保存到   个人空间 / "+target,14,BLUE).pack(anchor='w',pady=12)
        text(f,"备注（选填）",14).pack(anchor='w')
        note=tk.Text(f,font=(FONT,-14),height=3,bd=1,relief='solid',wrap="char")
        note.pack(fill='x',pady=7)
        rule(f)
        text(f,"数据集记录",16,bold=True).pack(anchor='w',pady=(8,4))
        text(f,"这些信息随数据集保存到团队服务器，可在详情中查看。",13,MUTED).pack(anchor='w')
        source=tk.StringVar(value='仿真数据')
        project=tk.StringVar()
        capture_run=tk.StringVar()
        sensor_name=tk.StringVar(value='rgb_front')
        sensor_type=tk.StringVar(value='RGB 相机')
        calibration_path=tk.StringVar()
        ground_truth_path=tk.StringVar()
        fields=(
            ('数据来源', source, ('仿真数据', '真实数据')),
            ('项目名称（选填）', project, None),
            ('采集批次（选填）', capture_run, None),
            ('传感器名称', sensor_name, None),
            ('传感器类型', sensor_type, ('RGB 相机', '深度相机', '红外相机', '点云雷达', '其他')),
            ('标定文件路径（选填）', calibration_path, None),
            ('6D Pose 真值路径（选填）', ground_truth_path, None),
        )
        for label, variable, choices in fields:
            row=panel(f)
            row.pack(fill='x',pady=3)
            text(row,label,13,MUTED,width=20,anchor='w').pack(side='left')
            if choices:
                box=ttk.Combobox(row,textvariable=variable,values=choices,state='readonly',font=(FONT,-13))
                box.pack(side='right',fill='x',expand=True,ipady=3)
            else:
                entry(row,variable).pack(side='right',fill='x',expand=True,ipady=4)
        text(f,"默认仅自己可见。校验完成后可发布到公共空间。",14,GREEN).pack(anchor='w')
        def enqueue():
            title=component(display(name.get()))
            source_codes={'仿真数据':'simulation','真实数据':'real'}
            sensor_codes={'RGB 相机':'rgb','深度相机':'depth','红外相机':'infrared',
                          '点云雷达':'lidar','其他':'other'}
            metadata=dict(source_type=source_codes[source.get()],project=project.get(),
                          capture_run=capture_run.get(),sensor_name=sensor_name.get(),
                          sensor_type=sensor_codes[sensor_type.get()],
                          calibration_path=relpath(calibration_path.get().strip()) if calibration_path.get().strip() else '',
                          ground_truth_path=relpath(ground_truth_path.get().strip()) if ground_truth_path.get().strip() else '')
            self.jobs.add('upload',source=src,single=single,folder=self.folder,name=title,
                          note=note.get('1.0','end').strip(),metadata=metadata)
            w.destroy()
            self.goto("tasks")
        button(footer,"开始上传",enqueue,True,pady=11).pack(fill="x")

    def choose(self,r):
        self.status.config(text="正在获取文件清单…")
        api,generation=self.api,self.generation
        def show(contents):
            if self.generation!=generation:
                return
            self.status.config(text=f"共 {len(contents)} 个文件")
            w,f=dialog(self,"选择下载",540,485)
            text(f,"默认下载整个数据集，也可多选顶层目录或文件。",14,MUTED).pack(anchor="w",pady=6)
            groups={}
            for item in contents:
                k=item['name'].split('/')[0]
                groups[k]=groups.get(k,0)+item['length']
            keys=list(groups)
            box=tk.Listbox(f,selectmode="multiple",exportselection=False,font=(FONT,-15),bd=0,
                           selectbackground='#dceaff',selectforeground=BLUE,height=10,bg=BG)
            for k,n in groups.items():
                box.insert("end",f"  {k}     {size(n)}")
            box.pack(fill='both',expand=True)
            foot=panel(f)
            foot.pack(fill='x',pady=(12,0))
            def start(all_files):
                selected=[] if all_files else [keys[i] for i in box.curselection()]
                if not all_files and not selected:
                    return
                parent=filedialog.askdirectory(parent=w,title="选择下载位置")
                if not parent:
                    return
                dest=Path(parent)/component(r["name"])
                index=1
                while dest.exists() or any(j.get("dest")==str(dest) for j in self.jobs.jobs):
                    index+=1
                    dest=Path(parent)/(r['name']+f' ({index})')
                self.jobs.add("download",id=r['id'],name=r['name'],dest=str(dest),selected=selected)
                w.destroy()
                self.goto("tasks")
            button(foot,'下载所选',lambda:start(False)).pack(side="left")
            button(foot,'下载整个数据集',lambda:start(True),True).pack(side="right")
        self.run_async(lambda:manifest(api,r["id"]),show)

    def show_image(self,r):
        api,generation=self.api,self.generation
        self.status.config(text="正在查找首张可预览的图片…")
        def load():
            for it in manifest(api,r["id"]):
                if it['name'].lower().endswith(('.jpg','.jpeg','.png','.webp','.bmp')) and it['length']<=16*1024**2:
                    return it['name'],preview(api,r['id'],it)
            raise Problem("没有可预览的图片。支持 16 MiB 以内的 JPG、PNG、BMP 和 WebP。")
        def done(pair):
            if generation!=self.generation:
                return
            from PIL import ImageTk
            name,im=pair
            w,f=dialog(self,'图片预览',690,540)
            text(f,name,14,MUTED,wraplength=625).pack()
            w.photo=ImageTk.PhotoImage(im)
            tk.Label(f,image=w.photo,bg=WHITE).pack(expand=True)
            self.status.config(text="已校验图片")
        def fail(e):
            if generation==self.generation:
                self.status.config(text=str(e))
        self.run_async(load,done,fail)

    def task_page(self):
        row=panel(self.work)
        row.pack(fill="x",padx=20,pady=14)
        text(row,"传输中心",21,bold=True).pack(side="left")
        button(row,"上传文件夹",self.upload_box,True).pack(side='right')
        self.task_status=text(self.work,"选择任务查看路径及操作",14,MUTED,justify="left",wraplength=750)
        self.task_status.pack(side="bottom",anchor="w",padx=20,pady=10)
        foot=panel(self.work)
        foot.pack(side='bottom',fill='x',padx=18,pady=8)
        self.task_buttons={}
        for label in ('暂停','继续 / 重试','打开位置','取消任务','移除记录'):
            control=button(foot,label,lambda s=label:self.task_action(s))
            control.pack(side='left',padx=3)
            self.task_buttons[label]=control
        self.task_view=table(self.work,[('任务名称',245),('方向',70),('状态',107),('进度',100),
                                       ('总大小',97),('速度',115)])
        self.task_view.bind("<<TreeviewSelect>>",lambda _:self.refresh_task_actions())
        self.refresh_tasks()

    def selected_task(self):
        picked=self.task_view.selection()
        if not picked:
            return None
        return next((job for job in self.jobs.jobs if job['task']==picked[0]),None)

    def refresh_task_actions(self):
        job=self.selected_task()
        capabilities=task_capabilities(job, self.jobs.current)
        for label, control in self.task_buttons.items():
            control.config(state='normal' if capabilities[label] else 'disabled')
        if job:
            self.task_status.config(text=(job['message']+"   "+str(task_location(job))),
                                    fg=DANGER if job['state']=='失败' else MUTED)
        else:
            self.task_status.config(text="选择一个任务后可执行对应操作。",fg=MUTED)

    def task_action(self,action):
        job=self.selected_task()
        if not job:
            self.task_status.config(text="请先选择一个任务。",fg=MUTED)
            return
        if not task_capabilities(job,self.jobs.current)[action]:
            self.task_status.config(text="该任务当前不能执行此操作。",fg=MUTED)
            return
        if action=='暂停':
            self.jobs.pause(job)
        elif action=='继续 / 重试':
            self.jobs.resume(job)
        elif action=='打开位置':
            path=task_location(job)
            check(path.is_dir(),"目标文件夹尚未创建")
            os.startfile(str(path))
        elif action=='取消任务':
            if job["state"] not in ('暂停','失败'):
                return self.alert("请先暂停未完成的任务")
            prompt=("清除服务端的未完成上传？本地源文件会保留。" if job['kind']=='upload'
                    else "确认取消下载？本地文件和未完成的分块会保留。")
            if messagebox.askyesno("取消任务",prompt,parent=self,default="no"):
                q=self.jobs
                self.run_async(lambda:q.cancel(job),lambda _:None)
        elif action=='移除记录':
            if messagebox.askyesno("移除传输记录","仅从本机传输中心移除这条记录，不会删除服务器数据。",
                                   parent=self,default="no"):
                self.jobs.remove(job)
        self.refresh_tasks()

    def refresh_tasks(self):
        view=self.task_view
        q=self.term.get().strip().casefold()
        for job in reversed(self.jobs.jobs):
            if q and q not in job['name'].casefold():
                continue
            percent=(job['moved']*100/max(1,job['total'])) if job['state']!='完成' else 100
            values=(job["name"],"上传" if job['kind']=='upload' else "下载",job["state"],f"{percent:.1f}%",
                    size(job['total']),size(job['speed'])+'/s' if job.get('speed') else '—')
            if view.exists(job['task']):
                view.item(job['task'],values=values)
            else:
                view.insert('','0',iid=job['task'],values=values)
            if job['task'] in view.selection():
                self.task_status.config(text=(job['message']+"   "+(job.get('dest') or job['source'])),
                                        fg=DANGER if job['state']=='失败' else MUTED)
        if not self.jobs.jobs:
            self.task_status.config(text="暂无任务。上传或下载后可在这里查看进度。")
        self.refresh_task_actions()

    def completed(self):
        if self.jobs and self.mode=='tasks':
            self.refresh_tasks()

    def tick(self):
        if self.jobs:
            active=sum(1 for j in self.jobs.jobs if j['state'] not in ('完成','取消','失败','暂停'))
            self.nav['tasks'].config(text='传输中心'+(f"    {active}" if active else ''))
            if self.mode=='tasks':
                self.refresh_tasks()
        self.after(500,self.tick)

    def exit_app(self):
        if self.jobs:
            self.jobs.shutdown()
        self.destroy()
