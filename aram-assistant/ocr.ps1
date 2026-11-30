param([string]$Path, [switch]$Json, [switch]$Server, [int]$Scale = 3)

# -Json：输出 {"scale":3,"language":"zh-Hans-CN","lines":[{"text","x","y","w","h"}...]}，
# 坐标为放大后图像的像素（除以 scale 即原图像素），供上层按「字号」区分卡牌大字与聊天/计分板小字。
# 不加 -Json 时保持旧行为：每行一条纯文本。
# -Server：常驻模式。WinRT 与识别器只加载一次（省掉每帧约 0.5s 的 powershell 冷启动），
# 从 stdin 逐行读请求："J\t<路径>" 带坐标 / "T\t<路径>" 纯文本；每个请求回一行 JSON：
# J -> {"scale","language","count","lines"}，T -> {"text"}，出错 -> {"error"}。stdin 关闭即退出。
# -Scale：放大倍数，默认 3（见 Invoke-Ocr 里的实测说明）。

# Windows built-in OCR (Windows.Media.Ocr). No third-party binaries required.
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::InputEncoding = New-Object System.Text.UTF8Encoding($false)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime

    $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    })[0]

    function Await($WinRtTask, $ResultType) {
        $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
        $netTask = $asTask.Invoke($null, @($WinRtTask))
        $netTask.Wait(-1) | Out-Null
        return $netTask.Result
    }

    [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime] | Out-Null
    [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage, ContentType = WindowsRuntime] | Out-Null
    [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
    [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
    [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
    [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType = WindowsRuntime] | Out-Null
    Add-Type -AssemblyName System.Drawing

    $langs = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages
    if ($null -eq $langs -or $langs.Count -eq 0) {
        if ($Server) { exit 2 }
        Write-Output '__OCR_UNAVAILABLE__'
        exit 2
    }

    # 国服客户端是中文卡牌名，优先用中文识别器；没有中文包再退回系统语言。
    $engine = $null
    $zh = $langs | Where-Object { $_.LanguageTag -like 'zh*' } | Select-Object -First 1
    if ($null -ne $zh) {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($zh)
    }
    if ($null -eq $engine) {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    }
    if ($null -eq $engine) {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($langs[0])
    }
    if ($null -eq $engine) {
        if ($Server) { exit 2 }
        Write-Output '__OCR_UNAVAILABLE__'
        exit 2
    }

    function Invoke-Ocr([string]$imgPath, [string]$tmpName) {
        # 卡牌字要放大到约 80px 高 Windows OCR 才读得稳（实测 2150x864 的取景框：放大 2 倍时
        # 三张卡只读出 0~1 张，放大 3 倍 11 帧全部读出），但放大后的图任一边超过约 4000px 时引擎
        # 会把它再缩小一半（等于白放大），别的 Windows 版本更是直接超过 OcrEngine.MaxImageDimension 报错。
        # 所以放大后按上限切块分别识别，再把坐标换算回放大图的坐标，输出协议不变。
        $scale = [math]::Max(1, $Scale)
        $maxDim = 2600
        try { $maxDim = [int][Windows.Media.Ocr.OcrEngine]::MaxImageDimension } catch { }
        if ($maxDim -lt 400) { $maxDim = 2600 }
        $cap = [int][math]::Floor(([math]::Min(4000, $maxDim)) / $scale)
        $srcImg = $null
        $imgW = 0; $imgH = 0
        $tiles = New-Object System.Collections.ArrayList
        $tag = [System.IO.Path]::GetFileNameWithoutExtension($tmpName)
        $tmpDir = [System.IO.Path]::GetTempPath()
        try {
            $srcImg = [System.Drawing.Image]::FromFile($imgPath)
            $imgW = $srcImg.Width; $imgH = $srcImg.Height
            # 每块放大后的边长不超过 cap；相邻块重叠 1/4，保证任何一行字至少在一块里是完整的
            $tileW = [math]::Min($imgW, $cap)
            $tileH = [math]::Min($imgH, $cap)
            $xs = @(0); $ys = @(0)
            if ($tileW -lt $imgW) {
                $step = $tileW - [int][math]::Floor($tileW / 4)
                $xs = @(); for ($s = 0; ($s + $tileW) -lt $imgW; $s += $step) { $xs += $s }
                $xs += ($imgW - $tileW)
            }
            if ($tileH -lt $imgH) {
                $step = $tileH - [int][math]::Floor($tileH / 4)
                $ys = @(); for ($s = 0; ($s + $tileH) -lt $imgH; $s += $step) { $ys += $s }
                $ys += ($imgH - $tileH)
            }
            foreach ($y0 in $ys) {
                foreach ($x0 in $xs) {
                    $bmp = New-Object System.Drawing.Bitmap(($tileW * $scale), ($tileH * $scale))
                    $gfx = [System.Drawing.Graphics]::FromImage($bmp)
                    $gfx.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
                    $gfx.DrawImage($srcImg,
                        (New-Object System.Drawing.Rectangle(0, 0, ($tileW * $scale), ($tileH * $scale))),
                        (New-Object System.Drawing.Rectangle($x0, $y0, $tileW, $tileH)),
                        [System.Drawing.GraphicsUnit]::Pixel)
                    $gfx.Dispose()
                    $tp = [System.IO.Path]::Combine($tmpDir, ('{0}_{1}_{2}_{3}.bmp' -f $tag, $PID, $y0, $x0))
                    $bmp.Save($tp, [System.Drawing.Imaging.ImageFormat]::Bmp)
                    $bmp.Dispose()
                    [void]$tiles.Add(@{ x = $x0; y = $y0; w = $tileW; h = $tileH; path = $tp })
                }
            }
        } catch {
            foreach ($t in $tiles) { Remove-Item $t.path -ErrorAction SilentlyContinue }
            $tiles.Clear()
            $scale = 1
            [void]$tiles.Add(@{ x = 0; y = 0; w = $imgW; h = $imgH; path = $imgPath })
        } finally {
            if ($srcImg) { $srcImg.Dispose() }
        }

        $items = New-Object System.Collections.ArrayList
        foreach ($t in $tiles) {
            $stream = $null
            $bitmap = $null
            try {
                $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($t.path)) ([Windows.Storage.StorageFile])
                $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
                $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
                $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
                $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
            } finally {
                if ($stream) { $stream.Dispose() }
                if ($bitmap) { $bitmap.Dispose() }
                if ($t.path -ne $imgPath) { Remove-Item $t.path -ErrorAction SilentlyContinue }
            }
            $left = $t.x * $scale; $top = $t.y * $scale
            $edgeW = $t.w * $scale; $edgeH = $t.h * $scale
            foreach ($line in $result.Lines) {
                $words = $line.Words
                if ($null -eq $words -or $words.Count -eq 0) { continue }
                $minX = [double]::MaxValue; $minY = [double]::MaxValue
                $maxX = 0.0; $maxY = 0.0
                foreach ($wd in $words) {
                    $r = $wd.BoundingRect
                    if ($r.X -lt $minX) { $minX = $r.X }
                    if ($r.Y -lt $minY) { $minY = $r.Y }
                    if (($r.X + $r.Width) -gt $maxX) { $maxX = $r.X + $r.Width }
                    if (($r.Y + $r.Height) -gt $maxY) { $maxY = $r.Y + $r.Height }
                }
                if ($tiles.Count -gt 1) {
                    # 贴着切块边的行是被切开读到的一半，丢弃；它完整落在哪一块，就由那一块负责输出
                    if ($t.x -gt 0 -and $minX -lt 4) { continue }
                    if (($t.x + $t.w) -lt $imgW -and $maxX -gt ($edgeW - 4)) { continue }
                    if ($t.y -gt 0 -and $minY -lt 4) { continue }
                    if (($t.y + $t.h) -lt $imgH -and $maxY -gt ($edgeH - 4)) { continue }
                }
                [void]$items.Add([pscustomobject]@{
                    text = $line.Text
                    x = [math]::Round($left + $minX, 1)
                    y = [math]::Round($top + $minY, 1)
                    w = [math]::Round($maxX - $minX, 1)
                    h = [math]::Round($maxY - $minY, 1)
                })
            }
        }
        # 重叠区里同一行会在两块里各读一次：位置几乎重合的只留先读到的那条
        $sorted = @($items | Sort-Object @{ Expression = { [double]$_.y } }, @{ Expression = { [double]$_.x } })
        $merged = New-Object System.Collections.ArrayList
        foreach ($it in $sorted) {
            $dup = $false
            foreach ($k in $merged) {
                if ([math]::Abs($k.y - $it.y) -ge [math]::Max(6.0, ([math]::Max($k.h, $it.h)) * 0.5)) { continue }
                $ov = ([math]::Min(($k.x + $k.w), ($it.x + $it.w))) - ([math]::Max($k.x, $it.x))
                if ($ov -gt (0.6 * [math]::Min($k.w, $it.w))) { $dup = $true; break }
            }
            if (-not $dup) { [void]$merged.Add($it) }
        }
        return @{ scale = $scale; lines = @($merged) }
    }

    function Format-Lines($lines, $scale) {
        return [pscustomobject]@{ scale = $scale; language = $engine.RecognizerLanguage.LanguageTag; count = @($lines).Count; lines = @($lines) }
    }

    if ($Server) {
        while ($true) {
            $req = [Console]::In.ReadLine()
            if ($null -eq $req) { break }
            $req = $req.Trim()
            if ($req -eq '') { continue }
            $tab = $req.IndexOf("`t")
            if ($tab -lt 1) {
                Write-Output '{"error":"bad request"}'
                [Console]::Out.Flush()
                continue
            }
            $mode = $req.Substring(0, $tab)
            $p = $req.Substring($tab + 1)
            try {
                $r = Invoke-Ocr $p 'aram_ocr_srv.png'
                if ($mode -eq 'J') {
                    $payload = Format-Lines $r.lines $r.scale
                    Write-Output (ConvertTo-Json -InputObject $payload -Depth 5 -Compress)
                } else {
                    $txt = (@($r.lines) | ForEach-Object { $_.text }) -join "`n"
                    Write-Output (ConvertTo-Json -InputObject ([pscustomobject]@{ text = $txt }) -Compress)
                }
            } catch {
                $msg = ($_.Exception.Message -replace '[\r\n\t]', ' ')
                Write-Output (ConvertTo-Json -InputObject ([pscustomobject]@{ error = $msg }) -Compress)
            }
            [Console]::Out.Flush()
        }
        exit 0
    }

    $r = Invoke-Ocr $Path 'aram_ocr.png'
    if ($Json) {
        $payload = Format-Lines $r.lines $r.scale
        ConvertTo-Json -InputObject $payload -Depth 5 -Compress
    } else {
        foreach ($line in $r.lines) { Write-Output $line.text }
    }
} catch {
    Write-Output ('__OCR_ERROR__' + $_.Exception.Message)
    exit 3
}
