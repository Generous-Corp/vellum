// One plain OLE drag onto a plain window at the place the editor tests use.
// Prints what happened. A watcher ends the process if the drag never does.
using System;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows.Forms;

static class Drag {
    [StructLayout(LayoutKind.Sequential)] struct P { public int x, y; }
    [DllImport("user32")] static extern void mouse_event(uint f, uint x, uint y, uint d, IntPtr e);
    [DllImport("user32")] static extern bool SetCursorPos(int x, int y);
    [DllImport("user32")] static extern bool GetCursorPos(out P p);
    [DllImport("user32")] static extern IntPtr WindowFromPoint(P p);
    static int asked, entered, dropped, stage;

    static void Say(string s) { Console.WriteLine("    " + s); Console.Out.Flush(); }

    [STAThread]
    static int Main(string[] args) {
        // How long the mouse keeps moving; the editor test stops after 5 s.
        int moving = int.Parse(args[0]), limit = int.Parse(args[1]);
        var f = new Form { FormBorderStyle = FormBorderStyle.None, StartPosition = FormStartPosition.Manual,
                           TopMost = true, ShowInTaskbar = false, AllowDrop = true };
        f.SetBounds(40, 40, 900, 700);
        f.DragEnter += (s, e) => { ++entered; e.Effect = DragDropEffects.Copy; };
        f.DragOver += (s, e) => e.Effect = DragDropEffects.Copy;
        f.DragDrop += (s, e) => ++dropped;
        f.Show();
        for (int i = 0; i < 5; ++i) { Application.DoEvents(); Thread.Sleep(100); }
        SetCursorPos(160, 150);
        P at; GetCursorPos(out at);
        Say("cursor " + at.x + "," + at.y + "; the window under it is " +
            (WindowFromPoint(at) == f.Handle ? "the test's" : "another"));
        bool cancel = false;
        f.QueryContinueDrag += (s, e) => {
            ++asked;
            e.Action = cancel ? DragAction.Cancel : asked > 4 ? DragAction.Drop : DragAction.Continue;
        };
        var start = DateTime.UtcNow;
        new Thread(() => {
            for (int i = 0; ; ++i) {
                double t = (DateTime.UtcNow - start).TotalSeconds;
                if (t < moving) mouse_event(1, i % 2 == 1 ? 1u : uint.MaxValue, 0, 0, IntPtr.Zero);
                if (stage == 0 && t > limit) { stage = 1; cancel = true; Say("after " + limit + " s: asked " + asked + " times, entered " + entered + "; now cancelling, with the mouse moving"); }
                if (stage == 1) mouse_event(1, i % 2 == 1 ? 1u : uint.MaxValue, 0, 0, IntPtr.Zero);
                if (t > limit + 5) { Say("HANGS: the drag did not end in " + (limit + 5) + " s; asked " + asked + " times"); Environment.Exit(3); }
                Thread.Sleep(10);
            }
        }) { IsBackground = true }.Start();
        var effect = f.DoDragDrop(new DataObject(DataFormats.FileDrop, new[] { "C:\\a.wav" }), DragDropEffects.Copy);
        Say("the drag ended after " + (DateTime.UtcNow - start).TotalSeconds.ToString("0.00") + " s: effect " + effect +
            ", asked " + asked + ", entered " + entered + ", dropped " + dropped);
        Environment.Exit(dropped == 1 ? 0 : 2);
        return 0;
    }
}
