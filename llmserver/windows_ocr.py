"""Use the desktop's installed OCR languages. No document content goes on the command line."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading

_slot = threading.BoundedSemaphore(1)
_SCRIPT = r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Graphics.Imaging.BitmapDecoder,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null=[Windows.Data.Pdf.PdfDocument,Windows.Data.Pdf,ContentType=WindowsRuntime]
$tasks=[System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object Name -eq 'AsTask'
$convert=$tasks | Where-Object { $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation' + [char]96 + '1' } | Select-Object -First 1
function Wait-Result($op,[type]$type) {
    $t=$convert.MakeGenericMethod($type).Invoke($null,@($op))
    $t.GetAwaiter().GetResult()
}
$engine=[Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (!$engine) {throw 'OCR language pack unavailable'}
function Read-Page($stream) {
    $stream.Seek(0)
    $decoder=Wait-Result ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    if ([double]$decoder.PixelWidth * $decoder.PixelHeight -gt 12000000) {throw 'Image too large'}
    $bitmap=Wait-Result ($decoder.GetSoftwareBitmapAsync([Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8,
        [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied)) ([Windows.Graphics.Imaging.SoftwareBitmap])
    try {
        $result=Wait-Result ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        ($result.Lines | ForEach-Object Text) -join [Environment]::NewLine
    } finally { $bitmap.Dispose() }
}
$file=Wait-Result ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:LOCAL_OCR_SOURCE)) ([Windows.Storage.StorageFile])
$out=@{}
if ($env:LOCAL_OCR_PAGES) {
    $pdf=Wait-Result ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($file)) ([Windows.Data.Pdf.PdfDocument])
    foreach ($n in $env:LOCAL_OCR_PAGES.Split(',')) {
        $page=$pdf.GetPage([int]$n)
        $stream=[Windows.Storage.Streams.InMemoryRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime]::new()
        try {
            $opts=[Windows.Data.Pdf.PdfPageRenderOptions]::new()
            $scale=2000/[Math]::Max([double]$page.Size.Width,[double]$page.Size.Height)
            $opts.DestinationWidth=[Math]::Max(1,[int]($page.Size.Width*$scale))
            $opts.DestinationHeight=[Math]::Max(1,[int]($page.Size.Height*$scale))
            $action=$tasks | Where-Object { $_.GetParameters().Count -eq 1 -and
                $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' } | Select-Object -First 1
            $action.Invoke($null,@($page.RenderToStreamAsync($stream,$opts))).Wait()
            $out[$n]=Read-Page $stream
        } finally { $stream.Dispose(); $page.Dispose() }
    }
} else {
    $stream=Wait-Result ($file.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
    try { $out['0']=Read-Page $stream } finally { $stream.Dispose() }
}
ConvertTo-Json -InputObject $out -Compress
"""


def recognize(data, pages=None):
    if os.name != "nt":
        raise ValueError("Local OCR needs Windows with an installed recognition language.")
    if pages is not None and (not 1 <= len(pages) <= 12 or any(type(i) is not int or i < 0 for i in pages)):
        raise ValueError("Split scanned PDFs into batches of up to 12 pages.")
    if not _slot.acquire(timeout=10):
        raise ValueError("OCR is busy. Please retry shortly.")
    try:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / ("input.pdf" if pages else "input.png")
            path.write_bytes(data)
            env = dict(os.environ, LOCAL_OCR_SOURCE=str(path), LOCAL_OCR_PAGES=",".join(map(str, pages or [])))
            exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            result = subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-Command", _SCRIPT],
                                    capture_output=True, env=env, timeout=90, creationflags=subprocess.CREATE_NO_WINDOW)
            if result.returncode:
                raise ValueError("Windows OCR failed. Check the language pack and image size (12 MP maximum).")
            return {int(i): text for i, text in json.loads(result.stdout.decode("utf-8-sig")).items()}
    except (subprocess.SubprocessError, OSError) as exc:
        raise ValueError("Windows OCR was unavailable or timed out.") from exc
    finally:
        _slot.release()
