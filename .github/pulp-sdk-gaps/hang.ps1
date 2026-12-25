# hang.ps1 PID: the process's windows and thread stacks, for a test that hangs.
param([int]$Id)
Add-Type -TypeDefinition @'
using System; using System.Text; using System.Runtime.InteropServices;
public static class Win {
  delegate bool Each(IntPtr h, IntPtr p);
  [DllImport("user32")] static extern bool EnumWindows(Each e, IntPtr p);
  [DllImport("user32")] static extern bool EnumChildWindows(IntPtr h, Each e, IntPtr p);
  [DllImport("user32")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32", CharSet=CharSet.Unicode)] static extern int GetClassNameW(IntPtr h, StringBuilder s, int n);
  [DllImport("user32", CharSet=CharSet.Unicode)] static extern int InternalGetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32")] static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32")] static extern bool IsWindowEnabled(IntPtr h);
  [DllImport("user32")] static extern IntPtr GetWindow(IntPtr h, uint c);
  static void Show(IntPtr h, string pad) {
    uint pid; uint tid = GetWindowThreadProcessId(h, out pid);
    var c = new StringBuilder(200); var t = new StringBuilder(300); GetClassNameW(h, c, 200); InternalGetWindowText(h, t, 300);
    Console.WriteLine("{0}{1:x} thread {2:x} class '{3}' text '{4}' visible {5} enabled {6} owner {7:x}", pad, (long)h, tid, c, t, IsWindowVisible(h), IsWindowEnabled(h), (long)GetWindow(h, 4));
  }
  public static void List(uint id) {
    EnumWindows((h, p) => { uint pid; GetWindowThreadProcessId(h, out pid); if (pid == id) { Show(h, ""); if (IsWindowVisible(h)) EnumChildWindows(h, (k, q) => { if (IsWindowVisible(k)) Show(k, "   "); return true; }, IntPtr.Zero); } return true; }, IntPtr.Zero);
  }
}
'@
"--- windows of process $Id"; [Win]::List($Id)
$cdb = "${env:ProgramFiles(x86)}\Windows Kits\10\Debuggers\x64\cdb.exe"
"--- thread stacks"
if (Test-Path $cdb) { & $cdb -pv -p $Id -y "srv*C:\sym*https://msdl.microsoft.com/download/symbols" -c "~*kc 40; q" 2>&1 | Select-Object -Last 220 } else { "no cdb at $cdb" }
