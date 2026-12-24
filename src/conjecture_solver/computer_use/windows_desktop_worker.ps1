$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms, System.Drawing, UIAutomationClient, UIAutomationTypes

$csCode = @'
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Imaging;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

public static class SimjectureWin32 {
    [StructLayout(LayoutKind.Sequential)]
    public struct POINT { public int X; public int Y; }

    [StructLayout(LayoutKind.Sequential)]
    public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }

    [StructLayout(LayoutKind.Sequential)]
    public struct INPUT {
        public uint type;
        public InputUnion U;
    }

    [StructLayout(LayoutKind.Explicit)]
    public struct InputUnion {
        [FieldOffset(0)] public MOUSEINPUT mi;
        [FieldOffset(0)] public KEYBDINPUT ki;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct MOUSEINPUT {
        public int dx; public int dy; public uint mouseData;
        public uint dwFlags; public uint time; public IntPtr dwExtraInfo;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct KEYBDINPUT {
        public ushort wVk; public ushort wScan; public uint dwFlags;
        public uint time; public IntPtr dwExtraInfo;
    }

    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

    [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] public static extern bool GetCursorPos(out POINT lpPoint);
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
    [DllImport("user32.dll")] public static extern uint SendInput(uint nInputs, INPUT[] pInputs, int cbSize);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern IntPtr FindWindow(string lpClassName, string lpWindowName);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);
    [DllImport("user32.dll")] public static extern int GetWindowTextLength(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
    [DllImport("user32.dll")] public static extern int GetSystemMetrics(int nIndex);

    public static void EnableDpiAwareness() {
        try {
            if (!SetProcessDpiAwarenessContext(new IntPtr(-4))) {
                SetProcessDPIAware();
            }
        } catch {
            try { SetProcessDPIAware(); } catch {}
        }
    }

    public static int[] VirtualScreenRect() {
        return new int[] {
            GetSystemMetrics(76), // SM_XVIRTUALSCREEN
            GetSystemMetrics(77), // SM_YVIRTUALSCREEN
            GetSystemMetrics(78), // SM_CXVIRTUALSCREEN
            GetSystemMetrics(79)  // SM_CYVIRTUALSCREEN
        };
    }

    public static int[] CursorPos() {
        POINT p;
        GetCursorPos(out p);
        return new int[] { p.X, p.Y };
    }

    public static void MouseClick(int x, int y, string button, int clicks) {
        SetCursorPos(x, y);
        uint downFlag = 0x0002, upFlag = 0x0004;
        if (button == "right") { downFlag = 0x0008; upFlag = 0x0010; }
        else if (button == "middle") { downFlag = 0x0020; upFlag = 0x0040; }
        int count = Math.Max(1, Math.Min(clicks, 3));
        for (int i = 0; i < count; i++) {
            INPUT[] arr = new INPUT[2];
            arr[0].type = 0; arr[0].U.mi.dwFlags = downFlag;
            arr[1].type = 0; arr[1].U.mi.dwFlags = upFlag;
            SendInput(2, arr, Marshal.SizeOf(typeof(INPUT)));
            if (i + 1 < count) System.Threading.Thread.Sleep(50);
        }
    }

    public static void MouseDrag(int x1, int y1, int x2, int y2) {
        SetCursorPos(x1, y1);
        INPUT[] down = new INPUT[1];
        down[0].type = 0; down[0].U.mi.dwFlags = 0x0002;
        SendInput(1, down, Marshal.SizeOf(typeof(INPUT)));
        System.Threading.Thread.Sleep(40);
        int steps = 10;
        for (int i = 1; i <= steps; i++) {
            int cx = x1 + ((x2 - x1) * i) / steps;
            int cy = y1 + ((y2 - y1) * i) / steps;
            SetCursorPos(cx, cy);
            System.Threading.Thread.Sleep(12);
        }
        INPUT[] up = new INPUT[1];
        up[0].type = 0; up[0].U.mi.dwFlags = 0x0004;
        SendInput(1, up, Marshal.SizeOf(typeof(INPUT)));
    }

    public static void MouseScroll(int x, int y, int delta) {
        SetCursorPos(x, y);
        INPUT[] arr = new INPUT[1];
        arr[0].type = 0;
        arr[0].U.mi.dwFlags = 0x0800; // MOUSEEVENTF_WHEEL
        arr[0].U.mi.mouseData = unchecked((uint)delta);
        SendInput(1, arr, Marshal.SizeOf(typeof(INPUT)));
    }

    public static void TypeUnicode(string text) {
        if (string.IsNullOrEmpty(text)) return;
        foreach (char ch in text) {
            INPUT[] arr = new INPUT[2];
            arr[0].type = 1; arr[0].U.ki.wScan = ch; arr[0].U.ki.dwFlags = 0x0004;
            arr[1].type = 1; arr[1].U.ki.wScan = ch; arr[1].U.ki.dwFlags = 0x0004 | 0x0002;
            SendInput(2, arr, Marshal.SizeOf(typeof(INPUT)));
        }
    }

    public static void SendHotkey(ushort[] vks) {
        if (vks == null || vks.Length == 0) return;
        var list = new List<INPUT>();
        for (int i = 0; i < vks.Length; i++) {
            INPUT d = new INPUT(); d.type = 1; d.U.ki.wVk = vks[i]; d.U.ki.dwFlags = 0;
            list.Add(d);
        }
        for (int i = vks.Length - 1; i >= 0; i--) {
            INPUT u = new INPUT(); u.type = 1; u.U.ki.wVk = vks[i]; u.U.ki.dwFlags = 0x0002;
            list.Add(u);
        }
        SendInput((uint)list.Count, list.ToArray(), Marshal.SizeOf(typeof(INPUT)));
    }

    public static string CaptureRectPngBase64(int x, int y, int w, int h) {
        if (w <= 0 || h <= 0) throw new ArgumentException("Invalid capture rectangle");
        using (var bmp = new Bitmap(w, h, PixelFormat.Format24bppRgb)) {
            using (var g = Graphics.FromImage(bmp)) {
                g.CopyFromScreen(x, y, 0, 0, new Size(w, h), CopyPixelOperation.SourceCopy);
            }
            using (var ms = new MemoryStream()) {
                bmp.Save(ms, ImageFormat.Png);
                return Convert.ToBase64String(ms.ToArray());
            }
        }
    }

    public static List<Dictionary<string, object>> ListWindows() {
        var rows = new List<Dictionary<string, object>>();
        IntPtr fg = GetForegroundWindow();
        EnumWindows((hWnd, lParam) => {
            if (!IsWindowVisible(hWnd)) return true;
            int len = GetWindowTextLength(hWnd);
            if (len <= 0) return true;
            var sb = new StringBuilder(len + 1);
            GetWindowText(hWnd, sb, sb.Capacity);
            string title = sb.ToString().Trim();
            if (string.IsNullOrEmpty(title)) return true;
            RECT r;
            GetWindowRect(hWnd, out r);
            int w = r.Right - r.Left, h = r.Bottom - r.Top;
            if (w < 20 || h < 20) return true;
            uint pid = 0;
            GetWindowThreadProcessId(hWnd, out pid);
            string procName = "";
            try { procName = Process.GetProcessById((int)pid).ProcessName; } catch {}
            rows.Add(new Dictionary<string, object> {
                {"hwnd", hWnd.ToInt64()},
                {"title", title},
                {"pid", (int)pid},
                {"process", procName},
                {"active", hWnd == fg},
                {"left", r.Left}, {"top", r.Top}, {"width", w}, {"height", h}
            });
            return true;
        }, IntPtr.Zero);
        IntPtr taskbar = FindWindow("Shell_TrayWnd", null);
        if (taskbar != IntPtr.Zero && IsWindowVisible(taskbar)) {
            RECT tr;
            if (GetWindowRect(taskbar, out tr) && (tr.Right - tr.Left) > 20 && (tr.Bottom - tr.Top) > 10) {
                rows.Add(new Dictionary<string, object> {
                    {"hwnd", taskbar.ToInt64()},
                    {"title", "Windows Taskbar"},
                    {"process", "explorer"},
                    {"foreground", taskbar == fg},
                    {"left", tr.Left}, {"top", tr.Top},
                    {"width", tr.Right - tr.Left}, {"height", tr.Bottom - tr.Top}
                });
            }
        }
        return rows;
    }

    public static bool FocusHwnd(long hwndVal) {
        IntPtr h = new IntPtr(hwndVal);
        ShowWindow(h, 9); // SW_RESTORE
        return SetForegroundWindow(h);
    }
}
'@


Add-Type -TypeDefinition $csCode -ReferencedAssemblies System.Drawing, System.Windows.Forms
[SimjectureWin32]::EnableDpiAwareness()
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)

function Assert-Failsafe([bool]$enabled) {
    if (-not $enabled) { return }
    $pos = [SimjectureWin32]::CursorPos()
    $vs = [SimjectureWin32]::VirtualScreenRect()
    if (($pos[0] -le ($vs[0] + 8)) -and ($pos[1] -le ($vs[1] + 8))) {
        throw "FAILSAFE_TRIGGERED: Physical cursor is in the top-left corner."
    }
}

function Get-UiaTree([long]$hwndVal, [int]$maxElements) {
    $vs = [SimjectureWin32]::VirtualScreenRect()
    $vx = [double]$vs[0]; $vy = [double]$vs[1]
    $vw = [Math]::Max(1.0, [double]$vs[2]); $vh = [Math]::Max(1.0, [double]$vs[3])
    $root = if ($hwndVal -gt 0) {
        [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$hwndVal)
    } else {
        $fg = [SimjectureWin32]::GetForegroundWindow()
        if ($fg -ne [IntPtr]::Zero) {
            [System.Windows.Automation.AutomationElement]::FromHandle($fg)
        } else {
            [System.Windows.Automation.AutomationElement]::RootElement
        }
    }
    $results = New-Object System.Collections.ArrayList
    if ($null -eq $root) { return $results }
    $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
    $queue = New-Object System.Collections.Queue
    $queue.Enqueue(@($root, 0))
    while (($queue.Count -gt 0) -and ($results.Count -lt $maxElements)) {
        $pair = $queue.Dequeue()
        $el = $pair[0]; $depth = [int]$pair[1]
        if ($depth -gt 6) { continue }
        try {
            $cur = $el.Current
            $rect = $cur.BoundingRectangle
            $ctype = $cur.ControlType.ProgrammaticName -replace '^ControlType\.', ''
            $name = if ($cur.Name) { $cur.Name.Trim() } else { "" }
            $aid = if ($cur.AutomationId) { $cur.AutomationId.Trim() } else { "" }
            if ((-not $rect.IsEmpty) -and ($rect.Width -gt 2) -and ($rect.Height -gt 2) -and (($name -ne "") -or ($aid -ne ""))) {
                $cx = $rect.Left + ($rect.Width / 2.0)
                $cy = $rect.Top + ($rect.Height / 2.0)
                $nx = [Math]::Round((($cx - $vx) / $vw) * 1000.0, 1)
                $ny = [Math]::Round((($cy - $vy) / $vh) * 1000.0, 1)
                if (($nx -ge 0) -and ($nx -le 1000) -and ($ny -ge 0) -and ($ny -le 1000)) {
                    [void]$results.Add(@{
                        control_type = $ctype
                        name = if ($name.Length -gt 120) { $name.Substring(0, 120) } else { $name }
                        automation_id = if ($aid.Length -gt 80) { $aid.Substring(0, 80) } else { $aid }
                        enabled = [bool]$cur.IsEnabled
                        x = $nx
                        y = $ny
                        width = [int][Math]::Round($rect.Width)
                        height = [int][Math]::Round($rect.Height)
                    })
                }
            }
            if ($depth -lt 6) {
                $child = $walker.GetFirstChild($el)
                $siblings = 0
                while (($null -ne $child) -and ($siblings -lt 40)) {
                    $queue.Enqueue(@($child, $depth + 1))
                    $child = $walker.GetNextSibling($child)
                    $siblings++
                }
            }
        } catch {}
    }
    return $results
}

$readyMsg = @{ ready = $true; screen = [SimjectureWin32]::VirtualScreenRect(); pid = $PID } | ConvertTo-Json -Compress
[Console]::Out.WriteLine($readyMsg)
[Console]::Out.Flush()

while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    $line = $line.Trim()
    if (-not $line) { continue }
    $reqId = 0
    try {
        $req = $line | ConvertFrom-Json
        $reqId = [int]$req.id
        $method = [string]$req.method
        $p = $req.params
        $failsafe = if ($null -ne $p.failsafe) { [bool]$p.failsafe } else { $true }
        $vs = [SimjectureWin32]::VirtualScreenRect()
        $res = @{}
        switch ($method) {
            "ping" {
                $res = @{ ok = $true; screen = $vs; cursor = [SimjectureWin32]::CursorPos(); pid = $PID }
            }
            "windows" {
                $res = @{ windows = @([SimjectureWin32]::ListWindows()); screen = $vs }
            }
            "focus_window" {
                $ok = [SimjectureWin32]::FocusHwnd([long]$p.hwnd)
                $res = @{ ok = [bool]$ok; hwnd = [long]$p.hwnd }
            }
            "ui_tree" {
                $hwndVal = if ($null -ne $p.hwnd) { [long]$p.hwnd } else { 0L }
                $maxEl = if ($null -ne $p.max_elements) { [int]$p.max_elements } else { 120 }
                $res = @{ elements = @(Get-UiaTree $hwndVal $maxEl); screen = $vs }
            }
            "screenshot" {
                $rx = [int]$vs[0]; $ry = [int]$vs[1]; $rw = [int]$vs[2]; $rh = [int]$vs[3]
                if ($null -ne $p.rect) {
                    $rx = [int]$p.rect.left; $ry = [int]$p.rect.top
                    $rw = [int]$p.rect.width; $rh = [int]$p.rect.height
                }
                $b64 = [SimjectureWin32]::CaptureRectPngBase64($rx, $ry, $rw, $rh)
                $res = @{ data = $b64; width = $rw; height = $rh; screen = $vs }
            }
            "click" {
                Assert-Failsafe $failsafe
                [SimjectureWin32]::MouseClick([int]$p.px, [int]$p.py, [string]$p.button, [int]$p.clicks)
                $res = @{ ok = $true; px = [int]$p.px; py = [int]$p.py }
            }
            "drag" {
                Assert-Failsafe $failsafe
                [SimjectureWin32]::MouseDrag([int]$p.px1, [int]$p.py1, [int]$p.px2, [int]$p.py2)
                $res = @{ ok = $true }
            }
            "scroll" {
                Assert-Failsafe $failsafe
                [SimjectureWin32]::MouseScroll([int]$p.px, [int]$p.py, [int]$p.delta)
                $res = @{ ok = $true }
            }
            "type" {
                Assert-Failsafe $failsafe
                [SimjectureWin32]::TypeUnicode([string]$p.text)
                $res = @{ ok = $true; typed_chars = ([string]$p.text).Length }
            }
            "hotkey" {
                Assert-Failsafe $failsafe
                $vks = [ushort[]]@($p.vks | ForEach-Object { [ushort]$_ })
                [SimjectureWin32]::SendHotkey($vks)
                $res = @{ ok = $true }
            }
            "shutdown" {
                $out = @{ id = $reqId; ok = $true; result = @{ ok = $true } } | ConvertTo-Json -Compress
                [Console]::Out.WriteLine($out)
                [Console]::Out.Flush()
                break
            }
            default { throw "Unknown desktop worker method: $method" }
        }
        $out = @{ id = $reqId; ok = $true; result = $res } | ConvertTo-Json -Depth 6 -Compress
    } catch {
        $out = @{ id = $reqId; ok = $false; error = $_.Exception.Message } | ConvertTo-Json -Compress
    }
    [Console]::Out.WriteLine($out)
    [Console]::Out.Flush()
}
