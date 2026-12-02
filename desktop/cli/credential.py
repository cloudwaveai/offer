"""Windows current-user DPAPI for revocable local CLI capabilities."""
import base64
import ctypes
from ctypes import wintypes
import sys

ENTROPY = b'offer-desktop-cli-v1'


class Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]


def transform(value, decrypt=False):
    if sys.platform != 'win32':
        raise RuntimeError('本地 AI 凭据仅支持 Windows')
    buffer = ctypes.create_string_buffer(value)
    entropy_buffer = ctypes.create_string_buffer(ENTROPY)
    source = Blob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    entropy = Blob(len(ENTROPY), ctypes.cast(entropy_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = Blob()
    library = ctypes.WinDLL('crypt32', use_last_error=True)
    function = library.CryptUnprotectData if decrypt else library.CryptProtectData
    function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    function.restype = wintypes.BOOL
    if not function(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 1, ctypes.byref(target)):
        raise RuntimeError('无法使用当前 Windows 用户保护本地 AI 凭据')
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        free = ctypes.WinDLL('kernel32').LocalFree
        free.argtypes = [ctypes.c_void_p]
        free.restype = ctypes.c_void_p
        free(target.data)


def protect(secret):
    return base64.b64encode(transform(secret.encode('ascii'))).decode('ascii')


def unprotect(value):
    return transform(base64.b64decode(value, validate=True), decrypt=True).decode('ascii')
