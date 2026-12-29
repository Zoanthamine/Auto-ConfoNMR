// B02. A self-contained per-user preview, never a WSL or elevation helper.
#define _WIN32_WINNT 0x0601
#ifndef UNICODE
#define UNICODE
#endif
#define _UNICODE
#include <windows.h>
#include <sddl.h>
#include <shlobj.h>
#include <string>
#include <vector>
using std::wstring;

enum Stage { Setup, Choose, Approval, Reboot, Initializing, Ready, Modeling, Blocked };
static const wchar_t *titles[] = {
    L"准备安装桌面原型", L"先选择使用方式", L"WSL 尚未启用", L"等待模拟重启",
    L"继续初始化 Ubuntu", L"模拟环境已就绪", L"已返回建模", L"无法续接当前步骤"
};
static const wchar_t *explanations[] = {
    L"仅为当前用户复制独立入口。无需 Python、浏览器或管理员权限。",
    L"默认仅建模。也可演练首次在 Windows 上准备 Linux 环境的过程。",
    L"本次只模拟系统授权。拒绝后仍可返回建模，不会触发提权。",
    L"已保存当前用户与待办步骤。关闭后重新打开，选择模拟重启完成。",
    L"用户与目标已匹配。继续模拟首次初始化，不创建真实发行版。",
    L"本次流程已结束。不会安装计算软件、传递凭据或提交任务。",
    L"无需启用 WSL。工作台将在后续版本接入，此处只验证入口。",
    L"用户、目标、版本或记录有误。请保留原件，核对后再打开。"
};
static const wchar_t *actions[] = {
    L"安装原型", L"演练本机计算", L"模拟同意", L"模拟重启完成",
    L"模拟初始化完成", L"完成", L"返回选择", L"关闭"
};

static wstring folder, account, program, mode;
static bool probe;
static Stage stage;
static HWND primary, secondary;
static HFONT smallFont, titleFont;
static HBRUSH bg;

static wstring sid() {
    HANDLE token = nullptr;
    DWORD size = 0;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) return L"";
    GetTokenInformation(token, TokenUser, nullptr, 0, &size);
    std::vector<BYTE> buf(size);
    bool ok = GetTokenInformation(token, TokenUser, buf.data(), size, &size);
    CloseHandle(token);
    LPWSTR text = nullptr;
    if (!ok || !ConvertSidToStringSidW(reinterpret_cast<TOKEN_USER*>(buf.data())->User.Sid, &text)) return L"";
    wstring result(text);
    LocalFree(text);
    return result;
}

static wstring record(Stage value) {
    return L"Auto-ConfoNMR-preview/1\nUbuntu-simulation\n" + account + L"\n" + std::to_wstring(value);
}

static Stage load() {
    if (account.empty() || folder.empty()) return Blocked;
    DWORD attrs = GetFileAttributesW(folder.c_str());
    if (attrs == INVALID_FILE_ATTRIBUTES)
        return GetLastError() == ERROR_FILE_NOT_FOUND ? Setup : Blocked;
    if (!(attrs & FILE_ATTRIBUTE_DIRECTORY) || (attrs & FILE_ATTRIBUTE_REPARSE_POINT)) return Blocked;
    HANDLE file = CreateFileW((folder+L"\\pending").c_str(), GENERIC_READ, FILE_SHARE_READ,
                              nullptr, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
    if (file == INVALID_HANDLE_VALUE) return Blocked;
    wchar_t buf[512];
    DWORD n = 0;
    bool ok = ReadFile(file, buf, sizeof(buf), &n, nullptr);
    CloseHandle(file);
    if (!ok || n % sizeof(wchar_t)) return Blocked;
    for (int value=Choose; value<=Modeling; ++value)
        if (wstring(buf, n / sizeof(wchar_t)) == record(Stage(value))) return Stage(value);
    return Blocked;
}

static bool save(Stage value) {
    wstring body = record(value);
    wstring pending = folder+L"\\pending", partial = folder+L"\\pending.tmp";
    HANDLE file = CreateFileW(partial.c_str(), GENERIC_WRITE, 0, nullptr,
                              CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) return false;
    DWORD written = 0, len = DWORD(body.size()*sizeof(wchar_t));
    bool ok = WriteFile(file, body.data(), len, &written, nullptr) && written == len && FlushFileBuffers(file);
    CloseHandle(file);
    return ok && MoveFileExW(partial.c_str(), pending.c_str(),
                            MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH);
}

static Stage advance(bool alternative) {
    // All paths are fixed, local and inert. Never interpret saved state as commands.
    if (load() != stage) return Blocked;
    Stage next = Blocked;
    if (stage == Setup) {
        if (alternative ||
            !CreateDirectoryW(folder.c_str(), nullptr) ||
            !CopyFileW(program.c_str(), (folder + L"\\Auto-ConfoNMR-preview.exe").c_str(), TRUE))
            return Blocked;
        next = Choose;
    } else if (stage == Choose) next = alternative ? Modeling : Approval;
    else if (stage == Approval) next = alternative ? Modeling : Reboot;
    else if (stage == Reboot) next = Initializing;
    else if (stage == Initializing) next = Ready;
    else if (stage == Modeling) next = Choose;
    if (next == Blocked || !save(next)) return Blocked;
    return load();
}

static void update(HWND window) {
    SetWindowTextW(primary, actions[stage]);
    SetWindowTextW(secondary, stage == Approval ? L"拒绝并返回建模" : L"仅建模");
    ShowWindow(secondary, stage == Approval || stage == Choose ? SW_SHOW : SW_HIDE);
    if (stage == Choose) SetFocus(secondary);
    InvalidateRect(window, nullptr, TRUE);
    UpdateWindow(window);
}

static void draw(HDC dc) {
    RECT full{0,0,700,408};
    FillRect(dc, &full, bg);
    SetBkMode(dc, TRANSPARENT);
    auto text=[&](int top, LPCWSTR value, COLORREF color, HFONT font) {
        SelectObject(dc, font);
        SetTextColor(dc, color);
        RECT box{38,top,662,top+70};
        DrawTextW(dc, value, -1, &box, DT_WORDBREAK | DT_NOPREFIX);
    };
    text(29,L"Auto-ConfoNMR    /    Windows  x64",RGB(5,100,90),smallFont);
    text(86,titles[stage],RGB(20,47,54),titleFont);
    text(154,explanations[stage],RGB(60,88,98),smallFont);
    text(245,L"离线试制版    ·    演练不会更改 WSL 或重启电脑",RGB(143,70,21),smallFont);
}

// Capture only this application's own client area, from the same paint operations.
static bool capture(HWND window) {
    HDC front=GetDC(window), back=CreateCompatibleDC(front);
    BITMAPINFO info{};
    auto &h = info.bmiHeader;
    h.biSize=sizeof(h); h.biWidth=700; h.biHeight=-408; h.biPlanes=1; h.biBitCount=32;
    void *pixels=nullptr;
    HBITMAP canvas=CreateDIBSection(front,&info,DIB_RGB_COLORS,&pixels,nullptr,0);
    if (!canvas) return false;
    HGDIOBJ old=SelectObject(back,canvas);
    SendMessageW(window,WM_PRINT,reinterpret_cast<WPARAM>(back),PRF_CLIENT|PRF_CHILDREN|PRF_ERASEBKGND);
    GdiFlush();
    HANDLE out=CreateFileW(L"screen.bmp", GENERIC_WRITE,0,nullptr,CREATE_NEW,0,nullptr);
    BITMAPFILEHEADER header{};
    header.bfType=0x4D42; header.bfOffBits=sizeof(header)+sizeof(h);
    header.bfSize=header.bfOffBits+700*408*4;
    DWORD n;
    bool ok=out!=INVALID_HANDLE_VALUE && WriteFile(out,&header,sizeof(header),&n,nullptr) &&
        WriteFile(out,&h,sizeof(h),&n,nullptr) && WriteFile(out,pixels,700*408*4,&n,nullptr);
    if (out!=INVALID_HANDLE_VALUE) CloseHandle(out);
    SelectObject(back,old); DeleteObject(canvas); DeleteDC(back); ReleaseDC(window,front);
    return ok;
}

static LRESULT CALLBACK route(HWND w, UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
    case WM_CREATE:
        for (int i=0;i<2;i++) {
            HWND button=CreateWindowW(L"BUTTON",L"",WS_TABSTOP|WS_VISIBLE|WS_CHILD|BS_PUSHBUTTON,
                i ? 38 : 461,318,200,50,w,reinterpret_cast<HMENU>(INT_PTR(i+1)),nullptr,nullptr);
            SendMessageW(button, WM_SETFONT, reinterpret_cast<WPARAM>(smallFont),TRUE);
            (i ? secondary : primary)=button;
        }
        return 0;
    case WM_COMMAND:
        if (LOWORD(wp)==1 || LOWORD(wp)==2) {
            if (stage==Ready || stage==Blocked) { DestroyWindow(w); return 0; }
            stage=advance(LOWORD(wp)==2);
            update(w);
        }
        return 0;
    case WM_PRINTCLIENT: draw(reinterpret_cast<HDC>(wp)); return 0;
    case WM_PAINT: {
        PAINTSTRUCT ps;
        HDC dc=BeginPaint(w,&ps); draw(dc); EndPaint(w,&ps);
        return 0;
    }
    case WM_TIMER:
        if (!probe || wp!=1) break;
        KillTimer(w,1);
        if (!IsWindowVisible(w) || !capture(w)) return PostQuitMessage(90),0;
        if (mode==L"--probe-next" || mode==L"--probe-decline")
            SendMessageW(mode==L"--probe-next"?primary:secondary,BM_CLICK,0,0);
        PostQuitMessage(int(stage)+10);
        return 0;
    case WM_DESTROY: PostQuitMessage(0); return 0;
    }
    return DefWindowProcW(w,msg,wp,lp);
}

int WINAPI wWinMain(HINSTANCE instance,HINSTANCE,PWSTR args,int) {
    SetProcessDPIAware();
    mode=args;
    probe=mode==L"--probe-next" || mode==L"--probe-decline" || mode==L"--probe-show";
    if (!mode.empty() && !probe) return 2;
    wchar_t path[MAX_PATH]{};
    if (!GetModuleFileNameW(nullptr,path,MAX_PATH) || wcslen(path)>=MAX_PATH-1) return 3;
    program=path;
    if (probe) {
        if (GetFileAttributesW(L"probe.flag")==INVALID_FILE_ATTRIBUTES) return 4;
        if (!GetCurrentDirectoryW(MAX_PATH,path)) return 5;
    } else if (FAILED(SHGetFolderPathW(nullptr,CSIDL_LOCAL_APPDATA,nullptr,SHGFP_TYPE_CURRENT,path))) return 6;
    folder=wstring(path)+L"\\Auto-ConfoNMR-Preview";
    account=sid();
    HANDLE lock=CreateMutexW(nullptr,FALSE,L"Local\\Auto-ConfoNMR-B02-Preview");
    if (!lock || GetLastError()==ERROR_ALREADY_EXISTS) return 7;
    stage=load();
    bg=CreateSolidBrush(RGB(247,249,246));
    auto font=[](int height,int weight) {
        return CreateFontW(-height,0,0,0,weight,0,0,0,DEFAULT_CHARSET,0,0,CLEARTYPE_QUALITY,0,L"Microsoft YaHei UI");
    };
    titleFont=font(33,600); smallFont=font(18,400);
    WNDCLASSW cls{};
    cls.lpszClassName=L"AutoConfoNMRPreview"; cls.hInstance=instance;
    cls.lpfnWndProc=route; cls.hCursor=LoadCursor(nullptr,IDC_ARROW); cls.hbrBackground=bg;
    if (!RegisterClassW(&cls)) return 8;
    DWORD style=WS_CAPTION|WS_SYSMENU|WS_MINIMIZEBOX;
    RECT r{0,0,700,408}; AdjustWindowRect(&r,style,FALSE);
    HWND w=CreateWindowW(cls.lpszClassName,L"Auto-ConfoNMR  ·  安装预览",style,
        CW_USEDEFAULT,CW_USEDEFAULT,r.right-r.left,r.bottom-r.top,nullptr,nullptr,instance,nullptr);
    if (!w) return 9;
    ShowWindow(w,probe?SW_SHOWNOACTIVATE:SW_SHOW);
    update(w);
    if (probe) SetTimer(w,1,250,nullptr);
    MSG msg{};
    while (GetMessageW(&msg,nullptr,0,0)>0) {
        if (!IsDialogMessageW(w,&msg)) { TranslateMessage(&msg); DispatchMessageW(&msg); }
    }
    CloseHandle(lock);
    return int(msg.wParam);
}
