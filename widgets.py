import ctypes
import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import ttk, messagebox
from pathlib import Path

from common import VERSION

BLUE="#1659ed"
NAV="#eff5ff"
BG="#f4f7fc"
LINE="#d8e2ef"
MUTED="#526780"
INK="#14233c"
GREEN="#078363"
DANGER="#b53928"
WHITE="#ffffff"
FONT="Microsoft YaHei UI"


def panel(parent,bg=None,**kw):
    return tk.Frame(parent,bg=bg or parent.cget('bg'),**kw)


def text(parent,s,sz=15,color=INK,bold=False,**kw):
    return tk.Label(parent,text=s,font=(FONT,-sz,'bold' if bold else 'normal'),
                    bg=kw.pop('bg',parent.cget('bg')),fg=color,bd=0,**kw)


def button(parent,s,cmd,primary=False,flat=False,**kw):
    bg=BLUE if primary else parent.cget('bg') if flat else NAV
    color=kw.pop('fg',WHITE if primary else BLUE)
    return tk.Button(parent,text=s,command=cmd,font=(FONT,-15,'bold' if primary else 'normal'),
                     fg=color,bg=bg,bd=0,relief='flat',highlightthickness=0,cursor='hand2',
                     padx=kw.pop('padx',14),pady=kw.pop('pady',8),activeforeground=color,
                     activebackground='#104cc7' if primary else '#dae8ff',**kw)


def entry(parent,var,**kw):
    return tk.Entry(parent,textvariable=var,font=(FONT,-16),relief='flat',bg=WHITE,fg=INK,
                    highlightthickness=1,highlightbackground='#b9c9de',highlightcolor=BLUE,
                    insertbackground=BLUE,**kw)


def rule(parent):
    panel(parent,LINE,height=1).pack(fill='x')


def logo(parent,large=False):
    k=3 if large else 1
    c=tk.Canvas(parent,width=38*k,height=38*k,highlightthickness=0,bg=parent.cget('bg'))
    for i,fill in [(0,'#548cff'),(1,BLUE)]:
        y=(3+17*i)*k
        c.create_polygon(6*k,y,32*k,y,36*k,y+10*k,36*k,y+15*k,
                         2*k,y+15*k,2*k,y+10*k,fill=fill)
        c.create_line(14*k,y+10*k,24*k,y+10*k,fill=WHITE,width=2*k)
    return c


def table(parent,columns):
    wrap=panel(parent,WHITE)
    wrap.pack(fill='both',expand=True)
    view=ttk.Treeview(wrap,selectmode="browse",columns=list(range(len(columns))),show="headings")
    scroll=ttk.Scrollbar(wrap,orient="vertical",command=view.yview)
    view.configure(yscrollcommand=scroll.set)
    for i,(label,width) in enumerate(columns):
        view.heading(i,text=label,anchor="w")
        view.column(i,width=width,minwidth=38,stretch=(i==0),anchor='w')
    scroll.pack(side='right',fill='y')
    view.pack(side='left',fill='both',expand=True)
    return view


def dialog(parent,title,w,h):
    d=tk.Toplevel(parent,bg=WHITE)
    d.title(title)
    d.resizable(False,False)
    d.transient(parent)
    x=max(0,parent.winfo_rootx()+(parent.winfo_width()-w)//2)
    y=max(0,parent.winfo_rooty()+(parent.winfo_height()-h)//2)
    d.geometry(f"{w}x{h}+{x}+{y}")
    d.grab_set()
    d.bind("<Escape>",lambda e:d.destroy())
    f=panel(d)
    f.pack(fill="both",expand=True,padx=25,pady=20)
    text(f,title,22,bold=True).pack(anchor="w",pady=(0,12))
    return d,f


class Window(tk.Tk):
    def __init__(self,title,w,h,minw,minh):
        super().__init__()
        self.title(f"{title}     ·     {VERSION}")
        self.configure(bg=WHITE)
        self.minsize(minw,minh)
        self.geometry(f"{min(w,self.winfo_screenwidth()-24)}x{min(h,self.winfo_screenheight()-90)}")
        icon=Path(__file__).with_name('cabinet.ico')
        if icon.exists():
            self.iconbitmap(str(icon))
        theme=ttk.Style(self)
        theme.theme_use("clam")
        theme.configure("Treeview",rowheight=46,font=(FONT,-14),foreground=INK,
                        background=WHITE,fieldbackground=WHITE,borderwidth=0,relief='flat')
        theme.map("Treeview",background=[('selected','#dceaff')],foreground=[('selected','#103d95')])
        theme.configure("Treeview.Heading",font=(FONT,-14,'bold'),padding=(6,11),background=BG,
                        relief='flat',foreground=MUTED,borderwidth=0)
        theme.configure("TCombobox",padding=5)
        theme.configure("Horizontal.TProgressbar",background=BLUE,troughcolor=NAV,borderwidth=0)
        self.events=queue.Queue()
        self.pump_id=self.after(80,self.pump)

    def destroy(self):
        if self.pump_id:
            self.after_cancel(self.pump_id)
            self.pump_id=None
        super().destroy()

    def pump(self):
        for _ in range(80):
            try:
                fn=self.events.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except tk.TclError:
                pass
            except Exception as e:
                self.alert(e)
        if self.winfo_exists():
            self.pump_id=self.after(80,self.pump)

    def alert(self,e):
        messagebox.showwarning("数据柜",str(e),parent=self)

    def run_async(self,work,success,failure=None):
        def run():
            try:
                out=work()
            except Exception as e:
                self.events.put(lambda e=e:(failure or self.alert)(e))
            else:
                self.events.put(lambda:success(out))
        threading.Thread(target=run,daemon=True).start()

    def report_callback_exception(self,kind,value,trace):
        self.alert(value)
