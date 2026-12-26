"""Windows user folders, read-only prerequisite checks and per-user shortcuts."""
from __future__ import annotations
import ctypes
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import uuid

GIB = 1024**3


def known_folder(number, fallback):
    if os.name == 'nt':
        path = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, number, None, 0, path) == 0 and path.value:
            return Path(path.value)
    return Path(fallback)


def directories(home=None, local=None, docs=None, desktop=None):
    home = Path(home or Path.home())
    local = Path(local or os.environ.get('LOCALAPPDATA') or home/'AppData'/'Local')
    docs = Path(docs or known_folder(5, home/'Documents'))
    desktop = Path(desktop or known_folder(16, home/'Desktop'))
    models = docs/'ChatGPT'/'로컬 모델'
    return dict(home=home, local=local, docs=docs, desktop=desktop, models_root=models,
                desk=local/'Programs'/'ModelDesk'/'2.0.0', cache=local/'ModelDeskSetup',
                atomic=local/'AtomicChat-Qwen4', codex_io=home/'Tools'/'codex-io'/'v1.0.0',
                fast=models/'Mistral-5-Nano-Fast', m95=models/'Mistral-5-Nano-95B-Uncensored',
                glimmer=models/'Glimmer-1.5-Turbo')


def _powershell(script, extra=None):
    ps = Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    command = "$ErrorActionPreference='Stop';[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"+script
    return subprocess.run([str(ps),'-NoLogo','-NoProfile','-NonInteractive','-Command',command],
                          env={**os.environ, **(extra or {})}, check=True, timeout=25,
                          stdin=subprocess.DEVNULL,capture_output=True,encoding='utf-8',
                          errors='replace', creationflags=subprocess.CREATE_NO_WINDOW).stdout.strip()


def hardware(roots):
    warnings = []
    cpu = os.environ.get('PROCESSOR_IDENTIFIER','확인 필요')
    gpu = driver = '확인 필요'
    ram = 0
    if os.name == 'nt':
        total = ctypes.c_ulonglong()
        if ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(total)):
            ram = round(total.value / 1024**2,1)
        try:
            details = json.loads(_powershell("""
$cards = @(Get-CimInstance Win32_VideoController)
[PSCustomObject]@{
    cpu = (Get-CimInstance Win32_Processor | Select-Object -First 1).Name
    gpu = ($cards.Name -join ' / ')
    driver = ($cards.DriverVersion -join ' / ')
} | ConvertTo-Json -Compress
"""))
            cpu = (details['cpu'] or cpu).strip()
            gpu = details['gpu'] or gpu
            driver = details['driver'] or driver
        except (OSError, KeyError, ValueError, subprocess.SubprocessError):
            warnings.append('그래픽 장치 정보를 읽지 못했습니다. AMD 드라이버를 확인하세요.')
    if '8060S' not in gpu.upper():
        warnings.append('Radeon 8060S를 확인하지 못했습니다. 이 PC에서 모델 실행이 지원되지 않을 수 있습니다.')
    if not ram or ram < 120:
        warnings.append('세 모델을 번갈아 사용하려면 시스템 메모리 128GB를 권장합니다.')
    if 'onedrive' in str(roots['docs']).casefold():
        warnings.append('문서 폴더가 OneDrive에 있습니다. 대용량 모델의 동기화와 로컬 여유 공간을 확인하세요.')
    return dict(cpu=cpu,gpu=gpu,driver=driver,ram=ram,warnings=warnings)


def platform_errors():
    if os.name != 'nt':
        return ['Windows 11 x64에서 실행하세요.']
    if sys.getwindowsversion().build < 22000 or platform.machine().upper() not in ('AMD64','X86_64'):
        return ['Windows 11 x64 전용 설치 프로그램입니다.']
    return []


def volume_error(anchor, precise=False):
    if os.name != 'nt':
        return ''
    if not anchor or anchor.startswith('\\\\') or ctypes.windll.kernel32.GetDriveTypeW(anchor) not in (2,3):
        return '로컬 드라이브를 사용하세요. '+anchor
    filesystem = ctypes.create_unicode_buffer(64)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(anchor,None,0,None,None,None,filesystem,len(filesystem))
    if not ok or filesystem.value.upper() in ('FAT','FAT32'):
        return '대용량 파일을 저장할 수 있는 NTFS 드라이브가 필요합니다. '+anchor
    if precise and filesystem.value.upper() not in ('NTFS','REFS'):
        return 'Glimmer 파일 시각 보존을 위해 NTFS 드라이브가 필요합니다. '+anchor
    return ''


def _save_link(path, target):
    """Create a shell link with wide strings on the installer worker thread."""
    ole = ctypes.WinDLL('ole32')
    ptr, integer, wide = ctypes.c_void_p, ctypes.c_int32, ctypes.c_wchar_p
    ole.CoInitializeEx.argtypes = (ptr, integer)
    ole.CoInitializeEx.restype = integer
    ole.CoUninitialize.argtypes = ()
    ole.CoUninitialize.restype = None
    ole.CoCreateInstance.argtypes = (ptr, ptr, integer, ptr, ctypes.POINTER(ptr))
    ole.CoCreateInstance.restype = integer

    def guid(value):
        return (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(value).bytes_le)

    def check(hr, step):
        if hr < 0:
            code = hr & 0xffffffff
            detail = ctypes.FormatError(code & 0xffff if code >> 16 == 0x8007 else hr).strip()
            raise OSError(f'{step} (HRESULT 0x{code:08X}) {detail}')

    def method(obj, index, *types):
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ptr)))[0]
        return ctypes.WINFUNCTYPE(integer, ptr, *types)(table[index])

    clsid = guid('00021401-0000-0000-C000-000000000046')
    shell_iid = guid('000214F9-0000-0000-C000-000000000046')
    file_iid = guid('0000010B-0000-0000-C000-000000000046')
    shell, persist = ptr(), ptr()
    status = ole.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    # RPC_E_CHANGED_MODE means this thread already has a different apartment.
    if status & 0xffffffff != 0x80010106:
        check(status, 'CoInitializeEx')
    try:
        check(ole.CoCreateInstance(clsid, None, 1, shell_iid, ctypes.byref(shell)),
              'CoCreateInstance(IShellLinkW)')
        check(method(shell, 20, wide)(shell, str(target)), 'IShellLinkW.SetPath')
        check(method(shell, 9, wide)(shell, str(target.parent)), 'IShellLinkW.SetWorkingDirectory')
        check(method(shell, 0, ptr, ctypes.POINTER(ptr))(shell, file_iid, ctypes.byref(persist)),
              'QueryInterface(IPersistFile)')
        check(method(persist, 6, wide, integer)(persist, str(path), 1), 'IPersistFile.Save')
    finally:
        if persist:
            method(persist, 2)(persist)  # IUnknown.Release
        if shell:
            method(shell, 2)(shell)
        if status >= 0:
            ole.CoUninitialize()


def _new_link(link, target):
    # Publish only a complete .lnk. Windows rename refuses to overwrite any
    # shortcut created by another process while the COM object was saving.
    link.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=link.parent, prefix='md-', suffix='.lnk')
    os.close(fd)
    temp = Path(name)
    try:
        _save_link(temp, target)
        if not temp.stat().st_size:
            raise OSError('저장된 바로가기 파일이 비어 있습니다.')
        try:
            os.rename(temp, link)
        except FileExistsError:
            pass
    finally:
        temp.unlink(missing_ok=True)


def shortcuts(roots, selected):
    """Preserve existing desktop links and report failures individually."""
    if os.name != 'nt':
        return []
    items = [
        ('Model Desk',roots['desk']/'Start.cmd'),
        ('Model Desk Terminal',roots['desk']/'Terminal.cmd'),
    ]
    if 'qwen' in selected:
        items.append(('Qwen4 제어센터',roots['docs']/'Qwen4-ControlCenter/QwenHub.exe'))
    if 'mistral' in selected:
        items.append(('미스트랄 제어센터',roots['fast']/'center/MistralCenter.exe'))
    if 'glimmer' in selected:
        items.extend([('Glimmer 1.5 Turbo',roots['glimmer']/'Glimmer.cmd'),
                      ('Glimmer 1.5 Code',roots['glimmer']/'Glimmer-Code.cmd')])
    warnings = []
    for name, target in items:
        link = roots['desktop']/(name+'.lnk')
        try:
            if not target.is_file():
                warnings.append('바로가기 대상이 없습니다. '+str(target))
            elif not os.path.lexists(link):
                _new_link(link, target)
        except (OSError, ValueError, ctypes.ArgumentError) as exc:
            warnings.append(f'바로가기를 만들지 못했습니다. {link} ({exc}) 직접 실행 파일은 {target}입니다.')
    return warnings
