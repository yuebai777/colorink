// mag_filter.exe — full-desktop grayscale via MagSetFullscreenColorEffect
//
// Applies a 5x5 color matrix at the DWM compositor level (the same path as
// Windows' built-in color filters). No capture, no overlay window, and it
// does NOT touch the display's ICC profile — so it avoids the color-managed
// output transform that tints grayscale on some displays.
//
// Control file: %SYSTEMROOT%\Temp\mag_filter_mode.txt   (0=off, 1=on)
// Log    file: %SYSTEMROOT%\Temp\mag_filter.log
//
// Build: run build.bat

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <cstdio>
#include <cstring>
#include <cwchar>
#include <string>

#pragma comment(lib, "user32.lib")

typedef BOOL(WINAPI* FnMagInitialize)(void);
typedef BOOL(WINAPI* FnMagUninitialize)(void);
typedef BOOL(WINAPI* FnMagSetFullscreenTransform)(float magLevel, int xOffset, int yOffset);
typedef BOOL(WINAPI* FnMagSetFullscreenColorEffect)(const float* pEffect);

static FnMagInitialize g_MagInitialize;
static FnMagUninitialize g_MagUninitialize;
static FnMagSetFullscreenTransform g_MagSetFullscreenTransform;
static FnMagSetFullscreenColorEffect g_MagSetFullscreenColorEffect;

static std::wstring g_sysTemp;
static constexpr ULONGLONG kMaxLogBytes = 256 * 1024;
static constexpr DWORD kMaxControlBytes = 64;
static constexpr const wchar_t* kStopEventName = L"Local\\ColorinkMagFilterStop_v1";

static void Log(const wchar_t* msg) {
    std::wstring p = g_sysTemp + L"\\mag_filter.log";
    HANDLE h = CreateFileW(
        p.c_str(),
        FILE_APPEND_DATA,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        nullptr,
        OPEN_ALWAYS,
        FILE_ATTRIBUTE_NORMAL,
        nullptr);
    if (h == INVALID_HANDLE_VALUE) return;

    LARGE_INTEGER logSize{};
    if (GetFileSizeEx(h, &logSize) && static_cast<ULONGLONG>(logSize.QuadPart) >= kMaxLogBytes) {
        CloseHandle(h);
        // Truncate once the log reaches kMaxLogBytes so %SYSTEMROOT%\Temp never grows unbounded.
        h = CreateFileW(
            p.c_str(),
            GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
            nullptr,
            CREATE_ALWAYS,
            FILE_ATTRIBUTE_NORMAL,
            nullptr);
        if (h == INVALID_HANDLE_VALUE) return;
    }

    SYSTEMTIME st;
    GetLocalTime(&st);
    wchar_t buf[1024];
    int n = swprintf(
        buf,
        1024,
        L"[%02d:%02d:%02d.%03d] %s\r\n",
        st.wHour,
        st.wMinute,
        st.wSecond,
        st.wMilliseconds,
        msg);
    if (n <= 0 || n >= 1024) {
        CloseHandle(h);
        return;
    }
    DWORD w = 0;
    WriteFile(h, buf, static_cast<DWORD>(n) * sizeof(wchar_t), &w, nullptr);
    CloseHandle(h);
}

static std::wstring GetEnv(const wchar_t* name, const wchar_t* fallback) {
    DWORD n = GetEnvironmentVariableW(name, nullptr, 0);
    if (n == 0) return fallback ? fallback : L"";
    std::wstring v(n, L'\0');
    GetEnvironmentVariableW(name, &v[0], n);
    v.resize(n - 1);
    return v;
}

static bool ReadAsciiFile(const std::wstring& path, std::string& out) {
    out.clear();
    HANDLE h = CreateFileW(
        path.c_str(),
        GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        nullptr,
        OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL,
        nullptr);
    if (h == INVALID_HANDLE_VALUE) return false;

    DWORD highSize = 0;
    DWORD size = GetFileSize(h, &highSize);
    if (size == INVALID_FILE_SIZE || highSize != 0 || size == 0 || size > kMaxControlBytes) {
        CloseHandle(h);
        return false;
    }

    std::string s(size, '\0');
    DWORD read = 0;
    BOOL ok = ReadFile(h, &s[0], size, &read, nullptr);
    CloseHandle(h);
    if (!ok || read == 0) return false;

    s.resize(read);
    out = std::move(s);
    return true;
}

// Returns 1 (enabled), 0 (disabled), or -1 on transient read/parse failure.
static int ReadMode() {
    std::string content;
    if (!ReadAsciiFile(g_sysTemp + L"\\mag_filter_mode.txt", content)) {
        return -1;
    }
    for (char ch : content) {
        if (ch == ' ' || ch == '\t' || ch == '\r' || ch == '\n') continue;
        if (ch == '1') return 1;
        if (ch == '0') return 0;
        return -1;
    }
    return -1;
}

// Identity 5x5 color matrix (COLOREFFECT layout, row-major)
static const float IDENTITY[25] = {
    1, 0, 0, 0, 0,
    0, 1, 0, 0, 0,
    0, 0, 1, 0, 0,
    0, 0, 0, 1, 0,
    0, 0, 0, 0, 1,
};

// BT.709 luminance grayscale (sRGB-encoded space, matches the existing
// OpenGL/DComp "Luma" shaders).
//
// NOTE: MagSetFullscreenColorEffect applies the matrix per-COLUMN (out channel
// j = column j · input), so the grayscale coefficients go in the COLUMNS.
static const float GRAYSCALE[25] = {
    0.2126f, 0.2126f, 0.2126f, 0, 0,
    0.7152f, 0.7152f, 0.7152f, 0, 0,
    0.0722f, 0.0722f, 0.0722f, 0, 0,
    0, 0, 0, 1, 0,
    0, 0, 0, 0, 1,
};

// NVDA workaround: after a color effect + MagUninitialize, the next
// MagSetFullscreenTransform silently fails. Run a dummy init/effect/uninit
// cycle to clear the stale API state.
static void ClearStaleApiState() {
    if (!g_MagInitialize || !g_MagSetFullscreenColorEffect || !g_MagUninitialize) return;
    if (g_MagInitialize()) {
        g_MagSetFullscreenColorEffect(IDENTITY);
        g_MagUninitialize();
    }
}

static bool ApplyEffect(bool on) {
    if (!g_MagInitialize || !g_MagSetFullscreenColorEffect) return false;
    if (on) {
        if (!g_MagInitialize()) {
            Log(L"MagInitialize failed");
            return false;
        }
        // Own the pipeline at zoom 1.0 (full-screen, no magnification).
        if (g_MagSetFullscreenTransform) g_MagSetFullscreenTransform(1.0f, 0, 0);
        BOOL ok = g_MagSetFullscreenColorEffect(GRAYSCALE);
        if (!ok && g_MagUninitialize) {
            g_MagUninitialize();
        }
        Log(ok ? L"Grayscale ON" : L"MagSetFullscreenColorEffect failed (ON)");
        return ok != FALSE;
    } else {
        BOOL ok = g_MagSetFullscreenColorEffect(IDENTITY);
        if (g_MagUninitialize) g_MagUninitialize();
        Log(ok ? L"Grayscale OFF" : L"MagSetFullscreenColorEffect failed (OFF)");
        return ok != FALSE;
    }
}

int WINAPI WinMain(HINSTANCE, HINSTANCE, LPSTR, int) {
    g_sysTemp = GetEnv(L"SYSTEMROOT", L"C:\\Windows") + L"\\Temp";

    HMODULE mag = LoadLibraryW(L"Magnification.dll");
    if (!mag) { Log(L"Magnification.dll not found"); return 1; }
    g_MagInitialize = (FnMagInitialize)GetProcAddress(mag, "MagInitialize");
    g_MagUninitialize = (FnMagUninitialize)GetProcAddress(mag, "MagUninitialize");
    g_MagSetFullscreenTransform = (FnMagSetFullscreenTransform)GetProcAddress(mag, "MagSetFullscreenTransform");
    g_MagSetFullscreenColorEffect = (FnMagSetFullscreenColorEffect)GetProcAddress(mag, "MagSetFullscreenColorEffect");
    if (!g_MagInitialize || !g_MagSetFullscreenColorEffect) {
        Log(L"Magnification API not available");
        return 2;
    }

    HANDLE stopEvent = CreateEventW(nullptr, TRUE, FALSE, kStopEventName);
    if (stopEvent) {
        ResetEvent(stopEvent);
    }

    // NVDA stale-state workaround before first real init.
    ClearStaleApiState();

    int mode = ReadMode();
    int lastMode = 0;
    if (mode == 1) {
        if (ApplyEffect(true)) {
            lastMode = 1;
        }
    }
    Log(lastMode ? L"Startup: active" : L"Startup: idle");

    for (;;) {
        if (stopEvent) {
            DWORD waitRes = WaitForSingleObject(stopEvent, 200);
            if (waitRes == WAIT_OBJECT_0) {
                Log(L"Stop event signaled; restoring identity and exiting");
                break;
            }
        } else {
            Sleep(200);
        }

        int m = ReadMode();
        if (m < 0) {
            // Transient file read failure: keep lastMode to avoid flicker.
            continue;
        }
        if (m != lastMode) {
            if (ApplyEffect(m != 0)) {
                lastMode = m;
            }
        }
    }

    if (lastMode != 0) {
        ApplyEffect(false);
        lastMode = 0;
    }
    if (stopEvent) {
        CloseHandle(stopEvent);
    }
    return 0;
}
