"""Windows executable entry point."""
import ctypes
import os
import sys
import tkinter as tk
from tkinter import messagebox


def main():
    if os.name == 'nt':
        ctypes.windll.user32.SetProcessDPIAware()
    if '--self-test' in sys.argv:
        from selftest import verify
        verify(sys.argv[sys.argv.index('--self-test')+1])
        return
    server = '--server' in sys.argv
    if os.name=='nt':
        handle=ctypes.windll.kernel32.CreateMutexW(None,False,'Local\\DataCabinet'+('Server' if server else 'Client'))
        if handle and ctypes.windll.kernel32.GetLastError()==183:
            messagebox.showinfo('数据柜','程序已在运行，请查看任务栏。')
            return
    if server:
        from host import Host
        screen=Host()
    else:
        from client import Cabinet
        screen=Cabinet()
    screen.mainloop()


if __name__=="__main__":
    try:
        main()
    except Exception as ex:
        if '--self-test' in sys.argv:
            raise
        messagebox.showerror("数据柜启动失败",str(ex))
