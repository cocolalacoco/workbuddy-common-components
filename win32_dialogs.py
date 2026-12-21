# -*- coding: utf-8 -*-
"""Windows 原生文件对话框（ctypes）。

为什么不用 pywebview 的 window.create_file_dialog：
在 Edge WebView2 后端下，js_api 方法跑在后台线程，pywebview 弹的原生
对话框选完文件后窗口对象不销毁，会残留在屏幕上（用户看到的"遗留页面"，
关不掉）。

为什么不用老的 GetOpenFileNameW：
它会缓存"进程第一次调用时传入的 lpstrInitialDir"，之后只要再传入相同的
值，就改用"用户最近一次选择的目录"。于是"选 CAD -> 选模型 -> 再选 CAD"
时，再选 CAD 传的仍是 CAD 目录（等于首次值），对话框却跳到模型目录——
表现为"CAD 路径和模型路径混了"。

因此统一改用 Vista+ 的现代 IFileDialog COM 接口，用 SetFolder 每次精确
指定初始目录，不受任何缓存影响；选完/取消必定销毁窗口。

每个函数返回所选的完整路径字符串；用户取消返回 ""。仅 Windows 可用。
"""
import ctypes
import os
import re
from ctypes import wintypes

# ---- 老式对话框标志（仅作回退） ----
OFN_EXPLORER = 0x00080000
OFN_FILEMUSTEXIST = 0x00001000
OFN_PATHMUSTEXIST = 0x00000800
OFN_HIDEREADONLY = 0x00000004
OFN_NOCHANGEDIR = 0x00000008
OFN_ENABLESIZING = 0x00800000
OFN_DONTADDTORECENT = 0x02000000
OFN_OVERWRITEPROMPT = 0x00000002

# ---- 文件夹选择对话框标志（仅作回退） ----
BIF_RETURNONLYFSDIRS = 0x00000001
BIF_NEWDIALOGSTYLE = 0x00000040
BIF_EDITBOX = 0x00000010
BFFM_INITIALIZED = 1          # SHBrowseForFolder 回调：对话框已初始化
BFFM_SETSELECTIONW = 0x0467   # WM_USER + 103：设置初始选中目录（宽字符）

COINIT_APARTMENTTHREADED = 0x2

# ---- 现代 IFileDialog 常量 ----
HRESULT = ctypes.c_long
PVOID = ctypes.c_void_p
SIGDN_FILESYSPATH = 0x80080000
FOS_OVERWRITEPROMPT = 0x00000002
FOS_NOCHANGEDIR = 0x00000008
FOS_PICKFOLDERS = 0x00000020
FOS_FORCEFILESYSTEM = 0x00000040
FOS_FILEMUSTEXIST = 0x00001000
FOS_DONTADDTORECENT = 0x02000000
CLSCTX_INPROC_SERVER = 0x1


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _mk_guid(text):
    h = text.strip().strip("{}").replace("-", "")
    return GUID(int(h[:8], 16), int(h[8:12], 16), int(h[12:16], 16),
                (ctypes.c_ubyte * 8)(*bytes.fromhex(h[16:32])))


IID_ISHELLITEM = _mk_guid("43826D1E-E718-42EE-BC55-A1E261C37BFE")
CLSID_FILEOPEN = _mk_guid("DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7")
CLSID_FILESAVE = _mk_guid("C0B4E2F3-BA21-4773-8DBA-335EC946EB8B")
IID_IFILEDIALOG = _mk_guid("42B4B51C-CBEA-4AE5-BE45-6AB6C28D6A61")


class COMDLG_FILTERSPEC(ctypes.Structure):
    _fields_ = [("pszName", wintypes.LPCWSTR), ("pszSpec", wintypes.LPCWSTR)]


class OPENFILENAMEW(ctypes.Structure):
    _fields_ = [
        ("lStructSize", wintypes.DWORD),
        ("hwndOwner", wintypes.HWND),
        ("hInstance", wintypes.HINSTANCE),
        ("lpstrFilter", ctypes.c_void_p),
        ("lpstrCustomFilter", ctypes.c_void_p),
        ("nMaxCustFilter", wintypes.DWORD),
        ("nFilterIndex", wintypes.DWORD),
        ("lpstrFile", ctypes.c_void_p),
        ("nMaxFile", wintypes.DWORD),
        ("lpstrFileTitle", ctypes.c_void_p),
        ("nMaxFileTitle", wintypes.DWORD),
        ("lpstrInitialDir", wintypes.LPCWSTR),
        ("lpstrTitle", wintypes.LPCWSTR),
        ("Flags", wintypes.DWORD),
        ("nFileOffset", wintypes.WORD),
        ("nFileExtension", wintypes.WORD),
        ("lpstrDefExt", wintypes.LPCWSTR),
        ("lCustData", wintypes.LPARAM),
        ("lpfnHook", wintypes.LPVOID),
        ("lpTemplateName", wintypes.LPCWSTR),
        ("pvReserved", wintypes.LPVOID),
        ("dwReserved", wintypes.DWORD),
        ("FlagsEx", wintypes.DWORD),
    ]


class BROWSEINFOW(ctypes.Structure):
    _fields_ = [
        ("hwndOwner", wintypes.HWND),
        ("pidlRoot", ctypes.c_void_p),
        ("pszDisplayName", ctypes.c_void_p),
        ("lpszTitle", wintypes.LPCWSTR),
        ("ulFlags", wintypes.UINT),
        ("lpfn", ctypes.c_void_p),
        ("lParam", wintypes.LPARAM),
        ("iImage", ctypes.c_int),
    ]


def _to_filter(file_types):
    parts = []
    for ft in (file_types or ("所有文件 (*.*)",)):
        m = re.match(r"^(.*?)\s*\((.*?)\)\s*$", ft)
        if m:
            name, pattern = m.group(1), m.group(2)
        else:
            name, pattern = ft, "*.*"
        parts.append(name + "\0" + pattern + "\0")
    return "".join(parts) + "\0"


class _ComThread:
    """后台线程弹对话框前初始化 COM，退出时释放（IFileDialog 需要 STA）。"""

    def __enter__(self):
        self._did = False
        try:
            hr = ctypes.windll.ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
            self._did = hr == 0
        except Exception:
            pass
        return self

    def __exit__(self, *a):
        if self._did:
            try:
                ctypes.windll.ole32.CoUninitialize()
            except Exception:
                pass
        return False


def _vtable(ptr):
    return ctypes.cast(ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p)).contents,
                       ctypes.POINTER(ctypes.c_void_p))


def _release(ptr):
    if not ptr:
        return
    try:
        ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(_vtable(ptr)[2])(ptr)
    except Exception:
        pass


def _hr(hr):
    if hr < 0:
        # WinError 需要的是 32 位有符号 HRESULT；直接传负值，不要 & 0xFFFFFFFF
        # （那样会变成超出 c_long 范围的正数，抛 OverflowError 而非 OSError）。
        raise ctypes.WinError(hr)
    return hr


class _IFileDialog:
    """IFileDialog 的精简 vtable 封装（只覆盖用到的 9 个方法）。"""

    def __init__(self, ptr):
        self.p = ptr

    def _m(self, idx, *args, argtypes=(), restype=HRESULT):
        fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(_vtable(self.p)[idx])
        r = fn(self.p, *args)
        if restype == HRESULT:
            return _hr(r)
        return r

    def SetOptions(self, flags):
        self._m(9, wintypes.DWORD(flags), argtypes=(wintypes.DWORD,))

    def SetFolder(self, psi):
        self._m(12, psi, argtypes=(ctypes.c_void_p,))

    def SetFileName(self, name):
        self._m(15, name, argtypes=(wintypes.LPCWSTR,))

    def SetTitle(self, title):
        self._m(17, title, argtypes=(wintypes.LPCWSTR,))

    def SetDefaultExtension(self, ext):
        self._m(22, ext, argtypes=(wintypes.LPCWSTR,))

    def SetFileTypes(self, specs, count):
        self._m(4, wintypes.UINT(count), specs, argtypes=(wintypes.UINT, ctypes.c_void_p))

    def Show(self, hwnd=0):
        self._m(3, wintypes.HWND(hwnd), argtypes=(wintypes.HWND,))

    def GetResult(self):
        out = ctypes.c_void_p()
        self._m(20, ctypes.byref(out), argtypes=(ctypes.POINTER(ctypes.c_void_p),))
        return out.value

    def Release(self):
        _release(self.p)
        self.p = None


def _shell_item_from_path(path):
    fn = ctypes.windll.shell32.SHCreateItemFromParsingName
    fn.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p,
                   ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
    fn.restype = HRESULT
    item = ctypes.c_void_p()
    if _hr(fn(path, None, ctypes.byref(IID_ISHELLITEM), ctypes.byref(item))) < 0:
        return None
    return item.value


def _shell_item_path(item):
    fn = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, wintypes.DWORD,
                            ctypes.POINTER(ctypes.c_void_p))(_vtable(item)[5])
    out = ctypes.c_void_p()
    if _hr(fn(item, SIGDN_FILESYSPATH, ctypes.byref(out))) < 0 or not out.value:
        return ""
    try:
        return ctypes.wstring_at(out.value)
    finally:
        ctypes.windll.ole32.CoTaskMemFree(out.value)


def _make_specs(file_types):
    keep, rows = [], []
    for ft in (file_types or ()):
        m = re.match(r"^(.*?)\s*\((.*?)\)\s*$", ft)
        name, pattern = (m.group(1), m.group(2)) if m else (ft, "*.*")
        n, p = ctypes.c_wchar_p(name), ctypes.c_wchar_p(pattern)
        keep.extend([n, p])           # 保持字符串缓冲区存活
        rows.append(COMDLG_FILTERSPEC(n, p))
    if not rows:
        return None, keep
    return (COMDLG_FILTERSPEC * len(rows))(*rows), keep


def _modern_dialog(kind, initial_dir, file_types, title, default_name=""):
    """用 IFileDialog 弹框；SetFolder 精确指定初始目录，不受 Windows 缓存影响。"""
    with _ComThread():
        clsid = CLSID_FILESAVE if kind == "save" else CLSID_FILEOPEN
        coc = ctypes.windll.ole32.CoCreateInstance
        coc.argtypes = [ctypes.POINTER(GUID), ctypes.c_void_p, wintypes.DWORD,
                        ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
        coc.restype = HRESULT
        ptr = ctypes.c_void_p()
        _hr(coc(ctypes.byref(clsid), None, CLSCTX_INPROC_SERVER,
                ctypes.byref(IID_IFILEDIALOG), ctypes.byref(ptr)))
        dlg = _IFileDialog(ptr)
        try:
            opts = FOS_FORCEFILESYSTEM | FOS_NOCHANGEDIR | FOS_DONTADDTORECENT
            if kind == "save":
                opts |= FOS_OVERWRITEPROMPT
            elif kind == "folder":
                opts |= FOS_PICKFOLDERS
            else:
                opts |= FOS_FILEMUSTEXIST
            dlg.SetOptions(opts)

            # 关键：每次都显式 SetFolder，绕开"首次 lpstrInitialDir"缓存陷阱
            if kind != "save" and initial_dir and os.path.isdir(initial_dir):
                try:
                    psi = _shell_item_from_path(initial_dir)
                    if psi:
                        dlg.SetFolder(psi)
                        _release(psi)
                except Exception:
                    pass

            if title:
                dlg.SetTitle(title)
            if kind == "save" and default_name:
                dlg.SetFileName(default_name)
                ext = os.path.splitext(default_name)[1].lstrip(".")
                if ext:
                    dlg.SetDefaultExtension(ext)
            if kind == "open":
                specs, keep = _make_specs(file_types)
                if specs is not None:
                    dlg.SetFileTypes(specs, len(keep) // 2)

            dlg.Show(0)
            item = dlg.GetResult()
            if not item:
                return ""
            try:
                return _shell_item_path(item)
            finally:
                _release(item)
        finally:
            dlg.Release()


# ---- 老式对话框回退实现（仅当 IFileDialog 不可用时） ----
# GetOpenFileNameW 有个坑：若 lpstrInitialDir 与进程"第一次传的值"相同，
# 它会改用"用户最近一次选的目录"。于是"选 CAD -> 选模型 -> 再选 CAD"
# （再选 CAD 传的仍是 CAD 目录 == 首次值）会跳到模型目录，表现为路径串台。
# 绕开：每次给初始目录附一个递增的 "\.", 规范化后仍是同一目录，但字符串
# 与首次不同，强制 Windows 用我们传的目录。
_dir_nonce = 0


def _decorate_initial_dir(initial_dir):
    global _dir_nonce
    if not initial_dir:
        return initial_dir
    _dir_nonce += 1
    return initial_dir.rstrip("\\/") + ("\\." * _dir_nonce)


def _base_ofn(filter_str, initial_dir, title):
    ofn = OPENFILENAMEW()
    ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
    ofn.hwndOwner = None
    ofn.lpstrFilter = ctypes.cast(filter_str, ctypes.c_void_p)
    ofn.nFilterIndex = 1
    ofn.lpstrInitialDir = _decorate_initial_dir(initial_dir) or None
    ofn.lpstrTitle = title or None
    ofn.Flags = (OFN_EXPLORER | OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST |
                 OFN_HIDEREADONLY | OFN_NOCHANGEDIR | OFN_ENABLESIZING |
                 OFN_DONTADDTORECENT)
    return ofn


def _legacy_open_file(initial_dir="", file_types=None, title="打开"):
    with _ComThread():
        filt = ctypes.create_unicode_buffer(_to_filter(file_types))
        buf = ctypes.create_unicode_buffer(32768)
        ofn = _base_ofn(filt, initial_dir, title)
        ofn.lpstrFile = ctypes.cast(buf, ctypes.c_void_p)
        ofn.nMaxFile = len(buf)
        ok = ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(ofn))
        return buf.value if ok else ""


def _legacy_save_file(initial_dir="", default_name="", file_types=None, title="另存为"):
    with _ComThread():
        filt = ctypes.create_unicode_buffer(_to_filter(file_types))
        buf = ctypes.create_unicode_buffer(32768)
        if default_name:
            buf.value = default_name
        ofn = _base_ofn(filt, initial_dir, title)
        ofn.lpstrFile = ctypes.cast(buf, ctypes.c_void_p)
        ofn.nMaxFile = len(buf)
        ofn.Flags |= OFN_OVERWRITEPROMPT
        ofn.Flags &= ~OFN_FILEMUSTEXIST
        ok = ctypes.windll.comdlg32.GetSaveFileNameW(ctypes.byref(ofn))
        return buf.value if ok else ""


_BrowseCallback = ctypes.WINFUNCTYPE(
    ctypes.c_int, wintypes.HWND, wintypes.UINT,
    wintypes.LPARAM, wintypes.LPARAM)


def _legacy_pick_folder(initial_dir="", title="选择文件夹"):
    with _ComThread():
        bi = BROWSEINFOW()
        bi.hwndOwner = None
        bi.lpszTitle = title
        bi.ulFlags = BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE | BIF_EDITBOX
        disp = ctypes.create_unicode_buffer(260)
        bi.pszDisplayName = ctypes.cast(disp, ctypes.c_void_p)

        # 让对话框打开时定位到 initial_dir：通过回调在 BFFM_INITIALIZED 时
        # 发送 BFFM_SETSELECTIONW。字符串缓冲区必须保持存活直到对话框关闭。
        keep = []
        cb = None
        if initial_dir and os.path.isdir(initial_dir):
            init = ctypes.create_unicode_buffer(initial_dir)
            keep.append(init)
            # BROWSEINFOW.lParam 是 LPARAM(c_longlong)，必须赋整数地址，
            # 不能直接赋 c_void_p 实例（会 TypeError 冒泡到 pywebview 回退）。
            bi.lParam = ctypes.cast(init, ctypes.c_void_p).value

            def _on_init(hwnd, msg, lp, data):
                if msg == BFFM_INITIALIZED and data:
                    sm = ctypes.windll.user32.SendMessageW
                    sm.argtypes = [wintypes.HWND, wintypes.UINT,
                                   wintypes.WPARAM, wintypes.LPARAM]
                    # 注意：ctypes.wintypes 没有 LRESULT 属性！之前写
                    # sm.restype = wintypes.LRESULT 会在回调里抛 AttributeError，
                    # 被 ctypes 吞掉（Exception ignored），导致 BFFM_SETSELECTIONW
                    # 从未发出、对话框不定位到初始目录——极隐蔽。
                    # 用 c_ssize_t（64 位下与 LRESULT 同宽），或直接不设。
                    sm.restype = ctypes.c_ssize_t
                    sm(hwnd, BFFM_SETSELECTIONW, 1, data)
                return 0

            cb = _BrowseCallback(_on_init)
            keep.append(cb)          # 防止回调对象被 GC
            bi.lpfn = ctypes.cast(cb, ctypes.c_void_p)

        # 关键修复：SHBrowseForFolderW 返回 64 位 LPITEMIDLIST 指针。
        # 不声明 restype 时 ctypes 默认 c_int（32 位），指针被截断，
        # 传给 SHGetPathFromIDListW 就 access violation（日志里的 0x468F15FF）。
        fn = ctypes.windll.shell32.SHBrowseForFolderW
        fn.argtypes = [ctypes.POINTER(BROWSEINFOW)]
        fn.restype = ctypes.c_void_p
        pidl = fn(ctypes.byref(bi))
        if not pidl:
            return ""
        try:
            path = ctypes.create_unicode_buffer(32768)
            g = ctypes.windll.shell32.SHGetPathFromIDListW
            g.argtypes = [ctypes.c_void_p, wintypes.LPWSTR]
            g.restype = wintypes.BOOL
            if g(pidl, path):
                return path.value
            return ""
        finally:
            free = ctypes.windll.ole32.CoTaskMemFree
            free.argtypes = [ctypes.c_void_p]
            free.restype = None
            free(pidl)


# ---- 对外接口：现代实现优先，异常才回退老实现；用户取消("")绝不回退 ----
def open_file(initial_dir="", file_types=None, title="打开"):
    try:
        return _modern_dialog("open", initial_dir, file_types, title)
    except Exception:
        return _legacy_open_file(initial_dir, file_types, title)


def save_file(initial_dir="", default_name="", file_types=None, title="另存为"):
    try:
        return _modern_dialog("save", initial_dir, file_types, title, default_name)
    except Exception:
        return _legacy_save_file(initial_dir, default_name, file_types, title)


def pick_folder(initial_dir="", title="选择文件夹"):
    try:
        return _modern_dialog("folder", initial_dir, None, title)
    except Exception:
        return _legacy_pick_folder(initial_dir, title)
