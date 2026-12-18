# Uygulama simgesini çizer: koyu taş zemin üzerinde turkuaz 𐰋 (b²) harfi. Kullanım: powershell -File icon.ps1 bilge-kagan.ico
param([string]$Out)
Add-Type -AssemblyName System.Drawing
$pngs = foreach ($size in 16, 24, 32, 48, 64, 128, 256) {
    $bmp = New-Object Drawing.Bitmap $size, $size
    $g = [Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = 'AntiAlias'
    $r = [single]($size * 0.22); $d = $r * 2; $e = $size - $d
    $path = New-Object Drawing.Drawing2D.GraphicsPath
    $path.AddArc(0, 0, $d, $d, 180, 90); $path.AddArc($e, 0, $d, $d, 270, 90)
    $path.AddArc($e, $e, $d, $d, 0, 90); $path.AddArc(0, $e, $d, $d, 90, 90); $path.CloseFigure()
    $g.FillPath((New-Object Drawing.SolidBrush ([Drawing.Color]::FromArgb(21, 25, 27))), $path)
    $pen = New-Object Drawing.Pen ([Drawing.Color]::FromArgb(92, 192, 198)), ([single]($size * 0.085))
    $pen.StartCap = $pen.EndCap = 'Round'; $pen.LineJoin = 'Round'
    $p = { param($x, $y) New-Object Drawing.PointF ([single]($size * $x)), ([single]($size * $y)) }
    $g.DrawLines($pen, [Drawing.PointF[]]((& $p .30 .82), (& $p .70 .36), (& $p .50 .16), (& $p .30 .36), (& $p .70 .82)))
    $g.Dispose()
    $m = New-Object IO.MemoryStream
    $bmp.Save($m, [Drawing.Imaging.ImageFormat]::Png)
    , @($size, $m.ToArray())
}
$w = New-Object IO.BinaryWriter ([IO.File]::Create((Join-Path (Get-Location) $Out)))
$w.Write([uint16]0); $w.Write([uint16]1); $w.Write([uint16]$pngs.Count)
$at = 6 + 16 * $pngs.Count
foreach ($i in $pngs) {
    $side = [byte]($i[0] % 256)
    $w.Write($side); $w.Write($side); $w.Write([uint16]0); $w.Write([uint16]1); $w.Write([uint16]32)
    $w.Write([uint32]$i[1].Length); $w.Write([uint32]$at); $at += $i[1].Length
}
foreach ($i in $pngs) { $w.Write([byte[]]$i[1]) }
$w.Close()
