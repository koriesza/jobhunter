/* JobHunter.exe : lance le programme de bureau de JobHunter (fenêtre + icône près de l'horloge).
 *
 * Il ne contient pas JobHunter lui-même : il démarre .venv\Scripts\pythonw.exe -m app.desktop
 * depuis son propre dossier, en transmettant ses options (--cache, --navigateur).
 * Recompiler (depuis Linux) : voir lanceur/compiler.sh
 */
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#include <windows.h>
#include <wchar.h>

static const wchar_t *skip_program_name(const wchar_t *cl) {
    if (*cl == L'"') {
        cl++;
        while (*cl && *cl != L'"') cl++;
        if (*cl) cl++;
    } else {
        while (*cl && *cl != L' ' && *cl != L'\t') cl++;
    }
    while (*cl == L' ' || *cl == L'\t') cl++;
    return cl;
}

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR cmd, int show) {
    (void)inst; (void)prev; (void)cmd; (void)show;
    wchar_t dir[MAX_PATH], py[MAX_PATH + 64], line[8192], msg[512];
    DWORD n = GetModuleFileNameW(NULL, dir, MAX_PATH);
    if (n == 0 || n >= MAX_PATH) return 1;
    wchar_t *slash = wcsrchr(dir, L'\\');
    if (slash) *slash = L'\0';

    swprintf(py, MAX_PATH + 64, L"%ls\\.venv\\Scripts\\pythonw.exe", dir);
    if (GetFileAttributesW(py) == INVALID_FILE_ATTRIBUTES) {
        MessageBoxW(NULL, L"JobHunter n'est pas encore installé.\n\n"
                          L"Double-clique sur installer.bat, dans le dossier de JobHunter.",
                    L"JobHunter", MB_OK | MB_ICONINFORMATION);
        return 1;
    }
    swprintf(line, 8192, L"\"%ls\" -m app.desktop %ls", py, skip_program_name(GetCommandLineW()));

    AllowSetForegroundWindow(ASFW_ANY);   /* la fenêtre JobHunter pourra passer au premier plan */
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof si);
    si.cb = sizeof si;
    if (!CreateProcessW(py, line, NULL, NULL, FALSE, 0, NULL, dir, &si, &pi)) {
        swprintf(msg, 512, L"JobHunter n'a pas pu démarrer (erreur Windows %lu).\n\n"
                           L"Relance installer.bat dans le dossier de JobHunter.", GetLastError());
        MessageBoxW(NULL, msg, L"JobHunter", MB_OK | MB_ICONWARNING);
        return 1;
    }
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return 0;
}
