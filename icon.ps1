param([Parameter(Mandatory)][string]$Path)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
# Use the same two drawers as the Tk canvas logo.
$bitmap = [Drawing.Bitmap]::new(128,128)
$g = [Drawing.Graphics]::FromImage($bitmap)
$g.SmoothingMode = 'AntiAlias'
$g.ScaleTransform(3.35,3.35)
foreach ($i in 0,1) {
    $y = 3 + $i*17
    $brush = [Drawing.SolidBrush]::new([Drawing.ColorTranslator]::FromHtml(@('#548cff','#1659ed')[$i]))
    $points = [Drawing.Point[]]@(
        [Drawing.Point]::new(6,$y), [Drawing.Point]::new(32,$y),
        [Drawing.Point]::new(36,($y+10)), [Drawing.Point]::new(36,($y+15)),
        [Drawing.Point]::new(2,($y+15)), [Drawing.Point]::new(2,($y+10))
    )
    $g.FillPolygon($brush,$points)
    $g.FillRectangle([Drawing.Brushes]::White,14,($y+9),10,2)
    $brush.Dispose()
}
$g.Dispose()
$handle = $bitmap.GetHicon()
$icon = [Drawing.Icon]::FromHandle($handle)
$stream = [IO.File]::Create($Path)
try {
    $icon.Save($stream)
} finally {
    $stream.Dispose()
    $icon.Dispose()
    $bitmap.Dispose()
    Add-Type -Namespace DataCabinet -Name IconHelper -MemberDefinition '[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool DestroyIcon(System.IntPtr h);'
    $null = [DataCabinet.IconHelper]::DestroyIcon($handle)
}
