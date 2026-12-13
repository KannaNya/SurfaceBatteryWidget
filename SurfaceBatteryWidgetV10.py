import ctypes
import os
import sys
import time
from ctypes import wintypes
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

import win32api
import win32com.client
import win32con
import win32gui
import winreg
from PIL import Image, ImageDraw, ImageFont

from battery_core import display_state
from battery_backend import PowerDiary, SensorSampler
from battery_storage import BASE_DIR, log
from battery_runtime import SamplingWorker, DiaryWorker
from battery_positioning import attached_position


APP_NAME = "SurfaceBatteryWidgetV10"
MUTEX_NAME = "Global\\SurfaceBatteryWidgetV10"
CONFIG_KEY = r"Software\SurfaceBatteryWidget"
STARTUP_PREFERENCE_VALUE = "StartupEnabled"

LOGICAL_WIDTH = 100
LOGICAL_HEIGHT = 30
RIGHT_MARGIN = 89
EDGE_PAD = 1
BOTTOM_MARGIN = -1
CARD_RADIUS = 4
# Match Win11 taskbar typography: Segoe UI Variable Text, 12 DIP, Regular.
UI_FONT_SIZE_DIP = 12.0
UI_FONT_WEIGHT = 400
UI_FONT_OPTICAL_SIZE = 12

TIMER_ID = 1
TIMER_MS = 1000
WM_DPICHANGED = 0x02E0
WM_POWERBROADCAST = 0x0218
WM_SETTINGCHANGE = 0x001A
PBT_APMRESUMEAUTOMATIC = 0x0012
PBT_APMRESUMESUSPEND = 0x0007
PBT_POWERSETTINGCHANGE = 0x8013

ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
DIB_RGB_COLORS = 0
BI_RGB = 0

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
shcore = ctypes.WinDLL("shcore", use_last_error=True)

mutex = None

kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
kernel32.ReleaseMutex.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.ReleaseDC.restype = ctypes.c_int


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC,
    ctypes.POINTER(BITMAPINFO),
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p),
    wintypes.HANDLE,
    wintypes.DWORD,
]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL

user32.UpdateLayeredWindow.argtypes = [
    wintypes.HWND,
    wintypes.HDC,
    ctypes.POINTER(POINT),
    ctypes.POINTER(SIZE),
    wintypes.HDC,
    ctypes.POINTER(POINT),
    wintypes.COLORREF,
    ctypes.POINTER(BLENDFUNCTION),
    wintypes.DWORD,
]
user32.UpdateLayeredWindow.restype = wintypes.BOOL
user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
user32.SetTimer.restype = ctypes.c_size_t
user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
user32.KillTimer.restype = wintypes.BOOL




def current_desktop_name() -> str:
    try:
        user32.GetThreadDesktop.argtypes = [wintypes.DWORD]
        user32.GetThreadDesktop.restype = wintypes.HANDLE
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        user32.GetUserObjectInformationW.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)
        ]
        user32.GetUserObjectInformationW.restype = wintypes.BOOL
        hdesk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
        buf = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD()
        if user32.GetUserObjectInformationW(hdesk, 2, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
            return buf.value
    except Exception:
        pass
    return ""


def attach_default_desktop() -> bool:
    try:
        if current_desktop_name().lower() == "default":
            return True
        user32.OpenDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        user32.OpenDesktopW.restype = wintypes.HANDLE
        user32.SetThreadDesktop.argtypes = [wintypes.HANDLE]
        user32.SetThreadDesktop.restype = wintypes.BOOL
        hdefault = user32.OpenDesktopW("Default", 0, False, 0x01FF)
        if hdefault and user32.SetThreadDesktop(hdefault):
            return True
    except Exception as exc:
        log(f"Attach default desktop failed: {exc!r}")
    return current_desktop_name().lower() == "default"


def enable_dpi_awareness() -> None:
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


def acquire_single_instance() -> bool:
    global mutex
    mutex = kernel32.CreateMutexW(None, True, MUTEX_NAME)
    if not mutex:
        return False
    return ctypes.get_last_error() != 183




def startup_dir() -> Path:
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def startup_shortcut_path() -> Path:
    return startup_dir() / "Surface Battery Widget V10.lnk"


def cleanup_old_startup() -> None:
    for name in (
        "Surface Battery Widget.lnk",
        "Surface Battery Widget V2.lnk",
        "Surface Battery Widget V3.lnk",
        "Surface Battery Widget V4.lnk",
        "Surface Battery Widget V5.lnk",
        "Surface Battery Widget V6.lnk",
        "Surface Battery Widget V7.lnk",
        "Surface Battery Widget V8.lnk",
        "Surface Battery Widget V9.lnk",
    ):
        try:
            (startup_dir() / name).unlink(missing_ok=True)
        except Exception:
            pass
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            for name in (
                "SurfaceBatteryWidget",
                "SurfaceBatteryWidgetV2",
                "SurfaceBatteryWidgetV3",
                "SurfaceBatteryWidgetV4",
                "SurfaceBatteryWidgetV5",
                "SurfaceBatteryWidgetV6",
                "SurfaceBatteryWidgetV7",
                "SurfaceBatteryWidgetV8",
                "SurfaceBatteryWidgetV9",
            ):
                try:
                    winreg.DeleteValue(key, name)
                except FileNotFoundError:
                    pass
    except Exception as exc:
        log(f"Old startup cleanup failed: {exc}")


def resolve_pythonw() -> Path:
    current = Path(sys.executable).with_name("pythonw.exe")
    if "codex-runtimes" not in str(current).lower() and current.exists():
        return current
    candidates = [
        BASE_DIR / ".venv" / "Scripts" / "pythonw.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Python" / "bin" / "pythonw.exe",
    ]
    local_python_root = Path(os.environ.get("LOCALAPPDATA", "")) / "Python"
    if local_python_root.exists():
        candidates.extend(sorted(local_python_root.glob("pythoncore-*/pythonw.exe"), reverse=True))
    candidates.append(current)
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return current


def enable_startup() -> None:
    pythonw = resolve_pythonw()
    if not pythonw.exists():
        log("Startup not changed: pythonw.exe is unavailable")
        return
    command = f'"{pythonw}" "{Path(__file__).resolve()}"'
    run_enabled = False
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, command)
        run_enabled = True
        log("HKCU Run enabled")
    except Exception as exc:
        log(f"HKCU Run failed: {exc}")

    if run_enabled:
        try:
            startup_shortcut_path().unlink(missing_ok=True)
        except Exception as exc:
            log(f"Startup shortcut cleanup failed: {exc}")
        return

    try:
        shell = win32com.client.Dispatch("WScript.Shell")
        shortcut = shell.CreateShortcut(str(startup_shortcut_path()))
        shortcut.TargetPath = str(pythonw)
        shortcut.Arguments = f'"{Path(__file__).resolve()}"'
        shortcut.WindowStyle = 7
        shortcut.WorkingDirectory = str(BASE_DIR)
        shortcut.Description = "Surface Battery Widget V10"
        shortcut.Save()
        log("Startup shortcut enabled")
    except Exception as exc:
        log(f"Startup shortcut failed: {exc}")


def disable_startup() -> None:
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass
    except Exception:
        pass
    try:
        startup_shortcut_path().unlink(missing_ok=True)
    except Exception:
        pass


def read_startup_preference() -> bool | None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, CONFIG_KEY) as key:
            value, _ = winreg.QueryValueEx(key, STARTUP_PREFERENCE_VALUE)
            return bool(value)
    except FileNotFoundError:
        return None
    except Exception as exc:
        log(f"Startup preference read failed: {exc}")
        return None


def write_startup_preference(enabled: bool) -> None:
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, CONFIG_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, STARTUP_PREFERENCE_VALUE, 0, winreg.REG_DWORD, int(enabled))
    except Exception as exc:
        log(f"Startup preference write failed: {exc}")


def initialize_startup() -> None:
    preference = read_startup_preference()
    if preference is None:
        preference = True
        write_startup_preference(preference)
    if preference:
        enable_startup()
    else:
        disable_startup()


FONT_DIR = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"


@lru_cache(maxsize=32)
def load_font(
    name: str,
    size: int,
    weight: int = 400,
    optical_size: int = 13,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for filename in (name, "seguisb.ttf", "segoeuib.ttf", "segoeui.ttf", "msyh.ttc", "arial.ttf"):
        path = FONT_DIR / filename
        if path.exists():
            font = ImageFont.truetype(str(path), size)
            if filename.lower() == "seguivar.ttf":
                try:
                    font.set_variation_by_axes([weight, optical_size])
                except (AttributeError, OSError):
                    pass
            return font
    return ImageFont.load_default()


def system_uses_light_theme() -> bool:
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            value, _ = winreg.QueryValueEx(key, "SystemUsesLightTheme")
            return bool(value)
    except Exception:
        return False


def render_widget_image(
    eta_text: str,
    watts_text: str,
    dpi: int = 96,
    charging: bool = False,
    temperature_text: str | None = None,
    light_theme: bool | None = None,
) -> Image.Image:
    scale = dpi / 96.0
    width = max(1, round(LOGICAL_WIDTH * scale))
    height = max(1, round(LOGICAL_HEIGHT * scale))
    pad = max(1, round(EDGE_PAD * scale))
    card_w = width - pad * 2
    card_h = height - pad * 2
    radius = max(1, round(CARD_RADIUS * scale))
    ss = 4

    if light_theme is None:
        light_theme = system_uses_light_theme()
    if light_theme:
        card_fill = (243, 243, 243, 255)
        border_fill = (0, 0, 0, 24)
        primary = (26, 26, 26, 255)
        secondary = (92, 92, 92, 255)
        charge_accent = (16, 124, 16, 255)  # Fluent Green (light theme)
    else:
        # Sampled from this machine's translucent Win11 taskbar surface.
        card_fill = (40, 41, 44, 255)
        border_fill = (255, 255, 255, 18)
        primary = (255, 255, 255, 255)
        secondary = (166, 166, 166, 255)
        charge_accent = (108, 203, 95, 255)  # Fluent Soft Green (dark theme)

    # Match Win11 taskbar surfaces: one translucent layer, a hairline border,
    # and no simulated bevel, painted gradient, or heavy shadow.
    img = Image.new("RGBA", (width * ss, height * ss), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    cr = (pad * ss, pad * ss, (pad + card_w) * ss - 1, (pad + card_h) * ss - 1)
    draw.rounded_rectangle(
        cr,
        radius=radius * ss,
        fill=card_fill,
        outline=border_fill,
        width=max(1, round(0.5 * scale * ss)),
    )
    
    # Parse remaining minutes for status coloring
    minutes = None
    if eta_text not in ("AC", "--"):
        try:
            if eta_text.endswith("+"):
                minutes = int(eta_text[:-1])
            else:
                minutes = int(eta_text)
        except ValueError:
            pass

    # Status color logic. Charging ETA is positive information, so warning
    # colors only apply while the battery is discharging.
    if charging or eta_text == "AC":
        status_color = primary
    elif minutes is not None:
        if minutes < 20:
            status_color = "#ff6b72"  # Fluent Soft Red
        elif minutes < 45:
            status_color = "#ff9d5c"  # Fluent Soft Orange
        else:
            status_color = primary
    else:
        status_color = secondary

    temperature_color = primary
    if temperature_text and temperature_text != "--":
        try:
            temperature_value = float(temperature_text.rstrip("°C"))
            if temperature_value >= 60:
                temperature_color = "#ff6b72"
            elif temperature_value >= 50:
                temperature_color = "#ff9d5c"
        except ValueError:
            pass

    # Match the visual weight of Win11 taskbar status text, with tighter labels.
    val_size = round(UI_FONT_SIZE_DIP * scale * ss)
    unit_size = val_size
    max_width = card_w * ss - round(2 * scale * ss)

    # Scale down sizes if text runs too wide (adaptive fitting)
    for size_reduce in range(0, 5):
        font_val = load_font(
            "SegUIVar.ttf",
            val_size - size_reduce * ss,
            UI_FONT_WEIGHT,
            UI_FONT_OPTICAL_SIZE,
        )
        font_unit = font_val
        
        segments = []
        
        # 1. ETA / AC Segment
        icon_w = round(5.5 * scale * ss)
        icon_h = round(9.5 * scale * ss)

        def make_draw_lightning(w, h, fill_color):
            return lambda d, x, y: d.polygon([
                (x + w * 0.65, y),
                (x + w * 0.15, y + h * 0.55),
                (x + w * 0.55, y + h * 0.55),
                (x + w * 0.35, y + h),
                (x + w * 0.85, y + h * 0.45),
                (x + w * 0.45, y + h * 0.45)
            ], fill=fill_color)

        if eta_text == "AC":
            segments.append({
                "type": "icon",
                "width": icon_w + round(2.5 * scale * ss),
                "height": icon_h,
                "draw_fn": make_draw_lightning(icon_w, icon_h, charge_accent if charging else primary)
            })
            segments.append({
                "type": "text",
                "text": "AC",
                "font": font_val,
                "color": charge_accent if charging else primary
            })
        elif eta_text in ("--", "FULL"):
            if charging:
                segments.append({
                    "type": "icon",
                    "width": icon_w + round(2.0 * scale * ss),
                    "height": icon_h,
                    "draw_fn": make_draw_lightning(icon_w, icon_h, charge_accent)
                })
            segments.append({
                "type": "text",
                "text": eta_text,
                "font": font_val,
                "color": charge_accent if charging and eta_text == "FULL" else secondary
            })
        else:
            if charging:
                segments.append({
                    "type": "icon",
                    "width": icon_w + round(2.0 * scale * ss),
                    "height": icon_h,
                    "draw_fn": make_draw_lightning(icon_w, icon_h, charge_accent)
                })
            segments.append({
                "type": "text",
                "text": eta_text,
                "font": font_val,
                "color": status_color
            })
            segments.append({
                "type": "text",
                "text": "mins",
                "font": font_unit,
                "color": status_color
            })

        # 2. Native taskbar-style whitespace between the two values.
        segments.append({
            "type": "spacer",
            "width": round(4 * scale * ss),
        })

        if temperature_text:
            segments.append({
                "type": "text",
                "text": temperature_text,
                "font": font_val,
                "color": temperature_color,
            })
            segments.append({
                "type": "spacer",
                "width": round(4 * scale * ss),
            })

        # 3. Wattage Segment
        if watts_text == "--":
            segments.append({
                "type": "text",
                "text": "--",
                "font": font_val,
                "color": secondary
            })
        else:
            val = watts_text[:-1] if watts_text.endswith("W") else watts_text
            if charging and not val.startswith("+"):
                val = f"+{val}"
            watts_color = charge_accent if charging else primary
            segments.append({
                "type": "text",
                "text": val,
                "font": font_val,
                "color": watts_color
            })
            segments.append({
                "type": "text",
                "text": "W",
                "font": font_unit,
                "color": watts_color
            })

        # Calculate width of all segments
        total_w = 0
        for seg in segments:
            if seg["type"] == "text":
                box = draw.textbbox((0, 0), seg["text"], font=seg["font"])
                seg["width"] = box[2] - box[0]
                seg["box_top_offset"] = box[1]
                seg["box_height"] = box[3] - box[1]
            total_w += seg["width"]
            
        if total_w <= max_width or size_reduce == 4:
            break

    # Draw segments aligned to center
    tx = pad * ss + (card_w * ss - total_w) // 2
    for seg in segments:
        if seg["type"] == "text":
            ty = pad * ss + (card_h * ss - seg["box_height"]) // 2 - seg["box_top_offset"]
            draw.text((tx, ty), seg["text"], font=seg["font"], fill=seg["color"])
        elif seg["type"] == "icon":
            iy = pad * ss + (card_h * ss - seg["height"]) // 2
            seg["draw_fn"](draw, tx, iy)
        tx += seg["width"]

    # Downsample everything together
    img = img.resize((width, height), Image.Resampling.LANCZOS)

    return img


def premultiply_bgra(image: Image.Image) -> bytes:
    return image.convert("RGBA").convert("RGBa").tobytes("raw", "BGRa")






class SurfaceBatteryWidget:
    def __init__(self) -> None:
        cleanup_old_startup()
        initialize_startup()
        self.diary_worker = DiaryWorker(PowerDiary, log)
        self.sensors = SamplingWorker(SensorSampler, log, self.diary_worker.submit)
        self.tick = 0
        self.dpi = 96
        self.width = LOGICAL_WIDTH
        self.height = LOGICAL_HEIGHT
        self.class_name = "SurfaceBatteryWidgetV10Window"
        self.hinst = win32api.GetModuleHandle(None)
        self.hwnd = None
        self.last_eta = "--"
        self.last_watts = None
        self.last_temperature_c = None
        self.last_on_ac = False
        self.last_charging = False
        self.smooth_watts = None
        self.light_theme = system_uses_light_theme()
        self.last_update_wall = time.time()
        self.running = False
        self.timer_active = False
        self.last_render_key = None
        self.last_topmost_check = 0.0
        self.taskbar_cache = (None, None)
        self.taskbar_hwnd_cache = (None, None)
        self.taskbar_cache_key = None
        self.taskbar_cache_until = 0.0
        self.taskbar_created = win32gui.RegisterWindowMessage("TaskbarCreated")
        self._register_window()
        self._create_window()
        self.diary_worker.start()
        self.sensors.start()

    def _register_window(self) -> None:
        wc = win32gui.WNDCLASS()
        wc.hInstance = self.hinst
        wc.lpszClassName = self.class_name
        wc.lpfnWndProc = self.wnd_proc
        wc.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
        try:
            win32gui.RegisterClass(wc)
        except win32gui.error as exc:
            if exc.winerror != win32con.ERROR_CLASS_ALREADY_EXISTS:
                raise

    def _create_window(self) -> None:
        ex_style = (
            win32con.WS_EX_LAYERED
            | win32con.WS_EX_TOPMOST
            | win32con.WS_EX_TOOLWINDOW
            | win32con.WS_EX_NOACTIVATE
            | win32con.WS_EX_TRANSPARENT
        )
        self.hwnd = win32gui.CreateWindowEx(
            ex_style,
            self.class_name,
            "Battery V10",
            win32con.WS_POPUP,
            0,
            0,
            self.width,
            self.height,
            0,
            0,
            self.hinst,
            None,
        )
        self.refresh_dpi()
        self.running = True
        self.lock_position("startup")
        self.safe_update_data()
        win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNOACTIVATE)
        self.start_update_timer()
        log("Widget shown")

    def start_update_timer(self) -> None:
        if not user32.SetTimer(self.hwnd, TIMER_ID, TIMER_MS, None):
            raise ctypes.WinError(ctypes.get_last_error())
        self.timer_active = True
        log("Update timer started")

    def stop_update_timer(self) -> None:
        if not self.timer_active:
            return
        try:
            user32.KillTimer(self.hwnd, TIMER_ID)
        finally:
            self.timer_active = False

    def safe_update_data(self) -> None:
        try:
            self.update_data()
        except Exception as exc:
            log(f"Update cycle failed: {exc!r}")
            try:
                self.lock_position("update recovery")
            except Exception as recovery_exc:
                log(f"Window recovery failed: {recovery_exc!r}")

    def refresh_dpi(self) -> None:
        try:
            self.dpi = int(user32.GetDpiForWindow(self.hwnd))
        except Exception:
            try:
                self.dpi = int(user32.GetDpiForSystem())
            except Exception:
                self.dpi = 96
        scale = self.dpi / 96.0
        self.width = max(1, round(LOGICAL_WIDTH * scale))
        self.height = max(1, round(LOGICAL_HEIGHT * scale))

    def px(self, value: float) -> int:
        return round(value * self.dpi / 96.0)

    def _locked_position(self) -> tuple[int, int]:
        monitor = win32api.MonitorFromWindow(self.hwnd, win32con.MONITOR_DEFAULTTONEAREST)
        info = win32api.GetMonitorInfo(monitor)
        now = time.monotonic()
        if self.taskbar_cache_key != monitor or now >= self.taskbar_cache_until:
            tray_hwnd, clock_hwnd = getattr(self, "taskbar_hwnd_cache", (None, None))
            fast_ok = False
            if self.taskbar_cache_key == monitor and tray_hwnd and win32gui.IsWindow(tray_hwnd):
                try:
                    if win32api.MonitorFromWindow(tray_hwnd, win32con.MONITOR_DEFAULTTONEAREST) == monitor:
                        rect = win32gui.GetWindowRect(tray_hwnd)
                        clock_left = (
                            win32gui.GetWindowRect(clock_hwnd)[0]
                            if clock_hwnd and win32gui.IsWindow(clock_hwnd)
                            else None
                        )
                        self.taskbar_cache = (rect, clock_left)
                        self.taskbar_cache_until = now + 5.0
                        fast_ok = True
                except win32gui.error:
                    fast_ok = False
            if not fast_ok:
                found = []
                def inspect(hwnd, _):
                    try:
                        if win32gui.GetClassName(hwnd) in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
                            if win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST) == monitor:
                                rect = win32gui.GetWindowRect(hwnd)
                                clocks = []
                                def inspect_child(child, _):
                                    try:
                                        if win32gui.GetClassName(child) == "TrayClockWClass":
                                            clocks.append((child, win32gui.GetWindowRect(child)[0]))
                                    except win32gui.error:
                                        pass
                                win32gui.EnumChildWindows(hwnd, inspect_child, None)
                                clock_pair = clocks[0] if clocks else (None, None)
                                found.append((hwnd, clock_pair[0], rect, clock_pair[1]))
                    except win32gui.error:
                        pass
                win32gui.EnumWindows(inspect, None)
                if found:
                    t_hwnd, c_hwnd, rect, clock_left = found[0]
                    self.taskbar_hwnd_cache = (t_hwnd, c_hwnd)
                    self.taskbar_cache = (rect, clock_left)
                else:
                    self.taskbar_hwnd_cache = (None, None)
                    self.taskbar_cache = (None, None)
                self.taskbar_cache_key = monitor
                self.taskbar_cache_until = now + 5.0
        taskbar, clock_left = self.taskbar_cache
        return attached_position(
            info["Work"], info["Monitor"], taskbar, (self.width, self.height),
            self.px(RIGHT_MARGIN), -self.px(BOTTOM_MARGIN), clock_left,
        )

    def lock_position(self, reason: str | None = None) -> bool:
        if not self.hwnd or not win32gui.IsWindow(self.hwnd):
            return False
        self.refresh_dpi()
        x, y = self._locked_position()
        try:
            left, top, right, bottom = win32gui.GetWindowRect(self.hwnd)
            current = (left, top, right - left, bottom - top)
        except win32gui.error:
            current = None
        expected = (x, y, self.width, self.height)
        changed = current != expected or not win32gui.IsWindowVisible(self.hwnd)
        now = time.monotonic()
        if changed or reason or now - self.last_topmost_check >= 5.0:
            win32gui.SetWindowPos(
                self.hwnd, win32con.HWND_TOPMOST, x, y, self.width, self.height,
                win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW,
            )
            self.last_topmost_check = now
        if changed or reason:
            suffix = f" reason={reason}" if reason else ""
            log(f"Position locked: {x},{y},{self.width},{self.height},dpi={self.dpi}{suffix}")
        return changed

    def request_relock(self, reason: str) -> None:
        log(f"Relock requested: {reason}")
        try:
            self.light_theme = system_uses_light_theme()
            self.taskbar_hwnd_cache = (None, None)
            self.taskbar_cache_until = 0.0
            self.lock_position(reason)
            self.render(force=True)
        except Exception as exc:
            log(f"Relock failed: {exc!r}")

    def update_data(self) -> None:
        now_wall = time.time()
        if now_wall - self.last_update_wall > 10:
            self.lock_position(f"update gap {now_wall - self.last_update_wall:.1f}s")
        else:
            self.lock_position()
        self.last_update_wall = now_wall
        self.tick += 1
        sample = self.sensors.snapshot()
        if sample is not None:
            mode = (sample.online, sample.charging, sample.discharging)
            if mode != getattr(self, "last_power_mode", None):
                self.smooth_watts = None
                self.last_power_mode = mode
            if sample.online and sample.charging:
                raw_w = sample.charge_rate_w
                smooth_field = "charge_rate_w"
            elif sample.online and not sample.charging and sample.discharging:
                raw_w = sample.discharge_rate_w
                smooth_field = "discharge_rate_w"
            elif sample.system_watts is not None and sample.system_watts > 0:
                raw_w = sample.system_watts
                smooth_field = "system_watts"
            else:
                raw_w = sample.discharge_rate_w
                smooth_field = "discharge_rate_w"
            if raw_w is not None and raw_w > 0:
                if self.smooth_watts is None:
                    self.smooth_watts = raw_w
                else:
                    self.smooth_watts = self.smooth_watts * 0.65 + raw_w * 0.35
                sample = replace(sample, **{smooth_field: self.smooth_watts})
        view = display_state(sample, time.monotonic())
        self.last_eta = view.eta
        self.last_watts = view.watts
        self.last_temperature_c = view.temperature_c
        self.last_on_ac = view.on_ac
        self.last_charging = view.charging
        self.render()
        if self.tick <= 5 or self.tick % 30 == 0:
            if view.watts is None:
                watts_text = "--"
            else:
                watts_text = f"+{view.watts:.1f}W" if view.charging else f"{view.watts:.1f}W"
            temperature_text = "--" if view.temperature_c is None else f"{view.temperature_c:.1f}C"
            log(
                f"Tick {self.tick}: eta={view.eta}, temp={temperature_text}, watts={watts_text}, "
                f"ac={view.on_ac}, charging={view.charging}"
            )

    def render(self, force=False) -> None:
        if self.last_watts is None:
            watts_text = "--"
        else:
            watts_text = f"+{self.last_watts:.1f}W" if self.last_charging else f"{self.last_watts:.1f}W"
        temperature_text = "--" if self.last_temperature_c is None else f"{round(self.last_temperature_c):.0f}°"
        light_theme = getattr(self, "light_theme", None)
        if light_theme is None:
            light_theme = system_uses_light_theme()
        key = (self.last_eta, watts_text, temperature_text, self.dpi,
               self.last_charging, light_theme)
        if key == self.last_render_key and not force:
            return
        image = render_widget_image(
            self.last_eta,
            watts_text,
            self.dpi,
            self.last_charging,
            temperature_text,
            light_theme,
        )
        self.width, self.height = image.size
        self.update_layered_window(image)
        self.last_render_key = key

    def update_layered_window(self, image: Image.Image) -> None:
        width, height = image.size
        bgra = premultiply_bgra(image)
        screen_dc = user32.GetDC(None)
        if not screen_dc:
            raise ctypes.WinError(ctypes.get_last_error())
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        if not mem_dc:
            user32.ReleaseDC(None, screen_dc)
            raise ctypes.WinError(ctypes.get_last_error())
        bits = ctypes.c_void_p()
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        bitmap = gdi32.CreateDIBSection(screen_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
        if not bitmap:
            gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(None, screen_dc)
            raise ctypes.WinError(ctypes.get_last_error())
        old_bitmap = gdi32.SelectObject(mem_dc, bitmap)
        try:
            ctypes.memmove(bits, bgra, len(bgra))
            x, y, _, _ = win32gui.GetWindowRect(self.hwnd)
            dst = POINT(x, y)
            size = SIZE(width, height)
            src = POINT(0, 0)
            blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
            if not user32.UpdateLayeredWindow(
                self.hwnd,
                screen_dc,
                ctypes.byref(dst),
                ctypes.byref(size),
                mem_dc,
                ctypes.byref(src),
                0,
                ctypes.byref(blend),
                ULW_ALPHA,
            ):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            gdi32.SelectObject(mem_dc, old_bitmap)
            gdi32.DeleteObject(bitmap)
            gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(None, screen_dc)

    def close(self) -> None:
        self.running = False
        self.stop_update_timer()
        self.sensors.stop()
        self.diary_worker.stop()
        try:
            kernel32.ReleaseMutex(mutex)
            kernel32.CloseHandle(mutex)
        except Exception:
            pass
        log("Widget closed")

    def wnd_proc(self, hwnd, msg, wparam, lparam):
        if msg == self.taskbar_created:
            self.request_relock("Explorer taskbar recreated")
            return 0
        if msg == win32con.WM_TIMER and wparam == TIMER_ID:
            self.safe_update_data()
            return 0
        if msg == win32con.WM_NCHITTEST:
            return win32con.HTTRANSPARENT
        if msg == WM_DPICHANGED:
            self.request_relock("dpi changed")
            return 0
        if msg == win32con.WM_DISPLAYCHANGE:
            self.request_relock("display changed")
            return 0
        if msg == WM_SETTINGCHANGE:
            self.request_relock("system setting changed")
            return 0
        if msg == WM_POWERBROADCAST:
            if wparam in (PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND, PBT_POWERSETTINGCHANGE):
                self.request_relock(f"power broadcast {wparam}")
            return 0
        if msg == win32con.WM_DESTROY:
            self.close()
            win32gui.PostQuitMessage(0)
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def run(self) -> None:
        win32gui.PumpMessages()


def main() -> None:
    enable_dpi_awareness()
    if not acquire_single_instance():
        return
    if not attach_default_desktop():
        import threading
        err = []
        def _ui_thread() -> None:
            try:
                attach_default_desktop()
                log(f"UI thread desktop: {current_desktop_name()}")
                SurfaceBatteryWidget().run()
            except Exception as exc:
                err.append(exc)
        t = threading.Thread(target=_ui_thread, name="WidgetUI")
        t.start()
        t.join()
        if err:
            raise err[0]
        return
    log(f"Main thread desktop: {current_desktop_name()}")
    SurfaceBatteryWidget().run()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        log(f"Fatal error: {exc!r}")
        raise
