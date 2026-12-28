/* picker_hook.c - WH_MOUSE_LL + WH_KEYBOARD_LL hooks in a tiny DLL.
   Compile: cl /LD /O2 picker_hook.c /Fe:picker_hook.dll user32.lib */

#include <windows.h>

static volatile PVOID g_hook             = NULL;  /* WH_MOUSE_LL */
static volatile PVOID g_kb_hook          = NULL;  /* WH_KEYBOARD_LL */
static SRWLOCK        g_hook_lock        = SRWLOCK_INIT;
static volatile LONG  g_left_clicked     = 0;
static volatile LONG  g_right_clicked    = 0;
static volatile LONG  g_wheel_delta      = 0;
static volatile LONG  g_active           = 0;

/* Buttons whose DOWN we already swallowed but whose matching UP has not been
   swallowed yet.  Swallowing the pair (not just the DOWN) keeps the
   foreground app from receiving an *orphan* button-up: drawing apps such as
   Photoshop run a mouse/stylus state machine, and an unmatched UP desyncs it
   so the next stylus stroke starts without pressure (the classic Wintab
   "first stroke loses pressure" bug).
   The hook therefore stays installed after the picker stops (g_active == 0)
   until every owed UP has been eaten; maintenance()/uninstall() decide when
   it is safe to unhook. */
static volatile LONG g_pending_left_up   = 0;
static volatile LONG g_pending_right_up  = 0;
static volatile LONG g_pending_middle_up = 0;
static volatile LONG g_pending_x1_up     = 0;
static volatile LONG g_pending_x2_up     = 0;

/* Keyboard swallowing state (indexed by virtual-key code 0..255).
   - g_preheld_vk[vk]: 1 when the key was already physically down BEFORE
     install() (e.g. Ctrl/Alt/Q from the picker's own launch hotkey).  Its
     auto-repeat DOWN is swallowed, but its matching UP MUST pass through so
     neither Windows nor foreground apps ever see a stuck key.
   - g_swallowed_vk[vk]: 1 when we swallowed a fresh DOWN while active and owe
     swallowing its matching UP (keeps foreground apps, Windows menu bars, and
     other global hotkeys completely unaffected during picking).
   - g_pending_key_up: exact count of 1-entries in g_swallowed_vk[].
   - g_key_down[vk]: live held state tracked by KeyboardProc (seeded at install).
   - g_key_pressed[vk]: latched rising edge (plus OS repeat for arrow keys) so
     Python's 16ms tick never misses a fast tap even though the key is eaten. */
static volatile LONG g_preheld_vk[256];
static volatile LONG g_swallowed_vk[256];
static volatile LONG g_key_down[256];
static volatile LONG g_key_pressed[256];
static volatile LONG g_pending_key_up = 0;

static LONG mouse_pending_count(void) {
    return InterlockedCompareExchange(&g_pending_left_up, 0, 0)
         + InterlockedCompareExchange(&g_pending_right_up, 0, 0)
         + InterlockedCompareExchange(&g_pending_middle_up, 0, 0)
         + InterlockedCompareExchange(&g_pending_x1_up, 0, 0)
         + InterlockedCompareExchange(&g_pending_x2_up, 0, 0);
}

static LONG key_pending_count(void) {
    LONG n = InterlockedCompareExchange(&g_pending_key_up, 0, 0);
    return n > 0 ? n : 0;
}

static LONG pending_count(void) {
    return mouse_pending_count() + key_pending_count();
}

/* Remove each hook independently once idle (picker inactive + nothing owed for
   that hook).  Serialized against install() via g_hook_lock; UnhookWindowsHookEx
   runs outside the lock after atomically taking ownership. */
static void unhook_if_idle(void) {
    HHOOK h_mouse = NULL;
    HHOOK h_kb    = NULL;
    AcquireSRWLockExclusive(&g_hook_lock);
    if (InterlockedCompareExchange(&g_active, 0, 0) == 0) {
        if (mouse_pending_count() == 0) {
            h_mouse = (HHOOK)InterlockedExchangePointer(&g_hook, NULL);
        }
        if (key_pending_count() == 0) {
            h_kb = (HHOOK)InterlockedExchangePointer(&g_kb_hook, NULL);
        }
    }
    ReleaseSRWLockExclusive(&g_hook_lock);
    if (h_mouse != NULL) {
        UnhookWindowsHookEx(h_mouse);
    }
    if (h_kb != NULL) {
        UnhookWindowsHookEx(h_kb);
    }
}

LRESULT CALLBACK MouseProc(int nCode, WPARAM wParam, LPARAM lParam) {
    if (nCode >= 0) {
        LONG active = InterlockedCompareExchange(&g_active, 0, 0);
        PMSLLHOOKSTRUCT p = (PMSLLHOOKSTRUCT)lParam;
        WORD xbtn = (p && (wParam == WM_XBUTTONDOWN || wParam == WM_XBUTTONUP))
                  ? HIWORD(p->mouseData)
                  : 0;

        /* A brand-new press (picker already inactive) cancels any leftover
           debt immediately so the drawing app's new stroke is never compromised. */
        if (!active && (wParam == WM_LBUTTONDOWN || wParam == WM_RBUTTONDOWN
                        || wParam == WM_MBUTTONDOWN || wParam == WM_XBUTTONDOWN)) {
            InterlockedExchange(&g_pending_left_up, 0);
            InterlockedExchange(&g_pending_right_up, 0);
            InterlockedExchange(&g_pending_middle_up, 0);
            InterlockedExchange(&g_pending_x1_up, 0);
            InterlockedExchange(&g_pending_x2_up, 0);
            unhook_if_idle();
        }
        /* Swallow the UP paired with a DOWN we ate.  Runs even after the
           picker stopped, so the hook can keep each click symmetric. */
        if (wParam == WM_LBUTTONUP &&
            InterlockedCompareExchange(&g_pending_left_up, 0, 1) == 1) {
            unhook_if_idle();
            return 1; /* swallow */
        }
        if (wParam == WM_RBUTTONUP &&
            InterlockedCompareExchange(&g_pending_right_up, 0, 1) == 1) {
            unhook_if_idle();
            return 1; /* swallow */
        }
        if (wParam == WM_MBUTTONUP &&
            InterlockedCompareExchange(&g_pending_middle_up, 0, 1) == 1) {
            unhook_if_idle();
            return 1; /* swallow */
        }
        if (wParam == WM_XBUTTONUP) {
            if (xbtn == XBUTTON1 &&
                InterlockedCompareExchange(&g_pending_x1_up, 0, 1) == 1) {
                unhook_if_idle();
                return 1; /* swallow */
            }
            if (xbtn == XBUTTON2 &&
                InterlockedCompareExchange(&g_pending_x2_up, 0, 1) == 1) {
                unhook_if_idle();
                return 1; /* swallow */
            }
        }
        if (active) {
            if (wParam == WM_LBUTTONDOWN) {
                InterlockedExchange(&g_left_clicked, 1);
                InterlockedExchange(&g_pending_left_up, 1);
                return 1; /* swallow */
            }
            if (wParam == WM_RBUTTONDOWN) {
                InterlockedExchange(&g_right_clicked, 1);
                InterlockedExchange(&g_pending_right_up, 1);
                return 1; /* swallow */
            }
            if (wParam == WM_MBUTTONDOWN) {
                InterlockedExchange(&g_pending_middle_up, 1);
                return 1; /* swallow so accidental middle-click does not leak */
            }
            if (wParam == WM_XBUTTONDOWN) {
                if (xbtn == XBUTTON1) {
                    InterlockedExchange(&g_pending_x1_up, 1);
                } else if (xbtn == XBUTTON2) {
                    InterlockedExchange(&g_pending_x2_up, 1);
                }
                return 1; /* swallow so accidental side-buttons do not leak */
            }
            if (wParam == WM_MOUSEWHEEL) {
                if (p) {
                    short delta = (short)HIWORD(p->mouseData);
                    InterlockedExchangeAdd(&g_wheel_delta, (LONG)delta);
                    return 1; /* swallow so background app doesn't scroll */
                }
            }
            if (wParam == WM_MOUSEHWHEEL) {
                return 1; /* swallow horizontal scroll too */
            }
        }
    }
    return CallNextHookEx(NULL, nCode, wParam, lParam);
}

LRESULT CALLBACK KeyboardProc(int nCode, WPARAM wParam, LPARAM lParam) {
    if (nCode >= 0 && lParam != 0) {
        PKBDLLHOOKSTRUCT p = (PKBDLLHOOKSTRUCT)lParam;
        DWORD vk = p->vkCode;
        if (vk < 256) {
            LONG active = InterlockedCompareExchange(&g_active, 0, 0);
            BOOL is_down = (wParam == WM_KEYDOWN || wParam == WM_SYSKEYDOWN);
            BOOL is_up   = (wParam == WM_KEYUP   || wParam == WM_SYSKEYUP);

            if (is_up) {
                InterlockedExchange(&g_key_down[vk], 0);
                InterlockedExchange(&g_preheld_vk[vk], 0);
                if (InterlockedCompareExchange(&g_swallowed_vk[vk], 0, 1) == 1) {
                    InterlockedDecrement(&g_pending_key_up);
                    unhook_if_idle();
                    return 1; /* swallow matching UP symmetrically */
                }
                /* Key was pre-held before install(): let UP pass through so
                   OS / foreground apps never end up with a stuck key. */
                return CallNextHookEx(NULL, nCode, wParam, lParam);
            }

            if (is_down) {
                if (!active) {
                    /* Picker already exited; clear any stale debt for this VK
                       and let the new press proceed normally. */
                    InterlockedExchange(&g_key_down[vk], 1);
                    InterlockedExchange(&g_preheld_vk[vk], 0);
                    if (InterlockedCompareExchange(&g_swallowed_vk[vk], 0, 1) == 1) {
                        InterlockedDecrement(&g_pending_key_up);
                        unhook_if_idle();
                    }
                    return CallNextHookEx(NULL, nCode, wParam, lParam);
                }

                /* Picker active: swallow ALL keys so nothing leaks to drawing
                   apps, Settings buttons, Windows menus, or other hotkeys. */
                {
                    LONG was_down = InterlockedExchange(&g_key_down[vk], 1);
                    LONG preheld  = InterlockedCompareExchange(&g_preheld_vk[vk], 0, 0);
                    if (!preheld) {
                        if (!was_down || (vk >= VK_LEFT && vk <= VK_DOWN)) {
                            InterlockedExchange(&g_key_pressed[vk], 1);
                        }
                        if (InterlockedCompareExchange(&g_swallowed_vk[vk], 1, 0) == 0) {
                            InterlockedIncrement(&g_pending_key_up);
                        }
                    }
                }
                return 1; /* swallow */
            }
        }
    }
    return CallNextHookEx(NULL, nCode, wParam, lParam);
}

__declspec(dllexport) int install(void) {
    HHOOK h_mouse;
    HHOOK h_kb;
    int vk;

    InterlockedExchange(&g_left_clicked, 0);
    InterlockedExchange(&g_right_clicked, 0);
    InterlockedExchange(&g_wheel_delta, 0);

    AcquireSRWLockExclusive(&g_hook_lock);
    for (vk = 0; vk < 256; ++vk) {
        LONG held = 0;
        if (vk >= 8 && vk != VK_SHIFT && vk != VK_CONTROL && vk != VK_MENU) {
            held = (GetAsyncKeyState(vk) & 0x8000) ? 1 : 0;
        }
        {
            LONG already_swallowed = InterlockedCompareExchange(&g_swallowed_vk[vk], 0, 0);
            InterlockedExchange(&g_preheld_vk[vk], (held && !already_swallowed) ? 1 : 0);
        }
        InterlockedExchange(&g_key_down[vk], held);
        InterlockedExchange(&g_key_pressed[vk], 0);
    }

    InterlockedExchange(&g_active, 1);

    if (InterlockedCompareExchangePointer(&g_hook, NULL, NULL) == NULL) {
        h_mouse = SetWindowsHookExW(WH_MOUSE_LL, MouseProc,
                                    GetModuleHandleW(NULL), 0);
        if (h_mouse != NULL) {
            InterlockedExchangePointer(&g_hook, (PVOID)h_mouse);
        } else {
            InterlockedExchange(&g_active, 0);
            ReleaseSRWLockExclusive(&g_hook_lock);
            return 0;
        }
    }

    if (InterlockedCompareExchangePointer(&g_kb_hook, NULL, NULL) == NULL) {
        h_kb = SetWindowsHookExW(WH_KEYBOARD_LL, KeyboardProc,
                                 GetModuleHandleW(NULL), 0);
        if (h_kb != NULL) {
            InterlockedExchangePointer(&g_kb_hook, (PVOID)h_kb);
        }
    }

    ReleaseSRWLockExclusive(&g_hook_lock);
    return 1;
}

__declspec(dllexport) void uninstall(void) {
    InterlockedExchange(&g_active, 0);
    /* Keep hooks alive while any button-up or key-up is still owed: they must
       stay installed to swallow it.  maintenance() unhooks when drained. */
    unhook_if_idle();
}

/* Force all hooks out, dropping any owed UP (deadline / teardown path).
   Uses InterlockedExchangePointer directly (no SRWLOCK) so it is safe to call
   even from DllMain(DLL_PROCESS_DETACH) under the Windows loader lock. */
__declspec(dllexport) void uninstall_force(void) {
    HHOOK h_mouse;
    HHOOK h_kb;
    int vk;

    InterlockedExchange(&g_active, 0);
    InterlockedExchange(&g_pending_left_up, 0);
    InterlockedExchange(&g_pending_right_up, 0);
    InterlockedExchange(&g_pending_middle_up, 0);
    InterlockedExchange(&g_pending_x1_up, 0);
    InterlockedExchange(&g_pending_x2_up, 0);
    InterlockedExchange(&g_pending_key_up, 0);
    for (vk = 0; vk < 256; ++vk) {
        InterlockedExchange(&g_preheld_vk[vk], 0);
        InterlockedExchange(&g_swallowed_vk[vk], 0);
        InterlockedExchange(&g_key_down[vk], 0);
        InterlockedExchange(&g_key_pressed[vk], 0);
    }

    h_mouse = (HHOOK)InterlockedExchangePointer(&g_hook, NULL);
    if (h_mouse != NULL) {
        UnhookWindowsHookEx(h_mouse);
    }
    h_kb = (HHOOK)InterlockedExchangePointer(&g_kb_hook, NULL);
    if (h_kb != NULL) {
        UnhookWindowsHookEx(h_kb);
    }
}

/* Number of button-ups and key-ups still owed to the foreground app. */
__declspec(dllexport) int pending(void) {
    return (int)pending_count();
}

/* Unhook once idle; returns 1 while either hook is still installed. */
__declspec(dllexport) int maintenance(void) {
    unhook_if_idle();
    return (InterlockedCompareExchangePointer(&g_hook, NULL, NULL) != NULL
            || InterlockedCompareExchangePointer(&g_kb_hook, NULL, NULL) != NULL)
         ? 1 : 0;
}

__declspec(dllexport) int keyboard_hook_active(void) {
    return (InterlockedCompareExchange(&g_active, 0, 0) != 0
            && InterlockedCompareExchangePointer(&g_kb_hook, NULL, NULL) != NULL)
         ? 1 : 0;
}

__declspec(dllexport) int is_key_down(int vk) {
    if (vk == VK_SHIFT) {
        return (InterlockedCompareExchange(&g_key_down[VK_SHIFT], 0, 0)
                || InterlockedCompareExchange(&g_key_down[VK_LSHIFT], 0, 0)
                || InterlockedCompareExchange(&g_key_down[VK_RSHIFT], 0, 0))
             ? 1 : 0;
    }
    if (vk == VK_CONTROL) {
        return (InterlockedCompareExchange(&g_key_down[VK_CONTROL], 0, 0)
                || InterlockedCompareExchange(&g_key_down[VK_LCONTROL], 0, 0)
                || InterlockedCompareExchange(&g_key_down[VK_RCONTROL], 0, 0))
             ? 1 : 0;
    }
    if (vk == VK_MENU) {
        return (InterlockedCompareExchange(&g_key_down[VK_MENU], 0, 0)
                || InterlockedCompareExchange(&g_key_down[VK_LMENU], 0, 0)
                || InterlockedCompareExchange(&g_key_down[VK_RMENU], 0, 0))
             ? 1 : 0;
    }
    if (vk < 0 || vk >= 256) {
        return 0;
    }
    return InterlockedCompareExchange(&g_key_down[vk], 0, 0) ? 1 : 0;
}

__declspec(dllexport) int consume_key_pressed(int vk) {
    if (vk == VK_SHIFT) {
        LONG a = InterlockedExchange(&g_key_pressed[VK_SHIFT], 0);
        LONG b = InterlockedExchange(&g_key_pressed[VK_LSHIFT], 0);
        LONG c = InterlockedExchange(&g_key_pressed[VK_RSHIFT], 0);
        return (a || b || c) ? 1 : 0;
    }
    if (vk == VK_CONTROL) {
        LONG a = InterlockedExchange(&g_key_pressed[VK_CONTROL], 0);
        LONG b = InterlockedExchange(&g_key_pressed[VK_LCONTROL], 0);
        LONG c = InterlockedExchange(&g_key_pressed[VK_RCONTROL], 0);
        return (a || b || c) ? 1 : 0;
    }
    if (vk == VK_MENU) {
        LONG a = InterlockedExchange(&g_key_pressed[VK_MENU], 0);
        LONG b = InterlockedExchange(&g_key_pressed[VK_LMENU], 0);
        LONG c = InterlockedExchange(&g_key_pressed[VK_RMENU], 0);
        return (a || b || c) ? 1 : 0;
    }
    if (vk < 0 || vk >= 256) {
        return 0;
    }
    return InterlockedExchange(&g_key_pressed[vk], 0) ? 1 : 0;
}

__declspec(dllexport) int left_clicked(void) {
    return InterlockedExchange(&g_left_clicked, 0);
}

__declspec(dllexport) int right_clicked(void) {
    return InterlockedExchange(&g_right_clicked, 0);
}

__declspec(dllexport) int get_wheel_delta(void) {
    return InterlockedExchange(&g_wheel_delta, 0);
}

BOOL WINAPI DllMain(HINSTANCE h, DWORD reason, LPVOID reserved) {
    (void)h; (void)reserved;
    if (reason == DLL_PROCESS_DETACH) uninstall_force();
    return TRUE;
}
