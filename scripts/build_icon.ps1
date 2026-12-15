# Rebuild the Windows application icon from its vector paths.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$iconFolder = Join-Path $PSScriptRoot '..\resources\icons'
$iconImages = [ordered]@{}
foreach ($size in 16,20,24,32,40,48,64,96,128,256) {
    $image = [Drawing.Bitmap]::new($size, $size)
    $g = [Drawing.Graphics]::FromImage($image)
    $g.SmoothingMode = [Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.ScaleTransform($size / 256.0, $size / 256.0)
    $tile = [Drawing.Drawing2D.GraphicsPath]::new()
    $tile.AddArc(4,4,116,116,180,90)
    $tile.AddArc(136,4,116,116,270,90)
    $tile.AddArc(136,136,116,116,0,90)
    $tile.AddArc(4,136,116,116,90,90)
    $tile.CloseFigure()
    $bg = [Drawing.Drawing2D.LinearGradientBrush]::new([Drawing.Rectangle]::new(0,0,256,256),[Drawing.Color]::FromArgb(94,80,173),[Drawing.Color]::FromArgb(17,17,33),62.0)
    $g.FillPath($bg,$tile)
    $g.DrawPath([Drawing.Pens]::Lavender, $tile)
    $star = [Drawing.Drawing2D.GraphicsPath]::new()
    $star.AddBezier(119,26,130,111,141,116,215,131)
    $star.AddBezier(215,131,141,144,130,153,119,234)
    $star.AddBezier(119,234,108,153,95,144,24,131)
    $star.AddBezier(24,131,95,116,108,111,119,26)
    $g.FillPath([Drawing.Brushes]::White,$star)
    $g.TranslateTransform(165,24)
    $g.ScaleTransform(0.29,0.29)
    $g.FillPath([Drawing.Brushes]::Thistle,$star)
    $stream = [IO.MemoryStream]::new()
    $image.Save($stream,[Drawing.Imaging.ImageFormat]::Png)
    $iconImages[[string]$size] = $stream.ToArray()
    $stream.Dispose()
    $tile.Dispose()
    $star.Dispose()
    $bg.Dispose()
    $g.Dispose()
    $image.Dispose()
}
$buffer = [IO.MemoryStream]::new()
$writer = [IO.BinaryWriter]::new($buffer)
$writer.Write([uint16]0)
$writer.Write([uint16]1)
$writer.Write([uint16]$iconImages.Count)
$offset = 6 + 16 * $iconImages.Count
foreach ($key in $iconImages.Keys) {
    $writer.Write([byte]([int]$key % 256))
    $writer.Write([byte]([int]$key % 256))
    $writer.Write([uint16]0)
    $writer.Write([uint16]1)
    $writer.Write([uint16]32)
    $writer.Write([uint32]$iconImages[$key].Length)
    $writer.Write([uint32]$offset)
    $offset += $iconImages[$key].Length
}
foreach ($bytes in $iconImages.Values) { $writer.Write($bytes) }
[IO.File]::WriteAllBytes((Join-Path $iconFolder 'astra-v2.ico'),$buffer.ToArray())
[IO.File]::WriteAllBytes((Join-Path $iconFolder 'astra-v2.png'),$iconImages['256'])
$writer.Dispose()
$buffer.Dispose()
