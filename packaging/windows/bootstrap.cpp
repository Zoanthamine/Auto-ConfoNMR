// Windows 11 internal kit. The reviewed EXE digest is the trust boundary.
// No shell, PATH lookup, elevation, network or compute setup is needed here.
#define _WIN32_WINNT 0x0A00
#include <windows.h>
#include <commctrl.h>
#include <bcrypt.h>
#include <sddl.h>
#include <algorithm>
#include <cstring>
#include <string>
#include <vector>
#include "pins.h"

using std::wstring;

namespace {
constexpr auto integrity = L"安装包不完整，请重新核对来源和摘要。\nVerify the installer SHA-256 and retry.";
constexpr auto storage = L"请检查个人临时目录的权限和可用空间。\nCheck permissions and free space in your temporary folder.";
constexpr auto start = L"无法打开安装界面，请核对 Windows 11 和完整的安装包。\nCheck Windows 11 and the complete installer.";
constexpr auto unpack = L"解包失败，请检查 Windows 系统 tar.exe 和临时目录。\nCheck the Windows tar.exe component and temporary space.";

void require(bool ok, const wchar_t *message) {
    if (!ok) throw message;
}

struct File {
    HANDLE handle;
    File(const wstring &name, bool source)
        : handle(CreateFileW(name.c_str(), source ? GENERIC_READ : GENERIC_WRITE,
                             source ? FILE_SHARE_READ : 0, nullptr, source ? OPEN_EXISTING : CREATE_NEW,
                             FILE_ATTRIBUTE_NORMAL, nullptr)) {
        require(handle != INVALID_HANDLE_VALUE, source ? integrity : storage);
    }
    ~File() { CloseHandle(handle); }
};

struct Progress {
    HWND window, label, bar;
    Progress() {
        InitCommonControls();
        WNDCLASSW klass{};
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.lpfnWndProc = DefWindowProcW;
        klass.lpszClassName = L"ConfoNMR.Progress";
        klass.hbrBackground = GetSysColorBrush(COLOR_BTNFACE);
        klass.hCursor = LoadCursorW(nullptr, IDC_ARROW);
        require(RegisterClassW(&klass), start);
        window = CreateWindowW(klass.lpszClassName, L"Auto-ConfoNMR | INTERNAL-TEST", WS_CAPTION,
                               (GetSystemMetrics(SM_CXSCREEN) - 540) / 2,
                               (GetSystemMetrics(SM_CYSCREEN) - 150) / 2,
                               540, 150, nullptr, nullptr, klass.hInstance, nullptr);
        label = CreateWindowW(L"STATIC", L"核对安装文件 / Verifying the desktop kit",
                              WS_CHILD | WS_VISIBLE, 22, 22, 486, 26, window, nullptr, nullptr, nullptr);
        bar = CreateWindowW(PROGRESS_CLASSW, nullptr, WS_CHILD | WS_VISIBLE | PBS_SMOOTH,
                            22, 62, 486, 20, window, nullptr, nullptr, nullptr);
        require(window && label && bar, start);
        SendMessageW(label, WM_SETFONT, WPARAM(GetStockObject(DEFAULT_GUI_FONT)), TRUE);
        ShowWindow(window, SW_SHOWNORMAL);
        update(0);
    }
    void update(int percent) {
        SendMessageW(bar, PBM_SETPOS, percent, 0);
        MSG msg;
        while (PeekMessageW(&msg, nullptr, 0, 0, PM_REMOVE)) {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
    ~Progress() { DestroyWindow(window); }
};

// Never recurse into a junction. Only this execution's randomly created scratch
// directory is eligible for removal, including when extraction was incomplete.
void remove_private(const wstring &root) {
    WIN32_FIND_DATAW data;
    HANDLE list = FindFirstFileW((root + L"\\*").c_str(), &data);
    if (list != INVALID_HANDLE_VALUE) {
        do {
            wstring name(data.cFileName);
            if (name == L"." || name == L"..") continue;
            wstring path = root + L"\\" + name;
            if (!(data.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)) DeleteFileW(path.c_str());
            else if (data.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) RemoveDirectoryW(path.c_str());
            else remove_private(path);
        } while (FindNextFileW(list, &data));
        FindClose(list);
    }
    RemoveDirectoryW(root.c_str());
}

struct Scratch {
    wstring path;
    Scratch() {
        wchar_t temp[MAX_PATH];
        DWORD n = GetTempPathW(MAX_PATH, temp);
        require(n && n < MAX_PATH && temp[1] == L':' && GetDriveTypeW(temp) == DRIVE_FIXED, storage);
        ULARGE_INTEGER available;
        require(GetDiskFreeSpaceExW(temp, &available, nullptr, nullptr) &&
                available.QuadPart >= ULONGLONG(expanded + sizes[0] + 128 * 1024 * 1024), storage);
        ULONGLONG nonce;
        require(!BCryptGenRandom(nullptr, reinterpret_cast<BYTE *>(&nonce), sizeof(nonce),
                                 BCRYPT_USE_SYSTEM_PREFERRED_RNG), storage);
        path = wstring(temp) + L"acn-" + std::to_wstring(nonce);
        PSECURITY_DESCRIPTOR acl = nullptr;
        require(ConvertStringSecurityDescriptorToSecurityDescriptorW(
                    L"D:P(A;OICI;FA;;;OW)", SDDL_REVISION_1, &acl, nullptr), storage);
        SECURITY_ATTRIBUTES sa{sizeof(sa), acl, FALSE};
        BOOL ok = CreateDirectoryW(path.c_str(), &sa);
        LocalFree(acl);
        require(ok, storage);
    }
    ~Scratch() { remove_private(path); }
};

struct Hash {
    BCRYPT_ALG_HANDLE alg = nullptr;
    BCRYPT_HASH_HANDLE hash = nullptr;
    ~Hash() {
        if (hash) BCryptDestroyHash(hash);
        if (alg) BCryptCloseAlgorithmProvider(alg, 0);
    }
};

// The three exact byte ranges are fixed at build time. No ZIP members or
// appended Python scripts are interpreted until all ranges pass verification.
void verify(const wstring &root, Progress &progress) {
    wchar_t name[32768];
    DWORD n = GetModuleFileNameW(nullptr, name, 32768);
    require(n && n < 32768, integrity);
    File self(name, true);
    const long long total = sizes[0] + sizes[1] + sizes[2];
    LARGE_INTEGER distance;
    distance.QuadPart = -total;
    require(SetFilePointerEx(self.handle, distance, nullptr, FILE_END), integrity);
    Hash h;
    require(!BCryptOpenAlgorithmProvider(&h.alg, BCRYPT_SHA256_ALGORITHM, nullptr, 0) &&
            !BCryptCreateHash(h.alg, &h.hash, nullptr, 0, nullptr, 0, 0), integrity);
    std::vector<BYTE> buf(1024 * 1024);
    const wchar_t *paths[] = {L"\\kit.zip", L"\\support\\installer.py", L"\\support\\maintain.py"};
    long long done = 0;
    for (size_t i = 0; i < 3; ++i) {
        File out(root + paths[i], false);
        for (long long left = sizes[i]; left > 0;) {
            DWORD got, sent, size = DWORD(std::min<long long>(left, buf.size()));
            require(ReadFile(self.handle, buf.data(), size, &got, nullptr) && got == size &&
                    !BCryptHashData(h.hash, buf.data(), got, 0), integrity);
            require(WriteFile(out.handle, buf.data(), got, &sent, nullptr) && sent == got, storage);
            left -= got;
            done += got;
            progress.update(int(60 * done / total));
        }
    }
    BYTE actual[sizeof(expected)];
    require(!BCryptFinishHash(h.hash, actual, sizeof(actual), 0) &&
            !std::memcmp(actual, expected, sizeof(expected)), integrity);
}

BOOL CALLBACK dialog(HWND window, LPARAM found) {
    if (!IsWindowVisible(window)) return TRUE;
    *reinterpret_cast<bool *>(found) = true;
    return FALSE;
}

void launch(const wstring &exe, const wstring &args, const wstring &cwd, Progress &progress, bool extracting) {
    wstring command = L"\"" + exe + L"\" " + args;
    STARTUPINFOW si{};
    si.cb = sizeof(si);
    PROCESS_INFORMATION child{};
    const auto message = extracting ? unpack : start;
    require(CreateProcessW(exe.c_str(), command.data(), nullptr, nullptr, FALSE, CREATE_NO_WINDOW,
                           nullptr, cwd.c_str(), &si, &child), message);
    CloseHandle(child.hThread);
    DWORD result = 1;
    DWORD status;
    bool reviewed = false;
    while ((status = WaitForSingleObject(child.hProcess, 100)) == WAIT_TIMEOUT) {
        IO_COUNTERS io{};
        GetProcessIoCounters(child.hProcess, &io);
        if (extracting) {
            progress.update(60 + int(std::min<ULONGLONG>(39, 40 * io.WriteTransferCount / expanded)));
        } else {
            // The private interpreter owns every confirmation. Hide the status
            // window while it asks, and never steal focus when it resumes.
            bool asking = false;
            EnumThreadWindows(child.dwThreadId, dialog, LPARAM(&asking));
            if (asking) {
                ShowWindow(progress.window, SW_HIDE);
                if (!reviewed)
                    SetWindowTextW(progress.label, L"核对文件和安装状态 / Checking files and installation status");
                reviewed = true;
            } else if (!IsWindowVisible(progress.window)) {
                ShowWindow(progress.window, SW_SHOWNOACTIVATE);
            }
            auto bytes = reviewed ? io.WriteTransferCount : io.ReadTransferCount;
            progress.update(int(std::min<ULONGLONG>(99, 100 * bytes / expanded)));
        }
    }
    BOOL ok = GetExitCodeProcess(child.hProcess, &result);
    CloseHandle(child.hProcess);
    require(status == WAIT_OBJECT_0 && ok && !result, message);
}
}

int WINAPI wWinMain(HINSTANCE, HINSTANCE, PWSTR, int) {
    try {
        Scratch scratch;
        const wstring &root = scratch.path;
        wstring image = root + L"\\image";
        require(CreateDirectoryW(image.c_str(), nullptr) &&
                CreateDirectoryW((root + L"\\support").c_str(), nullptr), storage);
        {
            Progress progress;
            verify(root, progress);
            SetWindowTextW(progress.label, L"解包至个人临时目录 / Unpacking the desktop kit");
            wchar_t system[MAX_PATH];
            UINT n = GetSystemDirectoryW(system, MAX_PATH);
            require(n && n < MAX_PATH, unpack);
            launch(wstring(system) + L"\\tar.exe", L"-xf kit.zip -C image", root, progress, true);
            progress.update(100);
            require(DeleteFileW((root + L"\\kit.zip").c_str()), storage);
            SetWindowTextW(progress.label, L"核对用户目录 / Reviewing this user's installation");
            SetWindowPos(progress.window, HWND_BOTTOM, 20, GetSystemMetrics(SM_CYSCREEN) - 230,
                         0, 0, SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOZORDER);
            launch(image + L"\\runtime\\python.exe",
                   L"-ISB -X utf8 \"" + root + L"\\support\\maintain.py\" \"" + image + L"\"",
                   root, progress, false);
        }
        return 0;
    } catch (const wchar_t *message) {
        MessageBoxW(nullptr, message, L"Auto-ConfoNMR | Installer", MB_OK | MB_ICONERROR);
        return 1;
    }
}
