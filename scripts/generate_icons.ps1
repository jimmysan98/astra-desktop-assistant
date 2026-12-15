Add-Type -AssemblyName System.Drawing

if ($PSScriptRoot) {
    $root = Split-Path -Parent $PSScriptRoot
} else {
    $root = (Get-Location).Path
}
$iconsDir = Join-Path $root "resources\icons"
$assetsDir = Join-Path $root "ui\assets"

if (!(Test-Path $iconsDir)) { New-Item -ItemType Directory -Force -Path $iconsDir | Out-Null }
if (!(Test-Path $assetsDir)) { New-Item -ItemType Directory -Force -Path $assetsDir | Out-Null }

function Create-AstraIconBitmap([int]$size) {
    $bmp = New-Object System.Drawing.Bitmap($size, $size, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
    $g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
    $g.Clear([System.Drawing.Color]::Transparent)

    $center = $size / 2.0
    $scale = $size / 100.0

    # Draw dark translucent base hex background
    $hexPoints = @(
        [System.Drawing.PointF]::new($center, 4.0 * $scale),
        [System.Drawing.PointF]::new($size - 4.0 * $scale, 28.0 * $scale),
        [System.Drawing.PointF]::new($size - 4.0 * $scale, 72.0 * $scale),
        [System.Drawing.PointF]::new($center, $size - 4.0 * $scale),
        [System.Drawing.PointF]::new(4.0 * $scale, 72.0 * $scale),
        [System.Drawing.PointF]::new(4.0 * $scale, 28.0 * $scale)
    )
    $bgBrush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(235, 18, 22, 28))
    $g.FillPolygon($bgBrush, $hexPoints)

    # Outer cyan rim
    $rimPen = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(240, 0, 245, 255), [Math]::Max(2.0 * $scale, 1.0))
    $g.DrawPolygon($rimPen, $hexPoints)

    # Outer orbit ring
    $ringPen = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(180, 92, 184, 232), [Math]::Max(1.8 * $scale, 1.0))
    $g.DrawEllipse($ringPen, [float]($center - 36.0 * $scale), [float]($center - 36.0 * $scale), [float](72.0 * $scale), [float](72.0 * $scale))

    # Purple secondary ring
    $purpPen = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(160, 192, 132, 252), [Math]::Max(1.2 * $scale, 1.0))
    $g.DrawEllipse($purpPen, [float]($center - 27.0 * $scale), [float]($center - 27.0 * $scale), [float](54.0 * $scale), [float](54.0 * $scale))

    # Astra 4-pointed diamond star
    $top = [System.Drawing.PointF]::new($center, 12.0 * $scale)
    $right = [System.Drawing.PointF]::new($size - 12.0 * $scale, $center)
    $bottom = [System.Drawing.PointF]::new($center, $size - 12.0 * $scale)
    $left = [System.Drawing.PointF]::new(12.0 * $scale, $center)
    $cTopRight = [System.Drawing.PointF]::new($center + 9.0 * $scale, $center - 9.0 * $scale)
    $cBottomRight = [System.Drawing.PointF]::new($center + 9.0 * $scale, $center + 9.0 * $scale)
    $cBottomLeft = [System.Drawing.PointF]::new($center - 9.0 * $scale, $center + 9.0 * $scale)
    $cTopLeft = [System.Drawing.PointF]::new($center - 9.0 * $scale, $center - 9.0 * $scale)

    $starPoints = @($top, $cTopRight, $right, $cBottomRight, $bottom, $cBottomLeft, $left, $cTopLeft)
    $starBrush = New-Object System.Drawing.Drawing2D.LinearGradientBrush(
        [System.Drawing.PointF]::new(0, 0),
        [System.Drawing.PointF]::new($size, $size),
        [System.Drawing.Color]::FromArgb(255, 0, 245, 255),
        [System.Drawing.Color]::FromArgb(255, 121, 40, 202)
    )
    $g.FillPolygon($starBrush, $starPoints)

    # Jarvis Arc Reactor Core (Golden Glowing Center)
    $corePen = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(255, 245, 158, 11), [Math]::Max(1.5 * $scale, 1.0))
    $g.DrawEllipse($corePen, [float]($center - 9.0 * $scale), [float]($center - 9.0 * $scale), [float](18.0 * $scale), [float](18.0 * $scale))

    $goldBrush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(255, 255, 200, 50))
    $g.FillEllipse($goldBrush, [float]($center - 6.0 * $scale), [float]($center - 6.0 * $scale), [float](12.0 * $scale), [float](12.0 * $scale))

    # Bright White Energy Pip
    $whiteBrush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(255, 255, 255, 255))
    $g.FillEllipse($whiteBrush, [float]($center - 2.5 * $scale), [float]($center - 2.5 * $scale), [float](5.0 * $scale), [float](5.0 * $scale))

    $g.Dispose()
    return $bmp
}

# Generate 256x256 master PNG
$masterBmp = Create-AstraIconBitmap 256
$png1 = Join-Path $iconsDir "astra.png"
$png2 = Join-Path $assetsDir "astra.png"
$masterBmp.Save($png1, [System.Drawing.Imaging.ImageFormat]::Png)
$masterBmp.Save($png2, [System.Drawing.Imaging.ImageFormat]::Png)
Write-Host "Generated PNGs: $png1, $png2"

# Generate multi-res Windows ICO
$sizes = @(16, 24, 32, 48, 64, 128, 256)
$iconData = New-Object System.Collections.Generic.List[byte[]]

foreach ($s in $sizes) {
    $b = Create-AstraIconBitmap $s
    $ms = New-Object System.IO.MemoryStream
    $b.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png)
    $iconData.Add($ms.ToArray())
    $ms.Dispose()
    $b.Dispose()
}

$ico1 = Join-Path $iconsDir "astra.ico"
$fs = [System.IO.File]::Create($ico1)
$bw = New-Object System.IO.BinaryWriter($fs)

# ICONHEADER
$bw.Write([uint16]0) # Reserved
$bw.Write([uint16]1) # 1 = ICO
$bw.Write([uint16]$sizes.Length) # Count

$offset = 6 + (16 * $sizes.Length)

for ($i = 0; $i -lt $sizes.Length; $i++) {
    $s = $sizes[$i]
    $data = $iconData[$i]
    $bWidth = if ($s -ge 256) { [byte]0 } else { [byte]$s }
    $bHeight = if ($s -ge 256) { [byte]0 } else { [byte]$s }

    $bw.Write($bWidth)
    $bw.Write($bHeight)
    $bw.Write([byte]0) # Color palette count
    $bw.Write([byte]0) # Reserved
    $bw.Write([uint16]1) # Color planes
    $bw.Write([uint16]32) # Bits per pixel
    $bw.Write([uint32]$data.Length) # Image size in bytes
    $bw.Write([uint32]$offset) # Offset
    $offset += $data.Length
}

for ($i = 0; $i -lt $sizes.Length; $i++) {
    $bw.Write($iconData[$i])
}

$bw.Flush()
$bw.Dispose()
$fs.Dispose()
$masterBmp.Dispose()

$ico2 = Join-Path $assetsDir "astra.ico"
Copy-Item $ico1 -Destination $ico2 -Force
Write-Host "Generated multi-resolution Windows ICOs: $ico1, $ico2"
