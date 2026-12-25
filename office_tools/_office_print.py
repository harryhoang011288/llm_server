"""Optional, local print-layout PDF export. A renderer never runs outside its private Linux sandbox."""
import io
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tempfile
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from llmserver.extract import MAX_FILE_BYTES
from llmserver.office_base import OfficeError
from ._mcp_tables import require
from ._xlsx import package, xml

MAIN = {"docx": "word/document.xml", "pptx": "ppt/presentation.xml", "xlsx": "xl/workbook.xml"}
KIND = {"docx": "wordprocessingml.document", "pptx": "presentationml.presentation", "xlsx": "spreadsheetml.sheet"}
FILTER = {"docx": "writer", "pptx": "impress", "xlsx": "calc"}
UNAVAILABLE = ("Print-layout export requires LLM_OFFICE_LIBREOFFICE set to a LibreOffice installation directory, "
               "Linux bubblewrap, prlimit and permission to create private namespaces.")


def preflight(raw, ext):
    """Check package size, active content and linked resources before handing files to the sandbox."""
    parts = package(raw)
    require({MAIN[ext], "[Content_Types].xml", "_rels/.rels"} <= parts.keys(), "Choose a valid Office Open XML file.")
    # Match the actual Office package to the format for which the gateway authorized a read.
    primary = [rel.get("Target", "").removeprefix("/") for rel in xml(parts["_rels/.rels"])
               if rel.get("Type", "").endswith("/officeDocument")]
    types = xml(parts["[Content_Types].xml"])
    expected = f"application/vnd.openxmlformats-officedocument.{KIND[ext]}.main+xml"
    require(primary == [MAIN[ext]] and
            [t.get("ContentType") for t in types if t.get("PartName") == "/" + MAIN[ext]] == [expected] and
            set(MAIN.values()).intersection(parts) == {MAIN[ext]}, "The Office format must match the file extension.")
    require(not any(re.search(r"macroenabled|activex|vbaproject|oleobject", t.get("ContentType", ""), re.I)
                    for t in types), "Use a macro-free file.")
    for path, data in parts.items():
        name = path.casefold()
        require(not PurePosixPath(path).is_absolute() and ".." not in path.split("/") and "\\" not in path and
                not any(s in name for s in ("macrosheet", "vbaproject", "externallink", "activex",
                                            "embeddings/", "connections.xml", "querytables/", "_xmlsignatures/")),
                "Remove embedded objects, connections, macros or signatures before printing.")
        if name.endswith(".rels"):
            for rel in xml(data):
                target = rel.get("Target", "").strip()
                require(not rel.get("Type", "").casefold().endswith(
                    ("/vbaproject", "/oleobject", "/package", "/control", "/externallink", "/afchunk")),
                    "Remove embedded objects and active content before printing.")
                require(rel.get("TargetMode", "Internal") == "Internal" and
                        not re.search(r"[:\\]|^//", target), "Remove external links before printing.")
        if name.endswith(".xml"):
            require(not re.search(rb"\b(?:DDEAUTO|DDE|INCLUDETEXT|INCLUDEPICTURE|WEBSERVICE|RTD)\b", data, re.I),
                    "Remove external fields before printing.")


def command(root, source, output, ext):
    # Bind only the runtime, fonts, input and a fresh output directory. No home, application data, network,
    # inherited credentials, shell interpolation or shared LibreOffice process. Never retry without isolation.
    runtime = ["/usr/bin", "/usr/lib", "/usr/lib64", "/usr/share/fonts", "/usr/share/fontconfig",
               "/usr/share/libreoffice", "/usr/share/locale", "/etc/fonts", "/etc/ld.so.cache"]
    # Keep the distribution's relative symlinks between /usr/lib and /usr/share intact.
    office = "/usr/lib/libreoffice" if root == Path("/usr/lib/libreoffice") else "/office"
    return [
        "/usr/bin/bwrap", "--unshare-all", "--unshare-user", "--disable-userns", "--hostname", "office",
        "--die-with-parent", "--new-session", "--cap-drop", "ALL",
        *(arg for path in runtime for arg in ("--ro-bind-try", path, path)),
        "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
        *(["--ro-bind", str(root), office] if office == "/office" else []),
        "--proc", "/proc", "--dev", "/dev", "--size", "268435456", "--tmpfs", "/tmp",
        "--ro-bind", str(source), f"/input/source.{ext}", "--bind", str(output), "/out", "--chdir", "/tmp",
        "--", "/usr/bin/prlimit", "--as=8589934592", "--cpu=35", "--core=0", f"--fsize={MAX_FILE_BYTES}", "--",
        f"{office}/program/soffice", "-env:UserInstallation=file:///tmp/isolated", "--headless", "--norestore",
        "--nologo", "--nodefault", "--convert-to", f"pdf:{FILTER[ext]}_pdf_Export", "--outdir", "/out",
        f"/input/source.{ext}"]


def print_pdf(raw, ext):
    from pypdf import PdfReader
    try:
        preflight(raw, ext)
    except OfficeError:
        raise
    except (BadZipFile, ParseError, ValueError, RuntimeError) as exc:
        raise OfficeError("INVALID_ARGUMENT", "Use a valid, unencrypted Office Open XML file within size limits.") from exc
    root = Path(os.environ.get("LLM_OFFICE_LIBREOFFICE", ""))
    if (sys.platform != "linux" or not root.is_absolute() or not (root/"program/soffice").is_file()
            or not (root/"program/soffice.bin").is_file() or not (root/"share").is_dir()):
        raise OfficeError("RENDERER_UNAVAILABLE", UNAVAILABLE)
    try:
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)/f"source.{ext}"
            source.write_bytes(raw)
            output = Path(folder)/"output"
            output.mkdir()
            result = subprocess.run(command(root, source, output, ext), timeout=45,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    env={"HOME": "/tmp", "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "TZ": "UTC",
                                         "MAX_CONCURRENCY": "2", "MALLOC_ARENA_MAX": "2", "SAL_USE_VCLPLUGIN": "svp",
                                         "SAL_DISABLE_OPENCL": "1", "OMP_NUM_THREADS": "1"})
            if result.returncode:
                raise OfficeError("RENDERER_UNAVAILABLE", UNAVAILABLE)
            path = output/"source.pdf"
            require(path.exists() and stat.S_ISREG(path.lstat().st_mode) and 0 < path.stat().st_size <= MAX_FILE_BYTES,
                    "The renderer could not produce a bounded PDF.")
            data = path.read_bytes()
    except subprocess.TimeoutExpired as exc:
        raise OfficeError("RENDER_TIMEOUT", "PDF conversion timed out. Choose a smaller file.") from exc
    except OSError as exc:
        raise OfficeError("RENDERER_UNAVAILABLE", UNAVAILABLE) from exc
    require(data.startswith(b"%PDF-") and b"%%EOF" in data[-1024:], "Incomplete PDF export.")
    pdf = PdfReader(io.BytesIO(data))
    require(not pdf.is_encrypted and 1 <= len(pdf.pages) <= 500, "Export at most 500 readable pages.")
    return data
