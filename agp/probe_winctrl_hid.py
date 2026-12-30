"""Read-only Windows HID interface probe for the connected WinCtrl AGP.

This script enumerates device interfaces and queries descriptors. It never sends
an output or feature report and never modifies device configuration.
"""

import ctypes as C
from ctypes import wintypes as W
import sys


VID = 0x4098
PID = 0xBB80
DIGCF_PRESENT = 0x02
DIGCF_DEVICEINTERFACE = 0x10
FILE_SHARE_READ = 0x01
FILE_SHARE_WRITE = 0x02
OPEN_EXISTING = 3
GENERIC_READ = 0x80000000
FILE_FLAG_OVERLAPPED = 0x40000000
INVALID_HANDLE_VALUE = C.c_void_p(-1).value


class GUID(C.Structure):
    _fields_ = [
        ("Data1", W.DWORD),
        ("Data2", W.WORD),
        ("Data3", W.WORD),
        ("Data4", W.BYTE * 8),
    ]


class SP_DEVICE_INTERFACE_DATA(C.Structure):
    _fields_ = [
        ("cbSize", W.DWORD),
        ("InterfaceClassGuid", GUID),
        ("Flags", W.DWORD),
        ("Reserved", C.c_void_p),
    ]


class HIDD_ATTRIBUTES(C.Structure):
    _fields_ = [
        ("Size", W.ULONG),
        ("VendorID", W.USHORT),
        ("ProductID", W.USHORT),
        ("VersionNumber", W.USHORT),
    ]


class OVERLAPPED(C.Structure):
    _fields_ = [
        ("Internal", C.c_void_p),
        ("InternalHigh", C.c_void_p),
        ("Offset", W.DWORD),
        ("OffsetHigh", W.DWORD),
        ("hEvent", W.HANDLE),
    ]


hid = C.WinDLL("hid.dll", use_last_error=True)
setup = C.WinDLL("setupapi.dll", use_last_error=True)
kernel = C.WinDLL("kernel32.dll", use_last_error=True)

hid.HidD_GetHidGuid.argtypes = [C.POINTER(GUID)]
setup.SetupDiGetClassDevsW.argtypes = [C.POINTER(GUID), W.LPCWSTR, W.HWND, W.DWORD]
setup.SetupDiGetClassDevsW.restype = C.c_void_p
setup.SetupDiEnumDeviceInterfaces.argtypes = [
    C.c_void_p, C.c_void_p, C.POINTER(GUID), W.DWORD,
    C.POINTER(SP_DEVICE_INTERFACE_DATA),
]
setup.SetupDiEnumDeviceInterfaces.restype = W.BOOL
setup.SetupDiGetDeviceInterfaceDetailW.argtypes = [
    C.c_void_p, C.POINTER(SP_DEVICE_INTERFACE_DATA), C.c_void_p,
    W.DWORD, C.POINTER(W.DWORD), C.c_void_p,
]
setup.SetupDiGetDeviceInterfaceDetailW.restype = W.BOOL
setup.SetupDiDestroyDeviceInfoList.argtypes = [C.c_void_p]
setup.SetupDiDestroyDeviceInfoList.restype = W.BOOL

kernel.CreateFileW.argtypes = [
    W.LPCWSTR, W.DWORD, W.DWORD, C.c_void_p, W.DWORD, W.DWORD, W.HANDLE,
]
kernel.CreateFileW.restype = C.c_void_p
kernel.CloseHandle.argtypes = [C.c_void_p]
kernel.CloseHandle.restype = W.BOOL
kernel.CreateEventW.argtypes = [C.c_void_p, W.BOOL, W.BOOL, W.LPCWSTR]
kernel.CreateEventW.restype = C.c_void_p
kernel.ReadFile.argtypes = [C.c_void_p, C.c_void_p, W.DWORD,
                            C.POINTER(W.DWORD), C.POINTER(OVERLAPPED)]
kernel.ReadFile.restype = W.BOOL
kernel.WaitForSingleObject.argtypes = [C.c_void_p, W.DWORD]
kernel.WaitForSingleObject.restype = W.DWORD
kernel.GetOverlappedResult.argtypes = [C.c_void_p, C.POINTER(OVERLAPPED),
                                       C.POINTER(W.DWORD), W.BOOL]
kernel.GetOverlappedResult.restype = W.BOOL
kernel.CancelIoEx.argtypes = [C.c_void_p, C.POINTER(OVERLAPPED)]
kernel.CancelIoEx.restype = W.BOOL
hid.HidD_GetAttributes.argtypes = [C.c_void_p, C.POINTER(HIDD_ATTRIBUTES)]
hid.HidD_GetAttributes.restype = W.BOOL
hid.HidD_GetProductString.argtypes = [C.c_void_p, C.c_void_p, W.ULONG]
hid.HidD_GetProductString.restype = W.BOOL
hid.HidD_GetPreparsedData.argtypes = [C.c_void_p, C.POINTER(C.c_void_p)]
hid.HidD_GetPreparsedData.restype = W.BOOL
hid.HidD_FreePreparsedData.argtypes = [C.c_void_p]
hid.HidD_FreePreparsedData.restype = W.BOOL
hid.HidP_GetCaps.argtypes = [C.c_void_p, C.c_void_p]
hid.HidP_GetCaps.restype = W.ULONG


def capture_one_input(path: str, report_len: int) -> None:
    handle = kernel.CreateFileW(
        path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
        None, OPEN_EXISTING, FILE_FLAG_OVERLAPPED, None
    )
    if handle == INVALID_HANDLE_VALUE:
        print(f"input capture open failed Win32={C.get_last_error()}")
        return
    event = kernel.CreateEventW(None, True, False, None)
    if not event:
        print(f"input capture event failed Win32={C.get_last_error()}")
        kernel.CloseHandle(handle)
        return
    try:
        ov = OVERLAPPED()
        ov.hEvent = event
        buffer = C.create_string_buffer(report_len)
        count = W.DWORD()
        ready = kernel.ReadFile(handle, buffer, report_len,
                                C.byref(count), C.byref(ov))
        if not ready:
            error = C.get_last_error()
            if error != 997:
                print(f"input read failed Win32={error}")
                return
            wait = kernel.WaitForSingleObject(event, 3000)
            if wait == 258:
                kernel.CancelIoEx(handle, C.byref(ov))
                kernel.WaitForSingleObject(event, 1000)
                print("input read timed out after 3 seconds")
                return
            if wait != 0 or not kernel.GetOverlappedResult(
                handle, C.byref(ov), C.byref(count), False
            ):
                print(f"input read completion failed Win32={C.get_last_error()}")
                return
        payload = buffer.raw[:count.value]
        print(f"input report received: bytes={len(payload)}, "
              f"report_id=0x{payload[0]:02X}, "
              f"first_16={payload[:16].hex(' ')}")
    finally:
        kernel.CloseHandle(event)
        kernel.CloseHandle(handle)


guid = GUID()
hid.HidD_GetHidGuid(C.byref(guid))
info = setup.SetupDiGetClassDevsW(C.byref(guid), None, None,
                                 DIGCF_PRESENT | DIGCF_DEVICEINTERFACE)
if info == INVALID_HANDLE_VALUE:
    raise OSError(C.get_last_error(), "SetupDiGetClassDevsW failed")

matched = 0
enumerated = detail_ok = hid_paths = target_paths = open_ok = 0
first_prefix = None
try:
    index = 0
    while True:
        data = SP_DEVICE_INTERFACE_DATA()
        data.cbSize = C.sizeof(data)
        if not setup.SetupDiEnumDeviceInterfaces(info, None, C.byref(guid), index,
                                                  C.byref(data)):
            error = C.get_last_error()
            if error == 259:
                break
            raise OSError(error, "SetupDiEnumDeviceInterfaces failed")
        index += 1
        enumerated += 1
        required = W.DWORD()
        setup.SetupDiGetDeviceInterfaceDetailW(info, C.byref(data), None, 0,
                                               C.byref(required), None)
        if required.value < 8:
            continue
        detail = C.create_string_buffer(required.value)
        C.cast(detail, C.POINTER(W.DWORD)).contents.value = 8
        if not setup.SetupDiGetDeviceInterfaceDetailW(
            info, C.byref(data), detail, required.value, C.byref(required), None
        ):
            continue
        detail_ok += 1
        path = C.wstring_at(C.addressof(detail) + 4).split("\0", 1)[0]
        if first_prefix is None:
            first_prefix = repr(path[:20])
        if not path.lower().startswith("\\\\?\\hid#"):
            continue
        hid_paths += 1
        if f"vid_{VID:04x}&pid_{PID:04x}" not in path.lower():
            continue
        target_paths += 1

        handle = kernel.CreateFileW(path, 0, FILE_SHARE_READ | FILE_SHARE_WRITE,
                                    None, OPEN_EXISTING, 0, None)
        if handle == INVALID_HANDLE_VALUE:
            print(f"target interface {target_paths}: metadata open failed "
                  f"Win32={C.get_last_error()}")
            continue
        open_ok += 1
        try:
            attrs = HIDD_ATTRIBUTES()
            attrs.Size = C.sizeof(attrs)
            if not hid.HidD_GetAttributes(handle, C.byref(attrs)):
                continue
            if attrs.VendorID != VID or attrs.ProductID != PID:
                continue
            matched += 1
            product = C.create_unicode_buffer(256)
            product_name = (product.value if hid.HidD_GetProductString(
                handle, product, C.sizeof(product)
            ) else "(product string unavailable)")
            caps_text = "caps unavailable"
            input_len = 0
            preparsed = C.c_void_p()
            if hid.HidD_GetPreparsedData(handle, C.byref(preparsed)):
                try:
                    caps = C.create_string_buffer(256)
                    status = hid.HidP_GetCaps(preparsed, caps)
                    if status == 0x00110000:
                        usage, page, input_len, output_len, feature_len = (
                            C.c_ushort * 5).from_buffer_copy(caps.raw[:10])
                        caps_text = (f"usage_page=0x{page:04X}, usage=0x{usage:04X}, "
                                     f"input={input_len}, output={output_len}, "
                                     f"feature={feature_len}")
                    else:
                        caps_text = f"HidP_GetCaps status=0x{status:08X}"
                finally:
                    hid.HidD_FreePreparsedData(preparsed)
            read_handle = kernel.CreateFileW(
                path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
                None, OPEN_EXISTING, 0, None
            )
            read_status = ("openable" if read_handle != INVALID_HANDLE_VALUE
                           else f"open failed Win32={C.get_last_error()}")
            if read_handle != INVALID_HANDLE_VALUE:
                kernel.CloseHandle(read_handle)
            print(f"interface {matched}: VID=0x{VID:04X} PID=0x{PID:04X} "
                  f"bcd_device=0x{attrs.VersionNumber:04X} "
                  f"product={product_name!r}; {caps_text}; read={read_status}")
            if "--capture" in sys.argv and read_status == "openable" and input_len > 0:
                capture_one_input(path, input_len)
        finally:
            kernel.CloseHandle(handle)
finally:
    setup.SetupDiDestroyDeviceInfoList(info)

print(f"matched_interfaces={matched}")
print(f"enumerated={enumerated} detail_ok={detail_ok} hid_paths={hid_paths} "
      f"target_paths={target_paths} "
      f"open_ok={open_ok} first_prefix={first_prefix}")
