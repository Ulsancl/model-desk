"""Windows x64 graphical installer. No elevation, driver changes or background service."""
from __future__ import annotations
import ctypes
import sys
from installer.engine import Engine
from installer.window import run


def main():
    if sys.platform!='win32':
        raise SystemExit('Windows 11 x64에서 실행하세요.')
    check = sys.argv[1:]==['--self-test']
    kernel = ctypes.WinDLL('kernel32',use_last_error=True)
    # Do not pass PyInstaller's private DLL directory to PowerShell or the center.
    if getattr(sys,'frozen',False):
        kernel.SetDllDirectoryW(None)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p,ctypes.c_int,ctypes.c_wchar_p]
    kernel.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel.CreateMutexW(None,0,'Local\\Ulsancl.ModelDesk.Setup.2')
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error()==183:
        if not check:
            ctypes.windll.user32.MessageBoxW(None,'이미 설치 프로그램이 실행 중입니다.','Model Desk',64)
        return 1
    try:
        run(Engine(),smoke=check)
        return 0
    except Exception as exc:
        if not check:
            ctypes.windll.user32.MessageBoxW(None,str(exc),'Model Desk 설치 오류',16)
        return 1
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


if __name__=='__main__':
    raise SystemExit(main())
