import ctypes, subprocess, time
from ctypes import wintypes as w
u=ctypes.WinDLL("user32"); u.GetForegroundWindow.restype=w.HWND
u.WindowFromPoint.argtypes=[w.POINT]; u.WindowFromPoint.restype=w.HWND
u.GetAncestor.argtypes=[w.HWND,ctypes.c_uint]; u.GetAncestor.restype=w.HWND
def tops():
    out=[]
    @ctypes.WINFUNCTYPE(ctypes.c_int,w.HWND,w.LPARAM)
    def each(h,_):
        if u.IsWindowVisible(h):
            t=ctypes.create_unicode_buffer(99);c=ctypes.create_unicode_buffer(99);p=w.DWORD();r=w.RECT()
            u.GetWindowTextW(h,t,99);u.GetClassNameW(h,c,99);u.GetWindowThreadProcessId(h,ctypes.byref(p));u.GetWindowRect(h,ctypes.byref(r))
            out.append((h,t.value,c.value,p.value,(r.left,r.top,r.right,r.bottom)))
        return 1
    u.EnumWindows(each,0); return out
def middle():
    h=u.GetAncestor(u.WindowFromPoint(w.POINT(u.GetSystemMetrics(0)//2,u.GetSystemMetrics(1)//2)),2)
    p=w.DWORD();t=ctypes.create_unicode_buffer(99);u.GetWindowTextW(w.HWND(h),t,99);u.GetWindowThreadProcessId(w.HWND(h),ctypes.byref(p)); return h,t.value,p.value
print("screen",u.GetSystemMetrics(0),u.GetSystemMetrics(1)); 
for x in tops(): print(x)
print("middle",middle())
print(subprocess.run(["powershell","-c","Get-Process | Sort-Object Id | Select-Object Id,ProcessName,MainWindowTitle,Path | Format-Table -AutoSize | Out-String -Width 220"],capture_output=True,text=True).stdout)
for i in range(3):
    h,t,p=middle()
    if t!="Microsoft account": break
    print(subprocess.run(["taskkill","/F","/PID",str(p)],capture_output=True,text=True))
    time.sleep(3); print("after kill", middle())
time.sleep(30); print("30 s later", middle())
for x in tops(): print(x)
