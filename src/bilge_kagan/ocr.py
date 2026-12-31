"""Taranmış sayfalardaki metni Windows'un kendi OCR'ıyla tanır; hiçbir şey indirilmez, hiçbir şey dışarı gönderilmez.

Windows.Media.Ocr'a pywebview'in de kullandığı pythonnet ile ulaşılır. pythonnet WinRT türlerini doğrudan
içe aktaramadığı için işlevler .NET yansımasıyla çağrılır."""

from __future__ import annotations

import threading
from functools import cache
from pathlib import Path
from typing import Any

import pypdfium2
from local_library.servers.library.extract import _PDFIUM

DPI = 150  # gürültülü Türkçe sayfalarda kelimelerin %98-99'u doğru; 200 ve 300 dpi belirgin iyileşme getirmedi, yavaşlattı
MAX_SIDE = 4000  # piksel: poster boyutundaki sayfalar küçültülür
_lock = threading.Lock()


class _Engine:
    def __init__(self) -> None:
        import clr

        clr.AddReference("System.Core")
        clr.AddReference("System.Runtime.WindowsRuntime")
        import System
        from System import Array, Type

        def winrt(name: str) -> Any:
            return Type.GetType(f"Windows.{name}, Windows.Foundation, ContentType=WindowsRuntime", True)

        def method(owner: Any, name: str, parameters: int, first: str = "") -> Any:
            return next(
                m
                for m in owner.GetMethods()
                if m.Name == name
                and m.GetParameters().Length == parameters
                and (not first or m.GetParameters()[0].ParameterType.Name == first)
            )

        def typed(generic: Any, kind: Any) -> Any:
            return generic.MakeGenericMethod(Array[Type]([kind]))

        self.System = System
        ocr, bitmap = winrt("Media.Ocr.OcrEngine"), winrt("Graphics.Imaging.SoftwareBitmap")
        result, line = winrt("Media.Ocr.OcrResult"), winrt("Media.Ocr.OcrLine")
        buffers = Type.GetType(
            "System.Runtime.InteropServices.WindowsRuntime.WindowsRuntimeBufferExtensions, System.Runtime.WindowsRuntime, "
            "Version=4.0.0.0, Culture=neutral, PublicKeyToken=b77a5c561934e089",
            True,
        )
        tasks = Type.GetType(
            "System.WindowsRuntimeSystemExtensions, System.Runtime.WindowsRuntime, "
            "Version=4.0.0.0, Culture=neutral, PublicKeyToken=b77a5c561934e089",
            True,
        )
        import System.Linq

        self._as_buffer = method(buffers, "AsBuffer", 1)
        self._as_task = typed(method(tasks, "AsTask", 1, "IAsyncOperation`1"), result)
        self._to_array = typed(method(clr.GetClrType(System.Linq.Enumerable), "ToArray", 1), line)
        self._bitmap = method(bitmap, "CreateCopyFromBuffer", 4)
        self._gray = System.Enum.Parse(winrt("Graphics.Imaging.BitmapPixelFormat"), "Gray8")
        self._recognize = ocr.GetMethod("RecognizeAsync")
        self._lines, self._text = result.GetProperty("Lines"), line.GetProperty("Text")
        turkish = System.Activator.CreateInstance(winrt("Globalization.Language"), self._args("tr"))
        self._engine = self._call(ocr.GetMethod("TryCreateFromLanguage"), turkish)
        if self._engine is None:  # Türkçe paketi kurulu değil: Windows'un kullandığı diller
            self._engine = self._call(ocr.GetMethod("TryCreateFromUserProfileLanguages"))
        if self._engine is None:
            raise RuntimeError("Windows'ta kurulu OCR dili yok.")

    def _args(self, *values: Any) -> Any:
        return self.System.Array[self.System.Object](list(values))

    def _call(self, method: Any, *values: Any) -> Any:
        return method.Invoke(None, self._args(*values))

    def read(self, pixels: bytes, width: int, height: int) -> str:
        """Gri tonlu görüntüdeki satırlar."""
        System = self.System
        buffer = self._call(self._as_buffer, System.Array[System.Byte](pixels))
        bitmap = self._call(self._bitmap, buffer, self._gray, System.Int32(width), System.Int32(height))
        task = self._call(self._as_task, self._recognize.Invoke(self._engine, self._args(bitmap)))
        task.Wait()
        lines = self._call(self._to_array, self._lines.GetValue(task.Result))
        return "\n".join(self._text.GetValue(line) for line in lines)


@cache
def _engine() -> _Engine | None:
    try:
        return _Engine()
    except Exception as e:  # eski Windows, eksik dil paketi: OCR'sız devam edilir
        print(f"OCR kullanılamıyor: {e}")
        return None


def available() -> bool:
    with _lock:
        return _engine() is not None


def page_count(path: Path) -> int:
    with _PDFIUM:
        doc = pypdfium2.PdfDocument(path)
        try:
            return len(doc)
        finally:
            doc.close()


def read_page(path: Path, number: int) -> str:
    """PDF sayfasının (1'den başlar) görüntüsündeki metin."""
    with _PDFIUM:
        doc = pypdfium2.PdfDocument(path)
        try:
            try:
                page = doc[number - 1]
            except pypdfium2.PdfiumError:  # bozuk sayfa: belgenin kalanı okunsun
                return ""
            scale = min(DPI / 72, MAX_SIDE / max(page.get_size()))
            pixels = page.render(scale=scale, grayscale=True).to_numpy()
            height, width = pixels.shape[:2]
            raw = pixels.tobytes()  # satır sonu dolgusu olmadan
        finally:
            doc.close()
    with _lock:
        return _engine().read(raw, width, height)
