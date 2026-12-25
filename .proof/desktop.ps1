$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
Add-Type -ReferencedAssemblies System.Windows.Forms, System.Drawing -TypeDefinition @'
using System; using System.Text; using System.Drawing; using System.Runtime.InteropServices; using System.Diagnostics;
public static class W {
  [StructLayout(LayoutKind.Sequential)] public struct P { public int x, y; }
  [StructLayout(LayoutKind.Sequential)] public struct R { public int l, t, r, b; }
  [DllImport("user32")] public static extern IntPtr WindowFromPoint(P p);
  [DllImport("user32")] public static extern IntPtr GetAncestor(IntPtr h, uint f);
  [DllImport("user32")] public static extern IntPtr GetTopWindow(IntPtr h);
  [DllImport("user32")] public static extern IntPtr GetWindow(IntPtr h, uint c);
  [DllImport("user32")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32")] public static extern bool GetWindowRect(IntPtr h, out R r);
  [DllImport("user32")] public static extern int GetWindowLong(IntPtr h, int i);
  [DllImport("user32")] public static extern bool GetWindowBand(IntPtr h, out int band);
  [DllImport("user32")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32", CharSet = CharSet.Unicode)] public static extern int GetClassName(IntPtr h, StringBuilder s, int n);
  [DllImport("user32", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32")] public static extern void keybd_event(byte k, byte s, uint f, IntPtr e);
  public static void Escape() { keybd_event(27, 0, 0, IntPtr.Zero); keybd_event(27, 0, 2, IntPtr.Zero); }
  [DllImport("user32")] public static extern bool PrintWindow(IntPtr h, IntPtr dc, uint f);
  [DllImport("dwmapi")] public static extern int DwmGetWindowAttribute(IntPtr h, int a, out int v, int n);
  public static uint Pid(IntPtr h) { uint p; GetWindowThreadProcessId(h, out p); return p; }
  public static string Name(IntPtr h) {
    if (h == IntPtr.Zero) return "none";
    var c = new StringBuilder(200); var t = new StringBuilder(200); R r; int band = -1, cloak = -1;
    GetClassName(h, c, 200); GetWindowText(h, t, 200); GetWindowRect(h, out r); GetWindowBand(h, out band);
    DwmGetWindowAttribute(h, 14, out cloak, 4);
    string p; try { p = Process.GetProcessById((int)Pid(h)).ProcessName; } catch { p = "?"; }
    return String.Format("{0:x} class={1} title='{2}' process={3}({4}) rect={5},{6},{7},{8} ex={9:x} band={10} cloaked={11}",
      h.ToInt64(), c, t, p, Pid(h), r.l, r.t, r.r, r.b, GetWindowLong(h, -20), band, cloak);
  }
  public static IntPtr At(int x, int y) { P p; p.x = x; p.y = y; return GetAncestor(WindowFromPoint(p), 2); }
  public static void List() {
    for (IntPtr h = GetTopWindow(IntPtr.Zero); h != IntPtr.Zero; h = GetWindow(h, 2))
      if (IsWindowVisible(h)) Console.WriteLine("    " + Name(h));
  }
}
'@
function Shot($name) {
  $b = [System.Windows.Forms.SystemInformation]::VirtualScreen
  $i = New-Object System.Drawing.Bitmap $b.Width, $b.Height
  $g = [System.Drawing.Graphics]::FromImage($i)
  $g.CopyFromScreen($b.Location, [System.Drawing.Point]::Empty, $b.Size); $g.Dispose()
  $i.Save("$env:RUNNER_TEMP\shots\$name.png"); $i
}
# Shows a topmost window at the place the editor tests use, and says what the
# screen and WindowFromPoint give there. Returns a window that is in front.
function Look($label) {
  $f = New-Object System.Windows.Forms.Form
  $f.FormBorderStyle = 'None'; $f.StartPosition = 'Manual'; $f.TopMost = $true; $f.ShowInTaskbar = $false
  $f.SetBounds(40, 40, 900, 700); $f.BackColor = [System.Drawing.Color]::FromArgb(0xC0, 0x20, 0x40)
  $f.Show(); 1..10 | % { [System.Windows.Forms.Application]::DoEvents(); Start-Sleep -Milliseconds 100 }
  $s = Shot $label
  $at = [W]::At(200, 200)
  # The four points the paint test reads: (10,200) and (390,290) at 100% and 150%.
  $seen = @(@(50,240), @(430,330), @(55,340), @(625,475)) | % { '{0:x6}' -f ($s.GetPixel($_[0], $_[1]).ToArgb() -band 0xffffff) }
  Write-Host ("== {0} {1}: screen {2}; in front is {3}: {4}" -f (Get-Date -Format HH:mm:ss), $label, ($seen -join ' '), $(if ($at -eq $f.Handle) {'the test window'} else {'ANOTHER WINDOW'}), [W]::Name($at))
  $own = $f.Handle
  $f.Close(); $f.Dispose()
  if ($at -eq $own) { [IntPtr]::Zero } else { $at }
}
New-Item -ItemType Directory -Force "$env:RUNNER_TEMP\shots" | Out-Null
Write-Host "session $((Get-Process -Id $PID).SessionId), up since $((Get-CimInstance Win32_OperatingSystem).LastBootUpTime)"
[W]::List()
$front = [IntPtr]::Zero
foreach ($i in 1..30) { $front = Look "wait$i"; if ($front -ne [IntPtr]::Zero) { break }; Start-Sleep 10 }
if ($front -eq [IntPtr]::Zero) { Write-Host 'Nothing covered the test window in 5 minutes.'; exit 0 }
[W]::List()
$owner = [W]::Pid($front)
$session = (Get-Process -Id $PID).SessionId
Get-CimInstance Win32_Process | ? { $_.SessionId -eq $session } | % { Write-Host "  $($_.ProcessId) parent $($_.ParentProcessId) $($_.Name) $($_.CommandLine)" }
function Drag($label) {
  Write-Host "-- drag, $label"
  foreach ($t in @(@(5, 12), @(30, 12))) {
    Write-Host "  mouse moves for $($t[0]) s, limit $($t[1]) s"
    & "$env:RUNNER_TEMP\drag.exe" $t[0] $t[1]
    Write-Host "    exit $LASTEXITCODE"
  }
}
Add-Type -ReferencedAssemblies System.Windows.Forms, System.Drawing -Path "$PSScriptRoot\drag.cs" -OutputAssembly "$env:RUNNER_TEMP\drag.exe" -OutputType ConsoleApplication
# The page behind the window changes for a while after the start.
foreach ($i in 1..12) { [void](Look "page$i"); Start-Sleep 14 }
Drag "with the other window in front"
Write-Host "Stopping process $owner"
Stop-Process -Id $owner -Force
foreach ($i in 1..3) { Start-Sleep 4; $front = Look "stopped$i" }
if ($front -ne [IntPtr]::Zero) {
  Write-Host 'Pressing Escape'
  [W]::Escape(); Start-Sleep 2; $front = Look 'escape'
}
if ($front -ne [IntPtr]::Zero) {
  Write-Host "Stopping process $([W]::Pid($front)) too"
  Stop-Process -Id ([W]::Pid($front)) -Force
}
foreach ($i in 1..8) { Start-Sleep 10; $front = Look "clear$i" }
[W]::List()
Drag "with nothing in front"
exit 0
