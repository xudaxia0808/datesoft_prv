import ipaddress
import tkinter as tk
from datetime import datetime
from tkinter import filedialog, messagebox
from pathlib import Path

from common import DEFAULT, HOME, PORT, check, read_json, save_json
from service import Service
from widgets import Window, panel, text, entry, button, logo, rule, dialog, table, GREEN, MUTED, DANGER, BLUE, NAV, FONT

class Host(Window):
    def __init__(self,home=HOME):
        super().__init__("数据柜  ·  服务端",820,735,720,635)
        self.storage=Path(home)/"host"
        self.cfg=self.storage/"settings.json"
        config=read_json(self.cfg,{})
        self.server=None
        self.busy=False
        self.base=tk.StringVar(value=config.get("base",r"G:\DataCabinetData"))
        self.address=tk.StringVar(value=config.get("address",DEFAULT))
        self.port=tk.StringVar(value=str(config.get("port",PORT)))
        top=panel(self,NAV)
        top.pack(fill='x')
        logo(top).pack(side='left',padx=(24,10),pady=16)
        text(top,"数据柜   /   服务端",21,bold=True).pack(side='left')
        self.status=text(top,"●  尚未启动",15,MUTED)
        self.status.pack(side='right',padx=24)
        f=panel(self)
        f.pack(fill='both',expand=True,padx=30,pady=18)
        text(f,"服务配置",21,bold=True).pack(anchor='w')
        text(f,"请使用受信任的办公内网。服务启动后，保持此窗口运行。",14,MUTED).pack(anchor='w',pady=(4,12))
        row=panel(f)
        row.pack(fill='x')
        text(row,"本机 IPv4").pack(side='left')
        self.addr=entry(row,self.address,width=18)
        self.addr.pack(side='left',padx=10,ipady=7)
        text(row,'HTTPS 端口').pack(side='left',padx=(16,0))
        self.portbox=entry(row,self.port,width=7)
        self.portbox.pack(side='left',padx=10,ipady=7)
        self.toggle=button(row,"启动服务",self.switch,True)
        self.toggle.pack(side="right")
        row=panel(f)
        row.pack(fill='x',pady=(12,6))
        text(row,"数据目录").pack(side="left")
        self.pick=button(row,"选择目录",self.pick_base)
        self.pick.pack(side="right")
        self.path=entry(row,self.base)
        self.path.pack(side="left",padx=10,fill='x',expand=True,ipady=7)
        text(f,"使用独立的非共享目录。不要放在用户可直接访问的共享盘内。",14,MUTED).pack(anchor='w',pady=(0,14))
        rule(f)
        self.fp=text(f,"启动后在这里核对客户端显示的服务器指纹。",14,BLUE,
                     wraplength=670,justify='left',anchor='w')
        self.fp.pack(fill='x',pady=12)
        row=panel(f)
        row.pack(fill='x',pady=(3,10))
        text(row,"运行记录",18,bold=True).pack(side='left')
        self.old=button(row,"登记已有资料到公共空间",self.register)
        self.old.pack(side='right')
        button(row,"管理已登记目录",self.manage).pack(side='right',padx=7)
        self.logbox=tk.Text(f,height=7,font=(FONT,-13),state="disabled",relief="flat",
                            bg=NAV,padx=14,pady=10)
        self.logbox.pack(fill="both",expand=True)
        self.log("只登记同意团队查看的旧资料。程序不会自动公开磁盘内容。")
        self.protocol("WM_DELETE_WINDOW",self.quit_server)
        if config.get("start"):
            self.after(250,self.switch)

    def log(self,line):
        self.logbox.config(state='normal')
        self.logbox.insert("end",datetime.now().strftime("%H:%M:%S")+"   "+line+"\n")
        self.logbox.see("end")
        self.logbox.config(state='disabled')

    def pick_base(self):
        selected=filedialog.askdirectory(parent=self)
        if selected:
            self.base.set(selected)

    def switch(self):
        if self.busy:
            return
        if self.server:
            if not messagebox.askyesno("停止服务","当前的传输将中断。确认停止？",parent=self):
                return
            self.server.stop()
            self.server=None
            self.status.config(text='●  已停止',fg=MUTED)
            self.toggle.config(text="启动服务")
            self.fp.config(text='启动后可核对服务指纹。')
            for box in (self.path,self.addr,self.portbox,self.pick):
                box.config(state="normal")
            save_json(self.cfg,{"base":self.base.get(),"port":int(self.port.get()),"address":self.address.get()})
            return
        try:
            address=self.address.get().strip()
            ip=ipaddress.IPv4Address(address)
            check(ip.is_private and not ip.is_unspecified and not ip.is_multicast,
                  "请选择本机的内网 IPv4 地址")
            port=int(self.port.get())
            check(0<port<=65535,"请输入有效端口")
            root=Path(self.base.get())
            check(root.is_absolute() and not str(root).startswith("\\\\") and root.parent.exists(),
                  "请选择本机磁盘上的有效数据位置")
            server=Service(root,self.storage,address,port,lambda msg:self.events.put(lambda:self.log(msg)))
            self.server=server.start()
        except Exception as e:
            self.log("启动失败，请核对本机地址、端口与目录权限。"+str(e))
            self.status.config(text="●  启动失败",fg=DANGER)
            return
        save_json(self.cfg,dict(address=address,port=port,base=str(root),start=True))
        self.toggle.config(text="停止服务")
        for box in (self.path,self.addr,self.portbox,self.pick):
            box.config(state="disabled")
        self.status.config(text="●  正在运行",fg=GREEN)
        fp=self.server.fingerprint.upper()
        self.fp.config(text="服务器指纹  SHA-256\n"+" ".join(fp[i:i+8] for i in range(0,64,8)))
        self.log(f"正在监听 {address}:{port}，再次打开本程序将自动启动服务。")

    def register(self):
        if not self.server:
            return self.alert('请先启动服务')
        if self.busy:
            return
        initial=Path(r'G:\prvstor')
        src=filedialog.askdirectory(parent=self,initialdir=str(initial) if initial.exists() else None)
        if not src or not messagebox.askyesno("确认公开已有目录",
                f"{src}\n\n所有能连接此服务的成员均可下载该文件夹及子目录中的全部文件。"
                "只登记内容不再改变的目录。确认发布？",default="no",parent=self):
            return
        self.busy=True
        self.old.config(state='disabled')
        catalog=self.server.catalog
        def end(msg):
            self.busy=False
            self.old.config(state='normal')
            self.log(msg)
        self.run_async(lambda:catalog.index_local(src,lambda msg:self.events.put(lambda:self.log(msg))),
                       lambda _:end("已发布 "+Path(src).name),lambda e:end("登记失败 "+str(e)))

    def manage(self):
        if not self.server:
            return self.alert("请先启动服务")
        catalog=self.server.catalog
        win,f=dialog(self,"已登记的公共目录",665,405)
        text(f,"撤回后团队将无法继续下载。磁盘上的原文件会保留。",14,MUTED).pack(anchor="w",pady=8)
        def remove():
            selected=view.selection()
            if selected and messagebox.askyesno("撤回登记",
                    f"确认从公共空间撤回以下目录？\n{view.item(selected[0],'values')[1]}",
                    parent=win,default="no"):
                catalog.unregister(selected[0])
                view.delete(selected[0])
                self.log("已撤回登记，原文件已保留。")
        button(f,"撤回登记",remove).pack(side="bottom",anchor="e",pady=(10,0))
        view=table(f,[("名称",165),("原始目录",420)])
        for row in catalog.registered():
            view.insert("","end",iid=row["id"],values=(row["name"],row["external"]))

    def quit_server(self):
        if self.busy:
            return self.alert("正在校验资料，请稍后关闭。")
        if self.server:
            if not messagebox.askyesno("退出服务端","退出会停止服务。可最小化窗口保持运行。仍要退出吗？",parent=self):
                return
            self.server.stop()
        self.destroy()
